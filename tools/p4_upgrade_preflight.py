# SPDX-License-Identifier: Apache-2.0
"""Read-only preflight for upgrading a two-migration P4 database to 0003.

Run with a dedicated read-only P4_PREFLIGHT_DSN. This tool does not start the
application, call its auto-migrating routes, or grant production authorization.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).resolve().parents[1] / "routers" / "p4_release_migrations"
SOURCE = ("0001_release_lifecycle", "0002_queued_run_state")


def inspect_source(conn):
    expected = {
        name: hashlib.sha256((MIGRATIONS / f"{name}.sql").read_bytes()).hexdigest()
        for name in SOURCE
    }
    applied = dict(conn.execute(
        "SELECT version, checksum_sha256 FROM p4_release.schema_migrations"
    ).fetchall())
    if applied != expected:
        return {"state": "HOLD", "reason": "EXPECTED_EXACT_0002_SOURCE"}
    if conn.execute(
        """SELECT EXISTS (
             SELECT 1 FROM pg_catalog.pg_attribute
             WHERE attrelid = 'p4_release.outbox'::regclass
               AND attname = 'lease_expires_at' AND NOT attisdropped
           )"""
    ).fetchone()[0]:
        return {"state": "HOLD", "reason": "UNEXPECTED_LEASE_EXPIRY_COLUMN"}
    counts = dict(conn.execute(
        "SELECT status, count(*) FROM p4_release.outbox GROUP BY status"
    ).fetchall())
    if set(counts) - {"PENDING", "LEASED", "DONE", "FAILED"}:
        return {"state": "HOLD", "reason": "UNEXPECTED_OUTBOX_STATE"}
    if counts.get("LEASED") or counts.get("FAILED"):
        return {"state": "HOLD", "reason": "RECONCILE_LEGACY_DELIVERIES", "counts": counts}
    return {"state": "SOURCE_CHECKED", "counts": counts}


def report(dsn):
    result = {"state": "HOLD", "reason": "PREFLIGHT_DSN_MISSING"}
    if dsn and dsn.strip():
        try:
            with psycopg.connect(dsn, connect_timeout=5) as conn:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                conn.execute("SET LOCAL statement_timeout = '10s'")
                conn.execute("SET LOCAL lock_timeout = '2s'")
                conn.execute("SET LOCAL search_path = pg_catalog")
                if conn.execute("SELECT pg_is_in_recovery()").fetchone()[0]:
                    result = {"state": "HOLD", "reason": "REPLICA"}
                elif conn.execute(
                    "SELECT row_security_active('p4_release.outbox'::regclass) OR "
                    "row_security_active('p4_release.schema_migrations'::regclass)"
                ).fetchone()[0]:
                    result = {"state": "HOLD", "reason": "FILTERED_SNAPSHOT"}
                else:
                    result = inspect_source(conn)
        except (psycopg.Error, OSError, ValueError):
            result = {"state": "HOLD", "reason": "SOURCE_UNAVAILABLE"}
    return dict(result, production_authorized=False, migration_applied=False)


if __name__ == "__main__":
    observation = report(os.getenv("P4_PREFLIGHT_DSN"))
    print(json.dumps(observation, sort_keys=True))
    raise SystemExit(0 if observation["state"] == "SOURCE_CHECKED" else 1)
