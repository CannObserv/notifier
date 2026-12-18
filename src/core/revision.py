"""The build this process serves: the release's ``REVISION``, or ``dev`` (#223).

The deploy core (scripts/deploy.sh, deploying-releases) writes ``REVISION`` at
the release root last, by root, 0444, once the release is built: a sha12. It
reads the build back through this module (``REVISION_PROBE`` in
scripts/deploy_hooks.sh), and /health reports it, so the deploy's check and
the endpoint's answer are one reading.

``BUILD_ID`` is the git stamp the checkout-era units write
(``echo BUILD_ID=$(git rev-parse --short HEAD)``). It is read only when there
is no ``REVISION``: between this change's merge and the cutover the installed
units still run the checkout. A blank one counts as none, since ``echo`` exits
0 when git fails. It goes with the cleanup (#223 step 10).
"""

import os
from pathlib import Path

#: The release (or checkout) root: this module sits at <root>/src/core/.
ROOT = Path(__file__).resolve().parents[2]


def build_id(root: Path = ROOT) -> str:
    """The sha12 in ``<root>/REVISION``, else a non-blank ``BUILD_ID``, else ``dev``."""
    try:
        stamped = (root / "REVISION").read_text().strip()
    except FileNotFoundError:
        stamped = ""
    return stamped or os.environ.get("BUILD_ID", "").strip() or "dev"
