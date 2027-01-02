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
  PIN_PROCESS_IDENTITY_MISMATCH  status does not bind this source and boot
  PIN_RUNTIME_CHANGED            the deployment changed while advancing pins
  PIN_RUNTIME_RECHECK_FAILED     runtime could not be read around the writes
  PIN_VARIABLE_WRITE_FAILED       a repository variable write or rollback failed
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
from http.client import HTTPException

HEX40 = re.compile(r"^[0-9a-f]{40}$")
BOOT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
PIN_VARIABLES = ("A11OY_EXECUTION_HF_REVISION", "A11OY_EXECUTION_BOOT_ID")
MAX_RESPONSE_BYTES = 1024 * 1024


class PinRefreshFailure(Exception):
    def __init__(self, code, rollback=None, diagnostic=None, indeterminate=None):
        super().__init__(code)
        self.code = code
        self.rollback = rollback
        # Safe, structured receipt diagnostic: only the GitHub operation
        # (GET/PATCH/POST), the observed integer HTTP status when one was
        # received, a fixed category and validated rate-limit hints. Never
        # tokens, bodies, raw headers, URLs, or arbitrary error strings.
        self.diagnostic = diagnostic
        # Set when a write's outcome is interrupted: its result is unknown,
        # never claimed applied, atomic, or undone.
        self.indeterminate = indeterminate
        self.operation = None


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
    runtime = info.get("runtime") if isinstance(info, dict) else None
    build = fetch_json(origin + "/api/build-info", timeout)
    status = fetch_json(origin + "/api/a11oy/v1/series-a/status", timeout)
    if not isinstance(runtime, dict) or not isinstance(build, dict) or not isinstance(status, dict):
        raise ValueError("invalid runtime identity response")
    build_info = build.get("build")
    revision = build_info.get("revision") if isinstance(build_info, dict) else None
    # The independent verifier may still be waiting for this workflow to
    # complete. Compare its process binding without treating it as approval.
    identity = status.get("runtime_source_identity")
    bound = (status.get("schema") == "szl.series-a-status/v1"
             and status.get("source_revision") == revision
             and isinstance(identity, dict)
             and identity.get("runtime_boot_id") == status.get("runtime_boot_id"))
    return {
        "process_bound": bound,
        "space_sha": info.get("sha"),
        "runtime_sha": runtime.get("sha"),
        "runtime_stage": runtime.get("stage"),
        "build_revision": revision,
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
        except (urllib.error.URLError, OSError, HTTPException, ValueError, RecursionError):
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
    if (not isinstance(space_sha, str) or not HEX40.fullmatch(space_sha)
            or not isinstance(runtime_sha, str) or not HEX40.fullmatch(runtime_sha)
            or space_sha != runtime_sha
            or measured.get("build_revision") != expected_sha):
        raise PinRefreshFailure("PIN_ATTESTED_REVISION_MISMATCH")
    boot_id = measured.get("boot_id")
    if not isinstance(boot_id, str) or not BOOT_ID.fullmatch(boot_id):
        raise PinRefreshFailure("PIN_BOOT_ID_MISSING")
    if measured.get("process_bound") is not True:
        raise PinRefreshFailure("PIN_PROCESS_IDENTITY_MISMATCH")
    return {
        "A11OY_EXECUTION_HF_REVISION": measured["runtime_sha"],
        "A11OY_EXECUTION_BOOT_ID": boot_id,
    }


def _request_failure(method, status, category):
    """Keep receipt diagnostics limited to fixed, non-secret fields."""
    operation = method if method in {"GET", "PATCH", "POST"} else None
    if not isinstance(status, int) or isinstance(status, bool) or not 100 <= status <= 599:
        status = None
    return PinRefreshFailure(
        "PIN_VARIABLE_WRITE_FAILED",
        diagnostic={"operation": operation, "status": status, "category": category},
    )


def _single_header(headers, name):
    if headers is None:
        return None
    # Real HTTPMessage objects support repeated, case-insensitive fields.
    if hasattr(headers, "get_all"):
        values = headers.get_all(name, [])
    else:
        values = [headers[key] for key in headers if key.lower() == name.lower()]
    if len(values) == 1 and isinstance(values[0], str):
        return values[0].strip(" \t")
    return None


def _header_seconds(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}", value):
        return None
    return int(value)


def _github_limit_failure(method, status, headers):
    """Distinguish exhausted quota, HTTP 429, and a server-requested pause.

    GitHub documents a zero remaining quota on primary-limit failures. A
    403 with only Retry-After does not identify the cause of the refusal.
    """
    remaining = _single_header(headers, "X-RateLimit-Remaining")
    retry = _header_seconds(_single_header(headers, "Retry-After"))
    if remaining == "0":
        category = "primary_rate_limit"
    elif status == 429:
        category = "rate_limit"
    elif retry is not None:
        category = "server_backoff"
    else:
        category = "http_error"
    failure = _request_failure(method, status, category)
    if remaining == "0":
        reset = _header_seconds(_single_header(headers, "X-RateLimit-Reset"))
        if reset is not None:
            failure.diagnostic["reset_epoch_seconds"] = reset
        if _single_header(headers, "X-RateLimit-Resource") == "core":
            failure.diagnostic["resource"] = "core"
    if retry is not None:
        failure.diagnostic["retry_after_seconds"] = retry
    return failure


def api_request(token, repository, method, path, body=None, timeout=30.0):
    """Bound a GitHub request and retain only safe failure diagnostics.

    The socket timeout and response-size cap bound individual I/O calls.
    They are not a total wall-clock deadline. No automatic retry is made.
    """
    url = "https://api.github.com/repos/" + repository + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "User-Agent": "szl-estate-pin-refresh",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    status = None
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise _request_failure(method, status, "invalid_response")
            text = raw.decode("utf-8")
            parsed = json.loads(text) if text else {}
            if not isinstance(parsed, dict):
                raise _request_failure(method, status, "invalid_response")
            return status, parsed
    except urllib.error.HTTPError as error:
        status = error.code
        # The status already proves an HTTP error. Do not drain an unused
        # error body; even a bounded drain can block on a slow response.
        try:
            error.close()
        except Exception:
            pass
        if status in (403, 429):
            raise _github_limit_failure(method, status, error.headers) from None
        return status, {}
    except (urllib.error.URLError, TimeoutError, OSError, HTTPException) as error:
        timed_out = (isinstance(error, TimeoutError)
                     or isinstance(getattr(error, "reason", None), TimeoutError))
        category = "timeout" if timed_out else "transport"
        raise _request_failure(method, status, category) from None
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _request_failure(method, status, "invalid_response") from None


def _write_uncertain(error):
    """A rejected 4xx write is known not accepted; other failures may apply."""
    status = (error.diagnostic or {}).get("status")
    return not (isinstance(status, int) and not isinstance(status, bool)
                and 400 <= status < 500)


def _variable_request(token, repository, name, phase, timeout, value=None):
    """Keep the workflow's phase and the transport diagnosis on the same failure."""
    method = {"read_prior": "GET", "verify": "GET", "update": "PATCH", "create": "POST"}[phase]
    path = "/actions/variables" + ("" if method == "POST" else "/" + name)
    body = None if method == "GET" else {"name": name, "value": value}
    try:
        status, response = api_request(token, repository, method, path, body, timeout=timeout)
        if status == 404 and method in ("GET", "PATCH"):
            return None
        if status != {"GET": 200, "PATCH": 204, "POST": 201}[method]:
            raise _request_failure(method, status, "http_error")
        if method == "GET":
            if (not isinstance(response, dict) or response.get("name") != name
                    or not isinstance(response.get("value"), str)):
                raise _request_failure(method, status, "invalid_response")
            return response["value"]
        return "updated" if method == "PATCH" else "created"
    except PinRefreshFailure as error:
        error.operation = {
            "phase": phase,
            "variable": name if name in PIN_VARIABLES else "unknown",
            "http_status": (error.diagnostic or {}).get("status"),
        }
        raise


def read_variable(token, repository, name, timeout=30.0, *, verify=False):
    phase = "verify" if verify else "read_prior"
    return _variable_request(token, repository, name, phase, timeout)


def write_variable(token, repository, name, value, timeout=30.0):
    action = _variable_request(token, repository, name, "update", timeout, value)
    if action is None:
        return _variable_request(token, repository, name, "create", timeout, value)
    return action


def rollback_pins(token, repository, written, prior, timeout):
    """Best-effort restore; every attempt is recorded, never silent."""
    rollback = []
    for name in written:
        old = prior.get(name)
        if old is None:
            rollback.append({"name": name, "restored": False, "reason": "no prior value"})
            continue
        try:
            write_variable(token, repository, name, old, timeout)
            rollback.append({"name": name, "restored": True})
        except PinRefreshFailure as error:
            result = {"name": name, "restored": False, "reason": "rollback write failed",
                      "operation": error.operation}
            if error.diagnostic is not None:
                result["diagnostic"] = error.diagnostic
            if _write_uncertain(error):
                result["indeterminate"] = True
            rollback.append(result)
    return rollback


def advance_pins(token, repository, pins, timeout, *, confirm_runtime):
    """Update two pins with best-effort compensation for confirmed writes.

    Separate REST requests are not atomic. An interrupted write is never
    claimed applied or undone, and compensation can itself fail.
    """
    prior = {}
    for name in pins:
        prior[name] = read_variable(token, repository, name, timeout)
    confirm_runtime()
    writes, written = [], []
    in_flight = None
    try:
        for name, value in pins.items():
            in_flight = (name, value)
            action = write_variable(token, repository, name, value, timeout)
            writes.append({"name": name,
                           "action": action,
                           "value": value})
            written.append(name)
            in_flight = None
        for name, value in pins.items():
            if read_variable(token, repository, name, timeout, verify=True) != value:
                raise PinRefreshFailure("PIN_VERIFY_MISMATCH")
        confirm_runtime()
    except PinRefreshFailure as error:
        rollback = rollback_pins(token, repository, written, prior, timeout)
        indeterminate = None
        if in_flight is not None and _write_uncertain(error):
            name, _ = in_flight
            operation = (error.diagnostic or {}).get("operation")
            indeterminate = {"name": name, "operation": operation}
        error.rollback = rollback
        error.indeterminate = indeterminate
        raise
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
        if not HEX40.fullmatch(args.expected_sha):
            raise PinRefreshFailure("PIN_ATTESTED_REVISION_MISMATCH")
        measured = bracketed_measure(args.space, args.origin, args.request_timeout,
                                     args.bracket_delay, args.budget_seconds)
        receipt["measured"] = measured
        pins = validate(measured, args.expected_sha)

        def confirm_runtime():
            # A restart can preserve both source and Space SHA. Compare the
            # original process too, without adopting a new boot mid-transaction.
            try:
                current = measure(args.space, args.origin, args.request_timeout)
            except (urllib.error.URLError, OSError, HTTPException, ValueError, RecursionError):
                raise PinRefreshFailure("PIN_RUNTIME_RECHECK_FAILED") from None
            if current != measured:
                raise PinRefreshFailure("PIN_RUNTIME_CHANGED")

        writes, prior = advance_pins(token, args.repository, pins, args.request_timeout,
                                     confirm_runtime=confirm_runtime)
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
        if error.diagnostic is not None:
            receipt["diagnostic"] = error.diagnostic
        if error.indeterminate is not None:
            receipt["indeterminate_write"] = error.indeterminate
        if error.operation is not None:
            receipt["failed_operation"] = error.operation
        write_receipt(args.receipt, receipt)
        if error.operation is not None or error.rollback is not None:
            summary = {"failed_operation": error.operation, "rollback": error.rollback}
            if error.diagnostic is not None:
                summary["diagnostic"] = error.diagnostic
            print(json.dumps(summary, sort_keys=True))
        print(error.code)
        return 3


if __name__ == "__main__":
    sys.exit(main())
