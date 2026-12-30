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
    rec, args = _handoff(limit=80)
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
    assert reader.replay_packed_review(saved, payload_digest=digest, **args)["status"] == rec["status"]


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


def _handoff(last=0.91, *, limit=None, ultra=False):
    rec = score(last)
    task = "Write a degree converter."
    proposal = "def celsius(f): return (f - 32) * 5 / 9"
    if ultra:
        rec["reader"], rec["reader_model"] = reader.ULTRA_PAIR[1]
    rec["prompt_sha256"] = reader._sha256(reader._coding_prompt(task, limit))
    rec["answer_sha256"] = reader._sha256(proposal)
    return rec, dict(task=task, proposal=proposal if rec["status"] == policy.ADMITTED else None,
                     weights=tuple(rec["weights"]), reader_id=rec["reader"],
                     max_proposal_chars=limit)


def _send(rec, args):
    digest = KhipuDAG._digest(rec)
    return reader.replay_packed_review(
        transport.pack_score(rec, payload_digest=digest), payload_digest=digest, **args,
    )


@pytest.mark.parametrize("last", [0.91, 0.0, 0.01])
@pytest.mark.parametrize("ultra", [False, True])
@pytest.mark.parametrize("limit", [None, 80])
def test_replay_packed_review_preserves_decision_without_voters(last, ultra, limit, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("replay tried to call a voter or write a receipt")

    monkeypatch.setattr(reader, "_coding_lookup", forbidden)
    monkeypatch.setattr(reader, "_default_lookup", forbidden)
    monkeypatch.setattr(reader.szl_khipu, "get_dag", forbidden)
    rec, args = _handoff(last, limit=limit, ultra=ultra)
    args["weights"] = iter(args["weights"])
    result = _send(rec, args)
    assert result["advisory"] is True
    assert result["status"] == (policy.ADMITTED if last == 0.91 else policy.DENY)
    assert result["admit"]["gm"] == rec["gm"]
    assert set(result) == {"advisory", "status", "reason", "admit"}


@pytest.mark.parametrize("field,wrong", [
    ("task", None), ("task", False), ("task", "  "), ("task", "A different request"),
    ("proposal", None), ("proposal", 1), ("proposal", ""), ("proposal", "changed"),
    ("weights", None), ("weights", [1, 3, 2, 1]), ("reader_id", reader.ULTRA_READER_ID),
    ("max_proposal_chars", 81), ("max_proposal_chars", None),
])
def test_replay_packed_review_requires_original_inputs(field, wrong):
    rec, args = _handoff(limit=80)
    with pytest.raises(ValueError):
        _send(rec, dict(args, **{field: wrong}))


def test_replay_packed_review_rejects_draft_on_denial_and_wrong_retained_digest():
    rec, args = _handoff(last=0.0)
    with pytest.raises(ValueError):
        _send(rec, dict(args, proposal=_handoff()[1]["proposal"]))
    token = transport.pack_score(rec, payload_digest=KhipuDAG._digest(rec))
    with pytest.raises(ValueError):
        reader.replay_packed_review(token, payload_digest="0"*64, **args)


@pytest.mark.parametrize("change", [{"reader": "other"}, {"gm": 0.25},
                                    {"proposer_model": "other"}, {"tau": 0.99}])
def test_replay_packed_review_rechecks_policy_despite_consistent_digest(change):
    rec, args = _handoff()
    with pytest.raises(ValueError):
        _send(dict(rec, **change), args)


def test_replay_packed_review_checks_inclusive_proposal_bound():
    rec, args = _handoff()
    length = len(args["proposal"])
    rec, args = _handoff(limit=length)
    assert _send(rec, args)["status"] == policy.ADMITTED
    rec, args = _handoff(limit=length - 1)
    with pytest.raises(ValueError):
        _send(rec, args)
