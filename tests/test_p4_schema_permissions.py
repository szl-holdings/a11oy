# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Real PostgreSQL controls for explicit migration and restricted runtime reads."""

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from tests.test_p4_release_lifecycle import DSN, db  # noqa: F401
from routers import release_lifecycle as lifecycle


@pytest.fixture()
def fresh_database(db):
    # The shared fixture has already rejected nonlocal/production DSNs.
    name = "p4_schema_" + uuid.uuid4().hex
    with psycopg.connect(db, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    return make_conninfo(db, dbname=name)


def configure(monkeypatch, dsn):
    monkeypatch.setenv("A11OY_P4_DATABASE_URL", dsn)
    monkeypatch.setenv("A11OY_P4_TENANT_TOKENS", json.dumps({"schema-test": "schema-tenant"}))


def rows(dsn):
    with psycopg.connect(dsn) as conn:
        return conn.execute(
            "SELECT version, checksum_sha256 FROM p4_release.schema_migrations ORDER BY version"
        ).fetchall()


def test_gets_on_empty_database_never_apply_migrations(fresh_database, monkeypatch):
    configure(monkeypatch, fresh_database)
    with TestClient(lifecycle.create_app()) as client:
        for route in ("schema", "ready", "assets"):
            response = client.get(
                "/api/a11oy/v1/release-lifecycle/" + route,
                headers={"Authorization": "Bearer schema-test"},
            )
            assert response.status_code == 503, response.text
            assert "SCHEMA_MISSING" in response.text
    with psycopg.connect(fresh_database) as conn:
        assert conn.execute("SELECT to_regnamespace('p4_release')").fetchone()[0] is None


def restricted_connector(dsn, monkeypatch, read_only):
    role = "p4_runtime_" + uuid.uuid4().hex
    with psycopg.connect(dsn) as conn:
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT").format(sql.Identifier(role)))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA p4_release TO {}").format(sql.Identifier(role)))
        conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA p4_release TO {}").format(sql.Identifier(role)))
        for (table,) in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='p4_release' AND tablename <> 'schema_migrations'"
        ).fetchall():
            conn.execute(sql.SQL("GRANT INSERT, UPDATE, DELETE ON p4_release.{} TO {}").format(
                sql.Identifier(table), sql.Identifier(role)))
        conn.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA p4_release TO {}").format(sql.Identifier(role)))

    def connect(value):
        conn = psycopg.connect(value)
        conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        assert not conn.execute("SELECT has_database_privilege(current_user,current_database(),'CREATE')").fetchone()[0]
        conn.commit()
        if read_only:
            conn.execute("SET default_transaction_read_only=on")
            conn.commit()
        return conn

    monkeypatch.setattr(lifecycle, "connect", connect)


def test_ready_and_gets_work_with_readonly_restricted_role(fresh_database, monkeypatch):
    assert lifecycle.apply_and_verify(fresh_database).ok
    configure(monkeypatch, fresh_database)
    restricted_connector(fresh_database, monkeypatch, read_only=True)
    with TestClient(lifecycle.create_app()) as client:
        for route in ("schema", "ready", "assets"):
            response = client.get(
                "/api/a11oy/v1/release-lifecycle/" + route,
                headers={"Authorization": "Bearer schema-test"},
            )
            assert response.status_code == 200, response.text
    assert len(rows(fresh_database)) == len(lifecycle.EXPECTED_VERSIONS)


def test_runtime_dml_does_not_need_migration_privilege(fresh_database, monkeypatch):
    assert lifecycle.apply_and_verify(fresh_database).ok
    configure(monkeypatch, fresh_database)
    restricted_connector(fresh_database, monkeypatch, read_only=False)
    with TestClient(lifecycle.create_app()) as client:
        response = client.post(
            "/api/a11oy/v1/release-lifecycle/assets",
            headers={"Authorization": "Bearer schema-test", "Idempotency-Key": "create-restricted"},
            json={"asset_id": "restricted-asset", "kind": "model", "source_revision": "rev-1", "artifact_sha256": "a" * 64},
        )
        assert response.status_code == 201, response.text


def test_explicit_migrators_serialize_on_empty_database(fresh_database, monkeypatch):
    barrier = threading.Barrier(2)

    def connect(dsn):
        conn = psycopg.connect(dsn)
        barrier.wait(timeout=10)
        return conn

    monkeypatch.setattr(lifecycle, "connect", connect)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(lifecycle.apply_and_verify, fresh_database) for _ in range(2)]
        statuses = [f.result(timeout=20) for f in futures]
    assert all(status.ok for status in statuses)
    assert len(rows(fresh_database)) == len(lifecycle.EXPECTED_VERSIONS)


@pytest.mark.parametrize(("change", "state"), [
    ("UPDATE p4_release.schema_migrations SET checksum_sha256 = repeat('0',64) WHERE version='0001_release_lifecycle'", "SCHEMA_CHECKSUM_DRIFT"),
    ("INSERT INTO p4_release.schema_migrations(version,checksum_sha256) VALUES ('9999_unknown', repeat('0',64))", "SCHEMA_UNKNOWN_VERSION"),
    ("DELETE FROM p4_release.schema_migrations WHERE version='0003_outbox_dispatch_and_governed_proof'", "SCHEMA_MISMATCH"),
])
def test_readiness_refuses_ledger_changes_without_repair(fresh_database, monkeypatch, change, state):
    assert lifecycle.apply_and_verify(fresh_database).ok
    with psycopg.connect(fresh_database) as conn:
        conn.execute(change)
    before = rows(fresh_database)
    configure(monkeypatch, fresh_database)
    with TestClient(lifecycle.create_app()) as client:
        response = client.get("/api/a11oy/v1/release-lifecycle/schema")
        assert response.status_code == 503, response.text
        assert response.json()["state"] == state
    assert rows(fresh_database) == before


def test_migrator_refuses_runtime_credential_fallback(fresh_database, monkeypatch, capsys):
    configure(monkeypatch, fresh_database)
    monkeypatch.delenv("A11OY_P4_MIGRATION_DATABASE_URL", raising=False)
    assert lifecycle.migration_main(["--migrate"]) == 2
    assert json.loads(capsys.readouterr().out)["state"] == "MIGRATION_DB_UNCONFIGURED"
    with psycopg.connect(fresh_database) as conn:
        assert conn.execute("SELECT to_regnamespace('p4_release')").fetchone()[0] is None


def test_explicit_migration_command_prepares_readiness(fresh_database, monkeypatch, capsys):
    monkeypatch.setenv("A11OY_P4_MIGRATION_DATABASE_URL", fresh_database)
    assert lifecycle.migration_main(["--migrate"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "SCHEMA_CURRENT"
    assert lifecycle.verify_schema(fresh_database).ok


def test_explicit_migration_upgrades_only_known_checksum_prefix(fresh_database, monkeypatch):
    versions = lifecycle.EXPECTED_VERSIONS
    monkeypatch.setattr(lifecycle, "EXPECTED_VERSIONS", versions[:2])
    assert lifecycle.apply_and_verify(fresh_database).ok
    monkeypatch.setattr(lifecycle, "EXPECTED_VERSIONS", versions)
    assert lifecycle.verify_schema(fresh_database).state == "SCHEMA_MISMATCH"
    assert lifecycle.apply_and_verify(fresh_database).ok
    assert [row[0] for row in rows(fresh_database)] == list(versions)


def test_explicit_migration_refuses_noncontiguous_history(fresh_database):
    assert lifecycle.apply_and_verify(fresh_database).ok
    with psycopg.connect(fresh_database) as conn:
        conn.execute("DELETE FROM p4_release.schema_migrations WHERE version='0002_queued_run_state'")
    before = rows(fresh_database)
    status = lifecycle.apply_and_verify(fresh_database)
    assert not status.ok
    assert status.state == "SCHEMA_NONCONTIGUOUS"
    assert rows(fresh_database) == before


def test_migration_lock_wait_is_bounded_without_ddl(fresh_database):
    with psycopg.connect(fresh_database) as held:
        held.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (0x50345F4D494752,))
        with pytest.raises(psycopg.errors.LockNotAvailable):
            lifecycle.apply_and_verify(fresh_database, lock_timeout_ms=50, statement_timeout_ms=1000)
    with psycopg.connect(fresh_database) as conn:
        assert conn.execute("SELECT to_regnamespace('p4_release')").fetchone()[0] is None


def test_migration_statement_timeout_rolls_back_ddl_and_ledger(fresh_database, monkeypatch, tmp_path):
    import hashlib

    path = tmp_path / "0001_slow.sql"
    path.write_text("CREATE TABLE p4_release.timeout_probe(id integer); SELECT pg_sleep(0.3);")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(lifecycle, "EXPECTED_VERSIONS", ("0001_slow",))
    monkeypatch.setattr(lifecycle, "migration_files", lambda: [("0001_slow", path, digest)])
    with pytest.raises(psycopg.errors.QueryCanceled):
        lifecycle.apply_and_verify(fresh_database, lock_timeout_ms=1000, statement_timeout_ms=50)
    with psycopg.connect(fresh_database) as conn:
        assert conn.execute("SELECT to_regnamespace('p4_release')").fetchone()[0] is None
