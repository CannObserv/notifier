"""A released version must be reachable — the tag-presence gate (#50).

``sdk-staleness.yml`` proves the SDK matches the schema. Nothing proved a
consumer could *obtain* it, and the gap was not hypothetical: 0.3.0 and 0.3.1
were both released — version bumped, CHANGELOG rolled, committed to main — and
neither was ever tagged. ``git ls-remote --tags`` returned ``v0.2.0`` and
``v0.2.1`` and nothing else, so the install line every consumer is handed
(``@vX.Y.Z``) could not resolve either release, and watcher stayed pinned two
versions back because that was the newest pin that existed.

The rule: **the current version has a tag.** With exactly one exception — HEAD
is the commit that introduced it: the release commit on its branch, then its
squash or merge commit on main, before the tag is pushed. One commit of grace,
so the runbook's release PR → merge → ``git tag -a`` on the merge sequence
(#207) is not racing its own gate, and nothing beyond it is. Under this rule
0.3.0 would have failed at the very next merge to main rather than going
unnoticed through an entire further release.

This is a test rather than a workflow so that no workflow holds a grant to
tag. An auto-tagging job would need ``contents: write`` — one grant, in the one
place that also holds the release decision, to save a line of a runbook.

**It needs tags and history.** A shallow clone has neither, and would pass this
file vacuously: no tag found, no ``HEAD~1`` to compare against, and the gate
quietly stops being one. ``test_workflows.py`` asserts the CI job that runs it
checks out with ``fetch-depth: 0``; this file refuses to run at all against a
shallow checkout rather than reporting green from an empty tag list.
"""

import re
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = REPO_ROOT / "pyproject.toml"


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ("git", *args), cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )


def current_version() -> str:
    with PYPROJECT.open("rb") as f:
        return tomllib.load(f)["project"]["version"]


def version_at(rev: str) -> str | None:
    """The declared version at ``rev``, or None when the revision has no pyproject.

    Parsed with ``tomllib``, the same way ``current_version()`` reads the working
    tree. A regex over the file would find the first line-anchored ``version =``
    rather than ``[project].version`` specifically — correct only for as long as
    ``[project]`` stays the first table that declares one, which is a property of
    the file's layout rather than of the field being asked for.

    **None means the revision has no pyproject at all.** A pyproject that exists
    but does not parse, or parses without ``[project].version``, raises instead —
    that is a repo state to fail loudly on, not one to hand the caller's grace
    case. Returning None for it would silently grant the release commit's
    exemption to a tree that never declared a version.
    """
    result = git("show", f"{rev}:pyproject.toml")
    if result.returncode != 0:
        return None
    return tomllib.loads(result.stdout)["project"]["version"]


def cut_tag_hint(tag: str) -> str:
    """The commands that cut and publish ``tag`` once its release PR has merged.

    Annotated, because ``--follow-tags`` skips a lightweight tag (v0.3.2). On
    ``main``'s merge commit, because under squash the branch's release commit
    never reaches ``main``: ``<merge-sha>`` is the release PR's merge, not
    ``main``'s tip, which a later merge may have moved. Pushed by name,
    because ``main`` moves only by a merge on GitHub (#207).
    """
    return f'git tag -a {tag} -m "{tag}" <merge-sha> && git push origin {tag}'


@pytest.fixture(scope="module", autouse=True)
def requires_full_history():
    """Refuse to report green from a checkout that cannot answer the question."""
    if git("rev-parse", "--git-dir").returncode != 0:
        pytest.skip("not a git checkout")
    shallow = git("rev-parse", "--is-shallow-repository").stdout.strip()
    assert shallow == "false", (
        "shallow checkout: this gate needs full history and tags. "
        "In CI, actions/checkout must set fetch-depth: 0; locally, "
        "run `git fetch --unshallow --tags`."
    )


def test_current_version_is_tagged_or_head_introduced_it():
    version = current_version()
    tag = f"v{version}"

    if git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}").returncode == 0:
        return

    previous = version_at("HEAD~1")
    assert previous != version, (
        f"version {version} is declared but `{tag}` does not exist, and HEAD is not "
        f"the commit that introduced it. Cut the tag and push it:\n"
        f"    {cut_tag_hint(tag)}\n"
        f"See docs/RELEASING.md. This is the failure that lost v0.3.0 and v0.3.1."
    )


def test_tag_names_the_commit_that_declares_its_version():
    """A tag that exists must point at a commit declaring that same version.

    Equality alone would accept ``v0.3.1`` pointing anywhere in history — which
    is how a mis-tagged release publishes an unrelated tree under a version
    consumers then pin. cannobserv guards the same hazard with
    ``bump_version.py --check-tag``.
    """
    version = current_version()
    tag = f"v{version}"
    if git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}").returncode != 0:
        pytest.skip(f"{tag} not cut yet; the release-commit grace case is tested above")

    tagged = version_at(tag)
    assert tagged == version, (
        f"{tag} points at a commit declaring version {tagged}, not {version}. "
        "Tags are immutable — a mis-tagged release gets a new patch tag, never a "
        "moved one."
    )


RELEASE_DOCS = (REPO_ROOT / "docs" / "RELEASING.md", REPO_ROOT / "docs" / "COMMANDS.md")
#: A command, not prose: the tag name or a flag follows.
_GIT_TAG = re.compile(r"git tag\s+(?=[-v{<])[^\n`&;|]*")
#: Each of these makes git write a tag object: an annotated tag.
_ANNOTATING = {"-a", "--annotate", "-s", "--sign", "-m", "-F"}
#: Each of these cuts no tag at all.
_NOT_CUTTING = {"-d", "--delete", "-l", "--list", "-v", "--verify"}


def cuts_lightweight_tag(command: str) -> bool:
    """Whether a ``git tag`` command creates a tag with no tag object.

    Only the ``git tag`` part is read: a chained ``&& git push`` is not its flags.
    """
    match = _GIT_TAG.search(command)
    if not match:
        return False
    flags = {word.split("=", 1)[0] for word in match.group().split()[2:] if word.startswith("-")}
    return not flags & (_ANNOTATING | _NOT_CUTTING)


def test_every_tag_command_cuts_an_annotated_tag():
    """A lightweight tag is what lost v0.3.2: no command here may cut one.

    The runbooks and this file's own failure hint are what a releaser copies.
    ``git push --follow-tags`` skipped a lightweight tag without a word.
    ``main`` moved and the tag stayed local.
    """
    commands = [cut_tag_hint("v9.9.9")]
    for doc in RELEASE_DOCS:
        commands += _GIT_TAG.findall(doc.read_text())
    unannotated = [c for c in commands if cuts_lightweight_tag(c)]
    assert not unannotated, f"cuts a lightweight tag: {unannotated}"


def test_the_hint_pushes_the_tag_by_name():
    """Under the ruleset ``main`` moves only by a merge, so the push is the tag alone."""
    assert cut_tag_hint("v9.9.9").endswith("git push origin v9.9.9")


@pytest.mark.parametrize(
    ("command", "lightweight"),
    [
        ("git tag v1.2.3", True),
        ("git tag v1.2.3 <merge-sha> && git push origin v1.2.3", True),
        ('git tag -a v1.2.3 -m "v1.2.3"', False),
        ("git tag -s v1.2.3", False),
        ("git tag --sign v1.2.3", False),
        ("git tag --annotate v1.2.3", False),
        ('git tag -m "v1.2.3" v1.2.3', False),
        ("git tag -F notes.txt v1.2.3", False),
        ("git tag -d v1.2.3", False),
        ("git tag --delete v1.2.3", False),
        ("git tag -v v1.2.3", False),
    ],
)
def test_lightweight_tag_classifier(command, lightweight):
    """Signed and message-bearing tags are annotated; delete and verify cut none."""
    assert cuts_lightweight_tag(command) is lightweight
