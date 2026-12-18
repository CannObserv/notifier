"""Drift tests for deploy/notifier.service.

The production opt-in flag must live in the unit itself. Anything placed in an
env file is inherited by every process that loads that file, which re-opens
the hole for exactly the hand-run servers the guard targets. This unit loads
/etc/notifier/.env alone since #154; scripts/load_env.sh loads it and the repo
.env for every shell, and for notifier-dev.service through dev_server.sh.

Since #223 the unit runs the live release, /srv/notifier/live, never the
checkout. The core's own invariants for every unit (no /home, no uv, a
target for a working directory, a start limit in [Unit], no python through
the link) are tests/deploy/test_deploy_units.py's; these are notifier's.
"""

from pathlib import Path

import pytest

from src.core import db_safety
from tests.deploy.systemd_units import (
    REPO_ROOT,
    directives,
    seconds,
    tailnet_wait_seconds,
    values,
)

UNIT = REPO_ROOT / "deploy" / "notifier.service"
DEV_UNIT = REPO_ROOT / "deploy" / "notifier-dev.service"
SERVE = REPO_ROOT / "scripts" / "serve.sh"
# Every env file a unit, or the dev server's loader, reads on this host.
ENV_FILES = [Path("/etc/notifier/.env"), Path("/etc/notifier/dev.env"), REPO_ROOT / ".env"]
ENV_IDS = ["etc", "etc-dev", "repo"]
# The script the release resolves, exec'd by the path WorkingDirectory= resolved
# to: `pwd -P` is releases/<sha12>, never the live link, so a process still
# draining after the switch keeps its own release (gregoryfoster/skills#649).
RESOLVED = """/bin/sh -c 'exec "$$(pwd -P)/scripts/{}"'"""


def test_unit_sets_the_production_opt_in_flag():
    body = UNIT.read_text()
    assert f"Environment={db_safety.ALLOW_PROD_ENV_VAR}=1" in body


def test_unit_loads_only_the_system_env_file():
    """Production reads /etc/notifier/.env alone: never the repo .env (#154).

    The repo .env is the developer's file: PATs and an API key the service has
    no use for, and any dev-only value in it would override production config.
    The git build-id file went with the checkout (#223): the build is REVISION.
    """
    assert values(UNIT, "EnvironmentFile") == ["/etc/notifier/.env"]


@pytest.mark.parametrize("env_file", ENV_FILES, ids=ENV_IDS)
def test_opt_in_flag_is_not_in_any_env_file_on_the_unit_load_path(env_file):
    """VM-local check. Skips loudly off-VM rather than passing vacuously."""
    if not env_file.exists():
        pytest.skip(f"{env_file} not present on this machine")
    assert db_safety.ALLOW_PROD_ENV_VAR not in env_file.read_text(), (
        f"{env_file} is loaded by a unit or scripts/load_env.sh and would leak "
        f"the opt-in to every process that loads it"
    )


def test_unit_runs_the_live_release():
    """#223: a unit's target is its working directory, and no unit runs a checkout."""
    assert values(UNIT, "WorkingDirectory") == ["/srv/notifier/live"]
    assert "/home/" not in directives(UNIT)


def test_unit_launches_through_the_guarded_script_in_its_release():
    """ExecStart is the launch script, not a uvicorn line, and not through the link.

    The dev unit has made the first argument since #24: a second uvicorn
    spelling is a second code path that drifts out from under the guards. #43
    gives the production unit the same reason. It must resolve this host's
    tailnet address before binding, and systemd reads ``EnvironmentFile=``
    *before* ``ExecStartPre`` runs — so no ExecStartPre can hand the address
    to ExecStart. Resolving and binding have to happen in one process.
    """
    assert values(UNIT, "ExecStart") == [RESOLVED.format("serve.sh")]
    assert "uvicorn" not in directives(UNIT)


def test_unit_stamps_no_build_from_git():
    """#223: the build is the release's REVISION, read by src.core.revision.

    The git stamp read whatever the checkout held at the restart; a release
    has no .git to read, and nothing to stamp before it starts.
    """
    assert values(UNIT, "ExecStartPre") == []
    assert "git" not in directives(UNIT)
    assert "BUILD_ID" not in directives(UNIT)


def test_unit_journals_under_its_own_name():
    """Started through sh, systemd would name every journal line "sh"."""
    assert values(UNIT, "SyslogIdentifier") == ["%N"]


def test_serve_script_still_serves_port_9000():
    assert "--port 9000" in SERVE.read_text()


def test_serve_script_binds_the_tailnet_address_only():
    """#43 D3 — never 0.0.0.0, which exe.dev's proxy would republish on :9000."""
    body = SERVE.read_text()
    assert "tailnet_bind.sh" in body
    assert "0.0.0.0" not in body


def test_unit_orders_after_tailscaled():
    """Necessary but not sufficient — After= does not wait for an address.

    The wait itself lives in tailnet_bind.sh; this only stops the unit from
    racing tailscaled's *start*, which is the cheap half of observo#473.
    """
    after = values(UNIT, "After", "Unit")
    assert after, "unit declares no ordering at all"
    assert any("tailscaled.service" in line for line in after)


def test_unit_bounds_its_restart_loop_in_unit():
    """Ten starts, in [Unit], the one section systemd reads them from (#644).

    The cohort's floor is 10 starts in 300 s (gregoryfoster/skills#644). The
    burst is that; the interval is not, because each start here can wait out
    the full tailnet bound before failing (see the next test), and 300 s
    counts fewer than five such starts: the limit would never trip.
    """
    assert seconds(UNIT, "StartLimitBurst", "Unit") == 10
    assert seconds(UNIT, "StartLimitIntervalSec", "Unit") == 900
    assert values(UNIT, "StartLimitBurst", "Service") == []
    assert values(UNIT, "StartLimitIntervalSec", "Service") == []
    assert seconds(UNIT, "RestartSec") == 5


def test_unit_start_limit_can_trip_on_its_slowest_crash_loop():
    """The limit must be able to count every start of a loop, tailnet wait and all.

    Under ``Restart=always`` (#143) every exit systemd did not ask for is
    another start, and every start counts against the burst. The slowest loop
    is a start that waits the full tailnet bound before failing. If even that
    one fits inside the interval, every faster loop does too.
    """
    burst = seconds(UNIT, "StartLimitBurst", "Unit")
    worst = burst * (tailnet_wait_seconds() + seconds(UNIT, "RestartSec"))
    assert worst <= seconds(UNIT, "StartLimitIntervalSec", "Unit"), (
        f"{burst} slow failures take {worst}s, longer than the window that counts "
        "them — the limit never trips and a broken unit retries forever"
    )


def test_unit_restarts_on_any_exit_systemd_did_not_ask_for():
    """#143: any exit systemd did not ask for restarts, earlyoom's SIGTERM included.

    ``SuccessExitStatus=143`` went with ``uv run`` (#223). uv reported a
    SIGTERM'd uvicorn as exit 143; uvicorn exec'd from the venv dies *of* the
    signal, which systemd already counts clean when it sent it [measured,
    uvicorn 0.56: returncode -15]. Kept, it would only hide an exit 143 that
    systemd did not cause.
    """
    assert values(UNIT, "Restart") == ["always"]
    assert values(UNIT, "SuccessExitStatus") == []


def test_unit_bounds_the_drain_a_deploy_waits_for():
    """The deploy's restart waits out TimeoutStopSec=, not systemd's 90 s default."""
    assert seconds(UNIT, "TimeoutStopSec") == 30


BIND_OVERRIDE = "NOTIFIER_BIND_HOST"


def test_bind_override_is_not_baked_into_either_unit():
    """The override is for tests and diagnosis, never for a deployment.

    Same rule as NOTIFIER_ALLOW_PROD_DB one file over: a unit or env file that
    carried this would move the bind off the tailnet permanently and silently,
    undoing #43 D3 while every health check stayed green.
    """
    for unit in (UNIT, DEV_UNIT):
        assert BIND_OVERRIDE not in directives(unit), f"{unit.name} pins the bind override"


@pytest.mark.parametrize("env_file", ENV_FILES, ids=ENV_IDS)
def test_bind_override_is_not_in_any_env_file_on_the_unit_load_path(env_file):
    """VM-local check. Skips loudly off-VM rather than passing vacuously."""
    if not env_file.exists():
        pytest.skip(f"{env_file} not present on this machine")
    assert BIND_OVERRIDE not in env_file.read_text()


TAILNET_WAIT = "NOTIFIER_TAILNET_WAIT_SECONDS"


def test_tailnet_wait_is_not_overridden_by_either_unit():
    """Both units' start-limit arithmetic reads tailnet_bind.sh's *default* wait (#143).

    A unit that set its own would move the slowest loop past the interval
    that counts it, and every arithmetic test would stay green.
    """
    for unit in (UNIT, DEV_UNIT):
        assert TAILNET_WAIT not in directives(unit), f"{unit.name} overrides the tailnet wait"


@pytest.mark.parametrize("env_file", ENV_FILES, ids=ENV_IDS)
def test_tailnet_wait_is_not_in_any_env_file_on_the_unit_load_path(env_file):
    """VM-local check. Skips loudly off-VM rather than passing vacuously.

    notifier.service reads /etc/notifier/.env through EnvironmentFile=;
    notifier-dev.service reads /etc/notifier/dev.env so, and /etc/notifier/.env
    through load_env.sh in dev_server.sh, which also reads the repo .env.
    """
    if not env_file.exists():
        pytest.skip(f"{env_file} not present on this machine")
    assert TAILNET_WAIT not in env_file.read_text()
