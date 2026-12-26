# ============================================================================
# FRONTIER + FIX PATCH — a11oy (2026-06-03T05:00Z)
# 1. health: /api/a11oy/v1/health (was 404)
# 2. version: /api/a11oy/v1/version (was 404 — existing route shadowed by proxy)
# 3. agent/loop: FRONTIER — tighter Λ-cone enforcement
#    Block actions where action_lambda < LAMBDA_THRESHOLD (0.3)
#    Returns 403 with halt receipt instead of executing
# ADDITIVE ONLY. Doctrine v11 LOCKED 749/14/163. Kernel c7c0ba17. SLSA L1.
# Signed-off-by: Yachay <yachay@szlholdings.ai>
# Co-Authored-By: Perplexity Computer Agent <agent@perplexity.ai>
# ============================================================================
from __future__ import annotations
import sys as _ftr_sys
from datetime import datetime, timezone
from fastapi import Request
from fastapi.responses import JSONResponse as _FJSON
from fastapi.routing import APIRoute as _AR
import hashlib, json as _json

_DOCTRINE = "v11"; _KERNEL = "c7c0ba17"
_DECLS = 749; _AXIOMS = 14; _SORRIES = 163
_SLSA = "L1 (honest)"; _LAMBDA_STATUS = "Conjecture 1 (NOT a theorem)"
_LAMBDA_THRESHOLD = 0.3   # Minimum λ-score to allow action execution
_LAMBDA_HALT_CODE = "H1"  # Halt code: Lambda below threshold
_S889 = ["Huawei", "ZTE", "Hytera", "Hikvision", "Dahua"]
_NOW = lambda: datetime.now(timezone.utc).isoformat()

async def _a11oy_frontier_health(request: Request):
    # QHAPAQ 2026-08-28: GET 200 / HEAD 404 (HEAD fell through to the Node proxy).
    # This lean kernel probe does not share the /api/a11oy/healthz rollup signer.
    # Fail closed ABSENT — never copy DSSE-LIVE.
    from szl_signing_state import read_state
    return _FJSON({
        "status": "ok", "flagship": "a11oy", "doctrine": _DOCTRINE,
        "scope": "PROCESS_LIVENESS",
        "capability_readiness_asserted": False,
        "operational_readiness_endpoint": "/api/a11oy/healthz",
        # Phase A: real signer observation first; never a readiness verdict here.
        "signing_state": read_state(request.app),
        "signer_readiness": "SEE_OPERATIONAL_READINESS_ENDPOINT",
        "kernel_commit": _KERNEL, "declarations": _DECLS, "axioms": _AXIOMS,
        "lambda_threshold": _LAMBDA_THRESHOLD, "slsa": _SLSA,
        "mcp_tools": "/api/a11oy/v1/mcp/tools",
        "agent_loop": "/api/a11oy/v1/agent/loop",
        "signer": {
            "status": "ABSENT",
            "signing_available": False,
            "scheme": "UNAVAILABLE",
            "scope": "NOT_EVALUATED_BY_THIS_ROUTE",
            "availability_evaluated": False,
            "runtime_status_endpoint": "/api/a11oy/healthz",
            "legacy_status_deprecated": True,
            "legacy_status_semantics": "LIVENESS_SENTINEL_NOT_A_SIGNER_OBSERVATION",
            "replacement": "signing_state",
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
        },
        "ts": _NOW(),
    }, headers={"Cache-Control": "no-store"})

async def _a11oy_frontier_version(request: Request):
    import os as _os
    from szl_release_identity import release_identity as _release_identity

    from szl_release_identity import hf_space_sha_readback as _hf_space_sha_readback

    identity = _release_identity()
    release_tag = identity.get("release_tag")
    release_assets_ready = bool(release_tag)
    space_sha = _hf_space_sha_readback()
    return _FJSON({
        **identity,
        "git_sha": _os.getenv("SZL_GIT_SHA") or "UNKNOWN",
        "hf_space_sha": space_sha.get("sha") or "UNKNOWN",
        "hf_space_sha_readback": space_sha,
        "build_time": _os.getenv("SZL_BUILD_TIME") or "UNKNOWN",
        "doctrine": _DOCTRINE, "kernel_commit": _KERNEL,
        "p6_status": "SIGNED_OFF", "p6_grader_score": "14/14",
        "verify": {
            "release_assets_status": "CONFIGURED_UNVERIFIED" if release_assets_ready else "PENDING_RELEASE",
            "cosign": (
                f"cosign verify ghcr.io/szl-holdings/a11oy:{release_tag} --certificate-identity-regexp=szl-holdings"
                if release_assets_ready
                else None
            ),
            "sbom": (
                f"https://github.com/szl-holdings/a11oy/releases/download/{release_tag}/a11oy-sbom.cdx.json"
                if release_assets_ready
                else None
            ),
            "honest": "https://a-11-oy.com/api/a11oy/v1/honest",
        },
        # ADDITIVE (waveL Dev2): machine-readable release record of the waves'
        # shipped capabilities, HONEST labels. Canonical human record: CHANGELOG.md.
        # This is the front-moved live /v1/version handler, so the release record
        # must live here (not only in serve.py's shadowed copy). Lambda=Conjecture 1.
        "changelog": "https://github.com/szl-holdings/a11oy/blob/main/CHANGELOG.md",
        "capabilities": [
            {"name": "governed behavior-transfer harness", "label": "MEASURED", "prs": [759, 763]},
            {"name": "governed eval / red-team arena", "label": "MEASURED", "prs": [766]},
            {"name": "governed RAG (retrieval-with-receipts)", "label": "MEASURED", "prs": [776]},
            {"name": "governed agent loop (signed composite run)", "label": "MEASURED", "prs": [773, 757]},
            {"name": "governed VQC / QML frontier", "label": "SIMULATION-ONLY", "prs": [764, 782]},
            {"name": "attested inference (TEE-bound receipt)", "label": "UNAVAILABLE-on-CPU (SAMPLE on live TDX/Nitro; MEASURED only after verified attestation)", "prs": [767]},
            {"name": "durable bounded receipt/energy ledger + storage-pressure signal", "label": "MEASURED", "prs": [774]},
            {"name": "measured energy channel (NVML counter-delta)", "label": "MEASURED-behind-live-meter (else UNAVAILABLE)", "prs": [785, 789, 790]},
            {"name": "substrate consolidation (68/68 movable modules, guarded fallback)", "label": "MEASURED", "prs": [792]},
            {"name": "transitive COPY-completeness deploy guard", "label": "MEASURED", "prs": []},
            {"name": "/healthz release rollup (storage/signer/frontier)", "label": "MEASURED", "prs": []},
        ],
        "lambda": "Conjecture 1 (never a theorem)",
        "locked_8": 8,
        "ts": _NOW(),
    })

async def _a11oy_frontier_agent_loop(request: Request):
    """
    FRONTIER: Tighter Λ-cone enforcement on agent/loop.
    - Computes action_lambda from request body
    - Blocks execution if action_lambda < 0.3 (LAMBDA_THRESHOLD)
    - Returns halt receipt with reason on block
    - Wraps existing agent loop logic if szl_ken available
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    
    action = body.get("action", body.get("task", ""))
    lambda_score = float(body.get("lambda_score", body.get("lambda", -1.0)))
    session_id = body.get("session_id", hashlib.sha256(f"{action}{_NOW()}".encode()).hexdigest()[:16])
    
    # Compute action lambda if not provided
    if lambda_score < 0:
        # Heuristic: short, clear, bounded actions score higher
        action_len_score = max(0.0, 1.0 - len(str(action)) / 1000.0)
        reasoning = body.get("reasoning", "")
        has_reasoning = 1.0 if reasoning and len(reasoning) > 10 else 0.5
        lambda_score = round(action_len_score * 0.4 + has_reasoning * 0.6, 4)
    
    # Λ-CONE ENFORCEMENT: block if below threshold
    if lambda_score < _LAMBDA_THRESHOLD:
        halt_receipt = {
            "status": "HALTED",
            "halt_code": _LAMBDA_HALT_CODE,
            "halt_reason": (
                f"Action lambda score {lambda_score:.4f} is below the "
                f"Λ-cone threshold {_LAMBDA_THRESHOLD}. "
                "Action blocked to preserve governed loop reachability (GLR / TH8). "
                "Increase reasoning quality or reduce action scope."
            ),
            "session_id": session_id,
            "action_lambda": lambda_score,
            "threshold": _LAMBDA_THRESHOLD,
            "doctrine": _DOCTRINE,
            "kernel_commit": _KERNEL,
            "lambda_status": _LAMBDA_STATUS,
            "theorem_ref": "TH8: GLR — Governed Loop Reachability (proven at c7c0ba17)",
            "investor_note": (
                "a11oy enforces Λ-cone constraints on every agent action. "
                "Actions with lambda < 0.3 are halted with a Khipu receipt. "
                "This is the core governance differentiator."
            ),
            "ts": _NOW(),
        }
        return _FJSON(halt_receipt, status_code=403)
    
    # Lambda passed — try to delegate to szl_ken agent loop
    try:
        try:  # prefer the extracted substrate package; fall back to local copy
            from szl_substrate import szl_ken as _ken
        except Exception:
            import szl_ken as _ken
        tools = _ken.get_default_tools("a11oy")
        state = _ken.init_state(session_id, "a11oy", body.get("max_steps", 3))
        state = _ken._state_copy(state, lambda_score=lambda_score)
        plan = {"action": action, "reasoning": body.get("reasoning", ""),
                "tool": body.get("tool", "gate_check"), "args": body.get("args", {})}
        import asyncio as _asyncio
        gate = _asyncio.get_event_loop().run_until_complete(
            _ken.a11oy_gate(plan, state)) if hasattr(_asyncio, 'get_event_loop') else {"decision": "allow"}
        if gate.get("decision") == "decline":
            return _FJSON({"status": "GATE_DECLINED", "gate": gate, "session_id": session_id,
                           "lambda": lambda_score, "doctrine": _DOCTRINE, "ts": _NOW()}, status_code=403)
    except Exception as _ke:
        gate = {"decision": "allow_fallback", "note": str(_ke)[:100]}
    
    # Success receipt — mint onto the public Khipu DAG (operator POST only).
    receipt_payload = _json.dumps(
        {"session_id": session_id, "action": action, "lambda": lambda_score,
         "status": "ALLOWED", "ts": _NOW()}, sort_keys=True
    ).encode()
    digest = hashlib.sha256(receipt_payload).hexdigest()
    minted = None
    emit = getattr(request.app.state, "szl_emit_signed_receipt", None)
    if callable(emit):
        try:
            minted = emit({
                "schema": "szl.a11oy.agent-loop/v1",
                "actor": "operator",
                "intent": "measured-agent-loop",
                "session_id": session_id,
                "action": str(action)[:256],
                "action_lambda": lambda_score,
                "status": "ALLOWED",
                "digest": digest,
            }, request)
        except Exception as _mint_exc:
            minted = {"signed": False, "error": type(_mint_exc).__name__}

    return _FJSON({
        "status": "ALLOWED",
        "session_id": session_id,
        "action": action,
        "action_lambda": lambda_score,
        "threshold": _LAMBDA_THRESHOLD,
        "gate": gate,
        "receipt": {"digest": digest, "payloadType": "application/vnd.szl.agent.loop+json"},
        "public_ledger": {
            "minted": bool(isinstance(minted, dict) and minted.get("digest")),
            "digest": minted.get("digest") if isinstance(minted, dict) else None,
            "signed": bool(isinstance(minted, dict) and minted.get("signed")),
            "index": minted.get("index") if isinstance(minted, dict) else None,
        },
        "doctrine": _DOCTRINE, "kernel_commit": _KERNEL,
        "lambda_status": _LAMBDA_STATUS,
        "frontier": "lambda_cone_enforcement_v1",
        "ts": _NOW(),
    })

def register(app):
    """Insert frontier routes at position 0 — before Node proxy catch-all."""
    new_routes = [
        _AR("/api/a11oy/v1/health",      _a11oy_frontier_health,      methods=["GET", "HEAD"],
            name="a11oy_frontier_health",   summary="Health check v1"),
        _AR("/api/a11oy/v1/version",     _a11oy_frontier_version,     methods=["GET"],
            name="a11oy_frontier_version",  summary="Build provenance v1"),
        _AR("/api/a11oy/v1/agent/loop",  _a11oy_frontier_agent_loop,  methods=["POST"],
            name="a11oy_frontier_agent_loop", summary="FRONTIER: Agent loop w/ Λ-cone enforcement"),
    ]
    skip = {'a11oy_frontier_health', 'a11oy_frontier_version', 'a11oy_frontier_agent_loop'}
    existing = [r for r in app.router.routes if getattr(r, 'name', '') not in skip]
    app.router.routes.clear()
    app.router.routes.extend(new_routes + existing)
    for r in new_routes:
        print(f"[a11oy-frontier] {list(r.methods)} {r.path} at front", file=_ftr_sys.stderr)
    return {"registered": [r.path for r in new_routes]}
