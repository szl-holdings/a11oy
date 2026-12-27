# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
'''Sovereign requests carry the CF Access pair for the declared model origin.

The energy operator probes a public origin behind Cloudflare Access and
private tailnet nodes through one code path. Anonymous requests to that
origin get a login redirect and the node reads falsely DEGRADED; the tailnet
nodes must not receive the credentials. Partial configuration fails closed.
'''
import httpx
import pytest

import szl_energy_operator as eo
from szl_model_access import (
    ACCESS_ID_ENV,
    ACCESS_ORIGIN_ENV,
    ACCESS_SECRET_ENV,
    ModelAccessConfigurationError,
)

ORIGIN = 'https://meter2.a-11-oy.com'
TAILNET = 'http://100.70.130.45:11434'


@pytest.fixture(autouse=True)
def _full_access(monkeypatch):
    monkeypatch.setenv(ACCESS_ORIGIN_ENV, ORIGIN)
    monkeypatch.setenv(ACCESS_ID_ENV, 'access-id.value')
    monkeypatch.setenv(ACCESS_SECRET_ENV, 'access-secret.value')
    monkeypatch.setenv('A11OY_GPU_TOKEN', 'gpu-token')


class _FakeResp:
    def __init__(self, url):
        self.url = url

    def raise_for_status(self):
        return None

    def json(self):
        if self.url.endswith('/api/embeddings'):
            return {'embedding': [0.1, 0.2]}
        return {'choices': [{'message': {'content': 'ok'}}],
                'usage': {'completion_tokens': 1}}


class _FakeClient:
    captured = {}

    def __init__(self, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, headers=None, json=None):
        _FakeClient.captured = {'url': url, 'headers': dict(headers or {})}
        return _FakeResp(url)


def test_merge_helper_is_scoped_to_the_declared_origin():
    base = {'Authorization': 'Bearer gpu-token'}
    merged = eo._with_model_access_headers(base, ORIGIN + '/v1/models')
    assert merged['CF-Access-Client-Id'] == 'access-id.value'
    assert merged['CF-Access-Client-Secret'] == 'access-secret.value'
    assert merged['Authorization'] == 'Bearer gpu-token'
    assert eo._with_model_access_headers(base, TAILNET + '/v1') == base


def test_partial_configuration_fails_closed(monkeypatch):
    monkeypatch.delenv(ACCESS_SECRET_ENV, raising=False)
    with pytest.raises(ModelAccessConfigurationError):
        eo._with_model_access_headers({'User-Agent': 'x'}, ORIGIN + '/v1')
    assert eo._http_reachable(ORIGIN + '/v1', timeout=0.1) is False


def test_ollama_generate_sends_access_pair_for_origin(monkeypatch):
    monkeypatch.setattr(httpx, 'Client', _FakeClient)
    tokens, text = eo._ollama_generate(ORIGIN + '/v1', 'llama3.1:8b', 'ping', timeout=1)
    assert (tokens, text) == (1, 'ok')
    assert _FakeClient.captured['url'] == ORIGIN + '/v1/chat/completions'
    assert _FakeClient.captured['headers']['CF-Access-Client-Id'] == 'access-id.value'
    assert _FakeClient.captured['headers']['Authorization'] == 'Bearer gpu-token'


def test_ollama_generate_sends_no_access_pair_for_tailnet(monkeypatch):
    monkeypatch.setattr(httpx, 'Client', _FakeClient)
    eo._ollama_generate(TAILNET + '/v1', 'llama3.1:8b', 'ping', timeout=1)
    assert 'CF-Access-Client-Id' not in _FakeClient.captured['headers']


def test_ollama_embed_sends_access_pair_for_origin(monkeypatch):
    monkeypatch.setattr(httpx, 'Client', _FakeClient)
    length, _ = eo._ollama_embed(ORIGIN + '/v1', 'bge-large', 'text', timeout=1)
    assert _FakeClient.captured['url'] == ORIGIN + '/api/embeddings'
    assert _FakeClient.captured['headers']['CF-Access-Client-Id'] == 'access-id.value'


def test_ollama_embed_sends_no_access_pair_for_tailnet(monkeypatch):
    monkeypatch.setattr(httpx, 'Client', _FakeClient)
    eo._ollama_embed(TAILNET + '/v1', 'bge-large', 'text', timeout=1)
    assert _FakeClient.captured['url'] == TAILNET + '/api/embeddings'
    assert 'CF-Access-Client-Id' not in _FakeClient.captured['headers']

@pytest.mark.parametrize("kind,bad", [
    ("generate", {"error": "model unavailable"}),
    ("generate", {"choices": [{"message": {"role": "assistant", "content": " "}}]}),
    ("generate", {"choices": [{"message": {"role": "user", "content": "echo"}}]}),
    ("generate", {"choices": [{"message": {"content": "x"}}], "model": "other"}),
    ("generate", {"choices": [{"message": {"content": "x"}}], "usage": {"completion_tokens": -2}}),
    ("generate", {"choices": [{"message": {"content": "x"}}], "usage": {"completion_tokens": True}}),
    ("generate", {"choices": [{"message": {"content": "x"}, "finish_reason": None}]}),
    ("generate", {"choices": [{"message": {"content": "x"}}], "usage": []}),
    ("embed", {"embedding": []}),
    ("embed", {"embedding": [True]}),
    ("embed", {"embedding": ["0.1"]}),
    ("embed", {"embedding": [float("nan")]}),
    ("embed", {"embedding": [1.0], "prompt_eval_count": -1}),
])
def test_invalid_success_payload_cannot_enter_real_job_ledger(kind, bad, monkeypatch, tmp_path):
    monkeypatch.setattr(_FakeResp, "json", lambda self: bad)
    monkeypatch.setattr(httpx, "Client", _FakeClient)
    monkeypatch.setattr(eo, "_fetch_joule_meter", lambda: {})
    node = eo.NodeCfg("node", ORIGIN + "/v1", "chat", "embed", "node")
    op = eo.OperatorDaemon(nodes=[node], state_path=str(tmp_path / "ledger.json"), allow_stub=False)
    monkeypatch.setattr(op, "_pick_corpus_embed_job", lambda: ("probe input", None))

    assert op._run_real_job(node, kind) is None
    assert op._node_status[node.name] == "DEGRADED"
    assert op._state.jobs_done == op._state.tokens_total == 0
    assert op._window_measured_jobs == 0


def test_legacy_embedding_vector_size_is_not_a_token_count(monkeypatch):
    monkeypatch.setattr(httpx, "Client", _FakeClient)
    for extra, expected in [({}, 0), ({"prompt_eval_count": 9}, 9)]:
        monkeypatch.setattr(_FakeResp, "json", lambda self: {"embedding": [0.3, -0.5], **extra})
        assert eo._ollama_embed(ORIGIN + "/v1", "embed", "words") == (expected, [0.3, -0.5])


def test_completion_words_and_prompt_tokens_do_not_inflate_usage(monkeypatch):
    monkeypatch.setattr(httpx, "Client", _FakeClient)
    for usage in [{}, {"total_tokens": 42}, {"completion_tokens": 0, "total_tokens": 11}]:
        monkeypatch.setattr(_FakeResp, "json", lambda self: {
            "choices": [{"message": {"content": "a real reply"}}], "usage": usage})
        assert eo._ollama_generate(ORIGIN + "/v1", "chat", "ping") == (0, "a real reply")


def test_default_model_tag_and_registry_port_preserve_identity(monkeypatch):
    monkeypatch.setattr(httpx, "Client", _FakeClient)
    monkeypatch.setattr(_FakeResp, "json", lambda self: {
        "model": "registry.example:443/team/embed:latest", "embedding": [0.5]})
    assert eo._ollama_embed(ORIGIN + "/v1", "registry.example:443/team/embed", "text") == (0, [0.5])
