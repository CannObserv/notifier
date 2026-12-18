"""Tests for src/core/schema_state.py — the migrate hook's question (#223).

Adapted from init-project-fastapi's schema-state asset (status R8,
archiver#330). The classification is pure; ``main`` is held to its exit
codes, which scripts/deploy_hooks.sh's ``migrate`` reads: 0 current or ahead
(skip), 3 behind or unmigrated (upgrade), 2 anything else (refuse).
"""

import pytest

from src.core import schema_state
from src.core.schema_state import SchemaState, classify

KNOWN = frozenset({"base", "head"})


@pytest.mark.parametrize(
    ("db_revision", "state"),
    [
        (None, SchemaState.UNMIGRATED),
        ("head", SchemaState.CURRENT),
        ("base", SchemaState.BEHIND),
        ("from-a-newer-release", SchemaState.AHEAD),
    ],
)
def test_classify(db_revision, state):
    assert classify(db_revision, head="head", known=KNOWN) is state


def test_only_current_and_ahead_serve():
    """Ahead serves: expand-only means older code runs on a newer schema (a rollback)."""
    assert {s for s in SchemaState if s.can_serve} == {SchemaState.CURRENT, SchemaState.AHEAD}


def test_this_tree_has_exactly_one_head():
    """The build's post_build_check asks the same of every release."""
    assert schema_state.code_head(schema_state.script_directory())


def test_head_prints_the_single_head(capsys):
    assert schema_state.main(["--head"]) == 0
    assert capsys.readouterr().out.strip() == schema_state.code_head(
        schema_state.script_directory()
    )


def test_two_heads_refuse(monkeypatch, capsys):
    class TwoHeads:
        def get_heads(self):
            return ["a", "b"]

    monkeypatch.setattr(schema_state, "script_directory", TwoHeads)
    assert schema_state.main(["--head"]) == 2
    assert "expected one Alembic head" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("state", "code"),
    [
        (SchemaState.CURRENT, 0),
        (SchemaState.AHEAD, 0),
        (SchemaState.BEHIND, 3),
        (SchemaState.UNMIGRATED, 3),
    ],
)
def test_exit_codes(monkeypatch, capsys, state, code):
    async def fake_probe(url):
        return state, "rev", "head"

    monkeypatch.setattr(schema_state, "probe", fake_probe)
    assert schema_state.main([]) == code
    assert capsys.readouterr().out.startswith(f"{state.value} ")


def test_refuses_a_production_url_without_the_opt_in(monkeypatch, capsys):
    """The migrate hook sets the opt-in for live alone: dev can never migrate production."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u@h/notifier")
    monkeypatch.delenv("NOTIFIER_ALLOW_PROD_DB", raising=False)
    assert schema_state.main([]) == 2
    assert "schema_state:" in capsys.readouterr().err


def test_refuses_without_a_database_url(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert schema_state.main([]) == 2
    assert "DATABASE_URL" in capsys.readouterr().err


@pytest.mark.integration
def test_the_test_database_is_current():
    """Against TEST_DATABASE_URL: conftest builds it with create_all, so it may be unmigrated."""
    assert schema_state.main([]) in (0, 3)
