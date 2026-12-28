#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Two-model advisory council over one operator-configured Ollama endpoint.

Sends the same prompt to Kimi K3.1 Pro and Nemotron 3.5 Super and reports
whether their answers match. The result is advisory text for an operator: it
is never an admit, never a verdict, and no receipt is minted for it.

Both members are Ollama cloud tags, so the prompt leaves the machine. The
sensitivity classifier in szl_governance_gateway therefore runs first and a
RESTRICTED or SECRET prompt is refused before any request is made.

Operator tool only. It registers no route and reads one environment variable,
SZL_OLLAMA_COUNCIL_URL (for example http://127.0.0.1:11434). Unset means
UNAVAILABLE, not a fallback answer.
"""

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SCHEMA = "szl.ollama-council/v1"
ENDPOINT_ENV = "SZL_OLLAMA_COUNCIL_URL"
MEMBERS = ("kimi-k3.1-pro:cloud", "nemotron-3.5-super:cloud")
MAX_PROMPT_CHARS = 8000
MAX_RESPONSE_BYTES = 262144
DEFAULT_TIMEOUT_S = 60.0
_AIRGAP_CLASSES = frozenset({"RESTRICTED", "SECRET"})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect could carry the prompt to a host the operator never named.
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _endpoint():
    raw = (os.environ.get(ENDPOINT_ENV) or "").strip().rstrip("/")
    if not raw:
        return None
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
        return None
    return raw.removesuffix("/v1")


def _sensitivity(prompt):
    """Return the prompt's class, or None when the classifier cannot be read."""
    try:
        from szl_governance_gateway import classify

        label = classify(prompt)["class"]
    except Exception:  # noqa: BLE001 - any classifier fault must refuse
        return None
    return label if isinstance(label, str) else None


def _normalise(text):
    return re.sub(r"\s+", " ", text).strip().strip(".!?").casefold()


def _ask(root, model, prompt, system, max_tokens, timeout):
    body = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_predict": max_tokens},
    }
    if system:
        body["system"] = system
    request = urllib.request.Request(
        root + "/api/generate",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.monotonic()
    member = {
        "model": model,
        "status": "error",
        "text": None,
        "text_sha256": None,
        "error": None,
    }
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("response too large")
        text = json.loads(raw.decode("utf-8"))["response"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty response")
        member.update(
            status="ok",
            text=text,
            text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )
    except urllib.error.HTTPError as exc:
        member["error"] = f"HTTP_{exc.code}"
    except Exception as exc:  # noqa: BLE001 - a member fault is reported, never raised
        # The class name only: transport messages can echo the endpoint.
        member["error"] = type(exc).__name__
    member["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
    return member


def consult(prompt, *, system=None, max_tokens=512, timeout=DEFAULT_TIMEOUT_S):
    """Ask both members and report agreement. Never raises on a member failure."""
    result = {
        "schema": SCHEMA,
        "state": "UNAVAILABLE",
        "reason": None,
        "advisory": True,
        "admit": "NOT_ASSERTED",
        "receipt": "NOT_MINTED",
        "evidence_class": "REPORTED",
        "members": [],
    }
    if (
        not isinstance(prompt, str)
        or not prompt.strip()
        or len(prompt) > MAX_PROMPT_CHARS
    ):
        return {**result, "state": "BLOCKED", "reason": "PROMPT_INVALID"}
    label = _sensitivity(prompt)
    if label is None:
        return {**result, "state": "BLOCKED", "reason": "SENSITIVITY_UNAVAILABLE"}
    if label in _AIRGAP_CLASSES:
        return {
            **result,
            "state": "BLOCKED",
            "reason": "CLOUD_EGRESS_FORBIDDEN",
            "sensitivity": label,
        }
    root = _endpoint()
    if root is None:
        return {**result, "reason": "ENDPOINT_NOT_CONFIGURED", "sensitivity": label}

    with ThreadPoolExecutor(max_workers=len(MEMBERS)) as pool:
        members = list(
            pool.map(
                lambda model: _ask(root, model, prompt, system, max_tokens, timeout),
                MEMBERS,
            )
        )
    answers = {_normalise(m["text"]) for m in members if m["status"] == "ok"}
    if any(m["status"] != "ok" for m in members):
        state, reason = "INCOMPLETE", "MEMBER_UNAVAILABLE"
    elif len(answers) == 1:
        state, reason = "AGREE", "NORMALISED_TEXT_MATCH"
    else:
        state, reason = "DISAGREE", "NORMALISED_TEXT_DIFFERS"
    return {
        **result,
        "state": state,
        "reason": reason,
        "sensitivity": label,
        "members": members,
    }


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: szl_ollama_council.py PROMPT", file=sys.stderr)
        return 2
    outcome = consult(args[0])
    print(json.dumps(outcome, indent=2, sort_keys=True))
    return 0 if outcome["state"] == "AGREE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
