"""A real dump, shipped and restored, on every run of the suite (#245).

An untested backup is a second thing to discover during an incident. Real
``pg_dump``, ``psql`` and ``pg_restore`` against a throwaway cluster
(``pg_cluster.py``) set up as production is: the ``notifier`` role owns the
database, ``PUBLIC`` may not connect, the schema is Alembic's own, and the
dump runs as the role ``scripts/setup-backup-role.sql`` makes. Only the bucket
is a fake.
"""

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from src.core import backup, restore
from tests.core.gcs_fakes import FakeBucket, FakeClient
from tests.core.pg_cluster import Cluster, bindir, on_ci

REPO = Path(__file__).resolve().parents[2]
ROLE_SQL = REPO / "scripts" / "setup-backup-role.sql"
RUNBOOK = REPO / "docs" / "RECOVERY.md"
BACKUP_ROLE = "notifier_backup"
BUCKET = "rehearsal-bucket"
SOURCE, TARGET = "notifier_src_test", "notifier_restore_test"
CHANNEL_URL = "slack://tokenA/tokenB/tokenC"
FERNET_KEY = Fernet.generate_key()
TOKEN = Fernet(FERNET_KEY).encrypt(CHANNEL_URL.encode()).decode()

TABLES = [name.removeprefix("public.") for name in backup.REQUIRED_TABLES]

#: One row in every table, with the types that could be mangled: JSONB, an
#: array, a timestamp with microseconds, text beyond ASCII.
SEED = f"""
INSERT INTO tenants (id, name, created_at, updated_at)
  VALUES ('T1', 'rehearsal', now(), now());
INSERT INTO api_keys (id, tenant_id, label, key_prefix, key_hash, created_at)
  VALUES ('K1', 'T1', 'k', 'nk_abcde', 'hash', '2026-12-24 06:17:00.123456+00');
INSERT INTO channels (id, tenant_id, name, apprise_url_encrypted, created_at, updated_at)
  VALUES ('C1', 'T1', 'ops', '{TOKEN}', now(), now());
INSERT INTO templates (id, tenant_id, name, title_template, body_template, tags,
                       variables_schema, created_at, updated_at)
  VALUES ('P1', 'T1', 'p', 't', 'b', ARRAY['a', 'b'], '{{"type": "object"}}', now(), now());
INSERT INTO dispatches (id, tenant_id, template_id, rendered_title, rendered_body,
                        variables, request_metadata, status)
  VALUES ('D1', 'T1', 'P1', 'Título', E'línea 1\\nline 2', '{{"n": 1}}', '{{}}', 'succeeded');
INSERT INTO dispatch_attempts (id, dispatch_id, channel_id, attempt, status, reason)
  VALUES ('A1', 'D1', 'C1', 1, 'succeeded', '');
"""


def _unavailable(reason: str) -> None:
    """Skip on a machine without the server package; fail on CI, whose runner
    has it, where a skip would quietly end the suite's one real round trip."""
    if on_ci():
        pytest.fail(f"the rehearsal cannot run on CI: {reason}")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def cluster():
    directory = bindir()
    if directory is None:
        _unavailable("no PostgreSQL server binaries installed")
    running = Cluster(directory)
    try:
        running.psql("postgres", "CREATE ROLE notifier LOGIN")
        yield running
    finally:
        running.close()


@pytest.fixture
def databases(cluster, monkeypatch):
    """The source as production holds it, and an empty target."""
    # The cluster's own tools first: Debian's wrapper would pick a client by
    # its own rules.
    monkeypatch.setenv("PATH", f"{cluster.bin}{os.pathsep}{os.environ['PATH']}")
    for name in (SOURCE, TARGET):
        cluster.psql("postgres", f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    cluster.psql("postgres", f"CREATE DATABASE {SOURCE} OWNER notifier")
    cluster.psql("postgres", f"REVOKE ALL ON DATABASE {SOURCE} FROM PUBLIC")
    cluster.psql("postgres", f"CREATE DATABASE {TARGET}")
    subprocess.run(
        [sys.executable, "-I", "-m", "alembic", "upgrade", "head"],
        cwd=REPO,
        env={
            **{k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ},
            "DATABASE_URL": cluster.url(SOURCE, user="notifier", driver="postgresql+asyncpg"),
        },
        check=True,
        capture_output=True,
        timeout=120,
    )
    cluster.psql(SOURCE, SEED, user="notifier")
    cluster.psql(SOURCE, script=ROLE_SQL)
    return cluster


def _ship(cluster: Cluster, workdir: Path) -> tuple[FakeClient, dict]:
    """Back the source up as the unit's role."""
    client = FakeClient(FakeBucket(BUCKET))
    summary = backup.run_backup(
        database=cluster.url(SOURCE, user=BACKUP_ROLE),
        bucket=BUCKET,
        prefix="rehearsal",
        client=client,
        workdir=workdir,
        host="rehearsal",
    )
    return client, summary


def _contents(cluster: Cluster, database: str) -> dict[str, list]:
    """Every row of every table, as PostgreSQL itself renders it."""
    return {
        table: json.loads(
            cluster.psql(
                database, f"SELECT coalesce(json_agg(t ORDER BY t::text), '[]') FROM {table} t"
            )
        )
        for table in TABLES
    }


def _owners(cluster: Cluster, database: str) -> str:
    return cluster.psql(
        database,
        "SELECT string_agg(tablename || '=' || tableowner, ',' ORDER BY tablename) "
        "FROM pg_tables WHERE schemaname = 'public'",
    )


def test_on_ci_missing_binaries_fail_rather_than_skip(monkeypatch) -> None:
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="cannot run on CI"):
        _unavailable("no binaries")
    monkeypatch.delenv("CI")
    with pytest.raises(pytest.skip.Exception):
        _unavailable("no binaries")


def test_a_dump_survives_the_round_trip_whole(databases, tmp_path, monkeypatch) -> None:
    """Through ``restore.main``, as the runbook runs it."""
    client, summary = _ship(databases, tmp_path / "backup")
    assert summary["outcome"] == "uploaded"
    monkeypatch.setattr(restore.storage, "Client", lambda: client)
    monkeypatch.setenv(backup.BUCKET_ENV, BUCKET)
    target = databases.url(TARGET)

    assert restore.main(["--latest", "--prefix", "rehearsal", "--into", target]) == 0

    before = _contents(databases, SOURCE)
    assert all(before.values()), "a table was never seeded, so its round trip proves nothing"
    assert _contents(databases, TARGET) == before
    assert before["alembic_version"] == [{"version_num": summary["alembic_head"]}]
    assert _owners(databases, TARGET) == _owners(databases, SOURCE)
    assert "channels=notifier" in _owners(databases, TARGET)
    opened = restore.check_key(target, FERNET_KEY.decode(), run_as=None, runner=subprocess.run)
    assert opened == 1

    # The runbook's own comparison, as an operator would paste it.
    query = re.search(r'^Q="(.+?)"$', RUNBOOK.read_text(), flags=re.M | re.S).group(1)
    compared = databases.psql(TARGET, query)
    assert compared == databases.psql(SOURCE, query)
    assert "channels owner=notifier|1" in compared.splitlines()
    assert f"head|{summary['alembic_head']}" in compared.splitlines()

    # The restored database is no longer a target.
    assert restore.main(["--latest", "--prefix", "rehearsal", "--into", target]) == 1


def test_the_schema_restores_as_alembic_built_it(databases, tmp_path) -> None:
    """Columns, defaults, indexes and constraints. From the catalogs, not a
    schema dump: PostgreSQL spells a ``CHECK`` differently once it has been
    dumped and reloaded, so that one is held by name."""
    client, _ = _ship(databases, tmp_path / "backup")
    fetched = restore.fetch(
        client,
        BUCKET,
        restore.latest_key(client, BUCKET, "rehearsal"),
        tmp_path / "fetched",
        runner=subprocess.run,
    )
    restore.restore_into(fetched.path, databases.url(TARGET), run_as=None, runner=subprocess.run)

    def schema(database: str) -> list[str]:
        return [
            databases.psql(database, sql)
            for sql in (
                "SELECT table_name, column_name, data_type, is_nullable, column_default "
                "FROM information_schema.columns WHERE table_schema = 'public' ORDER BY 1, 2",
                "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' ORDER BY 1",
                "SELECT conrelid::regclass, conname, contype, "
                "CASE WHEN contype <> 'c' THEN pg_get_constraintdef(oid) END "
                "FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 2",
            )
        ]

    assert all(schema(SOURCE))
    assert schema(TARGET) == schema(SOURCE)


def test_the_backup_role_reads_one_database_and_writes_nothing(databases) -> None:
    """``PUBLIC`` may not connect here, as on production, so the script's own
    grant is all that lets the role in, and only where the script ran."""
    databases.psql("postgres", f"REVOKE ALL ON DATABASE {TARGET} FROM PUBLIC")
    assert databases.psql(SOURCE, "SELECT count(*) FROM tenants", user=BACKUP_ROLE) == "1"
    for database, sql, refusal in (
        (SOURCE, "DELETE FROM tenants", "permission denied for table tenants"),
        (SOURCE, "CREATE TABLE public.x (id int)", "permission denied for schema public"),
        (TARGET, "SELECT 1", "permission denied for database"),
    ):
        with pytest.raises(AssertionError, match=refusal):
            databases.psql(database, sql, user=BACKUP_ROLE)


def test_the_role_sql_repairs_a_role_changed_by_hand(databases) -> None:
    databases.psql("postgres", f"ALTER ROLE {BACKUP_ROLE} CREATEDB BYPASSRLS PASSWORD 'x'")
    databases.psql("postgres", f"GRANT pg_read_all_data TO {BACKUP_ROLE} WITH INHERIT FALSE")
    databases.psql(SOURCE, script=ROLE_SQL)
    assert (
        databases.psql(
            "postgres",
            "SELECT rolcreatedb, rolbypassrls, rolpassword IS NULL, "
            "pg_has_role(rolname, 'pg_read_all_data', 'USAGE') "
            f"FROM pg_authid WHERE rolname = '{BACKUP_ROLE}'",
        )
        == "f|f|t|t"
    )


def test_a_truncated_dump_is_refused_though_it_still_lists(databases, tmp_path) -> None:
    """The reason for the second read, on a real archive: the table of contents
    precedes the data, so ``pg_restore --list`` passes a dump cut short."""
    databases.psql(
        SOURCE,
        "INSERT INTO tenants (id, name, created_at, updated_at) "
        "SELECT 'X' || g, md5(g::text), now(), now() FROM generate_series(1, 20000) g",
    )
    dump = backup.take_dump(
        databases.url(SOURCE, user=BACKUP_ROLE),
        tmp_path / "backup",
        runner=subprocess.run,
        now=lambda: datetime.now(UTC),
    )
    cut = tmp_path / "cut.dump"
    cut.write_bytes(dump.path.read_bytes()[: dump.size_bytes * 9 // 10])
    listed = subprocess.run(["pg_restore", "--list", str(cut)], capture_output=True, check=False)
    assert listed.returncode == 0, "premise: a truncated archive still lists"
    with pytest.raises(backup.BackupError, match="end of file"):
        backup.verify_dump(cut, runner=subprocess.run)


def test_a_restore_that_fails_partway_changes_nothing(databases, tmp_path) -> None:
    """One transaction. The target already holds ``tenants``, the last table
    the dump creates, so the restore makes the others first and then fails:
    without ``--single-transaction`` they would outlive it."""
    client, _ = _ship(databases, tmp_path / "backup")
    fetched = restore.fetch(
        client,
        BUCKET,
        restore.latest_key(client, BUCKET, "rehearsal"),
        tmp_path / "fetched",
        runner=subprocess.run,
    )
    databases.psql(TARGET, "CREATE TABLE tenants (id int)")
    with pytest.raises(restore.RestoreError, match="tenants"):
        restore.restore_into(
            fetched.path, databases.url(TARGET), run_as=None, runner=subprocess.run
        )
    tables = "SELECT string_agg(tablename, ',') FROM pg_tables WHERE schemaname = 'public'"
    assert databases.psql(TARGET, tables) == "tenants"


def test_a_real_restore_error_never_quotes_a_row(databases, tmp_path) -> None:
    """A real ``COPY`` failure, whose ``CONTEXT:`` quotes the row it stopped at."""
    client, _ = _ship(databases, tmp_path / "backup")
    fetched = restore.fetch(
        client,
        BUCKET,
        restore.latest_key(client, BUCKET, "rehearsal"),
        tmp_path / "fetched",
        runner=subprocess.run,
    )
    seen: list[str] = []

    def data_only(argv, **kwargs):
        result = subprocess.run([*argv, "--data-only", "--table=channels"], **kwargs)
        seen.append(result.stderr)
        return result

    databases.psql(
        TARGET,
        "CREATE TABLE channels (id text, tenant_id text, name text CHECK (name = ''), "
        "apprise_url_encrypted text, channel_hint text, created_at text, updated_at text)",
    )
    with pytest.raises(restore.RestoreError, match="violates check constraint") as caught:
        restore.restore_into(fetched.path, databases.url(TARGET), run_as=None, runner=data_only)
    assert TOKEN[:20] in seen[0], "premise: PostgreSQL quoted the row"
    assert TOKEN[:20] not in str(caught.value)
