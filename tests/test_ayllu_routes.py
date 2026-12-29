"""Ayllu HTTP route-wiring regression guard.

REGRESSION THIS CATCHES: the ayllu handlers annotate `request: "Request"` as a
string forward-ref (because a11oy_ayllu.py uses `from __future__ import
annotations`). FastAPI resolves endpoint annotations with get_type_hints against
the handler's *module* globals. If `Request` is only imported *inside*
register() (function-local), FastAPI cannot resolve the forward-ref, fails to
recognise the special Request parameter, and mis-treats `request` as a REQUIRED
query param -- so every GET route 422s with loc=["query","request"] and the POST
handlers never even parse their body. The module-level (guarded) `from fastapi
import Request` in a11oy_ayllu.py is what keeps these green.

A route-*presence* test (see test_demo_critical_routes.py) cannot catch this: the
route IS registered, it just returns 422 instead of running. So this guard boots
the ayllu routes on a bare app and exercises them for real (no mocks, no network).
"""
import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("starlette.testclient")

from fastapi import FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import a11oy_ayllu  # noqa: E402
from ayllu import backend as ayllu_backend  # noqa: E402


def _client() -> TestClient:
    app = FastAPI()
    a11oy_ayllu.register(app, ns="a11oy")
    return TestClient(app)


def test_roster_returns_200_not_query_param_422():
    r = _client().get("/api/a11oy/v1/ayllu/roster")
    assert r.status_code == 200, (
        "roster GET must be 200. A 422 here is the forward-ref regression where "
        "FastAPI mis-binds `request` as a required query param — re-add the "
        "module-level `from fastapi import Request` in a11oy_ayllu.py. "
        f"Body: {r.text[:300]}"
    )
    d = r.json()
    assert d["count"] == len(a11oy_ayllu.ROSTER) == 11
    assert len(d["personas"]) == 11
    assert "mode" in d["backend"]


def _catalog_profile(tag, matched):
    return {
        "catalog_state": "MODEL_CATALOG_OBSERVED",
        "expected_model": tag,
        "served_model": tag if matched else None,
        "available": matched,
        "state": "EXACT_TAG_OBSERVED_ARTIFACT_UNBOUND" if matched else "MODEL_TAG_MISSING",
    }


@pytest.mark.parametrize("denial", [401, 403])
@pytest.mark.parametrize("state", ["MODEL_CATALOG_UNAUTHORIZED", "MODEL_CATALOG_OBSERVED"])
def test_roster_denial_overrides_credentials_and_stale_matches(monkeypatch, denial, state):
    snapshot = {
        "mode": "live", "mode_scope": "GENERIC_ROUTER", "has_credential": True,
        "note": "real model answers",
        "forge_profiles": {
            "catalog_state": state,
            "catalog_denial_http_status": denial,
            "profiles": {"alpha": _catalog_profile("model", True)},
            "served_model_count": 1,
        },
    }
    calls = []

    def status():
        calls.append(1)
        return snapshot

    # register() reads the mode for its startup message. Keep that read offline
    # and count only the observations made by the HTTP request itself.
    monkeypatch.setattr(ayllu_backend, "backend_status", lambda: {"mode": "stub"})
    client = _client()
    monkeypatch.setattr(ayllu_backend, "backend_status", status)
    response = client.get("/api/a11oy/v1/ayllu/roster")
    assert response.status_code == 200
    body = response.json()
    assert calls == [1]
    assert body["backend"]["mode"] == "live"
    assert body["backend"]["mode_scope"] == "GENERIC_ROUTER"
    assert body["model_family"]["runtime_backend"] == body["backend"]
    assert "real model answers" not in response.text
    assert snapshot["note"] == "real model answers"
    assert body["roster_evidence"] == {
        "router": "CONFIGURED", "catalog": "DENIED",
        "denial_http_status": denial, "turn": "NOT_OBSERVED",
    }


@pytest.mark.parametrize(("runtime", "catalog"), [
    (None, "UNKNOWN"),
    ([], "UNKNOWN"),
    ({"catalog_state": "MODEL_CATALOG_UNAUTHORIZED"}, "DENIED"),
    ({"catalog_state": "MODEL_CATALOG_UNAVAILABLE"}, "UNAVAILABLE"),
    ({"catalog_state": "MODEL_CATALOG_MALFORMED"}, "MALFORMED"),
    ({"catalog_state": "MODEL_CATALOG_OBSERVED", "served_model_count": 1}, "UNKNOWN"),
])
def test_roster_missing_catalog_never_reports_a_match(runtime, catalog):
    evidence = a11oy_ayllu._roster_evidence({"mode": "stub", "forge_profiles": runtime})
    assert evidence == {"router": "STUB", "catalog": catalog, "turn": "NOT_OBSERVED"}


@pytest.mark.parametrize(("count", "first", "second", "catalog", "matches"), [
    (0, False, False, "EMPTY", 0),
    (1, False, False, "OBSERVED", 0),
    (1, True, False, "OBSERVED", 1),
    (2, True, True, "OBSERVED", 2),
    (1, True, True, "UNKNOWN", None),
    (True, True, False, "UNKNOWN", None),
])
def test_roster_tag_counts_never_attest_a_turn(count, first, second, catalog, matches):
    runtime = {
        "served_model_count": count,
        "profiles": {"a": _catalog_profile("first", first),
                     "b": _catalog_profile("second", second)},
        "catalog_state": "MODEL_CATALOG_OBSERVED",
    }
    result = a11oy_ayllu._roster_evidence({"mode": "live", "forge_profiles": runtime})
    assert result["catalog"] == catalog
    assert result.get("matched_profiles") == matches
    assert result.get("reported_profiles") == (2 if matches is not None else None)
    assert result["turn"] == "NOT_OBSERVED"


@pytest.mark.parametrize("override", [
    {"served_model": "first-q4-test"}, {"available": 1}, {"state": "LIVE"},
    {"catalog_state": "MODEL_CATALOG_UNAUTHORIZED"}, {"expected_model": ""},
])
def test_roster_rejects_inconsistent_profile(override):
    runtime = {
        "catalog_state": "MODEL_CATALOG_OBSERVED", "served_model_count": 1,
        "profiles": {"a": {**_catalog_profile("first", True), **override}},
    }
    result = a11oy_ayllu._roster_evidence({"forge_profiles": runtime})
    assert result == {"router": "UNKNOWN", "catalog": "UNKNOWN", "turn": "NOT_OBSERVED"}


def test_roster_profiles_remain_independent_from_shared_tags(monkeypatch):
    profiles = {
        "ReceiptAgent-v1": _catalog_profile("receipt", True),
        "BrainNavigator-v1": _catalog_profile("brain", False),
        "Operator-v1": _catalog_profile("shared", True),
        "Sentinel-v1": _catalog_profile("shared", True),
        "Anatomy-v1": _catalog_profile("shared", True),
    }
    runtime = {"catalog_state": "MODEL_CATALOG_OBSERVED",
               "profiles": profiles, "served_model_count": 2}
    monkeypatch.setattr(ayllu_backend, "backend_status",
                        lambda: {"mode": "live", "forge_profiles": runtime})
    client = _client()
    body = client.get("/api/a11oy/v1/ayllu/roster").json()
    checks = body["profile_checks"]
    assert checks.keys() == profiles.keys()
    assert body["roster_evidence"]["matched_profiles"] == 4
    assert checks["BrainNavigator-v1"]["observation"] == "MISSING"
    assert checks["ReceiptAgent-v1"]["observation"] == "TAG_ONLY"
    assert len({checks[name]["release_state"] for name in
                ("Operator-v1", "Sentinel-v1", "Anatomy-v1")}) == 3
    runtime["catalog_denial_http_status"] = 403
    denied = client.get("/api/a11oy/v1/ayllu/roster").json()["profile_checks"]
    assert all(item["observation"] == "DENIED" for item in denied.values())
    runtime.pop("catalog_denial_http_status")
    profiles.pop("Sentinel-v1")
    partial = client.get("/api/a11oy/v1/ayllu/roster").json()["profile_checks"]
    assert partial["Sentinel-v1"]["observation"] == "UNKNOWN"
    assert partial["Sentinel-v1"]["tag"] is None


def test_catalog_reads_do_not_block_the_request_loop(monkeypatch):
    import threading

    monkeypatch.setattr(ayllu_backend, "backend_status", lambda: {"mode": "stub"})
    app = FastAPI()
    a11oy_ayllu.register(app, ns="a11oy")
    loop_threads, probe_threads = [], []

    @app.middleware("http")
    async def record_loop(request, call_next):
        loop_threads.append(threading.get_ident())
        return await call_next(request)

    def status():
        probe_threads.append(threading.get_ident())
        return {"mode": "stub"}

    monkeypatch.setattr(ayllu_backend, "backend_status", status)
    with TestClient(app) as client:
        for route in ("roster", "model-binding", "council/manifest"):
            response = client.get("/api/a11oy/v1/ayllu/" + route)
            assert response.status_code == 200
    assert len(loop_threads) == len(probe_threads) == 3
    assert set(loop_threads).isdisjoint(probe_threads)


def test_roster_page_renders_evidence_without_promoting_router_mode():
    import shutil
    import subprocess

    page = a11oy_ayllu._page_html("a11oy")
    start = page.index("function esc(s)")
    script = page[start:page.index("document.getElementById('askbtn').onclick", start)]
    assert 'id="catalog-status"' in page
    assert "showRosterEvidence(data.roster_evidence)" in script
    assert "mode.toUpperCase()" not in script
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for the browser script regression")
    harness = r"""
const assert = require('node:assert/strict');
const elements = {};
const document = {
  getElementById(id) { return elements[id] ??= {}; },
  querySelector() { return {}; }
};
const api = path => path;
let reply;
const j = async () => reply;
(async () => {
  assert.ok(profileDetail({observation:'TAG_ONLY',tag:'a<b',release_state:'NOT_PROMOTED'})
    .includes('a&lt;b \u00b7 Tag observed, weights unverified<br>not promoted'));
  assert.ok(profileDetail({observation:'DENIED'}).includes('access denied'));
  assert.ok(profileDetail({observation:'MISSING'}).includes('Exact tag missing'));
  assert.equal(profileDetail(null),'No profile evidence');
  for (const [evidence, expected] of [
    [{catalog:'DENIED', denial_http_status:401}, 'Catalog access denied (HTTP 401)'],
    [{catalog:'DENIED', denial_http_status:403}, 'Catalog access denied (HTTP 403)'],
    [{catalog:'EMPTY'}, 'Empty catalog'],
    [{catalog:'MALFORMED'}, 'Invalid catalog response'],
    [{catalog:'UNAVAILABLE'}, 'Catalog unavailable'],
    [{catalog:'OBSERVED',matched_profiles:1,reported_profiles:2}, '1 of 2'],
    [{catalog:'OBSERVED',matched_profiles:3,reported_profiles:2}, 'Catalog status unknown'],
    [{catalog:'LIVE'}, 'Catalog status unknown']
  ]) {
    reply={ok:true,data:{count:0,personas:[],backend:{mode:'live'},
                         roster_evidence:{router:'CONFIGURED',...evidence}}};
    await loadRoster();
    assert.equal(elements.badge.textContent, 'ROUTER CONFIGURED');
    assert.ok(elements['catalog-status'].textContent.includes(expected));
    assert.ok(elements['catalog-status'].textContent.includes('turn receipt'));
  }
  delete reply.data.roster_evidence;
  await loadRoster();
  assert.equal(elements.badge.textContent, 'UNKNOWN');
  reply={ok:true,data:null};
  await loadRoster();
  assert.equal(elements.badge.textContent, 'UNAVAILABLE');
  reply={ok:false,status:503};
  await loadRoster();
  assert.equal(elements['catalog-status'].textContent, 'Roster unavailable (503).');
})().catch(error=>{console.error(error); process.exitCode=1;});
"""
    subprocess.run([node, "-"], input=script + harness, text=True, check=True, timeout=10)


def test_second_brain_route_exposes_compound_runtime_boundary(monkeypatch):
    monkeypatch.setattr(
        a11oy_ayllu._backend,
        "backend_status",
        lambda: {
            "mode": "live",
            "forge_profiles": {
                "profiles": {
                    "BrainNavigator-v1": {
                        "expected_model": "khipu:latest",
                        "served_model": "khipu:latest",
                        "available": True,
                    }
                }
            },
        },
    )
    import a11oy_org_rag

    monkeypatch.setattr(
        a11oy_org_rag,
        "status",
        lambda: {
            "built": True,
            "document_count": 12,
            "chunk_count": 34,
            "brain_handle_count": 9465,
            "training_authority_rows": 0,
            "integrity_state": "VERIFIED_AT_PUBLISH",
        },
    )
    response = _client().get("/api/a11oy/v1/ayllu/second-brain")
    assert response.status_code == 200
    body = response.json()
    assert body["system_type"] == "COMPOUND_MODEL_WITH_EXTERNAL_EVIDENCE_MEMORY"
    assert body["ready_for_grounded_navigation"] is True
    assert body["profile"]["artifact_binding"] == "UNBOUND"
    assert body["memory"]["brain_handle_count"] == 9465
    assert body["memory"]["brain_handle_count_source"] == "RUNTIME_RAG_STATUS"
    assert body["memory"]["training_authority_rows"] == 0
    current_manifest = json.loads((
        Path(__file__).resolve().parents[1]
        / "model_release/m1/corpus-ingestion-manifest.json"
    ).read_text(encoding="utf-8"))
    current_rows = current_manifest["ledgers"]["brain_nodes"]["rows"]
    assert type(current_rows) is int and current_rows > 0
    assert body["training_boundary"]["raw_brain_nodes_observed"] == current_rows
    assert body["training_boundary"]["raw_brain_nodes_observation_state"] == "OBSERVED"
    assert body["training_boundary"][
        "raw_brain_nodes_observed_is_runtime_index_count"
    ] is False
    assert body["signer_ready_this_request"] is False
    assert body["hard_boundaries"]["model_can_read_raw_node_content"] is False


@pytest.mark.parametrize(
    ("signer_status", "expected_ready"),
    [
        (None, False),
        ({"status": "ABSENT", "signing_available": False,
          "scheme": "UNAVAILABLE"}, False),
        ({"status": "DSSE-LIVE", "signing_available": True,
          "scheme": "DSSEv1 / ECDSA-P256"}, True),
        ({"status": "DSSE-LIVE", "signing_available": False,
          "scheme": "DSSEv1 / ECDSA-P256"}, False),
        ({"status": "DSSE-LIVE", "signing_available": 1,
          "scheme": "DSSEv1 / ECDSA-P256"}, False),
        ({"status": "DSSE-LIVE", "signing_available": True,
          "scheme": "UNAVAILABLE"}, False),
        ("not a status mapping", False),
    ],
)
def test_second_brain_signer_readiness_uses_pure_status_provider(
    monkeypatch, signer_status, expected_ready
):
    monkeypatch.setattr(
        a11oy_ayllu._backend,
        "backend_status",
        lambda: {"forge_profiles": {"profiles": {}}},
    )
    import a11oy_org_rag

    monkeypatch.setattr(a11oy_org_rag, "status", lambda: {"built": False})

    calls = {"receipt": 0}

    def _must_not_sign(*_args, **_kwargs):
        calls["receipt"] += 1
        raise AssertionError("second-brain GET invoked the receipt signer")

    app = FastAPI()
    a11oy_ayllu.register(app, ns="a11oy")
    app.state.szl_sign_receipt = _must_not_sign
    if signer_status is not None:
        app.state.szl_signer_status = lambda: signer_status
    response = TestClient(app).get("/api/a11oy/v1/ayllu/second-brain")
    assert response.status_code == 200
    assert response.json()["signer_ready_this_request"] is expected_ready
    assert calls["receipt"] == 0


def test_second_brain_signer_status_provider_error_fails_closed(monkeypatch):
    monkeypatch.setattr(
        a11oy_ayllu._backend,
        "backend_status",
        lambda: {"forge_profiles": {"profiles": {}}},
    )
    import a11oy_org_rag

    monkeypatch.setattr(a11oy_org_rag, "status", lambda: {"built": False})

    def _failed_status():
        raise RuntimeError("status unavailable")

    app = FastAPI()
    a11oy_ayllu.register(app, ns="a11oy")
    app.state.szl_signer_status = _failed_status
    response = TestClient(app).get("/api/a11oy/v1/ayllu/second-brain")
    assert response.status_code == 200
    assert response.json()["signer_ready_this_request"] is False


def test_page_and_lounge_are_200():
    c = _client()
    page = c.get("/ayllu")
    assert page.status_code == 200
    # Upgrade guard: the standalone Ayllu space is a first-class surface that
    # offers a round-trip link back to the a11oy command centre (/console), so
    # it is reachable both ways — its own space, cleanly linked, not embedded.
    assert 'href="/console"' in page.text, (
        "The /ayllu page must link back to the command centre (/console).")
    assert "·" not in page.text, "Council output must not ship mojibake separators."
    assert "@media (max-width:720px)" in page.text
    assert "overflow-wrap:anywhere" in page.text
    assert 'aria-label="Ayllu sections"' in page.text
    assert "overflow-x:hidden" not in page.text
    assert 'id="councilout" class="out" aria-live="polite"' in page.text
    assert 'id="sb-out"' in page.text
    assert "/api/a11oy/v1/ayllu/second-brain" in page.text
    assert "gradient admission" in page.text
    assert "Brain handles" in page.text
    assert "data:{error:'request unavailable'}" in page.text
    assert 'href="/ayllu/psyche"' in page.text
    lr = c.get("/api/a11oy/v1/ayllu/lounge")
    assert lr.status_code == 200
    assert "recent" in lr.json()


def test_psyche_honesty_page_and_winay_contract_refuse_phi():
    c = _client()
    page = c.get("/ayllu/psyche")
    assert page.status_code == 200, page.text[:300]
    assert "UNAVAILABLE" in page.text
    assert "CONJECTURE" in page.text
    assert "Not IIT" in page.text or "not IIT" in page.text
    assert "https://a11oy.net/ayllu/psyche/" in page.text
    assert "sentienceIndex" not in page.text
    assert "https://a11oy.com" not in page.text
    assert "Never a11oy.com" in page.text
    assert "script-src 'none'" in page.text
    assert "connect-src 'none'" in page.text
    assert "/api/a11oy/v1/ayllu/winay" in page.text
    contract = c.get("/api/a11oy/v1/ayllu/winay")
    assert contract.status_code == 200
    d = contract.json()
    assert d["schema"] == "szl.ayllu.winay-record/v1"
    assert d["labels"]["iit_phi_s"] == "UNAVAILABLE"
    assert d["labels"]["presence"] == "CONJECTURE"
    assert d["labels"]["huklla_H"] == "MODELED"
    assert d["labels"]["qhaway_Q"] == "MODELED"
    assert d["labels"]["kallpa_F"] == "MODELED"
    assert d["labels"]["riqsiy_Y"] == "MODELED"
    assert d["labels"]["chawpi_X"] == "MODELED"
    assert d["labels"]["joules"] is None
    assert d["iit"]["phi_s"] is None
    assert d["boundaries"]["this_origin_runs_the_pulse"] is False
    assert d["boundaries"]["this_origin_runs_the_council"] is True
    assert d["boundaries"]["presence_is_a_function_of_C_I_H_or_D"] is False
    assert d["boundaries"]["presence_is_a_function_of_Q_or_F"] is False
    assert d["boundaries"]["presence_is_a_function_of_Y_or_X"] is False
    assert d["origins"]["proof"] == "https://a11oy.net/ayllu/psyche/"
    assert d["huklla"]["uniform"] == 0.4
    assert d["huklla"]["silent_organ"] == 0.0
    assert d["riqsiy"]["one_hot"] == 1.0
    assert d["riqsiy"]["uniform"] == 0.4472
    assert d["chawpi"]["silent"] == 0.0
    assert d["chawpi"]["uniform"] == 0.6
    assert "Qhaway" in page.text
    assert "Kallpa" in page.text
    assert "Riqsiy" in page.text
    assert "Chawpi" in page.text
    assert "sentienceIndex" not in page.text


def test_ask_empty_body_hits_our_validation_not_fastapi_query_422():
    r = _client().post("/api/a11oy/v1/ayllu/ask", json={})
    assert r.status_code == 422
    err = r.json().get("error")
    assert isinstance(err, str) and ("persona" in err or "prompt" in err), (
        "empty-body ask must reach OUR validation ('persona' and 'prompt' are "
        "required), not FastAPI's query-param 422 (the forward-ref regression). "
        f"Got: {r.json()}"
    )


def test_ask_unknown_persona_is_404():
    r = _client().post(
        "/api/a11oy/v1/ayllu/ask", json={"persona": "nobody", "prompt": "hi"})
    assert r.status_code == 404


def test_ask_receipt_binds_an_empty_answer_exactly(monkeypatch):
    async def empty_answer(**_kwargs):
        return {
            "text": "",
            "model": "local-test-model",
            "stub": False,
            "honesty": "answer produced by the test backend",
        }

    monkeypatch.setattr(a11oy_ayllu._backend, "model_complete", empty_answer)
    monkeypatch.setattr(
        a11oy_ayllu,
        "_make_receipt",
        lambda payload, sign_fn=None: payload,
    )
    a11oy_ayllu._ASK_BUCKET._hits.clear()
    response = _client().post(
        "/api/a11oy/v1/ayllu/ask",
        json={"persona": "Amaru", "prompt": "Return an empty answer"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["turn"]["answer"] == ""
    assert body["receipt"]["output_sha256"] == hashlib.sha256(b"").hexdigest()


def test_ask_receipt_binds_handles_and_exact_augmented_prompt(monkeypatch):
    async def grounded_answer(**_kwargs):
        return {
            "text": '{"decision":"PLAN","citedNodeIds":["node-1"]}',
            "model": "khipu:latest",
            "stub": False,
            "honesty": "bounded grounded plan",
            "model_attestation": {
                "served_model": "khipu:latest",
                "model_manifest_sha256": "a" * 64,
                "modelfile_sha256": "b" * 64,
                "modelfile_layer_sha256": ["c" * 64],
            },
            "grounding": {
                "schema": "szl.brain.navigator-context/v1",
                "state": "GROUNDED_HANDLES_READY",
                "evidence_set_sha256": "d" * 64,
                "handles_sha256": "e" * 64,
                "augmented_prompt_sha256": "f" * 64,
                "handle_evidence_set_equivalent": True,
                "grounded_count": 1,
                "citation_validation": {
                    "state": "CITATIONS_WITHIN_OFFERED_HANDLES",
                    "cited_node_ids": ["node-1"],
                },
            },
        }

    monkeypatch.setattr(a11oy_ayllu._backend, "model_complete", grounded_answer)
    monkeypatch.setattr(
        a11oy_ayllu, "_make_receipt", lambda payload, sign_fn=None: payload)
    a11oy_ayllu._ASK_BUCKET._hits.clear()
    response = _client().post(
        "/api/a11oy/v1/ayllu/ask",
        json={"persona": "Maskaq", "prompt": "ground this"},
    )
    assert response.status_code == 200
    receipt = response.json()["receipt"]
    assert receipt["evidence_set_sha256"] == "d" * 64
    assert receipt["handles_sha256"] == "e" * 64
    assert receipt["augmented_prompt_sha256"] == "f" * 64
    assert len(receipt["citation_validation_sha256"]) == 64
    assert len(receipt["model_attestation_sha256"]) == 64


def test_council_contract_never_promotes_model_text_to_verified_truth():
    result = {
        "participants": ["Amaru"],
        "mode": "single-round",
        "rounds": [{
            "persona": "Amaru", "round": 1, "model": "szl-sovereign:latest",
            "stub": False, "answer": "a model claim", "energy_receipt": None,
        }],
    }
    contract = a11oy_ayllu._build_council_contract(
        "review this", result, {"state": "LIVE", "receipt": None})
    assert contract["decision_state"] == "PROPOSAL_ONLY"
    assert contract["correctness_state"] == "NOT_VERIFIED"
    assert contract["turn_evidence"][0]["correctness_state"] == "UNVERIFIED_MODEL_OUTPUT"
    assert contract["semantic_consensus"]["state"] == "NOT_MEASURED"


def test_council_fanout_uses_bounded_tokens_and_one_parallel_deadline(monkeypatch):
    calls = []

    async def fake_complete(*_args, **kwargs):
        calls.append({"kwargs": kwargs, "started": time.monotonic()})
        await asyncio.sleep(0.05)
        return {"text": "proposal", "model": "test", "stub": False,
                "timeout": False, "token_budget": kwargs["max_tokens"],
                "timeout_s": kwargs["timeout_s"]}

    monkeypatch.setattr(a11oy_ayllu._backend, "model_complete", fake_complete)
    a11oy_ayllu._COUNCIL_BUCKET._hits.clear()
    response = _client().post("/api/a11oy/v1/ayllu/council", json={
        "prompt": "Bound this review",
        "personas": ["Amaru", "Kamachiq", "Qhatuq"],
        "debate": False,
    })
    assert response.status_code == 200
    assert response.json()["result"]["published_to_lounge"] is False
    assert len(calls) == 3
    assert {c["kwargs"]["max_tokens"] for c in calls} == {
        a11oy_ayllu.COUNCIL_MAX_TOKENS}
    assert {c["kwargs"]["timeout_s"] for c in calls} == {
        a11oy_ayllu.COUNCIL_TURN_TIMEOUT_S}
    started = [c["started"] for c in calls]
    assert max(started) - min(started) < 0.03, (
        "independent council turns should start as concurrent bounded fan-out")
    limits = response.json()["contract"]["limits"]
    assert limits["round_fanout"] == "CONCURRENT_BOUNDED"
    assert limits["tokens_per_turn_max"] == a11oy_ayllu.COUNCIL_MAX_TOKENS


def test_backend_timeout_cancels_turn_and_fabricates_no_answer(monkeypatch):
    cancelled = {"value": False}

    async def slow_complete(*_args, **_kwargs):
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled["value"] = True
            raise

    monkeypatch.setitem(
        sys.modules, "a11oy_code_orchestrator",
        SimpleNamespace(agent_model_complete=slow_complete))
    result = asyncio.run(ayllu_backend.model_complete(
        "system", "prompt", max_tokens=77, timeout_s=0.02))
    assert cancelled["value"] is True
    assert result["timeout"] is True
    assert result["stub"] is True
    assert result["model"] == "timeout"
    assert result["text"] is None
    assert result["token_budget"] == 77
    assert "no answer was fabricated" in result["honesty"]


def test_council_khipu_survives_process_store_reopen(monkeypatch, tmp_path):
    """Council proposals append to the same verified SQLite chain after reopen.

    This proves local process-restart persistence only. The response must continue
    to label redeploy durability NOT_VERIFIED because no persistent production
    mount is demonstrated by this test.
    """
    db_path = tmp_path / "ayllu-council.sqlite3"
    monkeypatch.setenv("A11OY_AYLLU_KHIPU_PATH", str(db_path))

    async def fake_complete(*_args, **kwargs):
        return {"text": "bounded proposal", "model": "test", "stub": False,
                "timeout": False, "token_budget": kwargs["max_tokens"],
                "timeout_s": kwargs["timeout_s"]}

    monkeypatch.setattr(a11oy_ayllu._backend, "model_complete", fake_complete)
    monkeypatch.setattr(
        a11oy_ayllu, "_nemo_council_route",
        lambda *_args, **_kwargs: {
            "state": "UNAVAILABLE", "receipt": None,
            "honesty": "test does not claim a Nemo model route",
        })

    def convene():
        app = FastAPI()
        a11oy_ayllu.register(app, ns="restarttest")
        a11oy_ayllu._COUNCIL_BUCKET._hits.clear()
        response = TestClient(app).post(
            "/api/restarttest/v1/ayllu/council",
            json={"prompt": "audit this", "personas": ["Amaru"]})
        assert response.status_code == 200
        return response.json()

    first = convene()
    second = convene()  # new app + newly-opened DurableKhipu over the same path

    first_chain = first["contract"]["chain"]
    second_chain = second["contract"]["chain"]
    assert first_chain["storage"]["backend"] == "sqlite"
    assert first_chain["storage"]["survives_process_restart"] is True
    assert first_chain["storage"]["survives_redeploy"] == "NOT_VERIFIED"
    assert first_chain["seq"] == 0
    assert second_chain["seq"] == 1
    assert second_chain["depth"] == 2
    assert second_chain["chain_verified"] is True
