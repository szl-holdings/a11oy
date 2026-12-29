# SPDX-License-Identifier: Apache-2.0
"""The integrity report must not bless a ledger that a fresh writer rejects."""
import json

import pytest

from szl_lake_store import LedgerCorruptionError, ReceiptLedger, _link_hash


@pytest.mark.parametrize("change,reason", [
    ("algorithm", "malformed_envelope"),
    ("wrong_organ", "organ_mismatch"),
    ("bool_index", "malformed_envelope"),
    ("float_index", "malformed_envelope"),
    ("invalid_timestamp_type", "malformed_envelope"),
    ("duplicate", "duplicate_receipt_id"),
])
def test_verify_and_recovery_agree_on_invalid_envelopes(tmp_path, change, reason):
    writer = ReceiptLedger(str(tmp_path))
    writer.append({"id": "item", "organ": "fixture"})
    path = next(tmp_path.rglob("*.ndjson"))
    original = path.read_bytes()
    env = json.loads(original)
    if change == "algorithm":
        env["chain_alg"] = "unknown"
    elif change == "wrong_organ":
        env["organ"] = "elsewhere"
    elif change == "bool_index":
        env["chain_index"] = True
    elif change == "float_index":
        env["chain_index"] = 1.0
    elif change == "invalid_timestamp_type":
        env["ts"] = 7
    elif change == "duplicate":
        env["chain_index"] = 2
        env["prev_hash"] = env["chain_hash"]

    # Isolate envelope validation from link continuity.
    env["chain_hash"] = _link_hash(
        env["prev_hash"], env["receipt_id"], env["organ"], env["ts"],
        env["chain_index"], env["receipt_body_hash"])
    data = (original if change == "duplicate" else b"") + json.dumps(env).encode() + b"\n"
    path.write_bytes(data)

    reader = ReceiptLedger(str(tmp_path))
    result = reader.verify_chain("fixture")
    assert not result["ok"]
    assert result["broken"][0]["kind"] == reason
    assert result["broken"][0]["position"] == (2 if change == "duplicate" else 1)
    with pytest.raises(LedgerCorruptionError) as err:
        reader.append({"id": "later", "organ": "fixture"})
    assert err.value.reason == reason
    assert path.read_bytes() == data
