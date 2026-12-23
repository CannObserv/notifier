"""The build this process serves: the release's ``REVISION``, or ``dev`` (#223).

The deploy core (scripts/deploy.sh, deploying-releases) writes ``REVISION`` at
the release root last, by root, 0444, once the release is built: a sha12. It
reads the build back through this module (``REVISION_PROBE`` in
scripts/deploy_hooks.sh), and /health reports it, so the deploy's check and
the endpoint's answer are one reading. A checkout or a worktree has none, so
a server run by hand reports ``dev``.
"""

from pathlib import Path

#: The release (or checkout) root: this module sits at <root>/src/core/.
ROOT = Path(__file__).resolve().parents[2]


def build_id(root: Path = ROOT) -> str:
    """The sha12 in ``<root>/REVISION``, or ``dev`` when it is absent or blank."""
    try:
        stamped = (root / "REVISION").read_text().strip()
    except FileNotFoundError:
        stamped = ""
    return stamped or "dev"
