#!/usr/bin/env python3
"""Network-free checks for the bounded A11oy Cloudflare product edge."""
from __future__ import annotations

import http.client
import importlib.util
import io
import json
import os
import tempfile
import unittest
import urllib.parse
from email.message import Message
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "repair_cloudflare_product_edge.py"
WORKER = ROOT / "cloudflare" / "a11oy-product-root-worker.mjs"
WORKFLOW = ROOT / ".github" / "workflows" / "repair-cloudflare-product-edge-production.yml"
class IncompleteReadBytes(io.BytesIO):
    def read(self, *args: object) -> bytes:
        raise http.client.IncompleteRead(b"partial")


spec = importlib.util.spec_from_file_location("edge", SCRIPT)
assert spec and spec.loader
edge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(edge)


def dns_record(
    record_id: str,
    host: str,
    record_type: str,
    *,
    proxied: bool,
    proxiable: bool = True,
) -> dict[str, object]:
    return {
        "id": record_id,
        "name": host,
        "type": record_type,
        "content": "origin.invalid",
        "ttl": 1,
        "proxied": proxied,
        "proxiable": proxiable,
    }


def clean_public_probe_observations() -> list[dict[str, object]]:
    return [
        {
            "status": 301,
            "location": (
                "https://a-11-oy.com/__szl_edge_probe__/path?"
                "contract=v3&preserve=yes"
            ),
            "edge": edge.EDGE_MARKER,
            "content_type": None,
            "final_url": (
                "https://www.a-11-oy.com/__szl_edge_probe__/path?"
                "contract=v3&preserve=yes"
            ),
            "body": "",
        },
        {
            "status": 200,
            "location": None,
            "edge": edge.EDGE_MARKER,
            "content_type": "text/html",
            "final_url": "https://a-11-oy.com/",
            "body": "<title>a11oy Â· SZL</title>",
            "canonical_links": [edge.ROOT_CANONICAL_LINK],
            "canonical_link_count": 1,
            "blocked_response_headers": [],
            "cors_response_headers": [],
        },
        {
            "status": 200,
            "location": None,
            "edge": edge.EDGE_MARKER,
            "content_type": "application/json",
            "final_url": "https://a-11-oy.com/api/a11oy/v1/honest",
            "body": json.dumps(
                {"organ": "a11oy", "locked_formula_count": 8}
            ),
        },
        {
            "status": 200,
            "edge": edge.EDGE_MARKER,
            "alias": "/spectral->/static/3d/holographic.html",
            "content_type": "text/html",
            "final_url": "https://a-11-oy.com/spectral",
            "body": "<title>A11oy holographic</title>",
        },
        {
            "status": 200,
            "edge": edge.EDGE_MARKER,
            "alias": "/controller->/api/a11oy/v1/honest",
            "content_type": "application/json",
            "final_url": "https://a-11-oy.com/controller",
            "body": json.dumps(
                {"organ": "a11oy", "locked_formula_count": 8}
            ),
        },
        {
            "status": 400,
            "edge": edge.EDGE_MARKER,
            "content_type": "text/plain",
            "final_url": "https://a-11-oy.com/api/a11oy/healthz",
            "body": "Disallowed CORS origin",
            "canonical_links": [edge.HEALTH_CANONICAL_LINK],
            "canonical_link_count": 1,
            "blocked_response_headers": [],
            "cors_response_headers": [],
        },
    ]


class ProductEdgeContract(unittest.TestCase):
    def test_provider_repair_requires_dispatch_and_production_environment(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("  pull_request:\n", workflow)
        self.assertIn("  push:\n", workflow)
        self.assertIn("  workflow_dispatch:\n", workflow)
        repair = workflow.split("  repair:\n", 1)[1]
        self.assertRegex(
            repair,
            r"(?m)^    if: github\.event_name == 'workflow_dispatch'$",
        )
        self.assertRegex(repair, r"(?m)^    environment: production$")
        self.assertRegex(
            repair,
            r"(?m)^        if: always\(\) && inputs\.dry_run != true$",
        )

    def test_authority_is_exact_apex_and_www_wildcards(self) -> None:
        self.assertEqual(edge.APEX_ROUTE, "a-11-oy.com/*")
        self.assertEqual(edge.WWW_ROUTE, "www.a-11-oy.com/*")
        self.assertEqual(edge.DESIRED_ROUTES, (edge.APEX_ROUTE, edge.WWW_ROUTE))
        self.assertEqual(edge.WEB_HOSTS, ("a-11-oy.com", "www.a-11-oy.com"))
        self.assertEqual(edge.WEB_RECORD_TYPES, {"A", "AAAA", "CNAME"})
        self.assertNotIn("*.a-11-oy.com", edge.DESIRED_ROUTES)

    def test_empty_route_table_creates_apex_then_www_only_while_dns_only(self) -> None:
        plan = edge.route_plan([], dns_is_proxied=False)
        self.assertEqual(
            [(item["action"], item["pattern"]) for item in plan],
            [
                ("create-apex-route", edge.APEX_ROUTE),
                ("create-www-route", edge.WWW_ROUTE),
            ],
        )
        with self.assertRaisesRegex(edge.EdgeError, "LIVE_ROUTE_MUTATION_BLOCKED"):
            edge.route_plan([], dns_is_proxied=True)

    def test_current_routes_are_noop_when_dns_is_already_proxied(self) -> None:
        plan = edge.route_plan(
            [
                {
                    "id": "apex-current",
                    "pattern": edge.APEX_ROUTE,
                    "script": edge.SCRIPT_NAME,
                },
                {
                    "id": "www-current",
                    "pattern": edge.WWW_ROUTE,
                    "script": edge.SCRIPT_NAME,
                },
            ],
            dns_is_proxied=True,
        )
        self.assertEqual(
            [item["action"] for item in plan],
            ["verify-apex-route", "verify-www-route"],
        )
        with mock.patch.object(edge, "request_json") as request:
            results = edge.apply_route_plan("zone", "secret", plan, dry_run=False)
        request.assert_not_called()
        self.assertEqual(
            [item["state"] for item in results],
            ["already-current", "already-current"],
        )

    def test_proxied_cutover_creates_only_missing_exact_routes_on_new_script(self) -> None:
        script = edge.immutable_script_name(WORKER)
        self.assertTrue(script.startswith(edge.PROXIED_SCRIPT_PREFIX))
        self.assertEqual(script, edge.immutable_script_name(WORKER))
        plan = edge.route_plan(
            [],
            dns_is_proxied=True,
            script_name=script,
            allow_proxied_create=True,
        )
        self.assertEqual(
            [(item["action"], item["pattern"], item["script"]) for item in plan],
            [
                ("create-apex-route", edge.APEX_ROUTE, script),
                ("create-www-route", edge.WWW_ROUTE, script),
            ],
        )
        self.assertNotIn("a11oy.net", str(plan))

        existing_www = {
            "id": "current-www",
            "pattern": edge.WWW_ROUTE,
            "script": edge.SCRIPT_NAME,
        }
        partial = edge.route_plan(
            [existing_www],
            dns_is_proxied=True,
            script_name=script,
            allow_proxied_create=True,
        )
        self.assertEqual(
            [item["action"] for item in partial],
            ["create-apex-route", "verify-www-route"],
        )
        self.assertEqual(partial[1]["script"], edge.SCRIPT_NAME)

    def test_proxied_cutover_refuses_overlaps_and_foreign_owners(self) -> None:
        script = edge.immutable_script_name(WORKER)
        for rows, marker in (
            (
                [{"id": "extra", "pattern": "a-11-oy.com/api/*", "script": "foreign"}],
                "OVERLAPPING_LIVE_ROUTE",
            ),
            (
                [{"id": "foreign", "pattern": edge.WWW_ROUTE, "script": "foreign"}],
                "MIXED_LIVE_ROUTE_OWNERSHIP",
            ),
            (
                [{"id": "old", "pattern": edge.LEGACY_APEX_ROOT_ROUTE,
                  "script": edge.RETIRED_ROOT_SCRIPT}],
                "OVERLAPPING_LIVE_ROUTE",
            ),
        ):
            with self.subTest(marker=marker):
                with self.assertRaisesRegex(edge.EdgeError, marker):
                    edge.route_plan(
                        rows,
                        dns_is_proxied=True,
                        script_name=script,
                        allow_proxied_create=True,
                    )

    def test_expected_foreign_production_routes_do_not_block_proxied_cutover(self) -> None:
        script = edge.immutable_script_name(WORKER)
        foreign_routes = [
            {
                "id": "rev-1",
                "pattern": "a-11-oy.com/api/a11oy/v1/*",
                "script": "szl-revenue-tracker",
            },
            {
                "id": "rev-2",
                "pattern": "a-11-oy.com/v1/*",
                "script": "szl-revenue-tracker",
            },
            {
                "id": "evid",
                "pattern": "api.a-11-oy.com/v1/evidence-snapshot",
                "script": "szl-evidence-snapshot",
            },
            {
                "id": "atlas",
                "pattern": "atlas.a-11-oy.com/*",
                "script": "curation-atlas",
            },
        ]
        plan = edge.route_plan(
            foreign_routes,
            dns_is_proxied=True,
            script_name=script,
            allow_proxied_create=True,
        )
        self.assertEqual(
            [(item["action"], item["pattern"]) for item in plan],
            [
                ("create-apex-route", edge.APEX_ROUTE),
                ("create-www-route", edge.WWW_ROUTE),
            ],
        )
        for pattern, owners in edge.EXPECTED_FOREIGN_ROUTES.items():
            with self.subTest(pattern=pattern):
                for owner in owners:
                    self.assertTrue(
                        edge.foreign_route_is_expected(pattern, owner)
                    )
        # An expected pattern under an unexpected owner still fails closed.
        with self.assertRaisesRegex(edge.EdgeError, "OVERLAPPING_LIVE_ROUTE"):
            edge.route_plan(
                [
                    {
                        "id": "hijack",
                        "pattern": "a-11-oy.com/api/a11oy/v1/*",
                        "script": "foreign",
                    }
                ],
                dns_is_proxied=True,
                script_name=script,
                allow_proxied_create=True,
            )
        # A route outside the allowlist still fails closed.
        with self.assertRaisesRegex(edge.EdgeError, "OVERLAPPING_LIVE_ROUTE"):
            edge.route_plan(
                [
                    {
                        "id": "extra",
                        "pattern": "a-11-oy.com/api/*",
                        "script": "foreign",
                    }
                ],
                dns_is_proxied=True,
                script_name=script,
                allow_proxied_create=True,
            )

    def test_incomplete_route_listing_fails_closed(self) -> None:
        with mock.patch.object(
            edge,
            "request_json",
            return_value={"success": True, "result": [],
                          "result_info": {"total_pages": 2}},
        ):
            with self.assertRaisesRegex(edge.EdgeError, "AMBIGUOUS_WORKER_ROUTE"):
                edge.fetch_routes("zone", "secret")

    def test_route_listing_requires_complete_metadata_and_rows(self) -> None:
        responses = [
            {"success": True, "result": []},
            {"success": True, "result": [], "result_info": "invalid"},
            {"success": True, "result": [], "result_info": {}},
            {
                "success": True,
                "result": [{}],
                "result_info": {"total_pages": 1},
            },
        ]
        for response in responses:
            with self.subTest(response=response):
                with mock.patch.object(
                    edge, "request_json", return_value=response
                ):
                    with self.assertRaises(edge.EdgeError):
                        edge.fetch_routes("zone", "secret")

    def test_provider_path_segments_cannot_inject_url_syntax(self) -> None:
        self.assertEqual(edge._path_segment("zone-id"), "zone-id")
        self.assertEqual(edge._path_segment("A_b-9"), "A_b-9")
        for value in (
            "victim?record=other",
            "a/b#c%d",
            "",
            ".",
            "..",
            "bad\n",
            123,
            "\ud800",
        ):
            with self.subTest(value=repr(value)):
                with self.assertRaises(edge.EdgeError) as raised:
                    edge._path_segment(value)
                self.assertTrue(raised.exception.uncertain)

    def test_provider_path_segment_rejects_surrogates(self) -> None:
        with self.assertRaises(edge.EdgeError) as raised:
            edge._path_segment("\ud800")
        self.assertTrue(raised.exception.uncertain)

    def test_route_listing_rejects_unsafe_zone_id(self) -> None:
        with mock.patch.object(edge, "request_json") as request:
            with self.assertRaises(edge.EdgeError):
                edge.fetch_routes("victim?record=other", "secret")
        request.assert_not_called()

    def test_account_script_name_is_absent_or_exact_bytes_only(self) -> None:
        source = WORKER.read_bytes()
        script = edge.immutable_script_name(WORKER)
        with (
            mock.patch.object(
                edge, "request_json",
                return_value={
                    "success": True,
                    "result": [],
                    "result_info": {"total_pages": 1},
                },
            ),
            mock.patch.object(edge, "_provider_open") as read,
        ):
            self.assertEqual(
                edge.inspect_worker_script("account", "secret", script, source),
                "absent",
            )
            read.assert_not_called()

        with (
            mock.patch.object(
                edge, "request_json",
                return_value={
                    "success": True,
                    "result": [{"id": script}],
                    "result_info": {"total_pages": 1},
                },
            ),
            mock.patch.object(
                edge, "_provider_open", return_value=io.BytesIO(source)
            ),
        ):
            self.assertEqual(
                edge.inspect_worker_script("account", "secret", script, source),
                "identical",
            )
        with (
            mock.patch.object(
                edge, "request_json",
                return_value={
                    "success": True,
                    "result": [{"id": script}],
                    "result_info": {"total_pages": 1},
                },
            ),
            mock.patch.object(
                edge, "_provider_open", return_value=io.BytesIO(b"foreign")
            ),
        ):
            with self.assertRaisesRegex(edge.EdgeError, "WORKER_SCRIPT_NAME_COLLISION"):
                edge.inspect_worker_script("account", "secret", script, source)


    def test_multipart_readback_with_exact_module_bytes_is_identical(self) -> None:
        source = WORKER.read_bytes()
        script = edge.immutable_script_name(WORKER)
        boundary = "3886e510a480a84af42694da229b1f0bad3facc9a2d7dba6c5eefefa645f"
        content_type = f"multipart/form-data; boundary={boundary}"

        class Readback(io.BytesIO):
            def __init__(self, module: bytes) -> None:
                body = (
                    f"--{boundary}\r\n"
                    'Content-Disposition: form-data; name="worker.mjs"; '
                    'filename="worker.mjs"\r\n'
                    "Content-Type: application/javascript+module\r\n"
                    "\r\n"
                ).encode("utf-8") + module + f"\r\n--{boundary}--\r\n".encode("utf-8")
                super().__init__(body)
                self.headers = {"Content-Type": content_type}

        with (
            mock.patch.object(
                edge, "request_json",
                return_value={
                    "success": True,
                    "result": [{"id": script}],
                    "result_info": {"total_pages": 1},
                },
            ),
            mock.patch.object(
                edge, "_provider_open", return_value=Readback(source)
            ),
        ):
            self.assertEqual(
                edge.inspect_worker_script("account", "secret", script, source),
                "identical",
            )
        with (
            mock.patch.object(
                edge, "request_json",
                return_value={
                    "success": True,
                    "result": [{"id": script}],
                    "result_info": {"total_pages": 1},
                },
            ),
            mock.patch.object(
                edge, "_provider_open",
                return_value=Readback(b"tampered" + source[8:]),
            ),
        ):
            with self.assertRaisesRegex(
                edge.EdgeError, "WORKER_SCRIPT_NAME_COLLISION"
            ):
                edge.inspect_worker_script("account", "secret", script, source)

    def test_multipart_readback_without_worker_part_fails_closed(self) -> None:
        source = WORKER.read_bytes()
        script = edge.immutable_script_name(WORKER)
        boundary = "cafebabedeadbeefcafebabedeadbeef"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="metadata"\r\n'
            "Content-Type: application/json\r\n"
            "\r\n"
            '{"main_module": "worker.mjs"}\r\n'
            f"--{boundary}--\r\n"
        ).encode("utf-8")

        class Readback(io.BytesIO):
            headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}

        with (
            mock.patch.object(
                edge, "request_json",
                return_value={
                    "success": True,
                    "result": [{"id": script}],
                    "result_info": {"total_pages": 1},
                },
            ),
            mock.patch.object(
                edge, "_provider_open", return_value=Readback(body)
            ),
        ):
            with self.assertRaisesRegex(
                edge.EdgeError, "WORKER_SCRIPT_READBACK_UNPARSEABLE"
            ):
                edge.inspect_worker_script("account", "secret", script, source)

    def test_script_listing_rejects_missing_metadata(self) -> None:
        with mock.patch.object(
            edge, "request_json", return_value={"success": True, "result": []}
        ):
            with self.assertRaisesRegex(
                edge.EdgeError, "INVALID_WORKER_SCRIPT_PAGINATION"
            ):
                edge.inspect_worker_script("account", "secret", "script", b"source")

    def test_incomplete_script_listing_blocks_upload(self) -> None:
        with mock.patch.object(
            edge,
            "request_json",
            return_value={"success": True, "result": [],
                          "result_info": {"total_pages": 2}},
        ):
            with self.assertRaisesRegex(edge.EdgeError, "AMBIGUOUS_WORKER_SCRIPT"):
                edge.inspect_worker_script("account", "secret", "script", b"source")

    def test_new_script_upload_is_conditional_create_only(self) -> None:
        response = io.BytesIO(b'{"success":true,"result":{"id":"new"}}')
        with mock.patch.object(
            edge, "_provider_open", return_value=response
        ) as send:
            edge.upload_worker(
                "account", "secret", WORKER,
                script_name=edge.immutable_script_name(WORKER),
                create_only=True,
            )
        request = send.call_args.args[0]
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(request.get_header("If-none-match"), "*")

    def test_upload_rejects_non_object_result(self) -> None:
        response = io.BytesIO(b'{"success":true,"result":[]}')
        with mock.patch.object(
            edge, "_provider_open", return_value=response
        ):
            with self.assertRaisesRegex(edge.EdgeError, "WORKER_UPLOAD"):
                edge.upload_worker("account", "secret", WORKER)

    def test_route_drift_preflight_sends_no_post(self) -> None:
        script = edge.immutable_script_name(WORKER)
        plan = edge.route_plan(
            [], dns_is_proxied=True, script_name=script, allow_proxied_create=True
        )
        with (
            mock.patch.object(
                edge, "fetch_routes",
                return_value=[{"id": "raced", "pattern": edge.APEX_ROUTE,
                               "script": "foreign"}],
            ),
            mock.patch.object(edge, "request_json") as write,
        ):
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan(
                    "zone", "secret", plan, dry_run=False,
                    expected_routes=[], guard_live_create=True,
                )
        self.assertFalse(raised.exception.request_sent)
        self.assertIn("ROUTE_STATE_DRIFT_BEFORE_WRITE", str(raised.exception))
        write.assert_not_called()

    def test_live_route_postcondition_requires_exact_script_owner(self) -> None:
        script = edge.immutable_script_name(WORKER)
        plan = edge.route_plan(
            [], dns_is_proxied=True, script_name=script, allow_proxied_create=True
        )
        matching = [
            {"id": str(index), "pattern": item["pattern"], "script": script}
            for index, item in enumerate(plan)
        ]
        with mock.patch.object(edge, "fetch_routes", return_value=matching):
            edge.verify_desired_routes("zone", "secret", plan)
        matching[1] = {**matching[1], "script": "foreign"}
        with mock.patch.object(edge, "fetch_routes", return_value=matching):
            with self.assertRaisesRegex(edge.EdgeError, "ROUTE_POSTCONDITION_FAILED"):
                edge.verify_desired_routes("zone", "secret", plan)

    def test_proxied_dry_run_plans_routes_without_provider_writes(self) -> None:
        records = [
            dns_record("apex", edge.ZONE_NAME, "CNAME", proxied=True),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=True),
        ]
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch(
                "sys.argv",
                [str(SCRIPT), "--report", str(Path(tmp) / "report.json"), "--dry-run"],
            ),
            mock.patch.object(
                edge,
                "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {"success": True, "result": [{
                        "id": "zone-id",
                        "name": edge.ZONE_NAME,
                        "status": "active",
                        "account": {"id": "account-id"},
                    }], "result_info": {"total_pages": 1}},
                ],
            ) as request,
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(edge, "fetch_routes", return_value=[]),
            mock.patch.object(edge, "inspect_worker_script", return_value="absent"),
            mock.patch.object(edge, "upload_worker") as upload,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 0)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "VALIDATED")
        self.assertFalse(report["dns_mutated"])
        self.assertEqual(report["worker_script_preflight"], "absent")
        self.assertEqual(
            [row["action"] for row in report["route_plan"]],
            ["create-apex-route", "create-www-route"],
        )
        self.assertTrue(all(call.args[0] == "GET" for call in request.call_args_list))
        upload.assert_not_called()

    def test_script_collision_blocks_without_provider_write(self) -> None:
        records = [
            dns_record("apex", edge.ZONE_NAME, "CNAME", proxied=True),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=True),
        ]
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch(
                "sys.argv", [str(SCRIPT), "--report", str(Path(tmp) / "report.json")]
            ),
            mock.patch.object(
                edge, "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {"success": True, "result": [{
                        "id": "zone-id",
                        "name": edge.ZONE_NAME,
                        "status": "active",
                        "account": {"id": "account-id"},
                    }], "result_info": {"total_pages": 1}},
                ],
            ) as request,
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(edge, "fetch_routes", return_value=[]),
            mock.patch.object(
                edge, "inspect_worker_script",
                side_effect=edge.EdgeError("WORKER_SCRIPT_NAME_COLLISION"),
            ),
            mock.patch.object(edge, "upload_worker") as upload,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("WORKER_SCRIPT_NAME_COLLISION", report["error"])
        self.assertTrue(all(call.args[0] == "GET" for call in request.call_args_list))
        upload.assert_not_called()

    def test_route_race_after_upload_reports_unknown_without_post(self) -> None:
        records = [
            dns_record("apex", edge.ZONE_NAME, "CNAME", proxied=True),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=True),
        ]
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch(
                "sys.argv", [str(SCRIPT), "--report", str(Path(tmp) / "report.json")]
            ),
            mock.patch.object(
                edge, "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {"success": True, "result": [{
                        "id": "zone-id",
                        "name": edge.ZONE_NAME,
                        "status": "active",
                        "account": {"id": "account-id"},
                    }], "result_info": {"total_pages": 1}},
                ],
            ) as request,
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(
                edge, "fetch_routes",
                side_effect=[
                    [], [], [],
                    [{"id": "raced", "pattern": edge.APEX_ROUTE,
                      "script": "foreign"}],
                ],
            ),
            mock.patch.object(
                edge, "inspect_worker_script", side_effect=["absent", "identical"]
            ),
            mock.patch.object(edge, "upload_worker") as upload,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertIn("ROUTE_STATE_DRIFT_BEFORE_WRITE", report["error"])
        self.assertFalse(report["dns_mutated"])
        self.assertTrue(all(call.args[0] == "GET" for call in request.call_args_list))
        upload.assert_called_once()

    def test_identical_script_retry_skips_upload_before_route_guard(self) -> None:
        records = [
            dns_record("apex", edge.ZONE_NAME, "CNAME", proxied=True),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=True),
        ]
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch(
                "sys.argv", [str(SCRIPT), "--report", str(Path(tmp) / "report.json")]
            ),
            mock.patch.object(
                edge, "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {"success": True, "result": [{
                        "id": "zone-id",
                        "name": edge.ZONE_NAME,
                        "status": "active",
                        "account": {"id": "account-id"},
                    }], "result_info": {"total_pages": 1}},
                ],
            ) as request,
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(
                edge, "fetch_routes",
                side_effect=[
                    [], [], [],
                    [{"id": "raced", "pattern": edge.APEX_ROUTE,
                      "script": "foreign"}],
                ],
            ),
            mock.patch.object(
                edge, "inspect_worker_script", return_value="identical"
            ) as inspect,
            mock.patch.object(edge, "upload_worker") as upload,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertEqual(report["worker_upload_outcome"], "skipped-identical")
        self.assertEqual(inspect.call_count, 2)
        upload.assert_not_called()
        self.assertTrue(all(call.args[0] == "GET" for call in request.call_args_list))

    def test_ambiguous_upload_ack_reports_unknown_without_route_post(self) -> None:
        records = [
            dns_record("apex", edge.ZONE_NAME, "CNAME", proxied=True),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=True),
        ]
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch(
                "sys.argv", [str(SCRIPT), "--report", str(Path(tmp) / "report.json")]
            ),
            mock.patch.object(
                edge, "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {"success": True, "result": [{
                        "id": "zone-id",
                        "name": edge.ZONE_NAME,
                        "status": "active",
                        "account": {"id": "account-id"},
                    }], "result_info": {"total_pages": 1}},
                ],
            ) as request,
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(edge, "fetch_routes", return_value=[]),
            mock.patch.object(edge, "inspect_worker_script", return_value="absent"),
            mock.patch.object(
                edge, "upload_worker",
                side_effect=edge.EdgeError("WORKER_UPLOAD_ACK_LOST"),
            ) as upload,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertEqual(report["worker_upload_outcome"], "UNKNOWN")
        self.assertFalse(report["dns_mutated"])
        upload.assert_called_once()
        self.assertTrue(all(call.args[0] == "GET" for call in request.call_args_list))

    def test_lost_route_ack_never_rolls_back_a_matching_unowned_route(self) -> None:
        script = edge.immutable_script_name(WORKER)
        records = [
            dns_record("apex", edge.ZONE_NAME, "CNAME", proxied=True),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=True),
        ]
        apex = {"id": "apex-new", "pattern": edge.APEX_ROUTE, "script": script}
        same_script_www = {
            "id": "not-our-www", "pattern": edge.WWW_ROUTE, "script": script
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch(
                "sys.argv", [str(SCRIPT), "--report", str(Path(tmp) / "report.json")]
            ),
            mock.patch.object(
                edge, "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {"success": True, "result": [{
                        "id": "zone-id",
                        "name": edge.ZONE_NAME,
                        "status": "active",
                        "account": {"id": "account-id"},
                    }], "result_info": {"total_pages": 1}},
                    {"success": True, "result": apex},
                    edge.EdgeError("SECOND_POST_ACK_LOST"),
                    {"success": True, "result": {}},
                ],
            ) as request,
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(
                edge, "fetch_routes",
                side_effect=[
                    [], [], [], [], [apex], [apex],
                    [apex, same_script_www], [same_script_www],
                ],
            ),
            mock.patch.object(
                edge, "inspect_worker_script", side_effect=["absent", "identical"]
            ),
            mock.patch.object(edge, "upload_worker"),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertTrue(report["route_write_request_sent"])
        self.assertEqual(report["route_attempted"]["pattern"], edge.WWW_ROUTE)
        self.assertEqual(report["route_rollback"][0]["state"], "restored-absent")
        self.assertEqual(
            report["route_rollback_limitation"], edge.ROUTE_ROLLBACK_LIMITATION
        )
        deletes = [call for call in request.call_args_list if call.args[0] == "DELETE"]
        self.assertEqual(len(deletes), 1)
        self.assertTrue(deletes[0].args[1].endswith("/apex-new"))

    def test_failed_proxied_public_proof_rolls_back_only_new_routes(self) -> None:
        script = edge.immutable_script_name(WORKER)
        records = [
            dns_record("apex", edge.ZONE_NAME, "CNAME", proxied=True),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=True),
        ]
        apex = {"id": "apex-route", "pattern": edge.APEX_ROUTE, "script": script}
        www = {"id": "www-route", "pattern": edge.WWW_ROUTE, "script": script}
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch(
                "sys.argv", [str(SCRIPT), "--report", str(Path(tmp) / "report.json")]
            ),
            mock.patch.object(
                edge, "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {"success": True, "result": [{
                        "id": "zone-id",
                        "name": edge.ZONE_NAME,
                        "status": "active",
                        "account": {"id": "account-id"},
                    }], "result_info": {"total_pages": 1}},
                    {"success": True, "result": apex},
                    {"success": True, "result": www},
                    {"success": True, "result": {"id": "www-route"}},
                    {"success": True, "result": {"id": "apex-route"}},
                ],
            ) as request,
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(
                edge, "fetch_routes",
                side_effect=[
                    [], [], [], [], [apex], [apex], [apex, www],
                    [apex, www], [apex], [apex], [], [],
                ],
            ),
            mock.patch.object(
                edge, "inspect_worker_script", side_effect=["absent", "identical"]
            ),
            mock.patch.object(edge, "upload_worker") as upload,
            mock.patch.object(
                edge, "public_probe", side_effect=edge.EdgeError("PUBLIC_PROBE_FAILED")
            ),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "ROLLED_BACK")
        self.assertFalse(report["dns_mutated"])
        self.assertEqual(
            [row["state"] for row in report["route_rollback"]],
            ["restored-absent", "restored-absent"],
        )
        self.assertEqual(
            report["route_rollback_limitation"], edge.ROUTE_ROLLBACK_LIMITATION
        )
        self.assertEqual(request.call_args_list[-2].args[0], "DELETE")
        self.assertEqual(request.call_args_list[-1].args[0], "DELETE")
        self.assertTrue(all("dns_records" not in call.args[1] for call in request.call_args_list))
        upload.assert_called_once()
        self.assertTrue(upload.call_args.kwargs["create_only"])

    def test_known_legacy_routes_are_reconciled_deterministically_when_dns_only(self) -> None:
        current = [
            {
                "id": "legacy-root",
                "pattern": edge.LEGACY_APEX_ROOT_ROUTE,
                "script": edge.RETIRED_ROOT_SCRIPT,
            },
            {
                "id": "apex-wildcard",
                "pattern": edge.APEX_ROUTE,
                "script": edge.RETIRED_ROOT_SCRIPT,
            },
            {
                "id": "www-wildcard",
                "pattern": edge.WWW_ROUTE,
                "script": edge.RETIRED_WWW_SCRIPT,
            },
        ]
        plan = edge.route_plan(current, dns_is_proxied=False)
        self.assertEqual(
            [item["action"] for item in plan],
            [
                "delete-known-legacy-apex-root",
                "update-apex-route",
                "update-www-route",
            ],
        )
        self.assertTrue(
            all(item["script"] in edge.KNOWN_SCRIPT_NAMES for item in plan)
        )
        with self.assertRaisesRegex(edge.EdgeError, "LIVE_ROUTE_MUTATION_BLOCKED"):
            edge.route_plan(current, dns_is_proxied=True)

    def test_foreign_route_ownership_fails_closed(self) -> None:
        for pattern, marker in (
            (edge.LEGACY_APEX_ROOT_ROUTE, "LEGACY_APEX_ROUTE_CONFLICT"),
            (edge.APEX_ROUTE, "APEX_ROUTE_CONFLICT"),
            (edge.WWW_ROUTE, "WWW_ROUTE_CONFLICT"),
        ):
            with self.subTest(pattern=pattern):
                with self.assertRaisesRegex(edge.EdgeError, marker):
                    edge.route_plan(
                        [{"id": "foreign", "pattern": pattern, "script": "foreign"}],
                        dns_is_proxied=False,
                    )

    def test_duplicate_route_pattern_fails_closed(self) -> None:
        with self.assertRaisesRegex(edge.EdgeError, "DUPLICATE_ROUTE_PATTERN"):
            edge.route_plan(
                [
                    {
                        "id": "one",
                        "pattern": edge.APEX_ROUTE,
                        "script": edge.SCRIPT_NAME,
                    },
                    {
                        "id": "two",
                        "pattern": edge.APEX_ROUTE,
                        "script": edge.SCRIPT_NAME,
                    },
                ],
                dns_is_proxied=False,
            )

    def test_route_application_uses_exact_patterns_and_ids(self) -> None:
        plan = [
            {
                "action": "delete-known-legacy-apex-root",
                "pattern": edge.LEGACY_APEX_ROOT_ROUTE,
                "route_id": "legacy-root",
                "script": edge.RETIRED_ROOT_SCRIPT,
            },
            {
                "action": "create-apex-route",
                "pattern": edge.APEX_ROUTE,
                "script": edge.SCRIPT_NAME,
            },
            {
                "action": "update-www-route",
                "pattern": edge.WWW_ROUTE,
                "route_id": "www-route",
                "from_script": edge.RETIRED_WWW_SCRIPT,
                "script": edge.SCRIPT_NAME,
            },
        ]
        with mock.patch.object(
            edge,
            "request_json",
            side_effect=[
                {"success": True, "result": {"id": "legacy-root"}},
                {
                    "success": True,
                    "result": {"id": "apex-created", "script": edge.SCRIPT_NAME},
                },
                {
                    "success": True,
                    "result": {"id": "www-route", "script": edge.SCRIPT_NAME},
                },
            ],
        ) as request, mock.patch.object(
            edge,
            "fetch_routes",
            side_effect=[
                [],
                [{
                    "id": "apex-created",
                    "pattern": edge.APEX_ROUTE,
                    "script": edge.SCRIPT_NAME,
                }],
                [{
                    "id": "www-route",
                    "pattern": edge.WWW_ROUTE,
                    "script": edge.SCRIPT_NAME,
                }],
            ],
        ) as routes:
            results = edge.apply_route_plan(
                "zone",
                "secret",
                plan,
                dry_run=False,
            )
        self.assertEqual(routes.call_count, 3)
        self.assertEqual(
            [row["state"] for row in results],
            ["deleted", "created", "updated"],
        )
        self.assertEqual(request.call_count, 3)
        self.assertEqual(
            request.call_args_list[1],
            mock.call(
                "POST",
                "/zones/zone/workers/routes",
                bearer="secret",
                payload={"pattern": edge.APEX_ROUTE, "script": edge.SCRIPT_NAME},
            ),
        )
        self.assertEqual(
            request.call_args_list[2],
            mock.call(
                "PUT",
                "/zones/zone/workers/routes/www-route",
                bearer="secret",
                payload={"pattern": edge.WWW_ROUTE, "script": edge.SCRIPT_NAME},
            ),
        )

    def test_dns_plan_selects_only_exact_existing_web_records(self) -> None:
        current = [
            dns_record("apex-a", edge.ZONE_NAME, "A", proxied=False),
            dns_record("apex-aaaa", edge.ZONE_NAME, "AAAA", proxied=False),
            dns_record("www-cname", f"www.{edge.ZONE_NAME}", "CNAME", proxied=False),
            {
                "id": "apex-txt",
                "name": edge.ZONE_NAME,
                "type": "TXT",
                "content": "ownership-proof",
                "proxied": False,
                "proxiable": False,
            },
            dns_record("other", f"api.{edge.ZONE_NAME}", "A", proxied=False),
        ]
        plan, initially_proxied = edge.dns_proxy_plan(current)
        self.assertFalse(initially_proxied)
        self.assertEqual(
            [(item["record_id"], item["action"]) for item in plan],
            [
                ("apex-a", "enable-proxy"),
                ("apex-aaaa", "enable-proxy"),
                ("www-cname", "enable-proxy"),
            ],
        )

    def test_dns_plan_allows_uniform_already_proxied_noop(self) -> None:
        plan, initially_proxied = edge.dns_proxy_plan(
            [
                dns_record("apex", edge.ZONE_NAME, "A", proxied=True),
                dns_record(
                    "www",
                    f"www.{edge.ZONE_NAME}",
                    "CNAME",
                    proxied=True,
                ),
            ]
        )
        self.assertTrue(initially_proxied)
        self.assertEqual(
            [item["action"] for item in plan],
            ["verify-proxied", "verify-proxied"],
        )

    def test_dns_plan_missing_nonproxiable_mixed_and_ambiguous_fail_closed(self) -> None:
        with self.assertRaisesRegex(edge.EdgeError, "MISSING_WEB_DNS_RECORD"):
            edge.dns_proxy_plan(
                [dns_record("apex", edge.ZONE_NAME, "A", proxied=False)]
            )

        with self.assertRaisesRegex(edge.EdgeError, "NON_PROXIABLE_WEB_DNS_RECORD"):
            edge.dns_proxy_plan(
                [
                    dns_record(
                        "apex",
                        edge.ZONE_NAME,
                        "A",
                        proxied=False,
                        proxiable=False,
                    ),
                    dns_record(
                        "www",
                        f"www.{edge.ZONE_NAME}",
                        "CNAME",
                        proxied=False,
                    ),
                ]
            )

        with self.assertRaisesRegex(edge.EdgeError, "MIXED_DNS_PROXY_STATE"):
            edge.dns_proxy_plan(
                [
                    dns_record("apex", edge.ZONE_NAME, "A", proxied=True),
                    dns_record(
                        "www",
                        f"www.{edge.ZONE_NAME}",
                        "CNAME",
                        proxied=False,
                    ),
                ]
            )

        with self.assertRaisesRegex(edge.EdgeError, "AMBIGUOUS_WEB_DNS_RECORDS"):
            edge.dns_proxy_plan(
                [
                    dns_record("apex-a", edge.ZONE_NAME, "A", proxied=False),
                    dns_record(
                        "apex-cname",
                        edge.ZONE_NAME,
                        "CNAME",
                        proxied=False,
                    ),
                    dns_record(
                        "www",
                        f"www.{edge.ZONE_NAME}",
                        "CNAME",
                        proxied=False,
                    ),
                ]
            )

    def test_dns_mutation_rejects_unsafe_ids(self) -> None:
        item = {
            "action": "enable-proxy",
            "record_id": "dns/1?x#",
            "host": edge.ZONE_NAME,
            "type": "A",
            "prior_proxied": False,
        }
        with mock.patch.object(edge, "request_json") as send:
            with self.assertRaises(edge.DnsMutationError) as raised:
                edge.apply_dns_proxy_plan(
                    "zone/1?x#", "secret", [item], dry_run=False
                )
        self.assertFalse(raised.exception.request_sent)
        send.assert_not_called()

    def test_surrogate_dns_id_rolls_back_confirmed_prior_write(self) -> None:
        first = {
            "action": "enable-proxy",
            "record_id": "apex",
            "host": edge.ZONE_NAME,
            "type": "A",
            "prior_proxied": False,
        }
        second = {
            **first,
            "record_id": "\ud800",
            "host": f"www.{edge.ZONE_NAME}",
            "type": "CNAME",
        }
        responses = [
            {
                "success": True,
                "result": {
                    "id": "apex",
                    "name": edge.ZONE_NAME,
                    "type": "A",
                    "proxied": True,
                },
            },
            {
                "success": True,
                "result": {
                    "id": "apex",
                    "name": edge.ZONE_NAME,
                    "type": "A",
                    "proxied": False,
                },
            },
        ]
        with mock.patch.object(
            edge, "request_json", side_effect=responses
        ) as send:
            with self.assertRaises(edge.DnsMutationError) as raised:
                edge.apply_dns_proxy_plan(
                    "zone", "secret", [first, second], dry_run=False
                )
        self.assertEqual(
            [item["state"] for item in raised.exception.results], ["enabled"]
        )
        self.assertEqual(
            [item["state"] for item in raised.exception.rollback],
            ["restored-dns-only"],
        )
        self.assertFalse(raised.exception.request_sent)
        self.assertTrue(raised.exception.uncertain)
        self.assertEqual(send.call_count, 2)
        self.assertTrue(
            all(call.args[1].endswith("/apex") for call in send.call_args_list)
        )

    def test_dns_application_patches_only_the_proxy_flag(self) -> None:
        plan, _ = edge.dns_proxy_plan(
            [
                dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
                dns_record(
                    "www",
                    f"www.{edge.ZONE_NAME}",
                    "CNAME",
                    proxied=False,
                ),
            ]
        )
        with mock.patch.object(
            edge,
            "request_json",
            side_effect=[
                {
                    "success": True,
                    "result": {
                        "id": "apex",
                        "name": edge.ZONE_NAME,
                        "type": "A",
                        "proxied": True,
                    },
                },
                {
                    "success": True,
                    "result": {
                        "id": "www",
                        "name": f"www.{edge.ZONE_NAME}",
                        "type": "CNAME",
                        "proxied": True,
                    },
                },
            ],
        ) as request:
            results = edge.apply_dns_proxy_plan(
                "zone",
                "secret",
                plan,
                dry_run=False,
            )
        self.assertEqual([item["state"] for item in results], ["enabled", "enabled"])
        self.assertEqual(
            request.call_args_list[0],
            mock.call(
                "PATCH",
                "/zones/zone/dns_records/apex",
                bearer="secret",
                payload={"proxied": True},
            ),
        )
        self.assertEqual(
            request.call_args_list[1],
            mock.call(
                "PATCH",
                "/zones/zone/dns_records/www",
                bearer="secret",
                payload={"proxied": True},
            ),
        )

    def test_partial_dns_activation_rolls_back_completed_records(self) -> None:
        plan, _ = edge.dns_proxy_plan(
            [
                dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
                dns_record(
                    "www",
                    f"www.{edge.ZONE_NAME}",
                    "CNAME",
                    proxied=False,
                ),
            ]
        )
        with mock.patch.object(
            edge,
            "request_json",
            side_effect=[
                {
                    "success": True,
                    "result": {
                        "id": "apex",
                        "name": edge.ZONE_NAME,
                        "type": "A",
                        "proxied": True,
                    },
                },
                edge.EdgeError("provider rejected www"),
                {
                    "success": True,
                    "result": {
                        "id": "apex",
                        "name": edge.ZONE_NAME,
                        "type": "A",
                        "proxied": False,
                    },
                },
            ],
        ) as request:
            with self.assertRaises(edge.DnsMutationError) as raised:
                edge.apply_dns_proxy_plan(
                    "zone",
                    "secret",
                    plan,
                    dry_run=False,
                )
        self.assertEqual(
            [item["state"] for item in raised.exception.results],
            ["enabled"],
        )
        self.assertEqual(
            [item["state"] for item in raised.exception.rollback],
            ["restored-dns-only"],
        )
        self.assertEqual(
            request.call_args_list[-1],
            mock.call(
                "PATCH",
                "/zones/zone/dns_records/apex",
                bearer="secret",
                payload={"proxied": False},
            ),
        )

    def test_dns_identity_drift_leaves_attempted_record_unknown(self) -> None:
        plan, _ = edge.dns_proxy_plan(
            [
                dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
                dns_record(
                    "www",
                    f"www.{edge.ZONE_NAME}",
                    "CNAME",
                    proxied=False,
                ),
            ]
        )
        with mock.patch.object(
            edge,
            "request_json",
            side_effect=[
                {
                    "success": True,
                    "result": {
                        "id": "apex",
                        "name": "wrong.example",
                        "type": "A",
                        "proxied": True,
                    },
                },
                {
                    "success": True,
                    "result": {
                        "id": "apex",
                        "name": edge.ZONE_NAME,
                        "type": "A",
                        "proxied": False,
                    },
                },
            ],
        ):
            with self.assertRaises(edge.DnsMutationError) as raised:
                with mock.patch.object(
                    edge,
                    "fetch_dns_records",
                    return_value=[
                        dns_record(
                            "apex", edge.ZONE_NAME, "A", proxied=True
                        ),
                        dns_record(
                            "www",
                            f"www.{edge.ZONE_NAME}",
                            "CNAME",
                            proxied=False,
                        ),
                    ],
                ):
                    edge.apply_dns_proxy_plan(
                        "zone",
                        "secret",
                        plan,
                        dry_run=False,
                    )
        self.assertIn("DNS_RECORD_IDENTITY_DRIFT", str(raised.exception))
        self.assertEqual(raised.exception.results, [])
        self.assertEqual(raised.exception.rollback, [])
        self.assertTrue(raised.exception.uncertain)

    def test_fetch_dns_records_queries_only_exact_hosts(self) -> None:
        with mock.patch.object(
            edge,
            "request_json",
            side_effect=[
                {
                    "success": True,
                    "result": [
                        dns_record("apex", edge.ZONE_NAME, "A", proxied=False)
                    ],
                    "result_info": {"total_pages": 1},
                },
                {
                    "success": True,
                    "result": [
                        dns_record(
                            "www",
                            f"www.{edge.ZONE_NAME}",
                            "CNAME",
                            proxied=False,
                        )
                    ],
                    "result_info": {"total_pages": 1},
                },
            ],
        ) as request:
            records = edge.fetch_dns_records("zone", "secret")
        self.assertEqual([row["id"] for row in records], ["apex", "www"])
        self.assertEqual(request.call_count, 2)
        for call, host in zip(request.call_args_list, edge.WEB_HOSTS, strict=True):
            self.assertEqual(call.args[0], "GET")
            self.assertIn(
                f"name={host.replace('.', '%2E')}",
                call.args[1].replace(".", "%2E"),
            )
            self.assertEqual(call.kwargs["bearer"], "secret")

    def test_dns_listing_rejects_malformed_rows(self) -> None:
        response = {
            "success": True,
            "result": [{}],
            "result_info": {"total_pages": 1},
        }
        with mock.patch.object(edge, "request_json", return_value=response):
            with self.assertRaisesRegex(edge.EdgeError, "INVALID_DNS_RESULT"):
                edge.fetch_dns_records("zone", "secret")

    def test_failed_public_proof_restores_dns_and_records_rolled_back_status(self) -> None:
        dns_actions, _ = edge.dns_proxy_plan(
            [
                dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
                dns_record(
                    "www",
                    f"www.{edge.ZONE_NAME}",
                    "CNAME",
                    proxied=False,
                ),
            ]
        )
        dns_results = [
            {**item, "state": "enabled"} for item in dns_actions
        ]
        rollback = [
            {**item, "state": "restored-dns-only"}
            for item in reversed(dns_results)
        ]
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ,
                {"CLOUDFLARE_API_TOKEN": "secret"},
                clear=True,
            ),
            mock.patch(
                "sys.argv",
                [str(SCRIPT), "--report", str(Path(tmp) / "report.json")],
            ),
            mock.patch.object(
                edge,
                "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {
                        "success": True,
                        "result": [
                            {
                                "id": "zone-id",
                                "name": edge.ZONE_NAME,
                                "status": "active",
                                "account": {"id": "account-id"},
                            }
                        ],
                        "result_info": {"total_pages": 1},
                    },
                    {
                        "success": True,
                        "result": [],
                        "result_info": {"total_pages": 1},
                    },
                ],
            ),
            mock.patch.object(
                edge,
                "fetch_dns_records",
                return_value=[
                    dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
                    dns_record(
                        "www",
                        f"www.{edge.ZONE_NAME}",
                        "CNAME",
                        proxied=False,
                    ),
                ],
            ),
            mock.patch.object(edge, "inspect_worker_script", return_value="identical"),
            mock.patch.object(edge, "upload_worker"),
            mock.patch.object(
                edge,
                "apply_route_plan",
                return_value=[
                    {
                        "action": "create-apex-route",
                        "pattern": edge.APEX_ROUTE,
                        "script": edge.SCRIPT_NAME,
                        "state": "created",
                    },
                    {
                        "action": "create-www-route",
                        "pattern": edge.WWW_ROUTE,
                        "script": edge.SCRIPT_NAME,
                        "state": "created",
                    },
                ],
            ),
            mock.patch.object(
                edge,
                "apply_dns_proxy_plan",
                return_value=dns_results,
            ),
            mock.patch.object(
                edge,
                "public_probe",
                side_effect=edge.EdgeError("PUBLIC_PROBE_FAILED"),
            ),
            mock.patch.object(
                edge,
                "rollback_dns_proxy_plan",
                return_value=rollback,
            ) as rollback_call,
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads(
                (Path(tmp) / "report.json").read_text(encoding="utf-8")
            )
        rollback_call.assert_called_once()
        self.assertEqual(report["status"], "ROLLED_BACK")
        self.assertTrue(report["dns_mutated"])
        self.assertTrue(report["dns_rollback_succeeded"])
        self.assertNotIn("secret", json.dumps(report))

    def test_public_provider_receipt_hides_full_ids_and_dns_content(self) -> None:
        public = edge._public_provider_item(
            {
                "action": "enable-proxy",
                "record_id": "0123456789abcdef",
                "host": edge.ZONE_NAME,
                "type": "A",
                "prior_proxied": False,
                "content": "192.0.2.10",
                "state": "enabled",
            }
        )
        self.assertEqual(public["provider_id_suffix"], "abcdef")
        self.assertNotIn("record_id", public)
        self.assertNotIn("content", public)

    def test_dry_run_never_calls_provider_mutation(self) -> None:
        route_actions = edge.route_plan([], dns_is_proxied=False)
        dns_actions, _ = edge.dns_proxy_plan(
            [
                dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
                dns_record(
                    "www",
                    f"www.{edge.ZONE_NAME}",
                    "CNAME",
                    proxied=False,
                ),
            ]
        )
        with mock.patch.object(edge, "request_json") as request:
            route_results = edge.apply_route_plan(
                "zone",
                "secret",
                route_actions,
                dry_run=True,
            )
            dns_results = edge.apply_dns_proxy_plan(
                "zone",
                "secret",
                dns_actions,
                dry_run=True,
            )
        request.assert_not_called()
        self.assertEqual(
            [row["state"] for row in route_results],
            ["would-apply", "would-apply"],
        )
        self.assertEqual(
            [row["state"] for row in dns_results],
            ["would-enable-proxy", "would-enable-proxy"],
        )

    def test_missing_token_is_unavailable_and_never_recorded(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch(
                "sys.argv",
                [str(SCRIPT), "--report", str(Path(tmp) / "report.json")],
            ),
        ):
            self.assertEqual(edge.main(), 2)
            report = json.loads(
                (Path(tmp) / "report.json").read_text(encoding="utf-8")
            )
        self.assertEqual(report["status"], "UNAVAILABLE")
        self.assertEqual(report["schema"], "szl.cloudflare-product-edge/v4")
        self.assertFalse(report["token_recorded"])
        self.assertFalse(report["dns_mutated"])
        self.assertNotIn("Bearer", json.dumps(report))

    def test_error_text_is_bounded_single_line_and_redacts_token(self) -> None:
        secret = "cf_sensitive_value"
        rendered = edge._safe_error(
            RuntimeError(f"first\nsecond {secret} " + ("x" * 5000)),
            secret,
        )
        self.assertNotIn(secret, rendered)
        self.assertIn("<redacted>", rendered)
        self.assertNotIn("\n", rendered)
        self.assertLessEqual(len(rendered), 4000)

    def test_observation_records_bounded_header_evidence(self) -> None:
        headers = Message()
        headers["Link"] = edge.ROOT_CANONICAL_LINK
        headers["Link"] = (
            '<https://huggingface.co/spaces/SZLHOLDINGS/a11oy>; '
            'rel="canonical"'
        )
        headers["X-Proxied-Host"] = "http://10.0.0.8"
        headers["Traceparent"] = "private-origin-value"
        headers["Access-Control-Expose-Headers"] = "*"
        headers["X-SZL-Edge"] = edge.EDGE_MARKER

        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"ok"
        response.status = 200
        response.headers = headers
        response.geturl.return_value = "https://a-11-oy.com/"
        opener = mock.Mock()
        opener.open.return_value = response

        with mock.patch.object(
            edge.urllib.request, "build_opener", return_value=opener
        ):
            observed = edge._observation(
                "https://a-11-oy.com/",
                method="OPTIONS",
                request_headers={
                    "Origin": edge.CORS_PROBE_ORIGIN,
                    "Access-Control-Request-Method": "GET",
                },
            )

        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "OPTIONS")
        self.assertEqual(
            request.get_header("Origin"), edge.CORS_PROBE_ORIGIN
        )
        self.assertEqual(
            observed["canonical_links"],
            [
                edge.ROOT_CANONICAL_LINK,
                (
                    '<https://huggingface.co/spaces/SZLHOLDINGS/a11oy>; '
                    'rel="canonical"'
                ),
            ],
        )
        self.assertEqual(
            observed["blocked_response_headers"],
            ["traceparent", "x-proxied-host"],
        )
        self.assertEqual(
            observed["cors_response_headers"],
            ["access-control-expose-headers"],
        )
        public = edge._public_summary(observed)
        self.assertNotIn("body", public)
        self.assertNotIn("canonical_links", public)
        self.assertEqual(public["canonical_link_count"], 2)
        self.assertNotIn("huggingface.co", json.dumps(public))
        self.assertNotIn("private-origin-value", json.dumps(public))

    def test_public_probe_requires_clean_root_and_health_cors(self) -> None:
        observations = clean_public_probe_observations()
        with mock.patch.object(edge, "_observation", side_effect=observations):
            result = edge.public_probe(attempts=1)
        self.assertTrue(result["root_header_policy_verified"])
        self.assertEqual(result["root"]["canonical_link_count"], 1)
        self.assertNotIn("canonical_links", result["root"])
        self.assertTrue(result["root_verified"])
        self.assertTrue(result["honest_verified"])
        self.assertTrue(result["health_cors_verified"])
        self.assertTrue(result["www_verified"])
        self.assertTrue(result["spectral_verified"])
        self.assertTrue(result["controller_verified"])
        self.assertNotIn("body", result["root"])
        self.assertNotIn("body", result["honest"])
        self.assertNotIn("body", result["health"])
        self.assertNotIn("body", result["spectral"])

    def test_public_probe_rejects_followed_foreign_redirects(self) -> None:
        for index in range(6):
            with self.subTest(index=index):
                observations = clean_public_probe_observations()
                observations[index]["final_url"] = "https://foreign.invalid/"
                with (
                    mock.patch.object(
                        edge, "_observation", side_effect=observations
                    ) as observe,
                    mock.patch.object(edge.time, "sleep"),
                ):
                    with self.assertRaisesRegex(edge.EdgeError, "PUBLIC_PROBE_FAILED"):
                        edge.public_probe(attempts=1)
                self.assertTrue(
                    all(
                        call.kwargs.get("follow_redirects") is False
                        for call in observe.call_args_list
                    )
                )

    def test_public_probe_pins_scheme_and_path_in_redirect_targets(self) -> None:
        # The origin check must not be satisfiable by hostname-only matching:
        # a same-origin wrong-path or a same-host wrong-scheme final URL
        # fails independently, pinning each comparison.
        for index in range(6):
            for label, mutated in (
                (
                    "wrong-path",
                    lambda parts: parts._replace(path="/wrong-path"),
                ),
                ("wrong-scheme", lambda parts: parts._replace(scheme="http")),
            ):
                with self.subTest(index=index, check=label):
                    observations = clean_public_probe_observations()
                    parts = urllib.parse.urlsplit(
                        str(observations[index]["final_url"])
                    )
                    observations[index]["final_url"] = mutated(parts).geturl()
                    with (
                        mock.patch.object(
                            edge, "_observation", side_effect=observations
                        ),
                        mock.patch.object(edge.time, "sleep"),
                    ):
                        with self.assertRaisesRegex(
                            edge.EdgeError, "PUBLIC_PROBE_FAILED"
                        ):
                            edge.public_probe(attempts=1)

    def test_public_probe_accepts_expected_foreign_honest_without_edge_marker(self) -> None:
        # /api/a11oy/v1/* is expected foreign territory (revenue-tracker
        # precedence): the direct honest probe proves the served contract
        # without the marker; the edge-mediated contract stays verified via
        # /controller, which still requires the marker.
        observations = clean_public_probe_observations()
        observations[2].pop("edge")
        with mock.patch.object(edge, "_observation", side_effect=observations):
            result = edge.public_probe(attempts=1)
        self.assertTrue(result["honest_verified"])
        self.assertTrue(result["controller_verified"])
        self.assertNotIn("edge", result["honest"])

        # A foreign owner serving the wrong contract still fails closed.
        broken = clean_public_probe_observations()
        broken[2]["body"] = json.dumps({"organ": "a11oy", "locked_formula_count": 7})
        with (
            mock.patch.object(edge, "_observation", side_effect=broken),
            mock.patch.object(edge.time, "sleep"),
        ):
            with self.assertRaisesRegex(edge.EdgeError, "PUBLIC_PROBE_FAILED"):
                edge.public_probe(attempts=1)

    def test_public_probe_accepts_zone_level_www_redirect_with_exact_location(self) -> None:
        # A zone-level Bulk Redirect (runs before Worker routes) serves
        # www -> apex; the observable contract is the exact path-and-query-
        # preserving 301, without the worker marker.
        observations = clean_public_probe_observations()
        observations[0].pop("edge")
        observations[0]["content_type"] = "text/html; charset=UTF-8"
        with mock.patch.object(edge, "_observation", side_effect=observations):
            result = edge.public_probe(attempts=1)
        self.assertTrue(result["www_verified"])

        # A drifted redirect target still fails closed.
        drifted = clean_public_probe_observations()
        drifted[0]["location"] = "https://a-11-oy.com/"
        with (
            mock.patch.object(edge, "_observation", side_effect=drifted),
            mock.patch.object(edge.time, "sleep"),
        ):
            with self.assertRaisesRegex(edge.EdgeError, "PUBLIC_PROBE_FAILED"):
                edge.public_probe(attempts=1)

    def test_public_probe_rejects_missing_edge_marker(self) -> None:
        observations = clean_public_probe_observations()
        observations[1]["edge"] = None
        with (
            mock.patch.object(edge, "_observation", side_effect=observations),
            mock.patch.object(edge.time, "sleep"),
        ):
            with self.assertRaisesRegex(edge.EdgeError, "PUBLIC_PROBE_FAILED"):
                edge.public_probe(attempts=1)

    def test_public_probe_rejects_header_link_and_cors_regressions(self) -> None:
        regressions = {
            "root topology leak": lambda rows: rows[1].__setitem__(
                "blocked_response_headers", ["x-proxied-host"]
            ),
            "root duplicate canonical": lambda rows: (
                rows[1].__setitem__(
                    "canonical_links",
                    [
                        edge.ROOT_CANONICAL_LINK,
                        (
                            "<https://huggingface.co/spaces/SZLHOLDINGS/a11oy>;"
                            ' rel="canonical"'
                        ),
                    ],
                ),
                rows[1].__setitem__("canonical_link_count", 2),
            ),
            "root wildcard exposure": lambda rows: rows[1].__setitem__(
                "cors_response_headers", ["access-control-expose-headers"]
            ),
            "health reflected origin": lambda rows: rows[5].__setitem__(
                "cors_response_headers", ["access-control-allow-origin"]
            ),
            "health trace leak": lambda rows: rows[5].__setitem__(
                "blocked_response_headers", ["traceparent"]
            ),
        }
        for name, mutate in regressions.items():
            with self.subTest(name=name):
                observations = clean_public_probe_observations()
                mutate(observations)
                with (
                    mock.patch.object(
                        edge, "_observation", side_effect=observations
                    ),
                    mock.patch.object(edge.time, "sleep"),
                ):
                    with self.assertRaisesRegex(
                        edge.EdgeError, "PUBLIC_PROBE_FAILED"
                    ):
                        edge.public_probe(attempts=1)

    def test_worker_is_fixed_origin_and_never_redirects_apex_to_hf(self) -> None:
        text = WORKER.read_text(encoding="utf-8")
        self.assertIn(
            'const ORIGIN_HOST = "szlholdings-a11oy.hf.space"',
            text,
        )
        self.assertIn('const PRODUCT_HOST = "a-11-oy.com"', text)
        self.assertIn('const WWW_HOST = "www.a-11-oy.com"', text)
        self.assertIn("await fetchImpl(outgoing)", text)
        self.assertIn('request.method === "HEAD" ? null : response.body', text)
        self.assertIn("status: 301", text)
        self.assertIn("errorResponse(421", text)
        self.assertIn("status,", text)
        self.assertIn("origin_unavailable", text)
        self.assertNotIn("eval(", text)
        self.assertNotIn("new Function", text)
        self.assertNotIn("Response.redirect(upstream", text)


    def test_prior_generation_prefix_is_not_an_ownership_grant(self) -> None:
        target = edge.immutable_script_name(WORKER)
        for prior in (
            edge.PROXIED_SCRIPT_PREFIX + "foreign",
            edge.PROXIED_SCRIPT_PREFIX + "2dde88b4595bd0e1",
        ):
            with self.subTest(prior=prior):
                self.assertNotEqual(prior, target)
                routes = [
                    {"id": "apex", "pattern": edge.APEX_ROUTE, "script": prior},
                    {"id": "www", "pattern": edge.WWW_ROUTE, "script": prior},
                ]
                with self.assertRaisesRegex(
                    edge.EdgeError, "APEX_ROUTE_CONFLICT"
                ):
                    edge.route_plan(
                        routes,
                        dns_is_proxied=True,
                        script_name=target,
                        allow_proxied_create=True,
                    )

    def test_dns_only_prior_generation_is_not_downgraded(self) -> None:
        prior = edge.PROXIED_SCRIPT_PREFIX + "2dde88b4595bd0e1"
        routes = [
            {"id": "apex", "pattern": edge.APEX_ROUTE, "script": prior},
            {"id": "www", "pattern": edge.WWW_ROUTE, "script": prior},
        ]
        with self.assertRaisesRegex(edge.EdgeError, "ROUTE_CONFLICT"):
            edge.route_plan(
                routes,
                dns_is_proxied=False,
                script_name=edge.SCRIPT_NAME,
                allow_proxied_create=True,
            )

    def test_proxied_noop_preserves_unrelated_existing_route(self) -> None:
        target = edge.immutable_script_name(WORKER)
        routes = [
            {"id": "apex", "pattern": edge.APEX_ROUTE, "script": edge.SCRIPT_NAME},
            {"id": "www", "pattern": edge.WWW_ROUTE, "script": edge.SCRIPT_NAME},
            {
                "id": "other",
                "pattern": "other.a-11-oy.com/*",
                "script": "other-worker",
            },
        ]
        plan = edge.route_plan(
            routes,
            dns_is_proxied=True,
            script_name=target,
            allow_proxied_create=True,
        )
        self.assertEqual(
            [item["action"] for item in plan],
            ["verify-apex-route", "verify-www-route"],
        )

    def test_proxied_noop_rejects_unexpected_same_host_overlap(self) -> None:
        routes = [
            {"id": "apex", "pattern": edge.APEX_ROUTE, "script": edge.SCRIPT_NAME},
            {"id": "www", "pattern": edge.WWW_ROUTE, "script": edge.SCRIPT_NAME},
            {
                "id": "unlisted",
                "pattern": "a-11-oy.com/unlisted/*",
                "script": "foreign",
            },
        ]
        with self.assertRaisesRegex(edge.EdgeError, "OVERLAPPING_LIVE_ROUTE"):
            edge.route_plan(
                routes,
                dns_is_proxied=True,
                script_name=edge.immutable_script_name(WORKER),
                allow_proxied_create=True,
            )

    def test_route_host_parses_scheme_qualified_and_ambiguous_patterns(self) -> None:
        # Scheme-qualified patterns are untrusted provider input: the host
        # must parse after the scheme, and any form that cannot be classified
        # with certainty fails closed to None (treated as an overlap).
        self.assertEqual(
            edge._route_host("https://a-11-oy.com/unlisted/*"), "a-11-oy.com"
        )
        self.assertEqual(
            edge._route_host("HTTPS://WWW.a-11-oy.com/x"), "www.a-11-oy.com"
        )
        self.assertEqual(edge._route_host("a-11-oy.com/*"), "a-11-oy.com")
        self.assertEqual(edge._route_host("www.a-11-oy.com/."), "www.a-11-oy.com")
        self.assertIsNone(edge._route_host("https:/a-11-oy.com/x"))
        self.assertIsNone(edge._route_host("://a-11-oy.com/x"))
        self.assertIsNone(edge._route_host("a-11-oy.com:8443/x"))
        self.assertIsNone(edge._route_host("https:"))
        self.assertIsNone(edge._route_host("a-11-oy.com"))
        self.assertIsNone(edge._route_host("*"))

    def test_proxied_noop_rejects_scheme_qualified_same_host_overlap(self) -> None:
        # A scheme-qualified unlisted route on a desired host must not be
        # misparsed into a scheme "host" and silently classified unrelated
        # in a verify-only plan.
        routes = [
            {"id": "apex", "pattern": edge.APEX_ROUTE, "script": edge.SCRIPT_NAME},
            {"id": "www", "pattern": edge.WWW_ROUTE, "script": edge.SCRIPT_NAME},
            {
                "id": "unlisted",
                "pattern": "https://a-11-oy.com/unlisted/*",
                "script": "foreign",
            },
        ]
        with self.assertRaisesRegex(edge.EdgeError, "OVERLAPPING_LIVE_ROUTE"):
            edge.route_plan(
                routes,
                dns_is_proxied=True,
                script_name=edge.immutable_script_name(WORKER),
                allow_proxied_create=True,
            )

    def test_proxied_noop_rejects_ambiguous_route_forms_as_overlaps(self) -> None:
        for pattern in (
            "a-11-oy.com:8443/unlisted/*",
            "https:/a-11-oy.com/unlisted/*",
        ):
            with self.subTest(pattern=pattern):
                routes = [
                    {"id": "apex", "pattern": edge.APEX_ROUTE, "script": edge.SCRIPT_NAME},
                    {"id": "www", "pattern": edge.WWW_ROUTE, "script": edge.SCRIPT_NAME},
                    {"id": "odd", "pattern": pattern, "script": "foreign"},
                ]
                with self.assertRaisesRegex(edge.EdgeError, "OVERLAPPING_LIVE_ROUTE"):
                    edge.route_plan(
                        routes,
                        dns_is_proxied=True,
                        script_name=edge.immutable_script_name(WORKER),
                        allow_proxied_create=True,
                    )

    def test_scheme_qualified_other_host_route_stays_unrelated(self) -> None:
        # Correct classification cuts both ways: a scheme-qualified route on
        # a genuinely different host is unrelated and must not fail closed.
        routes = [
            {"id": "apex", "pattern": edge.APEX_ROUTE, "script": edge.SCRIPT_NAME},
            {"id": "www", "pattern": edge.WWW_ROUTE, "script": edge.SCRIPT_NAME},
            {
                "id": "other",
                "pattern": "https://other.example/thing/*",
                "script": "foreign",
            },
        ]
        plan = edge.route_plan(
            routes,
            dns_is_proxied=True,
            script_name=edge.immutable_script_name(WORKER),
            allow_proxied_create=True,
        )
        self.assertEqual(
            [item["action"] for item in plan],
            ["verify-apex-route", "verify-www-route"],
        )

    def test_proxied_plan_preserves_enumerated_foreign_routes(self) -> None:
        routes = [
            {"id": "apex", "pattern": edge.APEX_ROUTE, "script": edge.SCRIPT_NAME},
            {"id": "www", "pattern": edge.WWW_ROUTE, "script": edge.SCRIPT_NAME},
            {
                "id": "revenue",
                "pattern": "a-11-oy.com/api/a11oy/v1/*",
                "script": "szl-revenue-tracker",
            },
        ]
        plan = edge.route_plan(
            routes,
            dns_is_proxied=True,
            script_name=edge.SCRIPT_NAME,
            allow_proxied_create=True,
        )
        self.assertEqual(
            [item["action"] for item in plan],
            ["verify-apex-route", "verify-www-route"],
        )

    def test_create_ack_rejects_surrogate_route_id(self) -> None:
        plan = [
            {
                "action": "create-apex-route",
                "pattern": edge.APEX_ROUTE,
                "script": edge.SCRIPT_NAME,
            }
        ]
        response = {
            "success": True,
            "result": {"id": "\ud800", "script": edge.SCRIPT_NAME},
        }
        with (
            mock.patch.object(edge, "request_json", return_value=response) as send,
            mock.patch.object(edge, "fetch_routes") as routes,
        ):
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan("zone", "secret", plan, dry_run=False)
        self.assertTrue(raised.exception.request_sent)
        self.assertEqual(raised.exception.results[-1]["state"], "unknown")
        send.assert_called_once()
        routes.assert_not_called()

    def test_invalid_route_id_fails_before_request(self) -> None:
        item = {
            "action": "update-apex-route",
            "pattern": edge.APEX_ROUTE,
            "route_id": "\ud800",
            "from_script": edge.RETIRED_ROOT_SCRIPT,
            "script": edge.SCRIPT_NAME,
        }
        with mock.patch.object(edge, "request_json") as send:
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan("zone", "secret", [item], dry_run=False)
        self.assertFalse(raised.exception.request_sent)
        send.assert_not_called()

    def test_route_mutation_rejects_unsafe_ids(self) -> None:
        item = {
            "action": "update-apex-route",
            "pattern": edge.APEX_ROUTE,
            "route_id": "route/1?x#",
            "from_script": edge.RETIRED_ROOT_SCRIPT,
            "script": edge.SCRIPT_NAME,
        }
        with mock.patch.object(edge, "request_json") as send:
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan("zone/1?x#", "secret", [item], dry_run=False)
        self.assertFalse(raised.exception.request_sent)
        send.assert_not_called()

    def test_update_then_create_advances_expected_route_baseline(self) -> None:
        prior = edge.RETIRED_ROOT_SCRIPT
        target = edge.SCRIPT_NAME
        plan = [
            {
                "action": "update-apex-route",
                "pattern": edge.APEX_ROUTE,
                "route_id": "apex",
                "from_script": prior,
                "script": target,
            },
            {
                "action": "create-www-route",
                "pattern": edge.WWW_ROUTE,
                "script": target,
            },
        ]
        expected = [{"id": "apex", "pattern": edge.APEX_ROUTE, "script": prior}]
        observed = [{"id": "apex", "pattern": edge.APEX_ROUTE, "script": target}]

        def request(method: str, path: str, **kwargs: object) -> dict[str, object]:
            if method == "PUT":
                return {"success": True, "result": {"id": "apex", "script": target}}
            if method == "POST":
                observed.append(
                    {"id": "www", "pattern": edge.WWW_ROUTE, "script": target}
                )
                return {"success": True, "result": {"id": "www", "script": target}}
            raise AssertionError(method)

        with (
            mock.patch.object(edge, "fetch_routes", return_value=observed),
            mock.patch.object(edge, "request_json", side_effect=request) as send,
        ):
            results = edge.apply_route_plan(
                "zone",
                "secret",
                plan,
                dry_run=False,
                expected_routes=expected,
                guard_live_create=True,
            )
        self.assertEqual([row["state"] for row in results], ["updated", "created"])
        self.assertEqual([call.args[0] for call in send.call_args_list], ["PUT", "POST"])
        self.assertEqual(
            edge.route_snapshot(expected),
            edge.route_snapshot(
                [
                    {"id": "apex", "pattern": edge.APEX_ROUTE, "script": target},
                    {"id": "www", "pattern": edge.WWW_ROUTE, "script": target},
                ]
            ),
        )

    def test_lost_update_ack_is_attempted_and_not_silent_success(self) -> None:
        plan = [
            {
                "action": "update-apex-route",
                "pattern": edge.APEX_ROUTE,
                "route_id": "apex",
                "from_script": edge.RETIRED_ROOT_SCRIPT,
                "script": edge.SCRIPT_NAME,
            }
        ]
        with mock.patch.object(
            edge, "request_json", side_effect=edge.EdgeError("lost ack")
        ):
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan("zone", "secret", plan, dry_run=False)
        self.assertEqual(raised.exception.results, [])
        self.assertEqual(raised.exception.attempted["action"], "update-apex-route")
        self.assertTrue(raised.exception.request_sent)

    def test_prefix_only_foreign_owner_is_rejected(self) -> None:
        with self.assertRaisesRegex(edge.EdgeError, "OVERLAPPING_LIVE_ROUTE"):
            edge.route_plan(
                [
                    {
                        "id": "gateway",
                        "pattern": "a-11-oy.com/api/v2/*",
                        "script": "szl-a11oy-governed-inference-foreign",
                    }
                ],
                dns_is_proxied=True,
                script_name=edge.immutable_script_name(WORKER),
                allow_proxied_create=True,
            )

    def test_final_snapshot_rejects_concurrent_route_addition(self) -> None:
        plan = [
            {
                "action": "verify-apex-route",
                "pattern": edge.APEX_ROUTE,
                "script": edge.SCRIPT_NAME,
            },
            {
                "action": "verify-www-route",
                "pattern": edge.WWW_ROUTE,
                "script": edge.SCRIPT_NAME,
            },
        ]
        expected = [
            {"id": "apex", "pattern": edge.APEX_ROUTE, "script": edge.SCRIPT_NAME},
            {"id": "www", "pattern": edge.WWW_ROUTE, "script": edge.SCRIPT_NAME},
        ]
        observed = expected + [
            {
                "id": "new",
                "pattern": "other.a-11-oy.com/*",
                "script": "other-worker",
            }
        ]
        with mock.patch.object(edge, "fetch_routes", return_value=observed):
            with self.assertRaisesRegex(
                edge.EdgeError, "ROUTE_STATE_DRIFT_AFTER_CUTOVER"
            ):
                edge.verify_desired_routes(
                    "zone", "secret", plan, expected_routes=expected
                )
        # An unrelated route already in the baseline is not a drift event.
        with mock.patch.object(edge, "fetch_routes", return_value=observed):
            edge.verify_desired_routes(
                "zone", "secret", plan, expected_routes=observed
            )

    def test_guarded_update_requires_baseline_before_write(self) -> None:
        plan = [
            {
                "action": "update-apex-route",
                "pattern": edge.APEX_ROUTE,
                "route_id": "apex",
                "from_script": edge.RETIRED_ROOT_SCRIPT,
                "script": edge.SCRIPT_NAME,
            }
        ]
        with mock.patch.object(edge, "request_json") as send:
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan(
                    "zone",
                    "secret",
                    plan,
                    dry_run=False,
                    expected_routes=[],
                    guard_live_create=True,
                )
        self.assertFalse(raised.exception.request_sent)
        send.assert_not_called()

    def test_guarded_update_readback_mismatch_is_unknown(self) -> None:
        plan = [
            {
                "action": "update-apex-route",
                "pattern": edge.APEX_ROUTE,
                "route_id": "apex",
                "from_script": edge.RETIRED_ROOT_SCRIPT,
                "script": edge.SCRIPT_NAME,
            }
        ]
        expected = [
            {
                "id": "apex",
                "pattern": edge.APEX_ROUTE,
                "script": edge.RETIRED_ROOT_SCRIPT,
            }
        ]
        observed = [
            {"id": "apex", "pattern": edge.APEX_ROUTE, "script": "foreign"}
        ]
        with (
            mock.patch.object(
                edge,
                "request_json",
                return_value={
                    "success": True,
                    "result": {"id": "apex", "script": edge.SCRIPT_NAME},
                },
            ),
            mock.patch.object(edge, "fetch_routes", return_value=observed),
        ):
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan(
                    "zone",
                    "secret",
                    plan,
                    dry_run=False,
                    expected_routes=expected,
                    guard_live_create=True,
                )
        self.assertTrue(raised.exception.request_sent)
        self.assertEqual(raised.exception.results[-1]["state"], "unknown")

    def test_guarded_delete_readback_prevents_false_baseline(self) -> None:
        item = {
            "action": "delete-known-legacy-apex-root",
            "pattern": edge.LEGACY_APEX_ROOT_ROUTE,
            "route_id": "legacy",
            "script": edge.RETIRED_ROOT_SCRIPT,
        }
        expected = [
            {
                "id": "legacy",
                "pattern": edge.LEGACY_APEX_ROOT_ROUTE,
                "script": edge.RETIRED_ROOT_SCRIPT,
            }
        ]
        with (
            mock.patch.object(
                edge, "request_json", return_value={"success": True, "result": {}}
            ),
            mock.patch.object(edge, "fetch_routes", return_value=expected),
        ):
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan(
                    "zone",
                    "secret",
                    [item],
                    dry_run=False,
                    expected_routes=expected,
                    guard_live_create=True,
                )
        self.assertTrue(raised.exception.request_sent)
        self.assertEqual(raised.exception.results, [])
        self.assertEqual(len(expected), 1)

    def test_provider_open_installs_no_redirect_handler(self) -> None:
        request = edge.urllib.request.Request(
            "https://api.cloudflare.com/test",
            headers={"Authorization": "secret"},
        )
        opener = mock.Mock()
        with mock.patch.object(
            edge.urllib.request, "build_opener", return_value=opener
        ) as build:
            edge._provider_open(request, timeout=45)
        handlers = build.call_args.args
        self.assertTrue(
            any(isinstance(handler, edge.NoRedirect) for handler in handlers)
        )
        opener.open.assert_called_once_with(request, timeout=45)
        self.assertIsNone(
            edge.NoRedirect().redirect_request(
                request, None, 302, "Found", {}, "https://other.invalid/"
            )
        )

    def test_incomplete_provider_read_is_uncertain_edge_error(self) -> None:
        calls = {
            "request": lambda: edge.request_json("GET", "/test", bearer="secret"),
            "upload": lambda: edge.upload_worker("account", "secret", WORKER),
        }
        for name, call in calls.items():
            with self.subTest(name=name):
                with mock.patch.object(
                    edge, "_provider_open", return_value=IncompleteReadBytes()
                ):
                    with self.assertRaises(edge.EdgeError) as raised:
                        call()
                self.assertTrue(raised.exception.uncertain)

    def test_incomplete_script_readback_is_uncertain_edge_error(self) -> None:
        with (
            mock.patch.object(
                edge,
                "request_json",
                return_value={
                    "success": True,
                    "result": [{"id": "script"}],
                    "result_info": {"total_pages": 1},
                },
            ),
            mock.patch.object(
                edge, "_provider_open", return_value=IncompleteReadBytes()
            ),
        ):
            with self.assertRaises(edge.EdgeError) as raised:
                edge.inspect_worker_script("account", "secret", "script", b"source")
        self.assertTrue(raised.exception.uncertain)

    def test_observation_incomplete_read_is_failed_observation(self) -> None:
        def observe(open_result: object) -> dict[str, object]:
            opener = mock.Mock()
            if isinstance(open_result, BaseException):
                opener.open.side_effect = open_result
            else:
                opener.open.return_value = open_result
            with mock.patch.object(
                edge.urllib.request, "build_opener", return_value=opener
            ):
                return edge._observation("https://a-11-oy.com/")

        observation = observe(IncompleteReadBytes())
        self.assertIsNone(observation["status"])
        self.assertEqual(observation["error"], "IncompleteRead")
        error = edge.urllib.error.HTTPError(
            "https://a-11-oy.com/", 500, "server error", {}, IncompleteReadBytes()
        )
        observation = observe(error)
        self.assertEqual(observation["status"], 500)
        self.assertEqual(observation["error"], "IncompleteRead")

    def test_non_object_json_response_is_uncertain_edge_error(self) -> None:
        with mock.patch.object(
            edge, "_provider_open", return_value=io.BytesIO(b"[]")
        ):
            with self.assertRaises(edge.EdgeError) as raised:
                edge.request_json("GET", "/test", bearer="secret")
        self.assertTrue(raised.exception.uncertain)
        self.assertIn("non-object", str(raised.exception))

    def test_provider_http_error_does_not_leak_response_body(self) -> None:
        error = edge.urllib.error.HTTPError(
            "https://api.cloudflare.com/test",
            500,
            "server error",
            {},
            io.BytesIO(b'{"id":"0123456789abcdef","content":"192.0.2.10"}'),
        )
        with mock.patch.object(edge, "_provider_open", side_effect=error):
            with self.assertRaises(edge.EdgeError) as raised:
                edge.request_json("GET", "/test", bearer="secret")
        rendered = str(raised.exception)
        self.assertNotIn("0123456789abcdef", rendered)
        self.assertNotIn("192.0.2.10", rendered)
        self.assertNotIn("server error", rendered)
        self.assertTrue(raised.exception.uncertain)

    def test_http_408_is_uncertain_edge_error(self) -> None:
        error = edge.urllib.error.HTTPError(
            "https://api.cloudflare.com/test",
            408,
            "request timeout",
            {},
            io.BytesIO(b""),
        )
        with mock.patch.object(edge, "_provider_open", side_effect=error):
            with self.assertRaises(edge.EdgeError) as raised:
                edge.request_json(
                    "PATCH", "/test", bearer="secret", payload={"proxied": True}
                )
        self.assertTrue(raised.exception.uncertain)

    def test_lost_dns_ack_true_readback_remains_unknown(self) -> None:
        plan, _ = edge.dns_proxy_plan(
            [
                dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
                dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=False),
            ]
        )
        current = [
            dns_record("apex", edge.ZONE_NAME, "A", proxied=True),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=True),
        ]
        with (
            mock.patch.object(
                edge,
                "request_json",
                side_effect=[
                    {
                        "success": True,
                        "result": {
                            "id": "apex",
                            "name": edge.ZONE_NAME,
                            "type": "A",
                            "proxied": True,
                        },
                    },
                    edge.EdgeError("lost www acknowledgement", uncertain=True),
                    {
                        "success": True,
                        "result": {
                            "id": "apex",
                            "name": edge.ZONE_NAME,
                            "type": "A",
                            "proxied": False,
                        },
                    },
                ],
            ),
            mock.patch.object(edge, "fetch_dns_records", return_value=current),
        ):
            with self.assertRaises(edge.DnsMutationError) as raised:
                edge.apply_dns_proxy_plan("zone", "secret", plan, dry_run=False)
        self.assertEqual(
            [item["state"] for item in raised.exception.results],
            ["enabled"],
        )
        self.assertEqual(
            [item["state"] for item in raised.exception.rollback],
            ["restored-dns-only"],
        )
        self.assertTrue(raised.exception.uncertain)
        self.assertEqual(raised.exception.attempted["record_id"], "www")
        self.assertTrue(raised.exception.request_sent)

    def test_unresolved_dns_readback_preserves_uncertainty(self) -> None:
        plan, _ = edge.dns_proxy_plan(
            [
                dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
                dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=False),
            ]
        )
        with (
            mock.patch.object(
                edge,
                "request_json",
                side_effect=edge.EdgeError("lost acknowledgement", uncertain=True),
            ),
            mock.patch.object(
                edge, "fetch_dns_records", side_effect=edge.EdgeError("unavailable")
            ),
        ):
            with self.assertRaises(edge.DnsMutationError) as raised:
                edge.apply_dns_proxy_plan("zone", "secret", plan, dry_run=False)
        self.assertTrue(raised.exception.uncertain)
        self.assertTrue(raised.exception.request_sent)
        self.assertEqual(raised.exception.attempted["record_id"], "apex")
        self.assertEqual(raised.exception.results, [])

    def test_dns_only_route_mutation_is_unknown_in_receipt(self) -> None:
        records = [
            dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=False),
        ]
        attempted = {
            "action": "create-apex-route",
            "pattern": edge.APEX_ROUTE,
            "script": edge.SCRIPT_NAME,
        }
        error = edge.RouteMutationError(
            "lost route acknowledgement",
            results=[],
            attempted=attempted,
            request_sent=True,
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch.object(
                edge,
                "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {
                        "success": True,
                        "result": [{
                            "id": "zone-id",
                            "name": edge.ZONE_NAME,
                            "status": "active",
                            "account": {"id": "account-id"},
                        }],
                        "result_info": {"total_pages": 1},
                    },
                ],
            ),
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(edge, "fetch_routes", return_value=[]),
            mock.patch.object(edge, "inspect_worker_script", return_value="identical"),
            mock.patch.object(edge, "apply_route_plan", side_effect=error),
            mock.patch("sys.argv", [str(SCRIPT), "--report", str(Path(tmp) / "report.json")]),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertTrue(report["route_write_request_sent"])
        self.assertEqual(report["route_attempted"]["pattern"], edge.APEX_ROUTE)
        self.assertEqual(report["route_rollback"], [])

    def test_dns_uncertainty_is_unknown_in_receipt(self) -> None:
        records = [
            dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=False),
        ]
        dns_item = edge.dns_proxy_plan(records)[0][0]
        error = edge.DnsMutationError(
            "lost DNS acknowledgement",
            results=[],
            rollback=[],
            attempted=dns_item,
            request_sent=True,
            uncertain=True,
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch.object(
                edge,
                "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {
                        "success": True,
                        "result": [{
                            "id": "zone-id",
                            "name": edge.ZONE_NAME,
                            "status": "active",
                            "account": {"id": "account-id"},
                        }],
                        "result_info": {"total_pages": 1},
                    },
                ],
            ),
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(edge, "fetch_routes", return_value=[]),
            mock.patch.object(edge, "inspect_worker_script", return_value="identical"),
            mock.patch.object(edge, "apply_route_plan", return_value=[]),
            mock.patch.object(edge, "apply_dns_proxy_plan", side_effect=error),
            mock.patch("sys.argv", [str(SCRIPT), "--report", str(Path(tmp) / "report.json")]),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertTrue(report["dns_uncertain"])
        self.assertTrue(report["dns_write_request_sent"])
        self.assertEqual(report["dns_attempted"]["host"], edge.ZONE_NAME)
        self.assertFalse(report["dns_mutated"])

    def test_lost_dns_rollback_ack_uses_readback(self) -> None:
        item = {
            "record_id": "apex",
            "host": edge.ZONE_NAME,
            "type": "A",
            "state": "enabled",
        }
        with (
            mock.patch.object(
                edge,
                "request_json",
                side_effect=edge.EdgeError("lost rollback acknowledgement", uncertain=True),
            ),
            mock.patch.object(
                edge,
                "fetch_dns_records",
                return_value=[dns_record("apex", edge.ZONE_NAME, "A", proxied=False)],
            ),
        ):
            result = edge.rollback_dns_proxy_plan("zone", "secret", [item])
        self.assertEqual(result[0]["state"], "restored-dns-only")

    def test_nested_route_result_is_mutation_error(self) -> None:
        plan = [
            {"action": "create-apex-route", "pattern": edge.APEX_ROUTE, "script": edge.SCRIPT_NAME},
            {"action": "create-www-route", "pattern": edge.WWW_ROUTE, "script": edge.SCRIPT_NAME},
        ]
        with (
            mock.patch.object(
                edge,
                "request_json",
                side_effect=[
                    {"success": True, "result": {"id": "apex", "script": edge.SCRIPT_NAME}},
                    {"success": True, "result": [{"id": "www"}]},
                ],
            ),
            mock.patch.object(
                edge,
                "fetch_routes",
                return_value=[{
                    "id": "apex",
                    "pattern": edge.APEX_ROUTE,
                    "script": edge.SCRIPT_NAME,
                }],
            ),
        ):
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan("zone", "secret", plan, dry_run=False)
        self.assertTrue(raised.exception.request_sent)
        self.assertEqual(raised.exception.results[0]["state"], "created")
        self.assertEqual(raised.exception.results[-1]["state"], "unknown")

    def test_nested_dns_result_is_uncertain_mutation_error(self) -> None:
        plan, _ = edge.dns_proxy_plan(
            [
                dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
                dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=False),
            ]
        )
        with (
            mock.patch.object(
                edge,
                "request_json",
                side_effect=[
                    {
                        "success": True,
                        "result": {
                            "id": "apex",
                            "name": edge.ZONE_NAME,
                            "type": "A",
                            "proxied": True,
                        },
                    },
                    {"success": True, "result": [{"proxied": True}]},
                    {
                        "success": True,
                        "result": {
                            "id": "apex",
                            "name": edge.ZONE_NAME,
                            "type": "A",
                            "proxied": False,
                        },
                    },
                ],
            ),
            mock.patch.object(
                edge, "fetch_dns_records", side_effect=edge.EdgeError("unavailable")
            ),
        ):
            with self.assertRaises(edge.DnsMutationError) as raised:
                edge.apply_dns_proxy_plan("zone", "secret", plan, dry_run=False)
        self.assertTrue(raised.exception.uncertain)
        self.assertEqual(raised.exception.attempted["record_id"], "www")
        self.assertEqual([row["state"] for row in raised.exception.results], ["enabled"])

    def test_public_proof_rollback_unknown_is_unknown_in_receipt(self) -> None:
        records = [
            dns_record("apex", edge.ZONE_NAME, "A", proxied=False),
            dns_record("www", f"www.{edge.ZONE_NAME}", "CNAME", proxied=False),
        ]
        enabled = {
            "action": "enable-proxy",
            "record_id": "apex",
            "host": edge.ZONE_NAME,
            "type": "A",
            "prior_proxied": False,
            "state": "enabled",
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "secret"}, clear=True),
            mock.patch.object(
                edge,
                "request_json",
                side_effect=[
                    {"success": True, "result": {"status": "active"}},
                    {
                        "success": True,
                        "result": [{
                            "id": "zone-id",
                            "name": edge.ZONE_NAME,
                            "status": "active",
                            "account": {"id": "account-id"},
                        }],
                        "result_info": {"total_pages": 1},
                    },
                ],
            ),
            mock.patch.object(edge, "fetch_dns_records", return_value=records),
            mock.patch.object(edge, "fetch_routes", return_value=[]),
            mock.patch.object(edge, "inspect_worker_script", return_value="identical"),
            mock.patch.object(edge, "apply_route_plan", return_value=[]),
            mock.patch.object(edge, "apply_dns_proxy_plan", return_value=[enabled]),
            mock.patch.object(edge, "public_probe", side_effect=edge.EdgeError("PUBLIC_PROBE_FAILED")),
            mock.patch.object(
                edge,
                "rollback_dns_proxy_plan",
                return_value=[{**enabled, "state": "rollback-unknown"}],
            ),
            mock.patch("sys.argv", [str(SCRIPT), "--report", str(Path(tmp) / "report.json")]),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(edge.main(), 1)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertTrue(report["dns_uncertain"])

    def test_nested_delete_result_is_mutation_error(self) -> None:
        item = {
            "action": "delete-known-legacy-apex-root",
            "pattern": edge.LEGACY_APEX_ROOT_ROUTE,
            "route_id": "legacy",
            "script": edge.RETIRED_ROOT_SCRIPT,
        }
        with mock.patch.object(
            edge, "request_json", return_value={"success": True, "result": []}
        ):
            with self.assertRaises(edge.RouteMutationError) as raised:
                edge.apply_route_plan("zone", "secret", [item], dry_run=False)
        self.assertTrue(raised.exception.request_sent)
        self.assertEqual(raised.exception.results, [])

    def test_null_or_missing_delete_result_is_mutation_error(self) -> None:
        item = {
            "action": "delete-known-legacy-apex-root",
            "pattern": edge.LEGACY_APEX_ROOT_ROUTE,
            "route_id": "legacy",
            "script": edge.RETIRED_ROOT_SCRIPT,
        }
        for response in ({"success": True, "result": None}, {"success": True}):
            with self.subTest(response=response):
                with (
                    mock.patch.object(edge, "request_json", return_value=response),
                    mock.patch.object(edge, "fetch_routes") as routes,
                ):
                    with self.assertRaises(edge.RouteMutationError) as raised:
                        edge.apply_route_plan(
                            "zone", "secret", [item], dry_run=False
                        )
                self.assertTrue(raised.exception.request_sent)
                self.assertEqual(raised.exception.results, [])
                routes.assert_not_called()

    def test_malformed_rollback_delete_ack_is_unknown(self) -> None:
        item = {
            "pattern": edge.APEX_ROUTE,
            "script": edge.SCRIPT_NAME,
            "provider_route_id": "apex",
            "state": "created",
        }
        current = [
            {
                "id": "apex",
                "pattern": edge.APEX_ROUTE,
                "script": edge.SCRIPT_NAME,
            }
        ]
        with (
            mock.patch.object(
                edge, "request_json", return_value={"success": True, "result": []}
            ),
            mock.patch.object(edge, "fetch_routes", return_value=current) as routes,
        ):
            result = edge.rollback_created_routes("zone", "secret", [item])
        self.assertEqual(result[0]["state"], "rollback-unknown")
        routes.assert_called_once_with("zone", "secret")

    def test_rollback_initial_read_checks_exact_route_id(self) -> None:
        item = {
            "pattern": edge.APEX_ROUTE,
            "script": edge.SCRIPT_NAME,
            "provider_route_id": "apex",
            "state": "created",
        }
        current = [
            {
                "id": "apex",
                "pattern": "other.example/*",
                "script": edge.SCRIPT_NAME,
            }
        ]
        with (
            mock.patch.object(edge, "fetch_routes", return_value=current),
            mock.patch.object(edge, "request_json") as send,
        ):
            result = edge.rollback_created_routes("zone", "secret", [item])
        self.assertEqual(result[0]["state"], "rollback-unknown")
        send.assert_not_called()

    def test_invalid_utf8_provider_json_is_uncertain_edge_error(self) -> None:
        calls = {
            "request": lambda: edge.request_json("GET", "/test", bearer="secret"),
            "upload": lambda: edge.upload_worker("account", "secret", WORKER),
        }
        for name, call in calls.items():
            with self.subTest(name=name):
                with mock.patch.object(
                    edge, "_provider_open", return_value=io.BytesIO(b"\xff")
                ):
                    with self.assertRaises(edge.EdgeError) as raised:
                        call()
                self.assertTrue(raised.exception.uncertain)

    def test_rollback_readback_checks_exact_route_id(self) -> None:
        item = {
            "pattern": edge.APEX_ROUTE,
            "script": edge.SCRIPT_NAME,
            "provider_route_id": "apex",
            "state": "created",
        }
        before = [
            {
                "id": "apex",
                "pattern": edge.APEX_ROUTE,
                "script": edge.SCRIPT_NAME,
            }
        ]
        after = [
            {
                "id": "apex",
                "pattern": "other.example/*",
                "script": edge.SCRIPT_NAME,
            }
        ]
        with (
            mock.patch.object(
                edge, "request_json", return_value={"success": True, "result": {}}
            ),
            mock.patch.object(edge, "fetch_routes", side_effect=[before, after]),
        ):
            result = edge.rollback_created_routes("zone", "secret", [item])
        self.assertEqual(result[0]["state"], "rollback-failed")

    def test_zone_selection_requires_exact_active_identity(self) -> None:
        zone = {
            "id": "zone-id",
            "name": edge.ZONE_NAME,
            "status": "active",
            "account": {"id": "account-id"},
        }
        valid = {
            "success": True,
            "result": [zone],
            "result_info": {"total_pages": 1},
        }
        self.assertEqual(
            edge._select_active_zone(valid), ("zone-id", "account-id")
        )
        invalid = [
            {**valid, "result_info": {}},
            {**valid, "result_info": {"total_pages": 2}},
            {**valid, "result": [{**zone, "name": "other.example"}]},
            {**valid, "result": [{**zone, "status": "pending"}]},
            {**valid, "result": [{**zone, "id": 123}]},
        ]
        for response in invalid:
            with self.subTest(response=response):
                with self.assertRaises(edge.EdgeError):
                    edge._select_active_zone(response)

    def test_dns_acknowledgement_requires_exact_identity(self) -> None:
        item = {"record_id": "apex", "host": edge.ZONE_NAME, "type": "A"}
        complete = {
            "id": "apex",
            "name": edge.ZONE_NAME,
            "type": "A",
            "proxied": True,
        }
        self.assertTrue(edge._dns_identity_matches(complete, item))
        for result in (
            {"proxied": True},
            {**complete, "id": 123},
            {**complete, "name": "other.example"},
            {**complete, "type": "CNAME"},
        ):
            with self.subTest(result=result):
                self.assertFalse(edge._dns_identity_matches(result, item))

    def test_controller_source_has_no_utf8_mojibake(self) -> None:
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("fieldâ€”``proxied``â€”", text)
        self.assertNotIn("fieldÃ¢", text)


if __name__ == "__main__":
    unittest.main()
