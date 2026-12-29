"""Manual, synthetic Ollama cloud check for a Codex Responses transport.

Run on the Ollama host. No input text, files, history, credentials, tools,
or customer traffic are accepted. A success is only a transport observation.
"""
import argparse
import http.client
import json
import secrets
import time
from datetime import datetime, timezone

MODELS = ("kimi-k3.1-pro:cloud", "nemotron-3.5-super:cloud")
LIMIT = 65536


def _grade(reply, model, expected):
    if not isinstance(reply, dict) or reply.get("error") is not None:
        return "response_error"
    if reply.get("model") not in (model, model.removesuffix(":cloud")):
        return "wrong_model"
    if reply.get("status") != "completed" or reply.get("incomplete_details") is not None:
        return "not_completed"
    output = reply.get("output")
    if not isinstance(output, list):
        return "missing_output"
    messages = []
    for item in output:
        if not isinstance(item, dict):
            return "invalid_output"
        if item.get("type") == "reasoning":
            continue
        if (item.get("type") != "message" or item.get("role") != "assistant"
                or item.get("status", "completed") != "completed"):
            return "unexpected_output"
        messages.append(item)
    if len(messages) != 1:
        return "message_count"
    parts = messages[0].get("content")
    if (not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict)
            or parts[0].get("type") != "output_text"):
        return "invalid_content"
    text = parts[0].get("text")
    if not isinstance(text, str) or text.strip() != expected:
        return "answer_mismatch"
    return "passed"


def _check(model):
    marker = secrets.token_hex(4)
    # Independent calls. No output from one model is forwarded to the other.
    question = ("Synthetic readiness exercise. The web service is available, but the only "
                "model is unreachable. Use READY if both work, DEGRADED if only the web "
                "service works, DOWN if neither works. Reply with only the uppercase "
                "label, one space and this marker: " + marker)
    body = json.dumps({"model": model, "input": question, "stream": False,
                       "max_output_tokens": 1024})
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=14)
    try:
        conn.request("POST", "/v1/responses", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return "http_failure"
        if response.headers.get_content_type() != "application/json":
            return "non_json"
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT:
            return "oversize"
        return _grade(json.loads(data.decode("utf-8")), model, "DEGRADED " + marker)
    except (ValueError, RecursionError):
        return "invalid_response"
    except (OSError, http.client.HTTPException):
        return "transport_failure"
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-cloud", action="store_true",
                        help="Send two synthetic requests via local Ollama to the named cloud models.")
    args = parser.parse_args(argv)
    results = []
    for model in MODELS:
        start = time.monotonic()
        result = _check(model) if args.run_cloud else "not_run"
        results.append({"requested_model": model, "result": result,
                        "elapsed_ms": round(1000 * (time.monotonic() - start))})
    passed = all(row["result"] == "passed" for row in results)
    print(json.dumps({"scope": "synthetic_ollama_cloud_responses",
                      "observed_at": datetime.now(timezone.utc).isoformat(),
                      "results": results, "both_passed": passed}, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
