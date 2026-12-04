# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
# Doctrine v11 — NEXUS analog workstation BIND hologram on a-11-oy.com.
"""
szl_nexus.py — BIND_AS_A11OY_PACKAGE status surface.

This module cites [szl-holdings/nexus](https://github.com/szl-holdings/nexus)
@ bf7765c as a pinned historical snapshot for the BIND hologram
(order AO-2026-08-29-003). That SHA is not current Nexus source and is not
the running Space. It does not rehost Loihi, BrainScaleS, or THAT silicon.
It does not open a fourth flagship. It does not add nexus.a-11-oy.com (no
second HF custom domain). Energy joule stays UNAVAILABLE. This surface does
not probe the Hub Space and does not mint LIVE or RUNNING. A dated
observation on 2026-12-03 found SZLHOLDINGS/nexus public and RUNNING at
source-bound revision 638792dc; that observation is not a production
certificate and is not a claim that the Space matches main.

Honesty (Doctrine v11 LOCKED):
  - NEXUS is SOFTWARE. Analog physics runs in the cited GitHub console.
  - Six modules only: Grid, Scope, Tape, Patch, Seq, Voice. HOLO is a CRT mode.
  - Five organs: YACHAY, YUYAY, YAWAR, OTel, KHIPU. WILLAY is a second-brain
    gate, not a sixth organ and not a seventh module.
  - Energy joule stays UNAVAILABLE unless RAPL energy_uj is actually read.
  - This surface does not probe the Hub Space and does not mint LIVE or RUNNING.
  - Receipts are UNSIGNED-honest. proven_trust stays false.
  - a-11-oy.com is not certified by this bind.
  - Λ = Conjecture 1. Locked-8 untouched.
  - Product host is a-11-oy.com/nexus. Proof host is a11oy.net (location only).
  - Never a11oy.com.

Endpoints (dual-registered under /api/{ns}/v1/nexus/* and /v1/nexus/*):
  GET /healthz  — process liveness + bind identity.
  GET /status   — read-only roll-up and unsigned digest; no receipt emission.

Stdlib only. Additive; try/except-guarded by the caller.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Dict, List

_ORGAN_NAME = "NEXUS analog workstation"
_KHIPU_ORGAN = "nexus"
_RECEIPT_TYPE = "SZL.Nexus.Status.v1"
_BIND = "BIND_AS_A11OY_PACKAGE"
_ORDER = "AO-2026-08-29-003"
_SOURCE = "https://github.com/szl-holdings/nexus"
_SOURCE_SHA = "bf7765ce1ff47102e3c9eefcd3b9c77368a009e4"
_FACTORY = "https://github.com/szl-holdings/a11oy-factory"
_HUB_SPACE = "https://huggingface.co/spaces/SZLHOLDINGS/nexus"
_PRODUCT = "https://a-11-oy.com"
_PROOF = "https://a11oy.net"
_LOCKED_PROVEN = ["F1", "F4", "F7", "F11", "F12", "F18", "F19", "F22"]
_KERNEL_COMMIT = "c7c0ba17"

# Cite the job. Do not clone the chip. Do not add a seventh module.
_FRONTIERS: List[Dict[str, str]] = [
    {"n": "analog", "title": "Analog computer", "cited": "SOFTWARE workstation in cited GitHub", "honesty": "SOFTWARE · not a physical chip"},
    {"n": "M1", "title": "Grid", "cited": "coefficient field / analog bank", "honesty": "SOFTWARE"},
    {"n": "M2", "title": "Scope", "cited": "phosphor CRT + HOLO mode", "honesty": "SOFTWARE · HOLO is a CRT mode"},
    {"n": "M3", "title": "Tape", "cited": "loop / capture deck", "honesty": "SOFTWARE"},
    {"n": "M4", "title": "Patch", "cited": "analog jack / hybrid IC", "honesty": "SOFTWARE"},
    {"n": "M5", "title": "Seq", "cited": "sequencer samples correlator (ADC)", "honesty": "SOFTWARE"},
    {"n": "M6", "title": "Voice", "cited": "Web Audio voice, not a seventh module", "honesty": "SOFTWARE"},
    {"n": "HOLO", "title": "CRT hologram", "cited": "WILLAY reconstruct on Scope", "honesty": "mode, not a module"},
    {"n": "O1", "title": "YACHAY", "cited": "AdEx cognition organ", "honesty": "SOFTWARE · organ 1/5"},
    {"n": "O2", "title": "YUYAY", "cited": "pacemaker If current", "honesty": "SOFTWARE · organ 2/5"},
    {"n": "O3", "title": "YAWAR", "cited": "traveling-wave organ", "honesty": "SOFTWARE · organ 3/5"},
    {"n": "O4", "title": "OTel", "cited": "optical write (3-factor STDP eligibility)", "honesty": "SOFTWARE · organ 4/5"},
    {"n": "O5", "title": "KHIPU", "cited": "bound / leak", "honesty": "SOFTWARE · organ 5/5"},
    {"n": "2BRN", "title": "WILLAY", "cited": "holographic second-brain gate on STP/STDP", "honesty": "gate, not a sixth organ"},
    {"n": "AdEx", "title": "AdEx Euler", "cited": "Brette & Gerstner 2005 (cite, do not clone silicon)", "honesty": "SOFTWARE"},
    {"n": "CORR", "title": "Correlator", "cited": "leaky product of X×Y (analog-correlator job)", "honesty": "SOFTWARE"},
    {"n": "SCH", "title": "Schmitt", "cited": "hysteresis clock for S&H", "honesty": "SOFTWARE"},
    {"n": "HYB", "title": "Hybrid IC", "cited": "sequencer samples correlator; REP accent loads analog IC", "honesty": "SOFTWARE"},
    {"n": "E", "title": "Energy", "cited": "RAPL / NVML joule channel", "honesty": "UNAVAILABLE unless RAPL reads"},
    {"n": "HUB", "title": "Hub Space", "cited": "SZLHOLDINGS/nexus", "honesty": "REPORTED public · dated 2026-12-03 observation, not a live probe"},
]


def _unsigned_receipt(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Stateless status digest; the legacy response field does not mint an event."""
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha3_256(blob).hexdigest()
    return {
        "receipt_type": _RECEIPT_TYPE,
        "organ": _KHIPU_ORGAN,
        "digest": digest,
        "alg": "sha3_256",
        "signature": None,
        "signed": False,
        "kind": "UNSIGNED-honest",
        "emitted": False,
        "chain_verified": False,
        "proven_trust": False,
        "note": ("Deterministic status digest only. No receipt was emitted; "
                 "no signature or receipt-chain verification is claimed."),
    }


def healthz() -> Dict[str, Any]:
    return {
        "ok": True,
        "service": "nexus",
        "organ": _ORGAN_NAME,
        "bind": _BIND,
        "certified": False,
        "proven_trust": False,
        "hub_running": False,
        "hub_public": True,
        "hub_observation": {
            "observed_at": "2026-12-04T02:15:00Z",
            "public": True,
            "runtime_stage": "RUNNING",
            "source_revision": "638792dc4b8f1a0e8655fae70c1a440d5df8bdf7",
            "evidence_class": "REPORTED",
            "note": "Dated observation only. This endpoint does not probe the Space and does not mint LIVE or RUNNING.",
        },
        "source": _SOURCE,
        "sha": _SOURCE_SHA,
        "modules": ["grid", "scope", "tape", "patch", "seq", "voice"],
        "organs": ["YACHAY", "YUYAY", "YAWAR", "OTel", "KHIPU"],
        "willay": "second-brain gate, not a sixth organ",
        "energy_joule": "UNAVAILABLE",
    }


def status() -> Dict[str, Any]:
    honesty = {
        "bind": _BIND,
        "order": _ORDER,
        "certified": False,
        "product_certificate": False,
        "second_flagship": False,
        "fourth_flagship": False,
        "nexus": "SOFTWARE",
        "modules": "exactly six (Grid, Scope, Tape, Patch, Seq, Voice). HOLO is a CRT mode.",
        "organs": "exactly five (YACHAY, YUYAY, YAWAR, OTel, KHIPU). WILLAY is a gate.",
        "energy_joule": "UNAVAILABLE unless RAPL energy_uj is actually read. Watts are not joules.",
        "hub": "REPORTED public (dated 2026-12-03 9:15 PM ET observation). This surface does not probe RUNNING. Not a public product origin.",
        "subdomain": "nexus.a-11-oy.com must not be added (no second HF custom domain).",
        "receipts": "UNSIGNED-honest",
        "proven_trust": False,
        "lambda": "Conjecture 1 (advisory, never a theorem, never green)",
        "khipu": "Conjecture 2",
        "factory": "bind, not a second flagship",
        "never": "a11oy.com",
        "cite_the_leader": True,
        "rehost_cited_chips": False,
        "fabricated_live": False,
        "physical_loihi": False,
        "physical_brainscales": False,
    }
    payload: Dict[str, Any] = {
        "ok": True,
        "service": "nexus",
        "organ": _ORGAN_NAME,
        "state": "BIND",
        "state_note": (
            "BIND hologram cited from a pinned historical GitHub snapshot (bf7765ce), "
            "not current Nexus source. Not a flagship. Not a production certificate "
            "of a-11-oy.com. The prior Hub note 'private / RUNNING UNAVAILABLE' is "
            "withdrawn. Dated 2026-12-03 9:15 PM ET observation: SZLHOLDINGS/nexus "
            "was public and RUNNING at source-bound 638792dc, not current with main "
            "684a2cd1. This surface does not probe the Space and does not mint LIVE "
            "or RUNNING. Six modules. Five organs. WILLAY is a second-brain gate. "
            "Energy UNAVAILABLE."
        ),
        "bind": _BIND,
        "order": _ORDER,
        "source": {
            "url": _SOURCE,
            "sha": _SOURCE_SHA,
            "evidence_class": "REPORTED",
            "canonical": False,
            "pinned_historical_snapshot": True,
            "note": "Pinned BIND hologram snapshot for order AO-2026-08-29-003. Not current Nexus source and not the running Space. Nexus main observed 2026-12-03 9:15 PM ET: 684a2cd1f5dd908d9b7674102c6af8c2b6142e51. Public Space served 638792dc4b8f1a0e8655fae70c1a440d5df8bdf7.",
        },
        "hub": {
            "url": _HUB_SPACE,
            "running": False,
            "public": True,
            "state": "OBSERVED",
            "evidence_class": "REPORTED",
            "observed_at": "2026-12-04T02:15:00Z",
            "source_revision": "638792dc4b8f1a0e8655fae70c1a440d5df8bdf7",
            "note": "The prior 'private / RUNNING UNAVAILABLE' note is withdrawn. Dated observation 2026-12-03 9:15 PM ET: the Space was public and RUNNING and served source-bound build 638792dc, which was not current with main 684a2cd1. This status surface does not probe the Space on each request and does not mint LIVE or RUNNING (hub.running stays false for that reason). Hugging Face is the artifact registry, not the front door. Not a production certificate.",
        },
        "factory": {"url": _FACTORY, "role": "Decision Cell Compiler", "bind": True, "flagship": False},
        "product": {"url": _PRODUCT, "path": "/nexus", "certified": False},
        "proof": {"url": _PROOF, "role": "location-only RECORD. Not a product host."},
        "modules": ["grid", "scope", "tape", "patch", "seq", "voice"],
        "organs": ["YACHAY", "YUYAY", "YAWAR", "OTel", "KHIPU"],
        "willay": {"role": "holographic second-brain gate", "organ": False, "module": False},
        "frontiers": _FRONTIERS,
        "locked_proven": {
            "set": _LOCKED_PROVEN,
            "count": len(_LOCKED_PROVEN),
            "kernel_commit": _KERNEL_COMMIT,
            "note": "EXACTLY 8 locked-proven. This bind adds nothing.",
        },
        "honesty": honesty,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    receipt_body = {
        "receipt_type": _RECEIPT_TYPE,
        "organ": _ORGAN_NAME,
        "state": "BIND",
        "sha": _SOURCE_SHA,
        "certified": False,
        "proven_trust": False,
        "hub_running": False,
        "hub_public": True,
        "energy_joule": "UNAVAILABLE",
        "modules": 6,
        "organs": 5,
    }
    payload["khipu_receipt"] = _unsigned_receipt(receipt_body)
    return payload


def register(app, ns: str = "a11oy") -> Dict[str, Any]:
    from fastapi.responses import JSONResponse

    prefixes = [f"/api/{ns}/v1/nexus", "/v1/nexus"]
    routes: List[str] = []
    try:
        from starlette.routing import Route

        def _health(_r=None):  # noqa: ANN001
            return JSONResponse(healthz())

        def _status(_r=None):  # noqa: ANN001
            return JSONResponse(status())

        for p in prefixes:
            app.router.routes.insert(0, Route(f"{p}/healthz", _health, methods=["GET", "HEAD"]))
            app.router.routes.insert(0, Route(f"{p}/status", _status, methods=["GET", "HEAD"]))
            routes.extend([f"{p}/healthz", f"{p}/status"])
    except Exception:
        async def _h_health():  # noqa: ANN202
            return JSONResponse(healthz())

        async def _h_status():  # noqa: ANN202
            return JSONResponse(status())

        for p in prefixes:
            app.add_api_route(f"{p}/healthz", _h_health, methods=["GET", "HEAD"], include_in_schema=True)
            app.add_api_route(f"{p}/status", _h_status, methods=["GET", "HEAD"], include_in_schema=True)
            routes.extend([f"{p}/healthz", f"{p}/status"])

    print(
        f"[{ns}] szl_nexus routes registered "
        f"(BIND hologram, {len(routes)} routes, not a flagship, not certified, hub observed public)",
        flush=True,
    )
    return {"ok": True, "ns": ns, "organ": _ORGAN_NAME, "bind": _BIND, "certified": False, "routes": routes}


def _selftest() -> Dict[str, Any]:
    h = healthz()
    s = status()
    assert h["ok"] is True and h["certified"] is False and h["hub_running"] is False
    assert h["hub_public"] is True
    assert h["hub_observation"]["evidence_class"] == "REPORTED"
    assert h["energy_joule"] == "UNAVAILABLE"
    assert h["modules"] == ["grid", "scope", "tape", "patch", "seq", "voice"]
    assert len(h["organs"]) == 5
    assert s["state"] == "BIND"
    assert s["honesty"]["certified"] is False
    assert s["honesty"]["proven_trust"] is False
    assert s["honesty"]["fourth_flagship"] is False
    assert s["honesty"]["nexus"] == "SOFTWARE"
    assert "UNAVAILABLE" in s["honesty"]["energy_joule"]
    assert s["hub"]["running"] is False
    assert s["hub"]["public"] is True
    assert s["hub"]["state"] == "OBSERVED"
    assert s["source"]["canonical"] is False
    assert s["source"]["pinned_historical_snapshot"] is True
    assert s["source"]["sha"] == _SOURCE_SHA
    assert "private" not in s["state_note"].lower() or "withdrawn" in s["state_note"].lower()
    assert "RUNNING UNAVAILABLE" not in s["honesty"]["hub"]
    assert len(s["frontiers"]) == 20
    assert s["product"]["path"] == "/nexus"
    assert s["product"]["certified"] is False
    assert "a11oy.com" in s["honesty"]["never"]
    assert s["khipu_receipt"]["proven_trust"] is False
    assert s["state"] != "LIVE"
    assert s["state"] != "RUNNING"
    dumped = json.dumps(s)
    assert "nexus.a-11-oy.com" in dumped  # forbidden, disclosed as must-not-add
    assert "Loihi" not in dumped or s["honesty"]["physical_loihi"] is False
    return {"ok": True, "state": s["state"], "sha": s["source"]["sha"], "frontiers": len(s["frontiers"])}


if __name__ == "__main__":
    print(json.dumps(_selftest(), indent=2))
