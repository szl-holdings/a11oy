#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Synthetic append ownership and observed-checkpoint regressions."""
import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from szl_lake_store import LedgerCorruptionError, ReceiptLedger, canonical_hash


def test_append_snapshots_nested_body_before_lock_wait(tmp_path, monkeypatch):
    ledger = ReceiptLedger(str(tmp_path))
    receipt = {
        "id": "fixture-one",
        "organ": "fixture",
        "ts": "2026-01-01T00:00:00Z",
        "payload": {"observations": [{"value": 1}]},
    }
    expected = copy.deepcopy(receipt)
    waiting = threading.Event()
    lock = threading.RLock()

    class ObservedLock:
        def __enter__(self):
            waiting.set()
            lock.acquire()
            return self

        def __exit__(self, *_args):
            lock.release()

    # Use a real held lock; observe acquisition only after append's snapshot
    # and metadata work. No sleeps, mocked hash, append or disk operations.
    monkeypatch.setattr(ledger, "_lock", ObservedLock())
    with ThreadPoolExecutor(max_workers=1) as workers:
        with lock:
            pending = workers.submit(ledger.append, receipt)
            assert waiting.wait(5), "append did not reach the held lock"
            assert not pending.done()
            receipt["payload"]["observations"][0]["value"] = 2
        acknowledged = pending.result(timeout=5)

    assert acknowledged["accepted"] is True
    assert acknowledged["receipt_body_hash"] == canonical_hash(expected)
    path = tmp_path / "fixture" / "2026-01-01.ndjson"
    envelope = json.loads(path.read_bytes())
    assert envelope["receipt"] == expected
    assert envelope["receipt_body_hash"] == canonical_hash(envelope["receipt"])
    assert receipt["payload"]["observations"][0]["value"] == 2
    assert ledger.verify_chain("fixture")["ok"] is True
    assert ReceiptLedger(str(tmp_path)).verify_chain("fixture")["ok"] is True


def _acknowledged_pair(root):
    ledger = ReceiptLedger(str(root))
    first = ledger.append({
        "id": "fixture-one", "organ": "fixture", "ts": "2026-01-01T00:00:00Z",
    })
    path = root / "fixture" / "2026-01-01.ndjson"
    prefix = path.read_bytes()
    second = ledger.append({
        "id": "fixture-two", "organ": "fixture", "ts": "2026-01-01T00:00:01Z",
    })
    assert first["accepted"] is True and second["accepted"] is True
    assert second["chain_index"] == 2
    return ledger, path, prefix, path.read_bytes(), first


def test_verify_rejects_acknowledged_whole_record_truncation(tmp_path):
    ledger, path, prefix, complete, first = _acknowledged_pair(tmp_path)
    path.write_bytes(prefix)

    result = ledger.verify_chain("fixture")
    assert result["ok"] is False
    assert result["count"] == 1
    assert result["chain_head"] == first["chain_head"]
    assert result["broken"][0]["kind"] == "observed_tail_missing"
    assert result["broken"][0]["position"] == 2
    assert ledger.health()["organs"]["fixture"]["corruption"]["reason"] == "observed_tail_missing"
    with pytest.raises(LedgerCorruptionError) as error:
        ledger.append({
            "id": "fixture-three", "organ": "fixture", "ts": "2026-01-01T00:00:02Z",
        })
    assert error.value.reason == "observed_tail_missing"
    assert path.read_bytes() == prefix

    # Repairing bytes does not silently clear an observed corruption.
    path.write_bytes(complete)
    assert ledger.verify_chain("fixture")["ok"] is False
    ledger.reload()
    assert ledger.verify_chain("fixture")["ok"] is True
    assert path.read_bytes() == complete


def test_fresh_instance_and_reload_have_no_external_checkpoint(tmp_path):
    ledger, path, prefix, _complete, first = _acknowledged_pair(tmp_path)
    path.write_bytes(prefix)

    fresh = ReceiptLedger(str(tmp_path))
    assert fresh.verify_chain("fixture")["ok"] is True
    assert fresh.chain_head("fixture")["chain_head"] == first["chain_head"]
    ledger.reload()
    assert ledger.verify_chain("fixture")["ok"] is True
    assert path.read_bytes() == prefix


def test_verify_preserves_sticky_recovery_refusal_until_reload(tmp_path):
    ledger, path, prefix, complete, _first = _acknowledged_pair(tmp_path)
    path.write_bytes(prefix)
    assert ledger.health()["ok"] is False

    path.write_bytes(complete)
    result = ledger.verify_chain("fixture")
    assert result["ok"] is False
    assert result["count"] == 2
    assert result["broken"][0]["kind"] == "observed_tail_missing"
    ledger.reload()
    assert ledger.verify_chain("fixture")["ok"] is True
    assert path.read_bytes() == complete


def test_verify_rejects_rewritten_observed_head(tmp_path):
    ledger, path, _prefix, _complete, _first = _acknowledged_pair(tmp_path)
    alternate = ReceiptLedger(str(tmp_path / "alternate"))
    alternate.append({
        "id": "alternate-one", "organ": "fixture", "ts": "2026-01-01T00:00:00Z",
    })
    alternate.append({
        "id": "alternate-two", "organ": "fixture", "ts": "2026-01-01T00:00:01Z",
    })
    alternate_path = tmp_path / "alternate" / "fixture" / "2026-01-01.ndjson"
    replacement = alternate_path.read_bytes()
    path.write_bytes(replacement)

    result = ledger.verify_chain("fixture")
    assert result["ok"] is False
    assert result["count"] == 2
    assert result["broken"][0]["kind"] == "observed_head_mismatch"
    assert result["broken"][0]["position"] == 2
    assert path.read_bytes() == replacement
