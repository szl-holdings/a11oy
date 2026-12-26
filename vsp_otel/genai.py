# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Secret-safe OpenTelemetry GenAI attribute and sampling contract.

Message content is never accepted into model span attributes. Callers may retain
structured, redacted governance events through their configured exporter.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any

CONTENT_CAPTURE_ENABLED = False
SEMCONV_SCHEMA_URL = "https://opentelemetry.io/schemas/1.42.0"
_SENSITIVE_KEY = re.compile(
    r"(authorization|api[-_]?key|secret|password|passwd|token|cookie|private[-_]?key|"
    r"prompt|completion|system[-_]?prompt|tool[-_]?arguments?|tool[-_]?results?|document)",
    re.IGNORECASE,
)
_MANDATORY_EVENTS = frozenset(
    {
        "policy.rejected",
        "authorization_receipt.invalid",
        "deployment.production",
        "provenance.verification_failed",
        "admission.rejected",
        "security.alert",
        "benchmark.run",
        "incident.trace",
    }
)


def redact(value: Any, *, key: str = "") -> Any:
    """Recursively remove secret-bearing values before telemetry export."""
    if _SENSITIVE_KEY.search(key):
        raw = repr(value).encode("utf-8", errors="replace")
        return f"[REDACTED sha256:{hashlib.sha256(raw).hexdigest()[:16]}]"
    if isinstance(value, Mapping):
        return {str(k): redact(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [redact(item, key=key) for item in value]
    if isinstance(value, str):
        # Catch common inline credentials even when a producer mislabeled the key.
        scrubbed = re.sub(
            r"(?i)\b(bearer|token|api[_-]?key|password)\s*[:=]\s*[^\s,;]+",
            r"\1=[REDACTED]",
            value,
        )
        scrubbed = re.sub(r"(?i)\b(bearer)\s+[^\s,;]+", r"\1 [REDACTED]", scrubbed)
        return scrubbed[:1024]
    return value


def _token_count(value: Any, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a non-negative integer")
    if value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _optional_text(value: Any, name: str) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not value or value != value.strip() or not value.isprintable():
        raise ValueError(f"{name} must be a non-empty, trimmed, printable string")


def _validate_genai_extensions(**kw: Any) -> None:
    """Fail-closed checks for OpenTelemetry GenAI usage and response attributes.

    Spec (open-telemetry/semantic-conventions-genai, client inference span):
    gen_ai.usage.input_tokens SHOULD include cached tokens, and
    gen_ai.usage.output_tokens SHOULD include reasoning tokens, so the
    breakdowns cannot exceed their totals and are never added again.
    When gen_ai.response.cached is true, usage token attributes are omitted.
    """
    for name in ("input_tokens", "output_tokens", "max_tokens", "cache_read_input_tokens",
                 "cache_write_input_tokens", "reasoning_output_tokens"):
        if kw[name] is not None:
            _token_count(kw[name], name)
    for name in ("stream", "response_cached"):
        if kw[name] is not None and not isinstance(kw[name], bool):
            raise ValueError(f"{name} must be a boolean")
    for name in ("response_model", "response_id", "conversation_id"):
        _optional_text(kw[name], name)
    reasons = kw["finish_reasons"]
    if reasons is not None:
        if isinstance(reasons, (str, bytes)) or not isinstance(reasons, Sequence) or not reasons:
            raise ValueError("finish_reasons must be a non-empty sequence of strings")
        for reason in reasons:
            if reason is None:
                raise ValueError("finish_reasons must be a non-empty sequence of strings")
            _optional_text(reason, "finish_reasons")
    usage_present = any(kw[n] is not None for n in (
        "input_tokens", "output_tokens", "cache_read_input_tokens",
        "cache_write_input_tokens", "reasoning_output_tokens"))
    if kw["response_cached"] is True and usage_present:
        raise ValueError("cached responses must not carry gen_ai.usage token attributes")
    cached_input = (kw["cache_read_input_tokens"] or 0) + (kw["cache_write_input_tokens"] or 0)
    if kw["input_tokens"] is not None and cached_input > kw["input_tokens"]:
        raise ValueError("cache reads and writes together cannot exceed input_tokens")
    if kw["reasoning_output_tokens"] is not None:
        if kw["output_tokens"] is None:
            raise ValueError("reasoning_output_tokens requires output_tokens")
        if kw["reasoning_output_tokens"] > kw["output_tokens"]:
            raise ValueError("reasoning_output_tokens cannot exceed output_tokens")


def model_attributes(
    *,
    operation: str,
    provider: str,
    model: str,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    output_type: str | None = None,
    correlation: Mapping[str, Any] | None = None,
    cache_read_input_tokens: int | None = None,
    cache_write_input_tokens: int | None = None,
    reasoning_output_tokens: int | None = None,
    finish_reasons: Sequence[str] | None = None,
    response_model: str | None = None,
    response_id: str | None = None,
    conversation_id: str | None = None,
    stream: bool | None = None,
    response_cached: bool | None = None,
) -> dict[str, Any]:
    """Return only semconv-safe model-call attributes; no message content."""
    if operation not in {
        "chat",
        "text_completion",
        "embeddings",
        "execute_tool",
        "invoke_agent",
        "create_agent",
        "generate_content",
    }:
        raise ValueError("unsupported gen_ai operation")
    if response_cached is not True and (input_tokens is None or output_tokens is None):
        raise ValueError("token counts are required unless response_cached is true")
    _validate_genai_extensions(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        max_tokens=max_tokens,
        cache_read_input_tokens=cache_read_input_tokens,
        cache_write_input_tokens=cache_write_input_tokens,
        reasoning_output_tokens=reasoning_output_tokens,
        finish_reasons=finish_reasons,
        response_model=response_model,
        response_id=response_id,
        conversation_id=conversation_id,
        stream=stream,
        response_cached=response_cached,
    )
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": operation,
        "gen_ai.provider.name": provider,
        "gen_ai.request.model": model,
    }
    # A full response-cache hit omits gen_ai.usage.* (semconv client inference span).
    if response_cached is not True:
        attrs["gen_ai.usage.input_tokens"] = input_tokens
        attrs["gen_ai.usage.output_tokens"] = output_tokens
    optional = {
        "gen_ai.request.max_tokens": max_tokens,
        "gen_ai.request.temperature": temperature,
        "gen_ai.output.type": output_type,
    }
    attrs.update({key: value for key, value in optional.items() if value is not None})
    extensions = {
        "gen_ai.usage.cache_read.input_tokens": cache_read_input_tokens,
        "gen_ai.usage.cache_write.input_tokens": cache_write_input_tokens,
        "gen_ai.usage.reasoning.output_tokens": reasoning_output_tokens,
        "gen_ai.response.finish_reasons": redact(finish_reasons),
        "gen_ai.response.model": redact(response_model),
        "gen_ai.response.id": redact(response_id),
        "gen_ai.conversation.id": redact(conversation_id),
        "gen_ai.request.stream": stream,
        "gen_ai.response.cached": response_cached,
    }
    attrs.update({key: value for key, value in extensions.items() if value is not None})
    for key, value in (correlation or {}).items():
        if key.startswith(("run.", "agent.", "action.", "policy.", "formal.", "artifact.", "attestation.", "model.", "serving.", "benchmark.", "deployment.")):
            attrs[key] = redact(value, key=key)
    return attrs


def sampling_decision(event_name: str, *, initial_production_validation: bool = False) -> str:
    """Preserve mandatory events; ordinary success may use tail sampling later."""
    if initial_production_validation or event_name in _MANDATORY_EVENTS:
        return "RECORD_AND_SAMPLE"
    return "TAIL_POLICY_ELIGIBLE"


def security_event(event_name: str, fields: Mapping[str, Any]) -> dict[str, Any]:
    """Build a structured redacted event that cannot carry authorization."""
    return {
        "event.name": event_name,
        "sampling.decision": sampling_decision(event_name),
        "authorization.effect": "NONE",
        "fields": redact(fields),
    }
