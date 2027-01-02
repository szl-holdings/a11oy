# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
# Doctrine v11 — the press-play ENERGY OPERATOR daemon (Dev 1, backend).
"""
szl_energy_operator.py — PRESS PLAY. The operational loop.

On START this daemon dispatches a CONTINUOUS stream of REAL inference jobs to the
reachable Ollama GPU nodes (rtx-betterwithage, chaski) — small honest workloads
(short token-generation prompts and/or embeddings) so the rig genuinely computes
and burns energy. Per job it records start/end wall-time and reads direct NVML
counter samples from the existing exporter before and after the job. This yields
a MEASURED bounded GPU-host window, not exclusive energy attributable to that job.

Honesty (Doctrine v11 — NEVER violate):
  - A bounded-window joule is MEASURED only from fresh direct NVML counter deltas
    on the same GPU UUID and continuity epoch, bracketing the actual job interval.
  - The job's energy is SAMPLE and nonbillable without separately proven exclusive
    process/job attribution, even when the enclosing physical window was measured.
  - If a GPU node is unreachable, we SKIP it and mark it DEGRADED in status —
    we NEVER fabricate a job or a joule for a node that didn't compute.
  - Sandbox / no-GPU: a faithful local STUB of the Ollama API does REAL CPU work
    (so wall-time + jobs_done are honest) but its energy is ALWAYS labeled SAMPLE
    and never billable. Stub mode is announced loudly in every status payload.
  - start() refuses with reason "no_lung_reachable" unless a configured GPU node
    answers a real liveness probe; it never presses play on the stub alone.

Interface other devs build against (STABLE — Dev2 receipts / Dev3 projection /
Dev4 dashboard consume this):

  JobRecord = {
      "node":            str,    # which node computed it (or "<node>-stub")
      "model":           str,    # model tag used
      "kind":            str,    # "generate" | "embed"
      "tokens":          int,    # MEASURED tokens produced/consumed
      "wall_s":          float,  # MEASURED wall-clock seconds for the job
      "joules_measured": float|None,  # MEASURED joules iff joules_label=="MEASURED", else None
      "joules_label":    str,    # "MEASURED" | "SAMPLE"  (billing.py-compatible upper-case)
      "joules_evidence": dict,   # self-verifying exporter evidence (empty unless MEASURED)
      "window_joules_measured": float|None,  # physical bounded host window only
      "joules_scope": "BOUNDED_METER_WINDOW"|None,
      "ts":              str,    # ISO-8601 UTC completion time
      "seq":             int,    # monotonic job sequence number (ledger order)
  }

  on_job(JobRecord) callback — register via OperatorDaemon.subscribe(cb) so Dev2
  can record a nonbillable receipt per completed job in real time.

Endpoints (dual-registered under /api/{ns}/v1/energy/operator/* AND /v1/energy/operator/*):
  POST /energy/operator/start    — press play (idempotent; returns running state)
  POST /energy/operator/stop     — graceful stop (idempotent); holds the loop off until
                                   the next explicit start or a process restart, so the
                                   autostart retry never overrides an operator's stop
  GET  /energy/operator/status   — running?, jobs_done, joules_measured_total,
                                    tokens_total, nodes computing, uptime, degraded nodes

Graceful start/stop via a threading stop-flag + optional SIGINT/SIGTERM handler.
Backpressure: a per-node in-flight cap + inter-job sleep so we never overwhelm a node.
State persists to a JSON ledger so a restart RESUMES the cumulative counts. The
verified-window counts that gate operational readiness are process-local and restart at
zero; readiness is re-established by fresh counter samples after every restart.

Pure stdlib + httpx (already a repo dep) + FastAPI. No Node, no CDN.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import signal
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

# Module-level import so string annotations (PEP 563 `from __future__ import
# annotations`) on the operator route handlers resolve against module globals;
# FastAPI reads `request: Request` from here, otherwise it 422s `request` as a query param.
try:
    from fastapi import Request as Request  # noqa: F401
except Exception:  # pragma: no cover — fastapi always present at serve time
    Request = Any  # type: ignore

try:
    import szl_joules_truth as _J
except Exception:  # pragma: no cover — packaged import fallback
    from . import szl_joules_truth as _J  # type: ignore

# OMEN endpoint SINGLE SOURCE OF TRUTH: read the hardened fabric pool's OMEN address
# (szl_backend_hardening.OMEN_FABRIC_ENDPOINT) so the energy loop's OMEN default cannot
# silently diverge from /compute-pool-hardened. Without this, the energy loop defaulted
# to the bare hostname http://omen-betterwithage:11434 (which won't resolve on the box)
# while the hardened pool used the correct tailnet IP — so OMEN could never breathe.
# Honest: this fixes only the ADDRESS the probe targets; a real probe still decides up.
try:
    from szl_backend_hardening import OMEN_FABRIC_ENDPOINT as _OMEN_HARDENED_ENDPOINT
except Exception:  # pragma: no cover — packaged import fallback
    try:
        from .szl_backend_hardening import OMEN_FABRIC_ENDPOINT as _OMEN_HARDENED_ENDPOINT  # type: ignore
    except Exception:
        # Last-resort honest default if the hardened module is unavailable: the same
        # tailnet IP the hardened pool ships. Kept identical so behavior never diverges.
        _OMEN_HARDENED_ENDPOINT = "http://100.70.130.45:11434"

# ---------------------------------------------------------------------------
# Doctrine constants.
# ---------------------------------------------------------------------------
DOCTRINE = "v11"
_BLACKWELL = "blackwell-primary"
# Legacy freshness window used by the shared joules-truth helper. This operator
# applies a stricter per-GPU gate and never promotes host-window energy to billable
# job energy without separately proven attribution.
MAX_NVML_AGE_S = 30.0
MAX_EXPORTER_SAMPLE_AGE_S = 12.0
# billing.py uses upper-case labels; szl_joules_truth uses lower-case. We map at the
# boundary so JobRecord.joules_label is billing-compatible and self-consistent.
LABEL_MEASURED = "MEASURED"
LABEL_SAMPLE = "SAMPLE"

# ---------------------------------------------------------------------------
# Useful-work + energy-harness env knobs (all honest, all gentle defaults).
# Useful work changes WHAT the embed job computes (a REAL un-embedded corpus
# chunk that gets written into the live RAG dense index) — it NEVER changes HOW
# bounded host-window joules are measured; job-level energy stays SAMPLE.
# ---------------------------------------------------------------------------
# Master switch for useful-work embedding (default ON). Off => the old canned
# _EMBED_TEXTS behavior (still real inference, just throwaway content).
USEFUL_WORK_ENV = "A11OY_ENERGY_USEFUL_WORK"
# Grid price (EUR/MWh) at/above which the loop THROTTLES batch work to protect cost.
PRICE_EXPENSIVE_ENV = "A11OY_ENERGY_PRICE_EXPENSIVE_EUR_MWH"
_PRICE_EXPENSIVE_DEFAULT = 120.0
# Extra corpus-embed jobs per reachable node when SOAKING (draining backlog).
SOAK_BATCH_ENV = "A11OY_ENERGY_SOAK_BATCH"
_SOAK_BATCH_DEFAULT = 3
_SOAK_BATCH_CAP = 16  # gentle hard cap so a soak never overwhelms a node
# Inter-sweep sleep multiplier when THROTTLING (loop genuinely backs off).
THROTTLE_SLEEP_MULT_ENV = "A11OY_ENERGY_THROTTLE_SLEEP_MULT"
_THROTTLE_SLEEP_MULT_DEFAULT = 4.0
# Forced posture override for demos/tests (soak|baseline|throttle). Empty => live.
FORCE_POSTURE_ENV = "A11OY_ENERGY_FORCE_POSTURE"
# Governed-compute switch (default ON). When ON, each completed REAL GPU job is run
# through the EXISTING governed turn (a11oy_vertical_feeds.governed_turn: Λ aggregator
# + locked formulas + deny-by-default gates, sealing a Khipu/DSSE receipt into the Lake)
# and the honest result is attached to the JobRecord as ADDITIVE governance metadata.
# This NEVER touches how joules are MEASURED. Off => the prior byte-identical job path.
GOVERN_COMPUTE_ENV = "A11OY_GOVERN_COMPUTE"
# Governance vertical/organ the GPU jobs are sealed under (its own Lake DAG).
GOVERN_VERTICAL = "sovereign-compute"
# The harvest posture feed (a11oy_harvest_endpoints.handle_posture) can hit live
# external energy feeds, so it is refreshed at most once per this TTL — NEVER on
# every sweep. Keeps the hot loop gentle (a fast inter-job interval must not turn
# into a per-sweep network call). The cheap in-process grid-price posture is still
# recomputed every sweep. Override for tests.
POSTURE_TTL_ENV = "A11OY_ENERGY_POSTURE_TTL_S"
_POSTURE_TTL_DEFAULT = 60.0

WORK_MODE_SOAK = "soak"
WORK_MODE_BASELINE = "baseline"
WORK_MODE_THROTTLE = "throttle"


def _useful_work_enabled() -> bool:
    return (os.environ.get(USEFUL_WORK_ENV, "1").strip().lower()
            not in ("0", "false", "no", "off", ""))


def _govern_enabled() -> bool:
    """True unless A11OY_GOVERN_COMPUTE is explicitly falsey. Default ON."""
    return (os.environ.get(GOVERN_COMPUTE_ENV, "1").strip().lower()
            not in ("0", "false", "no", "off", ""))


def _ungoverned(reason: str) -> dict:
    """Honest ungoverned governance record — STABLE schema, NO fabricated Λ/receipt."""
    return {
        "governed": False,
        "lambda_score": None,
        "lambda_pass": None,
        "decision": None,
        "receipt_id": None,
        "dsse_keyid": None,
        "dsse_signed": False,
        "doctrine_lambda": None,
        "vertical": GOVERN_VERTICAL,
        "reason": reason,
    }


def _govern_turn(kind: str, text: str, model: str,
                 node_name: str) -> dict:
    """Run a COMPLETED GPU job through the EXISTING governed turn as ADDITIVE metadata.

    This is the governed-compute boundary: it imports + calls the real
    `a11oy_vertical_feeds.governed_turn` (which scores the turn through the Λ aggregator
    + locked formulas + deny-by-default gates, then seals a Khipu receipt into the Lake
    and signs a DSSE envelope) and distils the honest result.

    Doctrine v11 — NEVER fabricate: any failure (disabled / module absent / call error /
    receipt not sealed) returns an honest ungoverned record (governed=False, lambda_score
    None, receipt_id None) with a reason. A job that could not be governed says so; it is
    never faked as governed. The return schema is STABLE (same keys whether governed or
    not). This function does NOT touch energy measurement and never raises."""
    if not _govern_enabled():
        return _ungoverned(f"disabled ({GOVERN_COMPUTE_ENV}=0)")
    try:
        import a11oy_vertical_feeds as _VF  # type: ignore
    except Exception as e:  # noqa: BLE001 — governance optional; absence stays honest
        return _ungoverned(f"governance modules unavailable: {type(e).__name__}")
    try:
        res = _VF.governed_turn(
            vertical=GOVERN_VERTICAL,
            text=text or "",
            action_kind=f"gpu-{kind}",
            context={"task": "energy-operator", "model": model, "node": node_name},
        )
    except Exception as e:  # noqa: BLE001 — never let governance break the job path
        return _ungoverned(f"governed_turn failed: {type(e).__name__}")
    if not isinstance(res, dict):
        return _ungoverned("governed_turn returned non-dict")
    lam = res.get("lambda")
    receipt = res.get("receipt") if isinstance(res.get("receipt"), dict) else {}
    if node_name == _BLACKWELL and receipt.get("chain_verified") is not True:
        return _ungoverned("no verified chain receipt")
    receipt_id = receipt.get("digest")
    dsse = res.get("dsse") if isinstance(res.get("dsse"), dict) else {}
    keyid = None
    sigs = dsse.get("signatures")
    if isinstance(sigs, list) and sigs and isinstance(sigs[0], dict):
        keyid = sigs[0].get("keyid")
    doctrine = res.get("doctrine") if isinstance(res.get("doctrine"), dict) else {}
    # Fully governed ONLY when a real Λ score AND a real sealed receipt id are present.
    fully = (isinstance(lam, (int, float)) and bool(receipt_id))
    out = {
        "governed": fully,
        "lambda_score": lam if isinstance(lam, (int, float)) else None,
        "lambda_pass": res.get("lambda_pass"),
        "decision": res.get("decision"),
        "receipt_id": receipt_id,
        "dsse_keyid": keyid,
        "dsse_signed": bool(dsse.get("signed")),
        "doctrine_lambda": doctrine.get("lambda"),
        "vertical": res.get("vertical"),
    }
    if not fully:
        out["reason"] = ("Λ scored but receipt not sealed"
                         if isinstance(lam, (int, float))
                         else "governed_turn returned no Λ score")
    return out


def _governed_compute_summary(recent_records: list[dict]) -> dict:
    """HONEST, observable governed-compute block for status(). Derived from the rolling
    tail of recent JobRecords (no fabricated aggregate). Reports whether governance is
    enabled, how many of the recent jobs were FULLY governed (real Λ + sealed receipt),
    and the most recent governance result (Λ score, receipt id, dsse keyid) so a reader
    can see a GPU job was a governed turn — or honestly was not."""
    gov_records = [r for r in recent_records
                   if isinstance(r, dict) and isinstance(r.get("governance"), dict)]
    fully = [g for g in gov_records if g["governance"].get("governed")]
    last = gov_records[-1]["governance"] if gov_records else None
    return {
        "enabled": _govern_enabled(),
        "vertical": GOVERN_VERTICAL,
        "recent_window": len(recent_records),
        "recent_governed": len(fully),
        "recent_attempted": len(gov_records),
        "last": last,
        "note": (
            "Each completed GPU job is ADDITIONALLY run through the EXISTING governed "
            "turn (a11oy_vertical_feeds.governed_turn: Λ aggregator + locked formulas + "
            "deny-by-default gates, sealing a Khipu/DSSE receipt into the Lake). Λ is "
            "Conjecture 1 — never a theorem. A job that could not be governed is honestly "
            "labeled governed=False with NO fabricated Λ score or receipt. Governance is "
            "metadata only; it NEVER changes how joules are MEASURED."
        ),
    }


def _price_expensive_threshold() -> float:
    try:
        return float(os.environ.get(PRICE_EXPENSIVE_ENV, _PRICE_EXPENSIVE_DEFAULT))
    except Exception:  # noqa: BLE001
        return _PRICE_EXPENSIVE_DEFAULT


def _soak_batch_size() -> int:
    try:
        n = int(os.environ.get(SOAK_BATCH_ENV, _SOAK_BATCH_DEFAULT))
    except Exception:  # noqa: BLE001
        n = _SOAK_BATCH_DEFAULT
    return max(0, min(_SOAK_BATCH_CAP, n))


def _throttle_sleep_mult() -> float:
    try:
        return max(1.0, float(os.environ.get(THROTTLE_SLEEP_MULT_ENV,
                                             _THROTTLE_SLEEP_MULT_DEFAULT)))
    except Exception:  # noqa: BLE001
        return _THROTTLE_SLEEP_MULT_DEFAULT


def _posture_ttl_s() -> float:
    try:
        return max(0.0, float(os.environ.get(POSTURE_TTL_ENV, _POSTURE_TTL_DEFAULT)))
    except Exception:  # noqa: BLE001
        return _POSTURE_TTL_DEFAULT


def _import_org_rag():
    """Best-effort import of the live RAG module (a11oy_org_rag), or None. Never
    raises — when RAG is unavailable the loop honestly falls back to canned text."""
    try:
        import a11oy_org_rag as _rag  # type: ignore
        return _rag
    except Exception:  # noqa: BLE001
        try:
            from . import a11oy_org_rag as _rag  # type: ignore
            return _rag
        except Exception:  # noqa: BLE001
            return None

# The EXISTING exporter path: the betterwithage NVML joule-meter that
# szl_energy_sovereign._metrics_panel() already reads (engines→gpus→{power_w,joules,live},
# totals→{joules}). We reuse the SAME URL so the operator meters off the same source.
_JOULE_METER_URL = os.environ.get("A11OY_JOULE_METER_URL", "http://100.96.129.45:9471/")

# ---------------------------------------------------------------------------
# EGRESS SCRUB (Doctrine v11 — same class as szl_energy_sovereign._JOULE_METER_PUBLIC
# / the compute-pool egress scrub). The operator probes the real tailnet joule-meter
# and the real GPU nodes INTERNALLY (constants above are UNCHANGED — the box still
# connects to the exact same addresses), but the SERVED status() JSON renders on a
# public HF Space, so a private IP (100.x), a private :port (:9471/:11434), or a raw
# tailnet hostname (betterwithage / rtx-betterwithage / omen-betterwithage / chaski)
# MUST NEVER appear in it. We surface honest, non-revealing PUBLIC DISPLAY labels
# instead — no fact (running flag, joules, jobs, node count, MEASURED labels) changes,
# only the addressing/hostnames are replaced with a friendly public descriptor.
# ---------------------------------------------------------------------------
_JOULE_METER_PUBLIC = "on-box sovereign-GPU joule-meter exporter (private tailnet)"

# Stable public display name per internal node identity. Honestly public, non-revealing:
# the operator's REAL node names are private tailnet hostnames, so the served view uses a
# friendly label that tells the truth about ROLE without leaking the host:port.
_NODE_PUBLIC_NAMES = {
    "rtx-betterwithage": "Sovereign GPU 1",
    "betterwithage": "Sovereign GPU 1",
    "omen-betterwithage": "Sovereign GPU 2 (always-on anchor)",
    "omen": "Sovereign GPU 2 (always-on anchor)",
    "chaski": "Sovereign GPU 3 (tailnet)",
    _BLACKWELL: "Sovereign GPU 4",
    "local-stub": "local-stub (no GPU)",
}


def _public_node(name: Optional[str]) -> Optional[str]:
    """Map an internal node/exporter identity to its honest PUBLIC display name.

    Known nodes get a curated friendly label. An unknown name is returned only when it
    carries NO private token; otherwise it collapses to a generic non-revealing label so
    a raw tailnet host:port can never reach egress. Never raises."""
    if name is None:
        return None
    s = str(name)
    if s in _NODE_PUBLIC_NAMES:
        return _NODE_PUBLIC_NAMES[s]
    low = s.lower()
    # Honest stub suffix is preserved (it is public and meaningful).
    if low.endswith("-stub"):
        return "local-stub (no GPU)"
    for tok in ("betterwithage", "chaski", "omen", "100.", ":11434", ":9471", "rtx-"):
        if tok in low:
            return "sovereign-gpu (private mesh)"
    return s


def _public_evidence(evidence: Any) -> Any:
    """Scrub a joules_evidence dict's exporter_node before egress (keeps every number)."""
    if not isinstance(evidence, dict):
        return evidence
    if "exporter_node" in evidence:
        ev = dict(evidence)
        ev["exporter_node"] = _public_node(ev.get("exporter_node"))
        return ev
    return evidence


def _public_job(job: Any) -> Any:
    """Scrub a served recent-job dict: public node name + scrubbed evidence (numbers
    intact). Internal JobRecords/ledger wire are UNCHANGED — this is egress-only."""
    if not isinstance(job, dict):
        return job
    j = dict(job)
    if j.get("node") == _BLACKWELL:
        j["model"] = "private chat model"
        j.pop("window_evidence", None)  # UUID and epoch stay on the internal wire.
    if "node" in j:
        j["node"] = _public_node(j.get("node"))
    if "joules_evidence" in j:
        j["joules_evidence"] = _public_evidence(j.get("joules_evidence"))
    return j

# Ledger / state file. Survives restart so cumulative counts resume. Override for tests.
_DEFAULT_STATE_PATH = os.environ.get(
    "A11OY_OPERATOR_STATE", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "artifacts", "energy_operator_ledger.json"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Node configuration — the reachable Ollama GPU nodes (GROUND TRUTH 2026-06-14).
# rtx-betterwithage is the sovereign box (A11OY_MODEL_BASE_URL); chaski is the
# tailnet box. Each node is an OpenAI-compatible Ollama endpoint — same serving
# path a11oy_code_orchestrator._call_model uses (POST {base}/chat/completions),
# plus Ollama's native /api/embeddings for the embed workload.
# ---------------------------------------------------------------------------
@dataclass
class NodeCfg:
    name: str
    base_url: str          # OpenAI-compatible base, e.g. http://host:11434/v1
    gen_model: str         # small token-generation model tag
    embed_model: str       # embeddings model tag
    exporter_node: str     # label this node reports in the joule-meter engines list
    standby: bool = False   # configured but intentionally not started: unreachable => "standby", not DEGRADED
    require_catalog: bool = False  # gateways that advertise their available models


_BLACKWELL_PROMPT = "Reply with the single word READY."


def _blackwell_only() -> bool:
    # A typo must never route work back to the default Ollama nodes.
    return os.environ.get("A11OY_ENERGY_BLACKWELL_ONLY", "0") != "0"


def _strict_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous response")
    return result


def _invalid_number(_value):
    raise ValueError("non-finite response")


def _valid_blackwell_model(model: str) -> bool:
    return isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", model) is not None


def _blackwell_config() -> dict[str, str]:
    """Snapshot only the six local settings needed to construct a node."""
    return {key: os.getenv(key, "") for key in (
        "A11OY_ENERGY_BLACKWELL_ONLY", "A11OY_BLACKWELL_MODEL_ID",
        "A11OY_BLACKWELL_MODEL_SHA256", "A11OY_BLACKWELL_GPU_UUID",
        "A11OY_BLACKWELL_FORWARD_PORT", "A11OY_BLACKWELL_METER_FORWARD_PORT",
    )}


def _blackwell_config_errors(env: dict[str, str]) -> tuple[str, ...]:
    """Return fixed local validation codes without reporting the supplied values."""
    from szl_backend_hardening import valid_blackwell_forward

    errors = []
    if env.get("A11OY_ENERGY_BLACKWELL_ONLY") != "1":
        errors.append("MODE_DISABLED")
    if not _valid_blackwell_model(env.get("A11OY_BLACKWELL_MODEL_ID", "")):
        errors.append("MODEL_ID_INVALID")
    if not re.fullmatch(r"[0-9a-f]{64}", env.get("A11OY_BLACKWELL_MODEL_SHA256", "")):
        errors.append("DIGEST_INVALID")
    if not re.fullmatch(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
                        env.get("A11OY_BLACKWELL_GPU_UUID", "")):
        errors.append("GPU_UUID_INVALID")
    model_port = env.get("A11OY_BLACKWELL_FORWARD_PORT", "")
    meter_port = env.get("A11OY_BLACKWELL_METER_FORWARD_PORT", "")
    model_valid = valid_blackwell_forward(model_port)
    meter_valid = valid_blackwell_forward(meter_port)
    if not model_valid:
        errors.append("MODEL_PORT_INVALID")
    if not meter_valid:
        errors.append("METER_PORT_INVALID")
    if model_valid and meter_valid and model_port == meter_port:
        errors.append("PORTS_NOT_DISTINCT")
    return tuple(errors)


def _blackwell_route_check(model: str) -> str:
    """Compare a configuration with the restricted catalog. No dispatch or inventory read."""
    if not _valid_blackwell_model(model):
        return "MODEL_ID_INVALID"
    try:
        from szl_governance_gateway import route

        selection = route(_BLACKWELL_PROMPT, classification="RESTRICTED",
                          min_tier="T1", task="energy-operator")
        chosen = selection["chosen"]
        if (selection["airgap_required"] is not True or selection["sensitivity"]["class"] != "RESTRICTED"
                or not isinstance(chosen, dict) or chosen.get("zone") != "AIRGAP"
                or not _valid_blackwell_model(chosen.get("id"))):
            return "PRIVATE_ROUTE_UNAVAILABLE"
        return "ROUTE_MATCH_ONLY" if chosen["id"] == model else "ROUTE_MODEL_MISMATCH"
    except Exception:
        return "PRIVATE_ROUTE_UNAVAILABLE"


def _blackwell_route_snapshot() -> dict:
    """Expose only the comparison result and time, never identifiers or provider data."""
    model = os.getenv("A11OY_BLACKWELL_MODEL_ID", "")
    code = _blackwell_route_check(model) if model else "MODEL_ID_MISSING"
    if os.getenv("A11OY_BLACKWELL_MODEL_ID", "") != model:
        code = "PRIVATE_ROUTE_UNAVAILABLE"
    return {"schema": "szl.blackwell-route/v1", "checked_at": _now_iso(), "result": code}


def _forward_json(port: int, path: str, *, body=None, timeout=4.0) -> dict:
    """Dedicated operator-managed loopback forwards. No proxy, redirects or GPU token."""
    headers = {"Accept": "application/json"}
    if path == "/":
        from szl_meter_access import meter_request_headers
        headers.update(meter_request_headers(f"http://127.0.0.1:{port}/"))
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET" if body is None else "POST", path, body, headers)
        with conn.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise ValueError("unexpected response")
            raw = response.read(65537)
            if len(raw) > 65536 or response.length:
                raise ValueError("oversize or incomplete response")
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_fields,
                         parse_constant=_invalid_number)
        if not isinstance(doc, dict) or "error" in doc:
            raise ValueError("invalid response")
        return doc
    finally:
        conn.close()


def _blackwell_counter_continuous(previous, current) -> bool:
    """Compare consecutive validated (GPU, epoch, timestamp, joules) readings."""
    return (previous[:2] == current[:2] and current[2] >= previous[2]
            and current[3] >= previous[3]
            and (current[2] != previous[2] or current[3] == previous[3]))


class _BlackwellBindingChanged(ValueError):
    """The worker no longer matches its validated local settings."""


@dataclass(frozen=True)
class _Blackwell:
    model_port: int
    meter_port: int
    model: str
    uuid: str
    model_sha256: str = field(repr=False)
    name = exporter_node = _BLACKWELL

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.model_port}/v1"

    @classmethod
    def configured(cls):
        env = _blackwell_config()
        # Inventory confirms an advertised ID only. The host operator independently
        # verifies the configured artifact digest and the two SSH destinations.
        if _blackwell_config_errors(env):
            return None
        return cls(int(env["A11OY_BLACKWELL_FORWARD_PORT"]),
                   int(env["A11OY_BLACKWELL_METER_FORWARD_PORT"]),
                   env["A11OY_BLACKWELL_MODEL_ID"], env["A11OY_BLACKWELL_GPU_UUID"],
                   env["A11OY_BLACKWELL_MODEL_SHA256"])

    def is_current(self) -> bool:
        # Never adopt new settings in an existing worker, even if individually valid.
        return self == type(self).configured()

    def require_current(self) -> None:
        if not self.is_current():
            raise _BlackwellBindingChanged

    def sample(self, timeout=4.0):
        meter = _forward_json(self.meter_port, "/", timeout=timeout)
        engines = meter.get("engines")
        if (not isinstance(engines, list) or len(engines) != 1 or
                not isinstance(engines[0], dict) or engines[0].get("engine") != self.name):
            raise ValueError("unexpected engine")
        sample = _exporter_sample_for_node(meter, self.name)
        if not sample or sample["gpu_uuids"] != (self.uuid,):
            raise ValueError("invalid GPU sample")
        return sample

    def check_inventory(self):
        from szl_backend_hardening import blackwell_inventory_matches

        if not blackwell_inventory_matches(_forward_json(self.model_port, "/v1/models"), self.model):
            raise ValueError("inventory mismatch")

    def probe(self):
        self.require_current()
        self.check_inventory()
        self.require_current()
        return self.sample()

    def approved(self) -> bool:
        """Evaluate this private action without emitting a completion receipt."""
        if not _govern_enabled():
            return False
        try:
            import a11oy_constitution as constitution
            from a11oy_vertical_feeds import governed_turn
            from szl_codename_gate import scan_text
            from szl_colang_policy import get_policy
            from szl_lambda_tripwire import run_gate_check

            context = {"task": "energy-operator", "node": self.name, "model": self.model}
            action = {**context, "action": "gpu-generate", "text": _BLACKWELL_PROMPT}
            if scan_text(json.dumps(action, sort_keys=True)) != []:
                return False
            turn = governed_turn(GOVERN_VERTICAL, _BLACKWELL_PROMPT, declared="RESTRICTED",
                                 action_kind=action["action"], context=context, emit_receipt=False)
            # Require the real gateway route and both input guards. The feed's
            # local fallback has no authority to select a private GPU model.
            route, gates = turn["route"], turn["gates"]
            if (turn["decision"] != "allow" or turn["mutation"] != "none" or len(gates) != 2 or
                    turn["vertical"] != GOVERN_VERTICAL or route["airgap_required"] is not True or
                    route["chosen"]["zone"] != "AIRGAP" or route["chosen"]["id"] != self.model or
                    route["sensitivity"]["class"] != "RESTRICTED" or
                    {g["gate"] for g in gates} != {"threat-signature-scan", "pii-egress-guard"} or
                    any(g["decision"] != "allow" or g["fired"] is not False for g in gates)):
                return False
            score, doctrine = turn["lambda"], turn["doctrine"]
            if (doctrine["locked_proven"] != constitution.LOCKED_8 or
                    turn["lambda_pass"] is not True or type(score) not in (int, float) or
                    doctrine["lambda_floor"] != turn["lambda_floor"] or
                    not constitution.LAMBDA_HALT <= turn["lambda_floor"] <= score <= constitution.LAMBDA_CAP):
                return False
            check = run_gate_check("gate.evaluate", action, score)
            if check["verdict"] != "ALLOW" or check["gate"] != "gate.evaluate" or check["lambda"] != score:
                return False
            policy = get_policy()
            if policy.enforcement_ready is not True:
                return False
            # Record only the policy check just completed above. No operator
            # authorization or human approval is inferred from the start request.
            result = policy.evaluate({**action, "effecting": True, "events": [check["gate"]]})
            flows = [f["name"] for f in policy.all_flows()]
            return (bool(flows) and result["enforcement_ready"] is True and result["allow"] is True and
                    result["decision"] == "allow" and result["fired_flows"] == [] and
                    result["bundle_sha256"] == policy.bundle_sha256 and
                    result["flows_evaluated"] == flows)
        except Exception:  # Missing modules, invalid responses or a tripped guard deny dispatch.
            return False

    def generate(self):
        body = {
            "model": self.model, "messages": [{"role": "user", "content": _BLACKWELL_PROMPT}],
            "stream": False, "max_tokens": 64, "temperature": 0,
        }
        # Qwen3 defaults to thinking. Reserve the fixed budget for the READY answer.
        if self.model == "qwen3-8b":
            body["chat_template_kwargs"] = {"enable_thinking": False}
        doc = _forward_json(self.model_port, "/v1/chat/completions", timeout=30.0, body=body)
        choices, usage = doc.get("choices"), doc.get("usage")
        if (doc.get("model") != self.model or not isinstance(choices, list) or
                len(choices) != 1 or not isinstance(choices[0], dict) or
                choices[0].get("finish_reason") != "stop" or not isinstance(usage, dict)):
            raise ValueError("invalid completion")
        msg = choices[0].get("message")
        tokens = usage.get("completion_tokens")
        prompt_tokens = usage.get("prompt_tokens")
        if (not isinstance(msg, dict) or msg.get("role") != "assistant" or
                not isinstance(msg.get("content"), str) or msg["content"].strip() != "READY" or
                msg.get("tool_calls") not in (None, []) or msg.get("function_call") is not None or
                msg.get("refusal") is not None or
                type(tokens) is not int or not 1 <= tokens <= 64 or
                type(prompt_tokens) is not int or not 1 <= prompt_tokens <= 256):
            raise ValueError("invalid generation evidence")
        return tokens


def _default_nodes() -> list[NodeCfg]:
    """Build node configs from env (token-flip law: read at runtime, never hardcode a key).

    rtx-betterwithage base resolves from A11OY_MODEL_BASE_URL (the same env the
    orchestrator uses) when it points at a non-router endpoint. chaski base from
    A11OY_CHASKI_BASE_URL. Both default to honest placeholders that simply won't be
    reachable from the sandbox → DEGRADED (never faked)."""
    from szl_model_access import anchor_access_configured

    btw_base = (os.environ.get("A11OY_MODEL_BASE_URL") or "").strip().rstrip("/")
    shared_gateway = bool(btw_base and "router.huggingface.co" not in btw_base)
    if not shared_gateway:
        btw_base = os.environ.get("A11OY_BETTERWITHAGE_BASE_URL",
                                  "http://rtx-betterwithage:11434/v1").rstrip("/")
    # chaski base: A11OY_CHASKI_BASE_URL is canonical; A11OY_ENERGY_CHASKI_URL is an
    # additive ALIAS so the R-CHASKI runbook's env name also wires the 2nd lung (the
    # runbook persists A11OY_ENERGY_CHASKI_URL=http://$CHASKI_IP:11434). We normalize a
    # bare host:port endpoint to an OpenAI-compatible base (.../v1) so generate jobs hit
    # /v1/chat/completions; /api/embeddings still strips the /v1 in _ollama_embed. Never
    # double-append /v1. Defaults unchanged when neither var is set.
    chaski_base = (os.environ.get("A11OY_CHASKI_BASE_URL")
                   or os.environ.get("A11OY_ENERGY_CHASKI_URL")
                   or "http://chaski:11434/v1").strip().rstrip("/")
    if chaski_base and not chaski_base.endswith("/v1"):
        chaski_base = chaski_base + "/v1"
    # standby: A11OY_CHASKI_STANDBY is canonical (default "1" = standby). The runbook's
    # A11OY_ENERGY_CHASKI_ENABLED=1 is an additive ALIAS that flips chaski live: when it
    # is truthy and A11OY_CHASKI_STANDBY was not explicitly set, chaski is NOT standby.
    # A real probe still decides reachable/DEGRADED/computing — this only sets posture.
    _standby_env = os.environ.get("A11OY_CHASKI_STANDBY")
    _energy_enabled = (os.environ.get("A11OY_ENERGY_CHASKI_ENABLED") or "").strip() in ("1", "true", "True")
    if _standby_env is not None:
        chaski_standby = _standby_env not in ("0", "false", "False", "")
    elif _energy_enabled:
        chaski_standby = False
    else:
        chaski_standby = True
    # omen base: the ALWAYS-ON home anchor (OMEN desktop, stays home 24/7).
    # A11OY_OMEN_BASE_URL is canonical; A11OY_ENERGY_OMEN_URL is the additive runbook
    # ALIAS (mirrors the chaski pair). Normalize a bare host:port to an OpenAI-compatible
    # .../v1 base; never double-append /v1.
    # When neither env var is set, fall back to the HARDENED fabric pool's OMEN endpoint
    # (the correct tailnet IP, single source of truth) instead of a bare hostname that
    # won't resolve on the box — closing the divergent-list regression permanently. This
    # only corrects the ADDRESS; a real probe still decides reachable/DEGRADED/computing.
    omen_base = (os.environ.get("A11OY_OMEN_BASE_URL")
                 or os.environ.get("A11OY_ENERGY_OMEN_URL")
                 or _OMEN_HARDENED_ENDPOINT).strip().rstrip("/")
    if omen_base and not omen_base.endswith("/v1"):
        omen_base = omen_base + "/v1"
    # omen posture: A11OY_OMEN_STANDBY canonical (default standby); the runbook alias
    # A11OY_ENERGY_OMEN_ENABLED=1 flips it live when STANDBY was not explicitly set.
    # A REAL probe still decides reachable/DEGRADED/computing — this only sets posture.
    _omen_standby_env = os.environ.get("A11OY_OMEN_STANDBY")
    _omen_enabled = (os.environ.get("A11OY_ENERGY_OMEN_ENABLED") or "").strip() in ("1", "true", "True")
    if _omen_standby_env is not None:
        omen_standby = _omen_standby_env not in ("0", "false", "False", "")
    elif _omen_enabled:
        omen_standby = False
    else:
        omen_standby = True
    return [
        NodeCfg(
            name="rtx-betterwithage",
            base_url=btw_base,
            require_catalog=shared_gateway,
            gen_model=os.environ.get("A11OY_BTW_GEN_MODEL", "llama3.1:8b"),
            embed_model=os.environ.get("A11OY_BTW_EMBED_MODEL", "bge-large"),
            exporter_node=os.environ.get("A11OY_GPU_LABEL", "betterwithage"),
        ),
        NodeCfg(
            name="chaski",
            base_url=chaski_base,
            gen_model=os.environ.get("A11OY_CHASKI_GEN_MODEL", "qwen2.5:32b"),
            embed_model=os.environ.get("A11OY_CHASKI_EMBED_MODEL", "mistral"),
            exporter_node=os.environ.get("A11OY_CHASKI_GPU_LABEL", "chaski"),
            # chaski is founder-started (replit-chaski Repl): standby until the founder
            # sets A11OY_CHASKI_STANDBY=0 (or the runbook alias A11OY_ENERGY_CHASKI_ENABLED=1).
            # Unreachable-while-standby reads "standby" (intentionally not started), NOT
            # DEGRADED (supposed-to-be-up but failed). Posture resolved above.
            standby=chaski_standby,
        ),
        NodeCfg(
            name="omen-betterwithage",
            base_url=omen_base,
            require_catalog=anchor_access_configured(env=os.environ),
            gen_model=os.environ.get("A11OY_OMEN_GEN_MODEL", "llama3.1:8b"),
            embed_model=os.environ.get("A11OY_OMEN_EMBED_MODEL", "bge-large"),
            # DISTINCT exporter label so OMEN's joules are metered SEPARATELY from the
            # laptop's — never merged/fused. Joules stay MEASURED-only per node.
            exporter_node=os.environ.get("A11OY_OMEN_GPU_LABEL", "omen"),
            # OMEN is the always-on home anchor but still founder-started: standby until
            # A11OY_OMEN_STANDBY=0 (or the runbook alias A11OY_ENERGY_OMEN_ENABLED=1). It
            # joins nodes_computing ONLY on a real probe; unreachable-while-standby reads
            # "standby", never DEGRADED, never a fabricated job. Posture resolved above.
            standby=omen_standby,
        ),
    ]


# Small, honest workloads — short prompts so each job genuinely computes but the loop
# stays gentle (backpressure). Rotated so the rig does varied real work.
_GEN_PROMPTS = [
    "In one sentence, what is sovereign compute?",
    "Name one law of thermodynamics in a single line.",
    "Give a one-line definition of a joule.",
    "Summarize energy provenance in one short sentence.",
]
_EMBED_TEXTS = [
    "sovereign metered compute receipt",
    "measured joules to billable charge",
    "energy provenance under doctrine v11",
]


# ---------------------------------------------------------------------------
# Exporter sampling — reuse the EXISTING betterwithage joule-meter path.
# ---------------------------------------------------------------------------
def _joule_meter_urls() -> list[str]:
    """All joule-meter URLs to scrape. A11OY_JOULE_METER_URLS (comma-separated) is the
    multi-node form (e.g. omen's meter.a-11-oy.com + the laptop's meter2.a-11-oy.com);
    falls back to the single A11OY_JOULE_METER_URL. De-duped, order preserved."""
    multi = (os.environ.get("A11OY_JOULE_METER_URLS") or "").strip()
    urls = [u.strip() for u in multi.split(",") if u.strip()] if multi else [_JOULE_METER_URL]
    seen, out = set(), []
    for u in urls:
        if u and u not in seen:
            seen.add(u); out.append(u)
    return out


def _fetch_one_meter(url: str, timeout: float) -> Optional[dict]:
    try:
        # Browser-like UA so a Cloudflare-fronted meter (e.g. meter.a-11-oy.com)
        # does not 403 the request behind bot protection. Honest self-probe.
        from szl_meter_access import open_meter_get
        with open_meter_get(url, timeout=timeout, headers={"User-Agent": _PROBE_UA}) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 — unreachable meter => no sample, stay honest
        return None


def _fetch_joule_meter(timeout: float = 4.0) -> Optional[dict]:
    """Fetch the live NVML joule-meter JSON, or None on any failure (honest).

    Multi-node: scrapes every URL from _joule_meter_urls() and MERGES their engines[]
    into one meter dict, so per-node lookups (_exporter_sample_for_node) see every GPU
    in the mesh from a single call. Honest by design (Doctrine v11): an unreachable
    meter contributes nothing (never faked); a duplicate engine name keeps the first
    seen (no double-count). Single-URL config → original behaviour, unchanged.
    """
    urls = _joule_meter_urls()
    if len(urls) == 1:
        return _fetch_one_meter(urls[0], timeout)
    merged_engines: list[dict] = []
    merged_models: list[dict] = []
    total = 0.0
    seen_names: set = set()
    seen_models: set = set()
    any_ok = False
    for u in urls:
        d = _fetch_one_meter(u, timeout)
        if not isinstance(d, dict):
            continue
        any_ok = True
        for e in (d.get("engines") or []):
            name = str(e.get("engine") or "").lower()
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            merged_engines.append(e)
            if isinstance(e.get("joules"), (int, float)):
                total += float(e["joules"])
        # Preserve per-inference model readings additively (first-seen wins on name,
        # mirroring the engine merge). Honest: an absent models[] contributes nothing.
        for m in (d.get("models") or []):
            mname = str(m.get("name") or "").lower()
            if not mname or mname in seen_models:
                continue
            seen_models.add(mname)
            merged_models.append(m)
    if not any_ok:
        return None
    out: dict = {"engines": merged_engines, "totals": {"joules": round(total, 3)}}
    if merged_models:
        out["models"] = merged_models
    return out


def _exporter_sample_for_node(meter: Optional[dict], exporter_node: str,
                              now: Optional[float] = None) -> Optional[dict]:
    """Build a szl_joules_truth exporter_sample for one node from the meter JSON.

    Only fresh per-GPU NVML counter deltas qualify. Engine/top-level totals and
    HTTP scrape time are not measurement evidence. A partial or changing GPU set
    cannot become a cumulative node counter, so the whole engine fails closed.
    """
    if not isinstance(meter, dict):
        return None
    now = time.time() if now is None else now
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
        return None
    engines = meter.get("engines") or []
    for e in engines:
        if not isinstance(e, dict):
            continue
        if str(e.get("engine") or "").lower() != exporter_node.lower():
            continue
        gpus = e.get("gpus")
        if not isinstance(gpus, list) or not gpus:
            return None
        readings = []
        seen_uuids = set()
        power_vals = []
        for g in gpus:
            if not isinstance(g, dict):
                return None
            uuid = g.get("gpu_uuid")
            epoch = g.get("counter_epoch")
            ts = g.get("sample_ts")
            joules = g.get("joules")
            if (g.get("live") is not True or
                    g.get("joules_method") != "NVML_COUNTER_DELTA" or
                    not isinstance(uuid, str) or not uuid.strip() or
                    uuid in seen_uuids or
                    not isinstance(epoch, str) or not epoch.strip() or
                    isinstance(ts, bool) or not isinstance(ts, (int, float)) or
                    not math.isfinite(ts) or
                    not 0 <= now - ts <= MAX_EXPORTER_SAMPLE_AGE_S or
                    isinstance(joules, bool) or
                    not isinstance(joules, (int, float)) or
                    not math.isfinite(joules) or joules < 0):
                return None
            seen_uuids.add(uuid)
            readings.append((uuid, epoch, float(ts), float(joules)))
            power = g.get("power_w")
            if (not isinstance(power, bool) and isinstance(power, (int, float))
                    and math.isfinite(power) and power >= 0):
                power_vals.append(float(power))
        readings.sort()
        return {
            "joules_measured_total": sum(g[3] for g in readings),
            "exporter_node": exporter_node,
            "exporter_last_seen_ts": min(g[2] for g in readings),
            "power_w_sample": sum(power_vals) if len(power_vals) == len(readings) else None,
            "gpu_uuids": tuple(g[0] for g in readings),
            "gpu_segments": tuple((g[0], g[1]) for g in readings),
            "gpu_readings": tuple(readings),
        }
    return None


def _counter_window_joules(before: Optional[dict], after: Optional[dict], *,
                           job_start_ts: Optional[float] = None,
                           job_end_ts: Optional[float] = None) -> Optional[float]:
    """Measure the enclosing GPU window, not energy exclusive to the job."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    if (any(isinstance(t, bool) or not isinstance(t, (int, float)) or
            not math.isfinite(t) for t in (job_start_ts, job_end_ts)) or
            job_end_ts <= job_start_ts):
        return None
    first = before.get("gpu_readings")
    last = after.get("gpu_readings")
    if not first or not last or len(first) != len(last):
        return None
    total = 0.0
    for b, a in zip(first, last):
        if (b[0:2] != a[0:2] or b[2] > job_start_ts or
                a[2] < job_end_ts or a[2] <= b[2] or a[3] < b[3]):
            return None
        total += a[3] - b[3]
    return total if math.isfinite(total) and total > 0 else None


def _post_job_sample(exporter_node: str, job_end_ts: float,
                     max_wait_s: float = 6.0) -> Optional[dict]:
    """Wait boundedly for an actual counter poll after job completion."""
    deadline = time.monotonic() + max_wait_s
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        meter = _fetch_joule_meter(timeout=min(4.0, max(0.1, remaining)))
        sample = _exporter_sample_for_node(meter, exporter_node)
        if sample and all(g[2] >= job_end_ts for g in sample["gpu_readings"]):
            return sample
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(0.25, remaining))
    return None


def _label_upper(exporter_sample: Optional[dict], now: Optional[float] = None) -> str:
    """Map szl_joules_truth's lower-case label to billing.py's upper-case label."""
    return LABEL_MEASURED if _J.is_real_fresh_sample(exporter_sample, now=now) else LABEL_SAMPLE


def _label_by_node(node_name: str, entry: dict) -> dict:
    """Honest per-node energy label for the status by_node view (ADDITIVE).

    Preserves the existing per-node fields (jobs, tokens, joules_measured) and ADDS:
      - joules_label: MEASURED only for attributable billable jobs; otherwise
        PENDING_EXPORTER when real jobs lack verified per-job attribution, or NONE
        for a node with no jobs.
      - joules_note: the one-line reason, so a judge reading the API alone can tell
        "measured" from "pending — no per-node reading yet" — NEVER a fabricated joule.
    Doctrine: 0.0 joules on a node that computed is PENDING, not zero-energy; the only
    unacceptable outcome is claiming a measured joule we did not meter.
    """
    out = dict(entry)
    jobs = int(out.get("jobs", 0) or 0)
    joules = float(out.get("joules_measured", 0.0) or 0.0)
    if joules > 0:
        out["joules_label"] = LABEL_MEASURED
        out["joules_note"] = "per-node NVML exporter delta (fresh <30s)"
    elif jobs > 0:
        out["joules_label"] = "PENDING_EXPORTER"
        out["joules_note"] = ("node computed real jobs but no exclusive per-job "
                              "joule attribution is verified — pending, never faked")
    else:
        out["joules_label"] = "NONE"
        out["joules_note"] = "no jobs recorded for this node"
    return out


# ---------------------------------------------------------------------------
# JobRecord — the STABLE interface Dev2/3/4 consume.
# ---------------------------------------------------------------------------
@dataclass
class JobRecord:
    node: str
    model: str
    kind: str
    tokens: int
    wall_s: float
    joules_measured: Optional[float]
    joules_label: str
    joules_evidence: dict
    ts: str
    seq: int
    # ADDITIVE (useful-work): True when this job computed a REAL corpus chunk (vs.
    # throwaway canned text); rag_chunk_id is the corpus chunk whose dense vector was
    # written into the live RAG index by this embed job (None otherwise). The Dev2/3/4
    # contract is unchanged — these are extra optional fields with safe defaults.
    useful_work: bool = False
    rag_chunk_id: Optional[str] = None
    # ADDITIVE (governed-compute): the honest result of running THIS completed GPU job
    # through the existing governed turn (Λ aggregator + locked formulas + Khipu/DSSE
    # receipt sealed into the Lake). None when governance was not attempted; when
    # attempted it is a dict carrying governed(bool), lambda_score, decision, receipt_id,
    # dsse_keyid/dsse_signed and the Conjecture-1 doctrine label — or governed=False + a
    # reason when it could not be governed (NEVER a fabricated score/receipt). Energy
    # measurement is unaffected; this is metadata only. Dev2/3/4 contract is unchanged
    # (extra optional field, safe default).
    governance: Optional[dict] = None
    joules_reason: Optional[str] = None
    window_joules_measured: Optional[float] = None
    joules_scope: Optional[str] = None
    window_evidence: Optional[dict] = None
    # "operator" for jobs this daemon dispatched; "external" for submit_external_job
    # records (for example governed CPU code cells), which are not operator GPU jobs.
    origin: str = "operator"

    def to_dict(self) -> dict:
        return {
            "node": self.node, "model": self.model, "kind": self.kind,
            "tokens": self.tokens, "wall_s": round(self.wall_s, 6),
            "joules_measured": (round(self.joules_measured, 6)
                                if self.joules_measured is not None else None),
            "joules_label": self.joules_label, "joules_evidence": self.joules_evidence,
            "joules_reason": self.joules_reason,
            "window_joules_measured": (round(self.window_joules_measured, 6)
                                       if self.window_joules_measured is not None else None),
            "joules_scope": self.joules_scope,
            "window_evidence": self.window_evidence,
            "ts": self.ts, "seq": self.seq,
            "useful_work": self.useful_work, "rag_chunk_id": self.rag_chunk_id,
            "governance": self.governance,
            "origin": self.origin,
        }


# ---------------------------------------------------------------------------
# Job dispatch — REAL inference against a node, or a faithful local STUB.
# ---------------------------------------------------------------------------
class _StubBackend:
    """Faithful local stand-in for the Ollama API when NO node is reachable.

    It does REAL CPU work (a deterministic integer grind sized by `work`) so wall_s,
    tokens, and jobs_done are HONEST measurements of actual computation — but it has
    NO NVML meter, so its energy is ALWAYS labeled SAMPLE and never billable. Stub
    mode is announced loudly in status. This satisfies the test mandate ("a faithful
    local stub of the ollama API if no node reachable — clearly mark stub mode")
    WITHOUT fabricating a single measured joule.
    """

    def __init__(self, work: int = 200_000):
        self.work = work

    def generate(self, prompt: str) -> tuple[int, str]:
        # Real CPU work proportional to a token budget; returns (tokens, text).
        acc = 0
        for i in range(self.work):
            acc = (acc + i * 2654435761) & 0xFFFFFFFF
        tokens = max(1, len(prompt.split()) + (acc % 16))
        return tokens, f"[stub] computed {tokens} tokens (acc={acc})"

    def embed(self, text: str) -> tuple[int, list[float]]:
        acc = 0
        for i in range(self.work):
            acc = (acc + i * 40503) & 0xFFFFFFFF
        dim = 16
        vec = [((acc >> (j % 24)) & 0xFF) / 255.0 for j in range(dim)]
        return dim, vec


# Liveness-probe timeout (seconds). Default 8.0 so a genuinely-reachable node that
# sits behind a higher-latency hop (e.g. a Cloudflare/Tailscale tunnel for the
# always-on home anchor) is NOT falsely marked DEGRADED by an over-tight 2s budget.
# Overridable via SZL_GPU_PROBE_TIMEOUT. A REAL probe still decides reachability —
# this only widens the patience window; it never fakes a node up.
try:
    _PROBE_TIMEOUT_S = float(os.environ.get("SZL_GPU_PROBE_TIMEOUT", "8.0"))
except (TypeError, ValueError):
    _PROBE_TIMEOUT_S = 8.0

# Browser-like User-Agent for liveness/meter probes. A sovereign node behind a
# Cloudflare-fronted tunnel 403s the default "Python-urllib/x" UA under bot
# protection, which would falsely mark a reachable node DEGRADED. Overridable.
_PROBE_UA = os.environ.get(
    "SZL_PROBE_USER_AGENT",
    "Mozilla/5.0 (compatible; szl-energy-operator/1.0; +https://a-11-oy.com)")


def _metered_inference_origin(url: str) -> bool:
    """The public inference gateway is a billing surface, not an autonomous worker.

    Its catalog is readable without authorization to generate. Do not send
    operator credentials, initiate purchases or select a fallback on its behalf.
    """
    from urllib.parse import urlsplit
    try:
        host = urlsplit(url).hostname or ""
        return host.encode("idna").decode("ascii").lower().rstrip(".") == "inference.a-11-oy.com"
    except (ValueError, UnicodeError):
        return False  # Leave validation of malformed URLs to the transport.


def _with_model_access_headers(headers: dict, url: str) -> dict:
    """Keep the shared gateway and the optional energy anchor separate."""
    from szl_model_access import ModelAccessConfigurationError, model_access_headers_for_origin
    if _metered_inference_origin(url):
        raise ModelAccessConfigurationError("ENERGY_METERED_ENDPOINT")
    merged = dict(headers)
    gateway = model_access_headers_for_origin(url)
    anchor = _anchor_access_headers(url)
    if gateway and anchor:
        raise ModelAccessConfigurationError("ENERGY_ACCESS_ORIGIN_COLLISION")
    merged.update(anchor or gateway)
    return merged


def _anchor_access_headers(url: str) -> dict:
    """An opt-in second Access application, scoped to the configured anchor.

    Bind the dedicated pair to an independently declared HTTPS origin AND
    the explicit OMEN base. Never infer an origin from a request or reuse the
    model gateway pair. No change to the single-origin code client.
    """
    from urllib.parse import urlsplit

    from szl_model_access import (
        ANCHOR_ORIGIN_ENV, ModelAccessConfigurationError,
        anchor_access_configured, anchor_base, validated_anchor_pair,
    )
    if not anchor_access_configured(env=os.environ):
        return {}
    base = anchor_base(env=os.environ)
    # Match _default_nodes' fallback for classification only. Never authorize
    # credentials from the fallback or from the declared origin alone.
    root = (base or _OMEN_HARDENED_ENDPOINT.strip().rstrip("/")).removesuffix("/v1")
    matches_route = url in (root + "/v1", root + "/v1/chat/completions", root + "/api/embeddings")
    if not base:
        try:
            declared = urlsplit(os.environ.get(ANCHOR_ORIGIN_ENV) or "")
            target = urlsplit(url)
            same_origin = (declared.hostname and declared.hostname == target.hostname
                           and declared.scheme == target.scheme == "https"
                           and declared.port in (None, 443) and target.port in (None, 443))
        except ValueError:
            same_origin = False
        if matches_route or same_origin:
            raise ModelAccessConfigurationError("ENERGY_ACCESS_BASE_REQUIRED")
        return {}
    if not matches_route:
        return {}
    return validated_anchor_pair(env=os.environ)


def _dispatch_http_status(exc: Exception) -> dict[str, int]:
    """Expose only a bounded integer. Never include a response, URL or body."""
    try:
        import httpx
    except ImportError:
        return {}
    if isinstance(exc, httpx.HTTPStatusError):
        code = getattr(exc.response, "status_code", None)
        if type(code) is int and 300 <= code <= 599:
            return {"http_status": code}
    return {}


def _dispatch_failure_reason(exc: Exception) -> str:
    """Fixed codes only. A provider body or exception may contain credentials."""
    try:
        import httpx
        from szl_model_access import ModelAccessConfigurationError
    except ImportError:
        return "dispatch_error"
    if isinstance(exc, ModelAccessConfigurationError):
        return "access_configuration_error"
    if isinstance(exc, httpx.HTTPStatusError):
        status = getattr(exc.response, "status_code", None)
        if type(status) is not int:
            return "http_error"
        if status in (401, 403):
            return "auth_refused"
        if 300 <= status < 400:
            return "redirect_refused"
        if status == 404:
            return "route_or_model_not_found"
        if status == 429:
            return "rate_limited"
        if 500 <= status < 600:
            return "upstream_error"
        return "http_error"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout"
    if isinstance(exc, httpx.TransportError):
        return "network_error"
    if isinstance(exc, ValueError):
        return "invalid_response"
    return "dispatch_error"


# A verified window older than this no longer counts as current measurement, so a
# meter that went quiet cannot keep the operator reading MEASURED for the life of
# the process. Default 900 s, clamped to 60 s .. 1 day.
WINDOW_MAX_AGE_ENV = "A11OY_ENERGY_WINDOW_MAX_AGE_S"
_WINDOW_MAX_AGE_DEFAULT_S = 900.0


def window_max_age_s() -> float:
    raw = (os.environ.get(WINDOW_MAX_AGE_ENV) or "").strip()
    try:
        value = float(raw)
    except ValueError:
        return _WINDOW_MAX_AGE_DEFAULT_S
    if not math.isfinite(value) or value <= 0:
        return _WINDOW_MAX_AGE_DEFAULT_S
    return min(86400.0, max(60.0, value))


# Latest liveness outcome per probed base URL. Without it an unreachable lung reads
# only lung_reachable=false, which cannot distinguish an access-login redirect from a
# token refusal, a DNS failure or a sleeping node. status()/readiness() expose these
# rows under PUBLIC node names, so no URL, host, port or credential leaves the process.
_PROBE_OUTCOMES: dict[str, dict] = {}
_PROBE_OUTCOMES_LOCK = threading.Lock()
_PROBE_OUTCOMES_MAX = 64


def _probe_failure_reason(exc: BaseException) -> str:
    """Bounded reason code for a transport failure; exception text is never kept."""
    import socket
    import ssl
    import urllib.error

    inner: Any = exc
    if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
        inner = exc.reason
    if isinstance(inner, socket.gaierror):
        return "dns_failure"
    if isinstance(inner, ssl.SSLError):
        return "tls_error"
    if isinstance(inner, TimeoutError):
        return "timeout"
    if isinstance(inner, ConnectionRefusedError):
        return "connection_refused"
    if isinstance(inner, OSError):
        return "network_error"
    return "probe_error"


def _record_probe(base_url: str, reachable: bool, reason: str, *,
                  configured: Optional[NodeCfg] = None, catalog: Optional[list[frozenset[str]]] = None) -> None:
    row = {"reachable": bool(reachable), "reason": reason, "observed_at": _now_iso()}
    if configured is not None and catalog:
        # The same URL may be configured for more than one node or model pair.
        # Keep the selection private and return matches only to the same configuration.
        row["_configured_models"] = (configured.name, configured.gen_model, configured.embed_model)
        row["configured_generate_advertised"] = configured.gen_model in catalog[0]
        row["configured_embed_advertised"] = configured.embed_model in catalog[0]
    with _PROBE_OUTCOMES_LOCK:
        _PROBE_OUTCOMES.pop(base_url, None)
        _PROBE_OUTCOMES[base_url] = row
        while len(_PROBE_OUTCOMES) > _PROBE_OUTCOMES_MAX:
            _PROBE_OUTCOMES.pop(next(iter(_PROBE_OUTCOMES)))


def _probe_outcome(base_url: str, node: Optional[NodeCfg] = None) -> dict:
    with _PROBE_OUTCOMES_LOCK:
        row = _PROBE_OUTCOMES.get(base_url)
    if row is None:
        return {"reachable": None, "reason": "not_probed", "observed_at": None}
    public = dict(row)
    selection = public.pop("_configured_models", None)
    if (selection is None or not getattr(node, "require_catalog", False)
            or selection != (node.name, node.gen_model, node.embed_model)):
        public.pop("configured_generate_advertised", None)
        public.pop("configured_embed_advertised", None)
    return public


def _lung_probe_rows(nodes: Any) -> dict:
    """Latest probe outcome per configured node, keyed by PUBLIC name only."""
    rows = {}
    for node in nodes or []:
        name = getattr(node, "name", None)
        base_url = getattr(node, "base_url", None)
        if isinstance(name, str) and isinstance(base_url, str):
            rows[_public_node(name)] = _probe_outcome(base_url, node)
    return rows


def _read_dispatch_catalog(response) -> frozenset[str]:
    """Parse a bounded OpenAI model list for this sweep only."""
    if response.status != 200 or response.headers.get_content_type() != "application/json":
        raise ValueError("unexpected catalog response")
    raw = response.read(65537)
    if len(raw) > 65536 or response.length:
        raise ValueError("oversize or incomplete catalog")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_fields,
                     parse_constant=_invalid_number)
    if (not isinstance(doc, dict) or doc.get("object", "list") != "list"
            or "error" in doc or not isinstance(doc.get("data"), list)):
        raise ValueError("invalid model list")
    ids = set()
    for item in doc["data"]:
        name = item.get("id") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name or name.strip() != name or name in ids:
            raise ValueError("invalid or duplicate model id")
        ids.add(name)
    return frozenset(ids)


def _http_reachable(base_url: str, timeout: Optional[float] = None, *,
                    catalog: Optional[list[frozenset[str]]] = None,
                    configured: Optional[NodeCfg] = None) -> bool:
    """Read-only liveness on the configured inference base, using its GPU bearer.

    Only a successful response qualifies. Auth refusals and redirects fail closed;
    a public root must not hide a protected /models refusal. Never raises. A
    partially configured CF Access pair also fails closed here: an Access-gated
    origin must never be called anonymously just to look reachable. Timeout
    defaults to SZL_GPU_PROBE_TIMEOUT (_PROBE_TIMEOUT_S) so tunneled nodes are
    not falsely DEGRADED; pass an explicit value to override."""
    import urllib.error as _e
    import urllib.request as _u
    from szl_model_access import ModelAccessConfigurationError

    if catalog is not None:
        catalog.clear()
    if _metered_inference_origin(base_url):
        _record_probe(base_url, False, "metered_endpoint_excluded")
        return False

    class _NoRedirect(_u.HTTPRedirectHandler):
        def redirect_request(self, request, fp, code, msg, headers, newurl):
            return None

    if timeout is None:
        timeout = _PROBE_TIMEOUT_S
    headers = {"User-Agent": _PROBE_UA}
    gpu_token = (os.environ.get("A11OY_GPU_TOKEN") or "").strip()
    if gpu_token:
        headers["Authorization"] = f"Bearer {gpu_token}"
    root = base_url.rstrip("/")
    try:
        headers = _with_model_access_headers(headers, root)
    except ModelAccessConfigurationError:
        _record_probe(base_url, False, "access_configuration_error")
        return False
    reason = "probe_error"
    # A base-page response can establish legacy liveness but cannot supply a
    # model inventory. Never reuse a catalog from a prior sweep.
    for path in (("/models",) if catalog is not None else ("/models", "")):
        try:
            # Only the configured base receives the existing inference credential;
            # no redirect may carry it to a different endpoint.
            req = _u.Request(root + path, method="GET",
                             headers=headers)
            with _u.build_opener(_NoRedirect()).open(req, timeout=timeout) as r:  # noqa: S310
                if 200 <= getattr(r, "status", r.getcode()) < 300:
                    if catalog is not None:
                        try:
                            catalog.append(_read_dispatch_catalog(r))
                        except (ValueError, OSError, http.client.HTTPException, RecursionError):
                            # Preserve the transport observation separately from
                            # the unavailable inventory. No model is eligible.
                            catalog.clear()
                    _record_probe(base_url, True, "ok", configured=configured, catalog=catalog)
                    return True
                reason = "http_error"
        except _e.HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                _record_probe(base_url, False, "auth_refused")
                return False
            if 300 <= exc.code < 400:
                _record_probe(base_url, False, "redirect_refused")
                return False
            reason = "http_error"
        except Exception as exc:  # noqa: BLE001
            reason = _probe_failure_reason(exc)
            continue
    _record_probe(base_url, False, reason)
    return False


def _probe_node(node: NodeCfg, catalog: list[frozenset[str]]) -> bool:
    if getattr(node, "require_catalog", False):
        return _http_reachable(node.base_url, catalog=catalog, configured=node)
    return _http_reachable(node.base_url)


def _matches_ollama_model(result: dict, requested: str) -> bool:
    """Older embedding replies omit the model. Ollama's default tag is latest."""
    actual = result.get("model", requested)
    if not isinstance(actual, str):
        return False

    def tagged(name: str) -> str:
        return name if ":" in name.rsplit("/", 1)[-1] else name + ":latest"

    return tagged(actual) == tagged(requested)


def _reported_token_count(data: dict, key: str) -> int:
    """Count only reported tokens. Older nodes can omit token usage."""
    count = data.get(key, 0)
    if type(count) is not int or count < 0:
        raise ValueError(f"invalid Ollama {key}")
    return count


def _ollama_generate(base_url: str, model: str, prompt: str,
                     timeout: float = 60.0) -> tuple[int, str]:
    """REAL token generation via the OpenAI-compatible chat endpoint (same path the
    orchestrator uses). Returns (completion_tokens, text). Raises on non-200 so the
    caller marks the node DEGRADED rather than fabricating a result."""
    import httpx
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "stream": False, "max_tokens": 64, "temperature": 0.7}
    headers = {"Content-Type": "application/json", "User-Agent": _PROBE_UA}
    gpu_token = (os.environ.get("A11OY_GPU_TOKEN") or "").strip()
    if gpu_token:
        headers["Authorization"] = f"Bearer {gpu_token}"
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers = _with_model_access_headers(headers, endpoint)
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(endpoint,
                           headers=headers, json=body)
        resp.raise_for_status()
        data = resp.json()
    if not isinstance(data, dict) or "error" in data or not _matches_ollama_model(data, model):
        raise ValueError("invalid Ollama chat result")
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("expected a single Ollama chat choice")
    if choices[0].get("finish_reason", "stop") not in ("stop", "length"):
        raise ValueError("Ollama chat choice has no finished text completion")
    message = choices[0].get("message")
    if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
        raise ValueError("invalid Ollama assistant message")
    text = message.get("content")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty Ollama completion")
    usage = data.get("usage")
    if usage is None:
        usage = {}
    if not isinstance(usage, dict):
        raise ValueError("invalid Ollama chat usage")
    return _reported_token_count(usage, "completion_tokens"), text


def _ollama_embed(base_url: str, model: str, text: str,
                  timeout: float = 60.0) -> tuple[int, list[float]]:
    """REAL embedding via Ollama's native /api/embeddings (root strips a trailing /v1)."""
    import httpx
    root = base_url.rstrip("/")
    root = root[:-3] if root.endswith("/v1") else root
    headers = {"Content-Type": "application/json", "User-Agent": _PROBE_UA}
    gpu_token = (os.environ.get("A11OY_GPU_TOKEN") or "").strip()
    if gpu_token:
        headers["Authorization"] = f"Bearer {gpu_token}"
    endpoint = f"{root}/api/embeddings"
    headers = _with_model_access_headers(headers, endpoint)
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(endpoint,
                           headers=headers, json={"model": model, "prompt": text})
        resp.raise_for_status()
        data = resp.json()
    if not isinstance(data, dict) or "error" in data or not _matches_ollama_model(data, model):
        raise ValueError("invalid Ollama embedding result")
    vec = data.get("embedding")
    if not isinstance(vec, list) or not vec or not all(
        type(value) in (int, float) and math.isfinite(value) for value in vec
    ):
        raise ValueError("invalid Ollama embedding vector")
    return _reported_token_count(data, "prompt_eval_count"), vec


# ---------------------------------------------------------------------------
# Persistent ledger / state.
# ---------------------------------------------------------------------------
@dataclass
class _State:
    schema_version: int = 2
    jobs_done: int = 0
    seq: int = 0
    joules_measured_total: float = 0.0    # billable only — MEASURED jobs
    joules_sample_total: float = 0.0      # non-billable SAMPLE energy (honest, separate)
    tokens_total: int = 0
    measured_tokens: int = 0    # tokens from MEASURED jobs only (honest J/token denominator)
    measured_token_joules: float = 0.0    # joules over the SAME measured jobs (paired J/token numerator)
    measured_jobs: int = 0
    sample_jobs: int = 0
    corpus_embeds: int = 0          # embed jobs that computed a REAL corpus chunk
    rag_vectors_written: int = 0    # dense vectors written into the live RAG index
    by_node: dict = field(default_factory=dict)  # node -> {jobs, tokens, joules_measured}
    legacy_unverified_snapshot: Optional[dict] = None

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "jobs_done": self.jobs_done, "seq": self.seq,
            "joules_measured_total": self.joules_measured_total,
            "joules_sample_total": self.joules_sample_total,
            "tokens_total": self.tokens_total,
            "measured_tokens": self.measured_tokens,
            "measured_token_joules": self.measured_token_joules,
            "measured_jobs": self.measured_jobs, "sample_jobs": self.sample_jobs,
            "corpus_embeds": self.corpus_embeds,
            "rag_vectors_written": self.rag_vectors_written,
            "by_node": self.by_node,
            "legacy_unverified_snapshot": self.legacy_unverified_snapshot,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "_State":
        if not isinstance(d, dict):
            raise ValueError("operator state must be an object")
        version = d.get("schema_version", 1)
        if version not in (1, 2):
            raise ValueError("unsupported operator state schema")
        s = cls()
        s.jobs_done = int(d.get("jobs_done", 0))
        s.seq = int(d.get("seq", 0))
        # The v1 gate accepted power integrals and unverified job attribution.
        # Preserve its bytes/snapshot, but never import those counters as current
        # billable MEASURED energy.
        if version == 1:
            s.legacy_unverified_snapshot = d
        else:
            s.legacy_unverified_snapshot = d.get("legacy_unverified_snapshot")
            if (float(d.get("joules_measured_total", 0.0)) != 0 or
                    int(d.get("measured_jobs", 0)) != 0 or
                    int(d.get("measured_tokens", 0)) != 0 or
                    float(d.get("measured_token_joules", 0.0)) != 0 or
                    any(float(v.get("joules_measured", 0.0)) != 0
                        for v in (d.get("by_node", {}) or {}).values())):
                raise ValueError("v2 state has unsupported billable attribution")
        s.joules_measured_total = 0.0
        s.joules_sample_total = float(d.get("joules_sample_total", 0.0))
        s.tokens_total = int(d.get("tokens_total", 0))
        s.measured_tokens = 0
        s.measured_token_joules = 0.0
        s.measured_jobs = 0
        s.sample_jobs = int(d.get("sample_jobs", 0))
        s.corpus_embeds = int(d.get("corpus_embeds", 0))
        s.rag_vectors_written = int(d.get("rag_vectors_written", 0))
        s.by_node = {k: dict(v, joules_measured=0.0)
                     for k, v in (d.get("by_node", {}) or {}).items()
                     if not (k == "local-stub" or k.endswith("-stub"))}
        return s


# ---------------------------------------------------------------------------
# The operator daemon.
# ---------------------------------------------------------------------------
class OperatorDaemon:
    """Press-play operator: a background worker thread dispatching real inference
    jobs to reachable nodes, observing bounded GPU windows and persisting state.

    Thread-safe. Idempotent start/stop. Graceful: the loop checks a stop flag between
    jobs and joins on stop(). Restart resumes cumulative counts from the ledger; the
    verified-window counts are process-local and restart at zero.
    """

    def __init__(self, nodes: Optional[list[NodeCfg]] = None,
                 state_path: Optional[str] = None,
                 job_interval_s: float = 0.5,
                 stub_work: int = 200_000,
                 allow_stub: bool = True):
        self._blackwell_only = _blackwell_only()
        # Never turn an explicitly supplied node list (including the CLI self-test)
        # into a request to the private GPU. Conflicting selectors dispatch nothing.
        self._blackwell = (_Blackwell.configured() if self._blackwell_only and nodes is None
                           else None)
        if self._blackwell_only:
            self.nodes = [self._blackwell] if self._blackwell else []
            allow_stub = False
            job_interval_s = max(60.0, float(job_interval_s))
        else:
            self.nodes = nodes if nodes is not None else _default_nodes()
        self.state_path = state_path or _DEFAULT_STATE_PATH
        self.job_interval_s = max(0.0, float(job_interval_s))
        self._stub = _StubBackend(work=stub_work)
        self.allow_stub = allow_stub

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._starting = False
        # Set when another start arrives during a probe; that caller was told
        # start_in_progress, so a cancel private to the probing retry cannot drop it.
        self._start_followed = False
        self._stop_joining = False
        self._lifecycle_generation = 0
        self._started_at: Optional[float] = None
        self._state_load_error: Optional[str] = None
        self._persistence_error: Optional[str] = None
        self._loaded_state_sha256: Optional[str] = None
        self._legacy_backup_required = False
        self._state = self._load_state()
        self._node_status: dict[str, str] = {n.name: "idle" for n in self.nodes}
        self._dispatch_failures: dict[tuple[str, str], dict] = {}
        self._catalog_blocks: dict[str, list[dict]] = {}
        self._stub_mode = False
        self._last_records: list[dict] = []     # rolling tail for status/dashboards
        self._subscribers: list[Callable[[dict], None]] = []
        self._grid_price_eur_mwh: Optional[float] = None  # latest meter grid price
        self._last_power_w: Optional[float] = None  # latest live exporter power_w (W)
        # Energy harness: the work mode actually applied on the last sweep + its honest
        # driver. Never claims a soak/throttle that did not happen — set by run_once().
        self._work_mode: str = WORK_MODE_BASELINE
        self._work_mode_reason: str = "no sweep yet"
        self._should_soak: Optional[bool] = None
        self._grid_price_posture: str = "unknown"
        self._renewable_share: Optional[float] = None
        # Cached RAG module handle (lazy; None when RAG unavailable in this runtime).
        self._rag = None
        self._rag_checked = False
        # Harvest-posture cache: the live feed is refreshed at most once per TTL AND
        # only ever on a background thread, so it NEVER blocks job dispatch — a fast
        # inter-job interval can't turn into a per-sweep (or first-sweep) network call.
        self._harvest_should_soak: Optional[bool] = None
        self._harvest_renewable: Optional[float] = None
        self._harvest_ts: float = 0.0
        self._harvest_refreshing: bool = False
        # Bounded host windows observed by THIS process. Deliberately not persisted:
        # readiness must be re-established by fresh counter samples after a restart.
        self._window_measured_jobs = 0
        self._window_joules_measured_total = 0.0
        self._last_window_measured_at: Optional[str] = None
        self._last_window_measured_ts: Optional[float] = None
        # Set by an operator's explicit stop so the autostart retry never overrides it.
        # Written inside the same locked transition as the stop or start it belongs
        # to, so the hold always agrees with whichever operator request landed last.
        self._operator_hold = False

    # -- subscription (Dev2 receipts hook) --------------------------------
    def subscribe(self, cb: Callable[[dict], None]) -> None:
        """Register a callback invoked with each completed JobRecord dict (Dev2)."""
        with self._lock:
            self._subscribers.append(cb)

    def _emit(self, rec: JobRecord) -> None:
        d = rec.to_dict()
        with self._lock:
            self._last_records.append(d)
            if len(self._last_records) > 50:
                self._last_records.pop(0)
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(d)
            except Exception:  # noqa: BLE001 — a bad subscriber never breaks the loop
                pass

    # -- state persistence ------------------------------------------------
    def _load_state(self) -> _State:
        try:
            with open(self.state_path, "rb") as f:
                raw = f.read()
            parsed = json.loads(raw.decode("utf-8"))
            state = _State.from_dict(parsed)
            self._loaded_state_sha256 = hashlib.sha256(raw).hexdigest()
            self._legacy_backup_required = parsed.get("schema_version", 1) == 1
            return state
        except FileNotFoundError:
            return _State()
        except Exception as exc:  # noqa: BLE001 — do not overwrite corrupt/unknown state
            self._state_load_error = "CORRUPT_OR_UNSUPPORTED_%s" % type(exc).__name__
            return _State()

    def _persist(self) -> None:
        if self._state_load_error:
            self._persistence_error = "STATE_LOAD_BLOCKED"
            return
        try:
            os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
            if self._loaded_state_sha256 is not None:
                with open(self.state_path, "rb") as f:
                    prior = f.read()
                if hashlib.sha256(prior).hexdigest() != self._loaded_state_sha256:
                    raise RuntimeError("state changed after load")
            elif os.path.exists(self.state_path):
                raise RuntimeError("state appeared after load")
            if self._legacy_backup_required:
                if self._loaded_state_sha256 is None:
                    raise RuntimeError("legacy source unavailable for backup")
                backup = self.state_path + ".pre-v2-legacy.json"
                if os.path.exists(backup):
                    with open(backup, "rb") as f:
                        saved = f.read()
                    if hashlib.sha256(saved).hexdigest() != self._loaded_state_sha256:
                        raise RuntimeError("legacy backup differs from source")
                else:
                    with open(backup, "xb") as f:
                        f.write(prior)
                        f.flush()
                        os.fsync(f.fileno())
                    with open(backup, "rb") as f:
                        if hashlib.sha256(f.read()).hexdigest() != self._loaded_state_sha256:
                            raise RuntimeError("legacy backup verification failed")
            serialized = json.dumps(self._state.to_dict(), sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")
            tmp = "%s.tmp.%d.%d" % (self.state_path, os.getpid(), time.time_ns())
            with open(tmp, "xb") as f:
                f.write(serialized)
                f.flush()
                os.fsync(f.fileno())
            if self._loaded_state_sha256 is not None:
                with open(self.state_path, "rb") as f:
                    if hashlib.sha256(f.read()).hexdigest() != self._loaded_state_sha256:
                        raise RuntimeError("state changed before replace")
            os.replace(tmp, self.state_path)  # atomic; legacy source has verified backup
            self._loaded_state_sha256 = hashlib.sha256(serialized).hexdigest()
            self._legacy_backup_required = False
            self._persistence_error = None
        except Exception as exc:  # noqa: BLE001 — preserve state on any failure
            self._persistence_error = "PERSIST_BLOCKED_%s" % type(exc).__name__

    # -- lifecycle --------------------------------------------------------
    def is_running(self) -> bool:
        worker = self._thread
        return worker is not None and worker.is_alive()

    def _lifecycle_state(self, running: bool) -> str:
        """Called while holding _lock; running is one captured thread observation."""
        if self._stop_joining or (self._stop.is_set() and (running or self._starting)):
            return "STOPPING"
        if self._starting:
            return "STARTING"
        return "RUNNING" if running else "STOPPED"

    def lifecycle_state(self) -> str:
        with self._lock:
            return self._lifecycle_state(self.is_running())

    def start(self, *, respect_operator_hold: bool = False,
              operator_request: bool = False,
              cancel: Optional[threading.Event] = None) -> dict:
        """Lung-gated start. With respect_operator_hold, an operator's explicit stop
        wins even if it lands after the caller's own hold check. operator_request
        releases the hold inside this transition, even when the start is refused.
        A set cancel event refuses the start before the probe and again before the
        commit, so a stopped retry cannot start the loop from a probe in flight,
        unless another start joined this transition while it probed."""
        with self._lock:
            if self._blackwell_only and not operator_request:
                return {**self.status(), "started": False, "reason": "operator_start_required"}
            if self._blackwell_only and (self._blackwell is None or not self._blackwell.is_current()):
                return {**self.status(), "started": False, "reason": "access_configuration_error"}
            if operator_request:
                self._operator_hold = False
            if respect_operator_hold and self._operator_hold:
                return {**self.status(), "started": False, "reason": "operator_stop_requested"}
            if cancel is not None and cancel.is_set():
                return {**self.status(), "started": False, "reason": "retry_cancelled"}
            if self.lifecycle_state() == "STOPPING":
                return {**self.status(), "started": False, "reason": "operator_stopping"}
            if self.is_running():
                return {**self.status(), "started": False, "reason": "already_running"}
            if self._starting:
                self._start_followed = True
                return {**self.status(), "started": False, "reason": "start_in_progress"}
            self._starting = True
            self._start_followed = False
            self._lifecycle_generation += 1
            generation = self._lifecycle_generation
            # No live worker or joining stop exists here. A stop during the
            # probe will set this again and invalidate this start's generation.
            self._stop.clear()
        try:
            reachable = self.any_lung_reachable()
            approved = not self._blackwell_only or (reachable and self._blackwell.approved())
        except BaseException:
            with self._lock:
                self._starting = False
                self._start_followed = False
            raise
        with self._lock:
            self._starting = False
            followed, self._start_followed = self._start_followed, False
            if respect_operator_hold and self._operator_hold:
                return {**self.status(), "started": False, "reason": "operator_stop_requested"}
            if cancel is not None and cancel.is_set() and not followed:
                return {**self.status(), "started": False, "reason": "retry_cancelled"}
            if generation != self._lifecycle_generation or self._stop.is_set():
                return {**self.status(), "started": False, "reason": "start_cancelled_by_stop"}
            if self._blackwell_only and not self._blackwell.is_current():
                return {**self.status(), "started": False, "reason": "access_configuration_error"}
            if not reachable:
                return {**self.status(), "started": False, "reason": "no_lung_reachable"}
            if not approved or (self._blackwell_only and not _govern_enabled()):
                return {**self.status(), "started": False, "reason": "governance_denied"}
            self._started_at = time.time()
            worker = threading.Thread(target=self._run, name="szl-energy-operator", daemon=True)
            self._thread = worker
            try:
                worker.start()
            except BaseException:
                if not worker.is_alive():
                    self._thread = None
                raise
            return {**self.status(), "started": True}

    def stop(self, join_timeout: float = 10.0, *, operator_request: bool = False) -> dict:
        with self._lock:
            if operator_request:
                self._operator_hold = True
            self._stop.set()
            self._lifecycle_generation += 1
            if self._stop_joining:
                return self.status()
            worker = self._thread
            self._stop_joining = True
        try:
            # Never hold the state lock while a worker finishes, and never join
            # the current worker if a subscriber requests its own shutdown.
            if worker is not None and worker is not threading.current_thread():
                worker.join(timeout=join_timeout)
        finally:
            with self._lock:
                try:
                    if self._thread is worker and (worker is None or not worker.is_alive()):
                        self._thread = None
                        self._persist()
                        for key in self._node_status:
                            if self._node_status[key] in ("computing", "computing (STUB)"):
                                self._node_status[key] = "idle"
                    # A timed-out worker remains owned and STOPPING. Neither its
                    # stop flag nor its handle may be cleared by another start.
                finally:
                    self._stop_joining = False
        return self.status()

    def operator_start(self) -> dict:
        """An operator's explicit start: releases any stop hold, then the lung-gated start."""
        return self.start(operator_request=True)

    def operator_stop(self) -> dict:
        """An operator's explicit stop: held until the next explicit start or restart."""
        return self.stop(operator_request=True)

    def operator_hold_active(self) -> bool:
        with self._lock:
            return self._operator_hold

    def _blackwell_cycle(self, *, probe_only: bool) -> bool | list[dict]:
        """Inventory and authenticated counters first. Never fall through to the Ollama loop."""
        node = self._blackwell
        if not node or (not probe_only and self._stop.is_set()):
            return False if probe_only else []
        try:
            before = node.probe()
            node.require_current()
            if probe_only:
                _record_probe(node.base_url, True, "ok")
                return True
            approved = node.approved()
            node.require_current()
            if not approved or not _govern_enabled():
                with self._lock:
                    self._node_status[node.name] = "DEGRADED"
                    self._work_mode_reason = "governance_denied"
                    self._last_power_w = None
                return []
            if self._stop.is_set():
                return []
            start = time.time()
            tokens = node.generate()
            end = time.time()
            # Check every observation, including polls made before the exporter
            # has caught up. A later endpoint cannot repair a broken sequence.
            previous = before["gpu_readings"][0]
            deadline = time.monotonic() + 6.0
            while True:
                node.require_current()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                after = node.sample(timeout=min(remaining, 4.0))
                node.require_current()
                # A socket timeout does not bound the complete read and validation.
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                current = after["gpu_readings"][0]
                if not _blackwell_counter_continuous(previous, current):
                    raise ValueError("discontinuous GPU counter")
                previous = current
                if after["exporter_last_seen_ts"] >= end:
                    break
                if self._stop.wait(min(0.25, remaining)):
                    return []
            delta = _counter_window_joules(before, after, job_start_ts=start, job_end_ts=end)
            if delta is None:
                raise ValueError("invalid window")
            # Recheck after the final counter poll, before recording any success.
            node.check_inventory()
            node.require_current()
            governance = _govern_turn("generate", _BLACKWELL_PROMPT + "\nREADY", node.model, node.name)
            node.require_current()
        except (ValueError, OSError, http.client.HTTPException, ImportError,
                OverflowError, RecursionError) as exc:
            changed = isinstance(exc, _BlackwellBindingChanged)
            reason = "access_configuration_error" if changed else _probe_failure_reason(exc)
            _record_probe(node.base_url, False, reason)
            with self._lock:
                if changed:
                    self._work_mode_reason = reason
                self._node_status[node.name] = "DEGRADED"
                self._last_power_w = None
            return False if probe_only else []
        _record_probe(node.base_url, True, "ok")
        rec = self._commit(node.name, node.model, "generate", tokens, end - start,
                           after, delta, exporter_before_sample=before, job_start_ts=start,
                           job_end_ts=end, governance=governance)
        with self._lock:
            self._node_status[node.name] = "computing"
            self._work_mode_reason = "bounded private chat sweep"
            self._last_power_w = after["power_w_sample"]
        self._persist()
        return [rec.to_dict()]

    def run_once(self) -> list[dict]:
        """Run exactly ONE dispatch sweep across all nodes (one job each, or stub).

        Used by tests and the loop body. Returns the list of JobRecord dicts produced
        this sweep. Honest: an unreachable node yields NO record (DEGRADED), never a fake."""
        if self._blackwell_only:
            return self._blackwell_cycle(probe_only=False)
        produced: list[dict] = []
        meter = _fetch_joule_meter()
        self._update_grid_price(meter)
        # ENERGY HARNESS: decide the work mode for this sweep from the harvest posture
        # the loop already fetches (grid price + should_soak). Stored honestly; the
        # modulation below only does what this mode says.
        work_mode, reason = self._resolve_posture()
        with self._lock:
            self._work_mode = work_mode
            self._work_mode_reason = reason
        soak_batch = _soak_batch_size() if work_mode == WORK_MODE_SOAK else 0
        any_reachable = False
        for node in self.nodes:
            if self._stop.is_set():
                break
            catalog: list[frozenset[str]] = []
            if not _probe_node(node, catalog):
                # Honest distinction: a standby node (configured but intentionally not
                # started) reads "standby"; a node expected up but failed is DEGRADED.
                # Neither produces a job/joule — unreachable is never faked as computing.
                with self._lock:
                    self._catalog_blocks.pop(node.name, None)
                    self._node_status[node.name] = "standby" if node.standby else "DEGRADED"
                continue
            any_reachable = True
            blocked = []
            if node.require_catalog:
                blocked = [kind for kind, model in (("generate", node.gen_model),
                                                    ("embed", node.embed_model))
                           if not catalog or model not in catalog[0]]
            with self._lock:
                if blocked:
                    self._node_status[node.name] = "DEGRADED"
                    self._catalog_blocks[node.name] = [
                        {"node": _NODE_PUBLIC_NAMES.get(node.name, "other"), "kind": kind,
                         "reason": "model_not_advertised" if catalog else "catalog_unavailable",
                         "observed_at": _now_iso()} for kind in blocked
                    ]
                else:
                    self._catalog_blocks.pop(node.name, None)
                    self._node_status[node.name] = "computing"
            for kind in ("generate", "embed"):
                if kind in blocked:
                    continue
                if self._stop.is_set():
                    break
                rec = self._run_real_job(node, kind)
                if rec is not None:
                    produced.append(rec)
            # SOAK modulation: drain extra corpus backlog on this node (gentle, capped,
            # honest no-op when the backlog is empty). THROTTLE/BASELINE add no batch.
            if soak_batch and "embed" not in blocked and not self._stop.is_set():
                produced.extend(self._run_corpus_embed_batch(node, soak_batch))
        # No reachable node at all → faithful stub (clearly marked), if allowed.
        if not any_reachable and self.allow_stub and not self._stop.is_set():
            self._stub_mode = True
            for kind in ("generate", "embed"):
                if self._stop.is_set():
                    break
                rec = self._run_stub_job(kind)
                if rec is not None:
                    produced.append(rec)
        elif any_reachable:
            self._stub_mode = False
        # DEMO-WARM: keep the demo RAG queries' embeddings precomputed so the demo's
        # first query is instant. Cheap + idempotent (only embeds uncached queries);
        # skipped under THROTTLE except for whatever is already warm. Honest no-op
        # when no embedding model is present.
        if work_mode != WORK_MODE_THROTTLE and not self._stop.is_set():
            rag = self._get_rag()
            if rag is not None:
                try:
                    rag.warm_demo_queries()
                except Exception:  # noqa: BLE001 — warming is best-effort, never fatal
                    pass
        # Commit once per sweep, including calls made outside the worker.
        self._persist()
        return produced

    def _run(self) -> None:
        """Run sweeps with interruptible backoff during an outage."""
        empty_sweeps = 0
        try:
            while not self._stop.is_set():
                produced = self.run_once()
                # The private worker saves a completed job itself. Failed
                # preflights return early, before the ordinary sweep's save.
                if self._blackwell_only and not produced:
                    self._persist()
                empty_sweeps = 0 if produced else min(6, empty_sweeps + 1)
                # Backpressure: gentle inter-sweep sleep, interruptible by stop().
                # THROTTLE genuinely backs the loop off (longer sleep) so an expensive
                # grid window is honored, not just labeled.
                sleep_s = self.job_interval_s
                if self._work_mode == WORK_MODE_THROTTLE:
                    sleep_s = self.job_interval_s * _throttle_sleep_mult()
                # Never shorten the existing grid throttle or configured interval.
                # No model response means no jobs. Retry in 1, 2, 4, 8, 16, 30 s.
                if empty_sweeps:
                    sleep_s = max(sleep_s, min(30.0, 2.0 ** (empty_sweeps - 1)))
                self._stop.wait(sleep_s)
        finally:
            with self._lock:
                # A timed-out stop leaves this worker responsible for eventual
                # cleanup. Keep its handle until is_alive() becomes false; only
                # the worker still owned by this daemon may clear node activity.
                if self._thread is threading.current_thread():
                    for key in self._node_status:
                        if self._node_status[key] in ("computing", "computing (STUB)"):
                            self._node_status[key] = "idle"
                self._persist()

    # -- useful work + RAG write ------------------------------------------
    def _get_rag(self):
        """Lazily import + cache the live RAG module (or None). Never raises."""
        if not self._rag_checked:
            self._rag = _import_org_rag()
            self._rag_checked = True
        return self._rag

    def _pick_corpus_embed_job(self) -> tuple[str, Optional[str]]:
        """Choose the text for an embed job. When useful work is enabled AND the RAG
        index has a real embedder + an un-embedded corpus chunk, return that chunk's
        (body, chunk_id) so the job does USEFUL WORK whose vector we then write into
        the live index. Otherwise honest fallback to a canned _EMBED_TEXTS string
        (rag_chunk_id=None), which is real inference on throwaway content — clearly
        distinguishable in the record (useful_work=False)."""
        canned = _EMBED_TEXTS[self._state.seq % len(_EMBED_TEXTS)]
        if not _useful_work_enabled():
            return canned, None
        rag = self._get_rag()
        if rag is None:
            return canned, None
        try:
            if rag.corpus_embedder() is None:
                # No real embedding model in this runtime → cannot do honest useful
                # work; fall back to canned text rather than fabricate a corpus embed.
                return canned, None
            pending = rag.next_unembedded_chunks(limit=1)
        except Exception:  # noqa: BLE001
            return canned, None
        if not pending:
            return canned, None
        chunk = pending[0]
        body = (chunk.get("body") or "").strip()
        if not body:
            return canned, None
        return body, chunk.get("chunk_id")

    def _store_rag_vector(self, rag_chunk_id: str, vec: list[float]) -> bool:
        """Write a REAL embedding produced by an embed job into the live RAG dense
        index. Honest: a failure (no RAG / refusal / store error) never affects the
        job's joule label or billable energy — it only means the index didn't grow.
        Returns True iff a vector was actually stored."""
        rag = self._get_rag()
        if rag is None or not rag_chunk_id or not vec:
            return False
        try:
            res = rag.embed_and_store_chunk(rag_chunk_id, list(vec))
        except Exception:  # noqa: BLE001
            return False
        if res.get("ok"):
            with self._lock:
                self._state.rag_vectors_written += 1
            return True
        return False

    # -- energy harness: posture -> work_mode -----------------------------
    def _resolve_posture(self) -> tuple[str, str]:
        """Decide the work mode for this sweep + an HONEST one-line reason.

        Inputs (best-effort, never raise):
          - grid price (EUR/MWh) read from the meter totals into self._grid_price_eur_mwh,
          - harvest posture (should_soak / wasted renewable surplus / renewable share)
            from a11oy_harvest_endpoints.handle_posture() IF importable,
          - an optional forced override (A11OY_ENERGY_FORCE_POSTURE) for demos/tests.

        Modes: 'throttle' (grid price expensive — defer batch, protect cost),
        'soak' (wasted renewable surplus available — drain corpus backlog), else
        'baseline'. THROTTLE wins over SOAK (cost protection first). Never claims a
        soak/throttle that didn't happen — this only DECIDES; run_once APPLIES it."""
        forced = (os.environ.get(FORCE_POSTURE_ENV) or "").strip().lower()
        # Grid price posture from the latest meter reading.
        price = self._grid_price_eur_mwh
        thr = _price_expensive_threshold()
        if price is None:
            grid_posture = "unknown"
        elif price >= thr:
            grid_posture = "expensive"
        else:
            grid_posture = "normal"
        # Harvest posture (should_soak / renewable share) — optional live feed that can
        # hit a slow external network. It is refreshed at most once per TTL AND only on
        # a background thread, so it NEVER blocks dispatch: this sweep always uses the
        # value cached from a prior refresh (None until the first one lands). A force
        # override skips the feed entirely (deterministic, no network at all).
        should_soak = self._harvest_should_soak
        renewable = self._harvest_renewable
        if not forced:
            self._maybe_refresh_harvest_posture()
        with self._lock:
            self._should_soak = should_soak
            self._grid_price_posture = grid_posture
            self._renewable_share = renewable

        if forced in (WORK_MODE_SOAK, WORK_MODE_BASELINE, WORK_MODE_THROTTLE):
            return forced, f"forced_posture={forced} (A11OY_ENERGY_FORCE_POSTURE)"
        if grid_posture == "expensive":
            return (WORK_MODE_THROTTLE,
                    f"grid_price_expensive: {price:.1f} EUR/MWh >= {thr:.1f} — "
                    f"throttling batch work to protect cost")
        if should_soak:
            extra = (f"; renewable_share={renewable:.0f}%" if renewable is not None else "")
            return (WORK_MODE_SOAK,
                    f"should_soak: wasted renewable surplus available — draining corpus "
                    f"backlog{extra}")
        return (WORK_MODE_BASELINE,
                f"baseline: grid_price_posture={grid_posture}, no soak signal")

    def _maybe_refresh_harvest_posture(self) -> None:
        """Kick off a TTL-throttled, NON-BLOCKING refresh of the harvest posture feed.

        The feed (a11oy_harvest_endpoints.handle_posture) can hit a slow external
        network, so it is NEVER called on the dispatch path — it runs on a short-lived
        daemon thread that updates the cached should_soak / renewable share for the NEXT
        sweep. At most one refresh is ever in flight, and it fires at most once per TTL.
        Honest: until the first refresh lands, should_soak stays None (no soak claimed)."""
        now = time.time()
        with self._lock:
            if self._harvest_refreshing:
                return
            if (now - self._harvest_ts) < _posture_ttl_s():
                return
            self._harvest_ts = now
            self._harvest_refreshing = True
        threading.Thread(target=self._refresh_harvest_posture,
                         name="energy-harvest-posture", daemon=True).start()

    def _refresh_harvest_posture(self) -> None:
        """Background body: fetch the harvest feed once and update the cache. Best-effort
        (any failure leaves the prior cached value); always clears the in-flight flag."""
        try:
            import a11oy_harvest_endpoints as _hv  # type: ignore
            p = _hv.handle_posture()
            if isinstance(p, dict) and p.get("ok"):
                should_soak = bool(p.get("soak_hard") or
                                   p.get("wasted_energy_available"))
                renewable = None
                for r in (p.get("readings") or []):
                    if r.get("feed", "").startswith("energy_charts_ren") and \
                            isinstance(r.get("value"), (int, float)):
                        renewable = float(r["value"])
                        break
                with self._lock:
                    self._harvest_should_soak = should_soak
                    self._harvest_renewable = renewable
        except Exception:  # noqa: BLE001 — harvest feed optional; absence stays honest
            pass
        finally:
            with self._lock:
                self._harvest_refreshing = False

    # -- per-job execution ------------------------------------------------
    def _commit(self, node_name: str, model: str, kind: str, tokens: int,
                wall_s: float, exporter_sample: Optional[dict],
                joules_measured: Optional[float], *,
                exporter_before_sample: Optional[dict] = None,
                job_start_ts: Optional[float] = None,
                job_end_ts: Optional[float] = None,
                useful_work: bool = False,
                rag_chunk_id: Optional[str] = None,
                governance: Optional[dict] = None,
                origin: str = "operator") -> JobRecord:
        verified_window = _counter_window_joules(
            exporter_before_sample, exporter_sample,
            job_start_ts=job_start_ts, job_end_ts=job_end_ts)
        # A direct NVML delta measures the *host window*, not exclusive energy
        # attributable to this job. No process isolation/exclusivity witness is
        # available here, so job billing must remain SAMPLE and nonbillable.
        label = LABEL_SAMPLE
        joules_reason = ("ATTRIBUTION_UNVERIFIED" if verified_window is not None else
                         "NO_VERIFIED_NVML_COUNTER_WINDOW")
        evidence = {}
        billable_j = None
        window_evidence = None
        if verified_window is not None:
            window_evidence = {
                "method": "NVML_COUNTER_DELTA",
                "job_start_ts": job_start_ts,
                "job_end_ts": job_end_ts,
                "gpu_windows": [
                    {"gpu_uuid": b[0], "counter_epoch": b[1],
                     "before_sample_ts": b[2], "after_sample_ts": a[2],
                     "before_cumulative_joules": b[3],
                     "after_cumulative_joules": a[3]}
                    for b, a in zip(exporter_before_sample["gpu_readings"],
                                    exporter_sample["gpu_readings"])
                ],
            }
        completed_at = _now_iso()
        with self._lock:
            self._state.seq += 1
            seq = self._state.seq
            self._state.jobs_done += 1
            self._state.tokens_total += int(tokens)
            if verified_window is not None:
                self._window_measured_jobs += 1
                self._window_joules_measured_total += verified_window
                self._last_window_measured_at = completed_at
                self._last_window_measured_ts = time.time()
            if useful_work:
                self._state.corpus_embeds += 1
            bn = self._state.by_node.setdefault(
                node_name, {"jobs": 0, "tokens": 0, "joules_measured": 0.0})
            bn["jobs"] += 1
            bn["tokens"] += int(tokens)
            if billable_j is not None:
                self._state.joules_measured_total += billable_j
                self._state.measured_jobs += 1
                self._state.measured_tokens += int(tokens)
                self._state.measured_token_joules += billable_j
                bn["joules_measured"] += billable_j
            else:
                self._state.sample_jobs += 1
        rec = JobRecord(
            node=node_name, model=model, kind=kind, tokens=int(tokens), wall_s=wall_s,
            joules_measured=billable_j,
            joules_label=label, joules_evidence=evidence, ts=completed_at, seq=seq,
            joules_reason=joules_reason,
            window_joules_measured=verified_window,
            joules_scope=("BOUNDED_METER_WINDOW" if verified_window is not None else None),
            window_evidence=window_evidence,
            useful_work=useful_work, rag_chunk_id=rag_chunk_id, governance=governance,
            origin=origin)
        self._emit(rec)
        return rec

    def submit_external_job(self, node: str, model: str, kind: str, tokens: int,
                            wall_s: float, exporter_sample: Optional[dict] = None,
                            joules_measured: Optional[float] = None) -> JobRecord:
        """Submit ONE externally-run job (e.g. a governed code-as-action cell) into the
        SAME ledger wire as the operator's own inference jobs. A caller's single
        exporter sample and claimed joules lack a verified before/after counter window,
        so energy remains SAMPLE and nonbillable. The operator->
        ledger subscribe() wire (wire_operator_to_ledger) then append_job()s it into the
        shared chain — one wire, one ledger, no parallel ledger."""
        return self._commit(node, model, kind, int(tokens), float(wall_s),
                            exporter_sample, joules_measured, origin="external")

    def _run_real_job(self, node: NodeCfg, kind: str) -> Optional[dict]:
        """Dispatch a job with fresh enclosing NVML samples, never bill its window.

        Each job gets its OWN before sample; a bounded after poll must follow job
        completion. The resulting delta includes host work outside this job, so it
        is exposed only as a measured bounded window, not attributed job energy.
        A node error → DEGRADED + None (never a fabricated job)."""
        sample_before = _exporter_sample_for_node(
            _fetch_joule_meter(), node.exporter_node)
        rag_chunk_id: Optional[str] = None
        embed_vec: list[float] = []
        dispatch_key = (node.name, "generate" if kind == "generate" else "embed")
        governed_text = ""  # the turn text handed to the governed turn (post-meter)
        t0 = time.time()
        try:
            if kind == "generate":
                prompt = _GEN_PROMPTS[self._state.seq % len(_GEN_PROMPTS)]
                tokens, completion = _ollama_generate(node.base_url, node.gen_model, prompt)
                model = node.gen_model
                # The governed turn scores the full turn (prompt + completion).
                governed_text = f"{prompt}\n{completion}".strip()
            else:
                # USEFUL WORK: embed a REAL un-embedded corpus chunk when available
                # (honest fallback to canned text otherwise). The joule meter window
                # below is identical either way — useful work changes WHAT is embedded,
                # never HOW joules are measured.
                text, rag_chunk_id = self._pick_corpus_embed_job()
                tokens, embed_vec = _ollama_embed(node.base_url, node.embed_model, text)
                model = node.embed_model
                governed_text = (text or "").strip()
        except Exception as exc:  # noqa: BLE001 — never record a failed job
            reason = _dispatch_failure_reason(exc)
            with self._lock:
                self._node_status[node.name] = "DEGRADED"
                self._dispatch_failures[dispatch_key] = {
                    "reason": reason, "observed_at": _now_iso(),
                    **_dispatch_http_status(exc),
                }
            return None
        job_end_ts = time.time()
        with self._lock:
            self._dispatch_failures.pop(dispatch_key, None)
        wall_s = job_end_ts - t0
        sample_after = (_post_job_sample(node.exporter_node, job_end_ts)
                        if sample_before is not None else None)
        if sample_after is not None and sample_after.get("power_w_sample") is not None:
            with self._lock:
                self._last_power_w = float(sample_after["power_w_sample"])
        window_joules = _counter_window_joules(
            sample_before, sample_after,
            job_start_ts=t0, job_end_ts=job_end_ts)
        # Write the REAL embedding into the live RAG dense index (useful work). A
        # store failure NEVER affects the joule label/billable energy below — it only
        # means the index did not grow this job. useful_work reflects what actually
        # happened: True only when a real corpus vector was stored.
        stored = False
        if rag_chunk_id is not None and embed_vec:
            stored = self._store_rag_vector(rag_chunk_id, embed_vec)
        # GOVERNED COMPUTE (ADDITIVE): run the completed turn through the EXISTING governed
        # turn (Λ aggregator + locked formulas + Khipu/DSSE receipt sealed into the Lake).
        # This is OUTSIDE the metered window (after meter_after) and CANNOT change the joule
        # label/billable energy — governance is metadata only. Honest: a failure yields
        # governed=False with no fabricated Λ/receipt; the job still records exactly as before.
        governance = _govern_turn(kind, governed_text, model, node.name)
        # The label is decided off the AFTER sample (the fresh reading at job end).
        rec = self._commit(node.name, model, kind, tokens, wall_s,
                            sample_after, window_joules,
                            exporter_before_sample=sample_before,
                            job_start_ts=t0, job_end_ts=job_end_ts,
                            useful_work=stored,
                            rag_chunk_id=(rag_chunk_id if stored else None),
                            governance=governance)
        return rec.to_dict()

    def _run_corpus_embed_batch(self, node: NodeCfg,
                                count: int) -> list[dict]:
        """SOAK: run up to ``count`` EXTRA corpus-embed jobs on a reachable node to
        drain the un-embedded backlog. Honest: stops early when the backlog is empty
        (degrades to a no-op — never fabricates a corpus embed), respects the stop
        flag, and meters each job exactly like a baseline embed (joule gate unchanged)."""
        produced: list[dict] = []
        for _ in range(max(0, count)):
            if self._stop.is_set():
                break
            # Only proceed while real un-embedded backlog remains.
            rag = self._get_rag()
            if rag is None:
                break
            try:
                if rag.corpus_embedder() is None or not rag.next_unembedded_chunks(limit=1):
                    break
            except Exception:  # noqa: BLE001
                break
            rec = self._run_real_job(node, "embed")
            if rec is None:
                break
            produced.append(rec)
        return produced

    def _run_stub_job(self, kind: str) -> Optional[dict]:
        """Faithful local stub job: REAL CPU work (honest wall_s/tokens) but NO meter,
        so energy is ALWAYS SAMPLE and never billable. Clearly attributed to *-stub."""
        t0 = time.time()
        if kind == "generate":
            prompt = _GEN_PROMPTS[self._state.seq % len(_GEN_PROMPTS)]
            tokens, _ = self._stub.generate(prompt)
            model = "stub-llama"
        else:
            text = _EMBED_TEXTS[self._state.seq % len(_EMBED_TEXTS)]
            tokens, _ = self._stub.embed(text)
            model = "stub-embed"
        wall_s = time.time() - t0
        # No exporter sample → label SAMPLE, joules None, never billable.
        rec = self._commit("local-stub", model, kind, tokens, wall_s, None, None)
        with self._lock:
            self._node_status["local-stub"] = "computing (STUB)"
        return rec.to_dict()

    def _update_grid_price(self, meter: Optional[dict]) -> None:
        try:
            totals = (meter or {}).get("totals") or {}
            gp = totals.get("eur_per_mwh")
            if isinstance(gp, (int, float)):
                with self._lock:
                    self._grid_price_eur_mwh = float(gp)
        except Exception:  # noqa: BLE001
            pass

    # -- status -----------------------------------------------------------
    def status(self) -> dict:
        with self._lock:
            running = self.is_running()
            uptime = (time.time() - self._started_at) if self._started_at else 0.0
            computing = [_public_node(n) for n, s in self._node_status.items()
                         if s in ("computing", "computing (STUB)")]
            degraded = [_public_node(n) for n, s in self._node_status.items() if s == "DEGRADED"]
            standby = [_public_node(n) for n, s in self._node_status.items() if s == "standby"]
            st = self._state
            legacy = st.legacy_unverified_snapshot
            max_age = window_max_age_s()
            last_ts = self._last_window_measured_ts
            window_age = (round(max(0.0, time.time() - last_ts), 3)
                          if self._window_measured_jobs > 0 and last_ts is not None else None)
            window_fresh = window_age is not None and window_age <= max_age
            return {
                "service": "energy-operator",
                "doctrine": DOCTRINE,
                "running": running,
                "lifecycle_state": self._lifecycle_state(running),
                "stub_mode": self._stub_mode,
                "jobs_done": st.jobs_done,
                "joules_measured_total": round(st.joules_measured_total, 6),
                "joules_measured_label": (LABEL_MEASURED if st.measured_jobs > 0
                                           else "UNAVAILABLE"),
                "joules_measured_reason": (
                    None if st.measured_jobs > 0 else
                    "NO_VERIFIED_EXCLUSIVE_JOB_ATTRIBUTION" if self._window_measured_jobs > 0
                    else "NO_VERIFIED_NVML_COUNTER_WINDOW"),
                "window_measured_jobs": self._window_measured_jobs,
                "window_joules_measured_total": round(self._window_joules_measured_total, 6),
                "window_joules_label": LABEL_MEASURED if window_fresh else "UNAVAILABLE",
                "window_joules_reason": (
                    None if window_fresh else
                    "NO_RECENT_VERIFIED_NVML_COUNTER_WINDOW" if self._window_measured_jobs > 0
                    else "NO_VERIFIED_NVML_COUNTER_WINDOW"),
                "window_joules_scope": "BOUNDED_METER_WINDOW",
                "window_fresh": window_fresh,
                "window_age_s": window_age,
                "window_max_age_s": max_age,
                "window_joules_note": (
                    "jobs this process bracketed by fresh NVML counter samples on the same "
                    "GPU UUID and continuity epoch; each window also includes host work "
                    "outside the job, so it is never billed or attributed as job energy. "
                    "The label is MEASURED only while the latest window is younger than "
                    "window_max_age_s, and the count restarts at zero with the process"),
                "last_window_measured_at": self._last_window_measured_at,
                "operator_hold": self._operator_hold,
                "lung_probe": self._lung_probe_view(),
                # Pre-dispatch skips do not create or clear a failed POST.
                "catalog_blocks": [dict(row) for name in sorted(self._catalog_blocks)
                                   for row in self._catalog_blocks[name]],
                # Only failed attempts since the last successful response of
                # the same kind. A probe or a different job cannot clear one.
                "dispatch_failures": [
                    {"node": _NODE_PUBLIC_NAMES.get(name, "other"), "kind": kind, **failure}
                    for (name, kind), failure in sorted(self._dispatch_failures.items())
                ],
                "legacy_unverified_state_present": legacy is not None,
                "legacy_unverified_joules_claimed": (
                    legacy.get("joules_measured_total") if isinstance(legacy, dict)
                    else None),
                "legacy_unverified_label": ("UNKNOWN" if legacy is not None else None),
                "state_persistence_status": (
                    "BLOCKED" if self._state_load_error or self._persistence_error
                    else "AVAILABLE"),
                "state_persistence_reason": (self._state_load_error or
                                              self._persistence_error),
                "joules_sample_total": round(st.joules_sample_total, 6),
                "joules_sample_label": LABEL_SAMPLE,
                "tokens_total": st.tokens_total,
                "measured_tokens": st.measured_tokens,
                "measured_token_joules": round(st.measured_token_joules, 6),
                "measured_jobs": st.measured_jobs,
                "sample_jobs": st.sample_jobs,
                "nodes_computing": computing,
                "nodes_degraded": degraded,
                "nodes_standby": standby,
                "node_status": {_public_node(n): s for n, s in self._node_status.items()},
                "by_node": {_public_node(k): _label_by_node(k, v)
                            for k, v in st.by_node.items()},
                "uptime_s": round(uptime, 3),
                "window_seconds": round(uptime, 3),
                "jobs_completed": st.jobs_done,
                "exporter_node": _public_node(next((n.exporter_node for n in self.nodes), None)),
                "power_w_sample": self._last_power_w,
                "grid_price_eur_mwh": self._grid_price_eur_mwh,
                "work_mode": self._work_mode,
                "work_mode_reason": self._work_mode_reason,
                "should_soak": self._should_soak,
                "grid_price_posture": self._grid_price_posture,
                "renewable_share": self._renewable_share,
                "corpus_embeds": st.corpus_embeds,
                "rag_vectors_written": st.rag_vectors_written,
                "harness": (
                    "work_mode reflects the posture ACTUALLY applied this sweep "
                    "(soak=drain corpus backlog faster, throttle=defer batch + back "
                    "off when grid price is expensive, baseline=normal). It is "
                    "derived from the real grid price reading + harvest posture (or "
                    "an explicit force override); a soak/throttle is never claimed "
                    "unless it was run. corpus_embeds/rag_vectors_written are the "
                    "honest counters proving useful-work embed jobs advanced the "
                    "live RAG dense index. Useful work changes WHAT is computed, "
                    "never HOW physical windows are measured; per-job attribution "
                    "remains fail-closed."
                ),
                "governed_compute": _governed_compute_summary(self._last_records),
                "recent_jobs": [_public_job(j) for j in self._last_records[-10:]],
                "exporter": ("private GPU meter via loopback forward" if self._blackwell_only
                             else _JOULE_METER_PUBLIC),
                "honesty": (
                    "joules_measured_total is billable per-job energy and remains "
                    "unavailable without exclusive attribution. A direct NVML delta "
                    "over an enclosing host window is exposed separately as "
                    "window_joules_measured, never billed as exact job energy. A node "
                    "configured as standby (intentionally not started) reads 'standby', "
                    "not DEGRADED; a node that fails when expected up is DEGRADED; neither "
                    "is ever faked as computing. STUB MODE means no GPU node was "
                    "reachable from this process; stub energy is SAMPLE by construction."
                ),
                "computed_at": _now_iso(),
            }

    def _lung_probe_view(self) -> dict:
        return _lung_probe_rows(self.nodes)

    def any_lung_reachable(self) -> bool:
        """REAL probe: True iff at least one configured GPU node answers its
        OpenAI-compatible liveness check right now. No fabrication — a node only
        counts when its endpoint actually responds successfully. Standby posture
        does NOT change reachability (a standby-but-up node is still a reachable
        lung); it only changes how an UNREACHABLE node is labeled in status."""
        if self._blackwell_only:
            return self._blackwell_cycle(probe_only=True)
        for node in self.nodes:
            if _probe_node(node, []):
                return True
        return False

    def install_signal_handlers(self) -> None:
        """Optional: graceful SIGINT/SIGTERM → stop(). Main-thread only (never raises)."""
        def _handler(signum, frame):  # noqa: ANN001
            self.stop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handler)
            except Exception:  # noqa: BLE001 — non-main-thread / unsupported platform
                pass


# Module-level singleton the endpoints drive (one operator per process).
_OPERATOR: Optional[OperatorDaemon] = None
_OPERATOR_LOCK = threading.Lock()


def get_operator() -> OperatorDaemon:
    global _OPERATOR
    with _OPERATOR_LOCK:
        if _OPERATOR is None:
            _allow_stub = os.environ.get("A11OY_ENERGY_ALLOW_STUB", "0") not in ("0", "false", "False", "")
            _OPERATOR = OperatorDaemon(allow_stub=_allow_stub)
        return _OPERATOR


def handle_status() -> dict:
    """Module-level status accessor for in-process readers (Dev3 projection)."""
    return get_operator().status()


# ---------------------------------------------------------------------------
# Auto-start on boot (Doctrine v11 — honest: lung-gated, never faked).
# ---------------------------------------------------------------------------
# Env flag gating the boot auto-start. Defaults ON ("1"). Set to "0"/"false" to
# disable (e.g. a box that should stay idle until a manual press-play).
A11OY_ENERGY_AUTOSTART_ENV = "A11OY_ENERGY_AUTOSTART"
A11OY_ENERGY_OPERATOR_REQUIRED_ENV = "A11OY_ENERGY_OPERATOR_REQUIRED"


def autostart_enabled() -> bool:
    """Private Blackwell work always requires explicit operator start."""
    return (not _blackwell_only() and
            os.environ.get(A11OY_ENERGY_AUTOSTART_ENV, "1").strip().lower()
            not in ("0", "false", "no", "off", ""))


def operator_required() -> bool:
    """Return whether deployment readiness requires this capability."""
    return (os.environ.get(A11OY_ENERGY_OPERATOR_REQUIRED_ENV, "0").strip().lower()
            not in ("0", "false", "no", "off", ""))


def autostart_if_lung_reachable() -> dict:
    """Boot hook: auto-press-play the operator loop, but ONLY when honest to do so.

    The loop is started iff BOTH hold:
      - autostart is enabled (A11OY_ENERGY_AUTOSTART, default ON), AND
      - at least one GPU lung answers a REAL liveness probe right now.

    If zero lungs are reachable we stay CLEANLY IDLE (running stays false) — we
    never fabricate a running loop or a joule against a node that didn't compute.
    Idempotent: a no-op if the loop is already running. Returns a small report
    dict (also reflected in the daemon status) so the boot log is honest.
    """
    op = get_operator()
    if not autostart_enabled():
        return {"autostarted": False, "reason": "autostart_disabled",
                "running": op.is_running()}
    result = op.start()
    started = result["started"]
    return {"autostarted": started,
            "reason": "lung_reachable" if started else result["reason"],
            "running": result["running"]}


# The boot hook above runs once. A lung that comes up after boot (a home GPU waking,
# a tunnel reconnecting) would otherwise leave the loop stopped until someone pressed
# play by hand. The retry repeats the SAME lung-gated start on a bounded interval; it
# honors the global off switch and never overrides an operator's explicit stop.
A11OY_ENERGY_AUTOSTART_RETRY_ENV = "A11OY_ENERGY_AUTOSTART_RETRY_S"
_AUTOSTART_RETRY_DEFAULT_S = 300.0
_AUTOSTART_RETRY_MIN_S = 60.0
_AUTOSTART_RETRY_MAX_S = 3600.0
_WATCHDOG_LOCK = threading.Lock()
_WATCHDOG_THREAD: Optional[threading.Thread] = None
_WATCHDOG_STOP: Optional[threading.Event] = None


def autostart_retry_interval_s() -> Optional[float]:
    """Retry interval in seconds, or None when the retry is disabled."""
    raw = (os.environ.get(A11OY_ENERGY_AUTOSTART_RETRY_ENV) or "").strip().lower()
    if raw in ("0", "off", "false", "no", "disabled"):
        return None
    if not raw:
        return _AUTOSTART_RETRY_DEFAULT_S
    try:
        value = float(raw)
    except ValueError:
        return _AUTOSTART_RETRY_DEFAULT_S
    if not math.isfinite(value):
        return _AUTOSTART_RETRY_DEFAULT_S
    if value <= 0:
        return None
    return min(_AUTOSTART_RETRY_MAX_S, max(_AUTOSTART_RETRY_MIN_S, value))


def autostart_retry_once(op: Optional[OperatorDaemon] = None, *,
                         cancel: Optional[threading.Event] = None) -> dict:
    """One retry decision. Starts the loop only through the lung-gated start(). A set
    cancel event (the watchdog's stop) refuses the retry, even after its probe."""
    op = op if op is not None else get_operator()
    running = op.is_running()
    if cancel is not None and cancel.is_set():
        return {"attempted": False, "started": False,
                "reason": "retry_cancelled", "running": running}
    if not autostart_enabled():
        return {"attempted": False, "started": False,
                "reason": "autostart_disabled", "running": running}
    if op.operator_hold_active():
        return {"attempted": False, "started": False,
                "reason": "operator_stop_requested", "running": running}
    lifecycle = op.lifecycle_state()
    if lifecycle == "RUNNING":
        return {"attempted": False, "started": False,
                "reason": "already_running", "running": True}
    if lifecycle in ("STARTING", "STOPPING"):
        return {"attempted": False, "started": False,
                "reason": lifecycle.lower(), "running": running}
    if cancel is None:
        result = op.start(respect_operator_hold=True)
    else:
        result = op.start(respect_operator_hold=True, cancel=cancel)
    started = bool(result.get("started"))
    return {"attempted": True, "started": started,
            "reason": "lung_reachable" if started else result.get("reason"),
            "running": bool(result.get("running"))}


def start_autostart_watchdog(interval_s: Optional[float] = None) -> dict:
    """Schedule the retry on a daemon thread (idempotent). The first retry waits one
    interval, because the boot hook has just made the first attempt."""
    global _WATCHDOG_THREAD, _WATCHDOG_STOP
    if interval_s is None:
        interval = autostart_retry_interval_s()
    else:
        try:
            interval = float(interval_s)
        except (TypeError, ValueError):
            interval = None
        if interval is not None and (not math.isfinite(interval) or interval <= 0):
            interval = None
    if interval is None:
        return {"started": False, "reason": "retry_disabled", "interval_s": None}
    with _WATCHDOG_LOCK:
        if _WATCHDOG_THREAD is not None and _WATCHDOG_THREAD.is_alive():
            return {"started": False, "reason": "already_scheduled", "interval_s": interval}
        stop = threading.Event()

        def _loop() -> None:
            while not stop.wait(interval):
                try:
                    autostart_retry_once(cancel=stop)
                except Exception:  # noqa: BLE001 — a failed retry waits for the next one
                    pass

        worker = threading.Thread(target=_loop, name="szl-energy-autostart-retry",
                                  daemon=True)
        _WATCHDOG_STOP = stop
        _WATCHDOG_THREAD = worker
        worker.start()
    return {"started": True, "reason": "retry_scheduled", "interval_s": interval}


def stop_autostart_watchdog(timeout: float = 5.0) -> bool:
    """Cancel the retry thread, waiting at most ``timeout`` seconds in total. True
    once the thread this call stopped has exited. A retry that is still probing
    finishes its probe but can no longer start the loop unless another start
    joined it while it probed."""
    global _WATCHDOG_THREAD, _WATCHDOG_STOP
    deadline = time.monotonic() + max(0.0, float(timeout))
    with _WATCHDOG_LOCK:
        worker, stop = _WATCHDOG_THREAD, _WATCHDOG_STOP
        _WATCHDOG_THREAD = None
        _WATCHDOG_STOP = None
        if stop is not None:
            stop.set()
    op = _OPERATOR
    if stop is not None and op is not None:
        # A retry already inside start()'s commit section finishes it before this
        # returns; a retry reaching that section later sees the cancel. The wait
        # shares the deadline because a persist (fsync) can hold the same lock.
        if op._lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            op._lock.release()
    if worker is not None and worker is not threading.current_thread():
        worker.join(timeout=max(0.0, deadline - time.monotonic()))
        return not worker.is_alive()
    return True


def readiness() -> dict:
    """Return separate capability and deployment-readiness truth.

    ``ready`` describes the operator capability and is true only while the loop
    runs with no pending stop. ``service_ready`` controls the host contract: an explicitly
    optional, unreachable operator degrades the host without removing it from
    service. A reachable-but-stopped loop always fails readiness because that is
    the redeploy-stall failure this guard exists to catch.
    """
    op = get_operator()
    lifecycle = op.status()
    running = lifecycle["running"]
    stopping = lifecycle["lifecycle_state"] == "STOPPING"
    lung = op.any_lung_reachable()
    required = operator_required()
    hold = getattr(op, "operator_hold_active", None)
    if stopping:
        state = "stopping"
        reason = "operator_stopping"
        service_ready = False
    elif running:
        state = "ready"
        reason = "ok"
        service_ready = True
    elif lung:
        state = "stopped"
        reason = "operator_stopped_while_lung_reachable"
        service_ready = False
    else:
        state = "unavailable"
        reason = ("required_lung_unreachable" if required
                  else "optional_lung_unreachable")
        service_ready = not required
    return {
        "service": "energy-operator",
        "ready": running and not stopping,
        "service_ready": service_ready,
        "required": required,
        "state": state,
        "operator_running": running,
        "lung_reachable": lung,
        "lung_probe": _lung_probe_rows(getattr(op, "nodes", None)),
        "autostart_enabled": autostart_enabled(),
        "autostart_retry_s": autostart_retry_interval_s(),
        "operator_hold": bool(hold()) if callable(hold) else False,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# Registration — dual-register under /api/{ns}/v1/energy/operator/* AND
# /v1/energy/operator/* (mirrors the add_api_route pattern used across the repo).
# ---------------------------------------------------------------------------
def register(app, ns: str = "a11oy") -> dict:
    from fastapi import Request
    from fastapi.responses import JSONResponse

    op = get_operator()

    def _start(request: Request):  # noqa: ANN202
        return JSONResponse(op.operator_start())

    def _stop(request: Request):  # noqa: ANN202
        return JSONResponse(op.operator_stop())

    async def _status():  # noqa: ANN202
        return JSONResponse(op.status())

    def _route_check():
        return JSONResponse(_blackwell_route_snapshot(), headers={"Cache-Control": "no-store"})

    prefixes = [f"/api/{ns}/v1/energy/operator", "/v1/energy/operator"]
    routes: list[str] = []
    for p in prefixes:
        app.add_api_route(f"{p}/start", _start, methods=["POST"], include_in_schema=True)
        app.add_api_route(f"{p}/stop", _stop, methods=["POST"], include_in_schema=True)
        app.add_api_route(f"{p}/status", _status, methods=["GET"], include_in_schema=True)
        app.add_api_route(f"{p}/blackwell-route", _route_check, methods=["GET"], include_in_schema=True)
        routes.extend([f"{p}/start", f"{p}/stop", f"{p}/status", f"{p}/blackwell-route"])

    print(f"[{ns}] szl_energy_operator routes registered "
          f"(press-play operator, {len(routes)} routes)", flush=True)
    return {"ok": True, "ns": ns, "routes": routes}


# ---------------------------------------------------------------------------
# No-server self-test (proves honesty gates without a live GPU).
# ---------------------------------------------------------------------------
def _selftest() -> dict:
    import tempfile
    out: dict = {}
    now = 1_000_000.0

    # (a) Fresh source-bound counter sample for 'betterwithage'.
    meter = {"engines": [{"engine": "betterwithage", "joules": 78369.586,
                          "gpus": [{"power_w": 9.74, "live": True,
                                    "gpu_uuid": "GPU-selftest",
                                    "counter_epoch": "selftest-segment",
                                    "sample_ts": now - 1,
                                    "joules_method": "NVML_COUNTER_DELTA",
                                    "joules": 78369.586}]}],
             "totals": {"joules": 78369.586, "eur_per_mwh": 62.08}}
    s = _exporter_sample_for_node(meter, "betterwithage", now=now)
    assert s is not None and _label_upper(s, now=now) == LABEL_MEASURED, s
    out["fresh_sample_measured"] = True

    # (b) Missing node => no sample => SAMPLE label (never fabricated).
    assert _exporter_sample_for_node(meter, "ghost-node", now=now) is None
    assert _label_upper(None, now=now) == LABEL_SAMPLE
    out["missing_node_sample"] = True

    # (c) Stub mode: no reachable node, stub does real work, energy SAMPLE, not billable.
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "ledger.json")
        op = OperatorDaemon(
            nodes=[NodeCfg("rtx-betterwithage", "http://192.0.2.1:11434/v1",
                           "llama3.1:8b", "bge-large", "betterwithage")],
            state_path=path, stub_work=5000)
        produced = op.run_once()
        assert len(produced) >= 2, produced  # generate + embed stub jobs
        assert op._stub_mode is True
        st = op.status()
        assert st["jobs_done"] >= 2 and st["tokens_total"] > 0, st
        assert st["joules_measured_total"] == 0.0, st  # stub energy never billable
        # status() scrubs the raw tailnet hostname at egress -> public display name.
        assert _public_node("rtx-betterwithage") in st["nodes_degraded"], st  # unreachable => DEGRADED
        out["stub_real_work_no_billable_joules"] = True

        # (d) Restart resumes from persisted ledger.
        op2 = OperatorDaemon(nodes=op.nodes, state_path=path, stub_work=5000)
        assert op2.status()["jobs_done"] == st["jobs_done"], "restart must resume counts"
        out["restart_resumes_state"] = True

    # (e) Synthetic counter window remains nonbillable without job attribution.
    with tempfile.TemporaryDirectory() as d:
        op = OperatorDaemon(nodes=[], state_path=os.path.join(d, "l.json"))
        t = time.time() - 2
        before = _exporter_sample_for_node({"engines": [{"engine": "betterwithage",
            "gpus": [{"gpu_uuid": "GPU-selftest", "counter_epoch": "selftest-segment",
                      "sample_ts": t, "joules_method": "NVML_COUNTER_DELTA",
                      "live": True, "joules": 100.0}]}]}, "betterwithage")
        after = _exporter_sample_for_node({"engines": [{"engine": "betterwithage",
            "gpus": [{"gpu_uuid": "GPU-selftest", "counter_epoch": "selftest-segment",
                      "sample_ts": t + 1, "joules_method": "NVML_COUNTER_DELTA",
                      "live": True, "joules": 112.5}]}]}, "betterwithage")
        rec = op._commit("betterwithage", "llama3.1:8b", "generate", 42, 1.5,
                         after, 12.5, exporter_before_sample=before,
                         job_start_ts=t + 0.25, job_end_ts=t + 0.75)
        assert rec.joules_label == LABEL_SAMPLE and rec.joules_measured is None, rec
        assert rec.window_joules_measured == 12.5, rec
        assert op.status()["joules_measured_total"] == 0.0
        out["bounded_window_nonbillable"] = True

    return out


if __name__ == "__main__":
    import sys as _sys
    print("=" * 70)
    print("szl_energy_operator — self-test (honesty gates, no live GPU)")
    print("=" * 70)
    res = _selftest()
    print(json.dumps(res, indent=2))
    ok = all(res.values())
    print("\nSELFTEST", "PASS" if ok else "FAIL")
    _sys.exit(0 if ok else 1)
