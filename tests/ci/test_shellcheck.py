"""Tests for ``scripts/shellcheck.sh``, the one shell-lint entry point (#246).

The pre-commit hook, CI's ``migrations`` job and ``reviewing-code`` all call
it, so what it selects is what gets linted everywhere. Two ways it could go
quiet are asserted here, since a run that lints nothing looks like a clean one:
a script it never selects, and an exclusion that outlived its file.

Behaviour is tested in throwaway repos, each with its own copy of the script,
since it lints the repo it sits in. Their index holds exactly what the test
says, and the copy is not in it. ``UV_PROJECT`` points ``uv run`` back at this repo's locked
shellcheck. CI's step is asserted in ``test_workflows.py``, beside ruff's.
"""

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "shellcheck.sh"
PRE_COMMIT = REPO_ROOT / ".pre-commit-config.yaml"
CLEAN = '#!/usr/bin/env bash\necho "$1"\n'
PLANTED = "#!/usr/bin/env bash\nrm $1\n"  # SC2086: unquoted expansion


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=repo, check=True, capture_output=True, text=True
    ).stdout


def _lint(root: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run ``root``'s own copy of the script, from ``root`` unless told otherwise."""
    return subprocess.run(
        ("bash", str(root / "scripts" / SCRIPT.name), *args),
        cwd=cwd or root,
        env=os.environ | {"UV_PROJECT": str(REPO_ROOT)},
        capture_output=True,
        text=True,
    )


def _stage(repo: Path, path: str, text: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    _git(repo, "add", path)


def _excluded() -> list[str]:
    """The paths in the script's EXCLUDED array."""
    array = re.search(r"^EXCLUDED=\(\n(.*?)^\)", SCRIPT.read_text(), re.M | re.S)
    assert array, f"no EXCLUDED array in {SCRIPT.name}"
    return shlex.split(array[1], comments=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts")
    _git(root, "init", "-q")
    _stage(root, "clean.sh", CLEAN)
    return root


def test_this_tree_is_clean():
    result = _lint(REPO_ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_finding_in_a_new_script_fails(repo):
    """No list to add it to: a script is linted from the commit that stages it."""
    _stage(repo, "tools/new.sh", PLANTED)
    result = _lint(repo)
    assert result.returncode == 1, result.stderr
    assert "SC2086" in result.stdout


def test_the_whole_tree_is_linted_from_a_subdirectory(repo):
    _stage(repo, "new.sh", PLANTED)
    (repo / "sub").mkdir()
    assert _lint(repo, cwd=repo / "sub").returncode == 1


def test_another_repos_directory_does_not_redirect_it(repo, tmp_path):
    """Run from inside a submodule, it must not report on that repo instead."""
    _stage(repo, "new.sh", PLANTED)
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    _stage(other, "clean.sh", CLEAN)
    assert _lint(repo, cwd=other).returncode == 1


def test_a_vendored_copy_is_skipped(repo):
    _stage(repo, "scripts/deploy.sh", PLANTED)
    result = _lint(repo)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_symlink_is_skipped(repo):
    """Every link here points into skills-vendor/ and dangles in CI, where
    shellcheck exits 2 on it."""
    os.symlink("../skills-vendor/absent/hook.sh", repo / "hook.sh")
    _git(repo, "add", "hook.sh")
    result = _lint(repo)
    assert result.returncode == 0, result.stdout + result.stderr


def test_an_rc_file_disables_nothing(repo):
    """A suppression belongs on its line, and a developer's ~/.shellcheckrc
    must not make a local run pass what CI refuses."""
    _stage(repo, "new.sh", PLANTED)
    _stage(repo, ".shellcheckrc", "disable=SC2086\n")
    assert _lint(repo).returncode == 1


def test_an_empty_selection_fails(repo):
    _git(repo, "rm", "-q", "--cached", "clean.sh")
    result = _lint(repo)
    assert result.returncode == 2
    assert "nothing to lint" in result.stderr


def test_an_unknown_argument_is_refused(repo):
    """A path given by hand would otherwise be ignored, and read as linted."""
    result = _lint(repo, "clean.sh")
    assert result.returncode == 2
    assert "usage" in result.stderr


def test_every_tracked_script_is_linted_a_link_or_excluded():
    """``--list`` prints the selection the lint itself uses."""
    listed = _lint(REPO_ROOT, "--list")
    assert listed.returncode == 0, listed.stderr
    modes = {
        entry.split("\t", 1)[1]: entry.split(" ", 1)[0]
        for entry in _git(REPO_ROOT, "ls-files", "-s", "-z").split("\0")
        if entry.endswith(".sh")
    }
    regular = {path for path, mode in modes.items() if mode != "120000"}
    assert set(listed.stdout.splitlines()) == regular - set(_excluded())
    assert "scripts/shellcheck.sh" in listed.stdout.splitlines()


def test_no_shell_script_hides_without_the_suffix():
    """The script selects by ``.sh``, so one without it would never be linted."""
    entries = _git(REPO_ROOT, "ls-files", "-s", "-z").split("\0")
    regular = [e.split("\t", 1)[1] for e in entries if e.startswith("100")]
    hidden = []
    for path in regular:
        with (REPO_ROOT / path).open("rb") as file:
            shebang = file.readline()
        if re.match(rb"#!.*\b(ba|da|k)?sh\b", shebang) and not path.endswith(".sh"):
            hidden.append(path)
    assert hidden == [], "name each with a .sh suffix, so scripts/shellcheck.sh lints it"


def test_no_exclusion_is_stale():
    """One whose file is gone would hide whatever lands at that path next."""
    tracked = set(_git(REPO_ROOT, "ls-files", "-z").split("\0"))
    assert [path for path in _excluded() if path not in tracked] == []


def test_the_pre_commit_hook_runs_it():
    """``files`` is only the trigger, and pyproject.toml is in it because a
    shellcheck bump re-judges every script."""
    config = yaml.safe_load(PRE_COMMIT.read_text())
    hooks = [hook for repo in config["repos"] for hook in repo["hooks"]]
    (hook,) = [hook for hook in hooks if hook["id"] == "shellcheck"]
    assert hook["entry"] == "scripts/shellcheck.sh"
    assert hook["pass_filenames"] is False, "the script picks the files"
    for path in ("scripts/serve.sh", "new.sh", "pyproject.toml"):
        assert re.search(hook["files"], path), f"a commit of {path} would skip the hook"
