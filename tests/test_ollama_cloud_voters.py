# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Hermetic tests for the Ollama-served voters (no network, no live model).

The mocked reply mirrors the field set measured from a live Ollama 0.40.11
daemon on 2026-12-28 for both models.
"""

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

_REPO = Path(__file__).parent.parent.resolve()
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from packages.inference.src.voters import get_voter, resolve_voters
from packages.inference.src.voters.ollama_cloud import (
    KimiK31ProOllamaVoter,
    Nemotron35SuperOllamaVoter,
    daemon_base_url,
)


def _reply(content="READY", done=True, done_reason="stop", model="kimi-k3.1-pro"):
    return {
        "model": model,
        "created_at": "2026-12-28T21:23:00Z",
        "message": {"role": "assistant", "content": content},
        "done": done,
        "done_reason": done_reason,
        "total_duration": 841000000,
        "prompt_eval_count": 14,
        "prompt_eval_cached_count": 0,
        "eval_count": 2,
    }


def _wire(monkeypatch, voter, status=200, body=None):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["json"] = json.loads(request.content)
        return httpx.Response(status, json=_reply() if body is None else body)

    monkeypatch.setattr(
        voter,
        "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5),
    )
    return seen


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)


def test_unavailable_without_env_vars():
    result = asyncio.run(KimiK31ProOllamaVoter().vote(prompt="hello"))
    assert result["status"] == "unavailable"
    assert result["text"] is None
    assert "token_not_present" in result["reason"]


def test_api_key_routes_only_to_ollama_cloud(monkeypatch):
    monkeypatch.setenv("OLLAMA_API_KEY", "test-key")
    voter = KimiK31ProOllamaVoter()
    seen = _wire(monkeypatch, voter)
    result = asyncio.run(voter.vote(prompt="q", system="s", max_tokens=64, temperature=0.0))
    assert result["status"] == "ok" and result["text"] == "READY"
    assert seen["url"] == "https://ollama.com/api/chat"
    assert seen["headers"]["authorization"] == "Bearer test-key"
    sent = seen["json"]
    assert sent["model"] == "kimi-k3.1-pro"
    assert sent["stream"] is False and sent["think"] is False
    assert sent["options"] == {"num_predict": 64, "temperature": 0.0}
    assert sent["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "q"},
    ]
    assert result["provenance"]["env_var_used"] == "OLLAMA_API_KEY"
    assert result["provenance"]["model_id"] == "ollama/kimi-k3.1-pro"


def test_daemon_route_uses_cloud_suffix_and_no_auth(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    voter = Nemotron35SuperOllamaVoter()
    seen = _wire(monkeypatch, voter, body=_reply(model="nemotron-3.5-super"))
    result = asyncio.run(voter.vote(prompt="q"))
    assert result["status"] == "ok"
    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    assert "authorization" not in seen["headers"]
    assert seen["json"]["model"] == "nemotron-3.5-super:cloud"
    assert result["provenance"]["env_var_used"] == "OLLAMA_HOST"


def test_key_is_never_sent_to_a_configured_daemon(monkeypatch):
    monkeypatch.setenv("OLLAMA_API_KEY", "test-key")
    monkeypatch.setenv("OLLAMA_HOST", "http://other-host.example:11434")
    voter = Nemotron35SuperOllamaVoter()
    seen = _wire(monkeypatch, voter)
    asyncio.run(voter.vote(prompt="q"))
    assert seen["url"] == "https://ollama.com/api/chat"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("0.0.0.0", "http://127.0.0.1:11434"),
        ("127.0.0.1:11434", "http://127.0.0.1:11434"),
        ("betterwithage.example.ts.net", "http://betterwithage.example.ts.net:11434"),
        ("http://host.example:8080/", "http://host.example:8080"),
        ("https://gateway.example", "https://gateway.example"),
        ("[::1]:11434", "http://[::1]:11434"),
    ],
)
def test_daemon_base_url_matches_ollama_client_conventions(raw, expected):
    assert daemon_base_url(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "ftp://host", "http://"])
def test_daemon_base_url_rejects_unusable_values(raw):
    with pytest.raises(ValueError):
        daemon_base_url(raw)


@pytest.mark.parametrize(
    "status, body, fragment",
    [
        (200, _reply(done=False, done_reason="load"), "incomplete Ollama response"),
        (200, _reply(content="   "), "empty content"),
        (200, {"message": {}, "done": True}, "empty content"),
        (401, {"error": "unauthorized"}, "401"),
    ],
)
def test_failures_report_error_not_a_fabricated_vote(monkeypatch, status, body, fragment):
    monkeypatch.setenv("OLLAMA_API_KEY", "test-key")
    voter = KimiK31ProOllamaVoter()
    _wire(monkeypatch, voter, status=status, body=body)
    result = asyncio.run(voter.vote(prompt="q"))
    assert result["status"] == "error"
    assert result["text"] is None
    assert fragment in result["reason"]


def test_registry_resolves_both_with_sovereign_floor_first():
    assert isinstance(get_voter("kimi-k3.1-pro-ollama"), KimiK31ProOllamaVoter)
    assert isinstance(get_voter("nemotron-3.5-super-ollama"), Nemotron35SuperOllamaVoter)
    resolved = [
        v.VOTER_ID for v in resolve_voters(["kimi-k3.1-pro-ollama", "nemotron-3.5-super-ollama"])
    ]
    assert resolved == ["khipu-gguf", "kimi-k3.1-pro-ollama", "nemotron-3.5-super-ollama"]


def test_catalog_metadata_is_measured_or_marked_unknown():
    for voter, ctx in ((KimiK31ProOllamaVoter(), 1048576), (Nemotron35SuperOllamaVoter(), 262144)):
        meta = voter.metadata()
        assert meta["context_window"] == ctx
        assert meta["license"].startswith("UNKNOWN")
        assert meta["bfcl_score"] is None
        assert meta["env_vars"] == ["OLLAMA_API_KEY", "OLLAMA_HOST"]
