# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
# Doctrine v11 LOCKED: 749 declarations · 14 unique axioms · 163 sorries.
# Λ = Conjecture 1 (Λ-Aggregator Uniqueness; NOT a closed theorem).
"""
szl_backend_hardening.py — reusable latency-hardening helpers for the SZL fabric.

PROBLEM (found by a live smoke test, 2026-06):
  - GET /api/a11oy/v1/compute-pool answered in ~6.95s and intermittently timed out
    (HTTP 000). Root cause: it probed each fabric node SYNCHRONOUSLY on every request,
    including the unreachable `chaski` tailnet GPU at 100.76.58.50 — a TCP connect that
    hangs until the OS default timeout. One dead node serialised behind the others
    dragged the whole endpoint past the edge proxy's deadline -> 000.
  - GET /api/a11oy/v1/engine/status answered in ~2.3s: it fans out concurrently with a
    per-probe timeout already, but it RE-PROBES the whole organism on EVERY request —
    no caching — so a slow organ taxes every caller.

FIX (this module, ADDITIVE — no endpoint is rewritten destructively):
  - `probe_with_timeout()` — a single honest reachability probe with a SHORT, hard
    per-target timeout (default 3.5s, env A11OY_GPU_PROBE_TIMEOUT_S). Supports a TCP
    connect probe (the fabric case, with an optional honest retry for a cold node) and
    an arbitrary callable probe (engine/status, harvest). NEVER hangs, NEVER raises,
    NEVER fabricates: a timeout/refusal yields reachable=False with the real reason.

  - TIMEOUT TUNING (2026-06-16): the flat 1.5s ceiling was right for a WARM tailnet
    Ollama (rtx + chaski answer a TCP connect in ~0.1s) but too aggressive for a COLD
    always-on Windows box — an OMEN whose Ollama just started read `timeout` at exactly
    1.5s even though it was up. The per-node timeout is now env-configurable and raised
    to 3.5s, plus one honest connect RETRY (env A11OY_GPU_PROBE_RETRIES). The retry is a
    fresh REAL probe: a node reads reachable=True ONLY if a real connect actually
    succeeded. A longer window + retry recovers a slow-but-live node; it can NEVER make
    a genuinely-dead node read green. (A true Windows firewall DROP or 127.0.0.1-only
    Ollama bind still reads honest-unreachable — that is a founder-machine fix, not a
    box-code one.)
  - `probe_all_concurrent()` — runs N probes on a bounded thread pool so total wall time
    is ~max(per-probe timeout), NOT sum. One dead node no longer serialises the rest.
  - `ttl_cache` / `TTLCache` — a tiny thread-safe time-to-live cache (default 45s) so a
    hot endpoint serves the LAST real probe result instead of re-probing every request.
    The cached payload always carries a `cached_at` ISO timestamp so the caller can see
    exactly how fresh the reachability data is. Honest by construction: `reachable`
    always reflects the most recent REAL probe; nothing is invented to fill the cache.
  - `probe_fabric_pool()` — a reference, drop-in concurrent+cached prober for the
    compute-pool node list. A compute-pool handler can simply call this instead of its
    own synchronous loop; the result is identical in shape but sub-second and cached.

HONESTY / DOCTRINE v11 (binding, enforced by construction):
  - honest reachability: `reachable` is set ONLY from a real probe of THIS process; a
    timeout or refusal is reachable=False with the error string. Never bluffed green.
  - sovereign:true is NEVER decided here — it is a property of owned hardware, passed
    through verbatim from the node descriptor. This module only measures reachability.
  - joules are MEASURED only via the on-box exporter; this module makes NO energy claim.
  - locked = 8; Λ = Conjecture 1 (open, never a theorem); no key committed.
  - Pure Python stdlib (socket, threading, concurrent.futures, time). No new pip deps.

Signed-off-by: Stephen P. Lutar Jr. <stephenlutar2@gmail.com>
"""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import socket
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as _FutTimeout
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Doctrine echo — same shape the other szl_* surfaces emit so any response that
# reuses it stays honesty-clean under the doctrine guards.
# ---------------------------------------------------------------------------
DOCTRINE: Dict[str, Any] = {
    "version": "v11",
    "locked": 8,
    "lambda": "Conjecture 1",          # OPEN — never a theorem, never "proven trust"
    "joules": "MEASURED only via on-box exporter; this module makes no energy claim",
    "reachability": "real probe only — never fabricated",
    "key_committed": False,
}

# The fabric sweep and model metadata probe may each outlast a monitor's
# request. Bound the wait, not the evidence. Underlying cache refreshes keep
# their own transport timeouts and only one worker per probe can be outstanding
# for an application on this event loop.
HEALTH_PROBE_BUDGET_S = 2.5
# A cold frontier sweep outlasts the budget. That observation is still reported
# as missing. Beside it, for diagnosis only, go the tiles that were blocked when
# the manifest was last composed: never a ready tile, never a readiness verdict,
# and aged from composition time because a cached read is not newer evidence.
HEALTH_LAST_KNOWN_MAX_AGE_S = 90.0
_HEALTH_LAST_KNOWN_ATTR = "szl_health_frontier_last_known"
_HEALTH_FLIGHTS: dict[tuple, asyncio.Task] = {}
_HEALTH_FLIGHTS_LOCK = threading.Lock()


def _blocked_at_composition(value):
    """Blocked tile names and composition time of a NOT_READY frontier read, else None."""
    if not isinstance(value, dict) or value.get("status") != "degraded":
        return None
    readiness = value.get("operational_readiness")
    if not isinstance(readiness, dict) or readiness.get("ready") is not False:
        return None
    rows = readiness.get("blocked_tiles")
    if not isinstance(rows, list) or not rows:
        return None
    names = [row.get("name") if isinstance(row, dict) else None for row in rows]
    if not all(isinstance(name, str) and name for name in names):
        return None
    try:
        composed = datetime.fromisoformat(str(value.get("composed_at")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (names, composed) if composed.tzinfo is not None else None


async def health_probe_snapshot(app, dependency, frontier, sovereign, brain, *, storage=None):
    """Read independent rollups concurrently without queuing workers per caller."""
    loop = asyncio.get_running_loop()

    async def observe(name, read):
        value = remembered = None
        try:
            if name == "node":
                raw = await asyncio.wait_for(read(), timeout=HEALTH_PROBE_BUDGET_S)
            else:
                raw = await asyncio.to_thread(read)
            value = raw if isinstance(raw, dict) else None
            if name == "frontier":
                remembered = _blocked_at_composition(value)
        except Exception:
            # Never propagate internal transport details to a public health endpoint.
            remembered = None
        finally:
            if name == "frontier":
                # A failed, cancelled, ready or unusable read clears what was remembered.
                setattr(app.state, _HEALTH_LAST_KNOWN_ATTR, remembered)
        return value

    def last_known_frontier():
        entry = getattr(app.state, _HEALTH_LAST_KNOWN_ATTR, None)
        if entry is None:
            return None
        names, composed = entry
        age = (datetime.now(timezone.utc) - composed).total_seconds()
        if not 0 <= age <= HEALTH_LAST_KNOWN_MAX_AGE_S:
            return None
        return {"scope": "DIAGNOSTIC_ONLY", "readiness_asserted": False,
                "blocked_tiles": list(names), "composed_at": composed.isoformat(),
                "age_seconds": round(age, 1),
                "max_age_seconds": HEALTH_LAST_KNOWN_MAX_AGE_S}

    def flight(name, read):
        key = (loop, id(app), name)

        def forget(done):
            with _HEALTH_FLIGHTS_LOCK:
                if _HEALTH_FLIGHTS.get(key) is done:
                    del _HEALTH_FLIGHTS[key]

        with _HEALTH_FLIGHTS_LOCK:
            task = _HEALTH_FLIGHTS.get(key)
            if task is None or task.done():
                task = loop.create_task(observe(name, read))
                _HEALTH_FLIGHTS[key] = task
                task.add_done_callback(forget)
            return task

    tasks = (flight("node", dependency), flight("frontier", frontier),
             flight("sovereign", sovereign), flight("brain", brain))
    if storage is not None:
        # File and filesystem-usage reads may block on the durable volume.
        tasks += (flight("storage", storage),)
    # asyncio.wait leaves unfinished tasks running. A timeout or disconnected
    # monitor must not cancel a shared refresh or permit duplicate cold sweeps.
    done, _ = await asyncio.wait(tasks, timeout=HEALTH_PROBE_BUDGET_S)

    def observation(task, fallback):
        if task not in done:
            return {**fallback, "error": "HEALTH_PROBE_DEADLINE"}
        value = None if task.cancelled() else task.result()
        return value if value is not None else {**fallback, "error": "HEALTH_PROBE_FAILED"}

    snapshot = (
        observation(tasks[0], {"status": "unreachable", "backend_alive": False}),
        observation(tasks[1], {"status": "unavailable", "endpoints_total": None,
                               "endpoints_live": None}),
        observation(tasks[2], {"reachable": False, "model": "szl-sovereign-local",
                               "label": "UNAVAILABLE", "gpu_verified": False,
                               "ownership_proof": "UNAVAILABLE"}),
        observation(tasks[3], {"knowledge_nodes": None, "energy_label": "UNAVAILABLE",
                               "surfaces_lit": None, "pulse_ok": False}),
    )
    if tasks[1] not in done:
        last_known = last_known_frontier()
        if last_known is not None:
            snapshot = (snapshot[0], {**snapshot[1], "last_known": last_known}, *snapshot[2:])
    if storage is not None:
        snapshot += (observation(tasks[4], {"status": "unavailable", "bounded": None}),)
    return snapshot


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    """Read a float env var, clamped to [lo, hi]. Honest fail-safe: a missing or
    unparseable value yields `default`, never a crash. Clamping keeps an operator
    typo (e.g. 999) from turning a fast fabric probe into a request-stalling hang."""
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(lo, min(hi, float(raw)))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(lo, min(hi, int(raw)))
    except (TypeError, ValueError):
        return default


# Per-node reachability probe timeout. Was a flat 1.5s, which is fine for a WARM
# Ollama on the tailnet (the rtx laptop + chaski answer a TCP connect in ~0.1s) but
# too aggressive for a COLD always-on Windows box: an OMEN whose Ollama just started
# (or whose tailnet NIC is waking) can take >1.5s for the FIRST connect, so it read
# `timeout` at exactly the 1.5s ceiling even though it was up. Default raised to 3.5s
# and made env-configurable (A11OY_GPU_PROBE_TIMEOUT_S). Still SHORT enough that one
# genuinely-dead node can't stall a request, and still REAL-PROBE-ONLY: a longer
# window only gives a slow-but-live node time to answer honestly — it NEVER invents
# reachable. Clamped to [0.25s, 10s] so an operator typo can't hang the endpoint.
DEFAULT_PROBE_TIMEOUT = _env_float("A11OY_GPU_PROBE_TIMEOUT_S", 3.5, 0.25, 10.0)
# Extra real connect attempts on a timeout/refusal before reporting unreachable. A
# cold Windows Ollama frequently answers the SECOND connect after the first one
# primes the path; one cheap retry recovers that without ever faking green. Each
# retry is a fresh REAL probe — a node only reads reachable=True if a real connect
# actually succeeded. 0 = single attempt (previous behaviour). Clamped to [0, 3].
DEFAULT_PROBE_RETRIES = _env_int("A11OY_GPU_PROBE_RETRIES", 1, 0, 3)
DEFAULT_CACHE_TTL = 45.0      # seconds — serve the last real probe, re-probe only when stale
DEFAULT_MAX_WORKERS = 8       # bounded thread pool for concurrent probes


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stderr(msg: str) -> None:
    print(msg, file=sys.stderr)


# ===========================================================================
# 1. probe_with_timeout — ONE honest reachability probe, hard-bounded, never hangs.
# ===========================================================================
def _tcp_connect_once(host: str, port: int, timeout: float) -> Tuple[bool, str]:
    """One real TCP connect attempt, hard-bounded by `timeout`. Never raises."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((host, int(port)))
        return True, "tcp reachable"
    except socket.timeout:
        return False, "timeout"
    except OSError as exc:  # connection refused, no route, DNS, etc.
        return False, type(exc).__name__
    except Exception as exc:  # absolute backstop — still honest-degrade, never crash
        return False, repr(exc)[:120]
    finally:
        try:
            s.close()
        except Exception:
            pass


def tcp_connect_probe(
    host: str,
    port: int,
    timeout: float,
    retries: int = 0,
) -> Tuple[bool, str]:
    """Real TCP connect probe with optional honest retry. Returns (reachable, detail).

    A successful connect within `timeout` -> (True, "tcp reachable"). On a
    timeout/refusal it makes up to `retries` MORE real connect attempts (a cold
    Windows Ollama often answers the second connect once the path is primed); the
    FIRST attempt that genuinely connects wins. If every attempt fails it returns
    (False, "<reason>") — REAL-PROBE-ONLY, never fabricated green. NEVER raises;
    each attempt is hard-bounded by `timeout`, so total worst case is
    `(retries + 1) * timeout`. The outer probe_with_timeout wall-clock guard is sized
    accordingly so the retry budget can actually elapse rather than being cut short."""
    attempts = max(1, int(retries) + 1)
    last_detail = "timeout"
    for _ in range(attempts):
        ok, detail = _tcp_connect_once(host, port, timeout)
        if ok:
            return True, detail
        last_detail = detail
    return False, last_detail


def probe_with_timeout(
    fn: Callable[[], Any],
    timeout: float = DEFAULT_PROBE_TIMEOUT,
) -> Dict[str, Any]:
    """Run an arbitrary probe callable with a HARD wall-clock timeout.

    `fn` is any zero-arg callable that performs one reachability check and returns a
    truthy/JSON-able value on success. This wrapper enforces `timeout` even if `fn`
    itself ignores timeouts (it runs `fn` on a one-shot thread and abandons it on
    timeout), so a library that hangs can never hang THIS call.

    Returns an honest envelope (never raises, never fabricates):
        {reachable: bool, detail: str, elapsed_s: float, result?: Any}
    A timeout -> reachable=False, detail="timeout". An exception inside `fn` ->
    reachable=False, detail=<repr>. Success -> reachable=True with the result attached.
    """
    started = time.monotonic()
    # NOTE: we deliberately do NOT use `with ThreadPoolExecutor(...)` here. The pool's
    # context-manager exit calls shutdown(wait=True), which would BLOCK on an abandoned
    # hung probe thread and defeat the whole timeout. We submit on a one-shot pool and,
    # on timeout, shut it down non-blocking so the caller returns immediately.
    ex = ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(fn)
    try:
        result = fut.result(timeout=timeout)
    except _FutTimeout:
        # The probe overran its budget. We do NOT block on the abandoned thread;
        # the caller gets a fast, honest "unreachable (timeout)".
        ex.shutdown(wait=False)
        return {"reachable": False, "detail": "timeout",
                "elapsed_s": round(time.monotonic() - started, 4)}
    except Exception as exc:
        ex.shutdown(wait=False)
        return {"reachable": False, "detail": repr(exc)[:160],
                "elapsed_s": round(time.monotonic() - started, 4)}
    ex.shutdown(wait=False)
    reachable = bool(result) if not isinstance(result, dict) else bool(result.get("reachable", True))
    return {"reachable": reachable, "detail": "ok",
            "elapsed_s": round(time.monotonic() - started, 4), "result": result}


# ===========================================================================
# 2. probe_all_concurrent — run many probes at once; total ~= max(timeout), not sum.
# ===========================================================================
def probe_all_concurrent(
    probes: Dict[str, Callable[[], Any]],
    timeout: float = DEFAULT_PROBE_TIMEOUT,
    max_workers: int = DEFAULT_MAX_WORKERS,
) -> Dict[str, Dict[str, Any]]:
    """Run a {name: probe_callable} map concurrently, each hard-bounded to `timeout`.

    Because every probe is dispatched onto the pool BEFORE any result is collected,
    the total wall time is ~the slowest single probe (≈ timeout when one target is
    dead), never the sum. Returns {name: honest_envelope}. Never raises.
    """
    if not probes:
        return {}
    names = list(probes)
    out: Dict[str, Dict[str, Any]] = {}
    workers = max(1, min(max_workers, len(names)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        # Dispatch ALL probes first (concurrent), each wrapped in its own hard timeout.
        futs = {name: ex.submit(probe_with_timeout, probes[name], timeout) for name in names}
        for name, fut in futs.items():
            try:
                # Generous collection ceiling: the inner probe_with_timeout already
                # enforces `timeout`; this guards against pool starvation only.
                out[name] = fut.result(timeout=timeout * 3 + 2.0)
            except Exception as exc:
                out[name] = {"reachable": False, "detail": repr(exc)[:160], "elapsed_s": None}
    return out


# ===========================================================================
# 3. TTLCache / ttl_cache — serve the last real probe; re-probe only when stale.
# ===========================================================================
class TTLCache:
    """Thread-safe single-or-keyed TTL cache. Stores (value, stored_at_monotonic).

    `get_or_compute(key, producer)` returns the cached value if it is younger than
    `ttl`; otherwise it calls `producer()` (a fresh real probe), stores the result
    with a `cached_at` ISO stamp injected (when the value is a dict), and returns it.
    HONEST: the cache never invents a value — it only ever holds the output of a real
    `producer()` call, and `cached_at` tells the caller exactly how fresh it is.
    """

    def __init__(self, ttl: float = DEFAULT_CACHE_TTL) -> None:
        self.ttl = float(ttl)
        self._lock = threading.Lock()
        self._store: Dict[Any, Tuple[Any, float]] = {}
        self._inflight: Dict[Any, Future] = {}
        self._generations: Dict[Any, int] = {}
        self._refresh_started: set[Any] = set()

    def _fresh(self, stored_at: float, ttl: Optional[float] = None) -> bool:
        return (time.monotonic() - stored_at) < (self.ttl if ttl is None else ttl)

    def peek(self, key: Any = "_") -> Optional[Any]:
        with self._lock:
            ent = self._store.get(key)
            if ent and self._fresh(ent[1]):
                return ent[0]
            return None

    def _publish(self, key, flight, generation, producer):
        """Share the same invalidation and error semantics for both refresh paths."""
        try:
            value = producer()
            if isinstance(value, dict) and "cached_at" not in value:
                value = {**value, "cached_at": _now_iso()}
            with self._lock:
                valid = generation == self._generations.get(key, 0)
                if valid:
                    self._store[key] = (value, time.monotonic())
                    self._refresh_started.discard(key)
                del self._inflight[key]
        except BaseException as exc:
            with self._lock:
                if self._inflight.get(key) is flight:
                    del self._inflight[key]
            flight.set_exception(exc)
            raise
        flight.set_result((valid, value))
        return valid, value

    def refresh_default_if_due(self, producer: Callable[[], Any], lead: float, *, key: Any = "_") -> None:
        """Start at most one early refresh per real public inventory sample.

        No timer, no work when idle, and no extension of the current sample's TTL.
        Expired readers must join the flight or make a new synchronous observation.
        """
        with self._lock:
            ent = self._store.get(key)
            if ent is None or key in self._inflight or key in self._refresh_started:
                return
            remaining = self.ttl - (time.monotonic() - ent[1])
            if not 0 < remaining <= min(lead, self.ttl / 3):
                return
            generation = self._generations.get(key, 0)
            flight = Future()
            self._inflight[key] = flight
            self._refresh_started.add(key)

        def refresh():
            try:
                self._publish(key, flight, generation, producer)
            except Exception:
                # Failed work does not slide the TTL or trigger a retry per reader.
                _stderr("[a11oy:hardening] early fabric observation failed")

        try:
            threading.Thread(target=refresh, daemon=True, name="fabric-refresh").start()
        except Exception as exc:
            with self._lock:
                if self._inflight.get(key) is flight:
                    del self._inflight[key]
            flight.set_exception(exc)
            _stderr("[a11oy:hardening] early fabric worker unavailable")

    def get_or_compute(self, producer: Callable[[], Any], key: Any = "_", *,
                       ttl: Optional[float] = None) -> Any:
        # One producer per key. Waiters share its outcome without holding the
        # cache lock, so unrelated keys and passive readers remain independent.
        while True:
            with self._lock:
                ent = self._store.get(key)
                if ent and self._fresh(ent[1], ttl):
                    return ent[0]
                flight = self._inflight.get(key)
                owner = flight is None
                if owner:
                    flight = Future()
                    self._inflight[key] = flight
                generation = self._generations.get(key, 0)
            if not owner:
                flight.result()
                # A waiter may resume after expiry or invalidation. Recheck the
                # current cache instead of returning an older flight's value.
                continue
            valid, value = self._publish(key, flight, generation, producer)
            if valid:
                return value
            # Invalidation during a refresh cannot republish old evidence.
            # Retry only after the previous producer has completed.

    def invalidate(self, key: Any = "_") -> None:
        with self._lock:
            self._store.pop(key, None)
            self._refresh_started.discard(key)
            self._generations[key] = self._generations.get(key, 0) + 1


def ttl_cache(ttl: float = DEFAULT_CACHE_TTL) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator form: cache a zero/low-arg producer's result for `ttl` seconds.

    Keyed on the call args. Convenience over TTLCache for simple producers; the
    underlying cache is honest (only ever holds real producer output)."""
    cache = TTLCache(ttl=ttl)

    def _decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        def _wrapped(*args: Any, **kwargs: Any) -> Any:
            key = (args, tuple(sorted(kwargs.items())))
            return cache.get_or_compute(lambda: fn(*args, **kwargs), key=key)
        _wrapped._ttl_cache = cache  # type: ignore[attr-defined]
        return _wrapped
    return _decorate


# ===========================================================================
# 4. probe_fabric_pool — reference drop-in for the compute-pool node list.
#    Concurrent + short-timeout + cached. A compute-pool handler can import and
#    call this instead of its own synchronous loop; node descriptors are passed
#    in verbatim (sovereign/kind/etc. are NOT decided here — only reachability).
# ===========================================================================
# Default node table mirrors the LIVE /api/a11oy/v1/compute-pool fabric (probed
# 2026-06-13). It is overridable by the caller. `probe` is (host, port); a node
# without a probe target (e.g. the self CPU host) is reported reachable via its
# `static_reachable` flag (the host running this service IS reachable by definition).
# --- Dynamic tailnet-IP resolution (drift-fix 2026-06-15) ---------------------
# The sovereign GPU nodes live on the founder Tailscale tailnet, where the box
# (this host) is also a peer. Their 100.x IPs are assigned by Tailscale and can
# change across sessions / reinstalls, so a HARDCODED probe IP goes stale and the
# node shows a false `timeout` even when its Ollama is up (observed: the live GPU
# host `betterwithage` moved 100.125.77.31 -> 100.70.130.45; the box kept probing
# the old IP). This resolver reads the box's OWN `tailscale status --json` and maps
# a node name to its CURRENT tailnet IP by hostname/DNSName prefix. It is honest +
# fail-safe: if tailscale is unreadable it returns the static fallback IP, so the
# probe degrades to the previous behaviour rather than inventing reachability.
# Env override `A11OY_GPU_NODE_<NAME>_IP` (e.g. A11OY_GPU_NODE_BETTERWITHAGE_IP)
# wins over both, for explicit pinning without a code change.
import ipaddress as _ipaddress
import json as _json
import os as _os
import subprocess as _subprocess

_TAILSCALE_CACHE = TTLCache(ttl=30.0)

def _tailscale_peers() -> Dict[str, str]:
    """Return {lowercased-hostname: 100.x.y.z} from `tailscale status --json`.
    Empty dict (never raises) if tailscale is missing/unreadable."""
    def _producer() -> Tuple[Tuple[str, str], ...]:
        # Cache immutable pairs. TTLCache adds a cached_at field to dictionaries,
        # and a stamp must never become a candidate machine name.
        candidates: Dict[str, set] = {}
        try:
            raw = _subprocess.run(
                ["tailscale", "status", "--json"],
                capture_output=True, text=True, timeout=1.0,
            )
            if raw.returncode or not raw.stdout:
                return ()
            data = _json.loads(raw.stdout)
            peers = list((data.get("Peer") or {}).values())
            if data.get("Self"):
                peers.append(data["Self"])
            address_space = _ipaddress.IPv4Network("100.64.0.0/10")
            for peer in peers:
                ips = peer.get("TailscaleIPs") or []
                addresses = {ip for ip in ips if isinstance(ip, str) and ":" not in ip
                             and _ipaddress.IPv4Address(ip) in address_space}
                if len(addresses) != 1:
                    continue
                for key in (peer.get("HostName"), (peer.get("DNSName") or "").split(".")[0]):
                    if isinstance(key, str) and key.strip():
                        candidates.setdefault(key.strip().lower(), set()).update(addresses)
        except (OSError, _subprocess.SubprocessError, ValueError, TypeError, AttributeError):
            return ()
        # Conflicting machine names cannot safely disambiguate a node. Retain
        # them as unavailable so a neighboring suffixed peer cannot take over.
        return tuple((key, next(iter(values)) if len(values) == 1 else "")
                     for key, values in candidates.items())

    return dict(_TAILSCALE_CACHE.get_or_compute(_producer, key="peers"))


import re as _re

# Per-node extra match candidates + the URL env vars that ALREADY carry a node's
# live endpoint elsewhere in the fabric. The hardened pool previously resolved ONLY
# by tailscale hostname-prefix, which silently missed `chaski`: its tailnet host is
# NOT literally "chaski" (it is a Replit node with a generated hostname), so the
# prefix match failed and the probe fell back to the STALE static 100.76.58.50 even
# though the plain /compute-pool resolves it live via SZL_GOV_LLM_URL / the chaski
# base-url envs. Consulting the SAME env vars here makes the two endpoints agree
# WITHOUT hardcoding any IP — the value is read at runtime, never baked in.
_NODE_RESOLVE: Dict[str, Dict[str, List[str]]] = {
    "chaski": {
        # tailnet host aliases observed for the Replit chaski node
        "aliases": ["chaski", "replit-chaski", "replit"],
        # env vars (URL or bare host) the rest of the fabric uses for chaski
        "url_envs": ["A11OY_CHASKI_BASE_URL", "A11OY_ENERGY_CHASKI_URL",
                     "A11OY_CHASKI_URL", "SZL_GOV_LLM_URL"],
    },
    "rtx-betterwithage": {
        "aliases": ["rtx-betterwithage", "betterwithage", "rtx"],
        "url_envs": ["A11OY_BETTERWITHAGE_BASE_URL", "A11OY_MODEL_BASE_URL"],
    },
    "omen-betterwithage": {
        "aliases": ["omen-betterwithage", "omen", "betterwithage-omen"],
        "url_envs": ["A11OY_OMEN_BASE_URL", "A11OY_ENERGY_OMEN_URL", "A11OY_OMEN_URL"],
    },
}


def _ip_from_url_env(name: str) -> Optional[Tuple[str, str, Optional[int]]]:
    """Extract a probe host (and the port its URL carries) from the node's URL
    env vars, if set. Returns (host, "env:<VAR>", port_or_None) or None.
    Honest: only reads what the operator set; a router/placeholder URL (no
    usable host, or the HF router) is ignored. The PORT travels WITH the URL
    exactly because the operator declared it in the URL: an https origin
    without an explicit port is probed at 443, an explicit :port at that port,
    and only a bare host with no port spelling keeps the node's static port.
    A Cloudflare-fronted public origin was previously probed at the static
    tailnet port and mis-reported unreachable, which is a lie of transport
    probing."""
    spec = _NODE_RESOLVE.get(name.lower())
    if not spec:
        return None
    for var in spec.get("url_envs", []):
        raw = (_os.environ.get(var) or "").strip()
        if not raw or "router.huggingface.co" in raw:
            continue
        # Accept full URLs (http(s)://host[:port]/...) and bare host[:port] forms.
        m = _re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://([^/:?]+)(?::(\d+))?", raw)
        port: Optional[int] = None
        if m:
            host = m.group(1)
            scheme = raw[: m.start(1)].split("://", 1)[0].lower()
            if m.group(2):
                port = int(m.group(2))
            elif scheme == "https":
                port = 443
            elif scheme == "http":
                port = 80
        else:
            head = raw.split("/")[0].split(":")
            host = head[0]
            if len(head) == 2 and head[1].isdigit():
                port = int(head[1])
        host = host.strip()
        # Ignore non-routable placeholder hostnames (e.g. "chaski", "rtx-betterwithage")
        # that won't resolve from this process; we want a real IP/DNS the box can reach.
        if host and (host[0].isdigit() or "." in host):
            return host, f"env:{var}", port
    return None

def _resolve_node_target(name: str, fallback_ip: str,
                         static_port: int) -> Tuple[str, int, str]:
    """Resolve a node's CURRENT probe target. Returns (host, port, source).
    Priority: explicit IP pin -> node URL env (host AND the port that URL
    carries, so a CF-fronted https origin is probed at 443) -> live tailscale
    (alias-aware, static port) -> static fallback (static port). Every layer
    reads runtime config; no target is hardcoded as truth, and the host and
    the port are resolved as ONE unit: a host taken from a URL env is probed
    only on that URL's own port."""
    env_key = "A11OY_GPU_NODE_" + "".join(c if c.isalnum() else "_" for c in name).upper() + "_IP"
    pinned = (_os.environ.get(env_key) or "").strip()
    if pinned:
        return pinned, static_port, "env-pin"
    # The plain /compute-pool resolves chaski/rtx/omen via their URL env vars; consult
    # the same ones so the hardened pool agrees instead of using a stale static IP.
    from_url = _ip_from_url_env(name)
    if from_url:
        _host, _src, _url_port = from_url
        return _host, (static_port if _url_port is None else _url_port), _src
    peers = _tailscale_peers()
    # Match full identity first. Avoid arbitrary substrings and never map
    # both hardware roles on the strength of a shared bare name.
    lname = name.lower()
    fallback = fallback_ip, static_port, "static-fallback"
    if lname in peers:
        return (peers[lname], static_port, "tailscale-live") if peers[lname] else fallback
    aliases = set(_NODE_RESOLVE.get(lname, {}).get("aliases", [])) | {lname}
    matches = {ip for host, ip in peers.items()
               if host in aliases or any(
                   host.startswith(alias + "-") and host[len(alias) + 1:].isdigit()
                   for alias in aliases)}
    if len(matches) != 1 or "" in matches:
        return fallback
    address = next(iter(matches))
    source = "tailscale-alias" if any(peers.get(a) == address for a in aliases) else "tailscale-lead"
    return address, static_port, source

# OMEN always-on home anchor — SINGLE SOURCE OF TRUTH for its tailnet endpoint.
# Both this hardened fabric pool AND the energy loop (szl_energy_operator._default_nodes)
# resolve OMEN's default address from this constant so the two node lists can NEVER
# silently diverge (a real-probe-only contract: this fixes the ADDRESS, never fakes up).
OMEN_FABRIC_IP = "100.70.130.45"
OMEN_FABRIC_PORT = 11434
OMEN_FABRIC_ENDPOINT = f"http://{OMEN_FABRIC_IP}:{OMEN_FABRIC_PORT}"

DEFAULT_FABRIC_NODES: List[Dict[str, Any]] = [
    {"name": "service-host", "kind": "cpu", "sovereign": False,
     "probe": None, "static_reachable": True,
     "endpoint": "127.0.0.1 (self)",
     "detail": ("current service process is running; this probe does not verify "
                "hosting provider or hardware ownership")},
    {"name": "rtx-betterwithage", "kind": "sovereign-gpu", "sovereign": True,
     "probe": ("100.125.77.31", 11434), "endpoint": "http://100.125.77.31:11434",
     "detail": "Blackwell RTX 5050 laptop (traveling) — Ollama on founder tailnet"},
    {"name": "omen-betterwithage", "kind": "sovereign-gpu", "sovereign": True,
     "probe": (OMEN_FABRIC_IP, OMEN_FABRIC_PORT), "endpoint": OMEN_FABRIC_ENDPOINT,
     "detail": "always-on home brain: OMEN RTX 4060 Ti 8GB + Ryzen 8700G — Ollama on founder tailnet"},
    {"name": "chaski", "kind": "tailnet-gpu", "sovereign": False,
     # chaski moved 100.76.58.50 -> 100.102.173.88 (confirmed live per AUTO_STATE).
     # Static fallback is the current tailnet IP so the box probes the right host even
     # when tailscale is unreadable; an explicit A11OY_GPU_NODE_CHASKI_IP env pin still
     # wins. reachable is set ONLY by a real TCP probe — never fakes green.
     "probe": ("100.102.173.88", 11434), "endpoint": "http://100.102.173.88:11434",
     "detail": "self-hosted Ollama on founder tailnet (Replit node)"},
    {"name": "groq", "kind": "hosted-inference", "sovereign": False,
     "probe": ("api.groq.com", 443), "endpoint": "api.groq.com:443"},
    {"name": "nvidia-nim", "kind": "hosted-inference", "sovereign": False,
     "probe": ("integrate.api.nvidia.com", 443), "endpoint": "integrate.api.nvidia.com:443"},
    {"name": "hf-router", "kind": "hosted-inference", "sovereign": False,
     "probe": ("router.huggingface.co", 443), "endpoint": "router.huggingface.co:443"},
]

# ---------------------------------------------------------------------------
# Rented GPU nodes — operator-configured capacity that is NEVER owned/sovereign.
# A11OY_RENTED_GPU_NODES is a JSON list of {"name", "host", "port", "provider"}
# objects (e.g. a rented cloud GPU VM serving a model). Each accepted entry is
# probed exactly like the other fabric nodes (one real TCP connect to host:port,
# no tailnet re-resolution) and is labeled rented in the output. sovereign and
# ownership are forced False here whatever the JSON says, so rented capacity can
# never change the sovereign count. Invalid entries are rejected (fail closed)
# and reported by index only; a rejection reason never echoes the host.
# ---------------------------------------------------------------------------
RENTED_GPU_NODES_ENV = "A11OY_RENTED_GPU_NODES"
RENTED_GPU_KIND = "rented-gpu"
MAX_RENTED_GPU_NODES = 8
_RENTED_NAME_RE = _re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_RENTED_HOST_RE = _re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_RENTED_PROVIDER_RE = _re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")


BLACKWELL_ID = "blackwell-primary"
BLACKWELL_MODEL_ENV = "A11OY_BLACKWELL_MODEL_ID"
BLACKWELL_DIGEST_ENV = "A11OY_BLACKWELL_MODEL_SHA256"
BLACKWELL_PORT_ENV = "A11OY_BLACKWELL_FORWARD_PORT"


def valid_blackwell_forward(port: str) -> bool:
    """Private forwards use canonical unprivileged ports, excluding the Ollama listener."""
    return (isinstance(port, str) and _re.fullmatch(r"[1-9][0-9]{3,4}", port) is not None
            and 1024 <= int(port) <= 65535 and port != "11434")


def blackwell_pin() -> Optional[Tuple[str, str, int]]:
    """Require explicit model pins before using the dedicated local SSH forward."""
    model = os.environ.get(BLACKWELL_MODEL_ENV, "")
    digest = os.environ.get(BLACKWELL_DIGEST_ENV, "")
    if not _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", model):
        return None
    if not _re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    port = os.environ.get(BLACKWELL_PORT_ENV, "")
    if not valid_blackwell_forward(port) or port == os.environ.get("A11OY_BLACKWELL_METER_FORWARD_PORT"):
        return None
    return model, digest, int(port)


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous JSON object")
    return result


def _reject_constant(_value):
    raise ValueError("non-standard JSON constant")


def parse_pool_json(raw: bytes | str) -> Any:
    """Decode inventory and receipt evidence without last-key-wins ambiguity."""
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    return json.loads(text, object_pairs_hook=_unique_fields, parse_constant=_reject_constant)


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


def _blackwell_probe(model: str, port: int, timeout: float) -> Dict[str, Any]:
    # A local SSH listener can accept TCP even when its upstream has gone away.
    # Operator-configured loopback port, no redirects, credentials or proxy traversal.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    unavailable = {"reachable": False, "detail": "model inventory unavailable or mismatched"}
    try:
        conn.request("GET", "/v1/models", headers={"Accept": "application/json"})
        with conn.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                return unavailable
            raw = response.read(65537)
            if len(raw) > 65536:
                return unavailable
            doc = parse_pool_json(raw)
        if blackwell_inventory_matches(doc, model):
            return {"reachable": True, "detail": "configured model advertised over private forward"}
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        pass
    finally:
        conn.close()
    return unavailable


def _rented_entry_error(entry: Any, taken: set) -> Optional[str]:
    if not isinstance(entry, dict):
        return "not an object"
    name, host, port, provider = (entry.get(k) for k in ("name", "host", "port", "provider"))
    if not isinstance(name, str) or not _RENTED_NAME_RE.match(name):
        return "name missing or invalid"
    if name in taken or name.strip().casefold() == BLACKWELL_ID:
        return "name duplicates another fabric node"
    if not isinstance(host, str) or not _RENTED_HOST_RE.match(host):
        return "host must be a bare hostname or IPv4 address"
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return "port must be an integer 1-65535"
    if not isinstance(provider, str) or not _RENTED_PROVIDER_RE.match(provider):
        return "provider missing or invalid"
    return None


def rented_gpu_nodes() -> Tuple[List[Dict[str, Any]], List[str]]:
    """Parse A11OY_RENTED_GPU_NODES -> (node descriptors, rejection reasons)."""
    raw = (_os.environ.get(RENTED_GPU_NODES_ENV) or "").strip()
    if not raw:
        return [], []
    try:
        entries = _json.loads(raw)
    except ValueError:
        return [], ["not valid JSON; no rented node configured"]
    if not isinstance(entries, list):
        return [], ["must be a JSON list; no rented node configured"]
    taken = {n["name"] for n in DEFAULT_FABRIC_NODES}
    nodes: List[Dict[str, Any]] = []
    rejected: List[str] = []
    for i, entry in enumerate(entries):
        error = _rented_entry_error(entry, taken)
        if error is None and len(nodes) >= MAX_RENTED_GPU_NODES:
            error = f"over the {MAX_RENTED_GPU_NODES}-node limit"
        if error:
            rejected.append(f"entry {i}: {error}")
            continue
        taken.add(entry["name"])
        nodes.append({
            "name": entry["name"], "kind": RENTED_GPU_KIND, "sovereign": False,
            "rented": True, "provider": entry["provider"],
            "probe": (entry["host"], entry["port"]),
            "endpoint": f"{entry['host']}:{entry['port']}",
            "detail": f"rented GPU capacity ({entry['provider']}); not owned, not sovereign",
        })
    return nodes, rejected

# ---------------------------------------------------------------------------
# Egress scrub (2026-06-18) — NEVER leak private addressing to clients.
# The fabric probes raw 100.x tailnet IPs / :11434 ports / the box public IP
# INTERNALLY (that is how reachability is honestly measured), but the JSON
# returned to clients must expose ONLY a non-sensitive label. This changes NO
# true/false fact — reachable/sovereign/name/kind are untouched; it strips the
# raw network address from the public payload (Doctrine v11: hide private
# addressing, never fabricate reachability).
# ---------------------------------------------------------------------------
# Private/sensitive address tokens that must never appear in a client payload:
#   - CGNAT/Tailscale 100.64.0.0/10 tailnet IPs (sovereign + replit GPU nodes)
#   - the founder Ollama port :11434
#   - the Hetzner box public IP
_PRIVATE_ADDR_RE = _re.compile(
    r"(?:https?://)?"                         # optional scheme
    r"(?:100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"  # 100.64-127.x.x (CGNAT)
    r"|167\.233\.50\.75)"                     # the box public IP (cleartext leak)
    r"(?::\d+)?"                              # optional :port (e.g. :11434)
)


def _safe_endpoint_label(node: Dict[str, Any]) -> str:
    """A non-sensitive, render-ready endpoint label for one node.

    Sovereign/tailnet GPU nodes -> "sovereign node · private tailnet" / "tailnet
    (private)" (no IP/port). The self host -> "host running this service" (no box
    IP). Hosted-inference nodes already use public DNS names (groq/nim/hf) and
    keep their honest public hostname. This hides addressing ONLY — it never
    changes reachable/sovereign."""
    kind = str(node.get("kind", ""))
    raw = str(node.get("endpoint", "") or "")
    if node.get("rented") is True:
        # rented capacity — name the provider, never the configured host
        return f"rented GPU · {node.get('provider') or 'unspecified provider'}"
    if node.get("name") == BLACKWELL_ID:
        return "sovereign node · private forward"
    if kind == "cpu":
        # the box itself — drop the public IP, keep the honest self label
        return "host running this service"
    if "gpu" in kind:
        return "sovereign node · private tailnet" if node.get("sovereign") else "tailnet (private)"
    # hosted-inference (public DNS name, no private leak) — only scrub if somehow dirty
    return _PRIVATE_ADDR_RE.sub("(private)", raw) if _PRIVATE_ADDR_RE.search(raw) else raw


def _scrub_detail(detail: Any) -> Any:
    """Strip any private address (100.x tailnet IP, :11434, box IP) from a detail
    string while preserving the honest reason text (e.g. "timeout", "tcp
    reachable"). Also drops the internal "| ip:... via ..." resolution suffix."""
    if not isinstance(detail, str):
        return detail
    base = detail.split(" | ip:")[0].strip(" |")
    return _PRIVATE_ADDR_RE.sub("(private)", base)


# Module-level cache shared across requests so the endpoint serves the last real
# probe instead of re-probing every call.
_FABRIC_CACHE = TTLCache(ttl=DEFAULT_CACHE_TTL)


def fabric_cache_key(pin: Optional[Tuple[str, str, int]]) -> Any:
    """Scope inventory and breaker fallback to the same model, digest and forward."""
    return (BLACKWELL_ID, pin) if pin else "_"


def _build_node_probe(
    node: Dict[str, Any],
    timeout: float,
    retries: int = 0,
) -> Callable[[], Any]:
    """Return a zero-arg probe for one node descriptor (TCP connect, honest).

    `retries` is the number of EXTRA real connect attempts on timeout/refusal (a
    cold Windows Ollama often answers the second connect). Honest: reachable=True
    only if a real connect actually succeeded on some attempt."""
    if node.get("name") == BLACKWELL_ID:
        pin = blackwell_pin()
        if pin is None or node.get("_inventory_pin", pin) != pin:
            return lambda: {"reachable": False, "detail": "model pins unavailable"}
        return lambda: _blackwell_probe(pin[0], pin[2], timeout)
    target = node.get("probe")
    if not target:
        # No network target (e.g. the self host). Honest static reachability.
        static = bool(node.get("static_reachable", False))
        return lambda: {"reachable": static, "detail": node.get("detail", "no probe target")}

    host, port = target

    def _do() -> Dict[str, Any]:
        ok, detail = tcp_connect_probe(host, port, timeout, retries=retries)
        return {"reachable": ok, "detail": detail}
    return _do


def _probe_fabric_uncached(
    nodes: Iterable[Dict[str, Any]],
    timeout: float,
    retries: int = DEFAULT_PROBE_RETRIES,
) -> Dict[str, Any]:
    """One real concurrent sweep of the fabric. Returns the full compute-pool payload."""
    nodes = list(nodes)
    # Re-resolve sovereign/tailnet GPU node targets LIVE so a moved node is
    # probed at its CURRENT target, not a stale hardcoded one (honest
    # fail-safe to the static target if tailscale is unreadable). The URL-env
    # layer carries the declared PORT with the declared host: a CF-fronted
    # https origin is probed at 443 instead of the static tailnet port.
    # Hosted-inference nodes (groq/nim/hf) use DNS names and are left untouched.
    _resolved = []
    for _n in nodes:
        _t = _n.get("probe")
        _kind = str(_n.get("kind", ""))
        if _t and "gpu" in _kind and _n.get("rented") is not True:
            _host, _port = _t
            _ip, _pport, _src = _resolve_node_target(_n["name"], _host, _port)
            if (_ip, _pport) != (_host, _port):
                _n = dict(_n)
                _n["probe"] = (_ip, _pport)
                _n["endpoint"] = (f"https://{_ip}" if _pport == 443
                                  else "http://%s:%d" % (_ip, _pport))
                _base = (_n.get("detail") or "").split(" | ip:")[0]
                _n["detail"] = (_base + (" | ip:%s via %s" % (_ip, _src))).strip(" |")
        _resolved.append(_n)
    nodes = _resolved
    probes = {n["name"]: _build_node_probe(n, timeout, retries=retries) for n in nodes}
    wall = timeout * (max(0, int(retries)) + 1) + 0.5
    results = probe_all_concurrent(probes, timeout=wall)

    out_nodes: List[Dict[str, Any]] = []
    for n in nodes:
        env = results.get(n["name"], {"reachable": False, "detail": "no result"})
        inner = env.get("result") if isinstance(env.get("result"), dict) else None
        reachable = bool(inner["reachable"]) if inner is not None else bool(env.get("reachable"))
        detail = (inner.get("detail") if inner else None) or env.get("detail") or n.get("detail")
        rented = n.get("rented") is True
        # Rented capacity is never sovereign, whatever the descriptor claims.
        sovereign = False if rented else bool(n.get("sovereign", False))
        # EGRESS SCRUB: emit only a safe label — never the raw 100.x IP / :11434 /
        # box IP. reachable/sovereign are the REAL probe/property values, untouched.
        endpoint_label = _safe_endpoint_label(n)
        # Render-ready status word (so consumers concatenate "name · status (label)"
        # WITHOUT a spacing bug): "(tailnet private)" for unreachable private GPU nodes.
        if reachable:
            status_label = "reachable"
        elif rented:
            status_label = "unreachable (rented)"
        elif "gpu" in str(n.get("kind", "")):
            status_label = "unreachable (tailnet private)"
        else:
            status_label = "unreachable"
        out_nodes.append({
            "name": n["name"],
            "kind": n.get("kind"),
            "endpoint": endpoint_label,              # safe label, NOT a raw private address
            "reachable": reachable,                 # REAL probe result only
            "sovereign": sovereign,                  # property of the node, passed through
            "status_label": status_label,            # render-ready, space-clean
            "detail": _scrub_detail(detail),         # honest reason, private address stripped
            "probe_elapsed_s": env.get("elapsed_s"),
            "probe_kind": ("MODEL_INVENTORY" if n["name"] == BLACKWELL_ID else
                           "TCP_CONNECT" if n.get("probe") else
                           "PROCESS_SELF" if n["name"] == "service-host" else
                           "STATIC_CONFIGURATION"),
            "inference_verified": False,
            "ownership_verified": False,
            "rented": rented,
        })
        if rented:
            out_nodes[-1]["provider"] = n.get("provider")
            out_nodes[-1]["ownership_scope"] = "RENTED_NOT_OWNED"

    reachable_n = sum(1 for x in out_nodes if x["reachable"])
    gpu_reachable = sum(1 for x in out_nodes
                        if x["reachable"] and "gpu" in str(x.get("kind", "")))
    sovereign_gpu_reachable = sum(
        1 for x in out_nodes
        if x["reachable"] and x["sovereign"] and "gpu" in str(x.get("kind", ""))
    )
    rented_gpu_reachable = sum(1 for x in out_nodes if x["reachable"] and x["rented"])
    return {
        "status": "live",
        "scope": "TRANSPORT_REACHABILITY",
        "ns": "a11oy",
        "kind": "multi-node-compute-fabric",
        "counts": {
            "nodes_total": len(out_nodes),
            "nodes_reachable": reachable_n,
            "gpu_nodes_reachable": gpu_reachable,
            "sovereign_gpu_nodes_reachable": sovereign_gpu_reachable,
            "rented_gpu_nodes_reachable": rented_gpu_reachable,
            "inference_verified_nodes": 0,
        },
        "inference_readiness": {
            "status": "UNVERIFIED",
            "ready": False,
            "reason": "transport_probe_does_not_verify_model_inference",
        },
        "nodes": out_nodes,
        "probe_timeout_s": timeout,
        "probe_retries": int(retries),
        "honesty": (
            "Network reachable=True requires a real connection this sweep. MODEL_INVENTORY "
            "also checks the advertised model, without proving inference. PROCESS_SELF "
            "reports only that the current service process is running. A timeout/refusal "
            "(after any retries) is reachable=False with the reason. retries are extra "
            "REAL connect attempts (a cold node may answer the 2nd) — never fabricated "
            "green. sovereign is configured inventory, not ownership verification; "
            "the service host defaults to unverified ownership. Rented GPU nodes "
            "(A11OY_RENTED_GPU_NODES) are probed the same way but are never sovereign "
            "or owned. TCP reachability does "
            "not verify credentials, a model, GPU execution, or inference. No node "
            "fabricated. No energy/joule claim "
            "(joules MEASURED only via on-box exporter). Λ = Conjecture 1; locked = 8; no key."
        ),
        "doctrine": dict(DOCTRINE),
    }


def _inventory_producer(pin, timeout, retries) -> Callable[[], Dict[str, Any]]:
    """Build the same pinned sweep for foreground and early refresh callers."""
    def produce() -> Dict[str, Any]:
        rented, rejected = rented_gpu_nodes()
        inventory = DEFAULT_FABRIC_NODES + rented
        if pin:
            inventory.append({
                "name": BLACKWELL_ID, "kind": "sovereign-gpu", "sovereign": True,
                "endpoint": "private forward", "_inventory_pin": pin,
            })
        payload = _probe_fabric_uncached(inventory, timeout, retries)
        payload["rented_gpu_config"] = {
            "env": RENTED_GPU_NODES_ENV, "accepted": len(rented), "rejected": rejected}
        return payload

    return produce


def _refresh_lead(timeout: float, retries: int) -> float:
    return timeout * (retries + 1) + 3.0


def refresh_fabric_if_due(pin: Optional[Tuple[str, str, int]]) -> None:
    """Give cached manifest readers a chance to start a single early sweep.

    A missing, expired or rotated sample must still take the foreground path.
    This hint never returns evidence or waits for a producer.
    """
    if pin == blackwell_pin():
        _FABRIC_CACHE.refresh_default_if_due(
            _inventory_producer(pin, DEFAULT_PROBE_TIMEOUT, DEFAULT_PROBE_RETRIES),
            lead=_refresh_lead(DEFAULT_PROBE_TIMEOUT, DEFAULT_PROBE_RETRIES),
            key=fabric_cache_key(pin),
        )


def probe_fabric_pool(
    nodes: Optional[Iterable[Dict[str, Any]]] = None,
    timeout: float = DEFAULT_PROBE_TIMEOUT,
    ttl: Optional[float] = None,
    cache: Optional[TTLCache] = None,
    force: bool = False,
    retries: int = DEFAULT_PROBE_RETRIES,
) -> Dict[str, Any]:
    """Concurrent + short-timeout + cached compute-pool probe (drop-in for the handler).

    Returns fast even when a node is down (concurrent + per-node `timeout`, with up to
    `retries` extra real connect attempts for a cold-but-live node), and serves the
    cached payload for `ttl` seconds so repeat requests don't re-probe. `cached_at` on
    the payload tells the caller how fresh the reachability data is. The retry budget
    only gives a slow node time to answer honestly — it NEVER fabricates reachable.
    """
    use_nodes = list(nodes) if nodes is not None else None
    # Custom inventory, retry and TTL choices cannot read or prime the public
    # snapshot. Dedicated caller caches still support explicit reuse.
    canonical = (use_nodes is None and ttl is None and timeout == DEFAULT_PROBE_TIMEOUT
                 and retries == DEFAULT_PROBE_RETRIES)
    if cache is None or cache is _FABRIC_CACHE:
        use_cache = _FABRIC_CACHE if canonical else TTLCache()
    else:
        use_cache = cache
    # An explicit cache may be shared by several probe profiles. Only the
    # canonical profile may answer an open-breaker read for the current pin.
    pin = blackwell_pin()
    key = fabric_cache_key(pin)
    if not canonical:
        key = ("custom", key, json.dumps(use_nodes, sort_keys=True), timeout, ttl)
    if force:
        use_cache.invalidate(key)

    if use_nodes is None:
        _produce = _inventory_producer(pin, timeout, retries)
    else:
        def _produce() -> Dict[str, Any]:
            return _probe_fabric_uncached(use_nodes, timeout, retries)

    if use_cache is _FABRIC_CACHE and not force:
        # A full retry can take seven seconds. Keep single-flight refresh
        # and hard expiry separate for each model, digest and forward.
        use_cache.refresh_default_if_due(_produce, lead=_refresh_lead(timeout, retries), key=key)
    if ttl is not None:
        # A private caller must not extend the lifetime of the default inventory.
        return use_cache.get_or_compute(_produce, key=key, ttl=float(ttl))
    return use_cache.get_or_compute(_produce, key=key)


# ===========================================================================
# 4b. select_anchor_worker — OMEN-anchor routing preference (ADDITIVE, honest).
#     Founder direction: the RTX laptop TRAVELS (its network changes in CA); the
#     OMEN desktop STAYS HOME 24/7. So when 2+ sovereign GPUs are live, prefer the
#     always-on home node as the ANCHOR worker for szl-fast + embeddings so the loop
#     keeps breathing if the traveling laptop drops. This NEVER fabricates a node up
#     and NEVER starves: the choice is made ONLY among nodes a real probe shows
#     reachable, and it falls back cleanly (omen -> rtx -> chaski -> any reachable GPU).
# ===========================================================================
# Default anchor preference order, most-preferred first. Env-overridable via
# A11OY_ANCHOR_PREFERENCE (comma-separated node names) without a code change.
DEFAULT_ANCHOR_PREFERENCE: List[str] = ["omen-betterwithage", "rtx-betterwithage", "chaski"]


def _anchor_preference() -> List[str]:
    raw = (_os.environ.get("A11OY_ANCHOR_PREFERENCE") or "").strip()
    if raw:
        order = [x.strip() for x in raw.split(",") if x.strip()]
        if order:
            return order
    return list(DEFAULT_ANCHOR_PREFERENCE)


def select_anchor_worker(
    pool: Optional[Dict[str, Any]] = None,
    workload: str = "szl-fast",
) -> Dict[str, Any]:
    """Pick the preferred ANCHOR worker for szl-fast / embeddings from a live pool.

    `pool` is a probe_fabric_pool() payload (probed live if omitted). Returns an
    honest selection envelope — it does NOT serve anything; the caller routes. It
    only reflects the most recent REAL probe:

        {anchor, anchor_sovereign, reachable_sovereign_gpus, candidates_considered,
         preference, fallback_used, reason, workload, ...}

    Selection: among GPU nodes the probe shows reachable=True, walk the preference
    order and take the first match; if none of the preferred names are reachable,
    fall back to ANY reachable GPU (sovereign preferred). anchor is None ONLY when
    no GPU is reachable at all (the loop then stays on the existing path — never a
    fabricated anchor). When only ONE sovereign GPU is live, that one is the anchor
    by necessity (the preference matters once 2+ are live)."""
    if pool is None:
        pool = probe_fabric_pool()
    nodes = pool.get("nodes", []) if isinstance(pool, dict) else []
    reachable_gpus = [
        n for n in nodes
        # The dedicated chat forward does not implement the Ollama anchor contract.
        if n.get("name") != BLACKWELL_ID
        and n.get("reachable") and "gpu" in str(n.get("kind", ""))
    ]
    reachable_sovereign = [n for n in reachable_gpus if n.get("sovereign")]
    by_name = {n.get("name"): n for n in reachable_gpus}
    preference = _anchor_preference()

    anchor_node: Optional[Dict[str, Any]] = None
    fallback_used = False
    # Walk the preference order; first reachable preferred node wins.
    for pref in preference:
        if pref in by_name:
            anchor_node = by_name[pref]
            break
    if anchor_node is None and reachable_gpus:
        # None of the preferred names are reachable -> clean fallback: any reachable
        # GPU, sovereign-owned metal first (so we never starve the loop).
        fallback_used = True
        anchor_node = (reachable_sovereign or reachable_gpus)[0]

    if anchor_node is None:
        reason = ("no sovereign/tailnet GPU reachable on the last real probe — no anchor "
                  "selected; routing stays on the existing path (never fabricated up)")
    elif fallback_used:
        reason = ("preferred always-on anchor not reachable; fell back to a reachable GPU "
                  "(sovereign preferred) so the loop is not starved")
    elif anchor_node.get("name") == preference[0]:
        reason = ("always-on home anchor (%s) reachable and preferred for %s so the "
                  "traveling laptop is not the sole worker" % (preference[0], workload))
    else:
        reason = ("preferred anchor selected by reachability order for %s" % workload)

    return {
        "workload": workload,
        "anchor": anchor_node.get("name") if anchor_node else None,
        "anchor_endpoint": anchor_node.get("endpoint") if anchor_node else None,
        "anchor_sovereign": bool(anchor_node.get("sovereign")) if anchor_node else False,
        "preference": preference,
        "fallback_used": fallback_used,
        "reachable_sovereign_gpus": [n.get("name") for n in reachable_sovereign],
        "reachable_gpus": [n.get("name") for n in reachable_gpus],
        "candidates_considered": len(reachable_gpus),
        "reason": reason,
        "honesty": (
            "anchor is chosen ONLY among GPUs a real probe THIS sweep shows reachable; "
            "anchor=None when none are up (never fabricated). Preference is a routing "
            "hint for PLACEMENT + LOAD-BALANCE only (horizontal scale); each node keeps "
            "its own VRAM and meters its own joules — memory is never pooled across nodes. "
            "sovereign reflects owned metal, passed through from the probe, never inferred."
        ),
        "cached_at": pool.get("cached_at") if isinstance(pool, dict) else None,
        "doctrine": dict(DOCTRINE),
    }


# ===========================================================================
# 5. cached_aggregate — drop-in TTL wrapper engine/status (and similar fan-outs) use.
#    engine_status already fans out concurrently with a per-probe timeout; it just
#    re-probes every request. This gives it (and any aggregator) a brief cache.
# ===========================================================================
_AGG_CACHES: Dict[str, TTLCache] = {}
_AGG_CACHES_LOCK = threading.Lock()


def cached_aggregate(name: str, producer: Callable[[], Any], ttl: float = 20.0) -> Any:
    """Cache a (possibly async-backed) aggregate `producer` for `ttl` seconds.

    `producer` must be a zero-arg SYNC callable returning the aggregate dict (callers
    with an async aggregator wrap it, e.g. `lambda: asyncio.run(aggregate(...))`).
    Honest: only ever caches real producer output; injects `cached_at`."""
    with _AGG_CACHES_LOCK:
        cache = _AGG_CACHES.get(name)
        if cache is None:
            cache = TTLCache(ttl=ttl)
            _AGG_CACHES[name] = cache
        else:
            cache.ttl = float(ttl)
    return cache.get_or_compute(producer)


# ===========================================================================
# serve.py wiring — ADDITIVE, try/except-guarded. Attaches a hardened, cached
# GET /api/<ns>/v1/compute-pool. If a compute-pool route is ALREADY registered by
# another module, this is harmless duplication that FastAPI resolves by first-match;
# the value is to provide a sub-second cached implementation the fabric can adopt.
# ===========================================================================
def register(app: Any, ns: str = "a11oy") -> List[str]:
    """ADDITIVE: expose the hardened compute-pool prober as a route + return helpers.

    Never replaces an existing route (uses add_api_route only if the path is free).
    Returns the list of route paths actually attached."""
    paths: List[str] = []
    try:
        from fastapi.responses import JSONResponse  # local import keeps module import-safe
    except Exception:
        JSONResponse = None  # type: ignore

    route = f"/api/{ns}/v1/compute-pool-hardened"

    # Attach under a *-hardened path to be strictly additive: it never shadows an
    # existing /compute-pool, and the live handler can import probe_fabric_pool to
    # serve the canonical path sub-second once adopted.
    existing = {getattr(r, "path", None) for r in getattr(getattr(app, "router", None), "routes", [])}
    if route not in existing and JSONResponse is not None:
        @app.get(route)
        def _compute_pool_hardened():  # noqa: ANN202
            return JSONResponse(probe_fabric_pool())
        paths.append(route)
        _stderr(f"[a11oy:hardening] compute-pool hardened prober registered: {route}")
    else:
        _stderr(f"[a11oy:hardening] compute-pool hardened route present/again skipped: {route}")

    # Authoritative PLAIN /compute-pool — the canonical path is served live by an
    # external Node/Ollama proxy that leaks raw 100.x tailnet IPs / :11434 / the box
    # public IP. Nothing in this repo registered it, so the Python app was never the
    # source of truth for it. Register it HERE as the authoritative source, aliasing
    # the SAME scrubbed builder as -hardened (probe_fabric_pool already strips private
    # addressing at egress — DRY, no duplicate scrub). Strictly additive + path-guarded:
    # if some other module already owns the plain path we leave it alone; the FastAPI
    # app answering it first means a consumer sees the clean payload, never the proxy's
    # leaky one. reachable stays a REAL probe; only private addressing is hidden.
    plain_route = f"/api/{ns}/v1/compute-pool"
    if plain_route not in existing and JSONResponse is not None:
        @app.get(plain_route)
        def _compute_pool_plain():  # noqa: ANN202
            return JSONResponse(probe_fabric_pool())
        paths.append(plain_route)
        _stderr(f"[a11oy:hardening] compute-pool PLAIN prober registered (scrubbed alias): {plain_route}")
    else:
        _stderr(f"[a11oy:hardening] compute-pool plain route present/again skipped: {plain_route}")

    # ADDITIVE: OMEN-anchor selection over the SAME live pool. Routing hint only —
    # it reports which reachable GPU should anchor szl-fast/embeddings (always-on home
    # node preferred), never serves and never fabricates a node up.
    anchor_route = f"/api/{ns}/v1/compute-anchor"
    if anchor_route not in existing and JSONResponse is not None:
        @app.get(anchor_route)
        def _compute_anchor():  # noqa: ANN202
            return JSONResponse(select_anchor_worker())
        paths.append(anchor_route)
        _stderr(f"[a11oy:hardening] OMEN-anchor selector registered: {anchor_route}")
    else:
        _stderr(f"[a11oy:hardening] compute-anchor route present/again skipped: {anchor_route}")
    return paths


# ===========================================================================
# Self-test — pure stdlib, OFFLINE (mock sockets). No network, no FastAPI/httpx.
# ===========================================================================
def _selftest() -> Dict[str, Any]:
    checks: List[Tuple[str, bool]] = []

    def chk(name: str, cond: bool) -> None:
        checks.append((name, bool(cond)))

    # --- probe_with_timeout: a fast-success probe returns reachable=True quickly ---
    r = probe_with_timeout(lambda: {"reachable": True, "detail": "ok"}, timeout=1.0)
    chk("pwt_success_reachable", r["reachable"] is True)
    chk("pwt_success_fast", r["elapsed_s"] < 0.5)

    # --- probe_with_timeout: a HANGING probe is abandoned at the timeout, not later ---
    def _hang():
        time.sleep(5.0)
        return True
    t0 = time.monotonic()
    r = probe_with_timeout(_hang, timeout=0.5)
    dt = time.monotonic() - t0
    chk("pwt_hang_unreachable", r["reachable"] is False and r["detail"] == "timeout")
    chk("pwt_hang_bounded", dt < 1.5)   # bounded by ~timeout, NOT the 5s sleep

    # --- probe_all_concurrent: 4 slow probes finish in ~one timeout, not 4× ---
    def _slow():
        time.sleep(0.4)
        return {"reachable": True, "detail": "ok"}
    probes = {f"n{i}": _slow for i in range(4)}
    t0 = time.monotonic()
    res = probe_all_concurrent(probes, timeout=1.0, max_workers=8)
    dt = time.monotonic() - t0
    chk("conc_all_present", set(res) == set(probes))
    chk("conc_all_reachable", all(v.get("result", {}).get("reachable") for v in res.values()))
    chk("conc_bounded_not_serial", dt < 1.0)   # 4×0.4=1.6s serial; concurrent ~0.4s

    # --- one dead (hanging) node doesn't blow the budget for the rest ---
    mixed = {"alive1": _slow, "alive2": _slow, "dead": _hang}
    t0 = time.monotonic()
    res = probe_all_concurrent(mixed, timeout=0.5, max_workers=8)
    dt = time.monotonic() - t0
    chk("mixed_alive_reachable", res["alive1"]["result"]["reachable"] is True)
    chk("mixed_dead_unreachable", res["dead"]["reachable"] is False)
    chk("mixed_bounded", dt < 1.5)

    # --- TTLCache: a fresh hit does NOT re-run the producer ---
    calls = {"n": 0}
    def _producer():
        calls["n"] += 1
        return {"reachable": True, "v": calls["n"]}
    c = TTLCache(ttl=10.0)
    a = c.get_or_compute(_producer)
    b = c.get_or_compute(_producer)   # within TTL -> cached, no second call
    chk("cache_hit_no_reprobe", calls["n"] == 1)
    chk("cache_returns_same", a["v"] == b["v"] == 1)
    chk("cache_has_cached_at", "cached_at" in a)

    # --- TTLCache: after expiry the producer runs again (re-probe) ---
    c2 = TTLCache(ttl=0.2)
    c2.get_or_compute(_producer)
    time.sleep(0.3)
    c2.get_or_compute(_producer)
    chk("cache_reprobe_after_ttl", calls["n"] >= 3)

    # --- _resolve_node_target: env pin + URL-port + prefix-collision disambiguation (honest) ---
    # env pin wins over everything, exact key derivation.
    _os.environ["A11OY_GPU_NODE_OMEN_BETTERWITHAGE_IP"] = "100.70.130.45"
    _ip, _pport, _src = _resolve_node_target("omen-betterwithage", "9.9.9.9", 11434)
    chk("resolve_env_pin_omen", _ip == "100.70.130.45" and _src == "env-pin" and _pport == 11434)
    _os.environ["A11OY_GPU_NODE_CHASKI_IP"] = "100.102.173.88"
    _ip, _pport, _src = _resolve_node_target("chaski", "1.2.3.4", 11434)
    chk("resolve_env_pin_chaski", _ip == "100.102.173.88" and _src == "env-pin" and _pport == 11434)
    del _os.environ["A11OY_GPU_NODE_OMEN_BETTERWITHAGE_IP"]
    del _os.environ["A11OY_GPU_NODE_CHASKI_IP"]

    # URL env carries its own PORT: https origin -> 443, explicit :port honored,
    # bare host keeps the static port. Honoring only the host would probe a
    # CF-fronted public origin at the static tailnet port and mis-report it
    # unreachable, which is a lie of transport probing.
    _orig_peers_url = _tailscale_peers
    try:
        globals()["_tailscale_peers"] = lambda: {}
        _os.environ["A11OY_MODEL_BASE_URL"] = "https://meter2.a-11-oy.com/v1"
        _ip, _pport, _src = _resolve_node_target("rtx-betterwithage", "100.125.77.31", 11434)
        chk("resolve_env_url_https_443", _ip == "meter2.a-11-oy.com" and _pport == 443
            and _src == "env:A11OY_MODEL_BASE_URL")
        _os.environ["A11OY_BETTERWITHAGE_BASE_URL"] = "http://192.0.2.9:4000/v1"
        _ip, _pport, _src = _resolve_node_target("rtx-betterwithage", "100.125.77.31", 11434)
        chk("resolve_env_url_explicit_port", (_ip, _pport) == ("192.0.2.9", 4000))
        _os.environ["A11OY_BETTERWITHAGE_BASE_URL"] = "192.0.2.9"
        _ip, _pport, _src = _resolve_node_target("rtx-betterwithage", "100.125.77.31", 11434)
        chk("resolve_env_bare_host_static_port", (_ip, _pport) == ("192.0.2.9", 11434))
        _os.environ["A11OY_BETTERWITHAGE_BASE_URL"] = "https://router.huggingface.co/v1"
        del _os.environ["A11OY_MODEL_BASE_URL"]
        _ip, _pport, _src = _resolve_node_target("rtx-betterwithage", "0.0.0.0", 11434)
        chk("resolve_env_router_ignored", (_ip, _pport, _src) == ("0.0.0.0", 11434, "static-fallback"))
        _os.environ["A11OY_MODEL_BASE_URL"] = "https://router.huggingface.co/v1"
        del _os.environ["A11OY_BETTERWITHAGE_BASE_URL"]
        _ip, _pport, _src = _resolve_node_target("rtx-betterwithage", "0.0.0.0", 11434)
        chk("resolve_env_router_ignored_v2", (_ip, _pport, _src) == ("0.0.0.0", 11434, "static-fallback"))
    finally:
        _os.environ.pop("A11OY_MODEL_BASE_URL", None)
        _os.environ.pop("A11OY_BETTERWITHAGE_BASE_URL", None)
        globals()["_tailscale_peers"] = _orig_peers_url

    # collision: BOTH Windows boxes are tailscale-named 'betterwithage'. With peers
    # {omen-betterwithage: OMEN_IP, betterwithage: LAPTOP_IP}, omen MUST NOT grab the
    # laptop's IP via the shared suffix.
    _orig_peers = _tailscale_peers
    try:
        globals()["_tailscale_peers"] = lambda: {
            "omen-betterwithage": "100.70.130.45",   # OMEN
            "betterwithage": "100.125.77.31",        # RTX 5050 laptop
        }
        _ip, _pport, _src = _resolve_node_target("omen-betterwithage", "0.0.0.0", 11434)
        chk("resolve_omen_exact_not_laptop", _ip == "100.70.130.45")
        _ip, _pport, _src = _resolve_node_target("rtx-betterwithage", "0.0.0.0", 11434)
        chk("resolve_rtx_suffix_to_laptop", _ip == "100.125.77.31")

        # suffixed names (betterwithage / betterwithage-1) with prefix token in peer
        globals()["_tailscale_peers"] = lambda: {
            "omen-betterwithage-1": "100.70.130.45",
            "betterwithage": "100.125.77.31",
        }
        _ip, _pport, _src = _resolve_node_target("omen-betterwithage", "0.0.0.0", 11434)
        chk("resolve_omen_lead_token", _ip == "100.70.130.45" and _src == "tailscale-lead")

        # AMBIGUOUS bare suffix (two peers carry 'betterwithage', no prefix token to
        # disambiguate) MUST decline to static fallback rather than guess.
        globals()["_tailscale_peers"] = lambda: {
            "betterwithage": "100.125.77.31",
            "betterwithage-1": "100.70.130.45",
        }
        _ip, _pport, _src = _resolve_node_target("omen-betterwithage", "5.5.5.5", 11434)
        chk("resolve_ambiguous_declines", _ip == "5.5.5.5" and _src == "static-fallback")

        # empty tailscale (box has no CLI / unreadable) -> static fallback, honest.
        globals()["_tailscale_peers"] = lambda: {}
        _ip, _pport, _src = _resolve_node_target("omen-betterwithage", "100.70.130.45", 11434)
        chk("resolve_empty_static_fallback", _ip == "100.70.130.45" and _src == "static-fallback")
    finally:
        globals()["_tailscale_peers"] = _orig_peers

    # --- probe_fabric_pool with mocked sockets: dead chaski -> reachable=False, fast ---
    orig_socket = socket.socket

    class _FakeSock:
        def __init__(self, *a, **k):
            self._t = None
        def settimeout(self, t):
            self._t = t
        def connect(self, addr):
            host, port = addr
            if host == "100.102.173.88":         # the unreachable chaski node (current IP)
                time.sleep(min(self._t or 1.5, 1.5))
                raise socket.timeout("simulated chaski hang")
            return None                          # everyone else connects instantly
        def close(self):
            pass

    socket.socket = lambda *a, **k: _FakeSock()  # type: ignore
    try:
        cache = TTLCache(ttl=30.0)
        t0 = time.monotonic()
        # retries=0 here so the timing bound is deterministic: one timeout window per
        # node, concurrent, never the serial sum. (The retry path is checked below.)
        payload = probe_fabric_pool(timeout=1.5, cache=cache, force=True, retries=0)
        dt = time.monotonic() - t0
        by = {n["name"]: n for n in payload["nodes"]}
        chk("fabric_subsecond_with_dead_node", dt < 1.0 + 1.5)  # ~max one timeout, not sum
        chk("fabric_chaski_unreachable", by["chaski"]["reachable"] is False)
        chk("fabric_chaski_not_fabricated", by["chaski"]["detail"] in ("timeout", "simulated chaski hang"))
        chk("fabric_rtx_reachable", by["rtx-betterwithage"]["reachable"] is True)
        chk("fabric_self_reachable", by["service-host"]["reachable"] is True)
        chk("fabric_counts_consistent",
            payload["counts"]["nodes_reachable"] == sum(1 for n in payload["nodes"] if n["reachable"]))
        chk("fabric_doctrine_lambda", payload["doctrine"]["lambda"] == "Conjecture 1")
        chk("fabric_doctrine_locked8", payload["doctrine"]["locked"] == 8)
        chk("fabric_reports_retries", payload.get("probe_retries") == 0)

        # second call within TTL must be cached (no re-probe) -> effectively instant.
        t0 = time.monotonic()
        payload2 = probe_fabric_pool(timeout=1.5, cache=cache)
        dt2 = time.monotonic() - t0
        chk("fabric_cache_hit_instant", dt2 < 0.05)
        chk("fabric_cache_same_cached_at", payload2["cached_at"] == payload["cached_at"])
    finally:
        socket.socket = orig_socket  # type: ignore

    # --- honest retry: a node that fails attempt #1 but answers attempt #2 reads up;
    #     a node that fails EVERY attempt stays unreachable (never fabricated green). ---
    cold_state = {"attempts": 0}

    def _cold_then_up() -> Tuple[bool, str]:
        cold_state["attempts"] += 1
        if cold_state["attempts"] == 1:
            return False, "timeout"        # cold: first connect times out
        return True, "tcp reachable"       # primed: second connect succeeds

    _orig_once = globals()["_tcp_connect_once"]
    try:
        globals()["_tcp_connect_once"] = lambda h, p, t: _cold_then_up()
        ok2, det2 = tcp_connect_probe("1.2.3.4", 11434, 0.5, retries=1)
        chk("retry_cold_node_recovers", ok2 is True and det2 == "tcp reachable")
        chk("retry_made_second_attempt", cold_state["attempts"] == 2)

        # a node down on EVERY attempt is honestly unreachable — retry never fakes it.
        globals()["_tcp_connect_once"] = lambda h, p, t: (False, "timeout")
        ok3, det3 = tcp_connect_probe("1.2.3.4", 11434, 0.5, retries=2)
        chk("retry_dead_node_stays_down", ok3 is False and det3 == "timeout")

        # retries=0 reproduces the single-attempt (previous) behaviour exactly.
        single = {"n": 0}
        def _count_once(h, p, t):
            single["n"] += 1
            return (False, "timeout")
        globals()["_tcp_connect_once"] = _count_once
        tcp_connect_probe("1.2.3.4", 11434, 0.5, retries=0)
        chk("retry_zero_is_single_attempt", single["n"] == 1)
    finally:
        globals()["_tcp_connect_once"] = _orig_once

    # --- env-configurable timeout/retries: clamped, honest fail-safe on garbage. ---
    chk("env_timeout_default", _env_float("A11OY_UNSET_TIMEOUT_XYZ", 3.5, 0.25, 10.0) == 3.5)
    _os.environ["A11OY_TMP_TIMEOUT_XYZ"] = "4.0"
    chk("env_timeout_read", _env_float("A11OY_TMP_TIMEOUT_XYZ", 3.5, 0.25, 10.0) == 4.0)
    _os.environ["A11OY_TMP_TIMEOUT_XYZ"] = "999"   # operator typo
    chk("env_timeout_clamped_hi", _env_float("A11OY_TMP_TIMEOUT_XYZ", 3.5, 0.25, 10.0) == 10.0)
    _os.environ["A11OY_TMP_TIMEOUT_XYZ"] = "notanumber"
    chk("env_timeout_garbage_default", _env_float("A11OY_TMP_TIMEOUT_XYZ", 3.5, 0.25, 10.0) == 3.5)
    _os.environ.pop("A11OY_TMP_TIMEOUT_XYZ", None)
    _os.environ["A11OY_TMP_RETRIES_XYZ"] = "9"
    chk("env_retries_clamped", _env_int("A11OY_TMP_RETRIES_XYZ", 1, 0, 3) == 3)
    _os.environ.pop("A11OY_TMP_RETRIES_XYZ", None)

    ok = all(p for _, p in checks)
    return {
        "ok": ok,
        "checks": len(checks),
        "failed": [n for n, p in checks if not p],
        "doctrine": dict(DOCTRINE),
    }


if __name__ == "__main__":
    print(json.dumps(_selftest(), indent=2))
