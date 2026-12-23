"""Tests for src/core/revision.py — the build this process serves (#223).

On a release the build is ``REVISION``, a sha12 the deploy core writes last,
by root, 0444, at the release root. The deploy reads it back through this
module (``REVISION_PROBE`` in scripts/deploy_hooks.sh), so what /health
reports and what the deploy verifies are one reading. A tree with none, a
checkout or a worktree, is ``dev``.
"""

from src.core import revision


def test_reads_the_revision_file(tmp_path):
    (tmp_path / "REVISION").write_text("0123456789ab\n")
    assert revision.build_id(tmp_path) == "0123456789ab"


def test_no_environment_variable_names_the_build(tmp_path, monkeypatch):
    """``BUILD_ID`` was the checkout-era units' git stamp; a stale one is ignored."""
    monkeypatch.setenv("BUILD_ID", "6c760bf")
    assert revision.build_id(tmp_path) == "dev"


def test_a_blank_revision_is_dev(tmp_path):
    (tmp_path / "REVISION").write_text("\n")
    assert revision.build_id(tmp_path) == "dev"


def test_unstamped_is_dev(tmp_path):
    assert revision.build_id(tmp_path) == "dev"


def test_the_default_root_is_the_tree_this_module_sits_in():
    """<root>/src/core/revision.py: a release's root, where REVISION is."""
    assert revision.ROOT == revision.Path(revision.__file__).resolve().parents[2]
    assert (revision.ROOT / "src" / "core" / "revision.py").is_file()
