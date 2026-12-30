#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline fixture tests: two fake loopback upstreams, two gateway listeners.

The P-256 key is generated inside the test. No model, GPU, tunnel or host
outside 127.0.0.1 is contacted.
"""

import base64
import hashlib
import http.client
import json
import os
import pathlib
import secrets
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import forever_home_config as config  # noqa: E402
import forever_home_gateway as gateway  # noqa: E402

KEY = secrets.token_urlsafe(36)
KHIPU, RECEIPTAGENT = (pin.alias for pin in config.MODEL_PINS)


def fixture_pem():
    return ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode("ascii")


def write_fixture_models(directory):
    """Tiny stand-ins named like the real files, with pins computed from them."""
    pins, paths = [], {}
    for pin in config.MODEL_PINS:
        data = b"GGUF" + secrets.token_bytes(64)
        path = os.path.join(directory, pin.filename)
        with open(path, "wb") as handle:
            handle.write(data)
        paths[pin.alias] = path
        pins.append(config.ModelPin(pin.alias, pin.repo_id, pin.revision, pin.filename,
                                    len(data), hashlib.sha256(data).hexdigest()))
    return tuple(pins), paths


def completion(model, content='{"ok":true}', finish="stop", completion_tokens=3):
    return {
        "id": "fixture-1", "object": "chat.completion", "created": 1, "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 2, "completion_tokens": completion_tokens,
                  "total_tokens": 2 + completion_tokens},
    }


class UpstreamFixture(BaseHTTPRequestHandler):
    """A llama-server stand-in: /slots, /v1/models and /v1/chat/completions."""
    state = None

    def log_message(self, *_args):
        pass

    def respond(self, status, obj, extra_headers=()):
        raw = gateway.canonical(obj) if not isinstance(obj, bytes) else obj
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.state["gets"].append(self.path)
        if self.path == "/slots":
            return self.respond(200, [{"id": 0, "is_processing": self.state["busy"]}])
        if self.path == "/v1/models":
            return self.respond(200, {"object": "list", "data": [
                {"id": self.state["model_id"], "object": "model", "owned_by": "llamacpp"}]})
        return self.respond(404, {"error": "unknown"})

    def do_POST(self):
        self.state["posts"] += 1
        self.state["request"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.state["request_headers"] = {name.lower() for name in self.headers.keys()}
        self.state["posted"].set()
        if self.state["stall"] is not None:
            self.state["stall"].wait(10)
        mode = self.state["mode"]
        if mode == "redirect":
            self.send_response(307)
            self.send_header("Location", "http://127.0.0.1:%d/elsewhere" % self.state["sentinel_port"])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if mode == "oversize":
            return self.respond(200, b" " * (gateway.MAX_RESPONSE + 1))
        if mode == "duplicate_length":
            raw = gateway.canonical(self.state["response"])
            return self.respond(200, raw, extra_headers=[("Content-Length", str(len(raw)))])
        return self.respond(200, self.state["response"])


class SentinelFixture(BaseHTTPRequestHandler):
    hits = None

    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


class QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # A fixture write to a socket the gateway already closed is expected.


def start(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server


class GatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(os.environ, {"SZL_COSIGN_PRIVATE_PEM": fixture_pem()})
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="szl-fh-gateway-test-")
        self.receipts_dir = os.path.join(self.tmp.name, "receipts")
        os.mkdir(self.receipts_dir, 0o700)
        models_dir = os.path.join(self.tmp.name, "models")
        os.mkdir(models_dir)
        self.pins, self.paths = write_fixture_models(models_dir)
        self.sentinel_hits = []
        self.sentinel = start(QuietServer(
            ("127.0.0.1", 0), type("Sentinel", (SentinelFixture,), {"hits": self.sentinel_hits})))
        self.states, self.upstream_servers = {}, {}
        for pin in self.pins:
            state = {"gets": [], "posts": 0, "request": None, "request_headers": set(), "busy": False,
                     "mode": "ok", "response": completion(pin.alias), "model_id": pin.alias,
                     "stall": None, "posted": threading.Event(),
                     "sentinel_port": self.sentinel.server_port}
            self.states[pin.alias] = state
            self.upstream_servers[pin.alias] = start(QuietServer(
                ("127.0.0.1", 0), type("Upstream", (UpstreamFixture,), {"state": state})))
        self.adapter = self.make_gateway()
        self.servers = gateway.start_listeners(self.adapter, (("cloudflare_access", 0), ("tailscale", 0)))
        self.ports = {"cloudflare_access": self.servers[0].server_port,
                      "tailscale": self.servers[1].server_port}

    def make_gateway(self, receipts_dir=None):
        upstreams = [gateway.Upstream(pin, self.upstream_servers[pin.alias].server_port,
                                      config.rehash_one(self.paths[pin.alias], pin)) for pin in self.pins]
        return gateway.Gateway(KEY, receipts_dir or self.receipts_dir, upstreams)

    def tearDown(self):
        for state in self.states.values():
            if state["stall"] is not None:
                state["stall"].set()
        for server in [*self.servers, *self.upstream_servers.values(), self.sentinel]:
            server.shutdown()
            server.server_close()
        self.tmp.cleanup()

    def request(self, method="POST", path="/v1/chat/completions", obj=None, auth=True, headers=None,
                raw=None, ingress="cloudflare_access", model=None):
        if obj is None:
            obj = {"model": model or KHIPU, "messages": [{"role": "user", "content": "hi"}],
                   "stream": False, "max_tokens": 8, "temperature": 0}
        body = gateway.canonical(obj) if raw is None else raw
        sent = {"Content-Type": "application/json"}
        if auth:
            sent["Authorization"] = "Bearer " + KEY
        sent.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.ports[ingress], timeout=10)
        try:
            conn.request(method, path, body=body if method == "POST" else None, headers=sent)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def receipts(self):
        return sorted(pathlib.Path(self.receipts_dir).glob("*.dsse.json"))

    def payloads(self):
        envelopes = [json.loads(path.read_bytes()) for path in self.receipts()]
        return {(p["request_id"], p["phase"]): (p, env) for env in envelopes
                for p in [json.loads(base64.b64decode(env["payload"]))]}

    def untouched(self, *aliases):
        for alias in aliases or (KHIPU, RECEIPTAGENT):
            self.assertEqual(self.states[alias]["gets"], [], alias)
            self.assertEqual(self.states[alias]["posts"], 0, alias)

    def test_health_is_minimal_unsigned_and_never_probes(self):
        with mock.patch.object(gateway.szl_dsse, "sign_payload", wraps=gateway.szl_dsse.sign_payload) as signed:
            for ingress in ("cloudflare_access", "tailscale"):
                status, body = self.request("GET", "/health", auth=False, ingress=ingress)
                self.assertEqual(status, 200)
                self.assertEqual(body, {"status": "local_gateway", "evidence_class": "DECLARED",
                                        "instance_id": self.adapter.instance_id, "ingress": ingress})
            self.request("GET", "/v1/models")
            signed.assert_not_called()
        self.assertEqual(self.receipts(), [])

    def test_models_requires_bearer_and_reports_exact_identities(self):
        self.assertEqual(self.request("GET", "/v1/models", auth=False)[0], 401)
        self.assertEqual(self.request("GET", "/v1/models", auth=False,
                                      headers={"Authorization": "Bearer " + "x" * 48})[0], 401)
        self.untouched()
        status, body = self.request("GET", "/v1/models")
        self.assertEqual(status, 200)
        self.assertEqual([row["id"] for row in body["data"]], [KHIPU, RECEIPTAGENT])
        by_id = {row["id"]: row["provenance"] for row in body["data"]}
        for pin in self.pins:
            self.assertEqual(by_id[pin.alias]["model_sha256"], pin.sha256)
            self.assertEqual(by_id[pin.alias]["served_weights_binding"], "NOT_ATTESTED")
        self.states[RECEIPTAGENT]["model_id"] = "receiptagent:other"
        self.assertEqual([row["id"] for row in self.request("GET", "/v1/models")[1]["data"]], [KHIPU])
        self.states[KHIPU]["model_id"] = KHIPU + " "
        self.assertEqual(self.request("GET", "/v1/models"), (503, {"error": "upstream_model_unavailable"}))
        self.assertEqual(self.receipts(), [])

    def test_only_three_routes_exist(self):
        for method, path in (("GET", "/api/tags"), ("POST", "/api/chat"), ("GET", "/api/show"),
                             ("GET", "/slots"), ("POST", "/v1/completions"), ("GET", "/v1/models?x=1"),
                             ("GET", "/v1/chat/completions"), ("POST", "/v1/models"), ("GET", "/health/")):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.request(method, path)[0], 404)
        self.untouched()
        self.assertEqual(self.receipts(), [])

    def test_cloudflare_listener_refuses_tailscale_headers(self):
        for name in ("Tailscale-User-Login", "tailscale-app-capabilities", "TAILSCALE-USER-NAME"):
            with self.subTest(header=name):
                self.assertEqual(self.request("GET", "/health", auth=False, headers={name: "x"}),
                                 (400, {"error": "ingress_header_refused"}))
                self.assertEqual(self.request("GET", "/v1/models", headers={name: "x"})[0], 400)
                self.assertEqual(self.request(headers={name: "x"})[0], 400)
        self.untouched()
        self.assertEqual(self.receipts(), [])
        self.assertEqual(self.request("GET", "/health", auth=False,
                                      headers={"Tailscale-User-Login": "x"}, ingress="tailscale")[0], 200)
        self.assertEqual(self.request("GET", "/health", auth=False,
                                      headers={"Cf-Access-Jwt-Assertion": "x"}, ingress="tailscale")[0], 400)
        self.assertEqual(self.request(headers={"cf-connecting-ip": "203.0.113.9"}, ingress="tailscale")[0], 400)
        self.assertEqual(self.request("GET", "/health", auth=False,
                                      headers={"Cf-Access-Jwt-Assertion": "x"})[0], 200)
        self.untouched()

    def test_valid_forward_maps_alias_and_signs_paired_chain(self):
        status, body = self.request(headers={"Cf-Access-Jwt-Assertion": "x", "X-Extra": "y"})
        self.assertEqual(status, 200)
        self.assertEqual(body["model"], KHIPU)
        self.assertEqual(body["choices"][0], {"index": 0, "finish_reason": "stop",
                                              "message": {"role": "assistant", "content": '{"ok":true}'}})
        khipu = self.states[KHIPU]
        self.assertEqual((khipu["gets"], khipu["posts"]), (["/slots"], 1))
        self.assertEqual(khipu["request"]["model"], KHIPU)
        self.assertFalse({"authorization", "cf-access-jwt-assertion", "x-extra"} & khipu["request_headers"])
        self.untouched(RECEIPTAGENT)
        chain = self.payloads()
        self.assertEqual(len(chain), 2)
        request_id = body["provenance"]["request_id"]
        intent, intent_env = chain[(request_id, "intent")]
        outcome, outcome_env = chain[(request_id, "outcome")]
        for envelope in (intent_env, outcome_env):
            verdict = gateway.szl_dsse.verify_envelope(envelope)
            self.assertTrue(verdict["verified"])
            self.assertEqual(verdict["signatures"][0]["verified_by_keyid"], self.adapter.signer_keyid)
            self.assertEqual(envelope["key_trust"], "REPO_DECLARED")
            self.assertNotIn("verify_key_url", envelope)
        self.assertIsNone(intent["previous_sha256"])
        intent_hash = gateway.digest(gateway.canonical(intent_env))
        self.assertEqual(outcome["previous_sha256"], intent_hash)
        self.assertEqual(body["provenance"]["intent_receipt_sha256"], intent_hash)
        self.assertEqual(intent["ingress"], "cloudflare_access")
        self.assertEqual(intent["model_sha256"], self.pins[0].sha256)
        self.assertEqual(intent["upstream_request_sha256"], gateway.digest(gateway.canonical(khipu["request"])))
        self.assertEqual(outcome["status"], "VALIDATED_RESPONSE")
        self.assertEqual(outcome["downstream_response_sha256"], gateway.digest(gateway.canonical(body)))
        status, body = self.request(model=RECEIPTAGENT, ingress="tailscale")
        self.assertEqual((status, body["model"], body["provenance"]["ingress"]), (200, RECEIPTAGENT, "tailscale"))
        self.assertEqual((self.states[RECEIPTAGENT]["posts"], khipu["posts"]), (1, 1))
        self.assertEqual(len(self.receipts()), 4)
        self.assertIsNotNone(self.make_gateway().previous)

    def test_request_contract_refuses_before_any_upstream_contact(self):
        base = {"model": KHIPU, "messages": [{"role": "user", "content": "hi"}],
                "stream": False, "max_tokens": 8, "temperature": 0}
        changes = ({"model": "szl1:latest"}, {"model": "KHIPU:latest"}, {"tools": []}, {"stream": True},
                   {"max_tokens": 0}, {"max_tokens": 2049}, {"max_tokens": True}, {"max_tokens": 8.0},
                   {"temperature": 2.5}, {"temperature": "0"}, {"messages": []}, {"n": 2},
                   {"messages": [{"role": "tool", "content": "x"}]},
                   {"messages": [{"role": "user", "content": ""}]},
                   {"messages": [{"role": "user", "content": [{"type": "text", "text": "x"}]}]},
                   {"messages": [{"role": "user", "content": "x", "name": "y"}]},
                   {"response_format": {"type": "text"}}, {"seed": 2**31})
        for change in changes:
            with self.subTest(change=change):
                self.assertEqual(self.request(obj={**base, **change})[0], 400)
        without_stream = dict(base)
        del without_stream["stream"]
        self.assertEqual(self.request(obj=without_stream)[0], 400)
        for raw in (b'{"model":"a","model":"b"}', b'{"model":NaN}', b'{"max_tokens":Infinity}',
                    b"[" * 10, b"x" * (gateway.MAX_REQUEST + 1)):
            with self.subTest(raw=raw[:24]):
                self.assertEqual(self.request(raw=raw)[0], 400)
        self.assertEqual(self.request(headers={"Content-Type": "text/plain"})[0], 415)
        self.untouched()
        self.assertEqual(self.receipts(), [])
        self.assertEqual(self.request(obj={**base, "max_tokens": 2048, "seed": 7,
                                           "response_format": {"type": "json_object"}})[0], 200)

    def test_duplicate_auth_length_and_chunked_never_forward(self):
        body = gateway.canonical({"model": KHIPU, "messages": [{"role": "user", "content": "hi"}],
                                  "stream": False, "max_tokens": 8, "temperature": 0})
        auth = ("Authorization", "Bearer " + KEY)
        length = ("Content-Length", str(len(body)))
        chunked = b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)
        for name, headers, payload, expected in (
                ("duplicate_auth", [auth, auth, length], body, 401),
                ("duplicate_length", [auth, length, length], body, 400),
                ("chunked", [auth, ("Transfer-Encoding", "chunked")], chunked, 400),
                ("length_and_chunked", [auth, length, ("Transfer-Encoding", "chunked")], body, 400)):
            with self.subTest(case=name):
                conn = http.client.HTTPConnection("127.0.0.1", self.ports["cloudflare_access"], timeout=5)
                conn.putrequest("POST", "/v1/chat/completions", skip_accept_encoding=True)
                for header, value in [("Content-Type", "application/json"), *headers]:
                    conn.putheader(header, value)
                conn.endheaders(payload)
                self.assertEqual(conn.getresponse().status, expected)
                conn.close()
        self.untouched()

    def test_one_request_at_a_time_across_listeners(self):
        self.states[KHIPU]["stall"] = threading.Event()
        first = {}
        worker = threading.Thread(target=lambda: first.update(result=self.request()))
        worker.start()
        self.assertTrue(self.states[KHIPU]["posted"].wait(5))
        self.assertEqual(self.request(model=RECEIPTAGENT, ingress="tailscale"), (503, {"error": "gateway_busy"}))
        self.assertEqual(self.request(), (503, {"error": "gateway_busy"}))
        self.untouched(RECEIPTAGENT)
        self.states[KHIPU]["stall"].set()
        worker.join(10)
        self.assertEqual(first["result"][0], 200)
        self.assertEqual(self.states[KHIPU]["posts"], 1)
        self.assertEqual(len(self.receipts()), 2)

    def test_busy_slot_refuses_before_effect(self):
        self.states[KHIPU]["busy"] = True
        self.assertEqual(self.request(), (503, {"error": "upstream_busy_or_unknown"}))
        self.assertEqual(self.states[KHIPU]["posts"], 0)
        self.assertEqual(self.receipts(), [])

    def test_invalid_upstream_results_have_no_retry_or_fallback(self):
        cases = ((completion("receiptagent:latest"), "upstream_model_mismatch"),
                 (completion(KHIPU, finish="length"), "upstream_finish_reason"),
                 (completion(KHIPU, finish="content_filter"), "upstream_finish_reason"),
                 (completion(KHIPU, content="  \n"), "upstream_message"),
                 (completion(KHIPU, completion_tokens=0), "upstream_completion_limit"),
                 (completion(KHIPU, completion_tokens=9), "upstream_completion_limit"),
                 ({**completion(KHIPU), "error": {"message": "x"}}, "upstream_model_mismatch"))
        for index, (response, code) in enumerate(cases, 1):
            with self.subTest(code=code, index=index):
                self.states[KHIPU]["response"] = response
                self.assertEqual(self.request(), (503, {"error": "upstream_result_unavailable"}))
                self.assertEqual(self.states[KHIPU]["posts"], index)
                outcomes = [p for p, _env in self.payloads().values() if p["phase"] == "outcome"]
                self.assertIn(code, [p.get("error_code") for p in outcomes])
        self.untouched(RECEIPTAGENT)
        self.assertEqual(len(self.receipts()), 2 * len(cases))

    def test_redirect_is_not_followed(self):
        self.states[KHIPU]["mode"] = "redirect"
        self.assertEqual(self.request()[0], 503)
        self.assertEqual(self.sentinel_hits, [])
        outcome = next(p for p, _env in self.payloads().values() if p["phase"] == "outcome")
        self.assertEqual((outcome["upstream_status"], outcome["error_code"]), (307, "upstream_status_or_size"))

    def test_response_cap_and_framing_fail_closed_signed(self):
        for mode, code in (("oversize", "upstream_body_too_large"),
                           ("duplicate_length", "upstream_response_framing")):
            with self.subTest(mode=mode):
                self.states[KHIPU]["mode"] = mode
                self.assertEqual(self.request()[0], 503)
                codes = [p.get("error_code") for p, _env in self.payloads().values() if p["phase"] == "outcome"]
                self.assertIn(code, codes)

    def test_watchdog_bounds_a_stalled_upstream(self):
        self.adapter.post_deadline_seconds = 0.5
        self.states[KHIPU]["stall"] = threading.Event()
        started = time.monotonic()
        self.assertEqual(self.request()[0], 503)
        self.assertLess(time.monotonic() - started, 5)
        outcome = next(p for p, _env in self.payloads().values() if p["phase"] == "outcome")
        self.assertEqual(outcome["status"], "UNKNOWN_AFTER_DISPATCH")
        self.assertTrue(outcome["error_code"])

    def test_intent_signing_failure_latches_inference_off(self):
        class BadSigner:
            @staticmethod
            def signing_available():
                return True

            @staticmethod
            def sign_payload(*_args):
                raise RuntimeError("offline")

        self.adapter.signer = BadSigner()
        self.assertEqual(self.request(), (503, {"error": "receipt_intent_unavailable"}))
        self.assertEqual(self.states[KHIPU]["posts"], 0)
        self.assertFalse(self.adapter.signer.signing_available())
        gets = list(self.states[KHIPU]["gets"])
        self.assertEqual(self.request(), (503, {"error": "inference_latched_off"}))
        self.assertEqual(self.states[KHIPU]["gets"], gets)
        self.assertEqual(self.request(model=RECEIPTAGENT, ingress="tailscale")[0], 503)
        self.untouched(RECEIPTAGENT)

    def test_intent_persist_failure_latches_without_forward(self):
        with mock.patch.object(gateway.os, "replace", side_effect=OSError("fixture")):
            self.assertEqual(self.request(), (503, {"error": "receipt_intent_unavailable"}))
        self.assertEqual(self.states[KHIPU]["posts"], 0)
        self.assertEqual(self.request(), (503, {"error": "inference_latched_off"}))
        self.assertEqual(self.states[KHIPU]["posts"], 0)

    def test_outcome_persist_failure_latches_after_one_dispatch(self):
        real = self.adapter.append_receipt

        def intent_only(event):
            if event["phase"] == "outcome":
                raise OSError("fixture")
            return real(event)

        with mock.patch.object(self.adapter, "append_receipt", side_effect=intent_only):
            self.assertEqual(self.request(), (503, {"error": "receipt_outcome_unavailable"}))
        self.assertEqual(self.states[KHIPU]["posts"], 1)
        self.assertEqual(self.request(), (503, {"error": "inference_latched_off"}))
        self.assertEqual(self.states[KHIPU]["posts"], 1)
        with self.assertRaisesRegex(ValueError, "receipt_chain_incomplete_effect"):
            self.make_gateway()

    def test_reopen_rejects_tamper_foreign_key_and_unpaired_chain(self):
        self.assertEqual(self.request()[0], 200)
        path = self.receipts()[0]
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with self.assertRaises(ValueError):
            self.make_gateway()
        path.write_bytes(original)
        self.assertIsNotNone(self.make_gateway().previous)

        foreign_dir = os.path.join(self.tmp.name, "foreign")
        os.mkdir(foreign_dir, 0o700)
        with mock.patch.dict(os.environ, {"SZL_COSIGN_PRIVATE_PEM": fixture_pem()}):
            other = self.make_gateway(foreign_dir)
            other.append_receipt({"request_id": "b" * 32, "phase": "intent", "effect": "fixture"})
            other.append_receipt({"request_id": "b" * 32, "phase": "outcome", "status": "fixture"})
        with self.assertRaisesRegex(ValueError, "receipt_signature_invalid"):
            self.make_gateway(foreign_dir)

        unpaired_dir = os.path.join(self.tmp.name, "unpaired")
        os.mkdir(unpaired_dir, 0o700)
        writer = self.make_gateway(unpaired_dir)
        writer.append_receipt({"request_id": "c" * 32, "phase": "intent", "effect": "fixture"})
        writer.append_receipt({"request_id": "d" * 32, "phase": "outcome", "status": "fixture"})
        with self.assertRaisesRegex(ValueError, "receipt_chain_unpaired"):
            self.make_gateway(unpaired_dir)

        tail_dir = os.path.join(self.tmp.name, "tail")
        os.mkdir(tail_dir, 0o700)
        self.make_gateway(tail_dir).append_receipt({"request_id": "e" * 32, "phase": "intent", "effect": "x"})
        with self.assertRaisesRegex(ValueError, "receipt_chain_incomplete_effect"):
            self.make_gateway(tail_dir)

    def test_receipts_directory_must_be_private_and_outside_checkout(self):
        shared = os.path.join(self.tmp.name, "shared")
        os.mkdir(shared, 0o700)
        os.chmod(shared, 0o750)
        with self.assertRaisesRegex(ValueError, "receipts_directory_not_private"):
            self.make_gateway(shared)
        link = os.path.join(self.tmp.name, "link")
        os.symlink(self.receipts_dir, link)
        with self.assertRaisesRegex(ValueError, "receipts_directory_symlink"):
            self.make_gateway(link)
        with self.assertRaisesRegex(ValueError, "receipts_directory_invalid"):
            self.make_gateway(str(gateway.REPO))

    def test_changed_model_file_refuses_inference_and_leaves_catalog(self):
        with open(self.paths[KHIPU], "ab") as handle:
            handle.write(b"x")
        self.assertEqual(self.request(), (503, {"error": "model_file_changed"}))
        self.untouched(KHIPU)
        self.assertEqual(self.receipts(), [])
        self.assertEqual([row["id"] for row in self.request("GET", "/v1/models")[1]["data"]], [RECEIPTAGENT])
        self.assertEqual(self.request(model=RECEIPTAGENT)[0], 200)


if __name__ == "__main__":
    unittest.main()
