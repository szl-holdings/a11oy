#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""The council is advisory: it reports agreement, never an admit."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import szl_ollama_council as council


@pytest.fixture
def ollama(monkeypatch):
    """A local stand-in for the Ollama generate route; records every request."""
    answers, seen = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body))
            answer = answers.get(body["model"])
            if isinstance(answer, int):
                self.send_response(answer)
                if answer in (301, 302, 307):
                    self.send_header("Location", "http://127.0.0.1:9/api/generate")
                self.end_headers()
                return
            payload = (
                answer
                if isinstance(answer, bytes)
                else json.dumps({"response": answer}).encode()
            )
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv(council.ENDPOINT_ENV, f"http://127.0.0.1:{server.server_port}")
    yield answers, seen
    server.shutdown()
    server.server_close()


KIMI, NEMOTRON = council.MEMBERS


def test_matching_answers_agree_but_never_admit(ollama):
    answers, seen = ollama
    answers.update({KIMI: "Paris.", NEMOTRON: "  paris\n"})
    result = council.consult("Capital of France?", system="One word.", max_tokens=8)
    assert (result["state"], result["reason"]) == ("AGREE", "NORMALISED_TEXT_MATCH")
    assert result["advisory"] is True
    assert result["admit"] == "NOT_ASSERTED"
    assert result["receipt"] == "NOT_MINTED"
    assert [m["model"] for m in result["members"]] == list(council.MEMBERS)
    assert all(
        m["status"] == "ok" and len(m["text_sha256"]) == 64 for m in result["members"]
    )
    assert sorted(body["model"] for _, body in seen) == sorted(council.MEMBERS)
    for path, body in seen:
        assert path == "/api/generate"
        assert body["stream"] is False and body["system"] == "One word."
        assert body["options"] == {"temperature": 0, "num_predict": 8}


def test_different_answers_disagree(ollama):
    answers, _ = ollama
    answers.update({KIMI: "Paris", NEMOTRON: "Lyon"})
    result = council.consult("Capital of France?")
    assert (result["state"], result["reason"]) == (
        "DISAGREE",
        "NORMALISED_TEXT_DIFFERS",
    )
    assert result["admit"] == "NOT_ASSERTED"


@pytest.mark.parametrize(
    "bad, code",
    [
        (500, "HTTP_500"),
        (401, "HTTP_401"),
        (302, "HTTP_302"),
        ("", "ValueError"),
        (b"not json", "JSONDecodeError"),
        (b"x" * (council.MAX_RESPONSE_BYTES + 1), "ValueError"),
    ],
)
def test_one_failed_member_is_incomplete_not_agreement(ollama, bad, code):
    answers, _ = ollama
    answers.update({KIMI: "Paris", NEMOTRON: bad})
    result = council.consult("Capital of France?")
    assert (result["state"], result["reason"]) == ("INCOMPLETE", "MEMBER_UNAVAILABLE")
    failed = result["members"][1]
    assert (failed["status"], failed["text"], failed["error"]) == ("error", None, code)
    assert result["members"][0]["status"] == "ok"


def test_unreachable_endpoint_does_not_leak_its_address(monkeypatch):
    monkeypatch.setenv(council.ENDPOINT_ENV, "http://127.0.0.1:9")
    result = council.consult("Capital of France?", timeout=2)
    assert result["state"] == "INCOMPLETE"
    assert "127.0.0.1" not in json.dumps(result)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "  ",
        "ftp://host",
        "file:///etc/passwd",
        "http://user:pw@host:11434",
        "not a url",
    ],
)
def test_missing_or_unusable_endpoint_is_unavailable(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(council.ENDPOINT_ENV, raising=False)
    else:
        monkeypatch.setenv(council.ENDPOINT_ENV, value)
    result = council.consult("Capital of France?")
    assert (result["state"], result["reason"]) == (
        "UNAVAILABLE",
        "ENDPOINT_NOT_CONFIGURED",
    )
    assert result["members"] == []


@pytest.mark.parametrize(
    "prompt, label",
    [
        ("Summarise the patient medical record", "RESTRICTED"),
        ("List the classified codeword programmes", "SECRET"),
    ],
)
def test_sensitive_prompt_is_refused_before_any_request(ollama, prompt, label):
    answers, seen = ollama
    answers.update({KIMI: "x", NEMOTRON: "x"})
    result = council.consult(prompt)
    assert (result["state"], result["reason"]) == ("BLOCKED", "CLOUD_EGRESS_FORBIDDEN")
    assert result["sensitivity"] == label
    assert seen == [] and result["members"] == []


def test_unreadable_classifier_fails_closed(ollama, monkeypatch):
    _, seen = ollama
    monkeypatch.setattr(council, "_sensitivity", lambda prompt: None)
    result = council.consult("Capital of France?")
    assert (result["state"], result["reason"]) == ("BLOCKED", "SENSITIVITY_UNAVAILABLE")
    assert seen == []


@pytest.mark.parametrize(
    "prompt", ["", "   ", None, 7, "x" * (council.MAX_PROMPT_CHARS + 1)]
)
def test_invalid_prompt_is_refused(ollama, prompt):
    _, seen = ollama
    result = council.consult(prompt)
    assert (result["state"], result["reason"]) == ("BLOCKED", "PROMPT_INVALID")
    assert seen == []


def test_cli_exit_code_follows_agreement(ollama, capsys):
    answers, _ = ollama
    answers.update({KIMI: "Paris", NEMOTRON: "Paris"})
    assert council.main(["Capital of France?"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "AGREE"
    answers[NEMOTRON] = "Lyon"
    assert council.main(["Capital of France?"]) == 1
    assert council.main([]) == 2
