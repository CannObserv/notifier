"""alembic/env.py refuses a production database in online mode (#233).

Each case runs alembic as a subprocess, the way the ``migrate`` hook does
(``python -I -m alembic``), against a URL on port 1 of loopback, where nothing
listens. No database is needed, and the outcome tells the cases apart:

* refused by the guard — ``ProductionDatabaseError``, no connection attempted;
* past the guard — the connection itself is refused;
* offline (``--sql``) — SQL on stdout, no guard, no connection.

Lives at ``tests/`` top level, not ``tests/alembic/``: a ``tests.alembic``
package can shadow the real ``alembic`` under some import modes.
"""

import configparser
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.core.db_safety import ALLOW_PROD_ENV_VAR, database_name, is_non_production

REPO = Path(__file__).resolve().parents[1]
PASSWORD = "s3cr3t-233"
CLOSED = f"postgresql+asyncpg://u:{PASSWORD}@127.0.0.1:1"
PRODUCTION_URL = f"{CLOSED}/notifier"

#: asyncpg's wording when the port refuses: present only past the guard.
CONNECT_REFUSED = "Connect call failed"
REFUSAL = "ProductionDatabaseError"

#: Connecting commands an operator hand-runs. ``revision --autogenerate``
#: connects too: it diffs the models against the live schema.
CONNECTING = [
    ["current"],
    ["upgrade", "head"],
    ["downgrade", "-1"],
    ["check"],
    ["revision", "--autogenerate", "-m", "guard-probe"],
]


def run_alembic(*args: str, url: str | None, opt_in: bool = False) -> subprocess.CompletedProcess:
    """Run alembic from the repo root in a scrubbed environment."""
    env = {name: os.environ[name] for name in ("PATH", "HOME", "LANG") if name in os.environ}
    if url is not None:
        env["DATABASE_URL"] = url
    if opt_in:
        env[ALLOW_PROD_ENV_VAR] = "1"
    return subprocess.run(
        [sys.executable, "-I", "-m", "alembic", *args],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def output(result: subprocess.CompletedProcess) -> str:
    """Both streams: a credential must reach neither."""
    return result.stdout + result.stderr


def versions() -> set[str]:
    """Migration files on disk, so a probe that got through leaves no trace."""
    return {p.name for p in (REPO / "alembic" / "versions").glob("*.py")}


@pytest.mark.parametrize("command", CONNECTING, ids=" ".join)
def test_production_url_without_opt_in_is_refused(command):
    before = versions()
    result = run_alembic(*command, url=PRODUCTION_URL)
    text = output(result)
    assert result.returncode != 0
    assert REFUSAL in text
    assert "'notifier'" in text
    assert CONNECT_REFUSED not in text, "the guard fired after a connection attempt"
    assert PASSWORD not in text
    assert versions() == before


def test_refusal_points_at_the_deploy_and_the_dev_recipe():
    """The guard's stock advice (the opt-in "in the systemd unit") is wrong
    for a migration; env.py's own message, chained above it, says what to do."""
    text = output(run_alembic("current", url=PRODUCTION_URL))
    assert "scripts/deploy.sh" in text
    assert 'DATABASE_URL="$DEV_DATABASE_URL"' in text


def test_empty_url_is_refused_without_calling_it_production():
    """``DATABASE_URL="$DEV_DATABASE_URL"`` with the dev name unset gives an
    empty URL: refused, since the guard fails closed, but for the reason the
    guard gives — env.py's message must not claim it named production."""
    result = run_alembic("current", url="")
    text = output(result)
    assert result.returncode != 0
    assert REFUSAL in text
    assert "no scheme" in text
    assert "will not open production" not in text
    assert "DEV_DATABASE_URL" in text
    assert CONNECT_REFUSED not in text


def test_production_url_with_opt_in_gets_past_the_guard():
    result = run_alembic("current", url=PRODUCTION_URL, opt_in=True)
    text = output(result)
    assert result.returncode != 0
    assert REFUSAL not in text
    assert CONNECT_REFUSED in text
    assert PASSWORD not in text


@pytest.mark.parametrize("name", ["notifier_dev", "notifier_test"])
def test_non_production_url_gets_past_the_guard_without_opt_in(name):
    result = run_alembic("current", url=f"{CLOSED}/{name}")
    text = output(result)
    assert REFUSAL not in text
    assert CONNECT_REFUSED in text
    assert PASSWORD not in text


def test_offline_mode_is_unguarded():
    """``--sql`` opens nothing, so a production name needs no opt-in."""
    result = run_alembic("upgrade", "head", "--sql", url=PRODUCTION_URL)
    assert result.returncode == 0, result.stderr
    assert "alembic_version" in result.stdout
    assert REFUSAL not in output(result)
    assert PASSWORD not in output(result)


def test_the_ini_fallback_names_production():
    """With ``DATABASE_URL`` unset, env.py falls back to alembic.ini, whose
    ``sqlalchemy.url`` names production's database — so the fallback is one
    more path the guard must cover, tested below."""
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(REPO / "alembic.ini")
    assert not is_non_production(database_name(ini["alembic"]["sqlalchemy.url"]))


def test_unset_url_falls_back_to_the_ini_and_is_refused(tmp_path):
    """Run against a copy of alembic.ini on the closed port: the real one
    points at this host's Postgres, which a regressed guard would reach."""
    text = (REPO / "alembic.ini").read_text()
    real_url = configparser.ConfigParser(interpolation=None)
    real_url.read_string(text)
    copy = text.replace(real_url["alembic"]["sqlalchemy.url"], PRODUCTION_URL).replace(
        "%(here)s/alembic", str(REPO / "alembic")
    )
    assert PRODUCTION_URL in copy and str(REPO / "alembic") in copy
    (tmp_path / "alembic.ini").write_text(copy)

    result = run_alembic("-c", str(tmp_path / "alembic.ini"), "current", url=None)
    text = output(result)
    assert result.returncode != 0
    assert REFUSAL in text
    assert CONNECT_REFUSED not in text
    assert PASSWORD not in text
