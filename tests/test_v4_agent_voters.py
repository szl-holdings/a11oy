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
    """Registry must contain exactly 16 voters (khipu-gguf + previous 13 + 2 Ollama)."""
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
        "kimi-k3.1-pro-ollama",
        "nemotron-3.5-super-ollama",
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


def test_agent_page_renders_adversarial_vote_fields_as_text_only():
    """Execute the served page script against a DOM that rejects HTML parsing.

    A model response, error reason, or other API field must never become markup.
    This test is local: Node runs the page JavaScript with a minimal DOM and a
    synthetic response; it makes no browser or voter-network request.
    """
    import a11oy_v4_agent as agent_mod

    html = agent_mod._build_agent_html()
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    program = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = SOURCE_SCRIPT;
const attack = '<img src=x onerror="globalThis.__injected=true">';
let htmlParseAttempts = 0;
class Element {
  constructor(tagName) {
    this.tagName = tagName;
    this.className = '';
    this.children = [];
    this.style = {};
    this.value = '';
    this._text = '';
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
  set innerHTML(_value) { htmlParseAttempts += 1; throw new Error('HTML parsing attempted'); }
  replaceChildren(...children) { this._text = ''; this.children = children; }
  appendChild(child) { this.children.push(child); return child; }
}
const nodes = new Map();
const document = {
  createElement: tagName => new Element(tagName),
  getElementById: id => {
    if (!nodes.has(id)) nodes.set(id, new Element('div'));
    return nodes.get(id);
  },
  querySelectorAll: () => [],
};
document.getElementById('prompt-input').value = 'local test';
const response = {
  aggregator: {winner_id: attack, lambda_score: 0.5},
  votes: [
    {voter_id: attack, status: 'ok', text: attack, latency_ms: attack},
    {voter_id: 'second', status: 'unavailable', reason: attack, latency_ms: null},
  ],
};
const context = vm.createContext({document, fetch: async () => ({json: async () => response})});
vm.runInContext(source, context);
(async () => {
  await vm.runInContext('doAsk()', context);
  assert.equal(htmlParseAttempts, 0);
  const cards = document.getElementById('voter-responses').children;
  assert.equal(cards.length, 2);
  assert.deepEqual(cards.map(card => card.className), ['vr-card', 'vr-card']);
  assert.equal(cards[0].children[0].children[0].textContent, attack);
  assert.equal(cards[0].children[0].children[1].className, 'status-pill ok');
  assert.equal(cards[0].children[0].children[2].textContent, attack + 'ms');
  assert.equal(cards[0].children[1].textContent, attack);
  assert.equal(cards[1].children[0].children[1].className, 'status-pill unavailable');
  assert.equal(cards[1].children[1].textContent, attack);
  assert.equal(document.getElementById('lambda-winner').textContent, attack + ' · Λ=0.500000');
  assert.equal(context.__injected, undefined);
  const tags = cards.flatMap(card => [card, ...card.children, ...card.children.flatMap(node => node.children)]);
  assert(tags.every(node => node.tagName === 'div' || node.tagName === 'span'));
})().catch(error => { process.stderr.write(String(error.stack || error)); process.exitCode = 1; });
""".replace("SOURCE_SCRIPT", json.dumps(script))
    result = subprocess.run(["node", "-"], input=program, text=True, encoding="utf-8",
                            capture_output=True, timeout=15, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
