#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Keep blocking upstream health requests off the serving event loop."""

import threading
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI

import szl_organ_health as health


class OrganHealthDispatchTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        health.register(app)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_both_aliases_probe_off_loop_and_report_down(self):
        loop_thread = threading.get_ident()
        probe_threads = []

        def offline(*args, **kwargs):
            probe_threads.append(threading.get_ident())
            raise TimeoutError("upstream unavailable")

        with (
            patch.object(
                health, "_resolve_health_url", return_value="https://example.invalid/healthz"
            ),
            patch.object(health.urllib.request, "urlopen", side_effect=offline),
        ):
            for prefix in ("/v1", "/api/a11oy/v1"):
                with self.subTest(prefix=prefix):
                    result = await self.client.get(f"{prefix}/organ-health/memory")
                    self.assertEqual(result.status_code, 200)
                    self.assertIs(result.json()["up"], False)
                    self.assertEqual(result.json()["role"], "memory")
                    self.assertNotEqual(probe_threads[-1], loop_thread)
        self.assertEqual(len(probe_threads), 2)

    async def test_index_and_unknown_role_never_probe(self):
        with patch.object(health.urllib.request, "urlopen") as upstream:
            for prefix in ("/v1", "/api/a11oy/v1"):
                index = await self.client.get(f"{prefix}/organ-health")
                self.assertEqual(index.status_code, 200)
                self.assertIn("memory", index.json()["roles"])
                missing = await self.client.get(f"{prefix}/organ-health/not-a-role")
                self.assertEqual(missing.status_code, 404)
                self.assertIs(missing.json()["ok"], False)
            upstream.assert_not_called()
