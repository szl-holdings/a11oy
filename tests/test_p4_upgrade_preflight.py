# SPDX-License-Identifier: Apache-2.0
"""Exercise the operator preflight on an independent, empty test database."""
import hashlib
import os
import re

import psycopg
import pytest

from tools.p4_upgrade_preflight import MIGRATIONS, SOURCE, report


def test_no_ambient_runtime_fallback(monkeypatch):
    monkeypatch.setenv("A11OY_P4_DATABASE_URL", "unused")
    assert report(None)["reason"] == "PREFLIGHT_DSN_MISSING"
    assert report("  ")["state"] == "HOLD"


def test_previous_version_snapshot():
    dsn = os.getenv("P4_PREFLIGHT_FIXTURE_DSN")
    if not dsn:
        pytest.skip("Use the isolated P4 runner")
    params = psycopg.conninfo.conninfo_to_dict(dsn)
    assert params["dbname"] == "p4_preflight_fixture"
    assert not any(k.startswith("PG") for k in os.environ)
    assert set(params) == {"dbname", "host", "user", "port"}
    assert params["user"] == "p4" and params["port"] == "55471"
    assert re.fullmatch(r"/tmp/a11oy-p4\.[a-zA-Z0-9]{10}", params["host"])
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SHOW listen_addresses").fetchone()[0] == ""
        assert conn.execute("SELECT to_regnamespace('p4_release')").fetchone()[0] is None
        assert report(dsn)["state"] == "HOLD"
        for version in SOURCE:
            path = MIGRATIONS / f"{version}.sql"
            conn.execute(path.read_text())
            conn.execute(
                "INSERT INTO p4_release.schema_migrations(version,checksum_sha256) VALUES (%s,%s)",
                (version, hashlib.sha256(path.read_bytes()).hexdigest()),
            )
        for state in ("PENDING", "DONE", "LEASED", "FAILED"):
            conn.execute(
                """INSERT INTO p4_release.outbox
                   (event_id, tenant_id, asset_id, event_type, idempotency_key, payload_json, status)
                   VALUES (%s,'fixture','asset','example',%s,'{}',%s)""",
                (state, state, state),
            )
            result = report(dsn)
            assert result["production_authorized"] is False
            assert result["migration_applied"] is False
            assert result["state"] == ("HOLD" if state in ("LEASED", "FAILED") else "SOURCE_CHECKED")
        assert result["reason"] == "RECONCILE_LEGACY_DELIVERIES"
        assert result["counts"] == dict(PENDING=1, DONE=1, LEASED=1, FAILED=1)
        conn.execute("UPDATE p4_release.outbox SET status='DONE' WHERE status='LEASED'")
        assert report(dsn)["state"] == "HOLD"
        conn.execute("ALTER TABLE p4_release.outbox ADD COLUMN lease_expires_at timestamptz")
        assert report(dsn)["reason"] == "UNEXPECTED_LEASE_EXPIRY_COLUMN"
        conn.execute("UPDATE p4_release.schema_migrations SET checksum_sha256 = repeat('a',64)")
        assert report(dsn)["reason"] == "EXPECTED_EXACT_0002_SOURCE"
