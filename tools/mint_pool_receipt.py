#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Pool-attester inference-receipt minter (compute-pool/v1).

The signed mode runs beside the sovereign serving path. Each cycle:

  1. resolves the exact served model digest from the local Ollama /api/tags;
  2. performs one bounded chat completion through the SOVEREIGN SERVING PATH
     (the same fail-closed proxy + Bearer the production Space uses);
  3. hashes the exact request/response bytes (never embeds their content);
  4. builds the compute-pool/v1 inference-receipt payload;
  5. DSSE-signs it with the dedicated pool-attester P-256 key (the private key
     is generated on and NEVER leaves this machine; only the public PEM +
     SHA-256 pin are published to the Space);
  6. pushes the envelope to the Space's fail-closed ingestion route
     (POST /api/a11oy/v1/compute-pool/receipts), where it is re-verified
     against the pinned trust root before atomic bounded storage.

Loop cadence must stay <= half the Space freshness window (default 120 s for
a 300 s window).  The receipt binds hashes and identifiers only: no raw
prompt or completion content ever enters a receipt (the contract verifier
rejects content-bearing payloads outright).

Requires: cryptography (ECDSA P-256).  Stdlib only otherwise.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import stat
import sys
from pathlib import Path
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Optional

RECEIPT_SCHEMA = "szl.compute-pool.inference-receipt/v1"
RECEIPT_PAYLOAD_TYPE = "application/vnd.szl.compute-pool.inference-receipt+json"
POOL_KEY_ID = "a11oy-pool-attester-v1"
POOL_ISSUER = "a11oy-pool-attester"
POOL_AUDIENCE = "a11oy-compute-pool"
POOL_PREDICATE = "szl.compute-pool.inference-qualification/v1"
POOL_MEASUREMENT_CONTRACT = "szl.compute-pool.measurement-contract/v1"

_PROBE_PROMPT = "Health probe. Reply with the single word: READY"
_USER_AGENT = "a11oy-pool-attester/1.0"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirect hops: a redirect would replay Authorization elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Proxy-free, redirect-free opener: ambient HTTP(S)_PROXY must never see this
# module's Bearer tokens (localhost sovereign serving + public Space ingest);
# the exactly-configured URL is the only origin ever contacted.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler)


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def pae(payload_type: str, body: bytes) -> bytes:
    t = payload_type.encode("utf-8")
    return b"DSSEv1 " + str(len(t)).encode() + b" " + t + b" " + str(len(body)).encode() + b" " + body


def _read_secret(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read().strip()


def _http_json(url: str, *, method: str = "GET", body: Optional[bytes] = None, token: Optional[str] = None,
               timeout_s: float) -> tuple[int, Optional[bytes]]:
    request = urllib.request.Request(url, data=body, method=method)
    request.add_header("User-Agent", _USER_AGENT)
    if token:
        request.add_header("Authorization", "Bearer " + token)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    try:
        # Sovereign secrets never traverse an ambient proxy or a redirect hop.
        with _OPENER.open(request, timeout=timeout_s) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as error:
        return int(error.code), error.read() if error.fp else None
    except (urllib.error.URLError, OSError, TimeoutError):
        return 0, None


# This producer is shipped standalone, without the backend package.
def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous JSON object")
    return result


def _reject_constant(_value):
    raise ValueError("non-standard JSON constant")


def _json_object(raw: Optional[bytes]) -> Dict[str, Any]:
    try:
        value = json.loads((raw or b"").decode("utf-8"), object_pairs_hook=_unique_fields,
                           parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _model_digest(base_url: str, token: str, model: str, timeout_s: float) -> Optional[str]:
    status, raw = _http_json(base_url.rstrip("/") + "/api/tags", token=token, timeout_s=timeout_s)
    if status != 200 or not raw:
        return None
    models = _json_object(raw).get("models")
    if not isinstance(models, list):
        return None
    resolved = None
    for entry in models:
        if not isinstance(entry, dict):
            continue
        identities = [entry[key] for key in ("model", "name") if key in entry]
        if model not in identities:
            continue
        # Never choose between contradictory aliases or duplicate tag records.
        if any(identity != model for identity in identities):
            return None
        digest = entry.get("digest")
        if not isinstance(digest, str):
            return None
        digest = digest.removeprefix("sha256:")
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            return None
        if resolved is not None and digest != resolved:
            return None
        resolved = digest
    return resolved


def verify_split_model(first: Path, expected: str) -> str:
    """Read-only file check for split GGUF deployments. Never issues a receipt."""
    match = re.fullmatch(r"([A-Za-z0-9_.-]+)-00001-of-([0-9]{5})\.gguf", first.name)
    if not match or not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("invalid first shard or manifest pin")
    prefix, count = match.groups()
    if not 2 <= int(count) <= 128:
        raise ValueError("invalid shard count")
    parts = [first.with_name(f"{prefix}-{i:05d}-of-{count}.gguf") for i in range(1, int(count) + 1)]

    def fingerprint(info):
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            raise ValueError("invalid shard")
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def snapshot():
        # Reject conflicting totals and out-of-range indices for this model.
        pattern = re.compile(re.escape(prefix) + r"-[0-9]{5}-of-[0-9]{5}\.gguf")
        observed = [fingerprint(p.lstat()) for p in parts]
        names = {p.name for p in first.parent.iterdir() if pattern.fullmatch(p.name)}
        if names != {p.name for p in parts}:
            raise ValueError("ambiguous split model")
        return observed

    before = snapshot()
    manifest = hashlib.sha256()
    for part, observed in zip(parts, before):
        with part.open("rb") as handle:
            if fingerprint(os.fstat(handle.fileno())) != observed:
                raise ValueError("shard changed during verification")
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        manifest.update(f"{digest}  {part.name}\n".encode("ascii"))
    if before != snapshot() or manifest.hexdigest() != expected:
        raise ValueError("shard verification failed")
    return manifest.hexdigest()


def _valid_probe(raw: bytes, args: Any, duration_ms: float) -> bool:
    """A gateway error or truncated generation must never become signed success."""
    if not 0 < duration_ms <= args.timeout_ms or round(duration_ms, 3) <= 0:
        return False
    doc = _json_object(raw)
    if doc.get("model") != args.model or doc.get("error") is not None:
        return False
    choices, usage = doc.get("choices"), doc.get("usage")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(usage, dict):
        return False
    choice = choices[0]
    if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
        return False
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return False
    if (message.get("tool_calls") not in (None, []) or message.get("function_call") is not None
            or message.get("refusal") is not None):
        return False
    content = message.get("content")
    if not isinstance(content, str) or content.strip() != "READY":
        return False
    inputs, outputs = usage.get("prompt_tokens"), usage.get("completion_tokens")
    return (type(inputs) is int and 0 < inputs <= args.max_input_tokens
            and type(outputs) is int and 0 < outputs <= args.max_output_tokens)


def _probe_body(args: Any) -> bytes:
    return canonical_json({
        "model": args.model,
        "messages": [{"role": "user", "content": _PROBE_PROMPT}],
        "max_tokens": args.max_output_tokens,
        "temperature": 0,
        "stream": False,
    })


def _local_json(port: int, path: str, body: Optional[bytes] = None) -> bytes:
    # Dedicated llama.cpp listener on this host. No gateway credentials, redirects
    # or proxy settings belong on this diagnostic path.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET" if body is None else "POST", path, body=body,
                     headers={"Accept": "application/json", "Content-Type": "application/json"})
        with conn.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise ValueError("local JSON response required")
            raw = response.read(65537)
            if not raw or len(raw) > 65536:
                raise ValueError("invalid response size")
            return raw
    finally:
        conn.close()


# Keep this copy aligned with szl_backend_hardening. This tool ships standalone.
def blackwell_inventory_matches(doc: Any, model: str) -> bool:
    """Require all advertised identities to agree before using a private listener."""
    if not isinstance(model, str) or not model.strip() or not isinstance(doc, dict) or "error" in doc:
        return False
    rows = doc.get("data")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return False
    row = rows[0]
    if row.get("id") != model:
        return False
    # llama.cpp can return an Ollama-compatible list alongside the OpenAI list.
    # It is optional, but the two views must describe exactly the same model.
    if "models" in doc:
        models = doc["models"]
        if not isinstance(models, list) or len(models) != 1 or not isinstance(models[0], dict):
            return False
        if models[0].get("name") != model or models[0].get("model") != model:
            return False
        rows = [row, models[0]]
    for item in rows:
        if "error" in item or any(item.get(k, model) != model for k in ("id", "name", "model")):
            return False
        if item.get("aliases", []) not in ([], [model]):
            return False
        if "meta" in item and not isinstance(item["meta"], dict):
            return False
        if "status" in item:
            status = item["status"]
            if (not isinstance(status, dict) or status.get("value") != "loaded" or "error" in status
                    or status.get("failed", False) is not False or status.get("evicted", False) is not False):
                return False
    return True


def _check_split_listener(args: Any) -> None:
    doc = _json_object(_local_json(args.port, "/v1/models"))
    if not blackwell_inventory_matches(doc, args.model):
        raise ValueError("model mismatch")
    props = _json_object(_local_json(args.port, "/props"))
    if ("error" in props or props.get("model_alias") != args.model
            or props.get("model_path") != str(args.first)):
        raise ValueError("listener configuration mismatch")


def check_split_inventory(args: Any) -> str:
    """Check the listener on both sides of one complete, read-only shard pass."""
    if (not 1024 <= args.port <= 65535 or not args.first.is_absolute()
            or not args.model.strip() or len(args.model) > 256):
        raise ValueError("invalid local model arguments")
    _check_split_listener(args)
    digest = verify_split_model(args.first, args.expected)
    _check_split_listener(args)
    return digest


def probe_split_model(args: Any) -> Dict[str, Any]:
    """Check a local split GGUF and one chat response without signing or uploading."""
    digest = check_split_inventory(args)
    request = _probe_body(args)
    started = time.monotonic()
    raw = _local_json(args.port, "/v1/chat/completions", request)
    elapsed = (time.monotonic() - started) * 1000.0
    if not _valid_probe(raw, args, elapsed):
        raise ValueError("completion not confirmed")
    _check_split_listener(args)
    if verify_split_model(args.first, args.expected) != digest:
        raise ValueError("manifest changed")
    _check_split_listener(args)
    usage = _json_object(raw)["usage"]
    return {
        "manifest_sha256": digest,
        "request_sha256": hashlib.sha256(request).hexdigest(),
        "response_sha256": hashlib.sha256(raw).hexdigest(),
        "duration_ms": round(elapsed, 3),
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "bounded_completion": True,
        "signed": False,
        "serving": False,
        "inference_verified": False,
    }


def mint_once(args: Any, private_key: Any) -> bool:
    token = _read_secret(args.token_file)
    digest = _model_digest(args.base_url, token, args.model, args.timeout_ms / 1000.0)
    if digest is None:
        print("mint: model digest unavailable (fabric unreachable or model missing)", file=sys.stderr)
        return False
    request_body = _probe_body(args)
    started = time.monotonic()
    status, response_body = _http_json(
        args.base_url.rstrip("/") + "/v1/chat/completions",
        method="POST",
        body=request_body,
        token=token,
        timeout_s=args.timeout_ms / 1000.0,
    )
    duration_ms = (time.monotonic() - started) * 1000.0
    if status != 200 or not response_body or not _valid_probe(response_body, args, duration_ms):
        print(f"mint: bounded inference unverified (status={status})", file=sys.stderr)
        return False
    # The registry tag may have changed while the completion was in flight.
    if _model_digest(args.base_url, token, args.model, args.timeout_ms / 1000.0) != digest:
        print("mint: model digest changed or became unavailable", file=sys.stderr)
        return False
    observed_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    payload = {
        "schema_version": RECEIPT_SCHEMA,
        "node_id": args.node_id,
        "model_id": args.model,
        "model_digest_sha256": digest,
        "observed_at": observed_at,
        "request_sha256": hashlib.sha256(request_body).hexdigest(),
        "response_sha256": hashlib.sha256(response_body).hexdigest(),
        "duration_ms": round(duration_ms, 3),
        "success": True,
        "serving": True,
        "bounds": {
            "timeout_ms": args.timeout_ms,
            "max_input_tokens": args.max_input_tokens,
            "max_output_tokens": args.max_output_tokens,
        },
        "issuer": POOL_ISSUER,
        "audience": POOL_AUDIENCE,
        "predicate_type": POOL_PREDICATE,
        "measurement_contract": POOL_MEASUREMENT_CONTRACT,
    }
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    body = canonical_json(payload)
    signature = private_key.sign(pae(RECEIPT_PAYLOAD_TYPE, body), ec.ECDSA(hashes.SHA256()))
    envelope = canonical_json({
        "payloadType": RECEIPT_PAYLOAD_TYPE,
        "payload": base64.b64encode(body).decode("ascii"),
        "signatures": [{"keyid": args.key_id, "sig": base64.b64encode(signature).decode("ascii")}],
    })
    ingest_token = _read_secret(args.ingest_token_file)
    status, raw = _http_json(
        args.ingest_url,
        method="POST",
        body=envelope,
        token=ingest_token,
        timeout_s=args.ingest_timeout_s,
    )
    digest = hashlib.sha256(envelope).hexdigest()
    ack = _json_object(raw)
    if (status != 202 or ack.get("accepted") is not True or ack.get("receipt_sha256") != digest
            or ack.get("node_id") != args.node_id or ack.get("observed_at") != observed_at):
        print(f"mint: storage acknowledgement unconfirmed (status={status})", file=sys.stderr)
        return False
    print("mint: accepted " + digest[:16])
    return True


def main() -> int:
    if sys.argv[1:2] in (["check-split-inventory"], ["probe-split-model"]):
        read_only = sys.argv[1] == "check-split-inventory"
        probe = argparse.ArgumentParser(description=(
            check_split_inventory.__doc__ if read_only else probe_split_model.__doc__))
        probe.add_argument("--first", required=True, type=Path)
        probe.add_argument("--expected", required=True)
        probe.add_argument("--port", required=True, type=int)
        probe.add_argument("--model", required=True)
        probe.set_defaults(timeout_ms=10000, max_input_tokens=256, max_output_tokens=32)
        try:
            args = probe.parse_args(sys.argv[2:])
            if read_only:
                digest = check_split_inventory(args)
                result = {"manifest_sha256": digest, "inventory_matched": True,
                          "inference_requested": False, "inference_verified": False,
                          "signed": False, "serving": False, "production_authorized": False}
            else:
                result = probe_split_model(args)
        except (OSError, http.client.HTTPException, ValueError):
            print("split inventory check failed" if read_only else "split model probe failed",
                  file=sys.stderr)
            return 1
        print(json.dumps(result))
        return 0

    if sys.argv[1:2] == ["verify-split-model"]:
        check = argparse.ArgumentParser(description=verify_split_model.__doc__)
        check.add_argument("--first", required=True, type=Path)
        check.add_argument("--expected", required=True)
        args = check.parse_args(sys.argv[2:])
        try:
            digest = verify_split_model(args.first, args.expected)
        except (OSError, ValueError):
            print("split model verification failed", file=sys.stderr)
            return 1
        print(json.dumps({"manifest_sha256": digest, "signed": False, "inference_verified": False}))
        return 0

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--key", required=True, help="pool-attester P-256 private key (PEM, stays on this machine)")
    parser.add_argument("--token-file", required=True, help="sovereign gateway bearer token file (serving path auth)")
    parser.add_argument("--ingest-token-file", required=True, help="Space ingestion bearer token file")
    parser.add_argument("--node-id", default="omen-betterwithage")
    parser.add_argument("--key-id", default=POOL_KEY_ID, help="DSSE keyid the Space trust root expects for --key")
    parser.add_argument("--model", default="llama3.1:8b")
    parser.add_argument("--base-url", default="http://127.0.0.1:11436", help="sovereign serving-path base URL")
    parser.add_argument("--ingest-url", default="https://a-11-oy.com/api/a11oy/v1/compute-pool/receipts")
    parser.add_argument("--interval", type=int, default=120, help="seconds between receipts (<= half freshness window)")
    parser.add_argument("--timeout-ms", type=int, default=10000)
    parser.add_argument("--max-input-tokens", type=int, default=256)
    parser.add_argument("--max-output-tokens", type=int, default=32)
    parser.add_argument("--ingest-timeout-s", type=float, default=20.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    from cryptography.hazmat.primitives import serialization
    with open(args.key, "rb") as handle:
        private_key = serialization.load_pem_private_key(handle.read(), password=None)
    if not hasattr(private_key, "curve") or getattr(private_key, "curve").name != "secp256r1":
        print("mint: key must be an ECDSA P-256 private key", file=sys.stderr)
        return 2

    while True:
        accepted = mint_once(args, private_key)
        if args.once:
            # Fail closed on the oneshot: an unreachable fabric, a failed
            # inference, or a refused ingestion must not look green to cron.
            return 0 if accepted else 1
        time.sleep(max(10, args.interval))


if __name__ == "__main__":
    sys.exit(main())
