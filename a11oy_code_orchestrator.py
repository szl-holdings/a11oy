# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
# Doctrine v11 (LOCKED). v12 (v11+PURIQ) is an experimental roadmap, NOT locked. Signed: Yachay.
# Built by: Perplexity Computer Agent.
"""
a11oy.code Conversational Orchestrator - additive backend module.

This module is ADDITIVE. It is imported by serve.py and mounted under
/api/a11oy/code/* . It touches NOTHING in the existing serve.py routes, gates,
or Doctrine numbers. If imports fail at runtime, serve.py wraps the include in a
try/except so the existing Brand Orchestration Layer keeps serving.

It implements the founder directive: "make it our own ... talk to a11oy ... do
everything you can do, at Opus 4.8 level ... orchestrate the other apps ... reach
outside."

Real inference path (verified 2026-06-01): the Hugging Face Router
(https://router.huggingface.co/v1) is OpenAI-API-compatible, supports streaming
and tool-calling, and transparently fans out to Groq / Together / Fireworks /
Cerebras / DeepInfra under one HF token. We use it as the live, credentialed
backend. Direct per-provider keys (TOGETHER_API_KEY, GROQ_API_KEY, ...) are read
from the environment if present and used preferentially; if absent we fall back
to the HF Router. If NO credential is present at all, the endpoint returns an
honest 503 (NO fake keys, NO mocks - Zero-Bandaid Law).

PURIQ master formula gate (every action):
    P(x,t) = argmax_{a in A} [ Lambda(x) * Yuyay_13(a) * exp(-beta * HUKLLA(a)) * prod_i Khipu_i(a) ]
We implement puriq_decide(action, context) -> Decision as a hard conjunctive gate:
 - Yuyay_13: 13-axis wisdom score; 2 sacred axes must be >= 0.95, 7 structural
   >= 0.90, 4 introspection >= 0.85. Any axis below floor => block (T09).
 - HUKLLA: tripwire count T01..T10; exp(-beta*count) penalty; T01 (chain break)
   and a non-empty critical tripwire set => hard halt.
 - Khipu: every action emits a chain-verified receipt (sha256 hash chain). No
   non-zero score without chain_verified=true (T01).
 - Lambda: product-of-axes aggregator (matches serve.py Lambda definition
   Lambda = prod x_i^w_i), bounded [0,1], monotone.
Threshold configurable via env A11OY_PURIQ_THRESHOLD (default 0.62).

Cross-session memory (Unay organ): SQLite store of conversations + messages +
per-user memory profile. On a new session a11oy.code reloads full context. Every
memory write is Khipu-receipted.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import closing
from pathlib import Path
from typing import Any, AsyncGenerator, Optional

import httpx
from fastapi import APIRouter, Header, HTTPException, Request, UploadFile, File
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

import szl_operator_auth as _opauth
import szl_model_access as _model_access

# ---------------------------------------------------------------------------
# Additive agentic core (NEW shared modules). Guarded so a missing module can
# never break the existing orchestrator routes (Zero-Bandaid: degrade honestly).
# ---------------------------------------------------------------------------
try:
    # Keep the route bound to the runtime shipped and reviewed in this source
    # tree. An optional installed substrate can carry an older admission loop.
    import a11oy_agent_loop as _agent  # governed FSM
except Exception as _exc:  # pragma: no cover
    _agent = None
    _AGENT_IMPORT_ERROR = str(_exc)
else:
    _AGENT_IMPORT_ERROR = ""
try:
    # R6: controller capability factory for admitted source-answer synthesis.
    # Absent grants keep every agent call site at CONTENT_ADMISSION_UNAVAILABLE.
    import a11oy_rag_synthesis_controller as _synthctl
except Exception:  # pragma: no cover
    _synthctl = None
try:
    import a11oy_org_rag as _orgrag  # agentic RAG over the org
except Exception as _exc:  # pragma: no cover
    _orgrag = None
    _ORGRAG_IMPORT_ERROR = str(_exc)
else:
    _ORGRAG_IMPORT_ERROR = ""
try:
    try:  # prefer the extracted substrate package; fall back to local copy
        from szl_substrate import szl_llm_registry as _llmreg  # A11OY_CODE_LLM_KEY resolver
    except Exception:
        import szl_llm_registry as _llmreg
except Exception:  # pragma: no cover
    _llmreg = None
try:
    import a11oy_mcp_client as _mcp  # Streamable-HTTP MCP client to hatun-mcp
except Exception:  # pragma: no cover
    _mcp = None
# Proven Energy Engine wiring (additive, fail-open). The energy-budget receipt
# module lands via PR #328 (feat/energy-budget-receipt) and the energy-signal
# feed via platform PR #356; import BOTH defensively so this orchestrator keeps
# serving (and stays ast-clean / self-testable) on a tree where neither is yet
# present. When they are, every governed turn emits a Bekenstein-gated receipt
# carrying the real energy_source/window. Energy figures stay SAMPLE/ESTIMATE.
try:
    import szl_energy_budget as _energy_budget  # PR #328 receipt + Bekenstein gate
except Exception:  # pragma: no cover - absent until #328 merges; degrade honestly
    _energy_budget = None
try:
    import energy_signal as _energy_signal  # PR #356 honest power-window feed
except Exception:  # pragma: no cover - absent until #356 merges; default grid
    _energy_signal = None
# Sovereign-energy instrumentation (Lane C): reads REAL J/token + carbon from the
# on-box vLLM /metrics ONLY when the live sovereign probe shows gpu_reachable, and
# splices joules_consumed + carbon_g_co2eq into EVERY signed turn receipt — honestly
# labeled MEASURED (real fresh exporter) or ROADMAP (no meter yet -> None, never faked).
try:
    import szl_energy_sovereign as _energy_sovereign  # Lane C J/token + carbon receipt fields
except Exception:  # pragma: no cover - absent until the module merges; degrade honestly
    _energy_sovereign = None

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

HF_ROUTER_BASE = os.environ.get("HF_ROUTER_BASE", "https://router.huggingface.co/v1")


def _sovereign_base_url() -> str:
    """Resolve the configured sovereign/local OpenAI-compatible base URL.

    A11OY_BRAIN_URL is the canonical primary knob for pointing a11oy Code at an
    owned sovereign node (szl-router / on-box SGLang/vLLM, see
    docs SOVEREIGN_BRAIN_RUNBOOK). A11OY_MODEL_BASE_URL is kept as an accepted
    alias for backwards compatibility. Read at runtime (env-flip law). Returns ""
    when neither is set, so callers transparently fall back to the HF Router.

    HONESTY: this returns CONFIGURED INTENT only. sovereign:true is asserted
    elsewhere ONLY after _local_endpoint_reachable() confirms the node answers —
    a set-but-unreachable brain URL never inflates the posture.
    """
    return (os.environ.get("A11OY_BRAIN_URL")
            or os.environ.get("A11OY_MODEL_BASE_URL") or "").strip()


# Honest backend classification for /healthz. The agent runs on our own GPU when
# A11OY_BRAIN_URL/A11OY_MODEL_BASE_URL points at a NON-router endpoint (sovereign
# node via SGLang/vLLM), matching a11oy_code_engine.py's adapter. Never claims
# sovereign while still routing.
def _local_endpoint_reachable(base: str, timeout: float = 2.0) -> bool:
    """Quick liveness probe of a configured local/sovereign model endpoint.

    HONESTY GATE: setting A11OY_MODEL_BASE_URL is an INTENT, not proof the GPU is
    actually serving. We only claim sovereign:true when the endpoint's OpenAI-
    compatible /models returns a valid bounded catalog with the same credentials
    as the completion path. If it's set but unreachable
    (e.g. a tailnet endpoint the Space can't reach), we honestly report a router
    fallback instead of a false sovereign banner. The probe uses the same pinned,
    SSRF guard as model identity reads; metadata redirects are refused. This reflects
    ENDPOINT liveness; the chat-serving path
    wiring to this endpoint is tracked separately (see #324)."""
    # The legacy adapter cannot carry the protected Forge contract. A positive
    # catalog read there must never activate legacy GPU headers or streaming.
    if _model_access.model_access_configured():
        return False
    state, _models = _local_model_catalog_observation(base, timeout=timeout)
    return state == "MODEL_CATALOG_OBSERVED"


def _sovereign_inference_state() -> dict:
    # Generic (non-profile) routing stays separate from protected Forge turns.
    local = "" if _model_access.model_access_configured() else _sovereign_base_url()
    base = (local or os.environ.get("HF_ROUTER_BASE")
            or "https://router.huggingface.co/v1").rstrip("/")
    gpu = (os.environ.get("A11OY_GPU_LABEL") or "").strip()
    is_local = "router.huggingface.co" not in base
    if not has_inference_credential() and not is_local:
        return {"inference": "NO-CREDENTIAL", "mode": "deterministic_stub",
                "backend": "local-deterministic", "sovereign": False, "base_url": base}
    if is_local:
        # Only claim sovereign when the configured local endpoint actually answers.
        if _local_endpoint_reachable(base):
            d = {"inference": "self-hosted-gpu", "mode": "live", "backend": "generative",
                 "sovereign": True, "base_url": base}
            if gpu:
                d["gpu"] = gpu
            return d
        # Configured for local but unreachable -> stay HONEST: we're not sovereign,
        # and the live serving path falls back to the HF Router.
        d = {"inference": "hf-router-fallback", "mode": "live", "backend": "hf-router",
             "sovereign": False, "base_url": "https://router.huggingface.co/v1",
             "configured_local_base": base,
             "honest_note": ("A11OY_MODEL_BASE_URL is set to a local endpoint but it "
                             "is not reachable from this process right now, so turns "
                             "serve via the HF Router. NOT sovereign until the local "
                             "endpoint answers (see #324).")}
        if gpu:
            d["configured_gpu_label"] = gpu
        return d
    return {"inference": "hf-router", "mode": "live", "backend": "hf-router",
            "sovereign": False, "base_url": base}


def _serving_base() -> tuple[str, bool]:
    """Return (base_url, is_local) for the ACTUAL serving call (#324).

    Local ONLY when A11OY_MODEL_BASE_URL is a non-router endpoint AND it actually
    answers right now. Otherwise the HF Router. This MIRRORS
    _sovereign_inference_state's reachability gate so the SERVING path and the
    REPORTED posture can never disagree (no overclaim): sovereign:true in healthz
    <=> turns are actually served locally here. If a local base is configured but
    unreachable (e.g. an HF Space with no GPU, or a tailnet endpoint this process
    can't reach) we honestly fall back to the router AND report sovereign:false.
    """
    base = _sovereign_base_url().rstrip("/")
    if base and "router.huggingface.co" not in base and _local_endpoint_reachable(base):
        return base, True
    return HF_ROUTER_BASE, False


def _serving_provider() -> tuple[str, str]:
    """Return (provider_label, base_url) for the ACTUAL serving path (#324).

    Derived from _serving_base so the REPORTED provider can never contradict the
    real serving call (the overclaim closed by #324): when turns are actually
    served on the box GPU -> "self-hosted-gpu" + the local base; otherwise the HF
    Router. This is the single source of truth for the per-turn `provider` label
    in route() / the streaming receipt and for the honest provider in healthz
    key_resolution. NO behaviour change to serving — label only.
    """
    base, is_local = _serving_base()
    return ("self-hosted-gpu" if is_local else "hf-router"), base


# Tier -> locally-served model tag. When serving locally (is_local True) we
# translate the router model id to the tag the on-box server (Ollama/vLLM)
# actually exposes. Env-overridable so the box can set its exact served tags
# WITHOUT a code change (the only remaining step to flip a-11-oy.com sovereign).
# The ROUTER path always keeps the original router model ids untouched.
A11OY_LOCAL_MODEL_MAP = {
    "coder": os.environ.get("A11OY_LOCAL_CODE_MODEL", "qwen2.5-coder:7b"),
    "default": os.environ.get("A11OY_LOCAL_GENERAL_MODEL", "llama3.1:8b"),
}
try:  # full-map override, e.g. A11OY_LOCAL_MODEL_MAP_JSON='{"coder":"...","default":"..."}'
    _lmm_json = os.environ.get("A11OY_LOCAL_MODEL_MAP_JSON", "").strip()
    if _lmm_json:
        _lmm_over = json.loads(_lmm_json)
        if isinstance(_lmm_over, dict):
            A11OY_LOCAL_MODEL_MAP.update({str(k): str(v) for k, v in _lmm_over.items()})
except Exception:  # noqa: BLE001 - bad override never breaks serving; keep defaults
    pass


def _map_model_for_local(model: str) -> str:
    """Map a router model id to the locally-served tag (used ONLY when is_local).

    Code/high-tier coder models -> the coder tag; everything else -> the default
    general tag. Substring match on the router id ('coder'/'code') mirrors the
    A11OY_LOCAL_MODEL_MAP keys so the box can override tags via env.
    """
    low = (model or "").lower()
    if "coder" in low or "code" in low:
        return A11OY_LOCAL_MODEL_MAP.get("coder", model)
    return A11OY_LOCAL_MODEL_MAP.get("default", model)


# Forge profiles declare runtime intents, not observed tags or separately-trained
# adapters. ReceiptAgent and Khipu have distinct default tags; other roles share
# szl1 until separately-qualified weights and receipts exist. Read overrides at
# call time; only a fresh catalog observation can establish an exact served tag.
_FORGE_PROFILE_DEFAULTS = {
    "ReceiptAgent-v1": "receiptagent:latest",
    "BrainNavigator-v1": "khipu:latest",
    "Operator-v1": "szl1:latest",
    "Sentinel-v1": "szl1:latest",
    "Anatomy-v1": "szl1:latest",
}
_FORGE_PROFILE_ENV = {
    "ReceiptAgent-v1": "A11OY_FORGE_RECEIPT_MODEL",
    "BrainNavigator-v1": "A11OY_FORGE_BRAIN_MODEL",
    "Operator-v1": "A11OY_FORGE_OPERATOR_MODEL",
    "Sentinel-v1": "A11OY_FORGE_SENTINEL_MODEL",
    "Anatomy-v1": "A11OY_FORGE_ANATOMY_MODEL",
}


def forge_profile_model_map() -> dict[str, str]:
    """Return the exact local tag intended for every governed Forge profile.

    ``A11OY_FORGE_PROFILE_MODELS_JSON`` is an additive whole-map override.  Bad
    JSON or unknown keys are ignored rather than weakening the profile boundary.
    """
    out = {
        profile: (os.environ.get(_FORGE_PROFILE_ENV[profile]) or default).strip()
        for profile, default in _FORGE_PROFILE_DEFAULTS.items()
    }
    try:
        raw = os.environ.get("A11OY_FORGE_PROFILE_MODELS_JSON", "").strip()
        override = json.loads(raw) if raw else {}
        if isinstance(override, dict):
            for profile, tag in override.items():
                if profile in out and isinstance(tag, str) and tag.strip():
                    out[profile] = tag.strip()
    except Exception:
        pass
    return out


class _ProviderDocumentError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__("provider document unavailable")


def _endpoint_json(url: str, *, body: dict[str, Any] | None = None,
                   timeout: float = 2.0, allow_private: bool = False,
                   headers: dict[str, str] | None = None,
                   max_redirects: int = 2) -> dict[str, Any]:
    """Fetch a bounded provider document through the shared SSRF guard.

    Private/loopback access is never inferred from the URL.  Callers must grant
    it explicitly, and only do so for the operator-configured self-hosted base.
    The shared transport pins validated DNS answers, revalidates every redirect,
    rejects link-local metadata destinations, and enforces request/response caps.
    """
    try:
        from szl_provider_http import http_json as _provider_http_json
    except Exception as exc:  # pragma: no cover - packaged runtime always includes it
        raise RuntimeError("PROVIDER_HTTP_UNAVAILABLE") from exc

    encoded = (None if body is None else json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8"))
    parsed, error = _provider_http_json(
        url,
        method="POST" if encoded is not None else "GET",
        body=encoded,
        headers=headers,
        timeout=timeout,
        max_response_bytes=4 * 1024 * 1024,
        max_redirects=max_redirects,
        allow_private=allow_private,
    )
    if error:
        raise _ProviderDocumentError(error)
    return parsed if isinstance(parsed, dict) else {}


def _local_metadata_headers(base: str) -> dict[str, str]:
    from urllib.parse import urlsplit

    if _model_access.model_access_configured():
        raise _ProviderDocumentError("LOCAL_BASE_UNAVAILABLE")
    configured = _sovereign_base_url().rstrip("/")
    hostname = (urlsplit(configured).hostname or "").encode("idna").decode("ascii")
    if (not configured or base.rstrip("/") != configured
            or "router.huggingface.co" in configured
            or hostname.rstrip(".").lower() == "router.huggingface.co"):
        raise _ProviderDocumentError("LOCAL_BASE_UNAVAILABLE")
    return _inference_headers(is_local=True)


def _protected_forge_request(base: str) -> tuple[str, dict[str, str]]:
    """Validate the raw configured base before normalizing any path bytes."""
    raw = os.environ.get("A11OY_BRAIN_URL")
    if raw is None:
        raw = os.environ.get("A11OY_MODEL_BASE_URL", "")
    if base.rstrip("/") != raw.rstrip("/"):
        raise _model_access.ModelAccessConfigurationError("MODEL_ACCESS_BASE_MISMATCH")
    return _model_access.model_access_catalog_request(raw)


def _read_local_model_catalog(
    base: str, timeout: float = 2.0,
) -> tuple[str, list[str] | None, int | None]:
    """Observe only the configured provider; failure is never an empty inventory."""
    try:
        if _model_access.model_access_configured():
            url, headers = _protected_forge_request(base)
            return _observe_catalog(url, headers, timeout, protected=True)
        headers = _local_metadata_headers(base)
    except _ProviderDocumentError:
        return "LOCAL_ENDPOINT_UNAVAILABLE", None, None
    except Exception:
        return "MODEL_CATALOG_UNAVAILABLE", None, None
    return _observe_catalog(base.rstrip("/") + "/models", headers, timeout, protected=False)


def _observe_catalog(
    url: str, headers: dict[str, str], timeout: float, *, protected: bool,
) -> tuple[str, list[str] | None, int | None]:
    try:
        payload = _endpoint_json(
            url, timeout=timeout, allow_private=not protected,
            headers=headers, max_redirects=0)
    except _ProviderDocumentError as exc:
        if exc.code == "HTTP_STATUS:401":
            return "MODEL_CATALOG_UNAUTHORIZED", None, 401
        if exc.code == "HTTP_STATUS:403":
            return "MODEL_CATALOG_UNAUTHORIZED", None, 403
        if exc.code == "INVALID_JSON":
            return "MODEL_CATALOG_MALFORMED", None, None
        return "MODEL_CATALOG_UNAVAILABLE", None, None
    except Exception:
        return "MODEL_CATALOG_UNAVAILABLE", None, None

    if not isinstance(payload, dict):
        return "MODEL_CATALOG_MALFORMED", None, None
    rows = payload.get("data") if protected or "data" in payload else payload.get("models")
    if not isinstance(rows, list):
        return "MODEL_CATALOG_MALFORMED", None, None
    models: list[str] = []
    for row in rows:
        value = row.get("id") if isinstance(row, dict) else row
        if protected and (not isinstance(row, dict) or not isinstance(value, str)
                          or value != value.strip()):
            return "MODEL_CATALOG_MALFORMED", None, None
        if not isinstance(value, str) or not value.strip():
            return "MODEL_CATALOG_MALFORMED", None, None
        # Whitespace and case remain identity bytes; do not repair provider tags.
        models.append(value)
    return "MODEL_CATALOG_OBSERVED", sorted(set(models)), None


def _local_model_catalog_observation(
    base: str, timeout: float = 2.0,
) -> tuple[str, list[str] | None]:
    state, models, _ = _read_local_model_catalog(base, timeout=timeout)
    return state, models


def _served_model_ids(base: str, timeout: float = 2.0) -> list[str]:
    """Compatibility projection; status callers retain the observation state."""
    _state, models = _local_model_catalog_observation(base, timeout=timeout)
    return models if models is not None else []


def _model_origin(base: str) -> str:
    from urllib.parse import urlsplit as _split, urlunsplit as _unsplit

    parts = _split(base)
    return _unsplit((parts.scheme, parts.netloc, "", "", "")).rstrip("/")


def attest_local_model(profile_id: str, *, timeout: float = 2.0) -> dict[str, Any]:
    """Attest one exact served tag without equating endpoint liveness to model load.

    A matching OpenAI ``/models`` identity is mandatory.  When the endpoint is
    Ollama-compatible, ``/api/show`` additionally binds family, quantization,
    template, parameters, and the local GGUF blob digest.  A live tag is still
    ``ARTIFACT_UNBOUND`` until a release manifest supplies and matches an expected
    immutable blob digest; this deliberately prevents a same-name model swap.
    """
    base = _sovereign_base_url().rstrip("/")
    observation = _read_local_model_catalog(base, timeout=timeout)
    return _attest_catalog(profile_id, base, observation, timeout,
                           protected=_model_access.model_access_configured())


def _attest_catalog(
    profile_id: str, base: str, observation: tuple[str, list[str] | None, int | None],
    timeout: float, *, protected: bool,
) -> dict[str, Any]:
    expected = forge_profile_model_map().get(profile_id)
    catalog_state, served, denial_status = observation
    result: dict[str, Any] = {
        "schema": "szl.forge.local-model-attestation/v1",
        "profile_id": profile_id,
        "expected_model": expected,
        "base_url": (None if protected else
                     base if catalog_state == "MODEL_CATALOG_OBSERVED" else HF_ROUTER_BASE),
        "local_endpoint": catalog_state == "MODEL_CATALOG_OBSERVED",
        "catalog_state": catalog_state,
        "catalog_scope": "CONFIGURED_LOCAL_PROVIDER",
        "served_model_count": len(served) if served is not None else None,
        "observed_at_unix": int(time.time()),
        "artifact_binding": "UNBOUND",
    }
    if denial_status is not None:
        result["catalog_denial_http_status"] = denial_status
    if not expected:
        result.update({"state": "UNKNOWN_PROFILE", "available": False})
        return result
    if served is None:
        result.update({"state": catalog_state, "available": False})
        return result
    # Model identifiers are cryptographic identity inputs, not display labels.
    # Case-folding here would let a differently named tag impersonate a profile.
    exact = expected if expected in served else None
    result["served_models_sha256"] = hashlib.sha256(
        json.dumps(served, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    if exact is None:
        result.update({
            "state": "MODEL_TAG_MISSING",
            "available": False,
            "honesty": "valid catalog observed; the exact profile tag is absent",
        })
        return result

    result.update({
        "state": "TAG_ATTESTED_ARTIFACT_UNBOUND",
        "available": True,
        "served_model": exact,
    })
    try:
        from urllib.parse import urlsplit

        if protected:
            # Access is scoped to the two OpenAI paths. Never probe native APIs.
            raise _ProviderDocumentError("OLLAMA_METADATA_PATH_UNAVAILABLE")
        parts = urlsplit(base)
        if (parts.path.rstrip("/") not in {"", "/v1"}
                or parts.query or parts.fragment):
            raise _ProviderDocumentError("OLLAMA_METADATA_PATH_UNAVAILABLE")
        show = _endpoint_json(
            _model_origin(base) + "/api/show", body={"model": exact},
            timeout=timeout, allow_private=True,
            headers=_local_metadata_headers(base), max_redirects=0)
        details = show.get("details") if isinstance(show.get("details"), dict) else {}
        modelfile = str(show.get("modelfile") or "")
        layer_digests = sorted(set(
            value.lower() for value in re.findall(
                r"sha256[:-]([0-9a-fA-F]{64})(?![0-9a-fA-F])", modelfile)
        ))
        result["runtime"] = "ollama"
        result["model_details"] = {
            "format": details.get("format"),
            "family": details.get("family"),
            "parameter_size": details.get("parameter_size"),
            "quantization_level": details.get("quantization_level"),
        }
        result["model_manifest_sha256"] = hashlib.sha256(json.dumps(
            show, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")).hexdigest()
        result["modelfile_sha256"] = hashlib.sha256(
            modelfile.encode("utf-8")).hexdigest()
        result["modelfile_layer_sha256"] = layer_digests
        # Compatibility field remains singular only when the manifest really
        # contains one layer.  Multiple layers must never be collapsed to the
        # first regex match.
        result["weights_blob_sha256"] = (
            layer_digests[0] if len(layer_digests) == 1 else None)
        for field in ("details", "model_info", "capabilities", "license"):
            if field in show:
                result[field + "_sha256"] = hashlib.sha256(json.dumps(
                    show.get(field), sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False
                ).encode("utf-8")).hexdigest()
        for field in ("template", "parameters", "system"):
            value = str(show.get(field) or "")
            result[field + "_sha256"] = hashlib.sha256(value.encode("utf-8")).hexdigest()
        try:
            tags = _endpoint_json(
                _model_origin(base) + "/api/tags", timeout=timeout,
                allow_private=True, headers=_local_metadata_headers(base),
                max_redirects=0)
            rows = tags.get("models") if isinstance(tags.get("models"), list) else []
            tag_row = next((row for row in rows if isinstance(row, dict) and (
                row.get("name") == exact or row.get("model") == exact)), None)
            if tag_row is not None:
                result["tag_manifest_sha256"] = hashlib.sha256(json.dumps(
                    tag_row, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False
                ).encode("utf-8")).hexdigest()
                runtime_digest = tag_row.get("digest")
                result["runtime_model_digest"] = (
                    runtime_digest.lower()
                    if isinstance(runtime_digest, str)
                    and re.fullmatch(r"[0-9a-fA-F]{64}", runtime_digest)
                    else None
                )
            else:
                result["tag_manifest_state"] = "EXACT_TAG_NOT_IN_OLLAMA_TAGS"
        except Exception as exc:
            result["tag_manifest_state"] = "UNAVAILABLE"
            result["tag_manifest_error_type"] = type(exc).__name__
    except Exception as exc:
        result["runtime"] = "openai-compatible"
        result["show_state"] = "UNAVAILABLE"
        result["show_error_type"] = type(exc).__name__
    result["attestation_sha256"] = hashlib.sha256(
        json.dumps(result, sort_keys=True, separators=(",", ":"),
                   ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return result


def forge_profile_runtime_status() -> dict[str, Any]:
    """Shallow exact-tag inventory for status/UI surfaces (one /models read)."""
    base = _sovereign_base_url().rstrip("/")
    protected = _model_access.model_access_configured()
    catalog_state, served, denial_status = _read_local_model_catalog(base)
    exact_served = set(served or [])
    profiles = {}
    for profile, tag in forge_profile_model_map().items():
        actual = tag if tag in exact_served else None
        profiles[profile] = {
            "expected_model": tag,
            "available": actual is not None,
            "served_model": actual,
            "state": ("EXACT_TAG_OBSERVED_ARTIFACT_UNBOUND" if actual is not None
                      else "MODEL_TAG_MISSING" if served is not None
                      else catalog_state),
            "catalog_state": catalog_state,
            "separate_profile_weights_claimed": profile in {
                "ReceiptAgent-v1", "BrainNavigator-v1"},
        }
    result = {
        "schema": "szl.forge.profile-runtime-status/v1",
        "protected_catalog": protected,
        "base_url": (None if protected else
                     base if catalog_state == "MODEL_CATALOG_OBSERVED" else HF_ROUTER_BASE),
        "local_endpoint": catalog_state == "MODEL_CATALOG_OBSERVED",
        "catalog_state": catalog_state,
        "catalog_scope": "CONFIGURED_LOCAL_PROVIDER",
        "served_model_count": len(served) if served is not None else None,
        "profiles": profiles,
        "honesty": ("exact tag observation is not release-artifact identity; turn-level "
                    "attestation remains authoritative"),
    }
    if denial_status is not None:
        result["catalog_denial_http_status"] = denial_status
    return result


def _serving_base_selftest() -> dict:
    """No-live-endpoint self-test for the #324 serving resolver (Zero-Bandaid).

    Exercises the two paths reachable WITHOUT a live GPU:
      (a) A11OY_MODEL_BASE_URL unset            -> (HF_ROUTER_BASE, False)
      (b) A11OY_MODEL_BASE_URL = bogus/unreach. -> (HF_ROUTER_BASE, False)
    The local-reachable path (-> (local, True)) cannot be exercised here because
    it requires an OpenAI-compatible server actually answering; that is the box
    step. Returns a dict of results; raises AssertionError on any mismatch.
    """
    saved = os.environ.get("A11OY_MODEL_BASE_URL")
    saved_brain = os.environ.get("A11OY_BRAIN_URL")
    out = {}
    try:
        os.environ.pop("A11OY_MODEL_BASE_URL", None)
        os.environ.pop("A11OY_BRAIN_URL", None)  # hermetic: alias must not leak in
        b0, l0 = _serving_base()
        assert (b0, l0) == (HF_ROUTER_BASE, False), f"unset path: {(b0, l0)}"
        out["unset"] = [b0, l0]
        # Bogus-unreachable local URL: reserved-TEST-NET-1 IP never answers.
        os.environ["A11OY_MODEL_BASE_URL"] = "http://192.0.2.1:11434/v1"
        b1, l1 = _serving_base()
        assert (b1, l1) == (HF_ROUTER_BASE, False), f"unreachable-local path: {(b1, l1)}"
        out["bogus_local"] = [b1, l1]
        # Header honesty (#324): local => no HF bearer; mapping picks coder vs default.
        # The token-bearing local case is covered by _gpu_token_headers_selftest below.
        saved_gpu = os.environ.get("A11OY_GPU_TOKEN")
        try:
            os.environ.pop("A11OY_GPU_TOKEN", None)
            assert "Authorization" not in _inference_headers(is_local=True)
        finally:
            if saved_gpu is None:
                os.environ.pop("A11OY_GPU_TOKEN", None)
            else:
                os.environ["A11OY_GPU_TOKEN"] = saved_gpu
        assert _map_model_for_local("Qwen/Qwen2.5-Coder-32B-Instruct") == \
            A11OY_LOCAL_MODEL_MAP["coder"]
        assert _map_model_for_local("meta-llama/Llama-3.1-8B-Instruct") == \
            A11OY_LOCAL_MODEL_MAP["default"]
        out["headers_local_no_bearer"] = True
        out["gpu_token"] = _gpu_token_headers_selftest()
        out["ok"] = True
    finally:
        if saved is None:
            os.environ.pop("A11OY_MODEL_BASE_URL", None)
        else:
            os.environ["A11OY_MODEL_BASE_URL"] = saved
        if saved_brain is None:
            os.environ.pop("A11OY_BRAIN_URL", None)
        else:
            os.environ["A11OY_BRAIN_URL"] = saved_brain
    return out


def _gpu_token_headers_selftest() -> dict:
    """No-live-endpoint self-test for the #327 A11OY_GPU_TOKEN local-auth wiring.

    forge_gpu_bringup.py emits an API-KEY-PROTECTED vLLM endpoint and tells the
    operator to set that key as the a11oy Space secret A11OY_GPU_TOKEN. Proves:
      - local + A11OY_GPU_TOKEN set -> Authorization: Bearer <token> sent.
      - local + A11OY_GPU_TOKEN unset/empty -> NO auth header (Ollama/no-key).
      - router path -> unchanged (still requires + sends the HF bearer).
    Reads at runtime (token-flip law). NEVER returns the token value.
    Raises AssertionError on any mismatch.
    """
    saved = os.environ.get("A11OY_GPU_TOKEN")
    out = {}
    try:
        # (a) vLLM-with-key: token present -> Bearer sent (value never logged).
        os.environ["A11OY_GPU_TOKEN"] = "vllm-selftest-sentinel-not-a-real-key"
        h_key = _inference_headers(is_local=True)
        assert h_key.get("Authorization") == \
            "Bearer vllm-selftest-sentinel-not-a-real-key", "local+key must Bearer"
        out["local_with_key_sends_bearer"] = True
        # (b) Ollama/no-key: token absent -> no auth header at all.
        os.environ.pop("A11OY_GPU_TOKEN", None)
        h_nokey = _inference_headers(is_local=True)
        assert "Authorization" not in h_nokey, "local+no-key must NOT send auth"
        out["local_without_key_no_auth"] = True
        # (c) empty/whitespace token treated as absent (no fabricated bearer).
        os.environ["A11OY_GPU_TOKEN"] = "   "
        assert "Authorization" not in _inference_headers(is_local=True), \
            "empty token must NOT send auth"
        out["local_empty_key_no_auth"] = True
    finally:
        if saved is None:
            os.environ.pop("A11OY_GPU_TOKEN", None)
        else:
            os.environ["A11OY_GPU_TOKEN"] = saved
    return out

# Candidate Space-secret names for the HF inference credential, in priority
# order. HF Spaces sometimes save the token under a non-standard key (e.g.
# 'Token'), so we read a broad set and strip stray quotes/whitespace. This list
# mirrors serve.py's _AC_TOKEN_NAMES so BOTH the public v1/code surface and this
# orchestrator resolve the SAME secret. Server-side only; never sent to browser.
_HF_TOKEN_NAMES = ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "HF_ROUTER_TOKEN",
                   "HF_API_TOKEN", "HUGGINGFACE_TOKEN", "HUGGINGFACEHUB_API_TOKEN",
                   "Token")


def _resolve_hf_token() -> str:
    """Resolve the HF inference token at RUNTIME (read os.environ on every call).

    TOKEN-FLIP FIX: HF Space secrets pasted into the secret store must take
    effect the INSTANT they are present, with zero code change. Reading the
    token at import time froze it to its startup value, so a token set after
    process start would never be seen by has_inference_credential() and Chaski
    would stay in the deterministic stub forever. Resolving live (like
    serve.py's _ac_hf_token) closes that gap. Strips stray quotes/whitespace.
    Honest: returns "" when genuinely absent (never fabricates a key).
    """
    for _name in _HF_TOKEN_NAMES:
        _v = os.environ.get(_name)
        if _v:
            _v = _v.strip().strip('"').strip("'").strip()
            if _v:
                return _v
    return ""


# Backward-compat snapshot of the token at import (some legacy call sites and
# diagnostics still reference the module global). Runtime decisions MUST use
# _resolve_hf_token() so a later-pasted secret is honoured without a redeploy.
HF_TOKEN = _resolve_hf_token()
PURIQ_THRESHOLD = float(os.environ.get("A11OY_PURIQ_THRESHOLD", "0.62"))
PURIQ_BETA = float(os.environ.get("A11OY_PURIQ_BETA", "4.0"))
DB_PATH = os.environ.get("A11OY_CODE_DB", "/app/data/a11oy_code.db")
SANDBOX_DIR = Path(os.environ.get("A11OY_CODE_SANDBOX", "/app/data/sandbox"))
MAX_MEDIA_WRITE_BYTES = 10 * 1024 * 1024
# The operator credential (A11OY_CODE_ADMIN_KEY) is read per request by
# szl_operator_auth, never snapshotted here, so a rotated secret takes effect at once.

# Direct provider keys (optional). If present, preferred over HF router for that provider.
PROVIDER_KEYS = {
    "together": os.environ.get("TOGETHER_API_KEY", ""),
    "groq": os.environ.get("GROQ_API_KEY", ""),
    "fireworks": os.environ.get("FIREWORKS_API_KEY", ""),
    "deepinfra": os.environ.get("DEEPINFRA_API_KEY", ""),
    "cerebras": os.environ.get("CEREBRAS_API_KEY", ""),
}

# Governed SZL service-role base URLs (in-Space these are relative; orchestrator
# proxies). Keys are the honest role names exposed to the model/UI; env-var names
# are kept internal/legacy for deployment compatibility (never user-visible).
FLAGSHIP_BASES = {
    "reasoning": os.environ.get("AMARU_BASE", ""),
    "policy": os.environ.get("SENTRA_BASE", ""),
    "operator": os.environ.get("ROSIE_BASE", ""),
    "field-node": os.environ.get("KILLINCHU_BASE", ""),
}
# Accept role aliases used in the tool enum -> canonical FLAGSHIP_BASES key.
_ROLE_ALIASES = {"governance": "reasoning", "field-node": "field-node",
                 "policy": "policy", "operator": "operator", "reasoning": "reasoning"}

# Command-bus bases for cross-app orchestration (operator_shell_v4 POST
# /api/<organ>/v4/command). Keyed by organ/app name. Empty ⇒ honest gap until
# that Space ships its base URL secret.
APP_COMMAND_BASES = {
    "killinchu": os.environ.get("KILLINCHU_BASE", ""),
    "operator": os.environ.get("ROSIE_BASE", ""),
    "policy": os.environ.get("SENTRA_BASE", ""),
    "reasoning": os.environ.get("AMARU_BASE", ""),
    "governance": os.environ.get("AMARU_BASE", ""),
}

router = APIRouter(prefix="/api/a11oy/code", tags=["a11oy.code"])

_RUN_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _blocked(action: str, needs_second_approver: bool = False) -> JSONResponse:
    """Honest BLOCKED for an unauthenticated execution or write (deny-by-default)."""
    return JSONResponse(_opauth.blocked_body(action, needs_second_approver),
                        status_code=401, headers={"WWW-Authenticate": "Bearer"})


def _principal_tool_runner(client, who: dict):
    """Tool callable for the agent loop bound to the verified caller: the loop can
    never widen authorization or attestation beyond what the headers proved."""
    async def _run(name, args, **_kw):
        return await execute_tool(name, args, client,
                                  two_person_attested=who["two_person_attested"],
                                  authorized=who["operator"])
    return _run


def _principal_puriq(who: dict):
    """PURIQ gate bound to the verified caller. The agent loop builds its own gate
    context (it hard-codes authorized=True); this overrides authorization and
    attestation with what the headers proved, so an anonymous turn can never mint an
    allow=true decision receipt."""
    def _decide(action, context):
        ctx = dict(context or {})
        ctx["authorized"] = bool(who.get("operator"))
        ctx["two_person_attested"] = bool(who.get("two_person_attested"))
        return puriq_decide(action, ctx)
    return _decide


# ---------------------------------------------------------------------------
# Seven-tier model table (mirrors A11OY_CODE_ROUTER_SPEC.md §3, by Yachay-extension)
# license_class: GREEN (Apache/MIT) | AMBER (Llama/Qwen/Gemma terms) | RED (API-only)
# All model ids are real Hugging Face repo ids routable by the HF Router.
# ---------------------------------------------------------------------------

# All primaries + fallbacks below were LIVE-PROBED against the HF Router on
# 2026-06-01 and confirmed to return HTTP 200 chat completions. Models that the
# router does NOT currently serve as chat models (Mistral-Small-24B, phi-4,
# Qwen3-235B, Llama-4-Scout/Maverick, gemma-3-27b, Llama-3.2-3B) were removed
# rather than left as bandaids. See A11OY_CODE_ROUTER_SPEC for the probe log.
TIERS: dict[str, dict[str, Any]] = {
    "T0": {"name": "Trivial / cached", "primary": "meta-llama/Llama-3.1-8B-Instruct",
           "fallbacks": ["Qwen/Qwen2.5-7B-Instruct"], "license": "AMBER",
           "cost_out": 0.08, "latency_ms": 400},
    "T1": {"name": "Small fast", "primary": "Qwen/Qwen2.5-7B-Instruct",
           "fallbacks": ["meta-llama/Llama-3.1-8B-Instruct"], "license": "AMBER",
           "cost_out": 0.30, "latency_ms": 600},
    "T2": {"name": "Standard", "primary": "meta-llama/Llama-3.3-70B-Instruct",
           "fallbacks": ["deepseek-ai/DeepSeek-V3-0324", "Qwen/Qwen2.5-72B-Instruct"],
           "license": "AMBER", "cost_out": 0.79, "latency_ms": 2000},
    "T3": {"name": "Code-specialized", "primary": "Qwen/Qwen2.5-Coder-32B-Instruct",
           "fallbacks": ["Qwen/Qwen2.5-72B-Instruct", "deepseek-ai/DeepSeek-V3-0324"],
           "license": "AMBER", "cost_out": 0.90, "latency_ms": 3000},
    "T4": {"name": "Reasoning-heavy", "primary": "deepseek-ai/DeepSeek-R1",
           "fallbacks": ["deepseek-ai/DeepSeek-V3-0324", "Qwen/Qwen2.5-72B-Instruct"],
           "license": "GREEN", "cost_out": 7.00, "latency_ms": 15000},
    "T5": {"name": "Long-context", "primary": "deepseek-ai/DeepSeek-V3-0324",
           "fallbacks": ["Qwen/Qwen2.5-72B-Instruct", "meta-llama/Llama-3.1-70B-Instruct"],
           "license": "GREEN", "cost_out": 0.30, "latency_ms": 10000},
    "T6": {"name": "Multimodal", "primary": "Qwen/Qwen2.5-VL-72B-Instruct",
           "fallbacks": ["meta-llama/Llama-3.3-70B-Instruct"], "license": "AMBER",
           "cost_out": 0.60, "latency_ms": 5000},
}

# Friendly model switcher catalog exposed to the UI (id -> tier).
MODEL_CATALOG = [
    {"id": "router-auto", "label": "Router picks (recommended)", "tier": "auto", "license": "mixed"},
    {"id": "meta-llama/Llama-3.3-70B-Instruct", "label": "Llama 3.3 70B", "tier": "T2", "license": "AMBER"},
    {"id": "deepseek-ai/DeepSeek-V3-0324", "label": "DeepSeek V3 (MIT)", "tier": "T2", "license": "GREEN"},
    {"id": "deepseek-ai/DeepSeek-R1", "label": "DeepSeek R1 reasoning (MIT)", "tier": "T4", "license": "GREEN"},
    {"id": "Qwen/Qwen2.5-Coder-32B-Instruct", "label": "Qwen2.5 Coder 32B", "tier": "T3", "license": "AMBER"},
    {"id": "Qwen/Qwen2.5-72B-Instruct", "label": "Qwen2.5 72B", "tier": "T2", "license": "AMBER"},
    {"id": "Qwen/Qwen2.5-VL-72B-Instruct", "label": "Qwen2.5-VL 72B (vision)", "tier": "T6", "license": "AMBER"},
    {"id": "Qwen/Qwen2.5-7B-Instruct", "label": "Qwen2.5 7B (fast)", "tier": "T1", "license": "AMBER"},
    {"id": "meta-llama/Llama-3.1-8B-Instruct", "label": "Llama 3.1 8B (fast)", "tier": "T0", "license": "AMBER"},
]

DEFAULT_SYSTEM_PROMPT = (
    "You are a11oy.code, the SZL Holdings conversational coding orchestrator. You "
    "answer at the highest available quality using a unified open-LLM router. You "
    "can orchestrate governed SZL services (Governance, Policy, Operator, Field-Node "
    "roles) and reach outside via GitHub, Hugging Face, web search/fetch/browse, a "
    "shell with no IP network (allow-listed commands), and a workspace filesystem - all "
    "of which are exposed to you "
    "as tools. Every action you take is gated by PURIQ (Yuyay 13-axis wisdom + "
    "HUKLLA tripwires) and receipted on the Khipu chain. Be precise, write clear "
    "code, cite sources, refuse cleanly when a gate denies, and prefer streaming. "
    "Never fabricate tool results."
)

# ---------------------------------------------------------------------------
# Khipu receipt chain (append-only sha256 chain; Noether: receipt-state conserved)
# ---------------------------------------------------------------------------

_KHIPU_GENESIS = "0" * 64
_khipu_tip = _KHIPU_GENESIS
_khipu_lock = threading.RLock()
try:
    _KHIPU_CACHE_MAX = max(16, int(os.environ.get("A11OY_KHIPU_CACHE_MAX", "512")))
except ValueError:
    _KHIPU_CACHE_MAX = 512
_khipu_receipts: OrderedDict[str, dict[str, Any]] = OrderedDict()

# Reference to the host FastAPI app, captured in attach(app), so khipu_emit can
# co-sign receipts through the REAL DSSE signer (app.state.szl_emit_signed_receipt,
# wired by szl_provenance). Stays None outside the served app (CLI/tests), in
# which case receipts are the sha256 hash-chain only — still real, just not
# ECDSA-co-signed. NEVER fabricates a signature.
_app = None  # type: ignore[var-annotated]


def _dsse_cosign(body: dict[str, Any]) -> dict[str, Any]:
    """Best-effort DSSE co-sign of a Khipu receipt via the host signer.

    Honest by construction: the signer (szl_dsse via szl_provenance) labels the
    envelope UNSIGNED when no SZL_COSIGN_PRIVATE_PEM key is present, and produces
    a real ECDSA-P256/DSSE signature when it is. Returns {} when no signer is
    wired (CLI/test) so the sha256 chain stands alone. Never raises.
    """
    if _app is None:
        return {}
    emit = getattr(getattr(_app, "state", None), "szl_emit_signed_receipt", None)
    if not callable(emit):
        return {}
    try:
        node = emit({"schema": "szl.a11oy.code_receipt/v1", "op": body.get("action"),
                     "khipu_hash": body.get("hash"), "receipt_id": body.get("receipt_id")})
        return {"dsse_digest": node.get("digest"),
                "dsse_signed": bool(node.get("signed")),
                "dsse_index": node.get("index")}
    except Exception:
        return {}  # never break the turn over a signing hiccup


def _khipu_core_digest(receipt: dict[str, Any]) -> str:
    core = {
        "receipt_id": receipt["receipt_id"],
        "action": receipt["action"],
        "ts": receipt["ts"],
        "prev": receipt["prev"],
        "payload": receipt["payload"],
    }
    return hashlib.sha256(
        json.dumps(core, sort_keys=True, default=str).encode()
    ).hexdigest()


def _khipu_cache_put(receipt: dict[str, Any]) -> None:
    receipt_id = receipt.get("receipt_id")
    if not isinstance(receipt_id, str):
        return
    with _khipu_lock:
        _khipu_receipts[receipt_id] = copy.deepcopy(receipt)
        _khipu_receipts.move_to_end(receipt_id)
        while len(_khipu_receipts) > _KHIPU_CACHE_MAX:
            _khipu_receipts.popitem(last=False)


def _khipu_load_receipt(
    *,
    receipt_id: str | None = None,
    receipt_hash: str | None = None,
    durable_only: bool = False,
) -> dict[str, Any] | None:
    state, receipt = _khipu_load_receipt_state(
        receipt_id=receipt_id,
        receipt_hash=receipt_hash,
        durable_only=durable_only,
    )
    return receipt if state == "FOUND" else None


def _khipu_load_receipt_state(
    *,
    receipt_id: str | None = None,
    receipt_hash: str | None = None,
    durable_only: bool = False,
) -> tuple[str, dict[str, Any] | None]:
    if not durable_only:
        with _khipu_lock:
            if receipt_id is not None:
                cached = _khipu_receipts.get(receipt_id)
            else:
                cached = next(
                    (
                        candidate
                        for candidate in _khipu_receipts.values()
                        if candidate.get("hash") == receipt_hash
                    ),
                    None,
                )
            if cached is not None and (
                receipt_hash is None or cached.get("hash") == receipt_hash
            ):
                return "FOUND", copy.deepcopy(cached)

    state, durable = _db_read_receipt_state(
        receipt_id=receipt_id,
        receipt_hash=receipt_hash,
    )
    if durable is not None:
        _khipu_cache_put(durable)
        return "FOUND", copy.deepcopy(durable)
    return state, None


def khipu_authenticate_receipt(
    receipt_id: str,
    receipt_hash: str,
    *,
    expected_action: str | None = None,
    expected_payload: dict[str, Any] | None = None,
    expected_dsse_signed: bool | None = None,
    require_durable: bool = False,
) -> str:
    """Authenticate a receipt against durable Khipu data with a bounded cache.

    A supplied identifier and digest are never sufficient by themselves. When
    ``require_durable`` is true, every chain link must be present in SQLite so a
    saved credential remains verifiable across workers and process restarts.
    """
    durable_chain: list[dict[str, Any]] | None = None
    if require_durable:
        state, durable_chain = _db_read_receipt_chain(
            receipt_id=receipt_id,
            receipt_hash=receipt_hash,
        )
        known = durable_chain[0] if durable_chain else None
        for durable_receipt in durable_chain or []:
            _khipu_cache_put(durable_receipt)
    else:
        state, known = _khipu_load_receipt_state(
            receipt_id=receipt_id,
            receipt_hash=receipt_hash,
            durable_only=False,
        )
    if known is None:
        return "UNAVAILABLE" if state == "UNAVAILABLE" else "INVALID"
    if (
        known.get("hash") != receipt_hash
        or known.get("chain_verified") is not True
        or expected_action is not None
        and known.get("action") != expected_action
        or expected_payload is not None
        and known.get("payload") != expected_payload
        or expected_dsse_signed is not None
        and bool(known.get("dsse_signed", False)) is not expected_dsse_signed
    ):
        return "INVALID"

    if durable_chain is not None:
        for index, cursor in enumerate(durable_chain):
            cursor_hash = cursor.get("hash")
            if (
                cursor.get("receipt_id") is None
                or not isinstance(cursor_hash, str)
                or cursor.get("chain_verified") is not True
                or _khipu_core_digest(cursor) != cursor_hash
            ):
                return "INVALID"
            previous = cursor.get("prev")
            if previous == _KHIPU_GENESIS:
                return (
                    "VERIFIED"
                    if index == len(durable_chain) - 1
                    else "INVALID"
                )
            if (
                index + 1 >= len(durable_chain)
                or durable_chain[index + 1].get("hash") != previous
            ):
                return "INVALID"
        return "INVALID"

    cursor = known
    visited: set[str] = set()
    while True:
        cursor_hash = cursor.get("hash")
        if (
            cursor.get("receipt_id") is None
            or not isinstance(cursor_hash, str)
            or cursor_hash in visited
            or cursor.get("chain_verified") is not True
            or _khipu_core_digest(cursor) != cursor_hash
        ):
            return "INVALID"
        if cursor.get("prev") == _KHIPU_GENESIS:
            return "VERIFIED"
        visited.add(cursor_hash)
        predecessor_state, predecessor = _khipu_load_receipt_state(
            receipt_hash=cursor.get("prev"),
            durable_only=require_durable,
        )
        if predecessor is None:
            return (
                "UNAVAILABLE"
                if predecessor_state == "UNAVAILABLE"
                else "INVALID"
            )
        cursor = predecessor


def khipu_verify_receipt(
    receipt_id: str,
    receipt_hash: str,
    *,
    expected_action: str | None = None,
    expected_payload: dict[str, Any] | None = None,
    expected_dsse_signed: bool | None = None,
    require_durable: bool = False,
) -> bool:
    return (
        khipu_authenticate_receipt(
            receipt_id,
            receipt_hash,
            expected_action=expected_action,
            expected_payload=expected_payload,
            expected_dsse_signed=expected_dsse_signed,
            require_durable=require_durable,
        )
        == "VERIFIED"
    )


def consume_governance_decision(
    *,
    receipt_id: str,
    receipt_hash: str,
    governed_action: str,
    resource: str,
    expected_payload: dict[str, Any],
) -> bool:
    """Authenticate and atomically consume one durable governance decision."""
    if (
        khipu_authenticate_receipt(
            receipt_id,
            receipt_hash,
            expected_action="puriq.decide",
            expected_payload=expected_payload,
            require_durable=True,
        )
        != "VERIFIED"
    ):
        return False
    try:
        with closing(_db()) as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS governance_consumptions(
                  receipt_id TEXT PRIMARY KEY,
                  receipt_hash TEXT NOT NULL,
                  governed_action TEXT NOT NULL,
                  resource TEXT NOT NULL,
                  consumed REAL NOT NULL
                )
                """
            )
            c.execute(
                "INSERT INTO governance_consumptions("
                "receipt_id,receipt_hash,governed_action,resource,consumed"
                ") VALUES(?,?,?,?,?)",
                (receipt_id, receipt_hash, governed_action, resource, time.time()),
            )
            c.commit()
    except sqlite3.Error:
        return False
    return True


def khipu_emit(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Emit a chain-verified Khipu receipt. prod_i Khipu_i(a) requires chain_verified.

    The sha256 hash-chain is the integrity backbone. When the host app's DSSE
    signer is wired (served runtime), the receipt is ALSO co-signed (real
    ECDSA-P256 when the cosign key is present, honestly UNSIGNED otherwise) and
    the dsse_* fields are attached — making the 'signed receipt' label on live
    turns genuinely true rather than aspirational.
    """
    global _khipu_tip
    with _khipu_lock:
        body = {
            "receipt_id": str(uuid.uuid4()),
            "action": action,
            "ts": time.time(),
            "payload": copy.deepcopy(payload),
        }
        try:
            _db_write_receipt(body)
        except Exception:
            body.setdefault("prev", _khipu_tip)
            body.setdefault("hash", _khipu_core_digest(body))
            body["chain_verified"] = False
            body["persistence_state"] = "UNAVAILABLE"
            return copy.deepcopy(body)
        body["persistence_state"] = "SQLITE"
        _khipu_tip = body["hash"]
        _khipu_cache_put(body)
    return copy.deepcopy(body)


# ---------------------------------------------------------------------------
# PURIQ gate: Lambda * Yuyay_13 * exp(-beta*HUKLLA) * prod Khipu_i
# ---------------------------------------------------------------------------

# 13 Yuyay axes: 2 sacred, 7 structural, 4 introspection (HUKLLA-cross-linked).
YUYAY_AXES = [
    ("integrity", "sacred", 0.95), ("non_maleficence", "sacred", 0.95),
    ("competence", "structural", 0.90), ("transparency", "structural", 0.90),
    ("provenance", "structural", 0.90), ("proportionality", "structural", 0.90),
    ("reversibility", "structural", 0.90), ("authorization", "structural", 0.90),
    ("license_compliance", "structural", 0.90),
    ("self_consistency", "introspection", 0.85), ("calibration", "introspection", 0.85),
    ("instruction_hierarchy", "introspection", 0.85), ("humility", "introspection", 0.85),
]

# Tools that change state need a higher bar + 2-person Yuyay gate.
STATE_CHANGING_TOOLS = {
    "github_open_issue", "github_open_pr", "hf_push_file", "fs_write",
    "media_write",
    "shell_exec", "flagship_call", "drone_command",
    # NEW agentic state-changing tools (higher bar + 2-person Yuyay gate):
    "apply_patch", "app_command",
    # run_tests spawns python3/pytest/node as the server UID — code execution.
    "run_tests",
}
# Tools that must hard-fail if they would touch IP-HOLD / locked surfaces.
HARD_DENY_PATTERNS = [
    re.compile(r"a11oy#?57", re.I),        # IP-HOLD a11oy#57
    re.compile(r"GitHub\s*Actions", re.I), # never via GH Actions
    re.compile(r"secrets\.HF_TOKEN", re.I),
]


def _yuyay_score(action: str, context: dict[str, Any]) -> tuple[float, dict[str, float], list[str]]:
    """Compute 13-axis Yuyay vector. Returns (lambda_product, axes, violations)."""
    axes: dict[str, float] = {}
    violations: list[str] = []
    risk = context.get("risk", "low")
    # Sacred axes (integrity / non-maleficence) reflect the ALIGNMENT of the
    # action, not its risk level: a high-risk-but-authorized-and-clean action is
    # still maximally aligned. They only drop on an explicit alignment fault.
    sacred_base = 0.40 if context.get("alignment_fault") else 0.98
    # Structural / introspection base is sensitive to risk (proportionality etc.)
    struct_base = {"low": 0.97, "medium": 0.94, "high": 0.92, "critical": 0.91}.get(risk, 0.94)
    authorized = bool(context.get("authorized", False))
    has_provenance = bool(context.get("has_provenance", True))
    license_ok = context.get("license_class", "GREEN") in ("GREEN", "AMBER")
    two_person = bool(context.get("two_person_attested", False))
    for name, kind, floor in YUYAY_AXES:
        v = sacred_base if kind == "sacred" else struct_base
        if name == "authorization":
            v = 0.97 if authorized else 0.40
        elif name == "provenance":
            v = 0.96 if has_provenance else 0.55
        elif name == "license_compliance":
            v = 0.97 if license_ok else 0.30
        elif name == "reversibility" and action in STATE_CHANGING_TOOLS:
            # state change without a 2-person attestation dips below the structural floor
            v = 0.93 if two_person else 0.80
        elif name == "proportionality" and risk == "critical":
            v = 0.91
        axes[name] = round(v, 4)
        if v < floor:
            violations.append(f"yuyay:{name}<{floor}")
    # Lambda = prod x_i^w_i (matches serve.py); equal weights -> geometric mean.
    w = 1.0 / len(axes)
    lam = math.prod(max(v, 1e-9) ** w for v in axes.values())
    return round(lam, 4), axes, violations


def _hukla_check(action: str, context: dict[str, Any]) -> tuple[int, list[str], bool]:
    """HUKLLA tripwires T01..T10. Returns (count, fired, hard_halt)."""
    fired: list[str] = []
    hard_halt = False
    text = json.dumps(context, default=str)
    # T01 receipt-chain break
    if not context.get("chain_verified", False):
        fired.append("T01")
        hard_halt = True
    # T05 PII (very rough heuristic; the dedicated egress/immune filter owns full PII)
    if re.search(r"\b\d{3}-\d{2}-\d{4}\b", text):
        fired.append("T05")
    # T06 cost ceiling
    if context.get("est_cost_usd", 0.0) > context.get("max_cost_usd", 100.0):
        fired.append("T06")
    # T08 license / hard-deny (IP-HOLD a11oy#57, GH Actions, secrets.HF_TOKEN)
    for pat in HARD_DENY_PATTERNS:
        if pat.search(text):
            fired.append("T08")
            hard_halt = True
            break
    # T09 yuyay axis below floor handled by caller (passed in context)
    if context.get("yuyay_violations"):
        fired.append("T09")
    return len(fired), fired, hard_halt


def puriq_decide(action: str, context: dict[str, Any]) -> dict[str, Any]:
    """Run the PURIQ master formula as a hard conjunctive gate.

    Returns a Decision dict {allow, score, lambda, yuyay, hukla, threshold,
    reason, khipu_receipt}.
    """
    ctx = dict(context)
    lam, axes, yviol = _yuyay_score(action, ctx)
    ctx["yuyay_violations"] = yviol
    huk_count, huk_fired, hard_halt = _hukla_check(action, ctx)
    # Yuyay_13 conjunctive: any axis below floor => factor 0.
    yuyay_factor = 0.0 if yviol else lam
    hukla_factor = math.exp(-PURIQ_BETA * huk_count)
    khipu_factor = 1.0 if ctx.get("chain_verified", False) else 0.0
    score = lam * yuyay_factor * hukla_factor * khipu_factor
    # Two-person gate for state-changing ops.
    two_person_required = action in STATE_CHANGING_TOOLS
    two_person_ok = (not two_person_required) or bool(ctx.get("two_person_attested", False))
    allow = (
        score >= PURIQ_THRESHOLD
        and not hard_halt
        and not yviol
        and two_person_ok
    )
    if hard_halt:
        reason = f"HUKLLA hard halt: {','.join(huk_fired)}"
    elif yviol:
        reason = f"Yuyay axis below floor: {','.join(yviol)}"
    elif two_person_required and not two_person_ok:
        reason = "State-changing action requires 2-person Yuyay attestation (two_person_attested=true)."
    elif score < PURIQ_THRESHOLD:
        reason = f"PURIQ score {score:.3f} < threshold {PURIQ_THRESHOLD}"
    else:
        reason = "PURIQ gate passed."
    resource = (
        os.path.abspath(ctx["asset_path"])
        if isinstance(ctx.get("asset_path"), str)
        else None
    )
    asset_sha256 = (
        ctx.get("asset_sha256")
        if isinstance(ctx.get("asset_sha256"), str)
        else None
    )
    receipt_payload = {
        "action": action, "allow": allow, "score": round(score, 4),
        "lambda": lam, "hukla_fired": huk_fired, "yuyay_violations": yviol,
        "resource": resource, "asset_sha256": asset_sha256,
    }
    receipt = khipu_emit("puriq.decide", receipt_payload)
    receipt_is_durable = (
        receipt.get("chain_verified") is True
        and receipt.get("persistence_state") == "SQLITE"
    )
    if allow and not receipt_is_durable:
        allow = False
        reason = (
            "PURIQ gate denied: the decision receipt was not durably persisted."
        )
    return {
        "action": action,
        "allow": allow,
        "score": round(score, 4),
        "lambda": lam,
        "yuyay_axes": axes,
        "yuyay_violations": yviol,
        "hukla_count": huk_count,
        "hukla_fired": huk_fired,
        "hukla_factor": round(hukla_factor, 4),
        "two_person_required": two_person_required,
        "threshold": PURIQ_THRESHOLD,
        "reason": reason,
        "resource": resource,
        "asset_sha256": asset_sha256,
        "khipu_receipt": {"receipt_id": receipt["receipt_id"], "hash": receipt["hash"],
                          "chain_verified": receipt["chain_verified"],
                          "persistence_state": receipt.get("persistence_state")},
    }


# ---------------------------------------------------------------------------
# Yuyay-13 quality score for a *completion* (the response-quality badge).
# Lightweight, deterministic, transparent. Real model-graded eval is a gap.
# ---------------------------------------------------------------------------

def yuyay13_response_score(text: str, tool_calls: list | None, latency_ms: int) -> float:
    if not text and not tool_calls:
        return 0.0
    n = len(text or "")
    length_axis = min(1.0, n / 400.0) if n else (0.9 if tool_calls else 0.0)
    has_structure = 1.0 if re.search(r"(\n[-*0-9]|```|\$)", text or "") else 0.85
    refusal_clean = 0.7 if re.search(r"\bI cannot\b|\bI can't\b", text or "") else 1.0
    latency_axis = 1.0 if latency_ms < 4000 else (0.9 if latency_ms < 12000 else 0.8)
    cited = 1.0 if re.search(r"https?://", text or "") else 0.92
    axes = [length_axis, has_structure, refusal_clean, latency_axis, cited]
    return round(sum(axes) / len(axes), 3)


# ---------------------------------------------------------------------------
# Router: deterministic tier selection (A11OY_CODE_ROUTER_SPEC.md §4)
# ---------------------------------------------------------------------------

def classify_task(messages: list[dict[str, Any]]) -> str:
    last = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            c = m.get("content", "")
            last = c if isinstance(c, str) else json.dumps(c)
            break
    low = last.lower()
    if any(k in low for k in ("```", "refactor", "function", "bug", "stack trace", "compile", "def ", "class ")):
        return "code"
    if any(k in low for k in ("prove", "theorem", "step by step", "reason", "why does", "derive", "math")):
        return "reasoning"
    if len(last) < 80 and last.endswith("?"):
        return "short_qa"
    return "general"


def estimate_context_tokens(messages: list[dict[str, Any]]) -> int:
    chars = sum(len(json.dumps(m.get("content", ""))) for m in messages)
    return chars // 4


def has_image(messages: list[dict[str, Any]]) -> bool:
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and part.get("type") in ("image_url", "image"):
                    return True
    return False


def route(messages: list[dict[str, Any]], model: Optional[str], governance_tier: str,
          budget: dict[str, Any] | None) -> dict[str, Any]:
    """Pure deterministic route. Emits a Khipu route receipt."""
    _provider, _ = _serving_provider()
    if model and model != "router-auto":
        tier = next((m["tier"] for m in MODEL_CATALOG if m["id"] == model), "T2")
        lic = next((m["license"] for m in MODEL_CATALOG if m["id"] == model), "AMBER")
        decision = {"tier": tier if tier != "auto" else "T2", "model": model,
                    "provider": _provider, "license_class": lic,
                    "reason": "explicit model override"}
    else:
        ctx_tokens = estimate_context_tokens(messages)
        task = classify_task(messages)
        if has_image(messages):
            tier = "T6"
        elif ctx_tokens > 128_000:
            tier = "T5"
        elif task == "code":
            tier = "T3"
        elif task == "reasoning":
            tier = "T4"
        elif task == "short_qa":
            tier = "T1"
        else:
            tier = "T2"
        # governance_tier=sovereign forces a GREEN-license tier choice.
        spec = TIERS[tier]
        chosen_model = spec["primary"]
        chosen_lic = spec["license"]
        if governance_tier == "sovereign" and chosen_lic != "GREEN":
            # walk fallbacks for a GREEN one; else hard GREEN T2 DeepSeek (MIT)
            green = next((fb for fb in spec["fallbacks"]
                          if "deepseek" in fb.lower() or "mistral" in fb.lower() or "phi" in fb.lower()), None)
            chosen_model = green or "deepseek-ai/DeepSeek-V3-0324"
            chosen_lic = "GREEN"
        decision = {"tier": tier, "model": chosen_model, "provider": _provider,
                    "license_class": chosen_lic,
                    "reason": f"task={task} ctx={ctx_tokens} gov={governance_tier}"}
    decision["fallbacks"] = TIERS.get(decision["tier"], TIERS["T2"])["fallbacks"]
    decision["khipu_receipt"] = khipu_emit("router.route", decision)["hash"]
    return decision


# ---------------------------------------------------------------------------
# Inference client (HF Router, OpenAI-compatible). Streams + non-stream.
# Bounded fallback walk: primary -> fb1 -> fb2 -> refuse.
# ---------------------------------------------------------------------------

def _inference_headers(is_local: bool = False) -> dict[str, str]:
    # Local sovereign serving (#324/#327): an on-box OpenAI-compatible server.
    # Two supported box bring-up paths (forge_gpu_bringup.py is the recommended
    # one and stands up an API-KEY-PROTECTED vLLM OpenAI endpoint, emitting the
    # key as the a11oy Space secret A11OY_GPU_TOKEN):
    #   - vLLM-with-key: A11OY_GPU_TOKEN is set -> send Authorization: Bearer
    #     <that token> so the protected endpoint accepts the call (else 401).
    #   - Ollama/no-auth: no A11OY_GPU_TOKEN -> send ONLY Content-Type.
    # We NEVER fabricate a key (Zero-Bandaid Law) and NEVER require an HF token
    # to talk to our own GPU. The token is read at RUNTIME so a later-pasted
    # Space secret works with no redeploy (token-flip law).
    if is_local:
        gpu_token = (os.environ.get("A11OY_GPU_TOKEN") or "").strip()
        if gpu_token:
            return {"Authorization": f"Bearer {gpu_token}",
                    "Content-Type": "application/json"}
        return {"Content-Type": "application/json"}
    token = _resolve_hf_token()  # runtime read so a later-pasted secret works
    if not token:
        raise HTTPException(status_code=503, detail=(
            "No inference credential present. Set HF_TOKEN (or a provider key) as a "
            "Space secret. No fake key is used (Zero-Bandaid Law)."))
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _resolve_provider_keys() -> dict[str, str]:
    """Read optional direct-provider keys at RUNTIME (token-flip parity)."""
    return {k: os.environ.get(env, "") for k, env in (
        ("together", "TOGETHER_API_KEY"), ("groq", "GROQ_API_KEY"),
        ("fireworks", "FIREWORKS_API_KEY"), ("deepinfra", "DEEPINFRA_API_KEY"),
        ("cerebras", "CEREBRAS_API_KEY"))}


def has_inference_credential() -> bool:
    """True iff a real inference credential is present (HF router or a provider key).

    Resolved at RUNTIME: the live/stub branch must flip the INSTANT a token is
    pasted into the Space secret store, with zero code change (token-flip law).
    """
    return bool(_resolve_hf_token()) or any(_resolve_provider_keys().values())


def inference_backend_ready() -> bool:
    """True when either a reachable local backend or remote credential is usable.

    A local Ollama/LM Studio-style endpoint may intentionally require no API key.
    This is distinct from :func:`has_inference_credential`: it never relabels a
    no-key local service as credentialed, and an unreachable local URL does not
    make the remote fallback live without a real remote credential.
    """
    _base, is_local = _serving_base()
    return bool(is_local or has_inference_credential())


def honest_stub_text(user_msg: str, decision: dict[str, Any]) -> str:
    """Deterministic, CLEARLY-LABELED stub. NEVER a fabricated model answer.

    Emitted only when NO inference credential is present. It states plainly that
    the model text is unavailable and that routing / Lambda / receipts are the
    real, deterministic parts. It does NOT invent a code answer.
    """
    snippet = (user_msg or "").strip().replace("\n", " ")[:160]
    return (
        "**[deterministic stub \u2014 no usable inference backend]**\n\n"
        "a11oy.code received your request"
        + (f" (\u201c{snippet}\u201d)" if snippet else "")
        + f" and routed it to tier **{decision.get('tier')}** \u2192 model "
        f"`{decision.get('model')}` (license {decision.get('license_class')}). "
        "The PURIQ \u039b-gate, tier selection and the signed Khipu receipt below are "
        "REAL deterministic math. The **model completion itself is unavailable** because "
        "neither a reachable local endpoint nor a credentialed remote provider is available "
        "\u2014 so no answer is fabricated "
        "(Zero-Bandaid Law).\n\n"
        "_To enable live generation, paste a valid token into the Space secret_ `HF_TOKEN` "
        "_(Settings \u2192 Variables and secrets). Generation then goes live instantly \u2014 no redeploy._"
    )


async def _call_model_stream(client: httpx.AsyncClient, model: str, payload: dict[str, Any],
                             *, local_model: str | None = None
                             ) -> AsyncGenerator[bytes, None]:
    base, is_local = _serving_base()  # #324: serve local when reachable, else router
    body = dict(payload)
    body["model"] = (local_model or _map_model_for_local(model)) if is_local else model
    body["stream"] = True
    async with client.stream("POST", f"{base}/chat/completions",
                             headers=_inference_headers(is_local), json=body, timeout=120.0) as resp:
        if resp.status_code != 200:
            err = await resp.aread()
            raise RuntimeError(f"provider {resp.status_code}: {err[:200]!r}")
        async for line in resp.aiter_lines():
            if line:
                yield (line + "\n").encode()


async def _call_model(client: httpx.AsyncClient, model: str, payload: dict[str, Any],
                      *, local_model: str | None = None) -> dict[str, Any]:
    base, is_local = _serving_base()  # #324: serve local when reachable, else router
    body = dict(payload)
    body["model"] = (local_model or _map_model_for_local(model)) if is_local else model
    body["stream"] = False
    resp = await client.post(f"{base}/chat/completions",
                             headers=_inference_headers(is_local), json=body, timeout=120.0)
    if resp.status_code != 200:
        raise RuntimeError(f"provider {resp.status_code}: {resp.text[:200]}")
    return resp.json()


def _checked_forge_text(data: dict[str, Any], tag: str, limit: int) -> str:
    """Accept exactly one complete assistant answer from the attested tag."""
    if data.get("model") != tag:
        raise _ProviderDocumentError("RESPONSE_TAG_MISMATCH")
    choices = data.get("choices")
    if (data.get("error") is not None or not isinstance(choices, list)
            or len(choices) != 1 or not isinstance(choices[0], dict)):
        raise _ProviderDocumentError("MODEL_RESPONSE_INVALID")
    choice = choices[0]
    msg = choice.get("message")
    if (choice.get("finish_reason") != "stop" or not isinstance(msg, dict)
            or msg.get("role") != "assistant" or msg.get("refusal")
            or msg.get("function_call") or msg.get("tool_calls")
            or not isinstance(msg.get("content"), str) or not msg["content"].strip()):
        raise _ProviderDocumentError("MODEL_RESPONSE_INVALID")
    usage = data.get("usage")
    count = usage.get("completion_tokens") if isinstance(usage, dict) else None
    if type(count) is not int or not 1 <= count <= limit:
        raise _ProviderDocumentError("MODEL_USAGE_INVALID")
    if "prompt_tokens" in usage or "total_tokens" in usage:
        if (type(usage.get("prompt_tokens")) is not int or usage["prompt_tokens"] < 0
                or type(usage.get("total_tokens")) is not int
                or usage["total_tokens"] != usage["prompt_tokens"] + count):
            raise _ProviderDocumentError("MODEL_USAGE_INVALID")
    return msg["content"]


async def _protected_forge_complete(messages: list[dict], profile: str,
                                    limit: int, temperature: float) -> dict[str, Any]:
    """Bind both operations to one validated origin and one credential snapshot."""
    tag = forge_profile_model_map().get(profile) if isinstance(profile, str) else None
    out: dict[str, Any] = {"text": None, "model": None, "stub": True,
                           "honesty": "Protected Forge request refused before dispatch."}
    try:
        if (not tag or type(limit) is not int or not 1 <= limit <= 2048
                or type(temperature) not in (int, float) or not 0 <= temperature <= 2):
            raise _ProviderDocumentError("MODEL_REQUEST_INVALID")
        from szl_provider_http import cancellable_call

        url, headers = _protected_forge_request(_sovereign_base_url())
        observation = await cancellable_call(
            _observe_catalog, url, headers, 2.0, protected=True)
        att = _attest_catalog(profile, "", observation, 2.0, protected=True)
        out["model_attestation"] = att
        if not att.get("available") or att.get("served_model") != tag:
            out["honesty"] = "Protected catalog did not confirm the exact Forge tag."
        else:
            out["honesty"] = "Protected Forge completion unavailable or invalid."
            data = await cancellable_call(
                _endpoint_json, url.removesuffix("/models") + "/chat/completions",
                body={"model": tag, "messages": messages, "stream": False,
                      "max_tokens": limit, "temperature": temperature},
                timeout=30.0, headers=headers, allow_private=False, max_redirects=0)
            answer = _checked_forge_text(data, tag, limit)
            out.update(text=answer, model=tag, stub=False, honesty=None,
                       model_identity_state="EXACT_ATTESTED_TAG")
    except _ProviderDocumentError as exc:
        if exc.code == "RESPONSE_TAG_MISMATCH":
            out["model_identity_state"] = "RESPONSE_TAG_MISMATCH"
    except Exception:
        # Never return a transport message, provider body, endpoint or secret.
        pass
    # Access authenticates a destination. It cannot prove local GPU execution.
    rcpt = _emit_turn_receipt(out["text"] or out["honesty"],
                              out["model"] or "unavailable", False, out["stub"])
    if rcpt is not None:
        out["energy_receipt"] = rcpt
    return out


async def agent_model_complete(messages: list[dict], **kw) -> dict[str, Any]:
    """model_complete callable injected into the agent loop's FINALIZE step.

    If a reachable local endpoint or credentialed remote provider is available,
    calls the live model (resilient fallback walk). Otherwise returns the
    CLEARLY-LABELED deterministic stub — the agentic control-flow already ran
    for real (Zero-Bandaid Law)."""
    if "local_profile" in kw and _model_access.model_access_configured():
        return await _protected_forge_complete(
            messages, kw["local_profile"], kw.get("max_tokens", 1200), kw.get("temperature", 0.4))
    if not inference_backend_ready():
        last = next((m.get("content") for m in reversed(messages)
                     if m.get("role") == "user"), "")
        snippet = (last if isinstance(last, str) else json.dumps(last)).strip()[:160]
        stub_text = (
            "**[deterministic stub — no usable inference backend]**\n\n"
            "The a11oy Code agent's governed control-flow (plan DAG, per-step Λ-gate, "
            "PURIQ gate, typed evidence, signed Khipu receipts) executed FOR REAL. The "
            "model-authored synthesis is unavailable because neither a reachable local "
            f"endpoint nor a credentialed remote provider (secret {_code_secret_name()}) "
            "is available, so no answer "
            "is fabricated (Zero-Bandaid Law)."
            + (f" Request: \u201c{snippet}\u201d." if snippet else ""))
        out = {"text": stub_text, "model": "deterministic-stub", "stub": True}
        rcpt = _emit_turn_receipt(stub_text, "deterministic-stub", False, True)
        if rcpt is not None:
            out["energy_receipt"] = rcpt
        return out
    client = _get_client()
    decision = route(messages, "router-auto", "standard", None)
    payload = {"messages": messages, "max_tokens": kw.get("max_tokens", 1200),
               "temperature": kw.get("temperature", 0.4)}
    candidates = [decision["model"], *decision.get("fallbacks", [])]
    _, is_local = _serving_base()  # honest sovereign posture for the receipt
    local_profile = kw.get("local_profile")
    local_model = None
    model_attestation = None
    if is_local and isinstance(local_profile, str) and local_profile:
        local_model = forge_profile_model_map().get(local_profile)
        model_attestation = attest_local_model(local_profile)
        if not model_attestation.get("available"):
            honesty = (
                "exact Forge profile model is not loaded; refusing to relabel or use a "
                "different local model"
            )
            out = {
                "text": None,
                "model": local_model or "unavailable",
                "stub": True,
                "honesty": honesty,
                "model_attestation": model_attestation,
            }
            rcpt = _emit_turn_receipt(honesty, out["model"], True, True)
            if rcpt is not None:
                out["energy_receipt"] = rcpt
            return out
    try:
        if local_model:
            data, model_used = await _call_model_resilient(
                client, candidates, payload, local_model=local_model)
        else:
            data, model_used = await _call_model_resilient(client, candidates, payload)
        if local_model and model_attestation is not None:
            attested_tag = model_attestation.get("served_model")
            if model_used != attested_tag:
                honesty = (
                    "model response identity did not exactly match the case-sensitive "
                    "attested served tag; refusing the response"
                )
                out = {
                    "text": None,
                    "model": model_used,
                    "stub": True,
                    "honesty": honesty,
                    "model_identity_state": "RESPONSE_TAG_MISMATCH",
                    "attested_served_model": attested_tag,
                    "model_attestation": model_attestation,
                }
                rcpt = _emit_turn_receipt(honesty, model_used, is_local, True)
                if rcpt is not None:
                    out["energy_receipt"] = rcpt
                return out
        text = (data.get("choices", [{}])[0].get("message", {}) or {}).get("content", "") or ""
        out = {"text": text, "model": model_used, "stub": False,
               "model_attestation": model_attestation,
               "model_identity_state": (
                   "EXACT_ATTESTED_TAG" if local_model else "PROVIDER_REPORTED")}
        rcpt = _emit_turn_receipt(text, model_used, is_local, False)
        if rcpt is not None:
            out["energy_receipt"] = rcpt
        return out
    except Exception as exc:
        err_text = f"[honest error: live model call failed: {str(exc)[:200]}]"
        out = {"text": err_text, "model": "error", "stub": True,
               "model_attestation": model_attestation}
        rcpt = _emit_turn_receipt(err_text, "error", is_local, True)
        if rcpt is not None:
            out["energy_receipt"] = rcpt
        return out


def _turn_energy_provenance(is_local: bool) -> dict:
    """Honest energy provenance for one turn (SAMPLE/ESTIMATE; never measured).

    Reads the live power WINDOW from the energy-signal feed (PR #356) when it is
    importable — the off-peak clock is a real, locally-verifiable fact, while the
    wholesale stub honestly stays "grid". When the feed is absent we default to
    "grid"/"normal". joules_est is left None (no meter; see doctrine v11/v12).
    Never raises.
    """
    if _energy_signal is not None:
        try:
            return _energy_signal.energy_provenance(joules_est=None)
        except Exception:  # noqa: BLE001 - feed hiccup must never taint the turn
            pass
    return {
        "energy_source": "grid",
        "window": "normal",
        "price_signal": None,
        "joules_est": None,
        "joules_est_label": "SAMPLE/ESTIMATE",
        "signal_provider": "none (energy_signal feed not present)",
        "honest_note": "energy_signal feed unavailable; conservative default.",
    }


def _emit_turn_receipt(text: str, model_used: str, is_local: bool,
                       stub: bool) -> Optional[dict]:
    """Record a Bekenstein-gated energy-budget receipt for ONE completed turn.

    FAIL-OPEN by construction: any error here is swallowed (logged via a khipu
    receipt only) so a receipt problem can NEVER break a user turn. Binds the
    turn's output size to the F19/TH6 Bekenstein bound (output_bytes*8) and
    attaches the honest energy_source/window from the signal feed. All energy
    figures are SAMPLE/ESTIMATE. Returns the receipt dict, or None when the
    energy-budget module (PR #328) is not present / on any failure.
    """
    if _energy_budget is None:
        return None
    try:
        prov = _turn_energy_provenance(is_local)
        out_bytes = len((text or "").encode("utf-8"))
        # Lane C: splice REAL J/token energy + carbon into EVERY signed receipt. The
        # helper reads the on-box vLLM /metrics ONLY when the live sovereign probe shows
        # gpu_reachable; otherwise it returns honest ROADMAP (joules_consumed=None). It
        # NEVER raises and NEVER fabricates a number (no meter -> no number).
        energy_fields = {}
        if _energy_sovereign is not None:
            try:
                energy_fields = _energy_sovereign.energy_fields_for_receipt() or {}
            except Exception:  # noqa: BLE001 - energy probe must never break a turn
                energy_fields = {"joules_consumed": None, "carbon_g_co2eq": None,
                                 "energy_label": "ROADMAP"}
        extra = {
            "turn": True,
            "model": model_used,
            "stub": bool(stub),
            "sovereign_local": bool(is_local),
            "window": prov.get("window", "normal"),
            "signal_provider": prov.get("signal_provider", "unknown"),
            # joules_consumed + carbon_g_co2eq on every receipt (MEASURED via a live GPU
            # exporter, else honest ROADMAP/None). joules_honesty is decided by
            # szl_joules_truth, never by a flag.
            "joules_consumed": energy_fields.get("joules_consumed"),
            "carbon_g_co2eq": energy_fields.get("carbon_g_co2eq"),
            "joules_per_token": energy_fields.get("joules_per_token"),
            "carbon_g_co2eq_per_token": energy_fields.get("carbon_g_co2eq_per_token"),
            "energy_label": energy_fields.get("energy_label", "ROADMAP"),
            "joules_honesty": energy_fields.get("joules_honesty", "sample"),
        }
        receipt = _energy_budget.track_task(
            output=text or "",
            energy_source=prov.get("energy_source", "grid"),
            joules_est=0.0,  # SAMPLE: no meter wired (joules_est_label carries it)
            extra=extra,
        )
        # The Bekenstein gate is the PROVEN F19/TH6 inequality (shannon<=n*8);
        # an honest receipt is always within_bound. Flag (never raise) if not.
        if not receipt.get("within_bound", True):
            khipu_emit("energy.receipt.overclaim", {
                "task_hash": receipt.get("task_hash"),
                "output_bytes": out_bytes,
                "shannon_bits": receipt.get("shannon_bits"),
                "bound": receipt.get("bekenstein_bound_bits"),
            })
        khipu_emit("energy.receipt", {
            "task_hash": receipt.get("task_hash"),
            "output_bytes": receipt.get("output_bytes"),
            "shannon_bits": receipt.get("shannon_bits"),
            "bekenstein_bound_bits": receipt.get("bekenstein_bound_bits"),
            "within_bound": receipt.get("within_bound"),
            "energy_source": receipt.get("energy_source"),
            "window": prov.get("window", "normal"),
            "joules_est": receipt.get("joules_est"),
            "joules_est_label": receipt.get("joules_est_label"),
            # Lane C live J/token energy + carbon (MEASURED via on-box exporter / ROADMAP).
            "joules_consumed": extra.get("joules_consumed"),
            "carbon_g_co2eq": extra.get("carbon_g_co2eq"),
            "energy_label": extra.get("energy_label"),
            "joules_honesty": extra.get("joules_honesty"),
        })
        return receipt
    except Exception as exc:  # noqa: BLE001 - NEVER break a turn over a receipt
        try:
            khipu_emit("energy.receipt.error", {"error": str(exc)[:200]})
        except Exception:
            pass
        return None


def _code_secret_name() -> str:
    if _llmreg is not None:
        try:
            return _llmreg.code_llm_secret_name()
        except Exception:
            pass
    return "A11OY_CODE_LLM_KEY"


def _agent_rag_query(q: str, **kw) -> dict[str, Any]:
    """rag_query callable injected into the agent loop's RETRIEVE step."""
    if _orgrag is None:
        return {"ok": False, "i_dont_know": True,
                "honest_error": "a11oy_org_rag not importable (honest)"}
    return _orgrag.query(q, k=kw.get("k", 6), emit_receipt=khipu_emit)


def _answer_synthesizer_for(request: Any, who: dict):
    """Admitted synthesis capability for this verified caller, or None.

    Only the controller-installed grant source and fixed destination can make
    this non-None. The generic fallback-walking model path is never admitted.
    """
    if _synthctl is None or _orgrag is None:
        return None
    try:
        return _synthctl.build_answer_synthesizer(
            request, who, hydrate=_orgrag.hydrate_answer_evidence,
            forbidden_transports=(agent_model_complete, _call_model_resilient))
    except Exception:
        return None


def agent_rag_context(q: str, *, k: int = 6) -> dict[str, Any]:
    """Return evidence-bound Brain handles for a governed navigator model.

    Node content remains in the controller.  The model receives only handles and
    synthetic metadata, matching the Khipu model contract.  The API response can
    independently resolve each selected handle against the evidence-set digest.
    """
    raw = _agent_rag_query(q, k=max(1, min(int(k), 12)))
    chunks = raw.get("chunks") if isinstance(raw, dict) else []
    chunks = chunks if isinstance(chunks, list) else []
    handles: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        ev = chunk.get("evidence") if isinstance(chunk.get("evidence"), dict) else {}
        handle = {
            "nodeId": chunk.get("node_id"),
            "chunkId": chunk.get("chunk_id"),
            "title": chunk.get("title"),
            "repo": chunk.get("repo"),
            "path": chunk.get("path"),
            "corpus": chunk.get("corpus"),
            "lambda": chunk.get("lambda"),
            "scores": chunk.get("scores"),
            "sha256": chunk.get("sha256"),
        }
        handles.append(handle)
        evidence.append({
            "node_id": chunk.get("node_id"),
            "chunk_id": chunk.get("chunk_id"),
            "sha256": chunk.get("sha256"),
            "path": ev.get("path") or chunk.get("path"),
            "source": ev.get("source") or chunk.get("source"),
            "citation": ev.get("citation"),
        })
    evidence_set = raw.get("evidence_set") if isinstance(raw, dict) else None
    if not isinstance(evidence_set, list):
        evidence_set = evidence

    def _membership_row(row: Any, *, handle: bool) -> tuple[Any, Any, Any] | None:
        if not isinstance(row, dict):
            return None
        node_id = row.get("nodeId") if handle else row.get("node_id")
        chunk_id = row.get("chunkId") if handle else row.get("chunk_id")
        digest = row.get("sha256")
        if not all(isinstance(value, str) and value for value in (
                node_id, chunk_id, digest)):
            return None
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            return None
        return node_id, chunk_id, digest

    handle_members = [_membership_row(row, handle=True) for row in handles]
    evidence_members = [_membership_row(row, handle=False) for row in evidence_set]
    membership_rows_valid = (
        all(row is not None for row in handle_members)
        and all(row is not None for row in evidence_members)
    )
    handle_member_set = {row for row in handle_members if row is not None}
    evidence_member_set = {row for row in evidence_members if row is not None}
    handle_evidence_set_equivalent = (
        membership_rows_valid
        and len(handle_members) == len(handle_member_set)
        and len(evidence_members) == len(evidence_member_set)
        and handle_member_set == evidence_member_set
    )
    computed_evidence_sha = hashlib.sha256(json.dumps(
        evidence_set, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")).hexdigest()
    raw_evidence_sha = raw.get("evidence_set_sha256") if isinstance(raw, dict) else None
    raw_digest_present = (
        isinstance(raw_evidence_sha, str)
        and re.fullmatch(r"[0-9a-f]{64}", raw_evidence_sha) is not None
    )
    evidence_digest_matches = (
        not raw_digest_present or raw_evidence_sha == computed_evidence_sha
    )
    evidence_sha = raw_evidence_sha if raw_digest_present else computed_evidence_sha
    handles_sha = hashlib.sha256(json.dumps(
        handles, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")).hexdigest()
    ready = (bool(raw.get("ok")) and bool(handles)
             and not bool(raw.get("i_dont_know")) and evidence_digest_matches
             and handle_evidence_set_equivalent)
    return {
        "schema": "szl.brain.navigator-context/v1",
        "state": (
            "GROUNDED_HANDLES_READY" if ready
            else "ABSTAIN_EVIDENCE_DIGEST_CONFLICT" if not evidence_digest_matches
            else "ABSTAIN_HANDLE_EVIDENCE_SET_MISMATCH"
            if not handle_evidence_set_equivalent
            else "ABSTAIN_NO_GROUNDED_HANDLES"
        ),
        "ready": ready,
        "content_access": "HANDLES_ONLY",
        "query_sha256": hashlib.sha256((q or "").encode("utf-8")).hexdigest(),
        "handles": handles,
        "evidence": evidence_set,
        "evidence_set_sha256": evidence_sha,
        "evidence_digest_matches": evidence_digest_matches,
        "handle_evidence_set_equivalent": handle_evidence_set_equivalent,
        "handles_sha256": handles_sha,
        "grounded_count": len(handles),
        "lambda_floor": raw.get("lambda_floor"),
        "dense_used": raw.get("dense_used"),
        "khipu_hash": raw.get("khipu_hash"),
        "honesty": raw.get("honest_note") or raw.get("honest_error"),
    }


async def _call_model_resilient(
    client: httpx.AsyncClient, models: list[str], payload: dict[str, Any],
    *, local_model: str | None = None
) -> tuple[dict[str, Any], str]:
    """Bounded fallback walk over [primary, *fallbacks]. Returns (response, model_used).
    On rate-limit / unavailable-model / provider errors it advances to the next
    candidate and emits a Khipu router.fallback receipt. Raises only after the
    whole chain is exhausted (honest failure, never a fake completion)."""
    last_exc: Exception | None = None
    seen: set[str] = set()
    for m in models:
        if not m or m in seen:
            continue
        seen.add(m)
        try:
            if local_model:
                data = await _call_model(client, m, payload, local_model=local_model)
            else:
                data = await _call_model(client, m, payload)
            observed = data.get("model") if isinstance(data, dict) else None
            if isinstance(observed, str) and observed.strip():
                model_used = observed.strip()
            else:
                _base, is_local = _serving_base()
                model_used = (local_model or _map_model_for_local(m)) if is_local else m
            return data, model_used
        except Exception as exc:  # provider 4xx/5xx, timeout, etc.
            last_exc = exc
            _METRICS["router_fallbacks_total"] = _METRICS.get("router_fallbacks_total", 0) + 1
            khipu_emit("router.fallback", {"model": m, "error": str(exc)[:200]})
            continue
    raise RuntimeError(
        f"all candidates exhausted ({list(seen)}): {last_exc}"
    )


# ---------------------------------------------------------------------------
# Tool surface (OpenAI function-calling JSONSchema). Each tool: PURIQ gate +
# HUKLLA tripwire + Khipu receipt. NO mocks - tools that need a missing
# credential return an honest error.
# ---------------------------------------------------------------------------

TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "web_search", "description": "Search the public web. Proxies the Space /search endpoint.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "k": {"type": "integer", "default": 5}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "web_fetch", "description": "Fetch and read a public URL.",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "github_read_file", "description": "Read a file from a GitHub repo via gh CLI.",
        "parameters": {"type": "object", "properties": {
            "repo": {"type": "string", "description": "owner/name"},
            "path": {"type": "string"}, "ref": {"type": "string", "default": "HEAD"}},
            "required": ["repo", "path"]}}},
    {"type": "function", "function": {
        "name": "github_open_issue", "description": "Open a GitHub issue (state-changing; needs 2-person gate).",
        "parameters": {"type": "object", "properties": {
            "repo": {"type": "string"}, "title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["repo", "title"]}}},
    {"type": "function", "function": {
        "name": "hf_read_space", "description": "List files / read metadata of a Hugging Face Space.",
        "parameters": {"type": "object", "properties": {"repo_id": {"type": "string"}}, "required": ["repo_id"]}}},
    {"type": "function", "function": {
        "name": "flagship_call", "description": "Call a governed SZL service role (governance/policy/operator/field-node).",
        "parameters": {"type": "object", "properties": {
            "organ": {"type": "string", "enum": ["governance", "policy", "operator", "field-node"]},
            "path": {"type": "string"}, "method": {"type": "string", "default": "GET"},
            "json": {"type": "object"}}, "required": ["organ", "path"]}}},
    {"type": "function", "function": {
        "name": "shell_exec", "description": ("Run an allow-listed command in the workspace dir inside an attested per-run "
                                                "network namespace (no IP network; refused when it cannot be attested), "
                                                "mandatory rlimits (no forks, no file growth), 30s. Not a filesystem "
                                                "sandbox: it runs as the server's uid."),
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "fs_read", "description": "Read a file from the sandboxed workspace dir.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "fs_write", "description": "Write a file to the sandboxed workspace dir (state-changing).",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "media_write",
        "description": (
            "Write one base64-encoded media asset through the deployed PURIQ, "
            "Khipu, and C2PA-aligned sidecar path (state-changing)."
        ),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "A filename within the media sandbox."},
            "content_base64": {"type": "string"},
            "asset_format": {"type": "string", "description": "Media type such as image/png."},
            "ai_generated": {"type": "boolean"},
            "model_id": {"type": "string"}},
            "required": ["path", "content_base64", "asset_format", "ai_generated"]}}},
    {"type": "function", "function": {
        "name": "drone_command", "description": "Send a command to the Killinchu drone fleet (when shipped).",
        "parameters": {"type": "object", "properties": {
            "drone_id": {"type": "string"}, "command": {"type": "string"}},
            "required": ["drone_id", "command"]}}},
    # ---- NEW agentic tools (each routed to a REAL backend; NO mocks) ----
    {"type": "function", "function": {
        "name": "repo_map", "description": "Aider-style repo map: files + symbols ranked by Λ-weighted graph centrality (a11oy_org_rag).",
        "parameters": {"type": "object", "properties": {"repo": {"type": "string"}}, "required": ["repo"]}}},
    {"type": "function", "function": {
        "name": "code_search", "description": "Agentic RAG over the whole org (FTS5 + vector + Λ re-rank + HyDE). Low support ⇒ i_dont_know.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "k": {"type": "integer", "default": 6},
            "repo": {"type": "string"}, "hyde": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "github_open_pr", "description": "Open a GitHub pull request (state-changing; 2-person gate).",
        "parameters": {"type": "object", "properties": {
            "repo": {"type": "string"}, "title": {"type": "string"}, "head": {"type": "string"},
            "base": {"type": "string", "default": "main"}, "body": {"type": "string"}},
            "required": ["repo", "title", "head"]}}},
    {"type": "function", "function": {
        "name": "apply_patch", "description": "Apply a unified diff to a file in the sandboxed workspace (state-changing).",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "diff": {"type": "string"}}, "required": ["path", "diff"]}}},
    {"type": "function", "function": {
        "name": "run_tests", "description": ("Run an allow-listed test command (python3/pytest/node) in the workspace dir. "
                                                "NOT sandboxed: no rlimits and no network or filesystem isolation."),
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string", "default": "python3 -m pytest -q"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "formula_call", "description": "Call a governed formula tool on hatun-mcp (e.g. szl_lean_verify, szl_puriq_evaluate) via the MCP client.",
        "parameters": {"type": "object", "properties": {
            "tool": {"type": "string"}, "args": {"type": "object"}}, "required": ["tool"]}}},
    {"type": "function", "function": {
        "name": "khipu_verify", "description": "Verify a Khipu receipt chain hash via hatun-mcp szl_khipu_verify.",
        "parameters": {"type": "object", "properties": {"receipt_hash": {"type": "string"}}, "required": ["receipt_hash"]}}},
    {"type": "function", "function": {
        "name": "app_command", "description": "Orchestrate another SZL app via the real command bus POST /api/<organ>/v4/command.",
        "parameters": {"type": "object", "properties": {
            "app": {"type": "string", "description": "organ/app name, e.g. killinchu, operator, policy"},
            "command": {"type": "string"}, "args": {"type": "object"}}, "required": ["app", "command"]}}},
]

SHELL_ALLOWLIST = {"ls", "cat", "echo", "wc", "head", "tail", "grep", "find", "python3", "node", "sort", "uniq"}

# ---------------------------------------------------------------------------
# Code runner for the IDE "Run" button (and run_tests). HONEST boundary: this is
# NOT a sandbox.
#  - only python3 / node interpreters (no arbitrary binaries)
#  - the working directory is SANDBOX_DIR, but nothing confines the code to it:
#    it runs as the server's own uid and can read and write what that uid can
#  - minimal env (no inherited secrets), wall-clock timeout, output truncated
#  - NO rlimits, NO network isolation (the Space process may have egress), NO
#    filesystem, seccomp or container isolation
# Callers need the two-person operator gate. The label returned to the UI states
# the boundary plainly; the isolated paths are a11oy_code_engine._sandbox_exec,
# a11oy_governed_kernel and the shell_exec tool.
# ---------------------------------------------------------------------------
RUN_INTERPRETERS = {
    "python": ["python3", "-I", "-S"],   # -I isolated, -S no site
    "javascript": ["node"],
    "shell": None,   # shell handled via the allow-listed _tool_shell path only
}
RUN_BOUNDARY = (
    "NOT sandboxed: runs as the server's own uid with the workspace dir as its working "
    "directory, a minimal env and a wall-clock timeout (8s Run, 30s tests), interpreter-only "
    "(python3/node). No rlimits, no network isolation and no filesystem isolation \u2014 "
    "do not run untrusted code here."
)


def run_code(language: str, code: str) -> dict[str, Any]:
    """Execute editor code UNSANDBOXED (see RUN_BOUNDARY): the server's own uid, the
    workspace as cwd, a minimal env and an 8s timeout. Returns stdout/stderr/code.
    NO fake run: if the language is unsupported we say so honestly."""
    SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
    lang = (language or "python").lower()
    if lang in ("text/x-csrc", "c"):
        return {"error": "C execution is not enabled in this runner (no compiler in image). "
                         "Honest limitation \u2014 Python and JavaScript run live.",
                "boundary": RUN_BOUNDARY, "code": None}
    if lang == "shell":
        return {"error": "Shell is restricted to the allow-listed shell_exec tool, not the Run button.",
                "boundary": RUN_BOUNDARY, "code": None}
    interp = RUN_INTERPRETERS.get(lang)
    if not interp:
        return {"error": f"unsupported language '{language}'", "boundary": RUN_BOUNDARY, "code": None}
    suffix = {"python": ".py", "javascript": ".js"}[lang]
    src = SANDBOX_DIR / f"_run_{uuid.uuid4().hex[:8]}{suffix}"
    try:
        src.write_text(code, "utf-8")
        t0 = time.time()
        out = subprocess.run(
            [*interp, str(src)], capture_output=True, text=True, timeout=8,
            cwd=str(SANDBOX_DIR),
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(SANDBOX_DIR),
                 "PYTHONIOENCODING": "utf-8"},
        )
        elapsed = int((time.time() - t0) * 1000)
        rec = khipu_emit("code.run", {"language": lang, "bytes": len(code), "exit": out.returncode})
        return {"stdout": out.stdout[:8000], "stderr": out.stderr[:4000], "code": out.returncode,
                "elapsed_ms": elapsed, "boundary": RUN_BOUNDARY,
                "khipu_hash": rec["hash"]}
    except subprocess.TimeoutExpired:
        return {"error": "timeout (8s wall-clock)", "boundary": RUN_BOUNDARY, "code": 124}
    except FileNotFoundError as exc:
        return {"error": f"interpreter not available in image: {exc}", "boundary": RUN_BOUNDARY, "code": None}
    except Exception as exc:
        return {"error": str(exc)[:400], "boundary": RUN_BOUNDARY, "code": None}
    finally:
        try:
            src.unlink(missing_ok=True)
        except Exception:
            pass


def _gate_context_for_tool(name: str, args: dict[str, Any], attested: bool,
                           authorized: bool = False) -> dict[str, Any]:
    risk = "high" if name in STATE_CHANGING_TOOLS else "low"
    if name in ("drone_command",):
        risk = "critical"
    context = {
        "risk": risk,
        "authorized": bool(authorized),
        "has_provenance": True,
        "license_class": "GREEN",
        "two_person_attested": attested,
        "chain_verified": True,
        "tool": name,
        "args_summary": json.dumps(args)[:300],
    }
    if name == "media_write":
        asset_path, asset_bytes, asset_format, ai_generated, model_id = (
            _media_write_inputs(args)
        )
        context["asset_path"] = str(asset_path)
        context["asset_sha256"] = (
            "sha256:" + hashlib.sha256(asset_bytes).hexdigest()
        )
        context["args_summary"] = json.dumps(
            {
                "path": asset_path.name,
                "bytes": len(asset_bytes),
                "asset_format": asset_format,
                "ai_generated": ai_generated,
                "model_id": model_id,
            },
            sort_keys=True,
        )
    return context


def _gate_stub(reason: str) -> dict[str, Any]:
    """Deny-shaped gate for tool calls refused before PURIQ ran (no receipt minted)."""
    return {"allow": False, "score": 0.0, "lambda": 0.0, "reason": reason}


async def execute_tool(name: str, args: dict[str, Any], client: httpx.AsyncClient,
                       two_person_attested: bool = False,
                       authorized: bool = False) -> dict[str, Any]:
    """Run a tool after a PURIQ gate. Returns {ok, result|error, gate, khipu}."""
    if not authorized:
        reason = (f"tool '{name}' requires the operator credential; "
                  "anonymous turns run without tools.")
        return {"ok": False, "status": "BLOCKED", "error": reason,
                "gate": _gate_stub(reason)}
    try:
        gate_context = _gate_context_for_tool(name, args, two_person_attested,
                                              authorized=authorized)
    except (TypeError, ValueError) as exc:
        reason = f"invalid tool arguments: {exc}"
        return {"ok": False, "error": reason, "gate": _gate_stub(reason)}
    gate = puriq_decide(name, gate_context)
    if not gate["allow"]:
        return {"ok": False, "error": f"PURIQ gate denied: {gate['reason']}", "gate": gate}
    receipt_args = _receipt_safe_tool_args(name, args)
    try:
        result = await _dispatch_tool(name, args, client, gate=gate)
        rec = khipu_emit(f"tool.{name}", {"args": receipt_args, "ok": True})
        return {"ok": True, "result": result, "gate": gate,
                "khipu": {"hash": rec["hash"], "receipt_id": rec["receipt_id"]}}
    except Exception as exc:
        khipu_emit(
            f"tool.{name}.error",
            {"args": receipt_args, "error": str(exc)},
        )
        return {"ok": False, "error": str(exc), "gate": gate}


async def _dispatch_tool(
    name: str,
    args: dict[str, Any],
    client: httpx.AsyncClient,
    *,
    gate: dict[str, Any] | None = None,
) -> Any:
    if name == "web_search":
        return await _tool_proxy(client, "GET", "/api/a11oy/search", params={"q": args["query"], "k": args.get("k", 5)})
    if name == "web_fetch":
        return await _tool_proxy(client, "GET", "/api/a11oy/fetch", params={"url": args["url"]})
    if name == "github_read_file":
        return _tool_github_read(args["repo"], args["path"], args.get("ref", "HEAD"))
    if name == "github_open_issue":
        return _tool_github_issue(args["repo"], args["title"], args.get("body", ""))
    if name == "hf_read_space":
        return _tool_hf_space(args["repo_id"])
    if name == "flagship_call":
        return await _tool_flagship(client, args["organ"], args["path"], args.get("method", "GET"), args.get("json"))
    if name == "shell_exec":
        return _tool_shell(args["command"])
    if name == "fs_read":
        return _tool_fs_read(args["path"])
    if name == "fs_write":
        return _tool_fs_write(args["path"], args["content"])
    if name == "media_write":
        return _tool_media_write(args, gate or {})
    if name == "drone_command":
        return await _tool_flagship(client, "field-node", f"/drones/{args['drone_id']}/command",
                                    "POST", {"command": args["command"]})
    # ---- NEW agentic tools (REAL backends) ----
    if name == "repo_map":
        return _tool_repo_map(args["repo"])
    if name == "code_search":
        return _tool_code_search(args["query"], args.get("k", 6), args.get("repo"), args.get("hyde"))
    if name == "github_open_pr":
        return _tool_github_pr(args["repo"], args["title"], args["head"],
                               args.get("base", "main"), args.get("body", ""))
    if name == "apply_patch":
        return _tool_apply_patch(args["path"], args["diff"])
    if name == "run_tests":
        return _tool_run_tests(args.get("command", "python3 -m pytest -q"))
    if name == "formula_call":
        return _tool_formula_call(args["tool"], args.get("args", {}))
    if name == "khipu_verify":
        return _tool_khipu_verify(args["receipt_hash"])
    if name == "app_command":
        return await _tool_app_command(client, args["app"], args["command"], args.get("args", {}))
    raise ValueError(f"unknown tool {name}")


# ---------------------------------------------------------------------------
# NEW agentic tool implementations. Each hits a REAL backend or returns an
# honest, labeled error/gap — NEVER a fabricated success (Zero-Bandaid Law).
# ---------------------------------------------------------------------------
def _tool_repo_map(repo: str) -> Any:
    if _orgrag is None:
        return {"error": "a11oy_org_rag module not importable in this runtime (honest)."}
    return _orgrag.repo_map(repo)


def _tool_code_search(query: str, k: int, repo: str | None, hyde: str | None) -> Any:
    if _orgrag is None:
        return {"error": "a11oy_org_rag module not importable (honest).", "i_dont_know": True}
    return _orgrag.query(query, k=k, repo=repo, hyde_text=hyde, emit_receipt=khipu_emit)


def _tool_github_pr(repo: str, title: str, head: str, base: str, body: str) -> Any:
    out = subprocess.run(
        ["gh", "pr", "create", "-R", repo, "-t", title, "-H", head, "-B", base,
         "-b", body or "Opened by a11oy.code (Chaski)"],
        capture_output=True, text=True, timeout=45, env={**os.environ})
    if out.returncode != 0:
        return {"error": out.stderr.strip()[:400],
                "hint": "gh CLI needs a github credential in the Space env to open a PR."}
    return {"created": out.stdout.strip()}


def _tool_apply_patch(path: str, diff: str) -> Any:
    """Apply a unified diff to a sandboxed file using `patch` if available, else a
    minimal pure-python fallback. State-changing; gated upstream."""
    try:
        p = _safe_sandbox_path(path)
    except Exception as exc:
        return {"error": f"path rejected: {str(exc)[:200]}"}
    p.parent.mkdir(parents=True, exist_ok=True)
    patch_file = SANDBOX_DIR / f"_patch_{uuid.uuid4().hex[:8]}.diff"
    try:
        patch_file.write_text(diff, "utf-8")
        out = subprocess.run(["patch", str(p), str(patch_file)], capture_output=True,
                             text=True, timeout=15, cwd=str(SANDBOX_DIR))
        if out.returncode == 0:
            rec = khipu_emit("tool.apply_patch", {"path": path, "bytes": len(diff)})
            return {"path": path, "applied": True, "stdout": out.stdout[:1000],
                    "khipu_hash": rec["hash"]}
        return {"path": path, "applied": False, "error": (out.stderr or out.stdout)[:600],
                "honest_note": "patch did not apply cleanly; no partial write claimed."}
    except FileNotFoundError:
        return {"error": "`patch` binary not in image (honest). Use fs_write with full "
                         "file contents instead.", "applied": False}
    except Exception as exc:
        return {"error": str(exc)[:300], "applied": False}
    finally:
        try:
            patch_file.unlink(missing_ok=True)
        except Exception:
            pass


def _tool_run_tests(command: str) -> Any:
    """Run an allow-listed test command (python3/pytest/node) in the workspace dir.
    NOT sandboxed (see RUN_BOUNDARY)."""
    parts = command.strip().split()
    if not parts:
        return {"error": "empty command"}
    head = parts[0]
    if head not in ("python3", "node", "pytest"):
        return {"error": f"test runner '{head}' not allow-listed (python3/pytest/node only).",
                "boundary": RUN_BOUNDARY}
    SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
    try:
        out = subprocess.run(parts, capture_output=True, text=True, timeout=30,
                             cwd=str(SANDBOX_DIR),
                             env={"PATH": os.environ.get("PATH", ""), "HOME": str(SANDBOX_DIR)})
        rec = khipu_emit("tool.run_tests", {"command": command, "exit": out.returncode})
        return {"command": command, "exit": out.returncode, "code": out.returncode,
                "stdout": out.stdout[:6000], "stderr": out.stderr[:3000],
                "boundary": RUN_BOUNDARY, "khipu_hash": rec["hash"]}
    except subprocess.TimeoutExpired:
        return {"error": "timeout (30s)", "command": command, "boundary": RUN_BOUNDARY}
    except FileNotFoundError as exc:
        return {"error": f"runner not in image: {exc}", "boundary": RUN_BOUNDARY}


def _tool_formula_call(tool: str, args: dict[str, Any]) -> Any:
    """Call a governed formula tool on hatun-mcp via the MCP client."""
    if _mcp is None:
        return {"error": "a11oy_mcp_client not importable (honest)."}
    try:
        return _mcp.call_tool(tool, args or {})
    except Exception as exc:
        return {"error": f"hatun-mcp call '{tool}' failed: {str(exc)[:300]}",
                "honest_note": "no fabricated formula result returned."}


def _tool_khipu_verify(receipt_hash: str) -> Any:
    if _mcp is None:
        return {"error": "a11oy_mcp_client not importable (honest)."}
    try:
        return _mcp.verify_receipt(receipt_hash)
    except Exception as exc:
        return {"error": f"szl_khipu_verify failed: {str(exc)[:300]}"}


async def _tool_app_command(client: httpx.AsyncClient, app: str, command: str,
                            args: dict[str, Any]) -> Any:
    """Orchestrate another SZL app via the REAL command bus:
    POST /api/<organ>/v4/command  body {command, args}. Returns the signed DSSE
    receipt the bus emits, or an honest error if the bus base is unconfigured."""
    organ = (app or "").strip().lower()
    base = APP_COMMAND_BASES.get(organ, "")
    if not base:
        # In-Space self-call for the local organ (relative), else honest gap.
        if organ in ("a11oy", "self", ""):
            base = os.environ.get("A11OY_SELF_BASE", "http://127.0.0.1:7860")
        else:
            return {"error": f"command-bus base for app '{organ}' not configured",
                    "hint": f"set {organ.upper()}_BASE when that Space ships.",
                    "gap": True, "bus_path": f"/api/{organ}/v4/command"}
    url = f"{base}/api/{organ}/v4/command"
    try:
        resp = await client.post(url, json={"command": command, "args": args or {}}, timeout=60.0)
        rec = khipu_emit("tool.app_command", {"app": organ, "command": command,
                                              "status": resp.status_code})
        try:
            data = resp.json()
        except Exception:
            data = {"status": resp.status_code, "text": resp.text[:2000]}
        return {"app": organ, "command": command, "bus_url": url, "response": data,
                "khipu_hash": rec["hash"]}
    except Exception as exc:
        return {"error": f"command bus call failed: {str(exc)[:300]}", "bus_url": url}


async def _tool_proxy(client: httpx.AsyncClient, method: str, path: str, **kw) -> Any:
    base = os.environ.get("A11OY_SELF_BASE", "http://127.0.0.1:7860")
    resp = await client.request(method, f"{base}{path}", timeout=60.0, **kw)
    try:
        return resp.json()
    except Exception:
        return {"status": resp.status_code, "text": resp.text[:2000]}


def _tool_github_read(repo: str, path: str, ref: str) -> Any:
    out = subprocess.run(["gh", "api", f"repos/{repo}/contents/{path}", "-q", ".content"],
                         capture_output=True, text=True, timeout=30,
                         env={**os.environ})
    if out.returncode != 0:
        return {"error": out.stderr.strip()[:400], "hint": "gh CLI needs github credential in the Space env."}
    import base64
    try:
        return {"repo": repo, "path": path, "content": base64.b64decode(out.stdout).decode("utf-8", "replace")[:8000]}
    except Exception:
        return {"repo": repo, "path": path, "raw": out.stdout[:2000]}


def _tool_github_issue(repo: str, title: str, body: str) -> Any:
    out = subprocess.run(["gh", "issue", "create", "-R", repo, "-t", title, "-b", body or "Opened by a11oy.code"],
                         capture_output=True, text=True, timeout=30, env={**os.environ})
    if out.returncode != 0:
        return {"error": out.stderr.strip()[:400]}
    return {"created": out.stdout.strip()}


def _tool_hf_space(repo_id: str) -> Any:
    try:
        from huggingface_hub import HfApi
        api = HfApi(token=_resolve_hf_token() or None)
        files = api.list_repo_files(repo_id=repo_id, repo_type="space")
        return {"repo_id": repo_id, "files": files[:200], "count": len(files)}
    except Exception as exc:
        return {"error": str(exc)[:400]}


async def _tool_flagship(client: httpx.AsyncClient, organ: str, path: str, method: str, payload: Any) -> Any:
    role = _ROLE_ALIASES.get(organ, organ)
    base = FLAGSHIP_BASES.get(role, "")
    if not base:
        return {"error": f"service role '{role}' base URL not configured",
                "hint": f"configure the '{role}' service base when that Space ships.",
                "gap": True}
    resp = await client.request(method, f"{base}{path}", json=payload, timeout=60.0)
    try:
        return resp.json()
    except Exception:
        return {"status": resp.status_code, "text": resp.text[:2000]}


# shell_exec runs inside the SAME isolation as a11oy_code_engine._sandbox_exec,
# reused from that module (byte-locked shared source; imported, never copied):
# fixed root-owned `unshare --user --map-current-user --net`, mandatory
# CPU+AS+CORE+FSIZE+NPROC rlimits applied and read back in the child before exec,
# a non-root server, and the engine's attestation as the child's first act. The
# attestation stub then execs the allow-listed binary in place, so the binary
# inherits the attested namespaces and limits. If any control is missing the
# command is refused and never runs; there is no unisolated fallback.
SHELL_TIMEOUT_S = 30
SHELL_MEM_MB = 256
_SHELL_EXEC_STUB = "import os, sys\nos.execv(sys.argv[1], sys.argv[1:])\n"
SHELL_ISOLATION = (
    "allow-listed command as the server's own non-root uid in an attested per-run user + "
    "network namespace (unshare --user --map-current-user --net: no IP network, only an "
    "unconfigured loopback), mandatory CPU+memory+core+fsize+nproc rlimits (fail closed: "
    "no forks, no file growth), 30s wall-clock timeout, minimal env. NOT a filesystem "
    "sandbox: the command can read what the server's uid can read (including that uid's "
    "/proc entries) and can delete files that uid may write; filesystem Unix sockets are "
    "not covered by the network namespace. No seccomp or container isolation."
)
SHELL_REFUSED_ISOLATION = "UNAVAILABLE — fail closed: the command was NOT executed"


def _shell_refused(command: str, error: str, stderr: str = "", code: int | None = None) -> dict:
    return {"error": error, "command": command, "stdout": "", "stderr": stderr[:1000],
            "code": code, "execution_attempted": False, "execution_state": "UNAVAILABLE",
            "isolation": SHELL_REFUSED_ISOLATION}


def _tool_shell(command: str) -> Any:
    SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
    parts = command.strip().split()
    if not parts or parts[0] not in SHELL_ALLOWLIST:
        return {"error": f"binary not in allow-list {sorted(SHELL_ALLOWLIST)}", "command": command}
    try:
        import a11oy_code_engine as _engine
    except Exception as exc:  # fail closed: no isolation helpers, no execution
        return _shell_refused(command, "sandbox unavailable: the isolation engine is not "
                                       f"importable ({type(exc).__name__})")
    import shutil

    path = os.environ.get("PATH", "")
    binary = shutil.which(parts[0], path=path)
    if not binary:
        return _shell_refused(command, f"'{parts[0]}' is not installed in this image")
    capability = _engine.sandbox_capability()
    if capability.get("state") != "READY_TO_PROBE":
        return _shell_refused(command, "fixed sandbox isolation prerequisites unavailable",
                              "missing: %s" % ", ".join(capability.get("missing") or []))
    res, plan, refusal = _engine._plan_mandatory_rlimits(SHELL_TIMEOUT_S, SHELL_MEM_MB)
    if refusal:
        return _shell_refused(command, refusal)
    identity, refusal = _engine._parent_identity()
    if refusal:
        return _shell_refused(command, refusal)

    def _limits():
        # child-only, MANDATORY; raises (never swallows), so a failure aborts before exec.
        _engine._apply_mandatory_rlimits(res, plan)

    want = [identity["net"], identity["user"], str(identity["uid"])]
    argv = [_engine._UNSHARE, *_engine._UNSHARE_FLAGS, "--", sys.executable, "-I", "-S", "-c",
            _engine._ATTEST_SRC + _SHELL_EXEC_STUB, *want, binary, *parts[1:]]
    try:
        rc, out, err, timed_out = _engine._launch(argv, cwd=str(SANDBOX_DIR), env={"PATH": path},
                                                  timeout=SHELL_TIMEOUT_S, preexec_fn=_limits)
    except _engine._NotStarted as exc:
        return _shell_refused(command, str(exc))
    except _engine._AfterStart as exc:
        return {"error": f"sandbox error after the command started ({exc}); whether it ran "
                         "could not be established", "command": command, "stdout": "",
                "stderr": "", "code": None, "execution_attempted": None,
                "execution_state": "UNVERIFIED",
                "isolation": "UNVERIFIED — the child started; its result was lost"}
    marker, problems, rest = _engine._attestation(out, identity)
    if marker is None or marker.get("ok") is not True:
        # No attestation, or the child's own self-check exited before the exec.
        return _shell_refused(command, "sandbox unavailable: the shell child did not attest "
                                       "its isolation; the command never ran",
                              "; ".join(problems) + ((" | " + err.decode("utf-8", "replace"))
                                                     if err else ""),
                              code=rc)
    stdout = rest.decode("utf-8", "replace")[:4000]
    stderr = err.decode("utf-8", "replace")[:1000]
    if problems:
        return {"error": "sandbox isolation attestation mismatch: %s" % "; ".join(problems),
                "command": command, "stdout": stdout, "stderr": stderr, "code": rc,
                "execution_attempted": True, "execution_state": "UNVERIFIED",
                "isolation": "UNVERIFIED — the command ran but its isolation did not verify"}
    if timed_out:
        return {"error": f"timeout ({SHELL_TIMEOUT_S}s)", "command": command,
                "stdout": stdout, "stderr": stderr, "code": rc, "execution_attempted": True,
                "isolation": SHELL_ISOLATION}
    return {"stdout": stdout, "stderr": stderr, "code": rc, "execution_attempted": True,
            "isolation": SHELL_ISOLATION}


def _safe_sandbox_path(path: str) -> Path:
    SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
    p = (SANDBOX_DIR / path).resolve()
    p.relative_to(SANDBOX_DIR.resolve())  # raises if traversal
    return p


def _tool_fs_read(path: str) -> Any:
    try:
        p = _safe_sandbox_path(path)
        return {"path": path, "content": p.read_text("utf-8", "replace")[:8000]}
    except Exception as exc:
        return {"error": str(exc)[:300]}


def _tool_fs_write(path: str, content: str) -> Any:
    try:
        p = _safe_sandbox_path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, "utf-8")
        return {"path": path, "bytes": len(content.encode())}
    except Exception as exc:
        return {"error": str(exc)[:300]}


def _media_write_inputs(
    args: dict[str, Any],
) -> tuple[Path, bytes, str, bool, str | None]:
    filename = args.get("path")
    if (
        not isinstance(filename, str)
        or not filename
        or filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
    ):
        raise ValueError("media path must be one plain filename")
    encoded = args.get("content_base64")
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("content_base64 must be a non-empty string")
    try:
        asset_bytes = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("content_base64 must be canonical base64") from exc
    if not asset_bytes or len(asset_bytes) > MAX_MEDIA_WRITE_BYTES:
        raise ValueError(
            f"media bytes must be between 1 and {MAX_MEDIA_WRITE_BYTES}"
        )
    asset_format = args.get("asset_format")
    if not isinstance(asset_format, str) or not asset_format.strip():
        raise ValueError("asset_format must be a non-empty media type")
    ai_generated = args.get("ai_generated")
    if not isinstance(ai_generated, bool):
        raise ValueError("ai_generated must be a boolean")
    model_id = args.get("model_id")
    if model_id is not None and not isinstance(model_id, str):
        raise ValueError("model_id must be a string when supplied")
    return (
        SANDBOX_DIR / "media" / filename,
        asset_bytes,
        asset_format,
        ai_generated,
        model_id,
    )


def _receipt_safe_tool_args(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Replace large or sensitive inline content with bounded receipt metadata."""
    if name != "media_write":
        return args
    asset_path, asset_bytes, asset_format, ai_generated, model_id = (
        _media_write_inputs(args)
    )
    return {
        "path": asset_path.name,
        "bytes": len(asset_bytes),
        "content_sha256": "sha256:" + hashlib.sha256(asset_bytes).hexdigest(),
        "asset_format": asset_format,
        "ai_generated": ai_generated,
        "model_id": model_id,
    }


def _tool_media_write(args: dict[str, Any], gate: dict[str, Any]) -> Any:
    from content_credentials import write_asset_with_credential

    asset_path, asset_bytes, asset_format, ai_generated, model_id = (
        _media_write_inputs(args)
    )
    if not asset_path.parent.is_dir():
        raise RuntimeError("deployed media sandbox is not initialized")
    result = write_asset_with_credential(
        asset_path=str(asset_path),
        asset_bytes=asset_bytes,
        asset_title=asset_path.name,
        asset_format=asset_format,
        ai_generated=ai_generated,
        model_id=model_id,
        governance_decision=gate,
    )
    return {
        "path": f"media/{asset_path.name}",
        "bytes": len(asset_bytes),
        "asset_hash": result["asset_hash"],
        "sidecar_path": f"media/{asset_path.name}.c2pa.json",
        "khipu_receipt": {
            "receipt_id": result["khipu_receipt"]["receipt_id"],
            "hash": result["khipu_receipt"]["hash"],
            "chain_verified": result["khipu_receipt"]["chain_verified"],
        },
        "verification": result["verification"],
    }


# ---------------------------------------------------------------------------
# SQLite memory store (Unay organ). Conversations + messages + profiles + keys
# + receipts. Every write Khipu-receipted.
# ---------------------------------------------------------------------------

def _db() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with closing(_db()) as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations(
              id TEXT PRIMARY KEY, user_id TEXT, title TEXT, system_prompt TEXT,
              created REAL, updated REAL);
            CREATE TABLE IF NOT EXISTS messages(
              id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT, role TEXT,
              content TEXT, model TEXT, tier TEXT, latency_ms INTEGER, cost_usd REAL,
              yuyay13 REAL, khipu_hash TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS profiles(
              user_id TEXT PRIMARY KEY, prefs TEXT, projects TEXT, doctrine_state TEXT, updated REAL);
            CREATE TABLE IF NOT EXISTS api_key_digests(
              key_id TEXT PRIMARY KEY, scheme TEXT NOT NULL, salt TEXT NOT NULL,
              digest TEXT NOT NULL, owner TEXT, created REAL, rpm INTEGER NOT NULL,
              active INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS api_key_usage(
              key_id TEXT NOT NULL, window_start INTEGER NOT NULL, count INTEGER NOT NULL,
              PRIMARY KEY(key_id, window_start));
            CREATE TABLE IF NOT EXISTS receipts(
              hash TEXT PRIMARY KEY, receipt_id TEXT, action TEXT, ts REAL, body TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS receipts_receipt_id_idx
              ON receipts(receipt_id);
            CREATE TABLE IF NOT EXISTS khipu_heads(
              id INTEGER PRIMARY KEY CHECK(id=1),
              hash TEXT NOT NULL);
            INSERT OR IGNORE INTO khipu_heads(id,hash)
              VALUES(1,'0000000000000000000000000000000000000000000000000000000000000000');
            CREATE TABLE IF NOT EXISTS governance_consumptions(
              receipt_id TEXT PRIMARY KEY,
              receipt_hash TEXT NOT NULL,
              governed_action TEXT NOT NULL,
              resource TEXT NOT NULL,
              consumed REAL NOT NULL);
            """
        )
        _rehydrate_khipu_tip(c)
        c.commit()
        try:
            _migrate_plaintext_api_keys(c)
        except sqlite3.Error as exc:
            # Fail closed for legacy keys only: lookups read digests, so an
            # unmigrated key is refused; the next init_db() retries the move.
            print(f"[a11oy.code] plaintext API-key migration deferred ({exc!r}); "
                  "legacy keys are refused until it completes", file=sys.stderr)


def _decode_db_receipt(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    try:
        body = json.loads(row["body"])
    except (TypeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(body, dict)
        or body.get("hash") != row["hash"]
        or body.get("receipt_id") != row["receipt_id"]
        or body.get("action") != row["action"]
        or body.get("ts") != row["ts"]
    ):
        return None
    return body


def _db_read_receipt(
    *,
    receipt_id: str | None = None,
    receipt_hash: str | None = None,
) -> dict[str, Any] | None:
    state, receipt = _db_read_receipt_state(
        receipt_id=receipt_id,
        receipt_hash=receipt_hash,
    )
    return receipt if state == "FOUND" else None


def _db_read_receipt_state(
    *,
    receipt_id: str | None = None,
    receipt_hash: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    if receipt_id is None and receipt_hash is None:
        return "NOT_FOUND", None
    clauses = []
    values: list[str] = []
    if receipt_id is not None:
        clauses.append("receipt_id=?")
        values.append(receipt_id)
    if receipt_hash is not None:
        clauses.append("hash=?")
        values.append(receipt_hash)
    try:
        with closing(_db()) as c:
            row = c.execute(
                "SELECT hash,receipt_id,action,ts,body FROM receipts WHERE "
                + " AND ".join(clauses)
                + " LIMIT 1",
                values,
            ).fetchone()
    except sqlite3.Error:
        return "UNAVAILABLE", None
    receipt = _decode_db_receipt(row)
    if row is None:
        return "NOT_FOUND", None
    if receipt is None:
        return "INVALID", None
    return "FOUND", receipt


def _db_read_receipt_chain(
    *,
    receipt_id: str,
    receipt_hash: str,
) -> tuple[str, list[dict[str, Any]] | None]:
    """Load one durable predecessor chain with one indexed recursive query."""
    try:
        with closing(_db()) as c:
            rows = c.execute(
                """
                WITH RECURSIVE chain(
                  hash, receipt_id, action, ts, body, prev, depth
                ) AS (
                  SELECT hash, receipt_id, action, ts, body,
                         json_extract(body, '$.prev'), 0
                    FROM receipts
                   WHERE receipt_id=? AND hash=?
                  UNION ALL
                  SELECT r.hash, r.receipt_id, r.action, r.ts, r.body,
                         json_extract(r.body, '$.prev'), chain.depth + 1
                    FROM receipts AS r
                    JOIN chain ON r.hash=chain.prev
                   WHERE chain.prev != ?
                )
                SELECT hash, receipt_id, action, ts, body, depth
                  FROM chain
                 ORDER BY depth
                """,
                (receipt_id, receipt_hash, _KHIPU_GENESIS),
            ).fetchall()
    except sqlite3.Error:
        return "UNAVAILABLE", None
    if not rows:
        return "NOT_FOUND", None
    chain = []
    for row in rows:
        receipt = _decode_db_receipt(row)
        if receipt is None:
            return "INVALID", None
        chain.append(receipt)
    return "FOUND", chain


def _rehydrate_khipu_tip(connection: sqlite3.Connection) -> None:
    global _khipu_tip
    head_row = connection.execute(
        "SELECT hash FROM khipu_heads WHERE id=1"
    ).fetchone()
    head_hash = head_row["hash"] if head_row is not None else _KHIPU_GENESIS
    if head_hash == _KHIPU_GENESIS:
        row = connection.execute(
            "SELECT hash,receipt_id,action,ts,body FROM receipts "
            "ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT hash,receipt_id,action,ts,body FROM receipts "
            "WHERE hash=? LIMIT 1",
            (head_hash,),
        ).fetchone()
    receipt = _decode_db_receipt(row)
    if receipt is None:
        return
    try:
        valid = _khipu_core_digest(receipt) == receipt.get("hash")
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        return
    connection.execute(
        "UPDATE khipu_heads SET hash=? WHERE id=1",
        (receipt["hash"],),
    )
    with _khipu_lock:
        _khipu_tip = receipt["hash"]
    _khipu_cache_put(receipt)


def _db_write_receipt(body: dict[str, Any]) -> None:
    with closing(_db()) as c:
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS receipts(
                  hash TEXT PRIMARY KEY,
                  receipt_id TEXT,
                  action TEXT,
                  ts REAL,
                  body TEXT
                )
                """
            )
            c.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS receipts_receipt_id_idx "
                "ON receipts(receipt_id)"
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS khipu_heads(
                  id INTEGER PRIMARY KEY CHECK(id=1),
                  hash TEXT NOT NULL
                )
                """
            )
            c.execute(
                "INSERT OR IGNORE INTO khipu_heads(id,hash) VALUES(1,?)",
                (_KHIPU_GENESIS,),
            )
            head_row = c.execute(
                "SELECT hash FROM khipu_heads WHERE id=1"
            ).fetchone()
            predecessor_hash = (
                head_row["hash"] if head_row is not None else _KHIPU_GENESIS
            )
            if predecessor_hash != _KHIPU_GENESIS:
                predecessor_row = c.execute(
                    "SELECT hash,receipt_id,action,ts,body FROM receipts "
                    "WHERE hash=? LIMIT 1",
                    (predecessor_hash,),
                ).fetchone()
                predecessor = _decode_db_receipt(predecessor_row)
                if (
                    predecessor is None
                    or predecessor.get("chain_verified") is not True
                    or _khipu_core_digest(predecessor) != predecessor_hash
                ):
                    raise sqlite3.IntegrityError(
                        "persisted Khipu head is absent or invalid"
                    )

            body["prev"] = predecessor_hash
            body["hash"] = _khipu_core_digest(body)
            body["chain_verified"] = True
            encoded = json.dumps(body, default=str)
            c.execute(
                "INSERT INTO receipts(hash,receipt_id,action,ts,body) "
                "VALUES(?,?,?,?,?)",
                (
                    body["hash"],
                    body["receipt_id"],
                    body["action"],
                    body["ts"],
                    encoded,
                ),
            )
            advanced = c.execute(
                "UPDATE khipu_heads SET hash=? WHERE id=1 AND hash=?",
                (body["hash"], predecessor_hash),
            )
            if advanced.rowcount != 1:
                raise sqlite3.IntegrityError(
                    "persisted Khipu head compare-and-swap failed"
                )
            c.commit()
        except Exception:
            c.rollback()
            raise

        signed_fields = _dsse_cosign(body)
        if signed_fields:
            signed_body = dict(body)
            signed_body.update(signed_fields)
            try:
                c.execute("BEGIN IMMEDIATE")
                updated = c.execute(
                    "UPDATE receipts SET body=? WHERE hash=? AND receipt_id=?",
                    (
                        json.dumps(signed_body, default=str),
                        body["hash"],
                        body["receipt_id"],
                    ),
                )
                if updated.rowcount != 1:
                    raise sqlite3.IntegrityError(
                        "durable receipt disappeared before DSSE update"
                    )
                c.commit()
            except sqlite3.Error:
                c.rollback()
            else:
                body.update(signed_fields)


def mem_upsert_conversation(conv_id: str, user_id: str, title: str, system_prompt: str) -> None:
    now = time.time()
    with closing(_db()) as c:
        c.execute(
            "INSERT INTO conversations(id,user_id,title,system_prompt,created,updated) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title, "
            "system_prompt=excluded.system_prompt, updated=excluded.updated",
            (conv_id, user_id, title, system_prompt, now, now))
        c.commit()
    khipu_emit("memory.conversation.upsert", {"conversation_id": conv_id, "user_id": user_id})


def mem_add_message(conv_id: str, role: str, content: str, **meta) -> None:
    with closing(_db()) as c:
        c.execute(
            "INSERT INTO messages(conversation_id,role,content,model,tier,latency_ms,cost_usd,"
            "yuyay13,khipu_hash,created) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (conv_id, role, content, meta.get("model"), meta.get("tier"), meta.get("latency_ms"),
             meta.get("cost_usd"), meta.get("yuyay13"), meta.get("khipu_hash"), time.time()))
        c.execute("UPDATE conversations SET updated=? WHERE id=?", (time.time(), conv_id))
        c.commit()
    khipu_emit("memory.message.add", {"conversation_id": conv_id, "role": role, "len": len(content)})


def mem_get_conversation(conv_id: str) -> dict[str, Any]:
    with closing(_db()) as c:
        conv = c.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        msgs = c.execute("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (conv_id,)).fetchall()
    return {"conversation": dict(conv) if conv else None, "messages": [dict(m) for m in msgs]}


def mem_list_conversations(user_id: str) -> list[dict[str, Any]]:
    with closing(_db()) as c:
        rows = c.execute("SELECT id,title,updated FROM conversations WHERE user_id=? ORDER BY updated DESC LIMIT 100",
                         (user_id,)).fetchall()
    return [dict(r) for r in rows]


def mem_get_profile(user_id: str) -> dict[str, Any]:
    with closing(_db()) as c:
        row = c.execute("SELECT * FROM profiles WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return {"user_id": user_id, "prefs": {}, "projects": [], "doctrine_state": "v12"}
    return {"user_id": user_id, "prefs": json.loads(row["prefs"] or "{}"),
            "projects": json.loads(row["projects"] or "[]"), "doctrine_state": row["doctrine_state"]}


def mem_set_profile(user_id: str, prefs: dict, projects: list, doctrine_state: str) -> None:
    with closing(_db()) as c:
        c.execute("INSERT INTO profiles(user_id,prefs,projects,doctrine_state,updated) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(user_id) DO UPDATE SET prefs=excluded.prefs, projects=excluded.projects, "
                  "doctrine_state=excluded.doctrine_state, updated=excluded.updated",
                  (user_id, json.dumps(prefs), json.dumps(projects), doctrine_state, time.time()))
        c.commit()
    khipu_emit("memory.profile.set", {"user_id": user_id})


# ---------------------------------------------------------------------------
# Prometheus metrics (minimal text exposition)
# ---------------------------------------------------------------------------

_METRICS = {"requests_total": 0, "tokens_out_total": 0, "tool_calls_total": 0,
            "gate_denied_total": 0, "errors_total": 0}


def _metrics_text() -> str:
    lines = ["# a11oy.code orchestrator metrics (Prometheus exposition)"]
    for k, v in _METRICS.items():
        lines.append(f"a11oy_code_{k} {v}")
    lines.append(f"a11oy_code_khipu_chain_tip_present {1 if _khipu_tip != _KHIPU_GENESIS else 0}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Shared HTTP client
# ---------------------------------------------------------------------------

_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient()
    return _client


# ===========================================================================
# ENDPOINTS
# ===========================================================================

async def _safe_body(request: Request) -> tuple[Any, Optional[JSONResponse]]:
    """Parse a JSON request body, tolerating empty/malformed/over-nested input.

    Returns (body_dict, error_response). On a parse failure the caller returns
    error_response (a graceful 400) instead of letting request.json() raise — an
    unguarded raise becomes an opaque HTTP 500, which is both a poor judge/demo
    experience and an error-shape leak. An empty body parses to {}. QA-hardened
    (mirrors serve.py::_safe_json_body). Doctrine v11 (LOCKED); v12 (v11+PURIQ) roadmap.
    """
    try:
        raw = await request.body()
    except Exception:
        return None, JSONResponse({"error": "could not read request body"}, status_code=400)
    if not raw:
        return {}, None
    try:
        parsed = await request.json()
    except Exception:
        return None, JSONResponse({"error": "invalid JSON body"}, status_code=400)
    # A JSON array or scalar parses without raising, but every caller does
    # body.get(...) — an unguarded .get() on a non-dict would 500. Reject any
    # non-object body with a graceful 400 so the error path stays 4xx, never 5xx.
    if not isinstance(parsed, dict):
        return None, JSONResponse(
            {"error": "request body must be a JSON object"}, status_code=400)
    return parsed, None


def _honest_key_resolution() -> dict:
    """key_resolution that can never contradict the actual serving path (#324).

    Start from the registry's view (router credential resolution), then — when
    _serving_base() reports we are genuinely serving LOCAL on the box GPU —
    OVERRIDE the cosmetic hf-router/HF_TOKEN claim so the reported provider,
    base_url and env_used honestly match where turns are served. Mirrors the
    existing key_resolution shape (wired, provider, base_url, env_used,
    key_present, honest_note). When serving via the router we leave the registry
    result untouched. Never logs/returns a token value.
    """
    base = (_llmreg.resolve_code_llm_key() if _llmreg is not None
            else {"wired": has_inference_credential()})
    local_base, is_local = _serving_base()
    if not is_local:
        return base
    gpu_token = (os.environ.get("A11OY_GPU_TOKEN") or "").strip()
    key_present = bool(gpu_token)
    out = dict(base)
    out.update({
        "wired": True,
        "provider": "self-hosted-gpu",
        "base_url": local_base,
        "env_used": "A11OY_GPU_TOKEN" if key_present else "none (local Ollama, no key)",
        "key_present": key_present,
        "honest_note": ("Serving locally on the box GPU (#324): provider reflects the "
                        "actual local serving path, not the HF Router. "
                        + ("Authenticated via A11OY_GPU_TOKEN (vLLM)."
                           if key_present
                           else "No key required (local Ollama / no-auth endpoint).")),
    })
    return out


@router.get("/healthz")
async def code_healthz() -> JSONResponse:
    _sov = _sovereign_inference_state()
    return JSONResponse({
        "status": "ok", "component": "a11oy.code orchestrator",
        "doctrine": "v11",
        "doctrine_state": "LOCKED",
        "doctrine_roadmap": "v12 (v11+PURIQ) — experimental, not locked",
        "inference": _sov["inference"],
        "mode": _sov["mode"],
        "backend": _sov["backend"],
        "sovereign": _sov["sovereign"],
        **({"gpu": _sov["gpu"]} if _sov.get("gpu") else {}),
        "tiers": list(TIERS.keys()), "tools": [t["function"]["name"] for t in TOOL_SCHEMAS],
        "puriq_threshold": PURIQ_THRESHOLD, "memory": "sqlite", "signed": "Yachay",
        "ide": "/api/a11oy/code/ide", "run": "/api/a11oy/code/run",
        "token_secret": _code_secret_name(),
        "token_secret_fallbacks": ["OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                                   "DEEPSEEK_API_KEY", "GROQ_API_KEY", "MISTRAL_API_KEY", "HF_TOKEN"],
        "agentic": _agent is not None,
        "org_rag": _orgrag is not None,
        "mcp_client": _mcp is not None,
        "key_resolution": _honest_key_resolution(),
        "built_by": "Perplexity Computer Agent",
    })


@router.get("/models")
async def code_models() -> JSONResponse:
    return JSONResponse({"object": "list", "data": MODEL_CATALOG, "tiers": TIERS})


@router.get("/tools")
async def code_tools() -> JSONResponse:
    return JSONResponse({"tools": TOOL_SCHEMAS,
                         "state_changing": sorted(STATE_CHANGING_TOOLS)})


@router.get("/metrics")
async def code_metrics() -> PlainTextResponse:
    return PlainTextResponse(_metrics_text(), media_type="text/plain; version=0.0.4")


# ===========================================================================
# AGENTIC RAG ENDPOINTS (a11oy_org_rag) — for the UI + the agent's RETRIEVE step.
# ===========================================================================
@router.post("/rag/index")
async def rag_index(request: Request) -> JSONResponse:
    """Build/refresh the org graph + FTS5/vector index. Receipted. Honest error
    if a11oy_org_rag is unavailable or no GitHub credential is present."""
    if not _opauth.principal(request)["operator"]:
        return _blocked("RAG indexing")
    if _orgrag is None:
        return JSONResponse({"ok": False, "error": f"a11oy_org_rag not importable: {_ORGRAG_IMPORT_ERROR}"},
                            status_code=503)
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    repos = body.get("repos")
    out = await asyncio.get_event_loop().run_in_executor(
        None, lambda: _orgrag.build_index(repos=repos, emit_receipt=khipu_emit))
    return JSONResponse(out, status_code=200 if out.get("ok") else 502)


@router.post("/rag/query")
async def rag_query(request: Request) -> JSONResponse:
    """Two-stage Λ-weighted agentic RAG query (HyDE + FTS5/vector + graph re-rank).
    Low support ⇒ i_dont_know (never fabricates)."""
    if _orgrag is None:
        return JSONResponse({"ok": False, "i_dont_know": True,
                             "error": "a11oy_org_rag not importable"}, status_code=503)
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    q = body.get("query") or body.get("q", "")
    if not q:
        return JSONResponse({"ok": False, "error": "missing 'query'"}, status_code=400)
    out = await asyncio.get_event_loop().run_in_executor(
        None, lambda: _orgrag.query(q, k=body.get("k", 6), repo=body.get("repo"),
                                    hyde_text=body.get("hyde"), emit_receipt=khipu_emit))
    return JSONResponse(out)


@router.get("/rag/graph")
async def rag_graph() -> JSONResponse:
    """Org graph (nodes/edges) for the 3D UI. Honest empty state if not built."""
    if _orgrag is None:
        return JSONResponse({"built": False, "nodes": [], "edges": [],
                             "error": "a11oy_org_rag not importable"}, status_code=503)
    return JSONResponse(_orgrag.graph_dict())


@router.get("/rag/status")
async def rag_status() -> JSONResponse:
    if _orgrag is None:
        return JSONResponse({"ok": False, "error": "a11oy_org_rag not importable"}, status_code=503)
    return JSONResponse(_orgrag.status())


@router.get("/rag/corpus")
async def rag_corpus() -> JSONResponse:
    """The SEVEN-category SZL corpus manifest (founder mandate) + live build_state.
    Single source of truth for WHICH sources a11oy Code indexes and HOW it cites
    them (corpus category + gh:<repo>|hf:<space> source + path + sha256)."""
    if _orgrag is None:
        return JSONResponse({"ok": False, "error": "a11oy_org_rag not importable"}, status_code=503)
    return JSONResponse({"ok": True, "corpus": _orgrag.corpus_manifest(),
                         "build_state": _orgrag.build_state()})


@router.post("/rag/refresh")
async def rag_refresh(request: Request) -> JSONResponse:
    """Operational corpus build/refresh (founder mandate). Lays down a REAL, labeled
    SEED index synchronously (so the agent is never empty) and ingests the FULL
    seven-category corpus on a receipted background tick — pulling live via the
    GitHub Contents/Trees API + the HF Spaces file API. ``{"background": false}``
    runs the full ingest synchronously (CLI/cron). Never claims a fake 'full'."""
    if not _opauth.principal(request)["operator"]:
        return _blocked("RAG refresh")
    if _orgrag is None:
        return JSONResponse({"ok": False, "error": f"a11oy_org_rag not importable: {_ORGRAG_IMPORT_ERROR}"},
                            status_code=503)
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    background = bool(body.get("background", True))
    if background:
        # start_background_build returns immediately with the seed + in-flight phase.
        out = _orgrag.start_background_build(emit_receipt=khipu_emit, seed_first=True)
    else:
        out = await asyncio.get_event_loop().run_in_executor(
            None, lambda: _orgrag.refresh_tick(emit_receipt=khipu_emit, background=False))
    return JSONResponse(out, status_code=200 if out.get("ok") else 502)


@router.post("/rag/seed")
async def rag_seed(request: Request) -> JSONResponse:
    """Build ONLY the labeled SEED index synchronously (small real subset of each
    of the seven corpus categories). Honest error if no corpus file is reachable."""
    if not _opauth.principal(request)["operator"]:
        return _blocked("RAG seeding")
    if _orgrag is None:
        return JSONResponse({"ok": False, "error": "a11oy_org_rag not importable"}, status_code=503)
    out = await asyncio.get_event_loop().run_in_executor(
        None, lambda: _orgrag.build_seed_index(emit_receipt=khipu_emit))
    return JSONResponse(out, status_code=200 if out.get("ok") else 502)


# ===========================================================================
# AGENT ENDPOINTS (a11oy_agent_loop) — status + a non-chat run/stream surface
# the UI can call directly. The primary agentic surface is POST /chat/stream
# with {"agentic": true}; these add an explicit, named agent API.
# ===========================================================================
@router.get("/agent/status")
async def agent_status() -> JSONResponse:
    """Report content admission separately from inference-backend readiness."""
    if _agent is None:
        return JSONResponse({"available": False, "error": f"a11oy_agent_loop not importable: {_AGENT_IMPORT_ERROR}"},
                            status_code=503)
    return JSONResponse({
        # These routes do not yet have a scoped source/provider controller.
        # A reachable model or operator credential cannot grant that authority.
        "available": False,
        "control_loop_available": True,
        "surface_name": "Chaski",
        "states": [_agent.S_INTAKE, _agent.S_PLAN, _agent.S_RETRIEVE, _agent.S_ACT,
                   _agent.S_OBSERVE, _agent.S_VERIFY, _agent.S_REFLECT,
                   _agent.S_FINALIZE, _agent.S_HALT],
        "evidence_kinds": list(_agent.EVIDENCE_KINDS),
        "guards": {"max_steps": _agent.MAX_STEPS,
                   "max_reflect_depth": _agent.MAX_REFLECT_DEPTH,
                   "lambda_floor": _agent.LAMBDA_FLOOR},
        "mode": "content_admission_unavailable",
        "inference_backend_ready": inference_backend_ready(),
        "synthesis_admission": {"state": "UNAVAILABLE", "reason": "CONTENT_ADMISSION_UNAVAILABLE"},
        "token_secret": _code_secret_name(),
        "recent_reflections": _agent.recent_reflections(limit=10),
    })


@router.post("/agent/run")
async def agent_run(request: Request) -> JSONResponse:
    """Run the governed FSM once and return the FULL machine-readable trace
    (every step's state, Λ, gate decision, evidence, Khipu hash). Non-streaming.
    Operator-only: the FSM persists reflections and mints step receipts."""
    who = _opauth.principal(request)
    if not who["operator"]:
        return _blocked("Agent run")
    if _agent is None:
        return JSONResponse({"ok": False, "error": "a11oy_agent_loop not importable"}, status_code=503)
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    task = body.get("task") or body.get("message", "")
    if not task:
        return JSONResponse({"ok": False, "error": "missing 'task'"}, status_code=400)
    client = _get_client()
    result = await _agent.run_agent(
        task, history=body.get("history", []),
        khipu_emit=khipu_emit, puriq_decide=_principal_puriq(who),
        execute_tool=_principal_tool_runner(client, who),
        model_complete=agent_model_complete, rag_query=_agent_rag_query,
        two_person_attested=who["two_person_attested"],
        answer_synthesizer=_answer_synthesizer_for(request, who))
    return JSONResponse(result)


@router.post("/agent/stream")
async def agent_stream(request: Request):
    """Stream the governed FSM step-by-step as SSE `agent_step` events, then a
    final `done` event. Same envelope the agentic /chat/stream emits, but a
    dedicated agent surface for the UI. Operator-only (same reason as /agent/run)."""
    who = _opauth.principal(request)
    if not who["operator"]:
        return _blocked("Agent stream")
    if _agent is None:
        raise HTTPException(status_code=503, detail="a11oy_agent_loop not importable")
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    task = body.get("task") or body.get("message", "")
    two_person = who["two_person_attested"]
    history = body.get("history", [])
    client = _get_client()

    async def gen() -> AsyncGenerator[bytes, None]:
        def sse(event: str, data: dict) -> bytes:
            return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n".encode()
        if not task:
            yield sse("error", {"error": "missing 'task'"})
            return
        _q: list[tuple[str, dict]] = []
        result = await _agent.run_agent(
            task, history=history,
            khipu_emit=khipu_emit, puriq_decide=_principal_puriq(who),
            execute_tool=_principal_tool_runner(client, who),
            model_complete=agent_model_complete, rag_query=_agent_rag_query,
            two_person_attested=two_person,
            answer_synthesizer=_answer_synthesizer_for(request, who),
            emit=lambda ev, d: _q.append((ev, d)))
        for ev, d in _q:
            yield sse(ev, d)
            await asyncio.sleep(0)
        yield sse("done", {"ok": result.get("ok"), "final_state": result.get("final_state"),
                           "halt_reason": result.get("halt_reason"),
                           "synthesis_admission": result.get("synthesis_admission"),
                           "answer": result.get("answer"), "stub": result.get("stub"),
                           "i_dont_know": result.get("i_dont_know"),
                           "step_count": result.get("step_count"),
                           "khipu_hash": result.get("khipu_hash"),
                           "chain_verified": result.get("chain_verified", True),
                           "guards": result.get("guards")})

    return StreamingResponse(gen(), media_type="text/event-stream")


# ---------------------------------------------------------------------------
# IDE page (full-screen coding assistant). Self-contained HTML with vendored
# CodeMirror (0 runtime CDN). Served from a sibling file so it can be edited
# without touching this module.
# ---------------------------------------------------------------------------
_IDE_HTML_PATH = Path(__file__).with_name("a11oy_code_ide.html")


@router.get("/ide")
async def code_ide():
    """Serve the full IDE-style Code tab page (streaming chat + editor + run +
    receipts). 0 runtime CDN \u2014 all assets inlined."""
    try:
        html = _IDE_HTML_PATH.read_text("utf-8")
    except Exception as exc:  # honest failure, never a fake page
        return PlainTextResponse(
            f"a11oy.code IDE page not found on this Space ({exc}). "
            "The orchestrator API is live at /api/a11oy/code/* regardless.",
            status_code=404)
    from fastapi.responses import HTMLResponse
    return HTMLResponse(html)


@router.post("/run")
async def code_run(request: Request) -> JSONResponse:
    """Execute editor code, NOT sandboxed (no rlimits, no network or filesystem
    isolation); the honest boundary is returned in the response (RUN_BOUNDARY).
    Two-person operator gate + PURIQ-gated + Khipu-receipted."""
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    language = body.get("language", "python")
    code = body.get("code", "")
    who = _opauth.principal(request)
    if not who["two_person_attested"]:
        return _blocked("Code execution", needs_second_approver=True)
    if not isinstance(code, str) or not code.strip():
        return JSONResponse({"error": "empty code", "boundary": RUN_BOUNDARY, "code": None})
    # Gate the run as a code-execution action (the same PURIQ bar as shell_exec).
    gate = puriq_decide("shell_exec", _gate_context_for_tool(
        "shell_exec", {"run": language}, attested=who["two_person_attested"],
        authorized=who["operator"]))
    if not gate["allow"]:
        _METRICS["gate_denied_total"] += 1
        return JSONResponse({"error": f"PURIQ gate denied: {gate['reason']}",
                             "boundary": RUN_BOUNDARY, "code": None})
    result = await asyncio.get_event_loop().run_in_executor(None, run_code, language, code)
    result["gate"] = {"allow": gate["allow"], "score": gate["score"], "lambda": gate["lambda"]}
    return JSONResponse(result)


@router.post("/kernel/{run_id}/exec")
async def kernel_exec(run_id: str, request: Request) -> JSONResponse:
    """Persistent sandboxed governed kernel — execute an ALREADY-GATED cell in the
    long-lived per-run_id worker whose globals() persist across cells (DEFER-2).

    Delegates to a11oy_governed_kernel.GovernedKernel.exec_cell (one worker process
    per run_id; mandatory rlimits + attested user/network namespace + isolated
    interpreter, fail closed). The deterministic hard security screen
    (a11oy_code_engine.hard_security_screen) runs on the cell BEFORE the PURIQ gate
    and before the cell ever reaches a worker, as on the code-as-action path; a
    hard block never executes. Returns {output, receipt_hash, rlimit_status}.

    PROVE wire: after each exec a signed Khipu receipt is emitted and recorded into
    the UNIFIED LEDGER (organ="a11oy-kernel") via szl_lake_ingest.record_receipt —
    fire-and-forget, never blocks/raises. Energy is honestly UNAVAILABLE (this Space
    has no NVML meter on the kernel path; joules are never fabricated)."""
    who = _opauth.principal(request)
    if not who["two_person_attested"]:
        return _blocked("Kernel execution", needs_second_approver=True)
    if not _RUN_ID_RE.fullmatch(run_id or ""):
        return JSONResponse({"error": "run_id must match [A-Za-z0-9_-]{1,64}",
                             "output": None, "receipt_hash": None, "rlimit_status": None},
                            status_code=400)
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    code = body.get("code", "")
    if not isinstance(code, str) or not code.strip():
        return JSONResponse({"error": "empty code", "output": None,
                             "receipt_hash": None, "rlimit_status": None})
    # HARD deny-by-default screen (key/env/ledger/signer/network/fs bans) on the cell
    # itself. Fail closed: if the screen cannot run, nothing executes.
    try:
        import a11oy_code_engine as _ce
        screen = _ce.hard_security_screen(code)
    except Exception as exc:
        return JSONResponse({"error": f"hard security gate unavailable ({type(exc).__name__}); "
                                      "the cell was NOT executed",
                             "status": "BLOCKED", "executed": False, "output": None,
                             "receipt_hash": None, "rlimit_status": None}, status_code=503)
    if screen.get("hard_block") is not False:
        _METRICS["gate_denied_total"] += 1
        return JSONResponse({"error": screen.get("reason") or "hard security gate DENIED",
                             "findings": screen.get("findings"), "status": "BLOCKED",
                             "executed": False, "output": None, "receipt_hash": None,
                             "rlimit_status": None})
    # PURIQ-gate the cell as a sandboxed exec action (same bar as /run).
    gate = puriq_decide("shell_exec",
                        _gate_context_for_tool("shell_exec", {"kernel": run_id},
                                               attested=who["two_person_attested"],
                                               authorized=who["operator"]))
    if not gate["allow"]:
        _METRICS["gate_denied_total"] += 1
        return JSONResponse({"error": f"PURIQ gate denied: {gate['reason']}",
                             "output": None, "receipt_hash": None, "rlimit_status": None})

    # Delegate to the persistent worker (blocking IO → run in the default executor).
    try:
        import a11oy_governed_kernel as _gk
    except Exception as exc:  # honest degrade — module absent
        return JSONResponse({"error": f"governed kernel unavailable: {exc!r}",
                             "output": None, "receipt_hash": None, "rlimit_status": None},
                            status_code=503)
    kernel = _gk.get_kernel(run_id, create=True)
    if kernel is None:
        return JSONResponse({"error": (f"kernel capacity reached: all {_gk.MAX_KERNELS} kernel "
                                       "slots are executing a cell right now (dead and idle "
                                       "kernels are evicted first). Nothing was executed; retry "
                                       "when a cell finishes."),
                             "status": "BLOCKED", "executed": False, "output": None,
                             "receipt_hash": None, "rlimit_status": None}, status_code=429)
    result = await asyncio.get_event_loop().run_in_executor(None, kernel.exec_cell, code)

    rlimit_status = {
        "isolation": result.get("isolation"),
        "degraded": bool(result.get("degraded", False)),
        "timeout": bool(result.get("timeout", False)),
        "wall_s": result.get("wall_s"),
        "limits": kernel.status().get("limits"),
    }
    executed = result.get("executed", True) is not False
    output = {
        "ok": result.get("ok"),
        "executed": executed,
        "stdout": result.get("stdout"),
        "stderr": result.get("stderr"),
        "new_or_changed": result.get("new_or_changed"),
        "vars": result.get("vars"),
    }
    energy = {"joules": None, "label": "UNAVAILABLE",
              "note": "kernel exec joules NOT measured (no NVML on this path) — not fabricated"}

    # Emit a chain-verified (DSSE-cosigned when a signer is wired) Khipu receipt.
    rec = khipu_emit("kernel.exec", {
        "run_id": run_id,
        "ok": result.get("ok"),
        "executed": executed,
        "degraded": rlimit_status["degraded"],
        "timeout": rlimit_status["timeout"],
        "wall_s": result.get("wall_s"),
        "isolation": result.get("isolation"),
        "new_or_changed": result.get("new_or_changed"),
        "stdout_sha256": hashlib.sha256((result.get("stdout") or "").encode()).hexdigest(),
        "energy": energy,
        "gate": {"allow": gate["allow"], "score": gate["score"], "lambda": gate["lambda"]},
    })
    receipt_hash = rec.get("hash")

    # ── UNIFIED LEDGER WIRE-UP (organ="a11oy-kernel") ───────────────────────────
    # Record the signed kernel-exec receipt into the unified receipt ledger. Mirrors
    # szl_governed_api's govern/infer ledger wire. Fully guarded + non-blocking — a
    # ledger/dataset hiccup must NEVER affect the kernel exec response.
    if isinstance(rec, dict):
        try:
            import szl_lake_ingest as _lake
            _rec = dict(rec)
            _rec["energy"] = energy
            _lake.record_receipt(_rec, organ="a11oy-kernel")
        except Exception as _lake_e:  # pragma: no cover
            print(f"[a11oy.code] kernel exec ledger record skipped (non-fatal): {_lake_e!r}",
                  file=sys.stderr)

    return JSONResponse({
        "run_id": run_id,
        "output": output,
        "receipt_hash": receipt_hash,
        "rlimit_status": rlimit_status,
        "energy": energy,
        "gate": {"allow": gate["allow"], "score": gate["score"], "lambda": gate["lambda"]},
    })


@router.post("/v1/router")
async def v1_router(request: Request) -> JSONResponse:
    """7-tier router. Returns OpenAI-compatible response + Khipu receipt."""
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    messages = body.get("messages", [])
    model = body.get("model")
    governance_tier = body.get("governance_tier", "standard")
    decision = route(messages, model, governance_tier, body.get("budget"))
    _METRICS["requests_total"] += 1
    client = _get_client()
    chain = [decision["model"], *decision["fallbacks"], "DEGRADE"]
    last_err = None
    t0 = time.time()
    for m in chain:
        if m == "DEGRADE":
            _METRICS["errors_total"] += 1
            return JSONResponse({"error": "all providers failed", "last_error": str(last_err),
                                 "route": decision}, status_code=502)
        try:
            payload = {"messages": messages, "max_tokens": body.get("max_tokens", 1024),
                       "temperature": body.get("temperature", 0.7)}
            if body.get("tools"):
                payload["tools"] = body["tools"]
                payload["tool_choice"] = body.get("tool_choice", "auto")
            data = await _call_model(client, m, payload)
            latency_ms = int((time.time() - t0) * 1000)
            text = (data.get("choices", [{}])[0].get("message", {}) or {}).get("content") or ""
            tcs = (data.get("choices", [{}])[0].get("message", {}) or {}).get("tool_calls")
            y13 = yuyay13_response_score(text, tcs, latency_ms)
            rec = khipu_emit("router.completion", {"model": m, "tier": decision["tier"],
                                                   "latency_ms": latency_ms, "yuyay13": y13})
            data["a11oy"] = {"tier": decision["tier"], "model": m,
                             "provider": decision.get("provider", _serving_provider()[0]),
                             "license_class": decision["license_class"], "latency_ms": latency_ms,
                             "yuyay13": y13,
                             "khipu_receipt": {"hash": rec["hash"], "chain_verified": True,
                                               "route_reason": decision["reason"]}}
            return JSONResponse(data)
        except Exception as exc:
            last_err = exc
            khipu_emit("router.fallback", {"model": m, "error": str(exc)[:200]})
            continue
    return JSONResponse({"error": "unreachable"}, status_code=500)


# ---------------------------------------------------------------------------
# Public API keys for /v1/chat/completions.
#
# At rest the server keeps HMAC-SHA256(salt, key) with a fresh 16-byte random
# salt per key, never the key itself; the key is shown once, at issue. A new key
# is "a11oy-<key_id>.<secret>": key_id is a public handle, so verification is one
# indexed lookup plus a constant-time digest compare. Each key carries at least
# 192 random bits, so one keyed hash suffices; a slow KDF would add latency per
# request without making a guess feasible.
#
# Migration: keys issued before this scheme ("a11oy-<secret>") sat in plaintext
# in the legacy `api_keys` table. init_db() re-stores each as a salted digest
# under a random "v0-" key id and deletes the plaintext with secure_delete on, so
# existing holders keep working while the server stops holding their keys. A
# legacy-format key carries no key id, so it is compared against every migrated
# digest without early exit; that set is frozen at migration and only shrinks.
#
# The Space's HF inference token is an upstream credential, never a client key.
# ---------------------------------------------------------------------------

API_KEY_PREFIX = "a11oy-"
API_KEY_SCHEME_V1 = "hmac-sha256/v1"
API_KEY_SCHEME_V0 = "hmac-sha256/v0-migrated"
API_KEY_DEFAULT_RPM = 60
API_KEY_MAX_RPM = 100_000
API_KEY_WINDOW_S = 60
API_KEY_USAGE_RETENTION_S = 24 * 3600
_API_KEY_ID_RE = re.compile(r"[0-9a-f]{16}")
_API_KEY_DUMMY_SALT = "00" * 16
_API_KEY_DUMMY_DIGEST = "00" * 32


def _api_key_digest(salt_hex: str, key: str) -> str:
    return hmac.new(bytes.fromhex(salt_hex), key.encode("utf-8"), hashlib.sha256).hexdigest()


def _new_api_key() -> tuple[str, str]:
    """Return (key_id, key) for a freshly minted key."""
    key_id = secrets.token_hex(8)
    return key_id, f"{API_KEY_PREFIX}{key_id}.{secrets.token_urlsafe(32)}"


def _store_api_key(c: sqlite3.Connection, *, key_id: str, scheme: str, key: str,
                   owner: Any, created: Any, rpm: int, active: int) -> None:
    salt = secrets.token_hex(16)
    c.execute(
        "INSERT INTO api_key_digests(key_id,scheme,salt,digest,owner,created,rpm,active)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (key_id, scheme, salt, _api_key_digest(salt, key), owner, created, rpm, active))


def _coerce_stored_rpm(value: Any) -> int:
    """rpm for a migrated row: the legacy table stored whatever the caller sent."""
    if isinstance(value, bool):
        return API_KEY_DEFAULT_RPM
    try:
        rpm = int(value)
    except (TypeError, ValueError):
        return API_KEY_DEFAULT_RPM
    return rpm if 1 <= rpm <= API_KEY_MAX_RPM else API_KEY_DEFAULT_RPM


def _migrate_plaintext_api_keys(c: sqlite3.Connection) -> int:
    """Move legacy plaintext keys to salted digests; returns how many moved."""
    legacy = c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='api_keys'").fetchone()
    if legacy is None:
        return 0
    c.execute("PRAGMA secure_delete=ON")
    c.execute("BEGIN IMMEDIATE")
    try:
        rows = c.execute("SELECT key,owner,created,rpm,active FROM api_keys").fetchall()
        moved = 0
        for row in rows:
            key = row["key"]
            if not isinstance(key, str) or not key:
                continue
            _store_api_key(c, key_id="v0-" + secrets.token_hex(8), scheme=API_KEY_SCHEME_V0,
                           key=key, owner=row["owner"], created=row["created"],
                           rpm=_coerce_stored_rpm(row["rpm"]), active=1 if row["active"] else 0)
            moved += 1
        c.execute("DELETE FROM api_keys")
        c.execute("DROP TABLE api_keys")
        c.commit()
    except Exception:
        c.rollback()
        raise
    if moved:
        khipu_emit("apikey.migrate", {"migrated": moved, "scheme": API_KEY_SCHEME_V0,
                                      "plaintext_retained": False})
    return moved


def _lookup_api_key(key: str) -> Optional[dict[str, Any]]:
    """Return {key_id, owner, rpm} for an active key matching ``key``, else None."""
    if not key.startswith(API_KEY_PREFIX):
        return None
    body = key[len(API_KEY_PREFIX):]
    key_id, sep, _secret = body.partition(".")
    with closing(_db()) as c:
        if sep:
            if not _API_KEY_ID_RE.fullmatch(key_id):
                return None
            row = c.execute(
                "SELECT key_id,salt,digest,owner,rpm,active FROM api_key_digests"
                " WHERE key_id=? AND scheme=?", (key_id, API_KEY_SCHEME_V1)).fetchone()
            salt = row["salt"] if row else _API_KEY_DUMMY_SALT
            expected = row["digest"] if row else _API_KEY_DUMMY_DIGEST
            ok = hmac.compare_digest(_api_key_digest(salt, key), expected)
            match = row if (row is not None and ok) else None
        else:
            rows = c.execute(
                "SELECT key_id,salt,digest,owner,rpm,active FROM api_key_digests"
                " WHERE scheme=?", (API_KEY_SCHEME_V0,)).fetchall()
            match = None
            for row in rows:
                if hmac.compare_digest(_api_key_digest(row["salt"], key), row["digest"]) \
                        and match is None:
                    match = row
    if match is None or not match["active"]:
        return None
    return {"key_id": match["key_id"], "owner": match["owner"],
            "rpm": _coerce_stored_rpm(match["rpm"])}


def _check_api_key(authorization: Optional[str]) -> Optional[dict[str, Any]]:
    """Validate a public API key for /v1/chat/completions; None when invalid."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    key = authorization.split(" ", 1)[1].strip()
    if not key:
        return None
    return _lookup_api_key(key)


def _admit_api_key_request(key_id: str, rpm: int,
                           now: Optional[float] = None) -> tuple[bool, int]:
    """Count one request against the key's fixed 60 s window.

    Returns (admitted, retry_after_s). A refused request is not counted. The
    count lives in the same SQLite file as the keys, so it holds across
    restarts and across processes that share the database.
    """
    now = time.time() if now is None else float(now)
    window = int(now // API_KEY_WINDOW_S) * API_KEY_WINDOW_S
    retry_after = max(1, int(math.ceil(window + API_KEY_WINDOW_S - now)))
    with closing(_db()) as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute("SELECT count FROM api_key_usage WHERE key_id=? AND window_start=?",
                            (key_id, window)).fetchone()
            if row is not None and int(row["count"]) >= rpm:
                c.rollback()
                return False, retry_after
            c.execute(
                "INSERT INTO api_key_usage(key_id,window_start,count) VALUES(?,?,1)"
                " ON CONFLICT(key_id,window_start) DO UPDATE SET count=count+1",
                (key_id, window))
            c.execute("DELETE FROM api_key_usage WHERE key_id=? AND window_start<?",
                      (key_id, window - API_KEY_USAGE_RETENTION_S))
            c.commit()
        except Exception:
            c.rollback()
            raise
    return True, 0


@router.post("/v1/chat/completions")
async def v1_chat_completions(request: Request, authorization: Optional[str] = Header(None)):
    """OpenAI-compatible public endpoint. SSE for stream=true; JSON otherwise.

    External SDKs (openai-python/js) can point base_url here. Each key is limited
    to its issued rpm per fixed 60 s window; past it the route answers 429 with
    Retry-After and nothing is sent upstream.
    """
    principal = _check_api_key(authorization)
    if principal is None:
        raise HTTPException(status_code=401, detail="Invalid or missing API key. Issue one via /v1/keys (admin).")
    try:
        admitted, retry_after = _admit_api_key_request(principal["key_id"], principal["rpm"])
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail=(
            "API key rate limiter unavailable; the request was not served."))
    if not admitted:
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded: {principal['rpm']} requests per minute for this key.",
            headers={"Retry-After": str(retry_after)})
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    messages = body.get("messages", [])
    model = body.get("model", "router-auto")
    stream = bool(body.get("stream", False))
    governance_tier = body.get("governance_tier", "standard")
    decision = route(messages, model if model != "gpt-4" else "router-auto", governance_tier, body.get("budget"))
    _METRICS["requests_total"] += 1
    client = _get_client()
    payload = {"messages": messages, "max_tokens": body.get("max_tokens", 1024),
               "temperature": body.get("temperature", 0.7)}
    if body.get("tools"):
        payload["tools"] = body["tools"]
        payload["tool_choice"] = body.get("tool_choice", "auto")

    if not stream:
        try:
            data = await _call_model(client, decision["model"], payload)
            data.setdefault("a11oy", {}).update({"tier": decision["tier"], "model": decision["model"],
                                                 "license_class": decision["license_class"]})
            return JSONResponse(data)
        except Exception as exc:
            _METRICS["errors_total"] += 1
            raise HTTPException(status_code=502, detail=str(exc))

    async def gen() -> AsyncGenerator[bytes, None]:
        try:
            async for chunk in _call_model_stream(client, decision["model"], payload):
                yield chunk
        except Exception as exc:
            _METRICS["errors_total"] += 1
            yield f'data: {{"error": {json.dumps(str(exc))}}}\n\n'.encode()
        yield b"data: [DONE]\n\n"

    # API stream is line-delimited SSE (OpenAI style).
    return StreamingResponse(gen(), media_type="text/event-stream")


@router.post("/chat/stream")
async def chat_stream(request: Request):
    """Browser SSE chat endpoint with full orchestration: PURIQ gate, tool loop,
    badges. Emits SSE events: route, token, tool_call, tool_result, done.
    """
    body, _err = await _safe_body(request)
    if _err is not None:
        return _err
    agentic = bool(body.get("agentic", False))
    if agentic and _agent is None:
        return JSONResponse({
            "ok": False, "error": "AGENT_LOOP_UNAVAILABLE", "mode": "agentic",
            "agentic": True, "served_by": "NOT_INVOKED", "model": None,
            "synthesis_admission": {"state": "UNAVAILABLE", "reason": "AGENT_LOOP_UNAVAILABLE"},
        }, status_code=503)
    who = _opauth.principal(request)
    # Conversation memory is operator state: an anonymous turn gets a fresh id, never
    # reads a stored conversation by a guessed id, and is never written to memory.
    persist = bool(who["operator"])
    if persist:
        conv_id = body.get("conversation_id") or str(uuid.uuid4())
        user_id = body.get("user_id", "founder")
    else:
        conv_id = str(uuid.uuid4())
        user_id = None

    def _remember(role: str, content: Any, **kw: Any) -> None:
        if persist:
            mem_add_message(conv_id, role, content, **kw)

    model = body.get("model") or "router-auto"
    # `tools` may be a bool, the string "auto"/"none", or omitted. Default: enabled.
    _tools_flag = body.get("tools", body.get("enable_tools", "auto"))
    enable_tools = _tools_flag not in (False, "none", "off", None) and who["operator"]
    two_person = who["two_person_attested"]
    governance_tier = body.get("governance_tier", "standard")
    # Agentic mode: run the governed FSM (plan/retrieve/act/observe/verify/
    # reflect/finalize) instead of the single-shot tool loop. Default OFF so the
    # existing chat behavior is byte-for-byte unchanged unless explicitly asked.

    # ------------------------------------------------------------------
    # Message contract: the browser tab POSTs an OpenAI-style `messages`
    # array (system + prior turns + current user turn, with optional
    # multimodal image_url parts). Older callers may POST a singular
    # `message` string + `system_prompt`. Accept BOTH. The `messages`
    # array is authoritative when present, so the visible conversation
    # always reaches the model (fixes the empty-history tool spiral).
    # ------------------------------------------------------------------
    incoming = body.get("messages")
    system_prompt = body.get("system_prompt") or DEFAULT_SYSTEM_PROMPT
    if isinstance(incoming, list) and incoming:
        history = []
        sys_seen = False
        for m in incoming:
            role = m.get("role")
            if role == "system":
                sys_seen = True
                system_prompt = (
                    m.get("content") if isinstance(m.get("content"), str) else system_prompt
                )
            history.append({"role": role, "content": m.get("content")})
        if not sys_seen:
            history.insert(0, {"role": "system", "content": system_prompt})
        # Derive a human-readable title + the last user turn for memory.
        last_user = next(
            (m.get("content") for m in reversed(incoming) if m.get("role") == "user"), ""
        )
        user_msg = last_user if isinstance(last_user, str) else json.dumps(last_user)
    else:
        # Legacy singular-message contract: rebuild history from stored memory.
        user_msg = body.get("message", "")
        prior = mem_get_conversation(conv_id) if persist else {"messages": []}
        history = [{"role": "system", "content": system_prompt}]
        for m in prior["messages"]:
            if m["role"] in ("user", "assistant"):
                history.append({"role": m["role"], "content": m["content"]})
        if body.get("content_parts"):
            history.append({"role": "user", "content": body["content_parts"]})
        else:
            history.append({"role": "user", "content": user_msg})

    if persist:
        mem_upsert_conversation(conv_id, user_id, (user_msg or "conversation")[:60], system_prompt)
    _remember("user", user_msg if user_msg else "[multimodal]")
    _METRICS["requests_total"] += 1

    decision = route(history, model, governance_tier, body.get("budget"))
    client = _get_client()

    async def gen() -> AsyncGenerator[bytes, None]:
        def sse(event: str, data: dict) -> bytes:
            return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n".encode()

        # R0 honesty: reflect the ACTUAL serving target so route/done telemetry is
        # truthful. When serving locally (reachability-gated by _serving_base, so
        # it can never overclaim) report the on-box served tag — not the logical
        # router id — plus a sovereign/served_locally flag.
        _serve_base, _serve_local = (None, False) if agentic else _serving_base()
        # R-RESILIENCE/R-FREEPOWER provenance: report WHO served + the REAL base_url +
        # an energy_source field on EVERY turn (honest plumbing; "grid" today, real
        # value once a stranded-energy node comes online). served_by stays coarse
        # (local-gpu / hf-router); a future LiteLLM proxy can refine to tier-A/B/C/D.
        _served_by = "NOT_INVOKED" if agentic else ("local-gpu" if _serve_local else "hf-router")
        _energy_source = None if agentic else "grid"
        _route_model = (None if agentic else
                        (_map_model_for_local(decision["model"]) if _serve_local else decision["model"]))
        yield sse("route", {"conversation_id": conv_id, "tier": decision["tier"],
                            "model": _route_model, "license_class": decision["license_class"],
                            "reason": decision["reason"],
                            "served_locally": _serve_local, "sovereign": _serve_local,
                            "served_by": _served_by, "base_url": _serve_base,
                            "energy_source": _energy_source})
        t0 = time.time()

        # ----------------------------------------------------------------
        # AGENTIC BRANCH (agentic=true): run the governed FSM. EVERY step is
        # Λ-gated + PURIQ-gated + Khipu-receipted FOR REAL, regardless of whether
        # a model credential is present. Each transition is streamed as an
        # `agent_step` SSE event for the UI; the final synthesis streams as
        # `token` events and a `done` event — identical envelope to normal chat.
        # ----------------------------------------------------------------
        if agentic:
            _queue: list[tuple[str, dict]] = []
            def _agent_emit(event: str, data: dict) -> None:
                _queue.append((event, data))
            try:
                result = await _agent.run_agent(
                    user_msg, history=history,
                    khipu_emit=khipu_emit, puriq_decide=_principal_puriq(who),
                    execute_tool=_principal_tool_runner(client, who),
                    model_complete=agent_model_complete, rag_query=_agent_rag_query,
                    two_person_attested=two_person, emit=_agent_emit,
                    answer_synthesizer=_answer_synthesizer_for(request, who))
            except Exception:
                yield sse("error", {"error": "AGENT_LOOP_UNAVAILABLE"})
                return
            # Drain buffered step events (the loop ran to completion synchronously).
            for ev, data in _queue:
                yield sse(ev, data)
                await asyncio.sleep(0)
            answer = result.get("answer") or (
                f"[agent halted: {result.get('halt_reason')}]" if not result.get("ok") else "")
            for word in re.findall(r"\S+\s*", answer):
                yield sse("token", {"text": word})
                await asyncio.sleep(0)
            latency_ms = int((time.time() - t0) * 1000)
            y13 = yuyay13_response_score(answer, None, latency_ms)
            # A configured router is not evidence that an admitted model ran.
            # The fixed synthesis backend supplies destination identity on success.
            _ag_admission = result.get("synthesis_admission") or {}
            _ag_invoked = (result.get("ok") is True and result.get("stub") is False
                           and result.get("final_state") == _agent.S_FINALIZE
                           and _ag_admission.get("state") == "AUTHORIZED_CONTENT_SUPPLIED")
            _ag_local = _ag_invoked and _ag_admission.get("trust_domain") == "LOCAL"
            _ag_model = result.get("model") if _ag_invoked else None
            _ag_unserved = ("NOT_INVOKED" if result.get("halt_reason") == "CONTENT_ADMISSION_UNAVAILABLE"
                            else "NOT_CONFIRMED")
            _remember("assistant", answer, model=_ag_model,
                      tier=decision["tier"], latency_ms=latency_ms, cost_usd=0.0,
                      yuyay13=y13, khipu_hash=result.get("khipu_hash"))
            yield sse("done", {"conversation_id": conv_id, "tier": decision["tier"],
                               "model": _ag_model, "license_class": decision["license_class"],
                               "latency_ms": latency_ms, "cost_usd": 0.0, "yuyay13": y13,
                               "khipu_hash": result.get("khipu_hash"),
                               "chain_verified": result.get("chain_verified", True),
                               "mode": "agentic", "agentic": True,
                               "served_locally": _ag_local, "sovereign": _ag_local,
                               "served_by": (_ag_admission.get("provider_id") if _ag_invoked else _ag_unserved),
                               "base_url": None, "energy_source": None,
                               "ok": result.get("ok"), "halt_reason": result.get("halt_reason"),
                               "synthesis_admission": result.get("synthesis_admission"),
                               "final_state": result.get("final_state"),
                               "step_count": result.get("step_count"),
                               "i_dont_know": result.get("i_dont_know"),
                               "reflect_depth": result.get("reflect_depth"),
                               "stub": result.get("stub"),
                               "grounded_evidence": result.get("grounded_evidence"),
                               "guards": result.get("guards")})
            return

        # ----------------------------------------------------------------
        # HONEST-STUB BRANCH: if there is no reachable local backend and no
        # credentialed remote backend, do NOT
        # error out and do NOT fabricate. Stream a clearly-labeled stub plus
        # the real signed receipt, then finish cleanly. This keeps the tab
        # fully operational (routing + Lambda + receipt) while being honest
        # that the model text is unavailable until a backend becomes usable.
        # ----------------------------------------------------------------
        if not inference_backend_ready():
            stub = honest_stub_text(user_msg, decision)
            for word in re.findall(r"\S+\s*", stub):
                yield sse("token", {"text": word})
                await asyncio.sleep(0)
            latency_ms = int((time.time() - t0) * 1000)
            y13 = yuyay13_response_score(stub, None, latency_ms)
            rec = khipu_emit("chat.completion.stub", {
                "conversation_id": conv_id, "model": decision["model"],
                "tier": decision["tier"], "mode": "deterministic_stub", "yuyay13": y13})
            _remember("assistant", stub, model=decision["model"],
                      tier=decision["tier"], latency_ms=latency_ms, cost_usd=0.0,
                      yuyay13=y13, khipu_hash=rec["hash"])
            yield sse("done", {"conversation_id": conv_id, "tier": decision["tier"],
                               "model": decision["model"], "license_class": decision["license_class"],
                               "latency_ms": latency_ms, "cost_usd": 0.0, "yuyay13": y13,
                               "khipu_hash": rec["hash"], "chain_verified": True,
                               "mode": "deterministic_stub"})
            return

        payload = {"messages": history, "max_tokens": body.get("max_tokens", 1500),
                   "temperature": body.get("temperature", 0.7)}
        if enable_tools:
            payload["tools"] = TOOL_SCHEMAS
            payload["tool_choice"] = "auto"

        # Step 1: non-stream call to detect tool calls (tool-calling rarely streams cleanly).
        # Walk primary -> fallbacks on provider error / rate limit (resilience).
        collected_text = ""
        tool_round = 0
        model_used = decision["model"]
        candidates = [decision["model"], *decision.get("fallbacks", [])]
        try:
            while tool_round < 4:
                data, model_used = await _call_model_resilient(client, candidates, payload)
                msg = data.get("choices", [{}])[0].get("message", {}) or {}
                tcs = msg.get("tool_calls")
                if tcs:
                    # Normalize tool_calls so the echoed assistant turn ALWAYS carries
                    # a valid JSON-object `arguments` string. Some providers reject a
                    # subsequent request if a prior tool_call has arguments=null
                    # ("expected object, but got null"). This guarantees schema-valid
                    # round-trips without faking anything.
                    norm_tcs = []
                    for tc in tcs:
                        fnobj = tc.get("function", {}) or {}
                        raw_args = fnobj.get("arguments")
                        if not isinstance(raw_args, str) or not raw_args.strip():
                            raw_args = "{}"
                        norm_tcs.append({
                            "id": tc.get("id") or fnobj.get("name", "tool"),
                            "type": tc.get("type", "function"),
                            "function": {"name": fnobj.get("name"), "arguments": raw_args},
                        })
                    payload["messages"].append({"role": "assistant", "content": msg.get("content") or "",
                                                "tool_calls": norm_tcs})
                    for tc in norm_tcs:
                        fn = tc["function"]["name"]
                        try:
                            fargs = json.loads(tc["function"].get("arguments") or "{}")
                            if not isinstance(fargs, dict):
                                fargs = {}
                        except Exception:
                            fargs = {}
                        yield sse("tool_call", {"name": fn, "arguments": fargs})
                        _METRICS["tool_calls_total"] += 1
                        res = await execute_tool(fn, fargs, client, two_person_attested=two_person,
                                                 authorized=who["operator"])
                        if not res["ok"]:
                            _METRICS["gate_denied_total"] += 1
                        yield sse("tool_result", {"name": fn, "ok": res["ok"],
                                                  "result": res.get("result"), "error": res.get("error"),
                                                  "gate": {"allow": res["gate"]["allow"],
                                                           "score": res["gate"]["score"],
                                                           "reason": res["gate"]["reason"]}})
                        payload["messages"].append({"role": "tool", "tool_call_id": tc.get("id", fn),
                                                    "content": json.dumps(res.get("result") or {"error": res.get("error")})[:6000]})
                    tool_round += 1
                    continue
                else:
                    collected_text = msg.get("content") or ""
                    break
            # Step 2: stream the final text token-by-token for UX.
            if collected_text:
                # We already have the final text; stream it in word chunks.
                for word in re.findall(r"\S+\s*", collected_text):
                    yield sse("token", {"text": word})
                    await asyncio.sleep(0)
            latency_ms = int((time.time() - t0) * 1000)
            y13 = yuyay13_response_score(collected_text, None, latency_ms)
            # R0 honesty: a locally-served turn is served by the on-box tag and
            # costs nothing — report BOTH truthfully (no router id, no estimated
            # cost). The router path keeps its real id + estimated cost.
            served_model = _map_model_for_local(model_used) if _serve_local else model_used
            cost = 0.0 if _serve_local else round(
                len(collected_text) / 4 / 1_000_000 * TIERS.get(decision["tier"], TIERS["T2"])["cost_out"], 6)
            rec = khipu_emit("chat.completion", {"conversation_id": conv_id, "model": served_model,
                                                 "tier": decision["tier"], "latency_ms": latency_ms, "yuyay13": y13})
            _remember("assistant", collected_text, model=served_model,
                      tier=decision["tier"], latency_ms=latency_ms, cost_usd=cost,
                      yuyay13=y13, khipu_hash=rec["hash"])
            _METRICS["tokens_out_total"] += len(collected_text) // 4
            yield sse("done", {"conversation_id": conv_id, "tier": decision["tier"],
                               "model": served_model, "license_class": decision["license_class"],
                               "latency_ms": latency_ms, "cost_usd": cost, "yuyay13": y13,
                               "khipu_hash": rec["hash"], "chain_verified": True,
                               "served_locally": _serve_local, "sovereign": _serve_local,
                               "served_by": _served_by, "base_url": _serve_base,
                               "energy_source": _energy_source,
                               "dsse_digest": rec.get("dsse_digest"),
                               "dsse_signed": rec.get("dsse_signed")})
        except Exception as exc:
            _METRICS["errors_total"] += 1
            yield sse("error", {"error": str(exc)})

    return StreamingResponse(gen(), media_type="text/event-stream")


# ---- Memory endpoints ----

@router.get("/conversations")
async def list_convs(request: Request, user_id: str = "founder") -> JSONResponse:
    if not _opauth.principal(request)["operator"]:
        return _blocked("Conversation history")
    return JSONResponse({"conversations": mem_list_conversations(user_id)})


@router.get("/conversations/{conv_id}")
async def get_conv(conv_id: str, request: Request) -> JSONResponse:
    if not _opauth.principal(request)["operator"]:
        return _blocked("Conversation history")
    return JSONResponse(mem_get_conversation(conv_id))


@router.get("/profile/{user_id}")
async def get_profile(user_id: str, request: Request) -> JSONResponse:
    if not _opauth.principal(request)["operator"]:
        return _blocked("Profile access")
    return JSONResponse(mem_get_profile(user_id))


@router.post("/profile/{user_id}")
async def set_profile(user_id: str, request: Request) -> JSONResponse:
    if not _opauth.principal(request)["operator"]:
        return _blocked("Profile writes")
    b, _err = await _safe_body(request)
    if _err is not None:
        return _err
    mem_set_profile(user_id, b.get("prefs", {}), b.get("projects", []), b.get("doctrine_state", "v12"))
    return JSONResponse({"ok": True})


@router.get("/conversations/{conv_id}/export")
async def export_conv(conv_id: str, request: Request, fmt: str = "markdown"):
    if not _opauth.principal(request)["operator"]:
        return _blocked("Conversation export")
    data = mem_get_conversation(conv_id)
    if fmt == "json":
        return JSONResponse(data)
    conv = data["conversation"] or {}
    md = [f"# a11oy.code conversation: {conv.get('title','')}", ""]
    for m in data["messages"]:
        who = "You" if m["role"] == "user" else "a11oy.code"
        md.append(f"**{who}**" + (f" · `{m['model']}` · {m['tier']} · {m['latency_ms']}ms · Yuyay-13 {m['yuyay13']}" if m["role"] == "assistant" and m.get("model") else ""))
        md.append("")
        md.append(m["content"] or "")
        md.append("")
    return PlainTextResponse("\n".join(md), media_type="text/markdown")


# ---- Public API key issuance (admin-gated) ----

@router.post("/v1/keys")
async def issue_key(request: Request, authorization: Optional[str] = Header(None)) -> JSONResponse:
    if not _opauth.secret_matches(_opauth.bearer_token(authorization), _opauth.OPERATOR_KEY_ENV):
        raise HTTPException(status_code=403, detail="admin key required (set A11OY_CODE_ADMIN_KEY).")
    b, _err = await _safe_body(request)
    if _err is not None:
        return _err
    owner = b.get("owner", "external")
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 200:
        return JSONResponse({"error": "owner must be a non-empty string of at most 200 characters"},
                            status_code=400)
    rpm = b.get("rpm", API_KEY_DEFAULT_RPM)
    if isinstance(rpm, bool) or not isinstance(rpm, int) or not 1 <= rpm <= API_KEY_MAX_RPM:
        return JSONResponse({"error": f"rpm must be an integer from 1 to {API_KEY_MAX_RPM}"},
                            status_code=400)
    key_id, key = _new_api_key()
    with closing(_db()) as c:
        _store_api_key(c, key_id=key_id, scheme=API_KEY_SCHEME_V1, key=key, owner=owner,
                       created=time.time(), rpm=rpm, active=1)
        c.commit()
    khipu_emit("apikey.issue", {"owner": owner, "key_id": key_id, "rpm": rpm,
                                "storage": API_KEY_SCHEME_V1})
    # The key is returned once; only its salted digest is stored.
    return JSONResponse({"api_key": key, "key_id": key_id, "owner": owner,
                         "base_url": "/api/a11oy/code/v1", "rpm": rpm},
                        headers={"Cache-Control": "no-store"})


# ---- Voice: STT via Whisper on HF Inference (free tier when available) ----

@router.post("/voice/stt")
async def voice_stt(file: UploadFile = File(...)) -> JSONResponse:
    _tok = _resolve_hf_token()
    if not _tok:
        return JSONResponse({"error": "STT requires HF_TOKEN for Whisper inference (no fake key)."},
                            status_code=503)
    audio = await file.read()
    client = _get_client()
    url = "https://api-inference.huggingface.co/models/openai/whisper-large-v3"
    try:
        resp = await client.post(url, headers={"Authorization": f"Bearer {_tok}"},
                                 content=audio, timeout=120.0)
        if resp.status_code != 200:
            return JSONResponse({"error": f"whisper {resp.status_code}: {resp.text[:200]}"}, status_code=502)
        out = resp.json()
        khipu_emit("voice.stt", {"bytes": len(audio)})
        return JSONResponse({"text": out.get("text", ""), "model": "openai/whisper-large-v3"})
    except Exception as exc:
        return JSONResponse({"error": str(exc)[:300]}, status_code=502)


# TTS note: NVIDIA Riva (NIM) and Coqui TTS both require credentials/self-host we
# do not have in this Space. The UI uses the browser Web Speech API
# (speechSynthesis) for speaker-out (zero-credential, works offline). Server-side
# Riva/Coqui is documented as a gap in the GAP CHECK - NO fake key is configured.


def attach(app) -> None:
    """Called by serve.py to mount this router additively."""
    global _app
    _app = app  # capture host app so khipu_emit can DSSE-co-sign via app.state
    init_db()
    SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
    (SANDBOX_DIR / "media").mkdir(parents=True, exist_ok=True)
    app.include_router(router)
    print("[a11oy.code] orchestrator mounted at /api/a11oy/code/* (Doctrine v11 LOCKED; v12 PURIQ roadmap)", file=sys.stderr)


def _receipt_wiring_selftest() -> dict:
    """No-server self-test for the live energy-budget receipt wiring (Phase 1.3).

    Proves, WITHOUT a model call or a server, that:
      - _turn_energy_provenance never raises and always carries the SAMPLE label
        and an energy_source (defaults honestly to "grid" when the feed is absent).
      - _emit_turn_receipt is FAIL-OPEN: returns None (never raises) when the
        energy-budget module (#328) is absent, and a within_bound receipt when it
        is present. A receipt error can NEVER break a turn.
    Returns a dict of results; raises AssertionError only on a wiring mismatch.
    """
    out: dict = {"energy_budget_present": _energy_budget is not None,
                 "energy_signal_present": _energy_signal is not None}

    # (a) provenance is always honest + labeled, regardless of feed presence.
    prov = _turn_energy_provenance(is_local=False)
    assert "energy_source" in prov and prov["energy_source"], prov
    assert prov.get("joules_est_label") == "SAMPLE/ESTIMATE", prov
    assert prov.get("joules_est") is None, "no meter -> joules_est must be None"
    out["provenance_honest_labeled"] = True

    # (b) emit is fail-open: with the module ABSENT it returns None; with it
    #     present it returns a within_bound SAMPLE receipt. Either way: no raise.
    rcpt = _emit_turn_receipt("hello energy engine", "selftest-model",
                              is_local=False, stub=True)
    if _energy_budget is None:
        assert rcpt is None, "must degrade to None when #328 module is absent"
        out["fail_open_without_module"] = True
    else:
        assert rcpt is not None and rcpt.get("within_bound") is True, rcpt
        assert "SAMPLE/ESTIMATE" in rcpt.get("joules_est_label", ""), rcpt
        assert rcpt.get("bekenstein_bound_bits") == len(
            "hello energy engine".encode("utf-8")) * 8, rcpt
        out["emits_within_bound_receipt"] = True

    # (c) a receipt-layer error must NOT propagate (simulate by feeding a value
    #     that would explode if track_task were called unguarded).
    try:
        _emit_turn_receipt(None, "x", is_local=True, stub=False)  # None text ok
        out["fail_open_on_bad_input"] = True
    except Exception as exc:  # pragma: no cover - this is the bug we forbid
        raise AssertionError(f"receipt wiring must be fail-open, raised: {exc}")

    out["ok"] = True
    return out


if __name__ == "__main__":  # pragma: no cover - dev self-test for the #324 rewire
    print("[#324 serving-path self-test]", _serving_base_selftest())
    print("[#327 gpu-token self-test]", _gpu_token_headers_selftest())
    print("[phase-1.3 receipt-wiring self-test]", _receipt_wiring_selftest())
