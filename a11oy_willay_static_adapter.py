#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Services layer. Bounded static declaration checks for A11oy Code."""

import asyncio
import hashlib
import json
import re
from pathlib import Path

from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.routing import Route

ROUTE = "/api/a11oy/v1/code/willay/check"
SOURCE_REVISION = "560dc7538e4b11e4f27b1ec071fb36db28cc6628"
# Includes the attribution header and the one package-relative import.
_PACKAGED = {
    "__init__.py": "63f1e2a82d4a43f5cb83d8e689191f429a1c546ed64af2435eb867d54e22aa97",
    "evidence_flow.py": "d10e53015e59005a50b7dd342aaa438f923df19a48de253a1f4e97bc9b7f6782",
    "readable_flow.py": "429801b58a196ceceda2677987370ac577d9d13a356910562041792993fed37d",
}
_REQUEST_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_TEXT = re.compile(r"text/plain(?:[ \t]*;[ \t]*charset=(?:utf-8|us-ascii))?", re.I | re.ASCII)
_READ_TIMEOUT = 5.0
MAX_DECLARATION_BYTES = 64 * 1024
_LABELS = frozenset({"Measured", "Unavailable", "Reported", "Synthetic"})
_IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_HOLD_CODES = frozenset({
    "INVALID_DOCUMENT_SIZE", "NUMBER_NOT_SUPPORTED", "INVALID_FIELDS",
    "INVALID_LIST_SIZE", "INVALID_IDENTIFIER", "DUPLICATE_REFERENCE",
    "DUPLICATE_KEY", "INVALID_SCHEMA", "DUPLICATE_DEFINITION", "INVALID_LABEL",
    "EFFECTS_NOT_SUPPORTED", "OP_NOT_SUPPORTED", "UNRESOLVED_REFERENCE",
    "UNRESOLVED_OUTPUT", "INVALID_JSON", "INVALID_ENCODING",
    "INVALID_CONTROL_CHARACTER", "LINE_LIMIT", "LINE_BYTE_LIMIT",
    "SOURCE_AFTER_DEFINITION", "INPUT_LIMIT", "DEFINITION_AFTER_SHOW",
    "NODE_LIMIT", "JOIN_ARITY", "INVALID_JOIN_REFERENCE", "OUTPUT_LIMIT",
    "INVALID_STATEMENT", "IR_BYTE_LIMIT",
})


class _Unavailable(Exception):
    pass


def _load_checker():
    """Bind only the packaged source at boot. No user input selects a module."""
    package = Path(__file__).resolve().parent / "a11oy_willay_checker"
    for filename, expected in _PACKAGED.items():
        target = package / filename
        if target.resolve() != target or target.stat().st_size > 65536:
            raise _Unavailable("CHECKER_ORIGIN_MISMATCH")
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
            raise _Unavailable("CHECKER_MODULE_MISMATCH")
    import a11oy_willay_checker
    from a11oy_willay_checker import evidence_flow, readable_flow
    for mod, name in ((a11oy_willay_checker, "__init__"), (evidence_flow, "evidence_flow"),
                      (readable_flow, "readable_flow")):
        if Path(mod.__file__).resolve() != package / (name + ".py"):
            raise _Unavailable("CHECKER_ORIGIN_MISMATCH")
    if (readable_flow.check_flow is not evidence_flow.check_flow
            or not callable(readable_flow.check_readable) or not callable(readable_flow.lower_readable)):
        raise _Unavailable("CHECKER_IMPORT_UNAVAILABLE")
    return readable_flow.check_readable, readable_flow.lower_readable


def _bind():
    try:
        return _load_checker()
    except Exception:
        # The rest of Code remains usable if this particular package is absent.
        return None


_CHECK, _LOWER = _bind() or (None, None)


def _result(status, reason, binding, digest=None, outputs=None, line=None):
    return {
        "schema": "a11oy.code.willay-static-check/v1",
        "status": status,
        "reason": reason,
        "checker_binding": binding,
        "expected_checker_source_revision": SOURCE_REVISION,
        "ir_sha256": digest,
        "declaration_sha256": None,
        "outputs": [] if outputs is None else outputs,
        "line": line,
        "measurement_verified": False,
        "proof_verified": False,
        "production_authority": False,
        "identity_verified": False,
        "freshness_verified": False,
        "execution_authority": "NONE",
        "deployment": "HOLD",
        "signature": "NOT_EMITTED",
        "archive": "NOT_EMITTED",
        "projection": "NOT_EMITTED",
    }


def _verify_outputs(declaration, digest, rows):
    """Bind a successful response to the exact input, including its label flow."""
    # Use the same pinned grammar. Only the checker can admit a declaration.
    canonical = _LOWER(declaration)
    if hashlib.sha256(canonical).hexdigest() != digest:
        raise _Unavailable("CHECKER_RESULT_INVALID")
    doc = json.loads(canonical)
    if doc["outputs"] != [row["id"] for row in rows]:
        raise _Unavailable("CHECKER_RESULT_INVALID")
    # Both aliases and joins preserve the union of their upstream labels.
    labels = {item["id"]: {item["label"]} for item in doc["inputs"]}
    for node in doc["nodes"]:
        labels[node["id"]] = set().union(*(labels[ref] for ref in node["refs"]))
    if any(row["source_labels"] != sorted(labels[row["id"]]) for row in rows):
        raise _Unavailable("CHECKER_RESULT_INVALID")


def _shape(result, declaration):
    required = {"status", "reason", "ir_sha256", "outputs", "measurement_verified",
                "proof_verified", "production_authority", "line"}
    if type(result) is not dict or set(result) != required:
        raise _Unavailable("CHECKER_RESULT_INVALID")
    if any(result[key] is not False for key in ("measurement_verified", "proof_verified", "production_authority")):
        raise _Unavailable("CHECKER_RESULT_INVALID")
    status, reason, digest, outputs, line = (result[k] for k in
        ("status", "reason", "ir_sha256", "outputs", "line"))
    if status == "HOLD":
        if (type(reason) is not str or reason not in _HOLD_CODES or digest is not None
                or type(outputs) is not list or outputs
                or (line is not None and (type(line) is not int or not 1 <= line <= 1024))):
            raise _Unavailable("CHECKER_RESULT_INVALID")
        return _result("HOLD", reason, "PINNED_LOCAL_BYTES", line=line)
    if (status != "STATIC_CHECKED_UNQUALIFIED" or reason is not None or line is not None
            or type(digest) is not str or _DIGEST.fullmatch(digest) is None
            or type(outputs) is not list or not 1 <= len(outputs) <= 128):
        raise _Unavailable("CHECKER_RESULT_INVALID")
    checked, seen = [], set()
    for row in outputs:
        if type(row) is not dict or set(row) != {"id", "source_labels", "contains_unavailable"}:
            raise _Unavailable("CHECKER_RESULT_INVALID")
        name, labels = row["id"], row["source_labels"]
        if (type(name) is not str or _IDENT.fullmatch(name) is None or name in seen
                or type(labels) is not list or not 1 <= len(labels) <= len(_LABELS)
                or any(type(label) is not str or label not in _LABELS for label in labels)
                or labels != sorted(set(labels))
                or row["contains_unavailable"] is not ("Unavailable" in labels)):
            raise _Unavailable("CHECKER_RESULT_INVALID")
        seen.add(name)
        checked.append({"id": name, "source_labels": list(labels),
                        "contains_unavailable": row["contains_unavailable"]})
    _verify_outputs(declaration, digest, checked)
    return _result(status, None, "PINNED_LOCAL_BYTES", digest, checked)


def check_declaration(declaration):
    if type(declaration) is not bytes or not 0 < len(declaration) <= MAX_DECLARATION_BYTES:
        return _result("HOLD", "INVALID_DOCUMENT_SIZE", "NOT_CHECKED")
    try:
        if _CHECK is None:
            result = _result("UNAVAILABLE", "CHECKER_IMPORT_UNAVAILABLE", "UNAVAILABLE")
        else:
            result = _shape(_CHECK(declaration), declaration)
    except Exception:
        result = _result("UNAVAILABLE", "CHECKER_UNAVAILABLE", "UNAVAILABLE")
    result["declaration_sha256"] = hashlib.sha256(declaration).hexdigest()
    result["declaration_bytes"] = len(declaration)
    return result


def _response(body, status=200):
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def _reject(reason, status=400):
    return _response({"status": "HOLD", "reason": reason}, status)


async def _read(request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(chunk) > MAX_DECLARATION_BYTES - len(raw):
            return None
        raw.extend(chunk)
    return bytes(raw)


async def _endpoint(request):
    # Same principal and tenant as Code plan, before reading a single byte.
    import a11oy_code_runloop as code
    h = request.headers
    # Proxies may independently set X-Request-ID. It is transport metadata
    # and cannot identify a declaration submitted by the editor.
    for key in (
        "authorization", "x-a11oy-tenant", "content-type", "content-length",
        "x-willay-source-revision", "x-willay-request-id", "sec-fetch-site",
    ):
        if len(h.getlist(key)) > 1:
            return _reject("AMBIGUOUS_" + key.upper().replace("-", "_"))
    refusal = code._refused(request, "Willay declaration check")
    if refusal is None:
        refusal = code._tenant_refusal(request)
    if refusal is not None:
        refusal.headers["Cache-Control"] = "no-store"
        return refusal
    if h.get("sec-fetch-site", "same-origin") != "same-origin":
        return _reject("ORIGIN_NOT_ADMITTED", 403)
    if request.url.query:
        return _reject("QUERY_NOT_SUPPORTED")
    if not _TEXT.fullmatch(h.get("content-type", "")) or "content-encoding" in h:
        return _reject("PLAIN_TEXT_REQUIRED", 415)
    if h.get("x-willay-source-revision") != SOURCE_REVISION:
        return _reject("CHECKER_REVISION_MISMATCH", 409)
    request_id = h.get("x-willay-request-id", "")
    if not _REQUEST_ID.fullmatch(request_id):
        return _reject("INVALID_REQUEST_ID")
    size = h.get("content-length")
    if size is not None:
        if "transfer-encoding" in h or not re.fullmatch(r"0|[1-9][0-9]*", size):
            return _reject("INVALID_LENGTH")
        if len(size) > 5 or int(size) > MAX_DECLARATION_BYTES:
            return _reject("DECLARATION_TOO_LARGE", 413)
    try:
        raw = await asyncio.wait_for(_read(request), timeout=_READ_TIMEOUT)
    except asyncio.TimeoutError:
        return _reject("READ_TIMEOUT", 408)
    except ClientDisconnect:
        return _reject("INCOMPLETE_REQUEST")
    if raw is None:
        return _reject("DECLARATION_TOO_LARGE", 413)
    if not raw or (size is not None and int(size) != len(raw)):
        return _reject("INVALID_LENGTH")
    result = check_declaration(raw)
    result["request_id"] = request_id
    return _response(result, 503 if result["status"] == "UNAVAILABLE" else 200)


def register(app):
    app.router.routes.insert(0, Route(ROUTE, _endpoint, methods=["POST"], name="willay_static_check"))
