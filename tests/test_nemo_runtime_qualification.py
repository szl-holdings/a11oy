# SPDX-License-Identifier: Apache-2.0
"""Offline qualification tests for the SZL-Nemo Ollama runtime contract.

These tests never contact Ollama. They pin the two evidence boundaries that
matter for promotion: the exact upstream manifest must match, and an execution
failure must never be converted into synthetic model output.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

import a11oy_nemo_core as nemo


EXPECTED_UPSTREAM = nemo.NEMO_EXPECTED_REGISTRY_MANIFEST_SHA256
SERVED_DIGEST = "0d7777be553e3a9000b0a6d266936184f64cef1d5e567a85b74c418cf79d8c27"


def _tags(*, upstream_digest=EXPECTED_UPSTREAM, include_served=True):
    models = [{
        "name": nemo.NEMO_UPSTREAM_OLLAMA_MODEL,
        "digest": upstream_digest,
    }]
    if include_served:
        models.append({
            "name": nemo.NEMO_SERVED_MODEL,
            "digest": SERVED_DIGEST,
        })
    return {"models": models}


def test_runtime_ready_requires_exact_upstream_and_derived_tag(monkeypatch):
    calls = []

    def fake_ollama(path, payload=None, timeout_s=8.0):
        calls.append((path, payload, timeout_s))
        return _tags()

    monkeypatch.setattr(nemo, "_ollama_json", fake_ollama)
    status = nemo.nemo_runtime_status()

    assert calls == [("/api/tags", None, 8.0)]
    assert status["state"] == "READY"
    assert status["upstream_manifest_match"] is True
    assert status["upstream_registry_manifest_sha256"] == EXPECTED_UPSTREAM
    assert status["served_model_digest"] == SERVED_DIGEST
    assert status["szl_fine_tuned"] is False
    assert status["training_state"] == "NOT_FINE_TUNED"


def test_runtime_refuses_wrong_upstream_manifest(monkeypatch):
    monkeypatch.setattr(
        nemo, "_ollama_json",
        lambda *_args, **_kwargs: _tags(upstream_digest="f" * 64),
    )
    status = nemo.nemo_runtime_status()

    assert status["state"] == "UNAVAILABLE"
    assert status["upstream_manifest_match"] is False
    assert status["served_model_digest"] == SERVED_DIGEST


def test_runtime_refuses_missing_derived_recipe_tag(monkeypatch):
    monkeypatch.setattr(
        nemo, "_ollama_json",
        lambda *_args, **_kwargs: _tags(include_served=False),
    )
    status = nemo.nemo_runtime_status()

    assert status["state"] == "UNAVAILABLE"
    assert status["upstream_manifest_match"] is True
    assert status["served_model_digest"] is None


def test_runtime_transport_failure_is_honest_unavailable(monkeypatch):
    def down(*_args, **_kwargs):
        raise ConnectionError("offline fixture")

    monkeypatch.setattr(nemo, "_ollama_json", down)
    status = nemo.nemo_runtime_status()

    assert status["state"] == "UNAVAILABLE"
    assert status["error_type"] == "ConnectionError"
    assert status["served_model_digest"] is None
    assert status["upstream_manifest_match"] is False
    assert "no model output is fabricated" in status["honesty"].lower()


def test_infer_execute_true_returns_measured_generation_without_promotion(monkeypatch):
    runtime = {
        "schema": "szl.nemo.runtime-status/v1",
        "state": "READY",
        "served_model": "szl-nemo:latest",
        "served_model_digest": SERVED_DIGEST,
        "upstream_registry_manifest_sha256": EXPECTED_UPSTREAM,
        "szl_fine_tuned": False,
        "training_state": "NOT_FINE_TUNED",
    }
    measured = {
        "state": "ANSWERED_UNVERIFIED",
        "answer": "fixture answer",
        "answer_sha256": "a" * 64,
        "observed_model": "szl-nemo:latest",
        "quality_state": "UNVERIFIED_MODEL_OUTPUT",
        "training_state": "NOT_FINE_TUNED",
    }
    observed = {}

    monkeypatch.setattr(nemo, "nemo_runtime_status", lambda: dict(runtime))

    def fake_generate(query, supplied_runtime):
        observed["query"] = query
        observed["runtime"] = supplied_runtime
        return dict(measured)

    monkeypatch.setattr(nemo, "_live_nemo_generate", fake_generate)
    result = nemo.infer("identify yourself", top_k=1, execute=True)

    assert observed == {"query": "identify yourself", "runtime": runtime}
    assert result["execution_requested"] is True
    assert result["execution_state"] == "ANSWERED_UNVERIFIED"
    assert result["generation"] == measured
    assert result["generation"]["quality_state"] == "UNVERIFIED_MODEL_OUTPUT"
    assert result["generation"]["training_state"] == "NOT_FINE_TUNED"
    assert result["receipt"]["signed"] is False


def test_live_generate_disables_hidden_thinking_channel(monkeypatch):
    runtime = {
        "state": "READY",
        "served_model": "szl-nemo:latest",
        "served_model_digest": SERVED_DIGEST,
        "upstream_registry_manifest_sha256": EXPECTED_UPSTREAM,
    }
    calls = []

    def fake_ollama(path, payload=None, timeout_s=8.0):
        calls.append((path, payload, timeout_s))
        if path == "/api/tags":
            return _tags()
        return {
            "model": runtime["served_model"],
            "done": True,
            "done_reason": "stop",
            "response": "measured answer",
            "eval_count": 3,
            "eval_duration": 1,
            "load_duration": 2,
        }

    monkeypatch.setattr(nemo, "_ollama_json", fake_ollama)
    generation = nemo._live_nemo_generate("identify yourself", runtime)

    assert calls[0][0] == "/api/generate"
    assert calls[0][1]["think"] is False
    assert calls[0][1]["stream"] is False
    assert calls[0][2] == 180.0
    assert generation["answer"] == "measured answer"
    assert generation["observed_model"] == runtime["served_model"]
    assert generation["quality_state"] == "UNVERIFIED_MODEL_OUTPUT"


def test_infer_execute_true_fails_closed_when_runtime_unavailable(monkeypatch):
    runtime = {
        "schema": "szl.nemo.runtime-status/v1",
        "state": "UNAVAILABLE",
        "served_model": "szl-nemo:latest",
        "served_model_digest": None,
        "upstream_manifest_match": False,
        "szl_fine_tuned": False,
        "training_state": "NOT_FINE_TUNED",
    }
    transport_called = False

    monkeypatch.setattr(nemo, "nemo_runtime_status", lambda: dict(runtime))

    def forbidden_transport(*_args, **_kwargs):
        nonlocal transport_called
        transport_called = True
        raise AssertionError("transport must not run when identity is unavailable")

    monkeypatch.setattr(nemo, "_ollama_json", forbidden_transport)
    result = nemo.infer("do not fabricate", top_k=1, execute=True)

    assert transport_called is False
    assert result["execution_state"] == "UNAVAILABLE"
    assert result["generation"] is None
    assert result["runtime_error_type"] == "RuntimeError"
    assert "no fallback or demo answer was fabricated" in result["skeleton_note"].lower()


@pytest.mark.parametrize("variant", [
    "wrong-recipe", "duplicate", "remote-host", "remote-model", "conflicting-name",
])
def test_bad_inventory_never_admits_generation(monkeypatch, variant):
    data = _tags()
    recipe = data["models"][1]
    if variant == "wrong-recipe":
        recipe["digest"] = "a" * 64
    elif variant == "duplicate":
        data["models"].append(recipe.copy())
    elif variant == "remote-host":
        recipe["remote_host"] = "https://example.invalid"
    elif variant == "remote-model":
        data["models"][0]["remote_model"] = "hosted"
    else:
        recipe["model"] = "different:latest"
    calls = []

    def read(path, *args, **kwargs):
        calls.append(path)
        return data

    monkeypatch.setattr(nemo, "_ollama_json", read)
    plan = nemo.infer("audit policy", execute=True)
    assert calls == ["/api/tags"]
    assert plan["runtime"]["recipe_manifest_match"] is False
    assert plan["execution_state"] == "UNAVAILABLE"
    assert plan["generation"] is None


def test_manifest_match_is_not_gpu_evidence(monkeypatch):
    monkeypatch.setattr(nemo, "_ollama_json", lambda *args: _tags())
    runtime = nemo.nemo_runtime_status()
    assert runtime["recipe_manifest_match"] is True
    assert runtime["expected_recipe_sha256"] == SERVED_DIGEST
    local = nemo.tiers_view(runtime)["tiers"][0]
    assert local["recipe_available"] is True
    assert local["sovereign"] is local["gpu_reachable"] is False
    assert local["node_serving_now"] is None
    assert local["gpu_probe"] == "NOT_PROBED"


@pytest.mark.parametrize("overrides", [
    {"done": False}, {"done": "true"}, {"done_reason": "length"},
    {"done_reason": None}, {"response": "   "}, {"model": "wrong:latest"},
    {"tool_calls": [{"name": "unexpected"}]}, {"error": "failed"},
    {"remote_host": "https://example.invalid"},
])
def test_reject_partial_or_misdirected_output(monkeypatch, overrides):
    def read(path, *args, **kwargs):
        if path == "/api/tags":
            return _tags()
        return {"model": nemo.NEMO_SERVED_MODEL, "response": "sentinel partial",
                "done": True, "done_reason": "stop", **overrides}

    monkeypatch.setattr(nemo, "_ollama_json", read)
    plan = nemo.infer("audit policy", execute=True)
    assert plan["execution_state"] == "UNAVAILABLE"
    assert plan["generation"] is None
    assert "sentinel partial" not in str(plan)


def test_recheck_inventory_after_answer(monkeypatch):
    calls = []

    def read(path, *args, **kwargs):
        calls.append(path)
        if path == "/api/tags":
            return _tags(include_served=len(calls) == 1)
        return {"model": nemo.NEMO_SERVED_MODEL, "response": "uncertain",
                "done": True, "done_reason": "stop"}

    monkeypatch.setattr(nemo, "_ollama_json", read)
    plan = nemo.infer("audit policy", execute=True)
    assert calls == ["/api/tags", "/api/generate", "/api/tags"]
    assert plan["execution_state"] == "UNAVAILABLE"
    assert plan["generation"] is None


def test_ambiguous_json_rejected():
    with pytest.raises(ValueError):
        nemo._unique_json([("done", False), ("done", True)])


def test_invalid_endpoint_is_not_returned(monkeypatch):
    monkeypatch.setattr(nemo, "NEMO_OLLAMA_URL", "http://invalid.example/path")
    runtime = nemo.nemo_runtime_status()
    assert runtime["state"] == "UNAVAILABLE"
    assert runtime["endpoint"] is None


def _app():
    from starlette.applications import Starlette

    app = Starlette()
    nemo.register(app)
    return app


@pytest.mark.parametrize("prefix", ["/v1/nemo", "/api/a11oy/v1/nemo"])
def test_http_read_and_execute_contract(monkeypatch, prefix):
    from starlette.testclient import TestClient

    called = []

    def fake(query, **kwargs):
        called.append((query, kwargs["top_k"], kwargs["execute"]))
        return {"execution_requested": kwargs["execute"]}

    monkeypatch.setattr(nemo, "infer", fake)
    monkeypatch.setattr(nemo, "_ollama_json", lambda *args: _tags())
    with TestClient(_app()) as client:
        path = prefix + "/infer"
        for method in ("GET", "HEAD"):
            r = client.request(method, path + "?q=demo&execute=true")
            assert r.status_code == 405 and r.headers["allow"] == "POST"
        for bad in ([], {}, {"q": 1}, {"q": "demo", "top_k": "bad"},
                    {"q": "demo", "execute": "maybe"}):
            assert client.post(path, json=bad).status_code == 400
        assert not called
        diag = client.get(prefix + "/_diag")
        assert diag.headers["cache-control"] == "no-store"
        body = diag.json()
        assert body["checked_at"]
        assert body["runtime"] == body["tiers"]["tiers"][0]["probe_note"]
        assert client.post(path, json={"goal": "plan", "execute": False}).status_code == 200
        assert client.post(path, json={"query": "go", "top_k": 1}).status_code == 200
        assert called == [("plan", 2, False), ("go", 1, True)]


@pytest.mark.parametrize("prefix", ["/v1/nemo", "/api/a11oy/v1/nemo"])
def test_actions_require_explicit_object_posts_even_with_spa(monkeypatch, prefix):
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    calls = []

    def operation(name):
        def run(*args, **kwargs):
            calls.append(name)
            return {"operation": name}
        return run

    async def spa(request):
        return PlainTextResponse("fallback")

    for name in ("govern_route", "nemo_code", "self_improve", "infer"):
        monkeypatch.setattr(nemo, name, operation(name))
    app = _app()
    app.router.routes.append(Route("/{path:path}", spa, methods=["GET"]))
    with TestClient(app) as client:
        assert client.get(prefix + "/selfimprove/history").status_code == 200
        for action in ("route", "code", "selfimprove", "infer"):
            path = prefix + "/" + action
            for method in ("GET", "HEAD"):
                response = client.request(method, path + "?query=demo")
                assert response.status_code == 405 and response.headers["allow"] == "POST"
                assert response.headers["cache-control"] == "no-store"
            for body in (b"", b"{", b"null", b"[]", b'{"q":"a","q":"b"}'):
                assert client.post(path, content=body).status_code == 400
        for name, data in [
            ("route", {"top_k": 0}), ("route", {"query": ["topic"]}),
            ("route", {"pi_bandwidth_hz": "NaN"}), ("route", {"pi_bandwidth_hz": False}),
            ("code", {"lang": [1]}), ("code", {"intensity": "unknown"}),
            ("code", {"intent": 1}), ("selfimprove", {"reflection": {}}),
        ]:
            assert client.post(prefix + "/" + name, json={"query": "demo", **data}).status_code == 400
        assert calls == []
        for action, body in [("route", {"q": "topic"}), ("code", {"goal": "review"}),
                             ("selfimprove", {}), ("infer", {"q": "plan", "execute": False})]:
            response = client.post(prefix + "/" + action, json=body)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
        assert calls == ["govern_route", "nemo_code", "self_improve", "infer"]


def test_code_plan_uses_repository_restraint_and_caller_signer(monkeypatch):
    import szl_restraint

    signed = []

    def signer(payload):
        signed.append(payload.get("kind") or payload.get("schema"))
        return {"signed": False, "honesty": "unsigned test fixture"}

    def no_network(*args, **kwargs):
        pytest.fail("in-process restraint must not fall through to HTTP")

    monkeypatch.setattr(nemo.urllib.request, "urlopen", no_network)
    assert nemo._restraint_mod() is szl_restraint
    decision = nemo._restraint_evaluate("simplify a function", lang="py", sign_fn=signer)
    assert decision["integration"] == "in-process import (szl_restraint.evaluate)"
    assert decision["status"] == "LIVE"
    assert decision["signed_receipt"]["signed"] is False
    assert signed == ["restraint.decision"]


def test_concurrent_iterations_share_one_slot_across_aliases(monkeypatch):
    import httpx

    entered, release = threading.Event(), threading.Event()

    def iteration(**kwargs):
        entered.set()
        assert release.wait(5)
        return {"iteration": 1}

    monkeypatch.setattr(nemo, "self_improve", iteration)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()),
                                     base_url="http://testserver") as client:
            first = asyncio.create_task(client.post("/v1/nemo/selfimprove", json={}))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                second = await client.post("/api/a11oy/v1/nemo/selfimprove", json={})
                assert second.status_code == 429
                assert second.headers["retry-after"] == "5"
                assert (await client.get("/v1/nemo/selfimprove/history")).status_code == 200
            finally:
                release.set()
                assert (await first).status_code == 200
            assert (await client.post("/v1/nemo/selfimprove", json={})).status_code == 200

    asyncio.run(exercise())


def test_busy_generation_does_not_block_diagnostics_or_queue_work(monkeypatch):
    import httpx

    entered, release = threading.Event(), threading.Event()

    def blocking(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return {"state": "complete"}

    monkeypatch.setattr(nemo, "infer", blocking)
    monkeypatch.setattr(nemo, "_ollama_json", lambda *args: _tags())

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()),
                                     base_url="http://testserver") as client:
            first = asyncio.create_task(client.post("/v1/nemo/infer", json={"q": "first"}))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                second = await client.post("/api/a11oy/v1/nemo/infer", json={"q": "second"})
                assert second.status_code == 429
                assert (await client.get("/v1/nemo/_diag")).status_code == 200
            finally:
                release.set()
                assert (await first).status_code == 200
            assert (await client.post("/v1/nemo/infer", json={"q": "third"})).status_code == 200

    asyncio.run(exercise())


def test_loopback_http_contract_and_redirect_refusal(monkeypatch):
    """Run the real transport on ephemeral loopback, without a model or external calls."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import json
    from starlette.testclient import TestClient

    calls = []

    class Fixture(BaseHTTPRequestHandler):
        redirect = False

        def respond(self, value):
            raw = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            calls.append(self.path)
            if self.redirect and self.path == "/api/tags":
                self.send_response(302)
                self.send_header("Location", "/unexpected")
                self.end_headers()
                return
            self.respond(_tags())

        def do_POST(self):
            calls.append(self.path)
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.respond({"model": req["model"], "response": "fixture answer",
                          "done": True, "done_reason": "stop"})

    with HTTPServer(("127.0.0.1", 0), Fixture) as server:
        monkeypatch.setattr(nemo, "NEMO_OLLAMA_URL", f"http://127.0.0.1:{server.server_port}")
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with TestClient(_app()) as client:
                r = client.post("/v1/nemo/infer", json={"q": "audit policy"})
                assert r.json()["execution_state"] == "ANSWERED_UNVERIFIED"
                assert calls == ["/api/tags", "/api/generate", "/api/tags"]
                Fixture.redirect = True
                diag = client.get("/v1/nemo/_diag").json()
                assert diag["runtime"]["state"] == "UNAVAILABLE"
                assert "/unexpected" not in calls
        finally:
            server.shutdown()
            worker.join(timeout=2)
