# SPDX-License-Identifier: Apache-2.0
"""Read-only preflight for upgrading a two-migration P4 database to 0003.

Run with a dedicated read-only P4_PREFLIGHT_DSN. Web requests only verify the
migration ledger. Applying changes requires the separate migration command
and credentials. This check grants no production authorization.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).resolve().parents[1] / "routers" / "p4_release_migrations"
SOURCE = ("0001_release_lifecycle", "0002_queued_run_state")

# Columns observed after replaying 0001 and 0002 on empty PostgreSQL.
# Each token names a column and its pg_catalog type. '?' indicates nullable.
COLUMNS = {
    "assets": (
        "tenant_id:text asset_id:text kind:text source_revision:text artifact_sha256:text "
        "published:bool published_revision:text? published_sha256:text? "
        "running_state:text runtime_revision:text? evaluated_state:text "
        "evaluated_revision:text? evaluated_sha256:text? evaluation_evidence_class:text? "
        "execution_authorized:bool authorization_revision:text? "
        "authorization_key_id:text? authorization_expires_at:timestamptz? "
        "authorization_revoked:bool execution_proof_revision:text? "
        "execution_proof_sha256:text? execution_evidence_class:text? verified:bool "
        "verified_revision:text? verified_sha256:text? rolled_back:bool "
        "rollback_from_revision:text? rollback_to_revision:text? created_at:timestamptz "
        "updated_at:timestamptz"
    ),
    "idempotency": (
        "tenant_id:text idempotency_key:text request_sha256:text response_status:int4 "
        "response_json:jsonb created_at:timestamptz"
    ),
    "jobs": (
        "job_id:text tenant_id:text asset_id:text idempotency_key:text job_kind:text "
        "state:text fence:int8 lease_owner:text? gpu_units:int4 result_json:jsonb? "
        "created_at:timestamptz updated_at:timestamptz source_revision:text?"
    ),
    "outbox": (
        "event_id:text tenant_id:text asset_id:text event_type:text idempotency_key:text "
        "payload_json:jsonb status:text attempts:int4 lease_owner:text? fence:int8 "
        "created_at:timestamptz"
    ),
    "schema_migrations": (
        "version:text checksum_sha256:text applied_at:timestamptz"
    ),
    "tenant_quota": (
        "tenant_id:text max_assets:int4 max_open_jobs:int4 max_gpu_units:int4 "
        "updated_at:timestamptz"
    ),
}
KEYS = {
    ("schema_migrations", "p", "version"),
    ("assets", "p", "tenant_id asset_id"),
    ("jobs", "p", "job_id"),
    ("jobs", "u", "tenant_id idempotency_key"),
    ("outbox", "p", "event_id"),
    ("outbox", "u", "tenant_id idempotency_key event_type"),
    ("idempotency", "p", "tenant_id idempotency_key"),
    ("tenant_quota", "p", "tenant_id"),
}


def structure_issue(conn):
    rows = conn.execute(
        """SELECT c.relname, a.attname, t.typname, a.attnotnull
             FROM pg_catalog.pg_class c
             JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
             JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
            WHERE c.relnamespace = 'p4_release'::regnamespace
              AND c.relkind = 'r' AND c.relpersistence = 'p'
              AND t.typnamespace = 'pg_catalog'::regnamespace
              AND a.attnum > 0 AND NOT a.attisdropped"""
    ).fetchall()
    actual = {(table, f"{name}:{kind}" + ("" if required else "?"))
              for table, name, kind, required in rows if table in COLUMNS}
    expected = {(table, spec) for table, fields in COLUMNS.items() for spec in fields.split()}
    if actual != expected:
        return "COLUMN_LAYOUT_MISMATCH"
    keys = conn.execute(
        """SELECT c.relname, k.contype, string_agg(a.attname, ' ' ORDER BY col.pos)
             FROM pg_catalog.pg_constraint k
             JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
             CROSS JOIN LATERAL unnest(k.conkey) WITH ORDINALITY col(num, pos)
             JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum = col.num
            WHERE c.relnamespace = 'p4_release'::regnamespace
              AND k.contype IN ('p', 'u') AND k.convalidated AND NOT k.condeferrable
            GROUP BY c.relname, k.oid, k.contype"""
    ).fetchall()
    if not KEYS.issubset(keys):
        return "REQUIRED_KEY_MISSING"
    return None


def inspect_source(conn):
    expected = {
        name: hashlib.sha256((MIGRATIONS / f"{name}.sql").read_bytes()).hexdigest()
        for name in SOURCE
    }
    versions = conn.execute(
        "SELECT version, checksum_sha256 FROM p4_release.schema_migrations"
    ).fetchall()
    if len(versions) != len(expected) or dict(versions) != expected:
        return {"state": "HOLD", "reason": "EXPECTED_EXACT_0002_SOURCE"}
    if conn.execute(
        """SELECT EXISTS (
             SELECT 1 FROM pg_catalog.pg_attribute
             WHERE attrelid = 'p4_release.outbox'::regclass
               AND attname = 'lease_expires_at' AND NOT attisdropped
           )"""
    ).fetchone()[0]:
        return {"state": "HOLD", "reason": "UNEXPECTED_LEASE_EXPIRY_COLUMN"}
    issue = structure_issue(conn)
    if issue:
        return {"state": "HOLD", "reason": issue}
    if conn.execute(
        "SELECT EXISTS (SELECT 1 FROM p4_release.jobs WHERE state = 'LEASED')"
    ).fetchone()[0]:
        return {"state": "HOLD", "reason": "ACTIVE_JOB_LEASE"}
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
                    "SELECT row_security_active('p4_release.jobs'::regclass) OR "
                    "row_security_active('p4_release.outbox'::regclass) OR "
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
