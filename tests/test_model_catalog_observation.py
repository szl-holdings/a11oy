# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Synthetic catalog regressions: no credentials, provider requests, or inference."""

import asyncio
import json
from types import SimpleNamespace

import pytest

import a11oy_code_orchestrator as orchestrator
import szl_provider_http as provider_http
from ayllu.model_binding import second_brain_binding


BASE = "https://provider.invalid/v1"
REAL_HTTP_JSON = provider_http.http_json


@pytest.fixture
def provider(monkeypatch):
    state = {
        "base": BASE,
        "authorization": "Bearer synthetic-catalog-header",
        "payload": {"data": [{"id": "khipu:latest"}]},
        "error": None,
        "calls": [],
        "header_calls": [],
    }
    monkeypatch.setattr(orchestrator, "_sovereign_base_url", lambda: state["base"])
    monkeypatch.setattr(
        orchestrator, "forge_profile_model_map",
        lambda: dict(orchestrator._FORGE_PROFILE_DEFAULTS))

    def headers(*, is_local=False):
        state["header_calls"].append(is_local)
        assert is_local is True
        return {
            "Authorization": state["authorization"],
            "Content-Type": "application/json",
        }

    def forbidden_hf_token():
        raise AssertionError("local metadata must not resolve HF credentials")

    def http_json(url, **kwargs):
        state["calls"].append((url, kwargs))
        if url.endswith("/models"):
            return state["payload"], state["error"]
        if url.endswith("/api/show"):
            return {"details": {"format": "gguf"}, "template": "synthetic"}, None
        if url.endswith("/api/tags"):
            return {"models": [{"name": "khipu:latest", "digest": "a" * 64}]}, None
        raise AssertionError("unexpected synthetic metadata target")

    monkeypatch.setattr(orchestrator, "_inference_headers", headers)
    monkeypatch.setattr(orchestrator, "_resolve_hf_token", forbidden_hf_token)
    monkeypatch.setattr(provider_http, "http_json", http_json)
    return state


def test_authorized_catalog_uses_completion_headers_and_preserves_unbound(provider):
    assert orchestrator._serving_base() == (BASE, True)
    attestation = orchestrator.attest_local_model("BrainNavigator-v1")
    status = orchestrator.forge_profile_runtime_status()
    assert attestation["available"] is True
    assert attestation["state"] == "TAG_ATTESTED_ARTIFACT_UNBOUND"
    assert attestation["artifact_binding"] == "UNBOUND"
    assert attestation["served_model"] == "khipu:latest"
    assert attestation["model_details"] == {
        "format": "gguf", "family": None, "parameter_size": None,
        "quantization_level": None,
    }
    assert status["profiles"]["BrainNavigator-v1"]["available"] is True
    assert "catalog_denial_http_status" not in status
    assert "catalog_denial_http_status" not in attestation
    assert status["catalog_scope"] == "CONFIGURED_LOCAL_PROVIDER"
    assert status["base_url"] == BASE
    for _url, request in provider["calls"]:
        assert request["headers"] == {
            "Authorization": provider["authorization"],
            "Content-Type": "application/json",
        }
        assert request["max_redirects"] == 0
        assert request["allow_private"] is True
        assert request["max_response_bytes"] == 4 * 1024 * 1024
    assert all(provider["header_calls"])
    assert provider["authorization"] not in json.dumps([attestation, status])


@pytest.mark.parametrize("error,expected", [
    ("HTTP_STATUS:401", "MODEL_CATALOG_UNAUTHORIZED"),
    ("HTTP_STATUS:403", "MODEL_CATALOG_UNAUTHORIZED"),
    ("INVALID_JSON", "MODEL_CATALOG_MALFORMED"),
    ("TIMEOUT", "MODEL_CATALOG_UNAVAILABLE"),
    ("NETWORK_FAILURE", "MODEL_CATALOG_UNAVAILABLE"),
    ("HTTP_STATUS:503", "MODEL_CATALOG_UNAVAILABLE"),
    ("unknown raw diagnostic content", "MODEL_CATALOG_UNAVAILABLE"),
])
def test_catalog_failure_is_unknown_inventory_and_keeps_remote_authority(
    provider, error, expected,
):
    provider["payload"] = None
    provider["error"] = error
    assert orchestrator._serving_base() == (orchestrator.HF_ROUTER_BASE, False)
    attestation = orchestrator.attest_local_model("BrainNavigator-v1")
    status = orchestrator.forge_profile_runtime_status()
    for observation in (attestation, status):
        assert observation["catalog_state"] == expected
        assert observation["catalog_scope"] == "CONFIGURED_LOCAL_PROVIDER"
        assert observation["local_endpoint"] is False
        assert observation["base_url"] == orchestrator.HF_ROUTER_BASE
        assert observation["served_model_count"] is None
        assert "served_models_sha256" not in observation
        assert error not in json.dumps(observation)
        assert provider["authorization"] not in json.dumps(observation)
    assert attestation["state"] == expected
    assert attestation["available"] is False
    assert status["profiles"]["BrainNavigator-v1"]["state"] == expected
    assert status["profiles"]["BrainNavigator-v1"]["served_model"] is None
    assert all(url.endswith("/models") for url, _request in provider["calls"])
    binding = second_brain_binding(backend_status={"forge_profiles": status},
                                   rag_status={"built": True})
    denial = {"HTTP_STATUS:401": 401, "HTTP_STATUS:403": 403}.get(error)
    for observation in (status, attestation, binding["profile"]):
        if denial is None:
            assert "catalog_denial_http_status" not in observation
        else:
            assert observation["catalog_denial_http_status"] == denial
            assert type(observation["catalog_denial_http_status"]) is int
    assert binding["ready_for_grounded_navigation"] is False
    assert binding["live_grounded_turn_verified_this_request"] is False


@pytest.mark.parametrize("payload", [
    None, [], {}, {"data": None}, {"data": {}}, {"data": "provider text"},
    {"data": [{"id": 3}]}, {"data": [{}]}, {"data": [""]},
    {"data": [{"id": "khipu:latest"}, None]},
    {"data": None, "models": ["khipu:latest"]},
])
def test_malformed_catalog_never_becomes_a_valid_partial_inventory(provider, payload):
    provider["payload"] = payload
    attestation = orchestrator.attest_local_model("BrainNavigator-v1")
    assert attestation["state"] == "MODEL_CATALOG_MALFORMED"
    assert attestation["served_model_count"] is None
    assert attestation["available"] is False
    assert "served_models_sha256" not in attestation


@pytest.mark.parametrize("payload", [
    {"data": []}, {"models": []},
    {"data": [], "models": ["khipu:latest"]},
    {"data": [{"id": "Khipu:latest"}]},
    {"data": [{"id": " khipu:latest"}]},
    {"models": ["khipu:latest "]},
])
def test_valid_catalog_requires_the_exact_tag_including_case_and_whitespace(provider, payload):
    provider["payload"] = payload
    attestation = orchestrator.attest_local_model("BrainNavigator-v1")
    assert attestation["catalog_state"] == "MODEL_CATALOG_OBSERVED"
    assert attestation["state"] == "MODEL_TAG_MISSING"
    assert attestation["available"] is False
    assert isinstance(attestation["served_model_count"], int)
    assert len(attestation["served_models_sha256"]) == 64


def test_unexpected_provider_exception_does_not_escape_public_diagnostics(provider, monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise RuntimeError("synthetic private exception https://private.invalid Authorization")

    monkeypatch.setattr(provider_http, "http_json", unavailable)
    attestation = orchestrator.attest_local_model("BrainNavigator-v1")
    assert attestation["state"] == "MODEL_CATALOG_UNAVAILABLE"
    serialized = json.dumps(attestation)
    assert "synthetic private exception" not in serialized
    assert "private.invalid" not in serialized
    assert "Authorization" not in serialized


def test_catalog_auth_is_resolved_per_observation_without_stale_failure(provider):
    provider["error"] = "HTTP_STATUS:401"
    assert orchestrator._local_endpoint_reachable(BASE) is False
    provider["authorization"] = "Bearer synthetic-rotated-header"
    provider["error"] = None
    assert orchestrator._local_endpoint_reachable(BASE) is True
    assert [request["headers"]["Authorization"] for _url, request in provider["calls"]] == [
        "Bearer synthetic-catalog-header", "Bearer synthetic-rotated-header",
    ]


@pytest.mark.parametrize("configured", [
    "", "https://router.huggingface.co/v1",
    "https://ROUTER.HUGGINGFACE.CO/v1",
    "https://ROUTER.HUGGINGFACE.CO./v1",
    "https://provider.invalid/router.huggingface.co/v1",
])
def test_excluded_configured_base_never_receives_local_or_hf_credentials(provider, configured):
    provider["base"] = configured
    status = orchestrator.forge_profile_runtime_status()
    assert orchestrator._serving_base() == (orchestrator.HF_ROUTER_BASE, False)
    assert status["local_endpoint"] is False
    assert status["catalog_state"] == "LOCAL_ENDPOINT_UNAVAILABLE"
    assert status["base_url"] == orchestrator.HF_ROUTER_BASE
    assert provider["calls"] == []
    assert provider["header_calls"] == []


def test_metadata_credentials_are_never_resolved_for_a_different_base(provider):
    state, models = orchestrator._local_model_catalog_observation(
        "https://other-provider.invalid/v1")
    assert (state, models) == ("LOCAL_ENDPOINT_UNAVAILABLE", None)
    assert provider["calls"] == []
    assert provider["header_calls"] == []


@pytest.mark.parametrize("base", [
    "https://provider.invalid/proxy/v1",
    "https://provider.invalid/v1?tenant=synthetic",
])
def test_scoped_provider_catalog_does_not_authorize_origin_root_metadata(provider, base):
    provider["base"] = base
    attestation = orchestrator.attest_local_model("BrainNavigator-v1")
    assert attestation["available"] is True
    assert attestation["artifact_binding"] == "UNBOUND"
    assert attestation["show_state"] == "UNAVAILABLE"
    assert [url for url, _request in provider["calls"]] == [base + "/models"]


def test_authenticated_catalog_refuses_redirect_without_contacting_destination(provider, monkeypatch):
    validated = []
    requested = []
    closed = []

    def validate(url, **_kwargs):
        validated.append(url)
        assert url == BASE + "/models"
        return SimpleNamespace(origin=("https", "provider.invalid", 443)), None

    def request_once(_target, **kwargs):
        requested.append(kwargs)
        response = SimpleNamespace(
            status=302, getheader=lambda _name: "https://other-provider.invalid/models",
            close=lambda: None)
        connection = SimpleNamespace(close=lambda: closed.append(True))
        # The real _request_once hands over every connection with its deadline
        # guard attached; without one, http_json never reaches the redirect check.
        connection._szl_deadline_guard = provider_http._SocketDeadline(
            None, kwargs["deadline"])
        return response, connection, None

    reasons = []

    def observed_http_json(*args, **kwargs):
        result = REAL_HTTP_JSON(*args, **kwargs)
        reasons.append(result[1])
        return result

    monkeypatch.setattr(provider_http, "http_json", observed_http_json)
    monkeypatch.setattr(provider_http, "_validate_target", validate)
    monkeypatch.setattr(provider_http, "_request_once", request_once)
    attestation = orchestrator.attest_local_model("BrainNavigator-v1")
    assert attestation["state"] == "MODEL_CATALOG_UNAVAILABLE"
    assert reasons == ["REDIRECT_LIMIT_EXCEEDED"]
    assert validated == [BASE + "/models"]
    assert len(requested) == len(closed) == 1
    assert requested[0]["headers"]["Authorization"] == provider["authorization"]


def test_generic_document_call_remains_unauthenticated_with_existing_redirect_default(provider):
    orchestrator._endpoint_json(BASE + "/models", allow_private=True)
    _url, request = provider["calls"][0]
    assert request["headers"] is None
    assert request["max_redirects"] == 2
    assert provider["header_calls"] == []


@pytest.mark.parametrize("profile_state,expected", [
    ("MODEL_TAG_MISSING", "UNAVAILABLE_MODEL_TAG_MISSING"),
    ("MODEL_CATALOG_UNAUTHORIZED", "UNAVAILABLE_MODEL_CATALOG_UNAUTHORIZED"),
    ("MODEL_CATALOG_MALFORMED", "UNAVAILABLE_MODEL_CATALOG_MALFORMED"),
    ("MODEL_CATALOG_UNAVAILABLE", "UNAVAILABLE_MODEL_CATALOG_UNAVAILABLE"),
    ("LOCAL_ENDPOINT_UNAVAILABLE", "UNAVAILABLE_LOCAL_MODEL_ENDPOINT"),
    ("untrusted provider text", "UNAVAILABLE_MODEL_CATALOG_UNAVAILABLE"),
])
@pytest.mark.parametrize("index_ready", [True, False])
def test_second_brain_preserves_catalog_reason_and_independent_index_gate(
    profile_state, expected, index_ready,
):
    result = second_brain_binding(
        backend_status={"forge_profiles": {"profiles": {"BrainNavigator-v1": {
            "available": False, "state": profile_state,
        }}}},
        rag_status={"built": index_ready},
    )
    assert result["state"] == (expected if index_ready else "UNAVAILABLE_MODEL_AND_INDEX")
    assert result["ready_for_grounded_navigation"] is False
    assert result["profile"]["artifact_binding"] == "UNBOUND"
    assert result["promotion_state"] == "BLOCKED_ARTIFACT_AND_EVAL_GATES"
    assert result["memory"]["built"] is index_ready
    assert "untrusted provider text" not in json.dumps(result)


@pytest.mark.parametrize("catalog_state,denial,reason", [
    ("MODEL_CATALOG_MALFORMED", None, "MODEL_CATALOG_MALFORMED"),
    ("MODEL_CATALOG_UNAVAILABLE", None, "MODEL_CATALOG_UNAVAILABLE"),
    ("LOCAL_ENDPOINT_UNAVAILABLE", None, "LOCAL_ENDPOINT_UNAVAILABLE"),
    ("MODEL_CATALOG_MALFORMED", 403, "MODEL_CATALOG_UNAUTHORIZED"),
    ("MODEL_CATALOG_OBSERVED", None, "MODEL_CATALOG_UNAVAILABLE"),  # invalid count
    (["untrusted"], None, "MODEL_CATALOG_UNAVAILABLE"),
])
@pytest.mark.parametrize("stale_state", ["MODEL_TAG_MISSING", "MODEL_CATALOG_UNAUTHORIZED"])
@pytest.mark.parametrize("built", [True, False])
def test_catalog_failure_takes_precedence_over_stale_profile(
    catalog_state, denial, reason, stale_state, built,
):
    catalog = {
        "catalog_state": catalog_state, "catalog_denial_http_status": denial,
        "served_model_count": None,
        "profiles": {"BrainNavigator-v1": {
            "state": stale_state, "available": False, "served_model": None,
            "expected_model": "khipu:latest", "catalog_state": "MODEL_CATALOG_OBSERVED",
        }},
    }
    result = second_brain_binding(
        backend_status={"forge_profiles": catalog}, rag_status={"built": built},
    )
    profile = result["profile"]
    assert profile["availability_state"] == reason
    assert "catalog_denial_http_status" not in profile
    assert profile["exact_tag_observed"] is False
    assert profile["served_model"] is None
    assert result["ready_for_grounded_navigation"] is False
    expected = ("UNAVAILABLE_LOCAL_MODEL_ENDPOINT" if reason == "LOCAL_ENDPOINT_UNAVAILABLE"
                else "UNAVAILABLE_" + reason)
    assert result["state"] == (expected if built else "UNAVAILABLE_MODEL_AND_INDEX")


@pytest.mark.parametrize("scope, override", [
    ("profile", {"served_model": "different:latest"}),
    ("profile", {"served_model": None}),
    ("profile", {"expected_model": "", "served_model": ""}),
    ("profile", {"expected_model": " tag ", "served_model": " tag "}),
    ("profile", {"catalog_state": "MODEL_CATALOG_UNAVAILABLE"}),
    ("profile", {"state": "MODEL_TAG_MISSING"}),
    ("profile", {"state": None}),
    ("catalog", {"catalog_state": "MODEL_CATALOG_UNAUTHORIZED"}),
    ("catalog", {"catalog_denial_http_status": 403}),
    ("catalog", {"served_model_count": 0}),
    ("catalog", {"served_model_count": True}),
    ("catalog", {"profiles": ["invalid"]}),
    ("catalog", {"profiles": {"BrainNavigator-v1": ["invalid"]}}),
    ("backend", {"forge_profiles": ["invalid"]}),
])
def test_second_brain_rejects_contradictory_catalog(provider, scope, override):
    catalog = orchestrator.forge_profile_runtime_status()
    backend = {"forge_profiles": catalog}
    row = catalog["profiles"]["BrainNavigator-v1"]
    assert row["available"] is True
    {"backend": backend, "catalog": catalog, "profile": row}[scope].update(override)
    result = second_brain_binding(backend_status=backend, rag_status={"built": True})
    assert result["profile"]["exact_tag_observed"] is False
    assert result["profile"]["served_model"] is None
    if override.get("catalog_denial_http_status") == 403:
        assert result["state"] == "UNAVAILABLE_MODEL_CATALOG_UNAUTHORIZED"
        assert "catalog_denial_http_status" not in result["profile"]
    assert result["ready_for_grounded_navigation"] is False
    assert result["memory"]["built"] is True
    assert result["profile"]["artifact_binding"] == "UNBOUND"
    assert len(provider["calls"]) == 1


@pytest.mark.parametrize("shared_match", [True, False])
def test_second_brain_shared_tag_must_agree_across_profiles(provider, shared_match):
    catalog = orchestrator.forge_profile_runtime_status()
    row = catalog["profiles"]["BrainNavigator-v1"]
    other = row.copy()
    if not shared_match:
        other.update(available=False, served_model=None, state="MODEL_TAG_MISSING")
    catalog["profiles"]["another"] = other
    result = second_brain_binding(
        backend_status={"forge_profiles": catalog}, rag_status={"built": True},
    )
    assert result["profile"]["exact_tag_observed"] is shared_match
    assert result["ready_for_grounded_navigation"] is shared_match
    assert result["profile"]["served_model"] == ("khipu:latest" if shared_match else None)
    assert len(provider["calls"]) == 1


@pytest.mark.parametrize("built", [True, False, 1, 0, None, "true", "false", [1], {"built": True}])
def test_second_brain_independent_index_requires_boolean(provider, built):
    catalog = orchestrator.forge_profile_runtime_status()
    result = second_brain_binding(
        backend_status={"forge_profiles": catalog}, rag_status={"built": built},
    )
    assert result["profile"]["exact_tag_observed"] is True
    assert result["memory"]["built"] is (built is True)
    assert result["ready_for_grounded_navigation"] is (built is True)
    assert result["state"] == (
        "READY_FOR_GROUNDED_NAVIGATION_ARTIFACT_UNBOUND" if built is True
        else "UNAVAILABLE_INDEX_NOT_BUILT"
    )
    assert result["promotion_state"] == "BLOCKED_ARTIFACT_AND_EVAL_GATES"
    assert len(provider["calls"]) == 1


@pytest.mark.parametrize("available", ["false", "true", 1, {}, ["true"]])
def test_second_brain_requires_literal_true_availability(available):
    result = second_brain_binding(
        backend_status={"forge_profiles": {"profiles": {"BrainNavigator-v1": {
            "available": available,
        }}}},
        rag_status={"built": True},
    )
    assert result["profile"]["exact_tag_observed"] is False
    assert result["ready_for_grounded_navigation"] is False
    assert result["state"] == "UNAVAILABLE_MODEL_CATALOG_UNAVAILABLE"
    assert result["promotion_state"] == "BLOCKED_ARTIFACT_AND_EVAL_GATES"


@pytest.mark.parametrize("catalog_state,profile_state,denial", [
    ("MODEL_CATALOG_UNAUTHORIZED", "MODEL_CATALOG_UNAUTHORIZED", "401"),
    ("MODEL_CATALOG_UNAUTHORIZED", "MODEL_CATALOG_UNAUTHORIZED", 403.0),
    ("MODEL_CATALOG_UNAUTHORIZED", "MODEL_CATALOG_UNAUTHORIZED", 500),
    ("MODEL_CATALOG_UNAUTHORIZED", "MODEL_CATALOG_UNAUTHORIZED", {"origin": "private.invalid"}),
    ("MODEL_CATALOG_UNAVAILABLE", "MODEL_CATALOG_UNAUTHORIZED", 401),
    ("MODEL_CATALOG_UNAUTHORIZED", "MODEL_TAG_MISSING", 403),
])
def test_second_brain_omits_untrusted_or_stale_denial(catalog_state, profile_state, denial):
    status = {"catalog_state": catalog_state, "catalog_denial_http_status": denial,
              "profiles": {"BrainNavigator-v1": {"available": False, "state": profile_state}}}
    binding = second_brain_binding(backend_status={"forge_profiles": status}, rag_status={})
    assert binding["state"] == "UNAVAILABLE_MODEL_AND_INDEX"
    assert "catalog_denial_http_status" not in binding["profile"]
    assert "private.invalid" not in json.dumps(binding)


@pytest.fixture
def protected_gateway(monkeypatch):
    monkeypatch.setenv("A11OY_BRAIN_URL", "https://provider.invalid")
    monkeypatch.setenv("A11OY_MODEL_CF_ACCESS_ORIGIN", "https://provider.invalid")
    monkeypatch.setenv("A11OY_MODEL_CF_ACCESS_CLIENT_ID", "synthetic-client")
    monkeypatch.setenv("A11OY_MODEL_CF_ACCESS_CLIENT_SECRET", "synthetic-access")
    monkeypatch.setenv("A11OY_MODEL_API_KEY", "synthetic-model")
    monkeypatch.setenv("A11OY_GPU_TOKEN", "synthetic-gpu")
    monkeypatch.setenv("HF_TOKEN", "synthetic-hf")
    monkeypatch.setattr(orchestrator, "forge_profile_model_map",
                        lambda: dict(orchestrator._FORGE_PROFILE_DEFAULTS))
    state = SimpleNamespace(
        calls=[], receipts=[], catalog={"data": [{"id": "khipu:latest"}]},
        catalog_error=None, post_error=None,
        answer={"model": "khipu:latest", "usage": {"completion_tokens": 3},
                "choices": [{"finish_reason": "stop",
                             "message": {"role": "assistant", "content": "fixture response"}}]})

    def http_json(url, **kwargs):
        state.calls.append((url, kwargs))
        if url == BASE + "/models":
            return state.catalog, state.catalog_error
        if url == BASE + "/chat/completions":
            return state.answer, state.post_error
        pytest.fail("unexpected protected URL")

    def forbidden(*args, **kwargs):
        pytest.fail("protected turn entered legacy routing")

    monkeypatch.setattr(provider_http, "http_json", http_json)
    monkeypatch.setattr(orchestrator, "_emit_turn_receipt", lambda *args: state.receipts.append(args))
    for name in ("_get_client", "_inference_headers", "_resolve_hf_token", "route"):
        monkeypatch.setattr(orchestrator, name, forbidden)
    return state


def _forge_turn(profile="BrainNavigator-v1", limit=8):
    return asyncio.run(orchestrator.agent_model_complete(
        [{"role": "user", "content": "fixture"}], local_profile=profile, max_tokens=limit))


@pytest.mark.parametrize("suffix", ["", "/", "/v1", "/v1/"])
def test_protected_profile_one_origin_one_tag_no_native_or_legacy(monkeypatch, protected_gateway, suffix):
    state = protected_gateway
    monkeypatch.setenv("A11OY_BRAIN_URL", "https://provider.invalid" + suffix)
    assert orchestrator._serving_base() == (orchestrator.HF_ROUTER_BASE, False)
    status = orchestrator.forge_profile_runtime_status()
    assert status["base_url"] is None
    assert status["profiles"]["BrainNavigator-v1"]["available"] is True
    assert len(state.calls) == 1 and not state.receipts
    state.calls.clear()
    result = _forge_turn()
    assert result["stub"] is False and result["text"] == "fixture response"
    assert result["model_identity_state"] == "EXACT_ATTESTED_TAG"
    assert result["model_attestation"]["artifact_binding"] == "UNBOUND"
    assert state.receipts == [("fixture response", "khipu:latest", False, False)]
    assert [(url, req["method"]) for url, req in state.calls] == [
        (BASE + "/models", "GET"), (BASE + "/chat/completions", "POST")]
    for _, req in state.calls:
        assert req["headers"] == {"CF-Access-Client-Id": "synthetic-client",
                                  "CF-Access-Client-Secret": "synthetic-access",
                                  "Authorization": "Bearer synthetic-model"}
        assert req["max_redirects"] == 0 and req["allow_private"] is False
    post = state.calls[-1][1]
    assert post["timeout"] <= 30
    assert json.loads(post["body"]) == {
        "messages": [{"role": "user", "content": "fixture"}], "model": "khipu:latest",
        "max_tokens": 8, "temperature": 0.4, "stream": False}
    assert "synthetic-" not in json.dumps([result, status, state.receipts])


@pytest.mark.parametrize("name,value", [
    ("A11OY_MODEL_CF_ACCESS_CLIENT_ID", None), ("A11OY_MODEL_CF_ACCESS_CLIENT_SECRET", ""),
    ("A11OY_MODEL_CF_ACCESS_ORIGIN", "https://other.invalid"),
    ("A11OY_BRAIN_URL", "https://provider.invalid/v1//"),
    ("A11OY_BRAIN_URL", "https://provider.invalid?x=1"),
    ("A11OY_BRAIN_URL", " http://provider.invalid"), ("A11OY_BRAIN_URL", ""),
    ("A11OY_MODEL_API_KEY", "bad header"),
])
def test_protected_configuration_refuses_without_network(monkeypatch, protected_gateway, name, value):
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    assert orchestrator.forge_profile_runtime_status()["served_model_count"] is None
    result = _forge_turn()
    assert result["stub"] and result["text"] is None
    assert not protected_gateway.calls and "synthetic-" not in json.dumps(result)


@pytest.mark.parametrize("error", ["HTTP_STATUS:401", "HTTP_STATUS:403", "REDIRECT_LIMIT_EXCEEDED",
                                   "TIMEOUT", "private diagnostic"])
def test_protected_denial_prevents_post_and_fallback(protected_gateway, error):
    protected_gateway.catalog_error = error
    result = _forge_turn()
    assert result["stub"] and result["text"] is None
    assert len(protected_gateway.calls) == 1 and error not in json.dumps(result)
    att = result["model_attestation"]
    assert att["served_model_count"] is None and att["base_url"] is None
    if error.startswith("HTTP_STATUS"):
        assert att["catalog_denial_http_status"] == int(error[-3:])


@pytest.mark.parametrize("catalog", [
    {"models": ["khipu:latest"]}, {"data": ["khipu:latest"]}, {"data": []},
    {"data": [{"id": "Khipu:latest"}]}, {"data": [{"id": "khipu:latest"}, {"id": " bad"}]},
])
def test_protected_catalog_without_valid_exact_tag_refuses(protected_gateway, catalog):
    protected_gateway.catalog = catalog
    assert _forge_turn()["stub"] is True
    assert len(protected_gateway.calls) == 1


@pytest.mark.parametrize("bad", [
    {"model": None}, {"model": "Khipu:latest"}, {"model": "khipu:latest "},
    {"usage": None}, {"usage": {"completion_tokens": 9}}, {"usage": {"completion_tokens": True}},
    {"usage": {"completion_tokens": 3, "prompt_tokens": 2, "total_tokens": 7}},
    {"choices": []}, {"choices": [{"finish_reason": "length"}]}, {"error": "private diagnostic"},
])
def test_protected_invalid_completion_rejects_without_retry(protected_gateway, bad):
    protected_gateway.answer.update(bad)
    result = _forge_turn()
    assert result["stub"] and result["text"] is None and len(protected_gateway.calls) == 2
    assert "fixture response" not in json.dumps(result)
    assert "private diagnostic" not in json.dumps(result)


@pytest.mark.parametrize("error", ["HTTP_STATUS:403", "REDIRECT_LIMIT_EXCEEDED", "TIMEOUT"])
def test_protected_post_failure_does_not_retry(protected_gateway, error):
    protected_gateway.post_error = error
    result = _forge_turn()
    assert result["stub"] and result["text"] is None and len(protected_gateway.calls) == 2
    assert error not in json.dumps(result)


@pytest.mark.parametrize("profile,limit", [(None, 8), ("unknown", 8), ("BrainNavigator-v1", 2049)])
def test_invalid_protected_profile_or_budget_never_sends(protected_gateway, profile, limit):
    assert _forge_turn(profile, limit)["stub"] is True
    assert not protected_gateway.calls


def test_protected_second_brain_surfaces_catalog_refusal(monkeypatch, protected_gateway):
    from ayllu import backend, model_binding

    protected_gateway.catalog_error = "HTTP_STATUS:401"
    monkeypatch.setattr(model_binding, "persona_binding",
                        lambda persona: {"primary_profile": "BrainNavigator-v1"})
    monkeypatch.setattr(orchestrator, "agent_rag_context",
                        lambda *args, **kwargs: {"ready": True, "handles": [], "evidence": []})
    result = asyncio.run(backend.model_complete("system", "fixture"))
    assert result["stub"] and result["text"] is None
    assert result["model_attestation"]["catalog_denial_http_status"] == 401
    assert "catalog" in result["honesty"] and "citation_validation" not in result["grounding"]
    assert len(protected_gateway.calls) == 1


@pytest.mark.parametrize("failure", ["retrieval", "post", "wrong_tag", "missing_tag"])
def test_refused_turn_cannot_reconcile_catalog_tag_as_actual_model(monkeypatch, protected_gateway, failure):
    from ayllu import backend
    from ayllu.loop import run_turn
    from ayllu.personas import get_persona

    state = protected_gateway
    monkeypatch.setattr(orchestrator, "agent_rag_context", lambda *args, **kwargs: {
        "ready": failure != "retrieval", "handles": [], "evidence": []})
    if failure == "post":
        state.post_error = "HTTP_STATUS:403"
    elif failure == "wrong_tag":
        state.answer["model"] = "untrusted-model"
    elif failure == "missing_tag":
        state.answer.pop("model")
    turn = asyncio.run(run_turn(get_persona("Maskaq"), "fixture", model_complete=backend.model_complete))
    assert turn["stub"] is True and turn["model"] is None and turn["answer"] is None
    binding = turn["model_binding"]
    assert binding["attested_served_model"] == "khipu:latest"
    assert binding["actual_model"] is None and binding["model_identity_reconciled"] is False
    assert len(state.calls) == (1 if failure == "retrieval" else 2)
    assert "fixture response" not in json.dumps(turn) and "untrusted-model" not in json.dumps(turn)


def test_access_rotation_is_picked_up_between_turns_only(monkeypatch, protected_gateway):
    previous = provider_http.http_json

    def rotate_after_catalog(url, **kwargs):
        response = previous(url, **kwargs)
        if url.endswith("/models"):
            monkeypatch.setenv("A11OY_MODEL_CF_ACCESS_CLIENT_SECRET", "synthetic-rotated")
        return response

    monkeypatch.setattr(provider_http, "http_json", rotate_after_catalog)
    assert _forge_turn()["stub"] is False
    assert _forge_turn()["stub"] is False
    assert [req["headers"]["CF-Access-Client-Secret"] for _, req in protected_gateway.calls] == [
        "synthetic-access", "synthetic-access", "synthetic-rotated", "synthetic-rotated"]


def test_protected_status_distinguishes_generic_router_from_forge(monkeypatch, protected_gateway):
    from ayllu import backend

    monkeypatch.setattr(orchestrator, "_resolve_hf_token", lambda: "synthetic-hf")
    protected_gateway.catalog_error = "HTTP_STATUS:403"
    status = backend.backend_status()
    assert status["mode_scope"] == "GENERIC_ROUTER"
    assert status["forge_profiles"]["protected_catalog"] is True
    assert status["forge_profiles"]["catalog_state"] == "MODEL_CATALOG_UNAUTHORIZED"
    assert len(protected_gateway.calls) == 1 and not protected_gateway.receipts


@pytest.mark.parametrize("method", ["GET", "POST", "ABSTENTION"])
def test_cancelled_profile_turn_interrupts_active_transport(monkeypatch, protected_gateway, method):
    import socket
    import threading
    import time

    started = threading.Event()
    stopped = threading.Event()
    previous = provider_http.http_json

    def stalled(url, **kwargs):
        if kwargs["method"] != ("GET" if method == "ABSTENTION" else method):
            return previous(url, **kwargs)
        client, peer = socket.socketpair()
        with client, peer:
            guard = provider_http._SocketDeadline(client, time.monotonic() + 5)
            try:
                guard.refresh_timeout()
                started.set()
                client.recv(1)
                return None, "TIMEOUT"
            finally:
                guard.cancel()
                stopped.set()

    async def cancel_turn():
        if method == "ABSTENTION":
            from ayllu import backend

            monkeypatch.setattr(orchestrator, "agent_rag_context", lambda *a, **k: {"ready": False})
            turn = backend.model_complete("system", "fixture", persona="Maskaq")
        else:
            turn = orchestrator.agent_model_complete(
                [{"role": "user", "content": "fixture"}], local_profile="BrainNavigator-v1")
        task = asyncio.create_task(turn)
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(stopped.wait, 1)

    monkeypatch.setattr(provider_http, "http_json", stalled)
    asyncio.run(cancel_turn())
    assert len(protected_gateway.calls) == (1 if method == "POST" else 0)
    assert not protected_gateway.receipts


def test_cancellable_https_connect_uses_pinned_address_and_original_tls_name():
    import socket
    from contextlib import nullcontext
    from unittest.mock import Mock, patch

    raw = Mock(spec=socket.socket)
    raw.connect.side_effect = BlockingIOError()
    raw.getsockopt.return_value = 0
    tls = Mock(spec=provider_http.ssl.SSLSocket)
    context = Mock(spec=provider_http.ssl.SSLContext)
    context.wrap_socket.return_value = tls
    selector = Mock()
    selector.select.return_value = [(None, 2)]
    conn = provider_http._PinnedHTTPSConnection(
        "provider.invalid", "93.184.216.34", 443, timeout=3, context=context)

    def connect():
        # Only stub socket creation in this worker after the event loop exists.
        with patch.object(provider_http.socket, "socket", return_value=raw), patch.object(
                provider_http.selectors, "DefaultSelector",
                return_value=nullcontext(selector)):
            conn.connect()

    try:
        asyncio.run(provider_http.cancellable_call(connect))
        raw.connect.assert_called_once_with(("93.184.216.34", 443))
        context.wrap_socket.assert_called_once_with(
            raw, server_hostname="provider.invalid", do_handshake_on_connect=False)
        tls.do_handshake.assert_called_once()
    finally:
        conn.close()
