#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline checks for the Khipu -> Agent Audit Trail export (no network)."""

import copy
import hashlib
import itertools
import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

import szl_khipu
import szl_khipu_aat as aat

ROOT = Path(__file__).resolve().parents[1]
PRINCIPAL = {"principal_type": "organization",
             "principal_id": "urn:szl:org:szl-holdings",
             "authority_ref": None}


def _f64(hex_bits: str) -> float:
    return struct.unpack(">d", bytes.fromhex(hex_bits))[0]


# ------------------------------------------------------------------ RFC 8785
@pytest.mark.parametrize("bits,expected", [
    ("0000000000000000", "0"),
    ("8000000000000000", "0"),
    ("0000000000000001", "5e-324"),
    ("7fefffffffffffff", "1.7976931348623157e+308"),
    ("4340000000000000", "9007199254740992"),
    ("4430000000000000", "295147905179352830000"),
])
def test_jcs_numbers_match_rfc8785_ieee754_vectors(bits, expected):
    assert aat.jcs_dumps(_f64(bits)) == expected


@pytest.mark.parametrize("value,expected", [
    (1e21, "1e+21"), (1e20, "100000000000000000000"), (0.000001, "0.000001"),
    (1e-7, "1e-7"), (4.50, "4.5"), (2e-3, "0.002"), (1e30, "1e+30"),
    (0.000000000000000000000000001, "1e-27"), (-1.5, "-1.5"), (100.0, "100"),
    (333333333.33333329, "333333333.3333333"), (7, "7"), (-0.0, "0"),
])
def test_jcs_number_serialization_follows_ecmascript(value, expected):
    assert aat.jcs_dumps(value) == expected


def test_jcs_rfc8785_section_3_2_2_example():
    value = {"numbers": [333333333.33333329, 1e30, 4.50, 2e-3,
                         0.000000000000000000000000001],
             "string": "\u20ac$\u000f\nA'B\"\\\\\"/",
             "literals": [None, True, False]}
    assert aat.jcs_dumps(value) == (
        '{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,'
        '4.5,0.002,1e-27],"string":"\u20ac$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}')


def test_jcs_sorts_member_names_by_utf16_code_units():
    value = {"\u20ac": "Euro Sign", "\r": "Carriage Return",
             "\ufb33": "Hebrew Letter Dalet With Dagesh", "1": "One",
             "\U0001F600": "Emoji: Grinning Face", "\u0080": "Control",
             "\u00f6": "Latin Small Letter O With Diaeresis"}
    order = ["\r", "1", "\u0080", "\u00f6", "\u20ac", "\U0001F600", "\ufb33"]
    expected = "{" + ",".join(
        aat.jcs_dumps(k) + ":" + aat.jcs_dumps(value[k]) for k in order) + "}"
    assert aat.jcs_dumps(value) == expected


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"),
                                 2 ** 53 + 1, "\ud800", {1: "x"}, b"raw",
                                 {"k": object()}])
def test_jcs_refuses_values_outside_its_model(bad):
    with pytest.raises((ValueError, TypeError)):
        aat.jcs_dumps(bad)


# ------------------------------------------------------------------ export
def _fresh_dag(actions=("policy.evaluate", "provenance.composite", "deploy")):
    dag = szl_khipu.KhipuDAG("aat-test-organ", ns="a11oy-test")
    for i, action in enumerate(actions):
        dag.emit(action, {"i": i})
    return dag


def _uuids():
    counter = itertools.count()
    return lambda: "00000000-0000-4000-8000-%012d" % next(counter)


def _export(dag=None, **kw):
    dag = dag or _fresh_dag()
    return aat.export_dag(dag, principal=PRINCIPAL, agent_version="1.1.0",
                          now=lambda: 4102444800.0, new_uuid=_uuids(), **kw)


def test_export_produces_a_verifiable_closed_session():
    out = _export()
    assert out["status"] == "EXPORTED"
    assert out["kind"] == "szl.khipu-aat-export/v1"
    assert out["aat_revision"] == "draft-sharif-agent-audit-trail-11"
    records = out["records"]
    assert len(records) == 3 + 2
    assert aat.verify_records(records) == {
        "ok": True, "broken_at": None, "reason": None,
        "records_checked": 5, "complete": True}


def test_every_record_carries_the_mandatory_fields_and_honest_labels():
    records = _export()["records"]
    for i, record in enumerate(records):
        for field in aat.MANDATORY_FIELDS:
            assert field in record, (i, field)
        assert record["trust_level"] == "L0"
        assert record["principal"] == PRINCIPAL
        assert record["sequence_number"] == i
        assert record["agent_id"] == "urn:szl:a11oy:khipu:a11oy-test:aat-test-organ"
        assert "signature" not in record and "signer_kid" not in record
    genesis, close = records[0], records[-1]
    assert genesis["prev_hash"] is None and genesis["parent_record_id"] is None
    assert genesis["action_detail"]["event"] == "session_start"
    assert genesis["record_phase"] == "concurrent"
    assert genesis["action_detail"]["szl_export"]["synthesized_at_export"] is True
    assert close["action_detail"]["event"] == "session_end"
    assert close["record_phase"] == "post_execution"
    assert close["action_detail"]["record_count"] == len(records)
    for record in records[1:-1]:
        assert record["action_type"] == "decision"
        assert record["record_phase"] == "post_execution"


def test_prev_hash_is_sha256_of_jcs_of_previous_record():
    records = _export()["records"]
    for prev, cur in zip(records, records[1:]):
        expected = hashlib.sha256(aat.jcs_bytes(prev)).hexdigest()
        assert cur["prev_hash"] == expected
        assert cur["parent_record_id"] == prev["record_id"]


def test_session_hash_concatenates_raw_prev_hashes():
    records = _export()["records"]
    raw = b"".join(bytes.fromhex(r["prev_hash"]) for r in records[1:])
    assert records[-1]["action_detail"]["session_hash"] == hashlib.sha256(raw).hexdigest()


def test_translated_records_keep_the_khipu_link_and_signature_label():
    dag = _fresh_dag()
    receipts = dag.tail(dag.depth())
    records = _export(dag)["records"][1:-1]
    for receipt, record in zip(receipts, records):
        link = record["action_detail"]["szl_khipu"]
        assert link["digest"] == receipt["digest"]
        assert link["prev"] == receipt["prev"]
        assert link["payload_digest_sha3_256"] == receipt["payload_digest"]
        assert link["signature"] == "DSSE_PLACEHOLDER"
        assert record["action_detail"]["decision_type"] == receipt["action"]


def test_timestamps_are_rfc3339_utc_and_non_decreasing():
    records = _export()["records"]
    stamps = [r["timestamp"] for r in records]
    for s in stamps:
        assert aat._RFC3339_UTC.match(s), s
    assert [aat._parse_utc(s) for s in stamps] == sorted(aat._parse_utc(s) for s in stamps)


def test_export_reads_only_and_never_signs():
    dag = _fresh_dag()
    head, depth = dag.head(), dag.depth()
    out = _export(dag)
    assert (dag.head(), dag.depth()) == (head, depth)
    assert out["signature_status"] == "UNSIGNED"
    assert any("Article 12" in line for line in out["not_claimed"])
    assert any("Conjecture 2" in line for line in out["not_claimed"])


def test_empty_chain_exports_genesis_and_close_only():
    out = _export(szl_khipu.KhipuDAG("aat-empty", ns="a11oy-test"))
    assert out["status"] == "EXPORTED"
    assert [r["action_detail"]["event"] for r in out["records"]] == [
        "session_start", "session_end"]
    assert aat.verify_records(out["records"])["ok"] is True


# ------------------------------------------------------------------ tamper
def test_tampered_record_breaks_the_chain_at_the_next_record():
    records = _export()["records"]
    bad = copy.deepcopy(records)
    bad[2]["action_detail"]["decision_type"] = "something.else"
    result = aat.verify_records(bad)
    assert result["ok"] is False
    assert (result["broken_at"], result["reason"]) == (3, "PREV_HASH_MISMATCH")


def test_dropped_tail_record_breaks_the_session_hash():
    records = _export()["records"]
    bad = records[:-2] + records[-1:]
    assert aat.verify_records(bad)["ok"] is False


def test_open_tail_is_reported_inconclusive_not_complete():
    records = _export()["records"][:-1]
    result = aat.verify_records(records)
    assert result["ok"] is True and result["complete"] == "INCONCLUSIVE_TAIL"


def test_post_execution_denial_is_refused_by_the_verifier():
    records = _export()["records"]
    bad = copy.deepcopy(records[:2])
    bad[1]["outcome"] = "denied"
    assert aat.verify_records(bad)["reason"] == "PRE_EXECUTION_REQUIRED"


@pytest.mark.parametrize("field,value,reason", [
    ("action", "forged", "KHIPU_DIGEST_MISMATCH"),
    ("prev", "f" * 64, "KHIPU_PREV_LINK_MISMATCH"),
    ("seq", 7, "KHIPU_SEQ_MISMATCH"),
])
def test_broken_khipu_chain_is_blocked_with_no_records(field, value, reason):
    dag = _fresh_dag()
    receipts = [dict(r) for r in dag.tail(dag.depth())]
    receipts[1][field] = value
    out = aat.export_chain(receipts, organ=dag.organ, ns=dag.ns,
                           principal=PRINCIPAL, agent_version="1.1.0")
    assert out["status"] == "BLOCKED"
    assert out["records"] == [] and out["khipu_chain_verified"] is False
    assert (out["blocked_at"], out["reason"]) == (1, reason)


def test_receipt_missing_fields_is_blocked():
    out = aat.export_chain([{"organ": "x"}], organ="x", ns="a11oy",
                           principal=PRINCIPAL, agent_version="1.1.0")
    assert out["status"] == "BLOCKED"
    assert out["reason"] == "KHIPU_RECEIPT_FIELDS_MISSING"


# ------------------------------------------------------------------ inputs
@pytest.mark.parametrize("principal", [
    None, {},
    {"principal_type": "robot", "principal_id": "urn:x:y", "authority_ref": None},
    {"principal_type": "service", "principal_id": "not a uri", "authority_ref": None},
    {"principal_type": "service", "principal_id": "urn:x:y"},
    {"principal_type": "service", "principal_id": "urn:x:y", "authority_ref": ""},
    {"principal_type": "service", "principal_id": "urn:x:y", "authority_ref": None,
     "extra": 1},
])
def test_principal_is_required_and_validated(principal):
    with pytest.raises(ValueError):
        aat.export_dag(_fresh_dag(), principal=principal, agent_version="1.1.0")


@pytest.mark.parametrize("version", ["", "1.1", "v1.1.0", "01.1.0", None])
def test_agent_version_must_be_semver(version):
    with pytest.raises(ValueError):
        aat.export_dag(_fresh_dag(), principal=PRINCIPAL, agent_version=version)


# ------------------------------------------------------------------ CLI
def test_cli_exports_and_verifies_offline(tmp_path):
    dag = _fresh_dag()
    src = tmp_path / "receipts.json"
    src.write_text(json.dumps(dag.tail(dag.depth())), encoding="utf-8")
    cmd = [sys.executable, "-B", str(ROOT / "szl_khipu_aat.py")]
    run = subprocess.run(
        cmd + ["export", str(src), "--organ", dag.organ, "--ns", dag.ns,
               "--principal-type", "organization",
               "--principal-id", "urn:szl:org:szl-holdings",
               "--agent-version", "1.1.0"],
        capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert run.returncode == 0, run.stderr
    out = tmp_path / "export.json"
    out.write_text(run.stdout, encoding="utf-8")
    check = subprocess.run(cmd + ["verify", str(out)], capture_output=True,
                           text=True, cwd=ROOT, timeout=60)
    assert check.returncode == 0, check.stdout + check.stderr
    assert json.loads(check.stdout)["complete"] is True
