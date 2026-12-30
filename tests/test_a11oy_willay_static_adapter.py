#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Static declaration service, using the real packaged checker and Code policy."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import a11oy_willay_static_adapter as service


ROOT = Path(__file__).resolve().parents[1]
DECLARATION = (b"source demo is Synthetic\nsource missing is Unavailable\n"
               b"join result from demo and missing\nshow result\n")
IR = "3ffa657e52739e410cca679648416351943c1e5ce25983f6fe2250993cbfea6f"
REQUEST_ID = "c74e75c6-29c9-4818-b747-0ce9ddeece8b"
HEADERS = {
    "Content-Type": "text/plain",
    "X-Willay-Request-ID": REQUEST_ID,
    "X-Willay-Source-Revision": service.SOURCE_REVISION,
    "Authorization": "Bearer test-operator",
    "X-A11oy-Tenant": "fixture",
}


class WillayCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {
            "A11OY_CODE_ADMIN_KEY": "test-operator", "A11OY_CODE_TENANT": "fixture",
            "A11OY_CODE_DB": str(Path(tmp.name) / "test.db"),
            "A11OY_CODE_SANDBOX": str(Path(tmp.name) / "sandbox"),
            "A11OY_REACT_DB": str(Path(tmp.name) / "react.db"),
            "A11OY_AGENT_REFLECT_DB": str(Path(tmp.name) / "reflect.db"),
        })
        env.start()
        cls.addClassCleanup(env.stop)
        import a11oy_code_runloop
        cls.code = a11oy_code_runloop

    def setUp(self):
        app = Starlette(routes=[Route("/{path:path}", lambda r: PlainTextResponse("spa"),
                                      methods=["GET", "POST"])])
        service.register(app)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def post(self, data=DECLARATION, *, headers=None, status=200):
        response = self.client.post(service.ROUTE, content=data,
                                    headers=HEADERS if headers is None else headers)
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        result = response.json()
        self.assertNotIn("test-operator", response.text)
        if "schema" in result:
            self.assertEqual(result["request_id"], REQUEST_ID)
            self.assertEqual(result["expected_checker_source_revision"], service.SOURCE_REVISION)
            self.assertEqual(result["declaration_bytes"], len(data))
            self.assertEqual(result["declaration_sha256"], hashlib.sha256(data).hexdigest())
            for key in ("signature", "archive", "projection"):
                self.assertEqual(result[key], "NOT_EMITTED")
            for key in ("measurement_verified", "proof_verified", "production_authority",
                        "identity_verified", "freshness_verified"):
                self.assertIs(result[key], False)
            self.assertEqual(result["execution_authority"], "NONE")
            self.assertEqual(result["deployment"], "HOLD")
        return result

    def test_sources_match_originals_after_reversing_packaging_only(self):
        pins = {"evidence_flow.py": "e98c40729c575317cbd4a04c68e15bf6e7646d068bb5a042a4e8b3eef7cec16c",
                "readable_flow.py": "6a3126af2fd8f59229a7a843ea4f96970002a21be40932bac0aab2eb5659f31f",
                "LICENSE": "d0c8031b35d5f1946f68d250f6084a8b1f3ecca253420f02495a0ca2e44b853b",
                "NOTICE": "6a94ef5b18bea71f4908208571cf921418cde8ad16adacf55fe321872fbf4ac5"}
        for name, digest in pins.items():
            raw = (ROOT / "a11oy_willay_checker" / name).read_bytes()
            if name.endswith(".py"):
                self.assertIn(service.SOURCE_REVISION.encode(), raw.splitlines()[3])
                raw = raw.split(b"\n", 5 if name == "readable_flow.py" else 4)[-1]
                raw = raw.replace(b"from .evidence_flow import (", b"from evidence_flow import (", 1)
            self.assertEqual(hashlib.sha256(raw).hexdigest(), digest, name)
        self.assertIn(service.SOURCE_REVISION, (ROOT / "web/code.html").read_text(encoding="utf-8"))
        self.assertIn("_willay_static.register(app)", (ROOT / "serve.py").read_text(encoding="utf-8"))

    def test_label_union_and_input_identity(self):
        lf = self.post()
        crlf = self.post(DECLARATION.replace(b"\n", b"\r\n"))
        for r in (lf, crlf):
            self.assertEqual(r["status"], "STATIC_CHECKED_UNQUALIFIED")
            self.assertEqual(r["ir_sha256"], IR)
            self.assertEqual(r["checker_binding"], "PINNED_LOCAL_BYTES")
            self.assertEqual(r["outputs"], [{"id": "result", "source_labels": ["Synthetic", "Unavailable"],
                                             "contains_unavailable": True}])
        self.assertNotEqual(lf["declaration_sha256"], crlf["declaration_sha256"])

    def test_success_binds_ordered_shows_digest_and_label_union(self):
        raw = (b"source z is Synthetic\r\nsource a is Unavailable\r\n"
               b"link item from z\r\njoin result from item and a\r\n"
               b"  show result  \r\n \r\nshow item")
        good = service._CHECK(raw)
        result, item = good["outputs"]
        self.assertEqual([result["id"], item["id"]], ["result", "item"])
        self.assertEqual(self.post(raw)["outputs"], [result, item])
        for change in (
            {"outputs": [item, result]},
            {"outputs": [result]},
            {"outputs": [result, item, {**item, "id": "z"}]},
            {"outputs": [result, {**item, "id": "z"}]},
            {"outputs": [{**result, "source_labels": ["Synthetic"],
                          "contains_unavailable": False}, item]},
            {"outputs": [result, {**item, "source_labels": ["Measured"]}]},
            {"ir_sha256": "0"*64},
        ):
            with self.subTest(change=change), patch.object(service, "_CHECK", return_value={**good, **change}):
                refused = self.post(raw, status=503)
                self.assertEqual(refused["status"], "UNAVAILABLE")
                self.assertEqual(refused["outputs"], [])
                self.assertIsNone(refused["ir_sha256"])

    def test_result_from_another_declaration_is_never_rebound(self):
        other = DECLARATION.replace(b"demo", b"other")
        wrong = service._CHECK(other)
        self.assertEqual(wrong["outputs"], service._CHECK(DECLARATION)["outputs"])
        with patch.object(service, "_CHECK", return_value=wrong):
            self.assertEqual(self.post(status=503)["outputs"], [])
            self.assertEqual(self.post(b"invalid", status=503)["outputs"], [])
        with patch.object(service, "_LOWER", side_effect=AssertionError("unexpected lowering")) as lower:
            self.assertEqual(self.post(b"invalid")["status"], "HOLD")
            lower.assert_not_called()

    def test_rejections_redact_source(self):
        for data, reason in (
            (b"source PRIVATE is Certified\nshow PRIVATE", "INVALID_LABEL"),
            (b"source PRIVATE is Measured\nshow absent", "UNRESOLVED_OUTPUT"),
            (b"source PRIVATE is Measured\nlink x from y\nlink y from PRIVATE\nshow x", "UNRESOLVED_REFERENCE"),
            (b"source PRIVATE is Reported\nlink PRIVATE from PRIVATE\nshow PRIVATE", "DUPLICATE_DEFINITION"),
            (b"source PRIVATE is Synthetic\nrun tool", "INVALID_STATEMENT"),
            (b"PRIVATE\r", "INVALID_CONTROL_CHARACTER"),
            (b"PRIVATE\xff", "INVALID_ENCODING"),
        ):
            with self.subTest(reason=reason):
                r = self.post(data)
                self.assertEqual((r["status"], r["reason"], r["ir_sha256"], r["outputs"]),
                                 ("HOLD", reason, None, []))
                self.assertNotIn("PRIVATE", json.dumps(r))
        self.assertEqual(self.post(b"\nUNKNOWN")["line"], 2)

    def test_authority_and_headers_before_stream_read(self):
        with patch.object(Request, "stream", side_effect=AssertionError("body read")):
            for key, status in (("Authorization", 401), ("X-A11oy-Tenant", 403),
                                ("X-Willay-Request-ID", 400), ("X-Willay-Source-Revision", 409)):
                self.post(headers={k: v for k, v in HEADERS.items() if k != key}, status=status)
            for extra, status in (({"Authorization": "Bearer wrong"}, 401),
                                  ({"X-A11oy-Tenant": "other"}, 403),
                                  ({"X-Willay-Request-ID": "anything"}, 400),
                                  ({"X-Willay-Source-Revision": "f"*40}, 409),
                                  ({"Content-Encoding": "gzip"}, 415),
                                  ({"Content-Type": "application/json"}, 415),
                                  ({"Sec-Fetch-Site": "cross-site"}, 403)):
                self.post(headers={**HEADERS, **extra}, status=status)
            with patch.dict(os.environ, {"A11OY_CODE_TENANT": ""}):
                self.post(status=503)
            self.post(headers=[*HEADERS.items(), ("X-A11oy-Tenant", "other")], status=400)
            self.post(b"x"*65537, status=413)

    def test_transport_trace_is_independent_of_editor_request(self):
        trace = [("X-Request-ID", "edge"), ("X-Request-ID", "upstream")]
        admitted = self.post(headers=[*HEADERS.items(), *trace])
        self.assertEqual(admitted["status"], "STATIC_CHECKED_UNQUALIFIED")
        with patch.object(Request, "stream", side_effect=AssertionError("body read")):
            missing = {k: v for k, v in HEADERS.items() if k != "X-Willay-Request-ID"}
            result = self.post(headers={**missing, "X-Request-ID": REQUEST_ID}, status=400)
            self.assertEqual(result["reason"], "INVALID_REQUEST_ID")
            anonymous = [(k, v) for k, v in HEADERS.items() if k != "Authorization"]
            self.post(headers=[*anonymous, *trace], status=401)
            joined = {**HEADERS, "X-Willay-Request-ID": f"{REQUEST_ID}, {REQUEST_ID}"}
            self.assertEqual(self.post(headers=joined, status=400)["reason"], "INVALID_REQUEST_ID")
            for key in HEADERS:
                with self.subTest(key=key):
                    duplicate = [*HEADERS.items(), (key.lower(), HEADERS[key]), *trace]
                    result = self.post(headers=duplicate, status=400)
                    self.assertEqual(result, {"status": "HOLD",
                                             "reason": "AMBIGUOUS_" + key.upper().replace("-", "_")})

    def test_interleaved_requests_keep_their_own_declaration_and_identity(self):
        from httpx import ASGITransport, AsyncClient

        async def check(client, index):
            name = f"item{index}"
            request_id = f"f8541b4c-117d-4aa2-904d-{index:012x}"
            data = f"source {name} is Synthetic\nshow {name}\n".encode()

            async def chunks():
                yield data[:12]
                await asyncio.sleep(0)
                yield data[12:]

            response = await client.post(service.ROUTE, content=chunks(), headers={
                **HEADERS, "X-Willay-Request-ID": request_id, "X-Request-ID": "shared-proxy",
            })
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["request_id"], request_id)
            self.assertEqual(body["declaration_sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(body["status"], "STATIC_CHECKED_UNQUALIFIED")
            self.assertEqual([row["id"] for row in body["outputs"]], [name])

        async def exercise():
            transport = ASGITransport(app=self.client.app)
            async with AsyncClient(transport=transport, base_url="https://test.invalid") as client:
                await asyncio.gather(*(check(client, n) for n in range(12)))

        asyncio.run(exercise())

    def test_stream_limits_and_exact_boundary(self):
        self.post(b"", status=400)
        with patch.object(service, "_CHECK", wraps=service._CHECK) as checker:
            response = self.client.post(service.ROUTE, headers=HEADERS,
                                        content=iter([b"x" * 65536, b"z"]))
            self.assertEqual(response.status_code, 413)
            checker.assert_not_called()
            self.post(DECLARATION.ljust(65536, b" "))
            checker.assert_called_once()

    def test_many_chunk_limit_disconnect_and_timeout(self):
        async def send(receive):
            scope = {"type": "http", "method": "POST", "path": service.ROUTE, "query_string": b"",
                     "headers": [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()]}
            return await service._endpoint(Request(scope, receive))
        chunks = iter([{"type": "http.request", "more_body": True, "body": b"x"*32768},
                       {"type": "http.request", "more_body": True, "body": b"y"*32768},
                       {"type": "http.request", "more_body": True, "body": b"z"}])

        async def read():
            return next(chunks)

        async def gone():
            return {"type": "http.disconnect"}

        async def slow():
            await asyncio.sleep(1)

        with patch.object(service, "_CHECK") as check, patch.object(service, "_READ_TIMEOUT", 0.05):
            self.assertEqual(asyncio.run(send(read)).status_code, 413)
            self.assertEqual(asyncio.run(send(gone)).status_code, 400)
            self.assertEqual(asyncio.run(send(slow)).status_code, 408)
            check.assert_not_called()

    def test_missing_changed_and_failed_import_never_fall_back(self):
        with patch.object(service, "__file__", str(ROOT / "absent" / "stub.py")):
            self.assertIsNone(service._bind())
        with patch.dict(service._PACKAGED, {"readable_flow.py": "0"*64}):
            self.assertIsNone(service._bind())
        with patch.dict(sys.modules, {"readable_flow": object(), "evidence_flow": object()}):
            check, lower = service._bind()
            self.assertIs(check, service._CHECK)
            self.assertIs(lower, service._LOWER)
        original = __import__
        with patch("builtins.__import__") as importer:

            def fail_module(name, *args, **kwargs):
                if name == "a11oy_willay_checker" and (kwargs.get("fromlist") or len(args) >= 3 and args[2]):
                    raise ImportError("private import diagnostic")
                return original(name, *args, **kwargs)
            importer.side_effect = fail_module
            bound = service._bind()
        self.assertIsNone(bound)
        with patch.object(service, "_CHECK", bound):
            r = self.post(status=503)
            self.assertEqual(r["status"], "UNAVAILABLE")
            self.assertNotIn("private", str(r))
        self.assertEqual(self.post()["ir_sha256"], IR)

    def test_malformed_checker_results_fail_closed(self):
        good = service._CHECK(DECLARATION)
        for change in ({"status": "LIVE"}, {"measurement_verified": True}, {"ir_sha256": "x"},
                       {"outputs": [{**good["outputs"][0], "contains_unavailable": False}]},
                       {"outputs": []}, {"reason": "private"}, {"extra": True}):
            with patch.object(service, "_CHECK", return_value={**good, **change}):
                result = self.post(status=503)
                self.assertEqual(result["outputs"], [])
                self.assertNotIn("private", str(result))
        with patch.object(service, "_CHECK", side_effect=RuntimeError("private")):
            self.assertNotIn("private", str(self.post(status=503)))

    def test_only_one_checker_call_without_effects(self):
        # Windows initializes the loop with a socket pair. Establish it first.
        with self.client, patch.object(service, "_CHECK", wraps=service._CHECK) as checker, \
                patch.object(self.code, "_engine", create=True) as engine, \
                patch.object(self.code, "_journey") as ledger, \
                patch("subprocess.Popen") as process, patch("socket.socket.connect") as connect, \
                patch("builtins.open") as opened:
            result = self.post()
            self.assertEqual(result["ir_sha256"], IR)
            checker.assert_called_once_with(DECLARATION)
            for mock in (engine, ledger, process, connect, opened):
                self.assertEqual(mock.mock_calls, [])


if __name__ == "__main__":
    unittest.main()
