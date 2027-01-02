"""routers/release_lifecycle.py — P4 typed release/asset lifecycle API.

Distinct, honest lifecycle states. Publication, runtime, evaluation,
execution authorization and verification are five separate facts. This
module never collapses them into one green badge and never reports a
scientific or revenue result.

    GET  /api/a11oy/v1/release-lifecycle/schema
    GET  /api/a11oy/v1/release-lifecycle/ready
    GET  /api/a11oy/v1/release-lifecycle/assets
    GET  /api/a11oy/v1/release-lifecycle/assets/{asset_id}
    POST /api/a11oy/v1/release-lifecycle/assets
    POST /api/a11oy/v1/release-lifecycle/assets/{asset_id}/source
    POST /api/a11oy/v1/release-lifecycle/assets/{asset_id}/publish
    POST /api/a11oy/v1/release-lifecycle/assets/{asset_id}/runs
    POST /api/a11oy/v1/release-lifecycle/assets/{asset_id}/evaluate
    POST /api/a11oy/v1/release-lifecycle/assets/{asset_id}/authorize-execution
    POST /api/a11oy/v1/release-lifecycle/assets/{asset_id}/execution-proof
    POST /api/a11oy/v1/release-lifecycle/assets/{asset_id}/verify
    POST /api/a11oy/v1/release-lifecycle/assets/{asset_id}/rollback
    POST /api/a11oy/v1/release-lifecycle/jobs/{job_id}/claim
    POST /api/a11oy/v1/release-lifecycle/jobs/{job_id}/complete
    GET  /release-lifecycle

Tenant identity comes from a bearer token mapped by A11OY_P4_TENANT_TOKENS
(JSON object token -> tenant). A missing map fails closed. A caller cannot
select another tenant by header.

PostgreSQL schema p4_release is additive and separate from the platform
Drizzle journal (database lane) and from memory_covenant tables.
Boot and request checks verify the applied version set without writing.
Migrations run only through the explicit migration command with a separate DSN.
Missing versions and checksum drift fail closed.

SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

MIGRATIONS_DIR = Path(__file__).resolve().parent / "p4_release_migrations"
EXPECTED_VERSIONS = (
    "0001_release_lifecycle",
    "0002_queued_run_state",
    "0003_outbox_dispatch_and_governed_proof",
    "0004_governed_run_nonce_ledger",
)
UI_PATH = Path(__file__).resolve().parent.parent / "pages" / "release-lifecycle.html"

LifecycleName = Literal[
    "PUBLISHED", "RUNNING", "EVALUATED", "EXECUTION_AUTHORIZED", "VERIFIED"
]
LIFECYCLE_ORDER: tuple[LifecycleName, ...] = (
    "PUBLISHED",
    "RUNNING",
    "EVALUATED",
    "EXECUTION_AUTHORIZED",
    "VERIFIED",
)

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_REV = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+/-]{0,127}$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AssetCreate(Strict):
    asset_id: str
    kind: Literal["model", "dataset", "kernel", "space", "service", "release"]
    source_revision: str
    artifact_sha256: str

    @field_validator("asset_id")
    @classmethod
    def _asset(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError("invalid asset_id")
        return v

    @field_validator("source_revision")
    @classmethod
    def _rev(cls, v: str) -> str:
        if not _REV.match(v):
            raise ValueError("invalid source_revision")
        return v

    @field_validator("artifact_sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not _SHA.match(v):
            raise ValueError("artifact_sha256 must be lowercase hex sha256")
        return v


class SourceMove(Strict):
    source_revision: str
    artifact_sha256: str

    @field_validator("source_revision")
    @classmethod
    def _rev(cls, v: str) -> str:
        if not _REV.match(v):
            raise ValueError("invalid source_revision")
        return v

    @field_validator("artifact_sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not _SHA.match(v):
            raise ValueError("artifact_sha256 must be lowercase hex sha256")
        return v


class PublishBody(Strict):
    source_revision: str
    artifact_sha256: str

    @field_validator("source_revision")
    @classmethod
    def _rev(cls, v: str) -> str:
        if not _REV.match(v):
            raise ValueError("invalid source_revision")
        return v

    @field_validator("artifact_sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not _SHA.match(v):
            raise ValueError("artifact_sha256 must be lowercase hex sha256")
        return v


class RunBody(Strict):
    source_revision: str
    gpu_required: bool = True
    gpu_units: int = Field(default=1, ge=0, le=64)


class EvaluateBody(Strict):
    source_revision: str
    artifact_sha256: str
    outcome: Literal["EVALUATED", "FAILED"]
    evidence_class: Literal["SYNTHETIC_FIXTURE", "REAL_EVALUATION"]

    @field_validator("artifact_sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not _SHA.match(v):
            raise ValueError("artifact_sha256 must be lowercase hex sha256")
        return v


class AuthorizeBody(Strict):
    source_revision: str
    key_id: str
    expires_at: datetime

    @field_validator("key_id")
    @classmethod
    def _key(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError("invalid key_id")
        return v


class ExecutionProofBody(Strict):
    source_revision: str
    artifact_sha256: str
    evidence_class: Literal["SYNTHETIC_FIXTURE", "REAL_EXECUTION"]
    proof_sha256: str
    # Required for REAL_EXECUTION: a custodian-signed governed execution export.
    governed_export: dict[str, Any] | None = None

    @field_validator("artifact_sha256", "proof_sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not _SHA.match(v):
            raise ValueError("sha256 must be lowercase hex")
        return v


class VerifyBody(Strict):
    source_revision: str
    artifact_sha256: str

    @field_validator("artifact_sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not _SHA.match(v):
            raise ValueError("artifact_sha256 must be lowercase hex sha256")
        return v


class RollbackBody(Strict):
    rollback_to_revision: str

    @field_validator("rollback_to_revision")
    @classmethod
    def _rev(cls, v: str) -> str:
        if not _REV.match(v):
            raise ValueError("invalid rollback_to_revision")
        return v


class ClaimBody(Strict):
    worker_id: str

    @field_validator("worker_id")
    @classmethod
    def _w(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError("invalid worker_id")
        return v


class CompleteBody(Strict):
    worker_id: str
    fence: int = Field(ge=1)
    outcome: Literal["COMPLETED", "FAILED"]


class StateFact(Strict):
    name: LifecycleName
    value: str
    tone: Literal["neutral", "attention", "negative", "positive"]
    reason: str


class AssetView(Strict):
    tenant_id: str
    asset_id: str
    kind: str
    source_revision: str
    artifact_sha256: str
    states: list[StateFact]
    rolled_back: bool
    rollback_from_revision: str | None
    rollback_to_revision: str | None
    stale: bool
    scientific_status: Literal["UNKNOWN"]
    revenue_status: Literal["UNKNOWN"]
    money: "MoneyStages"
    collapsed_badge: None = None
    evidence_note: str
    observed_at: datetime
    observation_valid_for_ms: int = Field(ge=0, le=15000)


class MoneyStages(Strict):
    """Quotes, payment requests, delivery receipts and settlements stay separate.

    This surface does not read a settlement ledger, so every stage is UNKNOWN
    and no settled amount is reported. A quote, a request or a receipt is not
    a settlement.
    """

    price_quote: Literal["UNKNOWN"] = "UNKNOWN"
    payment_request: Literal["UNKNOWN"] = "UNKNOWN"
    delivery_receipt: Literal["UNKNOWN"] = "UNKNOWN"
    settlement_record: Literal["UNKNOWN"] = "UNKNOWN"
    settled_amount: None = None


class SchemaStatus(Strict):
    ok: bool
    state: str
    expected_versions: list[str]
    applied_versions: list[str]
    detail: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def migration_files() -> list[tuple[str, Path, str]]:
    out = []
    for version in EXPECTED_VERSIONS:
        path = MIGRATIONS_DIR / f"{version}.sql"
        digest = _sha256_bytes(path.read_bytes())
        out.append((version, path, digest))
    return out


def dsn_from_env() -> str | None:
    return os.environ.get("A11OY_P4_DATABASE_URL") or None


def connect(dsn: str):
    import psycopg

    return psycopg.connect(dsn)


def _schema_verdict(expected, rows) -> SchemaStatus:
    applied = {row[0]: row[1] for row in rows}
    expected_map = {version: digest for version, _path, digest in expected}
    unknown = sorted(set(applied) - set(expected_map))
    drift = [version for version, digest in expected_map.items()
             if version in applied and applied[version] != digest]
    missing = [version for version in EXPECTED_VERSIONS if version not in applied]
    if unknown:
        state, detail = "SCHEMA_UNKNOWN_VERSION", "applied migration is not in the expected set: " + ",".join(unknown)
    elif drift:
        state, detail = "SCHEMA_CHECKSUM_DRIFT", "checksum drift for " + ",".join(drift)
    elif missing:
        state, detail = "SCHEMA_MISMATCH", "pending migrations require the explicit migration command"
    else:
        state, detail = "SCHEMA_CURRENT", "applied versions and checksums match"
    return SchemaStatus(ok=state == "SCHEMA_CURRENT", state=state,
                        expected_versions=list(EXPECTED_VERSIONS),
                        applied_versions=sorted(applied), detail=detail)


def verify_schema(dsn: str) -> SchemaStatus:
    """Verify the ledger in a read-only transaction; never apply migrations."""
    expected = migration_files()
    with connect(dsn) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        if conn.execute("SELECT to_regclass('p4_release.schema_migrations')").fetchone()[0] is None:
            return SchemaStatus(
                ok=False, state="SCHEMA_MISSING",
                expected_versions=list(EXPECTED_VERSIONS), applied_versions=[],
                detail="run the explicit migration command before serving P4",
            )
        rows = conn.execute(
            "SELECT version, checksum_sha256 FROM p4_release.schema_migrations ORDER BY version"
        ).fetchall()
    return _schema_verdict(expected, rows)


def apply_and_verify(dsn: str, *, lock_timeout_ms: int = 30_000,
                     statement_timeout_ms: int = 120_000) -> SchemaStatus:
    """Explicit migrator: serialize the complete transaction, then verify."""
    if lock_timeout_ms <= 0 or statement_timeout_ms <= 0:
        raise ValueError("migration timeouts must be positive")
    expected = migration_files()
    with connect(dsn) as conn:
        conn.execute("SELECT set_config('lock_timeout', %s, true)", (str(lock_timeout_ms) + "ms",))
        conn.execute("SELECT set_config('statement_timeout', %s, true)", (str(statement_timeout_ms) + "ms",))
        # One transaction-scoped P4 migration lease per database, before any DDL.
        conn.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (0x50345F4D494752,))
        if conn.execute("SELECT to_regclass('p4_release.schema_migrations')").fetchone()[0] is not None:
            rows = conn.execute(
                "SELECT version, checksum_sha256 FROM p4_release.schema_migrations ORDER BY version"
            ).fetchall()
            status = _schema_verdict(expected, rows)
            if status.state in ("SCHEMA_UNKNOWN_VERSION", "SCHEMA_CHECKSUM_DRIFT"):
                return status
            applied_versions = {row[0] for row in rows}
            if applied_versions != set(EXPECTED_VERSIONS[:len(applied_versions)]):
                return SchemaStatus(
                    ok=False, state="SCHEMA_NONCONTIGUOUS",
                    expected_versions=list(EXPECTED_VERSIONS),
                    applied_versions=sorted(applied_versions),
                    detail="migration history has gaps; reconcile it before upgrading",
                )
        conn.execute("CREATE SCHEMA IF NOT EXISTS p4_release")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS p4_release.schema_migrations (
                version text PRIMARY KEY,
                checksum_sha256 text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            )"""
        )
        rows = conn.execute(
            "SELECT version, checksum_sha256 FROM p4_release.schema_migrations"
        ).fetchall()
        applied = {row[0]: row[1] for row in rows}
        for version, path, digest in expected:
            if version not in applied:
                conn.execute(path.read_text())
                conn.execute(
                    """INSERT INTO p4_release.schema_migrations (version, checksum_sha256)
                       VALUES (%s, %s)""", (version, digest),
                )
        rows = conn.execute(
            "SELECT version, checksum_sha256 FROM p4_release.schema_migrations ORDER BY version"
        ).fetchall()
        status = _schema_verdict(expected, rows)
        if not status.ok:
            raise RuntimeError("P4 migration verification failed")
    return status


def tenant_tokens() -> dict[str, str]:
    raw = os.environ.get("A11OY_P4_TENANT_TOKENS", "")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for token, tenant in data.items():
        if not isinstance(token, str) or not isinstance(tenant, str) or not token or not tenant:
            continue
        # Bearer extraction strips edges; compare_digest accepts ASCII strings.
        # Reject unusable keys before they can mask a valid credential or raise.
        if token != token.strip() or not token.isascii() or not token.isprintable():
            continue
        # PostgreSQL UTF8 text cannot contain NUL or unpaired Unicode surrogates.
        if "\x00" in tenant:
            continue
        try:
            tenant.encode("utf-8")
        except UnicodeEncodeError:
            continue
        out[token] = tenant
    return out


def resolve_tenant(authorization: str | None) -> tuple[str | None, JSONResponse | None]:
    tokens = tenant_tokens()
    if not tokens:
        return None, _err(503, "TENANT_AUTH_UNCONFIGURED", "tenant token map is not configured")
    if not authorization or not authorization.startswith("Bearer "):
        return None, _err(401, "TENANT_AUTH_REQUIRED", "bearer token required")
    raw_token = authorization[len("Bearer ") :]
    if not raw_token.isascii() or not raw_token.isprintable():
        return None, _err(401, "TENANT_AUTH_INVALID", "bearer token rejected")
    # Preserve the existing ASCII-space normalization only after validation.
    token = raw_token.strip(" ")
    if not token:
        return None, _err(401, "TENANT_AUTH_INVALID", "bearer token rejected")
    tenant = None
    for known, mapped in tokens.items():
        if hmac.compare_digest(token, known):
            tenant = mapped
            break
    if tenant is None:
        return None, _err(401, "TENANT_AUTH_INVALID", "bearer token rejected")
    return tenant, None


def _err(status: int, code: str, detail: str, **extra: Any) -> JSONResponse:
    body = {"ok": False, "error": code, "detail": detail, **extra}
    return JSONResponse(body, status_code=status)


def _gpu_unit_test_mode() -> bool:
    """GPU override is allowed only while pytest is executing a unit test.

    Production mode never honors the override. Runtime never honors it when
    A11OY_P4_PRODUCTION is omitted or set to 0.
    """
    if (os.environ.get("A11OY_P4_PRODUCTION") or "").strip().lower() in {"1", "true", "yes"}:
        return False
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _gpu_production_restrictions() -> bool:
    """Production GPU probes refuse loopback and unsigned bodies.

    Pytest without A11OY_P4_PRODUCTION stays in the non-production probe path
    so local fixtures can keep loopback. Runtime with the flag omitted is
    production and fails closed.
    """
    if (os.environ.get("A11OY_P4_PRODUCTION") or "").strip().lower() in {"1", "true", "yes"}:
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return True


def _gpu_available() -> bool:
    """Probe forever-home live. Runtime never honors A11OY_P4_GPU_AVAILABLE.

    The override is accepted only in pytest/unit-test mode. Omitting
    A11OY_P4_PRODUCTION or setting it to 0 does not enable the override.
    Otherwise A11OY_P4_GPU_PROBE_URL is read with GET, redirects disabled,
    and a bounded timeout. Unconfigured, disallowed origin, unreachable,
    redirect, non-200, malformed, or a body that does not say
    gpu_available=true is unavailable.
    """
    if _gpu_unit_test_mode():
        override = os.environ.get("A11OY_P4_GPU_AVAILABLE")
        if override is not None and override != "":
            return override == "1"
    return _probe_forever_home_gpu()


def _probe_origin_allowed(url: str) -> bool:
    """Allow forever-home and its pinned Tailscale address.

    Loopback is accepted only outside production so pytest fixtures can serve
    a local probe. Production drops localhost and 127.0.0.1.
    """
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url)
        if parsed.port == 0:
            return False
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or "@" in parsed.netloc:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    allowed = {
        "forever-home",
        "forever-home.tail0b9937.ts.net",
        "100.113.110.60",
    }
    if not _gpu_production_restrictions():
        allowed.update({"localhost", "127.0.0.1"})
    return host in allowed


def _probe_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate GPU probe field")
        obj[key] = value
    return obj


def _invalid_number(value):
    raise ValueError("non-finite GPU probe value")


def _probe_forever_home_gpu() -> bool:
    url = (os.environ.get("A11OY_P4_GPU_PROBE_URL") or "").strip()
    if not _probe_origin_allowed(url):
        return False
    try:
        timeout = float(os.environ.get("A11OY_P4_GPU_PROBE_TIMEOUT", "2"))
    except ValueError:
        return False
    if not math.isfinite(timeout) or timeout <= 0:
        return False
    timeout = min(max(timeout, 0.1), 10.0)
    headers = {"Accept": "application/json"}
    token = os.environ.get("A11OY_P4_GPU_PROBE_TOKEN", "")
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        import httpx
    except ImportError:
        return False
    try:
        headers["Accept-Encoding"] = "identity"
        with httpx.stream("GET", url, headers=headers, timeout=timeout,
                          follow_redirects=False, trust_env=False) as resp:
            if resp.status_code != 200 or resp.headers.get("content-encoding", "identity").lower() != "identity":
                return False
            raw = bytearray()
            for chunk in resp.iter_raw(chunk_size=8192):
                if len(raw) + len(chunk) > 65536:
                    return False
                raw.extend(chunk)
        body = json.loads(raw, object_pairs_hook=_probe_object, parse_constant=_invalid_number)
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, OSError, ValueError, RecursionError):
        return False
    if not (isinstance(body, dict) and body.get("gpu_available") is True):
        return False
    # No forever-home GPU probe signing scheme is present in this repo.
    # Production therefore treats an unsigned JSON body as unavailable.
    if _gpu_production_restrictions():
        return False
    return True


def _quota_defaults() -> tuple[int, int, int]:
    return (
        int(os.environ.get("A11OY_P4_MAX_ASSETS", "50")),
        int(os.environ.get("A11OY_P4_MAX_OPEN_JOBS", "10")),
        int(os.environ.get("A11OY_P4_MAX_GPU_UNITS", "4")),
    )


def _ensure_quota(conn, tenant: str) -> tuple[int, int, int]:
    row = conn.execute(
        "SELECT max_assets, max_open_jobs, max_gpu_units FROM p4_release.tenant_quota WHERE tenant_id = %s",
        (tenant,),
    ).fetchone()
    if row:
        return int(row[0]), int(row[1]), int(row[2])
    defaults = _quota_defaults()
    conn.execute(
        """INSERT INTO p4_release.tenant_quota (tenant_id, max_assets, max_open_jobs, max_gpu_units)
           VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id) DO NOTHING""",
        (tenant, *defaults),
    )
    row = conn.execute(
        "SELECT max_assets, max_open_jobs, max_gpu_units FROM p4_release.tenant_quota WHERE tenant_id = %s",
        (tenant,),
    ).fetchone()
    return int(row[0]), int(row[1]), int(row[2])


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def project(row: dict[str, Any]) -> AssetView:
    now = _now()
    current_rev = row["source_revision"]
    current_sha = row["artifact_sha256"]
    rolled = bool(row["rolled_back"])

    if row["published"] and row["published_revision"] == current_rev and row["published_sha256"] == current_sha:
        published = ("PUBLISHED", "neutral", "artifact published at the current source revision")
    elif row["published"]:
        published = ("STALE", "attention", "published revision is not the current source revision")
    else:
        published = ("NOT_PUBLISHED", "neutral", "no publication recorded")

    running_state = row["running_state"]
    if rolled or running_state == "ROLLED_BACK":
        running = ("ROLLED_BACK", "attention", "runtime was rolled back")
    elif running_state == "GPU_UNAVAILABLE":
        running = ("GPU_UNAVAILABLE", "negative", "GPU was unavailable; run did not succeed")
    elif running_state == "QUEUED" and row["runtime_revision"] == current_rev:
        running = ("QUEUED", "neutral", "run is queued; no worker has completed it")
    elif running_state == "QUEUED":
        running = ("STALE", "attention", "queued run was for a different source revision")
    elif running_state == "RUNNING" and row["runtime_revision"] == current_rev and not rolled:
        running = ("RUNNING", "neutral", "runtime revision matches current source")
    elif running_state == "RUNNING":
        running = ("STALE", "attention", "runtime revision does not match current source")
    elif running_state == "STOPPED":
        running = ("STOPPED", "neutral", "runtime stopped")
    else:
        running = ("NOT_RUNNING", "neutral", "no runtime recorded")

    eval_state = row["evaluated_state"]
    eval_matches = (
        row["evaluated_revision"] == current_rev and row["evaluated_sha256"] == current_sha
    )
    if eval_state == "EVALUATED" and eval_matches and not rolled:
        klass = row["evaluation_evidence_class"] or "UNKNOWN"
        evaluated = ("EVALUATED", "neutral", f"evaluation recorded ({klass}); not a superiority claim")
    elif eval_state in ("EVALUATED", "FAILED") and not eval_matches:
        evaluated = ("STALE", "attention", "evaluation was for a different revision or digest")
    elif eval_state == "FAILED":
        evaluated = ("FAILED", "negative", "evaluation failed")
    elif rolled and eval_state == "EVALUATED":
        evaluated = ("STALE", "attention", "rollback invalidated the evaluation binding")
    else:
        evaluated = ("NOT_EVALUATED", "neutral", "no evaluation recorded")

    expires = _aware(row["authorization_expires_at"])
    if row["authorization_revoked"]:
        authorized = ("REVOKED", "negative", "execution authorization revoked")
    elif row["execution_authorized"] and expires is None:
        authorized = ("NOT_AUTHORIZED", "attention", "execution authorization has no expiry")
    elif row["execution_authorized"] and expires <= now:
        authorized = ("EXPIRED", "attention", "execution authorization expired")
    elif (
        row["execution_authorized"]
        and row["authorization_revision"] == current_rev
        and not rolled
    ):
        authorized = ("AUTHORIZED", "neutral", "independent execution authorization is current")
    elif row["execution_authorized"]:
        authorized = ("STALE", "attention", "authorization is not bound to the current revision")
    else:
        authorized = ("NOT_AUTHORIZED", "neutral", "execution is not authorized")

    # A read observation cannot outlive the execution authorization it displays.
    observation_ms = 15000
    if authorized[0] == "AUTHORIZED":
        observation_ms = max(0, min(observation_ms, int((expires - now).total_seconds() * 1000)))

    proof_real = (
        row["execution_evidence_class"] == "REAL_EXECUTION"
        and bool(row.get("governed_export_sha256"))
    )
    proof_matches = (
        row["execution_proof_revision"] == current_rev
        and row["execution_proof_sha256"] == current_sha
    )
    verified_matches = (
        row["verified"]
        and row["verified_revision"] == current_rev
        and row["verified_sha256"] == current_sha
    )
    if rolled:
        verified = ("ROLLED_BACK", "attention", "rollback clears verification")
    elif verified_matches and proof_real and proof_matches and authorized[0] == "AUTHORIZED" and observation_ms > 0 and evaluated[0] == "EVALUATED" and published[0] == "PUBLISHED" and running[0] == "RUNNING":
        verified = ("VERIFIED", "positive", "independent verification bound to current revision and real execution proof")
    elif row["verified"] and not verified_matches:
        verified = ("STALE", "attention", "verification was bound to a previous revision or digest")
    elif row["execution_evidence_class"] == "SYNTHETIC_FIXTURE":
        verified = ("NOT_VERIFIED", "neutral", "synthetic fixture is not real execution evidence")
    else:
        verified = ("NOT_VERIFIED", "neutral", "verification requirements are not all satisfied")

    stale = any(item[0] == "STALE" for item in (published, running, evaluated, authorized, verified))
    facts = []
    for name, item in zip(LIFECYCLE_ORDER, (published, running, evaluated, authorized, verified)):
        facts.append(StateFact(name=name, value=item[0], tone=item[1], reason=item[2]))
    return AssetView(
        tenant_id=row["tenant_id"],
        asset_id=row["asset_id"],
        kind=row["kind"],
        source_revision=current_rev,
        artifact_sha256=current_sha,
        states=facts,
        rolled_back=rolled,
        rollback_from_revision=row["rollback_from_revision"],
        rollback_to_revision=row["rollback_to_revision"],
        stale=stale,
        scientific_status="UNKNOWN",
        revenue_status="UNKNOWN",
        money=MoneyStages(),
        collapsed_badge=None,
        evidence_note="Publication, metadata and synthetic fixtures are not production verification.",
        observed_at=now,
        observation_valid_for_ms=observation_ms,
    )


_ASSET_COLS = """tenant_id, asset_id, kind, source_revision, artifact_sha256,
    published, published_revision, published_sha256, running_state, runtime_revision,
    evaluated_state, evaluated_revision, evaluated_sha256, evaluation_evidence_class,
    execution_authorized, authorization_revision, authorization_key_id,
    authorization_expires_at, authorization_revoked, execution_proof_revision,
    execution_proof_sha256, execution_evidence_class, governed_export_sha256,
    governed_export_key_id, governed_export_json, verified, verified_revision,
    verified_sha256, rolled_back, rollback_from_revision, rollback_to_revision"""


def _row_dict(cur, row) -> dict[str, Any]:
    names = [d.name for d in cur.description]
    return dict(zip(names, row))


def _load_asset(conn, tenant: str, asset_id: str, for_update: bool = False) -> dict[str, Any] | None:
    lock = " FOR UPDATE" if for_update else ""
    cur = conn.execute(
        f"SELECT {_ASSET_COLS} FROM p4_release.assets WHERE tenant_id = %s AND asset_id = %s{lock}",
        (tenant, asset_id),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return _row_dict(cur, row)


def _asset_exists_elsewhere(conn, tenant: str, asset_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM p4_release.assets WHERE asset_id = %s AND tenant_id <> %s LIMIT 1",
        (asset_id, tenant),
    ).fetchone()
    return row is not None


def _enqueue(conn, tenant: str, asset_id: str, event_type: str, idem: str, payload: dict) -> None:
    conn.execute(
        """INSERT INTO p4_release.outbox
           (event_id, tenant_id, asset_id, event_type, idempotency_key, payload_json)
           VALUES (%s, %s, %s, %s, %s, %s::jsonb)
           ON CONFLICT (tenant_id, idempotency_key, event_type) DO NOTHING""",
        (str(uuid.uuid4()), tenant, asset_id, event_type, idem, json.dumps(payload)),
    )


def _idem_lookup(conn, tenant: str, key: str, request_sha: str):
    row = conn.execute(
        """SELECT request_sha256, response_status, response_json
           FROM p4_release.idempotency WHERE tenant_id = %s AND idempotency_key = %s""",
        (tenant, key),
    ).fetchone()
    if row is None:
        return None
    if row[0] != request_sha:
        return _err(409, "IDEMPOTENCY_CONFLICT", "idempotency key reused with a different request")
    payload = row[2]
    if isinstance(payload, str):
        payload = json.loads(payload)
    return JSONResponse(payload, status_code=int(row[1]))


def _idem_store(conn, tenant: str, key: str, request_sha: str, status: int, payload: dict) -> None:
    conn.execute(
        """INSERT INTO p4_release.idempotency
           (tenant_id, idempotency_key, request_sha256, response_status, response_json)
           VALUES (%s, %s, %s, %s, %s::jsonb)
           ON CONFLICT (tenant_id, idempotency_key) DO NOTHING""",
        (tenant, key, request_sha, status, json.dumps(payload, default=str)),
    )


def _governed_proof_still_valid(row: dict[str, Any]) -> bool:
    """Re-verify the stored governed export at verification time (key revocation, drift)."""
    stored = row.get("governed_export_json")
    if not stored or not row.get("governed_export_sha256"):
        return False
    if isinstance(stored, str):
        try:
            stored = json.loads(stored)
        except ValueError:
            return False
    from routers import p4_governed_proof

    try:
        checked = p4_governed_proof.verify_governed_export(
            stored, tenant_id=row["tenant_id"], source_revision=row["source_revision"]
        )
    except p4_governed_proof.ProofRejected:
        return False
    return checked["export_sha256"] == row["governed_export_sha256"]


def _view_payload(view: AssetView) -> dict:
    return json.loads(view.model_dump_json())


def register(app: FastAPI) -> dict[str, Any]:
    boot: dict[str, Any] = {"checked": False, "status": None}

    def schema_status() -> SchemaStatus:
        dsn = dsn_from_env()
        if not dsn:
            return SchemaStatus(
                ok=False,
                state="DB_UNCONFIGURED",
                expected_versions=list(EXPECTED_VERSIONS),
                applied_versions=[],
                detail="A11OY_P4_DATABASE_URL is not set",
            )
        try:
            return verify_schema(dsn)
        except Exception as exc:
            return SchemaStatus(
                ok=False,
                state="DB_UNAVAILABLE",
                expected_versions=list(EXPECTED_VERSIONS),
                applied_versions=[],
                detail=type(exc).__name__,
            )

    @app.on_event("startup")
    def _boot_verify() -> None:
        status = schema_status()
        boot["checked"] = True
        boot["status"] = status.model_dump()
        if not status.ok:
            print(f"[a11oy] p4 release lifecycle schema not ready: {status.state}", flush=True)

    def require_db() -> tuple[str | None, JSONResponse | None]:
        status = schema_status()
        boot["checked"] = True
        boot["status"] = status.model_dump()
        if not status.ok:
            return None, _err(503, status.state, status.detail, schema=status.model_dump())
        return dsn_from_env(), None

    def auth(authorization: str | None):
        return resolve_tenant(authorization)

    async def read_model(request: Request, model):
        try:
            body = await request.json()
        except Exception:
            return None, _err(400, "MALFORMED_JSON", "request body is not JSON")
        try:
            return model.model_validate(body), None
        except Exception as exc:
            return None, _err(422, "SCHEMA_INVALID", str(exc))

    def idem_key(value: str | None):
        if not value or not _ID.match(value):
            return None, _err(400, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header required")
        return value, None

    @app.get("/szl-release-lifecycle.js")
    async def release_lifecycle_script():
        # The production image copies console/ to static/, and /assets/* is served
        # from there. Keep this legacy alias working in both layouts.
        root = Path(__file__).resolve().parent.parent
        script = next(
            (
                candidate
                for candidate in (
                    root / "console" / "assets" / "szl-release-lifecycle.js",
                    root / "static" / "assets" / "szl-release-lifecycle.js",
                )
                if candidate.is_file()
            ),
            None,
        )
        if script is not None:
            return FileResponse(script, media_type="application/javascript")
        return _err(503, "UI_UNAVAILABLE", "release lifecycle script is not installed")

    @app.get("/release-lifecycle")
    async def release_lifecycle_page():
        if UI_PATH.is_file():
            return FileResponse(UI_PATH, media_type="text/html")
        return _err(503, "UI_UNAVAILABLE", "release lifecycle page is not installed")

    @app.get("/api/a11oy/v1/release-lifecycle/schema")
    async def lifecycle_schema():
        status = schema_status()
        return JSONResponse(status.model_dump(), status_code=200 if status.ok else 503)

    @app.get("/api/a11oy/v1/release-lifecycle/ready")
    async def lifecycle_ready():
        status = schema_status()
        auth_configured = bool(tenant_tokens())
        ready = status.ok and auth_configured
        return JSONResponse(
            {
                "ok": ready,
                "schema": status.model_dump(),
                "auth": {
                    "state": "TENANT_AUTH_CONFIGURED" if auth_configured else "TENANT_AUTH_UNCONFIGURED",
                },
                "gpu_available": _gpu_available(),
                "states": list(LIFECYCLE_ORDER),
                "scientific_status": "UNKNOWN",
                "revenue_status": "UNKNOWN",
                "money": MoneyStages().model_dump(),
            },
            status_code=200 if ready else 503,
            headers={"Cache-Control": "no-store, private"},
        )

    @app.get("/api/a11oy/v1/release-lifecycle/assets")
    async def list_assets(authorization: str | None = Header(default=None)):
        tenant, err = auth(authorization)
        if err:
            return err
        dsn, err = require_db()
        if err:
            return err
        with connect(dsn) as conn:
            cur = conn.execute(
                f"SELECT {_ASSET_COLS} FROM p4_release.assets WHERE tenant_id = %s ORDER BY asset_id",
                (tenant,),
            )
            rows = [_row_dict(cur, r) for r in cur.fetchall()]
        views = [_view_payload(project(r)) for r in rows]
        return JSONResponse(
            {"ok": True, "tenant_id": tenant, "assets": views, "collapsed_badge": None},
            headers={"Cache-Control": "no-store, private"},
        )

    @app.get("/api/a11oy/v1/release-lifecycle/assets/{asset_id}")
    async def get_asset(asset_id: str, authorization: str | None = Header(default=None)):
        tenant, err = auth(authorization)
        if err:
            return err
        dsn, err = require_db()
        if err:
            return err
        with connect(dsn) as conn:
            row = _load_asset(conn, tenant, asset_id)
            if row is None:
                if _asset_exists_elsewhere(conn, tenant, asset_id):
                    return _err(403, "WRONG_TENANT", "asset is not visible to this tenant")
                return _err(404, "NOT_FOUND", "asset not found")
        return JSONResponse(
            {"ok": True, "asset": _view_payload(project(row))},
            headers={"Cache-Control": "no-store, private"},
        )

    def mutate(tenant: str, key: str, request_obj: dict, fn):
        dsn, err = require_db()
        if err:
            return err
        request_sha = _sha256_bytes(_canonical(request_obj))
        with connect(dsn) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (tenant + ":" + key,))
            replay = _idem_lookup(conn, tenant, key, request_sha)
            if replay is not None:
                return replay
            status, payload = fn(conn)
            if status < 500 or status == 503:
                _idem_store(conn, tenant, key, request_sha, status, payload)
            conn.commit()
            return JSONResponse(payload, status_code=status)

    @app.post("/api/a11oy/v1/release-lifecycle/assets")
    async def create_asset(
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, AssetCreate)
        if err:
            return err

        def fn(conn):
            max_assets, _jobs, _gpu = _ensure_quota(conn, tenant)
            count = conn.execute(
                "SELECT count(*) FROM p4_release.assets WHERE tenant_id = %s", (tenant,)
            ).fetchone()[0]
            existing = _load_asset(conn, tenant, body.asset_id)
            if existing is None and count >= max_assets:
                return 429, {"ok": False, "error": "QUOTA_EXCEEDED", "detail": "asset quota exceeded"}
            if existing is not None:
                return 409, {"ok": False, "error": "ASSET_EXISTS", "detail": "asset already exists"}
            conn.execute(
                """INSERT INTO p4_release.assets
                   (tenant_id, asset_id, kind, source_revision, artifact_sha256)
                   VALUES (%s, %s, %s, %s, %s)""",
                (tenant, body.asset_id, body.kind, body.source_revision, body.artifact_sha256),
            )
            _enqueue(conn, tenant, body.asset_id, "ASSET_CREATED", key, {"asset_id": body.asset_id})
            row = _load_asset(conn, tenant, body.asset_id)
            return 201, {"ok": True, "asset": _view_payload(project(row))}

        return mutate(tenant, key, {"op": "create", **body.model_dump()}, fn)

    def owned(conn, tenant, asset_id):
        row = _load_asset(conn, tenant, asset_id, for_update=True)
        if row is None:
            if _asset_exists_elsewhere(conn, tenant, asset_id):
                return None, (403, {"ok": False, "error": "WRONG_TENANT", "detail": "asset is not visible to this tenant"})
            return None, (404, {"ok": False, "error": "NOT_FOUND", "detail": "asset not found"})
        return row, None

    @app.post("/api/a11oy/v1/release-lifecycle/assets/{asset_id}/source")
    async def move_source(
        asset_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, SourceMove)
        if err:
            return err

        def fn(conn):
            row, bad = owned(conn, tenant, asset_id)
            if bad:
                return bad
            conn.execute(
                """UPDATE p4_release.assets
                   SET source_revision = %s, artifact_sha256 = %s, verified = false, updated_at = now()
                   WHERE tenant_id = %s AND asset_id = %s""",
                (body.source_revision, body.artifact_sha256, tenant, asset_id),
            )
            _enqueue(conn, tenant, asset_id, "SOURCE_MOVED", key, {"source_revision": body.source_revision})
            return 200, {"ok": True, "asset": _view_payload(project(_load_asset(conn, tenant, asset_id)))}

        return mutate(tenant, key, {"op": "source", "asset_id": asset_id, **body.model_dump()}, fn)

    @app.post("/api/a11oy/v1/release-lifecycle/assets/{asset_id}/publish")
    async def publish(
        asset_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, PublishBody)
        if err:
            return err

        def fn(conn):
            row, bad = owned(conn, tenant, asset_id)
            if bad:
                return bad
            if body.source_revision != row["source_revision"] or body.artifact_sha256 != row["artifact_sha256"]:
                return 409, {"ok": False, "error": "REVISION_MISMATCH", "detail": "publish must bind the current source revision and digest"}
            conn.execute(
                """UPDATE p4_release.assets
                   SET published = true, published_revision = %s, published_sha256 = %s,
                       rolled_back = false, updated_at = now()
                   WHERE tenant_id = %s AND asset_id = %s""",
                (body.source_revision, body.artifact_sha256, tenant, asset_id),
            )
            _enqueue(conn, tenant, asset_id, "PUBLISHED", key, {"revision": body.source_revision})
            return 200, {"ok": True, "asset": _view_payload(project(_load_asset(conn, tenant, asset_id)))}

        return mutate(tenant, key, {"op": "publish", "asset_id": asset_id, **body.model_dump()}, fn)

    @app.post("/api/a11oy/v1/release-lifecycle/assets/{asset_id}/runs")
    async def start_run(
        asset_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, RunBody)
        if err:
            return err

        def fn(conn):
            row, bad = owned(conn, tenant, asset_id)
            if bad:
                return bad
            if body.source_revision != row["source_revision"]:
                return 409, {"ok": False, "error": "REVISION_MISMATCH", "detail": "run must bind the current source revision"}
            _max_assets, max_jobs, max_gpu = _ensure_quota(conn, tenant)
            open_jobs = conn.execute(
                """SELECT count(*) FROM p4_release.jobs
                   WHERE tenant_id = %s AND state IN ('QUEUED','LEASED')""",
                (tenant,),
            ).fetchone()[0]
            if open_jobs >= max_jobs:
                return 429, {"ok": False, "error": "QUOTA_EXCEEDED", "detail": "open job quota exceeded"}
            gpu_units = body.gpu_units if body.gpu_required else 0
            if body.gpu_required and not _gpu_available():
                job_id = str(uuid.uuid4())
                conn.execute(
                    """INSERT INTO p4_release.jobs
                       (job_id, tenant_id, asset_id, idempotency_key, job_kind, state, gpu_units)
                       VALUES (%s, %s, %s, %s, 'RUN', 'GPU_UNAVAILABLE', %s)""",
                    (job_id, tenant, asset_id, key, gpu_units),
                )
                conn.execute(
                    """UPDATE p4_release.assets
                       SET running_state = 'GPU_UNAVAILABLE', runtime_revision = NULL,
                           verified = false, updated_at = now()
                       WHERE tenant_id = %s AND asset_id = %s""",
                    (tenant, asset_id),
                )
                _enqueue(conn, tenant, asset_id, "GPU_UNAVAILABLE", key, {"job_id": job_id})
                view = _view_payload(project(_load_asset(conn, tenant, asset_id)))
                return 503, {
                    "ok": False,
                    "error": "GPU_UNAVAILABLE",
                    "detail": "GPU is unavailable; run was not started",
                    "job_id": job_id,
                    "asset": view,
                }
            used = conn.execute(
                """SELECT coalesce(sum(gpu_units), 0) FROM p4_release.jobs
                   WHERE tenant_id = %s AND state IN ('QUEUED','LEASED')""",
                (tenant,),
            ).fetchone()[0]
            if gpu_units and int(used) + gpu_units > max_gpu:
                return 429, {"ok": False, "error": "QUOTA_EXCEEDED", "detail": "GPU unit quota exceeded"}
            job_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO p4_release.jobs
                   (job_id, tenant_id, asset_id, idempotency_key, job_kind, state, gpu_units, source_revision)
                   VALUES (%s, %s, %s, %s, 'RUN', 'QUEUED', %s, %s)""",
                (job_id, tenant, asset_id, key, gpu_units, body.source_revision),
            )
            conn.execute(
                """UPDATE p4_release.assets
                   SET running_state = 'QUEUED', runtime_revision = %s, rolled_back = false,
                       verified = false, updated_at = now()
                   WHERE tenant_id = %s AND asset_id = %s""",
                (body.source_revision, tenant, asset_id),
            )
            _enqueue(conn, tenant, asset_id, "RUN_QUEUED", key, {"job_id": job_id})
            return 202, {
                "ok": True,
                "job_id": job_id,
                "job_state": "QUEUED",
                "asset": _view_payload(project(_load_asset(conn, tenant, asset_id))),
            }

        return mutate(tenant, key, {"op": "run", "asset_id": asset_id, **body.model_dump()}, fn)

    @app.post("/api/a11oy/v1/release-lifecycle/assets/{asset_id}/evaluate")
    async def evaluate(
        asset_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, EvaluateBody)
        if err:
            return err

        def fn(conn):
            row, bad = owned(conn, tenant, asset_id)
            if bad:
                return bad
            if body.source_revision != row["source_revision"] or body.artifact_sha256 != row["artifact_sha256"]:
                return 409, {"ok": False, "error": "REVISION_MISMATCH", "detail": "evaluation must bind the current revision and digest"}
            conn.execute(
                """UPDATE p4_release.assets
                   SET evaluated_state = %s, evaluated_revision = %s, evaluated_sha256 = %s,
                       evaluation_evidence_class = %s, verified = false, updated_at = now()
                   WHERE tenant_id = %s AND asset_id = %s""",
                (body.outcome, body.source_revision, body.artifact_sha256, body.evidence_class, tenant, asset_id),
            )
            _enqueue(conn, tenant, asset_id, "EVALUATED", key, {"outcome": body.outcome, "evidence_class": body.evidence_class})
            return 200, {"ok": True, "asset": _view_payload(project(_load_asset(conn, tenant, asset_id)))}

        return mutate(tenant, key, {"op": "evaluate", "asset_id": asset_id, **body.model_dump()}, fn)

    @app.post("/api/a11oy/v1/release-lifecycle/assets/{asset_id}/authorize-execution")
    async def authorize(
        asset_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, AuthorizeBody)
        if err:
            return err

        def fn(conn):
            row, bad = owned(conn, tenant, asset_id)
            if bad:
                return bad
            if body.source_revision != row["source_revision"]:
                return 409, {"ok": False, "error": "REVISION_MISMATCH", "detail": "authorization must bind the current revision"}
            expires = _aware(body.expires_at)
            if expires <= _now():
                return 409, {"ok": False, "error": "APPROVAL_EXPIRED", "detail": "authorization expiry is not in the future"}
            conn.execute(
                """UPDATE p4_release.assets
                   SET execution_authorized = true, authorization_revision = %s,
                       authorization_key_id = %s, authorization_expires_at = %s,
                       authorization_revoked = false, updated_at = now()
                   WHERE tenant_id = %s AND asset_id = %s""",
                (body.source_revision, body.key_id, expires, tenant, asset_id),
            )
            _enqueue(conn, tenant, asset_id, "EXECUTION_AUTHORIZED", key, {"key_id": body.key_id})
            return 200, {"ok": True, "asset": _view_payload(project(_load_asset(conn, tenant, asset_id)))}

        return mutate(
            tenant,
            key,
            {"op": "authorize", "asset_id": asset_id, **json.loads(body.model_dump_json())},
            fn,
        )

    @app.post("/api/a11oy/v1/release-lifecycle/assets/{asset_id}/execution-proof")
    async def execution_proof(
        asset_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, ExecutionProofBody)
        if err:
            return err

        def fn(conn):
            row, bad = owned(conn, tenant, asset_id)
            if bad:
                return bad
            if body.source_revision != row["source_revision"] or body.artifact_sha256 != row["artifact_sha256"]:
                return 409, {"ok": False, "error": "REVISION_MISMATCH", "detail": "execution proof must bind the current revision and digest"}
            governed_sha = None
            governed_key = None
            governed_json = None
            if body.evidence_class == "REAL_EXECUTION":
                from routers import p4_governed_proof

                try:
                    checked = p4_governed_proof.verify_governed_export(
                        body.governed_export, tenant_id=tenant, source_revision=row["source_revision"]
                    )
                except p4_governed_proof.ProofRejected as exc:
                    return 409, {
                        "ok": False,
                        "error": "GOVERNED_EXECUTION_PROOF_REQUIRED",
                        "reason": exc.code,
                        "detail": "REAL_EXECUTION requires a live szl.governed-operator-export/v1 with separate custodian and runtime keys",
                    }
                governed_sha = checked["export_sha256"]
                governed_key = checked["key_id"]
                governed_json = json.dumps(body.governed_export, sort_keys=True)
                try:
                    p4_governed_proof.consume_run_nonce(
                        conn,
                        tenant_id=tenant,
                        run_nonce=checked["run_nonce"],
                        asset_id=asset_id,
                        export_sha256=governed_sha,
                    )
                except p4_governed_proof.ProofRejected as exc:
                    return 409, {
                        "ok": False,
                        "error": "GOVERNED_EXECUTION_PROOF_REQUIRED",
                        "reason": exc.code,
                        "detail": "REAL_EXECUTION requires a live szl.governed-operator-export/v1 with separate custodian and runtime keys",
                    }
            conn.execute(
                """UPDATE p4_release.assets
                   SET execution_proof_revision = %s, execution_proof_sha256 = %s,
                       execution_evidence_class = %s, governed_export_sha256 = %s,
                       governed_export_key_id = %s, governed_export_json = %s::jsonb,
                       verified = false, updated_at = now()
                   WHERE tenant_id = %s AND asset_id = %s""",
                (
                    body.source_revision,
                    body.artifact_sha256,
                    body.evidence_class,
                    governed_sha,
                    governed_key,
                    governed_json,
                    tenant,
                    asset_id,
                ),
            )
            _enqueue(conn, tenant, asset_id, "EXECUTION_PROOF", key, {"evidence_class": body.evidence_class})
            return 200, {"ok": True, "asset": _view_payload(project(_load_asset(conn, tenant, asset_id)))}

        return mutate(tenant, key, {"op": "proof", "asset_id": asset_id, **body.model_dump()}, fn)

    @app.post("/api/a11oy/v1/release-lifecycle/assets/{asset_id}/verify")
    async def verify(
        asset_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, VerifyBody)
        if err:
            return err

        def fn(conn):
            row, bad = owned(conn, tenant, asset_id)
            if bad:
                return bad
            view = project(row)
            states = {s.name: s.value for s in view.states}
            reasons = []
            if body.source_revision != row["source_revision"] or body.artifact_sha256 != row["artifact_sha256"]:
                reasons.append("REVISION_MISMATCH")
            if states["PUBLISHED"] != "PUBLISHED":
                reasons.append("NOT_PUBLISHED")
            if states["RUNNING"] != "RUNNING":
                reasons.append("NOT_RUNNING")
            if states["EVALUATED"] != "EVALUATED":
                reasons.append("NOT_EVALUATED")
            if states["EXECUTION_AUTHORIZED"] != "AUTHORIZED":
                reasons.append("NOT_AUTHORIZED")
            if row["execution_evidence_class"] != "REAL_EXECUTION":
                reasons.append("REAL_EXECUTION_PROOF_REQUIRED")
            elif not _governed_proof_still_valid(row):
                reasons.append("GOVERNED_EXECUTION_PROOF_REQUIRED")
            if row["execution_proof_revision"] != row["source_revision"] or row["execution_proof_sha256"] != row["artifact_sha256"]:
                reasons.append("EXECUTION_PROOF_NOT_BOUND")
            if row["rolled_back"]:
                reasons.append("ROLLED_BACK")
            if reasons:
                return 409, {
                    "ok": False,
                    "error": "NOT_VERIFIED",
                    "reasons": reasons,
                    "asset": _view_payload(project(row)),
                }
            conn.execute(
                """UPDATE p4_release.assets
                   SET verified = true, verified_revision = %s, verified_sha256 = %s, updated_at = now()
                   WHERE tenant_id = %s AND asset_id = %s""",
                (row["source_revision"], row["artifact_sha256"], tenant, asset_id),
            )
            _enqueue(conn, tenant, asset_id, "VERIFIED", key, {"revision": row["source_revision"]})
            return 200, {"ok": True, "asset": _view_payload(project(_load_asset(conn, tenant, asset_id)))}

        return mutate(tenant, key, {"op": "verify", "asset_id": asset_id, **body.model_dump()}, fn)

    @app.post("/api/a11oy/v1/release-lifecycle/assets/{asset_id}/rollback")
    async def rollback(
        asset_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, RollbackBody)
        if err:
            return err

        def fn(conn):
            row, bad = owned(conn, tenant, asset_id)
            if bad:
                return bad
            previous = row["runtime_revision"] or row["source_revision"]
            conn.execute(
                """UPDATE p4_release.assets
                   SET rolled_back = true, running_state = 'ROLLED_BACK',
                       runtime_revision = %s, verified = false,
                       rollback_from_revision = %s, rollback_to_revision = %s,
                       source_revision = %s, updated_at = now()
                   WHERE tenant_id = %s AND asset_id = %s""",
                (
                    body.rollback_to_revision,
                    previous,
                    body.rollback_to_revision,
                    body.rollback_to_revision,
                    tenant,
                    asset_id,
                ),
            )
            conn.execute(
                """UPDATE p4_release.jobs SET state = 'FAILED', updated_at = now()
                   WHERE tenant_id = %s AND asset_id = %s AND state IN ('QUEUED','LEASED')""",
                (tenant, asset_id),
            )
            _enqueue(
                conn,
                tenant,
                asset_id,
                "ROLLED_BACK",
                key,
                {"from": previous, "to": body.rollback_to_revision},
            )
            return 200, {"ok": True, "asset": _view_payload(project(_load_asset(conn, tenant, asset_id)))}

        return mutate(tenant, key, {"op": "rollback", "asset_id": asset_id, **body.model_dump()}, fn)

    @app.post("/api/a11oy/v1/release-lifecycle/jobs/{job_id}/claim")
    async def claim_job(
        job_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, ClaimBody)
        if err:
            return err

        def fn(conn):
            cur = conn.execute(
                """SELECT job_id, tenant_id, state, fence FROM p4_release.jobs
                   WHERE job_id = %s FOR UPDATE""",
                (job_id,),
            )
            row = cur.fetchone()
            if row is None:
                return 404, {"ok": False, "error": "NOT_FOUND", "detail": "job not found"}
            if row[1] != tenant:
                return 403, {"ok": False, "error": "WRONG_TENANT", "detail": "job is not visible to this tenant"}
            if row[2] not in ("QUEUED", "LEASED"):
                return 409, {"ok": False, "error": "JOB_NOT_CLAIMABLE", "detail": f"job state {row[2]}"}
            fence = int(row[3]) + 1
            conn.execute(
                """UPDATE p4_release.jobs
                   SET state = 'LEASED', fence = %s, lease_owner = %s, updated_at = now()
                   WHERE job_id = %s""",
                (fence, body.worker_id, job_id),
            )
            return 200, {"ok": True, "job_id": job_id, "fence": fence, "state": "LEASED", "lease_owner": body.worker_id}

        return mutate(tenant, key, {"op": "claim", "job_id": job_id, **body.model_dump()}, fn)

    @app.post("/api/a11oy/v1/release-lifecycle/jobs/{job_id}/complete")
    async def complete_job(
        job_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        tenant, err = auth(authorization)
        if err:
            return err
        key, err = idem_key(idempotency_key)
        if err:
            return err
        body, err = await read_model(request, CompleteBody)
        if err:
            return err

        def fn(conn):
            row = conn.execute(
                """SELECT tenant_id, state, fence, lease_owner FROM p4_release.jobs
                   WHERE job_id = %s FOR UPDATE""",
                (job_id,),
            ).fetchone()
            if row is None:
                return 404, {"ok": False, "error": "NOT_FOUND", "detail": "job not found"}
            if row[0] != tenant:
                return 403, {"ok": False, "error": "WRONG_TENANT", "detail": "job is not visible to this tenant"}
            if int(row[2]) != body.fence or row[3] != body.worker_id:
                return 409, {"ok": False, "error": "FENCE_REJECTED", "detail": "stale or foreign fence cannot complete the job"}
            if row[1] != "LEASED":
                return 409, {"ok": False, "error": "JOB_NOT_LEASED", "detail": f"job state {row[1]}"}
            job = conn.execute(
                "SELECT asset_id, source_revision FROM p4_release.jobs WHERE job_id = %s",
                (job_id,),
            ).fetchone()
            conn.execute(
                "UPDATE p4_release.jobs SET state = %s, updated_at = now() WHERE job_id = %s",
                (body.outcome, job_id),
            )
            asset_id, job_revision = job[0], job[1]
            asset = _load_asset(conn, tenant, asset_id, for_update=True)
            if asset is not None and not asset["rolled_back"]:
                if (
                    body.outcome == "COMPLETED"
                    and job_revision is not None
                    and job_revision == asset["source_revision"]
                ):
                    conn.execute(
                        """UPDATE p4_release.assets
                           SET running_state = 'RUNNING', runtime_revision = %s, updated_at = now()
                           WHERE tenant_id = %s AND asset_id = %s""",
                        (job_revision, tenant, asset_id),
                    )
                elif asset["running_state"] == "QUEUED":
                    conn.execute(
                        """UPDATE p4_release.assets
                           SET running_state = 'STOPPED', verified = false, updated_at = now()
                           WHERE tenant_id = %s AND asset_id = %s""",
                        (tenant, asset_id),
                    )
            _enqueue(conn, tenant, asset_id, "RUN_" + body.outcome, key, {"job_id": job_id})
            view = project(_load_asset(conn, tenant, asset_id)) if asset is not None else None
            return 200, {
                "ok": True,
                "job_id": job_id,
                "state": body.outcome,
                "fence": body.fence,
                "asset": _view_payload(view) if view is not None else None,
            }

        return mutate(tenant, key, {"op": "complete", "job_id": job_id, **body.model_dump()}, fn)

    return {
        "ok": True,
        "group": "release-lifecycle",
        "routes": [
            "/release-lifecycle",
            "/api/a11oy/v1/release-lifecycle/schema",
            "/api/a11oy/v1/release-lifecycle/ready",
            "/api/a11oy/v1/release-lifecycle/assets",
        ],
    }


def create_app() -> FastAPI:
    app = FastAPI(title="a11oy P4 release lifecycle", version="p4")
    register(app)
    return app


def migration_main(argv=None) -> int:
    """Run only when explicitly invoked; never reuse the runtime credential."""
    import argparse

    parser = argparse.ArgumentParser(description="Apply P4 migrations with the dedicated migration credential")
    parser.add_argument("--migrate", action="store_true", required=True)
    parser.add_argument("--lock-timeout-ms", type=int, default=30_000)
    parser.add_argument("--statement-timeout-ms", type=int, default=120_000)
    args = parser.parse_args(argv)
    dsn = os.environ.get("A11OY_P4_MIGRATION_DATABASE_URL")
    if not dsn:
        print(json.dumps({"ok": False, "state": "MIGRATION_DB_UNCONFIGURED"}))
        return 2
    try:
        status = apply_and_verify(
            dsn, lock_timeout_ms=args.lock_timeout_ms,
            statement_timeout_ms=args.statement_timeout_ms,
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "state": "MIGRATION_FAILED", "error": type(exc).__name__}))
        return 1
    print(json.dumps(status.model_dump()))
    return 0 if status.ok else 1


if __name__ == "__main__":
    raise SystemExit(migration_main())
