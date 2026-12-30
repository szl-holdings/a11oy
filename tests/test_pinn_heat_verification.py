# SPDX-License-Identifier: Apache-2.0
"""Numerical verification and actual PINN HTTP contract."""
import json
import math
import hashlib
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import szl_pinn_bounds as pb
import szl_pinn_heat_verification as h

PATH = "/api/a11oy/v1/pinn/heat-verification"

class HeatVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = FastAPI()
        pb.register(app)
        cls.client = TestClient(app)

    def test_numerical(self):
        p = h.numerical_report()
        self.assertTrue(p["passed"])
        self.assertEqual(p["controls_rejected"],4)
        self.assertEqual(p["controls_total"],4)
        self.assertFalse(p["production_authority"])
        for lane in p["lanes"]:
            self.assertTrue(all(lane["checks"].values()))
            self.assertEqual(len(lane["checks"]),8)
            for row in lane["rows"]:
                self.assertAlmostEqual(row["snapshots"][-1]["t"],h.T)
                self.assertEqual(len(row["snapshots"]),2)
        self.assertLess(p["controls"]["weak_mode_removed"]["metrics"]["field_relative_l2"],.02)
        self.assertAlmostEqual(p["controls"]["weak_mode_removed"]["metrics"]["mode3_relative"],1,places=10)

    def test_phase_exact(self):
        for n in (64,128):
            exact=h.analytic(n,h.T)
            self.assertTrue(h._accept(h.diagnostics(exact,exact)))
            err=h.diagnostics(exact[1:]+exact[:1],exact)
            self.assertAlmostEqual(err["mode1_relative"],2*math.sin(math.pi/n),places=11)
            self.assertFalse(h._accept(err))

    def test_mass_independent(self):
        m=h._controls()["mass_offset"]["metrics"]
        self.assertLess(m["field_relative_l2"],.02)
        self.assertLess(m["mode1_relative"],1e-12)
        self.assertFalse(h._accept(m))

    def test_invalid_fields(self):
        reference=h.analytic(32,h.T)
        for data in (reference[:-1], [float("nan")]+reference[1:]):
            with self.assertRaises(ValueError):h.diagnostics(data,reference)
        with self.assertRaises(ValueError):h.solve(2048,.3)
        with self.assertRaises(ValueError):h.solve(32,.6)

    def test_http_readonly_identity(self):
        r=self.client.get(PATH)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers["cache-control"],"no-store")
        d=r.json()
        self.assertEqual(d,self.client.get(PATH).json())
        self.assertEqual(d["numerical_sha256"],hashlib.sha256(h.report_bytes()).hexdigest())
        self.assertEqual(d["willay_status"],"STATIC_CHECKED_UNQUALIFIED")
        self.assertFalse(d["willay_static_check"]["production_authority"])
        self.assertEqual(d["quartet_status"],"PROPOSAL_ONLY")
        self.assertEqual(d["scope"],"SYNTHETIC_CODE_VERIFICATION")
        self.assertEqual(self.client.post(PATH).status_code,405)
        self.assertEqual(self.client.get("/api/a11oy/v1/pinn/thermal").status_code,200)
        self.assertIn(PATH,self.client.get("/api/a11oy/v1/pinn").json()["routes"])

    def test_http_static_check_unavailable(self):
        with patch("a11oy_willay_static_adapter.check_declaration",return_value={"status":"UNAVAILABLE"}):
            r=self.client.get(PATH)
            self.assertEqual(r.status_code,503)
            self.assertFalse(r.json()["passed"])

    def test_http_internal_failure(self):
        with patch("szl_pinn_heat_verification.payload",side_effect=RuntimeError("synthetic failure")):
            r=self.client.get(PATH)
            self.assertEqual(r.status_code,503)
            self.assertFalse(r.json()["passed"])
            self.assertFalse(r.json()["production_authority"])

if __name__=="__main__":
    unittest.main()
