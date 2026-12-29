# SPDX-License-Identifier: Apache-2.0
"""Frontier operator readiness with synthetic in-process reports only."""
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import szl_frontier_manifest as frontier


class EnergyProbeProjectionTests(unittest.TestCase):
    def tile(self, **updates):
        report = {
            "running": True,
            "node_status": {"test": "computing"},
            "window_measured_jobs": 1,
            "window_joules_measured_total": 1.25,
            "window_fresh": True,
            **updates,
        }
        source = SimpleNamespace(handle_status=lambda: report)
        with patch.dict(sys.modules, {"szl_energy_operator": source}):
            return frontier._tile_energy_operator()

    def test_lifecycle_requires_literal_true(self):
        for value in ("false", "true", 1, [], None, False):
            with self.subTest(value=value):
                tile = self.tile(running=value)
                ready, reasons = frontier._tile_operational_readiness(tile)
                self.assertFalse(ready)
                self.assertIn("operator_stopped", reasons)

    def test_blocked_rollup_retains_unique_safe_failure_codes_only(self):
        tile = self.tile(running=False, node_status={}, lung_probe={
            "hidden-host": {"reachable": False, "reason": "dns_failure"},
            "second": {"reachable": False, "reason": "dns_failure"},
            "third": {"reachable": False, "reason": "redirect_refused"},
            "unsafe": {"reachable": False, "reason": "private-exception-text"},
            "unknown": {"reachable": None, "reason": "timeout"},
            "ok": {"reachable": True, "reason": "auth_refused"},
            "bad": {"reachable": False, "reason": []},
            "invalid": None,
        })
        with patch.object(frontier, "_TILE_SPECS", [(lambda: tile, "Energy operator", "energy", {})]), \
                patch.object(frontier, "_concept_tile_inference_provenance", return_value={
                    "name": "test", "category": "test", "label": frontier.UNAVAILABLE, "status": "IDLE",
                }):
            summary = frontier._build_manifest()["summary"]["operational_readiness"]
        self.assertFalse(summary["ready"])
        row = next(r for r in summary["blocked_tiles"] if r["name"] == "Energy operator")
        self.assertEqual([r for r in row["reasons"] if r.startswith("last_energy_probe_")], [
            "last_energy_probe_dns_failure", "last_energy_probe_redirect_refused",
        ])
        self.assertNotIn("hidden-host", json.dumps(tile))
        self.assertNotIn("private-exception-text", json.dumps(tile))

    def test_old_failure_never_overrides_a_valid_sweep(self):
        tile = self.tile(lung_probe={"second": {"reachable": False, "reason": "timeout"}})
        self.assertEqual(frontier._tile_operational_readiness(tile), (True, []))
        self.assertEqual(tile["operational_evidence"]["reasons"], [])

    def test_malformed_or_successful_probes_cannot_supply_gpu_evidence(self):
        for rows in (None, [], {"node": {"reachable": True, "reason": "ok"}}):
            tile = self.tile(node_status={}, lung_probe=rows)
            ready, reasons = frontier._tile_operational_readiness(tile)
            self.assertFalse(ready)
            self.assertIn("no_gpu_reachable", reasons)

    def test_skipped_dispatch_is_distinct_from_failed_requests(self):
        tile = self.tile(running=False, node_status={}, window_measured_jobs=0,
                         lung_probe={
                             "sensitive": {"reachable": False, "reason": "metered_endpoint_excluded"},
                             "other": {"reachable": False, "reason": "dns_failure"},
                         },
                         catalog_blocks=[
                             {"kind": "embed", "reason": "catalog_unavailable", "node": "sensitive"},
                             {"kind": "generate", "reason": "model_not_advertised"},
                             {"kind": "embed", "reason": "catalog_unavailable"},
                             {"kind": [], "reason": "model_not_advertised"},
                             {"kind": "generate", "reason": {"sensitive": 1}},
                             {"kind": "unexpected", "reason": "catalog_unavailable"}, None,
                         ],
                         dispatch_failures=[{"kind": "generate", "reason": "private-http-error"}])
        ready, reasons = frontier._tile_operational_readiness(tile)
        self.assertFalse(ready)
        self.assertIn("no_measured_energy_window", reasons)
        self.assertEqual([r for r in reasons if r.startswith("last_energy_")], [
            "last_energy_probe_dns_failure",
            "last_energy_embed_catalog_unavailable",
            "last_energy_generate_model_not_advertised",
            "last_energy_metered_endpoint_excluded",
        ])
        for hidden in ("private-http-error", "sensitive", "unexpected"):
            self.assertNotIn(hidden, json.dumps(tile))

    def test_exclusion_requires_literal_false_and_valid_container(self):
        for flag in (None, 0, "false", True):
            tile = self.tile(node_status={}, catalog_blocks={"reason": "catalog_unavailable"},
                             lung_probe={"secret": {"reachable": flag, "reason": "metered_endpoint_excluded"}})
            ready, reasons = frontier._tile_operational_readiness(tile)
            self.assertFalse(ready)
            self.assertFalse(any(r.startswith("last_energy_") for r in reasons))

    def test_other_skips_do_not_veto_a_verified_sweep(self):
        tile = self.tile(lung_probe={"another": {"reachable": False, "reason": "metered_endpoint_excluded"}},
                         catalog_blocks=[{"kind": "generate", "reason": "model_not_advertised"}])
        self.assertEqual(frontier._tile_operational_readiness(tile), (True, []))
        self.assertEqual(tile["operational_evidence"]["reasons"], [])
