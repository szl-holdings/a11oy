#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Isolated managed Agents API transport, unavailable until admission is wired.

No route imports this module. The admission verifier below deliberately denies
every request. Replacing it requires the governance, signer, budget, owner and
reconciliation integration described in docs/managed-codex-integration-proposal.md.
"""
import hashlib
import http.client
import json
import math
import re
from dataclasses import dataclass
from enum import Enum

_HOST = "api.openai.com"
_PATH = "/v1/agents/sessions"
_MAX_INPUT_BYTES = 8192
_MAX_RESPONSE_BYTES = 65536
_MODEL = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_SESSION = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_REQUEST_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


class Outcome(str, Enum):
    UNAVAILABLE = "UNAVAILABLE"
    UNCERTAIN = "UNCERTAIN"
    ACCEPTED = "ACCEPTED"


@dataclass(frozen=True)
class CreateResult:
    outcome: Outcome
    reason: str


def _verify_admission(capability, *, owner, request_digest):
    """Fail closed until a trusted verifier is integrated; never a bool flag."""
    return False


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("invalid number")


def create_session(*, capability, owner, request_id, input_text, model, spend_limit_cents,
                   timeout_seconds, api_key):
    """Perform one create attempt after trusted admission; no retries or raw output.

    ACCEPTED only means a strictly shaped create response was observed. The
    session ID is deliberately discarded: owner-bound persistence, reconciliation
    and retrieval are prerequisites for any usable product integration. The caller
    must supply a fresh, non-sensitive, canonical UUIDv4; format validation does
    not establish randomness or uniqueness.
    """
    unavailable = CreateResult(Outcome.UNAVAILABLE, "admission_or_input")
    if (not isinstance(owner, str) or not owner or len(owner) > 256
            or not isinstance(request_id, str) or _REQUEST_ID.fullmatch(request_id) is None
            or not isinstance(input_text, str) or not input_text.strip()
            or not isinstance(model, str) or _MODEL.fullmatch(model) is None
            or type(spend_limit_cents) is not int
            or not 1 <= spend_limit_cents <= 10000
            or type(timeout_seconds) not in (int, float)
            or not 0 < timeout_seconds <= 30 or not math.isfinite(timeout_seconds)
            or not isinstance(api_key, str) or not 1 <= len(api_key) <= 4096
            or any(ord(c) < 33 or ord(c) > 126 for c in api_key)):
        return unavailable
    try:
        if len(input_text.encode("utf-8")) > _MAX_INPUT_BYTES:
            return unavailable
        payload = json.dumps({
            "agent": {"model": model, "tools": [],
                      "multi_agent": {"enabled": False}},
            "environment": {"type": "none"},
            "metadata": {"request_id": request_id},
            "input": input_text,
            "spend_control": {"limit": spend_limit_cents},
            "stream": False,
        }, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        # Bind the prospective admission to the exact body and timeout.
        binding = hashlib.sha256(
            payload + b"\x00" + repr(timeout_seconds).encode("ascii")
        ).hexdigest()
        if _verify_admission(capability, owner=owner, request_digest=binding) is not True:
            return unavailable
    except Exception:
        return unavailable

    conn = None
    try:
        conn = http.client.HTTPSConnection(_HOST, timeout=timeout_seconds)
        conn.set_debuglevel(0)
        conn.request("POST", _PATH, body=payload, headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "OpenAI-Beta": "agents=v1",
        })
        response = conn.getresponse()
        if response.status != 201:
            return CreateResult(Outcome.UNCERTAIN, "provider_response")
        content_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            return CreateResult(Outcome.UNCERTAIN, "provider_response")
        declared = response.getheader("Content-Length")
        if declared is not None:
            if not declared.isascii() or not declared.isdigit() or int(declared) > _MAX_RESPONSE_BYTES:
                return CreateResult(Outcome.UNCERTAIN, "provider_response")
        body = response.read(_MAX_RESPONSE_BYTES + 1)
        if (len(body) > _MAX_RESPONSE_BYTES
                or (declared is not None and len(body) != int(declared))):
            return CreateResult(Outcome.UNCERTAIN, "provider_response")
        parsed = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object,
                            parse_constant=_invalid_constant)
        if not isinstance(parsed, dict):
            raise ValueError("invalid response")
        agent = parsed.get("agent")
        environment = parsed.get("environment")
        spend_control = parsed.get("spend_control")
        if (parsed.get("object") != "agent.session"
                or not isinstance(parsed.get("id"), str)
                or _SESSION.fullmatch(parsed["id"]) is None
                or not isinstance(environment, dict) or environment.get("type") != "none"
                or not isinstance(agent, dict) or agent.get("model") != model
                or agent.get("tools") != []
                or not isinstance(agent.get("multi_agent"), dict)
                or agent["multi_agent"].get("enabled") is not False
                or not isinstance(spend_control, dict)
                or type(spend_control.get("limit")) is not int
                or spend_control["limit"] != spend_limit_cents
                or parsed.get("required_actions") != []
                or not isinstance(parsed.get("status"), str)
                or parsed["status"] not in {"idle", "in_progress", "failed", "budget_reached"}):
            raise ValueError("invalid response")
        return CreateResult(Outcome.ACCEPTED, "create_observed")
    except Exception:
        # A request may have reached the provider even if no response was read.
        return CreateResult(Outcome.UNCERTAIN, "transport_or_response")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
