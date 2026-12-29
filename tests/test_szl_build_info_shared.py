# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
"""Focused tests for the shared runtime identity kit (szl.build-info/v1).

Covers the canonical module (huggingface/spaces/_shared/szl_build_info.py),
the reusable frontend component (static/shared/szl_identity_badge.js), and
the flagship's /assets/szl-identity-badge.js route from szl_runtime_contracts.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

import szl_runtime_contracts as contracts

ROOT = Path(__file__).resolve().parents[1]

_SPEC = importlib.util.spec_from_file_location(
    "szl_build_info_shared",
    ROOT / "huggingface" / "spaces" / "_shared" / "szl_build_info.py",
)
assert _SPEC and _SPEC.loader
_build_info_module = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_build_info_module)

BADGE = (ROOT / "static" / "shared" / "szl_identity_badge.js").read_text(encoding="utf-8")

SHA_A = "a" * 40
SHA_B = "b" * 40


def _env(**overrides: str) -> dict:
    return dict(overrides)


def test_observed_revision_reads_environment_only() -> None:
    revision, source = _build_info_module.observed_revision(_env(SZL_GIT_SHA=SHA_A))
    assert (revision, source) == (SHA_A, "env:SZL_GIT_SHA")


def test_observed_revision_falls_back_to_a11oy_git_sha() -> None:
    revision, source = _build_info_module.observed_revision(_env(A11OY_GIT_SHA=SHA_B.upper()))
    assert (revision, source) == (SHA_B, "env:A11OY_GIT_SHA")


def test_observed_revision_never_invents_a_label() -> None:
    for env in (
        {},
        _env(SZL_GIT_SHA=""),
        _env(SZL_GIT_SHA="unknown"),
        _env(SZL_GIT_SHA="0" * 40),
        _env(SZL_GIT_SHA="a" * 39),
        _env(SZL_GIT_SHA="not a sha at all"),
    ):
        assert _build_info_module.observed_revision(env) == (None, "UNAVAILABLE")


def test_build_info_observed_shape_matches_canonical_envelope() -> None:
    body = _build_info_module.build_info(
        service="example", space_id="SZLHOLDINGS/example", env=_env(SZL_GIT_SHA=SHA_A)
    )
    assert body["schema"] == "szl.build-info/v1"
    assert body["status"] == "OBSERVED"
    assert body["service"] == "example"
    assert body["space_id"] == "SZLHOLDINGS/example"
    assert body["build"]["state"] == "OBSERVED"
    assert body["build"]["revision"] == SHA_A
    assert body["build"]["revision_source"] == "env:SZL_GIT_SHA"
    assert body["build"]["field_evidence"]["revision"] == "OBSERVED"
    assert body["receipt_minted"] is False


def test_build_info_fails_closed_without_environment() -> None:
    body = _build_info_module.build_info(service="example", env={})
    assert body["status"] == "UNAVAILABLE"
    assert body["build"]["state"] == "UNAVAILABLE"
    assert body["build"]["revision"] is None
    assert body["build"]["revision_source"] == "UNAVAILABLE"
    assert _build_info_module.build_info_status_code(body) == 503


def test_extra_fields_cannot_override_evidence() -> None:
    body = _build_info_module.build_info(
        service="example",
        extra={
            "status": "MEASURED",
            "build": {"state": "OBSERVED", "revision": "fake", "revision_source": "invented"},
        },
        env={},
    )
    assert body["status"] == "UNAVAILABLE"
    assert body["build"]["revision"] is None
    assert body["build"]["revision_source"] == "UNAVAILABLE"


def test_flagship_serves_the_badge_before_any_spa_catchall() -> None:
    app = FastAPI()

    @app.get("/{full_path:path}")
    async def spa(full_path: str):
        return HTMLResponse(f"<html><body>{full_path}</body></html>")

    contracts.register(app)
    client = TestClient(app)
    response = client.get("/assets/szl-identity-badge.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/javascript")
    assert "no-store" in response.headers["cache-control"]
    assert "data-szl-identity" in response.text
    # The badge must not be swallowed by the SPA catch-all below it.
    assert "SPA_FALLBACK" not in response.text


def test_badge_component_contract_is_honest() -> None:
    assert '/api/build-info' in BADGE
    assert "no-store" in BADGE
    assert "backend identity unavailable" in BADGE
    assert "ENDPOINT_UNREACHABLE" in BADGE
    assert "IDENTITY_MALFORMED" in BADGE
    # Accepts the flagship's current schema-less envelope: identity parsing
    # keys on the shared evidence fields (status + build), never on schema.
    assert "typeof body.status !== 'string'" in BADGE
    assert "!identity.schema" not in BADGE
    # No hardcoded revision label of any shape: the badge renders only what
    # the live endpoint reports.
    import re

    assert re.search(r"[0-9a-f]{40}", BADGE) is None
    # No cached identity: no storage APIs at all.
    for banned in ("localStorage", "sessionStorage", "indexedDB", "document.cookie"):
        assert banned not in BADGE
    # Zero external reads: only the same-origin relative endpoint.
    assert "http://" not in BADGE and "https://" not in BADGE


def test_flagship_landing_mounts_the_badge() -> None:
    landing = (ROOT / "a11oy_landing.html").read_text(encoding="utf-8")
    assert 'data-szl-identity' in landing
    assert 'src="/assets/szl-identity-badge.js"' in landing
    # The single honest-bind writer stays packaged and untouched (now served
    # from its /assets path per the merged #4662).
    assert 'src="/assets/landing-honest-bind.js"' in landing


def test_flagship_dockerfile_ships_the_badge() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "static/shared/szl_identity_badge.js" in dockerfile
