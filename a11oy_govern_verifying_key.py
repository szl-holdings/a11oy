"""Runtime receipt verifying-key metadata for GET /api/a11oy/v1/govern/verifying-key.

The public verifier page (web/verify-receipt.html) links to
/api/a11oy/v1/govern/verifying-key, but no route was ever registered for it. The
path sits under the local-only v1/govern/ prefix, so the unmatched request falls
into the local-route 404 in serve.py instead of being proxied.

This module publishes PUBLIC key metadata only:
  * the same public PEM that /cosign.pub serves (the shared runtime signer),
  * its fingerprint, computed exactly as healthz reports
    signing_state.public_key_fingerprint (SHA-256 of the stripped ASCII PEM),
  * an explicit statement that a deployment publishing its own key is not an
    independent trust anchor.

It never reads, returns or logs private key material, never signs, and never
upgrades trust: independent_trust_anchor is always False.
"""
from __future__ import annotations

import hashlib
import os
from typing import Any, Callable, Optional

SCHEMA = "szl.verifying-key/v1"
ROUTE_SUFFIX = "/govern/verifying-key"


def fingerprint_for_pem(pem: str) -> str:
    return hashlib.sha256(pem.strip().encode("ascii")).hexdigest()


def build_verifying_key_document(
    public_pem: Optional[str],
    *,
    key_source: Optional[str] = None,
    source_revision: Optional[str] = None,
) -> tuple[int, dict[str, Any]]:
    """Return (status_code, body). Pure; the caller supplies the public PEM."""
    pem = (public_pem or "").strip()
    if not pem or "BEGIN PUBLIC KEY" not in pem or "PRIVATE KEY" in pem:
        return 503, {
            "ok": False,
            "schema": SCHEMA,
            "status": "UNAVAILABLE",
            "reason": "RUNTIME_PUBLIC_KEY_UNAVAILABLE",
            "independent_trust_anchor": False,
        }
    fingerprint = fingerprint_for_pem(pem)
    return 200, {
        "ok": True,
        "schema": SCHEMA,
        "status": "OBSERVED",
        "algorithm": "ECDSA-P256-SHA256",
        "envelope": "DSSEv1",
        "public_key_pem": pem + "\n",
        "public_key_fingerprint": fingerprint,
        "fingerprint_algorithm": "SHA256_STRIPPED_ASCII_PEM",
        "keyid": fingerprint,
        "key_source": key_source or "runtime",
        "pem_url": "/cosign.pub",
        "source_revision": source_revision,
        "independent_trust_anchor": False,
        "trust_note": (
            "This deployment publishes its own runtime key. Compare "
            "public_key_fingerprint with an independently authenticated source "
            "before treating a signature as trusted. Key rotation can require a "
            "different historically trusted key."
        ),
    }


def register(
    app: Any,
    ns: str = "a11oy",
    public_pem_fn: Optional[Callable[[], Optional[str]]] = None,
    key_source_fn: Optional[Callable[[], Optional[str]]] = None,
) -> dict[str, Any]:
    from fastapi.responses import JSONResponse

    base = f"/api/{ns}/v1"

    def _pem() -> Optional[str]:
        if public_pem_fn is not None:
            return public_pem_fn()
        import szl_dsse

        return szl_dsse.active_public_key_pem()

    @app.get(base + ROUTE_SUFFIX)
    async def govern_verifying_key() -> JSONResponse:
        try:
            pem = _pem()
        except Exception:  # noqa: BLE001 - report honestly, never fabricate a key
            pem = None
        source = None
        if key_source_fn is not None:
            try:
                source = key_source_fn()
            except Exception:  # noqa: BLE001
                source = None
        code, body = build_verifying_key_document(
            pem, key_source=source, source_revision=os.environ.get("SZL_GIT_SHA") or None
        )
        return JSONResponse(body, status_code=code, headers={"Cache-Control": "no-store"})

    return {"route": base + ROUTE_SUFFIX, "methods": ["GET"]}
