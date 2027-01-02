# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
# Doctrine v11 LOCKED 749/14/163. Λ = Conjecture 1 (NOT a theorem; 163 sorries).
# Authored by Yachay (CTO). DCO: Signed-off-by: Yachay <yachay@szlholdings.dev>
# Co-Authored-By: Perplexity Computer Agent
"""
base_voter.py — Abstract base class for all a11oy v4 multi-LLM ensemble voters.

Every voter MUST:
  - Declare a VOTER_ID (str), ENV_VARS (list[str]), LICENSE, PROVIDER, CONTEXT_WINDOW
  - Implement _call(prompt, **kwargs) -> str  (raw model text completion)
  - Never fabricate a response when unavailable; return {status: "unavailable"} instead.

Voter is OFF by default. Only activates when:
  1. Caller explicitly lists it in the `voters` field of /agent/ask
  2. At least one of its ENV_VARS is present in os.environ

Λ-aggregator: untouched (Conjecture 1, 163 sorries). Provenance entries appended.
"""
from __future__ import annotations

import abc
import asyncio
import os
import time
from typing import Any, Dict, List, Optional


# ---------------------------------------------------------------------------
# JSON Schema for voter input/output (additionalProperties: false)
# ---------------------------------------------------------------------------

VOTER_INPUT_SCHEMA: Dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "title": "VoterInput",
    "required": ["prompt"],
    "additionalProperties": False,
    "properties": {
        "prompt": {"type": "string", "minLength": 1, "maxLength": 4096,
                   "description": "The user prompt to route to this voter."},
        "system": {"type": "string", "maxLength": 1024,
                   "description": "Optional system prompt override."},
        "max_tokens": {"type": "integer", "default": 512, "minimum": 1, "maximum": 8192},
        "temperature": {"type": "number", "default": 0.7, "minimum": 0.0, "maximum": 2.0},
    },
}

# Per-counter bound in szl_spend_admission. Keep the voter package standalone.
MAX_USAGE_TOKENS = 10_000_000


def token_usage(input_tokens: Any, output_tokens: Any) -> Optional[Dict[str, int]]:
    """A complete pair of provider counters or unknown. Never estimate missing usage."""
    if (type(input_tokens) is not int or type(output_tokens) is not int
            or not 0 <= input_tokens <= MAX_USAGE_TOKENS
            or not 0 <= output_tokens <= MAX_USAGE_TOKENS):
        return None
    return {"input_tokens": input_tokens, "output_tokens": output_tokens}


OLLAMA_HTTP_STATUSES = (401, 403, 429, 503)
RESPONSE_ISSUES = (
    "REPLY_TRUNCATED", "REPLY_EMPTY", "REPLY_INVALID",
    *(f"OLLAMA_HTTP_{status}" for status in OLLAMA_HTTP_STATUSES),
)


class VoterResponseError(RuntimeError):
    """A provider response failed validation. The code is safe to record."""

    def __init__(self, code: str, message: str):
        if type(code) is not str or code not in RESPONSE_ISSUES:
            raise ValueError("unknown voter response issue")
        super().__init__(message)
        self.code = code


VOTER_OUTPUT_SCHEMA: Dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "title": "VoterOutput",
    "additionalProperties": False,
    "properties": {
        "voter_id": {"type": "string"},
        "status": {"type": "string", "enum": ["ok", "unavailable", "error"]},
        "text": {"type": ["string", "null"]},
        "reason": {"type": ["string", "null"]},
        "response_issue": {"type": "string", "enum": list(RESPONSE_ISSUES)},
        "latency_ms": {"type": ["number", "null"]},
        "usage": {
            "type": "object",
            "additionalProperties": False,
            "required": ["input_tokens", "output_tokens"],
            "properties": {
                key: {"type": "integer", "minimum": 0, "maximum": MAX_USAGE_TOKENS}
                for key in ("input_tokens", "output_tokens")
            },
        },
        "provenance": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "provider": {"type": "string"},
                "model_id": {"type": "string"},
                "license": {"type": "string"},
                "env_var_used": {"type": ["string", "null"]},
                "timestamp_utc": {"type": "string"},
            },
        },
    },
}


class BaseVoter(abc.ABC):
    """Abstract base voter for the a11oy v4 multi-LLM ensemble."""

    # Subclasses MUST override:
    VOTER_ID: str = ""
    ENV_VARS: List[str] = []  # First present one is used
    LICENSE: str = ""
    PROVIDER: str = ""
    CONTEXT_WINDOW: int = 4096
    MODEL_ID: str = ""
    BFCL_SCORE: Optional[str] = None  # UNKNOWN without model-bound benchmark evidence.

    def is_available(self) -> bool:
        """True iff at least one required env var is present."""
        return any(os.environ.get(v) for v in self.ENV_VARS)

    def unavailable_reason(self) -> str:
        """Why is_available() is False. Name env vars only, never their values.

        Override when is_available() checks more than ENV_VARS.
        """
        return (
            f"token_not_present — none of {self.ENV_VARS} found in runtime env; "
            "set the env var to activate this voter."
        )

    def _active_env_var(self) -> Optional[str]:
        """Return the first present env var name (not the value)."""
        for v in self.ENV_VARS:
            if os.environ.get(v):
                return v
        return None

    @abc.abstractmethod
    async def _call(
        self,
        prompt: str,
        system: Optional[str] = None,
        max_tokens: int = 512,
        temperature: float = 0.7,
        **kwargs: Any,
    ) -> str:
        """Perform the actual LLM call. Must return a non-empty string.
        Raise any exception on failure; the wrapper handles it.
        """
        ...

    async def _call_with_usage(self, **kwargs: Any) -> tuple[str, Optional[Dict[str, int]]]:
        """Keep the text-only contract for providers without usage data."""
        return await self._call(**kwargs), None

    async def vote(
        self,
        prompt: str,
        system: Optional[str] = None,
        max_tokens: int = 512,
        temperature: float = 0.7,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Entry point called by the aggregator. Never raises.

        If the env var is missing → returns {status: "unavailable"}.
        If the call fails    → returns {status: "error"}.
        If success           → returns {status: "ok", text: <str>}.
        """
        import datetime

        env_var_used = self._active_env_var()
        provenance = {
            "provider": self.PROVIDER,
            "model_id": self.MODEL_ID,
            "license": self.LICENSE,
            "env_var_used": env_var_used,
            "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
        }

        if not self.is_available():
            return {
                "voter_id": self.VOTER_ID,
                "status": "unavailable",
                "text": None,
                "reason": self.unavailable_reason(),
                "latency_ms": None,
                "provenance": provenance,
            }

        t0 = time.monotonic()
        try:
            text, usage = await self._call_with_usage(
                prompt=prompt,
                system=system,
                max_tokens=max_tokens,
                temperature=temperature,
                **kwargs,
            )
            return {
                "voter_id": self.VOTER_ID,
                "status": "ok",
                "text": text,
                **({"usage": usage} if usage is not None else {}),
                "reason": None,
                "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                "provenance": provenance,
            }
        except Exception as exc:
            return {
                "voter_id": self.VOTER_ID,
                "status": "error",
                "text": None,
                "reason": f"{type(exc).__name__}: {exc}",
                **({"response_issue": exc.code} if isinstance(exc, VoterResponseError) else {}),
                "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                "provenance": provenance,
            }

    def metadata(self) -> Dict[str, Any]:
        """Return voter metadata for /agent/voters endpoint."""
        avail = self.is_available()
        return {
            "voter_id": self.VOTER_ID,
            "status": "available" if avail else "token_required",
            "provider": self.PROVIDER,
            "license": self.LICENSE,
            "context_window": self.CONTEXT_WINDOW,
            "bfcl_score": self.BFCL_SCORE,
            "env_vars": self.ENV_VARS,
            "model_id": self.MODEL_ID,
        }
