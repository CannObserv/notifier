"""Per-request timing lines for /api/v1 (#200).

A dispatch whose caller timed out left no trace of when it arrived: uvicorn
writes its access line only if the client is still connected when the
response starts, and nothing else marked the request's arrival. These lines
close that gap — one at entry, one when the response starts — and carry the
phase durations that say where the time went.
"""

import logging
import secrets

import pytest

from src.api.timing import COMPLETED, RECEIVED, RequestTiming
from src.core.logging import build_json_formatter

LOGGER = "src.api.timing"
HEADER = "X-API-Key"
DISPATCH_PHASES = ["auth", "lookup", "render", "channels", "row", "delivery", "commit", "respond"]


@pytest.fixture
def headers(api_key) -> dict[str, str]:
    raw_key, _ = api_key
    return {HEADER: raw_key}


@pytest.fixture
def channel_url(sink_server) -> str:
    return f"json://127.0.0.1:{sink_server.port}/ok"


@pytest.fixture
async def channel(client, headers, channel_url) -> str:
    response = await client.post(
        "/api/v1/channels",
        headers=headers,
        json={"name": f"c-{secrets.token_hex(4)}", "apprise_url": channel_url},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def timing_log(caplog) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger=LOGGER)
    return caplog


def _lines(caplog, message: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER and r.getMessage() == message]


def _dispatch_body(channel: str, **extra) -> dict:
    return {
        "title_template": "Title for {{ who }}",
        "body_template": "Body for {{ who }}",
        "variables": {"who": "sentinel-recipient-name"},
        "channel_ids": [channel],
        **extra,
    }


async def _dispatch(client, headers, channel, caplog, **extra):
    caplog.clear()
    response = await client.post(
        "/api/v1/dispatch", headers=headers, json=_dispatch_body(channel, **extra)
    )
    assert response.status_code == 202, response.text
    return response.json()


class TestDispatchLines:
    async def test_one_entry_and_one_completion_line_share_a_request_id(
        self, client, headers, channel, timing_log
    ):
        await _dispatch(client, headers, channel, timing_log)
        [received] = _lines(timing_log, RECEIVED)
        [completed] = _lines(timing_log, COMPLETED)
        assert received.request_id == completed.request_id
        assert received.method == completed.method == "POST"
        assert received.path == completed.path == "/api/v1/dispatch"
        assert completed.received_at == received.received_at

    async def test_completion_names_the_dispatch_tenant_status_and_connection(
        self, client, headers, channel, api_key, timing_log
    ):
        payload = await _dispatch(client, headers, channel, timing_log)
        [completed] = _lines(timing_log, COMPLETED)
        assert completed.dispatch_id == payload["id"]
        assert completed.tenant_id == str(api_key[1].tenant_id)
        assert completed.status == 202
        assert completed.client_connected is True
        assert completed.replayed is False

    async def test_completion_carries_every_phase_in_order(
        self, client, headers, channel, timing_log
    ):
        await _dispatch(client, headers, channel, timing_log)
        [completed] = _lines(timing_log, COMPLETED)
        assert list(completed.phases_ms) == DISPATCH_PHASES
        assert all(ms >= 0 for ms in completed.phases_ms.values())
        assert completed.total_ms == pytest.approx(sum(completed.phases_ms.values()), abs=0.01)

    async def test_a_replay_says_so_and_has_no_delivery_phases(
        self, client, headers, channel, timing_log
    ):
        key = f"k-{secrets.token_hex(4)}"
        first = await _dispatch(client, headers, channel, timing_log, idempotency_key=key)
        await _dispatch(client, headers, channel, timing_log, idempotency_key=key)
        [completed] = _lines(timing_log, COMPLETED)
        assert completed.replayed is True
        assert completed.dispatch_id == first["id"]
        assert list(completed.phases_ms) == ["auth", "lookup", "respond"]

    async def test_no_line_carries_a_key_url_recipient_or_rendered_text(
        self, client, headers, channel, sink_server, timing_log
    ):
        await _dispatch(client, headers, channel, timing_log)
        formatter = build_json_formatter()
        text = "\n".join(formatter.format(r) for r in timing_log.records if r.name == LOGGER)
        assert text  # the lines exist, so their absence below means something
        for secret in (
            headers[HEADER],
            "json://",
            f"127.0.0.1:{sink_server.port}",
            "sentinel-recipient-name",
            "Title for",
            "Body for",
            "127.0.0.1",
        ):
            assert secret not in text, secret

    async def test_a_4xx_still_completes_with_its_status(self, client, headers, timing_log):
        timing_log.clear()
        response = await client.post(
            "/api/v1/dispatch",
            headers=headers,
            json=_dispatch_body("01" + "0" * 24),
        )
        assert response.status_code == 404
        [completed] = _lines(timing_log, COMPLETED)
        assert completed.status == 404
        assert completed.dispatch_id is None

    async def test_redelivery_names_its_dispatch(self, client, headers, channel, timing_log):
        payload = await _dispatch(client, headers, channel, timing_log)
        timing_log.clear()
        response = await client.post(f"/api/v1/dispatch/{payload['id']}/redeliver", headers=headers)
        assert response.status_code == 202, response.text
        [completed] = _lines(timing_log, COMPLETED)
        assert completed.dispatch_id == payload["id"]
        assert list(completed.phases_ms) == ["auth", "lookup", "delivery", "commit", "respond"]


class TestScope:
    async def test_other_v1_routes_are_timed_too(self, client, headers, timing_log):
        timing_log.clear()
        response = await client.get("/api/v1/channels", headers=headers)
        assert response.status_code == 200
        assert len(_lines(timing_log, RECEIVED)) == 1
        [completed] = _lines(timing_log, COMPLETED)
        assert completed.status == 200
        assert list(completed.phases_ms) == ["respond"]

    async def test_root_probes_are_not_logged(self, client, timing_log):
        """co-status probes /health every 65 s: a line apiece would bury the rest."""
        timing_log.clear()
        await client.get("/health")
        assert _lines(timing_log, RECEIVED) == []
        assert _lines(timing_log, COMPLETED) == []


def _scope() -> dict:
    return {"type": "http", "method": "POST", "path": "/api/v1/dispatch", "headers": []}


class TestMiddleware:
    async def test_a_client_gone_before_the_response_reads_as_disconnected(self, timing_log):
        """The 09:36Z case: the access line vanishes, this one says why."""

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 202, "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        await RequestTiming(app)(_scope(), receive, send)
        [completed] = _lines(timing_log, COMPLETED)
        assert completed.client_connected is False
        assert completed.status == 202

    async def test_an_app_that_raises_still_completes_as_500(self, timing_log):
        async def app(scope, receive, send):
            raise RuntimeError("boom")

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            pass

        with pytest.raises(RuntimeError):
            await RequestTiming(app)(_scope(), receive, send)
        [completed] = _lines(timing_log, COMPLETED)
        assert completed.status == 500
        assert completed.error == "RuntimeError"

    async def test_non_http_scopes_pass_through_untouched(self, timing_log):
        seen = []

        async def app(scope, receive, send):
            seen.append(scope["type"])

        await RequestTiming(app)({"type": "lifespan"}, None, None)
        assert seen == ["lifespan"]
        assert _lines(timing_log, RECEIVED) == []
