"""Read-only P4 activation observation; never grants execution authority.

Uses the canonical Space only. No writes, redirects, retries, DSN, or migration.
Credentials and tenant identifiers are private inputs and never enter reports.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
import urllib.error
import urllib.request

ORIGIN = "https://szlholdings-a11oy.hf.space"
READY = "/api/a11oy/v1/release-lifecycle/ready"
ASSETS = "/api/a11oy/v1/release-lifecycle/assets"
BUILD = "/api/build-info"
VERSIONS = [
    "0001_release_lifecycle", "0002_queued_run_state",
    "0003_outbox_dispatch_and_governed_proof",
    "0004_governed_run_nonce_ledger",
]
MAX_BYTES = 1024 * 1024


def result(reason=None):
    return {
        "status": "HOLD" if reason else "P4_ACTIVATION_OBSERVED",
        "reason": reason,
        "production_ready": False,
        "execution_authority": False,
        "same_process_binding": "NOT_ESTABLISHED",
    }


def _source(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def _tenant(value):
    if type(value) is not str or not value or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
        return True
    except UnicodeError:
        return False


def _check_build(payload, expected_source):
    if type(payload) is not dict or type(payload.get("build")) is not dict:
        return "BUILD_INVALID"
    revision = payload["build"].get("revision")
    if not _source(revision):
        return "BUILD_INVALID"
    if revision != expected_source:
        return "SOURCE_REVISION_MISMATCH"
    return None


def _check_ready(ready):
    if type(ready) is not dict or ready.get("ok") is not True:
        return "READY_INVALID"
    schema = ready.get("schema")
    if (type(schema) is not dict or schema.get("ok") is not True
            or schema.get("state") != "SCHEMA_CURRENT"):
        return "SCHEMA_INVALID"
    for field in ("expected_versions", "applied_versions"):
        if type(schema.get(field)) is not list or schema[field] != VERSIONS:
            return "MIGRATION_VERSION_MISMATCH"
    auth = ready.get("auth")
    if type(auth) is not dict or auth.get("state") != "TENANT_AUTH_CONFIGURED":
        return "AUTH_INVALID"
    return None


def assess(build_before, ready, assets, build_after, expected_source, expected_tenant):
    """Grade supplied observations. Extra public fields are allowed."""
    if not _source(expected_source):
        return result("EXPECTED_SOURCE_INVALID")
    if not _tenant(expected_tenant):
        return result("EXPECTED_TENANT_INVALID")
    for payload in (build_before, build_after):
        reason = _check_build(payload, expected_source)
        if reason:
            return result(reason)
    reason = _check_ready(ready)
    if reason:
        return result(reason)
    if type(assets) is not dict or assets.get("ok") is not True:
        return result("ASSETS_INVALID")
    if type(assets.get("tenant_id")) is not str or assets["tenant_id"] != expected_tenant:
        return result("TENANT_MISMATCH")
    if type(assets.get("assets")) is not list or any(type(a) is not dict for a in assets["assets"]):
        return result("ASSETS_INVALID")
    return result()


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("DUPLICATE_JSON_KEY")
        value[key] = item
    return value


def _nonfinite(_value):
    raise ValueError("NONFINITE_JSON")


def _finite_float(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("NONFINITE_JSON")
    return parsed


def decode_json(body):
    if len(body) > MAX_BYTES:
        raise ValueError("BODY_TOO_LARGE")
    return json.loads(body.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_nonfinite, parse_float=_finite_float)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("REDIRECT_REFUSED")


def _fetch(path, token, timeout):
    if path not in (BUILD, READY, ASSETS):
        raise ValueError("PATH_REFUSED")
    if token is not None and path != ASSETS:
        raise ValueError("TOKEN_SCOPE_REFUSED")
    headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(ORIGIN + path, headers=headers, method="GET")
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(request, timeout=timeout) as response:
        status = response.status
        lengths = response.headers.get_all("Content-Length", [])
        if len(lengths) > 1 or (lengths and "Transfer-Encoding" in response.headers):
            raise ValueError("AMBIGUOUS_CONTENT_LENGTH")
        declared = None
        if lengths:
            value = lengths[0].strip()
            if not re.fullmatch(r"[0-9]+", value):
                raise ValueError("INVALID_CONTENT_LENGTH")
            declared = int(value)
            if declared > MAX_BYTES:
                raise ValueError("BODY_TOO_LARGE")
        body = response.read(MAX_BYTES + 1)
        if declared is not None and len(body) != declared:
            raise ValueError("INCOMPLETE_BODY")
    return status, decode_json(body)


def collect(expected_source, expected_tenant, token, *, fetch=None, clock=time.monotonic):
    if not _source(expected_source):
        return result("EXPECTED_SOURCE_INVALID")
    if not _tenant(expected_tenant):
        return result("EXPECTED_TENANT_INVALID")
    if (type(token) is not str or not token or len(token) > 4096
            or any(ord(c) < 33 or ord(c) > 126 for c in token)):
        return result("CANARY_TOKEN_INVALID")
    fetch = fetch or _fetch
    deadline = clock() + 30
    observations = []
    try:
        for path in (BUILD, READY, ASSETS, BUILD):
            remaining = deadline - clock()
            if remaining <= 0:
                return result("OBSERVATION_TIMEOUT")
            status, payload = fetch(path, token if path == ASSETS else None, min(8, remaining))
            if clock() >= deadline:
                return result("OBSERVATION_TIMEOUT")
            if type(status) is not int or status != 200:
                return result("HTTP_STATUS")
            reason = (_check_build(payload, expected_source) if path == BUILD
                      else _check_ready(payload) if path == READY else None)
            if reason:
                return result(reason)
            observations.append(payload)
        return assess(*observations, expected_source, expected_tenant)
    except Exception:
        # Never echo URL, response, private tenant, bearer, or raw exception.
        return result("OBSERVATION_UNAVAILABLE")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-source", required=True)
    args = parser.parse_args(argv)
    observation = collect(
        args.expected_source, os.getenv("A11OY_P4_CANARY_TENANT"),
        os.getenv("A11OY_P4_CANARY_TOKEN"),
    )
    print(json.dumps(observation, sort_keys=True))
    return 0 if observation["status"] == "P4_ACTIVATION_OBSERVED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
