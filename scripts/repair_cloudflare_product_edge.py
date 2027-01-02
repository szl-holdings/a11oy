#!/usr/bin/env python3
"""Deploy and prove the bounded Cloudflare edge for the A11oy product domain.

The controller has authority over exactly two Worker routes:

* ``a-11-oy.com/*`` reverse-proxies to the fixed public
  ``SZLHOLDINGS/a11oy`` Space origin while preserving the visitor-facing host;
* ``www.a-11-oy.com/*`` returns a path/query-preserving 301 to the apex.

Worker Routes receive traffic only through Cloudflare-proxied DNS records. This
controller may therefore change one fieldâ€”``proxied``â€”on the existing exact
A/AAAA/CNAME records for the apex and www hosts. It never creates or deletes DNS
records, never changes record names, types, content, TTLs, comments, tags, or
settings, and rolls back every proxy-state change if public proof fails.

When the web records are already proxied, a missing exact route may be created
only with a content-addressed Worker script whose account-wide name is absent
or has exact source bytes. A new upload uses a create-only precondition, and
the source is read back before any route write. Existing routes are not changed.
Failed public proof rolls
back only newly created routes; an uncertain provider outcome is reported as
UNKNOWN. Foreign or ambiguous provider state fails closed. Credentials and
full provider IDs are never written to the receipt.

Four exact production route patterns owned by other estate Workers (the x402
revenue tracker, the evidence-snapshot service and the curation atlas) are
explicitly enumerated and expected during proxied cutover. Their more specific
Cloudflare route patterns keep precedence over the apex catch-all, so the
product edge never shadows their traffic; anything not enumerated, or an
expected pattern under an unexpected owner, still fails closed. The
governed-inference gateway is not authorized by a name prefix: it requires an
exact verified owner entry before a mutating cutover. Verify-only no-ops may
retain unrelated hosts, but unexpected same-host overlaps still fail closed.
The exact baseline/readback guarantees in this revision apply to proxied
plans. DNS-only legacy reconciliation is a separate pre-existing path and is
not production-qualified by this change. A provider change after the final
read is UNKNOWN; no atomic conditional route update is assumed.
"""
from __future__ import annotations

import argparse
import email.parser
import email.policy
import hashlib
import http.client
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

API = "https://api.cloudflare.com/client/v4"
_PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WORKER = ROOT / "cloudflare" / "a11oy-product-root-worker.mjs"
SCRIPT_NAME = "szl-a11oy-product-edge-v3"
PROXIED_SCRIPT_PREFIX = "szl-a11oy-product-edge-v4-"
RETIRED_ROOT_SCRIPT = "szl-a11oy-product-root-v1"
RETIRED_WWW_SCRIPT = "szl-a11oy-www-redirect-v2"
KNOWN_SCRIPT_NAMES = frozenset(
    {SCRIPT_NAME, RETIRED_ROOT_SCRIPT, RETIRED_WWW_SCRIPT}
)
ZONE_NAME = "a-11-oy.com"
APEX_ROUTE = "a-11-oy.com/*"
WWW_ROUTE = "www.a-11-oy.com/*"
LEGACY_APEX_ROOT_ROUTE = "a-11-oy.com/"
DESIRED_ROUTES = (APEX_ROUTE, WWW_ROUTE)
EXPECTED_FOREIGN_ROUTES: dict[str, tuple[str, ...]] = {
    "a-11-oy.com/api/a11oy/v1/*": ("szl-revenue-tracker",),
    "a-11-oy.com/v1/*": ("szl-revenue-tracker",),
    "api.a-11-oy.com/v1/evidence-snapshot": ("szl-evidence-snapshot",),
    "atlas.a-11-oy.com/*": ("curation-atlas",),
}
# Rollback completeness is provable against the provider API only up to a
# single read-to-delete round trip: each rolled-back route is re-verified
# (exact id, pattern and script) against a fresh listing immediately before
# its DELETE and read back afterwards, but the routes API offers no
# conditional delete, so a concurrent in-place mutation of the same route id
# landing inside that window is not atomically excludable. Receipts that ran
# a route rollback carry this limitation verbatim so the completeness claim
# never overstates what the API can prove.
ROUTE_ROLLBACK_LIMITATION = (
    "Route rollback re-verifies each route's exact id, pattern and script "
    "against a fresh listing immediately before deleting it and readbacks "
    "after; the provider routes API offers no conditional delete, so a "
    "concurrent in-place mutation of the same route id inside that single "
    "check-to-delete window is not atomically excludable."
)
# Prefix-only ownership is not an authorization grant. Exact verified owners
# must be added to EXPECTED_FOREIGN_ROUTES instead of inferred from a name.
WEB_HOSTS = (ZONE_NAME, f"www.{ZONE_NAME}")
WEB_RECORD_TYPES = frozenset({"A", "AAAA", "CNAME"})
EDGE_MARKER = "a11oy-product-edge-v3"
WWW_PROBE_PATH = "/__szl_edge_probe__/path"
WWW_PROBE_QUERY = "contract=v3&preserve=yes"
CORS_PROBE_ORIGIN = "https://edge-probe.invalid"
HEALTH_PROBE_PATH = "/api/a11oy/healthz"
ROOT_CANONICAL_LINK = '<https://a-11-oy.com/>; rel="canonical"'
HEALTH_CANONICAL_LINK = (
    '<https://a-11-oy.com/api/a11oy/healthz>; rel="canonical"'
)
BLOCKED_PUBLIC_RESPONSE_HEADERS = (
    "traceparent",
    "tracestate",
    "x-backend-server",
    "x-hf-replica",
    "x-proxied-host",
    "x-proxied-path",
    "x-proxied-replica",
    "x-replica",
    "x-replica-id",
    "x-span-id",
    "x-trace-id",
    "x-upstream-addr",
    "x-upstream-address",
    "x-upstream-host",
    "x-vsp-otel",
)


class EdgeError(RuntimeError):
    """Fail-closed provider or public-proof error."""

    def __init__(self, message: str, *, uncertain: bool = False) -> None:
        super().__init__(message)
        self.uncertain = uncertain


class DnsMutationError(EdgeError):
    """DNS activation failed after one or more bounded mutations."""

    def __init__(
        self,
        message: str,
        *,
        results: list[dict[str, Any]],
        rollback: list[dict[str, Any]],
        attempted: dict[str, Any] | None = None,
        request_sent: bool = False,
        uncertain: bool = False,
    ) -> None:
        super().__init__(message)
        self.results = results
        self.rollback = rollback
        self.attempted = attempted
        self.request_sent = request_sent
        self.uncertain = uncertain


class RouteMutationError(EdgeError):
    """A route write may have taken effect without an acknowledgement."""

    def __init__(
        self,
        message: str,
        *,
        results: list[dict[str, Any]],
        attempted: dict[str, Any],
        request_sent: bool = True,
    ) -> None:
        super().__init__(message)
        self.results = results
        self.attempted = attempted
        self.request_sent = request_sent


def immutable_script_name(worker: Path) -> str:
    """Never replace a script that may already serve live traffic."""
    return PROXIED_SCRIPT_PREFIX + hashlib.sha256(worker.read_bytes()).hexdigest()[:16]


def _object_result(value: dict[str, Any], context: str) -> dict[str, Any]:
    """Return a mutation result object or fail closed on malformed JSON."""
    result = value.get("result")
    if not isinstance(result, dict):
        raise EdgeError(f"{context}: invalid result object", uncertain=True)
    return result


def _path_segment(value: Any) -> str:
    """Validate and encode one conservative provider resource identifier."""
    if not isinstance(value, str) or _PROVIDER_ID_RE.fullmatch(value) is None:
        raise EdgeError("INVALID_PROVIDER_PATH_SEGMENT", uncertain=True)
    try:
        return urllib.parse.quote(value, safe="")
    except UnicodeEncodeError as exc:
        raise EdgeError("INVALID_PROVIDER_PATH_SEGMENT", uncertain=True) from exc


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Expose 3xx responses instead of following them."""

    def redirect_request(self, request, file_pointer, code, message, headers, new_url):  # type: ignore[no-untyped-def]
        return None


def _provider_open(request: urllib.request.Request, timeout: int):
    """Open a fixed provider request without following redirects."""
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def token() -> str:
    return (
        os.environ.get("CLOUDFLARE_API_TOKEN")
        or os.environ.get("CF_API_TOKEN")
        or os.environ.get("CLOUDFLARE_TOKEN")
        or os.environ.get("CF_TOKEN")
        or os.environ.get("CLOUDFLARE_WORKERS_API_TOKEN")
        or ""
    ).strip()


def _safe_error(error: BaseException, bearer: str) -> str:
    try:
        text = str(error)
    except Exception:
        text = "<unprintable>"
    if bearer:
        text = text.replace(bearer, "<redacted>")
    return " ".join(text.split())[:4000] or "<empty>"


def request_json(
    method: str,
    path: str,
    *,
    bearer: str,
    payload: Any | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    body = None
    request_headers = {
        "Authorization": f"Bearer {bearer}",
        "Accept": "application/json",
    }
    if headers:
        request_headers.update(headers)
    if payload is not None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        API + path,
        data=body,
        method=method,
        headers=request_headers,
    )
    try:
        with _provider_open(request, timeout=45) as response:
            value = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Do not copy provider response bodies into receipts: they can contain
        # full route/DNS identifiers or other provider-controlled content.
        # HTTP errors can coincide with an applied mutation (including 408,
        # throttling and proxy responses). Require readback instead of assuming
        # that a sub-500 response was definitive.
        raise EdgeError(f"Cloudflare HTTP {exc.code}", uncertain=True) from exc
    except (
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        http.client.HTTPException,
        OSError,
    ) as exc:
        raise EdgeError("Cloudflare request failed or returned invalid JSON", uncertain=True) from exc
    if not isinstance(value, dict):
        raise EdgeError("Cloudflare returned a non-object JSON response", uncertain=True)
    if value.get("success") is not True:
        raise EdgeError("Cloudflare rejected request", uncertain=True)
    return value


def multipart_module(source: bytes) -> tuple[bytes, str]:
    boundary = "----szl" + secrets.token_hex(16)
    metadata = json.dumps(
        {"main_module": "worker.mjs", "compatibility_date": "2026-09-03"},
        separators=(",", ":"),
    ).encode("utf-8")
    chunks = [
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="metadata"\r\n'
            "Content-Type: application/json\r\n\r\n"
        ).encode(),
        metadata,
        b"\r\n",
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="worker.mjs"; filename="worker.mjs"\r\n'
            "Content-Type: application/javascript+module\r\n\r\n"
        ).encode(),
        source,
        b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    return b"".join(chunks), boundary


def upload_worker(
    account_id: str,
    bearer: str,
    worker: Path,
    *,
    script_name: str = SCRIPT_NAME,
    create_only: bool = False,
) -> dict[str, Any]:
    _path_segment(account_id)
    _path_segment(script_name)
    body, boundary = multipart_module(worker.read_bytes())
    headers = {
        "Authorization": f"Bearer {bearer}",
        "Accept": "application/json",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    if create_only:
        # A concurrent account writer must not turn this PUT into replacement.
        headers["If-None-Match"] = "*"
    request = urllib.request.Request(
        f"{API}/accounts/{_path_segment(account_id)}/workers/scripts/{_path_segment(script_name)}",
        data=body,
        method="PUT",
        headers=headers,
    )
    try:
        with _provider_open(request, timeout=60) as response:
            value = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise EdgeError(f"Worker upload HTTP {exc.code}", uncertain=True) from exc
    except (
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        http.client.HTTPException,
        OSError,
    ) as exc:
        raise EdgeError("Worker upload failed or returned invalid JSON", uncertain=True) from exc
    if not isinstance(value, dict):
        raise EdgeError("Worker upload returned a non-object JSON response", uncertain=True)
    if value.get("success") is not True:
        raise EdgeError("Worker upload rejected", uncertain=True)
    _object_result(value, "WORKER_UPLOAD")
    return value


def inspect_worker_script(
    account_id: str, bearer: str, script_name: str, expected_source: bytes
) -> str:
    """Prove an account-level name is absent or already has exact source bytes."""
    _path_segment(account_id)
    _path_segment(script_name)
    value = request_json(
        "GET", f"/accounts/{_path_segment(account_id)}/workers/scripts", bearer=bearer
    )
    info = value.get("result_info")
    if not isinstance(info, dict) or "total_pages" not in info:
        raise EdgeError("INVALID_WORKER_SCRIPT_PAGINATION", uncertain=True)
    pages = info["total_pages"]
    if isinstance(pages, bool) or not isinstance(pages, int):
        raise EdgeError("INVALID_WORKER_SCRIPT_PAGINATION", uncertain=True)
    if pages != 1:
        raise EdgeError("AMBIGUOUS_WORKER_SCRIPT_PAGINATION", uncertain=True)
    rows = value.get("result")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise EdgeError("INVALID_WORKER_SCRIPT_LIST", uncertain=True)
    names = [row.get("id") for row in rows]
    if any(not isinstance(name, str) or not name for name in names):
        raise EdgeError("INVALID_WORKER_SCRIPT_NAME")
    for name in names:
        _path_segment(name)
    if len(names) != len(set(names)):
        raise EdgeError("DUPLICATE_WORKER_SCRIPT_NAME")
    if script_name not in names:
        return "absent"

    request = urllib.request.Request(
        f"{API}/accounts/{_path_segment(account_id)}/workers/scripts/{_path_segment(script_name)}/content/v2",
        method="GET",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    try:
        with _provider_open(request, timeout=45) as response:
            actual = response.read()
            headers = getattr(response, "headers", None)
            content_type = headers.get("Content-Type", "") if headers else ""
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        TimeoutError,
        http.client.HTTPException,
        OSError,
    ) as exc:
        raise EdgeError("WORKER_SCRIPT_READBACK_UNAVAILABLE", uncertain=True) from exc
    if "multipart/form-data" in content_type.lower():
        module = _module_part_from_multipart(actual, content_type)
        if module is None:
            raise EdgeError("WORKER_SCRIPT_READBACK_UNPARSEABLE")
        actual = module
    if actual != expected_source:
        raise EdgeError("WORKER_SCRIPT_NAME_COLLISION")
    return "identical"


def _module_part_from_multipart(body: bytes, content_type: str) -> bytes | None:
    """Fail-closed extraction of the single worker.mjs part of a readback."""
    header = (
        b"Content-Type: "
        + content_type.encode("utf-8", "replace")
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
    )
    try:
        message = email.parser.BytesParser(
            policy=email.policy.default
        ).parsebytes(header + body)
        modules = [
            part.get_payload(decode=True)
            for part in message.walk()
            if part.get_filename() == "worker.mjs"
        ]
    except Exception:
        return None
    if len(modules) != 1 or not isinstance(modules[0], bytes):
        return None
    return modules[0]


def _routes_by_pattern(current: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_pattern: dict[str, dict[str, Any]] = {}
    for row in current:
        pattern = str(row.get("pattern") or "")
        if not pattern:
            continue
        if pattern in by_pattern:
            raise EdgeError(f"DUPLICATE_ROUTE_PATTERN: {pattern}")
        by_pattern[pattern] = row
    return by_pattern


def foreign_route_is_expected(pattern: str, script: str) -> bool:
    """True only for an exact, explicitly enumerated production owner."""
    return pattern in EXPECTED_FOREIGN_ROUTES and script in EXPECTED_FOREIGN_ROUTES[pattern]


def _route_host(pattern: str) -> str | None:
    """Return the confidently parsed hostname, or None when ambiguous.

    Provider route patterns are untrusted input. An optional explicit scheme
    qualifier is stripped before the host partitions, and any form that still
    cannot be classified with certainty (path-less, port-qualified, or a
    lone scheme such as ``https:``) returns None, which callers treat as an
    unexpected overlap and fail closed instead of misclassifying the route
    as unrelated.
    """
    body = pattern
    scheme, separator, remainder = body.partition("://")
    if separator and scheme:
        body = remainder
    host, path_separator, _ = body.partition("/")
    if not path_separator or not host:
        return None
    if ":" in host:
        return None
    return host.rstrip(".").lower()


def _overlapping_routes(
    by_pattern: dict[str, dict[str, Any]], *, include_unrelated: bool
) -> list[str]:
    """Return unexpected routes that can affect a proxied product plan."""
    desired_hosts = {ZONE_NAME, f"www.{ZONE_NAME}"}
    overlapping: list[str] = []
    for pattern, row in by_pattern.items():
        if pattern in DESIRED_ROUTES or foreign_route_is_expected(
            pattern, str(row.get("script") or "")
        ):
            continue
        host = _route_host(pattern)
        if include_unrelated or host is None or host in desired_hosts:
            overlapping.append(pattern)
    return sorted(overlapping)


def route_plan(
    current: list[dict[str, Any]],
    *,
    dns_is_proxied: bool,
    script_name: str = SCRIPT_NAME,
    allow_proxied_create: bool = False,
) -> list[dict[str, Any]]:
    """Return a bounded route plan without replacing live foreign traffic."""
    by_pattern = _routes_by_pattern(current)
    plan: list[dict[str, Any]] = []

    if dns_is_proxied and allow_proxied_create:
        desired = [by_pattern.get(pattern) for pattern in DESIRED_ROUTES]
        missing = any(row is None for row in desired)
        overlapping = _overlapping_routes(by_pattern, include_unrelated=False)
        if overlapping:
            raise EdgeError("OVERLAPPING_LIVE_ROUTE: " + ", ".join(overlapping))
        if missing:
            # A catch-all route must not be installed over another live Worker.
            # The dedicated script name is content-addressed so uploading it
            # cannot change any existing route's runtime.
            if not script_name.startswith(PROXIED_SCRIPT_PREFIX):
                raise EdgeError("PROXIED_CUTOVER_REQUIRES_IMMUTABLE_SCRIPT")
            # A missing catch-all route requires the original zone-wide
            # overlap check before any legacy-route handling.
            overlapping = _overlapping_routes(
                by_pattern, include_unrelated=True
            )
            if overlapping:
                raise EdgeError("OVERLAPPING_LIVE_ROUTE: " + ", ".join(sorted(overlapping)))
        if missing:
            for row in desired:
                if row is not None and row.get("script") not in {
                    script_name,
                    SCRIPT_NAME,
                }:
                    raise EdgeError("MIXED_LIVE_ROUTE_OWNERSHIP")
        elif all(row is not None and row.get("script") == SCRIPT_NAME for row in desired):
            # An already working v3 installation is a strict no-op.
            script_name = SCRIPT_NAME

    legacy = by_pattern.get(LEGACY_APEX_ROOT_ROUTE)
    if legacy is not None:
        script = legacy.get("script")
        route_id = legacy.get("id")
        if script not in KNOWN_SCRIPT_NAMES or not route_id:
            raise EdgeError(
                "LEGACY_APEX_ROUTE_CONFLICT: "
                f"{LEGACY_APEX_ROOT_ROUTE} is owned by {script!r}"
            )
        if dns_is_proxied:
            raise EdgeError(
                "LIVE_ROUTE_MUTATION_BLOCKED: a known legacy apex-root route "
                "exists while DNS is already proxied"
            )
        plan.append(
            {
                "action": "delete-known-legacy-apex-root",
                "pattern": LEGACY_APEX_ROOT_ROUTE,
                "route_id": str(route_id),
                "script": str(script),
            }
        )

    for role, pattern in (("apex", APEX_ROUTE), ("www", WWW_ROUTE)):
        existing = by_pattern.get(pattern)
        if existing is None:
            if dns_is_proxied and not allow_proxied_create:
                raise EdgeError(
                    f"LIVE_ROUTE_MUTATION_BLOCKED: {pattern} is missing while "
                    "DNS is already proxied"
                )
            plan.append(
                {
                    "action": f"create-{role}-route",
                    "pattern": pattern,
                    "script": script_name,
                }
            )
            continue

        script = existing.get("script")
        route_id = existing.get("id")
        if script not in KNOWN_SCRIPT_NAMES | {script_name} or not route_id:
            raise EdgeError(
                f"{role.upper()}_ROUTE_CONFLICT: {pattern} is owned by {script!r}"
            )
        if script == script_name or (
            dns_is_proxied and allow_proxied_create and script == SCRIPT_NAME
        ):
            plan.append(
                {
                    "action": f"verify-{role}-route",
                    "pattern": pattern,
                    "route_id": str(route_id),
                    "script": str(script),
                }
            )
            continue
        if dns_is_proxied:
            raise EdgeError(
                f"LIVE_ROUTE_MUTATION_BLOCKED: {pattern} is owned by the "
                f"different {script!r} script while DNS is already proxied"
            )
        plan.append(
            {
                "action": f"update-{role}-route",
                "pattern": pattern,
                "route_id": str(route_id),
                "from_script": str(script),
                "script": script_name,
            }
        )
    if dns_is_proxied and allow_proxied_create and any(
        not item["action"].startswith("verify-") for item in plan
    ):
        # A mutating proxied plan must not shadow an unlisted route. Verify-only
        # no-ops are allowed to retain unrelated routes; final snapshot
        # verification detects any concurrent route-table change.
        overlapping = _overlapping_routes(
            by_pattern, include_unrelated=True
        )
        if overlapping:
            raise EdgeError("OVERLAPPING_LIVE_ROUTE: " + ", ".join(sorted(overlapping)))
    return plan


def apply_route_plan(
    zone_id: str,
    bearer: str,
    plan: list[dict[str, Any]],
    *,
    dry_run: bool,
    expected_routes: list[dict[str, Any]] | None = None,
    guard_live_create: bool = False,
) -> list[dict[str, Any]]:
    """Apply a bounded route plan and report exact per-item outcomes.

    The optional ``expected_routes`` baseline is an in-memory snapshot the
    caller supplies: the guarded update/delete precondition establishes
    consistency with that snapshot, not with live provider state, and a
    concurrent provider change between snapshot and write can still surface
    as a provider-side mismatch rather than as this precondition.
    """
    results: list[dict[str, Any]] = []
    for item in plan:
        action = item["action"]
        if action.startswith("verify-"):
            results.append({**item, "state": "already-current"})
            continue
        if dry_run:
            results.append({**item, "state": "would-apply"})
            continue

        if expected_routes is not None and (
            action.startswith("update-")
            or action == "delete-known-legacy-apex-root"
        ):
            expected_script = (
                item.get("from_script")
                if action.startswith("update-")
                else item.get("script")
            )
            matches = [
                row
                for row in expected_routes
                if str(row.get("id") or "") == str(item.get("route_id") or "")
                and row.get("pattern") == item.get("pattern")
                and row.get("script") == expected_script
            ]
            if len(matches) != 1:
                raise RouteMutationError(
                    "ROUTE_EXPECTED_BASELINE_MISSING",
                    results=results,
                    attempted=item,
                    request_sent=False,
                )

        try:
            zone_segment = _path_segment(zone_id)
            route_segment = (
                _path_segment(item.get("route_id"))
                if action.startswith("update-")
                or action == "delete-known-legacy-apex-root"
                else None
            )
        except EdgeError as exc:
            raise RouteMutationError(
                str(exc), results=results, attempted=item, request_sent=False
            ) from exc

        if action == "delete-known-legacy-apex-root":
            try:
                value = request_json(
                    "DELETE",
                    f"/zones/{zone_segment}/workers/routes/{route_segment}",
                    bearer=bearer,
                )
                deleted_result = _object_result(value, "ROUTE_DELETE")
                # A DELETE acknowledgement alone is not proof of absence: a
                # well-formed acknowledgement is resolved by an exact
                # pattern/ID readback, including DNS-only plans; a malformed
                # acknowledgement is reported as an uncertain outcome
                # without inventing a readback result.
                remaining = [
                    row
                    for row in fetch_routes(zone_id, bearer)
                    if row.get("pattern") == item["pattern"]
                    or str(row.get("id") or "") == str(item.get("route_id") or "")
                ]
            except EdgeError as exc:
                raise RouteMutationError(
                    "ROUTE_DELETE_READBACK_UNAVAILABLE: " + str(exc),
                    results=results,
                    attempted=item,
                    request_sent=True,
                ) from exc
            if remaining:
                raise RouteMutationError(
                    "ROUTE_DELETE_READBACK_FAILED",
                    results=results,
                    attempted=item,
                    request_sent=True,
                )
            results.append(
                {**item, "state": "deleted", "provider_result": deleted_result}
            )
            if expected_routes is not None:
                expected_routes[:] = [
                    row
                    for row in expected_routes
                    if str(row.get("id") or "") != str(item.get("route_id") or "")
                ]
            continue

        payload = {"pattern": item["pattern"], "script": item["script"]}
        if guard_live_create and action.startswith("create-"):
            if expected_routes is None:
                raise EdgeError("LIVE_ROUTE_BASELINE_MISSING")
            try:
                observed = fetch_routes(zone_id, bearer)
            except EdgeError as exc:
                raise RouteMutationError(
                    "ROUTE_PREFLIGHT_UNAVAILABLE: " + str(exc),
                    results=results,
                    attempted=item,
                    request_sent=False,
                ) from exc
            if (
                route_snapshot(observed) != route_snapshot(expected_routes)
                or any(row.get("pattern") == item["pattern"] for row in observed)
            ):
                raise RouteMutationError(
                    "ROUTE_STATE_DRIFT_BEFORE_WRITE",
                    results=results,
                    attempted=item,
                    request_sent=False,
                )
        try:
            if action.startswith("update-"):
                value = request_json(
                    "PUT",
                    f"/zones/{zone_segment}/workers/routes/{route_segment}",
                    bearer=bearer,
                    payload=payload,
                )
                state = "updated"
            elif action.startswith("create-"):
                value = request_json(
                    "POST",
                    f"/zones/{zone_segment}/workers/routes",
                    bearer=bearer,
                    payload=payload,
                )
                state = "created"
            else:  # pragma: no cover - route_plan owns this enum
                raise EdgeError(f"unsupported route-plan action: {action}")
        except EdgeError as exc:
            raise RouteMutationError(
                str(exc), results=results, attempted=item
            ) from exc
        try:
            result = _object_result(value, "ROUTE_MUTATION")
        except EdgeError as exc:
            raise RouteMutationError(
                str(exc),
                results=results + [{**item, "state": "unknown"}],
                attempted=item,
                request_sent=True,
            ) from exc
        if action.startswith("create-"):
            route_id = result.get("id")
            if (
                not isinstance(route_id, str)
                or _PROVIDER_ID_RE.fullmatch(route_id) is None
                or result.get("script") != item.get("script")
            ):
                raise RouteMutationError(
                    "ROUTE_CREATE_ACK_IDENTITY_MISMATCH",
                    results=results + [{**item, "state": "unknown"}],
                    attempted=item,
                    request_sent=True,
                )
        elif action.startswith("update-"):
            route_id = item.get("route_id")
            if (
                not isinstance(route_id, str)
                or _PROVIDER_ID_RE.fullmatch(route_id) is None
                or not isinstance(result.get("id"), str)
                or _PROVIDER_ID_RE.fullmatch(result["id"]) is None
                or result.get("id") != route_id
                or result.get("script") != item.get("script")
            ):
                raise RouteMutationError(
                    "ROUTE_UPDATE_ACK_IDENTITY_MISMATCH",
                    results=results + [{**item, "state": "unknown"}],
                    attempted=item,
                    request_sent=True,
                )
        else:  # pragma: no cover - route_plan owns this enum
            raise EdgeError(f"unsupported route-plan action: {action}")
        try:
            observed = fetch_routes(zone_id, bearer)
        except EdgeError as exc:
            prefix = (
                "ROUTE_CREATE_READBACK_UNAVAILABLE"
                if action.startswith("create-")
                else "ROUTE_UPDATE_READBACK_UNAVAILABLE"
            )
            raise RouteMutationError(
                prefix + ": " + str(exc),
                results=results + [{**item, "state": "unknown"}],
                attempted=item,
                request_sent=True,
            ) from exc
        matches = [
            row
            for row in observed
            if row.get("id") == route_id and row.get("pattern") == item.get("pattern")
        ]
        if len(matches) != 1 or matches[0].get("script") != item.get("script"):
            prefix = (
                "ROUTE_CREATE_READBACK_FAILED"
                if action.startswith("create-")
                else "ROUTE_UPDATE_READBACK_FAILED"
            )
            raise RouteMutationError(
                prefix,
                results=results + [{**item, "state": "unknown"}],
                attempted=item,
                request_sent=True,
            )
        observed_route = matches[0]
        results.append(
            {
                **item,
                "state": state,
                "provider_route_id": observed_route["id"],
                "provider_script": observed_route["script"],
            }
        )
        if expected_routes is not None:
            # Advance the baseline only from the exact readback row. In
            # particular, an update followed by a create must not make the
            # create preflight mistake our own update for concurrent drift.
            if action.startswith("create-"):
                expected_routes.append(
                    {
                        "id": observed_route["id"],
                        "pattern": observed_route["pattern"],
                        "script": observed_route["script"],
                    }
                )
            elif action.startswith("update-"):
                for row in expected_routes:
                    if (
                        row.get("id") == observed_route["id"]
                        and row.get("pattern") == observed_route["pattern"]
                    ):
                        row["script"] = observed_route["script"]
                        break
                else:
                    raise RouteMutationError(
                        "ROUTE_EXPECTED_BASELINE_MISSING",
                        results=results,
                        attempted=item,
                        request_sent=True,
                    )
    return results


def fetch_routes(zone_id: str, bearer: str) -> list[dict[str, Any]]:
    value = request_json(
        "GET", f"/zones/{_path_segment(zone_id)}/workers/routes", bearer=bearer
    )
    info = value.get("result_info")
    if not isinstance(info, dict) or "total_pages" not in info:
        raise EdgeError("INVALID_WORKER_ROUTE_PAGINATION", uncertain=True)
    pages = info["total_pages"]
    if isinstance(pages, bool) or not isinstance(pages, int):
        raise EdgeError("INVALID_WORKER_ROUTE_PAGINATION", uncertain=True)
    if pages != 1:
        raise EdgeError("AMBIGUOUS_WORKER_ROUTE_PAGINATION", uncertain=True)
    rows = value.get("result")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise EdgeError("INVALID_WORKER_ROUTE_RESULT", uncertain=True)
    for row in rows:
        if any(
            not isinstance(row.get(field), str) or not row[field]
            for field in ("id", "pattern", "script")
        ):
            raise EdgeError("INVALID_WORKER_ROUTE_RESULT", uncertain=True)
        _path_segment(row["id"])
    return rows


def route_snapshot(routes: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return sorted(
        (
            str(row.get("id") or ""),
            str(row.get("pattern") or ""),
            str(row.get("script") or ""),
        )
        for row in routes
    )


def verify_desired_routes(
    zone_id: str,
    bearer: str,
    plan: list[dict[str, Any]],
    *,
    expected_routes: list[dict[str, Any]] | None = None,
) -> None:
    observed = fetch_routes(zone_id, bearer)
    if expected_routes is not None and route_snapshot(observed) != route_snapshot(
        expected_routes
    ):
        raise EdgeError("ROUTE_STATE_DRIFT_AFTER_CUTOVER")
    by_pattern = _routes_by_pattern(observed)
    for item in plan:
        if item["pattern"] not in DESIRED_ROUTES:
            continue
        current = by_pattern.get(item["pattern"])
        if not current or current.get("script") != item["script"] or not current.get("id"):
            raise EdgeError("ROUTE_POSTCONDITION_FAILED: " + item["pattern"])


def rollback_created_routes(
    zone_id: str, bearer: str, results: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Delete only the exact routes created by this cutover, with readback."""
    rollback: list[dict[str, Any]] = []
    for item in reversed(results):
        if item.get("state") != "created":
            continue
        route_id = str(item.get("provider_route_id") or "")
        if item.get("pattern") not in DESIRED_ROUTES or not route_id:
            rollback.append({**item, "state": "rollback-unknown"})
            continue
        try:
            matches = [
                row
                for row in fetch_routes(zone_id, bearer)
                if row.get("pattern") == item["pattern"]
                or str(row.get("id") or "") == route_id
            ]
            if not matches:
                rollback.append({**item, "state": "already-absent"})
                continue
            if (
                len(matches) != 1
                or matches[0].get("id") != route_id
                or matches[0].get("pattern") != item["pattern"]
                or matches[0].get("script") != item["script"]
            ):
                rollback.append({**item, "state": "rollback-unknown"})
                continue
            try:
                value = request_json(
                    "DELETE",
                    f"/zones/{_path_segment(zone_id)}/workers/routes/{_path_segment(route_id)}",
                    bearer=bearer,
                )
            except EdgeError:
                # A lost DELETE acknowledgement is resolved by fresh readback.
                pass
            else:
                try:
                    _object_result(value, "ROUTE_ROLLBACK_DELETE")
                except EdgeError:
                    # A malformed acknowledgement is not a successful delete.
                    rollback.append({**item, "state": "rollback-unknown"})
                    continue
            remaining = [
                row
                for row in fetch_routes(zone_id, bearer)
                if row.get("pattern") == item["pattern"]
                or str(row.get("id") or "") == route_id
            ]
            rollback.append(
                {
                    **item,
                    "state": "restored-absent" if not remaining else "rollback-failed",
                }
            )
        except EdgeError:
            rollback.append({**item, "state": "rollback-unknown"})
    return rollback


def _normalize_dns_name(value: Any) -> str:
    return str(value or "").strip().rstrip(".").lower()


def _select_active_zone(value: dict[str, Any]) -> tuple[str, str]:
    info = value.get("result_info")
    if not isinstance(info, dict) or "total_pages" not in info:
        raise EdgeError("INVALID_ZONE_PAGINATION", uncertain=True)
    pages = info["total_pages"]
    if isinstance(pages, bool) or not isinstance(pages, int):
        raise EdgeError("INVALID_ZONE_PAGINATION", uncertain=True)
    if pages != 1:
        raise EdgeError("AMBIGUOUS_ZONE_PAGINATION", uncertain=True)
    zones = value.get("result")
    if (
        not isinstance(zones, list)
        or len(zones) != 1
        or not isinstance(zones[0], dict)
    ):
        raise EdgeError("EXPECTED_EXACTLY_ONE_ACTIVE_ZONE", uncertain=True)
    zone = zones[0]
    if zone.get("name") != ZONE_NAME or zone.get("status") != "active":
        raise EdgeError("UNEXPECTED_ACTIVE_ZONE", uncertain=True)
    zone_id = zone.get("id")
    account = zone.get("account")
    account_id = account.get("id") if isinstance(account, dict) else None
    if (
        not isinstance(zone_id, str)
        or not zone_id
        or not isinstance(account_id, str)
        or not account_id
    ):
        raise EdgeError("INVALID_ACTIVE_ZONE", uncertain=True)
    _path_segment(zone_id)
    _path_segment(account_id)
    return zone_id, account_id


def _dns_identity_matches(result: dict[str, Any], item: dict[str, Any]) -> bool:
    expected = (item.get("record_id"), item.get("host"), item.get("type"))
    if not all(isinstance(value, str) and value for value in expected):
        return False
    if _PROVIDER_ID_RE.fullmatch(item["record_id"]) is None:
        return False
    return (
        isinstance(result.get("id"), str)
        and _PROVIDER_ID_RE.fullmatch(result["id"]) is not None
        and result["id"] == item["record_id"]
        and isinstance(result.get("name"), str)
        and _normalize_dns_name(result["name"]) == item["host"]
        and isinstance(result.get("type"), str)
        and result["type"].upper() == item["type"].upper()
    )


def fetch_dns_records(zone_id: str, bearer: str) -> list[dict[str, Any]]:
    """Read exact apex/www records without broad zone mutation authority."""
    records: list[dict[str, Any]] = []
    for host in WEB_HOSTS:
        query = urllib.parse.urlencode(
            {"name": host, "page": 1, "per_page": 100, "match": "all"}
        )
        value = request_json(
            "GET",
            f"/zones/{_path_segment(zone_id)}/dns_records?{query}",
            bearer=bearer,
        )
        info = value.get("result_info")
        if not isinstance(info, dict) or "total_pages" not in info:
            raise EdgeError(f"INVALID_DNS_PAGINATION: {host}", uncertain=True)
        total_pages = info["total_pages"]
        if isinstance(total_pages, bool) or not isinstance(total_pages, int):
            raise EdgeError(f"INVALID_DNS_PAGINATION: {host}", uncertain=True)
        if total_pages != 1:
            raise EdgeError(
                f"AMBIGUOUS_DNS_PAGINATION: {host} spans {total_pages} pages",
                uncertain=True,
            )
        result = value.get("result")
        if not isinstance(result, list) or any(
            not isinstance(row, dict) for row in result
        ):
            raise EdgeError(f"INVALID_DNS_RESULT: {host}", uncertain=True)
        for row in result:
            if any(
                not isinstance(row.get(field), str) or not row[field]
                for field in ("id", "name", "type")
            ):
                raise EdgeError(f"INVALID_DNS_RESULT: {host}", uncertain=True)
            _path_segment(row["id"])
        records.extend(result)
    return records


def dns_proxy_plan(
    current: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Select only exact proxiable web records and require one coherent state."""
    selected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for host in WEB_HOSTS:
        rows = [
            row
            for row in current
            if _normalize_dns_name(row.get("name")) == host
            and str(row.get("type") or "").upper() in WEB_RECORD_TYPES
        ]
        if not rows:
            raise EdgeError(f"MISSING_WEB_DNS_RECORD: {host}")

        record_types = {str(row.get("type") or "").upper() for row in rows}
        if "CNAME" in record_types and len(rows) != 1:
            raise EdgeError(
                f"AMBIGUOUS_WEB_DNS_RECORDS: {host} mixes CNAME with other records"
            )

        for row in rows:
            record_id = str(row.get("id") or "")
            record_type = str(row.get("type") or "").upper()
            proxied = row.get("proxied")
            if not record_id or record_id in seen_ids:
                raise EdgeError(f"INVALID_OR_DUPLICATE_DNS_RECORD_ID: {host}")
            seen_ids.add(record_id)
            if row.get("proxiable") is not True:
                raise EdgeError(
                    f"NON_PROXIABLE_WEB_DNS_RECORD: {host} {record_type}"
                )
            if not isinstance(proxied, bool):
                raise EdgeError(
                    f"UNKNOWN_DNS_PROXY_STATE: {host} {record_type}"
                )
            selected.append(
                {
                    "record_id": record_id,
                    "host": host,
                    "type": record_type,
                    "prior_proxied": proxied,
                    "action": "verify-proxied" if proxied else "enable-proxy",
                }
            )

    states = {bool(item["prior_proxied"]) for item in selected}
    if len(states) != 1:
        raise EdgeError(
            "MIXED_DNS_PROXY_STATE: apex/www web records must be uniformly "
            "proxied or uniformly DNS-only before cutover"
        )
    return selected, states == {True}


def apply_dns_proxy_plan(
    zone_id: str,
    bearer: str,
    plan: list[dict[str, Any]],
    *,
    dry_run: bool,
) -> list[dict[str, Any]]:
    """Enable only the proxy flag; reconcile uncertain writes before rollback."""
    results: list[dict[str, Any]] = []
    attempted: dict[str, Any] | None = None
    try:
        for item in plan:
            attempted = None
            action = item["action"]
            if action == "verify-proxied":
                results.append({**item, "state": "already-proxied"})
                continue
            if action != "enable-proxy":
                raise EdgeError(f"unsupported DNS plan action: {action}")
            if dry_run:
                results.append({**item, "state": "would-enable-proxy"})
                continue

            zone_segment = _path_segment(zone_id)
            record_segment = _path_segment(item["record_id"])
            attempted = item
            value = request_json(
                "PATCH",
                f"/zones/{zone_segment}/dns_records/{record_segment}",
                bearer=bearer,
                payload={"proxied": True},
            )
            result = _object_result(value, "DNS_PROXY_ENABLE")
            if result.get("proxied") is not True:
                raise EdgeError(
                    f"DNS_PROXY_ENABLE_NOT_CONFIRMED: {item['host']} {item['type']}",
                    uncertain=True,
                )
            if not _dns_identity_matches(result, item):
                raise EdgeError(
                    f"DNS_RECORD_IDENTITY_DRIFT: {item['host']} record identity",
                    uncertain=True,
                )
            # Only a fully identified, confirmed mutation is a rollback
            # candidate. An ambiguous attempted write is never rolled back
            # merely because a concurrent writer reads back as proxied.
            results.append({**item, "state": "enabled"})
            attempted = None
    except EdgeError as exc:
        uncertain = bool(getattr(exc, "uncertain", False))
        if attempted is not None and uncertain:
            # A lost acknowledgement may hide an applied PATCH. Read the exact
            # unique record back, but never undo a concurrent writer merely
            # because the current value is true. A true readback remains UNKNOWN;
            # only a confirmed DNS-only value clears uncertainty for this item.
            try:
                current = fetch_dns_records(zone_id, bearer)
                matches = [
                    candidate
                    for candidate in current
                    if str(candidate.get("id") or "")
                    == str(attempted.get("record_id") or "")
                    and _normalize_dns_name(candidate.get("name"))
                    == attempted.get("host")
                    and str(candidate.get("type") or "").upper()
                    == str(attempted.get("type") or "").upper()
                ]
                if len(matches) != 1 or not isinstance(matches[0].get("proxied"), bool):
                    uncertain = True
                elif matches[0]["proxied"] is False:
                    uncertain = False
                else:
                    uncertain = True
            except EdgeError:
                uncertain = True
        rollback = rollback_dns_proxy_plan(zone_id, bearer, results)
        raise DnsMutationError(
            f"DNS_PROXY_ACTIVATION_FAILED: {exc}",
            results=results,
            rollback=rollback,
            attempted=attempted,
            request_sent=attempted is not None,
            uncertain=uncertain,
        ) from exc
    return results


def rollback_dns_proxy_plan(
    zone_id: str,
    bearer: str,
    results: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Restore only records this execution changed from DNS-only to proxied."""
    rollback: list[dict[str, Any]] = []
    for item in reversed(results):
        if item.get("state") != "enabled":
            continue
        try:
            value = request_json(
                "PATCH",
                f"/zones/{_path_segment(zone_id)}/dns_records/{_path_segment(item['record_id'])}",
                bearer=bearer,
                payload={"proxied": False},
            )
            result = _object_result(value, "DNS_PROXY_ROLLBACK")
            if not _dns_identity_matches(result, item):
                raise EdgeError(
                    f"DNS_RECORD_IDENTITY_DRIFT: {item['host']} rollback identity",
                    uncertain=True,
                )
            if result.get("proxied") is not False:
                raise EdgeError(
                    f"DNS_PROXY_ROLLBACK_NOT_CONFIRMED: {item['host']} {item['type']}",
                    uncertain=True,
                )
            rollback.append({**item, "state": "restored-dns-only"})
        except EdgeError as exc:
            state = "rollback-failed"
            if getattr(exc, "uncertain", False):
                try:
                    current = fetch_dns_records(zone_id, bearer)
                    matches = [
                        candidate
                        for candidate in current
                        if str(candidate.get("id") or "")
                        == str(item.get("record_id") or "")
                        and _normalize_dns_name(candidate.get("name"))
                        == item.get("host")
                        and str(candidate.get("type") or "").upper()
                        == str(item.get("type") or "").upper()
                    ]
                    if len(matches) != 1:
                        state = "rollback-unknown"
                    elif matches[0].get("proxied") is False:
                        state = "restored-dns-only"
                    elif matches[0].get("proxied") is True:
                        state = "rollback-failed"
                    else:
                        state = "rollback-unknown"
                except EdgeError:
                    state = "rollback-unknown"
            rollback.append(
                {
                    **item,
                    "state": state,
                    "error": _safe_error(exc, bearer),
                }
            )
    return rollback


def _public_provider_item(item: dict[str, Any]) -> dict[str, Any]:
    public: dict[str, Any] = {}
    for key in (
        "action",
        "pattern",
        "script",
        "from_script",
        "state",
        "host",
        "type",
        "prior_proxied",
        "provider_script",
        "error",
    ):
        if key in item:
            public[key] = item[key]
    provider_id = str(
        item.get("provider_route_id")
        or item.get("route_id")
        or item.get("record_id")
        or ""
    )
    if provider_id:
        public["provider_id_suffix"] = provider_id[-6:]
    return public


def _public_provider_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_public_provider_item(item) for item in items]


def _rollback_succeeded(
    dns_results: list[dict[str, Any]],
    rollback: list[dict[str, Any]],
) -> bool:
    changed = sum(item.get("state") == "enabled" for item in dns_results)
    restored = sum(item.get("state") == "restored-dns-only" for item in rollback)
    failed = any(item.get("state") == "rollback-failed" for item in rollback)
    return changed > 0 and restored == changed and not failed


def _header_values(headers: Any, name: str) -> list[str]:
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        values = get_all(name) or []
    else:
        value = headers.get(name)
        values = [value] if value is not None else []
    cleaned = [
        str(value).strip()[:1024]
        for value in values[:8]
        if str(value).strip()
    ]
    return cleaned


def _header_evidence(headers: Any) -> dict[str, Any]:
    names = {str(name).lower() for name in headers.keys()}
    canonical_links = _header_values(headers, "link")
    cors_names = sorted(
        name for name in names if name.startswith("access-control-")
    )
    if len(cors_names) > 32:
        cors_names = [*cors_names[:32], "..."]
    return {
        "canonical_links": canonical_links,
        "canonical_link_count": len(canonical_links),
        "blocked_response_headers": sorted(
            name
            for name in BLOCKED_PUBLIC_RESPONSE_HEADERS
            if headers.get(name) is not None
        ),
        "cors_response_headers": cors_names,
    }


def _observation(
    url: str,
    *,
    follow_redirects: bool = True,
    method: str = "GET",
    request_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    headers = {
        "User-Agent": "SZL-product-edge-proof/4.0",
        "Cache-Control": "no-cache, no-store",
        "Pragma": "no-cache",
    }
    headers.update(request_headers or {})
    request = urllib.request.Request(url, method=method, headers=headers)
    opener = (
        urllib.request.build_opener()
        if follow_redirects
        else urllib.request.build_opener(NoRedirect())
    )
    try:
        with opener.open(request, timeout=30) as response:
            body = response.read(131072)
            return {
                "status": response.status,
                "location": response.headers.get("location"),
                "edge": response.headers.get("x-szl-edge"),
                "alias": response.headers.get("x-szl-edge-alias"),
                "content_type": response.headers.get("content-type"),
                "final_url": response.geturl(),
                "body": body.decode("utf-8", "replace"),
                **_header_evidence(response.headers),
            }
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(32768)
            read_error = None
        except (http.client.HTTPException, TimeoutError, OSError) as read_exc:
            body = b""
            read_error = type(read_exc).__name__
        observation = {
            "status": exc.code,
            "location": exc.headers.get("location"),
            "edge": exc.headers.get("x-szl-edge"),
            "alias": exc.headers.get("x-szl-edge-alias"),
            "content_type": exc.headers.get("content-type"),
            "final_url": exc.geturl(),
            "body": body.decode("utf-8", "replace"),
            **_header_evidence(exc.headers),
        }
        if read_error is not None:
            observation["error"] = read_error
        return observation
    except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
        return {
            "status": None,
            "location": None,
            "edge": None,
            "alias": None,
            "content_type": None,
            "final_url": None,
            "body": "",
            "canonical_links": [],
            "canonical_link_count": 0,
            "blocked_response_headers": [],
            "cors_response_headers": [],
            "error": type(exc).__name__,
        }


def _public_summary(observation: dict[str, Any]) -> dict[str, Any]:
    """Return only bounded, non-content public evidence for the receipt."""
    return {
        key: observation.get(key)
        for key in (
            "status",
            "location",
            "edge",
            "alias",
            "content_type",
            "final_url",
            "canonical_link_count",
            "blocked_response_headers",
            "cors_response_headers",
            "error",
        )
        if observation.get(key) is not None
    }


def _response_policy_verified(
    observation: dict[str, Any], canonical_link: str
) -> bool:
    return (
        observation.get("canonical_links") == [canonical_link]
        and observation.get("blocked_response_headers") == []
        and observation.get("cors_response_headers") == []
    )


def _observation_origin_path_verified(
    observation: dict[str, Any], expected_url: str
) -> bool:
    try:
        actual = urllib.parse.urlsplit(str(observation.get("final_url") or ""))
        expected = urllib.parse.urlsplit(expected_url)
    except ValueError:
        return False
    return (
        expected.scheme == "https"
        and actual.scheme == expected.scheme
        and actual.netloc == expected.netloc
        and actual.path == expected.path
    )


def public_probe(attempts: int = 24) -> dict[str, Any]:
    www_source = f"https://www.{ZONE_NAME}{WWW_PROBE_PATH}?{WWW_PROBE_QUERY}"
    www_expected = f"https://{ZONE_NAME}{WWW_PROBE_PATH}?{WWW_PROBE_QUERY}"
    root_url = f"https://{ZONE_NAME}/?__szl_edge_probe__=v3"
    honest_url = f"https://{ZONE_NAME}/api/a11oy/v1/honest?__szl_edge_probe__=v3"
    health_url = (
        f"https://{ZONE_NAME}{HEALTH_PROBE_PATH}?__szl_edge_probe__=v3"
    )
    spectral_url = f"https://{ZONE_NAME}/spectral?__szl_edge_probe__=v3"
    controller_url = f"https://{ZONE_NAME}/controller?__szl_edge_probe__=v3"
    last: dict[str, Any] = {}

    for attempt in range(1, attempts + 1):
        www = _observation(www_source, follow_redirects=False)
        root = _observation(root_url, follow_redirects=False)
        honest = _observation(honest_url, follow_redirects=False)
        spectral = _observation(spectral_url, follow_redirects=False)
        controller = _observation(controller_url, follow_redirects=False)
        health = _observation(
            health_url,
            follow_redirects=False,
            method="OPTIONS",
            request_headers={
                "Origin": CORS_PROBE_ORIGIN,
                "Access-Control-Request-Method": "GET",
            },
        )

        root_body = str(root.get("body") or "").lower()
        root_headers_ok = _response_policy_verified(root, ROOT_CANONICAL_LINK)
        root_ok = (
            root.get("status") == 200
            and root.get("edge") == EDGE_MARKER
            and ("a11oy" in root_body or "szl" in root_body)
            and root_headers_ok
            and _observation_origin_path_verified(root, root_url)
        )

        honest_json: dict[str, Any] = {}
        try:
            parsed = json.loads(str(honest.get("body") or ""))
            if isinstance(parsed, dict):
                honest_json = parsed
        except json.JSONDecodeError:
            honest_json = {}
        # /api/a11oy/v1/* is enumerated expected foreign territory (the x402
        # revenue-tracker route keeps precedence over the apex catch-all), so
        # the direct honest probe proves only the served contract; a foreign
        # owner does not emit the product-edge marker. The edge-mediated
        # honest contract stays verified through /controller below, which
        # still requires the marker and the alias.
        honest_ok = (
            honest.get("status") == 200
            and honest_json.get("organ") == "a11oy"
            and honest_json.get("locked_formula_count") == 8
            and _observation_origin_path_verified(honest, honest_url)
        )

        spectral_ok = (
            spectral.get("status") == 200
            and spectral.get("edge") == EDGE_MARKER
            and spectral.get("alias")
            == "/spectral->/static/3d/holographic.html"
            and "text/html" in str(spectral.get("content_type") or "")
            and _observation_origin_path_verified(spectral, spectral_url)
        )
        controller_json: dict[str, Any] = {}
        try:
            parsed = json.loads(str(controller.get("body") or ""))
            if isinstance(parsed, dict):
                controller_json = parsed
        except json.JSONDecodeError:
            controller_json = {}
        controller_ok = (
            controller.get("status") == 200
            and controller.get("edge") == EDGE_MARKER
            and controller.get("alias") == "/controller->/api/a11oy/v1/honest"
            and controller_json.get("organ") == "a11oy"
            and controller_json.get("locked_formula_count") == 8
            and _observation_origin_path_verified(controller, controller_url)
        )

        health_headers_ok = _response_policy_verified(health, HEALTH_CANONICAL_LINK)
        health_ok = (
            health.get("status") in {200, 204, 400, 405}
            and health.get("edge") == EDGE_MARKER
            and health_headers_ok
            and _observation_origin_path_verified(health, health_url)
        )
        # A zone-level Bulk Redirect serves www -> apex before Worker routes
        # (outside this controller's bounded authority); verified live on
        # 2026-11-14 in repair run 43626864871, where the 301 carried the
        # exact path-and-query-preserving location without the worker marker
        # (the worker's own 301 would set it, but never runs). The observable
        # contract is therefore the exact redirect target, not the marker.
        www_ok = (
            www.get("status") == 301
            and www.get("location") == www_expected
            and _observation_origin_path_verified(www, www_source)
        )

        last = {
            "attempt": attempt,
            "root": _public_summary(root),
            "root_header_policy_verified": root_headers_ok,
            "root_verified": root_ok,
            "honest": _public_summary(honest),
            "honest_contract": {
                "organ": honest_json.get("organ"),
                "locked_formula_count": honest_json.get("locked_formula_count"),
            },
            "honest_verified": honest_ok,
            "health": _public_summary(health),
            "health_cors_verified": health_ok,
            "spectral": _public_summary(spectral),
            "spectral_verified": spectral_ok,
            "controller": _public_summary(controller),
            "controller_verified": controller_ok,
            "www": _public_summary(www),
            "www_expected_location": www_expected,
            "www_verified": www_ok,
        }
        if (
            root_ok
            and honest_ok
            and health_ok
            and www_ok
            and spectral_ok
            and controller_ok
        ):
            return last
        time.sleep(min(5, attempt))

    raise EdgeError("PUBLIC_PROBE_FAILED: " + json.dumps(last, sort_keys=True))


def write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, default=DEFAULT_WORKER)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    report: dict[str, Any] = {
        "schema": "szl.cloudflare-product-edge/v4",
        "zone": ZONE_NAME,
        "origin": "SZLHOLDINGS/a11oy",
        "script": SCRIPT_NAME,
        "desired_routes": list(DESIRED_ROUTES),
        "web_hosts": list(WEB_HOSTS),
        "dry_run": args.dry_run,
        "status": "BLOCKED",
        "token_recorded": False,
        "apex_proxy_authorized": True,
        "dns_proxy_cutover_authorized": True,
        "dns_mutated": False,
        "dns_rollback_succeeded": None,
    }
    bearer = token()
    if not bearer:
        report["status"] = "UNAVAILABLE"
        report["error"] = "No supported Cloudflare API token secret is configured."
        write_report(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 2

    zone_id = ""
    dns_results: list[dict[str, Any]] = []
    try:
        verify = _object_result(
            request_json(
                "GET",
                "/user/tokens/verify",
                bearer=bearer,
            ),
            "TOKEN_VERIFY",
        )
        report["token_status"] = verify.get("status")
        if verify.get("status") != "active":
            raise EdgeError("Cloudflare API token is not active")

        zone_value = request_json(
            "GET",
            "/zones?"
            + urllib.parse.urlencode(
                {"name": ZONE_NAME, "status": "active", "per_page": 50}
            ),
            bearer=bearer,
        )
        zone_id, account_id = _select_active_zone(zone_value)
        report["zone_id_suffix"] = zone_id[-6:]
        report["account_id_suffix"] = account_id[-6:]

        dns_current = fetch_dns_records(zone_id, bearer)
        dns_plan, dns_is_proxied = dns_proxy_plan(dns_current)
        report["dns_initially_proxied"] = dns_is_proxied
        report["dns_plan"] = _public_provider_items(dns_plan)

        routes_current = fetch_routes(zone_id, bearer)
        proxied_script = immutable_script_name(args.worker)
        target_script = proxied_script if dns_is_proxied else SCRIPT_NAME
        route_actions = route_plan(
            routes_current,
            dns_is_proxied=dns_is_proxied,
            script_name=target_script,
            allow_proxied_create=True,
        )
        report["route_plan"] = _public_provider_items(route_actions)
        expected_routes = (
            [dict(row) for row in routes_current] if dns_is_proxied else None
        )
        live_creates = dns_is_proxied and any(
            item["action"].startswith("create-") for item in route_actions
        )
        live_route_writes = dns_is_proxied and any(
            not item["action"].startswith("verify-") for item in route_actions
        )
        if dns_is_proxied and any(
            item["script"] == proxied_script for item in route_actions
        ):
            report["script"] = proxied_script
        upload_needed = live_creates or not dns_is_proxied
        upload_script = proxied_script if live_creates else SCRIPT_NAME
        script_state = None
        if upload_needed:
            script_state = inspect_worker_script(
                account_id, bearer, upload_script, args.worker.read_bytes()
            )
            report["worker_script_preflight"] = script_state

        if not args.dry_run:
            if live_route_writes:
                # Re-read both provider surfaces before the first live write.
                current_dns_plan, still_proxied = dns_proxy_plan(
                    fetch_dns_records(zone_id, bearer)
                )
                if (
                    not still_proxied
                    or current_dns_plan != dns_plan
                    or route_snapshot(fetch_routes(zone_id, bearer))
                    != route_snapshot(routes_current)
                ):
                    raise EdgeError("PROVIDER_STATE_DRIFT_BEFORE_CUTOVER")
            if upload_needed:
                if script_state == "absent":
                    try:
                        upload_worker(
                            account_id, bearer, args.worker,
                            script_name=upload_script, create_only=True,
                        )
                    except EdgeError:
                        report["status"] = "UNKNOWN"
                        report["worker_upload_outcome"] = "UNKNOWN"
                        raise
                    report["worker_upload_outcome"] = "uploaded"
                else:
                    report["worker_upload_outcome"] = "skipped-identical"
                try:
                    verified_script = inspect_worker_script(
                        account_id, bearer, upload_script, args.worker.read_bytes()
                    )
                except EdgeError:
                    report["status"] = "UNKNOWN"
                    raise
                if verified_script != "identical":
                    report["status"] = "UNKNOWN"
                    raise EdgeError("WORKER_SCRIPT_READBACK_NOT_IDENTICAL")
            if live_route_writes:
                if route_snapshot(fetch_routes(zone_id, bearer)) != route_snapshot(
                    routes_current
                ):
                    raise EdgeError("ROUTE_STATE_DRIFT_AFTER_WORKER_UPLOAD")
        try:
            route_results = apply_route_plan(
                zone_id,
                bearer,
                route_actions,
                dry_run=args.dry_run,
                expected_routes=expected_routes,
                guard_live_create=live_creates and not args.dry_run,
            )
        except RouteMutationError as exc:
            # A matching post-error route could belong to a concurrent writer.
            # Never infer authorship from pattern/script or delete it on rollback.
            # DNS-only writes are included too: an uncertain acknowledgement is
            # UNKNOWN, never a misleading BLOCKED/no-op receipt.
            route_results = list(exc.results)
            rollback = rollback_created_routes(zone_id, bearer, route_results)
            report["route_results"] = _public_provider_items(route_results)
            report["route_attempted"] = _public_provider_item(exc.attempted)
            report["route_write_request_sent"] = exc.request_sent
            report["route_rollback"] = _public_provider_items(rollback)
            report["route_rollback_limitation"] = ROUTE_ROLLBACK_LIMITATION
            report["status"] = "UNKNOWN"
            raise EdgeError("ROUTE_WRITE_FAILED: " + str(exc)) from exc
        report["route_results"] = _public_provider_items(route_results)

        dns_results = apply_dns_proxy_plan(
            zone_id,
            bearer,
            dns_plan,
            dry_run=args.dry_run,
        )
        report["dns_results"] = _public_provider_items(dns_results)
        report["dns_mutated"] = any(
            item.get("state") == "enabled" for item in dns_results
        )

        if args.dry_run:
            report["probe"] = {"status": "SKIPPED_DRY_RUN"}
            report["status"] = "VALIDATED"
        else:
            try:
                report["probe"] = public_probe()
                verify_desired_routes(
                    zone_id,
                    bearer,
                    route_actions,
                    expected_routes=expected_routes,
                )
            except EdgeError as exc:
                rollback = rollback_dns_proxy_plan(zone_id, bearer, dns_results)
                dns_rollback_uncertain = any(
                    row.get("state") == "rollback-unknown" for row in rollback
                )
                report["dns_uncertain"] = dns_rollback_uncertain
                report["dns_rollback"] = _public_provider_items(rollback)
                route_rollback: list[dict[str, Any]] = []
                own_rollback_ok = True
                route_rollback_complete = None
                if dns_is_proxied:
                    route_rollback = rollback_created_routes(
                        zone_id, bearer, route_results
                    )
                    report["route_rollback"] = _public_provider_items(route_rollback)
                    report["route_rollback_limitation"] = ROUTE_ROLLBACK_LIMITATION
                    own_rollback_ok = all(
                        row["state"] in {"restored-absent", "already-absent"}
                        for row in route_rollback
                    )
                    try:
                        route_rollback_complete = route_snapshot(
                            fetch_routes(zone_id, bearer)
                        ) == route_snapshot(routes_current)
                    except EdgeError:
                        route_rollback_complete = False
                    report["route_rollback_complete"] = route_rollback_complete
                    if not route_rollback_complete or not own_rollback_ok:
                        report["status"] = "ROLLBACK_FAILED"
                    elif route_rollback:
                        report["status"] = "ROLLED_BACK"
                if report["dns_mutated"]:
                    report["dns_rollback_succeeded"] = _rollback_succeeded(
                        dns_results,
                        rollback,
                    )
                    if route_rollback_complete is False or not own_rollback_ok:
                        report["status"] = "ROLLBACK_FAILED"
                    else:
                        report["status"] = (
                            "ROLLED_BACK"
                            if report["dns_rollback_succeeded"]
                            else "ROLLBACK_FAILED"
                        )
                if dns_rollback_uncertain:
                    report["status"] = "UNKNOWN"
                report["error"] = _safe_error(exc, bearer)
                write_report(args.report, report)
                print(json.dumps(report, indent=2, sort_keys=True))
                return 1
            report["status"] = "LIVE"
    except DnsMutationError as exc:
        report["dns_results"] = _public_provider_items(exc.results)
        report["dns_mutated"] = any(
            item.get("state") == "enabled" for item in exc.results
        )
        if exc.attempted is not None:
            report["dns_attempted"] = _public_provider_item(exc.attempted)
        report["dns_write_request_sent"] = exc.request_sent
        report["dns_uncertain"] = exc.uncertain or any(
            row.get("state") == "rollback-unknown" for row in exc.rollback
        )
        report["dns_rollback"] = _public_provider_items(exc.rollback)
        if report["dns_mutated"]:
            report["dns_rollback_succeeded"] = _rollback_succeeded(
                exc.results,
                exc.rollback,
            )
        else:
            report["dns_rollback_succeeded"] = None
        if report["dns_uncertain"]:
            report["status"] = "UNKNOWN"
        elif report["dns_mutated"]:
            report["status"] = (
                "ROLLED_BACK"
                if report["dns_rollback_succeeded"]
                else "ROLLBACK_FAILED"
            )
        else:
            report["status"] = "BLOCKED"
        report["error"] = _safe_error(exc, bearer)
        write_report(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 1
    except EdgeError as exc:
        report["error"] = _safe_error(exc, bearer)
        write_report(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 1

    write_report(args.report, report)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
