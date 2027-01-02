#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""GET-only collection of an already admitted, completed canonical export.

No challenge, plan approval, execution, signing, credential creation, provider
configuration, or restart occurs here. Missing independent context fails closed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time
from functools import lru_cache

import httpx

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import szl_execution_readiness as gate

ORIGIN = "https://szlholdings-a11oy.hf.space"
HF_INFO = "https://huggingface.co/api/spaces/SZLHOLDINGS/a11oy"
EXPORT_PREFIX = "/api/a11oy/v1/series-a/execution-observations/exports/"
MAX_BYTES = 2 * 1024 * 1024
NAMED_EXPORT_CONFLICTS = frozenset({
    "OPERATOR_REQUIRED", "TENANT_REQUIRED", "OPERATOR_BINDING_CHANGED",
    "OBSERVATION_EXPORT_UNAVAILABLE", "OBSERVATION_CHALLENGE_EXPIRED",
    "OBSERVATION_CANCELLED", "RUNTIME_IDENTITY_CHANGED", "STATE_MANAGER_REPLACED",
})

# A canonical deploy replaces the served surface, so a first collection attempt
# can meet a redirect, a boot page or a non-RUNNING stage for a bounded window.
# Only those not-yet-served codes are retried, and only until the window closes:
# identity, authority, signature, storage and bracket refusals still fail closed
# on the first attempt, so waiting can never turn a refusal into a pass.
SERVING_RETRY_CODES = frozenset({"READ_RESPONSE_UNAVAILABLE", "READ_JSON_REQUIRED",
                                 "RUNTIME_STAGE_NOT_RUNNING"})
SERVING_WAIT_SECONDS = 300.0
SERVING_POLL_SECONDS = 5.0

class CollectionBlocked(ValueError):
    pass


# Diagnostic only: report the fixed reason code raised by the collector, the gate
# or the acceptance module. Never echo free text or any secret value.
_REASON = re.compile(r"[A-Z][A-Z0-9_]{0,95}")


def _safe_reason(exc, secrets=()):
    coded = (CollectionBlocked, gate.CombinedEvidenceError, gate.acceptance.EvidenceError)
    text = str(exc)
    if (isinstance(exc, coded) and _REASON.fullmatch(text) is not None
            and not any(value and value in text for value in secrets)):
        return text
    if isinstance(exc, ImportError):
        return "EXECUTION_EXPORT_CLIENT_IMPORT_FAILED"
    return "EXECUTION_EXPORT_COLLECTION_UNAVAILABLE"


_HANDOFF = {
    "EXISTING_EXPORT_CREDENTIALS_REQUIRED": (
        "The collector rejected its local access settings before the export request. "
        "Check the approved operator and tenant settings in GitHub Actions."
    ),
    "OPERATOR_REQUIRED": (
        "The runtime did not recognize the operator. The tenant and export remain unconfirmed. "
        "Compare the approved provisioning record with the GitHub and Space bindings."
    ),
    "TENANT_REQUIRED": (
        "The runtime rejected the tenant before looking up the export. "
        "Check the approved tenant binding on both sides."
    ),
    "OPERATOR_BINDING_CHANGED": (
        "The operator reference changed. Check the original operator and admission record."
    ),
    "EXPORT_ACCESS_DENIED": (
        "The export request was denied. The response does not identify the failed access check. "
        "Review the approved collector configuration."
    ),
    "EXPORT_NOT_FOUND": (
        "The export endpoint returned HTTP 404. This does not establish whether an export exists. "
        "Check the deployed route and the original admission record."
    ),
    "OBSERVATION_EXPORT_UNAVAILABLE": (
        "The observer found no retained export for this request. "
        "Check the original admission, completion, serving boot and expiry."
    ),
    "EXPORT_RATE_LIMITED": (
        "The export read was rate limited. Wait for capacity and recheck the deployment "
        "and original admission before verification."
    ),
}


def _write_failure_summary(code):
    """Only fixed guidance may reach the optional Actions summary."""
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if os.environ.get("GITHUB_ACTIONS") != "true" or not target:
        return
    message = _HANDOFF.get(code, "Review the collector error and the exact deployment record.")
    try:
        path = Path(target)
        if path.is_symlink() or not path.is_file():
            return
        with path.open("a", encoding="utf-8") as stream:
            stream.write(
                "\n### Execution evidence collection stopped\n\n"
                + message
                + "\n\nKeep execution approval on hold. Do not replay the execution. "
                "Follow `docs/runbooks/execution-attestation.md` at the checked-out revision.\n"
            )
    except (OSError, ValueError):
        # A missing or unwritable runner summary cannot change the refusal.
        return


def require(value, code):
    if value is not True:
        raise CollectionBlocked(code)


@lru_cache(maxsize=1)
def _relock():
    spec = importlib.util.spec_from_file_location("_execution_collector_relock", ROOT / ".github/scripts/verify_canonical_a11oy.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _rate_limit_reason(status, *, hub_metadata, authenticated_export):
    if not isinstance(status, int) or status != 429:
        return None
    if hub_metadata:
        return "HF_METADATA_RATE_LIMITED"
    if authenticated_export:
        return "EXPORT_RATE_LIMITED"
    return "READ_RATE_LIMITED"


def fetch_json(client, url, *, authorization=None, tenant=None, hf_token=None):
    allowed = {HF_INFO, ORIGIN + "/api/build-info", ORIGIN + "/api/a11oy/v1/series-a/status",
               ORIGIN + "/api/a11oy/v1/storage/status"}
    export = url.startswith(ORIGIN + EXPORT_PREFIX)
    require(url in allowed or (export and gate.acceptance.HEX64.fullmatch(url[len(ORIGIN + EXPORT_PREFIX):]) is not None),
            "FIXED_READ_ROUTE_REQUIRED")
    headers = {"Accept": "application/json", "Accept-Encoding": "identity", "Cache-Control": "no-store"}
    if url == HF_INFO and hf_token is not None:
        require(type(hf_token) is str and bool(hf_token)
                and not any(character in hf_token for character in "\r\n"),
                "HF_METADATA_CREDENTIALS_REQUIRED")
        headers["Authorization"] = "Bearer " + hf_token
    if authorization is not None or tenant is not None:
        require(export and type(authorization) is str and type(tenant) is str
                and bool(authorization) and bool(tenant)
                and not any(character in authorization + tenant for character in "\r\n"),
                "EXPORT_CREDENTIALS_REQUIRED")
        headers.update(Authorization="Bearer " + authorization, **{"x-a11oy-tenant": tenant})
    # Hosted control-plane reads can transiently fail at the transport layer
    # while the runtime remains unchanged. Retry only that sanitized condition;
    # response, identity, size, encoding, and JSON failures remain fail-closed.
    for attempt in range(3):
        # Closing a refused stream can itself fail. Preserve the decision before
        # letting the context manager unwind, so cleanup cannot cause a replay.
        refusal = None
        deadline = time.monotonic() + 60
        try:
            with client.stream("GET", url, headers=headers, follow_redirects=False) as response:
                refusal = _rate_limit_reason(
                    response.status_code, hub_metadata=url == HF_INFO,
                    authenticated_export=export and authorization is not None,
                )
                if refusal is not None:
                    raise CollectionBlocked(refusal)
                require(str(response.url) == url, "READ_RESPONSE_UNAVAILABLE")
                if url == HF_INFO and response.status_code in (401, 403):
                    refusal = ("HF_METADATA_CREDENTIALS_REQUIRED" if hf_token is None
                               else "HF_METADATA_ACCESS_DENIED")
                    raise CollectionBlocked(refusal)
                if export and authorization is not None:
                    if response.status_code in (401, 403, 404):
                        refusal = "EXPORT_NOT_FOUND" if response.status_code == 404 else "EXPORT_ACCESS_DENIED"
                        raise CollectionBlocked(refusal)
                    if response.status_code == 409:
                        refusal = "EXPORT_CONFLICT"
                        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                        encoding = response.headers.get("content-encoding", "identity").lower()
                        declared = response.headers.get("content-length")
                        bounded = declared is not None and declared.isdigit() and 0 < int(declared) <= MAX_BYTES
                        if content_type == "application/json" and encoding == "identity" and bounded:
                            raw_conflict = bytearray()
                            for chunk in response.iter_bytes():
                                require(time.monotonic() <= deadline, "READ_DEADLINE_EXCEEDED")
                                raw_conflict.extend(chunk)
                                require(len(raw_conflict) <= MAX_BYTES, "READ_SIZE_INVALID")
                            if len(raw_conflict) == int(declared):
                                try:
                                    conflict = gate.acceptance.strict_json(bytes(raw_conflict))
                                except Exception:
                                    conflict = None
                                code = conflict.get("error") if type(conflict) is dict else None
                                if type(code) is str and code in NAMED_EXPORT_CONFLICTS:
                                    refusal = code
                                    raise CollectionBlocked(refusal)
                        # An authenticated export conflict is a refusal, even if
                        # its diagnostic is unavailable or unsafe to relay.
                        raise CollectionBlocked("EXPORT_CONFLICT")
                require(response.status_code == 200, "READ_RESPONSE_UNAVAILABLE")
                require(response.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/json",
                        "READ_JSON_REQUIRED")
                require(response.headers.get("content-encoding", "identity").lower() == "identity", "READ_ENCODING_INVALID")
                declared = response.headers.get("content-length")
                require(declared is None or (declared.isdigit() and 0 < int(declared) <= MAX_BYTES), "READ_SIZE_INVALID")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    require(time.monotonic() <= deadline, "READ_DEADLINE_EXCEEDED")
                    raw.extend(chunk)
                    require(len(raw) <= MAX_BYTES, "READ_SIZE_INVALID")
            require(time.monotonic() <= deadline, "READ_DEADLINE_EXCEEDED")
            require(declared is None or len(raw) == int(declared), "READ_SIZE_MISMATCH")
            require(bool(raw), "READ_BODY_REQUIRED")
            result = gate.acceptance.strict_json(bytes(raw))
            require(type(result) is dict, "READ_OBJECT_REQUIRED")
            return result
        except CollectionBlocked:
            raise
        except httpx.RequestError as exc:
            if refusal is not None:
                raise CollectionBlocked(refusal) from None
            if isinstance(exc, httpx.ReadTimeout) or attempt == 2:
                # Never copy URLs containing signed material, bodies, tokens or
                # provider exception text into logs or a shared artifact.
                raise CollectionBlocked("READ_TRANSPORT_OR_BODY_UNAVAILABLE") from None
        except Exception:
            if refusal is not None:
                raise CollectionBlocked(refusal) from None
            # Non-transport failures are semantic or fixture failures. Preserve
            # the original single-shot fail-closed behavior for those paths.
            raise CollectionBlocked("READ_TRANSPORT_OR_BODY_UNAVAILABLE") from None
        time.sleep(0.5 * (2 ** attempt))
    raise CollectionBlocked("READ_TRANSPORT_OR_BODY_UNAVAILABLE")


def bracket(client, context, *, hf_token=None):
    hf = fetch_json(client, HF_INFO, hf_token=hf_token)
    runtime = hf.get("runtime")
    # Diagnostic split of the former single HF_IDENTITY_MISMATCH check: the
    # exact same fail-closed predicate set, but runtime revision, internal
    # runtime revision and stage failures now carry distinct typed codes so a
    # stale pinned context is diagnosable from the failure receipt alone.
    # Codes never expose response values.
    require(type(runtime) is dict, "HF_IDENTITY_MISMATCH")
    require(hf.get("id") == "SZLHOLDINGS/a11oy" and hf.get("sdk") == "docker"
            and hf.get("private") is False, "HF_IDENTITY_MISMATCH")
    require(runtime.get("stage") == "RUNNING", "RUNTIME_STAGE_NOT_RUNNING")
    require(hf.get("sha") == context.runtime_revision, "RUNTIME_REVISION_MISMATCH")
    require(runtime.get("sha") == context.runtime_revision, "RUNTIME_INTERNAL_REVISION_MISMATCH")
    build = fetch_json(client, ORIGIN + "/api/build-info")
    require(build.get("build", {}).get("revision") == context.source_revision, "SOURCE_IDENTITY_MISMATCH")
    series = fetch_json(client, ORIGIN + "/api/a11oy/v1/series-a/status")
    require(series.get("schema") == "szl.series-a-status/v1"
            and series.get("source_revision") == context.source_revision
            and series.get("runtime_boot_id") == context.runtime_boot_id
            and series.get("signing_key_source") == "persistent:env:SZL_COSIGN_PRIVATE_PEM",
            "PROCESS_IDENTITY_MISMATCH")
    storage = fetch_json(client, ORIGIN + "/api/a11oy/v1/storage/status")
    try:
        relock = _relock()
        relock.validate_state_store_status(storage)
    except Exception:
        raise CollectionBlocked("FENCED_STORAGE_UNAVAILABLE") from None
    try:
        response = relock.requests.Response()
        response.status_code = 200
        response.url = ORIGIN + "/api/a11oy/v1/series-a/status"
        response.headers["content-type"] = "application/json"
        response._content = gate.acceptance.canonical(series)
        relock.validate_route("series_a_status", response, context.source_revision, "SZL_GIT_SHA", ORIGIN,
                              series_a_database="/tmp/a11oy-state/series-a/control-plane-v2.sqlite3")
    except relock.SeriesAEstateError:
        # Never include provider text in a receipt. Only an exact single
        # failure after the validator checked persistence gets a specific code.
        code = "SERIES_A_ESTATE_UNAVAILABLE"
        failures = series.get("critical_failures")
        if (series.get("terminal") is True and series.get("state") == "BLOCKED"
                and type(failures) is list
                and len(failures) == 1 and type(failures[0]) is str):
            code = {
                "github_inventory_unavailable": "SERIES_A_GITHUB_INVENTORY_UNAVAILABLE",
                "huggingface_inventory_unavailable": "SERIES_A_HF_INVENTORY_UNAVAILABLE",
                "canonical_a11oy_singleton_failed": "SERIES_A_SINGLETON_FAILED",
            }.get(failures[0], code)
        raise CollectionBlocked(code) from None
    except relock.SeriesAStatusError as exc:
        if exc.code in (
            "SERIES_A_IDENTITY_UNAVAILABLE", "SERIES_A_CHAIN_HEAD_INVALID",
            "SERIES_A_PERSISTENCE_UNAVAILABLE", "SERIES_A_STORE_IDENTITY_REQUIRED",
        ):
            raise CollectionBlocked(exc.code) from None
        raise CollectionBlocked("SERIES_A_VALIDATION_UNAVAILABLE") from None
    except Exception:
        raise CollectionBlocked("SERIES_A_VALIDATION_UNAVAILABLE") from None
    persisted = series.get("storage")
    require(type(persisted) is dict and re.fullmatch(r"store_[0-9a-f]{32}", str(persisted.get("instance_id"))) is not None
            and type(persisted.get("receipt_count")) is int and persisted["receipt_count"] >= 0
            and type(persisted.get("last_receipt_sequence")) is int
            and persisted["last_receipt_sequence"] >= persisted["receipt_count"], "SERIES_A_STORE_IDENTITY_REQUIRED")
    # Clock ages are validated above and naturally advance. Compare exact
    # identity/checkpoint/counter fields, including every registered store.
    return {"source_revision": context.source_revision, "runtime_revision": context.runtime_revision,
            "runtime_boot_id": context.runtime_boot_id, "storage_epoch": storage["epoch"],
            "storage_sequence": storage["lease"]["sequence"],
            "store_snapshots": {name: item["sha16"] for name, item in storage["stores"].items()},
            "series_store_id": persisted["instance_id"], "series_chain_head": persisted.get("chain_head"),
            "series_receipt_count": persisted["receipt_count"],
            "series_last_sequence": persisted["last_receipt_sequence"]}


def validate_current_export(export, context, *, now=None):
    """Validate the exact current producer wrapper and every native observation."""
    gate.acceptance.fields(export, "schema bundle storage_acknowledgment archive_only publication_eligible execution_authorized passive_probe_modified",
                           "INVALID_COMPLETED_EXPORT")
    require(export["schema"] == "szl.execution-observation-export/v1", "EXPORT_SCHEMA_MISMATCH")
    require(export["archive_only"] is False, "CURRENT_BOOT_EXPORT_REQUIRED")
    # Match the governed operator's native export contract before stripping
    # the wrapper. Only the independent checks below can establish evidence.
    require(export["publication_eligible"] is False and export["execution_authorized"] is False
            and export["passive_probe_modified"] is False, "NATIVE_EXPORT_CLAIMS_INVALID")
    require(type(export["storage_acknowledgment"]) is dict, "INVALID_COMPLETED_EXPORT")
    # Inspect the entire decoded JSON tree, including nested observations and
    # acknowledgment metadata. Never treat any such flag as authorization.
    pending = [export]
    while pending:
        item = pending.pop()
        if type(item) is dict:
            for field in ("execution_authorized", "publication_eligible"):
                if field in item:
                    require(item[field] is False, "NATIVE_EXPORT_CLAIMS_INVALID")
            pending.extend(item.values())
        elif type(item) is list:
            pending.extend(item)
    bundle = export["bundle"]
    require(len(gate.acceptance.canonical(bundle)) <= 1024 * 1024, "ARTIFACT_MEMBER_SIZE_INVALID")
    coverage = gate.validate_execution(bundle, context, source=context.source_revision, now=now)
    return bundle, coverage


def bracket_drift_reason(before, after):
    """Classify an exact-bracket refusal without echoing evidence or IDs.

    No differing state is accepted. This is only a fixed-code diagnostic
    for the operator: storage progress is not independently witnessed
    publication consistency, even when an epoch and a source are unchanged.
    """
    if before == after:
        return None
    known = {
        "source_revision", "runtime_revision", "runtime_boot_id",
        "storage_epoch", "storage_sequence", "store_snapshots",
        "series_store_id", "series_chain_head", "series_receipt_count",
        "series_last_sequence",
    }
    if (type(before) is not dict or type(after) is not dict
            or set(before) != known or set(after) != known):
        return "SOURCE_RUNTIME_OR_STORAGE_CHANGED"
    groups = {
        "IDENTITY": {"source_revision", "runtime_revision", "runtime_boot_id"},
        "FENCE": {"storage_epoch", "series_store_id"},
        "CHECKPOINT": {"storage_sequence", "series_chain_head",
                       "series_receipt_count", "series_last_sequence"},
        "SNAPSHOTS": {"store_snapshots"},
    }
    changed = {name for name in known if before[name] != after[name]}
    involved = [group for group, names in groups.items() if changed & names]
    if len(involved) != 1:
        return "SOURCE_RUNTIME_OR_STORAGE_CHANGED"
    return {
        "IDENTITY": "BRACKET_RUNTIME_IDENTITY_CHANGED",
        "FENCE": "BRACKET_STORAGE_FENCE_CHANGED",
        "CHECKPOINT": "BRACKET_STORAGE_CHECKPOINT_CHANGED",
        "SNAPSHOTS": "BRACKET_STORE_SNAPSHOTS_CHANGED",
    }[involved[0]]


def collect(client, context, *, operator_token, tenant, hf_token=None, now=None):
    """Collect readiness evidence, waiting out a bounded deploy restart.

    The retry is scoped to codes that mean the runtime is not serving yet.
    Every verified refusal still raises on the first attempt, and the healthy
    path issues exactly the requests it issued before there was a wait.
    """
    deadline = time.monotonic() + SERVING_WAIT_SECONDS
    while True:
        try:
            return _collect_once(client, context, operator_token=operator_token,
                                 tenant=tenant, hf_token=hf_token, now=now)
        except CollectionBlocked as exc:
            if (str(exc) not in SERVING_RETRY_CODES
                    or time.monotonic() + SERVING_POLL_SECONDS > deadline):
                raise
        time.sleep(SERVING_POLL_SECONDS)


def _collect_once(client, context, *, operator_token, tenant, hf_token=None, now=None):
    gate._context(context, context.source_revision)
    require(type(operator_token) is str and bool(operator_token) and type(tenant) is str and bool(tenant)
            and not any(character in operator_token + tenant for character in "\r\n"),
            "EXISTING_EXPORT_CREDENTIALS_REQUIRED")
    gate.canonical_matrix()  # exact deployed source owns passive coverage scope
    before = bracket(client, context, hf_token=hf_token)
    export = fetch_json(client, ORIGIN + EXPORT_PREFIX + context.run_nonce,
                        authorization=operator_token, tenant=tenant)
    bundle, coverage = validate_current_export(export, context, now=now)
    after = bracket(client, context, hf_token=hf_token)
    drift = bracket_drift_reason(before, after)
    require(drift is None, drift or "SOURCE_RUNTIME_OR_STORAGE_CHANGED")
    return bundle, {"schema": "szl.execution-readiness-collection/v1", "method": "GET_ONLY",
                    "collected_at": (now or datetime.now(timezone.utc)).isoformat().replace("+00:00", "Z"),
                    "bracket": before, "bundle_sha256": coverage["bundle_sha256"],
                    "plan_sha256": coverage["plan_sha256"], "passive_probe_modified": False,
                    "execution_authorized": False, "provider_state_changed": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--runtime-sha", required=True)
    parser.add_argument("--boot-id", required=True)
    parser.add_argument("--run-nonce", required=True)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()
    try:
        require(all(type(value) is str and bool(value.strip())
                    for value in (args.runtime_sha, args.boot_id, args.run_nonce)),
                "EXECUTION_CONTEXT_REQUIRED")
        import httpx
        pins_raw = os.environ.get("A11OY_EXECUTION_AUTHORITY_PINS_JSON", "")
        require(bool(pins_raw) and len(pins_raw.encode()) <= 16384, "INDEPENDENT_AUTHORITY_PINS_REQUIRED")
        pins = gate.acceptance.strict_json(pins_raw.encode())
        gate.acceptance.fields(pins, "schema approval_public_pem approval_key_id runtime_public_pem runtime_key_id",
                               "INVALID_AUTHORITY_CONFIGURATION")
        require(pins["schema"] == "szl.execution-authority-pins/v1", "AUTHORITY_SCHEMA_MISMATCH")
        context = gate.acceptance.AdmissionContext(args.source_sha, args.runtime_sha, args.boot_id, args.run_nonce,
            pins["approval_public_pem"].encode(), pins["approval_key_id"],
            pins["runtime_public_pem"].encode(), pins["runtime_key_id"])
        with httpx.Client(timeout=httpx.Timeout(20, connect=10), follow_redirects=False, trust_env=True) as client:
            bundle, report = collect(client, context, operator_token=os.environ.get("A11OY_CODE_ADMIN_KEY", ""),
                                     tenant=os.environ.get("A11OY_CODE_TENANT", ""),
                                     hf_token=os.environ.get("HF_METADATA_TOKEN") or None)
        folder = Path(args.out_dir)
        folder.mkdir(parents=True, exist_ok=False)
        for name, value in (("execution-observations.json", bundle), ("execution-collection.json", report),
                            ("execution-authority-pins.json", pins)):
            with (folder / name).open("xb") as stream:
                stream.write(gate.acceptance.canonical(value))
        print(json.dumps({"collected": True, "bundle_sha256": report["bundle_sha256"],
                          "execution_authorized": False, "provider_state_changed": False}))
        return 0
    except Exception as exc:
        code = _safe_reason(exc, (os.environ.get("A11OY_CODE_ADMIN_KEY", ""),
                                  os.environ.get("A11OY_CODE_TENANT", ""),
                                  os.environ.get("HF_METADATA_TOKEN", "")))
        print(json.dumps({"collected": False, "error": code, "execution_authorized": False}), file=sys.stderr)
        _write_failure_summary(code)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
