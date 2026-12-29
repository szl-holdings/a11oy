# SPDX-License-Identifier: Apache-2.0
"""Exercise the actual A11oy routes with temporary ledgers and a recording mirror."""
import asyncio
import json
import threading
from unittest.mock import Mock, patch

import pytest
from starlette.requests import Request

import szl_lake_ingest as ingest
import szl_lake_store as store

ROW = {"organ": "synthetic", "id": "same", "ts": "2026-01-01T00:00:00Z", "body": 1}
OTHER = dict(ROW, body=2)


@pytest.fixture
def context(tmp_path, monkeypatch):
    ledger = store.ReceiptLedger(str(tmp_path))
    mirror = Mock(return_value={"state": "queued"})
    monkeypatch.setattr(ingest, "get_default_ledger", lambda: ledger)
    monkeypatch.setattr(ingest, "_mirror_to_dataset", mirror)
    return ledger, mirror


def request(raw, kind=b"application/json", receive=None):
    async def body():
        return {"type": "http.request", "body": raw, "more_body": False}
    return Request({"type": "http", "method": "POST", "path": "/api/lake/v1/receipts",
                    "headers": [(b"content-type", kind)]}, receive or body)


def post(data):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    response = asyncio.run(ingest._post_receipts(request(raw)))
    return response.status_code, json.loads(response.body)


def test_v1_duplicate_preserves_bytes_and_v2_reopens(context, tmp_path):
    db, mirror = context
    path = tmp_path / ROW["organ"] / "2026-01-01.ndjson"
    path.parent.mkdir()
    link = dict(receipt_id=ROW["id"], organ=ROW["organ"], ts=ROW["ts"],
                prev_hash=None, chain_index=1)
    envelope = dict(link, schema="szl.lake.receipt/v1", chain_alg="sha3_256",
                    chain_hash=store.canonical_hash(link), receipt=ROW,
                    ingested_at=ROW["ts"], energy={"label": "UNAVAILABLE"})
    initial = (json.dumps(envelope) + "\n").encode()
    path.write_bytes(initial)
    duplicate = ingest.record_receipt(ROW)
    assert duplicate["state"] == "LOCAL_DUPLICATE"
    assert duplicate["receipt_body_hash"] == store.canonical_hash(ROW)
    assert ingest.record_receipt(OTHER)["state"] == "REJECTED"
    assert mirror.call_count == 1
    assert post(dict(ROW, id="next", ts="2026-01-02T00:00:00Z"))[0] == 200
    assert path.read_bytes() == initial
    reopened = store.ReceiptLedger(db.root)
    assert reopened.verify_chain("synthetic")["ok"]
    assert reopened.lookup_receipt("next", "synthetic")["state"] == "LOCAL_PRESENT"
    assert reopened.query(organ="synthetic")[0]["schema"] == "szl.lake.receipt/v2"


@pytest.mark.parametrize("data", [OTHER, [OTHER], [ROW, OTHER],
                                  json.dumps(ROW).encode() + b"\n" + json.dumps(OTHER).encode()])
def test_conflict_is_not_a_duplicate(context, data):
    db, mirror = context
    db.append(ROW)
    status, body = post(data)
    assert status == 409 and body["error"] == "receipt_identity_conflict"
    mirror.assert_not_called()
    assert db.chain_head("synthetic")["chain_index"] == 1


def test_partial_batch_reports_unknown_without_retry(context):
    db, mirror = context
    db.append(ROW)
    prefix = dict(ROW, id="prefix")
    status, body = post([prefix, OTHER, dict(ROW, id="tail")])
    assert status == 409 and body["state"] == "UNKNOWN"
    assert body["retry_admitted"] is False and len(body["results"]) == 2
    assert db.chain_head("synthetic")["chain_index"] == 2
    mirror.assert_called_once_with(prefix)


def test_valid_batch_preserves_original_wire_body(context):
    db, mirror = context
    item = {"id": "bare"}
    status, body = post([item, item, ROW])
    assert status == 200
    assert (body["accepted"], body["duplicates"], body["total"]) == (2, 1, 3)
    assert body["results"][0]["organ"] == "unknown"
    assert all(result["receipt_body_hash"] == store.canonical_hash(row)
               for result, row in zip(body["results"], [item, item, ROW]))
    assert db.verify_chain("unknown")["ok"]
    assert mirror.call_count == 3


@pytest.mark.parametrize("duplicate", [False, True])
@pytest.mark.parametrize("field", [None, "0" * 64])
def test_unbound_ack_cannot_reach_mirror(context, field, duplicate):
    db, mirror = context
    result = dict(accepted=not duplicate, duplicate=duplicate,
                  organ="synthetic", receipt_id=ROW["id"])
    if field is not None:
        result["receipt_body_hash"] = field
    with patch.object(db, "append", return_value=result):
        assert ingest.record_receipt(ROW)["state"] == "UNKNOWN"
        assert post(ROW)[0] == 503
    mirror.assert_not_called()


@pytest.mark.parametrize("body,status", [
    (b'{"id":"a","id":"b"}', 400), (b'{"x":1e1000}', 400),
    (b'[]', 400), ([ROW, {"organ": "bad/organ"}], 400),
    ([ROW] * 257, 413), (b' ' * (1024 * 1024 + 1), 413),
])
def test_invalid_input_never_writes(context, body, status):
    db, mirror = context
    with patch.object(db, "append") as append:
        assert post(body)[0] == status
        append.assert_not_called()
    mirror.assert_not_called()


def test_cancelled_caller_holds_slot_until_writer_finishes(context, monkeypatch):
    db, mirror = context
    entered, release = threading.Event(), threading.Event()
    original = db.append

    def slow(row):
        entered.set()
        if not release.wait(5):
            raise TimeoutError()
        return original(row)

    async def exercise():
        slot = threading.BoundedSemaphore(1)
        monkeypatch.setattr(ingest, "_INGEST_SLOTS", slot)
        req = request(json.dumps(ROW).encode())
        task = asyncio.create_task(ingest._post_receipts(req))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert (await ingest._post_receipts(request(b"{}"))).status_code == 503
        finally:
            release.set()
            await asyncio.gather(*list(ingest._INGEST_WORKERS))
        assert slot.acquire(blocking=False)
        slot.release()

    with patch.object(db, "append", side_effect=slow) as append:
        asyncio.run(exercise())
        append.assert_called_once()
    mirror.assert_called_once_with(ROW)
