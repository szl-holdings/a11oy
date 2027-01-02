import asyncio
import base64
import hashlib
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

import a11oy_ayllu
import a11oy_code_orchestrator as orchestrator
import szl_yupaq_compute
from ayllu.model_binding import family_binding, persona_binding, second_brain_binding
from ayllu.personas import ROSTER


ROOT = Path(__file__).resolve().parents[1]


def _client(namespace: str = "a11oy") -> TestClient:
    app = FastAPI()
    a11oy_ayllu.register(app, ns=namespace)
    return TestClient(app)


def _payload(envelope: dict) -> dict:
    return json.loads(base64.b64decode(envelope["payload"]).decode("utf-8"))


def test_all_personas_map_once_to_declared_forge_profiles():
    family = json.loads((ROOT / "model_release/szl-forge-family.json").read_text())
    release_binding = json.loads((
        ROOT / "model_release/szl-ayllu-binding.json").read_text())
    declared = {profile["profile_id"] for profile in family["profiles"]}
    profile_states = {
        profile["profile_id"]: profile["state"] for profile in family["profiles"]
    }
    binding = family_binding()
    mappings = binding["personas"]
    assert {item["persona"] for item in mappings} == {p.name for p in ROSTER}
    assert len(mappings) == len(ROSTER) == 11
    assert {item["primary_profile"] for item in mappings} <= declared
    assert {
        profile
        for item in mappings
        for profile in item["supporting_profiles"]
    } <= declared
    assert all(
        item["profile_state"] == profile_states[item["primary_profile"]]
        for item in mappings
    )
    assert binding["runtime_backend_is_profile_pinned"] is False
    assert binding["hard_boundaries"]["personas_are_separate_weights"] is False
    assert release_binding["schema_version"] == binding["schema"]
    assert release_binding["profile_states"] == profile_states
    assert release_binding["profile_states"]["ReceiptAgent-v1"] == (
        "ARTIFACT_BYTES_RECONCILED_MEASURED_NOT_PROMOTED"
    )
    assert release_binding["profile_states"]["BrainNavigator-v1"] == (
        "GGUF_AND_SERVED_ARTIFACT_BINDING_UNVERIFIED"
    )
    assert release_binding["profile_mappings"] == {
        item["persona"]: item["primary_profile"] for item in mappings
    }
    ayllu_surface = next(
        item for item in family["interface_surfaces"]
        if item["surface_id"] == "A11oy-Ayllu")
    assert ayllu_surface["state"] == "COUNCIL_RUNTIME_NOT_MODEL"


def test_ayllu_compute_authority_is_proposal_only_and_allowlisted():
    binding = family_binding(namespace="union")
    assert binding["family_id"] == "SZL-Forge-1.5B"
    assert binding["binding_state"] == "PROFILE_AWARE_LOCAL_ROUTING_ARTIFACT_BINDING_PARTIAL"
    assert binding["compute"]["capabilities_endpoint"].startswith(
        "/api/union/v1/compute/")
    assert set(binding["compute"]["allowed_operations"]) == set(
        szl_yupaq_compute.OPERATIONS)
    hard = binding["hard_boundaries"]
    assert hard["tool_dispatch_active"] is False
    assert hard["can_execute_external_actions"] is False
    assert hard["can_approve_own_proposal"] is False
    assert hard["can_sign_own_evidence"] is False
    assert hard["can_self_certify_correctness"] is False
    yupaq = persona_binding("Yupaq")
    assert yupaq["authority"] == "PROPOSAL_ONLY"
    assert set(yupaq["compute_operations"]) == set(szl_yupaq_compute.OPERATIONS)


def test_original_tensor_replay_is_scoped_to_published_bytes():
    runtime = second_brain_binding(rag_status={"built": True})
    profile = runtime["profile"]
    replay = profile["original_tensor_replay"]
    assert replay["state"] == "MEASURED_ORIGINAL_TENSOR_BYTES"
    assert replay["revision"] == "8e93459585d75908b78e6eff181d6d396542d835"
    tensors = replay["tensors"]
    assert set(tensors) == {"merged_checkpoint", "original_lora_adapter"}
    assert tensors["merged_checkpoint"]["path"] == "model.safetensors"
    assert tensors["original_lora_adapter"]["path"] == "adapter/adapter_model.safetensors"
    assert replay["receipt_verification"]["basename_and_bytes_digests_match_training_receipt"]
    assert replay["gguf_binding_verified"] is False
    assert replay["served_model_identity_verified"] is False
    assert replay["promotion_authorized"] is False
    assert profile["artifact_binding"] == "UNBOUND"
    assert runtime["live_grounded_turn_verified_this_request"] is False
    assert runtime["ready_for_grounded_navigation"] is False
    assert runtime["promotion_state"] == "BLOCKED_ARTIFACT_AND_EVAL_GATES"


def test_second_brain_refuses_modified_original_tensor_replay(tmp_path, monkeypatch):
    from ayllu import model_binding

    relpath = "model_release/szl-khipu-second-brain.json"
    policy = json.loads((ROOT / relpath).read_text())
    replay = policy["components"]["navigator_profile"]["original_tensor_replay"]
    replay["tensors"]["original_lora_adapter"]["path"] = "adapter_model.safetensors"
    target = tmp_path / relpath
    target.parent.mkdir()
    target.write_text(json.dumps(policy))
    monkeypatch.setattr(model_binding, "_INVENTORY_ROOT", tmp_path)
    profile = second_brain_binding()["profile"]
    assert profile["original_tensor_replay"] == {"state": "UNAVAILABLE"}
    assert profile["artifact_binding"] == "UNBOUND"


def test_second_brain_is_a_compound_model_not_a_false_weight_claim():
    manifest = json.loads((
        ROOT / "model_release/szl-khipu-second-brain.json").read_text())
    runtime = second_brain_binding(
        namespace="braincheck",
        backend_status={
            "forge_profiles": {
                "catalog_state": "MODEL_CATALOG_OBSERVED",
                "served_model_count": 1,
                "profiles": {
                    "BrainNavigator-v1": {
                        "expected_model": "khipu:latest",
                        "served_model": "khipu:latest",
                        "available": True,
                        "catalog_state": "MODEL_CATALOG_OBSERVED",
                        "state": "EXACT_TAG_OBSERVED_ARTIFACT_UNBOUND",
                    }
                }
            }
        },
        rag_status={
            "built": True,
            "document_count": 575,
            "chunk_count": 575,
            "brain_handle_count": 17,
            "training_authority_rows": 0,
            "integrity_state": "VERIFIED_ON_REHYDRATE",
            "generation_id": "test-generation",
        },
        signer_ready=True,
    )
    assert runtime["ready_for_grounded_navigation"] is True
    assert runtime["state"] == "READY_FOR_GROUNDED_NAVIGATION_ARTIFACT_UNBOUND"
    assert runtime["live_grounded_turn_verified_this_request"] is False
    assert runtime["signer_ready_this_request"] is True
    assert runtime["hard_boundaries"]["index_is_model_weights"] is False
    assert runtime["training_boundary"]["raw_brain_nodes_admitted_to_gradients"] == 0
    assert runtime["memory"]["brain_handle_count"] == 17
    assert runtime["memory"]["brain_handle_count_source"] == "RUNTIME_RAG_STATUS"
    current_m1 = json.loads((
        ROOT / "model_release/m1/corpus-ingestion-manifest.json").read_text())
    current_rows = current_m1["ledgers"]["brain_nodes"]["rows"]
    assert type(current_rows) is int and current_rows > 0
    assert manifest["brain_training_policy"]["raw_nodes_observed"] == current_rows
    assert runtime["training_boundary"]["raw_brain_nodes_observed"] == (
        manifest["brain_training_policy"]["raw_nodes_observed"]
    )
    assert runtime["training_boundary"]["raw_brain_nodes_observation_source"] == (
        "model_release/szl-khipu-second-brain.json"
        "#brain_training_policy.raw_nodes_observed"
    )
    assert runtime["training_boundary"]["raw_brain_nodes_observation_state"] == "OBSERVED"
    assert runtime["training_boundary"]["current_inventory_evidence"]["ledger_sha256"] == (
        current_m1["ledgers"]["brain_nodes"]["sha256"]
    )
    assert runtime["training_boundary"]["current_inventory_evidence"]["execution_authority"] is False
    assert runtime["training_boundary"][
        "raw_brain_nodes_observed_is_runtime_index_count"
    ] is False
    assert runtime["memory"]["training_authority_rows"] == 0
    assert runtime["memory"]["integrity_state"] == "VERIFIED_ON_REHYDRATE"
    assert runtime["training_boundary"]["admission_engine"] == (
        "szl_brain_training_admission.py")
    assert runtime["training_boundary"]["current_state"] == (
        "ROW_LEVEL_ADMISSION_ENGINE_IMPLEMENTED_CURRENT_RAW_ROWS_QUARANTINED")
    assert runtime["grounding"]["ask_endpoint"].startswith(
        "/api/braincheck/v1/ayllu/")
    assert manifest["claims_boundary"]["raw_node_count_is_parameter_count"] is False
    assert manifest["brain_training_policy"]["admission_engine"] == (
        "szl_brain_training_admission.py")
    policy = manifest["brain_training_policy"]
    assert policy["candidate_schema"] == "szl.brain-training-candidate.v2"
    assert "content" in policy["candidate_required_inputs"]
    assert "canonical_status" in policy["derived_decision_fields"]
    assert "canonical_state" not in policy["candidate_required_inputs"]
    for item in policy["current_inventory_evidence"].values():
        path = ROOT / item["path"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["file_sha256"]
    assert manifest["components"]["navigator_profile"]["authority"] == (
        "PROPOSE_RETRIEVAL_PLAN_ONLY")


def test_roster_manifest_and_binding_endpoint_expose_same_family_contract():
    client = _client("bindingtest")
    roster = client.get("/api/bindingtest/v1/ayllu/roster").json()
    endpoint = client.get("/api/bindingtest/v1/ayllu/model-binding").json()
    manifest = client.get("/api/bindingtest/v1/ayllu/council/manifest").json()
    assert roster["model_family"]["family_id"] == endpoint["family_id"]
    assert manifest["model_family"]["family_id"] == endpoint["family_id"]
    for value in (roster["model_family"], endpoint, manifest["model_family"]):
        assert value["compute"]["capabilities_endpoint"].startswith(
            "/api/bindingtest/v1/compute/")
        assert value["runtime_backend_is_profile_pinned"] is False


def test_ask_receipt_binds_profile_intent_without_relabeling_actual_model(monkeypatch):
    async def fake_complete(*_args, **kwargs):
        return {
            "text": "bounded proposal",
            "model": "router-observed-model",
            "stub": False,
            "timeout": False,
            "token_budget": kwargs["max_tokens"],
            "timeout_s": kwargs["timeout_s"],
        }

    monkeypatch.setattr(a11oy_ayllu._backend, "model_complete", fake_complete)
    a11oy_ayllu._ASK_BUCKET._hits.clear()
    a11oy_ayllu._LOUNGE.feed.clear()
    response = _client().post("/api/a11oy/v1/ayllu/ask", json={
        "persona": "Yupaq",
        "prompt": "Draft a typed inventory proposal",
    })
    assert response.status_code == 200
    body = response.json()
    turn = body["turn"]
    assert turn["model"] == "router-observed-model"
    assert turn["loop"]["tool_dispatch"] is False
    assert turn["model_binding"]["primary_profile"] == "ReceiptAgent-v1"
    assert turn["model_binding"]["actual_model"] == "router-observed-model"
    receipt = _payload(body["receipt"])
    digest = hashlib.sha256(json.dumps(
        turn["model_binding"], sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode("utf-8")).hexdigest()
    assert receipt["model_binding_sha256"] == digest
    assert receipt["profile_intent"] == "ReceiptAgent-v1"
    assert receipt["model"] == "router-observed-model"
    assert receipt["output_sha256"] == hashlib.sha256(
        turn["answer"].encode("utf-8")).hexdigest()
    assert a11oy_ayllu._LOUNGE.feed == []


def test_local_fallback_receipt_uses_effective_served_model_identity(monkeypatch):
    async def fake_call(_client, _model, _payload):
        return {"choices": [{"message": {"content": "local"}}]}

    monkeypatch.setattr(orchestrator, "_call_model", fake_call)
    monkeypatch.setattr(
        orchestrator, "_serving_base", lambda: ("http://127.0.0.1:11434/v1", True))
    monkeypatch.setattr(
        orchestrator, "_map_model_for_local", lambda _model: "szl-forge-loaded:1.5b")
    _data, model_used = asyncio.run(orchestrator._call_model_resilient(
        object(), ["router-candidate"], {"messages": []}))
    assert model_used == "szl-forge-loaded:1.5b"


def test_reachable_no_key_local_backend_is_not_forced_to_stub(monkeypatch):
    monkeypatch.setattr(orchestrator, "has_inference_credential", lambda: False)
    monkeypatch.setattr(
        orchestrator, "_serving_base", lambda: ("http://127.0.0.1:11434/v1", True))
    monkeypatch.setattr(orchestrator, "_get_client", lambda: object())
    monkeypatch.setattr(orchestrator, "route", lambda *_args, **_kwargs: {
        "model": "router-model", "fallbacks": [], "tier": "T2"})
    monkeypatch.setattr(orchestrator, "_emit_turn_receipt", lambda *_args, **_kwargs: None)

    async def fake_call(_client, _candidates, _payload):
        return ({"choices": [{"message": {"content": "local answer"}}]},
                "szl-forge-local")

    monkeypatch.setattr(orchestrator, "_call_model_resilient", fake_call)
    assert orchestrator.inference_backend_ready() is True
    result = asyncio.run(orchestrator.agent_model_complete(
        [{"role": "user", "content": "local test"}], max_tokens=32))
    assert result["stub"] is False
    assert result["model"] == "szl-forge-local"
    assert result["text"] == "local answer"


def test_paid_inference_routes_reject_oversized_bodies_before_model_call(monkeypatch):
    called = {"value": False}

    async def should_not_run(*_args, **_kwargs):
        called["value"] = True
        raise AssertionError("oversized request reached the model backend")

    monkeypatch.setattr(a11oy_ayllu._backend, "model_complete", should_not_run)
    client = _client()
    oversized = "x" * (a11oy_ayllu.MAX_BODY_BYTES + 1)
    for path, body in (
        ("ask", {"persona": "Yupaq", "prompt": oversized}),
        ("council", {"prompt": oversized}),
    ):
        response = client.post(
            f"/api/a11oy/v1/ayllu/{path}",
            content=json.dumps(body),
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 413
    assert called["value"] is False
