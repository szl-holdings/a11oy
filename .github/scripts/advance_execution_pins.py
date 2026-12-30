#!/usr/bin/env python3
"""Advance the execution pin variables to the attested deployed runtime.

Post-deploy, pre-handoff pin refresh. The two measurable execution pins
(runtime revision and runtime boot id) are written from the live attested
deployment only, after the live runtime proves the attested source SHA and
two bracketed reads agree. The run nonce stays with the operator acceptance
flow that mints it per boot; a stale nonce fails closed downstream
(CURRENT_BOOT_EXPORT_REQUIRED), so no automated nonce write exists.

Reviewed rulings: SZL-KIMI-LAP119-HFSYNC-PIN-ORDERING (ruling A) and
SZL-KIMI-LAP119-RUNNONCE-DEVIATION (ruling A).

Fail-closed typed failure codes:
  PIN_CREDENTIAL_MISSING          the dedicated pin-writer identity is absent
  PIN_HF_METADATA_DENIED          the Hub denied access to canonical metadata
  PIN_HF_METADATA_REDIRECT        the canonical metadata endpoint redirected
  PIN_RUNTIME_NOT_RUNNING         the live Space never reached RUNNING
  PIN_BRACKET_UNSTABLE            bracketed reads disagreed within the budget
  PIN_ATTESTED_REVISION_MISMATCH  live runtime does not prove the deployed SHA
  PIN_BOOT_ID_MISSING             the live status carries no runtime boot id
  PIN_VARIABLE_WRITE_FAILED       a repository variable read or write failed
  PIN_VERIFY_MISMATCH             a re-read after the write did not reproduce it
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

HEX40 = re.compile(r"^[0-9a-f]{40}$")
BOOT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
PIN_VARIABLES = ("A11OY_EXECUTION_HF_REVISION", "A11OY_EXECUTION_BOOT_ID")


class PinRefreshFailure(Exception):
    def __init__(self, code, rollback=None, *, operation=None):
        super().__init__(code)
        self.code = code
        self.rollback = rollback
        self.operation = operation


HF_METADATA_URL = "https://huggingface.co/api/spaces/SZLHOLDINGS/a11oy"


def fetch_json(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": "szl-estate-pin-refresh"})
    # Public Spaces need no token. Never send the read credential to an
    # application route, a caller-selected Space or a redirect target.
    metadata = url == HF_METADATA_URL
    if metadata:
        token = os.environ.get("HF_SPACE_METADATA_TOKEN", "").strip()
        if token:
            request.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if metadata and response.geturl() != HF_METADATA_URL:
                raise PinRefreshFailure("PIN_HF_METADATA_REDIRECT")
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if metadata and error.code in (401, 403):
            error.close()
            raise PinRefreshFailure("PIN_HF_METADATA_DENIED") from None
        raise


def measure(space, origin, timeout):
    """One governed GET pass over the live runtime identity."""
    info = fetch_json("https://huggingface.co/api/spaces/" + space, timeout)
    runtime = info.get("runtime") or {}
    build = fetch_json(origin + "/api/build-info", timeout)
    status = fetch_json(origin + "/api/a11oy/v1/series-a/status", timeout)
    return {
        "space_sha": info.get("sha"),
        "runtime_sha": runtime.get("sha"),
        "runtime_stage": runtime.get("stage"),
        "build_revision": (build.get("build") or {}).get("revision"),
        "boot_id": status.get("runtime_boot_id"),
    }


def bracketed_measure(space, origin, timeout, delay, budget, measure_fn=None):
    """Accept two stable observations only strictly inside the deadline.

    Clamp each read's timeout and sleep to remaining budget. Network socket
    timeouts are not total I/O deadlines, so reject any late returned evidence.
    """
    read = measure_fn or measure
    deadline = time.monotonic() + budget
    last_code = "PIN_BRACKET_UNSTABLE"

    def remaining():
        return deadline - time.monotonic()

    def bounded_read():
        left = remaining()
        if left <= 0:
            raise PinRefreshFailure(last_code)
        result = read(space, origin, min(timeout, left))
        if remaining() <= 0:
            raise PinRefreshFailure(last_code)
        return result

    def bounded_sleep():
        left = remaining()
        if left > 0:
            time.sleep(min(delay, left))

    while remaining() > 0:
        try:
            first = bounded_read()
            if first.get("runtime_stage") != "RUNNING":
                last_code = "PIN_RUNTIME_NOT_RUNNING"
                bounded_sleep()
                continue
            bounded_sleep()
            second = bounded_read()
            if second.get("runtime_stage") != "RUNNING":
                last_code = "PIN_RUNTIME_NOT_RUNNING"
                bounded_sleep()
                continue
            if first == second and remaining() > 0:
                return first
            last_code = "PIN_BRACKET_UNSTABLE"
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            last_code = "PIN_BRACKET_UNSTABLE"
        bounded_sleep()
    raise PinRefreshFailure(last_code)

def validate(measured, expected_sha):
    """Prove the attested source SHA and a consistent derived Space revision.

    The canonical publish writes a derived COPY set to the HF repository
    (reusable-hf-deploy; tests/test_hf_sync_no_exact_pins.py forbids gating
    deploy on exact identities), so the Space repository SHA never equals
    the GitHub source SHA. The runtime must still prove the attested source
    SHA via its bound build revision, and the Space repository head must be
    exactly the revision the runtime serves; anything else fails closed.
    """
    space_sha = measured.get("space_sha")
    runtime_sha = measured.get("runtime_sha")
    if (not isinstance(space_sha, str) or not HEX40.match(space_sha)
            or not isinstance(runtime_sha, str) or not HEX40.match(runtime_sha)
            or space_sha != runtime_sha
            or measured.get("build_revision") != expected_sha):
        raise PinRefreshFailure("PIN_ATTESTED_REVISION_MISMATCH")
    boot_id = measured.get("boot_id")
    if not isinstance(boot_id, str) or not BOOT_ID.match(boot_id):
        raise PinRefreshFailure("PIN_BOOT_ID_MISSING")
    return {
        "A11OY_EXECUTION_HF_REVISION": measured["runtime_sha"],
        "A11OY_EXECUTION_BOOT_ID": boot_id,
    }


def api_request(token, repository, method, path, body=None):
    url = "https://api.github.com/repos/" + repository + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "User-Agent": "szl-estate-pin-refresh",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with urllib.request.urlopen(request) as response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as error:
        return error.code, {}


def variable_failure(phase, name, status):
    """Record only fixed labels and a numeric status, never the response or value."""
    return PinRefreshFailure("PIN_VARIABLE_WRITE_FAILED", operation={
        "phase": phase,
        "variable": name if name in PIN_VARIABLES else "unknown",
        "http_status": status if type(status) is int and 100 <= status <= 599 else None,
    })


def read_variable(token, repository, name, *, verify=False):
    status, body = api_request(token, repository, "GET", "/actions/variables/" + name)
    if status == 200:
        return body.get("value", "")
    if status == 404:
        return None
    raise variable_failure("verify" if verify else "read_prior", name, status)


def write_variable(token, repository, name, value):
    status, _ = api_request(token, repository, "PATCH",
                            "/actions/variables/" + name, {"name": name, "value": value})
    if status == 204:
        return "updated"
    if status == 404:
        status, _ = api_request(token, repository, "POST", "/actions/variables",
                                {"name": name, "value": value})
        if status == 201:
            return "created"
        raise variable_failure("create", name, status)
    raise variable_failure("update", name, status)


def rollback_pins(token, repository, written, prior):
    """Best-effort restore; every attempt is recorded, never silent."""
    rollback = []
    for name in written:
        old = prior.get(name)
        if old is None:
            rollback.append({"name": name, "restored": False, "reason": "no prior value"})
            continue
        try:
            write_variable(token, repository, name, old)
            rollback.append({"name": name, "restored": True})
        except PinRefreshFailure as failure:
            rollback.append({"name": name, "restored": False, "reason": "rollback write failed",
                             "operation": failure.operation})
    return rollback


def advance_pins(token, repository, pins):
    """All-or-nothing over exactly the two measurable pins."""
    prior = {}
    for name in pins:
        prior[name] = read_variable(token, repository, name)
    writes, written = [], []
    try:
        for name, value in pins.items():
            writes.append({"name": name,
                           "action": write_variable(token, repository, name, value),
                           "value": value})
            written.append(name)
        for name, value in pins.items():
            if read_variable(token, repository, name, verify=True) != value:
                raise PinRefreshFailure("PIN_VERIFY_MISMATCH")
    except PinRefreshFailure as error:
        rollback = rollback_pins(token, repository, written, prior)
        raise PinRefreshFailure(error.code, rollback=rollback, operation=error.operation) from error
    return writes, prior


def write_receipt(path, receipt):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(receipt, handle, indent=2, sort_keys=True)
        handle.write("\n")


def emit(path, line):
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Advance execution pins to the attested deployment.")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--space", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--github-output")
    parser.add_argument("--request-timeout", type=float, default=30.0)
    parser.add_argument("--bracket-delay", type=float, default=30.0)
    parser.add_argument("--budget-seconds", type=float, default=600.0)
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN")
    receipt = {"schema": "szl.execution-pin-refresh/v1",
               "repository": args.repository,
               "expected_sha": args.expected_sha}
    try:
        if not token:
            raise PinRefreshFailure("PIN_CREDENTIAL_MISSING")
        if not HEX40.match(args.expected_sha):
            raise PinRefreshFailure("PIN_ATTESTED_REVISION_MISMATCH")
        measured = bracketed_measure(args.space, args.origin, args.request_timeout,
                                     args.bracket_delay, args.budget_seconds)
        receipt["measured"] = measured
        pins = validate(measured, args.expected_sha)
        writes, prior = advance_pins(token, args.repository, pins)
        receipt["writes"] = writes
        receipt["prior_values_present"] = {name: prior[name] is not None for name in prior}
        receipt["outcome"] = "PIN_REFRESH_GREEN"
        write_receipt(args.receipt, receipt)
        if args.github_output:
            emit(args.github_output, "pins_refreshed=true")
            emit(args.github_output, "hf_revision=" + pins["A11OY_EXECUTION_HF_REVISION"])
            emit(args.github_output, "boot_id=" + pins["A11OY_EXECUTION_BOOT_ID"])
        print("PIN_REFRESH_GREEN")
        return 0
    except PinRefreshFailure as error:
        receipt["outcome"] = error.code
        if error.rollback is not None:
            receipt["rollback"] = error.rollback
        if error.operation is not None:
            receipt["failed_operation"] = error.operation
        write_receipt(args.receipt, receipt)
        if error.operation is not None or error.rollback is not None:
            # Emit the same bounded diagnosis even when the artifact is inaccessible.
            print(json.dumps({"failed_operation": error.operation,
                              "rollback": error.rollback}, sort_keys=True))
        print(error.code)
        return 3


if __name__ == "__main__":
    sys.exit(main())
