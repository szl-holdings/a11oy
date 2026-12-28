#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""
ollama_voter.py — ensemble voters served by an operator-configured Ollama endpoint.

Kimi K3.1 Pro and Nemotron 3.5 Super run as Ollama cloud models
(``kimi-k3.1-pro:cloud`` and ``nemotron-3.5-super:cloud``) behind an Ollama
server the operator runs, usually reached over the operator's tailnet. The
endpoint comes only from ``A11OY_OLLAMA_URL``; no address is built into served
code.

Off by default, like every other voter: a voter runs only when a caller lists
its voter_id and ``A11OY_OLLAMA_URL`` is set. It never fabricates text. An
empty answer, a reply naming a different model, a redirect, a non-200 status,
an oversized or malformed body, or a JSON object with duplicate keys is an
error, not a vote.

Both models reason before answering. Ollama counts that reasoning against
``num_predict``, so a small ``max_tokens`` can end with no answer text; that is
reported as an error naming the cause instead of being passed on as a vote.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlsplit

import httpx

from .base_voter import BaseVoter

OLLAMA_URL_ENV = "A11OY_OLLAMA_URL"
MAX_RESPONSE_BYTES = 1_000_000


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
    path = parts.path.rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{path}/api/chat"


def _object_without_duplicate_keys(pairs: List[Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r} in Ollama response")
        out[key] = value
    return out


class OllamaChatVoter(BaseVoter):
    """Shared transport for voters whose model is served by Ollama ``/api/chat``."""

    ENV_VARS = [OLLAMA_URL_ENV]
    PROVIDER = "Ollama (operator-configured endpoint)"
    LICENSE = "UNVERIFIED: see the model's own card"
    CONTEXT_WINDOW = None  # UNKNOWN: not published in this registry
    TIMEOUT_SECONDS = 120.0

    # Test seam: when set, requests go through this transport instead of the network.
    _transport: Optional[httpx.AsyncBaseTransport] = None

    def accepted_model_names(self) -> Set[str]:
        """Model names Ollama may report for this voter's request."""
        names = {self.MODEL_ID}
        if self.MODEL_ID.endswith(":cloud"):
            names.add(self.MODEL_ID[: -len(":cloud")])
        return names

    async def _call(
        self,
        prompt: str,
        system: Optional[str] = None,
        max_tokens: int = 512,
        temperature: float = 0.7,
        **kwargs: Any,
    ) -> str:
        url = ollama_chat_url(os.environ.get(OLLAMA_URL_ENV, ""))
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": self.MODEL_ID,
            "messages": messages,
            "stream": False,
            "options": {"num_predict": int(max_tokens), "temperature": float(temperature)},
        }

        async with httpx.AsyncClient(
            timeout=self.TIMEOUT_SECONDS,
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            resp = await client.post(url, json=payload)

        if resp.status_code != 200:
            raise RuntimeError(f"Ollama returned HTTP {resp.status_code}")
        raw = resp.content
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RuntimeError("Ollama response exceeds the size bound")
        body = json.loads(raw, object_pairs_hook=_object_without_duplicate_keys)
        if not isinstance(body, dict):
            raise ValueError("Ollama response is not a JSON object")

        served = body.get("model")
        if served not in self.accepted_model_names():
            raise RuntimeError(f"Ollama served {served!r}, not {self.MODEL_ID!r}")

        message = body.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError(
                "Ollama returned no answer text "
                f"(done_reason={body.get('done_reason')!r}); the model may have "
                "spent the whole token budget reasoning, so raise max_tokens"
            )
        return content.strip()


class KimiK31ProVoter(OllamaChatVoter):
    """Kimi K3.1 Pro (Moonshot AI), served as an Ollama cloud model."""

    VOTER_ID = "kimi-k3.1-pro"
    MODEL_ID = "kimi-k3.1-pro:cloud"


class Nemotron35SuperVoter(OllamaChatVoter):
    """Nemotron 3.5 Super (NVIDIA), served as an Ollama cloud model."""

    VOTER_ID = "nemotron-3.5-super"
    MODEL_ID = "nemotron-3.5-super:cloud"
