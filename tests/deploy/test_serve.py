"""Tests for scripts/serve.sh — the production launch, run from a release (#223).

The unit starts it as ``/bin/sh -c 'exec "$(pwd -P)/scripts/serve.sh"'`` from
/srv/notifier/live, a link into releases/<sha12>. What must hold:

- uvicorn is the release's own venv entry point, by the release's physical
  path, never through the link: Python takes sys.prefix from the path it was
  started by, so a process still draining after the switch would import the
  next release's packages (gregoryfoster/skills#649). The entry point's
  shebang names the release's interpreter, so the path is the whole of it.
- nothing runs uv: a release is root's and read-only, and no start syncs.
- it still resolves the tailnet address and binds it, in one process (#43).

Run on a copy of the script in a fake release with a recording venv, so the
test needs no tailnet, no database and no real server.
"""

import os
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVE = REPO_ROOT / "scripts" / "serve.sh"
UNIT_EXEC = 'exec "$(pwd -P)/scripts/serve.sh"'  # the unit's, with systemd's $$ as $


def fake_release(tmp_path: Path) -> tuple[Path, Path]:
    """releases/r1 with the launch scripts and a venv whose uvicorn reports itself."""
    release = tmp_path / "releases" / "r1"
    (release / "scripts").mkdir(parents=True)
    for name in ("serve.sh", "tailnet_bind.sh"):
        shutil.copy2(REPO_ROOT / "scripts" / name, release / "scripts" / name)
    venv_bin = release / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    uvicorn = venv_bin / "uvicorn"
    uvicorn.write_text('#!/usr/bin/env bash\necho "argv0=$0"\necho "cwd=$(pwd -P)"\necho "$*"\n')
    uvicorn.chmod(0o755)
    live = tmp_path / "live"
    live.symlink_to(release)
    return release, live


def run(cwd: Path, argv: list[str], tmp_path: Path) -> subprocess.CompletedProcess:
    # A uv that fails loudly: the script must never reach for it.
    trap = tmp_path / "trap"
    trap.mkdir()
    (trap / "uv").write_text("#!/usr/bin/env bash\necho UV-RAN >&2\nexit 99\n")
    (trap / "uv").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{trap}:{os.environ['PATH']}",
        # CI has no tailnet; test_systemd_unit.py asserts no unit or env file sets this.
        "NOTIFIER_BIND_HOST": "100.64.1.2",
    }
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=30)


def test_the_unit_line_execs_the_releases_own_uvicorn(tmp_path):
    release, live = fake_release(tmp_path)
    result = run(live, ["/bin/sh", "-c", UNIT_EXEC], tmp_path)
    assert result.returncode == 0, result.stderr
    assert f"argv0={release / '.venv' / 'bin' / 'uvicorn'}" in result.stdout
    assert f"cwd={release}" in result.stdout
    assert "UV-RAN" not in result.stderr


def test_started_through_the_link_it_still_execs_the_release(tmp_path):
    """A hand start by the link's path resolves the release too (cd -P)."""
    release, live = fake_release(tmp_path)
    result = run(tmp_path, [str(live / "scripts" / "serve.sh")], tmp_path)
    assert result.returncode == 0, result.stderr
    assert f"argv0={release / '.venv' / 'bin' / 'uvicorn'}" in result.stdout
    assert str(live) not in result.stdout


def test_it_binds_the_resolved_tailnet_address_on_9000(tmp_path):
    _, live = fake_release(tmp_path)
    args = run(live, ["/bin/sh", "-c", UNIT_EXEC], tmp_path).stdout.splitlines()[-1]
    assert "--host 100.64.1.2" in args
    assert "--port 9000" in args
    assert "--log-config src/core/log_config.json" in args
    assert "0.0.0.0" not in args


def test_it_never_runs_uv():
    code = [line for line in SERVE.read_text().splitlines() if not line.lstrip().startswith("#")]
    assert not any("uv run" in line or line.strip().startswith("uv ") for line in code)
