"""One check-in to a co-status monitor, for the nightly backup (#245).

Notifier runs no monitors (#83). This is the other direction: a job on this
host telling co-status how it went, as ``scripts/deploy_drift.py`` does.

co-status's contract: ``POST /api/v1/monitors/{id}/checkin`` with ``status``
(``ok`` or ``alert``), ``variables`` for the monitor's templates and, on an
alert, ``metadata.fault``, under an ``X-API-Key``; answered 202. A template
variable missing is a 422 that records nothing.

**One attempt, never a loop:** the next run is the retry, and the monitor's
grace absorbs one missed check-in. A failure raises :class:`CheckinFailed`,
which names co-status's answer and never the key.

Standard library only, as the drift check is: ``httpx`` is on its way out
(#195).
"""

import http.client
import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal

#: The ``LoadCredential=`` name the drift and backup units give the key: the
#: ``co-notifier`` tenant's one key, whichever monitor it checks in to.
CREDENTIAL_NAME = "status-checkin-key"
STATUS_URL_ENV = "NOTIFIER_STATUS_URL"
DEFAULT_STATUS_URL = "http://status:9000"
#: A ULID: the id lands in a URL path, so nothing else may.
MONITOR_ID_PATTERN = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
TIMEOUT_SECONDS = 10.0
#: One token of printable ASCII, as co-status mints. Anything else is a bad
#: paste, refused before a header error can quote it.
_KEY = re.compile(r"[\x21-\x7e]+")


class CheckinFailed(Exception):
    """co-status did not take the check-in: its answer, or why there was none."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer, not an instruction: urllib would follow it as a
    GET carrying every header, the key's included."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


_opener = urllib.request.build_opener(_NoRedirects)


def read_key(directory: Path | None) -> str:
    """The key credential under *directory*, stripped; ``""`` when there is none.

    Absent, empty and the unit's lone-newline ``SetCredential=`` fallback all
    read as ``""``. Outside a unit there is no directory at all.
    """
    if directory is None:
        return ""
    try:
        return (directory / CREDENTIAL_NAME).read_text().strip()
    except FileNotFoundError:
        return ""


def post_checkin(
    base_url: str,
    monitor_id: str,
    key: str,
    status: Literal["ok", "alert"],
    variables: dict[str, str],
    *,
    metadata: dict[str, str] | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> int:
    """Check in once; return co-status's code (202), or raise :class:`CheckinFailed`."""
    if not _KEY.fullmatch(key):
        raise CheckinFailed(
            f"the {CREDENTIAL_NAME} credential is not one token of printable ASCII; reinstall it"
        )
    body: dict[str, object] = {"status": status, "variables": variables}
    if metadata:
        body["metadata"] = metadata
    try:
        request = urllib.request.Request(
            f"{base_url.rstrip('/')}/api/v1/monitors/{monitor_id}/checkin",
            data=json.dumps(body).encode(),
            headers={"X-API-Key": key, "Content-Type": "application/json"},
            method="POST",
        )
        with _opener.open(request, timeout=timeout) as response:
            code, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        with exc:
            code, raw = exc.code, exc.read()
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # By type and urllib's own text, which names the reason, never a header.
        raise CheckinFailed(f"{type(exc).__name__}: {exc}") from None
    if code != 202:
        raise CheckinFailed(f"{code} {_detail(raw)}".strip())
    return code


def _detail(raw: bytes) -> str:
    """co-status's own reason, or nothing for an answer of another shape."""
    try:
        detail = json.loads(raw).get("detail", "")
    except (ValueError, AttributeError):
        return ""
    return detail if isinstance(detail, str) else str(detail)
