"""The release deploy's contract, held in this repo (deploying-releases, #372).

Copied in by deploying-releases' fresh mode; the repo owns it after. It reads
PROJECT from scripts/deploy_hooks.sh, so it needs no editing.

- scripts/deploy.sh is the installed core, unedited: its sha256 marker matches.
  A change belongs in scripts/deploy_hooks.sh, or upstream.
- scripts/deploy_hooks.sh parses, sets PROJECT, and defines no function but the
  six hooks (a helper of its own is a hook's inner function, or a name the core
  may one day take).
- ci.yml's job names are CI_JOBS exactly (#223): the core refuses a run missing
  one as "<name> (not in the run)", and a job outside CI_JOBS goes unread.
  Ported from init-project-fastapi's test-ci-workflow.py, whose other rules
  this repo departs from as ci.yml's header records (#228). Here, not only in
  the harness, because CI checks out no submodule: this is CI's own check of
  the core's reading.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import tomllib
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
CORE = REPO / "scripts" / "deploy.sh"
HOOKS = REPO / "scripts" / "deploy_hooks.sh"
WORKFLOWS = REPO / ".github" / "workflows"
MARK_SHA = "# deploying-releases-core-sha256: "
HOOK_NAMES = {
    "build_extra",
    "post_build_check",
    "pre_switch_check",
    "migrate",
    "verify",
    "post_verify",
}


def sourced(expression: str) -> str:
    """What bash prints after sourcing the hooks file."""
    result = subprocess.run(
        ["bash", "-c", f'source "$1"; {expression}', "_", str(HOOKS)],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def test_the_core_is_unedited():
    text = CORE.read_text()
    match = re.search(rf"^{re.escape(MARK_SHA)}(\w+)$", text, flags=re.M)
    assert match, "scripts/deploy.sh has no deploying-releases marker: run install.sh"
    zeroed = text.replace(match.group(0), MARK_SHA + "0" * 64, 1)
    assert hashlib.sha256(zeroed.encode()).hexdigest() == match.group(1), (
        "scripts/deploy.sh was edited by hand. Put the change in scripts/deploy_hooks.sh "
        "(or raise it on gregoryfoster/skills), then reinstall the core with install.sh"
    )


def test_the_core_is_executable():
    assert CORE.stat().st_mode & 0o111


def test_the_hooks_parse_and_name_the_project():
    project = sourced('printf %s "$PROJECT"')
    assert re.fullmatch(r"[a-z][a-z0-9-]*", project), (
        f"PROJECT={project!r} is not a unit prefix (lowercase, digits, hyphens)"
    )


def test_the_hooks_define_only_the_six_hooks():
    defined = set(sourced("declare -F | awk '{print $3}'").split())
    assert defined <= HOOK_NAMES, f"not hooks: {sorted(defined - HOOK_NAMES)}"


def test_ci_jobs_are_the_workflows_jobs():
    """CI_JOBS names every job of CI_WORKFLOW, merge-check included (#228, #223).

    GitHub Actions exports CI=true: unset, or a hooks file without CI= reads it.
    """
    script = (
        'unset CI CI_WORKFLOW CI_JOBS; source "$1"; '
        'printf "%s\\n" "${CI:-github}" "${CI_WORKFLOW:-ci.yml}" "${CI_JOBS[@]}"'
    )
    ci, workflow, *ci_jobs = subprocess.run(
        ["bash", "-c", script, "_", str(HOOKS)], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert ci == "github"
    jobs = yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"]
    names = sorted(job.get("name", job_id) for job_id, job in jobs.items())
    assert sorted(ci_jobs) == names, f"CI_JOBS {sorted(ci_jobs)}, {workflow}'s jobs {names}"


def test_the_drift_timer_is_enabled_only_once_a_monitor_exists():
    """ENABLE_NEW names notifier-drift.timer exactly when the table names a monitor.

    Without one the check journals and sends nothing, so enabling it buys
    nothing; with one, a deploy that adds the timer must start it, or the
    monitor reads missing (deploying-releases' drift.md; #223 step 9).
    """
    table = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["deploying-releases"]
    enabled = sourced('printf "%s\\n" "${ENABLE_NEW[@]}"').split()
    assert ("notifier-drift.timer" in enabled) == bool(table["drift"].get("monitor"))
