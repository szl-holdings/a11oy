#!/usr/bin/env python3
"""Fail-closed validator for the consolidated edge route-policy table.

EVOLVE US adoption #5 - edge route-policy consolidation (workorder
evolve-us-master-plan-20261226.md, Section 2 item 5, deduped domain-map
row 2; plan sha256 26e6de8af10cfa5536f2948b0c0f7de18dfd9bd140833431593e8782cbf12196).

The table (cloudflare/edge_route_policy.json) is the single reviewable
surface for the estate's Cloudflare edge: the three discovered zones,
every route pattern recorded by the 2026-12-25 wave-1 discovery, the owning
Worker or tunnel, and the target policy (HSTS, restricted CORS, inference
cache off by default with an idempotent tenant-scoped key contract).

This check is declarative-only: it never contacts Cloudflare, deploys
nothing and reads no credentials. It fails closed when the table is not
internally coherent or not honest:

* schema drift (unknown keys, wrong types, missing required fields)
* a route whose host is outside every declared zone (edge bypass risk)
* duplicate patterns (one owner per route) or unregistered overlaps
* a known conflict without acknowledged status and settling evidence
* cache enabled without the full idempotency key components
  (tenant, route, model, input digest), or a default other than off
* wildcard CORS origins, or an Authorization allow-header on a payment
  route (the measured guard policy forbids it)
* missing or weak HSTS on a Worker-served route
* credential-shaped fields inside route entries
* dishonest evidence labels (UNKNOWN without settling evidence)

Exit codes follow the house convention:
  0 - the table PASSes every rule
  1 - one or more violations (fail closed)
  2 - usage or load error (missing file, unreadable, invalid JSON)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "szl.edge.route-policy/v1"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_PATH = REPO_ROOT / "cloudflare" / "edge_route_policy.json"

CACHE_KEY_COMPONENTS = ("tenant", "route", "model", "input_digest")
MIN_HSTS_MAX_AGE = 15552000  # 180 days; the estate target is 31536000 (one year)
DEFAULT_HSTS_MAX_AGE = 31536000

ENTRYPOINTS = ("worker_route", "worker_custom_domain", "tunnel")
OWNER_KINDS = (
    "canonical",
    "adopted",
    "foreign_expected",
    "not_canonical_duplicate",
    "runbook_documented",
)
AUTH_CLASSES = (
    "public",
    "passthrough",
    "governed_admission",
    "payment_guard",
    "read_only_public",
    "tunnel_guard",
    "unknown",
)
EVIDENCE_LABELS = ("MEASURED", "REPORTED", "MODELED", "UNKNOWN")

TOP_REQUIRED = ("schema", "zones", "defaults", "routes")
TOP_ALLOWED = frozenset(TOP_REQUIRED + ("title", "provenance"))
ZONE_REQUIRED = ("name", "id", "status", "evidence")
ZONE_ALLOWED = frozenset(ZONE_REQUIRED + ("routes_none_reason",))
DEFAULTS_ALLOWED = frozenset(
    (
        "policy_mode",
        "cache",
        "cors",
        "security_headers",
        "rate_limit",
        "response_marker",
        "no_provider_credential_at_edge",
    )
)
ROUTE_REQUIRED = ("id", "zone", "pattern", "entrypoint", "owner", "policy", "evidence")
ROUTE_ALLOWED = frozenset(
    ROUTE_REQUIRED
    + (
        "discovery_family",
        "worker",
        "worker_script_prefix",
        "tunnel",
        "upstream",
        "auth",
        "known_conflicts",
        "overlaps_with",
        "legacy_exact_note",
        "note",
    )
)
OWNER_REQUIRED = ("repo", "path", "kind")
OWNER_ALLOWED = frozenset(OWNER_REQUIRED + ("controller", "duplicate_of", "note"))
POLICY_ALLOWED = frozenset(
    ("mode", "cache", "cors", "hsts", "fail_closed", "response_cache_control")
)
CORS_ALLOWED = frozenset(("mode", "origins", "mirror_rules", "allow_headers"))
MIRROR_RULE_ALLOWED = frozenset(
    ("scheme", "host", "host_suffix", "host_prefix", "port_forbidden")
)
CONFLICT_ALLOWED = frozenset(("claimant", "status", "settling_evidence"))
EVIDENCE_ALLOWED = frozenset(("label", "source", "unresolved"))

CREDENTIAL_KEY_RE = re.compile(
    r"(secret|token|password|passwd|credential|api[_-]?key|private[_-]?key)",
    re.IGNORECASE,
)
DNS_NAME_RE = re.compile(
    r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+"
)
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
ROUTE_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
EXACT_ORIGIN_RE = re.compile(r"https://[a-z0-9.-]+")


class PolicyLoadError(Exception):
    """The policy table could not be read or parsed; the gate fails closed."""


def load_policy(path: Path) -> dict[str, Any]:
    """Read and parse the policy table; raise PolicyLoadError on any failure."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise PolicyLoadError(f"unreadable policy table {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PolicyLoadError(f"invalid JSON in policy table {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise PolicyLoadError(f"policy table {path} must be a JSON object")
    return data


def _is_dns_name(value: Any) -> bool:
    return isinstance(value, str) and bool(DNS_NAME_RE.fullmatch(value))


def _parse_pattern(pattern: Any) -> tuple[str | None, str | None, str | None]:
    """Validate the Cloudflare route-pattern subset used by this estate.

    Allowed shapes: host (custom domain or tunnel hostname), host/*,
    host/<literal>/* and host/<literal>. Anything else - a scheme,
    uppercase letters, a wildcard host, or a wildcard anywhere except
    the final path segment - is a violation. Returns (host, path, error)
    where path is either "" (host-only) or starts with "/".
    """
    if not isinstance(pattern, str) or not pattern:
        return None, None, "pattern must be a non-empty string"
    if "://" in pattern:
        return None, None, "pattern must not contain a scheme"
    if pattern != pattern.lower():
        return None, None, "pattern must be lowercase"
    host, sep, rest = pattern.partition("/")
    path = sep + rest if sep else ""
    if not _is_dns_name(host):
        return None, None, (
            f"pattern host {host!r} is not a lowercase DNS name "
            "(host wildcards are forbidden)"
        )
    if path == "":
        return host, "", None
    segments = path.split("/")
    if any(segment == "*" for segment in segments[:-1]):
        return None, None, "a wildcard is only allowed as the final path segment"
    if any("*" in segment and segment != "*" for segment in segments):
        return None, None, "partial wildcards inside a path segment are forbidden"
    return host, path, None


def _covers(host_a: str, path_a: str, host_b: str, path_b: str) -> bool:
    """True when pattern A would serve every request that matches pattern B."""
    if host_a != host_b:
        return False
    base_a = path_a or "/*"
    base_b = path_b or "/*"
    if base_a == base_b:
        return True
    if base_a == "/*":
        return True
    if base_a.endswith("/*"):
        prefix = base_a[:-2]
        return base_b == prefix or base_b.startswith(prefix + "/")
    return False


def inference_cache_key(
    *, tenant: str, route: str, model: str, input_digest: str
) -> str:
    """Idempotent, tenant-scoped inference cache key (MODELED target contract).

    The key is a SHA-256 over the four declared idempotency components, so
    the same inputs always derive the same key (idempotent) and any
    different tenant derives a different key (tenant isolation). The
    contract mirrors CACHE_KEY_COMPONENTS; the validator rejects any table
    entry that enables caching without exactly these components.
    """
    if not tenant or not route or not model or not input_digest:
        raise ValueError("cache key requires tenant, route, model and input_digest")
    payload = "\n".join((tenant, route, model, input_digest))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def base_security_headers(
    hsts_max_age: int = DEFAULT_HSTS_MAX_AGE,
    include_subdomains: bool = True,
    preload: bool = False,
) -> dict[str, str]:
    """Baseline security headers for Worker-served routes (MODELED target).

    Mirrors defaults.security_headers in the table; the unit test asserts
    the two stay in agreement.
    """
    max_age = int(hsts_max_age)
    if max_age < MIN_HSTS_MAX_AGE:
        raise ValueError(f"hsts max_age must be at least {MIN_HSTS_MAX_AGE} seconds")
    value = f"max-age={max_age}"
    if include_subdomains:
        value += "; includeSubDomains"
    if preload:
        value += "; preload"
    return {
        "strict-transport-security": value,
        "x-content-type-options": "nosniff",
        "referrer-policy": "strict-origin-when-cross-origin",
    }


def _check_evidence(evidence: Any, where: str) -> list[str]:
    if not isinstance(evidence, dict):
        return [f"{where}: evidence object is required"]
    out: list[str] = []
    for key in evidence:
        if key not in EVIDENCE_ALLOWED:
            out.append(f"{where}: unknown key {key!r}")
    label = evidence.get("label")
    if label not in EVIDENCE_LABELS:
        out.append(f"{where}: label must be one of {list(EVIDENCE_LABELS)}")
    if not isinstance(evidence.get("source"), str) or not evidence.get("source"):
        out.append(f"{where}: source must be a non-empty string")
    unresolved = evidence.get("unresolved")
    if unresolved is not None and (not isinstance(unresolved, str) or not unresolved):
        out.append(f"{where}: unresolved must be a non-empty string when present")
    if label == "UNKNOWN" and (not isinstance(unresolved, str) or not unresolved):
        out.append(f"{where}: label UNKNOWN requires unresolved settling evidence")
    return out


def _check_hsts(hsts: Any, where: str) -> list[str]:
    if not isinstance(hsts, dict):
        return [f"{where}: hsts is required (target policy for Worker-served routes)"]
    out: list[str] = []
    for key in hsts:
        if key not in ("max_age", "include_subdomains", "preload"):
            out.append(f"{where}: unknown key {key!r}")
    max_age = hsts.get("max_age")
    if (
        not isinstance(max_age, int)
        or isinstance(max_age, bool)
        or max_age < MIN_HSTS_MAX_AGE
    ):
        out.append(
            f"{where}: max_age must be an integer of at least {MIN_HSTS_MAX_AGE} seconds"
        )
    if not isinstance(hsts.get("include_subdomains"), bool):
        out.append(f"{where}: include_subdomains must be a boolean")
    if not isinstance(hsts.get("preload"), bool):
        out.append(f"{where}: preload must be a boolean")
    return out


def _check_cache(cache: Any, where: str) -> list[str]:
    if not isinstance(cache, dict):
        return [f"{where}: cache must be an object declaring enabled (off by default)"]
    out: list[str] = []
    for key in cache:
        if key not in ("enabled", "key_components"):
            out.append(f"{where}: unknown key {key!r}")
    enabled = cache.get("enabled")
    if not isinstance(enabled, bool):
        out.append(f"{where}: enabled must be a boolean")
    components = cache.get("key_components")
    if components is not None:
        if (
            not isinstance(components, list)
            or sorted(str(item) for item in components) != sorted(CACHE_KEY_COMPONENTS)
        ):
            out.append(
                f"{where}: key_components must be exactly "
                f"{list(CACHE_KEY_COMPONENTS)} (idempotent tenant-scoped key)"
            )
    elif enabled is True:
        out.append(
            f"{where}: cache enabled requires key_components "
            f"{list(CACHE_KEY_COMPONENTS)}"
        )
    return out


def _check_cors(cors: Any, where: str, auth: Any) -> list[str]:
    if not isinstance(cors, dict):
        return [f"{where}: cors must be an object"]
    out: list[str] = []
    for key in cors:
        if key not in CORS_ALLOWED:
            out.append(f"{where}: unknown key {key!r}")
    mode = cors.get("mode")
    if mode not in ("mirror", "exact"):
        out.append(f"{where}: mode must be 'mirror' or 'exact'")
    if mode == "mirror":
        rules = cors.get("mirror_rules")
        if not isinstance(rules, list) or not rules:
            out.append(f"{where}: mirror mode requires a non-empty mirror_rules list")
        else:
            for index, rule in enumerate(rules):
                rule_where = f"{where}.mirror_rules[{index}]"
                if not isinstance(rule, dict):
                    out.append(f"{rule_where}: must be an object")
                    continue
                for key in rule:
                    if key not in MIRROR_RULE_ALLOWED:
                        out.append(f"{rule_where}: unknown key {key!r}")
                if rule.get("scheme") != "https":
                    out.append(f"{rule_where}: scheme must be 'https'")
                if rule.get("port_forbidden") is not True:
                    out.append(f"{rule_where}: port_forbidden must be true")
                if not any(
                    shape in rule for shape in ("host", "host_suffix", "host_prefix")
                ):
                    out.append(
                        f"{rule_where}: requires host, host_suffix or host_prefix"
                    )
    elif mode == "exact":
        origins = cors.get("origins")
        if not isinstance(origins, list) or not origins:
            out.append(f"{where}: exact mode requires a non-empty origins list")
        else:
            for index, origin in enumerate(origins):
                origin_where = f"{where}.origins[{index}]"
                if "*" in str(origin):
                    out.append(f"{origin_where}: wildcard origins are forbidden")
                elif not isinstance(origin, str) or not EXACT_ORIGIN_RE.fullmatch(origin):
                    out.append(
                        f"{origin_where}: {origin!r} must be an exact https origin "
                        "without port or wildcard"
                    )
    allow = cors.get("allow_headers")
    if allow is not None:
        if not isinstance(allow, list) or not all(
            isinstance(name, str) and name == name.lower() and name for name in allow
        ):
            out.append(
                f"{where}: allow_headers must be a list of lowercase header names"
            )
        elif auth == "payment_guard" and "authorization" in allow:
            out.append(
                f"{where}: payment_guard routes must not allow the Authorization "
                "header (measured guard policy)"
            )
    return out


def _credential_scan(node: Any, where: str, out: list[str]) -> list[str]:
    """Forbid credential-shaped field names anywhere inside route entries."""
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{where}.{key}" if isinstance(key, str) else where
            if isinstance(key, str) and CREDENTIAL_KEY_RE.search(key):
                out.append(
                    f"{child}: credential-shaped field {key!r} is forbidden in the "
                    "route-policy surface"
                )
            _credential_scan(value, child, out)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _credential_scan(value, f"{where}[{index}]", out)
    return out


def _check_defaults(defaults: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for key in defaults:
        if key not in DEFAULTS_ALLOWED:
            out.append(f"defaults: unknown key {key!r}")
    if defaults.get("policy_mode") != "modeled":
        out.append("defaults: policy_mode must be 'modeled'")
    cache = defaults.get("cache")
    if not isinstance(cache, dict):
        out.append("defaults.cache: must be an object")
    else:
        if cache.get("default") != "off":
            out.append(
                "defaults.cache: default must be 'off' (inference cache off by default)"
            )
        declared = cache.get("idempotent_key_components")
        if not isinstance(declared, list) or tuple(declared) != CACHE_KEY_COMPONENTS:
            out.append(
                "defaults.cache: idempotent_key_components must be exactly "
                f"{list(CACHE_KEY_COMPONENTS)}"
            )
    cors = defaults.get("cors")
    if not isinstance(cors, dict):
        out.append("defaults.cors: must be an object")
    else:
        if cors.get("mode") != "allowlist":
            out.append("defaults.cors: mode must be 'allowlist'")
        if cors.get("https_only") is not True:
            out.append("defaults.cors: https_only must be true")
        if cors.get("wildcard_origin_forbidden") is not True:
            out.append("defaults.cors: wildcard_origin_forbidden must be true")
    sec = defaults.get("security_headers")
    if not isinstance(sec, dict):
        out.append("defaults.security_headers: must be an object")
    else:
        out.extend(_check_hsts(sec.get("hsts"), "defaults.security_headers.hsts"))
        if sec.get("x_content_type_options") != "nosniff":
            out.append(
                "defaults.security_headers: x_content_type_options must be 'nosniff'"
            )
        if sec.get("referrer_policy") != "strict-origin-when-cross-origin":
            out.append(
                "defaults.security_headers: referrer_policy must be "
                "'strict-origin-when-cross-origin'"
            )
    rate = defaults.get("rate_limit")
    if not isinstance(rate, dict):
        out.append("defaults.rate_limit: must be an object")
    else:
        if rate.get("limited_status") != 429:
            out.append("defaults.rate_limit: limited_status must be 429")
        if not isinstance(rate.get("evidence_on"), str) or not rate.get("evidence_on"):
            out.append("defaults.rate_limit: evidence_on must be a non-empty string")
    if defaults.get("response_marker") != "x-szl-edge":
        out.append("defaults: response_marker must be 'x-szl-edge'")
    if defaults.get("no_provider_credential_at_edge") is not True:
        out.append("defaults: no_provider_credential_at_edge must be true")
    return out


def _check_route(
    route: Any,
    index: int,
    zone_names: dict[str, dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
) -> tuple[list[str], tuple[dict[str, Any], str, str] | None]:
    where = f"routes[{index}]"
    if not isinstance(route, dict):
        return [f"{where}: route must be an object"], None
    route_id = route.get("id")
    label = where
    out: list[str] = []
    if not isinstance(route_id, str) or not ROUTE_ID_RE.fullmatch(route_id):
        out.append(f"{where}: id must be a lowercase slug")
        route_id = None
    elif route_id in by_id:
        out.append(f"{where}: duplicate route id {route_id!r}")
    else:
        by_id[route_id] = route
        label = f"{where}({route_id!r})"
    for key in route:
        if key not in ROUTE_ALLOWED:
            out.append(f"{label}: unknown key {key!r}")
    for key in ROUTE_REQUIRED:
        if key not in route:
            out.append(f"{label}: missing required key {key!r}")
    zone = route.get("zone")
    if zone not in zone_names:
        out.append(f"{label}: zone {zone!r} is not a declared zone")
    entrypoint = route.get("entrypoint")
    if entrypoint not in ENTRYPOINTS:
        out.append(f"{label}: entrypoint must be one of {list(ENTRYPOINTS)}")
    host, path, pattern_error = _parse_pattern(route.get("pattern"))
    if pattern_error:
        out.append(f"{label}: {pattern_error}")
    elif zone in zone_names and host is not None:
        if host != zone and not host.endswith("." + zone):
            out.append(
                f"{label}: pattern host {host!r} is outside declared zone {zone!r} "
                "(edge bypass risk)"
            )
    owner = route.get("owner")
    if not isinstance(owner, dict):
        out.append(f"{label}: owner must be an object")
    else:
        for key in owner:
            if key not in OWNER_ALLOWED:
                out.append(f"{label}.owner: unknown key {key!r}")
        for key in OWNER_REQUIRED:
            if key not in owner:
                out.append(f"{label}.owner: missing required key {key!r}")
        repo = owner.get("repo")
        if not (isinstance(repo, str) and REPO_RE.fullmatch(repo)):
            out.append(f"{label}.owner: repo must look like org/name")
        if owner.get("kind") not in OWNER_KINDS:
            out.append(f"{label}.owner: kind must be one of {list(OWNER_KINDS)}")
        elif owner.get("kind") == "not_canonical_duplicate":
            if not owner.get("duplicate_of") or not owner.get("note"):
                out.append(
                    f"{label}.owner: not_canonical_duplicate requires duplicate_of "
                    "and note"
                )
    auth = route.get("auth")
    if auth is not None and auth not in AUTH_CLASSES:
        out.append(f"{label}: auth must be one of {list(AUTH_CLASSES)}")
    if entrypoint == "tunnel":
        if not isinstance(route.get("tunnel"), str) or not route.get("tunnel"):
            out.append(f"{label}: tunnel entrypoint requires a tunnel name")
        if "worker" in route:
            out.append(f"{label}: tunnel entrypoint must not declare a worker")
        if not isinstance(route.get("upstream"), str) or not route.get("upstream"):
            out.append(f"{label}: tunnel entrypoint requires an upstream description")
    else:
        if not isinstance(route.get("worker"), str) or not route.get("worker"):
            out.append(f"{label}: worker entrypoint requires a worker name")
        if "tunnel" in route:
            out.append(f"{label}: worker entrypoint must not declare a tunnel")
        if not isinstance(route.get("upstream"), str) or not route.get("upstream"):
            out.append(f"{label}: worker entrypoint requires an upstream description")
    if entrypoint == "worker_custom_domain" and host is not None and path != "":
        out.append(f"{label}: worker_custom_domain pattern must be host-only")
    policy = route.get("policy")
    if not isinstance(policy, dict):
        out.append(f"{label}: policy must be an object")
        policy = None
    if policy is not None:
        for key in policy:
            if key not in POLICY_ALLOWED:
                out.append(f"{label}.policy: unknown key {key!r}")
        if policy.get("mode") != "modeled":
            out.append(
                f"{label}.policy: mode must be 'modeled' "
                "(honest label for target policy)"
            )
        cache = policy.get("cache")
        if entrypoint != "tunnel":
            out.extend(_check_cache(cache, f"{label}.policy.cache"))
            out.extend(_check_cors(policy.get("cors"), f"{label}.policy.cors", auth))
            out.extend(_check_hsts(policy.get("hsts"), f"{label}.policy.hsts"))
        elif cache is not None:
            out.extend(_check_cache(cache, f"{label}.policy.cache"))
        fail_closed = policy.get("fail_closed")
        if fail_closed is not None and (
            not isinstance(fail_closed, list)
            or not fail_closed
            or not all(isinstance(item, str) and item for item in fail_closed)
        ):
            out.append(
                f"{label}.policy: fail_closed must be a non-empty list of strings"
            )
        response_cache_control = policy.get("response_cache_control")
        if response_cache_control is not None and (
            not isinstance(response_cache_control, str) or not response_cache_control
        ):
            out.append(
                f"{label}.policy: response_cache_control must be a non-empty string "
                "when present"
            )
    for field in ("discovery_family", "legacy_exact_note", "note"):
        value = route.get(field)
        if value is not None and (not isinstance(value, str) or not value):
            out.append(f"{label}: {field} must be a non-empty string when present")
    prefix = route.get("worker_script_prefix")
    if prefix is not None and (
        not isinstance(prefix, str) or not prefix.endswith("-")
    ):
        out.append(
            f"{label}: worker_script_prefix must end with '-' "
            "(content-addressed script family)"
        )
    conflicts = route.get("known_conflicts")
    if conflicts is not None:
        if not isinstance(conflicts, list):
            out.append(f"{label}: known_conflicts must be a list")
        else:
            for position, conflict in enumerate(conflicts):
                conflict_where = f"{label}.known_conflicts[{position}]"
                if not isinstance(conflict, dict):
                    out.append(f"{conflict_where}: must be an object")
                    continue
                for key in conflict:
                    if key not in CONFLICT_ALLOWED:
                        out.append(f"{conflict_where}: unknown key {key!r}")
                if (
                    not isinstance(conflict.get("claimant"), str)
                    or not conflict.get("claimant")
                ):
                    out.append(
                        f"{conflict_where}: claimant must be a non-empty string"
                    )
                if conflict.get("status") != "acknowledged_open_question":
                    out.append(
                        f"{conflict_where}: status must be "
                        "'acknowledged_open_question' (conflicts may not be silent)"
                    )
                if (
                    not isinstance(conflict.get("settling_evidence"), str)
                    or not conflict.get("settling_evidence")
                ):
                    out.append(
                        f"{conflict_where}: settling_evidence must be a non-empty string"
                    )
    overlaps = route.get("overlaps_with")
    if overlaps is not None and (not isinstance(overlaps, list) or not overlaps):
        out.append(f"{label}: overlaps_with must be a non-empty list of route ids")
    evidence = route.get("evidence")
    out.extend(_check_evidence(evidence, f"{label}.evidence"))
    if (
        auth == "unknown"
        and isinstance(evidence, dict)
        and (
            evidence.get("label") != "UNKNOWN"
            or not isinstance(evidence.get("unresolved"), str)
            or not evidence.get("unresolved")
        )
    ):
        out.append(
            f"{label}: auth 'unknown' requires evidence label UNKNOWN with "
            "unresolved settling evidence"
        )
    parsed = None
    if host is not None:
        parsed = (route, host, path or "")
    return out, parsed


def _check_topology(
    parsed: list[tuple[dict[str, Any], str, str]],
    by_id: dict[str, dict[str, Any]],
) -> list[str]:
    """One owner per pattern; every overlap explicitly acknowledged."""
    out: list[str] = []
    seen: dict[tuple[str, str], Any] = {}
    for route, host, path in parsed:
        key = (host, path)
        if key in seen:
            out.append(
                f"route {route.get('id')!r}: pattern {route.get('pattern')!r} is "
                "declared by more than one route (one owner per route; first seen "
                f"{seen[key]!r})"
            )
        else:
            seen[key] = route.get("id")
    partners: dict[str, set[str]] = {}
    for i, (route_a, host_a, path_a) in enumerate(parsed):
        id_a = route_a.get("id")
        if not isinstance(id_a, str):
            continue
        for j in range(i + 1, len(parsed)):
            route_b, host_b, path_b = parsed[j]
            id_b = route_b.get("id")
            if not isinstance(id_b, str):
                continue
            if (host_a, path_a) == (host_b, path_b):
                continue
            if not (
                _covers(host_a, path_a, host_b, path_b)
                or _covers(host_b, path_b, host_a, path_a)
            ):
                continue
            declared_a = route_a.get("overlaps_with")
            declared_b = route_b.get("overlaps_with")
            registered = (isinstance(declared_a, list) and id_b in declared_a) or (
                isinstance(declared_b, list) and id_a in declared_b
            )
            if not registered:
                out.append(
                    f"route {id_a!r} overlaps {id_b!r} on host {host_a!r} without "
                    "overlaps_with registration on either side (gateway bypass risk)"
                )
            partners.setdefault(id_a, set()).add(id_b)
            partners.setdefault(id_b, set()).add(id_a)
    for route, _, _ in parsed:
        route_id = route.get("id")
        if not isinstance(route_id, str):
            continue
        declared = route.get("overlaps_with")
        if not isinstance(declared, list):
            continue
        for other_id in declared:
            if other_id == route_id:
                out.append(
                    f"route {route_id!r}: overlaps_with must not reference itself"
                )
            elif other_id not in by_id:
                out.append(
                    f"route {route_id!r}: overlaps_with references unknown route "
                    f"{other_id!r}"
                )
            else:
                if by_id[other_id].get("zone") != route.get("zone"):
                    out.append(
                        f"route {route_id!r}: overlaps_with {other_id!r} crosses zones"
                    )
                if other_id not in partners.get(route_id, set()):
                    out.append(
                        f"route {route_id!r}: overlaps_with references "
                        f"non-overlapping route {other_id!r}"
                    )
    return out


def validate_policy(data: dict[str, Any]) -> list[str]:
    """Return every violation in the parsed policy table (empty list = PASS)."""
    violations: list[str] = []
    for key in data:
        if key not in TOP_ALLOWED:
            violations.append(f"table: unknown top-level key {key!r}")
    for key in TOP_REQUIRED:
        if key not in data:
            violations.append(f"table: missing required key {key!r}")
    if len(violations) != 0:
        return violations
    if data["schema"] != SCHEMA_VERSION:
        violations.append(f"table: schema {data['schema']!r} is not {SCHEMA_VERSION!r}")

    zone_names: dict[str, dict[str, Any]] = {}
    zones = data["zones"]
    if not isinstance(zones, list) or not zones:
        violations.append("zones: must be a non-empty list")
        zones = []
    for index, zone in enumerate(zones):
        where = f"zones[{index}]"
        if not isinstance(zone, dict):
            violations.append(f"{where}: zone must be an object")
            continue
        for key in zone:
            if key not in ZONE_ALLOWED:
                violations.append(f"{where}: unknown key {key!r}")
        for key in ZONE_REQUIRED:
            if key not in zone:
                violations.append(f"{where}: missing required key {key!r}")
        name = zone.get("name")
        if not _is_dns_name(name):
            violations.append(f"{where}: name {name!r} is not a lowercase DNS name")
        else:
            zone_names[name] = zone
        zone_id = zone.get("id")
        if not isinstance(zone_id, str) or not re.fullmatch(r"[0-9a-f]{32}", zone_id):
            violations.append(f"{where}: id must be a 32-hex-character zone id")
        if zone.get("status") not in ("active", "pending"):
            violations.append(f"{where}: status must be 'active' or 'pending'")
        violations.extend(_check_evidence(zone.get("evidence"), f"{where}.evidence"))

    defaults = data["defaults"]
    if not isinstance(defaults, dict):
        violations.append("defaults: must be an object")
    else:
        violations.extend(_check_defaults(defaults))

    routes = data["routes"]
    if not isinstance(routes, list) or not routes:
        violations.append("routes: must be a non-empty list")
        routes = []
    by_id: dict[str, dict[str, Any]] = {}
    parsed: list[tuple[dict[str, Any], str, str]] = []
    for index, route in enumerate(routes):
        route_violations, parsed_route = _check_route(route, index, zone_names, by_id)
        violations.extend(route_violations)
        if parsed_route is not None:
            parsed.append(parsed_route)
    violations.extend(_check_topology(parsed, by_id))

    used_zones = {route.get("zone") for route in routes if isinstance(route, dict)}
    for name, zone in zone_names.items():
        if name not in used_zones:
            reason = zone.get("routes_none_reason")
            if not isinstance(reason, str) or not reason:
                violations.append(
                    f"zone {name!r}: declares no routes and no routes_none_reason "
                    "(silent zone)"
                )
    violations.extend(_credential_scan(routes, "routes", []))
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate the consolidated edge route-policy table (fail-closed)."
    )
    parser.add_argument(
        "--policy",
        type=Path,
        default=DEFAULT_POLICY_PATH,
        help="path to edge_route_policy.json (default: the repo table)",
    )
    args = parser.parse_args(argv)
    try:
        data = load_policy(args.policy)
    except PolicyLoadError as exc:
        print(f"policy load error: {exc}", file=sys.stderr)
        return 2
    violations = validate_policy(data)
    routes = data.get("routes")
    zones = data.get("zones")
    route_count = len(routes) if isinstance(routes, list) else 0
    zone_count = len(zones) if isinstance(zones, list) else 0
    if violations:
        print(f"FAIL: {len(violations)} route-policy violation(s):")
        for violation in violations:
            print(f"  - {violation}")
        return 1
    print(
        f"PASS: edge route-policy table is coherent: {route_count} route(s) across "
        f"{zone_count} zone(s); inference cache off by default."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
