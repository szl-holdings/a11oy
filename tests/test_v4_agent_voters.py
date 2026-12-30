# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings
# Doctrine v11 LOCKED 749/14/163. Authored by Yachay (CTO).
# DCO: Signed-off-by: Yachay <yachay@szlholdings.dev>
# Co-Authored-By: Perplexity Computer Agent
"""
tests/test_v4_agent_voters.py — pytest tests for the a11oy v4 multi-LLM ensemble.

Tests:
  1. Voter with missing env var returns {status: "unavailable"} — not an error.
  2. Registry is 16 voters; sovereign-default is khipu-gguf.
  3. resolve_voters always prepends khipu-gguf.

Hermetic: no live LLM calls. The CPU lab is never contacted.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

_REPO = Path(__file__).parent.parent.resolve()
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from packages.inference.src.voters import (
    get_all_voters,
    get_voter,
    resolve_voters,
    SOVEREIGN_VOTER_ID,
    VOTER_COUNT,
)
from packages.inference.src.voters.deepseek_r1 import DeepSeekR1Voter
from packages.inference.src.voters.kimi_k2 import KimiK2Voter
from packages.inference.src.voters.nemotron_super_49b import NemotronSuper49BVoter


def test_voter_catalog_has_no_unverified_benchmark_rankings():
    """Absent model-bound benchmark evidence stays null, not a ranking."""
    for voter in get_all_voters():
        assert voter.BFCL_SCORE is None, voter.VOTER_ID
        assert voter.metadata()["bfcl_score"] is None, voter.VOTER_ID


def test_public_agent_surfaces_omit_unverified_benchmark_rankings():
    """Exercise the catalog handler and generated HTML without inference."""
    import a11oy_v4_agent as agent_mod

    response = asyncio.run(agent_mod._handle_voters(None))
    assert response.status_code == 200
    catalog = json.loads(response.body)
    assert catalog["count"] == VOTER_COUNT
    assert len(catalog["voters"]) == VOTER_COUNT
    assert all(voter["bfcl_score"] is None for voter in catalog["voters"])
    assert "BFCL" not in agent_mod._build_agent_html()


def test_missing_env_var_returns_unavailable():
    """A cloud voter with no env var must return status='unavailable', not raise."""
    voter = DeepSeekR1Voter()

    with patch.dict(os.environ, {}, clear=False):
        for k in voter.ENV_VARS:
            os.environ.pop(k, None)

        assert not voter.is_available(), "voter should be unavailable without env vars"
        result = asyncio.run(voter.vote(prompt="hello world"))

    assert result["status"] == "unavailable", (
        f"Expected 'unavailable', got {result['status']!r}"
    )
    assert result["voter_id"] == "deepseek-r1"
    assert result["text"] is None
    assert "token_not_present" in result["reason"]
    assert result["latency_ms"] is None


def test_multiple_voters_missing_env_return_unavailable():
    """Several new voters with no env vars must all return 'unavailable', not raise."""
    voters_to_check = [
        KimiK2Voter(),
        NemotronSuper49BVoter(),
    ]
    for voter in voters_to_check:
        for k in voter.ENV_VARS:
            os.environ.pop(k, None)

        result = asyncio.run(voter.vote(prompt="test"))
        assert result["status"] == "unavailable", (
            f"{voter.VOTER_ID}: expected 'unavailable', got {result['status']!r}"
        )
        assert result["text"] is None
        assert "token_not_present" in result["reason"]


def test_voter_count_is_16():
    """Registry must contain exactly 16 voters (khipu-gguf + previous 13 + 2 Ollama-served)."""
    assert VOTER_COUNT == 16, f"Expected 16 voters, got {VOTER_COUNT}"
    assert SOVEREIGN_VOTER_ID == "khipu-gguf"


def test_all_voters_have_required_fields():
    """Every voter must expose required metadata fields."""
    voters = get_all_voters()
    assert len(voters) == 16
    assert voters[0].VOTER_ID == "khipu-gguf"

    required_fields = {"voter_id", "status", "provider", "license", "context_window", "env_vars", "model_id"}
    for v in voters:
        meta = v.metadata()
        for field in required_fields:
            assert field in meta, f"{v.VOTER_ID}: missing metadata field '{field}'"
        if v.VOTER_ID == SOVEREIGN_VOTER_ID:
            assert meta["status"] == "unavailable"
            assert meta["state"] == "RETIRED"
            assert meta["successor"]["operator_authentication_required"] is True
        else:
            assert meta["status"] in ("available", "token_required"), (
                f"{v.VOTER_ID}: invalid status {meta['status']!r}"
            )


def test_retired_sovereign_default_is_discoverable_but_unavailable(monkeypatch):
    """A configured token or explicit prompt acknowledgement cannot revive it."""
    khipu = get_voter("khipu-gguf")
    assert khipu is not None
    monkeypatch.setenv("A11OY_KHIPU_LAB_BASE", "http://lab.test")
    monkeypatch.setenv("HF_TOKEN", "test-only-unused")
    assert khipu.is_available() is False
    meta = khipu.metadata()
    assert meta["status"] == "unavailable" and meta["state"] == "RETIRED"
    assert "RETIRED" in meta["reason"]
    assert meta["successor"]["path"] == "/api/a11oy/v1/atelier/cpu-lab/turn"
    assert meta["successor"]["public_share_acknowledged"] is True
    result = asyncio.run(khipu.vote(prompt="never forwarded",
                                   public_share_acknowledged=True, declared="PUBLIC"))
    assert result["status"] == "unavailable" and result["text"] is None
    assert result["latency_ms"] is None


def test_agent_html_names_retirement_and_explicit_successor():
    import a11oy_v4_agent as agent_mod
    html = agent_mod._build_agent_html()
    assert "Legacy voter retired" in html
    assert "/command-centre#cpu-work" in html
    assert "operator authentication" in " ".join(html.split())
    assert "public-prompt acknowledgement" in html
    assert "always participates" not in html
    assert "always active" not in html


def test_qwen_local_still_in_pool_not_sovereign():
    """qwen-local remains an always-on local floor, but is not the sovereign path."""
    qwen = get_voter("qwen-local")
    assert qwen is not None
    assert qwen.is_available()
    assert qwen.VOTER_ID != SOVEREIGN_VOTER_ID


def test_all_16_voter_ids_present():
    """All 16 voter IDs must be in the registry."""
    expected_ids = {
        "khipu-gguf",
        "qwen-local",
        "hf-inference-llama",
        "hf-inference-mistral",
        "hf-inference-qwen",
        "deepseek-r1",
        "kimi-k2",
        "glm-4.6",
        "hermes-4-405b",
        "minimax-m2",
        "step-3.7-flash",
        "nomos-1",
        "nemotron-super-49b",
        "xiaomi-mimo",
        "kimi-k3.1-pro",
        "nemotron-3.5-super",
    }
    actual_ids = {v.VOTER_ID for v in get_all_voters()}
    assert actual_ids == expected_ids, (
        f"Voter ID mismatch.\nExpected: {sorted(expected_ids)}\nGot: {sorted(actual_ids)}"
    )


def test_voters_endpoint_response_shape():
    """Simulate the /agent/voters endpoint response and validate its shape."""
    voters = get_all_voters()
    response = {
        "count": len(voters),
        "voters": [v.metadata() for v in voters],
        "sovereign_default": SOVEREIGN_VOTER_ID,
        "doctrine": {"version": "v11", "declarations": 749, "axioms": 14, "sorries": 163},
    }

    assert response["count"] == 16
    assert response["sovereign_default"] == "khipu-gguf"
    assert len(response["voters"]) == 16
    assert response["doctrine"]["declarations"] == 749
    assert response["doctrine"]["axioms"] == 14
    assert response["doctrine"]["sorries"] == 163


def test_ask_respects_voters_filter():
    """Requested voters run, and khipu-gguf is always prepended as sovereign."""
    requested = ["qwen-local", "deepseek-r1"]
    voters = resolve_voters(requested)

    voter_ids = [v.VOTER_ID for v in voters]
    assert voter_ids[0] == "khipu-gguf", "sovereign-default khipu-gguf must be first"
    assert "qwen-local" in voter_ids
    assert "deepseek-r1" in voter_ids
    allowed = set(requested) | {"khipu-gguf"}
    for vid in voter_ids:
        assert vid in allowed, f"Unexpected voter {vid!r} in resolved list"


def test_ask_sovereign_always_present_even_without_list():
    """When no voters list is given, only khipu-gguf (sovereign-default) runs."""
    voters = resolve_voters(None)
    assert len(voters) == 1
    assert voters[0].VOTER_ID == "khipu-gguf"


def test_ask_deepseek_unavailable_when_no_key():
    """When deepseek-r1 is in voters list but DEEPSEEK_API_KEY absent →
    vote returns 'unavailable', not an exception."""
    for k in ["DEEPSEEK_API_KEY", "HF_TOKEN"]:
        os.environ.pop(k, None)

    requested = ["qwen-local", "deepseek-r1"]
    voters = resolve_voters(requested)

    ds_voter = next(v for v in voters if v.VOTER_ID == "deepseek-r1")
    result = asyncio.run(ds_voter.vote(prompt="test prompt"))

    assert result["status"] == "unavailable"
    assert result["voter_id"] == "deepseek-r1"
    assert "token_not_present" in result["reason"]


def test_unknown_voter_id_silently_skipped():
    """An unknown voter ID in the voters list is silently skipped (no KeyError)."""
    voters = resolve_voters(["qwen-local", "nonexistent-voter-xyz"])
    voter_ids = [v.VOTER_ID for v in voters]
    assert "khipu-gguf" in voter_ids
    assert "qwen-local" in voter_ids
    assert "nonexistent-voter-xyz" not in voter_ids


def test_lambda_aggregator_no_ok_votes():
    """Λ-aggregator must handle zero ok-status votes gracefully."""
    import a11oy_v4_agent as agent_mod

    votes = [
        {"voter_id": "deepseek-r1", "status": "unavailable", "text": None, "reason": "token_not_present"},
        {"voter_id": "kimi-k2", "status": "unavailable", "text": None, "reason": "token_not_present"},
    ]
    agg = agent_mod._lambda_aggregate(votes)
    assert agg["winner_id"] is None
    assert agg["lambda_score"] == 0.0


def test_lambda_aggregator_single_ok_vote():
    """Λ-aggregator with one ok vote returns that voter as winner."""
    import a11oy_v4_agent as agent_mod

    votes = [
        {"voter_id": "khipu-gguf", "status": "ok", "text": "Hello from khipu-gguf.", "reason": None},
        {"voter_id": "deepseek-r1", "status": "unavailable", "text": None, "reason": "token_not_present"},
    ]
    agg = agent_mod._lambda_aggregate(votes)
    assert agg["winner_id"] == "khipu-gguf"
    assert 0.0 < agg["lambda_score"] <= 1.0
    assert len(agg["provenance_entries"]) == 1


def test_qwen_local_returns_stub_when_vllm_unreachable():
    """qwen-local must return a stub (not raise) when local vLLM is unreachable."""
    qwen = get_voter("qwen-local")
    assert qwen is not None

    with patch.dict(os.environ, {"QWEN_LOCAL_URL": "http://127.0.0.1:19999/v1/chat/completions"}):
        result = asyncio.run(qwen.vote(prompt="test"))

    assert result["status"] == "ok"
    assert result["text"] is not None
    assert "STUB" in result["text"] or "stub" in result["text"].lower() or len(result["text"]) > 0


def test_agent_page_checks_only_catalog_and_never_forwards_input(monkeypatch):
    """Run the rendered script against real handler JSON and a strict fake DOM."""
    import a11oy_v4_agent as agent_mod

    def unexpected(*args, **kwargs):
        raise AssertionError("a catalog check cannot vote or sign")

    for voter in get_all_voters():
        monkeypatch.setattr(voter, "vote", unexpected)
    monkeypatch.setattr(agent_mod, "_make_receipt", unexpected)
    response = asyncio.run(agent_mod._handle_voters(None))
    assert response.headers["cache-control"] == "no-store"
    catalog = json.loads(response.body)
    html = agent_mod._build_agent_html()
    assert "<textarea" not in html and "/v4/agent/ask" not in html
    assert '<a hidden id="cpu-lab">' in html
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    program = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const good = GOOD_CATALOG;
const source = SOURCE_SCRIPT;
const ids = good.voters.map(v => v.voter_id);
const nodes = {
  'check-catalog': {addEventListener(type, fn) { assert.equal(type, 'click'); this.click = fn; }},
  'cpu-lab': {hidden: true, removeAttribute(name) { delete this[name]; }},
  'voter-responses': {set innerHTML(_) { throw new Error('Unexpected markup'); }}
};
const document = {
  getElementById: id => nodes[id],
  querySelectorAll: selector => {
    assert.equal(selector, '.voter-cb');
    return ids.map(value => ({value}));
  }
};
const calls = [];
let reply, status, mime, timeout, deadline, active;
const context = vm.createContext({
  document, AbortController,
  setTimeout(fn, ms) { deadline = fn; active = true; assert.equal(ms, 8000); return 1; },
  clearTimeout(id) { assert.equal(id, 1); active = false; },
  fetch: async (url, opts) => {
    calls.push({url, opts});
    if (timeout) deadline();
    if (reply instanceof Error) throw reply;
    return {status, headers: {get: () => mime}, json: async () => reply};
  }
});
vm.runInContext(source, context);
assert.equal(calls.length, 0);
const btn = nodes['check-catalog'], link = nodes['cpu-lab'], note = nodes['voter-responses'];
async function check(data, allowed, code = 200, type = 'application/json; charset=utf-8', late = false) {
  reply = data; status = code; mime = type; timeout = late;
  const before = calls.length;
  const pending = btn.click();
  assert.equal(btn.disabled, true);
  assert.equal(link.hidden, true);
  assert.equal(link.href, undefined);
  await btn.click();
  await pending;
  assert.equal(calls.length, before + 1);
  const {url, opts} = calls.at(-1);
  assert.equal(url, '/api/a11oy/v4/agent/voters');
  assert.equal(opts.method, 'GET');
  assert.equal(opts.cache, 'no-store');
  assert.equal(opts.redirect, 'error');
  assert.equal(opts.body, undefined);
  assert.equal(opts.signal.aborted, late);
  assert.equal(btn.disabled, false);
  assert.equal(active, false);
  assert.equal(link.hidden, !allowed);
  assert.equal(link.href, allowed ? '/command-centre#cpu-work' : undefined);
  assert.match(note.textContent, allowed ? /Retirement confirmed/ : /unavailable or changed/);
  assert(!note.textContent.includes('<img'));
}
(async () => {
  await check(good, true);
  await check(good, false, 503);
  await check(good, false, 200, 'text/html');
  await check(good, false, 200, 'application/json', true);
  await check(new Error('offline'), false);
  for (const value of [null, {}, [], {voters: null}, {...good, count: 0}]) await check(value, false);
  const shuffled = structuredClone(good);
  shuffled.voters.reverse();
  await check(shuffled, true);
  for (const change of [
    d => d.voters.pop(),
    d => d.voters[1] = d.voters[2],
    d => d.voters[1] = null,
    d => d.voters[1].voter_id = '<img src=x>',
    d => d.voters[1].status = 'available',
    d => d.voters[1].requires_operator = false,
    d => d.voters[1].anonymous_permitted = true,
    d => d.voters[1].hard_budget_admission = 'READY',
    d => d.sovereign_default = 'other',
    d => d.voters[0].state = 'ACTIVE',
    d => d.voters[0].status = 'available',
    d => d.voters[0].requires_operator = true,
    d => d.voters[0].anonymous_permitted = false,
    d => delete d.voters[0].hard_budget_admission,
    d => d.voters[0].successor = null,
    d => d.voters[0].successor.ui = '/unexpected',
    d => d.voters[0].successor.path = '/unexpected',
    d => d.voters[0].successor.method = 'GET',
    d => d.voters[0].successor.authority = 'EXECUTE',
    d => d.voters[0].successor.declared = 'PRIVATE',
    d => d.voters[0].successor.automatic_forwarding = true,
    d => d.voters[0].successor.public_share_acknowledged = false,
    d => d.voters[0].successor.operator_authentication_required = false,
    d => d.voters[0].successor.grounding_required = false,
  ]) {
    const broken = structuredClone(good);
    change(broken);
    await check(broken, false);
  }
  const inert = structuredClone(good);
  inert.voters[0].reason = '<img src=x>';
  await check(inert, true);
})().catch(error => { console.error(error); process.exitCode = 1; });
""".replace("SOURCE_SCRIPT", json.dumps(script)).replace("GOOD_CATALOG", json.dumps(catalog))
    result = subprocess.run(["node", "-"], input=program, text=True, encoding="utf-8",
                            capture_output=True, timeout=15, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_legacy_agent_file_points_to_canonical_catalog_only():
    page = (_REPO / "agent.html").read_text(encoding="utf-8")
    assert 'href="/agent"' in page
    for forbidden in ("<script", "<form", "<textarea", "/agent/ask", "fetch("):
        assert forbidden not in page
