"""Per-request timing for ``/api/v1`` — when a request arrived, and where its time went (#200).

uvicorn writes its access line when the response starts, and skips it if the
client has already gone. A caller that timed out therefore left no line at
all, and nothing else recorded when its request arrived: on 2026-12-05 a
dispatch delivered in 1.3 s, its caller gave up at 8 s, and the logs could not
say where the other seconds went.

``RequestTiming`` closes that. It writes one INFO line when a request enters
and one when its response starts, the latter even when the client is gone:
the status, ``client_connected``, and the durations between the phase marks
the routes set on the request's ``RequestClock``. Root-level probes
(``/health``, ``/ready``) are left out; co-status polls them every 65 s.

The lines carry identifiers and timings only — never a key, a channel URL, a
recipient, a rendered title or body, variables, or a client address.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from ulid import ULID

from src.core.logging import get_logger

logger = get_logger(__name__)

#: The two messages, for anyone matching them in the journal.
RECEIVED = "request received"
COMPLETED = "request completed"

#: Where the clock lives in ``scope["state"]`` — read back as ``request.state``.
STATE_KEY = "request_clock"

TIMED_PREFIX = "/api/v1/"


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _ms(start: datetime, end: datetime) -> float:
    return round((end - start).total_seconds() * 1000, 3)


@dataclass
class RequestClock:
    """One request's arrival time, its phase marks, and the ids it touched.

    A mark names the phase that *ends* at that moment; each phase's duration
    runs from the previous mark (or arrival) to its own. Marks keep the order
    they were set in, which is the order the request went through them.
    """

    received_at: datetime
    request_id: str = field(default_factory=lambda: str(ULID()))
    marks: dict[str, datetime] = field(default_factory=dict)
    tenant_id: str | None = None
    dispatch_id: str | None = None
    replayed: bool = False

    def mark(self, phase: str, at: datetime | None = None) -> None:
        """End *phase* now, or at *at* — a time a row already recorded."""
        self.marks[phase] = at or datetime.now(UTC)

    def phases_ms(self) -> dict[str, float]:
        """Each phase's duration in milliseconds, in the order they ran."""
        durations: dict[str, float] = {}
        previous = self.received_at
        for phase, moment in self.marks.items():
            durations[phase] = _ms(previous, moment)
            previous = moment
        return durations


def clock_of(request: Request) -> RequestClock:
    """The request's clock, or a detached one when the middleware is absent.

    A route can then mark unconditionally: under a test app or a mount that
    skips ``RequestTiming``, its marks go nowhere instead of raising.
    """
    clock = getattr(request.state, STATE_KEY, None)
    if clock is None:
        clock = RequestClock(received_at=datetime.now(UTC))
        setattr(request.state, STATE_KEY, clock)
    return clock


async def _client_connected(scope: Scope, receive: Receive) -> bool:
    """Whether the client is still there, without waiting to find out.

    Starlette's ``is_disconnected`` reads ``receive`` under an already-cancelled
    scope: uvicorn hands back ``http.disconnect`` at once if the connection is
    gone, and otherwise the read is abandoned. The body is fully read by the
    time a response starts, so nothing the app needs is consumed.
    """
    return not await Request(scope, receive).is_disconnected()


class RequestTiming:
    """Pure ASGI middleware: log each ``/api/v1`` request's arrival and completion."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(TIMED_PREFIX):
            await self.app(scope, receive, send)
            return

        clock = RequestClock(received_at=datetime.now(UTC))
        scope.setdefault("state", {})[STATE_KEY] = clock
        base = {
            "request_id": clock.request_id,
            "method": scope["method"],
            "path": scope["path"],
            "received_at": _iso(clock.received_at),
        }
        logger.info(RECEIVED, extra=base)
        completed = False

        async def complete(status: int, connected: bool | None, **more: Any) -> None:
            nonlocal completed
            completed = True
            clock.mark("respond")
            phases = clock.phases_ms()
            logger.info(
                COMPLETED,
                extra={
                    **base,
                    "status": status,
                    "client_connected": connected,
                    "tenant_id": clock.tenant_id,
                    "dispatch_id": clock.dispatch_id,
                    "replayed": clock.replayed,
                    "phases_ms": phases,
                    "total_ms": _ms(clock.received_at, clock.marks["respond"]),
                    **more,
                },
            )

        async def timed_send(message: Message) -> None:
            if message["type"] == "http.response.start" and not completed:
                await complete(message["status"], await _client_connected(scope, receive))
            await send(message)

        try:
            await self.app(scope, receive, timed_send)
        except BaseException as exc:
            if not completed:
                await complete(500, None, error=type(exc).__name__)
            raise
