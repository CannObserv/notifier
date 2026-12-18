"""Tests for src/core/revision.py — the build this process serves (#223).

On a release the build is ``REVISION``, a sha12 the deploy core writes last,
by root, 0444, at the release root. The deploy reads it back through this
module (``REVISION_PROBE`` in scripts/deploy_hooks.sh), so what /health
reports and what the deploy verifies are one reading.

``BUILD_ID`` is the git stamp the checkout-era units write. It is read only
when there is no ``REVISION``: between this change's merge and the cutover,
the installed units still run the checkout and still stamp it. It goes with
the cleanup (#223 step 10).
"""

import pytest

from src.core import revision


def test_reads_the_revision_file(tmp_path, monkeypatch):
    monkeypatch.setenv("BUILD_ID", "6c760bf")
    (tmp_path / "REVISION").write_text("0123456789ab\n")
    assert revision.build_id(tmp_path) == "0123456789ab"


def test_falls_back_to_the_checkout_stamp_without_a_revision(tmp_path, monkeypatch):
    monkeypatch.setenv("BUILD_ID", "6c760bf")
    assert revision.build_id(tmp_path) == "6c760bf"


@pytest.mark.parametrize("value", ["", "   "], ids=["empty", "whitespace"])
def test_a_blank_stamp_is_no_stamp(tmp_path, monkeypatch, value):
    """``echo BUILD_ID=$(git …)`` exits 0 when git fails, leaving ``BUILD_ID=``."""
    monkeypatch.setenv("BUILD_ID", value)
    assert revision.build_id(tmp_path) == "dev"


def test_a_blank_revision_falls_through(tmp_path, monkeypatch):
    monkeypatch.delenv("BUILD_ID", raising=False)
    (tmp_path / "REVISION").write_text("\n")
    assert revision.build_id(tmp_path) == "dev"


def test_unstamped_is_dev(tmp_path, monkeypatch):
    monkeypatch.delenv("BUILD_ID", raising=False)
    assert revision.build_id(tmp_path) == "dev"


def test_the_default_root_is_the_tree_this_module_sits_in():
    """<root>/src/core/revision.py: a release's root, where REVISION is."""
    assert revision.ROOT == revision.Path(revision.__file__).resolve().parents[2]
    assert (revision.ROOT / "src" / "core" / "revision.py").is_file()
