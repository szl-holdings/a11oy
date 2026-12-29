"""Offline contract checks for the optional two-model canary."""
import json
from email.message import Message
from unittest.mock import patch

from tools import check_ollama_responses as check


def _response(model, text):
    return {"model": model, "status": "completed", "output": [
        {"type": "reasoning"},
        {"type": "message", "role": "assistant", "status": "completed",
         "content": [{"type": "output_text", "text": text}]},
    ]}


def test_requires_exact_completed_assistant_reply():
    for model in check.MODELS:
        good = _response(model.removesuffix(":cloud"), "DEGRADED abcd")
        grade = lambda doc: check._grade(doc, model, "DEGRADED abcd")
        assert grade(good) == "passed"
        for update in ({"model": "other"}, {"status": "incomplete"},
                       {"incomplete_details": {}}, {"error": "private"}, {"output": []},
                       {"output": good["output"] * 2}, {"output": [{"type": "function_call"}]},
                       {"output": [{"type": "message", "role": "user"}]}):
            assert grade({**good, **update}) != "passed"
        for bad in ("", "DEGRADED old", "READY abcd", None):
            assert grade(_response(model, bad)) == "answer_mismatch"


def test_network_requires_opt_in_and_both_answers(capsys):
    with patch.object(check, "_check", side_effect=["passed", "not_completed"]) as run:
        assert check.main([]) == 2
        run.assert_not_called()
        assert not json.loads(capsys.readouterr().out)["both_passed"]
        assert check.main(["--run-cloud"]) == 2
        assert [call.args[0] for call in run.call_args_list] == list(check.MODELS)
        assert not json.loads(capsys.readouterr().out)["both_passed"]


def test_bounded_loopback_only(capsys):
    with patch.object(check.http.client, "HTTPConnection") as connect, \
            patch.object(check.secrets, "token_hex", return_value="abcd"):
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        response.read.side_effect = [json.dumps(_response(m, "DEGRADED abcd")).encode()
                                     for m in check.MODELS]
        assert check.main(["--run-cloud"]) == 0
        assert "abcd" not in capsys.readouterr().out
        for call in connect.call_args_list:
            assert call.args == ("127.0.0.1", 11434)
        for call in conn.request.call_args_list:
            assert call.args[:2] == ("POST", "/v1/responses")
            assert call.args[3] == {"Content-Type": "application/json"}
        response.status = 302
        assert check._check(check.MODELS[0]) == "http_failure"
        response.status = 200
        response.read.side_effect = [b"x" * (check.LIMIT + 1), b"{"]
        assert check._check(check.MODELS[0]) == "oversize"
        assert check._check(check.MODELS[0]) == "invalid_response"
        assert conn.close.call_count == 5
