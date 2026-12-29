# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173 · Doctrine v11
# Authored by Yachay (CTO) + Perplexity Computer Agent — a11oy LLM Hub Registry
# Co-Authored-By: Perplexity Computer Agent <agent@perplexity.ai>
# Signed-off-by: Stephen P. Lutar Jr. <stephenlutar2@gmail.com>
"""
szl_llm_registry — A11oy is the portfolio model registry and operator forum; szl-holdings/szl-router is the canonical routing-runtime source.

Every model a11oy can route to is declared here as the canonical Model Registry.
Policy, Reasoning, and killinchu mirror a11oy's model-access by importing this roster
via /api/a11oy/v1/llm/registry (the "forum" — shared receipt/decision substrate).

KEY DESIGN DECISIONS (from founder):
  1. A11oy catalogs approved model routes; szl-router owns runtime routing and provider fallback.
  2. Operator and a11oy share the same "forum" (receipt/decision substrate).
     a11oy ingests it so the rest of the ecosystem can mirror model-access.
  3. The tier→model routing is backed by szl_brain.TIERS (real, production-locked).
  4. Every routing decision emits a Λ-receipt (Khipu DAG, DSSE-signed when key present).
  5. model_weight_sha256 cryptographically binds each receipt to the weights in use.

HONESTY (Doctrine v11 LOCKED):
  - No API key is wired in the HF Space — responses are HONEST STUBS.
  - Tier selection, Λ arithmetic, receipt generation, DSSE signing are ALL REAL.
  - model_weight_sha256: real SHA-256 from szl_rag.get_model_weight_sha256() or stub.
  - Available flag = "available on a11oy" means routing is supported; key in env optional.

NEW ENDPOINTS (ADDITIVE — registered before Node proxy + SPA catch-all):
  GET  /api/a11oy/v1/llm/registry              — full model roster (all tiers, all providers)
  GET  /api/a11oy/v1/llm/registry/{model_id}   — single model detail + routing config
  POST /api/a11oy/v1/llm/route                 — Λ-gated tier selection + receipt
  GET  /api/a11oy/v1/llm/forum                 — bounded public forum projection (no raw receipts)
  POST /api/a11oy/v1/llm/forum/ingest          — ingest a receipt from Operator / organ mirror
  GET  /api/a11oy/v1/llm/ecosystem-mirror      — declared catalog projection for organ mirrors
  GET  /api/a11oy/v1/llm/sovereign/health      — per-node sovereign-mesh reachability matrix (Wave N)

SOVEREIGN MESH (Wave N, Dev 3): SZL_LOCAL_LLM_URL is the PRIMARY own-metal node;
SZL_SOVEREIGN_NODES is a comma list of additional tailnet base URLs
(e.g. http://tower.tailnet:11434/v1). We probe each honestly (short timeout),
route own-metal-first to the FIRST reachable node, and fall through to free/paid
ONLY when NO sovereign node is reachable. See SOVEREIGN_REMOTE.md for the exact
Tower-side OLLAMA_HOST=0.0.0.0:11434 + Tailscale setup and the laptop env.

Doctrine v11 LOCKED — 749/14/163 — c7c0ba17 · Λ = Conjecture 1 (NEVER a theorem).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from szl_provider_http import completed_generation_text, http_json as _bounded_http_json
from szl_operator_auth import operator_refusal
from szl_model_access import (ModelAccessConfigurationError,
                              model_access_catalog_request, model_access_configured)

DOCTRINE = "v11"
_KERNEL = "c7c0ba17"
_LAMBDA_FLOOR = 0.90

# Wave M (DEV 1) — first-class sovereign backend id + honest provenance.
# The founder stands up a LOCAL sovereign model on the Tower (OMEN, RTX 4060 Ti)
# via Ollama (model tag `llama3-szl-finetuned-q4`, base llama3.1:8b wrapped in a
# Doctrine-v11 SYSTEM prompt), served OpenAI-compatible at SZL_LOCAL_LLM_URL
# (default http://localhost:11434/v1). It is NOT reachable from CI/cloud, so this
# backend MUST degrade to an honest UNAVAILABLE label (never fabricate a response).
_SOVEREIGN_BACKEND_ID = "szl-sovereign-local"          # canonical Wave-M backend id
_SOVEREIGN_LEGACY_ID = "sovereign_local"                # pre-Wave-M alias (kept, additive)
_SOVEREIGN_MODEL_TAG = "llama3-szl-finetuned-q4"        # ollama model tag (Stage A wrapper / Stage B LoRA)
_SOVEREIGN_PROVENANCE = "SZL sovereign (Ollama, local, Doctrine-v11 system prompt)"
# Honest label vocabulary (Doctrine v11): the sovereign backend is LIVE only when
# the node answers this request; otherwise UNAVAILABLE (never SIMULATED/fabricated).
_LABEL_LIVE = "LIVE"
_LABEL_UNAVAILABLE = "UNAVAILABLE"
_STATE_OFFLINE_UNTIL_KEYED = "OFFLINE_UNTIL_KEYED"
_STATE_CONFIGURED_UNVERIFIED = "CONFIGURED_UNVERIFIED"
_STATE_UNAVAILABLE = "UNAVAILABLE"
_STATE_REACHABLE_MODEL_MISMATCH = "REACHABLE_MODEL_MISMATCH"
_STATE_REACHABLE_UNRECEIPTED = "REACHABLE_UNRECEIPTED"
_STATE_LIVE_RECEIPTED = "LIVE_RECEIPTED"
_SOVEREIGN_MODEL_ALIASES = (
    _SOVEREIGN_MODEL_TAG,
    "szl-sovereign:latest",
    "szl1:latest",
)

# ─────────────────────────────────────────────────────────────────────────────
# THE CANONICAL LLM ROSTER — a11oy is the hub; every model lives here.
# Source of truth: OPERATOR_FULL_CAPABILITY_BRIEF_2026-05-31_2135.md §2,
#                  szl_brain.TIERS (production-locked by CTO).
# Honest flag: `api_key_wired` = True only if env var is present at runtime.
# ─────────────────────────────────────────────────────────────────────────────

MODEL_REGISTRY: list[dict[str, Any]] = [
    # ── TIER 0: Default reasoning (Claude Sonnet — fast, cost-efficient) ──
    {
        "model_id": "claude_sonnet_4_6",
        "display_name": "Claude Sonnet 4.6",
        "provider": "Anthropic",
        "provider_slug": "anthropic",
        "tier": 0,
        "tier_name": "default",
        "context_window": 200_000,
        "use_case": "Default reasoning / explain-this-Space / casual Q&A",
        "why": "200K context, fast, cost-efficient — optimal for Λ ≥ 0.90",
        "routing_condition": "Λ ≥ 0.90 (high-trust)",
        "api_env_var": "ANTHROPIC_API_KEY",
        "api_base": "https://api.anthropic.com/v1/messages",
        "model_slug": "claude-sonnet-4-6",
        "modalities": ["text"],
        "streaming": True,
        "operator_mirrored": True,
        "ecosystem_mirror": ["policy", "reasoning", "killinchu"],
        "lean_gate": "soundnessAxiom",
        "notes": "Primary workhorse. Operator uses this as default. All organs mirror tier-0.",
        "honest_stub": True,  # no key wired in HF Space
    },
    # ── TIER 1: Long-form research (Gemini Pro — cost-efficient research) ──
    {
        "model_id": "gemini_3_1_pro",
        "display_name": "Gemini 3.1 Pro",
        "provider": "Google DeepMind",
        "provider_slug": "google",
        "tier": 1,
        "tier_name": "research",
        "context_window": 1_000_000,
        "use_case": "Long-form research / multi-source synthesis",
        "why": "1M context, cost-efficient research, multimodal",
        "routing_condition": "task_hint='research' or Λ ≥ 0.90",
        "api_env_var": "GOOGLE_API_KEY",
        "api_base": "https://generativelanguage.googleapis.com/v1beta",
        "model_slug": "gemini-3.1-pro-latest",
        "modalities": ["text", "image", "audio"],
        "streaming": True,
        "operator_mirrored": True,
        "ecosystem_mirror": ["policy", "reasoning"],
        "lean_gate": "calibration",
        "notes": "Reasoning (retrieval) delegates research queries here via a11oy routing.",
        "honest_stub": True,
    },
    # ── TIER 2: Math / structured logic (GPT-5.4 — best at structured reasoning) ──
    {
        "model_id": "gpt_5_4",
        "display_name": "GPT-5.4",
        "provider": "OpenAI",
        "provider_slug": "openai",
        "tier": 2,
        "tier_name": "math_logic",
        "context_window": 128_000,
        "use_case": "Math / structured logic / Λ-gate eval (Λ = Conjecture 1, never a theorem) / theorem citation",
        "why": "Best at structured reasoning + math; used for Lean theorem validation",
        "routing_condition": "Λ ∈ [0.75, 0.90) or task_hint='math'",
        "api_env_var": "OPENAI_API_KEY",
        "api_base": "https://api.openai.com/v1/chat/completions",
        "model_slug": "gpt-5-4",
        "modalities": ["text", "code"],
        "streaming": True,
        "operator_mirrored": True,
        "ecosystem_mirror": ["policy", "reasoning", "killinchu"],
        "lean_gate": "soundnessAxiom",
        "notes": "Preferred for Λ-score evaluation and Lean proof citation tasks.",
        "honest_stub": True,
    },
    # ── TIER 3: Complex orchestration (Claude Opus 4.8 — top reasoning) ──
    {
        "model_id": "claude_opus_4_8",
        "display_name": "Claude Opus 4.8",
        "provider": "Anthropic",
        "provider_slug": "anthropic",
        "tier": 3,
        "tier_name": "orchestration",
        "context_window": 200_000,
        "use_case": "Complex multi-step orchestration / PRs / Lean proofs",
        "why": "Top-tier reasoning, 200K context; used for adversarial / low-Λ scenarios",
        "routing_condition": "Λ < 0.75 or task_hint='orchestration'",
        "api_env_var": "ANTHROPIC_API_KEY",
        "api_base": "https://api.anthropic.com/v1/messages",
        "model_slug": "claude-opus-4-8",
        "modalities": ["text", "code"],
        "streaming": True,
        "operator_mirrored": True,
        "ecosystem_mirror": ["policy", "operator"],
        "lean_gate": "provenance",
        "notes": "Operator's brain-jack uses Opus for adversarial synthesis. Wire I routes here.",
        "honest_stub": True,
    },
    # ── TIER 4: Highest-stakes (GPT-5.5 — investor diligence) ──
    {
        "model_id": "gpt_5_5",
        "display_name": "GPT-5.5",
        "provider": "OpenAI",
        "provider_slug": "openai",
        "tier": 4,
        "tier_name": "diligence",
        "context_window": 128_000,
        "use_case": "Highest-stakes investor diligence answers",
        "why": "Top quality (tie with Opus 4.8) for Warhacker / DoD-grade decisions",
        "routing_condition": "task_hint='diligence' or explicit override",
        "api_env_var": "OPENAI_API_KEY",
        "api_base": "https://api.openai.com/v1/chat/completions",
        "model_slug": "gpt-5-5",
        "modalities": ["text", "code"],
        "streaming": True,
        "operator_mirrored": False,
        "ecosystem_mirror": [],
        "lean_gate": "attestation",
        "notes": "Warhacker demo / investor diligence gate. Not mirrored to avoid cost. Gated by Λ-receipt.",
        "honest_stub": True,
    },
    # ── ADDITIONAL: Local / air-gap fallback (sovereign) ──
    {
        "model_id": "sovereign_local",
        "display_name": "Sovereign Local (air-gap fallback)",
        "provider": "SZL Holdings (local)",
        "provider_slug": "szl-local",
        "tier": 5,
        "tier_name": "sovereign",
        "context_window": 32_000,
        "use_case": "Air-gap fallback for UDS Core / SIPR deployments",
        "why": "Zero external dependency; ships in uds-mesh bundle as GGUF artifact",
        "routing_condition": "OFFLINE_MODE=true or no external key",
        "api_env_var": "SZL_LOCAL_LLM_URL",
        "api_base": "http://localhost:11434",  # ollama base; /api/generate or /v1 resolved at call time
        "model_slug": "llama3-szl-finetuned-q4",
        "modalities": ["text"],
        "streaming": True,
        "operator_mirrored": False,
        "ecosystem_mirror": ["policy", "reasoning", "killinchu"],
        "lean_gate": "deterministicReplay",
        "notes": "Bundled as zarf.yaml `images: [ghcr.io/szl-holdings/sovereign-llm:v0.1.0]`. "
                 "Wired when SZL_LOCAL_LLM_URL is set (point at https://gpu.a-11-oy.com); "
                 "makes a REAL guarded ollama /api or OpenAI-compatible /v1 call and is wired=true "
                 "ONLY when the node answers live THIS request (see /llm/sovereign/health). "
                 "Honest stub when the env is unset or the node is offline.",
        "honest_stub": True,
    },
    # ── WAVE M (DEV 1): FIRST-CLASS SOVEREIGN BACKEND (own-metal, routed FIRST) ──
    # `szl-sovereign-local` is the canonical Wave-M backend id for the founder's
    # Tower model (Ollama, model tag llama3-szl-finetuned-q4, Doctrine-v11 system
    # prompt). It targets SZL_LOCAL_LLM_URL (default http://localhost:11434/v1,
    # OpenAI-compatible /chat/completions; native Ollama /api/generate fallback).
    # Per the router's "own metal first" doctrine it slots FIRST in the routing
    # order (before free, before paid) — BUT ONLY when the node answers live this
    # request. When the Tower is offline it degrades to an HONEST UNAVAILABLE
    # label; it NEVER fabricates a response.
    {
        "model_id": _SOVEREIGN_BACKEND_ID,          # "szl-sovereign-local"
        "display_name": "SZL Sovereign Local (own-metal, Doctrine-v11)",
        "provider": _SOVEREIGN_PROVENANCE,           # "SZL sovereign (Ollama, local, Doctrine-v11 system prompt)"
        "provider_slug": "szl-sovereign",
        "tier": 5,
        "tier_name": "sovereign",
        "context_window": 32_000,
        "use_case": "Own-metal sovereign inference — routed FIRST when reachable",
        "why": "SZL's OWN governed model on the Tower; zero external dependency; "
               "routed before free/paid per 'own metal first' doctrine when live",
        "routing_condition": "own-metal FIRST when node is reachable; else honest UNAVAILABLE",
        "api_env_var": "SZL_LOCAL_LLM_URL",
        "api_base": "http://localhost:11434/v1",     # OpenAI-compatible base (default)
        "model_slug": _SOVEREIGN_MODEL_TAG,           # "llama3-szl-finetuned-q4"
        "modalities": ["text"],
        "streaming": True,
        "operator_mirrored": False,
        "ecosystem_mirror": ["policy", "reasoning", "killinchu"],
        "lean_gate": "deterministicReplay",
        "own_metal": True,
        "route_first": True,
        "legacy_alias": _SOVEREIGN_LEGACY_ID,
        "notes": "Stage A = Doctrine-v11 system-prompt derivative (now); Stage B = real "
                 "LoRA fine-tune (later) under the SAME model tag. Wired when "
                 "SZL_LOCAL_LLM_URL is set; makes a REAL guarded ollama /api/generate "
                 "or OpenAI-compatible /v1/chat/completions call and is LIVE ONLY when "
                 "the node answers this request. Honest UNAVAILABLE otherwise "
                 "(see GET /api/a11oy/v1/llm/sovereign/health). The Tower is NOT "
                 "reachable from CI/cloud — CI reports UNAVAILABLE, never fabricates.",
        "honest_stub": True,
    },
    # ── ADDITIONAL: Perplexity (online search-augmented) ──
    {
        "model_id": "perplexity_sonar_pro",
        "display_name": "Perplexity Sonar Pro",
        "provider": "Perplexity AI",
        "provider_slug": "perplexity",
        "tier": 1,
        "tier_name": "research",
        "context_window": 128_000,
        "use_case": "Real-time search-augmented research / wayra integration",
        "why": "Online retrieval; powers the Wayra news-intelligence feed in a11oy",
        "routing_condition": "task_hint='research' + online_required=true",
        "api_env_var": "PERPLEXITY_API_KEY",
        "api_base": "https://api.perplexity.ai/chat/completions",
        "model_slug": "sonar-pro",
        "modalities": ["text"],
        "streaming": True,
        "operator_mirrored": False,
        "ecosystem_mirror": ["reasoning"],
        "lean_gate": "freshness",
        "notes": "Wayra (news intelligence) delegates search-augmented queries here. Reasoning mirrors for retrieval.",
        "honest_stub": True,
    },
    # ── ADDITIONAL: OpenRouter aggregator (one key → many models) ──
    {
        "model_id": "openrouter_auto",
        "display_name": "OpenRouter (aggregator)",
        "provider": "OpenRouter",
        "provider_slug": "openrouter",
        "tier": 2,
        "tier_name": "structured",
        "context_window": 128_000,
        "use_case": "Provider-agnostic routing for a11oy Code agent (one key, many models)",
        "why": "Single OpenAI-compatible endpoint fans out to 200+ models; ideal A11OY_CODE_LLM_KEY backend",
        "routing_condition": "A11OY_CODE_LLM_KEY present and provider=openrouter",
        "api_env_var": "OPENROUTER_API_KEY",
        "api_base": "https://openrouter.ai/api/v1/chat/completions",
        "model_slug": "openrouter/auto",
        "modalities": ["text"],
        "streaming": True,
        "operator_mirrored": False,
        "ecosystem_mirror": ["policy", "reasoning", "killinchu"],
        "lean_gate": "none",
        "notes": "OpenAI-API-compatible. Resolvable via the provider-agnostic A11OY_CODE_LLM_KEY "
                 "resolver. Honest: NOT wired in HF Spaces unless the key is set.",
        "honest_stub": True,
    },
    # ── ADDITIONAL: Mistral (hosted) ──
    {
        "model_id": "mistral_large_2",
        "display_name": "Mistral Large 2",
        "provider": "Mistral AI",
        "provider_slug": "mistral",
        "tier": 2,
        "tier_name": "structured",
        "context_window": 128_000,
        "use_case": "Structured coding / tool-calling for the a11oy Code agent",
        "why": "Strong code + function-calling; Apache-friendly weights lineage",
        "routing_condition": "A11OY_CODE_LLM_KEY present and provider=mistral",
        "api_env_var": "MISTRAL_API_KEY",
        "api_base": "https://api.mistral.ai/v1/chat/completions",
        "model_slug": "mistral-large-latest",
        "modalities": ["text"],
        "streaming": True,
        "operator_mirrored": False,
        "ecosystem_mirror": ["reasoning", "killinchu"],
        "lean_gate": "none",
        "notes": "OpenAI-API-compatible chat endpoint. Honest: NOT wired in HF Spaces unless key set.",
        "honest_stub": True,
    },
    # ── ADDITIONAL: DeepSeek (hosted) ──
    {
        "model_id": "deepseek_v3",
        "display_name": "DeepSeek V3",
        "provider": "DeepSeek",
        "provider_slug": "deepseek",
        "tier": 2,
        "tier_name": "structured",
        "context_window": 64_000,
        "use_case": "Cost-efficient code + reasoning for the a11oy Code agent",
        "why": "Strong code performance at low cost; OpenAI-compatible API",
        "routing_condition": "A11OY_CODE_LLM_KEY present and provider=deepseek",
        "api_env_var": "DEEPSEEK_API_KEY",
        "api_base": "https://api.deepseek.com/v1/chat/completions",
        "model_slug": "deepseek-chat",
        "modalities": ["text"],
        "streaming": True,
        "operator_mirrored": False,
        "ecosystem_mirror": ["reasoning", "killinchu"],
        "lean_gate": "none",
        "notes": "OpenAI-API-compatible. Honest: NOT wired in HF Spaces unless key set.",
        "honest_stub": True,
    },
]

_MODEL_BY_ID: dict[str, dict] = {m["model_id"]: m for m in MODEL_REGISTRY}

# ─────────────────────────────────────────────────────────────────────────────
# Forum: shared receipt log that a11oy + Operator both write to
# Other organs (Policy, Reasoning, killinchu) can ingest via /llm/forum/ingest
# ─────────────────────────────────────────────────────────────────────────────

_FORUM_LOG: list[dict] = []
_FORUM_LOCK = threading.Lock()
_FORUM_MAX = 500

# Exact, process-lifetime routing-decision counters. These are incremented only
# by trusted local writers that also append the corresponding receipt to the
# forum. GETs never mutate them, and arbitrary /forum/ingest payloads are not
# counted. The counters reset on process rebuild; that bounded window is part of
# every public snapshot so a zero remains a real observation rather than a
# fabricated traffic claim.
_ROUTER_COUNTER_STARTED_AT = (
    datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
)
_ROUTER_DECISIONS_BY_ROUTE: dict[tuple[int, str], int] = {}


def _routing_receipt_key(receipt: dict) -> tuple[int, str]:
    """Return the exact tier/model key for a trusted routing receipt.

    This validator runs before either the forum or counter is mutated. A trusted
    caller that loses its tier/model evidence must fail closed instead of
    creating an unattributed count that cannot reconcile with the public total.
    """
    raw_tier = receipt.get("tier_selected")
    raw_model_id = receipt.get("model_id")
    if type(raw_tier) is not int or raw_tier < 0:
        raise ValueError("routing receipt tier_selected must be a non-negative integer")
    if type(raw_model_id) is not str:
        raise ValueError("routing receipt model_id must be a string")
    model_id = raw_model_id.strip()
    if not model_id:
        raise ValueError("routing receipt model_id is required for counter attribution")
    return raw_tier, model_id


def _forum_append(receipt: dict, *, routing_decision: bool = False) -> None:
    route_key = _routing_receipt_key(receipt) if routing_decision else None
    with _FORUM_LOCK:
        _FORUM_LOG.append(receipt)
        if len(_FORUM_LOG) > _FORUM_MAX:
            _FORUM_LOG.pop(0)
        if route_key is not None:
            _ROUTER_DECISIONS_BY_ROUTE[route_key] = (
                _ROUTER_DECISIONS_BY_ROUTE.get(route_key, 0) + 1
            )


def router_stats_snapshot() -> dict[str, Any]:
    """Observe exact trusted routing decisions since this process started.

    The snapshot is LIVE because it reads the running process counter at request
    time. Counts are OBSERVED routing decisions, not inference completions,
    tokens, requests per second, or a synthetic display signal.
    """
    with _FORUM_LOCK:
        routes = [
            {
                "tier": tier,
                "model_id": model_id,
                "routing_decisions": count,
            }
            for (tier, model_id), count in sorted(_ROUTER_DECISIONS_BY_ROUTE.items())
        ]
        total = sum(item["routing_decisions"] for item in routes)
        started_at = _ROUTER_COUNTER_STARTED_AT
    return {
        "state": "LIVE",
        "counter_state": "OBSERVED",
        "counter_scope": "process_lifetime",
        "counter_started_at": started_at,
        "observed_at": _now(),
        "routing_decisions_total": total,
        "routes": routes,
        "source": "trusted szl_llm_registry routing-receipt writes",
        "honesty": (
            "Exact in-process routing-decision counts since counter_started_at; "
            "resets on rebuild. These are not inference completions, tokens, QPS, "
            "or production traffic outside this process."
        ),
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _lambda_gm(axes: list[float]) -> float:
    if not axes: return 0.5
    c = [max(1e-9, min(1.0, float(v))) for v in axes]
    return math.exp(sum(math.log(v) for v in c) / len(c))


def _api_key_wired(env_var: str) -> bool:
    """Check if an API key env var is set (real check, not mocked)."""
    val = os.environ.get(env_var, "").strip()
    return bool(val and val != "NOT_SET" and len(val) > 8)


# ─────────────────────────────────────────────────────────────────────────────
# SOVEREIGN LOCAL FLEET — real chat/generate call path (guarded, honest).
#
# `sovereign_local` (slug llama3-szl-finetuned-q4) routes to the local GPU fleet
# (ollama, OpenAI-compatible /v1 or native /api) when SZL_LOCAL_LLM_URL is set AND
# the node answers live THIS request. Otherwise it degrades to an HONEST STUB.
#
# Doctrine v11: wired=true ONLY if the env base is present AND the node responded
# live on this request. We NEVER fabricate a wired=true or a model response.
# Transport mirrors szl_kc_jpt (browser-like UA so a Cloudflare-fronted node does
# not 403; short guarded timeouts; never raises). Pure stdlib.
# ─────────────────────────────────────────────────────────────────────────────
_SOVEREIGN_ENV = "SZL_LOCAL_LLM_URL"
# Unified sovereign-mesh gateway (LiteLLM). When A11OY_SOVEREIGN_GATEWAY_URL is
# set it takes precedence over SZL_LOCAL_LLM_URL, so the Space/brain hit the ONE
# load-balancing endpoint (sovereign-llm across omen + betterwithage) instead of a
# single node. UNSET => behavior is IDENTICAL to before (falls back to
# SZL_LOCAL_LLM_URL). Never fabricates reachability — a live call still proves it.
# See box-scripts/litellm_config.yaml + research/SOVEREIGN_MESH_RUNBOOK.md.
_GATEWAY_ENV = "A11OY_SOVEREIGN_GATEWAY_URL"
# Code/Forge uses these names for the endpoint that actually serves turns.  The
# global health rollup is backed by this registry, so it must resolve the same
# endpoint instead of silently probing the legacy localhost default.  Ordered
# exactly as a11oy_code_orchestrator._sovereign_base_url().
_CODE_SOVEREIGN_ENVS = ("A11OY_BRAIN_URL", "A11OY_MODEL_BASE_URL")
# Optional bearer for a bearer-protected gateway (LiteLLM master_key). The SECRET
# is NEVER logged or returned — only attached as an Authorization header on the
# guarded outbound call. Falls back to SZL_LOCAL_LLM_KEY. Unset => no header.
_GATEWAY_KEY_ENV = "A11OY_SOVEREIGN_GATEWAY_KEY"
_DEFAULT_SOVEREIGN_PROMPT = os.environ.get(
    "SZL_LOCAL_LLM_PROMPT",
    "In one sentence, state why sovereign local inference matters for air-gapped deployments.")
# Cloudflare-front gotcha: a plain UA gets HTTP 403 (code 1010). Reuse the fleet
# browser-UA pattern (SZL_PROBE_USER_AGENT is the ecosystem-wide override name).
_SOVEREIGN_UA = os.environ.get(
    "SZL_PROBE_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0 Safari/537.36 szl-a11oy-registry/1.0")
try:
    _SOVEREIGN_PROBE_TIMEOUT_S = float(os.environ.get("SZL_LOCAL_LLM_PROBE_TIMEOUT", "4.0"))
except (TypeError, ValueError):
    _SOVEREIGN_PROBE_TIMEOUT_S = 4.0
try:
    _SOVEREIGN_GEN_TIMEOUT_S = float(os.environ.get("SZL_LOCAL_LLM_GEN_TIMEOUT", "120.0"))
except (TypeError, ValueError):
    _SOVEREIGN_GEN_TIMEOUT_S = 120.0


# Doctrine v11 default: OpenAI-compatible base at the Tower's Ollama /v1 endpoint.
_SOVEREIGN_DEFAULT_URL = "http://localhost:11434/v1"


def _sovereign_base() -> str:
    """Resolve the sovereign base URL from env.

    Prefers the Code/Forge serving endpoint (A11OY_BRAIN_URL then
    A11OY_MODEL_BASE_URL) so the global health rollup observes the same endpoint
    that actually serves turns. Falls back to the unified mesh gateway
    (A11OY_SOVEREIGN_GATEWAY_URL), the legacy single-node SZL_LOCAL_LLM_URL, then
    the OpenAI-compatible Tower endpoint (http://localhost:11434/v1). The
    probe/generate paths normalise a
    trailing `/v1` back to the Ollama root for native /api calls, so either form
    (`.../11434` or `.../11434/v1`) works. This is a guarded preference only — it
    never asserts the endpoint is reachable; a live call still proves it.
    """
    for env_name in (*_CODE_SOVEREIGN_ENVS, _GATEWAY_ENV, _SOVEREIGN_ENV):
        val = (os.environ.get(env_name, "") or "").strip()
        if val:
            return val.rstrip("/")
    return _SOVEREIGN_DEFAULT_URL


def _sovereign_env_used() -> str | None:
    """Return the endpoint env NAME selected by :func:`_sovereign_base`.

    The value is deliberately never returned or logged here.  ``None`` means
    the guarded localhost default is being probed without operator intent.
    """
    for env_name in (*_CODE_SOVEREIGN_ENVS, _GATEWAY_ENV, _SOVEREIGN_ENV):
        if (os.environ.get(env_name, "") or "").strip():
            return env_name
    return None


def _sovereign_env_present() -> bool:
    """True only when an accepted serving-endpoint env was explicitly set."""
    return _sovereign_env_used() is not None


def _ollama_root(base: str) -> str:
    """Return the Ollama server root, stripping a trailing OpenAI-compat `/v1`."""
    b = (base or "").rstrip("/")
    if b.endswith("/v1"):
        b = b[: -len("/v1")]
    return b


def _sovereign_auth_header() -> dict[str, str]:
    """Bearer header for a bearer-protected gateway, or {} when no key is set.

    Reads A11OY_SOVEREIGN_GATEWAY_KEY (fallback SZL_LOCAL_LLM_KEY). The secret is
    NEVER logged or returned in any response — it is only placed on the outbound
    Authorization header of the guarded call. Unset => no header (unchanged path).
    """
    key = (os.environ.get(_GATEWAY_KEY_ENV, "")
           or os.environ.get("SZL_LOCAL_LLM_KEY", "") or "").strip()
    if key and len(key) > 8:
        return {"Authorization": "Bearer " + key}
    return {}


def _sovereign_model_slug() -> str:
    """Requested model tag, without pretending a legacy default is installed."""
    return (os.environ.get("SZL_LOCAL_LLM_MODEL", "") or "").strip()


def _reconcile_sovereign_model(served_models: list[str], requested: str = "") -> dict[str, Any]:
    """Resolve the exact tag that can be executed on a probed local node.

    An explicit SZL_LOCAL_LLM_MODEL is fail-closed: if the node does not report
    that exact tag, no alternate is silently substituted.  Without an explicit
    tag we may select only a declared SZL alias, never an arbitrary first model.
    """
    served = [str(m).strip() for m in served_models if str(m).strip()]
    served_set = set(served)
    explicit = (requested or _sovereign_model_slug()).strip()
    if explicit:
        if explicit in served_set:
            return {"requested_model": explicit, "selected_model": explicit,
                    "model_ready": True, "selection_basis": "explicit exact match",
                    "served_models": served}
        return {"requested_model": explicit, "selected_model": None,
                "model_ready": False,
                "selection_basis": "explicit model not present in served model list",
                "served_models": served}
    for alias in _SOVEREIGN_MODEL_ALIASES:
        if alias in served_set:
            return {"requested_model": None, "selected_model": alias,
                    "model_ready": True,
                    "selection_basis": "declared SZL alias exact match",
                    "served_models": served}
    return {"requested_model": None, "selected_model": None,
            "model_ready": False,
            "selection_basis": "no explicit model and no declared SZL alias is served",
            "served_models": served}


def _inference_receipt_state(model: str = "") -> dict[str, Any]:
    """Read durable successful-inference proof without making a network call."""
    try:
        import szl_governed_infer as _gi
        status = _gi.inference_receipt_status(model)
        return dict(status)
    except Exception as exc:  # honest read failure; never create proof on a GET
        return {"inference_receipted": False, "successful_receipt_count": 0,
                "total_receipt_count": 0, "chain_ok": False,
                "latest_receipt_hash": None,
                "reason": "receipt ledger unavailable: %s" % type(exc).__name__}


def _provider_state(*, configured: bool, reachable: bool, model_ready: bool,
                    inference_receipted: bool, requires_key: bool = False) -> dict[str, Any]:
    """Keep configuration, reachability, proof, and operation independent."""
    operational = bool(reachable and model_ready and inference_receipted)
    if operational:
        state = _STATE_LIVE_RECEIPTED
    elif requires_key and not configured:
        state = _STATE_OFFLINE_UNTIL_KEYED
    elif requires_key and configured:
        state = _STATE_CONFIGURED_UNVERIFIED
    elif not reachable:
        state = _STATE_UNAVAILABLE
    elif not model_ready:
        state = _STATE_REACHABLE_MODEL_MISMATCH
    else:
        state = _STATE_REACHABLE_UNRECEIPTED
    return {
        "configured": bool(configured),
        "reachable": bool(reachable),
        "model_ready": bool(model_ready),
        "inference_receipted": bool(inference_receipted),
        "operational": operational,
        "state": state,
    }


def _http_json(url: str, *, method: str = "GET", body: bytes | None = None,
               timeout: float = 4.0) -> tuple[Any, str | None]:
    """Guarded JSON HTTP with a browser UA. Returns (doc, error). NEVER raises,
    NEVER fabricates. `doc` is None on any failure (unreachable/timeout/non-2xx/
    malformed) and `error` carries a short honest reason."""
    headers = {"User-Agent": _SOVEREIGN_UA, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    # Optional bearer for a bearer-protected gateway (LiteLLM). Secret never logged.
    headers.update(_sovereign_auth_header())
    # Never resend a generation body on redirect.
    # Private/local targets are permitted only because this is the explicit
    # operator-controlled sovereign path. Metadata/link-local targets remain
    # denied; DNS and redirects are revalidated and the body/time are bounded.
    return _bounded_http_json(
        url, method=method, body=body, headers=headers, timeout=timeout,
        max_response_bytes=1_048_576, max_redirects=0 if method == "POST" else 2,
        success_status=200 if method == "POST" else None, allow_private=True)


def sovereign_probe(base: str = "", timeout: float | None = None) -> dict[str, Any]:
    """Ping the local node and report liveness + served model list. Guarded.

    Tries ollama's native `/api/tags` first (returns {models:[{name,...}]}), then
    the OpenAI-compatible `/v1/models` ({data:[{id,...}]}). `live` is True ONLY on
    a real 2xx JSON response THIS request — never fabricated.
    """
    base = (base or _sovereign_base())
    to = _SOVEREIGN_PROBE_TIMEOUT_S if timeout is None else float(timeout)
    env_present = _sovereign_env_present()
    out: dict[str, Any] = {
        "env_var": _SOVEREIGN_ENV,
        "env_used": _sovereign_env_used(),
        "accepted_endpoint_envs": [*_CODE_SOVEREIGN_ENVS, _GATEWAY_ENV, _SOVEREIGN_ENV],
        "env_present": env_present,
        "base_url": base or None,
        "live": False,
        "models": [],
        "probed": [],
        "note": "",
    }
    if model_access_configured():
        out["base_url"] = None
        # This is the code endpoint's explicit catalog contract. Do not inherit
        # sovereign, energy or meter credentials, nor probe another origin.
        try:
            if (_sovereign_env_used() not in _CODE_SOVEREIGN_ENVS
                    or base.rstrip("/") != _sovereign_base().rstrip("/")):
                raise ModelAccessConfigurationError("MODEL_ACCESS_CODE_ENDPOINT_REQUIRED")
            catalog_url, headers = model_access_catalog_request(base)
        except ModelAccessConfigurationError as exc:
            out["probed"] = [{"ok": False, "error": str(exc)}]
            out["note"] = "Protected model catalog configuration refused; no request was sent."
            return out
        out["base_url"] = catalog_url.removesuffix("/models")
        doc, error = _bounded_http_json(
            catalog_url, headers={"Accept": "application/json", **headers},
            timeout=to, max_response_bytes=1_048_576, max_redirects=0,
            allow_private=False)
        out["probed"] = [{"url": catalog_url, "ok": False, "error": error}]
        if error is not None:
            out["note"] = "Protected model catalog unavailable; no alternate endpoint was tried."
            return out
        # Validate the whole observation before exposing any IDs. Filtering or
        # coercing malformed rows would turn an unknown inventory into a partial
        # or empty success. Exact IDs must survive without whitespace repair.
        if (not isinstance(doc, dict) or not isinstance(doc.get("data"), list)
                or not all(isinstance(row, dict)
                           and isinstance(row.get("id"), str)
                           and row["id"] and row["id"] == row["id"].strip()
                           for row in doc["data"])):
            out["probed"][0]["error"] = "MODEL_ACCESS_CATALOG_MALFORMED"
            out["note"] = ("Protected model catalog malformed; model inventory is unknown. "
                           "No alternate endpoint was tried.")
            return out
        out["models"] = [row["id"] for row in doc["data"]]
        out["live"] = True
        out["probed"][0]["ok"] = True
        out["api_style"] = "openai /v1"
        out["note"] = ("Protected model catalog observed; inference, ownership "
                       "and production acceptance remain separate.")
        return out
    # Wave M: we ALWAYS have a concrete base (env or the localhost /v1 default), so
    # we always reachability-probe. env_present tells the caller whether the
    # operator explicitly targeted a Tower or we fell back to the localhost default
    # (which, from CI/cloud, is honestly UNAVAILABLE).
    b = _ollama_root(base)
    # 1) ollama native /api/tags
    tags_url = b + "/api/tags"
    doc, err = _http_json(tags_url, timeout=to)
    out["probed"].append({"url": tags_url, "ok": doc is not None, "error": err})
    if isinstance(doc, dict) and isinstance(doc.get("models"), list):
        names = [str(m.get("name")) for m in doc["models"]
                 if isinstance(m, dict) and m.get("name")]
        out["live"] = True
        out["models"] = names
        out["api_style"] = "ollama /api"
        out["note"] = "node live (ollama /api/tags); model list is real THIS request."
        return out
    # 2) OpenAI-compatible /v1/models
    v1_url = b + "/v1/models"
    doc2, err2 = _http_json(v1_url, timeout=to)
    out["probed"].append({"url": v1_url, "ok": doc2 is not None, "error": err2})
    if isinstance(doc2, dict) and isinstance(doc2.get("data"), list):
        ids = [str(m.get("id")) for m in doc2["data"]
               if isinstance(m, dict) and m.get("id")]
        out["live"] = True
        out["models"] = ids
        out["api_style"] = "openai /v1"
        out["note"] = "node live (OpenAI-compatible /v1/models); model list is real THIS request."
        return out
    _tgt = ("SZL_LOCAL_LLM_URL=%s" % base) if env_present else (
        "SZL_LOCAL_LLM_URL unset — probing localhost default %s" % base)
    out["note"] = ("Sovereign node NOT reachable this request — honest UNAVAILABLE "
                   "(never fabricate). %s. The Tower is not reachable from CI/cloud. "
                   "Errors: %s" % (_tgt, "; ".join(
                       str(p.get("error")) for p in out["probed"] if p.get("error"))))
    return out


def sovereign_generate(prompt: str, base: str = "", model: str = "",
                       timeout: float | None = None, *,
                       api_style: str | None = None) -> dict[str, Any]:
    """Use the catalog dialect for a single non-streaming generation attempt.

    A timeout or malformed reply can follow real compute. Do not submit the
    prompt again on a second endpoint or label an unverified answer live.
    """
    base = (base or _sovereign_base())
    if model_access_configured():
        return {"wired": False, "live": False, "text": None, "model": model,
                "generated": False, "inference_receipted": False,
                "model_ready": False, "model_resolution": None, "api_style": None,
                "base_url": None, "env_var": _SOVEREIGN_ENV,
                "env_present": _sovereign_env_present(),
                "note": "Protected model execution requires the bounded code-engine client."}
    requested_model = (model or _sovereign_model_slug()).strip()
    resolution = None
    if not model or api_style is None:
        probe = sovereign_probe(base, timeout=min(
            _SOVEREIGN_PROBE_TIMEOUT_S,
            _SOVEREIGN_GEN_TIMEOUT_S if timeout is None else float(timeout)))
        api_style = probe.get("api_style")
        resolution = _reconcile_sovereign_model(
            probe.get("models", []), requested=requested_model)
        model = resolution.get("selected_model") or ""
    else:
        model = model.strip()
        resolution = {"requested_model": requested_model or model,
                      "selected_model": model, "model_ready": bool(model),
                      "selection_basis": "pre-reconciled model from mesh probe"}
    to = _SOVEREIGN_GEN_TIMEOUT_S if timeout is None else float(timeout)
    res: dict[str, Any] = {
        "wired": False, "live": False, "text": None, "model": model,
        "generated": False, "inference_receipted": False,
        "model_ready": bool(resolution.get("model_ready")),
        "model_resolution": resolution,
        "api_style": None, "base_url": base or None, "env_var": _SOVEREIGN_ENV,
        "env_present": _sovereign_env_present(), "note": "",
    }
    if not model:
        res["note"] = ("Sovereign endpoint may be reachable, but no executable model "
                       "tag reconciled against its served model list; generation denied.")
        return res
    if api_style not in ("ollama /api", "openai /v1"):
        res["note"] = "Generation denied because the catalog dialect is unknown."
        return res
    native = api_style == "ollama /api"
    path = "/api/generate" if native else "/v1/chat/completions"
    payload: dict[str, Any] = {"model": model, "stream": False}
    if native:
        payload["prompt"] = prompt
    else:
        payload["messages"] = [{"role": "user", "content": prompt}]
    res["generation_attempted"] = True
    doc, err = _http_json(_ollama_root(base) + path, method="POST",
                          body=json.dumps(payload).encode("utf-8"), timeout=to)
    text = completed_generation_text(doc, native=native, model=model) if err is None else None
    if text is None:
        res["note"] = "No complete answer verified. Generation was not retried."
        return res
    res.update({"wired": True, "live": True, "generated": True, "text": text,
                "api_style": ("ollama " if native else "openai ") + path,
                "note": "Complete local answer received this request."})
    if native:
        for key in ("eval_count", "prompt_eval_count", "total_duration"):
            if key in doc:
                res.setdefault("raw", {})[key] = doc[key]
    elif isinstance(doc.get("usage"), dict):
        res["raw"] = {"usage": doc["usage"]}
    return res


# ─────────────────────────────────────────────────────────────────────────────
# SOVEREIGN MESH — MULTIPLE own-metal nodes over Tailscale (Wave N, Dev 3).
#
# The founder runs several boxes on a tailnet (Tower/OMEN RTX 4060 Ti, laptop,
# Hetzner). SZL_LOCAL_LLM_URL is the PRIMARY node; SZL_SOVEREIGN_NODES is a comma
# list of additional tailnet base URLs (e.g. http://tower.tailnet:11434/v1).
#
# Doctrine v11 honesty: we PROBE each node honestly with a short timeout and
# report a per-node reachability matrix. `reachable` is True ONLY on a real 2xx
# JSON response THIS request. We route to the FIRST reachable OWN-METAL node
# ("own metal first"), and fall through to free/paid cloud ONLY when NO sovereign
# node is reachable. We NEVER fabricate reachability, a model list, or text.
#
# See SOVEREIGN_REMOTE.md for the exact Tower-side OLLAMA_HOST=0.0.0.0:11434 +
# Tailscale steps and the env to set on the laptop.
# ─────────────────────────────────────────────────────────────────────────────
_SOVEREIGN_NODES_ENV = "SZL_SOVEREIGN_NODES"
try:
    _MESH_PROBE_TIMEOUT_S = float(os.environ.get("SZL_SOVEREIGN_PROBE_TIMEOUT", "2.5"))
except (TypeError, ValueError):
    _MESH_PROBE_TIMEOUT_S = 2.5


def _sovereign_node_urls() -> list[str]:
    """Ordered, de-duplicated list of sovereign node base URLs (own-metal-first).

    Order = PRIMARY (SZL_LOCAL_LLM_URL) then each SZL_SOVEREIGN_NODES entry in
    declared order. This IS the own-metal-first routing preference: the primary
    node is tried before any additional tailnet node. Blank entries dropped;
    trailing slashes stripped; duplicates removed while preserving order.
    """
    urls: list[str] = []
    seen: set[str] = set()
    primary = _sovereign_base()
    if primary:
        urls.append(primary)
        seen.add(primary)
    raw = (os.environ.get(_SOVEREIGN_NODES_ENV, "") or "")
    for part in raw.split(","):
        u = part.strip().rstrip("/")
        if u and u not in seen:
            urls.append(u)
            seen.add(u)
    return urls


def sovereign_mesh_matrix(timeout: float | None = None) -> dict[str, Any]:
    """Probe EVERY configured sovereign node and return a reachability matrix.

    Shape (honest, never fabricated):
      {
        "env": {"primary_env": "SZL_LOCAL_LLM_URL", "nodes_env": "SZL_SOVEREIGN_NODES"},
        "node_count": int,
        "reachable_count": int,
        "any_reachable": bool,
        "primary_base_url": str|None,
        "selected": {"base_url":..., "role":"primary"|"mesh", "index":int}|None,
        "nodes": [
          {"index":0, "base_url":..., "role":"primary"|"mesh", "reachable":bool,
           "api_style":str|None, "served_models":[...], "probed":[...],
           "error":str|None, "note":str}
        ]
      }

    Own-metal-first: nodes[0] is the primary; `selected` is the FIRST reachable
    node in list order. `reachable`/`any_reachable` are True ONLY on real 2xx
    JSON responses THIS request.
    """
    to = _MESH_PROBE_TIMEOUT_S if timeout is None else float(timeout)
    urls = _sovereign_node_urls()
    primary = _sovereign_base()
    nodes: list[dict[str, Any]] = []
    selected: dict[str, Any] | None = None
    reachable_count = 0
    for idx, base in enumerate(urls):
        role = "primary" if (base == primary and idx == 0) else "mesh"
        p = sovereign_probe(base, timeout=to)
        reachable = bool(p.get("live"))
        err = None
        for probed in p.get("probed", []):
            if probed.get("error"):
                err = str(probed.get("error"))
        entry = {
            "index": idx,
            "base_url": base,
            "role": role,
            "reachable": reachable,
            "api_style": p.get("api_style"),
            "served_models": p.get("models", []),
            "probed": p.get("probed", []),
            "error": None if reachable else err,
            "note": p.get("note", ""),
        }
        nodes.append(entry)
        if reachable:
            reachable_count += 1
            if selected is None:
                selected = {"base_url": base, "role": role, "index": idx,
                            "api_style": p.get("api_style"),
                            "served_models": p.get("models", [])}
    any_reachable = reachable_count > 0
    if not urls:
        note = ("No sovereign node configured — set SZL_LOCAL_LLM_URL (primary) and/or "
                "SZL_SOVEREIGN_NODES (comma list of tailnet URLs). Sovereign UNAVAILABLE; "
                "router falls through to free/paid.")
    elif not any_reachable:
        note = ("NO sovereign node reachable THIS request — sovereign UNAVAILABLE (honest). "
                "Router falls through to free/paid ONLY because no own-metal node answered.")
    else:
        note = ("%d/%d sovereign node(s) reachable THIS request; own-metal-first selected %s."
                % (reachable_count, len(urls), selected.get("base_url") if selected else "?"))
    return {
        "env": {"primary_env": _SOVEREIGN_ENV, "nodes_env": _SOVEREIGN_NODES_ENV},
        "node_count": len(urls),
        "reachable_count": reachable_count,
        "any_reachable": any_reachable,
        "primary_base_url": primary or None,
        "selected": selected,
        "nodes": nodes,
        "note": note,
    }


def _public_inference_receipt_state(state: dict[str, Any]) -> dict[str, Any]:
    """Keep historical receipt counters without private model or diagnostics."""
    return {key: state[key] for key in (
        "inference_receipted", "successful_receipt_count", "total_receipt_count",
        "chain_ok", "latest_receipt_hash") if key in state}


def _public_sovereign_mesh(matrix: dict[str, Any]) -> dict[str, Any]:
    """Expose mesh status without local origins, model inventory, or probe errors.

    This is a public-response projection only. Internal routing continues to use
    the full matrix, including exact model tags and operator-configured URLs.
    """
    selected = matrix.get("selected") or None
    return {
        "node_count": matrix.get("node_count", 0),
        "reachable_count": matrix.get("reachable_count", 0),
        "any_reachable": bool(matrix.get("any_reachable")),
        "selected": ({"index": selected.get("index"), "role": selected.get("role")}
                     if selected else None),
        "nodes": [
            {"index": node.get("index"), "role": node.get("role"),
             "reachable": bool(node.get("reachable"))}
            for node in matrix.get("nodes", [])
        ],
    }


def sovereign_mesh_generate(prompt: str, timeout: float | None = None,
                            *, matrix: dict[str, Any] | None = None) -> dict[str, Any]:
    """Own-metal-first generation across the mesh. Probe nodes in order; run a REAL
    guarded generate against the FIRST reachable node; else HONEST UNAVAILABLE.

    Returns {wired, live, text, model, api_style, base_url, role, node_index,
             matrix, note}. wired/live are True ONLY when a node answered live
    THIS request. NEVER fabricates text or reachability.
    """
    # The POST router may already have probed to decide own-metal-first. Reuse
    # that same bounded observation so an opt-out cannot generate speculatively.
    if matrix is None:
        matrix = sovereign_mesh_matrix()
    sel = matrix.get("selected")
    res: dict[str, Any] = {
        "wired": False, "live": False, "text": None,
        "generated": False, "inference_receipted": False,
        "model": None, "requested_model": _sovereign_model_slug() or None,
        "model_ready": False, "model_resolution": None, "api_style": None,
        "base_url": None, "role": None, "node_index": None,
        "matrix": matrix, "note": "",
    }
    if not sel:
        res["note"] = ("UNAVAILABLE — no sovereign node reachable in the mesh THIS request. "
                       "%s" % matrix.get("note", ""))
        return res
    base = sel["base_url"]
    resolution = _reconcile_sovereign_model(
        sel.get("served_models", []), requested=_sovereign_model_slug())
    res["model_resolution"] = resolution
    res["model_ready"] = bool(resolution.get("model_ready"))
    res["model"] = resolution.get("selected_model")
    if not resolution.get("model_ready"):
        res.update({"base_url": base, "role": sel.get("role"),
                    "node_index": sel.get("index")})
        res["note"] = ("Node %s is reachable, but model reconciliation failed: %s. "
                       "Generation denied; no text or inference receipt fabricated."
                       % (base, resolution.get("selection_basis")))
        return res
    gen = sovereign_generate(prompt, base=base,
                             model=resolution["selected_model"], timeout=timeout,
                             api_style=sel.get("api_style"))
    res.update({
        "wired": bool(gen.get("wired")), "live": bool(gen.get("live")),
        "generated": bool(gen.get("generated")),
        "generation_attempted": bool(gen.get("generation_attempted")),
        "text": gen.get("text"), "model": gen.get("model"),
        "api_style": gen.get("api_style"), "base_url": base,
        "role": sel.get("role"), "node_index": sel.get("index"),
        "raw": gen.get("raw"),
    })
    if gen.get("wired"):
        res["note"] = ("REAL generation on own-metal-first node %s (%s, role=%s)."
                       % (base, gen.get("api_style"), sel.get("role")))
    else:
        res["note"] = ("Node %s was reachable at probe but did not generate live this "
                       "request (honest). %s" % (base, gen.get("note", "")))
    return res


# Provider env vars the router recognises (names only — the SECRET is NEVER read/
# returned/logged). Used by /llm/router/status and per-model wired surfacing.
_PROVIDER_ENV_VARS: list[tuple[str, str]] = [
    ("ANTHROPIC_API_KEY", "anthropic"),
    ("OPENAI_API_KEY", "openai"),
    ("GOOGLE_API_KEY", "google"),
    ("PERPLEXITY_API_KEY", "perplexity"),
    ("OPENROUTER_API_KEY", "openrouter"),
    ("MISTRAL_API_KEY", "mistral"),
    ("DEEPSEEK_API_KEY", "deepseek"),
    ("GROQ_API_KEY", "groq"),
    ("HF_TOKEN", "hf-router"),
    ("HUGGING_FACE_HUB_TOKEN", "hf-router"),
]


# ─────────────────────────────────────────────────────────────────────────────
# A11OY_CODE_LLM_KEY — the canonical, provider-agnostic credential for the
# a11oy Code agent. ONE secret resolves the agent's model backend.
#
# Resolution order (first hit wins; all REAL env reads, NO fabricated keys):
#   1. A11OY_CODE_LLM_KEY            (canonical, provider hinted by A11OY_CODE_LLM_PROVIDER)
#   2. OPENROUTER_API_KEY            → openrouter aggregator (OpenAI-compatible)
#   3. ANTHROPIC_API_KEY             → anthropic
#   4. OPENAI_API_KEY                → openai
#   5. DEEPSEEK_API_KEY              → deepseek
#   6. GROQ_API_KEY                  → groq
#   7. MISTRAL_API_KEY               → mistral
#   8. HF_TOKEN / HUGGING_FACE_HUB_TOKEN → hf-router (OpenAI-compatible fan-out)
#
# This is the SINGLE honest model-key fallback boundary: if NOTHING resolves,
# the agent's PLAN / Λ-gate / PURIQ / tools / receipts STILL run for real and the
# model TEXT degrades to a clearly-labeled deterministic stub (Zero-Bandaid Law).
# ─────────────────────────────────────────────────────────────────────────────
A11OY_CODE_LLM_KEY_ENV = "A11OY_CODE_LLM_KEY"

# (env_var, provider_slug, OpenAI-compatible base URL)
_CODE_KEY_RESOLUTION_ORDER: list[tuple[str, str, str]] = [
    ("OPENROUTER_API_KEY", "openrouter", "https://openrouter.ai/api/v1"),
    ("ANTHROPIC_API_KEY", "anthropic", "https://api.anthropic.com/v1"),
    ("OPENAI_API_KEY", "openai", "https://api.openai.com/v1"),
    ("DEEPSEEK_API_KEY", "deepseek", "https://api.deepseek.com/v1"),
    ("GROQ_API_KEY", "groq", "https://api.groq.com/openai/v1"),
    ("MISTRAL_API_KEY", "mistral", "https://api.mistral.ai/v1"),
    ("HF_TOKEN", "hf-router", "https://router.huggingface.co/v1"),
    ("HUGGING_FACE_HUB_TOKEN", "hf-router", "https://router.huggingface.co/v1"),
]

_PROVIDER_BASE = {
    "openrouter": "https://openrouter.ai/api/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "mistral": "https://api.mistral.ai/v1",
    "hf-router": "https://router.huggingface.co/v1",
}


def resolve_code_llm_key() -> dict[str, Any]:
    """Resolve the a11oy Code agent's model credential, provider-agnostically.

    Returns a dict ALWAYS (never raises): {wired, provider, base_url, env_used,
    key (only an opaque bool-ish presence flag — NEVER the secret value), honest_note}.
    The raw key value is NEVER returned or logged (never commit/expose a key).
    """
    # 1. canonical single secret (provider hinted, default openrouter).
    canonical = os.environ.get(A11OY_CODE_LLM_KEY_ENV, "").strip()
    if canonical and len(canonical) > 8:
        provider = os.environ.get("A11OY_CODE_LLM_PROVIDER", "openrouter").strip().lower()
        base = os.environ.get("A11OY_CODE_LLM_BASE",
                              _PROVIDER_BASE.get(provider, _PROVIDER_BASE["openrouter"]))
        return {"wired": True, "provider": provider, "base_url": base,
                "env_used": A11OY_CODE_LLM_KEY_ENV, "key_present": True,
                "honest_note": f"resolved via {A11OY_CODE_LLM_KEY_ENV} (provider={provider})"}
    # 2..8 provider-specific fallbacks.
    for env_var, provider, base in _CODE_KEY_RESOLUTION_ORDER:
        val = os.environ.get(env_var, "").strip()
        if val and val != "NOT_SET" and len(val) > 8:
            return {"wired": True, "provider": provider, "base_url": base,
                    "env_used": env_var, "key_present": True,
                    "honest_note": f"resolved via fallback {env_var} (provider={provider})"}
    # nothing resolved → honest stub mode.
    return {"wired": False, "provider": None, "base_url": None,
            "env_used": None, "key_present": False,
            "honest_note": ("no model credential resolved. Set the Space secret "
                            f"{A11OY_CODE_LLM_KEY_ENV} (or any provider key). The agent loop "
                            "still runs for real; model text degrades to a labeled stub "
                            "(Zero-Bandaid Law).")}


def code_llm_secret_name() -> str:
    """The canonical secret name the UI / healthz should display."""
    return A11OY_CODE_LLM_KEY_ENV

def _enrich_model(m: dict, *, probe_local: bool = False) -> dict:
    """Add live runtime fields to a model dict (non-mutating).

    Every model gets an explicit, honest badge block the front-end can render:
      wired        — is this model routable RIGHT NOW (key present, or local node
                     env present)? NEVER hardcoded, NEVER fabricated.
      provider     — provider label.
      env_used     — the env var that gates it (name only; never the secret).
      base_url     — the API/base endpoint.
      honest_stub  — True when the model would degrade to a labeled stub.

    sovereign_local is special: it is "wired" when SZL_LOCAL_LLM_URL is present.
    When probe_local=True we additionally ping the node and report live+models,
    but the base-present gate is what flips `wired` (a set env means the operator
    intends local routing; `live` is the stronger THIS-request liveness signal).
    Open-weight alloy models (no api_env_var) report wired=false honestly — they
    are served by weights at runtime, not gated by a cloud key.
    """
    out = dict(m)
    env_var = m.get("api_env_var", "") or ""
    model_id = m.get("model_id", "")

    if model_id in (_SOVEREIGN_LEGACY_ID, _SOVEREIGN_BACKEND_ID) or env_var == _SOVEREIGN_ENV:
        base = _sovereign_base()
        env_present = _sovereign_env_present()
        # Backward-compatible api_key_wired means configuration only. `wired`
        # now means operational (successful durable inference proof), not intent.
        out["api_key_wired"] = env_present
        out["credential_configured"] = env_present
        out["configured"] = env_present
        out["wired"] = False
        out["provider"] = m.get("provider", _SOVEREIGN_PROVENANCE)
        out["env_used"] = _sovereign_env_used() or _SOVEREIGN_ENV
        out["env_present"] = env_present
        out["base_url"] = base or m.get("api_base")
        out["is_local"] = True
        out["own_metal"] = True
        # Default (no probe): honest UNAVAILABLE until proven live this request.
        out["honest_stub"] = True
        out["label"] = "UNPROBED"
        out["reachable"] = False
        out["model_ready"] = False
        out["inference_receipted"] = False
        out["operational"] = False
        out["state"] = "UNPROBED"
        if probe_local:
            probe = sovereign_probe(base)
            live = bool(probe.get("live"))
            resolution = _reconcile_sovereign_model(
                probe.get("models", []), requested=_sovereign_model_slug())
            selected_model = resolution.get("selected_model")
            receipt_state = (_inference_receipt_state(selected_model)
                             if selected_model else
                             {"inference_receipted": False,
                              "successful_receipt_count": 0,
                              "chain_ok": True,
                              "latest_receipt_hash": None})
            state = _provider_state(
                configured=env_present,
                reachable=live,
                model_ready=bool(resolution.get("model_ready")),
                inference_receipted=bool(receipt_state.get("inference_receipted")))
            out["local_live"] = live
            out["reachable"] = live
            out["local_models"] = probe.get("models", [])
            out["local_probe_note"] = probe.get("note", "")
            out["api_style"] = probe.get("api_style")
            out["requested_model"] = resolution.get("requested_model")
            out["selected_model"] = selected_model
            out["model_resolution"] = resolution
            out["receipt_state"] = receipt_state
            out.update(state)
            out["wired"] = state["operational"]
            out["honest_stub"] = not state["operational"]
            out["label"] = state["state"]
        return out

    if m.get("open_weight"):
        backend_live = False
        backend_note = "catalog-only model; no local backend receipt"
        if m.get("tier_band") == "demo_cpu":
            try:
                import szl_alloy_models as _alloy
                backend_live = bool(_alloy.backend_available())
                backend_note = (_alloy._LLAMA_ERR or
                                "llama.cpp backend and GGUF are loadable")
            except Exception as exc:
                backend_note = "alloy backend unavailable: %s" % type(exc).__name__
        receipt_state = (_inference_receipt_state(model_id)
                         if backend_live else
                         {"inference_receipted": False,
                          "successful_receipt_count": 0,
                          "chain_ok": True,
                          "latest_receipt_hash": None})
        state = _provider_state(
            configured=backend_live, reachable=backend_live,
            model_ready=backend_live,
            inference_receipted=bool(receipt_state.get("inference_receipted")))
        out.update(state)
        out["api_key_wired"] = False
        out["credential_configured"] = False
        out["wired"] = state["operational"]
        out["provider"] = m.get("provider")
        out["env_used"] = "A11OY_ALLOY_GGUF" if m.get("tier_band") == "demo_cpu" else None
        out["env_present"] = bool(os.environ.get("A11OY_ALLOY_GGUF", "").strip())
        out["base_url"] = None
        out["is_local"] = True
        out["runtime_available"] = backend_live
        out["receipt_state"] = receipt_state
        out["honest_stub"] = not state["operational"]
        out["label"] = state["state"]
        out["runtime_note"] = backend_note
        return out

    configured = _api_key_wired(env_var)
    out["api_key_wired"] = configured
    out["credential_configured"] = configured
    out["configured"] = configured
    out["authenticated"] = False
    out["reachable"] = False
    out["model_ready"] = False
    out["inference_receipted"] = False
    out["operational"] = False
    out["state"] = (_STATE_CONFIGURED_UNVERIFIED if configured
                    else _STATE_OFFLINE_UNTIL_KEYED)
    out["wired"] = False
    out["provider"] = m.get("provider")
    out["env_used"] = env_var or None
    out["env_present"] = configured
    out["base_url"] = m.get("api_base") or m.get("base_url")
    out["is_local"] = bool(m.get("open_weight"))
    out["honest_stub"] = True
    out["label"] = out["state"]
    return out


_PUBLIC_REGISTRY_CATALOG_FIELDS = (
    "model_id", "display_name", "provider_slug", "tier", "tier_name",
    "context_window", "modalities", "streaming", "open_weight", "tier_band",
)


def _public_registry_model(enriched: dict) -> dict:
    """Project an internal routing row into a bounded anonymous catalog row.

    Internal rows retain endpoint, selected/served-model, and receipt-ledger
    details for POST routing. A public GET has no current source/revision-bound
    inference proof: a historical receipt and a metadata probe cannot promote
    this row to operational or assert sovereign ownership.
    """
    out = {key: enriched[key] for key in _PUBLIC_REGISTRY_CATALOG_FIELDS
           if key in enriched}
    is_sovereign = enriched.get("model_id") in (
        _SOVEREIGN_LEGACY_ID, _SOVEREIGN_BACKEND_ID)
    configured = bool(enriched.get("configured"))
    reachable = bool(enriched.get("reachable"))
    model_ready = bool(enriched.get("model_ready"))
    historical_receipt = bool(enriched.get("inference_receipted"))
    is_local = bool(enriched.get("is_local"))
    if is_sovereign:
        # These are declared catalog identities, not proof of owned GPU,
        # served weights, or the Doctrine wrapper.
        out["display_name"] = "SZL sovereign route (declared)"
        out["provider_slug"] = "szl-sovereign"
        if "local_live" in enriched:
            public_state = "UNKNOWN" if reachable else "UNAVAILABLE"
        else:
            public_state = "UNKNOWN" if configured else "UNAVAILABLE"
    elif is_local:
        public_state = "UNKNOWN" if enriched.get("runtime_available") else "UNAVAILABLE"
    else:
        public_state = (_STATE_CONFIGURED_UNVERIFIED if configured
                        else _STATE_OFFLINE_UNTIL_KEYED)
    out.update({
        "catalog_evidence": "DECLARED",
        # A configured sovereign endpoint is not an API key or authenticated
        # inference; the legacy key bit must not paint it green on public UI.
        "api_key_wired": bool(enriched.get("api_key_wired")) and not is_sovereign,
        "configured": configured,
        "reachable": reachable,
        "model_ready": model_ready,
        "is_local": is_local,
        "historical_inference_receipted": historical_receipt,
        "receipt_binding": "UNKNOWN" if historical_receipt else "UNAVAILABLE",
        "inference_receipted": False,
        "operational": False,
        "wired": False,
        "honest_stub": True,
        "state": public_state,
        "label": ("UNKNOWN" if (public_state == "UNKNOWN" or
                                (not is_local and configured)) else "UNAVAILABLE"),
    })
    return out

def _seed_forum() -> None:
    """Seed forum with honest boot events."""
    _forum_append({
        "ts": _now(), "source": "a11oy", "event": "registry_boot",
        "model_count": len(MODEL_REGISTRY), "doctrine": DOCTRINE,
        "note": ("a11oy canonical base registry initialised with %d records; "
                 "runtime extensions are counted at request time"
                 % len(MODEL_REGISTRY)),
    })
    _forum_append({
        "ts": _now(), "source": "operator", "event": "forum_join",
        "models_mirrored": [m["model_id"] for m in MODEL_REGISTRY if m.get("operator_mirrored")],
        "note": "Operator mirrors a11oy model-access via Wire I (operator-companion)",
    })

_seed_forum()


_PUBLIC_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
_PUBLIC_FORUM_SOURCES = frozenset({
    "a11oy", "operator", "policy", "reasoning", "killinchu",
    "agent_loop_governed", "eval_arena", "governed_rag", "model_harness",
})


def _public_mirror_model(model: dict) -> dict:
    """Expose declared catalog identity, never runtime/provider internals."""
    if type(model) is not dict:
        raise ValueError("invalid public model record")
    model_id = model.get("model_id")
    tier = model.get("tier")
    mirrors = model.get("ecosystem_mirror", [])
    if (type(model_id) is not str or not _PUBLIC_MODEL_ID.fullmatch(model_id)
            or type(tier) is not int or tier < 0 or type(mirrors) is not list
            or any(type(organ) is not str or organ not in
                   {"policy", "reasoning", "killinchu", "operator"} for organ in mirrors)
            or type(model.get("operator_mirrored", False)) is not bool):
        raise ValueError("invalid public model identity")
    return {"model_id": model_id, "tier": tier, "evidence_class": "DECLARED"}


def _public_forum_source(entry: dict) -> str:
    """A server-ingested receipt is external even if its author claims a local source."""
    if entry.get("ingested_by") == "a11oy":
        return "external"
    source = entry.get("source")
    return source if type(source) is str and source in _PUBLIC_FORUM_SOURCES else "other"


def _public_forum_event(entry: dict) -> dict:
    """No raw receipt, prompt, model, hash, URL, or attacker-supplied free text."""
    if type(entry) is not dict:
        return {"source": "other", "kind": "forum_record", "verification": "UNAVAILABLE"}
    source = _public_forum_source(entry)
    if source == "a11oy" and entry.get("event") == "registry_boot":
        kind = "registry_boot"
    elif source == "operator" and entry.get("event") == "forum_join":
        kind = "forum_join"
    else:
        kind = "forum_record"
    return {"source": source, "kind": kind, "verification": "UNAVAILABLE"}

# ─────────────────────────────────────────────────────────────────────────────
# Route registration
# ─────────────────────────────────────────────────────────────────────────────

def register(app: FastAPI) -> dict:
    """Register all LLM registry endpoints BEFORE the proxy/SPA catch-all."""

    # ── GET /api/a11oy/v1/llm/registry ───────────────────────────────────────

    @app.get("/api/a11oy/v1/llm/registry")
    async def llm_registry(probe: int = 0) -> JSONResponse:
        """Anonymous declared catalog; optional probe returns bounded metadata."""
        do_probe = bool(probe)
        models = [_public_registry_model(_enrich_model(m, probe_local=do_probe))
                  for m in MODEL_REGISTRY]
        wired = [m for m in models if m.get("wired")]
        configured = [m for m in models if m.get("configured")]
        reachable = [m for m in models if m.get("reachable")]
        receipted = [m for m in models if m.get("inference_receipted")]
        historical_receipts = [m for m in models if m.get("historical_inference_receipted")]
        badges = [{
            "model_id": m["model_id"],
            "wired": bool(m.get("wired")),
            "configured": bool(m.get("configured")),
            "reachable": bool(m.get("reachable")),
            "inference_receipted": bool(m.get("inference_receipted")),
            "historical_inference_receipted": bool(m.get("historical_inference_receipted")),
            "receipt_binding": m.get("receipt_binding"),
            "operational": bool(m.get("operational")),
            "state": m.get("state"),
            "honest_stub": bool(m.get("honest_stub", True)),
            "is_local": bool(m.get("is_local")),
            "label": m.get("label"),
        } for m in models]
        # The probe observes only endpoint/model metadata, not owned GPU,
        # weights, Doctrine wrapper, or current inference provenance.
        _sov_badge = next((m for m in models if m.get("model_id") == _SOVEREIGN_BACKEND_ID), None)
        sovereign_snapshot = {
            "backend_id": _SOVEREIGN_BACKEND_ID,
            "canonical_model": _SOVEREIGN_MODEL_TAG,
            "catalog_evidence": "DECLARED",
            "env_present": _sovereign_env_present(),
            "probed": do_probe,
            "reachable": (bool(_sov_badge.get("reachable")) if (do_probe and _sov_badge) else None),
            "endpoint_reachable": (bool(_sov_badge.get("reachable")) if (do_probe and _sov_badge) else None),
            "model_ready": (bool(_sov_badge.get("model_ready")) if (do_probe and _sov_badge) else None),
            "gpu_verified": False,
            "weights_verified": False,
            "ownership_proof": "UNAVAILABLE",
            "label": (_sov_badge.get("label") if _sov_badge else "UNAVAILABLE"),
            "state": (_sov_badge.get("state") if _sov_badge else "UNAVAILABLE"),
            "inference_receipted": (bool(_sov_badge.get("inference_receipted"))
                                     if (do_probe and _sov_badge) else False),
            "historical_inference_receipted": (bool(_sov_badge.get("historical_inference_receipted"))
                                               if (do_probe and _sov_badge) else False),
            "receipt_binding": (_sov_badge.get("receipt_binding")
                                if (do_probe and _sov_badge) else "UNAVAILABLE"),
            "operational": (bool(_sov_badge.get("operational"))
                            if (do_probe and _sov_badge) else False),
            "route_order": "declared own-metal-first routing preference (not ownership proof)",
            "health_endpoint": "/api/a11oy/v1/llm/sovereign/health",
        }
        return JSONResponse({
            "timestamp": _now(),
            "hub": "a11oy",
            "role": "THE LLM Hub — single source of truth for all model routing",
            "model_count": len(models),
            "wired_count": len(wired),
            "wired_model_ids": [m["model_id"] for m in wired],
            "configured_count": len(configured),
            "reachable_count": len(reachable),
            "inference_receipted_count": len(receipted),
            "historical_inference_receipted_count": len(historical_receipts),
            "operational_count": len(wired),
            "registry_record_count": len(models),
            "unique_backend_count": len(models) - 1,
            "alias_groups": [{"backend_id": _SOVEREIGN_BACKEND_ID,
                              "aliases": [_SOVEREIGN_LEGACY_ID],
                              "record_count": 2, "backend_count": 1}],
            "models": models,
            "badges": badges,
            "tier_map": {
                str(t["tier"]): t["model_id"]
                for t in MODEL_REGISTRY
                if t.get("tier") is not None
            },
            "routing_policy": "Λ-gated: Λ≥0.90→tier0, [0.75,0.90)→tier2, <0.75→tier3. task_hint overrides.",
            "ecosystem_mirror": "Policy, Reasoning, killinchu mirror a11oy's roster via /llm/ecosystem-mirror",
            "forum_endpoint": "/api/a11oy/v1/llm/forum",
            "route_endpoint": "/api/a11oy/v1/llm/route",
            "router_status_endpoint": "/api/a11oy/v1/llm/router/status",
            "sovereign_health_endpoint": "/api/a11oy/v1/llm/sovereign/health",
            "sovereign": sovereign_snapshot,
            "doctrine": DOCTRINE,
            "kernel_commit": _KERNEL,
            "honest_note": (
                "Public registry is a declared catalog and bounded metadata view. "
                "Configuration, endpoint reachability, and historical inference "
                "receipts do not prove a current source-bound operational model."),
        })

    # ── GET /api/a11oy/v1/llm/registry/{model_id} ────────────────────────────

    @app.get("/api/a11oy/v1/llm/registry/{model_id}")
    async def llm_model_detail(model_id: str) -> JSONResponse:
        """Single public catalog row, without private routing configuration."""
        m = _MODEL_BY_ID.get(model_id)
        if not m:
            return JSONResponse({"error": "model_id not found",
                                 "known": list(_MODEL_BY_ID.keys())}, status_code=404)
        return JSONResponse({
            **_public_registry_model(_enrich_model(m)),
            "timestamp": _now(),
            "doctrine": DOCTRINE,
        })

    # ── POST /api/a11oy/v1/llm/route ─────────────────────────────────────────

    @app.post("/api/a11oy/v1/llm/route")
    async def llm_route(request: Request) -> JSONResponse:
        """Λ-gated tier selection — real routing decision + Khipu receipt.

        Body (optional):
          {"prompt": "…", "axis_scores": [0.92, …], "max_tier": 4, "task_hint": "math",
           "harness_profile_id": "szl-honest-operator"}

        Wave G: when `harness_profile_id` is set, routing is delegated to the
        governed behavior-transfer harness (szl_model_harness.apply) so the model
        runs behind the profile system layer + the SAME Λ-gate, and the response
        carries a SIGNED harness receipt naming the profile (id+version+sha256,
        model_id, Λ axes, provenance). This is the governed analogue of how the
        leaders attach/switch a persona on a step. A missing harness fails closed.
        """
        # The app-level operator middleware is installed in serve.py. Enforce
        # the same boundary locally for any alternate app that calls register().
        refusal = operator_refusal(request, "LLM routing and inference")
        if refusal is not None:
            return refusal
        try:
            body = await request.json()
        except Exception:
            body = {}

        harness_profile_id = str(body.get("harness_profile_id") or "").strip()
        if harness_profile_id:
            try:
                import szl_model_harness as _harness
                _res = _harness.apply(
                    profile_id=harness_profile_id,
                    model_id=str(body.get("model_id", "")).strip(),
                    prompt=str(body.get("prompt", "")),
                    axis_scores=body.get("axis_scores"),
                    max_tier=int(body.get("max_tier", 4)),
                    task_hint=str(body.get("task_hint", "")),
                    ns="a11oy", forum=True,
                )
                if not _res.get("ok"):
                    return JSONResponse(
                        {"error": _res.get("error"), "known": _res.get("known", []),
                         "note": "harness_profile_id supplied but profile not found"},
                        status_code=404)
                return JSONResponse({
                    "response": _res["response"],
                    "harness_state": _res["harness_state"],
                    "model_selected": _res["model_selected"],
                    "profile_applied": _res["profile_public"],
                    "lambda_receipt": _res["receipt"],   # signed szl.harness_apply.receipt/v1
                    "routed_via": "szl_model_harness.apply (behavior profile attached)",
                    "forum": _res["forum"],
                    "doctrine": DOCTRINE,
                    "conjecture_note": "Λ = Conjecture 1 — advisory, never 'green'.",
                })
            except Exception as _he:
                # A requested profile is a policy boundary, not an optional
                # decoration. Never run plain inference after its failure.
                return JSONResponse({
                    "ok": False, "status": "UNAVAILABLE",
                    "error": "requested harness unavailable",
                    "reason_class": type(_he).__name__,
                }, status_code=503)

        prompt = str(body.get("prompt", ""))
        axis_scores: list[float] = body.get("axis_scores") or [
            0.92, 0.90, 0.95, 0.91, 0.94, 0.90, 0.92, 0.91, 0.93, 0.92, 0.93, 0.90, 0.92
        ]
        max_tier: int = min(4, max(0, int(body.get("max_tier", 4))))
        task_hint: str = str(body.get("task_hint", "")).lower()

        lam = _lambda_gm(axis_scores)

        # ── SOVEREIGN / OWN-METAL selection (routed FIRST when reachable) ─────
        # Doctrine: "own metal first" — the sovereign backend slots FIRST in the
        # routing order (before free, before paid) BUT ONLY when the Tower node
        # actually answers this request. Selection triggers when EITHER:
        #   (a) the caller asks for it explicitly (model_id in the sovereign ids |
        #       task_hint in {sovereign,local,offline,…} | prefer_local=true), OR
        #   (b) OWN-METAL-FIRST: the node is reachable this request (auto-probe),
        #       unless the caller opts out with prefer_local=false + a cloud model,
        #   (c) offline preference (env set, no cloud key, offline_mode=true).
        # When the node is NOT reachable we NEVER fabricate — the caller falls
        # through to free/paid tiers, and if sovereign was explicitly requested we
        # return an honest UNAVAILABLE label (no fabricated text).
        _req_model = str(body.get("model_id", "")).strip().lower()
        _sov_ids = {_SOVEREIGN_LEGACY_ID, _SOVEREIGN_BACKEND_ID}
        _prefer_local_raw = body.get("prefer_local", None)
        _prefer_local = bool(_prefer_local_raw)
        _opted_out = (_prefer_local_raw is False)  # explicit prefer_local=false
        _sov_hints = {"sovereign", "local", "offline", "air-gap", "airgap"}
        _any_cloud_wired = any(_api_key_wired(ev) for ev, _ in _PROVIDER_ENV_VARS)
        _sov_base = _sovereign_base()
        _explicit_sovereign = (
            _req_model in _sov_ids or task_hint in _sov_hints or _prefer_local
        )
        _offline_pref = (
            _sovereign_env_present() and not _any_cloud_wired
            and str(body.get("offline_mode", "")).lower() in ("1", "true", "yes")
        )
        if _opted_out and (_explicit_sovereign or _offline_pref):
            return JSONResponse({
                "ok": False, "status": "BLOCKED",
                "error": "conflicting sovereign request and local opt-out",
            }, status_code=400)
        # OWN-METAL-FIRST over the MESH (Wave N, Dev 3): probe the PRIMARY node
        # (SZL_LOCAL_LLM_URL) plus every SZL_SOVEREIGN_NODES tailnet node, short
        # timeout, in own-metal-first order. If ANY node is reachable this request
        # we route sovereign FIRST — unless the caller explicitly opted out. If the
        # caller explicitly requested sovereign we ALSO select it (even when NO node
        # is reachable) so we can return an honest UNAVAILABLE. We fall THROUGH to
        # free/paid ONLY when NO sovereign node is reachable and no explicit intent.
        # A caller who selected a non-sovereign route and opted out must not
        # even probe the private mesh. Otherwise probe metadata first; a probe
        # alone never runs generation or emits an inference receipt.
        matrix = (sovereign_mesh_matrix()
                  if (_explicit_sovereign or _offline_pref or not _opted_out)
                  else {})
        _mesh_reachable = bool(matrix.get("any_reachable"))
        _own_metal_first = _mesh_reachable and not _opted_out
        _want_sovereign = _explicit_sovereign or _offline_pref or _own_metal_first
        if _want_sovereign:
            gen = sovereign_mesh_generate(
                prompt or _DEFAULT_SOVEREIGN_PROMPT, matrix=matrix)
            _generated = bool(gen.get("live") and gen.get("text"))
            _generation_receipt = {"ok": False, "inference_receipted": False,
                                   "reason": "no successful generation to receipt"}
            if _generated:
                try:
                    import szl_governed_infer as _gi
                    _raw = gen.get("raw") or {}
                    _tokens = (_raw.get("eval_count")
                               or (_raw.get("usage") or {}).get("completion_tokens")
                               or 0)
                    _generation_receipt = _gi.record_provider_generation(
                        prompt or _DEFAULT_SOVEREIGN_PROMPT,
                        gen.get("text"), gen.get("model"), tokens=_tokens,
                        base_url=gen.get("base_url") or "")
                except Exception as exc:
                    _generation_receipt = {
                        "ok": False, "inference_receipted": False,
                        "reason": "durable receipt unavailable: %s" % type(exc).__name__}
            _state = _provider_state(
                configured=_sovereign_env_present(),
                reachable=_mesh_reachable,
                model_ready=bool(gen.get("model_ready")),
                inference_receipted=(
                    _generation_receipt.get("ok") is True
                    and _generation_receipt.get("inference_receipted") is True
                    and bool(_generation_receipt.get("receipt_hash"))))
            # Prefer the first-class Wave-M backend id; fall back to legacy alias.
            sov_model = (_MODEL_BY_ID.get(_SOVEREIGN_BACKEND_ID)
                         or _MODEL_BY_ID.get(_SOVEREIGN_LEGACY_ID)
                         or MODEL_REGISTRY[0])
            sov_enriched = _enrich_model(sov_model)
            sov_enriched.update(_state)
            sov_enriched["wired"] = _state["operational"]
            sov_enriched["local_live"] = _mesh_reachable
            sov_enriched["generated"] = _generated
            sov_enriched["selected_model"] = gen.get("model")
            sov_enriched["model_resolution"] = gen.get("model_resolution")
            sov_enriched["generation_receipt"] = _generation_receipt
            sov_enriched["honest_stub"] = not _state["operational"]
            sov_enriched["label"] = _state["state"]
            if _explicit_sovereign:
                _why = "explicit request"
            elif _own_metal_first:
                _why = "own-metal-first (mesh node reachable → routed before free/paid)"
            else:
                _why = "offline preference, no cloud key wired"
            sov_reason = "%s selected (%s); " % (sov_model.get("model_id"), _why)
            if _generated and _state["operational"]:
                sov_reason += ("own-metal-first node %s (role=%s) generated real text "
                               "and its durable inference receipt replay-verified."
                               % (gen.get("base_url"), gen.get("role")))
                response_text = gen.get("text") or ""
            elif _generated:
                sov_reason += ("node generated real text, but durable inference receipt "
                               "did not verify; output withheld and provider remains unreceipted.")
                response_text = ("[UNAVAILABLE] Provider generated text, but its "
                                 "durable inference receipt did not verify. "
                                 "Output withheld; no operational claim.")
            elif gen.get("generation_attempted"):
                sov_reason += "generation attempted, but no complete answer verified."
                response_text = ("[UNAVAILABLE] No complete provider answer verified. "
                                 "No inference receipt issued or retry attempted.")
            elif _mesh_reachable:
                sov_reason += ("node %s reachable but did not generate live — honest "
                               "UNAVAILABLE (never fabricate)." % gen.get("base_url"))
                response_text = (
                    "[UNAVAILABLE] %s (%s) — a mesh node was reachable but did not "
                    "generate this request, so NO response is fabricated. %s Tier "
                    "selection + Λ=%.4f + receipt are REAL."
                    % (sov_model.get("model_id"), sov_model.get("model_slug", ""),
                       gen.get("note", ""), lam))
            else:
                # explicit/offline intent but NO node reachable => honest UNAVAILABLE
                sov_reason += ("NO sovereign node reachable (%d configured, 0 live) — "
                               "honest UNAVAILABLE (never fabricate)."
                               % matrix.get("node_count", 0))
                response_text = (
                    "[UNAVAILABLE] %s (%s) — the sovereign mesh has no reachable "
                    "own-metal node this request (%d configured, 0 live), so NO "
                    "response is fabricated. %s Tier selection + Λ=%.4f + receipt "
                    "are REAL."
                    % (sov_model.get("model_id"), sov_model.get("model_slug", ""),
                       matrix.get("node_count", 0), matrix.get("note", ""), lam))
            sov_receipt = {
                "schema": "szl.llm_route.lambda_receipt/v1",
                "ts": _now(), "hub": "a11oy", "lambda": round(lam, 6),
                "lambda_floor": _LAMBDA_FLOOR, "axis_scores": axis_scores,
                "tier_selected": sov_model.get("tier", 5),
                "model_id": sov_model.get("model_id"),
                "model_slug": sov_model.get("model_slug"),
                "provider": sov_model.get("provider"),
                "model_display": sov_model.get("display_name"),
                "reason": sov_reason, "task_hint": task_hint,
                "own_metal_first": bool(_own_metal_first),
                "configured": _state["configured"],
                "reachable": _state["reachable"],
                "model_ready": _state["model_ready"],
                "generated": _generated,
                "inference_receipted": _state["inference_receipted"],
                "operational": _state["operational"],
                "state": _state["state"],
                "label": _state["state"],
                "api_key_wired": _sovereign_env_present(),
                "local_live": _mesh_reachable,
                "local_api_style": gen.get("api_style"),
                "local_base_url": gen.get("base_url"),
                "mesh_node_count": matrix.get("node_count", 0),
                "mesh_reachable_count": matrix.get("reachable_count", 0),
                "mesh_selected": matrix.get("selected"),
                "selected_role": gen.get("role"),
                "selected_base_url": gen.get("base_url"),
                "selected_model": gen.get("model"),
                "generation_receipt_hash": _generation_receipt.get("receipt_hash"),
                "doctrine": DOCTRINE, "kernel_commit": _KERNEL,
                "conjecture_note": "Λ = Conjecture 1 — NOT a theorem. CAUCHY_ND sorry open.",
            }
            _withhold_output = (bool(_generated or gen.get("generation_attempted"))
                                and not _state["operational"])
            if _withhold_output:
                # A failed generation or replay may carry private diagnostics.
                # Retain verified generation status without releasing its text,
                # raw provider body, private endpoint, or unverified receipt data.
                _generation_receipt = {
                    "ok": False, "inference_receipted": False,
                    "reason": ("durable inference receipt unavailable" if _generated
                               else "no complete provider answer verified"),
                }
                sov_receipt = {k: sov_receipt[k] for k in (
                    "schema", "ts", "hub", "lambda", "lambda_floor",
                    "tier_selected", "model_id", "reason", "task_hint",
                    "own_metal_first", "configured", "reachable", "model_ready",
                    "generated", "inference_receipted", "operational", "state",
                    "label", "mesh_node_count", "mesh_reachable_count",
                    "doctrine", "kernel_commit", "conjecture_note")}
                sov_enriched = {
                    "model_id": sov_model.get("model_id"),
                    "configured": _state["configured"],
                    "reachable": _state["reachable"],
                    "model_ready": _state["model_ready"],
                    "generated": _generated,
                    "inference_receipted": False,
                    "operational": False,
                    "wired": False,
                    "honest_stub": True,
                    "state": _state["state"],
                    "label": _state["state"],
                }
                _local_response = {
                    "live": bool(gen.get("live")),
                    "generated": _generated,
                    "model_ready": bool(gen.get("model_ready")),
                }
                _mesh_response = {k: matrix.get(k) for k in (
                    "node_count", "reachable_count", "any_reachable")}
            else:
                _local_response = {k: gen.get(k) for k in
                                   ("wired", "live", "generated", "api_style",
                                    "base_url", "role", "node_index", "model",
                                    "model_ready", "model_resolution", "note")
                                   if k in gen}
                _mesh_response = matrix
            _forum_append(
                {**sov_receipt, "prompt_preview": ("" if _withhold_output
                                                 else prompt[:80] if prompt else ""),
                 "source": "a11oy"},
                routing_decision=True,
            )
            _sov_resp = {
                "response": response_text,
                "model_selected": sov_enriched,
                "lambda_receipt": sov_receipt,
                "label": _state["state"],
                "reachable": _state["reachable"],
                "generated": _generated,
                "inference_receipted": _state["inference_receipted"],
                "operational": _state["operational"],
                "provider_state": _state,
                "generation_receipt": _generation_receipt,
                "routed_via": "%s via sovereign_mesh (%s)" % (
                    sov_model.get("model_id"),
                    gen.get("api_style") if _generated else "honest UNAVAILABLE"),
                "local": _local_response,
                "sovereign_mesh": _mesh_response,
                "doctrine": DOCTRINE,
                "conjecture_note": "Λ = Conjecture 1 — advisory, never 'green'/theorem.",
            }
            return JSONResponse(
                _sov_resp,
                status_code=503 if _withhold_output else 200)
        # else: NO sovereign node reachable AND no explicit/offline intent — fall
        # THROUGH to the free/paid tier selection below (honest, no fabrication).

        # Tier selection (mirrors szl_brain.pick_tier logic)
        if lam >= 0.90:
            rank, reason = 0, f"Λ={lam:.4f} ≥ 0.90 → high-trust fast tier"
        elif lam >= 0.75:
            rank, reason = 2, f"Λ={lam:.4f} ∈ [0.75,0.90) → mid-trust structured tier"
        else:
            rank, reason = 3, f"Λ={lam:.4f} < 0.75 → premium tier + extra gates"

        hint_floor = {"math": 2, "research": 1, "orchestration": 3, "diligence": 4}.get(task_hint)
        if hint_floor is not None and hint_floor > rank:
            rank = hint_floor
            reason += f"; task_hint='{task_hint}' raised floor to tier {hint_floor}"
        if rank > max_tier:
            rank = max_tier
            reason += f"; capped at max_tier={max_tier}"

        # Find model by tier rank (exact match, fallback to tier 0)
        selected_model = next(
            (m for m in MODEL_REGISTRY if m["tier"] == rank and m.get("tier_name") not in ("sovereign",)),
            MODEL_REGISTRY[0]
        )
        enriched = _enrich_model(selected_model)

        # model_weight_sha256 (real check)
        mw_sha = "not_computed"
        mw_method = "registry_fallback"
        try:
            import szl_rag as _rag
            mw = _rag.get_model_weight_sha256()
            mw_sha = mw.get("sha256", "not_computed")
            mw_method = mw.get("method", "szl_rag")
        except Exception:
            pass

        provider_state = _provider_state(
            configured=bool(enriched.get("configured")),
            reachable=False,
            model_ready=False,
            inference_receipted=False,
            requires_key=True,
        )
        receipt = {
            "schema": "szl.llm_route.lambda_receipt/v1",
            "ts": _now(),
            "hub": "a11oy",
            "lambda": round(lam, 6),
            "lambda_floor": _LAMBDA_FLOOR,
            "axis_scores": axis_scores,
            "tier_selected": rank,
            "model_id": selected_model["model_id"],
            "model_display": selected_model["display_name"],
            "reason": reason,
            "task_hint": task_hint,
            "model_weight_sha256": mw_sha,
            "model_weight_method": mw_method,
            "api_key_wired": enriched["api_key_wired"],
            "configured": provider_state["configured"],
            "authenticated": False,
            "reachable": False,
            "model_ready": False,
            "inference_receipted": False,
            "operational": False,
            "provider_state": provider_state["state"],
            "doctrine": DOCTRINE,
            "kernel_commit": _KERNEL,
            "conjecture_note": "Λ = Conjecture 1 — NOT a theorem. CAUCHY_ND sorry open.",
        }

        # Emit honest response (stub when no key)
        if enriched["api_key_wired"]:
            # Real call would go here — key present but routing call not implemented
            response_text = (
                f"[CONFIGURED_UNVERIFIED] A credential is present for "
                f"{selected_model['display_name']}, but this route did not perform "
                "an authenticated inference call. No model output is fabricated."
            )
        else:
            response_text = (
                f"[HONEST STUB] Would route to {selected_model['display_name']} "
                f"(tier {rank}). No API key in this HF Space env. "
                f"Tier selection + Λ={lam:.4f} + receipt are REAL. Reason: {reason}"
            )

        _forum_append(
            {**receipt, "prompt_preview": prompt[:80] if prompt else "", "source": "a11oy"},
            routing_decision=True,
        )

        _resp = {
            "response": response_text,
            "model_selected": enriched,
            "lambda_receipt": receipt,
            "doctrine": DOCTRINE,
        }
        return JSONResponse(_resp)

    # ── GET /api/a11oy/v1/llm/forum ──────────────────────────────────────────

    @app.get("/api/a11oy/v1/llm/forum")
    async def llm_forum(limit: int = Query(default=30, ge=1, le=100),
                        source: str = "") -> JSONResponse:
        """Bounded public projection of the in-process forum, not receipt proof."""
        if source and source not in _PUBLIC_FORUM_SOURCES | {"external", "other"}:
            return JSONResponse({"state": "UNAVAILABLE", "reason": "invalid_source"},
                                status_code=400)
        with _FORUM_LOCK:
            entries = [_public_forum_event(e) for e in _FORUM_LOG]
            total_events = len(_FORUM_LOG)
        if source:
            entries = [e for e in entries if e["source"] == source]
        entries = list(reversed(entries))[:limit]

        sources_seen = sorted({e["source"] for e in entries})
        return JSONResponse({
            "timestamp": _now(),
            "forum": "a11oy LLM forum public projection",
            "total_events": total_events,
            "returned": len(entries),
            "sources": sources_seen,
            "events": entries,
            "receipt_verification": "UNAVAILABLE",
            "public_projection": True,
            "ingest_path": "/api/a11oy/v1/llm/forum/ingest",
            "doctrine": DOCTRINE,
            "honest_note": "In-process ring (max 500), reset on rebuild; no authorized raw-receipt read contract is established here.",
        })

    # ── POST /api/a11oy/v1/llm/forum/ingest ──────────────────────────────────

    @app.post("/api/a11oy/v1/llm/forum/ingest")
    async def llm_forum_ingest(request: Request) -> JSONResponse:
        """Ingest a routing receipt from Operator / organ mirror.

        Body: {"source": "operator"|"policy"|…, "receipt": {...}, "model_id": "…"}
        """
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "invalid JSON"}, status_code=400)

        source = str(body.get("source", "unknown"))
        receipt = body.get("receipt") or body
        receipt["source"] = source
        receipt["ingested_at"] = _now()
        receipt["ingested_by"] = "a11oy"
        _forum_append(receipt)

        return JSONResponse({
            "ok": True,
            "ingested": True,
            "source": source,
            "forum_size": len(_FORUM_LOG),
            "ts": _now(),
            "doctrine": DOCTRINE,
        })

    # ── GET /api/a11oy/v1/llm/ecosystem-mirror ────────────────────────────────

    @app.get("/api/a11oy/v1/llm/ecosystem-mirror")
    async def llm_ecosystem_mirror() -> JSONResponse:
        """Declared catalog projection; no GET probes, receipt reads, or GGUF loads."""
        try:
            catalog = [(m, _public_mirror_model(m)) for m in MODEL_REGISTRY]
        except ValueError:
            return JSONResponse({"state": "UNAVAILABLE", "reason": "invalid_catalog"},
                                status_code=503)

        def organ_models(organ: str) -> list[dict]:
            return [public for model, public in catalog
                    if organ in model.get("ecosystem_mirror", [])]

        ingest_path = "/api/a11oy/v1/llm/forum/ingest"
        route_path = "/api/a11oy/v1/llm/route"
        mirror_manifest = {
            "policy": {
                "models": organ_models("policy"),
                "receipt_ingest_path": ingest_path,
                "routing_path": route_path,
                "mirror_policy": "delegate_to_a11oy",
            },
            "reasoning": {
                "models": organ_models("reasoning"),
                "receipt_ingest_path": ingest_path,
                "routing_path": route_path,
                "mirror_policy": "delegate_to_a11oy",
            },
            "killinchu": {
                "models": organ_models("killinchu"),
                "receipt_ingest_path": ingest_path,
                "routing_path": route_path,
                "mirror_policy": "delegate_to_a11oy",
            },
            "operator": {
                "models": [public for model, public in catalog if model.get("operator_mirrored")],
                "receipt_ingest_path": ingest_path,
                "wire": "I (operator-companion brain-jack)",
                "mirror_policy": "shared_forum",
            },
        }

        return JSONResponse({
            "timestamp": _now(),
            "hub": "a11oy",
            "role": "a11oy is the LLM hub — all organs mirror model-access from here",
            "total_models": len(catalog),
            "ecosystem": mirror_manifest,
            "catalog_evidence_class": "DECLARED",
            "runtime_state": "UNKNOWN",
            "public_projection": True,
            "doctrine": DOCTRINE,
        })

    # ── GET /api/a11oy/v1/llm/sovereign/health ────────────────────────────────

    @app.get("/api/a11oy/v1/llm/sovereign/health")
    def llm_sovereign_health() -> JSONResponse:
        """Per-node sovereign-mesh reachability matrix (Wave N, Dev 3) +
        Wave-M compact contract.

        Probes the PRIMARY node (SZL_LOCAL_LLM_URL) plus every SZL_SOVEREIGN_NODES
        tailnet URL with a short timeout, own-metal-first. `reachable`/`live` are
        True ONLY on a real 2xx JSON response THIS request — never fabricated.
        When NO sovereign node is reachable the response is an honest UNAVAILABLE
        posture (sovereign_status='UNAVAILABLE', label='UNAVAILABLE') and the
        router falls through to free/paid. The public response preserves the
        Wave-M compact status keys but withholds the private model and origin.

        Declared mesh hosts and tags are operator configuration, not evidence
        of GPU ownership or weights. Exact internal routing data is withheld
        from this anonymous response.
        """
        matrix = sovereign_mesh_matrix()
        nodes = matrix.get("nodes") or []
        primary_node = nodes[0] if nodes and nodes[0].get("role") == "primary" else None
        env_present = _sovereign_env_present()
        any_reachable = bool(matrix.get("any_reachable"))
        # Reuse the matrix observation. A second probe can time out after the
        # first succeeded and flip the compact contract to UNAVAILABLE.
        reachable = bool(primary_node and primary_node.get("reachable"))
        resolution = _reconcile_sovereign_model(
            (primary_node or {}).get("served_models") or [],
            requested=_sovereign_model_slug())
        selected_model = resolution.get("selected_model")
        receipt_state = (_inference_receipt_state(selected_model)
                         if selected_model else
                         {"inference_receipted": False,
                          "successful_receipt_count": 0,
                          "total_receipt_count": 0,
                          "chain_ok": True,
                          "latest_receipt_hash": None})
        state = _provider_state(
            configured=env_present,
            reachable=reachable,
            model_ready=bool(resolution.get("model_ready")),
            inference_receipted=bool(receipt_state.get("inference_receipted")))
        # A durable receipt can be historical. A model-list GET cannot bind it
        # to the responding endpoint's current weights, host, or GPU.
        label = "UNKNOWN" if reachable else "UNAVAILABLE"
        sovereign_status = "UNKNOWN" if any_reachable else "UNAVAILABLE"
        public_mesh = _public_sovereign_mesh(matrix)
        return JSONResponse({
            # ── Wave-M required compact contract ──
            # Preserve compact keys, but never publish an operator-selected tag
            # or a local/tunnel origin from this anonymous endpoint.
            "reachable": reachable,
            "endpoint_reachable": reachable,
            "model": None,
            "url": None,
            "provider": _SOVEREIGN_PROVENANCE,
            "label": label,
            "label_basis": "Metadata reachability only; sovereign provenance not verified.",
            "gpu_verified": False,
            "weights_verified": False,
            "ownership_proof": "UNAVAILABLE",
            # ── rich diagnostics (additive, honest) ──
            "timestamp": _now(),
            "hub": "a11oy",
            "backend_id": _SOVEREIGN_BACKEND_ID,
            "model_id": _SOVEREIGN_BACKEND_ID,
            "legacy_alias": _SOVEREIGN_LEGACY_ID,
            "model_slug": _SOVEREIGN_MODEL_TAG,
            "canonical_model": _SOVEREIGN_MODEL_TAG,
            "requested_model": None,
            "selected_model": None,
            "model_ready": state["model_ready"],
            "model_ready_basis": "Exact served metadata tag only; weights unverified.",
            "model_resolution": {"model_ready": state["model_ready"],
                                 "selection_basis": resolution.get("selection_basis")},
            "configured": state["configured"],
            "inference_receipted": state["inference_receipted"],
            "inference_receipt_scope": "Historical durable receipt; not current-run proof.",
            "receipt_binding": "UNKNOWN",
            "operational": False,
            "state": label,
            "receipt_state": _public_inference_receipt_state(receipt_state),
            # ── Mesh (multi-node) reachability matrix (Wave N, Dev 3) ──
            "sovereign_status": sovereign_status,   # mesh reachability is not ownership proof
            "mesh": public_mesh,
            "node_count": matrix.get("node_count", 0),
            "reachable_count": matrix.get("reachable_count", 0),
            "any_reachable": any_reachable,
            "selected_node": public_mesh.get("selected"),
            "own_metal_first": True,
            "fallthrough_to_cloud": (not any_reachable),
            "env_vars": {
                "primary": _SOVEREIGN_ENV,
                "code_primary": list(_CODE_SOVEREIGN_ENVS),
                "gateway": _GATEWAY_ENV,
                "nodes": _SOVEREIGN_NODES_ENV,
            },
            "env_used": _sovereign_env_used(),
            # ── Backward-compatible single-node (primary) fields ──
            "env_var": _SOVEREIGN_ENV,
            "env_present": env_present,
            "wired": False,
            "live": False,  # model execution not observed by this GET
            "honest_stub": True,
            "base_url": None,
            "api_style": (primary_node or {}).get("api_style"),
            "served_models": [],
            "configured_model": None,
            "probed": [],
            "probe_ua": "browser-UA (Cloudflare-front safe)",
            "note": "Public status projection; private probe diagnostics withheld.",
            "doctrine": DOCTRINE,
            "kernel_commit": _KERNEL,
            "conjecture_note": "Λ = Conjecture 1 — advisory, never 'green'/theorem.",
        })

    # ── GET /api/a11oy/v1/llm/router/status ───────────────────────────────────

    @app.get("/api/a11oy/v1/llm/router/status")
    async def llm_router_status(probe: int = 0) -> JSONResponse:
        """Which providers have keys present (NAMES ONLY — never the secret) and
        which local nodes are live. `?probe=1` pings the sovereign local node.

        Doctrine v11: presence is a real os.environ check at request time; the
        secret value is NEVER read into the response, logged, or returned.
        """
        providers = []
        seen_present = set()
        for env_var, provider in _PROVIDER_ENV_VARS:
            present = _api_key_wired(env_var)
            providers.append({
                "provider": provider,
                "env_var": env_var,      # NAME ONLY — never the secret value
                "key_present": present,
                "configured": present,
                "authenticated": False,
                "reachable": False,
                "model_ready": False,
                "inference_receipted": False,
                "operational": False,
                "state": (_STATE_CONFIGURED_UNVERIFIED if present
                          else _STATE_OFFLINE_UNTIL_KEYED),
            })
            if present:
                seen_present.add(provider)

        # a11oy Code agent canonical credential (provider-agnostic resolver).
        code_key = resolve_code_llm_key()
        code_provider = code_key.get("provider")
        code_key_public = {
            "wired": bool(code_key.get("wired")),
            "provider": (code_provider if code_provider in _PROVIDER_BASE else "UNKNOWN"),
            "env_used": (code_key.get("env_used") if code_key.get("env_used") in
                         {A11OY_CODE_LLM_KEY_ENV, *(name for name, _ in _PROVIDER_ENV_VARS)}
                         else None),
            "base_url": None,  # public response never publishes an origin
            "honest_note": ("Credential configured; authentication not proven."
                            if code_key.get("wired") else "Credential unavailable."),
        }

        # Local sovereign node(s) — mesh-aware (primary + SZL_SOVEREIGN_NODES).
        do_probe = bool(probe)
        _mesh_summary = None
        if do_probe:
            # Mesh-aware probe (Wave N): PRIMARY + SZL_SOVEREIGN_NODES, own-metal-first.
            _matrix = sovereign_mesh_matrix()
            _any = bool(_matrix.get("any_reachable"))
            _sel = _matrix.get("selected") or {}
            _resolution = _reconcile_sovereign_model(
                _sel.get("served_models", []), requested=_sovereign_model_slug())
            _selected_model = _resolution.get("selected_model")
            _receipt = (_inference_receipt_state(_selected_model)
                        if _selected_model else
                        {"inference_receipted": False,
                         "successful_receipt_count": 0,
                         "total_receipt_count": 0,
                         "chain_ok": True,
                         "latest_receipt_hash": None})
            _local_state = _provider_state(
                configured=_sovereign_env_present(),
                reachable=_any,
                model_ready=bool(_resolution.get("model_ready")),
                inference_receipted=bool(_receipt.get("inference_receipted")))
            _mesh_summary = _public_sovereign_mesh(_matrix)
            local_node = {
                "backend_id": _SOVEREIGN_BACKEND_ID,
                "env_var": _SOVEREIGN_ENV, "base_url": None,
                "nodes_env": _SOVEREIGN_NODES_ENV,
                "env_present": _sovereign_env_present(),
                "live": False, "reachable": _any,
                "endpoint_reachable": _any,
                "configured": _local_state["configured"],
                "model_ready": _local_state["model_ready"],
                "model_ready_basis": "Exact served metadata tag only; weights unverified.",
                "requested_model": None,
                "selected_model": None,
                "model_resolution": {"model_ready": _local_state["model_ready"],
                                     "selection_basis": _resolution.get("selection_basis")},
                "inference_receipted": _local_state["inference_receipted"],
                "inference_receipt_scope": "Historical durable receipt; not current-run proof.",
                "receipt_binding": "UNKNOWN",
                "operational": False,
                "wired": False,
                "state": "UNKNOWN" if _any else "UNAVAILABLE",
                "label": "UNKNOWN" if _any else "UNAVAILABLE",
                "label_basis": "Metadata reachability only; sovereign provenance not verified.",
                "gpu_verified": False,
                "weights_verified": False,
                "ownership_proof": "UNAVAILABLE",
                "receipt_state": _public_inference_receipt_state(_receipt),
                "served_models": [],
                "note": "Public status projection; private probe diagnostics withheld.",
            }
        else:
            local_node = {
                "backend_id": _SOVEREIGN_BACKEND_ID,
                "env_var": _SOVEREIGN_ENV, "base_url": None,
                "nodes_env": _SOVEREIGN_NODES_ENV,
                "env_present": _sovereign_env_present(), "live": None,
                "reachable": None, "endpoint_reachable": None,
                "configured": _sovereign_env_present(),
                "model_ready": False, "inference_receipted": False,
                "operational": False, "wired": False,
                "state": "UNPROBED", "label": "UNKNOWN",
                "gpu_verified": False, "weights_verified": False,
                "ownership_proof": "UNAVAILABLE",
                "note": "pass ?probe=1 to ping the mesh for THIS-request liveness",
            }

        provider_keys_present = sorted(seen_present)
        return JSONResponse({
            "timestamp": _now(),
            "hub": "a11oy",
            "role": "router key/liveness status — provider NAMES only, never secrets",
            "providers": providers,
            "provider_keys_present": provider_keys_present,
            "provider_configured_count": len(provider_keys_present),
            "provider_operational_count": 0,
            "provider_wired_count": 0,
            "code_agent_credential": code_key_public,
            "local_nodes": [local_node],
            "sovereign_mesh": _mesh_summary,
            "any_cloud_key_present": len(provider_keys_present) > 0,
            "doctrine": DOCTRINE,
            "kernel_commit": _KERNEL,
            "honest_note": ("Presence is a real os.environ check THIS request, but "
                            "configuration is not authentication, reachability, or "
                            "receipted inference. Secret values are never returned."),
        })

    return {
        "module": "szl_llm_registry",
        "endpoints": [
            "GET  /api/a11oy/v1/llm/registry",
            "GET  /api/a11oy/v1/llm/registry/{model_id}",
            "POST /api/a11oy/v1/llm/route",
            "GET  /api/a11oy/v1/llm/forum",
            "POST /api/a11oy/v1/llm/forum/ingest",
            "GET  /api/a11oy/v1/llm/ecosystem-mirror",
            "GET  /api/a11oy/v1/llm/sovereign/health  (mesh reachability matrix)",
            "GET  /api/a11oy/v1/llm/router/status",
        ],
        "model_count": len(MODEL_REGISTRY),
        "doctrine": DOCTRINE,
    }
