# SPDX-License-Identifier: Apache-2.0
"""Offline checks for the operator score handoff. No provider calls."""
import base64
import hashlib
import json
import shutil
import subprocess

import pytest

import szl_second_reader as reader
import szl_verify_nine as policy
from szl_khipu import KhipuDAG
from tools import coding_score_transport as transport


def score(last=0.91):
    ids = [item["id"] for item in reader.CODING_CHECKS]
    checks = json.dumps(reader.CODING_CHECKS, sort_keys=True, separators=(",", ":"))
    scores = dict(zip(ids, [0.95, 0.96, 0.92, last]))
    weights = [2.0, 3.0, 2.0, 1.0]
    result, reason = reader._decision(scores, ids, weights, policy.POLICY_TAU)
    return dict(
        kind=reader.KIND, stage="admit", replay_version="second-reader-score/v1",
        check_ids=ids, checks_sha256=hashlib.sha256(checks.encode()).hexdigest(),
        prompt_sha256="a"*64, answer_sha256="b"*64,
        proposer=reader.DEFAULT_PROPOSER_ID, reader=reader.DEFAULT_READER_ID,
        proposer_model=reader.CODING_PAIR[0][1], reader_model=reader.CODING_PAIR[1][1],
        trust_ceiling=policy.TRUST_CEILING, weights=weights, scores=scores,
        tau=policy.POLICY_TAU, status=result["status"], gm=result["gm"], reason=reason,
    )


@pytest.mark.parametrize("last", [0.91, 0.0, 0.01])
@pytest.mark.parametrize("metered", [True, False])
def test_handoff_preserves_even_denied_records(last, metered):
    rec = score(last)
    if metered:
        rec["usage"] = {"reader": None, "proposer": {"input_tokens": 0, "output_tokens": 2}}
    expected = KhipuDAG._digest(rec)
    token = transport.pack_score(rec, payload_digest=expected)
    assert isinstance(token, str)
    restored = transport.unpack_score(token, payload_digest=expected)
    assert restored == rec and restored is not rec
    assert type(restored["weights"][-1]) is float
    assert KhipuDAG._digest(restored) == expected
    verdict = reader.replay_decision(restored, payload_digest=expected, checks=reader.CODING_CHECKS)
    assert verdict["advisory"] and verdict["status"] == rec["status"]
    assert (restored["status"] == policy.ADMITTED) == (last == 0.91)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_node_round_trip():
    rec = score()
    digest = KhipuDAG._digest(rec)
    token = transport.pack_score(rec, payload_digest=digest)
    js = "process.stdout.write(JSON.stringify(JSON.parse(require('fs').readFileSync(0,'utf8'))))"
    output = subprocess.run(
        ["node", "-e", js], input=json.dumps([rec, token]), text=True, capture_output=True,
        check=True, timeout=10,
    )
    rewritten, saved = json.loads(output.stdout)
    assert KhipuDAG._digest(rewritten) != digest
    assert transport.unpack_score(saved, payload_digest=digest) == rec


def test_reject_foreign_digest_or_altered_record():
    rec = score()
    digest = KhipuDAG._digest(rec)
    token = transport.pack_score(rec, payload_digest=digest)
    with pytest.raises(ValueError):
        transport.unpack_score(token, payload_digest="f"*64)
    for field, value in [("reader", "other"), ("weights", [1.0]*4),
                         ("answer_sha256", "c"*64), ("tau", 0.9)]:
        changed = dict(rec, **{field: value})
        with pytest.raises(ValueError):
            transport.pack_score(changed, payload_digest=digest)
    changed = dict(rec, gm=0.1)
    # A matching digest alone cannot validate the score. Replay must still run.
    changed_digest = KhipuDAG._digest(changed)
    saved = transport.pack_score(changed, payload_digest=changed_digest)
    unpacked = transport.unpack_score(saved, payload_digest=changed_digest)
    with pytest.raises(ValueError):
        reader.replay_decision(unpacked, payload_digest=changed_digest, checks=reader.CODING_CHECKS)


@pytest.mark.parametrize("usage", [
    {}, [], None, {"reader": None, "proposer": {}},
    {"proposer": None, "reader": {"input_tokens": True, "output_tokens": 2}},
    {"proposer": None, "reader": {"input_tokens": -1, "output_tokens": 0}},
    {"proposer": None, "reader": {"input_tokens": 3, "output_tokens": 5, "extra": 7}},
])
def test_malformed_usage(usage):
    rec = dict(score(), usage=usage)
    with pytest.raises(ValueError):
        transport.pack_score(rec, payload_digest=KhipuDAG._digest(rec))


def test_only_score_shape():
    for rec in [None, {}, dict(score(), proposal="example"), dict(score(), reader_model=""),
                dict(score(), prompt_sha256=""), dict(score(), tau=float("nan"))]:
        with pytest.raises(ValueError):
            transport.pack_score(rec, payload_digest=KhipuDAG._digest(rec))


@pytest.mark.parametrize("value", [
    "", None, 1, b"YQ==", "YQ=", "AB==", "AAB=", "A===", "A!AA",
    "éAAA", "AA A", "AA-A", "AA_A", "YQ==\n", "YQ==YQ==", "AAAA",
])
def test_bad_input(value):
    with pytest.raises(ValueError):
        transport.unpack_score(value, payload_digest="f"*64)


def test_duplicate_keys_and_alternate_representations():
    rec = score()
    digest = KhipuDAG._digest(rec)
    raw = base64.b64decode(transport.pack_score(rec, payload_digest=digest))
    for invalid in [b'{"gm":0,' + raw[1:], raw.replace(b'"scores":{', b'"scores":{"task":0,'),
                    b" " + raw, raw.replace(b"1.0]", b"1e0]"), b"\xff", b"[" * 2000,
                    b'{"n":NaN}', b'{"n":1e999}', b'{"n":Infinity}']:
        assert invalid != raw
        with pytest.raises(ValueError):
            transport.unpack_score(base64.b64encode(invalid).decode(), payload_digest=digest)


def test_size_boundary_checked_before_decode(monkeypatch):
    rec = score()
    rec["reader_model"] = "x" * (65536 - len(transport._canonical(rec)) + len(rec["reader_model"]))
    digest = KhipuDAG._digest(rec)
    token = transport.pack_score(rec, payload_digest=digest)
    assert len(base64.b64decode(token)) == 65536
    assert transport.unpack_score(token, payload_digest=digest) == rec

    def unexpected(*args, **kwargs):
        pytest.fail("oversized value reached decoder")

    monkeypatch.setattr(base64, "b64decode", unexpected)
    for n in (65537, 65538, 65539, 100000):
        value = base64.b64encode(b"a" * n).decode()
        with pytest.raises(ValueError):
            transport.unpack_score(value, payload_digest=digest)
