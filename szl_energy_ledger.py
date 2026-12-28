#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
"""szl_energy_ledger.py — SZL Energy: metering + signed-receipt hash-chained ledger.

Dev 2 (backend). Doctrine v11 (NEVER violate):
  - NO free-energy. A fresh NVML counter delta is a host-window observation, not
    proof that one completed job exclusively consumed those joules. No current
    operator path has independently verified exclusive-job attribution, so all new
    job receipts are nonbillable and no payment API is called.
  - Historical receipts and charge responses remain append-only, but their labels
    are REPORTED history, not current MEASURED billable energy or settled revenue.
  - A signature is NOT proof of safety. sovereign=false on this path. Λ = Conjecture 1.
  - NEVER fabricate joules / dollars. Every receipt is re-hashable offline.

What this module does, per completed job:
  1. Consume a JobRecord {node, joules_measured, joules_label, tokens, wall_s, ts, model}
     — the contract Dev1's operator daemon emits. We build against this contract.
  2. Build a SZL.Energy.JouleCharge.v1 receipt via joule_billing.build_receipt()
     (the VENDORED billing core — we do not reinvent the math).
  3. Append the receipt to a HASH-CHAINED, offline-verifiable ledger: each entry carries
     prev_digest (genesis prev = 64 zeros) and an entry_digest binding (seq, prev, receipt).
  4. Block new billing pending verified exclusive-job attribution, regardless of
     whether STRIPE_API_KEY is configured.
  5. Idempotency: the same job (same receipt digest) NEVER double-appends a charge.
  6. Persist the ledger to disk (JSONL) so it survives a restart.

Endpoints (additive, registered before the SPA catch-all, dual-register via add_api_route):
  GET /api/a11oy/v1/energy/ledger        — receipts list + chain integrity verdict + totals
  GET /api/a11oy/v1/energy/receipt/{idem} — single receipt by idempotency key (re-hashable)
  GET /energy/receipt/{idem}             — same, short alias

Run offline:  python szl_energy_ledger.py        (self-test: chain verify + tamper + gates)
"""
from __future__ import annotations

import copy
import json
import math
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

# module-scope so FastAPI's add_api_route injects the Starlette Request rather than
# treating a 'request' parameter as a required query field (the classic 422). Guarded:
# if starlette is absent (pure offline use), the read endpoints simply aren't mounted.
try:
    from starlette.requests import Request as _Request
except Exception:  # pragma: no cover
    _Request = None  # type: ignore

# ---------------------------------------------------------------------------
# The VENDORED billing core. This is the single source of the receipt math:
# build_receipt() emits the SZL.Energy.JouleCharge.v1 decision + payload_digest,
# JouleReading.is_billable() enforces MEASURED + freshness, d_idem() gives the
# idempotency key. We do NOT duplicate any of that here.
# ---------------------------------------------------------------------------
from joule_billing import (
    JouleReading,
    build_receipt,
    d_idem,
    sha256_canon,
    MAX_NVML_AGE_S,
    JOULES_PER_KWH,
)

# DURABLE, BOUNDED, ROTATING backing store (waveJ Dev1 — fixes the "database or disk is
# full" class). Guarded import: if the module is somehow absent we fall back to the prior
# raw-append behaviour (never crash the host). When present, the ledger's JSONL is
# size-capped + rotating, storage degradation is reported HONESTLY as UNAVAILABLE, and
# /healthz gains a storage-pressure signal. Additive + non-overlapping.
try:
    from szl_durable_ledger import DurableStore as _DurableStore
except Exception:  # pragma: no cover — never let a missing helper break the ledger
    _DurableStore = None  # type: ignore

try:
    from szl_energy_ledger_recovery import (
        LedgerLockTimeout as _LedgerLockTimeout,
        LedgerLockUnavailable as _LedgerLockUnavailable,
        exclusive_writer_lock as _exclusive_writer_lock,
        quarantine_generation as _quarantine_generation,
        strict_read as _strict_read,
    )
except Exception:  # pragma: no cover - image COPY guard must prevent this in production
    _LedgerLockTimeout = RuntimeError  # type: ignore
    _LedgerLockUnavailable = RuntimeError  # type: ignore
    _exclusive_writer_lock = None  # type: ignore
    _quarantine_generation = None  # type: ignore
    _strict_read = None  # type: ignore

GENESIS_PREV = "0" * 64                      # genesis entry's prev_digest (64 zeros)
DEFAULT_PRICE_PER_KWH_CENTS = int(os.getenv("STRIPE_PRICE_PER_KWH_CENTS", "45"))
DEFAULT_WRITER_LOCK_TIMEOUT_S = float(os.getenv("SZL_ENERGY_WRITER_LOCK_TIMEOUT_S", "5"))
DEFAULT_LEDGER_PAGE_LIMIT = 50
MAX_LEDGER_PAGE_LIMIT = 100

# Where the chain persists. The receipt chain MUST survive a box redeploy — otherwise
# seq re-genesises to 0 on every deploy and the signed-receipt count visibly drops to ~0.
#
# HONEST PERSISTENCE — the doctrine trap here is that almost EVERY dir in the container is
# writable (incl. $HOME and the module dir), but only a PROVISIONED persistent volume
# survives a redeploy. On HF Spaces that volume is mounted at exactly /data, and ONLY when
# the Space has persistent storage enabled (a per-Space settings toggle — founder/Forge).
# So we must NOT equate "writable" with "persistent": a writable /home or ./ is ephemeral.
#
# Resolution (additive, never fabricates persistence):
#   1. SZL_ENERGY_LEDGER_PATH explicit override → use it verbatim, marked persistent
#      (operator deliberately chose it — e.g. points it at the real mount).
#   2. else, if a KNOWN persistent mount is writable (A11OY_DATA_DIR if set, or /data — the
#      HF persistent disk this repo already standardises on, see szl_unay_routes /
#      szl_pnt_mesh) → use it, marked persistent. The chain then CONTINUES across a redeploy.
#   3. else → module-adjacent file, marked EPHEMERAL, and we LOG a clear warning. We never
#      claim the chain survives when the persistent volume isn't actually mounted. The moment
#      /data is provisioned (founder/Forge) the code uses it on the next boot, no edit needed.
_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_EPHEMERAL_LEDGER_PATH = os.path.join(_MODULE_DIR, "szl_energy_ledger.jsonl")

# Dirs that are genuinely durable across a redeploy WHEN present/mounted. Deliberately does
# NOT include $HOME or ./ — those are writable but ephemeral, and treating them as persistent
# would be a fabricated-persistence claim. A11OY_DATA_DIR lets the operator name another mount.
_PERSISTENT_MOUNT_CANDIDATES = ("/data", "/opt/szl/a11oy-data")


def _dir_is_writable(d: str) -> bool:
    """True iff we can create `d` and write a probe file in it (a REAL write test, not a
    guess — mirrors szl_unay_routes._pick_data_dir so the persistence story is consistent
    across the repo)."""
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, ".szl_energy_ledger.wtest")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def _persistent_ledger_path() -> tuple[str, bool]:
    """Resolve (path, persistent). `persistent` is True ONLY when the path sits on a volume
    that genuinely survives a redeploy — an explicit operator override, A11OY_DATA_DIR, or a
    mounted /data. A merely-writable $HOME/./ is treated as EPHEMERAL (False), never faked."""
    explicit = os.getenv("SZL_ENERGY_LEDGER_PATH")
    if explicit:
        return explicit, True

    candidates = []
    env_dir = os.environ.get("A11OY_DATA_DIR")
    if env_dir:
        candidates.append(env_dir)
    candidates.extend(_PERSISTENT_MOUNT_CANDIDATES)

    for d in candidates:
        if d and _dir_is_writable(d):
            return os.path.join(d, "szl_energy_ledger.jsonl"), True

    return _EPHEMERAL_LEDGER_PATH, False


def _path_is_persistent(path: str) -> bool:
    """Whether a ledger `path` is on a genuinely durable (survives-redeploy) location.

    True for: the explicit SZL_ENERGY_LEDGER_PATH, anything under A11OY_DATA_DIR, or under a
    known persistent mount (/data, /opt/szl/a11oy-data). False for the ephemeral module path.
    Honest by construction — a merely-writable $HOME/./ is NOT counted as persistent."""
    if not path or path == _EPHEMERAL_LEDGER_PATH:
        return False
    explicit = os.getenv("SZL_ENERGY_LEDGER_PATH")
    if explicit and os.path.abspath(path) == os.path.abspath(explicit):
        return True
    roots = list(_PERSISTENT_MOUNT_CANDIDATES)
    env_dir = os.environ.get("A11OY_DATA_DIR")
    if env_dir:
        roots.append(env_dir)
    ap = os.path.abspath(path)
    return any(ap == os.path.abspath(r) or ap.startswith(os.path.abspath(r) + os.sep)
               for r in roots)


DEFAULT_LEDGER_PATH, _DEFAULT_LEDGER_PERSISTENT = _persistent_ledger_path()

if not _DEFAULT_LEDGER_PERSISTENT:
    # Honest signal: the chain will re-genesis on the next redeploy because no persistent
    # volume is mounted. Set SZL_ENERGY_LEDGER_PATH or mount /data to make it survive.
    print(
        "[szl_energy_ledger] WARNING: ledger path %r is EPHEMERAL (no persistent volume "
        "mounted) — the receipt chain will re-genesis (seq->0) on the next redeploy. "
        "Mount /data or set SZL_ENERGY_LEDGER_PATH to a persistent path to keep the chain."
        % DEFAULT_LEDGER_PATH
    )
else:
    print("[szl_energy_ledger] ledger persists to %r (survives redeploy)" % DEFAULT_LEDGER_PATH)

DOCTRINE_NOTE = (
    "Doctrine v11: NO free-energy. A direct fresh NVML counter delta does not prove "
    "exclusive per-job attribution. New job receipts are nonbillable and no Stripe "
    "call is made. Legacy charge responses are REPORTED history, not settlement proof; "
    "legacy joules are not current MEASURED billable energy. sovereign=false. "
    "Λ=Conjecture 1. Every receipt remains re-hashable and hash-linked."
)


# ---------------------------------------------------------------------------
# JobRecord — the contract Dev1's operator daemon emits per completed inference job.
# We build against THIS interface (coordinated via the shared energy endpoints) and
# do not block on Dev1's implementation.
# ---------------------------------------------------------------------------
@dataclass
class JobRecord:
    node: str
    joules_measured: float
    joules_label: str                 # "measured" | "sample" | "estimate" (operator label)
    tokens: int
    wall_s: float
    ts: str                           # ISO-8601 UTC of job completion
    model: str
    nvml_age_s: Optional[float] = None  # explicit NVML sample age; if None, derived from ts
    grid_price_eur_mwh: float = 0.0     # grid price at the sample (negative = grid paid us)
    source_seq: Optional[int] = None   # operator sequence, when supplied by the source

    @staticmethod
    def from_dict(d: dict) -> "JobRecord":
        # The operator emits joules_measured=None for every non-billable job (SAMPLE
        # energy, stale meter, or stub mode). That is NOT an error — it is the honest
        # "no measured joules" signal. Coerce it to 0.0 here so the receipt still mints
        # (recorded with billable=false at the gate); NEVER let a None crash the
        # subscriber, which would silently drop the job (the demo's 0-receipts bug).
        raw_j = d.get("joules_measured")
        joules_measured = 0.0 if raw_j is None else float(raw_j)
        return JobRecord(
            node=str(d["node"]),
            joules_measured=joules_measured,
            joules_label=str(d.get("joules_label", "sample")),
            tokens=int(d.get("tokens", 0)),
            wall_s=float(d.get("wall_s", 0.0)),
            ts=str(d.get("ts") or datetime.now(timezone.utc).isoformat()),
            model=str(d.get("model", "unknown")),
            nvml_age_s=(None if d.get("nvml_age_s") is None else float(d["nvml_age_s"])),
            grid_price_eur_mwh=float(d.get("grid_price_eur_mwh", 0.0)),
            source_seq=(None if d.get("seq") is None else int(d["seq"])),
        )


def _derive_nvml_age_s(job: JobRecord, now: Optional[float] = None) -> float:
    """Age of the NVML sample in seconds. Prefer the explicit field; otherwise derive
    it from the job completion timestamp vs now. Unparseable ts -> treated as stale."""
    if job.nvml_age_s is not None:
        return job.nvml_age_s
    now = time.time() if now is None else now
    try:
        ts = datetime.fromisoformat(job.ts.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return max(0.0, now - ts.timestamp())
    except Exception:
        return float(MAX_NVML_AGE_S + 1)  # cannot prove freshness -> stale -> refused


def _entry_digest(seq: int, prev_digest: str, payload_digest: str) -> str:
    """Hash that binds an entry to its position and its predecessor. Re-derivable
    offline: sha256 over the canonical {seq, prev_digest, payload_digest}."""
    return sha256_canon(
        {"seq": seq, "prev_digest": prev_digest, "payload_digest": payload_digest}
    )


_PRIVATE_NODE = "blackwell-primary"
_PUBLIC_PRIVATE_NODE = "Sovereign GPU 4"
# These are the two committed decision formats. Older charge decisions predate
# source_job_digest. The parse column and prior chain retention anchor are optional.
_OPTIONAL_PUBLIC_KEYS = {"source_job_digest", "column", "retention_anchor"}
_PUBLIC_CHARGE_DECISION = {
    "receipt_type": str, "node": str, "joules_measured": float, "joules_label": str,
    "kwh": float, "grid_price_eur_mwh": float, "grid_paid_us_to_compute": bool,
    "price_per_kwh_cents": int, "amount_cents": int, "currency": str, "ts": str,
    "source_job_digest": str,
    "honesty": {"sovereign": bool, "lambda": str, "free_energy": bool, "revenue": str},
}
_PUBLIC_RESET_DECISION = {
    "schema": str, "reason": str, "reset_at": str, "prior_generation_sha256": str,
    "quarantine_manifest_sha256": str, "authorization": str, "billable": bool,
    "sovereign": bool, "lambda_status": str,
    "prior_files": [{"name": str, "bytes": int, "sha256": str}],
    "strict_errors": [{"file": str, "line": (int, type(None)), "column": int, "reason": str}],
    "prior_chain": {
        "ok": bool, "length": int, "links_intact": bool, "receipts_intact": bool, "genesis_prev": str,
        "first_break": ({"index": int, "reason": str}, type(None)),
        "retention_anchor": ({"first_seq": int, "external_prev_digest": str, "evidence": str,
                              "retained_segments": [str]}, type(None)),
    },
}


def _public_shape(value, shape) -> bool:
    if isinstance(shape, dict):
        return (isinstance(value, dict) and shape.keys() - _OPTIONAL_PUBLIC_KEYS <= value.keys()
                and all(key in shape and _public_shape(item, shape[key]) for key, item in value.items()))
    if isinstance(shape, list):
        return isinstance(value, list) and all(_public_shape(item, shape[0]) for item in value)
    if isinstance(shape, tuple):
        return any(_public_shape(value, option) for option in shape)
    if shape is float:
        return type(value) is int or (type(value) is float and math.isfinite(value))
    return type(value) is shape


def _add_historical(total, value):
    """Accumulate one historical field. An unreadable contribution makes that total unknown."""
    if total is None:
        return None
    if value is None or value == "":
        return total
    if type(value) not in (int, float, str):
        return None
    try:
        result = total + type(total)(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if type(result) is int or math.isfinite(result) else None


def _as_object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _public_scalars(record: dict, keys) -> dict:
    scalar = (str, bool, int, float, type(None))
    return {key: record[key] for key in keys if key in record and _public_shape(record[key], scalar)}


def _public_entry(entry: dict) -> dict:
    """Project a ledger entry without changing its durable record or receipt hash."""
    job = _as_object(entry.get("job"))
    receipt = _as_object(entry.get("receipt"))
    decision = _as_object(receipt.get("decision"))
    private_names = (_PRIVATE_NODE, _PUBLIC_PRIVATE_NODE)
    private = job.get("node") in private_names or decision.get("node") in private_names

    public = _public_scalars(entry, ("seq", "prev_digest", "billable", "reason",
                                     "idempotency_key", "entry_digest"))
    public["job"] = _public_scalars(job, ("node", "model", "tokens", "wall_s", "ts", "nvml_age_s",
                                        "source_seq", "joules_input", "joules_input_label",
                                        "joules_input_label_class"))
    if private:
        public["job"]["node"] = _PUBLIC_PRIVATE_NODE
        if "model" in job:
            public["job"]["model"] = "private chat model"
    elif not (isinstance(job.get("node"), str) and job["node"] and job["node"] == decision.get("node")):
        # Missing or conflicting provenance cannot establish that a model is public.
        if not (decision.get("schema") == "SZL.Energy.LedgerReset.v1" and
                job.get("node") == "a11oy-energy-ledger" and job.get("model") == "forensic-generation-reset"):
            public["job"].pop("model", None)
    public["charge"] = _public_scalars(_as_object(entry.get("charge")), ("status", "reason",
                                     "would_charge_cents", "amount_cents"))
    public_receipt = _public_scalars(receipt, ("schema", "payload_digest"))
    charge_is_public = (decision.get("receipt_type") == "SZL.Energy.JouleCharge.v1" and decision.get("node") and
                        (not private or decision.get("node") == _PUBLIC_PRIVATE_NODE) and
                        _public_shape(decision, _PUBLIC_CHARGE_DECISION))
    reset_is_public = (not private and decision.get("schema") == "SZL.Energy.LedgerReset.v1" and
                       _public_shape(decision, _PUBLIC_RESET_DECISION))
    # A redacted decision would not hash to the original digest.
    if charge_is_public or reset_is_public:
        public_receipt["decision"] = copy.deepcopy(decision)
    else:
        public_receipt["decision_withheld"] = True
    public["receipt"] = public_receipt
    return public


# ---------------------------------------------------------------------------
# The hash-chained ledger.
# ---------------------------------------------------------------------------
class EnergyLedger:
    """Append-only, hash-chained, offline-verifiable ledger of JouleCharge receipts.

    Each entry:
      {seq, prev_digest, receipt, billable, reason, charge, idempotency_key, entry_digest}
    where receipt == build_receipt(...) (carries its own payload_digest), entry_digest
    binds (seq, prev_digest, receipt.payload_digest). Genesis prev_digest = 64 zeros.

    Idempotency: an idempotency_key already present is never appended twice.
    Persistence: JSONL, one entry per line, appended on write; reloaded on construction.
    """

    def __init__(self, path: Optional[str] = None,
                 price_per_kwh_cents: int = DEFAULT_PRICE_PER_KWH_CENTS,
                 writer_lock_timeout_s: float = DEFAULT_WRITER_LOCK_TIMEOUT_S):
        self.path = path if path is not None else DEFAULT_LEDGER_PATH
        self.price_per_kwh_cents = price_per_kwh_cents
        self.writer_lock_timeout_s = max(0.01, float(writer_lock_timeout_s))
        self._entries: list[dict] = []
        self._idem_seen: set[str] = set()
        self._source_seen: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._load_error: Optional[dict[str, Any]] = None
        self._recovery_info: Optional[dict[str, Any]] = None
        self._retention_anchor: Optional[dict[str, Any]] = None
        # DURABLE, BOUNDED backing store (waveJ Dev1). When szl_durable_ledger is
        # available the JSONL is size-capped + rotating and degradation is HONEST; the
        # store is the single writer so the on-disk footprint can no longer fill the
        # disk. If absent, self._store is None and we fall back to the prior raw append
        # (unbounded, but never crashes) — the guard keeps this purely additive.
        self._store = None
        self._last_store_status: str = "ok"
        if _DurableStore is not None and self.path:
            try:
                self._store = _DurableStore(self.path)
            except Exception:  # pragma: no cover — never fail construction on the store
                self._store = None
        self._load()

    # -- persistence -------------------------------------------------------
    def _replace_memory(self, records: list[dict]) -> None:
        self._entries = list(records)
        self._retention_anchor = None
        self._idem_seen = {
            str(entry["idempotency_key"])
            for entry in self._entries
            if entry.get("idempotency_key")
        }
        self._source_seen = {}
        self._recovery_info = None
        for entry in self._entries:
            decision = _as_object(_as_object(entry.get("receipt")).get("decision"))
            source_digest = decision.get("source_job_digest")
            if isinstance(source_digest, str) and source_digest:
                self._source_seen.setdefault(source_digest, entry)
            if decision.get("schema") == "SZL.Energy.LedgerReset.v1":
                verdict = _as_object(decision.get("prior_chain")).get("ok")
                self._recovery_info = {
                    "state": "RECOVERED_GENERATION",
                    "prior_chain_ok": verdict if isinstance(verdict, bool) else None,
                }
                for key in ("prior_generation_sha256", "quarantine_manifest_sha256", "reset_at"):
                    value = decision.get(key)
                    self._recovery_info[key] = value if isinstance(value, str) else None

    def _build_reset_entry(self, quarantine: dict, prior_verdict: dict) -> dict:
        decision = {
            "schema": "SZL.Energy.LedgerReset.v1",
            "reason": "INVALID_PRIOR_GENERATION_QUARANTINED",
            "reset_at": datetime.now(timezone.utc).isoformat(),
            "prior_generation_sha256": quarantine["aggregate_sha256"],
            "quarantine_manifest_sha256": sha256_canon(
                {
                    key: quarantine[key]
                    for key in (
                        "schema", "created_at", "aggregate_sha256", "cause",
                        "files", "strict_errors", "prior_chain", "record_count_recovered",
                    )
                }
            ),
            "prior_chain": prior_verdict,
            "prior_files": quarantine["files"],
            "strict_errors": quarantine["strict_errors"],
            "authorization": "AUTOMATIC_FAIL_CLOSED_FORENSIC_RECOVERY",
            "billable": False,
            "sovereign": False,
            "lambda_status": "CONJECTURE_1_ADVISORY",
        }
        payload_digest = sha256_canon(decision)
        receipt = {
            "schema": "SZL.Energy.Receipt.v1",
            "decision": decision,
            "payload_digest": payload_digest,
        }
        idem = f"energy-ledger-reset:{quarantine['aggregate_sha256']}"
        return {
            "seq": 0,
            "prev_digest": GENESIS_PREV,
            "receipt": receipt,
            "job": {
                "node": "a11oy-energy-ledger",
                "tokens": 0,
                "wall_s": 0.0,
                "model": "forensic-generation-reset",
                "ts": decision["reset_at"],
                "nvml_age_s": None,
            },
            "billable": False,
            "reason": decision["reason"],
            "charge": {"status": "blocked", "reason": "forensic reset is not billable"},
            "idempotency_key": idem,
            "entry_digest": _entry_digest(0, GENESIS_PREV, payload_digest),
        }

    def _strict_reload_locked(self, recover: bool = True) -> None:
        if not self.path:
            self._replace_memory([])
            self._load_error = None
            return
        if _strict_read is None or _quarantine_generation is None:
            raise RuntimeError("energy ledger process-safety helper is unavailable")
        backup_count = int(getattr(self._store, "backup_count", 4) or 4)
        strict = _strict_read(self.path, backup_count)
        self._replace_memory(list(strict.records))
        active_name = os.path.basename(self.path)
        rotated_retention = any(row.get("name") != active_name for row in strict.files)
        if self._entries and rotated_retention:
            first = self._entries[0]
            first_seq = first.get("seq")
            first_prev = first.get("prev_digest")
            if (
                isinstance(first_seq, int)
                and first_seq > 0
                and isinstance(first_prev, str)
                and first_prev.startswith("sha256:")
                and len(first_prev) == 71
                and first_prev != GENESIS_PREV
            ):
                self._retention_anchor = {
                    "first_seq": first_seq,
                    "external_prev_digest": first_prev,
                    "evidence": "ROTATED_SEGMENTS_PRESENT",
                    "retained_segments": [row.get("name") for row in strict.files],
                }
        verdict = self.verify()
        invalid = bool(strict.errors) or not verdict["ok"]
        if not invalid:
            self._load_error = None
            return
        if not recover:
            raise RuntimeError("ledger generation is malformed or forked")

        quarantine = _quarantine_generation(
            self.path,
            backup_count,
            strict,
            verdict,
            "strict-read-error" if strict.errors else "chain-verification-failed",
        )
        self._replace_memory([])
        if _DurableStore is not None:
            previous = self._store
            kwargs = {}
            for name in ("max_bytes", "backup_count", "pressure_ratio", "min_free_bytes", "fsync"):
                if previous is not None and hasattr(previous, name):
                    kwargs[name] = getattr(previous, name)
            self._store = _DurableStore(self.path, **kwargs)
        reset = self._build_reset_entry(quarantine, verdict)
        persisted = self._persist_entry(reset)
        if not persisted["ok"]:
            raise RuntimeError(
                "quarantined invalid generation but reset receipt could not be persisted: "
                + str(persisted.get("error") or persisted.get("status"))
            )
        self._replace_memory([reset])
        self._load_error = None

    def _load(self) -> None:
        """Strictly load or quarantine an invalid durable generation under flock."""
        if not self.path:
            return
        if _exclusive_writer_lock is None:
            self._load_error = {
                "code": "INTERPROCESS_LOCK_UNAVAILABLE",
                "message": "process-safety helper is unavailable",
            }
            return
        try:
            with _exclusive_writer_lock(self.path, self.writer_lock_timeout_s):
                self._strict_reload_locked(recover=True)
        except (_LedgerLockTimeout, _LedgerLockUnavailable) as exc:
            self._replace_memory([])
            self._last_store_status = "unavailable"
            self._load_error = {"code": type(exc).__name__, "message": str(exc)}
        except Exception as exc:
            self._replace_memory([])
            self._last_store_status = "unavailable"
            self._load_error = {
                "code": "LEDGER_RECOVERY_FAILED",
                "message": f"{type(exc).__name__}: {exc}",
            }

    def _persist_entry(self, entry: dict) -> dict[str, Any]:
        """Persist one row and return an acknowledgement; never mutate memory first."""
        if self._store is not None:
            result = self._store.append(entry)
            self._last_store_status = result.status
            return {
                "ok": bool(result.ok),
                "status": result.status,
                "error": result.error,
                "bytes_written": result.bytes_written,
                "rotated": result.rotated,
            }
        if not self.path:
            return {"ok": False, "status": "unavailable", "error": "ledger path absent"}
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            self._last_store_status = "ok"
            return {"ok": True, "status": "ok", "error": None}
        except OSError as exc:
            self._last_store_status = "unavailable"
            return {
                "ok": False,
                "status": "unavailable",
                "error": f"{type(exc).__name__}: {exc}",
            }

    # -- core append -------------------------------------------------------
    def prev_digest(self) -> str:
        """The digest the next entry must chain from (genesis = 64 zeros)."""
        if not self._entries:
            return GENESIS_PREV
        return self._entries[-1]["entry_digest"]

    def append_job(self, job: JobRecord, now: Optional[float] = None) -> dict:
        """Serialize writers across processes, re-read the tail, then append once."""
        if not self.path or _exclusive_writer_lock is None:
            self._last_store_status = "unavailable"
            return {
                "appended": False,
                "duplicate": False,
                "error": "INTERPROCESS_LOCK_UNAVAILABLE",
                "entry": None,
            }
        with self._lock:
            try:
                with _exclusive_writer_lock(self.path, self.writer_lock_timeout_s) as lease:
                    self._strict_reload_locked(recover=True)
                    result = self._append_job_after_refresh(job, now=now)
                    result["writer_lease"] = lease
                    return result
            except _LedgerLockTimeout as exc:
                self._last_store_status = "unavailable"
                return {
                    "appended": False,
                    "duplicate": False,
                    "error": "WRITER_LOCK_TIMEOUT",
                    "message": str(exc),
                    "entry": None,
                }
            except _LedgerLockUnavailable as exc:
                self._last_store_status = "unavailable"
                return {
                    "appended": False,
                    "duplicate": False,
                    "error": "INTERPROCESS_LOCK_UNAVAILABLE",
                    "message": str(exc),
                    "entry": None,
                }
            except Exception as exc:
                self._last_store_status = "unavailable"
                return {
                    "appended": False,
                    "duplicate": False,
                    "error": "LEDGER_APPEND_FAILED_CLOSED",
                    "message": f"{type(exc).__name__}: {exc}",
                    "entry": None,
                }

    def _append_job_after_refresh(self, job: JobRecord, now: Optional[float] = None) -> dict:
        """Build a JouleCharge receipt for one job and append it to the chain.

        A meter can observe a GPU window without proving exclusive energy for this
        job. There is no qualified attribution provider or receipt schema yet; even
        a caller-supplied MEASURED label must not authorize a charge. The input is
        retained in the job metadata and bound by the receipt's source_job_digest,
        while the billing decision stays UNKNOWN/zero and no Stripe call is made.
        Identical source jobs dedupe by stable source identity even if the age
        derived at receipt ingestion differs on a later replay."""
        input_label = (job.joules_label or "").strip().upper()
        source_digest = sha256_canon({
            "node": job.node,
            "joules_input": job.joules_measured,
            "joules_input_label": input_label,
            "tokens": job.tokens,
            "wall_s": job.wall_s,
            "ts": job.ts,
            "model": job.model,
            "source_seq": job.source_seq,
            "nvml_age_s_input": job.nvml_age_s,
            "grid_price_eur_mwh": job.grid_price_eur_mwh,
        })
        # The receipt's observed age is intentionally time-dependent, but a
        # backfilled source event is not a new job. Return the original entry
        # before rebuilding a different receipt or touching durable history.
        existing = self._source_seen.get(source_digest)
        if existing is not None:
            return {
                "appended": False,
                "duplicate": True,
                "idempotency_key": existing["idempotency_key"],
                "entry": existing,
            }
        nvml_age_s = _derive_nvml_age_s(job, now=now)

        reading = JouleReading(
            node=_PUBLIC_PRIVATE_NODE if job.node == _PRIVATE_NODE else job.node,
            joules=0.0,
            label="UNKNOWN",
            nvml_age_s=nvml_age_s,
            grid_price_eur_mwh=job.grid_price_eur_mwh,
            ts=job.ts,
        )
        receipt = build_receipt(reading, self.price_per_kwh_cents)
        receipt["decision"]["source_job_digest"] = source_digest
        receipt["payload_digest"] = sha256_canon(receipt["decision"])
        idem = d_idem(receipt)

        # Idempotency: same receipt digest -> same idem key -> never double-append.
        if idem in self._idem_seen:
            existing = next(
                (e for e in self._entries if e.get("idempotency_key") == idem), None
            )
            return {
                "appended": False,
                "duplicate": True,
                "idempotency_key": idem,
                "entry": existing,
            }

        billable = False
        reason = "ATTRIBUTION_UNVERIFIED"
        charge = {"status": "blocked", "reason": reason}

        seq = (int(self._entries[-1].get("seq", -1)) + 1) if self._entries else 0
        prev = self.prev_digest()
        entry = {
            "seq": seq,
            "prev_digest": prev,
            "receipt": receipt,
            "job": {
                "node": job.node,
                "tokens": job.tokens,
                "wall_s": job.wall_s,
                "model": job.model,
                "ts": job.ts,
                "nvml_age_s": nvml_age_s,
                "source_seq": job.source_seq,
                "joules_input": job.joules_measured,
                "joules_input_label": input_label,
                "joules_input_label_class": "REPORTED",
            },
            "billable": billable,
            "reason": reason,
            "charge": charge,
            "idempotency_key": idem,
            "entry_digest": _entry_digest(seq, prev, receipt["payload_digest"]),
        }
        persisted = self._persist_entry(entry)
        if not persisted["ok"]:
            return {
                "appended": False,
                "duplicate": False,
                "error": "STORAGE_UNAVAILABLE",
                "storage": persisted,
                "idempotency_key": idem,
                "entry": None,
            }
        self._entries.append(entry)
        self._idem_seen.add(idem)
        self._source_seen[source_digest] = entry
        return {"appended": True, "duplicate": False,
                "idempotency_key": idem, "entry": entry, "storage": persisted}

    # -- verification ------------------------------------------------------
    def verify(self) -> dict:
        """Offline-verifiable end-to-end chain integrity verdict.

        Checks, in order, for every entry:
          (a) the receipt re-hashes to its own payload_digest (receipt not tampered);
          (b) entry_digest == _entry_digest(seq, prev_digest, payload_digest);
          (c) prev_digest links to the prior entry's entry_digest (genesis = 64 zeros).
        Returns {ok, length, first_break|None, links_intact, receipts_intact}."""
        first_break: Optional[dict] = None
        links_intact = True
        receipts_intact = True
        retained = self._retention_anchor
        expected_prev = (
            str(retained["external_prev_digest"]) if retained else GENESIS_PREV
        )
        first_seq = int(retained["first_seq"]) if retained else 0

        for i, e in enumerate(self._entries):
            expected_seq = first_seq + i
            if e.get("seq") != expected_seq:
                links_intact = False
                if first_break is None:
                    first_break = {
                        "index": i,
                        "reason": "seq is not contiguous within the retained generation",
                    }
            receipt = _as_object(e.get("receipt"))
            decision = receipt.get("decision")
            if not isinstance(decision, dict):
                receipts_intact = False
                if first_break is None:
                    first_break = {"index": i, "reason": "receipt or decision is not an object"}
            # (a) receipt re-hashes to its digest
            recomputed = sha256_canon(decision)
            if recomputed != receipt.get("payload_digest"):
                receipts_intact = False
                if first_break is None:
                    first_break = {"index": i, "reason": "receipt payload_digest mismatch "
                                   "(receipt tampered)"}
            # (b) entry_digest binds (seq, prev_digest, payload_digest)
            recomputed_entry = _entry_digest(
                e.get("seq"), e.get("prev_digest"), receipt.get("payload_digest")
            )
            if recomputed_entry != e.get("entry_digest"):
                links_intact = False
                if first_break is None:
                    first_break = {"index": i, "reason": "entry_digest mismatch "
                                   "(entry tampered or reordered)"}
            # (c) prev_digest chains to the prior entry_digest
            if e.get("prev_digest") != expected_prev:
                links_intact = False
                if first_break is None:
                    first_break = {"index": i, "reason": "prev_digest does not link to "
                                   "prior entry_digest (chain broken)"}
            expected_prev = e.get("entry_digest")

        ok = first_break is None and links_intact and receipts_intact
        return {
            "ok": ok,
            "length": len(self._entries),
            "first_break": first_break,
            "links_intact": links_intact,
            "receipts_intact": receipts_intact,
            "genesis_prev": GENESIS_PREV,
            "retention_anchor": retained,
        }

    # -- views -------------------------------------------------------------
    def entries(self) -> list[dict]:
        return list(self._entries)

    def get_by_idem(self, idem: str) -> Optional[dict]:
        for e in self._entries:
            if e.get("idempotency_key") == idem:
                return e
        return None

    def totals(self) -> dict:
        """Preserve historical receipt accounting without promoting its provenance.

        Legacy entries can have billable=true based on a fresh power reading alone.
        They lack direct-counter method/version and independently verified exclusive
        job attribution, so their raw amounts remain REPORTED history, never a
        current MEASURED billable total. This is a read-only projection: no entry,
        charge response, or persisted byte is rewritten.
        """
        jobs = 0
        reset_records = 0
        historical_joules_input = 0.0
        historical_reported_billable_joules = 0.0
        historical_billable_receipts = 0
        tokens_total = 0
        would_charge_cents = 0
        charged_cents = 0
        blocked = 0
        dry_run = 0
        for e in self._entries:
            d = e.get("receipt", {}).get("decision", {})
            if d.get("schema") == "SZL.Energy.LedgerReset.v1":
                reset_records += 1
                continue
            jobs += 1
            job_meta = _as_object(e.get("job"))
            # New blocked receipts carry zero decision joules but preserve the
            # caller's unverified input in job metadata. Legacy entries have no
            # such field, so their original decision remains the history source.
            historical_joules_input = _add_historical(
                historical_joules_input, job_meta.get("joules_input", d.get("joules_measured"))
            )
            tokens_total = _add_historical(tokens_total, job_meta.get("tokens"))
            charge = _as_object(e.get("charge"))
            status = charge.get("status")
            if e.get("billable"):
                historical_billable_receipts += 1
                historical_reported_billable_joules = _add_historical(
                    historical_reported_billable_joules, d.get("joules_measured")
                )
            if status == "dry-run":
                would_charge_cents = _add_historical(would_charge_cents, charge.get("would_charge_cents"))
                dry_run += 1
            elif status == "charged":
                charged_cents = _add_historical(charged_cents, charge.get("amount_cents"))
            elif status == "blocked":
                blocked += 1
        return {
            "jobs": jobs,
            "ledger_records": len(self._entries),
            "reset_records": reset_records,
            "joules_total": None,
            "joules_measured_billable": None,
            "joules_measured_label": "UNAVAILABLE",
            "joules_measured_reason": "NO_VERIFIED_EXCLUSIVE_JOB_ATTRIBUTION",
            "historical_reported_joules_input": (
                round(historical_joules_input, 6) if historical_joules_input is not None else None),
            "historical_reported_billable_joules": round(
                historical_reported_billable_joules, 6
            ) if historical_reported_billable_joules is not None else None,
            "historical_billable_receipts": historical_billable_receipts,
            "historical_receipt_label": "REPORTED",
            "tokens_total": tokens_total,
            "would_charge_cents": None,
            "charged_cents": None,
            "historical_would_charge_cents": would_charge_cents,
            "historical_reported_charged_cents": charged_cents,
            "historical_charge_label": "REPORTED",
            "blocked_count": blocked,
            "dry_run_count": dry_run,
            "kwh_total": None,
            "historical_reported_billable_kwh": round(
                historical_reported_billable_joules / JOULES_PER_KWH, 9
            ) if historical_reported_billable_joules is not None else None,
        }

    def persistence_info(self) -> dict:
        """Honest report of WHERE the chain persists and whether that survives a redeploy.

        `survives_redeploy` is True only when the ledger path sits on a genuinely durable
        volume (an explicit SZL_ENERGY_LEDGER_PATH override, A11OY_DATA_DIR, or a mounted
        /data). The ephemeral module-adjacent path is reported plainly as EPHEMERAL — we
        never claim durability we don't have."""
        on_persistent = _path_is_persistent(self.path)
        return {
            "path": self.path,
            "survives_redeploy": on_persistent,
            "label": "MEASURED" if on_persistent else "EPHEMERAL",
            "note": (
                "ledger on persistent volume — receipt chain (seq) continues across a "
                "redeploy" if on_persistent else
                "ledger on EPHEMERAL module path — chain re-genesises (seq->0) on the next "
                "redeploy; mount /data or set SZL_ENERGY_LEDGER_PATH to persist"
            ),
        }

    def storage_health(self, *, probe: bool = False) -> dict:
        """Honest storage-pressure signal for /healthz + the ledger summary (waveJ Dev1).

        Reports the DURABLE bounded store's status — OK / PRESSURE / UNAVAILABLE — plus
        the hard footprint cap, rotation count, and evicted-segment count, so the
        "database or disk is full" class is observable BEFORE it crashes the box. When the
        durable store isn't active (fallback raw-append mode) we still report the last
        write status honestly and flag that the store is NOT size-bounded.
        Reads use tracked status; an explicit writer diagnostic may opt into a
        filesystem write probe with ``probe=True``."""
        if self._store is not None:
            s = self._store.status(probe=probe)
            # A successful earlier append must not hide a later failed write or
            # lock acquisition when observation deliberately skips a write probe.
            if self._last_store_status == "unavailable":
                s["status"] = "unavailable"
                if not probe:
                    s["writable"] = False
            elif not probe and s.get("writable") is True:
                s["writable"] = None  # a tracked healthy directory is not a fresh write test
            s["write_probe_performed"] = bool(probe)
            s["fresh_writability_asserted"] = bool(probe)
            s["status_scope"] = ("WRITE_PROBE_AND_TRACKED_STATUS" if probe
                                 else "TRACKED_STORAGE_STATUS")
            s["backend"] = "durable-rotating-jsonl"
            return s
        # Fallback (durable store unavailable): honest, and explicitly NOT bounded.
        try:
            active_bytes = os.path.getsize(self.path) if self.path and os.path.exists(self.path) else 0
        except OSError:
            active_bytes = 0
        return {
            "status": self._last_store_status,   # ok | unavailable (last raw write)
            "backend": "raw-append-fallback",
            "bounded": False,
            "path": self.path,
            "active_bytes": active_bytes,
            "note": (
                "durable bounded store unavailable — raw append fallback is NOT "
                "size-bounded; mount /data + ship szl_durable_ledger.py to bound it"
            ),
            "doctrine": "v11",
        }

    def paged_entries(
        self,
        limit: int = DEFAULT_LEDGER_PAGE_LIMIT,
        before_seq: Optional[int] = None,
    ) -> tuple[list[dict], dict[str, Any]]:
        bounded = min(MAX_LEDGER_PAGE_LIMIT, max(1, int(limit)))
        total = len(self._entries)
        end = total if before_seq is None else min(total, max(0, int(before_seq)))
        start = max(0, end - bounded)
        page = list(self._entries[start:end])
        return page, {
            "limit": bounded,
            "total_records": total,
            "returned": len(page),
            "start_seq": page[0].get("seq") if page else None,
            "end_seq": page[-1].get("seq") if page else None,
            "next_before_seq": start if start > 0 else None,
            "complete": start == 0,
        }

    def summary(
        self,
        limit: int = DEFAULT_LEDGER_PAGE_LIMIT,
        before_seq: Optional[int] = None,
    ) -> dict:
        """Bounded public view; integrity and totals still cover the full generation."""
        receipts, page = self.paged_entries(limit=limit, before_seq=before_seq)
        chain = self.verify()
        return {
            "ok": bool(chain["ok"] and self._load_error is None),
            "receipts": [_public_entry(entry) for entry in receipts],
            "page": page,
            "chain": chain,
            "totals": self.totals(),
            "persistence": self.persistence_info(),
            "storage": self.storage_health(),
            "recovery": self._recovery_info,
            "load_error": self._load_error,
            "price_per_kwh_cents": self.price_per_kwh_cents,
            "stripe_mode": "blocked-pending-attribution",
            "doctrine": DOCTRINE_NOTE,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }




# ---------------------------------------------------------------------------
# Module-level singleton ledger (shared by the operator-facing append path and the
# read endpoints). Constructed lazily so import never fails on a read-only FS.
# ---------------------------------------------------------------------------
_LEDGER: Optional[EnergyLedger] = None
_LEDGER_LOCK = threading.Lock()


def get_ledger() -> EnergyLedger:
    """Initialize the writer ledger, including its existing recovery lifecycle."""
    global _LEDGER
    if _LEDGER is None:
        with _LEDGER_LOCK:
            if _LEDGER is None:
                _LEDGER = EnergyLedger()
    return _LEDGER


class LedgerObservationUnavailable(RuntimeError):
    """The writer has not supplied an initialized, readable ledger to observe."""


def observe_ledger() -> EnergyLedger:
    """Read the initialized singleton without opening or recovering a generation.

    Startup/writers own ``get_ledger()``. A GET must not turn an absent singleton
    into directory creation, an interprocess lock, or a forensic reset receipt.
    """
    ledger = _LEDGER
    if ledger is None:
        raise LedgerObservationUnavailable("LEDGER_NOT_INITIALIZED")
    if getattr(ledger, "_load_error", None) is not None:
        raise LedgerObservationUnavailable("LEDGER_LOAD_UNAVAILABLE")
    return ledger


def _unavailable_observation(reason: str) -> dict:
    return {
        "ok": False,
        "status": "UNAVAILABLE",
        "error": reason,
        "read_only": True,
        "receipts": None,
        "chain": None,
        "totals": None,
        "persistence": None,
        "storage": {"status": "unavailable", "reason": reason, "bounded": None},
        "doctrine": DOCTRINE_NOTE,
    }


def ledger_storage_health() -> dict:
    """Module-level accessor for the ledger's honest storage-pressure signal (waveJ Dev1).

    serve.py's /healthz calls this to surface OK / PRESSURE / UNAVAILABLE for the
    durable bounded receipt/energy store, so the "database or disk is full" class is
    observable at the health probe BEFORE it crashes the box. Never raises — on any
    error it returns an honest error stub rather than a fabricated OK."""
    try:
        return observe_ledger().storage_health(probe=False)
    except Exception as exc:  # pragma: no cover — /healthz must never crash on this
        return {"status": "unavailable", "error": f"{type(exc).__name__}: {exc}",
                "bounded": None, "doctrine": "v11"}


def record_job(job_dict: dict) -> dict:
    """Convenience entrypoint for Dev1's operator: hand us a JobRecord dict, we build
    the receipt, append to the chain, and return the append result.

    Defensive: a single malformed JobRecord must NEVER crash the operator's emit loop
    (its subscriber dispatch swallows exceptions, so a raise here would silently DROP
    the job — exactly the bug that left the live ledger at 0 receipts). On any parse
    failure we record nothing and report it, rather than fabricating or crashing."""
    try:
        return get_ledger().append_job(JobRecord.from_dict(job_dict))
    except Exception as exc:  # noqa: BLE001 — never let a bad record kill the emit loop
        return {"appended": False, "duplicate": False, "error": str(exc)}


def wire_operator_to_ledger(operator: Any, ledger: Optional["EnergyLedger"] = None,
                            backfill: bool = True) -> dict:
    """Wire an OperatorDaemon's completed-job emit stream into the hash-chained ledger.

    This is THE wiring the demo needs: every completed JobRecord the operator emits is
    minted into a signed JouleCharge receipt and appended to the chain. It:

      1. Subscribes ``record_job`` so all FUTURE completed jobs mint a receipt.
      2. If ``backfill`` and the operator is ALREADY running (the singleton on the box
         started before this wiring), replays the jobs the operator is holding in its
         in-memory recent-records buffer so the ledger shows receipts IMMEDIATELY rather
         than only from the next job. The ledger's idempotency (same receipt digest never
         double-appends) makes replay safe even if those jobs also arrive via the live
         subscription — no double-charge, no double-receipt.

    Honest about backfill limits: the operator persists only AGGREGATE counts across a
    restart (not per-job records), so backfill can only replay jobs still in the live
    in-memory buffer of a running daemon. Jobs from a PRIOR process are gone — we never
    fabricate a per-job receipt for an aggregate we cannot itemize. New jobs always mint.

    Idempotent wiring: calling this twice does not register ``record_job`` twice (the
    operator's subscriber list would otherwise grow), guarded by a sentinel attribute.
    """
    led = ledger if ledger is not None else get_ledger()
    result = {"subscribed": False, "backfilled": 0, "backfill_duplicates": 0,
              "already_wired": False}

    def _append(job_dict: dict) -> None:
        # Subscriber callback: mint a receipt for each completed job onto THIS ledger.
        # Must never raise — the operator's emit loop swallows subscriber exceptions, so
        # a raise would silently drop the job (the 0-receipts bug). Bind to `led` so the
        # live hook and the backfill target the same chain (the singleton in production).
        try:
            led.append_job(JobRecord.from_dict(job_dict))
        except Exception:  # noqa: BLE001 — a bad record never breaks the emit loop
            pass

    # Idempotent subscribe: don't stack the callback twice on repeated wiring.
    if getattr(operator, "_ledger_wired", False):
        result["already_wired"] = True
    else:
        operator.subscribe(_append)
        try:
            operator._ledger_wired = True  # sentinel; harmless if it can't be set
        except Exception:  # noqa: BLE001
            pass
        result["subscribed"] = True

    if backfill:
        # The operator keeps a rolling tail of recent completed JobRecord dicts. Replay
        # them through the ledger; idempotency dedupes anything the live hook also caught.
        recent: list = []
        try:
            recent = list(getattr(operator, "_last_records", []) or [])
        except Exception:  # noqa: BLE001
            recent = []
        for job_dict in recent:
            try:
                out = led.append_job(JobRecord.from_dict(job_dict))
            except Exception:  # noqa: BLE001 — a bad historical record never breaks wiring
                continue
            if out.get("appended"):
                result["backfilled"] += 1
            elif out.get("duplicate"):
                result["backfill_duplicates"] += 1

    return result


# ---------------------------------------------------------------------------
# HTTP handlers + registration (dual-register via add_api_route, matching
# szl_energy_provenance.register()). Registered BEFORE the SPA catch-all.
# ---------------------------------------------------------------------------
def handle_ledger(request: Optional[_Request] = None) -> dict:
    # Preserve the small offline contract while bounding every HTTP response.
    try:
        ledger = observe_ledger()
    except LedgerObservationUnavailable as exc:
        return _unavailable_observation(str(exc))
    if request is None:
        return ledger.summary()
    params = request.query_params
    try:
        limit = int(params.get("limit", DEFAULT_LEDGER_PAGE_LIMIT))
    except (TypeError, ValueError):
        limit = DEFAULT_LEDGER_PAGE_LIMIT
    raw_before = params.get("before_seq")
    try:
        before_seq = None if raw_before in (None, "") else int(raw_before)
    except (TypeError, ValueError):
        before_seq = None
    return ledger.summary(limit=limit, before_seq=before_seq)


def handle_receipt(idem: str) -> dict:
    try:
        e = observe_ledger().get_by_idem(idem)
    except LedgerObservationUnavailable as exc:
        return {**_unavailable_observation(str(exc)), "idempotency_key": idem}
    if e is None:
        return {"ok": False, "error": "no receipt for idempotency_key", "idempotency_key": idem}
    receipt = e.get("receipt", {})
    recomputed = sha256_canon(receipt.get("decision", {}))
    public = _public_entry(e)
    return {
        "ok": True,
        "idempotency_key": idem,
        "entry": public,
        "rehash": {
            "scope": "STORED_DECISION",
            "public_decision_available": "decision" in public["receipt"],
            "recomputed_payload_digest": recomputed,
            "stored_payload_digest": receipt.get("payload_digest"),
            "matches": recomputed == receipt.get("payload_digest"),
        },
        "doctrine": DOCTRINE_NOTE,
    }


def register(app, ns: str = "a11oy"):
    """Mount the ledger read endpoints under /api/<ns>/v1/energy/* (and a short alias).

    Dual-register: prefer FastAPI's add_api_route (so routes resolve BEFORE the SPA
    catch-all, matching the other szl_* modules); fall back to a Starlette Route append
    for a bare Starlette app. Returns the list of mounted paths."""
    from starlette.responses import JSONResponse

    base = f"/api/{ns}/v1/energy"

    # Annotated with the module-scope Request so FastAPI injects it (not a 422 query param).
    def _h_ledger(request: _Request):
        return JSONResponse(handle_ledger(request))

    def _h_receipt(request: _Request):
        idem = request.path_params.get("idem", "")
        return JSONResponse(handle_receipt(idem))

    handlers = [
        (f"{base}/ledger", _h_ledger),
        (f"{base}/ledger/summary", _h_ledger),
        (f"{base}/receipt/{{idem}}", _h_receipt),
        ("/energy/receipt/{idem}", _h_receipt),   # short alias per spec
    ]

    add_api_route = getattr(app, "add_api_route", None)
    mounted = []
    for path, fn in handlers:
        try:
            if callable(add_api_route):
                app.add_api_route(path, fn, methods=["GET"])
            else:
                from starlette.routing import Route
                app.router.routes.append(Route(path, fn))
            mounted.append(path)
        except Exception:
            continue
    return mounted


# ---------------------------------------------------------------------------
# Self-test — no server. Builds a chain, verifies, tampers, checks the gates.
# ---------------------------------------------------------------------------
def _selftest() -> dict:
    import tempfile

    out: dict = {}
    now = 1_000_000.0
    fresh_ts = datetime.fromtimestamp(now - 5.0, tz=timezone.utc).isoformat()
    stale_ts = datetime.fromtimestamp(now - 120.0, tz=timezone.utc).isoformat()

    tmp = tempfile.mktemp(suffix=".jsonl")
    led = EnergyLedger(path=tmp, price_per_kwh_cents=45)

    # (1) A fresh MEASURED claim still lacks exclusive-job attribution.
    r1 = led.append_job(JobRecord(
        node="betterwithage", joules_measured=78369.586, joules_label="measured",
        tokens=512, wall_s=8.0, ts=fresh_ts, model="qwen2.5-coder:7b",
        nvml_age_s=12.0, grid_price_eur_mwh=-2.90), now=now)
    assert r1["appended"] and not r1["entry"]["billable"], r1
    assert r1["entry"]["charge"]["status"] == "blocked", r1["entry"]["charge"]
    assert r1["entry"]["reason"] == "ATTRIBUTION_UNVERIFIED"
    out["unattributed_measured_claim_blocked"] = True

    # (2) receipt re-hashes to its digest.
    rec = r1["entry"]["receipt"]
    assert sha256_canon(rec["decision"]) == rec["payload_digest"]
    out["receipt_rehashes"] = True

    # (3) a SAMPLE job -> refused from billing (recorded, charge blocked).
    r2 = led.append_job(JobRecord(
        node="chaski", joules_measured=5000.0, joules_label="sample",
        tokens=128, wall_s=2.0, ts=fresh_ts, model="mistral",
        nvml_age_s=3.0), now=now)
    assert r2["appended"] and not r2["entry"]["billable"], r2
    assert r2["entry"]["charge"]["status"] == "blocked", r2["entry"]["charge"]
    out["sample_blocked"] = True

    # (4) an ESTIMATE job -> refused.
    r3 = led.append_job(JobRecord(
        node="chaski", joules_measured=4000.0, joules_label="estimate",
        tokens=64, wall_s=1.0, ts=fresh_ts, model="deepseek-r1:14b",
        nvml_age_s=3.0), now=now)
    assert not r3["entry"]["billable"] and r3["entry"]["charge"]["status"] == "blocked"
    out["estimate_blocked"] = True

    # (5) a STALE MEASURED job (>30s) -> refused.
    r4 = led.append_job(JobRecord(
        node="betterwithage", joules_measured=9000.0, joules_label="measured",
        tokens=256, wall_s=4.0, ts=stale_ts, model="llama3.1:8b",
        nvml_age_s=None), now=now)  # derived age ~120s -> stale
    assert not r4["entry"]["billable"], r4
    assert r4["entry"]["reason"] == "ATTRIBUTION_UNVERIFIED"
    out["stale_blocked"] = True

    # (6) chain verifies end-to-end.
    v0 = led.verify()
    assert v0["ok"] and v0["length"] == 4 and v0["first_break"] is None, v0
    assert led.entries()[0]["prev_digest"] == GENESIS_PREV
    out["chain_verifies"] = True

    # (7) idempotency: replaying job #1 does NOT double-append.
    r1b = led.append_job(JobRecord(
        node="betterwithage", joules_measured=78369.586, joules_label="measured",
        tokens=512, wall_s=8.0, ts=fresh_ts, model="qwen2.5-coder:7b",
        nvml_age_s=12.0, grid_price_eur_mwh=-2.90), now=now)
    assert not r1b["appended"] and r1b["duplicate"], r1b
    assert led.verify()["length"] == 4
    out["idempotent_no_double_append"] = True

    # (8) TAMPER one entry -> chain breaks (receipt mutated).
    original_amount = led._entries[0]["receipt"]["decision"]["amount_cents"]
    led._entries[0]["receipt"]["decision"]["amount_cents"] = 999999
    vt = led.verify()
    assert vt["ok"] is False and vt["first_break"]["index"] == 0, vt
    out["tamper_breaks_chain"] = True
    # restore so totals check below is clean
    led._entries[0]["receipt"]["decision"]["amount_cents"] = original_amount

    # (9) All current receipts are blocked; legacy history is separate.
    t = led.totals()
    assert t["jobs"] == 4 and t["dry_run_count"] == 0 and t["blocked_count"] == 4, t
    assert t["joules_measured_billable"] is None and t["kwh_total"] is None, t
    assert t["historical_reported_charged_cents"] == 0, t
    out["totals_correct"] = True

    # (10) persistence: a fresh ledger reading the same file reloads the chain + idem set.
    led2 = EnergyLedger(path=tmp, price_per_kwh_cents=45)
    assert led2.verify()["length"] == 4, led2.verify()
    r1c = led2.append_job(JobRecord(
        node="betterwithage", joules_measured=78369.586, joules_label="measured",
        tokens=512, wall_s=8.0, ts=fresh_ts, model="qwen2.5-coder:7b",
        nvml_age_s=12.0, grid_price_eur_mwh=-2.90), now=now)
    assert not r1c["appended"] and r1c["duplicate"], "idempotency must survive restart"
    out["persists_across_restart"] = True

    try:
        os.remove(tmp)
    except OSError:
        pass

    out["doctrine"] = DOCTRINE_NOTE
    out["ok"] = all(v is True for k, v in out.items() if isinstance(v, bool))
    return out


if __name__ == "__main__":
    print(json.dumps(_selftest(), indent=2))
