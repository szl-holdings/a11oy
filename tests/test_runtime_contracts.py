# SPDX-License-Identifier: Apache-2.0
"""Focused fail-closed tests for szl_runtime_contracts."""

import time

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.testclient import TestClient

import szl_runtime_contracts as contracts
import szl_be_hardening as hardening


class _GoodStore:
    backend = "sqlite"

    @staticmethod
    def verify():
        return True, 3, -1


class _BrokenStore:
    backend = "sqlite"

    @staticmethod
    def verify():
        return False, 3, 2


class _MemoryStore:
    backend = "memory"

    @staticmethod
    def verify():
        return True, 1, -1


def _app_with_catchall():
    app = FastAPI()

    @app.get("/.well-known/security.txt")
    async def security_txt():
        return PlainTextResponse("Contact: mailto:security@example.invalid")

    @app.get("/{full_path:path}")
    async def spa(full_path: str):
        return HTMLResponse(
            f"<html><body>{full_path}</body></html>",
            headers={"X-SZL-Route-State": "SPA_FALLBACK"},
        )

    contracts.register(app)
    return app


def test_registration_is_idempotent_and_routes_beat_existing_spa_catchall():
    app = _app_with_catchall()
    again = contracts.register(app)
    assert again == {"registered": False, "reason": "already_registered"}

    client = TestClient(app)
    for path in (
        "/api/livez",
        "/api/readyz",
        "/api/build-info",
        "/api/a11oy/v1/otel/status",
    ):
        response = client.get(path)
        assert response.headers["content-type"].startswith("application/json")
        assert response.headers["cache-control"] == "no-store"


def test_livez_proves_process_only():
    client = TestClient(_app_with_catchall())
    response = client.get("/api/livez")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "PROCESS_ALIVE"
    assert body["status"] != "LIVE"
    assert body["process"]["pid"] > 0
    assert "dependency" not in body
    assert body["production_ready"] is False
    assert body["receipt_minted"] is False


def test_readyz_fails_closed_without_observed_khipu(monkeypatch):
    monkeypatch.setattr(
        contracts,
        "_verify_khipu_store",
        lambda app: {
            "state": "UNKNOWN",
            "source": "test",
            "blocking": True,
        },
    )
    client = TestClient(_app_with_catchall())
    response = client.get("/api/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "NOT_READY"
    assert body["ready"] is False
    assert "khipu" in body["blocking_components"]


def test_readyz_accepts_intact_durable_chain_and_reports_degraded_preflight(monkeypatch):
    monkeypatch.setattr(
        contracts,
        "_boot_preflight",
        lambda: {
            "state": "DEGRADED",
            "source": "test",
            "subsystem_count": 4,
            "blocking": False,
        },
    )
    app = _app_with_catchall()
    app.state.be_khipu = _GoodStore()
    response = TestClient(app).get("/api/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "READY"
    assert body["components"]["khipu"]["chain_intact"] is True
    assert body["components"]["khipu"]["durable"] is True
    assert body["components"]["boot_preflight"]["state"] == "DEGRADED"


def test_readyz_refuses_broken_or_memory_only_chain(monkeypatch):
    monkeypatch.setattr(
        contracts,
        "_boot_preflight",
        lambda: {"state": "LIVE", "source": "test", "blocking": False},
    )
    for store in (_BrokenStore(), _MemoryStore()):
        app = _app_with_catchall()
        app.state.be_khipu = store
        response = TestClient(app).get("/api/readyz")
        assert response.status_code == 503
        assert response.json()["components"]["khipu"]["blocking"] is True


def test_readyz_refuses_intact_registry_without_durable_store(monkeypatch):
    import szl_khipu_verify

    monkeypatch.setattr(
        szl_khipu_verify,
        "list_organs",
        lambda: {"organs": [{"organ": "test", "links_intact": True}]},
    )
    monkeypatch.setattr(
        contracts,
        "_boot_preflight",
        lambda: {"state": "LIVE", "source": "test", "blocking": False},
    )

    response = TestClient(_app_with_catchall()).get("/api/readyz")
    assert response.status_code == 503
    khipu = response.json()["components"]["khipu"]
    assert khipu["state"] == "NOT_READY"
    assert khipu["chains_intact"] is True
    assert khipu["durable"] is False
    assert khipu["blocking"] is True


def test_build_info_rejects_non_deployment_sha_and_never_emits_environment(monkeypatch):
    for name in contracts._ENV_SHA_NAMES:
        monkeypatch.delenv(name, raising=False)
    sha = "a" * 40
    monkeypatch.setenv("GITHUB_SHA", sha)
    monkeypatch.setenv("A11OY_VERSION", "2.1.0-test")
    monkeypatch.setenv("SECRET_TOKEN", "must-not-appear")
    response = TestClient(_app_with_catchall()).get("/api/build-info")
    body = response.json()
    rendered = str(body)
    assert response.status_code == 503
    assert body["status"] == "UNAVAILABLE"
    assert body["build"]["state"] == "UNAVAILABLE"
    assert body["build"]["revision"] is None
    assert body["build"]["revision_source"] == "UNAVAILABLE"
    assert body["build"]["version"] == "2.1.0-test"
    assert body["build"]["version_source"] == "env:A11OY_VERSION"
    assert body["build"]["field_evidence"]["revision"] == "UNAVAILABLE"
    assert "must-not-appear" not in rendered
    assert "SECRET_TOKEN" not in rendered


def test_build_info_uses_hf_deployment_sha(monkeypatch):
    for name in contracts._ENV_SHA_NAMES:
        monkeypatch.delenv(name, raising=False)
    sha = "c" * 40
    monkeypatch.setenv("SZL_GIT_SHA", sha)

    body = TestClient(_app_with_catchall()).get("/api/build-info").json()

    assert body["build"]["state"] == "OBSERVED"
    assert body["build"]["revision"] == sha
    assert body["build"]["revision_source"] == "env:SZL_GIT_SHA"
    assert body["build"]["field_evidence"]["revision"] == "OBSERVED"


def test_build_identity_reader_returns_defensive_copy_of_frozen_observation(monkeypatch):
    for name in contracts._ENV_SHA_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SZL_GIT_SHA", "a" * 40)
    monkeypatch.setattr(contracts, "_safe_git", lambda _args: None)
    app = _app_with_catchall()
    client = TestClient(app)
    before = client.get("/api/build-info").json()["build"]

    readback = app.state.szl_build_identity_reader()
    assert readback == before
    readback["revision"] = "b" * 40
    readback["field_evidence"]["revision"] = "UNAVAILABLE"
    monkeypatch.setenv("SZL_GIT_SHA", "c" * 40)

    assert app.state.szl_build_identity_reader() == before
    assert client.get("/api/build-info").json()["build"] == before


def test_build_info_is_captured_once_and_get_never_spawns_git(monkeypatch):
    calls = []

    for name in contracts._ENV_SHA_NAMES:
        monkeypatch.delenv(name, raising=False)

    def fake_git(args):
        calls.append(tuple(args))
        if args == ["rev-parse", "HEAD"]:
            return type("Result", (), {"returncode": 0, "stdout": "b" * 40})()
        return type("Result", (), {"returncode": 0, "stdout": ""})()

    monkeypatch.setattr(contracts, "_safe_git", fake_git)
    app = _app_with_catchall()
    startup_calls = list(calls)
    assert startup_calls == [("rev-parse", "HEAD"), ("status", "--porcelain", "--untracked-files=normal")]

    client = TestClient(app)
    first_response = client.get("/api/build-info")
    second_response = client.get("/api/build-info")
    first = first_response.json()
    second = second_response.json()
    assert first_response.status_code == 503
    assert second_response.status_code == 503
    assert first["build"] == second["build"]
    assert first["build"]["state"] == "UNAVAILABLE"
    assert first["build"]["revision"] is None
    assert first["build"]["working_tree"] == "CLEAN"
    assert first["build"]["working_tree_source"] == "git:status"
    assert first["build"]["field_evidence"]["working_tree"] == "OBSERVED"
    assert calls == startup_calls


def test_build_info_fails_closed_when_metadata_is_unobservable(monkeypatch):
    for name in contracts._ENV_SHA_NAMES + contracts._ENV_VERSION_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(contracts, "_safe_git", lambda _args: None)

    response = TestClient(_app_with_catchall()).get("/api/build-info")
    body = response.json()
    build = body["build"]

    assert response.status_code == 503
    assert body["status"] == "UNAVAILABLE"
    assert body["receipt_minted"] is False
    assert build["state"] == "UNAVAILABLE"
    assert build["revision"] is None
    assert build["revision_source"] == "UNAVAILABLE"
    assert build["version"] is None
    assert build["version_source"] == "UNKNOWN"
    assert build["working_tree"] == "UNKNOWN"
    assert build["working_tree_source"] == "UNKNOWN"
    assert build["field_evidence"] == {
        "revision": "UNAVAILABLE",
        "version": "UNKNOWN",
        "working_tree": "UNKNOWN",
    }


def test_otel_separates_in_process_exporter_and_collector():
    app = _app_with_catchall()
    body = TestClient(app).get("/api/a11oy/v1/otel/status").json()
    assert body["in_process"]["state"] == "UNAVAILABLE"
    assert body["exporter"]["state"] == "UNAVAILABLE"
    assert body["collector"]["state"] == "UNAVAILABLE"
    assert body["receipt_minted"] is False

    app._vsp_otel_installed = True
    app._vsp_otel_exporter = "otlp-grpc:configured:0123456789abcdef"
    app._vsp_otel_endpoint_policy = {
        "state": "CONFIGURED",
        "fingerprint": "0123456789abcdef",
    }
    body = TestClient(app).get("/api/a11oy/v1/otel/status").json()
    assert body["in_process"]["state"] == "LIVE"
    assert body["exporter"]["state"] == "CONFIGURED_UNVERIFIED"
    assert body["exporter"]["delivery_asserted"] is False
    assert body["collector"]["state"] == "UNKNOWN"

    app.state.otel_collector_evidence = {
        "reachable": True,
        "observed_at_unix": time.time(),
    }
    body = TestClient(app).get("/api/a11oy/v1/otel/status").json()
    assert body["collector"]["state"] == "REACHABLE"
    assert body["collector"]["evidence"] == "FRESH_PROBE"
    assert body["status"] == "LIVE"


def test_soft_404_guard_refuses_undeclared_fallbacks_and_keeps_real_spa_routes():
    client = TestClient(_app_with_catchall())

    for path in ("/a11oy/verticals",):
        navigation = client.get(path)
        assert navigation.status_code == 200
        assert navigation.headers["content-type"].startswith("text/html")

    for path in (
        "/grid",
        "/verticals",
        "/holographic/brainquery",
        "/holographic/not-a-surface",
        "/definitely-not-a-real-route",
    ):
        unknown_navigation = client.get(path)
        assert unknown_navigation.status_code == 404
        assert unknown_navigation.json()["status"] == "NOT_FOUND"
        assert unknown_navigation.headers["cache-control"] == "no-store"

    unknown_file = client.get("/assets/missing.js")
    assert unknown_file.status_code == 404
    assert unknown_file.json()["status"] == "NOT_FOUND"

    unknown_discovery = client.get("/.well-known/unknown")
    assert unknown_discovery.status_code == 404
    assert unknown_discovery.headers["content-type"].startswith("application/json")

    known_discovery = client.get("/.well-known/security.txt")
    assert known_discovery.status_code == 200
    assert known_discovery.headers["content-type"].startswith("text/plain")


def test_spa_navigation_manifest_is_narrow_and_explicit():
    assert contracts.is_declared_spa_navigation("/a11oy") is True
    assert contracts.is_declared_spa_navigation("/a11oy/frontier") is True
    assert contracts.is_declared_spa_navigation("/holographic") is True
    assert contracts.is_declared_spa_navigation("/holographic/brainquery") is False
    assert contracts.is_declared_spa_navigation("/holographic/not-a-surface") is False
    assert contracts.is_declared_spa_navigation("/grid") is False
    assert contracts.is_declared_spa_navigation("/verticals") is False


def test_scoped_static_path_route_is_not_misclassified_as_spa_fallback():
    app = FastAPI()

    @app.get("/static/3d/{asset_path:path}")
    async def static_3d(asset_path: str):
        return HTMLResponse(f"<html><body>{asset_path}</body></html>")

    @app.get("/{full_path:path}")
    async def spa(full_path: str):
        return HTMLResponse(
            f"<html><body>{full_path}</body></html>",
            headers={"X-SZL-Route-State": "SPA_FALLBACK"},
        )

    contracts.register(app)
    client = TestClient(app)

    declared_asset = client.get("/static/3d/holographic.html")
    unknown_asset = client.get("/static/missing.html")
    assert declared_asset.status_code == 200
    assert declared_asset.text == "<html><body>holographic.html</body></html>"
    assert unknown_asset.status_code == 404
    assert unknown_asset.json()["reason"] == "undeclared path refused SPA fallback"


def test_published_container_workflows_pass_build_identity():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG REVISION" in dockerfile
    assert "A11OY_GIT_SHA=${REVISION}" in dockerfile
    assert "org.opencontainers.image.revision=${REVISION}" in dockerfile
    for workflow_name in ("docker-build.yml", "ghcr-build-push.yml"):
        workflow = (root / ".github" / "workflows" / workflow_name).read_text(
            encoding="utf-8"
        )
        assert "VERSION=${{ " in workflow
        assert "REVISION=${{ github.sha }}" in workflow
        assert "BUILD_DATE=${{ " in workflow


def test_synthesized_404_preserves_inner_hardening_headers(tmp_path):
    app = FastAPI()

    @app.get("/{full_path:path}")
    async def spa(full_path: str):
        return HTMLResponse(
            f"<html><body>{full_path}</body></html>",
            headers={"X-SZL-Route-State": "SPA_FALLBACK"},
        )

    hardening.harden(
        app,
        organ="runtime-contracts",
        khipu_path=str(tmp_path / "runtime-contracts.sqlite3"),
    )
    contracts.register(app)

    response = TestClient(app).get("/definitely-not-a-real-route")
    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Content-Security-Policy"]
    assert response.headers["Strict-Transport-Security"]
    assert response.headers["Referrer-Policy"]
    assert response.headers["Server"] == "szl"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-RateLimit-Policy"] == "exempt"
    assert response.headers["X-Trace-Id"]
    assert response.headers["X-Span-Id"]


def test_stale_collector_probe_never_becomes_live():
    app = _app_with_catchall()
    app._vsp_otel_installed = True
    app._vsp_otel_exporter = "otlp-grpc:configured:0123456789abcdef"
    app.state.otel_collector_evidence = {
        "reachable": True,
        "observed_at_unix": time.time() - 600,
    }
    body = TestClient(app).get("/api/a11oy/v1/otel/status").json()
    assert body["collector"]["state"] == "UNKNOWN"
    assert body["collector"]["evidence"] == "STALE_OR_INVALID_PROBE"
    assert body["status"] == "DEGRADED"


def test_aup_page_is_served_explicitly_without_loosening_the_guard():
    client = TestClient(_app_with_catchall())

    expected = client.get("/static/aup.html").content
    for path in ("/aup.html", "/static/aup.html", "/static/aup"):
        served = client.get(path)
        assert served.status_code == 200
        assert served.headers["content-type"].startswith("text/html")
        assert served.content == expected
        assert "<h1>Acceptable Use Policy</h1>" in served.text
        assert "https://a-11-oy.com/aup.html" in served.text
        head = client.head(path)
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["content-length"] == str(len(expected))
        for response in (served, head):
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
        assert "security@a-11-oy.com" in served.text
        assert "security@szlholdings.com" not in served.text

    assert client.post("/aup.html").status_code == 405
    for path in ("/aup.html.bak", "/aup.html/extra", "/static/missing.html",
                 "/static/aup.html.bak", "/static/aup/extra"):
        refused = client.get(path)
        assert refused.status_code == 404
        assert refused.json()["reason"] == "undeclared path refused SPA fallback"
