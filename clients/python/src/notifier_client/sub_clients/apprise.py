"""``client.apprise.*`` — plugin catalog + URL assembly."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from notifier_client.expect import list_of, typed
from notifier_client.generated.models.assemble_request import AssembleRequest
from notifier_client.generated.models.assemble_request_tokens import AssembleRequestTokens
from notifier_client.generated.types import UNSET
from notifier_client.paths import segment
from notifier_client.types import AssembleResponse, PluginDetail, PluginListItem

if TYPE_CHECKING:
    from notifier_client.client import NotifierClient


class AppriseAPI:
    """Plugin catalog + URL assembly under ``/api/v1/apprise``."""

    def __init__(self, client: NotifierClient) -> None:
        self._client = client

    async def list_plugins(self) -> list[PluginListItem]:
        """GET /api/v1/apprise/plugins — plugin catalog."""
        return await self._client._request(
            "GET", "/api/v1/apprise/plugins", expect=list_of(PluginListItem), retry_safe=True
        )

    async def get_plugin(self, schema: str) -> PluginDetail:
        """GET /api/v1/apprise/plugins/{schema} — full plugin detail."""
        return await self._client._request(
            "GET",
            f"/api/v1/apprise/plugins/{segment(schema)}",
            expect=typed(PluginDetail),
            retry_safe=True,
        )

    async def assemble(
        self,
        schema: str,
        *,
        tokens: dict[str, Any],
        variant_index: int | None = None,
    ) -> AssembleResponse:
        """POST /api/v1/apprise/plugins/{schema}/assemble — build a URL from tokens.

        ``variant_index`` is omitted from the request body when ``None`` (server
        picks the default variant).
        """
        body = AssembleRequest(
            tokens=AssembleRequestTokens.from_dict(tokens),
            variant_index=variant_index if variant_index is not None else UNSET,
        ).to_dict()
        return await self._client._request(
            "POST",
            f"/api/v1/apprise/plugins/{segment(schema)}/assemble",
            expect=typed(AssembleResponse),
            json=body,
            retry_safe=False,
        )
