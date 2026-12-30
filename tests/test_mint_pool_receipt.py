"""Producer contract for qualifying one fixed, non-streaming model probe."""

import base64
import hashlib
import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from tools import mint_pool_receipt as minter


MODEL = "fixture:1"


@pytest.mark.parametrize("row,models,expected", [
    ({"id": MODEL}, {}, True),
    ({"id": MODEL, "aliases": [MODEL]}, {}, True),
    ({"id": MODEL, "meta": {}, "owned_by": "llamacpp", "status": {"value": "loaded"}},
     {"models": [{"name": MODEL, "model": MODEL, "digest": ""}]}, True),
    ({"id": "other"}, {}, False),
    ({"id": MODEL, "aliases": [None]}, {}, False),
    ({"id": MODEL, "error": None}, {}, False),
    ({"id": MODEL, "status": "loaded"}, {}, False),
    ({"id": MODEL, "status": {"value": "loading"}}, {}, False),
    ({"id": MODEL, "status": {"value": "unloaded"}}, {}, False),
    ({"id": MODEL, "status": {"value": "loaded", "error": "failed"}}, {}, False),
    ({"id": MODEL, "status": {"value": "loaded", "failed": True}}, {}, False),
    ({"id": MODEL, "status": {"value": "loaded", "evicted": True}}, {}, False),
    ({"id": MODEL, "name": "other"}, {}, False),
    ({"id": MODEL, "meta": None}, {}, False),
    ({"id": MODEL}, {"models": None}, False),
    ({"id": MODEL}, {"models": [{"name": MODEL, "model": "other"}]}, False),
    ({"id": MODEL}, {"models": [{"name": "other", "model": MODEL}]}, False),
    ({"id": MODEL}, {"models": [{"name": MODEL, "model": MODEL, "aliases": ["other"]}]}, False),
    ({"id": MODEL}, {"models": [{"name": MODEL, "model": MODEL, "id": "other"}]}, False),
])
def test_inventory_agrees_across_operator_and_standalone_probe(monkeypatch, tmp_path, row, models, expected):
    from szl_backend_hardening import blackwell_inventory_matches

    doc = {"data": [row], **models}
    args = SimpleNamespace(model=MODEL, first=tmp_path / "first.gguf", port=19313)
    calls = []

    def listener(port, path):
        calls.append(path)
        assert path in {"/v1/models", "/props"}
        props = {"model_alias": MODEL, "model_path": str(args.first)}
        return json.dumps(doc if path == "/v1/models" else props).encode()

    monkeypatch.setattr(minter, "_local_json", listener)
    if expected:
        minter._check_split_listener(args)
        assert calls == ["/v1/models", "/props"]
    else:
        with pytest.raises(ValueError):
            minter._check_split_listener(args)
        assert calls == ["/v1/models"]
    assert blackwell_inventory_matches(doc, MODEL) is expected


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


@pytest.mark.parametrize("field,value", [
    ("tool_calls", [{"id": "x"}]), ("tool_calls", {}), ("function_call", {"name": "x"}),
    ("refusal", "refused"),
])
def test_nonterminal_ready_never_mints(monkeypatch, field, value):
    doc = completion()
    doc["choices"][0]["message"][field] = value
    ok, sent = run_probe(monkeypatch, json.dumps(doc).encode())
    assert not ok and not sent


@pytest.mark.parametrize("change", [
    "none", "aliases", "wrong_model", "duplicate_data", "extra_model", "bad_path",
    "wrong_alias", "completion", "replaced_shard", "wrong_pin", "changed_after_request",
])
def test_split_probe_is_unsigned_and_bound_to_local_listener(tmp_path, monkeypatch, capsys, change):
    paths = [tmp_path / f"fixture-{i:05d}-of-00002.gguf" for i in (1, 2)]
    manifest = hashlib.sha256()
    for i, path in enumerate(paths):
        data = bytes([i])
        path.write_bytes(data)
        manifest.update(f"{hashlib.sha256(data).hexdigest()}  {path.name}\n".encode())
    pin = manifest.hexdigest() if change != "wrong_pin" else "a" * 64
    calls = []
    requests = []

    def listener(port, path, body=None):
        assert port == 19313
        calls.append(path)
        if path == "/v1/models":
            if change == "duplicate_data":
                return b'{"data":[],"data":[{"id":"fixture:1"}]}'
            rotated = change == "changed_after_request" and bool(requests)
            tag = "other" if change == "wrong_model" or rotated else MODEL
            aliases = [MODEL, "other"] if change == "aliases" else [MODEL]
            row = {"id": tag, "aliases": aliases}
            return json.dumps({"data": [row] * (2 if change == "extra_model" else 1)}).encode()
        if path == "/props":
            return json.dumps({
                "model_alias": "other" if change == "wrong_alias" else MODEL,
                "model_path": str(paths[int(change == "bad_path")]),
            }).encode()
        assert path == "/v1/chat/completions"
        requests.append(body)
        assert json.loads(body)["max_tokens"] == 32
        if change == "replaced_shard":
            paths[1].write_bytes(b"changed")
        return json.dumps(completion(content="other" if change == "completion" else "READY")).encode()

    monkeypatch.setattr(minter, "_local_json", listener)
    monkeypatch.setattr(minter, "_read_secret", lambda *a: pytest.fail("secret read"))
    monkeypatch.setattr(minter, "mint_once", lambda *a: pytest.fail("signed probe"))
    monkeypatch.setattr(minter, "_http_json", lambda *a, **kw: pytest.fail("external request"))
    monkeypatch.setattr(minter.sys, "argv", [
        "mint_pool_receipt.py", "probe-split-model", "--port", "19313", "--first", str(paths[0]),
        "--expected", pin, "--model", MODEL,
    ])
    rc = minter.main()
    out = capsys.readouterr().out
    if change != "none":
        assert rc == 1 and not out
        if change not in ("replaced_shard", "completion", "changed_after_request"):
            assert not requests
        return
    assert rc == 0 and len(requests) == 1
    result = json.loads(out)
    assert result["manifest_sha256"] == pin
    assert result["request_sha256"] == hashlib.sha256(requests[0]).hexdigest()
    assert result["bounded_completion"] is True
    assert result["inference_verified"] is result["signed"] is result["serving"] is False
    assert not any(s in out for s in ("READY", MODEL, str(tmp_path), "127.0.0.1"))
    assert calls.count("/props") == calls.count("/v1/models") == 4


@pytest.mark.parametrize("case", [
    "valid", "pin", "missing", "extra", "conflicting_total", "changed", "metadata_error",
    "inventory_error", "rotation", "alternate", "relative_path", "unrelated",
])
def test_inventory_only_never_chats_or_issues_a_receipt(tmp_path, monkeypatch, capsys, case):
    first, second = paths = [tmp_path / f"sample-{i:05d}-of-00002.gguf" for i in (1, 2)]
    manifest = hashlib.sha256()
    for p in paths:
        data = p.name.encode()
        p.write_bytes(data)
        manifest.update(f"{hashlib.sha256(data).hexdigest()}  {p.name}\n".encode())
    if case == "missing":
        second.unlink()
    if case in {"extra", "unrelated", "conflicting_total"}:
        name = {"extra": "sample-00003-of-00002.gguf", "unrelated": "other-00001-of-00002.gguf",
                "conflicting_total": "sample-00001-of-00003.gguf"}[case]
        (tmp_path / name).write_bytes(b"other")
    if case == "changed":
        second.write_bytes(b"changed")

    calls = []

    def listener(port, path, body=None):
        assert port == 19313 and path in {"/v1/models", "/props"} and body is None
        calls.append(path)
        if path == "/v1/models":
            tag = "new" if case == "rotation" and len(calls) > 2 else MODEL
            row = {"id": tag, "aliases": ["other"] if case == "alternate" else [tag]}
            result = {"data": [row]}
            if case == "inventory_error":
                result["error"] = "private error"
        else:
            result = {"model_alias": MODEL, "model_path": str(first)}
            if case == "metadata_error":
                result["error"] = "private error"
        return json.dumps(result).encode()

    monkeypatch.setattr(minter, "_local_json", listener)
    for name in ("_read_secret", "mint_once", "_http_json", "probe_split_model", "_probe_body"):
        monkeypatch.setattr(minter, name, lambda *a, **kw: pytest.fail("unexpected side effect"))
    monkeypatch.setattr(minter.sys, "argv", [
        "mint_pool_receipt.py", "check-split-inventory", "--port", "19313",
        "--first", first.name if case == "relative_path" else str(first),
        "--model", MODEL, "--expected", "a" * 64 if case == "pin" else manifest.hexdigest(),
    ])
    rc = minter.main()
    out, err = capsys.readouterr()
    if case not in {"valid", "unrelated"}:
        assert rc == 1 and not out and err == "split inventory check failed\n"
        if case == "rotation":
            assert calls == ["/v1/models", "/props", "/v1/models"]
        return
    assert rc == 0 and not err and calls == ["/v1/models", "/props"] * 2
    assert json.loads(out) == {
        "manifest_sha256": manifest.hexdigest(), "inventory_matched": True,
        "inference_requested": False, "inference_verified": False, "signed": False,
        "serving": False, "production_authorized": False,
    }


@pytest.mark.parametrize("status,mime,size", [
    (200, "application/json", 65536), (200, "application/json", 65537),
    (302, "application/json", 5), (200, "text/html", 5), (200, "application/json", 0),
])
def test_local_probe_bounds_and_no_credential_forwarding(monkeypatch, status, mime, size):
    from unittest.mock import MagicMock

    connect = MagicMock()
    monkeypatch.setattr(minter.http.client, "HTTPConnection", connect)
    conn = connect.return_value
    reply = conn.getresponse.return_value.__enter__.return_value
    reply.status = status
    reply.headers.get_content_type.return_value = mime
    reply.read.return_value = b" " * size
    if status == 200 and mime == "application/json" and size == 65536:
        assert len(minter._local_json(19999, "/props")) == size
        reply.read.assert_called_once_with(65537)
    else:
        with pytest.raises(ValueError):
            minter._local_json(19999, "/props")
    connect.assert_called_once_with("127.0.0.1", 19999, timeout=10)
    assert "Authorization" not in conn.request.call_args.kwargs["headers"]
    conn.close.assert_called_once()
