import httpx2
import pytest

import notifier_client
from notifier_client import NotifierClient, RetryConfig
from notifier_client.errors import (
    AuthError,
    NotifierError,
    RateLimited,
    ServerError,
    ValidationError,
    error_from_response,
)


def _resp(status: int, json_body: dict | None = None) -> httpx2.Response:
    return httpx2.Response(status_code=status, json=json_body or {})


def test_auth_error_for_401():
    err = error_from_response(_resp(401, {"detail": "invalid api key"}))
    assert isinstance(err, AuthError)
    assert isinstance(err, NotifierError)
    assert err.status_code == 401


def test_auth_error_for_403():
    assert isinstance(error_from_response(_resp(403)), AuthError)


def test_validation_error_parses_field_path():
    err = error_from_response(
        _resp(422, {"detail": {"section": "variables", "path": "strain", "message": "required"}})
    )
    assert isinstance(err, ValidationError)
    assert err.field_path == "strain"
    assert err.section == "variables"
    assert "required" in str(err)


def test_validation_error_handles_pydantic_style_detail():
    # FastAPI default 422 shape: detail is a list of {loc, msg, type}
    detail = [{"loc": ["body", "channel_ids"], "msg": "field required", "type": "missing"}]
    err = error_from_response(_resp(422, {"detail": detail}))
    assert isinstance(err, ValidationError)
    assert err.field_path == "body.channel_ids"


def test_rate_limited_carries_retry_after():
    resp = httpx2.Response(
        status_code=429, headers={"Retry-After": "30"}, json={"detail": "slow down"}
    )
    err = error_from_response(resp)
    assert isinstance(err, RateLimited)
    assert err.retry_after_seconds == 30


def test_server_error_for_5xx():
    assert isinstance(error_from_response(_resp(500)), ServerError)
    assert isinstance(error_from_response(_resp(503)), ServerError)


def test_generic_notifier_error_for_other_4xx():
    err = error_from_response(_resp(404, {"detail": "not found"}))
    assert isinstance(err, NotifierError)
    assert err.status_code == 404


@pytest.mark.asyncio
async def test_a_raised_error_carries_the_httpx2_response(httpx2_wire):
    """``NotifierError.response`` is the response the SDK received — httpx2's (#141)."""
    httpx2_wire.response = httpx2.Response(401, json={"detail": "bad key"})
    async with NotifierClient(
        base_url="http://127.0.0.1:9", api_key="nk_x", retry_config=RetryConfig(max_attempts=1)
    ) as c:
        with pytest.raises(AuthError) as exc:
            await c.health()
    assert isinstance(exc.value.response, httpx2.Response)
    assert exc.value.response.status_code == 401


def test_request_error_is_httpx2s_own_class():
    """An alias, so every ``except httpx2.…`` a consumer has still matches (#179).

    A class of the SDK's own would have to be raised in place of httpx2's, and
    an ``except httpx2.HTTPError`` or ``except httpx2.TransportError`` written
    for 0.4.0 would stop catching without a word.
    """
    assert notifier_client.RequestError is httpx2.RequestError


class _Garbled(httpx2.AsyncByteStream):
    async def __aiter__(self):
        yield b"not gzip"


async def test_an_undecodable_body_is_a_request_error_and_not_a_transport_error(monkeypatch):
    """Why the export is ``RequestError`` and not ``TransportError`` (#179).

    The body is decoded as the client reads it, above the retry transport, so
    the failure is neither retried nor a ``TransportError``.
    """
    calls = []

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(200, headers={"Content-Encoding": "gzip"}, stream=_Garbled())

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", handle)
    async with NotifierClient(base_url="http://t.local", api_key="nk_x") as c:
        with pytest.raises(notifier_client.RequestError) as caught:
            await c.health()
    assert isinstance(caught.value, httpx2.DecodingError)
    assert not isinstance(caught.value, httpx2.TransportError)
    assert len(calls) == 1
