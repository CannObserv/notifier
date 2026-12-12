"""``main`` takes changes by pull request (#207).

``.skills/merge_mode`` reads ``pr``, so shipping-work and the daily skills
refresh push a branch and open a pull request. Neither pushes ``main``, which
the ruleset refuses. The weekly context measurement reads the same knob when
it runs, but its permissions were fixed when ``install-cadence.sh`` rendered
it. Rendered ``direct`` under a ``pr`` knob, the job pushes straight to
``main`` and is refused. Rendered ``pr`` without ``pull-requests: write``, it
cannot open its PR. Either way the week's row is lost, so the knob and the
render must agree.

The knob is parsed here with ``merge-mode.sh``'s grammar: one word, with blank
lines and whole-line ``#`` comments ignored. The script itself is not run,
because it reads the *primary* checkout's knob. From a worktree that is
``main``'s copy, not the branch under test, and CI checks out no submodules.
"""

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
KNOB = REPO_ROOT / ".skills" / "merge_mode"
CADENCE = REPO_ROOT / ".github" / "workflows" / "context-cadence.yml"
#: actions/checkout's floor for this job: #45/#48 moved it to v7.
CHECKOUT_FLOOR = 7
_CHECKOUT = re.compile(r"uses:\s*actions/checkout@(\S+)(?:\s*#\s*v(\d+))?")


def merge_mode() -> str:
    """The committed knob's one word; absent is ``direct``."""
    if not KNOB.exists():
        return "direct"
    words = [
        word
        for line in KNOB.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
        for word in line.split()
    ]
    assert len(words) == 1, f"{KNOB} must hold one word, found {words}"
    return words[0]


def test_main_takes_changes_by_pull_request():
    assert merge_mode() == "pr"


def test_cadence_render_matches_the_knob():
    permissions = yaml.safe_load(CADENCE.read_text())["permissions"]
    rendered = "pr" if permissions.get("pull-requests") == "write" else "direct"
    assert rendered == merge_mode(), (
        f"context-cadence.yml is rendered for {rendered}, the knob says "
        f"{merge_mode()}. Re-render: bash skills/curating-context/scripts/"
        f"install-cadence.sh --merge-mode {merge_mode()}, then restore the "
        "checkout pin."
    )


def test_cadence_checkout_is_not_below_v7():
    """A re-render rewrites the checkout line, so the floor is held here."""
    pins = _CHECKOUT.findall(CADENCE.read_text())
    assert pins, "context-cadence.yml no longer checks out"
    for ref, comment_major in pins:
        tag = re.fullmatch(r"v(\d+)(?:\.\d+)*", ref)
        major = int(tag.group(1)) if tag else int(comment_major or 0)
        assert major >= CHECKOUT_FLOOR, f"actions/checkout@{ref} is below v7"
