#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline tests for the Ollama-served ensemble voters (Kimi K3.1 Pro, Nemotron 3.5 Super).

A fake Ollama server (httpx.MockTransport) stands in for the network. The voters
must vote only with real answer text from the model they asked for, and report
every other outcome as unavailable or error.
"""
import asyncio
import json

import httpx
import pytest

from packages.inference.src.voters import (
    SOVEREIGN_VOTER_ID,
    get_voter,
    resolve_voters,
)
from packages.inference.src.voters.ollama_voter import (
    OLLAMA_API_KEY_ENV,
    OLLAMA_CLOUD_CHAT_URL,
    OLLAMA_URL_ENV,
    KimiK31ProVoter,
    Nemotron35SuperVoter,
    ollama_chat_url,
)


def _reply(model, content, done_reason="stop", status=200):
    body = {
        "model": model,
        "message": {"role": "assistant", "content": content, "thinking": "private reasoning"},
        "done": True,
        "done_reason": done_reason,
    }
    return httpx.Response(status, json=body)


def _vote(voter, handler, **kwargs):
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)

    voter._transport = httpx.MockTransport(record)
    try:
        result = asyncio.run(voter.vote("Reply with one word", max_tokens=256, **kwargs))
    finally:
        voter._transport = None
    return result, seen


@pytest.fixture(autouse=True)
def _no_cloud_key(monkeypatch):
    """Keep a real OLLAMA_API_KEY out of every test unless one sets its own."""
    monkeypatch.delenv(OLLAMA_API_KEY_ENV, raising=False)


@pytest.fixture
def endpoint(monkeypatch):
    monkeypatch.setenv("A11OY_OLLAMA_ALLOW_CLOUD", "1")
    monkeypatch.setenv(OLLAMA_URL_ENV, "http://ollama.test:11434")


def test_ollama_usage_bounds_match_spend_contract():
    import szl_spend_admission
    from packages.inference.src.voters.base_voter import MAX_USAGE_TOKENS

    assert MAX_USAGE_TOKENS == szl_spend_admission.MAX_TOKENS


@pytest.mark.parametrize("key", ["prompt_eval_count", "eval_count"])
@pytest.mark.parametrize("value", [None, True, False, 1.0, "1", -1, 10_000_001, [], {}])
def test_invalid_ollama_usage_is_unknown(endpoint, key, value):
    body = _reply("nemotron-3.5-super", "valid text").json()
    body.update(prompt_eval_count=30, eval_count=5)
    body[key] = value
    result, _ = _vote(Nemotron35SuperVoter(), lambda _: httpx.Response(200, json=body))
    assert result["status"] == "ok" and result["text"] == "valid text"
    assert "usage" not in result


@pytest.mark.parametrize("counts", [{}, {"eval_count": 5}, {"prompt_eval_count": 2}])
def test_partial_usage_stays_unknown(endpoint, counts):
    body = _reply("kimi-k3.1-pro", "ok").json()
    result, _ = _vote(KimiK31ProVoter(), lambda _: httpx.Response(200, json={**body, **counts}))
    assert result["status"] == "ok" and "usage" not in result


def test_concurrent_usage_belongs_to_its_own_response(endpoint):
    import jsonschema
    from packages.inference.src.voters import VOTER_OUTPUT_SCHEMA

    voter = KimiK31ProVoter()

    async def exercise():
        both_started = asyncio.Event()

        async def respond(request):
            name = json.loads(request.content)["messages"][-1]["content"]
            if name == "first":
                await asyncio.wait_for(both_started.wait(), timeout=2)
                counts = (0, 10_000_000)
            else:
                both_started.set()
                counts = (71, 9)
            body = _reply("kimi-k3.1-pro", name).json()
            body.update(prompt_eval_count=counts[0], eval_count=counts[1])
            return httpx.Response(200, json=body)

        voter._transport = httpx.MockTransport(respond)
        return await asyncio.gather(voter.vote("first"), voter.vote("second"))

    first, second = asyncio.run(exercise())
    assert first["text"] == "first" and second["text"] == "second"
    assert first["usage"] == {"input_tokens": 0, "output_tokens": 10_000_000}
    assert second["usage"] == {"input_tokens": 71, "output_tokens": 9}
    for result in (first, second):
        jsonschema.validate(result, VOTER_OUTPUT_SCHEMA)

    # Same instance, no carryover into failed or unmetered requests.
    failed, _ = _vote(voter, lambda _: httpx.Response(503))
    assert failed["status"] == "error" and "usage" not in failed
    unmetered, _ = _vote(voter, lambda _: _reply("kimi-k3.1-pro", "ok"))
    assert unmetered["status"] == "ok" and "usage" not in unmetered


def test_unavailable_without_endpoint(monkeypatch):
    monkeypatch.delenv(OLLAMA_URL_ENV, raising=False)
    result, seen = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", "ready"))
    assert result["status"] == "unavailable"
    assert result["text"] is None
    assert "token_not_present" in result["reason"]
    assert seen == []


# -- unavailable reasons name the missing condition, never a value ------------------

_LOCAL_URL = "http://127.0.0.1:11434"


@pytest.mark.parametrize("cls", [KimiK31ProVoter, Nemotron35SuperVoter])
@pytest.mark.parametrize("opt_in", [None, "0", "true", "opt-in-value-sentinel"])
def test_endpoint_without_opt_in_names_the_opt_in(monkeypatch, cls, opt_in):
    monkeypatch.setenv(OLLAMA_URL_ENV, _LOCAL_URL)
    if opt_in is None:
        monkeypatch.delenv("A11OY_OLLAMA_ALLOW_CLOUD", raising=False)
    else:
        monkeypatch.setenv("A11OY_OLLAMA_ALLOW_CLOUD", opt_in)
    voter = cls()
    result, seen = _vote(voter, lambda _: _reply(voter.MODEL_ID, "ready"))
    assert seen == []
    assert result["status"] == "unavailable" and result["text"] is None
    assert result["reason"].startswith("cloud_opt_in_absent")
    assert "A11OY_OLLAMA_ALLOW_CLOUD" in result["reason"]
    assert OLLAMA_URL_ENV in result["reason"]
    assert "token_not_present" not in result["reason"]
    assert "127.0.0.1" not in result["reason"]
    assert "sentinel" not in result["reason"]


@pytest.mark.parametrize("cls", [KimiK31ProVoter, Nemotron35SuperVoter])
@pytest.mark.parametrize("opt_in", [None, "0"])
def test_key_without_opt_in_names_the_key_not_the_url(monkeypatch, cls, opt_in):
    monkeypatch.delenv(OLLAMA_URL_ENV, raising=False)
    monkeypatch.setenv(OLLAMA_API_KEY_ENV, "key-value-sentinel")
    if opt_in is None:
        monkeypatch.delenv("A11OY_OLLAMA_ALLOW_CLOUD", raising=False)
    else:
        monkeypatch.setenv("A11OY_OLLAMA_ALLOW_CLOUD", opt_in)
    voter = cls()
    result, seen = _vote(voter, lambda _: _reply(voter.MODEL_ID, "ready"))
    assert seen == []
    assert result["status"] == "unavailable" and result["text"] is None
    assert result["reason"].startswith("cloud_opt_in_absent")
    assert "A11OY_OLLAMA_ALLOW_CLOUD" in result["reason"]
    assert OLLAMA_API_KEY_ENV in result["reason"]
    assert OLLAMA_URL_ENV not in result["reason"]
    assert "sentinel" not in result["reason"]


@pytest.mark.parametrize("cls", [KimiK31ProVoter, Nemotron35SuperVoter])
@pytest.mark.parametrize("opt_in", [None, "0", "opt-in-value-sentinel"])
def test_missing_endpoint_and_opt_in_names_both(monkeypatch, cls, opt_in):
    monkeypatch.delenv(OLLAMA_URL_ENV, raising=False)
    if opt_in is None:
        monkeypatch.delenv("A11OY_OLLAMA_ALLOW_CLOUD", raising=False)
    else:
        monkeypatch.setenv("A11OY_OLLAMA_ALLOW_CLOUD", opt_in)
    voter = cls()
    result, seen = _vote(voter, lambda _: _reply(voter.MODEL_ID, "ready"))
    assert seen == []
    assert result["status"] == "unavailable" and result["text"] is None
    assert result["reason"].startswith("token_not_present")
    assert OLLAMA_URL_ENV in result["reason"]
    assert OLLAMA_API_KEY_ENV in result["reason"]
    assert "A11OY_OLLAMA_ALLOW_CLOUD" in result["reason"]
    assert "set both" not in result["reason"]
    assert "sentinel" not in result["reason"]


@pytest.mark.parametrize("cls", [KimiK31ProVoter, Nemotron35SuperVoter])
def test_missing_route_with_opt_in_omits_the_opt_in(monkeypatch, cls):
    monkeypatch.delenv(OLLAMA_URL_ENV, raising=False)
    monkeypatch.setenv("A11OY_OLLAMA_ALLOW_CLOUD", "1")
    voter = cls()
    result, seen = _vote(voter, lambda _: _reply(voter.MODEL_ID, "ready"))
    assert seen == []
    assert result["status"] == "unavailable"
    assert result["reason"].startswith("token_not_present")
    assert OLLAMA_URL_ENV in result["reason"] and OLLAMA_API_KEY_ENV in result["reason"]
    assert "A11OY_OLLAMA_ALLOW_CLOUD" not in result["reason"]


@pytest.mark.parametrize("cls", [KimiK31ProVoter, Nemotron35SuperVoter])
def test_endpoint_and_opt_in_keep_the_happy_path(monkeypatch, cls):
    monkeypatch.setenv(OLLAMA_URL_ENV, _LOCAL_URL)
    monkeypatch.setenv("A11OY_OLLAMA_ALLOW_CLOUD", "1")
    voter = cls()
    result, seen = _vote(voter, lambda _: _reply(voter.MODEL_ID, "ready"))
    assert len(seen) == 1 and str(seen[0].url) == _LOCAL_URL + "/api/chat"
    assert result["status"] == "ok" and result["text"] == "ready"
    assert result["reason"] is None
    assert result["provenance"]["env_var_used"] == OLLAMA_URL_ENV


def test_second_reader_surfaces_the_missing_opt_in(monkeypatch):
    import szl_khipu
    import szl_second_reader as sr

    monkeypatch.setenv(OLLAMA_URL_ENV, _LOCAL_URL)
    monkeypatch.delenv("A11OY_OLLAMA_ALLOW_CLOUD", raising=False)
    seen = []
    proposer, reader = KimiK31ProVoter(), Nemotron35SuperVoter()
    for voter in (proposer, reader):
        voter._transport = httpx.MockTransport(lambda r: seen.append(r) or _reply("x", "x"))
    out = asyncio.run(sr.second_read(
        "Summarize what the Khipu receipt chain records for one action.",
        proposer=proposer, reader=reader,
        dag=szl_khipu.KhipuDAG("ollama-voter-test", ns="a11oy-test")))
    assert seen == []
    assert out["status"] == "UNAVAILABLE" and out["reason"] == "PROPOSER_UNAVAILABLE"
    assert out["proposer"]["reason"].startswith("cloud_opt_in_absent")
    assert "A11OY_OLLAMA_ALLOW_CLOUD" in out["proposer"]["reason"]


@pytest.mark.parametrize("cls", [KimiK31ProVoter, Nemotron35SuperVoter])
def test_bounded_answer_request_preserves_caps_and_rejects_exhaustion(endpoint, cls):
    voter = cls()
    result, calls = _vote(voter, lambda _: _reply(voter.MODEL_ID, "", "length"))
    assert len(calls) == 1
    body = json.loads(calls[0].content)
    assert body["think"] is False
    assert body["stream"] is False
    assert body["options"]["num_predict"] == 256
    assert result["status"] == "error"
    assert result["text"] is None


def test_kimi_vote_requests_cloud_model_and_returns_answer(endpoint):
    result, seen = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", "  ready \n"))
    assert result["status"] == "ok"
    assert result["text"] == "ready"
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "http://ollama.test:11434/api/chat"
    payload = json.loads(request.content)
    assert payload["model"] == "kimi-k3.1-pro:cloud"
    assert payload["stream"] is False
    assert payload["messages"][-1] == {"role": "user", "content": "Reply with one word"}
    assert payload["options"]["num_predict"] == 256
    assert result["provenance"]["env_var_used"] == OLLAMA_URL_ENV


def test_nemotron_vote_accepts_exact_cloud_name(endpoint):
    result, seen = _vote(Nemotron35SuperVoter(), lambda r: _reply("nemotron-3.5-super:cloud", "ready"))
    assert result["status"] == "ok"
    assert result["text"] == "ready"
    assert json.loads(seen[0].content)["model"] == "nemotron-3.5-super:cloud"


def test_system_prompt_is_sent_first(endpoint):
    result, seen = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", "ok"), system="Be terse.")
    assert result["status"] == "ok"
    messages = json.loads(seen[0].content)["messages"]
    assert messages[0] == {"role": "system", "content": "Be terse."}


def test_empty_answer_is_an_error_not_a_vote(endpoint):
    result, _ = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", "", done_reason="length"))
    assert result["status"] == "error"
    assert result["text"] is None
    assert "no answer text" in result["reason"]
    assert "'length'" in result["reason"]


def test_reply_from_another_model_is_rejected(endpoint):
    result, _ = _vote(KimiK31ProVoter(), lambda r: _reply("qwen2.5-coder:32b", "ready"))
    assert result["status"] == "error"
    assert "qwen2.5-coder:32b" in result["reason"]


def test_non_200_is_an_error(endpoint):
    result, _ = _vote(KimiK31ProVoter(), lambda r: httpx.Response(502, text="bad gateway"))
    assert result["status"] == "error"
    assert "HTTP 502" in result["reason"]


def test_redirect_is_not_followed(endpoint):
    def redirect(request):
        return httpx.Response(307, headers={"Location": "http://elsewhere.test/api/chat"})

    result, seen = _vote(KimiK31ProVoter(), redirect)
    assert result["status"] == "error"
    assert "HTTP 307" in result["reason"]
    assert len(seen) == 1


def test_duplicate_json_keys_are_rejected(endpoint):
    raw = (
        b'{"model":"qwen2.5-coder:32b","model":"kimi-k3.1-pro",'
        b'"message":{"role":"assistant","content":"ready"},"done":true}'
    )
    result, _ = _vote(KimiK31ProVoter(), lambda r: httpx.Response(200, content=raw))
    assert result["status"] == "error"
    assert "duplicate key" in result["reason"]


def test_oversized_reply_is_rejected(endpoint):
    huge = b'{"model":"kimi-k3.1-pro","message":{"content":"' + b"x" * 1_000_001 + b'"}}'
    result, _ = _vote(KimiK31ProVoter(), lambda r: httpx.Response(200, content=huge))
    assert result["status"] == "error"
    assert "size bound" in result["reason"]


@pytest.mark.parametrize(
    "bad",
    [
        "ftp://ollama.test:11434",
        "http://user:secret@ollama.test:11434",
        "http://ollama.test:11434/?q=1",
        "http://ollama.test:11434/#frag",
        "not a url",
    ],
)
def test_bad_endpoint_is_an_error_and_sends_nothing(monkeypatch, bad, endpoint):
    monkeypatch.setenv(OLLAMA_URL_ENV, bad)
    result, seen = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", "ready"))
    assert result["status"] == "error"
    assert seen == []
    assert "secret" not in result["reason"]


def test_chat_url_keeps_a_path_prefix():
    assert ollama_chat_url("https://home.example.ts.net/ollama/") == "https://home.example.ts.net/ollama/api/chat"
    assert ollama_chat_url("http://ollama.test:11434") == "http://ollama.test:11434/api/chat"


def test_registry_resolves_both_after_the_sovereign_floor():
    assert isinstance(get_voter("kimi-k3.1-pro"), KimiK31ProVoter)
    assert isinstance(get_voter("nemotron-3.5-super"), Nemotron35SuperVoter)
    ids = [v.VOTER_ID for v in resolve_voters(["kimi-k3.1-pro", "nemotron-3.5-super"])]
    assert ids == [SOVEREIGN_VOTER_ID, "kimi-k3.1-pro", "nemotron-3.5-super"]


def test_metadata_is_honest_about_unknowns(monkeypatch):
    monkeypatch.delenv(OLLAMA_URL_ENV, raising=False)
    meta = KimiK31ProVoter().metadata()
    assert meta["status"] == "token_required"
    assert meta["context_window"] == 1048576
    assert Nemotron35SuperVoter().metadata()["context_window"] == 262144
    assert meta["bfcl_score"] is None
    assert meta["license"].startswith("UNVERIFIED")
    assert meta["env_vars"] == [OLLAMA_URL_ENV, OLLAMA_API_KEY_ENV]


# -- bounded transport (peer review of #4962) -----------------------------------------


def _stream(chunks, *, sleep=0.0, headers=None, read=None):
    async def body():
        for chunk in chunks:
            if read is not None:
                read.append(len(chunk))
            if sleep:
                await asyncio.sleep(sleep)
            yield chunk

    return httpx.Response(200, headers=headers or {}, content=body())


def _ready_body():
    return json.dumps({"model": "kimi-k3.1-pro", "message": {"role": "assistant", "content": "ready"},
                       "done": True, "done_reason": "stop"}).encode()


def test_reply_is_bounded_while_it_streams(endpoint):
    read = []
    result, _ = _vote(KimiK31ProVoter(), lambda r: _stream([b"x" * 65536] * 400, read=read))
    assert result["status"] == "error"
    assert "size bound" in result["reason"]
    assert len(read) <= 17  # stops just past 1,000,000 bytes instead of reading 26 MB


def test_declared_oversize_is_refused_before_reading(endpoint):
    read = []
    result, _ = _vote(KimiK31ProVoter(),
                      lambda r: _stream([b"x" * 65536] * 4, headers={"Content-Length": "5000000"}, read=read))
    assert result["status"] == "error"
    assert "size bound" in result["reason"]
    assert read == []


def test_compressed_reply_is_refused(endpoint):
    import gzip

    result, seen = _vote(KimiK31ProVoter(), lambda r: httpx.Response(
        200, headers={"Content-Encoding": "gzip"}, content=gzip.compress(_ready_body())))
    assert result["status"] == "error"
    assert "encoded" in result["reason"]
    assert seen[0].headers["Accept-Encoding"] == "identity"


def test_truncated_reply_is_not_a_vote(endpoint):
    result, _ = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", "The answer is", done_reason="length"))
    assert result["status"] == "error"
    assert result["text"] is None
    assert "cut off" in result["reason"]


def test_error_reasons_cap_upstream_text(endpoint):
    result, _ = _vote(KimiK31ProVoter(), lambda r: _reply("m" * 5000, "ready"))
    assert result["status"] == "error"
    assert len(result["reason"]) < 300


def test_slow_reply_hits_the_total_deadline(endpoint, monkeypatch):
    monkeypatch.setattr(KimiK31ProVoter, "TIMEOUT_SECONDS", 0.2)
    body = _ready_body()
    pieces = [body[i:i + 8] for i in range(0, len(body), 8)]
    result, _ = _vote(KimiK31ProVoter(), lambda r: _stream(pieces, sleep=0.05))
    assert result["status"] == "error"
    assert result["reason"].startswith("TimeoutError")


def test_chat_url_is_not_doubled():
    assert ollama_chat_url("http://ollama.test:11434/api/chat") == "http://ollama.test:11434/api/chat"
    assert ollama_chat_url("http://ollama.test:11434/proxy/api/chat/") == "http://ollama.test:11434/proxy/api/chat"


@pytest.mark.parametrize(
    "address",
    ["http://169.254.169.254", "http://[fe80::1]:11434", "http://0.0.0.0:11434",
     "http://[::ffff:169.254.169.254]:11434", "http://224.0.0.1:11434"],
)
def test_link_local_and_unspecified_endpoints_are_refused(monkeypatch, address, endpoint):
    monkeypatch.setenv(OLLAMA_URL_ENV, address)
    result, seen = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", "ready"))
    assert result["status"] == "error"
    assert seen == []


def test_proxy_environment_is_not_used(monkeypatch, endpoint):
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = _ready_body()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv(OLLAMA_URL_ENV, f"http://127.0.0.1:{server.server_port}")
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.setenv(name, "http://127.0.0.1:9")
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        result = asyncio.run(KimiK31ProVoter().vote("Reply with one word", max_tokens=256))
    finally:
        server.shutdown()
        server.server_close()
    assert result["status"] == "ok", result["reason"]
    assert result["text"] == "ready"


@pytest.mark.parametrize("done", [False, None, "true", 1])
def test_non_final_reply_is_not_a_vote(endpoint, done):
    body = {"model": "kimi-k3.1-pro:cloud", "message": {"role": "assistant", "content": "partial answer"}}
    if done is not None:
        body["done"] = done
    result, _ = _vote(KimiK31ProVoter(), lambda r: httpx.Response(200, json=body))
    assert result["status"] == "error"
    assert result["text"] is None
    assert "non-final" in result["reason"]


@pytest.mark.parametrize("role", [None, "system", "user", "tool"])
@pytest.mark.parametrize("cls", [KimiK31ProVoter, Nemotron35SuperVoter])
def test_refuse_non_assistant_text(endpoint, role, cls):
    voter = cls()
    body = _reply(voter.MODEL_ID, "ready").json()
    body["message"]["role"] = role
    result, seen = _vote(voter, lambda _: httpx.Response(200, json=body))
    assert len(seen) == 1
    assert result["status"] == "error" and result["text"] is None


@pytest.mark.parametrize("reason", [None, "", "cancelled", "error", "tool_calls"])
def test_require_normal_text_stop(endpoint, reason):
    result, _ = _vote(KimiK31ProVoter(), lambda _: _reply("kimi-k3.1-pro", "ready", reason))
    assert result["status"] == "error" and result["text"] is None


@pytest.mark.parametrize("options", [
    {"max_tokens": x} for x in (-1, 0, True, 1.5, "2", 8193, 32768)
] + [
    {"temperature": x} for x in (False, -0.1, 2.1, "1", float("nan"), float("inf"))
] + [{"prompt": ""}, {"prompt": "x" * 4097}, {"system": "x" * 1025}])
def test_limits_checked_before_transport(endpoint, options):
    voter = Nemotron35SuperVoter()
    calls = []
    voter._transport = httpx.MockTransport(lambda r: calls.append(r) or _reply(voter.MODEL_ID, "ready"))
    result = asyncio.run(voter.vote(**{"prompt": "hello", **options}))
    assert not calls
    assert result["status"] == "error" and result["text"] is None


def test_endpoint_alone_never_authorizes_cloud_calls(endpoint, monkeypatch):
    monkeypatch.delenv("A11OY_OLLAMA_ALLOW_CLOUD", raising=False)
    result, seen = _vote(KimiK31ProVoter(), lambda _: _reply("kimi-k3.1-pro", "ready"))
    assert not seen
    assert result["status"] == "unavailable"
    assert KimiK31ProVoter().metadata()["status"] == "blocked"


@pytest.mark.parametrize("field", ["tool_calls", "error"])
def test_mixed_result_is_refused(endpoint, field):
    body = _reply("kimi-k3.1-pro", "ready").json()
    if field == "tool_calls":
        body["message"][field] = [{"function": {"name": "unused"}}]
    else:
        body[field] = "unexpected error"
    result, _ = _vote(KimiK31ProVoter(), lambda _: httpx.Response(200, json=body))
    assert result["status"] == "error" and result["text"] is None


@pytest.mark.parametrize("limit", [1, 8192])
def test_exact_token_boundaries_are_preserved(endpoint, limit):
    voter = KimiK31ProVoter()
    calls = []
    voter._transport = httpx.MockTransport(lambda r: calls.append(r) or _reply(voter.MODEL_ID, "ok"))
    result = asyncio.run(voter.vote("hello", max_tokens=limit))
    assert result["status"] == "ok"
    assert json.loads(calls[0].content)["options"]["num_predict"] == limit

@pytest.mark.parametrize("key,value", [
    ("tool_calls", False), ("tool_calls", {}), ("tool_calls", ""),
    ("images", ["non-text"]), ("images", 0),
])
def test_reject_malformed_or_non_text_fields(endpoint, key, value):
    body = _reply("kimi-k3.1-pro", "ready").json()
    body["message"][key] = value
    result, _ = _vote(KimiK31ProVoter(), lambda _: httpx.Response(200, json=body))
    assert result["status"] == "error" and result["text"] is None


@pytest.mark.parametrize("cls", [KimiK31ProVoter, Nemotron35SuperVoter])
@pytest.mark.parametrize("where,field,value", [
    ("root", "error", None), ("root", "refusal", ""),
    ("root", "tool_calls", []), ("root", "function_call", None),
    ("root", "choices", []), ("root", "delta", {}),
    ("root", "response", "other answer"), ("root", "content", "another answer"),
    ("root", "text", ""), ("root", "images", ["image"]),
    ("message", "error", "provider detail"), ("message", "refusal", "declined"),
    ("message", "function_call", {}), ("message", "choices", []),
    ("message", "response", "another answer"), ("message", "delta", False),
    ("message", "text", "alternative"), ("message", "message", {}),
])
def test_reject_competing_answers_at_either_level(endpoint, cls, where, field, value):
    voter = cls()
    data = _reply(voter.MODEL_ID, "ready").json()
    target = data if where == "root" else data["message"]
    target[field] = value
    result, seen = _vote(voter, lambda _: httpx.Response(200, json=data))
    assert len(seen) == 1
    assert result["status"] == "error" and result["text"] is None
    assert "provider detail" not in result["reason"]


@pytest.mark.parametrize("cls", [KimiK31ProVoter, Nemotron35SuperVoter])
@pytest.mark.parametrize("empty", [None, []])
def test_reasoning_and_empty_optional_lists_keep_only_the_answer(endpoint, cls, empty):
    voter = cls()
    data = _reply(voter.MODEL_ID.removesuffix(":cloud"), "  café ☕  ").json()
    data.update(eval_count=8, total_duration=321)
    data["message"].update(images=empty, tool_calls=empty)
    result, _ = _vote(voter, lambda _: httpx.Response(200, json=data))
    assert result["status"] == "ok" and result["text"] == "café ☕"
    assert "private reasoning" not in json.dumps(result)


def test_invalid_unicode_cannot_become_a_vote(endpoint):
    voter = KimiK31ProVoter()
    data = _reply(voter.MODEL_ID, "ok").json()
    data["message"]["content"] = "unserializable \ud800"
    raw = json.dumps(data).encode()
    result, _ = _vote(voter, lambda _: httpx.Response(200, content=raw))
    assert result["status"] == "error" and result["text"] is None
    assert "unserializable" not in result["reason"]


# -- Ollama Cloud route -------------------------------------------------------------


@pytest.fixture
def cloud_key(monkeypatch):
    monkeypatch.setenv("A11OY_OLLAMA_ALLOW_CLOUD", "1")
    monkeypatch.delenv(OLLAMA_URL_ENV, raising=False)
    monkeypatch.setenv(OLLAMA_API_KEY_ENV, "test-key")


def test_api_key_posts_to_ollama_cloud_with_the_plain_model_name(cloud_key):
    result, seen = _vote(Nemotron35SuperVoter(), lambda r: _reply("nemotron-3.5-super", "ready"))
    assert result["status"] == "ok", result["reason"]
    assert result["text"] == "ready"
    assert len(seen) == 1
    assert str(seen[0].url) == OLLAMA_CLOUD_CHAT_URL
    assert seen[0].headers["authorization"] == "Bearer test-key"
    assert seen[0].headers["accept-encoding"] == "identity"
    assert json.loads(seen[0].content)["model"] == "nemotron-3.5-super"
    assert result["provenance"]["env_var_used"] == OLLAMA_API_KEY_ENV


def test_key_without_cloud_opt_in_is_refused_and_sends_nothing(monkeypatch):
    monkeypatch.delenv("A11OY_OLLAMA_ALLOW_CLOUD", raising=False)
    monkeypatch.delenv(OLLAMA_URL_ENV, raising=False)
    monkeypatch.setenv(OLLAMA_API_KEY_ENV, "test-key")
    voter = KimiK31ProVoter()
    assert not voter.is_available()
    assert voter.metadata()["status"] == "blocked"
    result, seen = _vote(voter, lambda r: _reply("kimi-k3.1-pro", "ready"))
    assert result["status"] != "ok"
    assert result["text"] is None
    assert seen == []


def test_operator_url_wins_and_never_receives_the_key(endpoint, monkeypatch):
    monkeypatch.setenv(OLLAMA_API_KEY_ENV, "test-key")
    result, seen = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro:cloud", "ready"))
    assert result["status"] == "ok", result["reason"]
    assert str(seen[0].url) == "http://ollama.test:11434/api/chat"
    assert "authorization" not in seen[0].headers
    assert json.loads(seen[0].content)["model"] == "kimi-k3.1-pro:cloud"
    assert result["provenance"]["env_var_used"] == OLLAMA_URL_ENV


@pytest.mark.parametrize(
    "handler, fragment",
    [
        (lambda r: _reply("qwen2.5-coder:32b", "ready"), "qwen2.5-coder:32b"),
        (lambda r: httpx.Response(401, json={"error": "unauthorized"}), "HTTP 401"),
        (lambda r: httpx.Response(307, headers={"Location": "http://elsewhere.test/"}), "HTTP 307"),
        (
            lambda r: httpx.Response(
                200,
                content=b'{"model":"kimi-k3.1-pro","model":"kimi-k3.1-pro","message":{"content":"x"}}',
            ),
            "duplicate key",
        ),
        (lambda r: _reply("kimi-k3.1-pro", "  "), "no answer text"),
        (lambda r: _reply("kimi-k3.1-pro", "partial", done_reason="length"), "cut off"),
        (
            lambda r: httpx.Response(
                200,
                json={"model": "kimi-k3.1-pro",
                      "message": {"role": "assistant", "content": "partial"}, "done": False},
            ),
            "non-final",
        ),
    ],
)
def test_cloud_route_keeps_every_check(cloud_key, handler, fragment):
    result, seen = _vote(KimiK31ProVoter(), handler)
    assert result["status"] == "error"
    assert result["text"] is None
    assert fragment in result["reason"]
    assert "test-key" not in result["reason"]
    assert len(seen) == 1


def test_blank_operator_url_with_a_key_fails_closed_and_records_the_url(cloud_key, monkeypatch):
    monkeypatch.setenv(OLLAMA_URL_ENV, "   ")
    result, seen = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", "ready"))
    assert result["status"] == "error"
    assert seen == []
    assert result["provenance"]["env_var_used"] == OLLAMA_URL_ENV
    assert "test-key" not in result["reason"]


def test_blank_key_alone_is_an_error_and_sends_nothing(cloud_key, monkeypatch):
    monkeypatch.setenv(OLLAMA_API_KEY_ENV, "   ")
    result, seen = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", "ready"))
    assert result["status"] == "error"
    assert seen == []


def test_direct_call_with_a_key_still_needs_cloud_opt_in(monkeypatch):
    monkeypatch.delenv("A11OY_OLLAMA_ALLOW_CLOUD", raising=False)
    monkeypatch.delenv(OLLAMA_URL_ENV, raising=False)
    monkeypatch.setenv(OLLAMA_API_KEY_ENV, "test-key")
    seen = []
    voter = KimiK31ProVoter()
    voter._transport = httpx.MockTransport(lambda r: seen.append(r) or _reply("kimi-k3.1-pro", "ready"))
    try:
        with pytest.raises(RuntimeError, match="disabled by operator policy"):
            asyncio.run(voter._call_with_usage("Reply with one word", max_tokens=16))
    finally:
        voter._transport = None
    assert seen == []


@pytest.mark.parametrize("content, marker, issue", [
    ("draft", "length", "REPLY_TRUNCATED"),
    ("", "length", "REPLY_TRUNCATED"),
    (None, "length", "REPLY_TRUNCATED"),
    (None, "stop", "REPLY_EMPTY"),
    ("   ", "stop", "REPLY_EMPTY"),
    (42, "stop", "REPLY_INVALID"),
    ("draft", "private_marker", "REPLY_INVALID"),
    ("draft", None, "REPLY_INVALID"),
])
def test_adapter_marks_rejected_replies_without_recording_finish_text(endpoint, content, marker, issue):
    from packages.inference.src.voters.base_voter import VOTER_OUTPUT_SCHEMA
    result, calls = _vote(KimiK31ProVoter(), lambda r: _reply("kimi-k3.1-pro", content, marker))
    assert len(calls) == 1 and result["status"] == "error"
    assert result["text"] is None and "usage" not in result
    assert result["response_issue"] == issue
    assert issue in VOTER_OUTPUT_SCHEMA["properties"]["response_issue"]["enum"]
    assert "private_marker" not in json.dumps(result)


@pytest.mark.parametrize("raw", [b"not json", b'{"x":0,"x":1}', b"[]", b"\xff"])
def test_unusable_ollama_body_is_classified(endpoint, raw):
    result, _ = _vote(KimiK31ProVoter(), lambda r: httpx.Response(200, content=raw))
    assert result["response_issue"] == "REPLY_INVALID"
    assert result["text"] is None


@pytest.mark.parametrize("status", [401, 403, 429, 503, 307, 418, 500])
def test_http_errors_do_not_gain_response_codes_from_error_bodies(endpoint, status):
    import jsonschema
    from packages.inference.src.voters import VOTER_OUTPUT_SCHEMA

    result, calls = _vote(KimiK31ProVoter(), lambda r: httpx.Response(
        status, json={"response_issue": "REPLY_TRUNCATED", "error": "private_detail"}))
    assert len(calls) == 1 and result["status"] == "error"
    assert result["text"] is None and "usage" not in result
    assert f"HTTP {status}" in result["reason"]
    assert "private_detail" not in json.dumps(result)
    if status in (401, 403, 429, 503):
        assert result["response_issue"] == f"OLLAMA_HTTP_{status}"
    else:
        assert "response_issue" not in result
    jsonschema.validate(result, VOTER_OUTPUT_SCHEMA)


@pytest.mark.parametrize("status", [None, True, 401.0, "403", "429\n", 200, [], {}])
def test_http_response_issue_requires_an_integer_status(status):
    from packages.inference.src.voters.ollama_voter import _http_response_issue

    assert _http_response_issue(status) is None
