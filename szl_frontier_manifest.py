#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
# Doctrine v11 LOCKED · Λ = Conjecture 1
"""szl_frontier_manifest.py — SZL Frontier Manifest: one honest roll-up of the
whole governed-provenance ecosystem.

GET /api/a11oy/v1/frontier/manifest returns a single composed view of every live
capability as a labeled tile. The manifest is REAL data pulled IN-PROCESS from the
already-wired surfaces — it never fabricates a status, joule, receipt, or label:

  * energy operator  — szl_energy_operator.handle_status()      (MEASURED bounded windows)
  * energy ledger    — szl_energy_ledger.handle_ledger()         (tamper-evident chain)
  * energy provenance— szl_energy_provenance summary             (hash-bound window entries)
  * UDS bundle sig   — szl_uds_fleet narrative (cosign+Rekor pattern)  (label honest)
  * orbital tier     — szl_orbital_topology / _projection         (MODELED roadmap)
  * compute fabric   — szl_backend_hardening.probe_fabric_pool()  (REAL reachability)
  * governance       — szl_restraint.info()                       (codified doctrine)

Each tile carries:
  - name, category
  - status      : human string (OK / DEGRADED / IDLE / MODELED / ROADMAP / UNAVAILABLE)
  - label       : the honesty label — MEASURED | MODELED | ROADMAP | SAMPLE
  - operational_readiness: versioned explanation of the same decision used by the
    summary, with its bounded predicate, reason codes, and source availability.
    This read-only projection does not authorize execution or verify source links.
  - provenance  : a pointer to where the evidence lives (ledger chain head, the
                  /energy/provenance head hash, the Rekor/cosign verify path for the
                  signed bundle, the MODELED orbital endpoints, the live compute-pool
                  probe path) — so a reader can go check the real artifact.

DOCTRINE v11 (this surface is a roll-up — be ruthless about honesty):
  - A label is NEVER upgraded. Orbital stays MODELED/ROADMAP. The energy operator and
    the provenance chain are MEASURED only within the BOUNDED_METER_WINDOW scope: a
    verified NVML counter window over a bounded host window. Billable per-job energy
    keeps its own label and stays unavailable without exclusive attribution;
    SAMPLE/stub energy is never relabeled.
  - reachable / running / survives_redeploy are REAL-PROBE-ONLY booleans — they are
    read straight from the live surface, never set true by this module.
  - If a sub-source raises or is down, its tile says so honestly
    (label "UNAVAILABLE", ok:false, the error) — we degrade the tile, never the truth,
    and the manifest as a whole still returns 200 with the surviving tiles.
  - The composite inference-provenance capability is UNAVAILABLE until a real governed
    action has minted an artifact. A read never creates one and an unminted capability is
    never presented as operational merely because its source module is reachable.
  - Runtime readiness gates only on tiles whose bounded predicate a live runtime can
    actually satisfy. A capability that is by design never runtime-satisfiable on
    this surface (the MODELED orbital tier; UDS attestation verification that lives
    in the uds-sign-release workflow rather than in this feed) reports
    operational_evidence.runtime_satisfiable=False plus an expectation, is listed in
    summary.operational_readiness.not_runtime_verifiable, and never blocks readiness.
    A capability whose predicate IS runtime-satisfiable still blocks until its own
    evidence verifies. Ownership that a transport probe cannot verify stays a
    documented field, never a permanent blocker.

The manifest keeps source availability, transport observations, and verified runtime
artifacts distinct. A signing workflow or a reachable socket does not establish a
verified bundle or successful model inference.
"""
from __future__ import annotations

import datetime
import json
import math
import sys
import threading
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Callable

# Honesty-label vocabulary (doctrine v11). Tests grep these exact strings.
MEASURED = "MEASURED"
MODELED = "MODELED"
ROADMAP = "ROADMAP"
SAMPLE = "SAMPLE"
UNAVAILABLE = "UNAVAILABLE"

_API = "/api/a11oy/v1"
_CAPABILITY_READINESS_SCHEMA = "szl.frontier.capability-readiness.v1"

# UNIVERSAL Khipu verifier (judge-facing audit layer, szl_khipu_verify). A reader
# pastes ANY receipt digest from ANY organ and gets a COMPUTED integrity
# PASS|FAIL|NOT_FOUND (SHA3-256 seal recompute + prev-link re-walk to genesis).
# This is the REAL endpoint each verifiable tile's `verify` field points to. Only
# tiles whose receipts genuinely live in a shared szl_khipu organ DAG (immune,
# materials, kverify, provenance/composite, sda, nemo_agents) point here; tiles on
# their OWN chain (the energy ledger / energy-provenance chains) keep their own
# verify surface — we never point a tile at an endpoint that would not really
# verify it. Khipu = Conjecture 2 (integrity REAL; BFT/consensus is the conjecture).
_KHIPU_VERIFY = f"{_API}/khipu/verify"
_KHIPU_VERIFY_PATH = f"{_API}/khipu/verify/{{digest}}"
_KHIPU_ORGANS = f"{_API}/khipu/organs"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _tile(name: str, category: str, status: str, label: str,
          provenance: dict, ok: bool = True, **extra: Any) -> dict:
    """A single capability tile. `provenance` points at where the real evidence lives."""
    t = {
        "name": name,
        "category": category,
        "status": status,
        "label": label,
        "ok": ok,
        "provenance": provenance,
    }
    t.update(extra)
    return t


def _safe(fn: Callable[[], dict]) -> tuple[dict | None, str | None]:
    """Run a tile builder; never let one bad sub-source 500 the whole manifest."""
    try:
        tile = fn()
        if not isinstance(tile, dict):
            raise TypeError("capability source did not return an object")
        # JSONResponse rejects non-finite values and non-JSON objects. Isolate a
        # malformed source here so a bad measurement cannot hide sibling tiles.
        json.dumps(tile, allow_nan=False)
        return tile, None
    except Exception as exc:  # noqa: BLE001 — degrade the tile honestly, never the manifest
        return None, str(exc)


def _unavailable_tile(name: str, category: str, provenance: dict, err: str) -> dict:
    """Honest down-tile: a sub-source raised. Say so — never fabricate an OK status."""
    return _tile(name, category, status="UNAVAILABLE", label=UNAVAILABLE,
                 provenance=provenance, ok=False,
                 note=f"sub-source unavailable; reported honestly, not faked: {err}",
                 error=err)


def _tile_operational_readiness(tile: dict) -> tuple[bool, list[str]]:
    """Derive runtime readiness from tile evidence without upgrading its label.

    A source can answer while its operator is stopped, its chain is empty, its
    hardware is unreachable, or its required artifact has not been minted.
    Reachability is therefore reported separately from operational readiness.
    """
    reasons: list[str] = []
    label = str(tile.get("label") or UNAVAILABLE).upper()
    status = str(tile.get("status") or "").upper()
    evidence = tile.get("operational_evidence")

    # Absence of a negative is not positive evidence. Every ready tile must name
    # its exact bounded predicate and report that predicate satisfied.
    if not isinstance(evidence, dict):
        reasons.append("explicit_operational_evidence_missing")
    else:
        predicate = evidence.get("predicate")
        if not isinstance(predicate, str) or not predicate.strip():
            reasons.append("explicit_operational_predicate_missing")
        if evidence.get("satisfied") is not True:
            evidence_reasons = evidence.get("reasons")
            if isinstance(evidence_reasons, list) and evidence_reasons:
                for reason in evidence_reasons:
                    reasons.append(reason if isinstance(reason, str) and reason.strip()
                                   else "invalid_operational_evidence_reason")
            else:
                reasons.append("explicit_operational_evidence_not_satisfied")

    if not tile.get("ok", True):
        reasons.append("source_unavailable")
    if label in {UNAVAILABLE, MODELED, ROADMAP, SAMPLE}:
        reasons.append(f"label_{label.lower()}_is_not_operational_evidence")
    if any(token in status for token in ("UNAVAILABLE", "IDLE", "EMPTY", "STOPPED")):
        reasons.append("status_not_running")
    # A degraded source answers, but it is not whole. Counting it ready would
    # publish a green rollup over a partial surface, so degradation blocks even
    # when the tile predicate is satisfied by a subset of its own nodes.
    if "DEGRADED" in status:
        reasons.append("status_degraded")
    if tile.get("running") is False:
        reasons.append("operator_stopped")
    if tile.get("on_artifact_minted") is False:
        reasons.append("artifact_not_minted")
    if tile.get("on_orbit_hardware") is False:
        reasons.append("hardware_not_present")
    for key, empty_reason in (
        ("nodes_reachable", "no_nodes_reachable"),
        ("reachable_nodes", "no_nodes_reachable"),
        ("chain_length", "no_chain_entries"),
        ("length", "no_chain_entries"),
    ):
        if key not in tile:
            continue
        value = tile[key]
        try:
            # Bad source counts block their own tile instead of losing the whole
            # manifest. Booleans and fractional counts are not observed counts.
            if isinstance(value, bool):
                raise ValueError("boolean count")
            count = 0 if value is None else int(value)
            if isinstance(value, float) and value != count:
                raise ValueError("fractional count")
        except (TypeError, ValueError, OverflowError):
            reasons.append(f"invalid_count_{key}")
        else:
            if count < 1:
                reasons.append(empty_reason)
    if "links_intact" in tile and tile.get("links_intact") is not True:
        reasons.append("chain_links_not_verified")
    if "chain_ok" in tile and tile.get("chain_ok") is not True:
        reasons.append("chain_not_verified")
    if "survives_redeploy" in tile and tile.get("survives_redeploy") is not True:
        reasons.append("persistence_not_verified")
    if tile.get("signature_required") is True and tile.get("signature_verified") is not True:
        reasons.append("cryptographic_signature_not_verified")

    unique_reasons = list(dict.fromkeys(reasons))
    return not unique_reasons, unique_reasons


def _runtime_signature_readiness(info: dict) -> tuple[bool, list[str], dict]:
    """Require an observed runtime signer and a cryptographically verified receipt.

    Static policy metadata such as ``signed_receipts=true`` describes an intended
    contract. It is neither signer health nor proof that a signature was produced
    and verified, so it cannot make the governance tile operational.
    """
    signer = info.get("signer_health") if isinstance(info.get("signer_health"), dict) else {}
    verification = (info.get("receipt_verification")
                    if isinstance(info.get("receipt_verification"), dict) else {})
    method = str(verification.get("method") or "").strip()
    method_upper = method.upper()
    signature_count = verification.get("signature_count")
    try:
        signature_count = int(signature_count)
    except (TypeError, ValueError):
        signature_count = 0

    reasons = []
    if signer.get("observed_this_process") is not True:
        reasons.append("signer_health_not_observed")
    if signer.get("ready") is not True:
        reasons.append("signer_not_ready")
    if verification.get("observed_this_process") is not True:
        reasons.append("receipt_verification_not_observed")
    if verification.get("cryptographically_verified") is not True:
        reasons.append("cryptographic_signature_not_verified")
    if signature_count < 1:
        reasons.append("verified_signature_missing")
    if not method or "PLACEHOLDER" in method_upper or method_upper in {"HASH", "HASH_CHAIN"}:
        reasons.append("cryptographic_verification_method_missing")

    evidence = {
        "signer_observed_this_process": signer.get("observed_this_process") is True,
        "signer_ready": signer.get("ready") is True,
        "signer_identity": signer.get("identity"),
        "receipt_verification_observed_this_process": (
            verification.get("observed_this_process") is True
        ),
        "cryptographically_verified": (
            verification.get("cryptographically_verified") is True
        ),
        "signature_count": signature_count,
        "verification_method": method or None,
    }
    unique_reasons = list(dict.fromkeys(reasons))
    return not unique_reasons, unique_reasons, evidence


# ---------------------------------------------------------------------------
# Per-capability tile builders. Each pulls IN-PROCESS from the live surface.
# ---------------------------------------------------------------------------

def _strict_count(value: Any) -> int | None:
    """A whole non-negative count, or None. Booleans and fractions are not counts."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


_ENERGY_LABELS = (MEASURED, SAMPLE, MODELED, ROADMAP, UNAVAILABLE)
_WINDOW_SCOPE = "BOUNDED_METER_WINDOW"


def _positive_joules(value: Any) -> float | None:
    """A finite energy above zero, or None. A verified window is never zero."""
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0):
        return None
    return float(value)


def _non_negative_seconds(value: Any) -> float | None:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0):
        return None
    return float(value)


_ENERGY_PROBE_FAILURES = frozenset({
    "access_configuration_error", "auth_refused", "connection_refused", "dns_failure",
    "http_error", "network_error", "probe_error", "redirect_refused", "timeout", "tls_error",
})


def _last_energy_probe_failures(status: dict) -> list[str]:
    """Project only bounded failure codes, never endpoint names or exception details.

    These are last-observed diagnostics. They neither establish freshness nor
    replace the sweep and counter evidence required for a ready operator.
    """
    rows = status.get("lung_probe")
    if not isinstance(rows, dict):
        return []
    codes = set()
    for row in rows.values():
        if not isinstance(row, dict) or row.get("reachable") is not False:
            continue
        reason = row.get("reason")
        if isinstance(reason, str) and reason in _ENERGY_PROBE_FAILURES:
            codes.add("last_energy_probe_" + reason)
    return sorted(codes)


def _window_expiry(status: dict, observed_at: str) -> str | None:
    """Never extend a meter window by rebuilding or caching the manifest."""
    age = _non_negative_seconds(status.get("window_age_s"))
    limit = _non_negative_seconds(status.get("window_max_age_s"))
    if age is None or limit is None or limit <= 0 or age > limit:
        return None
    try:
        now = datetime.datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        last = datetime.datetime.fromisoformat(status["last_window_measured_at"].replace("Z", "+00:00"))
        if last.utcoffset() != datetime.timedelta(0) or last > now:
            return None
        deadline = min(last + datetime.timedelta(seconds=limit),
                       now + datetime.timedelta(seconds=limit - age))
        return deadline.astimezone(datetime.timezone.utc).isoformat()
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return None


def _expired_energy_window(tile: dict, now: str) -> bool:
    if tile.get("name") != "Energy operator" or tile.get("label") != MEASURED:
        return False
    try:
        end = datetime.datetime.fromisoformat(tile["window_expires_at"])
        current = datetime.datetime.fromisoformat(now)
        return current >= end or current < datetime.datetime.fromisoformat(tile["window_observed_at"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return True


def _energy_window_elapsed(snapshot: dict) -> bool:
    now = _now_iso()
    return any(_expired_energy_window(tile, now) for tile in snapshot.get("capabilities", []))


def _last_energy_dispatch_blocks(status: dict) -> list[str]:
    """Explain pre-dispatch skips without turning past POST failures into evidence."""
    codes = set()
    probes = status.get("lung_probe")
    if isinstance(probes, dict) and any(
        isinstance(row, dict) and row.get("reachable") is False
        and row.get("reason") == "metered_endpoint_excluded"
        for row in probes.values()
    ):
        codes.add("last_energy_metered_endpoint_excluded")
    blocks = status.get("catalog_blocks")
    if isinstance(blocks, list):
        for row in blocks:
            if not isinstance(row, dict):
                continue
            kind, reason = row.get("kind"), row.get("reason")
            if kind in ("generate", "embed") and reason in ("catalog_unavailable", "model_not_advertised"):
                codes.add(f"last_energy_{kind}_{reason}")
    return sorted(codes)


def _tile_energy_operator() -> dict:
    import szl_energy_operator as eo
    observed_at = _now_iso()
    st = eo.handle_status()
    running = st.get("running") is True
    measured_total = st.get("joules_measured_total")
    measured_jobs = st.get("measured_jobs")
    # A GPU counts only when a configured node answered the operator's latest sweep
    # probe. A stub sweep ("computing (STUB)") is never GPU evidence.
    node_status = st.get("node_status") if isinstance(st.get("node_status"), dict) else {}
    gpu_reachable = 0 if st.get("stub_mode") else sum(
        1 for state in node_status.values() if state == "computing")
    measured = _strict_count(measured_jobs) or 0
    # Billable per-job energy needs exclusive attribution that no NVML host window
    # provides. Its label is preserved as reported and fails closed when missing,
    # malformed, or contradicted by a zero billable job count.
    billable_label = st.get("joules_measured_label")
    billable_reason = st.get("joules_measured_reason")
    if not isinstance(billable_label, str) or billable_label not in _ENERGY_LABELS:
        billable_label = UNAVAILABLE
        billable_reason = billable_reason or "MEASUREMENT_LABEL_UNAVAILABLE"
    elif billable_label == MEASURED and measured < 1:
        billable_label = UNAVAILABLE
        billable_reason = billable_reason or "NO_VERIFIED_NVML_COUNTER_WINDOW"
    # Readiness rests on what the runtime can verify: jobs this process bracketed by
    # fresh NVML counter samples. That window is MEASURED host energy, not job energy.
    raw_windows = st.get("window_measured_jobs", 0)
    windows = _strict_count(raw_windows)
    window_count_valid = windows is not None
    windows = windows or 0
    window_total = _positive_joules(st.get("window_joules_measured_total")) if windows else None
    total_invalid = windows >= 1 and window_total is None
    # The operator decides freshness against its own bound; anything but a literal
    # True (missing, stale, malformed) is treated as not current.
    stale = windows >= 1 and not total_invalid and st.get("window_fresh") is not True
    window_ok = windows >= 1 and not total_invalid and not stale
    if running:
        status = "OK (operator running)"
    elif st.get("stub_mode"):
        status = "IDLE (stub mode — no GPU lung reachable)"
    else:
        status = "IDLE (operator stopped)"
    return _tile(
        "Energy operator", "energy", status=status,
        label=MEASURED if window_ok else UNAVAILABLE,
        provenance={
            "endpoint": f"{_API}/energy/operator/status",
            "kind": "live in-process status",
            "note": ("window_joules_measured_total sums verified NVML counter deltas over "
                     "bounded host windows this process; joules_measured_total is billable "
                     "per-job energy, shown only when that energy is MEASURED"),
        },
        measurement_scope=_WINDOW_SCOPE,
        running=running,
        window_measured_jobs=windows,
        window_observed_at=observed_at,
        window_expires_at=_window_expiry(st, observed_at) if window_ok else None,
        window_joules_measured_total=(round(window_total, 6)
                                      if window_total is not None else None),
        window_age_s=_non_negative_seconds(st.get("window_age_s")),
        window_max_age_s=_non_negative_seconds(st.get("window_max_age_s")),
        last_window_measured_at=(st.get("last_window_measured_at")
                                 if isinstance(st.get("last_window_measured_at"), str)
                                 else None),
        # An unmeasured billable total is withheld, never shown as a bare 0.
        joules_measured_total=measured_total if billable_label == MEASURED else None,
        joules_measured_label=billable_label,
        joules_measured_reason=billable_reason,
        measured_jobs=measured_jobs,
        jobs_done=st.get("jobs_done"),
        gpu_nodes_reachable=gpu_reachable,
        operational_evidence={
            "predicate": ("energy operator reports running=true + a configured GPU node "
                          "answered its latest sweep probe + a job this process was "
                          "bracketed by a verified NVML counter window no older than the "
                          "operator's window_max_age_s (bounded host-window energy MEASURED; "
                          "billable per-job energy stays unavailable without exclusive "
                          "attribution)"),
            "satisfied": bool(running and gpu_reachable and window_ok),
            "reasons": [
                reason for failed, reason in (
                    (not running, "operator_stopped"),
                    (not gpu_reachable, "no_gpu_reachable"),
                    (not window_count_valid, "invalid_window_measurement_count"),
                    (window_count_valid and windows < 1, "no_measured_energy_window"),
                    (total_invalid, "invalid_window_joules_total"),
                    (stale, "measured_energy_window_stale"),
                ) if failed
            ] + (_last_energy_probe_failures(st) + _last_energy_dispatch_blocks(st)
                 if not gpu_reachable else []),
        },
    )


def _tile_energy_ledger() -> dict:
    el = sys.modules.get("szl_energy_ledger")
    reader = getattr(el, "handle_ledger", None)
    summ = (reader() if callable(reader) else
            {"status": UNAVAILABLE, "error": "LEDGER_MODULE_NOT_INITIALIZED"})
    if summ.get("status") == UNAVAILABLE:
        return _unavailable_tile(
            "Tamper-evident energy ledger", "energy",
            {"endpoint": f"{_API}/energy/ledger", "kind": "initialized ledger observation"},
            str(summ.get("error") or "ledger observation unavailable"),
        )
    chain = summ.get("chain", {}) or {}
    persistence = summ.get("persistence", {}) or {}
    receipts = summ.get("receipts", []) or []
    chain_len = chain.get("length", len(receipts))
    links_intact = chain.get("links_intact", chain.get("ok"))
    survives = bool(persistence.get("survives_redeploy"))
    head = receipts[-1] if receipts else None
    head_digest = None
    if isinstance(head, dict):
        head_digest = head.get("entry_digest") or head.get("digest") \
            or (head.get("receipt") or {}).get("payload_digest")
    status = (f"OK ({chain_len} integrity-only receipts, links_intact={links_intact})"
              if chain_len else "IDLE (chain empty — no jobs minted yet)")
    return _tile(
        "Tamper-evident energy ledger", "energy", status=status, label=MEASURED,
        provenance={
            "endpoint": f"{_API}/energy/ledger",
            "kind": ("tamper-evident integrity-only JouleCharge hash chain; "
                     "no cryptographic signature is verified by this surface"),
            "chain_head_digest": head_digest,
            "signature_status": "NOT_VERIFIED_INTEGRITY_ONLY",
            "single_receipt": f"{_API}/energy/receipt/{{idempotency_key}}",
            # The energy ledger is its OWN hash-chained JouleCharge chain (not a shared
            # szl_khipu organ DAG), so its honest verify surface is the ledger endpoint
            # itself (links_intact re-walked). We do NOT point it at /khipu/verify,
            # which would not find a JouleCharge digest — an honest pointer, not a fake.
            "verify": f"{_API}/energy/ledger",
        },
        chain_length=chain_len,
        links_intact=links_intact,
        # survives_redeploy is a REAL persistence fact read straight from the surface.
        persistence_label=persistence.get("label"),
        survives_redeploy=survives,
        persistence_note=persistence.get("note"),
        operational_evidence={
            "predicate": "non-empty ledger + intact links + verified redeploy persistence",
            "satisfied": bool(chain_len and links_intact is True and survives),
            "reasons": [
                reason for failed, reason in (
                    (not chain_len, "no_chain_entries"),
                    (links_intact is not True, "chain_links_not_verified"),
                    (not survives, "persistence_not_verified"),
                ) if failed
            ],
        },
    )


def _tile_energy_provenance() -> dict:
    import szl_energy_provenance as ep
    summ = ep._CHAIN.summary()
    length = summ.get("length", 0)
    verify = summ.get("verify", {}) or {}
    verified = verify.get("ok") is True
    # Only a v2 entry whose own hash binds a MEASURED bounded window counts. v1
    # joules_est stays SAMPLE and its joules_est_label is not hash-bound, so it can
    # never count, and nothing counts while any link of the chain fails to verify.
    measured_entries = (_strict_count(summ.get("measured_window_entries")) or 0
                        if verified else 0)
    window_total = (_positive_joules(summ.get("window_joules_measured_total"))
                    if measured_entries else None)
    total_invalid = bool(measured_entries) and window_total is None
    if not length:
        status, label = "EMPTY (no receipts this process)", UNAVAILABLE
    elif verified and measured_entries and total_invalid:
        status = "UNAVAILABLE (measured window entries report no positive total)"
        label = UNAVAILABLE
    elif verified and measured_entries:
        status = (f"VERIFIED ({length} hash-linked receipts; {measured_entries} "
                  "MEASURED bounded-window entries)")
        label = MEASURED
    elif verified:
        status = f"INTEGRITY-VERIFIED ({length} tamper-evident sample receipts)"
        label = SAMPLE
    else:
        status, label = "UNAVAILABLE (energy provenance chain verification failed)", UNAVAILABLE
    return _tile(
        "Energy provenance chain", "provenance", status=status, label=label,
        provenance={
            "endpoint": f"{_API}/energy/provenance",
            "kind": "tamper-evident hash-linked + Bekenstein-gated chain",
            "head_hash": summ.get("head_hash"),
            "link_rule": summ.get("link_rule"),
            "signature_status": "NOT_VERIFIED_INTEGRITY_ONLY",
            # Its OWN Bekenstein-gated chain (not a shared szl_khipu organ) -> honest
            # verify surface is its own endpoint, re-walked. Not pointed at /khipu/verify.
            "verify": f"{_API}/energy/provenance",
        },
        length=length,
        measured_entries=measured_entries,
        measurement_scope=_WINDOW_SCOPE,
        window_joules_measured_total=(round(window_total, 6)
                                      if window_total is not None else None),
        integrity_chain_status=summ.get("status"),
        verification_scope="content and hash-link integrity only; authorship not verified",
        operational_evidence={
            "predicate": ("non-empty provenance chain + computed chain verification + at "
                          "least one hash-bound MEASURED bounded-window entry (verified NVML "
                          "counter window; never billable per-job energy)"),
            "satisfied": bool(length and verified and measured_entries >= 1
                              and not total_invalid),
            "reasons": [
                reason for failed, reason in (
                    (not length, "no_chain_entries"),
                    (not verified, "chain_not_verified"),
                    (measured_entries < 1, "no_measured_entries"),
                    (total_invalid, "invalid_window_joules_total"),
                ) if failed
            ],
        },
    )


def _tile_uds_bundle() -> dict:
    # The backing feed observes public source metadata, not our release artifact.
    # Importability cannot substitute for verifying the exact deployed bundle.
    import szl_uds_fleet  # noqa: F401
    return _tile(
        "Signed UDS bundle", "supply-chain",
        status="UNAVAILABLE (bundle attestation verification not observed)",
        label=UNAVAILABLE,
        provenance={
            "endpoint": f"{_API}/uds",
            "kind": "documented supply-chain pattern; no release artifact verified by this feed",
            "source": ".github/workflows/uds-sign-release.yml",
            "bundle_definition": "artifacts/a11oy-uds/uds-bundle.yaml",
            "artifact_digest": None,
            "signature_status": "NOT_OBSERVED",
            "verification_required": [
                "identify the exact bundle digest and its attached attestation",
                "verify the attestation against the expected signer and artifact digest",
                "record the verifier result and observation time for that artifact",
            ],
        },
        signature_required=True,
        signature_verified=False,
        artifact_observed=False,
        operational_evidence={
            "predicate": "a concrete UDS attestation is independently verified at runtime",
            "satisfied": False,
            "reasons": ["runtime_attestation_receipt_not_observed"],
            "runtime_satisfiable": False,
            "expectation": ("this feed observes source metadata only; bundle attestation "
                            "verification lives in the uds-sign-release workflow and is "
                            "recorded out-of-band, so the tile is reported in "
                            "not_runtime_verifiable rather than runtime-blocked"),
        },
    )


def _tile_orbital() -> dict:
    # MODELED / ROADMAP ONLY — SZL has NO on-orbit hardware. Never upgraded.
    import szl_orbital_topology as ot
    topo = ot.handle_topology()
    summary = topo.get("summary", {}) or {}
    reachable = summary.get("reachable_nodes", 0)
    total = summary.get("total_nodes")
    return _tile(
        "Orbital compute tier", "orbital", status="MODELED roadmap (no on-orbit hardware)",
        label=MODELED,
        provenance={
            "topology_endpoint": f"{_API}/orbital/topology",
            "projection_endpoint": f"{_API}/orbital/projection",
            "kind": "MODELED constellation; orbital joules MODELED from the MEASURED ground J/token coefficient",
            "page": "/orbital",
        },
        on_orbit_hardware=False,
        modeled_nodes=total,
        # reachable_nodes is REAL-PROBE-ONLY and MUST be 0 — no orbital hardware to probe.
        reachable_nodes=reachable,
        note="every orbital node is modeled:true / reachable:false; a MODELED orbital joule is NEVER MEASURED",
        operational_evidence={
            "predicate": "at least one on-orbit hardware node is positively reachable",
            "satisfied": False,
            "reasons": ["hardware_not_present"],
            "runtime_satisfiable": False,
            "expectation": ("no on-orbit hardware exists or is planned for runtime "
                            "probing; this tile is MODELED by design (doctrine v11), "
                            "reported in not_runtime_verifiable, and never counted as "
                            "a runtime blocker"),
        },
    )


def _fabric_inference_evidence(pool: dict) -> list[dict]:
    """GPU nodes reachable this sweep that hold a fresh, verified inference receipt.

    Reuses the compute-pool/v1 contract (szl_compute_pool_contract): a DSSE
    receipt signed by the dedicated pool-attester key (pinned SHA-256), with a
    bounded payload naming node_id + model_id + model digest, fresh and
    successful. Reachability alone never counts; any evaluation failure yields
    no evidence (fail closed). Ownership is never inferred from a receipt.
    """
    try:
        import szl_compute_pool_contract as cpc
        contract = cpc.build_compute_pool_contract(pool)
    except Exception:  # noqa: BLE001 — no evidence beats invented evidence
        return []
    reachable_gpu = {
        str(n.get("name")) for n in pool.get("nodes", []) or []
        if isinstance(n, dict) and n.get("reachable") is True
        and "gpu" in str(n.get("kind", ""))
    }
    evidence = []
    for node in contract.get("nodes", []) or []:
        receipt = node.get("inference_receipt") or {}
        if (node.get("ready") is True and node.get("node_id") in reachable_gpu
                and receipt.get("verified") is True and receipt.get("fresh") is True
                and receipt.get("model_id")):
            evidence.append({
                "node": node["node_id"],
                "model_id": receipt["model_id"],
                "receipt_sha256": receipt.get("receipt_sha256"),
                "observed_at": receipt.get("observed_at"),
            })
    return evidence


# A sweep with one dead node takes about seven seconds, longer than the health budget
# for the whole manifest. Bound the wait, not the sweep.
_FABRIC_WAIT_S = 1.5
_FABRIC_PENDING = "reachability sweep in progress"
_FABRIC_FLIGHTS: dict[Any, Future] = {}
_FABRIC_FLIGHTS_LOCK = threading.Lock()


class _FabricPending(RuntimeError):
    """The current sweep has not finished, so there is no observation to report."""


def _bounded_fabric_pool() -> dict:
    """Return this sweep's result, or raise _FabricPending after _FABRIC_WAIT_S.

    One sweep per inventory pin is outstanding at a time. A finished sweep leaves the
    table at once: probe_fabric_pool owns caching and expiry, not this function.
    """
    import szl_backend_hardening as bh

    pin = _manifest_pin()
    with _FABRIC_FLIGHTS_LOCK:
        flight = _FABRIC_FLIGHTS.get(pin)
        if flight is None:
            flight = Future()

            def sweep(flight=flight):
                value = error = None
                try:
                    value = bh.probe_fabric_pool()
                except BaseException as exc:  # noqa: BLE001 — waiting readers must see it
                    error = exc
                # Leave the table first, so a reader that sees the result never
                # finds this flight still listed as running.
                with _FABRIC_FLIGHTS_LOCK:
                    if _FABRIC_FLIGHTS.get(pin) is flight:
                        del _FABRIC_FLIGHTS[pin]
                if error is None:
                    flight.set_result(value)
                else:
                    flight.set_exception(error)

            _FABRIC_FLIGHTS[pin] = flight
            try:
                threading.Thread(target=sweep, daemon=True, name="frontier-fabric").start()
            except BaseException:
                del _FABRIC_FLIGHTS[pin]
                raise
    try:
        return flight.result(timeout=_FABRIC_WAIT_S)
    except FutureTimeout:
        # A sweep may itself fail with TimeoutError; that is a result, not a wait.
        if flight.done():
            return flight.result()
        raise _FabricPending(_FABRIC_PENDING) from None


def _fabric_sweep_landed(snapshot: dict) -> bool:
    """True when a snapshot still says pending but its sweep is no longer running."""
    pending = any(tile.get("category") == "compute" and tile.get("error") == _FABRIC_PENDING
                  for tile in snapshot.get("capabilities", []))
    if not pending:
        return False
    pin = _manifest_pin()
    with _FABRIC_FLIGHTS_LOCK:
        return pin not in _FABRIC_FLIGHTS


def _tile_compute_fabric() -> dict:
    # The transport probe tests process/TCP reachability only. Inference is
    # credited only from a verified compute-pool/v1 receipt bound to a reachable
    # node and a named model; nothing here can prove GPU ownership.
    from szl_compute_pool_contract import _iso, _transport_current

    pool = _bounded_fabric_pool()
    nodes = pool.get("nodes", []) or []
    transport_current = _transport_current(
        _iso(pool.get("cached_at")), datetime.datetime.now(datetime.timezone.utc)
    )
    # Retain the configured inventory, but expired probes cannot measure reachability.
    current_nodes = nodes if transport_current else []
    reachable_n = sum(1 for n in current_nodes if n.get("reachable") is True)
    gpu_reachable = sum(1 for n in current_nodes
                        if n.get("reachable") is True and "gpu" in str(n.get("kind", "")))
    # Rented capacity is excluded from the sovereign count whatever its flags say.
    sovereign_gpus = [
        n for n in current_nodes if n.get("reachable") is True and n.get("sovereign") is True
        and n.get("rented", False) is False and n.get("kind") in ("gpu", "sovereign-gpu")
    ]
    sovereign_gpu_reachable = len(sovereign_gpus)
    rented_gpu_reachable = sum(1 for n in current_nodes
                               if n.get("reachable") is True and n.get("rented") is True)
    # The pool contract keeps the first row per ID. Never join its receipt to
    # another row with the same name, even if both transports are reachable.
    node_ids = [n.get("name") for n in nodes]
    identities_valid = (
        all(isinstance(key, str) and 0 < len(key) <= 128 and key == key.strip()
            for key in node_ids)
        and len(set(node_ids)) == len(node_ids)
    )
    inference_evidence = _fabric_inference_evidence(pool) if transport_current and identities_valid else []
    inference_verified = bool(inference_evidence)
    # Keep valid rental inference visible, but a different machine's receipt
    # cannot qualify the configured sovereign GPU.
    verified_ids = {row["node"] for row in inference_evidence}
    sovereign_inference_verified = identities_valid and any(
        n["name"] in verified_ids for n in sovereign_gpus
    )
    total = len(nodes)
    expected_counts = {
        "nodes_total": total,
        "nodes_reachable": reachable_n,
        "gpu_nodes_reachable": gpu_reachable,
        "sovereign_gpu_nodes_reachable": sovereign_gpu_reachable,
    }
    reported_counts = pool.get("counts") or {}
    counts_consistent = transport_current and isinstance(reported_counts, dict) and all(
        type(reported_counts.get(key)) is int and reported_counts[key] == value
        for key, value in expected_counts.items()
    )
    if reachable_n:
        inference_note = (f"verified inference receipt on {len(inference_evidence)} node(s)"
                          if inference_verified else "inference unverified")
        # Whole means every probed limb agrees: all nodes reachable, the reported
        # counts match the probe, inference is receipt-verified, and at least one
        # configured sovereign GPU exists. Anything less is DEGRADED, and a tile that
        # says DEGRADED is never rolled up as ready (see _tile_operational_readiness).
        # Previously every reachable pool stamped DEGRADED, including a 7/7 fabric with
        # verified inference, which is a false red on a healthy surface.
        whole = bool(
            reachable_n == total
            and counts_consistent
            and sovereign_inference_verified
        )
        head = "OK" if whole else "DEGRADED"
        status = (f"{head} ({reachable_n}/{total} nodes transport reachable, "
                  f"{sovereign_gpu_reachable} configured sovereign GPU; {inference_note})")
    elif not transport_current:
        status = "UNAVAILABLE (no current transport observation)"
    else:
        # Empty fabric is UNAVAILABLE, not a live IDLE of 0. The probe count is
        # real; do not invent node numbers or stamp LIVE on an empty pool.
        status = f"UNAVAILABLE (0/{total} nodes reachable right now)"
    return _tile(
        "Sovereign compute fabric", "compute", status=status,
        label=MEASURED if reachable_n else UNAVAILABLE,
        provenance={
            "endpoint": f"{_API}/compute-pool-hardened",
            "kind": ("process/TCP reachability probe; inference credited only from "
                     "verified compute-pool/v1 receipts; no ownership verification"),
            "inference_receipts": f"{_API}/compute-pool/v1",
            "cached_at": pool.get("cached_at"),
        },
        measurement_scope="TRANSPORT_REACHABILITY_ONLY",
        nodes_total=total,
        # reachable / gpu_reachable are REAL-PROBE-ONLY facts.
        nodes_reachable=reachable_n,
        gpu_reachable=gpu_reachable,
        sovereign_gpu_reachable=sovereign_gpu_reachable,
        rented_gpu_reachable=rented_gpu_reachable,
        counts_consistent=counts_consistent,
        sovereignty_scope=("configured node property; ownership not verified by this "
                           "probe; rented nodes are never sovereign"),
        inference_verified=inference_verified,
        inference_verified_nodes=len(inference_evidence),
        sovereign_inference_verified=sovereign_inference_verified,
        inference_evidence=inference_evidence,
        ownership_verified=False,
        operational_evidence={
            # Ownership is configured metadata a transport probe cannot verify, so it
            # stays documented (ownership_verified=False + sovereignty_scope) instead
            # of permanently blocking a predicate the runtime CAN satisfy (#3654).
            "predicate": ("probe counts and node identities are consistent and a reachable "
                          "configured sovereign GPU has its own verified compute-pool/v1 "
                          "inference receipt"),
            "satisfied": counts_consistent and sovereign_inference_verified,
            "reasons": [
                reason for failed, reason in (
                    (not transport_current, "fabric_transport_observation_not_current"),
                    (not identities_valid, "fabric_node_identity_ambiguous"),
                    (sovereign_gpu_reachable < 1, "no_sovereign_gpu_reachable"),
                    (sovereign_gpu_reachable > 0 and not sovereign_inference_verified,
                     "sovereign_gpu_inference_not_verified"),
                    (not counts_consistent, "fabric_probe_counts_missing_or_inconsistent"),
                    (not inference_verified,
                     "model_inference_not_verified_by_transport_probe"),
                ) if failed
            ],
            "verification_required": [
                "execute a governed request on the configured sovereign GPU and exact model",
                "verify the resulting execution receipt and model identity",
                "keep ownership documented; never infer it from a transport probe",
            ],
        },
    )


def _tile_governance(app=None) -> dict:
    if app is not None:
        # Read the exact restraint implementation that registered this app's
        # route. A different importable package must not lend it readiness.
        reader = getattr(app.state, "szl_restraint_info_reader", None)
        info = reader() if callable(reader) else {}
    else:
        try:  # preserve module-level CLI behavior without an app instance
            from szl_substrate import szl_restraint as rs
        except Exception:
            import szl_restraint as rs
        info = rs.info()
    doctrine = info.get("doctrine", {}) or {}
    crypto_ready, crypto_reasons, crypto_evidence = _runtime_signature_readiness(info)
    status = ("OK (runtime signer healthy; receipt signature cryptographically verified)"
              if crypto_ready else
              "DEGRADED (doctrine loaded; runtime signer/receipt verification not observed)")
    return _tile(
        "Governance / restraint", "governance", status=status,
        label=MEASURED,
        provenance={
            "endpoint": f"{_API}/restraint/info",
            "kind": ("codified restraint policy metadata; operational status additionally "
                     "requires observed signer health and cryptographic receipt verification"),
            "doctrine_version": doctrine.get("version"),
            "kernel_commit": doctrine.get("kernel_commit"),
        },
        signed_receipts_declared=doctrine.get("signed_receipts"),
        signer_health=crypto_evidence,
        signature_required=True,
        signature_verified=crypto_ready,
        runtime_cdn=doctrine.get("runtime_cdn"),
        lambda_=doctrine.get("lambda"),
        operational_evidence={
            "predicate": ("runtime signer health observed + at least one receipt signature "
                          "cryptographically verified this process"),
            "satisfied": crypto_ready,
            "reasons": crypto_reasons,
        },
    )


def _concept_tile_inference_provenance() -> dict:
    """#1 frontier play — composite inference-provenance receipt (the inference-side C2PA).

    Capability surfaced by READING the shared provenance Khipu chain — this tile
    NEVER mints a receipt. The capstone surface szl_provenance_receipt composes ONE
    tamper-evident Khipu envelope binding fields for a single governed action (immune verdict +
    PAC-Bayes bound + MEASURED/MODELED/SAMPLE energy label + governed model identity + Lean
    backing). It becomes signed evidence only when a cryptographic DSSE signature is observed
    and verified. A real governed action POSTs /provenance/receipt; loading this page never
    creates evidence. Here we READ the
    chain head (depth + most-recent composite digest, if any) and re-verify chain
    integrity, so the tile honestly DESCRIBES the capability and points to where the real
    artifacts live (/provenance/receipt + the energy ledger) without growing the chain.
    Honesty held: a GET does not fabricate or mint a composite; if no composite exists yet
    the tile is UNAVAILABLE, awaiting a real governed write."""
    import szl_khipu
    import szl_provenance_receipt as pr

    # READ-ONLY: inspect the shared provenance chain. No emit/build_composite here.
    dag = szl_khipu.get_dag(pr._KHIPU_ORGAN, ns="a11oy")
    chain = dag.verify_chain()
    depth = dag.depth()
    head = dag.head()
    # Most-recent composite digest already on the chain (a READ, never a mint).
    last_composite = None
    last_composite_receipt = None
    for r in reversed(dag.tail(depth or 1)):
        if r.get("action") == "provenance.composite":
            last_composite = r.get("digest")
            last_composite_receipt = r
            break

    minted = last_composite is not None
    signature = ((last_composite_receipt or {}).get("signature")
                 if last_composite_receipt else None)
    verification = ((last_composite_receipt or {}).get("cryptographic_verification")
                    if isinstance((last_composite_receipt or {}).get(
                        "cryptographic_verification"), dict) else {})
    verification_method = str(verification.get("method") or "").strip()
    try:
        verified_signature_count = int(verification.get("signature_count") or 0)
    except (TypeError, ValueError):
        verified_signature_count = 0
    signature_verified = bool(
        minted
        and verification.get("observed_this_process") is True
        and verification.get("verified") is True
        and verified_signature_count > 0
        and verification_method
        and "PLACEHOLDER" not in verification_method.upper()
        and signature not in (None, "", "DSSE_PLACEHOLDER")
    )
    if minted and signature_verified:
        status = (f"LIVE ({depth} receipts on the provenance chain; latest composite has an "
                  "observed, cryptographically verified signature and binds immune verdict + "
                  "PAC-Bayes bound + energy label + governed model identity + Lean backing).")
        label = MEASURED
        note = ("inference-side composite, LIVE: the latest Khipu envelope has an observed, "
                "cryptographically verified signature and composes the REAL immune verdict, "
                "the PAC-Bayes bound (ROADMAP Lean), the "
                "MEASURED/MODELED/SAMPLE energy label, the governed model identity, and the "
                "exact Lean backing. Each part KEEPS its own label; no label is upgraded. "
                "This tile READS the chain — it does "
                "NOT mint a receipt per page view. POST the endpoint to mint one for a real "
                "action, then GET it back by digest.")
    elif minted:
        status = (f"INTEGRITY-ONLY ({depth} hash-chained receipts; latest composite exists, "
                  "but no cryptographically verified DSSE signature was observed)")
        label = UNAVAILABLE
        note = ("the composite is content-addressed and its Khipu prev-links re-walk, but "
                "DSSE_PLACEHOLDER is not a signature and proves no authorship. The signed "
                "composite capability remains operationally blocked until real DSSE evidence "
                "is verified this process.")
    else:
        status = ("UNAVAILABLE (capability wired, but no composite receipt has been observed "
                  "in this process; only a real governed POST can mint one)")
        label = UNAVAILABLE
        note = ("inference-side C2PA capability is reachable but not operationally evidenced: "
                "no composite has been minted in "
                "this process yet. A composite is created ONLY on a real POST to "
                "/provenance/receipt (immune verdict + PAC-Bayes bound + energy label + "
                "governed model identity + Lean backing) — never fabricated, never minted by "
                "loading this manifest.")

    return _tile(
        "Composite inference-provenance receipt", "frontier-concept",
        status=status, label=label,
        provenance={
            "kind": ("composite composed in-process and recorded in a tamper-evident Khipu "
                     "hash chain; DSSE_PLACEHOLDER is integrity-only metadata, not a "
                     "cryptographic signature; this manifest READS and never mints"),
            "endpoint": f"{_API}/provenance/receipt",
            # Composite receipts live in the shared szl_khipu `provenance` organ, so a
            # judge can re-verify a composite digest TWO honest ways: the composite
            # re-fetch (re-verifies the provenance chain) OR the UNIVERSAL cross-organ
            # verifier (recomputes the SHA3-256 seal + re-walks prev-links to genesis).
            "verify": f"{_API}/provenance/receipt/{{digest}}",
            "verify_universal": _KHIPU_VERIFY_PATH,
            "ledger": f"{_API}/energy/ledger",
            "receipt_type": pr._RECEIPT_TYPE,
            "latest_composite_digest": last_composite,
            "chain_head": head,
            "chain_verified": chain.get("ok"),
            "signature_status": ("CRYPTOGRAPHICALLY_VERIFIED" if signature_verified else
                                 "NOT_VERIFIED_INTEGRITY_ONLY"),
            "signature_verification_method": verification_method or None,
            "composes_measured": f"{_API}/immune/verdict (REAL fail-closed gate) + the "
                                 "MEASURED energy joule-truth path",
            "open_dependencies": f"{_API}/materials/certify (PAC-Bayes/Lean evidence must "
                                 "retain the status reported by that dependency)",
        },
        # READ facts straight off the chain — this tile mints nothing on a GET.
        on_artifact_minted=minted,
        composite_digest=last_composite,
        chain_ok=chain.get("ok"),
        chain_length=depth,
        signature_required=True,
        signature_verified=signature_verified,
        note=note,
        operational_evidence={
            "predicate": ("a composite exists, its Khipu integrity chain verifies, and its "
                          "DSSE signature is cryptographically verified this process"),
            "satisfied": bool(minted and depth > 0 and chain.get("ok") is True
                              and signature_verified),
            "reasons": [
                reason for failed, reason in (
                    (not minted, "artifact_not_minted"),
                    (depth < 1, "no_chain_entries"),
                    (chain.get("ok") is not True, "chain_not_verified"),
                    (not signature_verified, "cryptographic_signature_not_verified"),
                ) if failed
            ],
        },
    )


# Tile builders + the honest fallback identity for each (name, category, provenance)
# so a down sub-source still produces an UNAVAILABLE tile rather than vanishing.
_TILE_SPECS: list[tuple[Callable[[], dict], str, str, dict]] = [
    (_tile_energy_operator, "Energy operator", "energy",
     {"endpoint": f"{_API}/energy/operator/status"}),
    (_tile_energy_ledger, "Tamper-evident energy ledger", "energy",
     {"endpoint": f"{_API}/energy/ledger"}),
    (_tile_energy_provenance, "Energy provenance chain", "provenance",
     {"endpoint": f"{_API}/energy/provenance"}),
    (_tile_uds_bundle, "Signed UDS bundle", "supply-chain",
     {"endpoint": f"{_API}/uds"}),
    (_tile_orbital, "Orbital compute tier", "orbital",
     {"topology_endpoint": f"{_API}/orbital/topology"}),
    (_tile_compute_fabric, "Sovereign compute fabric", "compute",
     {"endpoint": f"{_API}/compute-pool-hardened"}),
    (_tile_governance, "Governance / restraint", "governance",
     {"endpoint": f"{_API}/restraint/info"}),
]


# Short-TTL cache for the composed manifest — the SAME TTLCache helper the fabric tile
# uses (szl_backend_hardening). A GET serves the last real composition for the TTL window
# instead of re-walking every tile; the cache only ever holds real producer output and
# injects a `cached_at` ISO stamp so a reader sees exactly how fresh it is.
_MANIFEST_TTL = 20.0  # seconds
_MANIFEST_CACHE_LOCK = threading.Lock()


def _manifest_pin():
    """Read the inventory binding without starting a probe."""
    try:
        import szl_backend_hardening as bh
    except ImportError:
        # The compute tile itself reports unavailable without this dependency.
        return None
    read_pin = getattr(bh, "blackwell_pin", None)
    return read_pin() if read_pin is not None else None


def _manifest_cache(app=None):
    """Use a per-app cache for HTTP requests; retain a module cache for CLI callers.

    Reuses szl_backend_hardening.TTLCache. Lazy so importing this module never hard-
    depends on the helper at import time (the manifest still works if it is absent —
    see build_manifest's fallback)."""
    # Concurrent first readers must share the same per-app single-flight cache.
    with _MANIFEST_CACHE_LOCK:
        cache = (getattr(app.state, "szl_frontier_manifest_cache", None)
                 if app is not None else getattr(_manifest_cache, "_cache", None))
        # Replace the whole cache on rotation. An old in-flight composition can
        # only populate its detached cache. Pin metadata stays off the wire.
        pin = _manifest_pin()
        if cache is None or getattr(cache, "_frontier_pin", None) != pin:
            import szl_backend_hardening as bh
            cache = bh.TTLCache(ttl=_MANIFEST_TTL)
            cache._frontier_pin = pin
            if app is not None:
                app.state.szl_frontier_manifest_cache = cache
            else:
                _manifest_cache._cache = cache  # type: ignore[attr-defined]
        return cache


def _build_manifest(app=None) -> dict:
    """Compose the live manifest. 200 with surviving tiles even if a sub-source is down."""
    tiles: list[dict] = []
    for fn, name, category, prov in _TILE_SPECS:
        producer = (lambda: _tile_governance(app)) if fn is _tile_governance else fn
        tile, err = _safe(producer)
        tiles.append(tile if tile is not None
                     else _unavailable_tile(name, category, prov, err or "unknown error"))

    # Composite capability — always present, but UNAVAILABLE until a real write has
    # minted an artifact. A manifest read never creates operational evidence.
    concept, c_err = _safe(_concept_tile_inference_provenance)
    if concept is None:  # pragma: no cover — the concept tile is pure data
        concept = _unavailable_tile("Composite inference-provenance receipt",
                                    "frontier-concept", {}, c_err or "unknown error")
    tiles.append(concept)

    # Composition may itself take longer than the remaining meter window.
    # Downgrade before calculating both the card and the aggregate.
    composed_at = _now_iso()
    for tile in tiles:
        if _expired_energy_window(tile, composed_at):
            tile["label"] = UNAVAILABLE
            evidence = tile["operational_evidence"]
            evidence["satisfied"] = False
            evidence["reasons"].append("measured_energy_window_stale")

    label_counts: dict[str, int] = {}
    for t in tiles:
        label_counts[t["label"]] = label_counts.get(t["label"], 0) + 1
    degraded = [t["name"] for t in tiles if not t.get("ok", True)]
    reachable = [t["name"] for t in tiles if t.get("ok", True)]
    readiness_rows = []
    for index, tile in enumerate(tiles):
        ready, reasons = _tile_operational_readiness(tile)
        evidence = tile.get("operational_evidence")
        predicate = evidence.get("predicate") if isinstance(evidence, dict) else None
        if not isinstance(predicate, str) or not predicate.strip():
            predicate = None
        # A by-design-never-satisfiable tile is REPORTED (not_runtime_verifiable)
        # and never blocks runtime readiness. Absence of the marker keeps the
        # historical fail-closed meaning for every other tile (#3654).
        runtime_satisfiable = not (isinstance(evidence, dict)
                                   and evidence.get("runtime_satisfiable") is False)
        expectation = None
        if not runtime_satisfiable:
            raw_expectation = evidence.get("expectation")
            expectation = (str(raw_expectation).strip()
                           if isinstance(raw_expectation, str) and raw_expectation.strip()
                           else None)
        # The card and the roll-up consume the same decision from this composition.
        # Do not re-probe, infer a dependency, or turn a source link into proof.
        # Copy the producer envelope so annotating it cannot mutate its source.
        tiles[index] = {
            **tile,
            "operational_readiness": {
                "schema": _CAPABILITY_READINESS_SCHEMA,
                "state": "READY" if ready else "NOT_READY",
                "ready": ready,
                "predicate": predicate,
                "reasons": list(reasons),
                "source_reachable": bool(tile.get("ok", True)),
            },
        }
        readiness_rows.append({
            "name": tile["name"], "ready": ready, "reasons": reasons,
            "runtime_satisfiable": runtime_satisfiable,
            "expectation": expectation,
        })
    # Readiness gates only on tiles whose predicate a live runtime can satisfy.
    # By-design-never-satisfiable tiles are reported below, never hidden, and
    # never blocking (#3654). The blocked row shape is unchanged for consumers.
    blocked = [{"name": row["name"], "ready": row["ready"], "reasons": row["reasons"]}
               for row in readiness_rows
               if row["runtime_satisfiable"] and not row["ready"]]
    not_runtime_verifiable = [
        {"name": row["name"], "expectation": row["expectation"]}
        for row in readiness_rows if not row["runtime_satisfiable"]
    ]
    all_sources_reachable = len(degraded) == 0
    operationally_ready = not blocked and bool(tiles)

    return {
        "ok": True,
        "endpoint": "frontier/manifest",
        "service": "a11oy.frontier.manifest",
        "what": ("one honest roll-up of the SZL governed-provenance ecosystem — every "
                 "capability as a tile with its own honesty label and "
                 "a provenance pointer. Composed live, in-process, from the wired surfaces."),
        "doctrine": (
            "v11: REAL composed data only. No label is upgraded (orbital stays MODELED, "
            "ROADMAP stays ROADMAP). reachable/running/survives_redeploy are REAL-PROBE-ONLY "
            "and read straight from the live surfaces. A down sub-source yields an honest "
            "UNAVAILABLE tile, never a fabricated OK. The composite receipt remains "
            "UNAVAILABLE until a real governed write has minted an artifact. "
            "Runtime readiness gates only on runtime-satisfiable tiles; "
            "by-design-reported capabilities are listed in not_runtime_verifiable. "
            "Λ = Conjecture 1."
        ),
        "universal_verifier": {
            "what": "judge-facing integrity layer: paste ANY receipt digest from ANY shared "
                    "szl_khipu organ (immune, materials, kverify, provenance, sda, "
                    "nemo_agents) and get a COMPUTED hash-chain PASS|FAIL|NOT_FOUND",
            "verify_post": _KHIPU_VERIFY,
            "verify_link": _KHIPU_VERIFY_PATH,
            "organs": _KHIPU_ORGANS,
            "method": "integrity-only SHA3-256 seal recompute + prev-link re-walk to genesis; "
                      "digest_matches + chain_to_genesis_verified are COMPUTED, never "
                      "asserted; this does not verify authorship",
            "signature_status": ("NOT_VERIFIED_INTEGRITY_ONLY; DSSE_PLACEHOLDER is not a "
                                 "cryptographic signature"),
            "khipu_kind": ("tamper-evident integrity chain only; authorship remains blocked "
                           "until a real DSSE signature is verified; BFT/consensus is "
                           "Conjecture 2"),
        },
        "labels_legend": {
            "MEASURED": ("observed data within the tile's stated scope; a transport probe "
                         "does not verify inference, ownership, or a signature"),
            "MODELED": "design artifact derived from a real measurement (e.g. orbital joules from ground coeff)",
            "ROADMAP": "named forward work; no fabricated artifact",
            "SAMPLE": "illustrative sample value, never billable/live",
            "UNAVAILABLE": "source, dependency, or required artifact unavailable right now",
        },
        "summary": {
            "tiles": len(tiles),
            "label_counts": label_counts,
            "degraded_tiles": degraded,
            "source_reachability": {
                "state": "REACHABLE" if all_sources_reachable else "DEGRADED",
                "all_sources_reachable": all_sources_reachable,
                "reachable_tiles": reachable,
                "unavailable_tiles": degraded,
            },
            "operational_readiness": {
                "state": "READY" if operationally_ready else "NOT_READY",
                "ready": operationally_ready,
                "ready_tiles": [row["name"] for row in readiness_rows if row["ready"]],
                "blocked_tiles": blocked,
                # By-design-never-satisfiable capabilities with the expectation text
                # that explains each. Neither ready nor blocked: readiness gates only
                # on tiles a live runtime can actually satisfy (#3654).
                "not_runtime_verifiable": not_runtime_verifiable,
            },
            # Deprecated for old clients. This value is intentionally stricter than source
            # reachability and cannot be true while a required tile is stopped, unminted,
            # modeled, sampled, or unavailable.
            "all_sources_live": operationally_ready,
            "all_sources_live_compatibility": {
                "deprecated": True,
                "meaning": "legacy alias for operational_readiness.ready; not source reachability",
                "value": operationally_ready,
            },
        },
        "capabilities": tiles,
        "timestamp_utc": composed_at,
    }


def _fabric_window_elapsed(snapshot: dict) -> bool:
    """A cached compute card cannot extend the transport or receipt window.

    Recheck only the clock on reads. A full composition still owns verification
    and the join to the reachable node. One expired row invalidates the entire
    snapshot so the card, explanation and aggregate change together.
    """
    for tile in snapshot.get("capabilities", []):
        if tile.get("category") != "compute":
            continue
        # Once downgraded, a card with no reachability or receipt must be cacheable.
        if not tile.get("nodes_reachable") and not tile.get("inference_verified"):
            continue
        from szl_compute_pool_contract import (
            _freshness_seconds, _iso, _RECEIPT_FUTURE_SKEW_S, _transport_current,
        )

        now = datetime.datetime.now(datetime.timezone.utc)
        provenance = tile.get("provenance")
        probe = _iso(provenance.get("cached_at")) if isinstance(provenance, dict) else None
        if not _transport_current(probe, now):
            return True
        if not tile.get("inference_verified"):
            continue
        rows = tile.get("inference_evidence")
        if not isinstance(rows, list) or not rows:
            return True
        max_age = _freshness_seconds()
        for row in rows:
            observed = _iso(row.get("observed_at")) if isinstance(row, dict) else None
            if observed is None:
                return True
            age = (now - observed).total_seconds()
            if not -_RECEIPT_FUTURE_SKEW_S <= age <= max_age:
                return True
    return False


def _refresh_cached_inventory(cache, pin) -> None:
    # A manifest hit skips the compute tile. Let the inventory cache decide
    # whether its remaining lifetime warrants a single background refresh.
    # The hint is optional. Normal expiry and every readiness check still apply.
    try:
        peek = getattr(cache, "peek", None)
        if not callable(peek) or peek() is None:
            return
        from szl_backend_hardening import refresh_fabric_if_due
        refresh_fabric_if_due(pin)
    except Exception:  # noqa: BLE001
        return


def build_manifest(app=None) -> dict:
    """Cached entrypoint: serve the last real composition for _MANIFEST_TTL seconds.

    Reuse a composition only while its model, digest, forward, meter and receipt windows
    and signer observations remain current. If the cache is unavailable,
    compose a fresh manifest."""
    compose = lambda: _build_manifest(app)
    for _ in range(2):
        pin = _manifest_pin()
        try:
            cache = _manifest_cache(app)
            if getattr(cache, "_frontier_pin", None) != pin:
                continue
            _refresh_cached_inventory(cache, pin)
            snapshot = cache.get_or_compute(compose)
            if _fabric_sweep_landed(snapshot):
                # Recompose once. Skip the invalidation when another reader has
                # already replaced this snapshot, so readers do not undo each other.
                if cache.peek() is snapshot:
                    cache.invalidate()
                snapshot = cache.get_or_compute(compose)
            signer_changed = False
            if app is not None:
                # A cached READY must not outlive its signer/verifier observation.
                # This is a read-only recheck: it never mints or verifies a receipt.
                live, _ = _safe(lambda: _tile_governance(app))
                cached = next((tile for tile in snapshot.get("capabilities", [])
                               if tile.get("category") == "governance"), {})
                live_ready = live.get("signature_verified") is True if live else False
                cached_ready = cached.get("signature_verified") is True
                live_identity = (live.get("signer_health") or {}).get("signer_identity") if live else None
                cached_identity = (cached.get("signer_health") or {}).get("signer_identity")
                signer_changed = (live_ready, live_identity) != (cached_ready, cached_identity)
            if signer_changed or _fabric_window_elapsed(snapshot) or _energy_window_elapsed(snapshot):
                cache.invalidate()
                snapshot = cache.get_or_compute(compose)
        except Exception:  # noqa: BLE001 — an unavailable cache cannot supply readiness
            snapshot = compose()
        # A rotation during a slow composition or signer read also invalidates
        # the result. Retry once, then let handle_manifest report unavailable.
        if _manifest_pin() == pin:
            # A replacement, uncached build or final pin read can outlast a
            # receipt. Fail closed here without starting another composition.
            if _fabric_window_elapsed(snapshot):
                raise RuntimeError("compute evidence outside freshness window")
            if _energy_window_elapsed(snapshot):
                raise RuntimeError("energy evidence outside freshness window")
            return snapshot
    raise RuntimeError("compute inventory changed during manifest read")


def handle_manifest(app=None) -> dict:
    """GET /frontier/manifest — handler used by FastAPI and __main__."""
    try:
        return build_manifest(app)
    except Exception as exc:  # never 500: honest degraded response
        return {
            "ok": False,
            "endpoint": "frontier/manifest",
            "error": str(exc),
            "doctrine": "v11: manifest unavailable; no fabricated capability emitted.",
            "timestamp_utc": _now_iso(),
        }


# ---------------------------------------------------------------------------
# FastAPI router registration — mirrors szl_orbital_topology.register() exactly.
# ---------------------------------------------------------------------------

def register(app, ns: str = "a11oy") -> str:
    """Mount the frontier manifest endpoint on the FastAPI ``app``. Returns a status string."""
    from fastapi.responses import JSONResponse

    base = f"/api/{ns}/v1/frontier"

    @app.get(f"{base}/manifest")
    def _frontier_manifest():
        """One honest roll-up of every live capability with its label + provenance pointer."""
        return JSONResponse(handle_manifest(app))

    return "frontier-manifest-wired:1"


# ---------------------------------------------------------------------------
# Self-test — verifies composition, honest labels, no-upgrade + no-fabrication.
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import json as _json
    import sys as _sys

    print("=" * 72)
    print("szl_frontier_manifest — self-test (honest roll-up, no label upgrade)")
    print("=" * 72)

    m = build_manifest()
    blob = _json.dumps(m)

    # 1) it composed a non-trivial set of tiles and returned ok:true
    assert m["ok"] is True
    assert m["endpoint"] == "frontier/manifest"
    tiles = m["capabilities"]
    assert len(tiles) >= 7, f"expected the full capability set, got {len(tiles)}"
    print(f"[1] composed {len(tiles)} capability tiles, ok:true  OK")

    # 2) every tile carries an honest label from the allowed vocabulary + a provenance pointer
    allowed = {MEASURED, MODELED, ROADMAP, SAMPLE, UNAVAILABLE}
    names = set()
    for t in tiles:
        assert t["label"] in allowed, f"tile {t['name']} has non-vocabulary label {t['label']}"
        assert isinstance(t.get("provenance"), dict) and t["provenance"], \
            f"tile {t['name']} missing provenance pointer"
        names.add(t["name"])
    print(f"[2] every tile labeled + has a provenance pointer  OK")

    # 3) orbital tile is MODELED and NEVER reachable/MEASURED-upgraded
    orb = next(t for t in tiles if t["category"] == "orbital")
    assert orb["label"] == MODELED, f"orbital must stay MODELED, got {orb['label']}"
    assert orb.get("on_orbit_hardware") is False
    assert orb.get("reachable_nodes", 0) == 0, "orbital reachable_nodes must be 0 (no hardware)"
    print("[3] orbital tile MODELED, on_orbit_hardware=False, reachable_nodes=0  OK")

    # 4) the #1 frontier composite tile READS the provenance chain; it NEVER mints a
    #    receipt on a manifest GET. A fresh process has an empty provenance chain, so the
    #    tile is honestly UNAVAILABLE / no-artifact; building the manifest must not grow it.
    import szl_khipu as _kh
    import szl_provenance_receipt as _pr
    _prov = _kh.get_dag(_pr._KHIPU_ORGAN, ns="a11oy")
    _before = _prov.depth()
    _ = build_manifest()  # second compose — must still not mint
    _after = _prov.depth()
    assert _after == _before, (
        f"manifest GET must NOT mint a provenance receipt (chain grew {_before}->{_after})")
    concept = next(t for t in tiles if t["category"] == "frontier-concept")
    assert concept["label"] in (UNAVAILABLE, MEASURED), concept["label"]
    # On a fresh process (empty chain) the tile is honestly UNAVAILABLE with no artifact.
    if _before == 0:
        assert concept["label"] == UNAVAILABLE, \
            "empty chain -> honest UNAVAILABLE, no fabricated artifact"
        assert concept.get("on_artifact_minted") is False, "no composite minted by a GET"
        assert concept.get("composite_digest") is None, "no digest fabricated on a GET"
    assert concept["provenance"].get("chain_verified") is True, "provenance chain must verify"
    print(f"[4] composite tile READS the chain (no mint on GET); chain depth stable "
          f"{_before}=={_after}, label={concept['label']}  OK")

    # 5) labels legend + summary present; degraded tiles (if any) reported honestly
    assert "labels_legend" in m and "summary" in m
    assert "source_reachability" in m["summary"]
    assert "operational_readiness" in m["summary"]
    print(f"[5] summary: {_json.dumps(m['summary'])}")

    # 6) by-design-never-satisfiable tiles are REPORTED (not_runtime_verifiable),
    #    never silently blocking and never silently hidden (#3654).
    op = m["summary"]["operational_readiness"]
    nrv = {row["name"]: row for row in op.get("not_runtime_verifiable", [])}
    blocked_names = {row["name"] for row in op["blocked_tiles"]}
    assert "Orbital compute tier" in nrv and "Orbital compute tier" not in blocked_names
    assert "Signed UDS bundle" in nrv and "Signed UDS bundle" not in blocked_names
    assert nrv["Orbital compute tier"]["expectation"], "expectation must be reported"
    assert (len(op["ready_tiles"]) + len(op["blocked_tiles"]) + len(nrv)
            == len(tiles)), "ready + blocked + by-design must partition the tiles"
    print(f"[6] by-design tiles reported, not blocking: {sorted(nrv)}  OK")

    print("\n--- tiles (name / label / status) ---")
    for t in tiles:
        print(f"  - {t['name']:38s} {t['label']:11s} {t['status']}")
    print("\nok:true checks:6")
    _sys.exit(0)
