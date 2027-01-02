# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
# Doctrine v11 LOCKED: 749 declarations · 14 unique axioms · 163 sorries.
# Λ = Conjecture 1 (Λ-Aggregator Uniqueness; NOT a closed theorem).
"""
szl_be_hardening.py — backend hardening for every SZL organ.

One module, registered ADDITIVELY onto an existing FastAPI `app` via
`harden(app, organ="a11oy")`. It NEVER replaces existing routes and NEVER
crashes the host app (every block is try/except-guarded), in keeping with the
per-organ "register(app, ns=...)" discipline already used across the fleet.

What it wires (HONESTY OVER CHECKLIST — see the per-item honest labels):

  1. INPUT VALIDATION    real pydantic models on the hardening endpoints
                          (`/api/<organ>/v1/echo`, `/api/<organ>/v1/khipu/append`).
                          Raw dicts are rejected with a 422 error envelope.
  2. RATE LIMITING        60 req/min per client IP. Prefers `slowapi`; if that
                          import is unavailable it falls back to a real stdlib
                          sliding-window limiter middleware (no fake pass-through).
  3. OPENAPI              FastAPI's own auto-generated spec, re-served verbatim at
                          `/api/<organ>/openapi.json` (real schema, not a stub).
  4. HEALTH PROBES        `/healthz` (liveness — process is up) and `/readyz`
                          (readiness — opens the durable Khipu store and re-walks
                          the hash chain; NOT ready if the chain is broken).
  5. STRUCTURED LOGGING   JSON logs to stderr with trace_id, span_id, organ,
                          level, msg, plus method/path/status/latency_ms. A
                          per-request trace/span id is generated and surfaced in
                          the `X-Trace-Id` / `X-Span-Id` response headers.
  6. ERROR ENVELOPES      every HTTPException / validation error / unhandled
                          exception returns the uniform envelope:
                          {"error": {code, message, trace_id, doctrine: "v11"}}.
  7. PERSISTENCE          DurableKhipu — a real SQLite-backed, append-only,
                          SHA3-256 hash-chained receipt store (Python stdlib
                          `sqlite3`, zero new pip installs). Receipts survive a
                          process restart. If the disk path is unwritable it
                          falls back to a JSON-file store, then to in-memory
                          (each fallback is reported honestly via /readyz).
  9. HONEST FOOTER        `/honest` returns the EXACT v11 lock footer:
                          749/14/163 @ c7c0ba17, Λ = Conjecture 1.

Stdlib only, with OPTIONAL slowapi. No mocks in any non-test path.

Signed-off-by: Greene (BE) <greene@szlholdings.ai>
Co-Authored-By: Perplexity Computer Agent <agent@perplexity.ai>
"""
# ---------------------------------------------------------------------------
# DEVELOPER ORIENTATION (added by Perplexity Computer Agent, 2026-06)
# Purpose:       Backend hardening for every SZL organ. One-call setup:
#                harden(app, organ="a11oy") wires everything additively.
# Key entry pts: harden(app, organ) -> report dict
#                DurableKhipu (SQLite-backed receipt store, stdlib only)
# What it adds:  Rate limiting (60/min/IP via slowapi or stdlib fallback),
#                structured JSON logs, uniform error envelopes {error: {code,
#                message, trace_id, doctrine}}, /healthz + /readyz probes,
#                /honest footer (749/14/163), OpenAPI at /openapi.json.
# Related mods:  szl_khipu.py (in-memory DAG), szl_dsse.py (signing),
#                serve.py (calls harden() inside try/except at startup)
# Doctrine note: Every block is try/except-guarded — NEVER crashes host app.
#                SQLite path: /tmp/szl_khipu_<organ>.db (HF writable).
#                Falls back: SQLite -> JSON file -> in-memory (reported on /readyz).
# ---------------------------------------------------------------------------
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import sqlite3
import sys
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import closing
from pathlib import Path
from types import MappingProxyType
from typing import Any, Deque, Dict, List, Optional, Tuple


def _state_store_dir(name: str) -> Optional[str]:
    """Local directory owned by the a11oy state store, when A11OY_STATE_STORE=v2."""
    try:
        import a11oy_state_store
    except ImportError:  # organ copies of this module ship without it
        return None
    directory = a11oy_state_store.local_dir(name)
    return None if directory is None else str(directory)

# ---------------------------------------------------------------------------
# Doctrine constants — the v11 LOCK. These are load-bearing; tests assert them.
# ---------------------------------------------------------------------------
DOCTRINE = "v11"
DOCTRINE_LOCK = {
    "doctrine": "v11",
    "state": "LOCKED",
    "declarations": 749,
    "axioms": 14,
    "sorries": 163,
    "commit": "c7c0ba17",
    "lambda": "Conjecture 1",
    "lambda_note": "Λ-Aggregator Uniqueness — Conjecture 1, NOT a closed theorem.",
    # Locked-proven formulas = EXACTLY 8 {F1,F4,F7,F11,F12,F18,F19,F22}. These
    # theorems are NOT in lutar-lean at c7c0ba17 (2026-05-31). They are in
    # Lutar/Puriq/Formulas/ProvedFormulas.lean, pinned here to lutar-lean 3a886349
    # (main as checked 2026-09-25). That file was added 2026-06-04 (e6de491, #185)
    # and last changed 2026-06-10 (5cfaf9a: non-vacuous F4/F7). It sits in the
    # experimental scope that the 749/14/163 count excludes.
    # The count itself is the no-axiom theorem locked_count_eight (lutar-lean #219 +
    # platform #321, merged 2026-06-10). Surfaced here so /honest carries the canonical
    # locked-8 (count + IDs), not just 749/14/163 + Λ. Additive; never inflate.
    "locked_formula_count": 8,
    "locked_formula_ids": ["F1", "F4", "F7", "F11", "F12", "F18", "F19", "F22"],
    # How "sorries" is counted (additive labels). 163 is a raw text count that
    # includes comments and docstrings; it is NOT the number of open proof holes.
    # Reproduce: in a lutar-lean checkout at c7c0ba17 run
    #   python .github/scripts/lean_numbers.py --repo-path .
    # -> numbers.sorries_raw = 163, numbers.sorries_noncomment = 149.
    "sorries_method": (
        "lutar-lean .github/scripts/lean_numbers.py sorries_raw @ c7c0ba17 — "
        "word-boundary 'sorry' text occurrences in Lutar/**+Main.lean, including "
        "comments and docstrings; not a count of open proof obligations"
    ),
    # Same script, same commit: COMMENT_LINE_RE = ^\s*-- drops only lines that
    # start with `--`, so /- -/ block and doc comments are still counted. 149 is
    # therefore NOT the number of open proof holes either; the served label says so.
    "sorries_noncomment": 149,
    "sorries_noncomment_method": (
        "same script and commit (lutar-lean .github/scripts/lean_numbers.py @ "
        "c7c0ba17) — drops only lines whose first non-blank characters are `--`; "
        "'sorry' text inside /- -/ block comments, /-- -/ doc comments and trailing "
        "`--` comments after code is still counted; not a count of open proof "
        "obligations"
    ),
    "locked_formula_source": (
        "lutar-lean Lutar/Puriq/Formulas/ProvedFormulas.lean @ 3a886349 "
        "(checked 2026-09-25; file added 2026-06-04 e6de491, last changed "
        "2026-06-10 5cfaf9a; not present at c7c0ba17; experimental scope, "
        "outside the 749/14/163 count)"
    ),
}
DOCTRINE_FOOTER = "Doctrine v11 LOCKED 749/14/163 @ c7c0ba17 · Λ = Conjecture 1"


def huggingface_hub_version() -> str:
    """Installed-module readback. The Dockerfile pin is not this field.

    Missing import or empty __version__ is UNAVAILABLE. Never copies 1.31.0
    from audit/source pins into the live payload.
    """
    try:
        import huggingface_hub as _hub
    except Exception:
        return "UNAVAILABLE"
    version = getattr(_hub, "__version__", None)
    if isinstance(version, str) and version.strip():
        return version.strip()
    return "UNAVAILABLE"

_GENESIS = "0" * 64
# DEMO-FLOOR RATE-LIMIT FIX (2026-06-17): the per-IP limiter previously capped
# EVERYTHING at 60/min, including the human-facing HTML showcase pages (/, /frontier,
# /console, /governance, /warhacker, ...). During the founder demo, rapid clicking
# through tabs from ONE booth IP tripped the cap and served a raw
# {"error":{"code":"rate_limited",...}} body in place of the page — looking like a
# broken site. Two changes, both env-overridable so ops can tune live WITHOUT a
# redeploy:
#   1. EXEMPT the human-facing page/static routes from the limiter entirely
#      (see _is_rate_limited_path) — these are static-ish GET page loads.
#   2. RAISE the per-IP cap on the remaining (API/data) surface to a demo-safe,
#      burst-tolerant default (300/min) so even busy API tabs won't trip it.
# This is a TUNING + EXEMPTION for read-only demo surfaces — it does NOT remove
# abuse protection: the JSON data surface (/api/*, /feeds/*) is still metered by a
# real sliding-window limiter, and genuinely expensive POST endpoints keep their
# own protection. Honest: a true abuse ceiling remains.
try:
    RATE_LIMIT_PER_MIN = max(1, int(os.environ.get("SZL_RATE_LIMIT_PER_MIN", "300")))
except Exception:
    RATE_LIMIT_PER_MIN = 300

# Human-facing page routes ALWAYS render (never rate-limited): the self-contained
# consoles + landing/showcase pages are the demo surface. Only the JSON DATA surface
# (/api/* and /feeds/*) is metered. Health/readiness probes are also always allowed
# so liveness checks never trip the limiter. These mirror the demo page routes in
# serve.py (/, /frontier, /console, /energy-ops, /governance, /warhacker, ...).
_RL_EXEMPT_EXACT = frozenset({
    "/", "/console", "/frontier", "/energy-ops", "/energy", "/holographic",
    "/energy-holographic", "/energy-sovereign", "/governance",
    "/signature-is-not-proof", "/defense-readiness", "/determinacy",
    "/pinn", "/pnt", "/fabric",
    "/harvest", "/elite", "/estate-hologram", "/doctrine", "/platform",
    "/warhacker", "/proven-formulas", "/company", "/restraint", "/waqay", "/yupay",
    "/operator", "/cathedral", "/live-wires", "/orbital",
    "/healthz", "/readyz", "/honest", "/favicon.ico", "/robots.txt",
})
_RL_EXEMPT_PREFIXES = (
    "/elite", "/mbse", "/static", "/assets", "/cesium",
    "/web/", "/pages/", "/static-vendor", "/.well-known",
)


def _is_rate_limited_path(path: str) -> bool:
    """True only for the JSON DATA surface that should be metered. Human-facing
    page/static/health routes are EXEMPT so the showcase always renders. We meter
    the API + feeds data endpoints (where real abuse would land); everything else
    fails open (renders) for the demo."""
    p = (path or "/").rstrip("/") or "/"
    if p in _RL_EXEMPT_EXACT:
        return False
    for pre in _RL_EXEMPT_PREFIXES:
        if p == pre or p.startswith(pre + "/"):
            return False
    # Meter the data surface: /api/<organ>/v1/... and top-level /feeds/* data.
    if "/api/" in p or p.startswith("/feeds") or p.startswith("/osint"):
        return True
    # Default: do NOT rate-limit unknown/page-like routes (fail-open for the demo;
    # the data surface above is what we protect).
    return False

# ---------------------------------------------------------------------------
# 8. SECURITY RESPONSE HEADERS — conservative, non-breaking baseline applied to
#    EVERY response by the trace/log middleware. We deliberately do NOT emit a
#    restrictive Content-Security-Policy here: the SZL consoles are self-
#    contained SPAs with inlined scripts/styles (0 runtime CDN), and a blanket
#    CSP would break them. These headers are safe for an HTTPS-only app:
#      - X-Content-Type-Options: nosniff   (no MIME sniffing)
#      - Referrer-Policy: strict-origin-when-cross-origin
#      - Strict-Transport-Security          (hf.space is HTTPS-only)
#    Additive only; never overwrites a header an organ already set. The HF Space
#    proxy was verified NOT to inject these, so the served app owns them.
#
#    CLICKJACKING / EMBED POLICY (2026-06-17 iframe fix):
#    We do NOT send the legacy `X-Frame-Options` header. X-Frame-Options can only
#    express SAMEORIGIN/DENY — it CANNOT express an allow-list — and SAMEORIGIN
#    here REFUSED the legitimate Hugging Face cross-origin embed (huggingface.co
#    framing szlholdings-*.hf.space), which is exactly how the founder views the
#    Space. The browser blocked it → white screen + red 🚫. We replace it with a
#    Content-Security-Policy `frame-ancestors` allow-list that PERMITS only our
#    own origin and Hugging Face. This is NOT weaker: clickjacking protection is
#    retained (any other origin still cannot frame us); modern browsers honor CSP
#    frame-ancestors over X-Frame-Options. The allow-list is scoped to the one
#    legitimate embedder (HF) + self. It is additive: we set this CSP only when a
#    route has not already declared its own Content-Security-Policy, so any organ
#    that needs a looser/stricter policy keeps it.
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
}

# Headers that disclose private upstream addressing, proxy paths, or replica identity.
# Remove app-originated copies at the ASGI boundary. A hosting edge can still append its
# own headers after this boundary; operators must strip those at that edge as well.
_INTERNAL_TOPOLOGY_HEADERS = (
    "x-proxied-host",
    "x-proxied-path",
    "x-proxied-replica",
    "x-replica",
    "x-replica-id",
    "x-hf-replica",
    "x-upstream-host",
    "x-upstream-address",
    "x-upstream-addr",
    "x-backend-server",
)

# frame-ancestors allow-list: self + Hugging Face (the real embedder). Scopes the
# embed permission to HF instead of the blanket SAMEORIGIN that broke the embed.
_FRAME_ANCESTORS_CSP = (
    "frame-ancestors 'self' https://huggingface.co "
    "https://*.hf.space https://*.huggingface.co;"
)

_STATIC_CACHE_PREFIXES = (
    "/assets/",
    "/static/",
    "/static-vendor/",
    "/vendor/",
    "/cesium/",
)


def _apply_dynamic_cache_header(resp: Any, method: str, path: str) -> Any:
    """Prevent stale dynamic pages/API results without clobbering asset policy."""
    if (
        (method.upper() in {"GET", "HEAD"} or int(resp.status_code) >= 400)
        and "Cache-Control" not in resp.headers
        and not any((path or "/").startswith(prefix) for prefix in _STATIC_CACHE_PREFIXES)
    ):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _apply_rate_limit_headers(
    resp: Any,
    *,
    policy: str,
    remaining: Optional[int] = None,
    reset_s: Optional[int] = None,
) -> Any:
    """Expose the real data-surface policy, including honest page exemption."""
    resp.headers["X-RateLimit-Limit"] = str(RATE_LIMIT_PER_MIN)
    resp.headers["X-RateLimit-Policy"] = policy
    if remaining is not None:
        resp.headers["X-RateLimit-Remaining"] = str(max(0, remaining))
    if reset_s is not None:
        resp.headers["X-RateLimit-Reset"] = str(max(0, reset_s))
    return resp


def _apply_security_headers(resp: Any) -> Any:
    """Set the conservative security-header baseline on `resp` without clobbering
    any header an organ route already chose to set. Also installs a CSP
    `frame-ancestors` allow-list (self + Hugging Face) IN PLACE OF the legacy
    X-Frame-Options header, so HF can legitimately embed the Space while other
    origins still cannot frame it (clickjacking protection retained). Additive:
    a route that already set its own Content-Security-Policy keeps it. Never
    raises."""
    try:
        for name in _INTERNAL_TOPOLOGY_HEADERS:
            if name in resp.headers:
                del resp.headers[name]
        for k, v in _SECURITY_HEADERS.items():
            if k not in resp.headers:
                resp.headers[k] = v
        if "Content-Security-Policy" not in resp.headers:
            resp.headers["Content-Security-Policy"] = _FRAME_ANCESTORS_CSP
        # SEC-08 (HARDEN-DEEP): the ASGI server (uvicorn) stamps a
        # `Server: uvicorn` header that leaks the framework name. No version is
        # exposed, but per Microsoft-SDL / SEC-08 we redact the framework name to
        # a neutral product token. Always override (not setdefault) so the
        # uvicorn default never reaches the client. Honest, additive, no behavior
        # change. (X-Powered-By is already absent.)
        resp.headers["Server"] = "szl"
    except Exception:
        pass
    return resp


# ---------------------------------------------------------------------------
# Pydantic request models — defined at MODULE scope so FastAPI can resolve the
# body annotations (local classes inside harden() become unresolved ForwardRefs
# and FastAPI then mis-reads the param as a query field). Real validation:
# extra="forbid" rejects raw/unknown keys with a 422 error envelope.
# ---------------------------------------------------------------------------
# Module-scope FastAPI/Starlette imports so that, under `from __future__ import
# annotations`, FastAPI can resolve route handler annotations (Request, etc.)
# from this module's globals. Guarded: absence is handled gracefully in harden().
try:
    from fastapi import Request  # noqa: F401
    from fastapi.responses import JSONResponse  # noqa: F401
except Exception:  # pragma: no cover
    Request = Any  # type: ignore
    JSONResponse = Any  # type: ignore

try:
    from pydantic import BaseModel as _BaseModel, Field as _Field, ConfigDict as _ConfigDict

    class EchoIn(_BaseModel):
        model_config = _ConfigDict(extra="forbid")
        message: str = _Field(..., min_length=1, max_length=4096)

    class KhipuAppendIn(_BaseModel):
        model_config = _ConfigDict(extra="forbid")
        action: str = _Field(..., min_length=1, max_length=256)
        payload: Dict[str, Any] = _Field(default_factory=dict)
except Exception:  # pydantic absent -> harden() will no-op the validated routes
    EchoIn = None  # type: ignore
    KhipuAppendIn = None  # type: ignore


# ===========================================================================
# 7. DURABLE PERSISTENCE — SQLite-backed, hash-chained Khipu receipt store.
# ===========================================================================
class DurableKhipu:
    """Append-only, SHA3-256 hash-chained Khipu store with durable backends.

    Backend selection (honest, reported via .backend):
      "sqlite"  — real on-disk SQLite DB; survives process restart (preferred).
      "json"    — on-disk JSON file (if sqlite path unwritable).
      "memory"  — in-process list (last resort; NOT durable — reported as such).

    The hash chain is identical regardless of backend: receipt[n].prev ==
    receipt[n-1].digest, digest = SHA3-256 over the canonical body. verify()
    re-walks the entire chain and returns (ok, depth, first_break_seq).
    """

    def __init__(self, organ: str, ns: Optional[str] = None,
                 path: Optional[str] = None) -> None:
        self.organ = organ
        self.ns = ns or organ
        self._lock = threading.RLock()
        self.backend = "memory"
        self._mem: List[Dict[str, Any]] = []
        # SQLite connections are deliberately short-lived. A process-global
        # connection kept the database file locked on Windows and made clean
        # restart/deployment tests fail at directory teardown. Each operation
        # opens a transaction-scoped connection instead; the on-disk chain is the
        # state, not a connection object.
        self._db: Optional[sqlite3.Connection] = None
        self._json_path: Optional[str] = None

        # Resolve a writable path. The a11oy state store (A11OY_STATE_STORE=v2)
        # owns the live file on local disk; else honor an env override; else a
        # per-organ default.
        state_dir = _state_store_dir("khipu")
        default_dir = str(state_dir) if state_dir is not None else os.environ.get(
            "SZL_KHIPU_DIR", os.environ.get("HOME", "/tmp") + "/.szl_khipu"
        )
        self._path = path or os.path.join(default_dir, f"khipu_{self.ns}.sqlite3")

        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with sqlite3.connect(self._path, timeout=30.0) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS khipu ("
                    "seq INTEGER PRIMARY KEY, action TEXT NOT NULL, "
                    "payload TEXT NOT NULL, prev TEXT NOT NULL, "
                    "digest TEXT NOT NULL, ts REAL NOT NULL)"
                )
            self.backend = "sqlite"
        except Exception:  # disk unwritable -> JSON file fallback
            try:
                self._json_path = self._path + ".json"
                os.makedirs(os.path.dirname(self._json_path), exist_ok=True)
                if os.path.exists(self._json_path):
                    with open(self._json_path) as fh:
                        self._mem = json.load(fh)
                self.backend = "json"
            except Exception:
                self.backend = "memory"

    @staticmethod
    def _digest(obj: Any) -> str:
        raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha3_256(raw).hexdigest()

    def _all(self, *, read_only: bool = False) -> List[Dict[str, Any]]:
        if self.backend == "sqlite":
            if read_only:
                # WAL reads may create/write sidecars even with mode=ro. Do not
                # use immutable=1 on this mutable store: it skips change detection.
                with open(self._path, "rb") as source_file:
                    header = source_file.read(20)
                if 2 in header[18:20]:
                    raise sqlite3.OperationalError("passive WAL observation unavailable")
            source = (Path(self._path).resolve().as_uri() + "?mode=ro"
                      if read_only else self._path)
            with closing(sqlite3.connect(source, timeout=30.0, uri=read_only)) as db:
                rows = db.execute(
                    "SELECT seq, action, payload, prev, digest, ts "
                    "FROM khipu ORDER BY seq"
                ).fetchall()
            return [
                {"seq": r[0], "action": r[1], "payload": json.loads(r[2]),
                 "prev": r[3], "digest": r[4], "ts": r[5]}
                for r in rows
            ]
        return list(self._mem)

    def count(self) -> int:
        with self._lock:
            if self.backend == "sqlite":
                with sqlite3.connect(self._path, timeout=30.0) as db:
                    return int(db.execute("SELECT COUNT(*) FROM khipu").fetchone()[0])
            return len(self._mem)

    def head(self, *, read_only: bool = False) -> str:
        with self._lock:
            rows = self._all(read_only=read_only)
            return rows[-1]["digest"] if rows else _GENESIS

    def emit(self, action: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = payload or {}
        with self._lock:
            if self.backend == "sqlite":
                # BEGIN IMMEDIATE serializes concurrent writers, including two
                # independently-opened stores after a rolling process restart.
                with sqlite3.connect(self._path, timeout=30.0) as db:
                    db.execute("BEGIN IMMEDIATE")
                    last = db.execute(
                        "SELECT seq, digest FROM khipu ORDER BY seq DESC LIMIT 1"
                    ).fetchone()
                    seq = int(last[0]) + 1 if last else 0
                    prev = str(last[1]) if last else _GENESIS
                    body = {"organ": self.organ, "ns": self.ns, "seq": seq,
                            "action": action, "payload": payload, "prev": prev}
                    digest = self._digest(body)
                    ts = time.time()
                    rec = dict(body, digest=digest, ts=ts)
                    db.execute(
                        "INSERT INTO khipu(seq, action, payload, prev, digest, ts) "
                        "VALUES (?,?,?,?,?,?)",
                        (seq, action, json.dumps(payload, sort_keys=True), prev, digest, ts),
                    )
                return rec
            else:
                rows = self._all()
                prev = rows[-1]["digest"] if rows else _GENESIS
                seq = len(rows)
                body = {"organ": self.organ, "ns": self.ns, "seq": seq,
                        "action": action, "payload": payload, "prev": prev}
                digest = self._digest(body)
                ts = time.time()
                rec = dict(body, digest=digest, ts=ts)
                self._mem.append(rec)
                if self.backend == "json" and self._json_path:
                    with open(self._json_path, "w") as fh:
                        json.dump(self._mem, fh)
            return rec

    def verify(self, *, read_only: bool = False) -> Tuple[bool, int, int]:
        """Re-walk the chain. Returns (ok, depth, first_break_seq | -1)."""
        ok, depth, brk, _head = self.verify_with_head(read_only=read_only)
        return ok, depth, brk

    def verify_with_head(self, *, read_only: bool = False) -> Tuple[bool, int, int, str]:
        """Verify and derive the head from one fetched snapshot of the chain."""
        with self._lock:
            # The process lock cannot block an independently opened writer.
            # One SELECT supplies both verification and head, even if another
            # connection commits after this snapshot has been fetched.
            rows = self._all(read_only=read_only)
            head = rows[-1]["digest"] if rows else _GENESIS
            prev = _GENESIS
            for i, rec in enumerate(rows):
                # organ/ns are store-level constants (not persisted per row in the
                # sqlite backend); reconstruct the canonical body deterministically.
                body = {"organ": self.organ, "ns": self.ns, "seq": rec["seq"],
                        "action": rec["action"], "payload": rec["payload"],
                        "prev": rec["prev"]}
                if rec["prev"] != prev or rec["digest"] != self._digest(body):
                    return (False, len(rows), i, head)
                prev = rec["digest"]
            return (True, len(rows), -1, head)

    def tail(self, n: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            return self._all()[-n:]


# ===========================================================================
# 5. STRUCTURED JSON LOGGING
# ===========================================================================
class _JsonLogFormatter(logging.Formatter):
    def __init__(self, organ: str) -> None:
        super().__init__()
        self.organ = organ

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)),
            "level": record.levelname,
            "organ": self.organ,
            "trace_id": getattr(record, "trace_id", None),
            "span_id": getattr(record, "span_id", None),
            "msg": record.getMessage(),
        }
        for k in ("method", "path", "status", "latency_ms"):
            v = getattr(record, k, None)
            if v is not None:
                entry[k] = v
        return json.dumps(entry, separators=(",", ":"))


def _make_logger(organ: str) -> logging.Logger:
    logger = logging.getLogger(f"szl.{organ}.be")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(_JsonLogFormatter(organ))
        logger.addHandler(h)
    return logger


# ===========================================================================
# /readyz storage block (GDW runtime BLOCKED state)
# ===========================================================================


def gdw_storage_block() -> Optional[Dict[str, Any]]:
    """BLOCKED storage reason from the GDW runtime, if that runtime is loaded.

    gdw_runtime registers itself in sys.modules when it is the entrypoint, so
    this never imports it (standalone hardened apps have no GDW runtime).
    """
    module = sys.modules.get("gdw_runtime")
    probe = getattr(module, "storage_block", None)
    if not callable(probe):
        return None
    try:
        block = probe()
    except Exception as exc:  # noqa: BLE001 - unreadable state is not ready
        return {"startup_state": "UNKNOWN", "reason": "GDW_STORAGE_STATE_UNREADABLE",
                "error_class": type(exc).__name__}
    return dict(block) if isinstance(block, dict) else None


# ===========================================================================
# main entrypoint
# ===========================================================================
def harden(app: Any, organ: str, ns: Optional[str] = None,
           khipu_path: Optional[str] = None) -> Dict[str, Any]:
    """Register all hardening surfaces onto `app`. Never raises."""
    ns = ns or organ
    base = f"/api/{organ}/v1"
    # Hardening endpoints live under a collision-free /be/ subpath so they can
    # never be shadowed by a pre-existing organ sub-app mounted at /api/<organ>
    # (e.g. a catch-all /khipu/{receipt_id}). Health/readyz/honest/openapi keep
    # their REQUIRED canonical paths.
    hbase = f"/api/{organ}/v1/be"
    logger = _make_logger(organ)
    report: Dict[str, Any] = {"organ": organ, "registered": []}

    try:
        from fastapi import FastAPI
        from fastapi.exceptions import RequestValidationError
        from starlette.exceptions import HTTPException as StarletteHTTPException
    except Exception as exc:  # FastAPI not importable -> nothing to do
        logger.error(f"fastapi/pydantic unavailable: {exc!r}")
        report["error"] = "fastapi/pydantic unavailable"
        return report

    try:
        from szl_observability import start_http_trace as _start_obs_trace, finish_http_trace as _finish_obs_trace
    except Exception:  # local evidence is optional; native exporter remains authoritative
        _start_obs_trace = None
        _finish_obs_trace = None

    # ---- durable store (item 7) -------------------------------------------
    store = DurableKhipu(organ, ns=ns, path=khipu_path)
    report["khipu_backend"] = store.backend
    # expose for the host app + tests
    setattr(app.state, "be_khipu", store) if hasattr(app, "state") else None

    # ---- error envelope helper (item 6) -----------------------------------
    def _envelope(code: str, message: str, trace_id: str, status: int) -> "JSONResponse":
        return JSONResponse(
            status_code=status,
            content={"error": {"code": code, "message": message,
                               "trace_id": trace_id, "doctrine": DOCTRINE}},
        )

    # ---- 5 + 6: trace/span middleware, JSON logs, error envelopes ---------
    @app.middleware("http")
    async def _trace_log_mw(request: "Request", call_next):
        # Adopt the established native span (VSP, or standalone Wire D).
        # An incoming X-Trace-Id cannot override an already owned server span.
        context = None
        for name in ("_vsp_otel_context_reader", "_szl_wire_d_context_reader"):
            reader = getattr(app, name, None)
            try:
                candidate = reader(request) if callable(reader) else None
            except Exception:
                candidate = None
            if type(candidate) is MappingProxyType:
                context = candidate
                break
        if context is not None:
            trace_id, span_id = context["trace_id"], context["span_id"]
        else:
            # Preserve BE-only deployments' existing logging fallback.
            trace_id = request.headers.get("x-trace-id") or uuid.uuid4().hex
            span_id = uuid.uuid4().hex[:16]
        request.state.trace_id = trace_id
        request.state.span_id = span_id
        request.state._szl_native_trace_context = context is not None
        obs_trace = None
        if _start_obs_trace is not None:
            try:
                # The BE-only X-Trace-Id is a legacy log correlation contract.
                # Process-local traces choose their own validated ID and never
                # overwrite it when no native server span owns the request.
                obs_trace = _start_obs_trace(request)
            except Exception:
                obs_trace = None
        def _finish_obs(status_code: int) -> None:
            if obs_trace is not None and _finish_obs_trace is not None:
                try:
                    _finish_obs_trace(obs_trace, request, status_code)
                except Exception:
                    pass
        t0 = time.time()
        try:
            resp = await call_next(request)
        except StarletteHTTPException as he:  # mapped below too, but be safe
            dt = round((time.time() - t0) * 1000, 2)
            logger.warning("http_exception", extra={"trace_id": trace_id,
                "span_id": span_id, "method": request.method,
                "path": request.url.path, "status": he.status_code, "latency_ms": dt})
            r = _envelope("http_error", str(he.detail), trace_id, he.status_code)
            r.headers["X-Trace-Id"] = trace_id
            r.headers["X-Span-Id"] = span_id
            _finish_obs(r.status_code)
            return _apply_security_headers(r)
        except Exception as exc:  # unhandled -> uniform 500 envelope
            dt = round((time.time() - t0) * 1000, 2)
            logger.error(f"unhandled:{exc!r}", extra={"trace_id": trace_id,
                "span_id": span_id, "method": request.method,
                "path": request.url.path, "status": 500, "latency_ms": dt})
            r = _envelope("internal_error", "internal server error", trace_id, 500)
            r.headers["X-Trace-Id"] = trace_id
            r.headers["X-Span-Id"] = span_id
            _finish_obs(r.status_code)
            return _apply_security_headers(r)
        dt = round((time.time() - t0) * 1000, 2)
        resp.headers["X-Trace-Id"] = trace_id
        resp.headers["X-Span-Id"] = span_id
        _apply_security_headers(resp)
        _apply_dynamic_cache_header(resp, request.method, request.url.path)
        logger.info("request", extra={"trace_id": trace_id, "span_id": span_id,
            "method": request.method, "path": request.url.path,
            "status": resp.status_code, "latency_ms": dt})
        _finish_obs(resp.status_code)
        return resp

    # Exception handlers so HTTPException/validation errors get the envelope
    # even on routes that bypass middleware error mapping.
    @app.exception_handler(StarletteHTTPException)
    async def _http_exc_handler(request: "Request", exc: "StarletteHTTPException"):
        tid = getattr(request.state, "trace_id", uuid.uuid4().hex)
        response = _envelope("http_error", str(exc.detail), tid, exc.status_code)
        # Keep protocol headers the route attached (Retry-After on 503/429,
        # WWW-Authenticate on 401); the envelope replaces only the body.
        for name, value in (getattr(exc, "headers", None) or {}).items():
            response.headers[name] = value
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(request: "Request", exc: "RequestValidationError"):
        tid = getattr(request.state, "trace_id", uuid.uuid4().hex)
        return _envelope("validation_error", json.dumps(exc.errors(), default=str), tid, 422)

    report["registered"].append("structured_logging+error_envelopes")

    # ---- 2: rate limiting — 60 req/min per IP -----------------------------
    # We register the slowapi Limiter when the library is present (satisfies the
    # "slowapi or starlette-limiter" doctrine and exposes app.state.limiter for
    # any per-route decorators), but we ENFORCE the global 60/min/IP cap with our
    # own sliding-window middleware so that EVERY 429 returns the uniform error
    # envelope (slowapi's built-in handler returns a non-envelope body). This is
    # a real limiter (counts real requests), not a pass-through.
    rate_lib = "none"
    try:
        from slowapi import Limiter
        from slowapi.util import get_remote_address
        app.state.limiter = Limiter(key_func=get_remote_address,
                                    default_limits=[f"{RATE_LIMIT_PER_MIN}/minute"])
        rate_lib = "slowapi"
    except Exception:
        rate_lib = "stdlib-only"

    _hits: Dict[str, Deque[float]] = defaultdict(deque)
    _rl_lock = threading.Lock()

    @app.middleware("http")
    async def _rate_limit_mw(request: "Request", call_next):
        # DEMO-FLOOR FIX: human-facing page/static/health routes are NEVER rate-
        # limited — the showcase must always render. Only the JSON data surface
        # (/api/*, /feeds/*) is metered, at the demo-safe RATE_LIMIT_PER_MIN
        # sliding-window cap. Real abuse on the data surface is still capped.
        if not _is_rate_limited_path(request.url.path):
            response = await call_next(request)
            return _apply_rate_limit_headers(response, policy="exempt")
        ip = request.client.host if request.client else "unknown"
        now = time.time()
        with _rl_lock:
            dq = _hits[ip]
            while dq and dq[0] <= now - 60.0:
                dq.popleft()
            if len(dq) >= RATE_LIMIT_PER_MIN:
                tid = getattr(request.state, "trace_id", uuid.uuid4().hex)
                r = _envelope("rate_limited",
                              f"rate limit exceeded: {RATE_LIMIT_PER_MIN}/min per IP",
                              tid, 429)
                r.headers["Retry-After"] = "60"
                _apply_dynamic_cache_header(r, request.method, request.url.path)
                return _apply_rate_limit_headers(
                    r, policy="sliding-window;w=60", remaining=0, reset_s=60
                )
            dq.append(now)
            remaining = RATE_LIMIT_PER_MIN - len(dq)
            reset_s = max(1, int(60.0 - (now - dq[0]))) if dq else 60
        response = await call_next(request)
        return _apply_rate_limit_headers(
            response,
            policy="sliding-window;w=60",
            remaining=remaining,
            reset_s=reset_s,
        )

    report["rate_limiting"] = (f"sliding-window/{RATE_LIMIT_PER_MIN}-per-min on data "
                               f"surface; pages exempt (lib={rate_lib})")
    report["registered"].append(
        f"rate_limiting:{RATE_LIMIT_PER_MIN}/min data-surface,pages-exempt (lib={rate_lib})")

    # ---- 1: pydantic models on hardening endpoints (module-scope) ---------
    # EchoIn / KhipuAppendIn are defined at module level above.

    # ---- 4: health probes -------------------------------------------------
    # QHAPAQ 2026-08-28: GET 200 / HEAD 405. Include HEAD on the methods set
    # (Starlette Route GET-only is the usual cause). This liveness body does
    # NOT share the /api/a11oy/healthz rollup signer — fail closed ABSENT,
    # never copy DSSE-LIVE. Liveness stays 200 even when GDW storage is
    # BLOCKED; readiness (/readyz) carries that fault.
    _SIGNER_ABSENT = {
        "status": "ABSENT",
        "signing_available": False,
        "scheme": "UNAVAILABLE",
        "scope": "NOT_EVALUATED_BY_THIS_ROUTE",
        "availability_evaluated": False,
        "runtime_status_endpoint": "/api/a11oy/healthz",
        "legacy_status_deprecated": True,
        "legacy_status_semantics": "LIVENESS_SENTINEL_NOT_A_SIGNER_OBSERVATION",
        "replacement": "signing_state",
        # Phase A (additive): say plainly what the sentinel is. Values above unchanged.
        "observation": "NONE_THIS_ROUTE_DOES_NOT_OBSERVE_THE_SIGNER",
        "reviewer_note": ("ABSENT here is a fixed liveness sentinel, not evidence that signing is off. "
                          "Signer metadata: signing_state. Readiness: /api/a11oy/healthz operational_readiness "
                          "(Governance / restraint tile)."),
        "read_instead": [
            "signing_state.configuration_state",
            "signing_state.signing_ready",
            "signing_state.non_repudiation",
            "/api/a11oy/healthz#operational_readiness.frontier.blocked_tiles[Governance / restraint]",
        ],
    }

    @app.get(f"{base}/healthz", tags=["health"])
    @app.get("/healthz", tags=["health"])
    async def _healthz():
        from szl_signing_state import read_state
        signing_state = read_state(app)
        live = {
            **_SIGNER_ABSENT,
            "mint": "POST /api/a11oy/khipu/sign",
            "rollup": "/api/a11oy/healthz",
            "pubkey": "/cosign.pub",
        }
        live["public_key_fingerprint"] = signing_state["public_key_fingerprint"]
        return JSONResponse({
            "status": "ok",
            "scope": "PROCESS_LIVENESS",
            "capability_readiness_asserted": False,
            "operational_readiness_endpoint": "/api/a11oy/healthz",
            # Phase A: the real signer observation comes first; the lean route
            # never gives a readiness verdict (see operational_readiness_endpoint).
            "signing_state": signing_state,
            "signer_readiness": "SEE_OPERATIONAL_READINESS_ENDPOINT",
            "organ": organ,
            "doctrine": DOCTRINE,
            "lock": "749/14/163",
            "commit": "c7c0ba17",
            "signer": dict(_SIGNER_ABSENT),  # legacy sentinel, values unchanged
            "dsse_live": live,  # legacy sentinel, values unchanged
        }, headers={"Cache-Control": "no-store"})

    # FastAPI dispatches plain def handlers to its bounded worker pool. All
    # routes sharing the ledger lock must stay off the ASGI loop, including
    # writes that might wait behind verification. Liveness stays async.
    @app.get(f"{base}/readyz", tags=["health"])
    @app.get("/readyz", tags=["health"])
    def _readyz():
        ok, depth, brk = store.verify()
        storage_block = gdw_storage_block()
        ready = ok and storage_block is None
        body = {"status": "ready" if ready else "degraded", "organ": organ,
                "khipu_backend": store.backend, "khipu_durable": store.backend in ("sqlite", "json"),
                "khipu_depth": depth, "khipu_chain_ok": ok,
                "khipu_first_break_seq": brk, "doctrine": DOCTRINE,
                # /readyz answers whether the Khipu chain and storage can serve.
                # It never asserts product readiness. Field names match /healthz
                # and the earlier unmerged health-scope label.
                "scope": "KHIPU_CHAIN_AND_STORAGE",
                "capability_readiness_asserted": False,
                "operational_readiness_endpoint": f"/api/{organ}/healthz"}
        headers = None
        if storage_block is not None:
            body["storage"] = storage_block
            body["blocked_reason"] = storage_block.get("reason")
            headers = {"Retry-After": str(int(storage_block.get("retry_after_seconds") or 60))}
        return JSONResponse(body, status_code=200 if ready else 503, headers=headers)

    _health_head_paths = {
        "/healthz", f"{base}/healthz", "/readyz", f"{base}/readyz",
    }
    for route in app.router.routes:
        if getattr(route, "path", None) in _health_head_paths:
            methods = getattr(route, "methods", None)
            if isinstance(methods, set) and "GET" in methods:
                methods.add("HEAD")

    report["registered"].append("healthz+readyz")

    # ---- 1 + 7: validated echo + khipu append/verify/tail -----------------
    @app.post(f"{hbase}/echo", tags=["hardening"])
    async def _echo(body: EchoIn, request: "Request"):
        tid = getattr(request.state, "trace_id", None)
        return {"echo": body.message, "trace_id": tid, "doctrine": DOCTRINE}

    @app.post(f"{hbase}/khipu/append", tags=["khipu"])
    def _khipu_append(body: KhipuAppendIn):
        rec = store.emit(body.action, body.payload)
        return {"ok": True, "receipt": rec, "backend": store.backend}

    @app.get(f"{hbase}/khipu/verify", tags=["khipu"])
    def _khipu_verify():
        ok, depth, brk, head = store.verify_with_head()
        return {"ok": ok, "depth": depth, "first_break_seq": brk,
                "backend": store.backend, "durable": store.backend in ("sqlite", "json"),
                "head": head, "doctrine": DOCTRINE}

    @app.get(f"{hbase}/khipu/tail", tags=["khipu"])
    def _khipu_tail(n: int = 10):
        n = max(1, min(int(n), 100))
        return {"receipts": store.tail(n), "count": store.count(),
                "backend": store.backend}

    report["registered"].append("validated_echo+khipu_persistence")

    # ---- 3: re-serve FastAPI's real OpenAPI at the organ path -------------
    # Primary: the app's own auto-generated schema. Some organs mount sub-apps /
    # Gradio whose combined schema generation can raise; in that case we fall
    # back to FastAPI's get_openapi over THIS app's own APIRoutes (still a real,
    # auto-generated spec — never a hand-written stub).
    @app.get("/openapi.json", include_in_schema=False)
    @app.get(f"/api/{organ}/openapi.json", include_in_schema=False)
    async def _organ_openapi():
        try:
            return app.openapi()
        except Exception:
            try:
                from fastapi.openapi.utils import get_openapi
                from fastapi.routing import APIRoute
                all_routes = [r for r in app.routes if isinstance(r, APIRoute)]
                # Some pre-existing organ routes carry annotations FastAPI cannot
                # turn into a schema (e.g. a bare JSONResponse return type under
                # `from __future__ import annotations`). Drop only the offending
                # routes so the rest of the REAL auto-generated spec still serves.
                good = []
                for r in all_routes:
                    try:
                        get_openapi(title=organ, version="0", routes=[r])
                        good.append(r)
                    except Exception:
                        continue
                return get_openapi(
                    title=getattr(app, "title", organ),
                    version=getattr(app, "version", "0.0.0"),
                    routes=good,
                )
            except Exception as exc:
                logger.error(f"openapi_unavailable: {exc!r}")
                return JSONResponse(
                    {"error": {"code": "openapi_unavailable", "message": "openapi schema unavailable",
                               "trace_id": "openapi", "doctrine": DOCTRINE}},
                    status_code=500,
                )

    report["registered"].append(
        f"openapi:/api/{organ}/openapi.json+alias:/openapi.json")

    # ---- 9: honest footer -------------------------------------------------
    @app.get("/honest", tags=["doctrine"])
    @app.get(f"{base}/honest", tags=["doctrine"])
    async def _honest():
        return {
            "organ": organ,
            "git_sha": os.getenv("SZL_GIT_SHA", "unknown"),
            "doctrine_lock": DOCTRINE_LOCK,
            "locked_formula_count": DOCTRINE_LOCK.get("locked_formula_count"),
            "locked_formula_ids": list(DOCTRINE_LOCK.get("locked_formula_ids") or []),
            "footer": DOCTRINE_FOOTER,
            "huggingface_hub_version": huggingface_hub_version(),
            "honest_labels": {
                "lambda": "Λ-Aggregator Uniqueness is Conjecture 1 — NOT a theorem.",
                "khipu_signatures": "Chain integrity is SHA3-256 hash-chain verified; "
                                    "DSSE signature is a separately-labelled cosign concern.",
                "persistence": f"Khipu receipts persist via backend={store.backend} "
                               f"(durable={store.backend in ('sqlite','json')}).",
                "principle": "HONESTY OVER CHECKLIST.",
            },
        }

    # Product-edge fallback must use this exact handler, which owns the public
    # /api/a11oy/v1/honest route, rather than serve.py's older shadowed route.
    if organ == "a11oy":
        app.add_api_route(
            "/controller", _honest, methods=["GET", "HEAD"],
            include_in_schema=False,
        )

    report["registered"].append("honest_footer")

    # ---- 10: governance / assurance facade (TASK_2) -----------------------
    # Honest aggregation over REAL primitives already baked into this image:
    #   gates_manifest.json (doctrine/locked gates) · szl_dsse (real ECDSA-P256
    #   cosign key) · szl_energy_operator (MEASURED NVML joule ledger) · and this
    #   module's own SHA3-256 khipu hash-chain. Where a real source is not
    #   reachable in this runtime we return a clearly-labelled STRUCTURAL-ONLY
    #   shape (data_kind="structural") — NEVER a fabricated value.
    abase = f"{base}/assurance"

    def _gates_manifest_summary() -> Dict[str, Any]:
        """Real, shape-tolerant summary of gates_manifest.json (never dumps the
        whole 50KB blob, never guesses a schema): presence + content sha256 +
        byte size + a light top-level shape. STRUCTURAL-ONLY when absent."""
        candidates = [
            "/app/gates_manifest.json",
            os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "gates_manifest.json"),
        ]
        for p in candidates:
            try:
                with open(p, "rb") as fh:
                    raw = fh.read()
                obj = json.loads(raw)
                summ: Dict[str, Any] = {
                    "present": True,
                    "path": p,
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
                if isinstance(obj, dict):
                    summ["top_level_keys"] = sorted(obj.keys())[:64]
                    g = obj.get("gates")
                    if isinstance(g, (list, dict)):
                        summ["gates_count"] = len(g)
                elif isinstance(obj, list):
                    summ["gates_count"] = len(obj)
                return summ
            except Exception:
                continue
        return {"present": False}

    def _energy_ledger() -> Tuple[Optional[Dict[str, Any]], str]:
        """(ledger, source). Prefer the LIVE in-process operator (same process as
        this app) for MEASURED joules; else the durable persisted ledger file;
        else (None, 'unavailable'). Read-only — never starts a daemon."""
        try:
            import szl_energy_operator as _eo  # already imported by serve.py
            op = getattr(_eo, "_OPERATOR", None)
            if op is not None:
                return op.status(), "live-operator"
            path = os.environ.get(
                "A11OY_OPERATOR_STATE",
                os.path.join(os.path.dirname(os.path.abspath(_eo.__file__)),
                             "artifacts", "energy_operator_ledger.json"))
            with open(path) as fh:
                return json.load(fh), "persisted-ledger"
        except Exception as exc:
            return None, f"unavailable:{type(exc).__name__}"

    @app.get(f"{abase}/compliance", tags=["assurance"])
    async def _assurance_compliance():
        gm = _gates_manifest_summary()
        crosswalk: Optional[Dict[str, Any]] = None
        crosswalk_error: Optional[str] = None
        try:
            import compliance_crosswalk as _crosswalk
            served = _crosswalk.to_servable()
            if isinstance(served, dict):
                crosswalk = served
        except Exception as exc:
            crosswalk_error = type(exc).__name__

        body: Dict[str, Any] = {
            "organ": organ,
            "git_sha": os.getenv("SZL_GIT_SHA", "unknown"),
            "doctrine": DOCTRINE,
            "doctrine_lock": DOCTRINE_LOCK,
            "doctrine_footer": DOCTRINE_FOOTER,
            "kernel_commit": "c7c0ba17",
            "locked_formula_count": DOCTRINE_LOCK.get("locked_formula_count"),
            "locked_formula_ids": DOCTRINE_LOCK.get("locked_formula_ids"),
            "slsa": "SLSA L1 honest; L2 .att emitted (not independently verified); "
                    "L3 roadmap, not claimed.",
            "gates_manifest": gm,
            "data_kind": "live" if (gm.get("present") or crosswalk is not None)
                         else "structural",
            "honesty": ("doctrine lock is the canonical locked-8 {F1,F4,F7,F11,F12,"
                        "F18,F19,F22} (no-axiom theorem locked_count_eight); the "
                        "theorems are in lutar-lean ProvedFormulas.lean @ 3a886349, "
                        "not at c7c0ba17 (see doctrine_lock.locked_formula_source). "
                        "coverage is a MEASURED count of canonical crosswalk cells, "
                        "not certification; gates_manifest is summarised from disk when "
                        "present. Λ remains Conjecture 1."),
        }
        if crosswalk is not None:
            body.update({
                "compliance_schema": crosswalk.get("schema"),
                "crosswalk": crosswalk.get("crosswalk"),
                "coverage": crosswalk.get("coverage"),
                "crosswalk_disclaimer": crosswalk.get("disclaimer"),
            })
        else:
            body.update({
                "crosswalk": None,
                "coverage": None,
                "crosswalk_error": crosswalk_error or "unavailable",
            })
        return body

    @app.get(f"{abase}/credential", tags=["assurance"])
    async def _assurance_credential():
        info: Dict[str, Any] = {"organ": organ,
                                "git_sha": os.getenv("SZL_GIT_SHA", "unknown")}
        try:
            import szl_dsse as _dsse
            signing = bool(_dsse.signing_available())
            if signing:
                key_honesty = (
                    "public_key_pem is the runtime signer's public key, the key "
                    "public_key_fingerprint_sha256 hashes; it verifies, offline, the "
                    "szl_dsse signatures this runtime produces (ECDSA-P256-SHA256 over "
                    "the DSSE PAE). signing_available reports the signer truthfully; "
                    "never faked.")
            else:
                # active_public_key_pem() falls back when no persistent signer is
                # loaded, so the PEM here is not a signer key.
                key_honesty = (
                    "signing_available is false: szl_dsse signs nothing in this "
                    "runtime and labels its envelopes UNSIGNED. public_key_pem (the "
                    "key public_key_fingerprint_sha256 hashes) is only a fallback "
                    "verification key: a process-local shared-signer key that "
                    "/cosign.pub also serves, or, when no shared signer key is "
                    "loaded, the embedded szl-holdings/.github org key, and then "
                    "/cosign.pub may return 503. Never faked.")
            info.update({
                "data_kind": "live",
                "algorithm": "ECDSA-P256-SHA256 over DSSE PAE (cosign-compatible)",
                "signing_available": signing,
                "public_key_fingerprint_sha256": _dsse.public_key_fingerprint(),
                "public_key_pem": _dsse.active_public_key_pem().strip(),
                "private_key_source": ("runtime secret or mounted key file only "
                                       "(SZL_COSIGN_PRIVATE_PEM first; other accepted "
                                       "sources are listed in a11oy_signing_key and "
                                       "szl_dsse.PRIVATE_KEY_ENV_VARS); never committed"),
                "honesty": key_honesty,
            })
        except Exception as exc:
            info.update({
                "data_kind": "structural",
                "signing_available": False,
                "honesty": (f"szl_dsse unavailable in this runtime "
                            f"({type(exc).__name__}); credential is STRUCTURAL-ONLY "
                            "— never fabricated."),
            })
        return info

    def _attestation_status_payload() -> Dict[str, Any]:
        """Read-only current-state attestation material.

        Neither /attest nor /attest/status mints a signature. This is an
        unsigned observation, not a retrieved or newly signed attestation.
        """
        ok, depth, brk, head = store.verify_with_head(read_only=True)
        git_sha = os.getenv("SZL_GIT_SHA", "unknown")
        build_time = os.getenv("SZL_BUILD_TIME", "unknown")
        statement = {
            "git_sha": git_sha,
            "build_time": build_time,
            "khipu_chain": {"backend": store.backend, "depth": depth,
                            "chain_ok": ok, "first_break_seq": brk,
                            "head": head},
            "doctrine_lock": DOCTRINE_LOCK,
        }
        return {
            "organ": organ,
            "statement": statement,
            "axes_present": {
                "build": (git_sha != "unknown" and build_time != "unknown"),
                "model": False,
                "runtime": ok is True and bool(store.backend),
            },
            "signing_available": None,
            "signing_state": "UNKNOWN",
            "data_kind": "live",
            "honesty": ("read-only current runtime state; model=false because this "
                        "endpoint carries no model manifest. Signing capability is "
                        "not inspected and no signature is minted on this read."),
        }

    def _unsigned_read_response(body: Dict[str, Any], status_code: int = 200):
        return JSONResponse(
            {**body, "dsse": None, "signed": False, "receipt_minted": False,
             "export_read_only": True, "retained_signature_verified": False,
             "retained_attestation_state": "UNKNOWN"},
            status_code=status_code,
            headers={"Cache-Control": "no-store"},
        )

    def _attestation_read_response():
        try:
            return _unsigned_read_response(_attestation_status_payload())
        except Exception:
            return _unsigned_read_response(
                {"organ": organ, "statement": None, "data_kind": "structural",
                 "observation_state": "UNAVAILABLE",
                 "honesty": "current receipt state unavailable; no attestation minted"},
                status_code=503,
            )

    @app.get(f"{abase}/attest/status", tags=["assurance"])
    @app.head(f"{abase}/attest/status", include_in_schema=False)
    def _assurance_attest_status():
        return _attestation_read_response()

    @app.get(f"{abase}/attest", tags=["assurance"])
    @app.head(f"{abase}/attest", include_in_schema=False)
    def _assurance_attest():
        return _attestation_read_response()

    @app.get(f"{abase}/artifact", tags=["assurance"])
    async def _assurance_artifact():
        gs = os.getenv("SZL_GIT_SHA", "")
        return {
            "organ": organ,
            "git_sha": gs or "unknown",
            "build_time": os.getenv("SZL_BUILD_TIME", "unknown"),
            "image_ref": os.getenv("SZL_IMAGE_REF", "unknown"),
            "image_digest": os.getenv("SZL_IMAGE_DIGEST", "unknown"),
            "slsa": "SLSA L1 honest; L2 .att emitted (not independently verified); "
                    "L3 roadmap, not claimed.",
            "provenance": ("cosign-signed image (cosign verify) + signed SLSA "
                           "build-provenance attestation "
                           "(actions/attest-build-provenance@v2, Sigstore keyless "
                           "Fulcio+Rekor); verifiable via `gh attestation verify` / "
                           "`cosign verify-attestation --type slsaprovenance`."),
            "data_kind": "live" if gs else "structural",
            "honesty": ("git_sha/build_time are baked at build time (ENV). "
                        "image_digest/image_ref are the build-published values when "
                        "SZL_IMAGE_DIGEST/SZL_IMAGE_REF are set, else 'unknown' "
                        "(verify the running digest out-of-band via cosign) — "
                        "never fabricated."),
        }

    @app.get(f"{base}/forge/ledger", tags=["forge"])
    def _forge_ledger():
        led, src = _energy_ledger()
        ok, depth, brk, head = store.verify_with_head()
        energy: Optional[Dict[str, Any]] = None
        energy_measured = False
        if led is not None:
            raw_joules = led.get("joules_measured_total")
            energy_measured = (
                src == "live-operator"
                and led.get("joules_measured_label") == "MEASURED"
                and led.get("attribution_verified") is True
                and isinstance(led.get("attribution_method"), str)
                and bool(led.get("attribution_method").strip())
                and isinstance(led.get("attribution_version"), int)
                and not isinstance(led.get("attribution_version"), bool)
                and led.get("attribution_version") >= 1
                and isinstance(raw_joules, (int, float))
                and not isinstance(raw_joules, bool)
                and math.isfinite(raw_joules)
                and raw_joules > 0.0
            )
            energy = {
                "joules_measured_total": raw_joules if energy_measured else None,
                "joules_measured_label": "MEASURED" if energy_measured else "UNAVAILABLE",
                "measured_jobs": led.get("measured_jobs") if energy_measured else None,
                "attribution_method": led.get("attribution_method") if energy_measured else None,
                "attribution_version": led.get("attribution_version") if energy_measured else None,
                "tokens_total": led.get("tokens_total"),
                "by_node": led.get("by_node") if energy_measured else None,
                "running": led.get("running"),
                "stub_mode": led.get("stub_mode"),
                "exporter": led.get("exporter"),
                "source": src,
            }
        return {
            "organ": organ,
            "git_sha": os.getenv("SZL_GIT_SHA", "unknown"),
            "energy_ledger": energy,
            "receipt_chain": {
                "backend": store.backend,
                "durable": store.backend in ("sqlite", "json"),
                "depth": depth,
                "chain_ok": ok,
                "first_break_seq": brk,
                "head": head,
                "count": depth,
            },
            "data_kind": "live" if (energy_measured or depth > 0)
                         else "structural",
            "doctrine": DOCTRINE,
            "honesty": ("Current MEASURED joules require a live operator with explicit "
                        "verified exclusive job attribution and a method/version; "
                        "persisted counters alone remain UNAVAILABLE, not billable. "
                        "SAMPLE/stub energy is excluded. receipt_chain is a SHA3-256 "
                        "hash-chain that verify() re-walks; chain integrity alone "
                        "does not prove measurement. energy_ledger is null when no "
                        "ledger is reachable."),
        }

    # ---- 11: cheapest-watt placement (carbon/cost-aware routing) ----------
    # Observe only an already initialized placement tally. Decision creation,
    # operator activation and signing belong to explicit writers. Existing raw
    # decisions retain their original measurement labels; this read measures none.

    @app.get(f"{base}/energy/cheapest-watt", tags=["energy"])
    @app.head(f"{base}/energy/cheapest-watt", include_in_schema=False)
    async def _cheapest_watt():
        module = sys.modules.get("szl_cheapest_watt")
        led = getattr(module, "_LEDGER", None) if module is not None else None
        if led is None:
            return _unsigned_read_response({
                "organ": organ, "data_kind": "structural",
                "ledger_state": "UNAVAILABLE", "latest_decision": None,
                "honesty": "no existing placement ledger; this read does not activate one",
            })
        try:
            body = led.status()
            if not isinstance(body, dict):
                raise ValueError("placement status must be an object")
            recent = body.get("recent_decisions")
            if not isinstance(recent, list) or any(not isinstance(d, dict) for d in recent):
                raise ValueError("placement decisions must be objects")
            json.dumps(body, allow_nan=False)
        except Exception:
            return _unsigned_read_response(
                {"organ": organ, "data_kind": "structural",
                 "ledger_state": "UNAVAILABLE", "latest_decision": None,
                 "honesty": "existing placement state unavailable; no decision recorded"},
                status_code=503,
            )
        body = dict(body)
        body.update({
            "organ": organ,
            "git_sha": os.getenv("SZL_GIT_SHA", "unknown"),
            "operator_source": "not-read",
            "data_kind": "live",
            "ledger_state": "AVAILABLE" if recent else "EMPTY",
            "latest_decision": dict(recent[-1]) if recent else None,
            "reads": "GET and HEAD observe existing placement state; no decision recorded or signed",
            "honesty_retained_attestation": "historical decision payload only; no retained DSSE attestation retrieved or verified",
        })
        return _unsigned_read_response(body)

    # canonical path /api/<organ>/v1/energy/cheapest-watt registered above (same
    # /api/<organ>/v1/energy prefix the operator's status/ledger/projection use).
    report["registered"].append("energy/cheapest-watt(read-only-placement)")

    report["registered"].append(
        "assurance(artifact,credential,compliance,attest)+forge/ledger")
    report["ok"] = True
    logger.info("hardening registered", extra={"trace_id": "boot", "span_id": "boot"})
    return report
