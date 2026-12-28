"""The patching-hosts knob resolves clean for this host (#113).

``.skills/patching-hosts`` tells the vendored skill what only the owner knows:
the windows, the callers' quiet ranges, the data stores, the health checks.
A malformed line is never skipped: it makes the host report-only, so a run
the owner planned is refused at the gate rather than at commit time. The
vendored reader is the only honest parse, so this runs it.

Every database the cluster holds must be captured, or excepted by a line whose
review date hasn't passed; the live check reads the cluster itself, with the
probe's rule, so a new database fails here rather than as a finding on the day
of a run. The nightly backup stands in for the dump (#245). And the health
checks must assert each port's own environment and database, never ``build``
(#58).

The reader lives in the submodule, which CI checks out uninitialized, so
these skip there; the cluster check runs on this host alone. An exception past
its date is a finding, so the suite goes red here then: review the line.
"""

import asyncio
import json
import math
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from tests.deploy.systemd_units import seconds, values

REPO_ROOT = Path(__file__).resolve().parents[2]
KNOB = REPO_ROOT / ".skills" / "patching-hosts"
#: Uninitialized in CI, which checks out without submodules.
READER = (
    REPO_ROOT
    / "skills-vendor"
    / "gregoryfoster-skills"
    / "skills"
    / "patching-hosts"
    / "scripts"
    / "read-knob.sh"
)
HOST = "notifier"
#: Each port, and the environment and database its /health names.
PORTS = {
    9000: ("production", "notifier"),
    9001: ("development", "notifier_dev"),
}
#: What the recovery point captures, and what the owner decided on 2026-12-23
#: may go unrecovered (#245).
CAPTURED = {"notifier"}
EXCEPTED = {"notifier_dev", "notifier_test"}
CLUSTER = "postgresql@16-main"
DEPLOY = REPO_ROOT / "deploy"
BACKUP_SERVICE = DEPLOY / "notifier-backup.service"
BACKUP_TIMER = DEPLOY / "notifier-backup.timer"
LIVE = "/srv/notifier/live"
#: Rendered by the skill's install-due.sh, so it isn't in deploy/.
PATCH_DUE_UNIT = Path("/etc/systemd/system/patching-hosts-due.service")


def _resolve(config: Path) -> dict:
    if not READER.exists():
        pytest.skip("skills submodule not initialized")
    if shutil.which("bash") is None:
        pytest.skip("bash not available")
    out = subprocess.run(
        ["bash", str(READER), "--config", str(config), "--host", HOST],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)


async def _cluster_databases(url: str) -> set[str]:
    """The databases the cluster holds, by the probe's rule: no templates, and
    ``postgres`` only while it holds a table of its own."""
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT datname FROM pg_database WHERE NOT datistemplate")
            )
            names = {r[0] for r in rows}
    finally:
        await engine.dispose()
    if "postgres" in names:
        engine = create_async_engine(make_url(url).set(database="postgres"))
        try:
            async with engine.connect() as conn:
                own = await conn.scalar(
                    text(
                        "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN "
                        "('pg_catalog', 'information_schema')"
                    )
                )
        finally:
            await engine.dispose()
        if not own:
            names.discard("postgres")
    return names


def _captured(knob: dict) -> set[str]:
    return {db for d in knob["datastore"] for db in d["databases"]}


def _excepted(knob: dict, kind: str) -> set[str]:
    """What the knob's unexpired ``<kind>:`` exceptions name."""
    return {
        e["what"].removeprefix(f"{kind}:")
        for e in knob["exception"]
        if e["what"].startswith(f"{kind}:") and not e["expired"]
    }


def _minutes(clock: str) -> int:
    hours, minutes = clock.split(":")
    return int(hours) * 60 + int(minutes)


@pytest.fixture(scope="module")
def knob() -> dict:
    return _resolve(KNOB)


def test_reader_flags_a_malformed_line(tmp_path: Path) -> None:
    """The control: without it, a reader that reports nothing passes below."""
    bad = tmp_path / "patching-hosts"
    bad.write_text(KNOB.read_text() + "window Tue 08:00-08:00\n")
    resolved = _resolve(bad)
    assert resolved["findings"]
    assert resolved["report_only"] is True


def test_knob_has_no_findings(knob: dict) -> None:
    assert knob["findings"] == []
    assert knob["report_only"] is False


def test_knob_is_a_scheduled_production_host(knob: dict) -> None:
    assert knob["class"]["value"] == "production"
    assert knob["posture"]["value"] == "scheduled"
    assert knob["window"]


def test_the_weekly_cadence_is_stated() -> None:
    """The owner's decision of 2026-12-26, written down rather than left to the
    skill's default. Read as text, so it holds in CI too."""
    lines = [line.split() for line in KNOB.read_text().splitlines()]
    assert [line[1:2] for line in lines if line[:1] == ["cadence"]] == [["weekly"]]


def test_a_missed_week_is_reported(knob: dict) -> None:
    """co-notifier-patch-due (CannObserv/status#233), with the skill's default
    key file and URL (#262)."""
    due = knob["patch_due"]
    assert due["monitor"] == "01MAX6454EGG4H2XX7C4SB3EFE"
    assert due["key_file"] == "/etc/patching-hosts/status-checkin.key"
    assert due["url"] == "http://status:9000/api/v1/monitors"


@pytest.mark.skipif(not PATCH_DUE_UNIT.exists(), reason="the patch-due check isn't installed here")
def test_the_installed_check_runs_the_live_release() -> None:
    """From a checkout, code that was never deployed would run as root, hourly
    (gregoryfoster/skills#882)."""
    [start] = values(PATCH_DUE_UNIT, "ExecStart", "Service")
    assert f"{LIVE}/skills-vendor/" in start
    assert f"--config {LIVE}/.skills/patching-hosts" in start
    assert "/home/" not in start


def test_every_database_is_captured_or_excepted(knob: dict) -> None:
    assert _captured(knob) == CAPTURED
    assert _excepted(knob, "database") == EXCEPTED


def test_an_expired_exception_covers_nothing(tmp_path: Path) -> None:
    """The control: a passed review date must not read as cover."""
    lapsed = tmp_path / "patching-hosts"
    lapsed.write_text(
        re.sub(
            r"^(exception database:\S+) \S+", r"\1 2026-01-01", KNOB.read_text(), flags=re.MULTILINE
        )
    )
    resolved = _resolve(lapsed)
    assert {e["what"] for e in resolved["exception"]} >= {f"database:{db}" for db in EXCEPTED}
    assert _excepted(resolved, "database") == set()


@pytest.mark.skipif(socket.gethostname() != HOST, reason=f"reads {HOST}'s live cluster")
def test_knob_names_every_database_the_cluster_holds(knob: dict) -> None:
    """The live cluster, not the constant above: CI's service database has
    other names, so this runs on this host alone."""
    live = asyncio.run(_cluster_databases(os.environ["TEST_DATABASE_URL"]))
    assert live == _captured(knob) | _excepted(knob, "database")


def test_the_nightly_backup_is_the_recovery_point(knob: dict) -> None:
    """Without the line, a run dumps ``notifier`` again and waits for the owner
    to copy it off. Its ``object=`` pattern is held to the job's real log line
    by ``tests/core/test_backup.py``, which runs in CI too."""
    (line,) = knob["backup"]
    assert line["unit"] == BACKUP_SERVICE.name
    assert line["datastores"] == [CLUSTER]
    assert line["object"]


def test_no_step_can_overlap_a_backup_run(knob: dict) -> None:
    """From the timer's first start to the unit's timeout after its last. A
    hung run's alert, near the end of that, is dispatched through this host."""
    (calendar,) = values(BACKUP_TIMER, "OnCalendar", "Timer")
    first = _minutes(re.search(r"(\d\d:\d\d):00 UTC$", calendar).group(1))
    slack = sum(
        int(values(BACKUP_TIMER, key, "Timer")[0].removesuffix("min"))
        for key in ("RandomizedDelaySec", "AccuracySec")
    )
    timeout = math.ceil(seconds(BACKUP_SERVICE, "TimeoutStartSec", "Service") / 60)
    last = first + slack + timeout
    assert any(
        q["weekday"] is None and _minutes(q["start"]) <= first and last <= _minutes(q["end"])
        for q in knob["quiet"]
    )


def test_every_timer_is_declared_a_restarter_or_not(knob: dict) -> None:
    """The probe can't follow a release's own interpreter, so each timer needs
    a line: ``restarter`` if its job starts or restarts a unit, and an
    exception for its service if not."""
    services = {t.name: values(t, "Unit", "Timer")[0] for t in DEPLOY.glob("*.timer")}
    assert BACKUP_TIMER.name in services
    restarters = {r["unit"] for r in knob["restarter"]}
    expected = {service for timer, service in services.items() if timer not in restarters}
    assert _excepted(knob, "not-restarter") == expected


def test_both_units_are_runbook_services(knob: dict) -> None:
    units = {s["unit"] for s in knob["service"]}
    assert units == {"notifier.service", "notifier-dev.service"}


@pytest.mark.parametrize("port", sorted(PORTS))
@pytest.mark.parametrize("path", ["/health", "/ready"])
def test_each_endpoint_asserts_its_own_environment(knob: dict, port: int, path: str) -> None:
    environment, database = PORTS[port]
    lines = [h["command"] for h in knob["health"] if f":{port}{path}" in h["command"]]
    assert len(lines) == 1
    assert "tailscale ip -4" in lines[0]
    assert f'.environment == "{environment}"' in lines[0]
    assert f'.database == "{database}"' in lines[0]
    assert "build" not in lines[0]


def test_tailscale_is_followed_and_held(knob: dict) -> None:
    assert {(o["origin"], o["policy"]) for o in knob["origin"]} == {("Tailscale", "follow")}
    assert "tailscale" in {h["step"] for h in knob["hold"]}


#: Apprise's public egress, by name. A tailscaled start that keeps no upstream
#: fails these while every tailnet check, and so /health, stays green (#190).
PUBLIC_NAMES = ("api.mailgun.net", "hooks.slack.com")


def test_a_health_check_resolves_public_egress(knob: dict) -> None:
    lines = [
        h["command"]
        for h in knob["health"]
        if h["command"].startswith("getent hosts ")
        and all(name in h["command"].split() for name in PUBLIC_NAMES)
    ]
    assert len(lines) == 1
