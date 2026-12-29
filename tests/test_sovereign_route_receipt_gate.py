# SPDX-License-Identifier: Apache-2.0
"""POST routing must not generate on opt-out or release unreceipted output."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

import szl_governed_infer as governed
import szl_llm_registry as registry
import szl_operator_auth as operator_auth

_OPERATOR = "fixture-operator-secret-not-real"


@pytest.fixture(autouse=True)
def _operator_key(monkeypatch):
    monkeypatch.setenv(operator_auth.OPERATOR_KEY_ENV, _OPERATOR)


def _client(*, authorized=True) -> TestClient:
    app = FastAPI()
    registry.register(app)
    client = TestClient(app)
    if authorized:
        client.headers.update({"Authorization": "Bearer " + _OPERATOR})
    return client


def test_anonymous_route_is_blocked_before_harness_or_provider(monkeypatch):
    import szl_model_harness as harness

    def forbidden(*_args, **_kwargs):
        raise AssertionError("anonymous request reached an effect path")

    monkeypatch.setattr(harness, "apply", forbidden)
    monkeypatch.setattr(registry, "sovereign_mesh_matrix", forbidden)
    for body in ({"prompt": "no effect", "model_id": registry._SOVEREIGN_BACKEND_ID},
                 {"prompt": "no harness", "harness_profile_id": "szl-honest-operator"}):
        response = _client(authorized=False).post(
            "/api/a11oy/v1/llm/route", json=body)
        assert response.status_code == 401
        assert response.json()["status"] == "BLOCKED"


def test_requested_harness_exception_does_not_fall_back_to_plain_route(monkeypatch):
    import szl_model_harness as harness

    def broken_harness(*_args, **_kwargs):
        raise RuntimeError("private harness diagnostic")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("plain route ran after requested harness failure")

    monkeypatch.setattr(harness, "apply", broken_harness)
    monkeypatch.setattr(registry, "sovereign_mesh_matrix", forbidden)
    response = _client().post(
        "/api/a11oy/v1/llm/route",
        json={"prompt": "do not fall back", "harness_profile_id": "szl-honest-operator"},
    )
    assert response.status_code == 503
    assert response.json()["status"] == "UNAVAILABLE"
    assert "private harness diagnostic" not in response.text


def test_explicit_non_sovereign_opt_out_never_probes_or_generates(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("sovereign mesh touched after explicit opt-out")

    monkeypatch.setattr(registry, "sovereign_mesh_matrix", forbidden)
    monkeypatch.setattr(registry, "sovereign_mesh_generate", forbidden)
    response = _client().post(
        "/api/a11oy/v1/llm/route",
        json={"prompt": "use the selected cloud route",
              "model_id": "claude_sonnet_4_6", "prefer_local": False},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["model_selected"]["model_id"] == "claude_sonnet_4_6"
    assert "[HONEST STUB]" in body["response"] or "[CONFIGURED_UNVERIFIED]" in body["response"]


def test_conflicting_explicit_sovereign_and_opt_out_is_blocked(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("conflicting request touched the sovereign mesh")

    monkeypatch.setattr(registry, "sovereign_mesh_matrix", forbidden)
    monkeypatch.setattr(registry, "sovereign_mesh_generate", forbidden)
    response = _client().post(
        "/api/a11oy/v1/llm/route",
        json={"prompt": "contradiction", "model_id": registry._SOVEREIGN_BACKEND_ID,
              "prefer_local": False},
    )
    assert response.status_code == 400
    assert response.json()["status"] == "BLOCKED"


@pytest.mark.parametrize("receipt_failure", ["returned", "raised", "inconsistent", "missing_hash"])
def test_generated_text_is_withheld_when_receipt_cannot_verify(
        monkeypatch, receipt_failure):
    private_text = "PRIVATE_PROVIDER_OUTPUT_SENTINEL"
    private_url = "https://private-tunnel.example.invalid/v1"
    private_token = "private-gateway-token-123456789"
    canonical = registry._SOVEREIGN_MODEL_TAG
    for name in ("A11OY_BRAIN_URL", "A11OY_MODEL_BASE_URL",
                 "A11OY_SOVEREIGN_GATEWAY_URL", "SZL_SOVEREIGN_NODES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SZL_LOCAL_LLM_URL", private_url)
    monkeypatch.setenv("SZL_LOCAL_LLM_MODEL", canonical)
    monkeypatch.setenv("A11OY_SOVEREIGN_GATEWAY_KEY", private_token)
    monkeypatch.setattr(registry, "_FORUM_LOG", [])
    calls = []

    def metadata_and_generation(url, *, method="GET", body=None, timeout=4.0):
        calls.append((method, url))
        if url.endswith("/api/tags"):
            return {"models": [{"name": canonical}]}, None
        if url.endswith("/api/generate"):
            return {"response": private_text, "eval_count": 1}, None
        return None, "unexpected fixture route"

    monkeypatch.setattr(registry, "_http_json", metadata_and_generation)
    receipt_calls = []

    def failed_receipt(*_args, **_kwargs):
        receipt_calls.append(True)
        if receipt_failure == "raised":
            raise OSError("fixture ledger unavailable " + private_token)
        if receipt_failure == "inconsistent":
            return {"ok": False, "inference_receipted": True,
                    "receipt_hash": "unverified-hash",
                    "reason": "fixture replay did not verify " + private_url}
        if receipt_failure == "missing_hash":
            return {"ok": True, "inference_receipted": True,
                    "reason": "fixture omitted receipt hash " + private_url}
        return {"ok": False, "inference_receipted": False,
                "reason": "fixture replay did not verify " + private_url}

    monkeypatch.setattr(governed, "record_provider_generation", failed_receipt)
    response = _client().post(
        "/api/a11oy/v1/llm/route",
        json={"prompt": "withhold if no receipt",
              "model_id": registry._SOVEREIGN_BACKEND_ID},
    )
    assert response.status_code == 503
    body = response.json()
    assert receipt_calls == [True]
    assert sum(url.endswith("/api/tags") for _method, url in calls) == 1
    assert sum(url.endswith("/api/generate") for _method, url in calls) == 1
    assert body["generated"] is True  # compute happened; never claim otherwise
    assert body["inference_receipted"] is False
    assert body["operational"] is False
    assert body["label"] == "REACHABLE_UNRECEIPTED"
    assert body["response"].startswith("[UNAVAILABLE]")
    assert "raw" not in body["local"]
    serialized = json.dumps(body)
    assert private_text not in serialized
    assert private_url not in serialized
    assert private_token not in serialized
    assert "private-tunnel.example.invalid" not in serialized
    assert private_text not in json.dumps(registry._FORUM_LOG[-1])
    assert private_url not in json.dumps(registry._FORUM_LOG[-1])
    assert private_token not in json.dumps(registry._FORUM_LOG[-1])


@pytest.mark.parametrize("native, reply, error", [
    (True, {"response": " \t\n", "done": True}, None),
    (True, {"response": 42}, None),
    (True, {"response": "PARTIAL", "done": False}, None),
    (True, {"response": "PARTIAL", "done": 1}, None),
    (True, {"response": "PARTIAL", "done": True, "done_reason": "length"}, None),
    (True, {"response": "PARTIAL", "error": "PRIVATE_DIAGNOSTIC"}, None),
    (True, {"response": "PARTIAL", "model": "wrong-model"}, None),
    (True, {"thinking": "PARTIAL", "done": True}, None),
    (True, None, "TIMEOUT"),
    (True, None, "NETWORK_FAILURE"),
    (True, None, "INVALID_JSON"),
    (False, {"choices": []}, None),
    (False, {"choices": [None]}, None),
    (False, {"choices": [{"message": {"content": "   "}}]}, None),
    (False, {"choices": [{"message": {"content": ["PARTIAL"]}}]}, None),
    (False, {"choices": [{"message": {"content": "PARTIAL"},
                          "finish_reason": "length"}]}, None),
    (False, {"choices": [{"message": {"content": "PARTIAL"},
                          "finish_reason": None}]}, None),
    (False, {"choices": [{"message": {"content": "PARTIAL", "refusal": "no"}}]}, None),
    (False, {"choices": [{"message": {"content": "PARTIAL"}}],
             "error": "PRIVATE_DIAGNOSTIC"}, None),
    (False, {"choices": [{"message": {"content": "PARTIAL"}}],
             "model": "wrong-model"}, None),
    (False, None, "TIMEOUT"),
])
def test_unverified_generation_never_replays_or_writes_receipt(
        monkeypatch, native, reply, error):
    model = registry._SOVEREIGN_MODEL_TAG
    base = "https://private-generation.example.invalid"
    monkeypatch.setenv("SZL_LOCAL_LLM_MODEL", model)
    monkeypatch.setattr(registry, "_FORUM_LOG", [])
    monkeypatch.setattr(registry, "sovereign_mesh_matrix", lambda: {
        "any_reachable": True, "node_count": 1, "reachable_count": 1,
        "selected": {"base_url": base, "served_models": [model],
                     "api_style": "ollama /api" if native else "openai /v1"},
    })
    calls, receipts = [], []

    def provider(url, *, method="GET", body=None, timeout=4.0):
        calls.append((method, url))
        return reply, error

    monkeypatch.setattr(registry, "_http_json", provider)
    monkeypatch.setattr(governed, "record_provider_generation",
                        lambda *a, **kw: receipts.append(True))
    response = _client().post(
        "/api/a11oy/v1/llm/route",
        json={"prompt": "PRIVATE_PROMPT", "model_id": registry._SOVEREIGN_BACKEND_ID},
    )
    path = "/api/generate" if native else "/v1/chat/completions"
    assert calls == [("POST", base + path)]
    assert receipts == []
    assert response.status_code == 503
    body = response.json()
    assert body["reachable"] is True
    assert body["generated"] is body["operational"] is body["inference_receipted"] is False
    assert body["response"].startswith("[UNAVAILABLE]")
    for marker in ("PARTIAL", "PRIVATE_DIAGNOSTIC", "PRIVATE_PROMPT", base):
        assert marker not in response.text
        assert marker not in json.dumps(registry._FORUM_LOG[-1])


@pytest.mark.parametrize("native", [True, False])
@pytest.mark.parametrize("terminal", [True, False])
def test_generate_uses_catalog_dialect_once_and_preserves_text(monkeypatch, native, terminal):
    model = registry._SOVEREIGN_MODEL_TAG
    base = "https://generation.example.invalid"
    text = "  real fixture output\n"
    calls = []

    def provider(url, *, method="GET", body=None, timeout=4.0):
        calls.append((method, url))
        if url.endswith("/api/tags"):
            if native:
                return {"models": [{"name": model}]}, None
            return None, "HTTP_STATUS:404"
        if url.endswith("/v1/models"):
            return {"data": [{"id": model}]}, None
        request = json.loads(body)
        assert request["model"] == model and request["stream"] is False
        if native:
            assert request["prompt"] == "test"
            response = {"model": model, "response": text, "eval_count": 7}
            if terminal:
                response.update(done=True, done_reason="stop")
            return response, None
        assert request["messages"] == [{"role": "user", "content": "test"}]
        choice = {"message": {"content": text}}
        if terminal:
            choice["finish_reason"] = "stop"
        return {"model": model, "choices": [choice], "usage": {"completion_tokens": 7}}, None

    monkeypatch.setenv("SZL_LOCAL_LLM_MODEL", model)
    monkeypatch.setattr(registry, "_http_json", provider)
    result = registry.sovereign_generate("test", base=base)
    expected = [("GET", base + "/api/tags")]
    if not native:
        expected.append(("GET", base + "/v1/models"))
    expected.append(("POST", base + ("/api/generate" if native else "/v1/chat/completions")))
    assert calls == expected
    assert result["live"] is result["wired"] is result["generated"] is True
    assert result["inference_receipted"] is False
    assert result["text"] == text
    assert result["raw"] == ({"eval_count": 7} if native else {"usage": {"completion_tokens": 7}})


@pytest.mark.parametrize("reply, valid", [
    ({"response": "PARTIAL", "done": False}, False),
    ({"response": "PARTIAL", "done_reason": "length"}, False),
    ({"response": "PARTIAL", "error": "PRIVATE_DIAGNOSTIC"}, False),
    ({"response": "PARTIAL", "model": "unexpected"}, False),
    ({"response": "   "}, False),
    ({"response": " complete ", "done": True, "eval_count": 5}, True),
])
def test_grounded_inference_requires_complete_native_text(monkeypatch, reply, valid):
    import szl_provider_http as transport

    base = "https://generation.example.invalid"
    monkeypatch.setenv("SZL_LOCAL_LLM_URL", base)
    monkeypatch.setenv("SZL_LOCAL_LLM_MODEL", registry._SOVEREIGN_MODEL_TAG)
    calls = []

    def send(url, **kwargs):
        calls.append((url, kwargs["method"], kwargs["max_redirects"], kwargs["success_status"]))
        return reply, None

    monkeypatch.setattr(transport, "http_json", send)
    answer = governed._sovereign_answer("query", [])
    assert calls == [(base + "/api/generate", "POST", 0, 200)]
    assert answer["available"] is valid
    assert answer["text"] == ("complete" if valid else None)
    assert answer["tokens"] == (5 if valid else 0)
    assert "PARTIAL" not in json.dumps(answer)
    assert "PRIVATE_DIAGNOSTIC" not in json.dumps(answer)


def test_registry_never_follows_generation_redirects(monkeypatch):
    calls = []

    def send(url, **kwargs):
        calls.append((kwargs["method"], kwargs["max_redirects"], kwargs["success_status"]))
        return None, "REDIRECT_LIMIT_EXCEEDED"

    monkeypatch.setattr(registry, "_bounded_http_json", send)
    result = registry.sovereign_generate(
        "test", base="https://generation.example.invalid",
        model=registry._SOVEREIGN_MODEL_TAG, api_style="ollama /api")
    assert calls == [("POST", 0, 200)]
    assert result["generated"] is result["live"] is False
    assert result["text"] is None
