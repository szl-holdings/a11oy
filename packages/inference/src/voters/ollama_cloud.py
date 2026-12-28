# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""
ollama_cloud.py — Ollama-served voters: Kimi K3.1 Pro and Nemotron 3.5 Super.

Two transports, chosen by which env var is present (first wins):

  OLLAMA_API_KEY  direct Ollama Cloud API at https://ollama.com (production).
                  The key is sent only to that origin, never to OLLAMA_HOST.
  OLLAMA_HOST     an Ollama daemon (development), e.g. 127.0.0.1:11434. The
                  daemon proxies cloud models, which it names "<model>:cloud".

Request shape and response fields were measured on 2026-12-28 against a live
Ollama 0.40.11 daemon: POST /api/chat with stream=false returns
message.content, done, done_reason and token counts. Model metadata comes from
that daemon's /api/show; neither model reports a license there, so LICENSE is
UNKNOWN rather than guessed.

Off by default like every voter: it runs only when listed in `voters` and one
of its env vars is set. An incomplete or empty reply raises, so the wrapper
reports status "error" instead of a fabricated answer.
"""

import os
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from .base_voter import BaseVoter

OLLAMA_CLOUD_ORIGIN = "https://ollama.com"
DEFAULT_DAEMON_PORT = 11434


def daemon_base_url(raw: str) -> str:
    """Normalise OLLAMA_HOST the way Ollama's own client reads it.

    Accepts "host", "host:port" or a full URL; defaults to http and port
    11434, and maps the 0.0.0.0 bind address to the loopback address.
    """
    value = raw.strip()
    if not value:
        raise ValueError("OLLAMA_HOST is empty")
    if "://" not in value:
        value = "http://" + value
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"OLLAMA_HOST scheme must be http or https, got {parts.scheme!r}")
    host = parts.hostname or ""
    if not host:
        raise ValueError("OLLAMA_HOST has no host")
    if host == "0.0.0.0":
        host = "127.0.0.1"
    port = parts.port
    if port is None and parts.scheme == "http":
        port = DEFAULT_DAEMON_PORT
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path.rstrip("/"), "", ""))


class OllamaChatVoter(BaseVoter):
    """Shared /api/chat transport for Ollama-served models."""

    ENV_VARS = ["OLLAMA_API_KEY", "OLLAMA_HOST"]
    LICENSE = "UNKNOWN (not reported by Ollama /api/show)"
    PROVIDER = "Ollama"
    OLLAMA_MODEL: str = ""  # the name the direct cloud API uses
    TIMEOUT_S: float = 90.0

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self.TIMEOUT_S)

    def _route(self) -> tuple[str, dict[str, str], str]:
        """Return (url, headers, model) for the first configured transport."""
        key = os.environ.get("OLLAMA_API_KEY", "").strip()
        if key:
            return (
                f"{OLLAMA_CLOUD_ORIGIN}/api/chat",
                {"Authorization": f"Bearer {key}"},
                self.OLLAMA_MODEL,
            )
        base = daemon_base_url(os.environ.get("OLLAMA_HOST", ""))
        return f"{base}/api/chat", {}, f"{self.OLLAMA_MODEL}:cloud"

    async def _call(
        self,
        prompt: str,
        system: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.7,
        **kwargs: Any,
    ) -> str:
        url, headers, model = self._route()
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            # A vote is the answer only; reasoning traces would add latency
            # and would not be scored by the aggregator.
            "think": False,
            "options": {"num_predict": max_tokens, "temperature": temperature},
        }
        async with self._client() as client:
            resp = await client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        if data.get("done") is not True:
            raise RuntimeError(
                f"incomplete Ollama response (done={data.get('done')!r}, "
                f"done_reason={data.get('done_reason')!r})"
            )
        text = ((data.get("message") or {}).get("content") or "").strip()
        if not text:
            raise RuntimeError("Ollama returned empty content")
        return text


class KimiK31ProOllamaVoter(OllamaChatVoter):
    VOTER_ID = "kimi-k3.1-pro-ollama"
    OLLAMA_MODEL = "kimi-k3.1-pro"
    MODEL_ID = "ollama/kimi-k3.1-pro"
    CONTEXT_WINDOW = 1048576  # /api/show context_length, 2026-12-28


class Nemotron35SuperOllamaVoter(OllamaChatVoter):
    VOTER_ID = "nemotron-3.5-super-ollama"
    OLLAMA_MODEL = "nemotron-3.5-super"
    MODEL_ID = "ollama/nemotron-3.5-super"
    CONTEXT_WINDOW = 262144  # /api/show context_length, 2026-12-28
