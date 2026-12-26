#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Separate governed operator lifecycle for admitted execution evidence.

Stages, each refusing independently and never granting what a later stage owns:

  1. request                  immutable candidate SHA, tenant, approved
                              infrastructure target, nonce, TTL
  2. signed authorization     independent approval key (DSSE, key ID pinned),
                              tenant isolation, exact source+runtime binding,
                              expiration, revocation
  3. bounded execution        contract on approved infrastructure only; the
                              runtime observer burns the nonce once
  4. immutable export         digest-bound, runtime-signed completed export
  5. GET-only collection      delegated unchanged to
                              .github/scripts/collect_execution_readiness.py
  6. independent verification re-checks request, authorization, revocation,
                              export binding, collected bundle and bracket
  7. protected-main re-admission
                              requires exact protected main == candidate and a
                              non-synthetic verified lifecycle

This module never signs, never holds a private key, never issues a challenge,
never POSTs, never writes provider state and never removes the collector's
OPERATOR_REQUIRED guard. A synthetic fixture can complete stages 1-6 for tests
but can never re-admit protected main: synthetic proof is not production.
"""
from __future__ import annotations

import argparse
import base64
import binascii
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools import execution_acceptance as acceptance  # noqa: E402

REQUEST_SCHEMA = "szl.governed-operator-request/v1"
AUTHORIZATION_SCHEMA = "szl.governed-operator-authorization/v1"
AUTHORIZATION_TYPE = "application/vnd.szl.governed-operator-authorization.v1+json"
REVOCATION_SCHEMA = "szl.governed-operator-revocation/v1"
REVOCATION_TYPE = "application/vnd.szl.governed-operator-revocation.v1+json"
QUALIFICATION_SCHEMA = "szl.infrastructure-qualification/v1"
QUALIFICATION_TYPE = "application/vnd.szl.infrastructure-qualification.v1+json"
EXPORT_SCHEMA = "szl.governed-operator-export/v1"
EXPORT_TYPE = "application/vnd.szl.governed-operator-export.v1+json"
VERIFICATION_SCHEMA = "szl.governed-operator-verification/v1"
READMISSION_SCHEMA = "szl.governed-operator-readmission/v1"
NATIVE_EXPORT_SCHEMA = "szl.execution-observation-export/v1"

MAX_TTL = timedelta(minutes=15)
TENANT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
INFRA = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,127}\Z")
# Fixed by reviewed source, never by a request, an authorization or evidence.
# Salad and Brev are not approved production targets.
FOREVER_HOME_INFRASTRUCTURE = "tailscale:forever-home/100.113.110.60"
APPROVED_INFRASTRUCTURE = frozenset({
    "hf-space:SZLHOLDINGS/a11oy",
    FOREVER_HOME_INFRASTRUCTURE,
})
SYNTHETIC_INFRASTRUCTURE = "synthetic-fixture:local"
PRODUCTION_LEDGER_MODE = 0o600
MODES = ("PRODUCTION", "SYNTHETIC_FIXTURE")
# Qualification freshness: a signed qualification older than the max age, or dated
# further ahead than the allowed clock skew, is refused. Both bounds are fixed by
# reviewed source defaults and may only be narrowed or widened by the caller that
# holds the pins, never by the qualification itself.
DEFAULT_MAX_QUALIFICATION_AGE_SECONDS = 24 * 60 * 60
DEFAULT_MAX_QUALIFICATION_CLOCK_SKEW_SECONDS = 5 * 60
MAX_QUALIFICATION_AGE_LIMIT_SECONDS = 30 * 24 * 60 * 60
MAX_QUALIFICATION_CLOCK_SKEW_LIMIT_SECONDS = 15 * 60
BRACKET_FIELDS = frozenset({
    "source_revision", "runtime_revision", "runtime_boot_id", "storage_epoch", "storage_sequence",
    "store_snapshots", "series_store_id", "series_chain_head", "series_receipt_count", "series_last_sequence"})


class LifecycleBlocked(ValueError):
    """Stable refusal code; never carries evidence, credentials or free text."""


def require(condition, code):
    if condition is not True:
        raise LifecycleBlocked(code)


def _utc(now):
    now = datetime.now(timezone.utc) if now is None else now
    require(isinstance(now, datetime) and now.tzinfo is not None and now.utcoffset() == timedelta(0),
            "UTC_NOW_REQUIRED")
    return now


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def canonical(value):
    return acceptance.canonical(value)


def sha256(value):
    return acceptance.digest(canonical(value))


def _sha40(value, code):
    require(type(value) is str and acceptance.SHA40.fullmatch(value) is not None, code)
    return value


def _hex64(value, code):
    require(type(value) is str and acceptance.HEX64.fullmatch(value) is not None, code)
    return value


def _tenant(value, code="TENANT_ID_REQUIRED"):
    require(type(value) is str and TENANT.fullmatch(value) is not None, code)
    return value


def _moment(value):
    try:
        return acceptance.moment(value)
    except acceptance.EvidenceError:
        raise LifecycleBlocked("INVALID_TIME") from None


def _fields(value, expected, code):
    require(type(value) is dict and set(value) == set(expected.split()), code)
    return value


# ---------------------------------------------------------------- 1. request

REQUEST_FIELDS = ("schema request_id candidate_sha runtime_revision runtime_boot_id tenant_id "
                  "infrastructure_target run_nonce issued_at expires_at execution_mode")


def create_request(*, candidate_sha, runtime_revision, runtime_boot_id, tenant_id,
                   infrastructure_target, run_nonce, ttl_seconds, execution_mode="PRODUCTION", now=None):
    """Build an immutable request. The request grants nothing by itself."""
    now = _utc(now)
    _sha40(candidate_sha, "EXACT_CANDIDATE_SHA_REQUIRED")
    _sha40(runtime_revision, "EXACT_RUNTIME_REVISION_REQUIRED")
    require(type(runtime_boot_id) is str and 0 < len(runtime_boot_id) <= 256
            and runtime_boot_id == runtime_boot_id.strip(), "BOOT_ID_REQUIRED")
    _tenant(tenant_id)
    _hex64(run_nonce, "RUN_NONCE_REQUIRED")
    require(execution_mode in MODES, "EXECUTION_MODE_INVALID")
    require(type(infrastructure_target) is str and INFRA.fullmatch(infrastructure_target) is not None,
            "INFRASTRUCTURE_TARGET_REQUIRED")
    if execution_mode == "SYNTHETIC_FIXTURE":
        require(infrastructure_target == SYNTHETIC_INFRASTRUCTURE, "SYNTHETIC_TARGET_REQUIRED")
    else:
        require(infrastructure_target in APPROVED_INFRASTRUCTURE, "INFRASTRUCTURE_NOT_APPROVED")
    require(type(ttl_seconds) is int and 0 < ttl_seconds <= int(MAX_TTL.total_seconds()), "TTL_INVALID")
    body = {"schema": REQUEST_SCHEMA, "candidate_sha": candidate_sha, "runtime_revision": runtime_revision,
            "runtime_boot_id": runtime_boot_id, "tenant_id": tenant_id,
            "infrastructure_target": infrastructure_target, "run_nonce": run_nonce,
            "issued_at": stamp(now), "expires_at": stamp(now + timedelta(seconds=ttl_seconds)),
            "execution_mode": execution_mode}
    body["request_id"] = "gol-" + sha256(body)[:32]
    return body


def validate_request(request, *, now=None):
    now = _utc(now)
    _fields(request, REQUEST_FIELDS, "INVALID_REQUEST")
    require(request["schema"] == REQUEST_SCHEMA, "REQUEST_SCHEMA_MISMATCH")
    issued, expires = _moment(request["issued_at"]), _moment(request["expires_at"])
    ttl = expires - issued
    require(timedelta(0) < ttl <= MAX_TTL and ttl == timedelta(seconds=int(ttl.total_seconds())), "TTL_INVALID")
    rebuilt = create_request(
        candidate_sha=request["candidate_sha"], runtime_revision=request["runtime_revision"],
        runtime_boot_id=request["runtime_boot_id"], tenant_id=request["tenant_id"],
        infrastructure_target=request["infrastructure_target"], run_nonce=request["run_nonce"],
        ttl_seconds=int(ttl.total_seconds()), execution_mode=request["execution_mode"], now=issued)
    require(rebuilt["expires_at"] == request["expires_at"], "TTL_INVALID")
    require(request["request_id"] == rebuilt["request_id"], "REQUEST_ID_MISMATCH")
    require(issued <= now, "REQUEST_NOT_YET_VALID")
    require(now <= expires, "REQUEST_EXPIRED")
    return request


# ------------------------------------------- 2. independent signed authorization

AUTHORIZATION_FIELDS = ("schema authorization_id request_id request_sha256 candidate_sha runtime_revision "
                        "runtime_boot_id tenant_id infrastructure_target run_nonce approval_key_id "
                        "issued_at expires_at decision max_requests retries execution_mode "
                        "execution_contract_binding_sha256")
CONTRACT_SCHEMA = "szl.governed-operator-execution-contract/v1"
CONTRACT_FIELDS = ("schema authorization_id run_nonce candidate_sha runtime_revision runtime_boot_id tenant_id "
                   "infrastructure_target max_requests retries expires_at execution_mode "
                   "infrastructure_qualified qualification_sha256 qualification dispatched_by_this_module")
# Contract identity fixed by the request and the approval window. The approver signs
# its SHA-256, so the signed authorization commits to the execution contract.
CONTRACT_BINDING_FIELDS = ("schema run_nonce candidate_sha runtime_revision runtime_boot_id tenant_id "
                           "infrastructure_target max_requests retries expires_at execution_mode "
                           "dispatched_by_this_module")


def contract_binding_sha256(values):
    """SHA-256 over the canonical contract identity (qualification fields excluded:
    the qualification envelope is separately signed and digest-bound in the contract)."""
    return sha256({name: values[name] for name in CONTRACT_BINDING_FIELDS.split()})


def expected_contract_binding(request, expires_at):
    return contract_binding_sha256({
        "schema": CONTRACT_SCHEMA, "run_nonce": request["run_nonce"],
        "candidate_sha": request["candidate_sha"], "runtime_revision": request["runtime_revision"],
        "runtime_boot_id": request["runtime_boot_id"], "tenant_id": request["tenant_id"],
        "infrastructure_target": request["infrastructure_target"], "max_requests": 5, "retries": 0,
        "expires_at": expires_at, "execution_mode": request["execution_mode"],
        "dispatched_by_this_module": False})


def build_execution_contract(request, authorization, *, infrastructure_target, qualification):
    """The one contract an admitted execution may carry. Deterministic from verified inputs."""
    qualification_sha256 = None if qualification is None else sha256(qualification)
    return {"schema": CONTRACT_SCHEMA,
            "authorization_id": authorization["authorization_id"], "run_nonce": request["run_nonce"],
            "candidate_sha": request["candidate_sha"], "runtime_revision": request["runtime_revision"],
            "runtime_boot_id": request["runtime_boot_id"], "tenant_id": request["tenant_id"],
            "infrastructure_target": infrastructure_target, "max_requests": 5, "retries": 0,
            "expires_at": authorization["expires_at"], "execution_mode": request["execution_mode"],
            "infrastructure_qualified": qualification_sha256 is not None,
            "qualification_sha256": qualification_sha256,
            "qualification": qualification if qualification_sha256 is not None else None,
            "dispatched_by_this_module": False}


def authorization_payload(request, *, issued_at, expires_at, approval_key_id):
    """Unsigned payload an independent approver reviews and signs offline."""
    _hex64(approval_key_id, "APPROVAL_KEY_ID_REQUIRED")
    payload = {"schema": AUTHORIZATION_SCHEMA, "request_id": request["request_id"],
               "request_sha256": sha256(request), "candidate_sha": request["candidate_sha"],
               "runtime_revision": request["runtime_revision"], "runtime_boot_id": request["runtime_boot_id"],
               "tenant_id": request["tenant_id"], "infrastructure_target": request["infrastructure_target"],
               "run_nonce": request["run_nonce"], "approval_key_id": approval_key_id,
               "issued_at": issued_at, "expires_at": expires_at, "decision": "AUTHORIZE",
               "max_requests": 5, "retries": 0, "execution_mode": request["execution_mode"]}
    payload["execution_contract_binding_sha256"] = expected_contract_binding(request, expires_at)
    payload["authorization_id"] = "goa-" + sha256(payload)[:32]
    return payload


def verify_authorization(request, envelope, *, approval_public_pem, approval_key_id, tenant_id,
                         current_source_sha, current_runtime_revision, revocations=(), now=None):
    """Verify an independently signed authorization against the request and live state.

    Pins, tenant and current revisions are caller inputs from outside the
    evidence. Success authorizes only the bounded execution contract.
    """
    now = _utc(now)
    require(envelope is not None, "OPERATOR_REQUIRED")
    validate_request(request, now=now)
    _hex64(approval_key_id, "APPROVAL_KEY_ID_REQUIRED")
    try:
        key = acceptance.public_key(approval_public_pem, approval_key_id)
        payload = verify_envelope(envelope, AUTHORIZATION_TYPE, key, approval_key_id)
    except acceptance.EvidenceError as exc:
        raise LifecycleBlocked(str(exc)) from None
    _fields(payload, AUTHORIZATION_FIELDS, "INVALID_AUTHORIZATION")
    require(payload["schema"] == AUTHORIZATION_SCHEMA, "AUTHORIZATION_SCHEMA_MISMATCH")
    require(payload["approval_key_id"] == approval_key_id, "APPROVAL_KEY_ID_MISMATCH")
    require(payload["decision"] == "AUTHORIZE", "AUTHORIZATION_DECISION_INVALID")
    unsigned = {k: v for k, v in payload.items() if k != "authorization_id"}
    require(payload["authorization_id"] == "goa-" + sha256(unsigned)[:32], "AUTHORIZATION_ID_MISMATCH")
    # Exact request binding: any change to the request after signing is refused.
    require(payload["request_id"] == request["request_id"]
            and payload["request_sha256"] == sha256(request), "AUTHORIZATION_REQUEST_MISMATCH")
    for name in ("candidate_sha", "runtime_revision", "runtime_boot_id", "infrastructure_target",
                 "run_nonce", "execution_mode"):
        require(payload[name] == request[name], "AUTHORIZATION_BINDING_MISMATCH")
    # Tenant isolation: request, authorization and the presenting tenant agree.
    _tenant(tenant_id, "TENANT_ID_REQUIRED")
    require(payload["tenant_id"] == request["tenant_id"] == tenant_id, "TENANT_MISMATCH")
    require(type(payload["max_requests"]) is int and payload["max_requests"] == 5
            and type(payload["retries"]) is int and payload["retries"] == 0, "EXECUTION_BUDGET_INVALID")
    # The signed authorization must commit to exactly the contract this request implies.
    require(payload["execution_contract_binding_sha256"] == expected_contract_binding(request, payload["expires_at"]),
            "EXECUTION_CONTRACT_BINDING_MISMATCH")
    issued, expires = _moment(payload["issued_at"]), _moment(payload["expires_at"])
    require(issued <= now, "APPROVAL_NOT_YET_VALID")
    require(now <= expires and timedelta(0) < expires - issued <= MAX_TTL, "APPROVAL_EXPIRED")
    require(_moment(request["issued_at"]) <= issued and expires <= _moment(request["expires_at"]),
            "APPROVAL_OUTSIDE_REQUEST_VALIDITY")
    # Exact source and runtime revisions must still be the live ones.
    _sha40(current_source_sha, "EXACT_CANDIDATE_SHA_REQUIRED")
    _sha40(current_runtime_revision, "EXACT_RUNTIME_REVISION_REQUIRED")
    require(current_source_sha == request["candidate_sha"], "SOURCE_MOVED")
    require(current_runtime_revision == request["runtime_revision"], "RUNTIME_REVISION_MOVED")
    check_revocation(payload["authorization_id"], revocations, approval_public_pem=approval_public_pem,
                     approval_key_id=approval_key_id, now=now)
    return payload


def _canonical_b64(value):
    """Reject non-canonical base64, including non-zero pad bits."""
    require(type(value) is str and len(value) % 4 == 0, "NONCANONICAL_BASE64")
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise LifecycleBlocked("INVALID_BASE64") from None
    require(base64.b64encode(raw).decode("ascii") == value, "NONCANONICAL_BASE64")


def verify_envelope(envelope, payload_type, key, key_id):
    """Existing P-256 DSSE verifier, preceded by a canonical-base64 check."""
    acceptance.fields(envelope, "payloadType payload signatures", "INVALID_ENVELOPE")
    _canonical_b64(envelope["payload"])
    signatures = envelope["signatures"]
    require(type(signatures) is list and len(signatures) == 1, "ONE_SIGNATURE_REQUIRED")
    acceptance.fields(signatures[0], "keyid sig", "INVALID_SIGNATURE_RECORD")
    _canonical_b64(signatures[0]["sig"])
    payload = acceptance.verify(envelope, payload_type, key, key_id)
    require(base64.b64decode(envelope["payload"], validate=True) == canonical(payload),
            "NONCANONICAL_PAYLOAD_ENCODING")
    return payload


REVOCATION_FIELDS = "schema authorization_id approval_key_id revoked_at reason_code"


def check_revocation(authorization_id, revocations, *, approval_public_pem, approval_key_id, now=None):
    """Any validly signed revocation of this authorization refuses it.

    A revocation that does not verify is itself a refusal: an unverifiable
    revocation list can never be read as "not revoked".
    """
    now = _utc(now)
    require(type(revocations) in (list, tuple), "REVOCATION_LIST_INVALID")
    try:
        key = acceptance.public_key(approval_public_pem, approval_key_id)
    except acceptance.EvidenceError as exc:
        raise LifecycleBlocked(str(exc)) from None
    for envelope in revocations:
        try:
            payload = verify_envelope(envelope, REVOCATION_TYPE, key, approval_key_id)
        except acceptance.EvidenceError:
            raise LifecycleBlocked("REVOCATION_RECORD_INVALID") from None
        _fields(payload, REVOCATION_FIELDS, "REVOCATION_RECORD_INVALID")
        require(payload["schema"] == REVOCATION_SCHEMA and payload["approval_key_id"] == approval_key_id,
                "REVOCATION_RECORD_INVALID")
        _moment(payload["revoked_at"])  # a signed revocation refuses regardless of its clock
        require(payload["authorization_id"] != authorization_id, "AUTHORIZATION_REVOKED")
    return True


# ------------------------------------------------- 3. bounded execution contract

class NonceLedger:
    """In-memory single-use nonce record for fast unit tests and synthetic fixtures.

    Not durable: a new instance forgets every consumed nonce. PRODUCTION
    admission, verification and re-admission refuse it
    (DURABLE_NONCE_LEDGER_REQUIRED) and need ``SqliteNonceLedger``.
    """

    durable = False

    def __init__(self):
        self._used = set()

    def consume(self, nonce, tenant_id=None):
        _hex64(nonce, "RUN_NONCE_REQUIRED")
        if tenant_id is not None:
            _tenant(tenant_id)
        require(nonce not in self._used, "NONCE_REPLAYED")
        self._used.add(nonce)

    def used(self, nonce, tenant_id=None):
        return nonce in self._used


class SqliteNonceLedger(NonceLedger):
    """Durable single-use nonce record shared across processes and restarts.

    Stdlib sqlite3 only. Consumed nonces are keyed by PRIMARY KEY (tenant_id,
    nonce) and inserted inside BEGIN IMMEDIATE, so two processes racing on the
    same nonce serialize and exactly one insert wins; the loser is refused with
    NONCE_REPLAYED. WAL journaling with synchronous=FULL commits each burn to
    disk before admission returns. Rows are only ever inserted: there is no API
    to release, delete or reset a consumed nonce. Any storage error fails closed
    with a typed refusal instead of admitting.
    """

    durable = True
    _SCHEMA = ("CREATE TABLE IF NOT EXISTS consumed_nonces ("
               "tenant_id TEXT NOT NULL, nonce TEXT NOT NULL, consumed_at TEXT NOT NULL, "
               "PRIMARY KEY (tenant_id, nonce)) WITHOUT ROWID")

    def __init__(self, path, *, timeout_seconds=30, production=False):
        require(isinstance(path, (str, Path)) and str(path) not in ("", ":memory:"),
                "DURABLE_NONCE_LEDGER_PATH_REQUIRED")
        require(type(timeout_seconds) in (int, float) and 0 < timeout_seconds <= 600,
                "NONCE_LEDGER_TIMEOUT_INVALID")
        require(production is True or production is False, "NONCE_LEDGER_MODE_INVALID")
        self.production = production is True
        self.path = str(Path(path).resolve()) if self.production else str(path)
        self._timeout = float(timeout_seconds)
        if self.production:
            _require_initialized_production_ledger(self.path)
        connection = self._connect()
        try:
            mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()
            require(mode is not None and str(mode[0]).lower() == "wal", "NONCE_LEDGER_WAL_REQUIRED")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(self._SCHEMA)
            connection.execute("COMMIT")
        except sqlite3.Error:
            raise LifecycleBlocked("NONCE_LEDGER_UNAVAILABLE") from None
        finally:
            connection.close()
        if self.production:
            _restrict_production_ledger_sidecars(self.path)
            _require_initialized_production_ledger(self.path)

    def _connect(self):
        try:
            connection = sqlite3.connect(self.path, timeout=self._timeout, isolation_level=None)
            connection.execute("PRAGMA synchronous=FULL")
            return connection
        except sqlite3.Error:
            raise LifecycleBlocked("NONCE_LEDGER_UNAVAILABLE") from None

    def consume(self, nonce, tenant_id=None):
        _hex64(nonce, "RUN_NONCE_REQUIRED")
        _tenant(tenant_id)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "INSERT INTO consumed_nonces (tenant_id, nonce, consumed_at) VALUES (?, ?, ?)",
                    (tenant_id, nonce, stamp(datetime.now(timezone.utc))))
            except sqlite3.IntegrityError:
                connection.execute("ROLLBACK")
                raise LifecycleBlocked("NONCE_REPLAYED") from None
            connection.execute("COMMIT")
        except sqlite3.Error:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise LifecycleBlocked("NONCE_LEDGER_UNAVAILABLE") from None
        finally:
            connection.close()

    def used(self, nonce, tenant_id=None):
        _hex64(nonce, "RUN_NONCE_REQUIRED")
        connection = self._connect()
        try:
            if tenant_id is None:
                row = connection.execute(
                    "SELECT 1 FROM consumed_nonces WHERE nonce = ?", (nonce,)).fetchone()
            else:
                _tenant(tenant_id)
                row = connection.execute(
                    "SELECT 1 FROM consumed_nonces WHERE tenant_id = ? AND nonce = ?",
                    (tenant_id, nonce)).fetchone()
        except sqlite3.Error:
            raise LifecycleBlocked("NONCE_LEDGER_UNAVAILABLE") from None
        finally:
            connection.close()
        return row is not None


def _ledger_file_mode(path):
    try:
        info = os.stat(path)
    except OSError:
        raise LifecycleBlocked("PRODUCTION_LEDGER_NOT_INITIALIZED") from None
    require(stat.S_ISREG(info.st_mode), "PRODUCTION_LEDGER_NOT_INITIALIZED")
    return info.st_mode


def _require_private_ledger_mode(path):
    mode = _ledger_file_mode(path)
    require((mode & 0o077) == 0, "PRODUCTION_LEDGER_PERMISSIONS_INVALID")
    return mode


def _restrict_production_ledger_sidecars(path):
    for suffix in ("-wal", "-shm"):
        sidecar = path + suffix
        if os.path.exists(sidecar):
            try:
                os.chmod(sidecar, PRODUCTION_LEDGER_MODE)
            except OSError:
                raise LifecycleBlocked("NONCE_LEDGER_UNAVAILABLE") from None


def _require_initialized_production_ledger(path):
    require(os.path.isfile(path), "PRODUCTION_LEDGER_NOT_INITIALIZED")
    _require_private_ledger_mode(path)
    for suffix in ("-wal", "-shm"):
        sidecar = path + suffix
        if os.path.exists(sidecar):
            _require_private_ledger_mode(sidecar)
    return path


def set_production_ledger_path(path):
    """Pin the PRODUCTION nonce-ledger path independently of caller evidence."""
    require(isinstance(path, (str, Path)) and str(path) not in ("", ":memory:"),
            "DURABLE_NONCE_LEDGER_PATH_REQUIRED")
    resolved = str(Path(path).resolve())
    _require_initialized_production_ledger(resolved)
    _PINS["production_ledger"] = resolved
    return resolved


def _production_ledger_pin():
    require("production_ledger" in _PINS, "PRODUCTION_LEDGER_PIN_REQUIRED")
    return _PINS["production_ledger"]


def init_production_ledger(path):
    """Create a PRODUCTION nonce ledger at ``path`` with 0600 permissions.

    Refuses to auto-create over an existing file. The created path must still
    be pinned with ``set_production_ledger_path`` before PRODUCTION admission.
    """
    require(isinstance(path, (str, Path)) and str(path) not in ("", ":memory:"),
            "DURABLE_NONCE_LEDGER_PATH_REQUIRED")
    resolved = Path(path).resolve()
    require(resolved.parent.is_dir(), "PRODUCTION_LEDGER_PARENT_REQUIRED")
    require(not resolved.exists(), "PRODUCTION_LEDGER_ALREADY_EXISTS")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(str(resolved), flags, PRODUCTION_LEDGER_MODE)
        try:
            os.fchmod(fd, PRODUCTION_LEDGER_MODE)
        finally:
            os.close(fd)
    except FileExistsError:
        raise LifecycleBlocked("PRODUCTION_LEDGER_ALREADY_EXISTS") from None
    except OSError:
        raise LifecycleBlocked("PRODUCTION_LEDGER_INIT_FAILED") from None
    ledger = SqliteNonceLedger(resolved, production=True)
    _restrict_production_ledger_sidecars(str(resolved))
    _require_initialized_production_ledger(str(resolved))
    return ledger


def _require_ledger(ledger, execution_mode):
    """A ledger is always required; PRODUCTION additionally requires a durable one."""
    require(isinstance(ledger, NonceLedger), "NONCE_LEDGER_REQUIRED")
    if execution_mode == "PRODUCTION":
        require(isinstance(ledger, SqliteNonceLedger) and ledger.durable is True,
                "DURABLE_NONCE_LEDGER_REQUIRED")
        require(ledger.production is True, "PRODUCTION_NONCE_LEDGER_REQUIRED")
        pinned = _production_ledger_pin()
        require(ledger.path == pinned, "PRODUCTION_LEDGER_PATH_MISMATCH")
        _require_initialized_production_ledger(ledger.path)
    return ledger


QUALIFICATION_FIELDS = ("schema infrastructure_target source_revision runtime_revision qualified "
                        "qualified_at approval_key_id")
QUALIFICATION_OPTIONAL_FIELDS = frozenset({"hardware_id", "driver_version"})


def _qualification_record(payload):
    require(type(payload) is dict, "QUALIFICATION_RECORD_INVALID")
    required = set(QUALIFICATION_FIELDS.split())
    keys = set(payload)
    require(required <= keys <= required | QUALIFICATION_OPTIONAL_FIELDS, "QUALIFICATION_RECORD_INVALID")
    for name in QUALIFICATION_OPTIONAL_FIELDS:
        if name in payload:
            value = payload[name]
            require(type(value) is str and 0 < len(value) <= 256 and value == value.strip(),
                    "QUALIFICATION_RECORD_INVALID")
    return payload


def _freshness_bound(value, limit, code):
    require(type(value) is int and 0 <= value <= limit, code)
    return timedelta(seconds=value)


def verify_qualification(qualification, request, *, approval_public_pem, approval_key_id, now=None,
                         max_qualification_age_seconds=DEFAULT_MAX_QUALIFICATION_AGE_SECONDS,
                         max_qualification_clock_skew_seconds=DEFAULT_MAX_QUALIFICATION_CLOCK_SKEW_SECONDS):
    """PRODUCTION infrastructure qualification must be signed by the pinned approval key.

    ``qualified_at`` must also be fresh: not older than
    ``max_qualification_age_seconds`` before ``now`` and not further ahead than
    ``max_qualification_clock_skew_seconds``. Bounds are plain ints within fixed
    limits (age at most 30 days, skew at most 15 minutes).
    """
    now = _utc(now)
    max_age = _freshness_bound(max_qualification_age_seconds, MAX_QUALIFICATION_AGE_LIMIT_SECONDS,
                               "QUALIFICATION_FRESHNESS_BOUND_INVALID")
    max_skew = _freshness_bound(max_qualification_clock_skew_seconds, MAX_QUALIFICATION_CLOCK_SKEW_LIMIT_SECONDS,
                                "QUALIFICATION_FRESHNESS_BOUND_INVALID")
    require(qualification is not None, "QUALIFIED_INFRASTRUCTURE_REQUIRED")
    _hex64(approval_key_id, "APPROVAL_KEY_ID_REQUIRED")
    try:
        key = acceptance.public_key(approval_public_pem, approval_key_id)
        payload = verify_envelope(qualification, QUALIFICATION_TYPE, key, approval_key_id)
    except acceptance.EvidenceError as exc:
        raise LifecycleBlocked("QUALIFICATION_SIGNATURE_INVALID" if str(exc) == "SIGNATURE_INVALID"
                               else str(exc)) from None
    _qualification_record(payload)
    require(payload["schema"] == QUALIFICATION_SCHEMA and payload["approval_key_id"] == approval_key_id
            and payload["qualified"] is True
            and payload["infrastructure_target"] == request["infrastructure_target"]
            and payload["source_revision"] == request["candidate_sha"]
            and payload["runtime_revision"] == request["runtime_revision"],
            "QUALIFIED_INFRASTRUCTURE_REQUIRED")
    qualified_at = _moment(payload["qualified_at"])
    require(qualified_at <= now + max_skew, "QUALIFICATION_FROM_FUTURE")
    require(now - qualified_at <= max_age, "QUALIFICATION_STALE")
    return payload


def admit_bounded_execution(request, authorization_envelope, *, infrastructure_target, qualification=None,
                            ledger, approval_public_pem, approval_key_id, tenant_id, current_source_sha,
                            current_runtime_revision, revocations=(), now=None,
                            max_qualification_age_seconds=DEFAULT_MAX_QUALIFICATION_AGE_SECONDS,
                            max_qualification_clock_skew_seconds=DEFAULT_MAX_QUALIFICATION_CLOCK_SKEW_SECONDS):
    """Admit exactly one bounded execution on the approved infrastructure.

    ``authorization_envelope`` is the signed DSSE authorization envelope, never a
    payload dict. It is fully re-verified here against the pinned approval key,
    tenant, live source and runtime revisions, expiry and signed revocations
    before the nonce is consumed. Returns the contract the runtime observer must
    enforce. It performs no execution. PRODUCTION requires an independently
    signed qualification envelope for the exact target and revisions; absent or
    unsigned qualification refuses.
    """
    now = _utc(now)
    require(authorization_envelope is not None, "OPERATOR_REQUIRED")
    require(type(authorization_envelope) is dict and "payloadType" in authorization_envelope,
            "SIGNED_AUTHORIZATION_ENVELOPE_REQUIRED")
    authorization = verify_authorization(
        request, authorization_envelope, approval_public_pem=approval_public_pem,
        approval_key_id=approval_key_id, tenant_id=tenant_id, current_source_sha=current_source_sha,
        current_runtime_revision=current_runtime_revision, revocations=revocations, now=now)
    require(authorization["decision"] == "AUTHORIZE", "OPERATOR_REQUIRED")
    require(now <= _moment(authorization["expires_at"]), "APPROVAL_EXPIRED")
    require(infrastructure_target == request["infrastructure_target"]
            == authorization["infrastructure_target"], "INFRASTRUCTURE_TARGET_MISMATCH")
    if request["execution_mode"] == "PRODUCTION":
        require(infrastructure_target in APPROVED_INFRASTRUCTURE, "INFRASTRUCTURE_NOT_APPROVED")
        verify_qualification(qualification, request, approval_public_pem=approval_public_pem,
                             approval_key_id=approval_key_id, now=now,
                             max_qualification_age_seconds=max_qualification_age_seconds,
                             max_qualification_clock_skew_seconds=max_qualification_clock_skew_seconds)
    else:
        require(infrastructure_target == SYNTHETIC_INFRASTRUCTURE, "SYNTHETIC_TARGET_REQUIRED")
        require(qualification is None, "SYNTHETIC_QUALIFICATION_FORBIDDEN")
        qualification = None
    contract = build_execution_contract(request, authorization, infrastructure_target=infrastructure_target,
                                        qualification=qualification)
    require(contract_binding_sha256(contract) == authorization["execution_contract_binding_sha256"],
            "EXECUTION_CONTRACT_BINDING_MISMATCH")
    _require_ledger(ledger, request["execution_mode"])
    ledger.consume(request["run_nonce"], request["tenant_id"])
    return contract


# --------------------------------------------------- 4. immutable completed export

EXPORT_FIELDS = ("schema request request_sha256 authorization authorization_sha256 execution_contract "
                 "execution_contract_sha256 native_export native_export_sha256 storage_bracket "
                 "storage_bracket_sha256 completed_at "
                 "execution_mode synthetic production_execution publication_eligible execution_authorized")
NATIVE_EXPORT_FIELDS = ("schema bundle storage_acknowledgment archive_only publication_eligible "
                        "execution_authorized passive_probe_modified")
NATIVE_BUNDLE_FIELDS = frozenset({"schema", "plan", "observations"})
AUTHORITY_CLAIM_FIELDS = ("execution_authorized", "publication_eligible")


def _reject_injected_authority_claims(value):
    """Refuse any nested execution_authorized/publication_eligible claim of true."""
    if type(value) is dict:
        for name in AUTHORITY_CLAIM_FIELDS:
            if name in value:
                require(value[name] is False, "NATIVE_EXPORT_CLAIMS_INVALID")
        for child in value.values():
            _reject_injected_authority_claims(child)
    elif type(value) is list:
        for child in value:
            _reject_injected_authority_claims(child)
    return value


def _native_export(value):
    """Closed native-export schema: flags stay false and the bundle stays closed."""
    _fields(value, NATIVE_EXPORT_FIELDS, "INVALID_COMPLETED_EXPORT")
    require(value["schema"] == NATIVE_EXPORT_SCHEMA, "EXPORT_SCHEMA_MISMATCH")
    require(value["archive_only"] is False, "CURRENT_BOOT_EXPORT_REQUIRED")
    require(value["publication_eligible"] is False and value["execution_authorized"] is False
            and value["passive_probe_modified"] is False, "NATIVE_EXPORT_CLAIMS_INVALID")
    require(type(value["storage_acknowledgment"]) is dict, "INVALID_COMPLETED_EXPORT")
    bundle = value["bundle"]
    require(type(bundle) is dict and set(bundle) == NATIVE_BUNDLE_FIELDS, "INVALID_BUNDLE")
    _reject_injected_authority_claims(value)
    return value


def completed_export_payload(request, authorization_envelope, contract, native_export, storage_bracket, *, now=None):
    """Bind request, authorization, contract, native export and storage bracket by digest.

    Returns the unsigned payload. The runtime executor signs it separately; this
    module never holds a private key. ``completed_at`` and
    ``storage_acknowledgment`` are inside that payload, so the outer DSSE
    signature covers both.
    """
    now = _utc(now)
    _native_export(native_export)
    _bracket(storage_bracket)
    synthetic = request["execution_mode"] == "SYNTHETIC_FIXTURE"
    return {"schema": EXPORT_SCHEMA, "request": request, "request_sha256": sha256(request),
            "authorization": authorization_envelope,
            "authorization_sha256": sha256(authorization_envelope),
            "execution_contract": contract, "execution_contract_sha256": sha256(contract),
            "native_export": native_export,
            "native_export_sha256": sha256(native_export), "storage_bracket": storage_bracket,
            "storage_bracket_sha256": sha256(storage_bracket), "completed_at": stamp(now),
            "execution_mode": request["execution_mode"], "synthetic": synthetic,
            "production_execution": False, "publication_eligible": False, "execution_authorized": False}


def _require_separate_runtime_authority(approval_key_id):
    _hex64(approval_key_id, "APPROVAL_KEY_ID_REQUIRED")
    _, runtime_key_id = _runtime_pin()
    require(approval_key_id != runtime_key_id, "SEPARATE_APPROVAL_AUTHORITY_REQUIRED")
    return runtime_key_id


def verify_export_envelope(envelope, *, approval_key_id):
    """Verify the outer export DSSE envelope against the pinned runtime key."""
    require(envelope is not None, "SIGNED_EXPORT_ENVELOPE_REQUIRED")
    require(type(envelope) is dict and "payloadType" in envelope, "SIGNED_EXPORT_ENVELOPE_REQUIRED")
    runtime_key_id = _require_separate_runtime_authority(approval_key_id)
    runtime_public_pem, _ = _runtime_pin()
    try:
        key = acceptance.public_key(runtime_public_pem, runtime_key_id)
        payload = verify_envelope(envelope, EXPORT_TYPE, key, runtime_key_id)
    except acceptance.EvidenceError as exc:
        raise LifecycleBlocked(str(exc)) from None
    _fields(payload, EXPORT_FIELDS, "MALFORMED_EXPORT")
    require(payload["schema"] == EXPORT_SCHEMA, "MALFORMED_EXPORT")
    return payload


def seal_completed_export(request, authorization_envelope, contract, native_export, storage_bracket, *,
                          runtime_envelope, approval_key_id, now=None):
    """Seal a completed export only when the runtime key has signed the outer envelope."""
    payload = completed_export_payload(request, authorization_envelope, contract, native_export,
                                       storage_bracket, now=now)
    verified = verify_export_envelope(runtime_envelope, approval_key_id=approval_key_id)
    require(canonical(verified) == canonical(payload), "EXPORT_PAYLOAD_MISMATCH")
    return runtime_envelope


def _bracket(value):
    require(type(value) is dict and set(value) == BRACKET_FIELDS, "STORAGE_BRACKET_REQUIRED")
    return value


def load_export(raw):
    try:
        value = acceptance.strict_json(raw)
    except acceptance.EvidenceError:
        raise LifecycleBlocked("MALFORMED_EXPORT") from None
    require(type(value) is dict and set(value) == {"payloadType", "payload", "signatures"}
            and value.get("payloadType") == EXPORT_TYPE, "MALFORMED_EXPORT")
    _canonical_b64(value["payload"])
    try:
        payload = acceptance.strict_json(base64.b64decode(value["payload"], validate=True))
    except (acceptance.EvidenceError, binascii.Error, ValueError):
        raise LifecycleBlocked("MALFORMED_EXPORT") from None
    require(type(payload) is dict and set(payload) == set(EXPORT_FIELDS.split())
            and payload["schema"] == EXPORT_SCHEMA, "MALFORMED_EXPORT")
    return value


# ------------------------------------------------------ 5. GET-only collection

def _collector():
    spec = importlib.util.spec_from_file_location(
        "_governed_lifecycle_collector", ROOT / ".github/scripts/collect_execution_readiness.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _require_collection_tenant(tenant, request_tenant):
    """A11OY_CODE_TENANT, the collector tenant and the request tenant must agree."""
    _tenant(request_tenant)
    _tenant(tenant, "TENANT_ID_REQUIRED")
    env_tenant = os.environ.get("A11OY_CODE_TENANT", "")
    require(type(env_tenant) is str and env_tenant == env_tenant.strip() and env_tenant != "",
            "TENANT_MISMATCH")
    _tenant(env_tenant, "TENANT_MISMATCH")
    require(env_tenant == tenant == request_tenant, "TENANT_MISMATCH")
    return request_tenant


def collect_get_only(client, context, *, operator_token, tenant, request_tenant, hf_token=None, now=None):
    """Delegate to the unchanged GET-only collector; its refusals propagate as-is.

    OPERATOR_REQUIRED stays OPERATOR_REQUIRED and stays distinct from
    EXPORT_ACCESS_DENIED (401/403). Nothing here retries a refusal.
    ``A11OY_CODE_TENANT`` must equal both the collector tenant and the request
    tenant before collection starts and again when it returns.
    """
    _require_collection_tenant(tenant, request_tenant)
    collector = _collector()
    result = collector.collect(client, context, operator_token=operator_token, tenant=tenant,
                               hf_token=hf_token, now=now)
    _require_collection_tenant(tenant, request_tenant)
    return result


# --------------------------------------------- 6. independent verification

def verify_lifecycle(export_record, *, collected_bundle, collection_report, approval_public_pem,
                     approval_key_id, tenant_id, current_source_sha, current_runtime_revision,
                     current_storage_bracket, revocations=(), ledger=None, now=None,
                     max_qualification_age_seconds=DEFAULT_MAX_QUALIFICATION_AGE_SECONDS,
                     max_qualification_clock_skew_seconds=DEFAULT_MAX_QUALIFICATION_CLOCK_SKEW_SECONDS):
    """Independently re-verify every binding from request through collection.

    ``ledger`` is required: the nonce must be recorded as admitted in it, so a
    stage-6 result can never omit proof of admission. PRODUCTION requires the
    durable ``SqliteNonceLedger``.
    """
    now = _utc(now)
    require(ledger is not None, "NONCE_LEDGER_REQUIRED")
    record = verify_export_envelope(export_record, approval_key_id=approval_key_id)
    request = record["request"]
    require(record["request_sha256"] == sha256(request), "REQUEST_DIGEST_MISMATCH")
    require(record["authorization_sha256"] == sha256(record["authorization"]), "AUTHORIZATION_DIGEST_MISMATCH")
    require(record["execution_contract_sha256"] == sha256(record["execution_contract"]),
            "EXECUTION_CONTRACT_DIGEST_MISMATCH")
    require(record["native_export_sha256"] == sha256(record["native_export"]), "EXPORT_DIGEST_MISMATCH")
    require(record["storage_bracket_sha256"] == sha256(record["storage_bracket"]), "STORAGE_BRACKET_DIGEST_MISMATCH")
    synthetic = request.get("execution_mode") == "SYNTHETIC_FIXTURE"
    require(record["execution_mode"] == request.get("execution_mode") and record["synthetic"] is synthetic
            and record["production_execution"] is False and record["publication_eligible"] is False
            and record["execution_authorized"] is False, "EXPORT_CLAIMS_INVALID")
    authorization = verify_authorization(
        request, record["authorization"], approval_public_pem=approval_public_pem,
        approval_key_id=approval_key_id, tenant_id=tenant_id, current_source_sha=current_source_sha,
        current_runtime_revision=current_runtime_revision, revocations=revocations, now=now)
    contract = record["execution_contract"]
    _fields(contract, CONTRACT_FIELDS, "EXECUTION_CONTRACT_MISMATCH")
    require(contract["schema"] == CONTRACT_SCHEMA, "EXECUTION_CONTRACT_MISMATCH")
    qualified = contract["infrastructure_qualified"] is True and type(contract["qualification_sha256"]) is str
    require(qualified is (request["execution_mode"] == "PRODUCTION"), "EXECUTION_CONTRACT_MISMATCH")
    if qualified:
        require(contract["qualification"] is not None
                and sha256(contract["qualification"]) == contract["qualification_sha256"],
                "QUALIFICATION_DIGEST_MISMATCH")
        verify_qualification(contract["qualification"], request, approval_public_pem=approval_public_pem,
                             approval_key_id=approval_key_id, now=now,
                             max_qualification_age_seconds=max_qualification_age_seconds,
                             max_qualification_clock_skew_seconds=max_qualification_clock_skew_seconds)
    else:
        require(contract["qualification"] is None and contract["qualification_sha256"] is None
                and contract["infrastructure_qualified"] is False, "EXECUTION_CONTRACT_MISMATCH")
    # Rebuild the contract from the verified request, signed authorization and
    # verified qualification: any mutation of candidate SHA, runtime revision,
    # boot ID, expiry, mode or any other contract field is refused, even when the
    # stored contract digest was recomputed.
    expected = build_execution_contract(request, authorization,
                                        infrastructure_target=request["infrastructure_target"],
                                        qualification=contract["qualification"] if qualified else None)
    require(canonical(contract) == canonical(expected), "EXECUTION_CONTRACT_MISMATCH")
    require(contract_binding_sha256(contract) == authorization["execution_contract_binding_sha256"],
            "EXECUTION_CONTRACT_BINDING_MISMATCH")
    require(record["execution_contract_sha256"] == sha256(expected), "EXECUTION_CONTRACT_DIGEST_MISMATCH")
    _require_ledger(ledger, request["execution_mode"])
    require(ledger.used(request["run_nonce"], request["tenant_id"]) is True, "EXECUTION_NOT_ADMITTED")
    completed = _moment(record["completed_at"])
    require(_moment(authorization["issued_at"]) <= completed <= _moment(authorization["expires_at"]),
            "COMPLETION_OUTSIDE_APPROVAL_VALIDITY")
    native = _native_export(record["native_export"])
    require(native["schema"] == NATIVE_EXPORT_SCHEMA and native["archive_only"] is False,
            "CURRENT_BOOT_EXPORT_REQUIRED")
    # The collected bundle must be exactly the sealed completed export's bundle.
    require(type(collected_bundle) is dict
            and canonical(collected_bundle) == canonical(native["bundle"]), "COLLECTED_EXPORT_MISMATCH")
    require(type(collection_report) is dict and collection_report.get("method") == "GET_ONLY"
            and collection_report.get("bundle_sha256") == acceptance.digest(canonical(collected_bundle)),
            "COLLECTION_REPORT_MISMATCH")
    context = acceptance.AdmissionContext(
        request["candidate_sha"], request["runtime_revision"], request["runtime_boot_id"], request["run_nonce"],
        approval_public_pem, approval_key_id,
        *_runtime_pin())
    try:
        coverage = _gate().validate_execution(collected_bundle, context, source=request["candidate_sha"], now=now)
    except Exception as exc:
        code = str(exc)
        raise LifecycleBlocked(code if re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", code)
                               else "EXECUTION_BUNDLE_INVALID") from None
    # Storage drift: sealed bracket, collection bracket and current bracket agree exactly.
    sealed = _bracket(record["storage_bracket"])
    _bracket(current_storage_bracket)
    collected = _bracket(collection_report.get("bracket"))
    require(sealed == collected == current_storage_bracket, "STORAGE_DRIFT")
    require(sealed["source_revision"] == request["candidate_sha"]
            and sealed["runtime_revision"] == request["runtime_revision"]
            and sealed["runtime_boot_id"] == request["runtime_boot_id"], "BRACKET_IDENTITY_MISMATCH")
    return {"schema": VERIFICATION_SCHEMA, "verified": True, "request_id": request["request_id"],
            "authorization_id": authorization["authorization_id"], "approval_key_id": approval_key_id,
            "candidate_sha": request["candidate_sha"], "runtime_revision": request["runtime_revision"],
            "runtime_boot_id": request["runtime_boot_id"], "run_nonce": request["run_nonce"],
            "tenant_id": request["tenant_id"], "bundle_sha256": coverage["bundle_sha256"],
            "export_sha256": sha256(export_record), "execution_mode": request["execution_mode"],
            "synthetic": synthetic,
            # True only for a PRODUCTION lifecycle whose bounded execution was
            # admitted on qualified infrastructure and whose signed export was
            # collected GET-only and independently verified. Never set for fixtures.
            "production_execution_proven": (not synthetic) and qualified,
            "qualification_sha256": contract.get("qualification_sha256"),
            "protected_main_readmitted": False, "verified_at": stamp(now)}


_PINS = {}


def set_runtime_pin(runtime_public_pem, runtime_key_id):
    """Install the independently pinned runtime public key for verification."""
    try:
        acceptance.public_key(runtime_public_pem, runtime_key_id)
    except acceptance.EvidenceError as exc:
        raise LifecycleBlocked(str(exc)) from None
    _PINS["runtime"] = (runtime_public_pem, runtime_key_id)
    return runtime_key_id


def _runtime_pin():
    require("runtime" in _PINS, "RUNTIME_PUBLIC_PIN_REQUIRED")
    return _PINS["runtime"]


def _gate():
    import szl_execution_readiness
    return szl_execution_readiness


# ------------------------------------------- 7. protected-main re-admission

def readmit_protected_main(export_record, *, collected_bundle, collection_report, protected_main_sha,
                           approval_public_pem, approval_key_id, tenant_id, current_source_sha,
                           current_runtime_revision, current_storage_bracket, ledger, revocations=(),
                           now=None,
                           max_qualification_age_seconds=DEFAULT_MAX_QUALIFICATION_AGE_SECONDS,
                           max_qualification_clock_skew_seconds=DEFAULT_MAX_QUALIFICATION_CLOCK_SKEW_SECONDS):
    """Decide re-admission of exact protected main. Never merges or writes.

    Takes the sealed export record and the collection evidence, never a
    verification result dict, and re-runs the full independent verification
    (signed authorization under the pinned key, contract binding, collected
    bundle, brackets, revocation, nonce admission) itself. A caller-built or
    edited verification dict is refused.
    """
    now = _utc(now)
    require(type(export_record) is dict and export_record.get("payloadType") == EXPORT_TYPE
            and set(export_record) == {"payloadType", "payload", "signatures"},
            "SEALED_EXPORT_RECORD_REQUIRED")
    require(isinstance(ledger, NonceLedger), "NONCE_LEDGER_REQUIRED")
    verification = verify_lifecycle(
        export_record, collected_bundle=collected_bundle, collection_report=collection_report,
        approval_public_pem=approval_public_pem, approval_key_id=approval_key_id, tenant_id=tenant_id,
        current_source_sha=current_source_sha, current_runtime_revision=current_runtime_revision,
        current_storage_bracket=current_storage_bracket, revocations=revocations, ledger=ledger, now=now,
        max_qualification_age_seconds=max_qualification_age_seconds,
        max_qualification_clock_skew_seconds=max_qualification_clock_skew_seconds)
    require(verification.get("schema") == VERIFICATION_SCHEMA and verification.get("verified") is True,
            "INDEPENDENT_VERIFICATION_REQUIRED")
    _sha40(protected_main_sha, "EXACT_PROTECTED_MAIN_REQUIRED")
    require(protected_main_sha == verification["candidate_sha"], "SOURCE_MOVED")
    check_revocation(verification["authorization_id"], revocations, approval_public_pem=approval_public_pem,
                     approval_key_id=approval_key_id, now=now)
    require(approval_key_id == verification["approval_key_id"], "APPROVAL_KEY_ID_MISMATCH")
    base = {"schema": READMISSION_SCHEMA, "candidate_sha": verification["candidate_sha"],
            "protected_main_sha": protected_main_sha, "export_sha256": verification["export_sha256"],
            "decided_at": stamp(now), "merge_performed": False}
    if verification["synthetic"] is True or verification["execution_mode"] != "PRODUCTION":
        return {**base, "decision": "SYNTHETIC_FIXTURE_NOT_PRODUCTION", "protected_main_readmitted": False}
    # A production lifecycle still needs real execution proof from qualified
    # infrastructure; this module cannot manufacture it.
    if verification.get("production_execution_proven") is not True:
        return {**base, "decision": "REAL_EXECUTION_PROOF_REQUIRED", "protected_main_readmitted": False}
    return {**base, "decision": "READMIT", "protected_main_readmitted": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    req = sub.add_parser("request", help="write an immutable operator request (no authority granted)")
    for name in ("candidate-sha", "runtime-revision", "runtime-boot-id", "tenant-id",
                 "infrastructure-target", "run-nonce"):
        req.add_argument("--" + name, required=True)
    req.add_argument("--ttl-seconds", type=int, default=600)
    req.add_argument("--execution-mode", choices=MODES, default="PRODUCTION")
    req.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        request = create_request(candidate_sha=args.candidate_sha, runtime_revision=args.runtime_revision,
                                 runtime_boot_id=args.runtime_boot_id, tenant_id=args.tenant_id,
                                 infrastructure_target=args.infrastructure_target, run_nonce=args.run_nonce,
                                 ttl_seconds=args.ttl_seconds, execution_mode=args.execution_mode)
        with Path(args.out).open("xb") as stream:
            stream.write(canonical(request) + b"\n")
        print(json.dumps({"request_written": True, "request_id": request["request_id"],
                          "request_sha256": sha256(request), "execution_authorized": False}))
        return 0
    except (LifecycleBlocked, OSError) as exc:
        code = str(exc) if isinstance(exc, LifecycleBlocked) else "REQUEST_WRITE_FAILED"
        print(json.dumps({"request_written": False, "error": code, "execution_authorized": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
