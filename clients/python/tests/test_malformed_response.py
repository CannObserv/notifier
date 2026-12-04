"""An intact response the SDK can't use is a ``NotifierError`` (#198).

Before 0.5.0 only a status ``>= 400`` was an error. A 3xx came back as a
success, and a 2xx the SDK couldn't parse escaped as whatever the parser raised.
Each row below is one response through the SDK's own transport, with retries
off. The first seven are the issue's table, measured on v0.4.1.
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
import pytest
import respx

import notifier_client
from notifier_client import (
    MalformedResponse,
    NotifierClient,
    NotifierError,
    RetryConfig,
    ServerError,
)

BASE = "https://t.local"
NO_RETRY = RetryConfig(max_attempts=1, backoff_base=0.0)
HTML = b"<html><body>Sign in to the network</body></html>"

Call = Callable[[NotifierClient], Awaitable[Any]]


def _health(c: NotifierClient) -> Awaitable[Any]:
    return c.health()


def _ready(c: NotifierClient) -> Awaitable[Any]:
    return c.ready()


def _dispatch(c: NotifierClient) -> Awaitable[Any]:
    return c.dispatch(title_template="t", body_template="b", channel_ids=["c"], idempotency_key="k")


def _channels_list(c: NotifierClient) -> Awaitable[Any]:
    return c.channels.list()


def _templates_list(c: NotifierClient) -> Awaitable[Any]:
    return c.templates.list()


def _list_plugins(c: NotifierClient) -> Awaitable[Any]:
    return c.apprise.list_plugins()


def _channels_delete(c: NotifierClient) -> Awaitable[Any]:
    return c.channels.delete("01HA")


def _templates_delete(c: NotifierClient) -> Awaitable[Any]:
    return c.templates.delete("01H")


def _channels_get(c: NotifierClient) -> Awaitable[Any]:
    return c.channels.get("01HA")


ROUTES: dict[Call, tuple[str, str]] = {
    _health: ("GET", "/health"),
    _ready: ("GET", "/ready"),
    _dispatch: ("POST", "/api/v1/dispatch"),
    _channels_list: ("GET", "/api/v1/channels"),
    _templates_list: ("GET", "/api/v1/templates"),
    _list_plugins: ("GET", "/api/v1/apprise/plugins"),
    _channels_delete: ("DELETE", "/api/v1/channels/01HA"),
    _templates_delete: ("DELETE", "/api/v1/templates/01H"),
    _channels_get: ("GET", "/api/v1/channels/01HA"),
}


def _html(status: int) -> httpx2.Response:
    return httpx2.Response(status, content=HTML, headers={"Content-Type": "text/html"})


def _empty(status: int) -> httpx2.Response:
    return httpx2.Response(status, content=b"")


def _json(status: int, body: Any) -> httpx2.Response:
    # Serialized here: httpx2.Response(json=None) sends no body, not ``null``.
    return httpx2.Response(
        status, content=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )


async def _raised(call: Call, response: httpx2.Response, *, retry=NO_RETRY) -> BaseException:
    method, path = ROUTES[call]
    with respx.mock:
        route = respx.route(method=method, url=BASE + path).mock(return_value=response)
        async with NotifierClient(base_url=BASE, api_key="nk_x", retry_config=retry) as c:
            with pytest.raises(NotifierError) as info:
                await call(c)
        assert route.call_count == 1, "an unusable answer is never retried"
    return info.value


# --- the issue's table, row by row -----------------------------------------


@pytest.mark.parametrize(
    "call", [_health, _channels_list, _dispatch], ids=["health", "channels.list", "dispatch"]
)
async def test_a_2xx_html_body_is_malformed_with_the_decode_error_as_cause(call):
    exc = await _raised(call, _html(200))
    assert type(exc) is MalformedResponse
    assert exc.status_code == 200
    assert isinstance(exc.response, httpx2.Response)
    assert isinstance(exc.__cause__, json.JSONDecodeError)


async def test_a_2xx_object_missing_dispatch_fields_is_malformed_with_the_key_error_as_cause():
    exc = await _raised(_dispatch, _json(200, {}))
    assert type(exc) is MalformedResponse
    assert exc.status_code == 200
    assert isinstance(exc.response, httpx2.Response)
    assert isinstance(exc.__cause__, KeyError)
    assert "DispatchOut" in str(exc)


@pytest.mark.parametrize(
    "call",
    [_health, _templates_delete, _dispatch],
    ids=["health", "templates.delete", "dispatch"],
)
async def test_a_3xx_is_an_error_and_not_a_success(call):
    exc = await _raised(call, _empty(302))
    assert type(exc) is NotifierError
    assert exc.status_code == 302
    assert isinstance(exc.response, httpx2.Response)
    assert exc.__cause__ is None
    assert str(exc) == "http 302"


# --- rows the brief adds ----------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [_html(200), _json(200, {"deleted": True})],
    ids=["html", "json"],
)
@pytest.mark.parametrize(
    "call", [_channels_delete, _templates_delete], ids=["channels", "templates"]
)
async def test_a_delete_answered_with_a_body_is_malformed(call, response):
    exc = await _raised(call, response)
    assert type(exc) is MalformedResponse
    assert exc.status_code == 200
    assert isinstance(exc.response, httpx2.Response)
    assert exc.__cause__ is None


@pytest.mark.parametrize("call", [_health, _ready], ids=["health", "ready"])
async def test_an_empty_2xx_where_a_body_is_required_is_malformed(call):
    exc = await _raised(call, _empty(200))
    assert type(exc) is MalformedResponse
    assert exc.status_code == 200
    assert exc.__cause__ is None
    assert "empty response body" in str(exc)


# --- the same funnel, every shape -------------------------------------------


@pytest.mark.parametrize(
    "call",
    [_templates_list, _list_plugins, _ready, _channels_get],
    ids=["templates.list", "apprise.list_plugins", "ready", "channels.get"],
)
async def test_every_method_maps_an_html_2xx_the_same_way(call):
    exc = await _raised(call, _html(200))
    assert type(exc) is MalformedResponse
    assert isinstance(exc.__cause__, json.JSONDecodeError)


@pytest.mark.parametrize(
    ("call", "body"),
    [
        (_health, ["not", "an", "object"]),
        (_channels_list, {"items": []}),
        (_templates_list, "a string"),
        (_list_plugins, None),
    ],
    ids=["health-list", "channels-object", "templates-string", "plugins-null"],
)
async def test_json_of_the_wrong_type_is_malformed_with_a_type_error_as_cause(call, body):
    exc = await _raised(call, _json(200, body))
    assert type(exc) is MalformedResponse
    assert isinstance(exc.__cause__, TypeError)


async def test_json_nested_past_the_recursion_limit_is_malformed():
    depth = 100_000
    response = httpx2.Response(200, content=b"[" * depth + b"]" * depth)
    exc = await _raised(_health, response)
    assert type(exc) is MalformedResponse
    assert isinstance(exc.__cause__, RecursionError)


async def test_the_message_names_the_parser_error_but_not_its_text():
    """Its type points at the fault; its text can quote the body, so it stays in __cause__."""
    exc = await _raised(_dispatch, _json(200, {}))
    assert str(exc) == "malformed response body, expected DispatchOut (HTTP 200; KeyError)"


async def test_a_list_item_of_the_wrong_shape_is_malformed():
    exc = await _raised(_channels_list, _json(200, [{"id": "01HA"}]))
    assert type(exc) is MalformedResponse
    assert isinstance(exc.__cause__, KeyError)


@pytest.mark.parametrize("status", [301, 303, 304, 307, 308])
async def test_every_3xx_is_a_plain_notifier_error(status):
    exc = await _raised(_channels_list, _empty(status))
    assert type(exc) is NotifierError
    assert exc.status_code == status


async def test_a_malformed_2xx_is_not_retried_even_with_retries_on():
    retry = RetryConfig(max_attempts=3, backoff_base=0.0)
    exc = await _raised(_dispatch, _html(200), retry=retry)
    assert type(exc) is MalformedResponse


# --- what still succeeds ----------------------------------------------------


@pytest.mark.parametrize(
    "call", [_channels_delete, _templates_delete], ids=["channels", "templates"]
)
@pytest.mark.parametrize("status", [200, 204])
async def test_an_empty_2xx_delete_still_returns_none(call, status):
    method, path = ROUTES[call]
    with respx.mock:
        respx.route(method=method, url=BASE + path).mock(return_value=_empty(status))
        async with NotifierClient(base_url=BASE, api_key="nk_x", retry_config=NO_RETRY) as c:
            assert await call(c) is None


async def test_health_still_returns_the_mapping_as_sent():
    body = {"status": "ok", "environment": "production", "extra": [1]}
    with respx.mock:
        respx.get(BASE + "/health").mock(return_value=_json(200, body))
        async with NotifierClient(base_url=BASE, api_key="nk_x", retry_config=NO_RETRY) as c:
            assert await c.health() == body


async def test_an_empty_2xx_list_is_an_empty_list():
    with respx.mock:
        respx.get(BASE + "/api/v1/channels").mock(return_value=_json(200, []))
        async with NotifierClient(base_url=BASE, api_key="nk_x", retry_config=NO_RETRY) as c:
            assert await c.channels.list() == []


# --- the class ---------------------------------------------------------------


def test_malformed_response_is_exported():
    assert "MalformedResponse" in notifier_client.__all__
    assert notifier_client.MalformedResponse is MalformedResponse


def test_malformed_response_is_a_notifier_error_and_nothing_else():
    """Its one base is ``NotifierError``: decided on #198's pre-build review.

    Not ``ValueError``: no consumer would match on it, and a base can be added
    later without breaking anyone but not removed. Not ``ServerError``: that
    promises a 5xx the transport retried, and this is a 2xx it never retries.
    """
    assert MalformedResponse.__bases__ == (NotifierError,)
    assert not issubclass(MalformedResponse, ServerError)
    assert not issubclass(MalformedResponse, ValueError)
    assert not issubclass(MalformedResponse, notifier_client.RequestError)
