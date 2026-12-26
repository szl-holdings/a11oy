"""Producer contract for qualifying one fixed, non-streaming model probe."""

import base64
import hashlib
import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from tools import mint_pool_receipt as minter


MODEL = "fixture:1"


def completion(*, model=MODEL, content="READY", finish_reason="stop"):
    return {
        "model": model,
        "usage": {"prompt_tokens": 16, "completion_tokens": 2},
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": content},
            }
        ],
    }


def run_probe(monkeypatch, response, *, ack_override=None, digests=None, elapsed=None):
    sent = []
    digests = iter(digests or ["a" * 64, "a" * 64])
    if elapsed is not None:
        clock = iter([0.0, elapsed])
        monkeypatch.setattr(
            minter, "time", SimpleNamespace(monotonic=lambda: next(clock))
        )
    args = SimpleNamespace(
        token_file="fixture",
        ingest_token_file="fixture",
        model=MODEL,
        base_url="http://fixture",
        node_id="fixture-node",
        timeout_ms=5000,
        max_input_tokens=256,
        max_output_tokens=32,
        key_id="fixture-key",
        ingest_url="https://fixture/receipts",
        ingest_timeout_s=5,
    )
    monkeypatch.setattr(minter, "_read_secret", lambda path: "test-only")

    def http(url, *, method="GET", body=None, **kwargs):
        if url == args.base_url + "/api/tags":
            return 200, json.dumps(
                {"models": [{"name": MODEL, "digest": next(digests)}]}
            ).encode()
        if url == args.base_url + "/v1/chat/completions":
            assert method == "POST"
            return 200, response
        assert url == args.ingest_url and method == "POST"
        sent.append(body)
        receipt = json.loads(base64.b64decode(json.loads(body)["payload"]))
        ack = {
            "accepted": True,
            "node_id": receipt["node_id"],
            "observed_at": receipt["observed_at"],
            "receipt_sha256": hashlib.sha256(body).hexdigest(),
        }
        if ack_override is not None:
            return 202, ack_override(ack)
        return 202, json.dumps(ack).encode()

    monkeypatch.setattr(minter, "_http_json", http)
    ok = minter.mint_once(args, ec.generate_private_key(ec.SECP256R1()))
    return ok, sent


@pytest.mark.parametrize(
    "response",
    [
        b"<html>unavailable</html>",
        b"null",
        b"[]",
        b'{"error":"busy"}',
        b'{"choices":[]}',
        json.dumps(dict(completion(), error={})).encode(),
        json.dumps(dict(completion(), usage=None)).encode(),
        json.dumps(completion(model="other:1")).encode(),
        json.dumps(dict(completion(), choices=[{}])).encode(),
        json.dumps(completion(finish_reason="length")).encode(),
        json.dumps(completion(content="UNAVAILABLE")).encode(),
    ],
)
def test_invalid_completion_cannot_publish_success(monkeypatch, response):
    ok, sent = run_probe(monkeypatch, response)
    assert not ok
    assert not sent


@pytest.mark.parametrize(
    "ack",
    [
        lambda a: b"",
        lambda a: b"<html>accepted</html>",
        lambda a: b"[]",
        lambda a: json.dumps(dict(a, accepted=False)).encode(),
        lambda a: json.dumps(dict(a, receipt_sha256="f" * 64)).encode(),
        lambda a: json.dumps(dict(a, node_id="another-node")).encode(),
        lambda a: json.dumps(dict(a, observed_at="2000-01-01T00:00:00Z")).encode(),
    ],
)
def test_unbound_ack_does_not_report_acceptance(monkeypatch, ack):
    ok, sent = run_probe(
        monkeypatch, json.dumps(completion()).encode(), ack_override=ack
    )
    assert len(sent) == 1
    assert not ok


def test_valid_completion_and_matching_storage_ack(monkeypatch):
    raw = json.dumps(completion()).encode()
    ok, sent = run_probe(monkeypatch, raw)
    assert ok and len(sent) == 1
    payload = json.loads(base64.b64decode(json.loads(sent[0])["payload"]))
    assert payload["model_id"] == MODEL
    assert payload["success"] is True and payload["serving"] is True
    assert payload["response_sha256"] == hashlib.sha256(raw).hexdigest()


def test_model_tag_rollover_cannot_bind_the_wrong_digest(monkeypatch):
    ok, sent = run_probe(
        monkeypatch, json.dumps(completion()).encode(), digests=["a" * 64, "b" * 64]
    )
    assert not ok
    assert not sent


def test_response_after_the_advertised_deadline_cannot_qualify(monkeypatch):
    ok, sent = run_probe(monkeypatch, json.dumps(completion()).encode(), elapsed=5.1)
    assert not ok
    assert not sent


@pytest.mark.parametrize(
    "rows, expected",
    [
        ([{"model": MODEL, "digest": "a" * 64}], "a" * 64),
        ([{"name": MODEL, "digest": "sha256:" + "a" * 64}], "a" * 64),
        ([
            {"model": "other", "digest": "b" * 64},
            {"model": MODEL, "name": MODEL, "digest": "a" * 64},
            {"name": MODEL, "digest": "sha256:" + "a" * 64},
        ], "a" * 64),
        ([{"name": MODEL, "model": "other", "digest": "a" * 64}], None),
        ([{"model": MODEL, "name": "other", "digest": "a" * 64}], None),
        ([{"model": MODEL, "name": None, "digest": "a" * 64}], None),
        ([
            {"model": MODEL, "digest": "a" * 64},
            {"name": MODEL, "digest": "b" * 64},
        ], None),
        ([
            {"name": MODEL, "digest": "a" * 64},
            {"model": MODEL, "digest": "invalid"},
        ], None),
        ([{"name": MODEL, "digest": int("1" * 64)}], None),
    ],
)
def test_tag_identity_requires_one_unambiguous_digest(monkeypatch, rows, expected):
    raw = json.dumps({"models": rows}).encode()
    monkeypatch.setattr(minter, "_http_json", lambda *args, **kwargs: (200, raw))
    assert minter._model_digest("http://fixture", "test-only", MODEL, 5) == expected


@pytest.mark.parametrize("raw", [
    b'{"models":[],"models":[{"name":"fixture:1"}]}',
    b'{"choices":[{"message":{"content":"wrong","content":"READY"}}]}',
    b'{"accepted":false,"accepted":true}',
    b'{"accepted":true,"extra":NaN}',
    '{"accepted":true}'.encode("utf-16"),
])
def test_producer_rejects_ambiguous_json(raw):
    assert minter._json_object(raw) == {}


def test_probe_must_stay_positive_after_receipt_rounding():
    args = SimpleNamespace(timeout_ms=1000, model=MODEL, max_input_tokens=64, max_output_tokens=8)
    raw = json.dumps(completion()).encode()
    assert minter._valid_probe(raw, args, 0.001)
    assert not minter._valid_probe(raw, args, 0.0001)
