"""This repo's deploy hooks, run through its installed core (deploying-releases, #640).

Written once by deploying-releases' ``install.sh --harness``; the repo owns it
after. ``deploy_harness.py`` beside it is the installed harness, never edited
here: it builds a throwaway origin, checkout, deploy root and host from this
repo's own tree, with stubs for systemd, sudo, uv and GitHub, and runs
``scripts/deploy.sh`` there with these hooks.

notifier's hooks (#223, docs/plans/2026-12-18-releases-design.md):

- ``build_extra``: the patching-hosts skill's files, at the commit the release
  pins, since ``git archive`` leaves a submodule out and the patch-due check
  runs from the live release (#262);
- ``post_build_check``: one Alembic head, or nothing is switched;
- ``migrate``: per target, from the release, with that target's DSN and only
  live's production opt-in; upgrade when behind, skip when current or ahead,
  refuse otherwise; the DSN never in a process's argv;
- ``verify``: each API's /health names the build and its environment, and its
  /ready reaches the database; the drift check has no check (2).

And the gate this repo's CI shapes: a merge commit whose push run skipped
``test`` and ``migrations`` on a tree a pull request's run tested deploys
(#163, #228). CI checks out no submodule, so this, not the vendored core's
own suite, is CI's check of the core reading notifier's runs.

Two fakes stand in for the host, both registered in the ``harness`` fixture
by ``h.stub``, since the harness's own answer one field: the release venv's
``python`` (src.core.schema_state, alembic, the probe), and ``curl`` for the
two APIs, which answers as src/api/routes/health.py does and hands GitHub's
URLs to the harness's own stub. Each logs to, and is steered by, files at
paths written into it: ``migrate`` scrubs the environment a ``FAKE_*``
variable would ride in.

Linux only, as the core is: elsewhere these skip, loudly, and
``GNUBIN_REQUIRED=1`` makes that a failure (set it in a Linux CI job).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import tomllib
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
HARNESS = HERE / "deploy_harness.py"
MARK_SHA = "# deploying-releases-harness-sha256: "
TAILNET = "100.64.1.2"
PROD_URL = "postgresql+asyncpg://notifier:prodsecret@localhost/notifier"
DEV_URL = "postgresql+asyncpg://notifier:devsecret@localhost/notifier_dev"
VENDOR = "skills-vendor/gregoryfoster-skills"
SKILL = f"{VENDOR}/skills/patching-hosts"


def _load():
    """By path, so no package layout under tests/ is assumed."""
    spec = importlib.util.spec_from_file_location("deploy_harness", HARNESS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy_harness = _load()

FAKE_PYTHON = r"""#!/usr/bin/env bash
# The release venv's interpreter. Logs argv and, apart, the two names migrate sets.
ctl="{ctl}"
{{ printf 'argv'; printf ' %q' "$@"; printf '\n'; }} >> "$ctl/python.log"
# The migrate hook's two calls; the core's own (the probe, compileall) are not its.
# A token is logged as present or not, never its value.
case " $* " in
  *" --head "*) ;;  # post_build_check's, from the core's environment
  *" -m src.core.schema_state "* | *" -m alembic "*)
    printf 'env %s %s DATABASE_URL=%s OPT_IN=%s TOKEN=%s\n' "$PWD" "${{3:-$2}}" \
      "${{DATABASE_URL:-}}" "${{NOTIFIER_ALLOW_PROD_DB:-}}" "${{GH_TOKEN:+set}}" \
      >> "$ctl/python.log" ;;
esac
while [[ "$1" == -I || "$1" == -B ]]; do shift; done
case "$1 ${{2:-}}" in
  "-m compileall") exit 0 ;;
  "-m src.core.schema_state")
    if [[ "${{3:-}}" == --head ]]; then
      [[ -f "$ctl/two-heads" ]] && {{ echo "schema_state: expected one Alembic head" >&2; exit 2; }}
      echo onehead; exit 0
    fi
    exit "$(cat "$ctl/schema-rc" 2>/dev/null || echo 0)" ;;
  "-m alembic") exit "$(cat "$ctl/alembic-rc" 2>/dev/null || echo 0)" ;;
esac
[[ "$1" == -c ]] && {{ cat REVISION 2>/dev/null || echo dev; }}
exit 0
"""

FAKE_CURL = r"""#!/usr/bin/env bash
# The two APIs as src/api/routes/health.py answers; GitHub to the harness's stub.
ctl="{ctl}"
url="${{@: -1}}"
case "$url" in
  http://{tailnet}:9000/* | http://{tailnet}:9001/*) ;;
  *) exec "{harness_curl}" "$@" ;;
esac
echo "curl $url" >> "$FAKE_LOG"
[[ -z "${{FAKE_HEALTH_DOWN:-}}" ]] || exit 7
rest="${{url#http://{tailnet}:}}"
port="${{rest%%/*}}" path="/${{rest#*/}}"
case "$port" in
  9000) unit=notifier.service env=production ;;
  9001) unit=notifier-dev.service env=development ;;
esac
[[ "$(cat "$FAKE_STATE/$unit.active" 2>/dev/null)" == active ]] || exit 7
wd="$(sed -n 's/^WorkingDirectory=-\{{0,1\}}//p' "$FAKE_UNIT_DIR/$unit" | tail -n 1)"
build="$(cd -P "$wd" 2>/dev/null && cat REVISION 2>/dev/null)" || build=""
# Per build, so a switch back lands on one that answers.
[[ "$(cat "$ctl/wrong-env-$unit" 2>/dev/null)" == "$build" ]] && env=production
case "$path" in
  /health)
    jq -nc --arg b "${{build:-dev}}" --arg e "$env" \
      '{{status: "ok", build: $b, database: "x", environment: $e}}' ;;
  /ready)
    [[ "$(cat "$ctl/db-down" 2>/dev/null)" == "$build" ]] && exit 22
    jq -nc --arg e "$env" '{{status: "ready", db: true, database: "x", environment: $e}}' ;;
  *) exit 22 ;;
esac
"""


def _commit(clone: Path, message: str) -> str:
    git = deploy_harness.git
    who = ["-c", "user.email=harness@example.com", "-c", "user.name=harness"]
    git(clone, *who, "commit", "-q", "-m", message)
    return git(clone, "rev-parse", "HEAD")


def _vendor_commit(h, patch_due: str) -> str:
    """A commit of the vendored skills repo, whose patch-due.sh says *patch_due*."""
    files = {
        "skills/patching-hosts/scripts/patch-due.sh": patch_due,
        "skills/patching-hosts/assets/due/patching-hosts-due.service.tmpl": "[Service]\n",
        "skills/another-skill/SKILL.md": "not deployed\n",
    }
    for rel, body in files.items():
        path = h.vendor / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    deploy_harness.git(h.vendor, "add", "-A")
    return _commit(h.vendor, "harness: skills")


def _pin(h, commit: str) -> str:
    """Main moves the submodule pin to *commit*, and the checkout pulls it."""
    git = deploy_harness.git
    git(h.checkout, "update-index", "--add", "--cacheinfo", f"160000,{commit},{VENDOR}")
    sha = _commit(h.checkout, "harness: the skills pin")
    git(h.checkout, "push", "-q", "origin", "main")
    h.main.append(sha)
    return sha


@pytest.fixture
def harness(tmp_path):
    h = deploy_harness.Harness(REPO, tmp_path)
    # The harness leaves submodules out; the checkout's own is a repo at the pin.
    h.vendor = h.checkout / VENDOR
    h.vendor.mkdir(parents=True)
    deploy_harness.git(h.vendor, "init", "-q", "-b", "main")
    _pin(h, _vendor_commit(h, "first\n"))
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    h.ctl = ctl
    # The host's /etc/notifier, beside UNIT_DIR, as the operator writes it.
    etc = h.host / "etc" / "notifier"
    etc.mkdir(parents=True)
    (etc / ".env").write_text(f"DATABASE_URL={PROD_URL}\nNOTIFIER_SECRET_KEY=unused\n")
    (etc / "dev.env").write_text(f"DEV_DATABASE_URL={DEV_URL}\n")
    h.etc = etc
    h.stub("fake-python", FAKE_PYTHON.format(ctl=ctl))
    (h.stubs / "curl").rename(h.stubs / "curl-harness")
    h.stub(
        "curl",
        FAKE_CURL.format(ctl=ctl, tailnet=TAILNET, harness_curl=h.stubs / "curl-harness"),
    )
    yield h
    h.cleanup()


def deploy(h, *args: str, **fake: str):
    """The core's run, with the tailnet address verify resolves (CI has no tailnet)."""
    return h.deploy(*args, NOTIFIER_BIND_HOST=TAILNET, **fake)


def python_calls(h) -> list[str]:
    log = h.ctl / "python.log"
    return log.read_text().splitlines() if log.exists() else []


def migrations(h) -> list[str]:
    """The migrate hook's calls, with the environment each one saw."""
    return [c for c in python_calls(h) if c.startswith("env ")]


def long_running(h) -> list[str]:
    """The enabled services the core restarts: not a template, not a oneshot."""
    return [
        name
        for name in h.enabled()
        if name.endswith(".service")
        and "@" not in name
        and "Type=oneshot" not in (h.installed(name) or "").splitlines()
    ]


def targets(h) -> list[str | None]:
    return [h.target(t) for t in ("dev", "live")]


def test_the_harness_is_unedited():
    text = HARNESS.read_text()
    match = re.search(rf"^{re.escape(MARK_SHA)}(\w+)$", text, flags=re.M)
    assert match, "deploy_harness.py has no marker: run install.sh --harness"
    zeroed = text.replace(match.group(0), MARK_SHA + "0" * 64, 1)
    assert hashlib.sha256(zeroed.encode()).hexdigest() == match.group(1), (
        "tests/deploy/deploy_harness.py was edited by hand: raise the change on "
        "gregoryfoster/skills, then install.sh --harness"
    )


def test_a_deploy_of_main_verifies(harness):
    result = deploy(harness)
    assert result.returncode == 0, result.stdout + result.stderr
    build = harness.build(harness.main[-1])
    assert targets(harness) == [f"releases/{build}", f"releases/{build}"]
    for port in (9000, 9001):
        assert f"curl http://{TAILNET}:{port}/health" in harness.calls()
        assert f"curl http://{TAILNET}:{port}/ready" in harness.calls()


def test_a_service_that_dies_on_the_new_build_switches_back(harness):
    if not long_running(harness):
        pytest.skip("no enabled long-running service: nothing restarts to die")
    assert deploy(harness).returncode == 0
    before = targets(harness)
    sha = harness.push()
    result = deploy(harness, FAKE_DIES_ON=harness.build(sha))
    assert result.returncode == 1, result.stdout + result.stderr
    assert targets(harness) == before


def test_a_build_never_proved_is_restarted_and_proved_by_the_next_deploy(harness):
    """live can name a build its service doesn't run: --no-restart here, an
    interrupted deploy on the host. The next plain deploy restarts and proves it,
    and the mark the drift check alerts on goes (#267)."""
    marks = [harness.root / f"{t}.unproved" for t in ("live", "dev")]
    first = harness.build(harness.main[-1])
    assert deploy(harness).returncode == 0
    assert not any(m.is_symlink() for m in marks), "a verified deploy leaves no mark"

    build = harness.build(harness.push())
    assert deploy(harness, "--no-restart").returncode == 0
    assert [m.readlink().name for m in marks] == [first, first], "the last build proved"

    harness.reset_log()
    result = deploy(harness)
    assert result.returncode == 0, result.stdout + result.stderr
    assert targets(harness) == [f"releases/{build}"] * 2
    restarted = {c.split()[-1] for c in harness.calls() if "systemctl restart" in c}
    assert restarted == {"notifier.service", "notifier-dev.service"}
    assert not any(m.is_symlink() for m in marks)


def test_a_release_carries_the_patching_skill_and_the_knob(harness):
    """The installed check runs both through /srv/notifier/live (#262)."""
    assert deploy(harness).returncode == 0
    release = harness.release(harness.main[-1])
    assert (release / SKILL / "scripts" / "patch-due.sh").read_text() == "first\n"
    assert (release / SKILL / "assets" / "due" / "patching-hosts-due.service.tmpl").is_file()
    assert (release / ".skills" / "patching-hosts").is_file()
    assert [p.name for p in (release / VENDOR / "skills").iterdir()] == ["patching-hosts"]


def test_the_skill_is_the_releases_pin_not_the_checkouts_head(harness):
    """A checkout can sit on another skills commit; what was merged is what runs."""
    _vendor_commit(harness, "never merged\n")
    result = deploy(harness)
    assert result.returncode == 0, result.stdout + result.stderr
    release = harness.release(harness.main[-1])
    assert (release / SKILL / "scripts" / "patch-due.sh").read_text() == "first\n"


def test_a_pin_the_checkout_does_not_have_refuses_the_build(harness):
    assert deploy(harness).returncode == 0
    before = targets(harness)
    _pin(harness, "1" * 40)
    result = deploy(harness)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "git submodule update --init" in result.stderr
    assert "build_extra failed" in result.stderr
    assert targets(harness) == before


def test_the_drift_check_counts_what_the_patch_due_check_runs():
    """A merged skill or knob change that waits undeployed must alert too."""
    table = tomllib.loads((REPO / "pyproject.toml").read_text())
    counted = table["tool"]["deploying-releases"]["drift"]["runtime_paths"]
    # GitHub names a submodule's bump by its directory.
    assert {VENDOR, ".skills/patching-hosts"} <= set(counted)


def test_each_target_migrates_its_own_database_and_only_live_opts_in(harness):
    assert deploy(harness).returncode == 0
    release = harness.root / "releases" / harness.build(harness.main[-1])
    # dev first, then live; schema_state only: the fake says current.
    assert migrations(harness) == [
        f"env {release} src.core.schema_state DATABASE_URL={DEV_URL} OPT_IN= TOKEN=",
        f"env {release} src.core.schema_state DATABASE_URL={PROD_URL} OPT_IN=1 TOKEN=",
    ]


def test_the_url_comes_from_the_file_never_the_deploy_users_shell(harness):
    """`. scripts/load_env.sh` leaves production's DATABASE_URL in every shell."""
    result = deploy(
        harness,
        DATABASE_URL="postgresql+asyncpg://u@h/from_the_shell",
        DEV_DATABASE_URL="postgresql+asyncpg://u@h/from_the_shell_dev",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any("from_the_shell" in c for c in migrations(harness))


def test_a_database_behind_is_upgraded_from_the_release(harness):
    (harness.ctl / "schema-rc").write_text("3")
    result = deploy(harness)
    assert result.returncode == 0, result.stdout + result.stderr
    upgrades = [c for c in python_calls(harness) if c == "argv -I -m alembic upgrade head"]
    assert len(upgrades) == 2, python_calls(harness)
    assert "schema behind" in result.stderr


def test_a_failed_upgrade_switches_nothing(harness):
    (harness.ctl / "schema-rc").write_text("3")
    (harness.ctl / "alembic-rc").write_text("1")
    result = deploy(harness)
    assert result.returncode == 1
    assert "migrate failed for dev" in result.stderr
    assert targets(harness) == [None, None]


def test_a_schema_state_error_switches_nothing(harness):
    """A refused URL, or a database that will not answer: exit 2, never a guess."""
    assert deploy(harness).returncode == 0
    before = targets(harness)
    harness.push()
    (harness.ctl / "schema-rc").write_text("2")
    result = deploy(harness)
    assert result.returncode == 1
    assert "schema_state exited 2" in result.stderr
    assert targets(harness) == before


def test_a_missing_dev_env_file_refuses_before_any_switch(harness):
    (harness.etc / "dev.env").unlink()
    result = deploy(harness)
    assert result.returncode == 1
    assert "dev.env is missing" in result.stderr
    assert targets(harness) == [None, None]


def test_an_env_file_without_the_url_refuses(harness):
    (harness.etc / ".env").write_text("NOTIFIER_SECRET_KEY=unused\n")
    result = deploy(harness)
    assert result.returncode == 1
    assert "no DATABASE_URL in" in result.stderr


def test_the_dsn_never_reaches_a_command_line(harness):
    """/proc/<pid>/cmdline is any local user's to read; the environment is not."""
    (harness.ctl / "schema-rc").write_text("3")
    assert deploy(harness).returncode == 0
    argv = [c for c in python_calls(harness) if c.startswith("argv")]
    for secret in ("prodsecret", "devsecret"):
        assert not any(secret in c for c in argv + harness.calls()), secret


def test_migrate_hands_python_nothing_from_the_deploy_users_shell(harness):
    """The scrubbed subshell: a token in the deploy user's shell stays there (#158)."""
    assert deploy(harness, GH_TOKEN="planted").returncode == 0
    assert migrations(harness)
    assert not any("TOKEN=set" in c for c in migrations(harness))


def test_two_alembic_heads_refuse_the_build(harness):
    (harness.ctl / "two-heads").touch()
    result = deploy(harness)
    assert result.returncode == 1
    assert "post_build_check failed" in result.stderr
    assert targets(harness) == [None, None]


def test_a_dev_endpoint_answering_as_production_switches_back(harness):
    """The dev unit on the production database is the failure #22 began with."""
    assert deploy(harness).returncode == 0
    before = targets(harness)
    sha = harness.push()
    (harness.ctl / "wrong-env-notifier-dev.service").write_text(harness.build(sha))
    result = deploy(harness)
    assert result.returncode == 1, result.stdout + result.stderr
    assert 'environment == "development"' in result.stderr
    assert targets(harness) == before


def test_a_release_that_cannot_reach_its_database_switches_back(harness):
    assert deploy(harness).returncode == 0
    before = targets(harness)
    sha = harness.push()
    (harness.ctl / "db-down").write_text(harness.build(sha))
    result = deploy(harness)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "/ready did not answer" in result.stderr
    assert targets(harness) == before


def test_the_drift_check_is_installed_and_never_verified(harness):
    """Its exit is GitHub's state, not the build's: verify answers 2 for it."""
    assert deploy(harness).returncode == 0
    assert harness.installed("notifier-drift.service")
    assert harness.installed("notifier-drift.timer")
    assert not any("notifier-drift" in c and "/health" in c for c in harness.calls())


def _merge_on_main(h) -> tuple[str, str, str]:
    """A pull request's head merged into main with --no-ff: (merge, head, tree)."""
    git = deploy_harness.git
    merger = h.tmp / "merger"
    git(h.tmp, "clone", "-q", str(h.origin), str(merger))
    who = ["-c", "user.email=harness@example.com", "-c", "user.name=harness"]
    git(merger, "switch", "-q", "-c", "feature")
    (merger / ".harness-feature").write_text("feature\n")
    git(merger, "add", "-A")
    git(merger, *who, "commit", "-q", "-m", "harness: feature")
    head = git(merger, "rev-parse", "HEAD")
    git(merger, "switch", "-q", "main")
    git(merger, *who, "merge", "-q", "--no-ff", "-m", "harness: merge", "feature")
    git(merger, "push", "-q", "origin", "main")
    merge = git(merger, "rev-parse", "HEAD")
    git(h.checkout, "fetch", "-q", "origin")
    h.main.append(merge)
    return merge, head, git(merger, "rev-parse", "HEAD^{tree}")


def _tested_tree_answers(h, merge: str, head: str, stated_tree: str) -> None:
    """ci.yml's shapes (#163, #228): a push run merge-check passed and skipped the
    rest of, and the pull request's run, every job green, stating its tree."""
    h.ci_answers(
        [
            {
                "id": 1,
                "head_sha": merge,
                "event": "push",
                "head_branch": "main",
                "status": "completed",
                "conclusion": "success",
                "created_at": "2026-12-18T00:00:00Z",
                "html_url": "https://github.test/runs/1",
            }
        ],
        [
            {
                "id": 2,
                "head_sha": head,
                "event": "pull_request",
                "head_branch": "feature",
                "head_repository": {"full_name": "CannObserv/notifier"},
                "status": "completed",
                "conclusion": "success",
                "created_at": "2026-12-17T23:00:00Z",
                "html_url": "https://github.test/runs/2",
            }
        ],
    )
    push_jobs = [
        {"name": "merge-check", "status": "completed", "conclusion": "success"},
        {"name": "test", "status": "completed", "conclusion": "skipped"},
        {"name": "migrations", "status": "completed", "conclusion": "skipped"},
    ]
    pr_jobs = [
        {
            "name": "merge-check",
            "status": "completed",
            "conclusion": "success",
            "steps": [{"name": f"tested tree {stated_tree}"}],
        },
        {"name": "test", "status": "completed", "conclusion": "success"},
        {"name": "migrations", "status": "completed", "conclusion": "success"},
    ]
    ci = h.fake / "ci"
    (ci / "jobs-1.json").write_text(json.dumps({"jobs": push_jobs}))
    (ci / "jobs-2.json").write_text(json.dumps({"jobs": pr_jobs}))


def test_a_merge_commit_skipped_on_a_tested_tree_deploys(harness):
    """The merges #163 skips: test and migrations skipped, the PR run's tree proven."""
    merge, head, tree = _merge_on_main(harness)
    _tested_tree_answers(harness, merge, head, tree)
    result = deploy(harness)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "merge-check skipped" in result.stderr and "tested by" in result.stderr
    assert harness.target("live") == f"releases/{harness.build(merge)}"


def test_a_merge_commit_skipped_on_another_tree_is_refused(harness):
    merge, head, _ = _merge_on_main(harness)
    _tested_tree_answers(harness, merge, head, "0" * 40)
    result = deploy(harness)
    assert result.returncode == 1
    assert "no passing pull_request run tested its tree" in result.stderr
    assert targets(harness) == [None, None]
