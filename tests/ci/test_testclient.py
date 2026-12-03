"""Importing ``fastapi.testclient`` warns nothing, even with every warning an error (#144).

``starlette.testclient`` imports ``httpx2`` first and falls back to ``httpx``
with a ``StarletteDeprecationWarning``. That class subclasses ``UserWarning``,
so ``filterwarnings``' ``error::DeprecationWarning`` would never catch it.
The suite drives the app through ``httpx.AsyncClient`` and never imports the
test client, so nothing else here would show the fallback, or a starlette
that drops it.

The import runs in a subprocess, because a module this process has already
imported never warns again.
"""

import subprocess
import sys


def test_fastapi_testclient_imports_cleanly_under_w_error():
    result = subprocess.run(
        [sys.executable, "-W", "error", "-c", "import fastapi.testclient"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        "importing fastapi.testclient warned or failed under -W error. Is httpx2 "
        f"installed (the dev group declares it, #144)?\n{result.stderr}"
    )
