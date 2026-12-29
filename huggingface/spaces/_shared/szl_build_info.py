# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
"""Canonical SZL Space build-info: one status API path, one shape.

Contract (docs/HF_UNIVERSAL_FRONTEND_CONTRACT.md, "Runtime identity contract"):

  GET /api/build-info  ->  schema ``szl.build-info/v1``

Every SZL shell (flagship server, thin Space adapter, future surface) serves
the same identity envelope from this module so the census and the live canary
read one field set instead of one shape per Space.

Evidence rules (enforced here, mirrored from szl_runtime_contracts.py):

- The build revision is OBSERVED only from the process environment
  (``SZL_GIT_SHA`` or ``A11OY_GIT_SHA``) and only when it is an immutable
  40-hex commit that is not all zeros.
- Anything else is reported UNAVAILABLE and the HTTP status is 503
  (fail closed). A missing value is never defaulted, inferred, or mocked.
- This module performs GET-shaped identity reporting only: no signing, no
  receipts minted, no provider mutation, no network reads.

Stdlib only, so any Space image can COPY it without new dependencies.
"""
import json
import os
import platform
import re
import sys
from http import HTTPStatus

SCHEMA = "szl.build-info/v1"
ENV_REVISION_KEYS = ("SZL_GIT_SHA", "A11OY_GIT_SHA")
SHA40_RE = re.compile(r"^(?!0{40}$)[0-9a-f]{40}$")
HTTP_STATUS_OBSERVED = int(HTTPStatus.OK)
HTTP_STATUS_UNAVAILABLE = int(HTTPStatus.SERVICE_UNAVAILABLE)


def observed_revision(env: dict | None = None) -> tuple[str | None, str]:
    """Return (revision, revision_source) from the environment, or (None, "UNAVAILABLE").

    The first environment key in ENV_REVISION_KEYS holding an immutable 40-hex
    commit wins. A value that is absent, non-hex, or all zeros is never
    coerced into an identity label.
    """
    environment = os.environ if env is None else env
    for key in ENV_REVISION_KEYS:
        raw = str(environment.get(key) or "").strip().lower()
        if SHA40_RE.fullmatch(raw):
            return raw, "env:" + key
    return None, "UNAVAILABLE"


def build_info(
    service: str | None = None,
    space_id: str | None = None,
    extra: dict | None = None,
    env: dict | None = None,
) -> dict:
    """Build the canonical ``szl.build-info/v1`` identity body.

    ``extra`` may carry shell-specific fields (adapter name, kernel version,
    routes). It is merged after the canonical fields and must not override
    the evidence fields: ``status``, ``build.state``, ``build.revision``,
    and ``build.revision_source`` keep their observed values.
    """
    revision, revision_source = observed_revision(env)
    observed = revision is not None
    build = {
        "state": "OBSERVED" if observed else "UNAVAILABLE",
        "revision": revision,
        "revision_source": revision_source,
        "version": None,
        "version_source": "UNKNOWN",
        "working_tree": "UNKNOWN",
        "working_tree_source": "UNKNOWN",
        "field_evidence": {
            "revision": "OBSERVED" if observed else "UNAVAILABLE",
            "version": "UNKNOWN",
            "working_tree": "UNKNOWN",
        },
    }
    body = {
        "schema": SCHEMA,
        "status": "OBSERVED" if observed else "UNAVAILABLE",
        "service": service,
        "space_id": space_id,
        "build": build,
        "runtime": {
            "python": platform.python_version(),
            "platform": sys.platform,
        },
        "receipt_minted": False,
    }
    if extra:
        body.update(extra)
        # Evidence fields survive a partial or malformed extra mapping.
        body["status"] = "OBSERVED" if observed else "UNAVAILABLE"
        body["build"] = build
    return body


def build_info_status_code(body: dict | None = None) -> int:
    """HTTP status for the identity body: 200 OBSERVED, 503 otherwise (fail closed)."""
    if body is not None and body.get("status") == "OBSERVED":
        return HTTP_STATUS_OBSERVED
    return HTTP_STATUS_UNAVAILABLE


def send_build_info(handler, service: str | None = None, space_id: str | None = None) -> None:
    """Serve GET /api/build-info from a BaseHTTPRequestHandler adapter.

    Writes the canonical body with no-store caching and the fail-closed
    status code. Non-GET/HEAD methods answer 405 without a body.
    """
    if handler.command not in ("GET", "HEAD"):
        payload = b'{"error":"method_not_allowed"}'
        handler.send_response(int(HTTPStatus.METHOD_NOT_ALLOWED))
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.send_header("Allow", "GET, HEAD")
        handler.end_headers()
        return
    body = build_info(service=service, space_id=space_id)
    payload = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    handler.send_response(build_info_status_code(body))
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(payload)
