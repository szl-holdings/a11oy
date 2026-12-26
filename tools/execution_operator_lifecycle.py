#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Governed operator lifecycle driver for execution observations.

Codifies docs/runbooks/execution-attestation.md steps 2-6 as one reviewed,
fail-closed tool: request (challenge) -> independent signed authorization
(offline approval of the emitted plan template) -> bounded execution admission
-> immutable completed export check -> context publication for GET-only
collection by CI.

This tool never removes a guard, never holds or discovers the approval private
key, never signs a plan, and never prints a credential. Every refusal is a
fixed uppercase code. The collector in .github/scripts/ and the runtime in
observer_runtime.py stay exactly as they are; the runtime re-verifies
everything server-side.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools import execution_acceptance as acceptance  # noqa: E402

ORIGIN = acceptance.ORIGIN
PREFIX = "/api/a11oy/v1/series-a/execution-observations"
CHALLENGE_TYPE = "application/vnd.szl.execution-observation-challenge.v1+json"
PLAN_VALIDITY = timedelta(minutes=10)
OPERATOR_KEY_ENV = "A11OY_CODE_ADMIN_KEY"
TENANT_ENV = "A11OY_CODE_TENANT"
SIGNING_KEY_SOURCE = "persistent:env:SZL_COSIGN_PRIVATE_PEM"
PUBLICATION_SCHEMA = "szl.execution-context-publication/v1"


class LifecycleBlocked(ValueError):
    pass


def require(condition, code):
    if condition is not True:
        raise LifecycleBlocked(code)


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def now_or(value=None):
    return datetime.now(timezone.utc) if value is None else value


def credentials(env=None):
    """Resolve the operator secret and tenant from the environment only."""
    env = os.environ if env is None else env
    admin = (env.get(OPERATOR_KEY_ENV) or "").strip()
    tenant = (env.get(TENANT_ENV) or "").strip()
    require(bool(admin) and bool(tenant)
            and not any(character in admin + tenant for character in "\r\n"),
            "OPERATOR_CREDENTIAL_REQUIRED")
    require(admin != tenant, "OPERATOR_CREDENTIAL_REQUIRED")
    return admin, tenant


def load_pins(raw):
    """Parse the independent public authority pins; never accept them from a wire."""
    require(type(raw) is str and bool(raw) and len(raw.encode()) <= 16384,
            "INDEPENDENT_AUTHORITY_PINS_REQUIRED")
    pins = acceptance.strict_json(raw.encode())
    acceptance.fields(pins, "schema approval_public_pem approval_key_id runtime_public_pem runtime_key_id",
                      "INVALID_AUTHORITY_CONFIGURATION")
    require(pins["schema"] == "szl.execution-authority-pins/v1", "AUTHORITY_SCHEMA_MISMATCH")
    require(pins["approval_key_id"] != pins["runtime_key_id"], "SEPARATE_APPROVAL_AUTHORITY_REQUIRED")
    acceptance.public_key(pins["approval_public_pem"].encode(), pins["approval_key_id"])
    acceptance.public_key(pins["runtime_public_pem"].encode(), pins["runtime_key_id"])
    return pins


def context_from(pins, challenge):
    """Build the admission context from deployment pins and the signed challenge only."""
    return acceptance.AdmissionContext(
        challenge["source_revision"], challenge["runtime_revision"],
        challenge["runtime_boot_id"], challenge["run_nonce"],
        pins["approval_public_pem"].encode(), pins["approval_key_id"],
        pins["runtime_public_pem"].encode(), pins["runtime_key_id"])


def operator_reference(tenant):
    return "shared-operator:tenant-sha256:" + hashlib.sha256(tenant.encode()).hexdigest()


def preflight(client, challenge=None, *, expected_source, now=None):
    """Read-only identity preflight; refuses source or runtime movement."""
    now = now_or(now)
    status, build = _get_json(client, "/api/build-info", "BUILD_INFO_UNAVAILABLE")
    require(build.get("build", {}).get("revision") == expected_source, "SOURCE_MOVED")
    status, series = _get_json(client, "/api/a11oy/v1/series-a/status", "SERIES_A_STATUS_UNAVAILABLE")
    require(series.get("schema") == "szl.series-a-status/v1"
            and series.get("source_revision") == expected_source
            and series.get("signing_key_source") == SIGNING_KEY_SOURCE,
            "PROCESS_IDENTITY_CHANGED")
    if challenge is not None:
        require(series.get("runtime_boot_id") == challenge["runtime_boot_id"],
                "RUNTIME_BOOT_CHANGED")
        require(acceptance.moment(series.get("valid_until")) > now,
                "DEPLOY_WINDOW_CLOSED")
    return series


def _get_json(client, path, code):
    status, raw = client.get(ORIGIN + path)
    require(status == 200 and type(raw) is bytes and bool(raw), code)
    try:
        value = acceptance.strict_json(raw)
    except Exception:
        raise LifecycleBlocked(code) from None
    require(type(value) is dict, code)
    return status, value


def request(client, pins, expected_source, *, admin_key, tenant, now=None):
    """Preflight, then request a signed challenge for this exact deployment."""
    now = now_or(now)
    preflight(client, expected_source=expected_source, now=now)
    status, raw = client.post(ORIGIN + PREFIX + "/challenge", admin_key=admin_key,
                              tenant=tenant)
    require(status == 200 and type(raw) is bytes and bool(raw), "CHALLENGE_UNAVAILABLE")
    try:
        result = acceptance.strict_json(raw)
    except Exception:
        raise LifecycleBlocked("CHALLENGE_UNAVAILABLE") from None
    acceptance.fields(result, "challenge receipt execution_authorized", "INVALID_CHALLENGE_RESPONSE")
    require(result["execution_authorized"] is False, "CHALLENGE_AUTHORITY_INVALID")
    challenge = result["challenge"]
    runtime = acceptance.public_key(pins["runtime_public_pem"].encode(), pins["runtime_key_id"])
    verified = acceptance.verify(result["receipt"], CHALLENGE_TYPE, runtime, pins["runtime_key_id"])
    require(acceptance.canonical(verified) == acceptance.canonical(challenge),
            "CHALLENGE_SIGNATURE_INVALID")
    acceptance.fields(challenge, "schema origin source_revision runtime_revision runtime_boot_id "
                                 "run_nonce operator_reference issued_at expires_at approval_key_id "
                                 "runtime_key_id execution_authorized", "INVALID_CHALLENGE_RESPONSE")
    require(challenge["schema"] == "szl.execution-observation-challenge/v1"
            and challenge["origin"] == ORIGIN
            and challenge["execution_authorized"] is False, "CHALLENGE_IDENTITY_INVALID")
    require(acceptance.SHA40.fullmatch(challenge["source_revision"] or "") is not None
            and challenge["source_revision"] == expected_source, "CHALLENGE_SOURCE_MISMATCH")
    require(acceptance.SHA40.fullmatch(challenge["runtime_revision"] or "") is not None,
            "CHALLENGE_RUNTIME_REVISION_INVALID")
    acceptance.text(challenge["runtime_boot_id"], "CHALLENGE_BOOT_ID_REQUIRED")
    require(acceptance.HEX64.fullmatch(challenge["run_nonce"] or "") is not None,
            "CHALLENGE_NONCE_REQUIRED")
    require(challenge["operator_reference"] == operator_reference(tenant),
            "TENANT_BINDING_CHANGED")
    require(challenge["approval_key_id"] == pins["approval_key_id"]
            and challenge["runtime_key_id"] == pins["runtime_key_id"], "CHALLENGE_AUTHORITY_MISMATCH")
    issued, expires = acceptance.moment(challenge["issued_at"]), acceptance.moment(challenge["expires_at"])
    require(issued <= now <= expires and timedelta(0) < expires - issued <= acceptance.MAX_AGE,
            "CHALLENGE_EXPIRED_OR_INVALID")
    return challenge


def plan_template(challenge, case_spec, *, now=None, validity=PLAN_VALIDITY):
    """Emit the exact unsigned plan for offline approval signing.

    The template carries no authority: it becomes admissible only after the
    approval holder signs it offline and `admit` re-verifies the signed envelope
    against the deployment pins.
    """
    now = now_or(now)
    require(type(case_spec) is dict and set(case_spec) == set(acceptance.CONTRACTS),
            "COMPLETE_CASE_SPEC_REQUIRED")
    cases = []
    for case_id, path in acceptance.CONTRACTS.items():
        spec = acceptance.fields(case_spec[case_id], "body expected_status "
                                "response_assertions readback_assertions", "INVALID_CASE_SPEC")
        require(type(spec["expected_status"]) is int and 200 <= spec["expected_status"] < 300,
                "SUCCESS_STATUS_REQUIRED")
        require(type(spec["body"]) is dict and bool(spec["body"])
                and len(acceptance.canonical(spec["body"])) <= acceptance.MAX_BODY,
                "EXPLICIT_BODY_REQUIRED")
        for name in ("response_assertions", "readback_assertions"):
            require(type(spec[name]) is dict and 0 < len(spec[name]) <= 16, "ASSERTIONS_REQUIRED")
            for pointer in spec[name]:
                require(type(pointer) is str and pointer.startswith("/") and len(pointer) <= 256,
                        "JSON_POINTER_REQUIRED")
        cases.append({"id": case_id, "method": "POST", "path": path, "body": spec["body"],
                      "expected_status": spec["expected_status"],
                      "response_assertions": dict(spec["response_assertions"]),
                      "readback_assertions": dict(spec["readback_assertions"])})
    end = now + validity
    require(end <= acceptance.moment(challenge["expires_at"]), "PLAN_WINDOW_EXCEEDS_CHALLENGE")
    return {"schema": "szl.execution-acceptance-plan/v1", "origin": ORIGIN,
            "source_revision": challenge["source_revision"],
            "runtime_revision": challenge["runtime_revision"],
            "runtime_boot_id": challenge["runtime_boot_id"],
            "run_nonce": challenge["run_nonce"],
            "operator_reference": challenge["operator_reference"],
            "issued_at": stamp(now), "expires_at": stamp(end),
            "max_requests": 5, "retries": 0, "cases": cases}


class Journal:
    """Persisted single-use nonce guard; a replayed nonce is refused, never resumed."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._used = None

    def used(self):
        if self._used is None:
            self._used = set()
            if self.path.exists():
                for line in self.path.read_text(encoding="utf-8").splitlines():
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if type(record) is dict and type(record.get("run_nonce")) is str:
                        self._used.add(record["run_nonce"])
        return self._used

    def reserve(self, nonce, expected_source):
        used = self.used()
        require(nonce not in used, "NONCE_REPLAY_REFUSED")
        raw = acceptance.canonical({"event": "admit_intent", "run_nonce": nonce,
                                    "source_revision": expected_source,
                                    "at": stamp(now_or())}) + b"\n"
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(raw.decode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        used.add(nonce)


def admit(client, pins, challenge, envelope, *, admin_key, tenant, expected_source,
          journal=None, now=None):
    """Independently verify the signed authorization, then admit one bounded run.

    The signed plan is verified against pins and the challenge context before
    any POST: an absent operator, a wrong tenant, an expired or unsigned
    authorization, a replayed nonce and source movement all refuse client-side.
    The runtime re-verifies everything server-side regardless.
    """
    now = now_or(now)
    require(bool(admin_key) and bool(tenant), "OPERATOR_CREDENTIAL_REQUIRED")
    require(challenge["operator_reference"] == operator_reference(tenant),
            "TENANT_BINDING_CHANGED")
    if journal is not None:
        journal.reserve(challenge["run_nonce"], expected_source)
    context = context_from(pins, challenge)
    plan = acceptance.validate_plan(envelope, context, now=now)
    require(plan["operator_reference"] == challenge["operator_reference"],
            "TENANT_BINDING_CHANGED")
    require(plan["run_nonce"] == challenge["run_nonce"], "PLAN_NONCE_MISMATCH")
    preflight(client, challenge, expected_source=expected_source, now=now)
    status, raw = client.post(ORIGIN + PREFIX + "/run", admin_key=admin_key, tenant=tenant,
                             payload={"plan": envelope, "run_nonce": challenge["run_nonce"]})
    require(status == 200 and type(raw) is bytes and bool(raw), "EXECUTION_ADMISSION_REFUSED")
    export = _parse_export(raw)
    status, again = client.get(ORIGIN + PREFIX + "/exports/" + challenge["run_nonce"],
                               admin_key=admin_key, tenant=tenant)
    require(status == 200 and type(again) is bytes and again == raw, "EXPORT_MISMATCH")
    _parse_export(again)
    return export, {
        "schema": PUBLICATION_SCHEMA,
        "source_revision": challenge["source_revision"],
        "runtime_revision": challenge["runtime_revision"],
        "runtime_boot_id": challenge["runtime_boot_id"],
        "run_nonce": challenge["run_nonce"],
        "export_sha256": acceptance.digest(raw),
        "plan_sha256": acceptance.digest(acceptance.canonical(plan)),
        "approval_key_id": pins["approval_key_id"],
        "runtime_key_id": pins["runtime_key_id"],
        "execution_authorized": False,
        "collected_at": stamp(now),
    }


def _parse_export(raw):
    """Confirm the completed export is the immutable current-boot wrapper."""
    try:
        export = acceptance.strict_json(raw)
    except Exception:
        raise LifecycleBlocked("EXPORT_INVALID") from None
    acceptance.fields(export, "schema bundle storage_acknowledgment archive_only "
                              "publication_eligible execution_authorized passive_probe_modified",
                     "EXPORT_INVALID")
    require(export["schema"] == "szl.execution-observation-export/v1"
            and export["archive_only"] is False
            and export["execution_authorized"] is False
            and export["passive_probe_modified"] is False, "EXPORT_INVALID")
    return export


def publish(report, path):
    """Write the CI context publication (repo variables for GET-only collection)."""
    acceptance.fields(report, "schema source_revision runtime_revision runtime_boot_id "
                              "run_nonce export_sha256 plan_sha256 approval_key_id "
                              "runtime_key_id execution_authorized collected_at",
                     "PUBLICATION_INVALID")
    target = Path(path)
    require(target.exists() is False, "PUBLICATION_ALREADY_EXISTS")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as stream:
        stream.write(acceptance.canonical(report).decode("utf-8") + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    return target


def _http_client():
    import httpx

    class Client:
        def __init__(self):
            self.inner = httpx.Client(timeout=httpx.Timeout(30, connect=10),
                                      follow_redirects=False, trust_env=True)

        def get(self, url, admin_key=None, tenant=None):
            response = self.inner.get(url, headers=_headers(admin_key, tenant))
            return response.status_code, response.content

        def post(self, url, admin_key=None, tenant=None, payload=None):
            body = None if payload is None else acceptance.canonical(payload)
            response = self.inner.post(url, headers=_headers(admin_key, tenant), content=body)
            return response.status_code, response.content

    def _headers(admin_key, tenant):
        headers = {"Accept": "application/json", "Cache-Control": "no-store"}
        if admin_key is not None or tenant is not None:
            headers["Authorization"] = "Bearer " + (admin_key or "")
            headers["x-a11oy-tenant"] = tenant or ""
        return headers

    return Client()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("request", "admit"))
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--pins-file", required=True)
    parser.add_argument("--case-spec", help="JSON file of five contract case specs (request)")
    parser.add_argument("--challenge-file", help="Signed challenge response (admit)")
    parser.add_argument("--plan-envelope", help="Offline-signed approval envelope (admit)")
    parser.add_argument("--journal", default=None, help="Nonce journal path (admit)")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        require(acceptance.SHA40.fullmatch(args.source_sha or "") is not None,
                "EXACT_SOURCE_REQUIRED")
        pins = load_pins(Path(args.pins_file).read_text(encoding="utf-8"))
        admin, tenant = credentials()
        client = _http_client()
        if args.action == "request":
            require(args.case_spec is not None, "CASE_SPEC_REQUIRED")
            challenge = request(client, pins, args.source_sha, admin_key=admin, tenant=tenant)
            spec = acceptance.strict_json(Path(args.case_spec).read_bytes())
            plan = plan_template(challenge, spec)
            Path(args.out).write_bytes(acceptance.canonical(
                {"schema": "szl.execution-plan-request/v1", "challenge": challenge,
                 "plan": plan, "execution_authorized": False}))
            return 0
        require(args.challenge_file is not None and args.plan_envelope is not None,
                "ADMISSION_INPUTS_REQUIRED")
        result = acceptance.strict_json(Path(args.challenge_file).read_bytes())
        challenge = result["challenge"]
        envelope = acceptance.strict_json(Path(args.plan_envelope).read_bytes())
        journal = Journal(args.journal) if args.journal else None
        export, report = admit(client, pins, challenge, envelope, admin_key=admin,
                               tenant=tenant, expected_source=args.source_sha, journal=journal)
        publish(report, args.out)
        print(json.dumps({"admitted": True, "run_nonce": report["run_nonce"],
                          "execution_authorized": False}))
        return 0
    except Exception as exc:
        code = str(exc)
        safe = code if (isinstance(exc, (LifecycleBlocked, acceptance.EvidenceError))
                        and code.isupper() and code.replace("_", "").isalnum()) else "LIFECYCLE_UNAVAILABLE"
        print(json.dumps({"admitted": False, "error": safe, "execution_authorized": False}),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
