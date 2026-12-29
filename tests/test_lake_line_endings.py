# SPDX-License-Identifier: Apache-2.0
"""Verification and recovery must agree on the physical record boundary."""
import pytest

from szl_lake_store import LedgerCorruptionError, ReceiptLedger


@pytest.mark.parametrize("ending", [b"", b"\r", b"   "])
def test_final_json_needs_lf(tmp_path, ending):
    writer = ReceiptLedger(str(tmp_path))
    writer.append({"id": "one", "organ": "fixture"})
    writer.append({"id": "two", "organ": "fixture"})
    path = next(tmp_path.rglob("*.ndjson"))
    partial = path.read_bytes().removesuffix(b"\n") + ending
    path.write_bytes(partial)
    reader = ReceiptLedger(str(tmp_path))
    result = reader.verify_chain("fixture")
    assert result["ok"] is False
    assert result["broken"][0]["kind"] == "unterminated_record"
    assert result["broken"][0]["position"] == 2
    with pytest.raises(LedgerCorruptionError) as error:
        reader.append({"id": "three", "organ": "fixture"})
    assert error.value.reason == "unterminated_record"
    assert path.read_bytes() == partial


@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b"\n \t"])
def test_valid_line_endings_and_trailing_blank_space(tmp_path, ending):
    ledger = ReceiptLedger(str(tmp_path))
    ledger.append({"id": "one", "organ": "fixture"})
    path = next(tmp_path.rglob("*.ndjson"))
    path.write_bytes(path.read_bytes().removesuffix(b"\n") + ending)
    reader = ReceiptLedger(str(tmp_path))
    assert reader.verify_chain("fixture")["ok"]
    assert reader.chain_head("fixture")["count"] == 1
