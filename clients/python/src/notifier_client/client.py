"""``NotifierClient`` — the public facade.

Composes the generated client (for typed models) with our own httpx2 layer
(for retries, auth, error mapping). We do *not* subclass anything in
``generated/`` — codegen renames internals between versions of
``openapi-python-client``.

The client is async-only. A sync facade is not in scope; if you need one,
file an issue with a use case.
"""

from __future__ import annotations

from types import TracebackType
from typing import Any

import httpx2

from notifier_client.errors import MalformedResponse, error_from_response
from notifier_client.expect import JSON_OBJECT, Expect, typed
from notifier_client.generated.models.dispatch_request import DispatchRequest
from notifier_client.generated.models.dispatch_request_metadata import DispatchRequestMetadata
from notifier_client.generated.models.dispatch_request_variables import DispatchRequestVariables
from notifier_client.generated.models.preview_request import PreviewRequest
from notifier_client.generated.models.preview_request_variables import PreviewRequestVariables
from notifier_client.generated.models.preview_request_variables_schema_type_0 import (
    PreviewRequestVariablesSchemaType0,
)
from notifier_client.generated.types import UNSET
from notifier_client.idempotency import _AutoIdempotencyKey, resolve_idempotency_key
from notifier_client.paths import segment
from notifier_client.retry import RetryConfig, RetryTransport
from notifier_client.sub_clients.apprise import AppriseAPI
from notifier_client.sub_clients.channels import ChannelsAPI
from notifier_client.sub_clients.templates import TemplatesAPI
from notifier_client.types import DispatchOut, PreviewResponse


class NotifierClient:
    """Async client for the notifier service.

    Every method, the sub-clients' included, raises a ``NotifierError`` when
    an answer came back that isn't a success it can use: any status outside
    2xx, or a ``MalformedResponse`` for a 2xx it can't parse. It raises
    ``RequestError`` when no usable response came back. ``RequestError`` is not
    a ``NotifierError``.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        retry_config: RetryConfig | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._retry_config = retry_config or RetryConfig()
        self._mask = (api_key[:3] + "***") if api_key else "***"
        self._http = httpx2.AsyncClient(
            base_url=self._base_url,
            headers={"X-API-Key": api_key},
            timeout=timeout,
            transport=RetryTransport(httpx2.AsyncHTTPTransport(), self._retry_config),
        )
        self.channels = ChannelsAPI(self)
        self.templates = TemplatesAPI(self)
        self.apprise = AppriseAPI(self)

    def __repr__(self) -> str:
        return f"NotifierClient(base_url={self._base_url!r}, api_key={self._mask!r})"

    async def __aenter__(self) -> NotifierClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- endpoints ---

    async def health(self) -> dict[str, Any]:
        """GET /health — liveness, plus which deployment answered.

        Carries ``database`` and ``environment`` since notifier#58: ``build``
        agrees across notifier's production and dev ports by design, so it can
        never tell them apart. Check ``environment`` when wiring up, before a
        key exists to get the authenticated version of the same answer.

        A plain mapping, not the typed ``HealthResponse``: this is the first
        call a consumer makes against an endpoint it is not yet sure of, and
        it should not fail on a field a newer server added. It does fail on
        anything that isn't a JSON object: a 3xx raises ``NotifierError``, and
        an HTML page or an empty body in a 2xx raises ``MalformedResponse``.
        """
        return await self._request("GET", "/health", expect=JSON_OBJECT, retry_safe=True)

    async def ready(self) -> dict[str, Any]:
        """GET /ready — DB connectivity, and the database actually connected.

        ``database`` here comes from ``current_database()``, where /health's
        is read from the server's configured URL. Mapping rather than typed
        model for the same reason as :meth:`health`.

        **Raises on a 503**, rather than returning the not-ready body: this
        method reports success or raises, like every other method here. The
        server documents that body as ``NotReadyResponse`` and the generated
        client parses it, so a caller that wants to *read* an unready
        server's answer rather than catch it should reach for
        ``notifier_client.generated.api.health.ready_ready_get``. Note the
        5xx is retried before it is raised, so a raised readiness failure
        means repeatedly not ready, not momentarily.
        """
        return await self._request("GET", "/ready", expect=JSON_OBJECT, retry_safe=True)

    async def dispatch(
        self,
        *,
        template_id: str | None = None,
        title_template: str | None = None,
        body_template: str | None = None,
        variables: dict[str, Any] | None = None,
        channel_ids: list[str],
        idempotency_key: str | _AutoIdempotencyKey | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> DispatchOut:
        """POST /api/v1/dispatch — render, validate, dispatch, log.

        Args:
            template_id: ID of a stored template. Either this or both
                ``title_template`` and ``body_template`` must be provided.
            title_template: Inline Jinja2 title template. Overrides the stored
                template's title when both are given.
            body_template: Inline Jinja2 body template. Same precedence as
                ``title_template``.
            variables: Variable bag for template rendering and JSON Schema
                validation (against the template's ``variables_schema``).
            channel_ids: Tenant-owned channel IDs to fan out to (required).
            idempotency_key: ``str`` for an explicit key, ``AUTO`` to generate a
                ULID, or ``None`` to omit. Auto-retry on transient failures only
                when this is non-None — without a key, retrying is unsafe and the
                SDK surfaces the first failure.
            metadata: Free-form consumer metadata stored alongside the dispatch.

        Returns:
            A ``DispatchOut`` (typed). ``.id``, ``.status``, ``.rendered_title``,
            ``.rendered_body``, ``.attempts`` are populated; ``.idempotency_key``
            echoes the request value (or is ``None`` if omitted).

        Raises:
            ValidationError: Server returned 422; ``.field_path`` and ``.section``
                identify the offending field.
            AuthError: 401 or 403.
            RateLimited: 429 after retries are exhausted.
            ServerError: 5xx after retries are exhausted.
            NotifierError: Any other 4xx (e.g. 404 for unknown channel/template),
                or a 3xx.
            MalformedResponse: A 2xx whose body isn't a ``DispatchOut``. Never
                retried: the dispatch may have landed.
            RequestError: No usable response came back (connection, timeout,
                undecodable body), after retries when ``idempotency_key`` is set.
        """
        resolved_key = resolve_idempotency_key(idempotency_key)
        body = DispatchRequest(
            channel_ids=channel_ids,
            template_id=template_id if template_id is not None else UNSET,
            title_template=title_template if title_template is not None else UNSET,
            body_template=body_template if body_template is not None else UNSET,
            variables=(
                DispatchRequestVariables.from_dict(variables) if variables is not None else UNSET
            ),
            metadata=DispatchRequestMetadata.from_dict(metadata) if metadata is not None else UNSET,
            idempotency_key=resolved_key if resolved_key is not None else UNSET,
        ).to_dict()
        return await self._request(
            "POST",
            "/api/v1/dispatch",
            json=body,
            expect=typed(DispatchOut),
            retry_safe=resolved_key is not None,
        )

    async def redeliver(self, dispatch_id: str) -> DispatchOut:
        """POST /api/v1/dispatch/{id}/redeliver — retry the failed channels.

        Resends the stored render to each channel whose latest attempt failed,
        as its next attempt under the same dispatch. Channels that succeeded
        are not sent again; a dispatch with none failed comes back unchanged.
        A channel's outcome is its highest-numbered entry in ``.attempts``.

        Never auto-retried: each call can spend an attempt against the
        server's per-channel cap, and a 5xx may follow a send that landed.

        Returns:
            The dispatch's ``DispatchOut``, every attempt included, oldest first.

        Raises:
            NotifierError: 404 for an unknown dispatch; 409 once every failed
                channel has reached the attempt cap —
                ``exc.response.json()["detail"]["channel_ids"]`` names them.
            AuthError: 401 or 403.
            ServerError: 5xx.
            MalformedResponse: A 2xx whose body isn't a ``DispatchOut``.
            RequestError: No usable response came back. Never retried.
        """
        return await self._request(
            "POST",
            f"/api/v1/dispatch/{segment(dispatch_id)}/redeliver",
            expect=typed(DispatchOut),
            retry_safe=False,
        )

    async def preview(
        self,
        *,
        title_template: str,
        body_template: str,
        variables: dict[str, Any],
        variables_schema: dict[str, Any] | None = None,
    ) -> PreviewResponse:
        """POST /api/v1/preview — stateless inline render; never dispatches.

        Returns a PreviewResponse with either ``.title`` + ``.body`` populated
        or ``.error`` + ``.error_section`` set when rendering/validation fails.
        Both paths return HTTP 200; check ``.error is None`` to distinguish.
        No exception is raised for rendering/validation failures.
        """
        body = PreviewRequest(
            title_template=title_template,
            body_template=body_template,
            variables=PreviewRequestVariables.from_dict(variables),
            variables_schema=(
                PreviewRequestVariablesSchemaType0.from_dict(variables_schema)
                if variables_schema is not None
                else UNSET
            ),
        ).to_dict()
        return await self._request(
            "POST",
            "/api/v1/preview",
            expect=typed(PreviewResponse),
            json=body,
            retry_safe=False,
        )

    # --- internals ---

    async def _request[T](
        self,
        method: str,
        path: str,
        *,
        expect: Expect[T],
        json: Any = None,
        retry_safe: bool,
    ) -> T:
        """Send a request; return its body as ``expect`` reads it, or raise.

        The one funnel: no other code in the SDK checks a status or parses a
        body (``tests/test_response_funnel.py`` holds every method to it).

        Any status outside 2xx raises its typed ``NotifierError``, a 3xx
        included. A 2xx whose body doesn't match ``expect`` (unparseable, the
        wrong shape, empty where a body is required, or present where none is)
        raises ``MalformedResponse``. Nothing is retried here: the transport
        has already retried, on status alone, before this sees the response.
        """
        extensions = {} if retry_safe else {"notifier_no_retry": True}
        response = await self._http.request(method, path, json=json, extensions=extensions)
        if not 200 <= response.status_code < 300:
            raise error_from_response(response)
        if expect.parse is None:
            if response.content:
                raise _malformed(response, f"unexpected response body, expected {expect.name}")
            return None  # type: ignore[return-value]  # Expect[None]
        if not response.content:
            raise _malformed(response, f"empty response body, expected {expect.name}")
        try:
            return expect.parse(response.json())
        # RecursionError: json.loads on deeply nested input. The exception's
        # type goes in the message, so a fault in the SDK's own parsing reads
        # as one; its text can quote the body, so it stays in __cause__.
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError) as exc:
            raise _malformed(
                response,
                f"malformed response body, expected {expect.name}",
                cause=type(exc).__name__,
            ) from exc


def _malformed(
    response: httpx2.Response, message: str, *, cause: str | None = None
) -> MalformedResponse:
    detail = f"HTTP {response.status_code}" + (f"; {cause}" if cause else "")
    return MalformedResponse(
        f"{message} ({detail})",
        status_code=response.status_code,
        response=response,
    )
