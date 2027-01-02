#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""
ollama_voter.py — ensemble voters served by an operator-configured Ollama endpoint.

Kimi K3.1 Pro and Nemotron 3.5 Super run as Ollama cloud models. Two routes,
checked in this order:

``A11OY_OLLAMA_URL``  an Ollama server the operator runs, usually reached over
                      the operator's tailnet (``kimi-k3.1-pro:cloud``,
                      ``nemotron-3.5-super:cloud``).
``OLLAMA_API_KEY``    the Ollama Cloud API at ``https://ollama.com`` with the
                      plain model names, for a host off the tailnet such as the
                      hosted Space. The key is sent only to that origin, never
                      to the operator URL.

No other address is built into served code. The operator URL wins whenever
``BaseVoter`` counts it as set, so the route taken matches the ``env_var_used``
a vote records; a blank or malformed one is an error, not a switch to the key.

A11OY_OLLAMA_ALLOW_CLOUD must be exactly "1" before any request on either
route. An endpoint or a key alone grants no cloud budget. These voters remain
BLOCKED through a11oy. The served ``/api/a11oy/v4/agent/ask`` route refuses
every non-sovereign voter until hard budget and concurrency admission exists.
Calling ``vote()`` directly is an operator-side library path. The hosted Space
joins no tailnet, so there only the ``OLLAMA_API_KEY`` route can reach a model.

It never fabricates text. An empty, cut-off or non-final answer, a reply naming a
different model, a redirect, a non-200 status, a compressed, oversized or
malformed body, a JSON object with duplicate keys, or a reply that does not
finish within ``TIMEOUT_SECONDS`` is an error, not a vote, on either route.
The size bound is enforced while the body streams in, and proxy environment
variables are not used. A literal link-local, unspecified or multicast operator
address is refused; a host name is not resolved here, because only the
operator sets the endpoint.

Request answer-only generation from both cloud models. Ollama counts thinking
against ``num_predict``. Providers may ignore the request, so an empty or
truncated reply still fails without a retry or a larger token budget.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

import httpx

from .base_voter import OLLAMA_HTTP_STATUSES, BaseVoter, VoterResponseError, token_usage

OLLAMA_URL_ENV = "A11OY_OLLAMA_URL"
OLLAMA_API_KEY_ENV = "OLLAMA_API_KEY"
ALLOW_CLOUD_ENV = "A11OY_OLLAMA_ALLOW_CLOUD"
OLLAMA_CLOUD_CHAT_URL = "https://ollama.com/api/chat"
CLOUD_SUFFIX = ":cloud"
MAX_RESPONSE_BYTES = 1_000_000

# /api/chat returns a single assistant message. A second result envelope
# must never be interpreted as a vote, even if its value is empty.
_CONFLICTING_FIELDS = frozenset({
    "error", "refusal", "function_call", "tool_request", "tool_requests",
    "choices", "delta", "response", "text", "output",
})
_ROOT_CONFLICTS = _CONFLICTING_FIELDS | {"content", "tool_calls", "images"}
_MESSAGE_CONFLICTS = _CONFLICTING_FIELDS | {"message"}


def _http_response_issue(status: object) -> Optional[str]:
    """Only a known integer HTTP status can supply a receipt code."""
    if type(status) is int and status in OLLAMA_HTTP_STATUSES:
        return f"OLLAMA_HTTP_{status}"
    return None


def ollama_chat_url(raw: str) -> str:
    """Return the ``/api/chat`` URL for an operator-supplied Ollama base URL.

    Only http(s) with a host is accepted, and the URL may not carry
    credentials, a query or a fragment. A path prefix (for example a
    reverse-proxy mount) is kept.
    """
    value = (raw or "").strip()
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{OLLAMA_URL_ENV} must be an http(s) URL with a host")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError(
            f"{OLLAMA_URL_ENV} must not carry credentials, a query or a fragment"
        )
    try:
        address = ipaddress.ip_address(parts.hostname)
    except ValueError:
        address = None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address is not None and (
        address.is_link_local or address.is_unspecified or address.is_multicast
    ):
        raise ValueError(
            f"{OLLAMA_URL_ENV} must not name a link-local, unspecified or multicast address"
        )
    path = parts.path.rstrip("/")
    if path.endswith("/api/chat"):
        return f"{parts.scheme}://{parts.netloc}{path}"
    return f"{parts.scheme}://{parts.netloc}{path}/api/chat"


def _clip(value: Any, limit: int = 80) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _object_without_duplicate_keys(pairs: List[Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise VoterResponseError("REPLY_INVALID", "duplicate key in Ollama response")
        out[key] = value
    return out


class OllamaChatVoter(BaseVoter):
    """Shared transport for voters whose model is served by Ollama ``/api/chat``."""

    ENV_VARS = [OLLAMA_URL_ENV, OLLAMA_API_KEY_ENV]
    PROVIDER = "Ollama (operator endpoint or Ollama Cloud)"
    LICENSE = "UNVERIFIED: see the model's own card"
    CONTEXT_WINDOW = None  # set per voter from a measured /api/show reading
    TIMEOUT_SECONDS = 120.0

    # Test seam: when set, requests go through this transport instead of the network.
    _transport: Optional[httpx.AsyncBaseTransport] = None

    def is_available(self) -> bool:
        return super().is_available() and os.environ.get(ALLOW_CLOUD_ENV) == "1"

    def unavailable_reason(self) -> str:
        # The generic text names only ENV_VARS; setting those alone would not
        # activate this voter, so name the opt-in whenever it is not satisfied.
        if os.environ.get(ALLOW_CLOUD_ENV) == "1":
            return super().unavailable_reason()
        route_env = self._active_env_var()
        if route_env is not None:
            return (
                f'cloud_opt_in_absent — {ALLOW_CLOUD_ENV} is not "1"; '
                f"{route_env} alone grants no cloud budget, so no request was sent."
            )
        return (
            f"token_not_present — none of {self.ENV_VARS} found in runtime env, "
            f'and {ALLOW_CLOUD_ENV} is not "1"; set one of those and set '
            f'{ALLOW_CLOUD_ENV}="1" to activate this voter.'
        )

    def metadata(self) -> Dict[str, Any]:
        result = super().metadata()
        if super().is_available() and not self.is_available():
            result["status"] = "blocked"
        return result

    def accepted_model_names(self) -> Set[str]:
        """Model names Ollama may report for this voter's request."""
        names = {self.MODEL_ID}
        if self.MODEL_ID.endswith(CLOUD_SUFFIX):
            names.add(self.MODEL_ID.removesuffix(CLOUD_SUFFIX))
        return names

    def route(self) -> Tuple[str, Dict[str, str], str]:
        """Return (url, headers, model) for the first configured route.

        "Set" means what ``BaseVoter`` means, a non-empty value. The API key is
        only ever sent to ``OLLAMA_CLOUD_CHAT_URL``.
        """
        if os.environ.get(OLLAMA_URL_ENV):
            return ollama_chat_url(os.environ[OLLAMA_URL_ENV]), {}, self.MODEL_ID
        key = (os.environ.get(OLLAMA_API_KEY_ENV) or "").strip()
        if not key:
            raise RuntimeError(f"{OLLAMA_API_KEY_ENV} is blank")
        model = self.MODEL_ID.removesuffix(CLOUD_SUFFIX)
        return OLLAMA_CLOUD_CHAT_URL, {"Authorization": f"Bearer {key}"}, model

    async def _call(
        self,
        prompt: str,
        system: Optional[str] = None,
        max_tokens: int = 512,
        temperature: float = 0.7,
        **kwargs: Any,
    ) -> str:
        text, _ = await self._call_with_usage(
            prompt=prompt, system=system, max_tokens=max_tokens, temperature=temperature, **kwargs
        )
        return text

    async def _call_with_usage(
        self,
        prompt: str,
        system: Optional[str] = None,
        max_tokens: int = 512,
        temperature: float = 0.7,
        **kwargs: Any,
    ) -> tuple[str, Optional[Dict[str, int]]]:
        if os.environ.get(ALLOW_CLOUD_ENV) != "1":
            raise RuntimeError("Cloud model requests are disabled by operator policy")
        url, headers, model = self.route()
        # Enforce VOTER_INPUT_SCHEMA at the direct caller boundary as well.
        if not isinstance(prompt, str) or not 1 <= len(prompt) <= 4096:
            raise ValueError("Invalid prompt length")
        if system is not None and (not isinstance(system, str) or len(system) > 1024):
            raise ValueError("Invalid system prompt")
        if type(max_tokens) is not int or not 1 <= max_tokens <= 8192:
            raise ValueError("max_tokens must be an integer from 1 to 8192")
        if type(temperature) not in (float, int) or not 0 <= temperature <= 2:
            raise ValueError("temperature must be a number from 0 to 2")
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "think": False,
            "options": {"num_predict": max_tokens, "temperature": float(temperature)},
        }

        self._configure_request(payload)
        try:
            raw = await asyncio.wait_for(
                self._post(url, payload, headers), timeout=self.TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            raise TimeoutError(
                f"Ollama gave no complete reply within {self.TIMEOUT_SECONDS:g} s"
            ) from None
        try:
            body = json.loads(raw, object_pairs_hook=_object_without_duplicate_keys)
        except (ValueError, RecursionError):
            raise VoterResponseError("REPLY_INVALID", "Invalid Ollama JSON response") from None
        if not isinstance(body, dict):
            raise VoterResponseError("REPLY_INVALID", "Ollama response is not a JSON object")

        served = body.get("model")
        if served not in self.accepted_model_names():
            raise RuntimeError(f"Ollama served {_clip(served)}, not {self.MODEL_ID!r}")
        if body.get("done") is not True:
            raise VoterResponseError("REPLY_INVALID", "Ollama returned a non-final reply (done is not true)")

        message = body.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise VoterResponseError("REPLY_INVALID", "Ollama did not return an assistant message")
        # Ollama can include empty lists and private reasoning alongside the
        # final text. Only the assistant's content is eligible for aggregation.
        if (not _ROOT_CONFLICTS.isdisjoint(body)
                or not _MESSAGE_CONFLICTS.isdisjoint(message)
                or any(message.get(key) not in (None, []) for key in ("images", "tool_calls"))):
            raise VoterResponseError("REPLY_INVALID", "Ollama did not return a standalone text answer")
        content = message.get("content")
        done_reason = body.get("done_reason")
        # A length stop can consume the entire budget before any text exists.
        # Never copy an unexpected finish marker into the failure record.
        if done_reason == "length":
            raise VoterResponseError(
                "REPLY_TRUNCATED",
                "The answer was cut off at the token budget (done_reason='length')"
                if isinstance(content, str) and content.strip()
                else "Ollama returned no answer text (done_reason='length')",
            )
        if done_reason != "stop":
            raise VoterResponseError("REPLY_INVALID", "Ollama did not report a normal stop")
        if content is not None and not isinstance(content, str):
            raise VoterResponseError("REPLY_INVALID", "Ollama content is not text")
        if not content or not content.strip():
            raise VoterResponseError("REPLY_EMPTY", "Ollama returned no answer text")
        # JSON escapes can encode lone surrogates that cannot be serialized
        # by the downstream UTF-8 response or receipt writer.
        try:
            content.encode("utf-8")
        except UnicodeEncodeError:
            raise VoterResponseError("REPLY_INVALID", "Ollama answer is not valid UTF-8 text") from None
        # Keep counters with this response. Registry voters are shared between requests.
        return content.strip(), token_usage(body.get("prompt_eval_count"), body.get("eval_count"))

    def _configure_request(self, payload: Dict[str, Any]) -> None:
        """Optional per-voter settings for the current request only."""

    async def _post(
        self, url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None
    ) -> bytes:
        # trust_env=False: the endpoint is the operator's own server or Ollama
        # Cloud, so proxy variables in the process environment must not reroute
        # the prompt or the key.
        async with httpx.AsyncClient(
            timeout=self.TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as client:
            async with client.stream(
                "POST", url, json=payload, headers={**(headers or {}), "Accept-Encoding": "identity"}
            ) as resp:
                if resp.status_code != 200:
                    message = f"Ollama returned HTTP {resp.status_code}"
                    issue = _http_response_issue(resp.status_code)
                    if issue is not None:
                        raise VoterResponseError(issue, message)
                    raise RuntimeError(message)
                encoding = resp.headers.get("Content-Encoding", "").strip().lower()
                if encoding not in ("", "identity"):
                    raise RuntimeError("Ollama reply is encoded; only identity is accepted")
                declared = resp.headers.get("Content-Length")
                if declared is not None:
                    if not declared.strip().isdigit():
                        raise RuntimeError("Ollama sent an invalid Content-Length")
                    if int(declared) > MAX_RESPONSE_BYTES:
                        raise RuntimeError("Ollama response exceeds the size bound")
                raw = bytearray()
                # Only identity reaches this point, so aiter_bytes decompresses nothing.
                async for chunk in resp.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE_BYTES:
                        raise RuntimeError("Ollama response exceeds the size bound")
                return bytes(raw)


class NemotronCPUReader(OllamaChatVoter):
    """Explicit operator-only reviewer. No registry entry or cloud fallback."""

    VOTER_ID = "szl-nemotron-manual"
    MODEL_ID = "szl-nemotron-manual:cpu"
    ENV_VARS = [OLLAMA_URL_ENV]
    PROVIDER = "Ollama (loopback CPU)"
    CONTEXT_WINDOW = 4096
    _URL = "http://127.0.0.1:11434/api/chat"

    def route(self) -> Tuple[str, Dict[str, str], str]:
        if ollama_chat_url(os.environ.get(OLLAMA_URL_ENV, "")) != self._URL:
            raise ValueError("CPU review requires the local Ollama endpoint")
        return self._URL, {}, self.MODEL_ID

    async def preflight(self) -> bool:
        if not self.is_available():
            return False
        url, _, model = self.route()
        async with httpx.AsyncClient(transport=self._transport, timeout=5.0,
                                     trust_env=False, follow_redirects=False) as client:
            async with client.stream("GET", url.removesuffix("chat") + "tags",
                                     headers={"Accept-Encoding": "identity"}) as response:
                if (response.status_code != 200 or
                        response.headers.get("content-encoding", "identity").lower() != "identity"):
                    return False
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                        return False
                    data.extend(chunk)
        tags = json.loads(data, object_pairs_hook=_object_without_duplicate_keys)
        if not isinstance(tags, dict) or not isinstance(tags.get("models"), list):
            return False
        matches = [m for m in tags["models"] if isinstance(m, dict) and m.get("name") == model]
        return (len(matches) == 1 and not matches[0].get("remote_host")
                and not matches[0].get("remote_model")
                and matches[0].get("model", model) == model)

    def _configure_request(self, payload: Dict[str, Any]) -> None:
        checks = ("task", "correctness", "boundaries", "tests")
        scores = {"type": "object", "additionalProperties": False, "required": list(checks),
                  "properties": {k: {"type": "number", "minimum": 0, "maximum": 1}
                                 for k in checks}}
        payload["format"] = {"type": "object", "additionalProperties": False,
                             "required": ["scores"], "properties": {"scores": scores}}
        opts = payload["options"]
        opts.update(num_gpu=0, num_thread=4, num_ctx=self.CONTEXT_WINDOW,
                    num_predict=min(opts["num_predict"], 256))


class KimiK31ProVoter(OllamaChatVoter):
    """Kimi K3.1 Pro (Moonshot AI), served as an Ollama cloud model."""

    VOTER_ID = "kimi-k3.1-pro"
    MODEL_ID = "kimi-k3.1-pro:cloud"
    CONTEXT_WINDOW = 1048576  # MEASURED 2026-12-28: Ollama 0.40.11 /api/show


class Nemotron35SuperVoter(OllamaChatVoter):
    """Nemotron 3.5 Super (NVIDIA), served as an Ollama cloud model."""

    VOTER_ID = "nemotron-3.5-super"
    MODEL_ID = "nemotron-3.5-super:cloud"
    CONTEXT_WINDOW = 262144  # MEASURED 2026-12-28: Ollama 0.40.11 /api/show


class Nemotron3UltraVoter(OllamaChatVoter):
    """Explicit coding reviewer only. Kept out of the public voter registry."""

    VOTER_ID = "nemotron-3-ultra"
    MODEL_ID = "nemotron-3-ultra:cloud"
