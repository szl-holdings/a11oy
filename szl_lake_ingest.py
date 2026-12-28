"""
szl_lake_ingest.py — Unified Receipt Ledger ingest router for the a11oy Space
Doctrine v11 LOCKED 749/14/163 | kernel c7c0ba17 | Λ = Conjecture 1 (OPEN)

Vendored + adapted from szl-holdings/szl-lake (szl_lake_server.py routes), same
org, Apache-2.0 — vendored as a per-file copy rather than a cross-repo dependency
so the import resolves offline in the a11oy HF Space image.

Mounts the Unified Receipt Ledger onto the LIVE a11oy FastAPI app under
/api/lake/v1 so a11oy is the one durable sink every SZL component POSTs to:

  POST /api/lake/v1/receipts     ingest one receipt (JSON object), a JSON array,
                                 or an NDJSON batch (Content-Type x-ndjson)
  GET  /api/lake/v1/receipts     query: ?organ=&since=&limit=
  GET  /api/lake/v1/chain/head   per-organ Khipu chain head + count: ?organ=
  GET  /api/lake/v1/health       store reachable, total + per-organ counts

Routing: raw Starlette Route objects inserted at the HEAD of app.router.routes —
the PROVEN serve.py pattern (szl_governed_api.register) so the new namespace wins
over the /api/a11oy/{path:path} Node proxy + the /{full_path:path} SPA catch-all.

DURABILITY (honest) — local append acknowledgement means write, flush and fsync
returned for the configured $SZL_LAKE_DIR. It does not establish provider
persistence or recovery. A duplicate proves only an identity in the local ledger.
The optional HF dataset mirror is queued separately; queueing is not acknowledged
remote publication. An append error can follow a persisted write, so its outcome
remains UNKNOWN with a stable receipt identity and bounded read-only readback.
Readback may prove local readability, never a missing write or fsync durability.

On boot, hydrate_from_dataset() replays the mirrored receipts back through the
local ledger so the in-process Khipu chain head is reconstructed from the durable
dataset (best-effort, in a daemon thread; honest no-op when huggingface_hub / the
token / the repo are absent). See HYDRATE/ROADMAP notes inline.

stdlib + (optional) szl_hf_bucket. Apache-2.0 — SZL Holdings 2026.
"""
# NOTE: deliberately NO `from __future__ import annotations` here — this file
# defines Starlette route handlers (KNOWN_GOTCHAS #3: lazy PEP-563 annotations
# break FastAPI/Pydantic validation at runtime).

import asyncio
import json
import os
import sys
import threading

from szl_lake_store import (
    ReceiptIdentityConflict, canonical_hash, get_default_ledger,
    receipt_write_metadata, strict_json_loads,
)

API_PREFIX = "/api/lake/v1"

# Durable mirror target — the existing public "verify-it-yourself" dataset.
CORPUS_REPO_DEFAULT = "SZLHOLDINGS/a11oy-verifiable-corpus"
# Dataset directory (prefix) for the unified-ledger receipt stream, kept separate
# from the existing receipts/ theorems/ formulas/ prefixes used by szl_corpus_publish.
LAKE_PREFIX = "lake"
# Documented env contract — the one sink URL other components (ouroboros / hatun /
# router / mesh / vsp-otel / trust) POST to. The parent sets the Space env var;
# this is the code-level default + documentation anchor.
RECEIPT_SINK_URL = "https://szlholdings-a11oy.hf.space/api/lake/v1"

_bucket = None
_bucket_lock = threading.Lock()
_hydrated = False
_hydrate_lock = threading.Lock()


def corpus_repo():
    return os.environ.get("SZL_CORPUS_REPO") or CORPUS_REPO_DEFAULT


def _get_bucket():
    """Cached HFBucket for the durable dataset mirror. Returns None (honest
    degrade) when huggingface_hub / token / repo are unavailable — never raises."""
    global _bucket
    with _bucket_lock:
        if _bucket is not None:
            return _bucket
        try:
            from szl_hf_bucket import HFBucket  # lazy: heavy-ish import
        except Exception:
            return None
        try:
            b = HFBucket(repo_id=corpus_repo(), source="a11oy", prefix=LAKE_PREFIX)
            b.start()
        except Exception:
            return None
        _bucket = b
        return b


def _mirror_to_dataset(receipt):
    """Fire-and-forget durable mirror of one receipt to the HF dataset.

    HFBucket.append writes to a local queue file (fast, no network) and nudges a
    debounced background flusher, so this does not block the caller's hot path.
    Never raises; returns an honest status dict."""
    try:
        b = _get_bucket()
        if b is None:
            return {"ok": False, "reason": "hf dataset mirror unavailable "
                    "(no HF_TOKEN / repo / huggingface_hub) — local-only this process"}
        res = b.append(receipt, kind="lake_receipt")
        return {"ok": True, "queued": res.get("queued"), "state": res.get("state")}
    except Exception as e:  # never raise into a governed turn
        return {"ok": False, "reason": "mirror error: %r" % (e,)}


def record_receipt(receipt, organ="a11oy"):
    """Append once; distinguish a local acknowledgement from an unknown outcome.

    Mirror queueing is separate from acknowledged remote publication. Never retry
    an uncertain append here: retain its identity and expose read-only readback.
    """
    try:
        if not isinstance(receipt, dict):
            raise ValueError("receipt must be a JSON object")
        rec = dict(receipt)
        rec.setdefault("organ", organ)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return _rejected("invalid_receipt")
    return _append_one(rec)


def _rejected(error):
    return {"accepted": False, "duplicate": False, "state": "REJECTED",
            "write_attempted": False, "error": error,
            "mirror": {"state": "NOT_ATTEMPTED", "publication": "NOT_ACKNOWLEDGED"}}


def _append_one(receipt):
    # Freeze nested objects before the storage call. The mirror must receive
    # the very same body, even if the caller changes its input during fsync.
    try:
        rec = strict_json_loads(json.dumps(receipt, allow_nan=False))
        body_hash = canonical_hash(rec)
        normalized_organ, rid, _, _ = receipt_write_metadata(rec)
    except Exception as exc:
        return {"accepted": False, "duplicate": False, "state": "REJECTED",
                "write_attempted": False, "error": type(exc).__name__,
                "mirror": {"state": "NOT_ATTEMPTED",
                           "publication": "NOT_ACKNOWLEDGED"}}
    led = None
    try:
        led = get_default_ledger()
        result = led.append(rec)
    except ReceiptIdentityConflict:
        # The canonical store raises this before writing the conflicting row.
        return dict(_rejected("receipt_identity_conflict"),
                    receipt_id=rid, organ=normalized_organ)
    except Exception as exc:
        # The append may have reached write/flush/fsync before raising. An
        # absent or failed readback never proves that no bytes were persisted.
        try:
            readback = led.lookup_receipt(rid, normalized_organ) if led else {
                "state": "UNKNOWN", "reason": "ledger unavailable"}
        except Exception:
            readback = {"state": "UNKNOWN", "reason": "readback unavailable"}
        return {"accepted": False, "duplicate": False, "state": "UNKNOWN",
                "receipt_id": rid, "organ": normalized_organ,
                "write_attempted": True, "error": type(exc).__name__,
                "readback": readback,
                "mirror": {"state": "NOT_ATTEMPTED",
                           "publication": "NOT_ACKNOWLEDGED"}}
    if not isinstance(result, dict):
        result = {"state": "UNKNOWN"}
    else:
        try:
            # Validate and snapshot the entire acknowledgement before any mirror.
            result = json.loads(json.dumps(result, allow_nan=False))
        except (ValueError, TypeError, OverflowError, RecursionError):
            result = {"state": "UNKNOWN", "reason": "append status was not strict JSON"}
    # A legacy or contradictory status cannot authorize publication.
    try:
        unchanged = canonical_hash(rec) == body_hash
    except (TypeError, ValueError, RecursionError, OverflowError):
        unchanged = False
    bound = (result.get("receipt_body_hash") == body_hash and unchanged
             and "error" not in result and result.get("ok", True) is True)
    acknowledged = (bound and result.get("accepted") is True
                    and result.get("duplicate") is False
                    and result.get("receipt_id") == rid
                    and result.get("organ") == normalized_organ
                    and ("write_attempted" not in result or result["write_attempted"] is True)
                    and result.get("state") in (None, "LOCAL_ACKNOWLEDGED"))
    duplicate = (bound and result.get("duplicate") is True
                 and result.get("accepted") is False
                 and result.get("receipt_id") == rid
                 and result.get("organ") == normalized_organ
                 and ("write_attempted" not in result or type(result["write_attempted"]) is bool)
                 and result.get("state") in (None, "LOCAL_DUPLICATE"))
    result["state"] = ("LOCAL_ACKNOWLEDGED" if acknowledged else
                       "LOCAL_DUPLICATE" if duplicate else "UNKNOWN")
    if result["state"] == "UNKNOWN":
        # A contradictory or foreign append contract cannot authorize mirroring.
        result = dict(accepted=False, duplicate=False, receipt_id=rid,
                      organ=normalized_organ, state="UNKNOWN", write_attempted=True)
        result["mirror"] = {"state": "NOT_ATTEMPTED",
                            "publication": "NOT_ACKNOWLEDGED"}
    else:
        try:
            mirror = _mirror_to_dataset(rec)
            # Do not surface transport exception text on the public HTTP route.
            result["mirror"] = {k: mirror[k] for k in ("ok", "queued", "state") if k in mirror}
        except Exception:
            result["mirror"] = {"ok": False, "state": "UNKNOWN"}
        result["mirror"]["publication"] = "NOT_ACKNOWLEDGED"
    return result


def hydrate_from_dataset(limit=0):
    """Reconstruct the in-process Khipu chain by replaying the durable dataset.

    Pulls the mirrored receipts from SZLHOLDINGS/a11oy-verifiable-corpus (prefix
    lake/) and re-appends each through the local ledger. The per-organ chain_hash
    is a deterministic function of (prev_hash, receipt_id, organ, ts, chain_index),
    so replaying the same receipts in order rebuilds the identical chain head;
    ledger.append is idempotent on receipt id/hash, so re-hydration is safe.

    Best-effort and honest: returns a status dict, never raises. Honest no-op
    when the dataset is unreachable (no token / repo / huggingface_hub).

    ROADMAP: this replays the FULL stream each boot. For a large ledger this
    should be bounded by reading the committed head.json chain-state + only the
    tail shards rather than read_all(); tracked as a follow-up. The mirror itself
    (write durability) is LIVE — this hydrate is the read-back half.
    """
    global _hydrated
    with _hydrate_lock:
        if _hydrated:
            return {"ok": True, "already": True}
        b = _get_bucket()
        if b is None:
            return {"ok": False, "reason": "dataset unreachable — chain starts empty this process"}
        replayed = duplicates = 0
        try:
            records = b.read_all()
            if limit:
                records = records[-int(limit):]
            led = get_default_ledger()
            for rec in records:
                payload = rec.get("payload") if isinstance(rec, dict) else None
                if not isinstance(payload, dict):
                    continue
                r = led.append(payload)
                if r.get("accepted"):
                    replayed += 1
                elif r.get("duplicate"):
                    duplicates += 1
            _hydrated = True
            return {"ok": True, "replayed": replayed, "duplicates": duplicates}
        except Exception as e:
            return {"ok": False, "reason": "hydrate error: %r" % (e,)}


# Admission and cancellation handling follow szl-lake 474e03ed.
MAX_INGEST_BYTES = 1024 * 1024
MAX_INGEST_FRAMES = 4096
INGEST_YIELD_EVERY_FRAMES = 32
MAX_INGEST_RECEIPTS = 256
MAX_INGEST_NESTING = 64
INGEST_BODY_TIMEOUT_SECONDS = 5.0
_INGEST_SLOTS = threading.BoundedSemaphore(16)
_INGEST_WORKERS: set[asyncio.Task] = set()
_INGEST_WORKERS_LOCK = threading.Lock()


class _IngressRejected(ValueError):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def _declared_length(request) -> int | None:
    # ASGI sees server-decoded body events and the headers still visible
    # at that boundary; this does not attest the original HTTP wire framing.
    # Normalize names here even if a synthetic/middleware scope retains case.
    values = []
    transfers = []
    for name, value in request.headers.raw:
        if name.lower() == b"content-length":
            values.append(value.decode("latin-1"))
        elif name.lower() == b"transfer-encoding":
            transfers.append(value)
    if transfers:
        if values:
            raise _IngressRejected(400, "ambiguous_transfer_framing")
        if (request.scope.get("http_version") != "1.1"
                or len(transfers) != 1
                or transfers[0].strip(b" \t").lower() != b"chunked"):
            raise _IngressRejected(400, "unsupported_transfer_framing")
        # A sole HTTP/1.1 chunked marker may remain visible after the ASGI
        # server has dechunked. Consume its body bytes, not chunk syntax.
    if not values:
        return None
    if len(values) != 1 or not values[0].isascii() or not values[0].isdigit():
        raise _IngressRejected(400, "invalid_content_length")
    digits = values[0].lstrip("0") or "0"
    if len(digits) > len(str(MAX_INGEST_BYTES)):
        raise _IngressRejected(413, "receipt_body_too_large")
    size = int(digits)
    if size > MAX_INGEST_BYTES:
        raise _IngressRejected(413, "receipt_body_too_large")
    return size


def _check_body_deadline(deadline: float) -> None:
    if asyncio.get_running_loop().time() >= deadline:
        raise _IngressRejected(408, "receipt_body_timeout")


async def _read_ingest_body(request, deadline: float) -> bytes:
    from starlette.requests import ClientDisconnect
    _check_body_deadline(deadline)
    declared = _declared_length(request)
    body = bytearray()
    for frame in range(1, MAX_INGEST_FRAMES + 1):
        # Starlette stream() filters empty frames; receive can be immediately
        # ready without yielding. Count and time-check every ASGI message.
        _check_body_deadline(deadline)
        message = await request.receive()
        _check_body_deadline(deadline)
        if not isinstance(message, dict):
            raise _IngressRejected(400, "invalid_body_event")
        if message.get("type") == "http.disconnect":
            raise ClientDisconnect()
        if message.get("type") != "http.request":
            raise _IngressRejected(400, "invalid_body_event")
        chunk = message.get("body", b"")
        more = message.get("more_body", False)
        if not isinstance(chunk, bytes) or type(more) is not bool:
            raise _IngressRejected(400, "invalid_body_event")
        if len(chunk) > MAX_INGEST_BYTES - len(body):
            raise _IngressRejected(413, "receipt_body_too_large")
        if declared is not None and len(chunk) > declared - len(body):
            raise _IngressRejected(400, "content_length_mismatch")
        body.extend(chunk)
        if not more:
            break
        if frame == MAX_INGEST_FRAMES:
            raise _IngressRejected(413, "receipt_body_too_many_frames")
        if frame % INGEST_YIELD_EVERY_FRAMES == 0:
            await asyncio.sleep(0)
    else:
        raise _IngressRejected(413, "receipt_body_too_many_frames")
    if declared is not None and len(body) != declared:
        raise _IngressRejected(400, "content_length_mismatch")
    _check_body_deadline(deadline)
    return bytes(body)


def _validate_batch(receipts: list[dict]) -> list[dict]:
    if not receipts:
        raise ValueError("no receipts found in body")
    if len(receipts) > MAX_INGEST_RECEIPTS:
        raise _IngressRejected(413, "receipt_batch_too_large")
    # A bounded wire body can still contain a deeply nested structure that
    # cannot be canonicalized safely. Validate before any receipt is appended.
    stack = [(receipt, 1) for receipt in receipts]
    while stack:
        value, depth = stack.pop()
        if depth > MAX_INGEST_NESTING:
            raise ValueError("receipt nesting exceeds limit")
        if isinstance(value, dict):
            stack.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            stack.extend((child, depth + 1) for child in value)
    return receipts

def _parse_body(raw: bytes, content_type: str) -> list[dict]:
    """Parse a request body into a list of receipt dicts.

    Supports: a single JSON object, a JSON array of objects, or NDJSON (one
    JSON object per line — signalled by content-type or detected heuristically).
    """
    text = raw.decode("utf-8").strip()
    if not text:
        raise ValueError("empty request body")

    ct = (content_type or "").lower()
    is_ndjson = "ndjson" in ct or "application/x-ndjson" in ct

    if not is_ndjson:
        # Try strict JSON first (object or array).
        try:
            parsed = strict_json_loads(text)
        except json.JSONDecodeError:
            is_ndjson = True  # fall through to line parsing
        else:
            if isinstance(parsed, dict):
                return _validate_batch([parsed])
            if isinstance(parsed, list):
                if not all(isinstance(x, dict) for x in parsed):
                    raise ValueError("JSON array must contain only objects")
                return _validate_batch(parsed)
            raise ValueError("body must be a JSON object, array, or NDJSON")

    receipts: list[dict] = []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = strict_json_loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"NDJSON line {n} is not valid JSON: {e}")
        if not isinstance(obj, dict):
            raise ValueError(f"NDJSON line {n} is not a JSON object")
        if len(receipts) >= MAX_INGEST_RECEIPTS:
            raise _IngressRejected(413, "receipt_batch_too_large")
        receipts.append(obj)
    return _validate_batch(receipts)


def _ingest(request, raw):
    """Parse and preflight the whole batch before the first local append."""
    from starlette.responses import JSONResponse
    try:
        rows = _parse_body(raw, request.headers.get("content-type", ""))
        seen = {}
        for row in rows:
            organ, rid, _, _ = receipt_write_metadata(row)
            body = canonical_hash(row)
            if seen.setdefault((organ, rid), body) != body:
                return JSONResponse(_rejected("receipt_identity_conflict"), status_code=409)
    except _IngressRejected as error:
        return JSONResponse(_rejected(error.code), status_code=error.status)
    except (ValueError, TypeError, OverflowError, RecursionError, OSError):
        return JSONResponse(_rejected("invalid_receipt"), status_code=400)

    results = []
    for row in rows:
        result = _append_one(row)
        results.append(result)
        if result["state"] in ("UNKNOWN", "REJECTED"):
            status = 503 if result["state"] == "UNKNOWN" else 409
            if len(rows) == 1:
                return JSONResponse(result, status_code=status)
            # A committed prefix is possible. Never claim batch success or
            # send it again after a partial or ambiguous outcome.
            return JSONResponse({"error": result.get("error", "unconfirmed_write"),
                                 "state": "UNKNOWN", "results": results,
                                 "total": len(rows), "retry_admitted": False},
                                status_code=status)
    if len(results) == 1:
        return JSONResponse(results[0])
    accepted = sum(row["accepted"] for row in results)
    return JSONResponse({"accepted": accepted, "duplicates": len(results) - accepted,
                         "total": len(results), "results": results})


async def _post_receipts(request):
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import ClientDisconnect
    from starlette.responses import JSONResponse
    slot = _INGEST_SLOTS
    if not slot.acquire(blocking=False):
        return JSONResponse(status_code=503, content={"error": "ingest_busy"},
                            headers={"Retry-After": "1"})
    handed_off = False
    try:
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + INGEST_BODY_TIMEOUT_SECONDS
            raw = await asyncio.wait_for(
                _read_ingest_body(request, deadline),
                timeout=max(0.0, deadline - loop.time()))
            # wait_for alone is not a deadline fence if receive never yields.
            # Recheck immediately before durable-worker admission.
            _check_body_deadline(deadline)
        except asyncio.TimeoutError:
            return JSONResponse(status_code=408, content={"error": "receipt_body_timeout"})
        except ClientDisconnect:
            return JSONResponse(status_code=400, content={"error": "receipt_body_disconnected"})
        except _IngressRejected as exc:
            return JSONResponse(status_code=exc.status, content={"error": exc.code})
        # Keep the admission slot until actual worker completion, even if
        # the requester cancels while fsync is running. A lost response does
        # not undo a durable append; the existing receipt idempotency applies.
        task = asyncio.create_task(run_in_threadpool(_ingest, request, raw))
        with _INGEST_WORKERS_LOCK:
            _INGEST_WORKERS.add(task)

        def finished(worker: asyncio.Task) -> None:
            with _INGEST_WORKERS_LOCK:
                _INGEST_WORKERS.discard(worker)
            try:
                if not worker.cancelled():
                    worker.exception()  # observe exceptions after caller cancellation
            finally:
                slot.release()

        task.add_done_callback(finished)
        handed_off = True
        return await asyncio.shield(task)
    finally:
        if not handed_off:
            slot.release()


def register(app, ns="a11oy"):  # pragma: no cover
    """Attach the Unified Receipt Ledger ingest surface to the live a11oy app.

    Routes are inserted at the HEAD of app.router.routes (the proven serve.py
    pattern) so /api/lake/v1/* wins over the Node proxy + SPA catch-all. Honest
    degrade: if Starlette is absent, returns the app unchanged (never raises)."""
    try:
        from starlette.routing import Route
        from starlette.responses import JSONResponse
    except Exception:
        return {"registered": [], "status": "starlette-absent"}

    async def _get_receipts(request):
        qp = request.query_params
        organ = qp.get("organ")
        since = qp.get("since")
        if "receipt_id" in qp:
            try:
                result = await asyncio.to_thread(get_default_ledger().lookup_receipt, qp["receipt_id"], organ)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        try:
            limit = int(qp.get("limit", "100"))
        except (TypeError, ValueError):
            limit = 100
        limit = max(0, min(limit, 10000))
        try:
            results = await asyncio.to_thread(get_default_ledger().query, organ=organ, since=since, limit=limit)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse({"organ": organ, "since": since, "limit": limit,
                             "count": len(results), "results": results})

    async def _chain_head(request):
        organ = request.query_params.get("organ")
        if not organ:
            return JSONResponse({"error": "missing required query param 'organ'"}, status_code=400)
        try:
            return JSONResponse(await asyncio.to_thread(get_default_ledger().chain_head, organ))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    async def _health(request=None):
        return JSONResponse(await asyncio.to_thread(get_default_ledger().health))

    # Register the canonical /api/lake/v1/* paths (the form documented in the env
    # contract) plus the post-strip /v1/lake/* alias, mirroring the multi-form
    # registration szl_governed_api uses so it wins regardless of front-door strip.
    routes = [
        (API_PREFIX + "/receipts",   _post_receipts, ["POST"]),
        (API_PREFIX + "/receipts",   _get_receipts,  ["GET"]),
        (API_PREFIX + "/chain/head", _chain_head,    ["GET"]),
        (API_PREFIX + "/health",     _health,        ["GET"]),
        ("/v1/lake/receipts",        _post_receipts, ["POST"]),
        ("/v1/lake/receipts",        _get_receipts,  ["GET"]),
        ("/v1/lake/chain/head",      _chain_head,    ["GET"]),
        ("/v1/lake/health",          _health,        ["GET"]),
    ]
    registered = []
    for path, fn, methods in routes:
        app.router.routes.insert(0, Route(path, fn, methods=methods))
        registered.append("%s %s" % ("/".join(methods), path))

    # Kick off boot-time hydrate in a daemon thread so a slow/unreachable dataset
    # never delays app startup. Honest no-op when the dataset is unavailable.
    try:
        threading.Thread(target=hydrate_from_dataset, name="szl-lake-hydrate",
                         daemon=True).start()
    except Exception as e:
        print("[a11oy] lake hydrate thread NOT started: %r" % (e,), file=sys.stderr)

    return {"registered": registered, "status": "ok", "sink": RECEIPT_SINK_URL}

