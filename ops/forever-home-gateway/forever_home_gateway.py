#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Loopback-only gateway for two pinned GGUF aliases on forever-home (PROPOSAL).

Generalized from ops/vm-model-gateway/gateway.py at 38deeb43. Its transport,
framing, handler and receipt-chain code is reused here; copied blocks are
marked and test_forever_home_startup.py checks them against that source.
Nothing in this file installs, enables or deploys anything.
"""

import argparse
import hashlib
import hmac
import http.client
import json
import os
import pathlib
import re
import signal
import socket
import socketserver
import stat
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = pathlib.Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
import szl_dsse  # noqa: E402 - canonical A11oy P-256 DSSE implementation

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from forever_home_config import (  # noqa: E402
    INGRESSES, LOOPBACK_HOST, MODEL_PINS, StartupRefusal, load_config, rehash_pinned_files,
    strict_json,
)

PAYLOAD_TYPE = "application/vnd.szl.forever-home-gateway+json"
RECEIPT_SCHEMA = "szl.forever-home-gateway-receipt/v1"
CHAIN_SCHEMA = "szl.forever-home-gateway-chain/v1"
MAX_REQUEST = 65536
MAX_RESPONSE = 2097152
# a11oy_code_orchestrator._protected_forge_complete admits 1-2048 tokens and
# ayllu's default turn asks for 1000, so the vm gateway's 1024 is too small here.
MAX_TOKENS = 2048
ALLOWED_REQUEST = {"model", "messages", "response_format", "stream", "max_tokens", "temperature", "seed"}
ALLOWED_MESSAGE = {"role", "content"}
# Each loopback listener refuses the identity headers of the other ingress.
REFUSED_HEADER_PREFIX = {"cloudflare_access": "tailscale-", "tailscale": "cf-"}
CREDENTIAL_BEARER = "gateway-bearer"
CREDENTIAL_SIGNER = "gateway-signing-key.pem"
# Same character set the A11oy client accepts for A11OY_MODEL_API_KEY.
BEARER = re.compile(r"[A-Za-z0-9._~+/\-]+=*\Z")
SIGNER_ENV_NAMES = tuple(szl_dsse.PRIVATE_KEY_ENV_VARS) + (
    "A11OY_RECEIPT_KEY_PEM", "A11OY_RECEIPT_KEY_PATH", "A11OY_RECEIPT_KEY_DIR")
REQUEST_ID = re.compile(r"[0-9a-f]{32}\Z")
ERROR_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_:.\-]{0,95}\Z")
STOP_GRACE_SECONDS = 40


# now, canonical and digest: copied verbatim from ops/vm-model-gateway/gateway.py.
def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def valid_request(obj, aliases):
    """vm-model-gateway's request contract, widened to two aliases and MAX_TOKENS."""
    if not isinstance(obj, dict) or set(obj) - ALLOWED_REQUEST:
        raise ValueError("request_fields")
    if type(obj.get("model")) is not str or obj["model"] not in aliases:
        raise ValueError("model_alias")
    if obj.get("stream") is not False:
        raise ValueError("stream")
    messages = obj.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 16:
        raise ValueError("messages")
    for message in messages:
        if not isinstance(message, dict) or set(message) != ALLOWED_MESSAGE:
            raise ValueError("message_fields")
        if message["role"] not in ("system", "user", "assistant"):
            raise ValueError("message_role")
        if not isinstance(message["content"], str) or not message["content"] or len(message["content"]) > 16000:
            raise ValueError("message_content")
    if type(obj.get("max_tokens")) is not int or not 1 <= obj["max_tokens"] <= MAX_TOKENS:
        raise ValueError("max_tokens")
    temperature = obj.get("temperature")
    if type(temperature) not in (int, float) or not 0 <= temperature <= 2:
        raise ValueError("temperature")
    if "seed" in obj and (type(obj["seed"]) is not int or not -(2**31) <= obj["seed"] < 2**31):
        raise ValueError("seed")
    if "response_format" in obj and obj["response_format"] != {"type": "json_object"}:
        raise ValueError("response_format")
    return obj["model"]


def valid_response(obj, max_tokens, upstream):
    """vm-model-gateway's response contract, narrowed to what the A11oy client admits.

    a11oy_code_orchestrator._checked_forge_text accepts only finish_reason
    "stop", non-blank content and 1..max_tokens completion tokens, so a
    VALIDATED_RESPONSE receipt here means that client can accept it too.
    """
    if not isinstance(obj, dict) or "error" in obj or "tool_calls" in obj or obj.get("model") != upstream.upstream_id:
        raise ValueError("upstream_model_mismatch")
    choices = obj.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("upstream_choices")
    choice = choices[0]
    message = choice.get("message")
    if choice.get("finish_reason") != "stop":
        raise ValueError("upstream_finish_reason")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise ValueError("upstream_role")
    if ("tool_calls" in message or "function_call" in message or message.get("refusal")
            or not isinstance(message.get("content"), str) or not message["content"].strip()):
        raise ValueError("upstream_message")
    usage = obj.get("usage")
    if not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0 for k in ("prompt_tokens", "completion_tokens", "total_tokens")):
        raise ValueError("upstream_usage")
    if usage["prompt_tokens"] + usage["completion_tokens"] != usage["total_tokens"]:
        raise ValueError("upstream_usage_sum")
    if not 1 <= usage["completion_tokens"] <= max_tokens:
        raise ValueError("upstream_completion_limit")
    upstream_id = obj.get("id")
    return {
        "id": upstream_id if isinstance(upstream_id, str) and len(upstream_id) <= 128 else "",
        "object": "chat.completion",
        "created": obj.get("created") if type(obj.get("created")) is int else int(time.time()),
        "model": upstream.alias,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": message["content"]}, "finish_reason": "stop"}],
        "usage": {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
        "provenance": upstream.provenance(),
    }


class NoRedirectHTTP(http.client.HTTPConnection):
    """HTTPConnection does not follow redirects; this name makes the boundary explicit."""


class Upstream:
    """One alias, one loopback llama-server port, one start-time rehash record.

    The llama-server process is started with ``--alias <alias>``, so the
    upstream identity it reports is the alias itself. That name is DECLARED by
    the upstream process; it does not attest which file the process loaded.
    """

    def __init__(self, pin, port, record):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("upstream_port_invalid")
        if record.alias != pin.alias or record.sha256 != pin.sha256 or record.size_bytes != pin.size_bytes:
            raise ValueError("upstream_rehash_record_invalid")
        self.pin = pin
        self.alias = pin.alias
        self.upstream_id = pin.alias
        self.port = port
        self.record = record

    def provenance(self):
        return {
            "evidence_class": "DECLARED",
            "model_sha256": self.pin.sha256,
            "model_size_bytes": self.pin.size_bytes,
            "model_source": self.pin.source,
            "gguf_start_rehash": "MATCHED",
            "gguf_start_rehash_at_utc": self.record.at_utc,
            "served_weights_binding": "NOT_ATTESTED",
            "gateway_acceptance": "LOCAL_ONLY",
        }


class Gateway:
    post_deadline_seconds = 30
    get_deadline_seconds = 5

    def __init__(self, key, receipts_dir, upstreams, signer=szl_dsse):
        if not isinstance(key, str) or not 32 <= len(key) <= 4096 or BEARER.match(key) is None:
            raise ValueError("gateway_key_invalid")
        if signer is szl_dsse and not os.environ.get("SZL_COSIGN_PRIVATE_PEM"):
            raise ValueError("persistent_p256_signer_unavailable")
        if not signer.signing_available():
            raise ValueError("persistent_p256_signer_unavailable")
        upstreams = tuple(upstreams)
        if (len(upstreams) != len(MODEL_PINS)
                or {item.alias for item in upstreams} != {pin.alias for pin in MODEL_PINS}):
            raise ValueError("upstream_aliases_invalid")
        if len({item.port for item in upstreams}) != len(upstreams):
            raise ValueError("upstream_port_collision")
        self.key = key
        self.signer = signer
        self.signer_keyid = signer.keyid_for_public_pem(signer.active_public_key_pem())
        self.upstreams = {item.alias: item for item in upstreams}
        self.instance_id = uuid.uuid4().hex
        self.lock = threading.Lock()
        supplied_dir = pathlib.Path(receipts_dir)
        if supplied_dir.is_symlink():
            raise ValueError("receipts_directory_symlink")
        self.receipts_dir = supplied_dir.resolve(strict=True)
        if not self.receipts_dir.is_dir() or self.receipts_dir == REPO or REPO in self.receipts_dir.parents:
            raise ValueError("receipts_directory_invalid")
        info = os.stat(self.receipts_dir)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("receipts_directory_not_private")
        self.chain_file = self.receipts_dir / "chain-head.json"
        self.previous = self._verify_existing_chain()

    def _verify_existing_chain(self):
        # The walk is ops/vm-model-gateway's. Added here: every receipt must be
        # signed by this gateway's own key, and receipts must pair intent then
        # outcome for the same request_id.
        files = list(self.receipts_dir.glob("*.dsse.json"))
        if len(files) > 100000:
            raise ValueError("receipt_chain_too_large")
        if not files:
            if self.chain_file.exists():
                raise ValueError("chain_head_without_receipts")
            return None
        if not self.chain_file.is_file() or self.chain_file.is_symlink():
            raise ValueError("receipt_chain_head_missing")
        head_raw = self.chain_file.read_bytes()
        state = strict_json(head_raw) if len(head_raw) <= 4096 else None
        if (not isinstance(state, dict) or state.get("schema") != CHAIN_SCHEMA
                or not isinstance(state.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", state["sha256"])):
            raise ValueError("receipt_chain_head_invalid")
        by_hash = {}
        for path in files:
            if path.is_symlink():
                raise ValueError("receipt_symlink")
            raw = path.read_bytes()
            if len(raw) > 65536:
                raise ValueError("receipt_too_large")
            envelope = strict_json(raw)
            verdict = self.signer.verify_envelope(envelope)
            payload = verdict.get("payload_decoded")
            signatures = verdict.get("signatures")
            if (not verdict.get("verified") or envelope.get("payloadType") != PAYLOAD_TYPE
                    or not isinstance(payload, dict) or not isinstance(signatures, list) or len(signatures) != 1
                    or signatures[0].get("verified_by_keyid") != self.signer_keyid):
                raise ValueError("receipt_signature_invalid")
            if payload.get("schema") != RECEIPT_SCHEMA or payload.get("phase") not in ("intent", "outcome"):
                raise ValueError("receipt_payload_invalid")
            request_id = payload.get("request_id")
            if (not isinstance(request_id, str) or REQUEST_ID.match(request_id) is None
                    or path.name != request_id + "-" + payload["phase"] + ".dsse.json"):
                raise ValueError("receipt_filename_invalid")
            item_hash = digest(raw)
            if item_hash in by_hash:
                raise ValueError("duplicate_receipt_hash")
            by_hash[item_hash] = payload
        cursor = state["sha256"]
        visited = set()
        order = []
        while cursor is not None:
            if not isinstance(cursor, str) or cursor in visited or cursor not in by_hash:
                raise ValueError("receipt_chain_broken")
            visited.add(cursor)
            order.append(by_hash[cursor])
            cursor = by_hash[cursor].get("previous_sha256")
        if len(visited) != len(files):
            raise ValueError("receipt_chain_orphan_or_fork")
        if by_hash[state["sha256"]].get("phase") != "outcome":
            raise ValueError("receipt_chain_incomplete_effect")
        order.reverse()
        if len(order) % 2:
            raise ValueError("receipt_chain_unpaired")
        for intent, outcome in zip(order[0::2], order[1::2]):
            if (intent.get("phase") != "intent" or outcome.get("phase") != "outcome"
                    or intent.get("request_id") != outcome.get("request_id")):
                raise ValueError("receipt_chain_unpaired")
        return state["sha256"]

    # authorized: copied verbatim from ops/vm-model-gateway/gateway.py.
    def authorized(self, header):
        if not isinstance(header, str) or not header.startswith("Bearer ") or header.count(" ") != 1:
            return False
        return hmac.compare_digest(header[7:].encode("utf-8"), self.key.encode("utf-8"))

    def upstream_get(self, upstream, path):
        deadline = time.monotonic() + self.get_deadline_seconds
        conn = NoRedirectHTTP(LOOPBACK_HOST, upstream.port, timeout=self.get_deadline_seconds)
        timer = None
        try:
            conn.connect()
            timer = self._watchdog(conn, deadline)
            conn.request("GET", path, headers={"Accept": "application/json", "Connection": "close"})
            self._remaining_timeout(conn, deadline)
            response = conn.getresponse()
            body = self._read_bounded(conn, response, deadline)
            if response.status != 200 or len(body) > MAX_RESPONSE:
                raise ValueError("upstream_get_status_or_size")
            return strict_json(body)
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()

    # _watchdog, _remaining_timeout and _read_bounded: copied verbatim from
    # ops/vm-model-gateway/gateway.py (total deadline watchdog, 2 MiB cap).
    @staticmethod
    def _watchdog(conn, deadline):
        sock = conn.sock
        if sock is None:
            raise ValueError("upstream_socket_unavailable")
        def abort():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(max(0.001, deadline - time.monotonic()), abort)
        timer.daemon = True
        timer.start()
        return timer

    @staticmethod
    def _remaining_timeout(conn, deadline, response=None):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("upstream_total_deadline")
        sock = conn.sock
        if sock is None and response is not None and response.fp is not None:
            sock = getattr(getattr(response.fp, "raw", None), "_sock", None)
        if sock is None:
            raise ValueError("upstream_socket_unavailable")
        sock.settimeout(remaining)

    @classmethod
    def _read_bounded(cls, conn, response, deadline):
        content_lengths = response.headers.get_all("Content-Length", [])
        if len(content_lengths) > 1 or (content_lengths and response.headers.get_all("Transfer-Encoding", [])):
            raise ValueError("upstream_response_framing")
        declared_length = None
        if content_lengths:
            if not re.fullmatch(r"[0-9]+", content_lengths[0]):
                raise ValueError("upstream_response_length")
            declared_length = int(content_lengths[0])
            if declared_length > MAX_RESPONSE:
                raise ValueError("upstream_body_too_large")
        chunks = []
        size = 0
        while True:
            if response.isclosed():
                break
            cls._remaining_timeout(conn, deadline, response)
            chunk = response.read(min(65536, MAX_RESPONSE + 1 - size))
            if time.monotonic() > deadline:
                raise TimeoutError("upstream_total_deadline")
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_RESPONSE:
                raise ValueError("upstream_body_too_large")
        if declared_length is not None and size != declared_length:
            raise ValueError("upstream_response_truncated")
        return b"".join(chunks)

    def _fsync_directory(self):
        fd = os.open(self.receipts_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def append_receipt(self, event):
        # ops/vm-model-gateway's append, with this gateway's schemas, a check
        # that the envelope verifies under this gateway's own key, and a
        # directory fsync so the new entry and head rename are durable too.
        payload = {"schema": RECEIPT_SCHEMA, "at_utc": now(), "previous_sha256": self.previous, **event}
        envelope = self.signer.sign_payload(payload, PAYLOAD_TYPE)
        # The canonical signer supplies historical /cosign.pub wording; this
        # isolated audit key is locally verified and has no public trust pin.
        envelope.pop("verify_key_url", None)
        envelope["honesty"] = "REAL local P-256 DSSE signature; independent verifier UNKNOWN"
        envelope["key_trust"] = "REPO_DECLARED"
        verification = self.signer.verify_envelope(envelope)
        signatures = verification.get("signatures")
        if (not envelope.get("signed") or not verification.get("verified")
                or verification.get("payload_decoded") != payload
                or not isinstance(signatures, list) or len(signatures) != 1
                or signatures[0].get("verified_by_keyid") != self.signer_keyid):
            raise ValueError("receipt_signature_failed")
        raw = canonical(envelope)
        event_hash = digest(raw)
        destination = self.receipts_dir / (payload["request_id"] + "-" + payload["phase"] + ".dsse.json")
        with destination.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        state = canonical({"schema": CHAIN_SCHEMA, "sha256": event_hash})
        tmp = self.receipts_dir / ("chain-head-" + uuid.uuid4().hex + ".tmp")
        with tmp.open("xb") as stream:
            stream.write(state)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, self.chain_file)
        self._fsync_directory()
        self.previous = event_hash
        return event_hash

    def catalog(self):
        """Fresh exact-identity read of each upstream. Never signs, never takes the lock."""
        rows = []
        for alias in sorted(self.upstreams):
            upstream = self.upstreams[alias]
            if not upstream.record.unchanged():
                continue
            try:
                models = self.upstream_get(upstream, "/v1/models")
            except Exception:
                continue
            data = models.get("data") if isinstance(models, dict) else None
            if (isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict)
                    and data[0].get("id") == upstream.upstream_id):
                rows.append({"id": alias, "object": "model", "provenance": upstream.provenance()})
        return rows

    def generate(self, request, request_raw, ingress):
        if not self.lock.acquire(blocking=False):
            return 503, {"error": "gateway_busy"}
        try:
            if not self.signer.signing_available():
                return 503, {"error": "inference_latched_off"}
            upstream = self.upstreams[valid_request(request, self.upstreams)]
            if not upstream.record.unchanged():
                return 503, {"error": "model_file_changed"}
            slots = self.upstream_get(upstream, "/slots")
            if not isinstance(slots, list) or not slots or any(not isinstance(slot, dict) or slot.get("is_processing") is not False for slot in slots):
                return 503, {"error": "upstream_busy_or_unknown"}
            body = canonical({**request, "model": upstream.upstream_id})
            request_id = uuid.uuid4().hex
            try:
                intent_sha256 = self.append_receipt({
                    "request_id": request_id, "phase": "intent", "ingress": ingress,
                    "request_sha256": digest(request_raw), "upstream_request_sha256": digest(body),
                    "model": upstream.alias, "upstream_model": upstream.upstream_id,
                    "upstream": LOOPBACK_HOST + ":" + str(upstream.port),
                    "model_sha256": upstream.pin.sha256, "model_size_bytes": upstream.pin.size_bytes,
                    "gguf_start_rehash_at_utc": upstream.record.at_utc,
                    "effect": "ONE_INFERENCE_PROPOSAL"})
            except Exception:
                self.signer = _UnavailableSigner()
                return 503, {"error": "receipt_intent_unavailable"}
            outcome = {"request_id": request_id, "phase": "outcome", "upstream_response_sha256": None, "status": "UNKNOWN_AFTER_DISPATCH"}
            status, public = 503, {"error": "upstream_unavailable"}
            try:
                deadline = time.monotonic() + self.post_deadline_seconds
                conn = NoRedirectHTTP(LOOPBACK_HOST, upstream.port, timeout=self.post_deadline_seconds)
                timer = None
                try:
                    conn.connect()
                    timer = self._watchdog(conn, deadline)
                    conn.request("POST", "/v1/chat/completions", body=body, headers={"Content-Type": "application/json", "Accept": "application/json", "Connection": "close"})
                    self._remaining_timeout(conn, deadline)
                    response = conn.getresponse()
                    raw = self._read_bounded(conn, response, deadline)
                    outcome["upstream_status"] = response.status
                    outcome["upstream_response_sha256"] = digest(raw)
                    if response.status != 200:
                        raise ValueError("upstream_status_or_size")
                    public = valid_response(strict_json(raw), request["max_tokens"], upstream)
                    public["provenance"].update(request_id=request_id, intent_receipt_sha256=intent_sha256, ingress=ingress)
                    outcome["downstream_response_sha256"] = digest(canonical(public))
                    outcome["status"] = "VALIDATED_RESPONSE"
                    status = 200
                finally:
                    if timer is not None:
                        timer.cancel()
                    conn.close()
            except Exception as exc:
                code = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                outcome["error_code"] = code if ERROR_CODE.match(code) else "upstream_response_invalid"
                public = {"error": "upstream_result_unavailable"}
            try:
                self.append_receipt(outcome)
            except Exception:
                # An intent exists, but the outcome is not sealed. Stop future effects.
                self.signer = _UnavailableSigner()
                return 503, {"error": "receipt_outcome_unavailable"}
            return status, public
        except Exception:
            return 503, {"error": "upstream_preflight_unavailable"}
        finally:
            self.lock.release()


# _UnavailableSigner: copied verbatim from ops/vm-model-gateway/gateway.py.
class _UnavailableSigner:
    def signing_available(self):
        return False
    def sign_payload(self, *_args):
        raise ValueError("signer_latched_off")


class Handler(BaseHTTPRequestHandler):
    gateway = None
    ingress = None
    protocol_version = "HTTP/1.1"

    # setup, _abort_socket, parse_request, handle_expect_100, log_message,
    # send_json and auth_ok: copied verbatim from ops/vm-model-gateway/gateway.py.
    def setup(self):
        super().setup()
        self.connection.settimeout(5)
        self._header_timer = threading.Timer(5, self._abort_socket)
        self._header_timer.daemon = True
        self._header_timer.start()

    def _abort_socket(self):
        try:
            self.connection.shutdown(2)
        except OSError:
            pass

    def parse_request(self):
        try:
            return super().parse_request()
        finally:
            self._header_timer.cancel()

    def handle_expect_100(self):
        self.send_error(417, "Expect header unsupported")
        return False

    def log_message(self, _format, *_args):
        pass  # Never log URL, authorization, or prompts.

    def send_json(self, status, obj):
        data = canonical(obj)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def auth_ok(self):
        values = self.headers.get_all("Authorization", [])
        return len(values) == 1 and self.gateway.authorized(values[0])

    def ingress_refused(self):
        prefix = REFUSED_HEADER_PREFIX.get(self.ingress)
        return prefix is None or any(name.lower().startswith(prefix) for name in self.headers.keys())

    def do_GET(self):
        if self.ingress_refused():
            return self.send_json(400, {"error": "ingress_header_refused"})
        if self.headers.get_all("Transfer-Encoding", []) or len(self.headers.as_bytes()) > 16384:
            return self.send_json(400, {"error": "http_framing"})
        if self.path == "/health":
            return self.send_json(200, {"status": "local_gateway", "evidence_class": "DECLARED",
                                        "instance_id": self.gateway.instance_id, "ingress": self.ingress})
        if self.path != "/v1/models":
            return self.send_json(404, {"error": "not_found"})
        if not self.auth_ok():
            return self.send_json(401, {"error": "unauthorized"})
        rows = self.gateway.catalog()
        if not rows:
            return self.send_json(503, {"error": "upstream_model_unavailable"})
        return self.send_json(200, {"object": "list", "data": rows})

    def do_POST(self):
        if self.ingress_refused():
            return self.send_json(400, {"error": "ingress_header_refused"})
        if self.path != "/v1/chat/completions":
            return self.send_json(404, {"error": "not_found"})
        if not self.auth_ok():
            return self.send_json(401, {"error": "unauthorized"})
        if len(self.headers.as_bytes()) > 16384:
            return self.send_json(400, {"error": "http_framing"})
        if len(self.headers.get_all("Content-Length", [])) != 1 or self.headers.get_all("Transfer-Encoding", []):
            return self.send_json(400, {"error": "http_framing"})
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            return self.send_json(415, {"error": "content_type"})
        try:
            length_raw = self.headers.get("Content-Length", "")
            if not re.fullmatch(r"[0-9]{1,5}", length_raw):
                raise ValueError("content_length")
            length = int(length_raw)
            if not 0 < length <= MAX_REQUEST:
                raise ValueError("content_length")
            self.connection.settimeout(5)
            body_timer = threading.Timer(5, self._abort_socket)
            body_timer.daemon = True
            body_timer.start()
            try:
                raw = self.rfile.read(length)
            finally:
                body_timer.cancel()
            if len(raw) != length:
                raise ValueError("short_body")
            request = strict_json(raw)
            valid_request(request, self.gateway.upstreams)
        except Exception:
            return self.send_json(400, {"error": "invalid_request"})
        status, result = self.gateway.generate(request, raw, self.ingress)
        return self.send_json(status, result)


class BoundedServer(ThreadingHTTPServer):
    request_queue_size = 8
    daemon_threads = True
    # Not in vm-model-gateway: never share a port with another listener.
    allow_reuse_port = False

    # __init__, get_request, process_request and process_request_thread:
    # copied verbatim from ops/vm-model-gateway/gateway.py.
    def __init__(self, address, handler):
        self._workers = threading.BoundedSemaphore(8)
        super().__init__(address, handler)

    def server_bind(self):
        # HTTPServer.server_bind does a reverse DNS lookup; the unit denies
        # non-loopback traffic, so record the bound literal address instead.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(5)
        return sock, address

    def process_request(self, request, client_address):
        if not self._workers.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._workers.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._workers.release()


def refuse_preconfigured_secrets(environ):
    """Secrets arrive only through systemd LoadCredential=, never the environment."""
    if any(name in environ for name in SIGNER_ENV_NAMES):
        raise StartupRefusal("secret_environment_refused")


def _read_credential(directory, name, limit):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(os.path.join(directory, name), flags)
    except OSError:
        raise StartupRefusal("credential_unavailable:" + name) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise StartupRefusal("credential_invalid:" + name)
        chunks = []
        size = 0
        while size <= limit:
            chunk = os.read(fd, limit + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(fd)
    raw = b"".join(chunks)
    if len(raw) != info.st_size:
        raise StartupRefusal("credential_invalid:" + name)
    return raw


def load_credentials(environ):
    """Read the bearer and P-256 signer from systemd's private credentials directory."""
    directory = environ.get("CREDENTIALS_DIRECTORY", "")
    try:
        info = os.lstat(directory) if directory.startswith("/") else None
    except OSError:
        info = None
    if info is None or not stat.S_ISDIR(info.st_mode):
        raise StartupRefusal("credentials_directory_unavailable")
    raw_key = _read_credential(directory, CREDENTIAL_BEARER, 4097)
    try:
        key = raw_key.decode("ascii")
    except UnicodeDecodeError:
        raise StartupRefusal("credential_invalid:" + CREDENTIAL_BEARER) from None
    if key.endswith("\n"):
        key = key[:-1]
    if not 32 <= len(key) <= 4096 or BEARER.match(key) is None:
        raise StartupRefusal("credential_invalid:" + CREDENTIAL_BEARER)
    raw_pem = _read_credential(directory, CREDENTIAL_SIGNER, 16384)
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        private_key = serialization.load_pem_private_key(raw_pem, password=None)
        if not isinstance(private_key, ec.EllipticCurvePrivateKey) or private_key.curve.name != "secp256r1":
            raise ValueError("not_p256")
        pem = raw_pem.decode("ascii")
        public_pem = private_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    except Exception:
        raise StartupRefusal("credential_invalid:" + CREDENTIAL_SIGNER) from None
    return key, pem, public_pem


def install_signer(pem, public_pem):
    """Hand the credential PEM to the canonical signer inside this process only.

    szl_dsse reads its key from the process environment. The gateway starts no
    child process, so the copy never leaves this process, a file or a log.
    """
    refuse_preconfigured_secrets(os.environ)
    os.environ["SZL_COSIGN_PRIVATE_PEM"] = pem
    if not szl_dsse.signing_available():
        raise StartupRefusal("persistent_p256_signer_unavailable")
    expected = szl_dsse.keyid_for_public_pem(public_pem)
    if szl_dsse.keyid_for_public_pem(szl_dsse.active_public_key_pem()) != expected:
        raise StartupRefusal("signer_identity_mismatch")
    return expected


def start_listeners(gateway, listeners):
    """Bind one loopback listener per ingress; an occupied port refuses startup."""
    servers = []
    try:
        for ingress, port in listeners:
            if ingress not in INGRESSES:
                raise StartupRefusal("ingress_unknown")
            handler = type("Handler_" + ingress, (Handler,), {"gateway": gateway, "ingress": ingress})
            try:
                servers.append(BoundedServer((LOOPBACK_HOST, port), handler))
            except OSError:
                raise StartupRefusal("listener_port_unavailable:" + ingress) from None
    except BaseException:
        for server in servers:
            server.server_close()
        raise
    for server in servers:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    return servers


def serve_until_stopped(gateway, servers, stop_event):
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous[signum] = signal.signal(signum, lambda _signum, _frame: stop_event.set())
    try:
        while not stop_event.wait(1.0):
            pass
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        # Hold the inference lock through exit: an admitted request seals its
        # outcome first, and a late one is refused as busy instead of cut off.
        gateway.lock.acquire(timeout=STOP_GRACE_SECONDS)
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def main(argv=None, stop_event=None):
    parser = argparse.ArgumentParser(description="forever-home loopback model gateway (PROPOSAL)")
    parser.add_argument("--config", required=True, help="non-secret JSON configuration file")
    args = parser.parse_args(argv)
    refuse_preconfigured_secrets(os.environ)
    config = load_config(args.config)
    key, pem, public_pem = load_credentials(os.environ)
    install_signer(pem, public_pem)
    records = rehash_pinned_files(config)
    upstreams = [Upstream(pin, config.upstream(pin.alias).port, records[pin.alias]) for pin in MODEL_PINS]
    gateway = Gateway(key, config.receipts_dir, upstreams)
    servers = start_listeners(gateway, config.listeners)
    serve_until_stopped(gateway, servers, stop_event if stop_event is not None else threading.Event())


def refusal_code(exc):
    """Fixed codes only: never echo a free-text message that could carry data."""
    code = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    return code if ERROR_CODE.match(code) else "startup_refused"


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        raise SystemExit("forever-home gateway startup refused: " + refusal_code(exc)) from None
