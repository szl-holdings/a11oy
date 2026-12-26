#!/usr/bin/env python3
"""Network-free checks for the consolidated edge route-policy table.

EVOLVE US adoption #5 - edge route-policy consolidation. These tests prove
the fail-closed validator, the two-tenant cache-key contract, the
security-header agreement between module and table, and that the table
covers the wave-1 discovery edge inventory without silent gaps.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_edge_route_policy.py"
TABLE = ROOT / "cloudflare" / "edge_route_policy.json"

spec = importlib.util.spec_from_file_location("edge_route_policy_check", SCRIPT)
assert spec and spec.loader
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

EXPECTED_ZONE_NAMES = {"a-11-oy.com", "a11oy.net", "szlholdings.com"}
EXPECTED_ROUTE_COUNT = 19
EXPECTED_PATTERNS = {
    "a-11-oy.com/*",
    "www.a-11-oy.com/*",
    "a-11-oy.com/api/a11oy/v1/*",
    "a-11-oy.com/v1/*",
    "a-11-oy.com/api/v2/*",
    "inference.a-11-oy.com/v1/*",
    "inference.a-11-oy.com/*",
    "pay.a-11-oy.com",
    "a-11-oy.com/api/estate/*",
    "atlas.a-11-oy.com/*",
    "api.a-11-oy.com/v1/evidence-snapshot",
    "mcp.a-11-oy.com",
    "gateway.a-11-oy.com",
    "gdw.a-11-oy.com",
    "meter2.a-11-oy.com",
    "gpu.a-11-oy.com",
    "gpu-lung.a-11-oy.com",
    "gpu2.a-11-oy.com",
    "khipu.a-11-oy.com",
}
EXPECTED_WORKERS = {
    "szl-a11oy-product-edge-v4-2dde88b4595bd0e1",
    "szl-revenue-tracker",
    "szl-a11oy-governed-inference-a2bbe97e2b1e6719",
    "szl-inference-guard",
    "szl-pay-alias",
    "szl-receipt-gateway",
    "szl-evidence-snapshot",
    "curation-atlas",
}
SEVEN_PLAN_PROXIES = {
    "szl-a11oy-product-edge-v4-2dde88b4595bd0e1",
    "szl-revenue-tracker",
    "szl-a11oy-governed-inference-a2bbe97e2b1e6719",
    "szl-inference-guard",
    "szl-pay-alias",
    "szl-receipt-gateway",
    "szl-evidence-snapshot",
}


def load_table() -> dict:
    return json.loads(TABLE.read_text(encoding="utf-8"))


def route_by_id(table: dict, route_id: str) -> dict:
    for route in table["routes"]:
        if route["id"] == route_id:
            return route
    raise KeyError(route_id)


def validate_mutated(table: dict, mutate) -> list:
    data = copy.deepcopy(table)
    mutate(data)
    return check.validate_policy(data)


def has(violations: list, needle: str) -> bool:
    return any(needle in violation for violation in violations)


class RoutePolicyTableTest(unittest.TestCase):
    def test_real_table_passes_validation(self) -> None:
        self.assertEqual(check.validate_policy(load_table()), [])

    def test_schema_version_is_pinned(self) -> None:
        self.assertEqual(load_table()["schema"], check.SCHEMA_VERSION)

    def test_inventory_matches_wave1_discovery(self) -> None:
        table = load_table()
        self.assertEqual(len(table["routes"]), EXPECTED_ROUTE_COUNT)
        self.assertEqual({z["name"] for z in table["zones"]}, EXPECTED_ZONE_NAMES)
        self.assertEqual({r["pattern"] for r in table["routes"]}, EXPECTED_PATTERNS)
        workers = {r["worker"] for r in table["routes"] if "worker" in r}
        self.assertEqual(workers, EXPECTED_WORKERS)
        self.assertTrue(SEVEN_PLAN_PROXIES.issubset(workers))

    def test_all_twelve_discovery_families_present(self) -> None:
        table = load_table()
        families = set()
        for route in table["routes"]:
            match = re.search(r"routes\[(\d+)\]", route["discovery_family"])
            self.assertIsNotNone(match, route["discovery_family"])
            families.add(int(match.group(1)))
        self.assertEqual(families, set(range(12)))

    def test_inference_cache_off_by_default_everywhere(self) -> None:
        table = load_table()
        for route in table["routes"]:
            if route["entrypoint"] == "tunnel":
                self.assertNotIn("cache", route["policy"])
            else:
                self.assertIs(route["policy"]["cache"]["enabled"], False)

    def test_tunnel_entries_declare_no_worker(self) -> None:
        table = load_table()
        for route in table["routes"]:
            if route["entrypoint"] == "tunnel":
                self.assertNotIn("worker", route)
                self.assertIn("tunnel", route)
                self.assertTrue(route["tunnel"])

    def test_dual_claim_is_recorded_not_hidden(self) -> None:
        table = load_table()
        conflicts = route_by_id(table, "inference-guard-v1")["known_conflicts"]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["status"], "acknowledged_open_question")
        self.assertTrue(conflicts[0]["settling_evidence"])


class CacheKeyTest(unittest.TestCase):
    def test_idempotent_and_tenant_isolated(self) -> None:
        key_a = check.inference_cache_key(
            tenant="tenant-a", route="/api/v2/x", model="@cf/m", input_digest="d1"
        )
        key_a_again = check.inference_cache_key(
            tenant="tenant-a", route="/api/v2/x", model="@cf/m", input_digest="d1"
        )
        key_b = check.inference_cache_key(
            tenant="tenant-b", route="/api/v2/x", model="@cf/m", input_digest="d1"
        )
        self.assertEqual(key_a, key_a_again)
        self.assertNotEqual(key_a, key_b)
        self.assertRegex(key_a, r"^[0-9a-f]{32}$")

    def test_every_component_changes_the_key(self) -> None:
        base = check.inference_cache_key(
            tenant="t", route="/r", model="m", input_digest="d"
        )
        variants = [
            check.inference_cache_key(
                tenant="t2", route="/r", model="m", input_digest="d"
            ),
            check.inference_cache_key(
                tenant="t", route="/r2", model="m", input_digest="d"
            ),
            check.inference_cache_key(
                tenant="t", route="/r", model="m2", input_digest="d"
            ),
            check.inference_cache_key(
                tenant="t", route="/r", model="m", input_digest="d2"
            ),
        ]
        for variant in variants:
            self.assertNotEqual(base, variant)

    def test_missing_component_fails_closed(self) -> None:
        with self.assertRaises(ValueError):
            check.inference_cache_key(
                tenant="", route="/r", model="m", input_digest="d"
            )
        with self.assertRaises(ValueError):
            check.inference_cache_key(
                tenant="t", route="/r", model="m", input_digest=""
            )


class SecurityHeadersTest(unittest.TestCase):
    def test_module_matches_table_defaults(self) -> None:
        table = load_table()
        hsts = table["defaults"]["security_headers"]["hsts"]
        headers = check.base_security_headers(
            hsts_max_age=hsts["max_age"],
            include_subdomains=hsts["include_subdomains"],
            preload=hsts["preload"],
        )
        expected = f"max-age={hsts['max_age']}"
        if hsts["include_subdomains"]:
            expected += "; includeSubDomains"
        if hsts["preload"]:
            expected += "; preload"
        self.assertEqual(headers["strict-transport-security"], expected)
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["referrer-policy"], "strict-origin-when-cross-origin")

    def test_weak_hsts_fails_closed(self) -> None:
        with self.assertRaises(ValueError):
            check.base_security_headers(hsts_max_age=60)


class FailClosedValidatorTest(unittest.TestCase):
    def test_unknown_top_level_key(self) -> None:
        violations = validate_mutated(
            load_table(), lambda data: data.update({"surprise": 1})
        )
        self.assertTrue(has(violations, "unknown top-level key"))

    def test_unknown_route_key(self) -> None:
        def mutate(data):
            data["routes"][0]["surprise"] = 1

        self.assertTrue(has(validate_mutated(load_table(), mutate), "unknown key"))

    def test_cache_enabled_without_key_components(self) -> None:
        def mutate(data):
            route_by_id(data, "governed-inference-v2")["policy"]["cache"] = {
                "enabled": True
            }

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "requires key_components")
        )

    def test_cache_key_components_must_be_complete(self) -> None:
        def mutate(data):
            route_by_id(data, "governed-inference-v2")["policy"]["cache"] = {
                "enabled": True,
                "key_components": ["tenant", "route", "model"],
            }

        self.assertTrue(
            has(
                validate_mutated(load_table(), mutate),
                "key_components must be exactly",
            )
        )

    def test_defaults_cache_must_be_off(self) -> None:
        def mutate(data):
            data["defaults"]["cache"]["default"] = "on"

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "default must be 'off'")
        )

    def test_wildcard_cors_origin(self) -> None:
        def mutate(data):
            route_by_id(data, "tracker-product-v1-api")["policy"]["cors"]["origins"] = [
                "*"
            ]

        self.assertTrue(
            has(
                validate_mutated(load_table(), mutate),
                "wildcard origins are forbidden",
            )
        )

    def test_missing_hsts_on_worker_route(self) -> None:
        def mutate(data):
            del route_by_id(data, "tracker-product-v1-api")["policy"]["hsts"]

        self.assertTrue(has(validate_mutated(load_table(), mutate), "hsts is required"))

    def test_weak_hsts_max_age(self) -> None:
        def mutate(data):
            route_by_id(data, "tracker-product-v1-api")["policy"]["hsts"][
                "max_age"
            ] = 100

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "max_age must be an integer")
        )

    def test_duplicate_pattern_fails_closed(self) -> None:
        def mutate(data):
            clone = copy.deepcopy(route_by_id(data, "tracker-product-v1-api"))
            clone["id"] = "duplicate-route"
            data["routes"].append(clone)

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "more than one route")
        )

    def _sneaky_route(self, registered: bool) -> dict:
        route = {
            "id": "sneaky-route",
            "zone": "a-11-oy.com",
            "pattern": "a-11-oy.com/api/a11oy/v1/ledger",
            "entrypoint": "worker_route",
            "worker": "szl-sneaky",
            "owner": {
                "repo": "szl-holdings/a11oy",
                "path": "cloudflare/sneaky.mjs",
                "kind": "canonical",
            },
            "upstream": "test fixture upstream",
            "auth": "public",
            "policy": {
                "mode": "modeled",
                "cache": {"enabled": False},
                "cors": {"mode": "exact", "origins": ["https://a-11-oy.com"]},
                "hsts": {
                    "max_age": 31536000,
                    "include_subdomains": True,
                    "preload": False,
                },
            },
            "evidence": {"label": "REPORTED", "source": "test fixture"},
        }
        if registered:
            route["overlaps_with"] = ["product-apex", "tracker-product-v1-api"]
        return route

    def test_unregistered_overlap_fails_closed(self) -> None:
        def mutate(data):
            data["routes"].append(self._sneaky_route(registered=False))

        self.assertTrue(
            has(
                validate_mutated(load_table(), mutate),
                "without overlaps_with registration",
            )
        )

    def test_registered_overlap_passes(self) -> None:
        def mutate(data):
            data["routes"].append(self._sneaky_route(registered=True))

        self.assertEqual(validate_mutated(load_table(), mutate), [])

    def test_known_conflict_requires_settling_evidence(self) -> None:
        def mutate(data):
            del route_by_id(data, "inference-guard-v1")["known_conflicts"][0][
                "settling_evidence"
            ]

        self.assertTrue(
            has(
                validate_mutated(load_table(), mutate),
                "settling_evidence must be a non-empty string",
            )
        )

    def test_silent_conflict_status_fails_closed(self) -> None:
        def mutate(data):
            route_by_id(data, "inference-guard-v1")["known_conflicts"][0][
                "status"
            ] = "silent"

        self.assertTrue(
            has(
                validate_mutated(load_table(), mutate),
                "status must be 'acknowledged_open_question'",
            )
        )

    def test_payment_guard_forbids_authorization_header(self) -> None:
        def mutate(data):
            route_by_id(data, "inference-guard-v1")["policy"]["cors"][
                "allow_headers"
            ].append("authorization")

        self.assertTrue(
            has(
                validate_mutated(load_table(), mutate),
                "must not allow the Authorization header",
            )
        )

    def test_undeclared_zone_fails_closed(self) -> None:
        def mutate(data):
            route_by_id(data, "tracker-product-v1-api")["zone"] = "other.example"

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "is not a declared zone")
        )

    def test_zone_without_routes_needs_a_reason(self) -> None:
        def mutate(data):
            del data["zones"][1]["routes_none_reason"]

        self.assertTrue(has(validate_mutated(load_table(), mutate), "silent zone"))

    def test_mid_path_wildcard_pattern_fails_closed(self) -> None:
        def mutate(data):
            route_by_id(data, "tracker-product-v1-api")["pattern"] = (
                "a-11-oy.com/*/v1"
            )

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "final path segment")
        )

    def test_wildcard_host_pattern_fails_closed(self) -> None:
        def mutate(data):
            route_by_id(data, "tracker-product-v1-api")["pattern"] = (
                "*.a-11-oy.com/v1/*"
            )

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "wildcards are forbidden")
        )

    def test_unknown_auth_requires_unknown_evidence(self) -> None:
        def mutate(data):
            route_by_id(data, "evidence-snapshot")["evidence"]["label"] = "REPORTED"

        self.assertTrue(
            has(
                validate_mutated(load_table(), mutate),
                "auth 'unknown' requires evidence label UNKNOWN",
            )
        )

    def test_custom_domain_pattern_must_be_host_only(self) -> None:
        def mutate(data):
            route_by_id(data, "pay-alias")["pattern"] = "pay.a-11-oy.com/x"

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "must be host-only")
        )

    def test_credential_shaped_field_fails_closed(self) -> None:
        def mutate(data):
            route_by_id(data, "tracker-product-v1-api")["api_token"] = "x"

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "credential-shaped field")
        )

    def test_not_canonical_duplicate_owner_needs_duplicate_of(self) -> None:
        def mutate(data):
            route_by_id(data, "tracker-product-v1-api")["owner"][
                "kind"
            ] = "not_canonical_duplicate"

        self.assertTrue(
            has(
                validate_mutated(load_table(), mutate),
                "not_canonical_duplicate requires duplicate_of",
            )
        )

    def test_policy_mode_must_be_modeled(self) -> None:
        def mutate(data):
            route_by_id(data, "tracker-product-v1-api")["policy"]["mode"] = "measured"

        self.assertTrue(
            has(validate_mutated(load_table(), mutate), "mode must be 'modeled'")
        )


class CliExitCodeTest(unittest.TestCase):
    def test_real_table_exits_zero(self) -> None:
        self.assertEqual(check.main(["--policy", str(TABLE)]), 0)

    def test_violating_table_exits_one(self) -> None:
        table = load_table()
        table["defaults"]["cache"]["default"] = "on"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad_policy.json"
            path.write_text(json.dumps(table), encoding="utf-8")
            self.assertEqual(check.main(["--policy", str(path)]), 1)

    def test_invalid_json_exits_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.json"
            path.write_text("{ not json", encoding="utf-8")
            self.assertEqual(check.main(["--policy", str(path)]), 2)

    def test_missing_file_exits_two(self) -> None:
        self.assertEqual(check.main(["--policy", "does/not/exist.json"]), 2)


if __name__ == "__main__":
    unittest.main()
