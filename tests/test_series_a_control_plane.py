from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import h11
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from routers import series_a_control_plane as control


def app(tmp_path: Path) -> FastAPI:
    os.environ["A11OY_SERIES_A_STARTUP_REFRESH"] = "0"
    value = FastAPI()
    control.register(value, db_path=str(tmp_path / "series-a.sqlite3"))
    return value


@pytest.mark.parametrize("status", [403, 429])
@pytest.mark.parametrize("bad,sibling,delay", [
    ("Retry-After", {"X-RateLimit-Reset": "1900"}, 900),
    ("Date", {"X-RateLimit-Reset": "1900"}, 900),
    ("X-RateLimit-Reset", {"Retry-After": "600"}, 600),
])
def test_github_backoff_keeps_valid_sibling_wait(monkeypatch, status, bad, sibling, delay):
    monkeypatch.setattr(control.time, "time", lambda: 1000.0)
    response = control.httpx.Response(
        status, headers={"X-RateLimit-Remaining": "0", bad: "x" * 129, **sibling}
    )
    assert control._github_backoff(response) == delay


def public_github_collector(
    monkeypatch,
    repositories: list[object],
    *,
    token: str = "synthetic-public-token",
    repository_status: int = 200,
    search_status: int = 200,
    replies: list[control.httpx.Response] | None = None,
    validate_malformed_header: bool = False,
) -> tuple[control.Collector, list[control.httpx.Request]]:
    """Exercise the real collector against an offline fixed-origin transport."""
    monkeypatch.setenv("A11OY_GITHUB_PUBLIC_READ_TOKEN", token)
    monkeypatch.setenv("HF_TOKEN", "")
    # These regressions need no persistent signing key or secret discovery.
    monkeypatch.setenv("SZL_COSIGN_PRIVATE_PEM", "")
    calls: list[control.httpx.Request] = []

    def respond(request: control.httpx.Request) -> control.httpx.Response:
        calls.append(request)
        if replies:
            return replies.pop(0)
        if validate_malformed_header:
            # Real protocol validation, offline: malformed headers may echo secrets.
            h11.Request(
                method=request.method.encode("ascii"),
                target=request.url.raw_path,
                headers=request.headers.raw,
            )
        if request.url.path.endswith("/repos"):
            return control.httpx.Response(repository_status, json=repositories)
        assert request.url.path == "/search/issues"
        return control.httpx.Response(search_status, json={
            "total_count": 5, "incomplete_results": False, "items": [{"id": 17}],
        })

    original_client = control.httpx.AsyncClient
    transport = control.httpx.MockTransport(respond)

    def client(**kwargs):
        return original_client(transport=transport, **kwargs)

    monkeypatch.setattr(control.httpx, "AsyncClient", client)
    collector = control.Collector()

    async def public_hf() -> control.Observation:
        return control.Observation(
            "OBSERVED",
            {"singleton_ok": True, "categories": {}},
        )

    monkeypatch.setattr(collector, "huggingface", public_hf)
    return collector, calls


def public_repository(**fields) -> dict[str, object]:
    return {
        "name": "public-fixture",
        "private": False,
        "visibility": "public",
        "archived": False,
        "default_branch": "main",
        "updated_at": "2026-09-29T00:00:00Z",
        **fields,
    }


@pytest.mark.parametrize("token", ["", "synthetic-public-token"])
def test_github_public_collection_retains_only_public_projection(
    monkeypatch, token: str
) -> None:
    collector, calls = public_github_collector(
        monkeypatch,
        [
            public_repository(extra_provider_field="not-in-projection"),
            public_repository(
                name="private-name-sentinel",
                private=True,
                visibility="private",
                default_branch="private-branch-sentinel",
            ),
        ],
        token=token,
    )
    observed = asyncio.run(collector.github())

    assert observed.state == "OBSERVED"
    assert observed.detail == {"authenticated": bool(token)}
    assert observed.value == {
        "repository_count": 1,
        "open_pull_request_count": 5,
        "pagination_complete": True,
        "repositories": [
            {
                "name": "public-fixture",
                "archived": False,
                "visibility": "public",
                "default_branch": "main",
                "updated_at": "2026-09-29T00:00:00Z",
            }
        ],
    }
    assert len(calls) == 2
    assert calls[0].url.params["type"] == "public"
    assert calls[0].url.params["per_page"] == "100"
    assert calls[0].url.params["page"] == "1"
    assert calls[1].url.params["q"] == (
        "org:szl-holdings is:pr is:open is:public"
    )
    assert calls[1].url.params["per_page"] == "1"
    assert calls[0].headers.get("authorization") == (
        f"Bearer {token}" if token else None
    )
    serialized = json.dumps(observed.as_dict())
    assert "private-name-sentinel" not in serialized
    assert "private-branch-sentinel" not in serialized
    assert "not-in-projection" not in serialized


@pytest.mark.parametrize(
    "privacy",
    [
        {"private": True, "visibility": "private"},
        {"private": False, "visibility": "internal"},
        {"private": True, "visibility": "public"},
        {"visibility": "public"},
        {"private": False},
        {"private": None, "visibility": "public"},
        {"private": 0, "visibility": "public"},
        {"private": "false", "visibility": "public"},
        {"private": False, "visibility": None},
        {"private": False, "visibility": "PUBLIC"},
    ],
)
def test_github_public_inclusion_requires_explicit_consistent_privacy(
    monkeypatch, privacy: dict[str, object]
) -> None:
    repository = public_repository(name="excluded-name-sentinel")
    repository.pop("private")
    repository.pop("visibility")
    repository.update(privacy)
    collector, _ = public_github_collector(monkeypatch, [repository])

    observed = asyncio.run(collector.github())

    assert observed.state == "OBSERVED"
    assert observed.value["repositories"] == []
    assert observed.value["repository_count"] == 0
    assert "excluded-name-sentinel" not in json.dumps(observed.as_dict())


@pytest.mark.parametrize("failing_endpoint", ["repositories", "search"])
def test_github_authentication_401_is_structured_blocked_without_fallback(
    monkeypatch, failing_endpoint: str
) -> None:
    collector, calls = public_github_collector(
        monkeypatch,
        [public_repository()],
        repository_status=401 if failing_endpoint == "repositories" else 200,
        search_status=401 if failing_endpoint == "search" else 200,
    )

    manifest = asyncio.run(collector.collect())

    assert manifest["github_inventory_scope"] == "public-only"
    assert manifest["status"] == "BLOCKED"
    assert manifest["critical_failures"] == ["github_inventory_unavailable"]
    assert manifest["github"] == {
        "state": "UNAVAILABLE",
        "detail": {
            "error_class": "GitHubHTTPError",
            "error": "HTTP 401",
            "code": "GITHUB_AUTHENTICATION_FAILED",
            "http_status": 401,
        },
    }
    assert manifest["counts"]["github_repositories"] is None
    assert manifest["counts"]["github_open_pull_requests"] is None
    assert len(calls) == (1 if failing_endpoint == "repositories" else 2)
    assert all(
        request.headers["authorization"] == "Bearer synthetic-public-token"
        for request in calls
    )
    assert "synthetic-public-token" not in json.dumps(manifest)


def test_malformed_github_header_never_leaks_into_plain_or_base64_public_failure(
    tmp_path: Path, monkeypatch
) -> None:
    sentinel = "synthetic-credential-sentinel"
    collector, calls = public_github_collector(
        monkeypatch,
        [],
        token=sentinel + "\ninvalid",
        validate_malformed_header=True,
    )
    manifest = asyncio.run(collector.collect())
    assert len(calls) == 1
    assert manifest["status"] == "BLOCKED"
    assert manifest["github"] == {
        "state": "UNAVAILABLE",
        "detail": {
            "code": "GITHUB_COLLECTION_FAILED",
            "error": "GitHub public inventory collection failed",
        },
    }
    assert manifest["counts"]["github_repositories"] is None
    assert manifest["counts"]["github_open_pull_requests"] is None
    assert sentinel not in json.dumps(manifest)
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    service.store.save_snapshot(manifest, service.signer.sign(manifest))
    before = service.store.latest_snapshot()
    before_events = service.store.events_since(0)
    before_receipts = service.store.list_receipts()

    def no_sign_on_read(_payload):
        raise AssertionError("GET/HEAD attempted to sign")

    monkeypatch.setattr(service.signer, "sign", no_sign_on_read)
    with TestClient(value) as client:
        response = client.get("/api/a11oy/v1/series-a/manifest")
        status = client.get("/api/a11oy/v1/series-a/status")
        head = client.head("/api/a11oy/v1/series-a/manifest")
        status_head = client.head("/api/a11oy/v1/series-a/status")

    assert response.status_code == status.status_code == 200
    assert response.json() == before
    assert response.json()["manifest"]["status"] == "BLOCKED"
    assert status.json()["state"] == "BLOCKED"
    assert status.json()["counts"]["github_repositories"] is None
    assert status.json()["counts"]["github_open_pull_requests"] is None
    decoded = base64.b64decode(response.json()["envelope"]["payload"]).decode()
    assert decoded == control._canonical(manifest).decode()
    assert sentinel not in decoded + response.text + status.text
    assert head.status_code == status_head.status_code == 200
    assert head.content == status_head.content == b""
    assert service.store.latest_snapshot() == before
    assert service.store.events_since(0) == before_events
    assert service.store.list_receipts() == before_receipts
    assert len(calls) == 1


def test_public_reads_withhold_legacy_counts_and_envelope_until_fresh_refresh(
    tmp_path: Path, monkeypatch
) -> None:
    collector, _ = public_github_collector(
        monkeypatch,
        [
            public_repository(),
            public_repository(
                name="private-name-sentinel",
                private=True,
                visibility="private",
                default_branch="private-branch-sentinel",
            ),
        ],
    )
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    service.collector = collector
    now = datetime.now(timezone.utc)
    legacy = {
        "schema": control.SCHEMA_MANIFEST,
        "observed_at": (now - timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
        "valid_until": (now + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        "status": "OBSERVED",
        "github": {
            "state": "OBSERVED",
            "value": {"repositories": [{"name": "private-name-sentinel"}]},
        },
        "counts": {"github_repositories": 987654321, "github_open_pull_requests": 765432109},
    }
    service.store.save_snapshot(legacy, service.signer.sign(legacy))
    before = service.store.latest_snapshot()
    before_receipts = service.store.list_receipts()
    before_events = service.store.events_since(0)
    original_sign = service.signer.sign

    def no_sign_on_read(_payload):
        raise AssertionError("GET/HEAD attempted to sign")

    monkeypatch.setattr(service.signer, "sign", no_sign_on_read)

    with TestClient(value) as client:
        unavailable = client.get("/api/a11oy/v1/series-a/manifest")
        unavailable_head = client.head("/api/a11oy/v1/series-a/manifest")
        unavailable_status = client.get("/api/a11oy/v1/series-a/status")
        unavailable_status_head = client.head("/api/a11oy/v1/series-a/status")
        assert unavailable.status_code == 503
        assert unavailable.json() == {
            "schema": control.SCHEMA_MANIFEST,
            "status": "UNAVAILABLE",
            "terminal": True,
            "detail": {
                "code": "PUBLIC_GITHUB_SNAPSHOT_REQUIRED",
                "github_inventory_scope": "public-only",
            },
        }
        assert unavailable.headers["cache-control"] == "no-store"
        assert unavailable_head.status_code == 503
        assert unavailable_head.content == b""
        assert "private-name-sentinel" not in unavailable.text
        assert "manifest" not in unavailable.json()
        assert "envelope" not in unavailable.json()
        assert unavailable_status.status_code == 200
        assert unavailable_status.json()["schema"] == control.SCHEMA_STATUS
        assert unavailable_status.json()["state"] == "UNAVAILABLE"
        assert unavailable_status.json()["terminal"] is True
        assert unavailable_status.json()["detail"] == {
            "code": "PUBLIC_GITHUB_SNAPSHOT_REQUIRED",
            "github_inventory_scope": "public-only",
        }
        assert unavailable_status.json()["runtime_boot_id"] == service.runtime_boot_id
        assert unavailable_status.json()["storage"] == service.store.storage_status()
        assert unavailable_status.json()["refresh_scheduler"] == service.scheduler_status()
        assert unavailable_status.headers["cache-control"] == "no-store"
        assert unavailable_status_head.status_code == 200
        assert unavailable_status_head.content == b""
        for field in ("counts", "github", "manifest", "envelope", "manifest_digest"):
            assert field not in unavailable_status.json()
        for sentinel in ("987654321", "765432109", "private-name-sentinel"):
            assert sentinel not in unavailable.text
            assert sentinel not in unavailable_status.text
        assert service.store.latest_snapshot() == before
        assert service.store.list_receipts() == before_receipts
        assert service.store.events_since(0) == before_events

        monkeypatch.setattr(service.signer, "sign", original_sign)
        refreshed = asyncio.run(
            service.refresh(
                "offline-privacy-regression",
                governance={"allowed": True, "decision": "ALLOW", "reason_codes": []},
            )
        )
        fresh_snapshot = service.store.latest_snapshot()

        monkeypatch.setattr(service.signer, "sign", no_sign_on_read)
        receipts_after_refresh = service.store.list_receipts()
        events_after_refresh = service.store.events_since(0)
        ready = client.get("/api/a11oy/v1/series-a/manifest")
        ready_head = client.head("/api/a11oy/v1/series-a/manifest")
        ready_status = client.get("/api/a11oy/v1/series-a/status")
        ready_status_head = client.head("/api/a11oy/v1/series-a/status")

    assert ready.status_code == 200
    assert ready.json() == fresh_snapshot
    assert ready_head.status_code == 200 and ready_head.content == b""
    assert ready_status.status_code == 200
    assert ready_status.json()["state"] == "OBSERVED"
    assert ready_status.json()["counts"] == refreshed["manifest"]["counts"]
    assert ready_status.json()["manifest_digest"] == fresh_snapshot["digest"]
    assert ready_status_head.status_code == 200 and ready_status_head.content == b""
    assert ready.json()["manifest"]["github_inventory_scope"] == "public-only"
    assert refreshed["manifest"]["counts"]["github_repositories"] == 1
    decoded = base64.b64decode(ready.json()["envelope"]["payload"]).decode()
    assert decoded == control._canonical(ready.json()["manifest"]).decode()
    for sentinel in ("private-name-sentinel", "private-branch-sentinel"):
        assert sentinel not in ready.text
        assert sentinel not in decoded
    assert service.store.latest_snapshot() == fresh_snapshot
    assert service.store.list_receipts() == receipts_after_refresh
    assert service.store.events_since(0) == events_after_refresh


def test_public_manifest_withholds_mismatched_private_envelope(
    tmp_path: Path, monkeypatch
) -> None:
    collector, _ = public_github_collector(monkeypatch, [public_repository()])
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    manifest = asyncio.run(collector.collect())
    private_payload = {
        **manifest,
        "github": {"state": "OBSERVED", "value": {"private": "private-name-sentinel"}},
    }
    service.store.save_snapshot(manifest, service.signer.sign(private_payload))

    with TestClient(value) as client:
        response = client.get("/api/a11oy/v1/series-a/manifest")
        status = client.get("/api/a11oy/v1/series-a/status")

    assert response.status_code == 503
    assert "private-name-sentinel" not in response.text
    assert "manifest" not in response.json()
    assert "envelope" not in response.json()
    assert status.json()["state"] == "UNAVAILABLE"
    assert "counts" not in status.json()


@pytest.mark.parametrize(
    "mutation",
    [
        "private-row", "extra-field", "value-extra-field", "missing-scope",
        "count-mismatch", "bool-repository-count", "bool-pr-count",
        "wrapper-extra-field", "detail-extra-field", "detail-non-boolean",
        "detail-null", "detail-empty", "detail-non-mapping",
    ],
)
def test_public_manifest_rejects_unsafe_marked_or_legacy_snapshots(
    tmp_path: Path, monkeypatch, mutation: str
) -> None:
    collector, _ = public_github_collector(monkeypatch, [public_repository()])
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    manifest = asyncio.run(collector.collect())
    row = manifest["github"]["value"]["repositories"][0]
    if mutation == "private-row":
        row["name"] = "private-name-sentinel"
        row["visibility"] = "private"
    elif mutation == "extra-field":
        row["private_metadata"] = "private-name-sentinel"
    elif mutation == "value-extra-field":
        manifest["github"]["value"]["private_metadata"] = "private-name-sentinel"
    elif mutation == "wrapper-extra-field":
        manifest["github"]["private_repository_names"] = ["private-name-sentinel"]
    elif mutation == "detail-extra-field":
        manifest["github"]["detail"]["private_repository_names"] = ["private-name-sentinel"]
    elif mutation == "detail-non-boolean":
        manifest["github"]["detail"]["authenticated"] = 1
    elif mutation == "detail-null":
        manifest["github"]["detail"] = None
    elif mutation == "detail-empty":
        manifest["github"]["detail"] = {}
    elif mutation == "detail-non-mapping":
        manifest["github"]["detail"] = ["private-name-sentinel"]
    elif mutation == "missing-scope":
        manifest.pop("github_inventory_scope")
    elif mutation == "bool-repository-count":
        manifest["counts"]["github_repositories"] = True
    elif mutation == "bool-pr-count":
        manifest["github"]["value"]["open_pull_request_count"] = 1
        manifest["counts"]["github_open_pull_requests"] = True
    else:
        manifest["counts"]["github_repositories"] = 999
    service.store.save_snapshot(manifest, service.signer.sign(manifest))
    before = service.store.latest_snapshot()
    before_events = service.store.events_since(0)
    before_receipts = service.store.list_receipts()

    def no_sign_on_read(_payload):
        raise AssertionError("GET/HEAD attempted to sign")

    monkeypatch.setattr(service.signer, "sign", no_sign_on_read)

    with TestClient(value) as client:
        response = client.get("/api/a11oy/v1/series-a/manifest")
        status = client.get("/api/a11oy/v1/series-a/status")
        head = client.head("/api/a11oy/v1/series-a/manifest")
        status_head = client.head("/api/a11oy/v1/series-a/status")

    assert response.status_code == 503
    assert "private-name-sentinel" not in response.text
    assert "envelope" not in response.json()
    assert status.json()["state"] == "UNAVAILABLE"
    assert status.json()["detail"]["code"] == "PUBLIC_GITHUB_SNAPSHOT_REQUIRED"
    assert "private-name-sentinel" not in status.text
    for field in ("counts", "github", "manifest", "envelope"):
        assert field not in status.json()
    assert head.status_code == 503 and status_head.status_code == 200
    assert head.content == status_head.content == b""
    assert service.store.latest_snapshot() == before
    assert service.store.events_since(0) == before_events
    assert service.store.list_receipts() == before_receipts


@pytest.mark.parametrize(
    "mutation",
    [
        "wrapper-extra-field", "detail-extra-field", "null-value", "populated-value",
        "raw-error", "wrong-error-class", "wrong-http-code", "bool-http-status",
        "successful-http-status", "null-detail", "empty-detail", "authenticated-detail",
        "generic-extra-field", "generic-raw-error",
    ],
)
def test_public_unavailable_diagnostics_reject_unadmitted_fields_atomically(
    tmp_path: Path, monkeypatch, mutation: str
) -> None:
    collector, _ = public_github_collector(monkeypatch, [], repository_status=401)
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    manifest = asyncio.run(collector.collect())
    github = manifest["github"]
    detail = github["detail"]
    if mutation == "wrapper-extra-field":
        github["private_repository_names"] = ["private-name-sentinel"]
    elif mutation == "detail-extra-field":
        detail["private_repository_names"] = ["private-name-sentinel"]
    elif mutation == "null-value":
        github["value"] = None
    elif mutation == "populated-value":
        github["value"] = {"private_repository_names": ["private-name-sentinel"]}
    elif mutation == "raw-error":
        detail["error"] = "private-name-sentinel"
    elif mutation == "wrong-error-class":
        detail["error_class"] = "LocalProtocolError"
    elif mutation == "wrong-http-code":
        detail["code"] = "GITHUB_HTTP_UNAVAILABLE"
    elif mutation == "bool-http-status":
        detail["http_status"] = True
    elif mutation == "successful-http-status":
        detail["http_status"] = 200
        detail["error"] = "HTTP 200"
        detail["code"] = "GITHUB_HTTP_UNAVAILABLE"
    elif mutation == "null-detail":
        github["detail"] = None
    elif mutation == "empty-detail":
        github["detail"] = {}
    elif mutation == "authenticated-detail":
        github["detail"] = {"authenticated": True}
    else:
        github["detail"] = {
            "code": "GITHUB_COLLECTION_FAILED",
            "error": "GitHub public inventory collection failed",
        }
        if mutation == "generic-extra-field":
            github["detail"]["private_repository_names"] = ["private-name-sentinel"]
        else:
            github["detail"]["error"] = "private-name-sentinel"
    service.store.save_snapshot(manifest, service.signer.sign(manifest))
    before = service.store.latest_snapshot()
    before_events = service.store.events_since(0)
    before_receipts = service.store.list_receipts()

    def no_sign_on_read(_payload):
        raise AssertionError("GET/HEAD attempted to sign")

    monkeypatch.setattr(service.signer, "sign", no_sign_on_read)
    with TestClient(value) as client:
        response = client.get("/api/a11oy/v1/series-a/manifest")
        status = client.get("/api/a11oy/v1/series-a/status")
        head = client.head("/api/a11oy/v1/series-a/manifest")
        status_head = client.head("/api/a11oy/v1/series-a/status")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "PUBLIC_GITHUB_SNAPSHOT_REQUIRED"
    assert "private-name-sentinel" not in response.text + status.text
    assert status.json()["state"] == "UNAVAILABLE"
    for field in ("manifest", "envelope", "github", "counts"):
        assert field not in response.json()
        assert field not in status.json()
    assert head.status_code == 503 and status_head.status_code == 200
    assert head.content == status_head.content == b""
    assert service.store.latest_snapshot() == before
    assert service.store.events_since(0) == before_events
    assert service.store.list_receipts() == before_receipts


def test_unsigned_safe_public_observation_is_not_signed_executable_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    collector, _ = public_github_collector(monkeypatch, [public_repository()])
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    manifest = asyncio.run(collector.collect())
    digest = service.store.save_snapshot(manifest, service.signer.sign(manifest))
    before = service.store.latest_snapshot()

    def no_sign_on_read(_payload):
        raise AssertionError("GET attempted to sign")

    monkeypatch.setattr(service.signer, "sign", no_sign_on_read)
    with TestClient(value) as client:
        response = client.get("/api/a11oy/v1/series-a/manifest")
        status = client.get("/api/a11oy/v1/series-a/status")

    assert response.status_code == 200
    assert status.json()["state"] == "OBSERVED"
    assert response.json()["envelope"]["signature_status"] == "UNSIGNED_UNAVAILABLE"
    assert response.json()["envelope"]["signatures"] == []
    assert service._fresh_evidence_reasons(
        [{"label": "OBSERVED", "content_digest": digest}]
    ) == ["SIGNED_SERVER_EVIDENCE_REQUIRED"]
    assert service.store.latest_snapshot() == before


def test_public_manifest_can_publish_honest_authentication_failure(
    tmp_path: Path, monkeypatch
) -> None:
    collector, _ = public_github_collector(
        monkeypatch, [], repository_status=401
    )
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    manifest = asyncio.run(collector.collect())
    service.store.save_snapshot(manifest, service.signer.sign(manifest))

    with TestClient(value) as client:
        response = client.get("/api/a11oy/v1/series-a/manifest")
        status = client.get("/api/a11oy/v1/series-a/status")

    assert response.status_code == 200
    assert response.json()["manifest"]["status"] == "BLOCKED"
    assert response.json()["manifest"]["github"]["detail"]["http_status"] == 401
    assert response.json()["manifest"]["counts"]["github_repositories"] is None
    assert status.json()["state"] == "BLOCKED"
    assert status.json()["counts"]["github_repositories"] is None
    assert status.json()["counts"]["github_open_pull_requests"] is None


def accepts_public_snapshot(manifest):
    payload = base64.b64encode(control._canonical(manifest)).decode()
    return control._public_github_snapshot_ready({"manifest": manifest, "envelope": {"payload": payload}})


@pytest.mark.parametrize("stage", ["REPOSITORIES", "PULL_REQUEST_SEARCH"])
@pytest.mark.parametrize("status,headers,wait", [
    (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1600", "Retry-After": "70"}, 600),
    (403, {"Retry-After": "360"}, 360),
    (403, {"Retry-After": "Thu, 01 Jan 1970 00:20:00 GMT"}, 200),
    (429, {}, 60),
    (429, {"Retry-After": "400"}, 400),
])
def test_github_throttle_is_stage_bound_and_resumes_with_a_new_full_read(
    monkeypatch, stage, status, headers, wait
):
    replies = [] if stage == "REPOSITORIES" else [control.httpx.Response(200, json=[public_repository()])]
    replies.append(control.httpx.Response(status, headers={**headers, "X-Trace": "private-header"},
                                          json={"message": "private-body"}))
    collector, calls = public_github_collector(monkeypatch, [public_repository()], replies=replies)
    now = 100.0
    monkeypatch.setattr(control, "time", SimpleNamespace(time=lambda: 1000, monotonic=lambda: now))
    first = asyncio.run(collector.collect())
    expected_calls = 1 if stage == "REPOSITORIES" else 2
    assert len(calls) == expected_calls
    assert first["github"]["detail"] == {
        "code": "GITHUB_RATE_LIMITED", "stage": stage, "http_status": status,
        "error_class": "GitHubHTTPError", "error": f"HTTP {status}",
    }
    now += wait - 1
    deferred = asyncio.run(collector.collect())
    assert len(calls) == expected_calls
    assert deferred["github"]["detail"]["code"] == "GITHUB_RETRY_DEFERRED"
    assert deferred["github"]["detail"]["stage"] == stage
    for snapshot in (first, deferred):
        assert accepts_public_snapshot(snapshot)
        assert snapshot["status"] == "BLOCKED"
        assert snapshot["critical_failures"] == ["github_inventory_unavailable"]
        assert snapshot["counts"]["github_repositories"] is None
        assert snapshot["counts"]["github_open_pull_requests"] is None
        assert "private-" not in json.dumps(snapshot)
        assert not accepts_public_snapshot({**snapshot, "status": "OBSERVED"})
        assert not accepts_public_snapshot({**snapshot, "critical_failures": []})
        detail = snapshot["github"]["detail"]
        for mutation in ({"stage": "private-value"}, {"retry-after": "private-value"}):
            changed = {**snapshot["github"], "detail": {**detail, **mutation}}
            assert not accepts_public_snapshot({**snapshot, "github": changed})
    now += 1
    fresh = asyncio.run(collector.collect())
    assert fresh["status"] == "OBSERVED"
    assert fresh["counts"]["github_open_pull_requests"] == 5
    assert [c.url.path for c in calls[expected_calls:]] == ["/orgs/szl-holdings/repos", "/search/issues"]


@pytest.mark.parametrize("headers", [{}, {"Retry-After": "private-value"}, {"X-RateLimit-Remaining": "1"}])
def test_ambiguous_forbidden_reports_stage_without_claiming_quota(monkeypatch, headers):
    replies = [control.httpx.Response(200, json=[]), control.httpx.Response(403, headers=headers)]
    collector, calls = public_github_collector(monkeypatch, [], replies=replies)
    snapshot = asyncio.run(collector.collect())
    assert len(calls) == 2 and snapshot["status"] == "BLOCKED"
    assert accepts_public_snapshot(snapshot)
    detail = snapshot["github"]["detail"]
    assert detail["code"] == "GITHUB_HTTP_UNAVAILABLE"
    assert detail.pop("stage") == "PULL_REQUEST_SEARCH"
    assert accepts_public_snapshot(snapshot)  # original four-field diagnostic
    assert "private-value" not in json.dumps(snapshot)


@pytest.mark.parametrize("payload", [
    None, [], {}, {"total_count": 5}, {"incomplete_results": False},
    {"total_count": 1, "incomplete_results": True},
    {"total_count": 0, "incomplete_results": 0},
    *({"total_count": v, "incomplete_results": False} for v in (None, -1, 0.1, "2", True)),
    pytest.param({"total_count": 0, "incomplete_results": False}, id="page-missing"),
    pytest.param({"total_count": 0, "incomplete_results": False, "items": {}}, id="page-not-array"),
    pytest.param({"total_count": 0, "incomplete_results": False, "items": [{"id": 17}]}, id="page-with-zero-total"),
    pytest.param({"total_count": 7, "incomplete_results": False, "items": []}, id="page-empty-with-matches"),
    pytest.param({"total_count": 7, "incomplete_results": False, "items": [None]}, id="page-malformed-row"),
    pytest.param({"total_count": 7, "incomplete_results": False, "items": [{}, {}]}, id="page-over-limit"),
])
def test_github_incomplete_search_never_reports_a_count(monkeypatch, payload):
    collector, calls = public_github_collector(monkeypatch, [], replies=[
        control.httpx.Response(200, json=[public_repository()]),
        control.httpx.Response(200, content=json.dumps(payload)),
    ])
    snapshot = asyncio.run(collector.collect())
    assert len(calls) == 2 and snapshot["status"] == "BLOCKED"
    assert accepts_public_snapshot(snapshot)
    assert snapshot["github"]["state"] == "UNAVAILABLE"
    assert snapshot["counts"]["github_repositories"] is None
    assert snapshot["counts"]["github_open_pull_requests"] is None


def test_malformed_repository_page_withholds_partial_count_and_recovers(monkeypatch) -> None:
    replies = [control.httpx.Response(200, json=[public_repository(), None])]
    collector, calls = public_github_collector(monkeypatch, [], replies=replies)
    failed = asyncio.run(collector.collect())

    assert len(calls) == 1
    assert failed["status"] == "BLOCKED"
    assert failed["github"] == {"state": "UNAVAILABLE", "detail": control._github_failure_detail()}
    assert failed["counts"]["github_repositories"] is None
    assert failed["counts"]["github_open_pull_requests"] is None
    assert accepts_public_snapshot(failed)

    replies.extend([
        control.httpx.Response(200, json=[public_repository()]),
        control.httpx.Response(200, json={"total_count": 0, "incomplete_results": False, "items": []}),
    ])
    recovered = asyncio.run(collector.collect())
    assert recovered["github_inventory_scope"] == "public-only"
    assert recovered["github"]["state"] == "OBSERVED"
    assert recovered["counts"]["github_repositories"] == 1
    assert recovered["counts"]["github_open_pull_requests"] == 0
    assert accepts_public_snapshot(recovered)


def test_github_public_inventory_retains_bounded_pagination(monkeypatch) -> None:
    collector, calls = public_github_collector(
        monkeypatch, [public_repository()] * 100
    )

    observed = asyncio.run(collector.github())

    assert observed.state == "UNAVAILABLE"
    assert observed.detail == {
        "code": "GITHUB_COLLECTION_FAILED",
        "error": "GitHub public inventory collection failed",
    }
    assert len(calls) == control.MAX_PAGES
    assert all(request.url.params["type"] == "public" for request in calls)
    assert all(request.url.path.endswith("/repos") for request in calls)


@pytest.mark.parametrize("boundary", ["body-limit", "wrong-origin", "redirect-origin"])
def test_public_collector_retains_json_response_boundaries(
    monkeypatch, boundary: str
) -> None:
    collector, _ = public_github_collector(monkeypatch, [])
    url = "https://api.github.com/orgs/szl-holdings/repos"
    if boundary == "wrong-origin":
        url = "https://not-github.invalid/orgs/szl-holdings/repos"
    elif boundary == "body-limit":
        monkeypatch.setattr(control, "MAX_RESPONSE_BYTES", 1)

    class FixedClient:
        async def get(self, requested_url, *, params=None):
            assert boundary == "redirect-origin"
            return control.httpx.Response(
                200,
                json=[],
                request=control.httpx.Request("GET", "https://not-github.invalid/repos"),
            )

    async def observe() -> None:
        if boundary == "redirect-origin":
            await collector._json(FixedClient(), url, allowed_host="api.github.com")
        else:
            async with control.httpx.AsyncClient() as client:
                await collector._json(client, url, allowed_host="api.github.com")

    expected = {
        "body-limit": "response exceeded byte limit",
        "wrong-origin": "outbound URL left the fixed HTTPS origin",
        "redirect-origin": "redirect left the fixed HTTPS origin",
    }
    with pytest.raises(RuntimeError, match=expected[boundary]):
        asyncio.run(observe())


def observed_evidence(
    service: control.Service,
    *,
    status: str = "OBSERVED",
    critical_failures: list[str] | None = None,
) -> list[dict[str, str]]:
    now = datetime.now(timezone.utc)
    observed_at = now.isoformat().replace("+00:00", "Z")
    valid_until = (now + timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    manifest = {
        "schema": control.SCHEMA_MANIFEST,
        "observed_at": observed_at,
        "valid_until": valid_until,
        "source_revision": "a" * 40,
        "status": status,
        "critical_failures": (
            critical_failures
            if critical_failures is not None
            else ([] if status == "OBSERVED" else ["ESTATE_BLOCKED"])
        ),
        "counts": {},
    }
    envelope = service.signer.sign(manifest)
    digest = service.store.save_snapshot(manifest, envelope)
    return [
        {
            "evidence_id": "estate-snapshot",
            "label": "OBSERVED",
            "content_digest": digest,
            "observed_at": observed_at,
            "valid_until": valid_until,
            "source_revision": manifest["source_revision"],
            "signature_status": envelope["signature_status"],
        }
    ]


def test_refresh_interval_is_bounded_before_snapshot_ttl(monkeypatch) -> None:
    monkeypatch.delenv("A11OY_SERIES_A_REFRESH_INTERVAL_SECONDS", raising=False)
    assert control._refresh_interval_seconds() == 240
    assert control._refresh_interval_seconds() < control.TTL_SECONDS

    monkeypatch.setenv("A11OY_SERIES_A_REFRESH_INTERVAL_SECONDS", "1")
    assert (
        control._refresh_interval_seconds()
        == control.MIN_REFRESH_INTERVAL_SECONDS
    )

    monkeypatch.setenv("A11OY_SERIES_A_REFRESH_INTERVAL_SECONDS", "999")
    assert (
        control._refresh_interval_seconds()
        == control.MAX_REFRESH_INTERVAL_SECONDS
    )

    monkeypatch.setenv("A11OY_SERIES_A_REFRESH_INTERVAL_SECONDS", "invalid")
    assert (
        control._refresh_interval_seconds()
        == control.DEFAULT_REFRESH_INTERVAL_SECONDS
    )


def test_periodic_refresh_retries_and_records_failure_honestly(
    tmp_path: Path, monkeypatch
) -> None:
    service = control.Service(str(tmp_path / "series-a.sqlite3"))
    actors: list[str] = []
    sleeps: list[int] = []

    async def refresh(actor: str) -> dict[str, object]:
        actors.append(actor)
        if actor == "startup":
            raise RuntimeError("collector unavailable")
        return {}

    async def sleep(seconds: int) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(service, "refresh", refresh)
    monkeypatch.setattr(control.asyncio, "sleep", sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service._refresh_loop())

    events = service.store.events_since(0)
    assert actors == ["startup", "periodic"]
    assert len(sleeps) == 2
    assert all(
        0 <= value <= control.DEFAULT_REFRESH_INTERVAL_SECONDS
        for value in sleeps
    )
    assert events[-1]["kind"] == "estate.refresh.failed"
    assert events[-1]["payload"] == {
        "actor": "startup",
        "retry_in_seconds": control.DEFAULT_REFRESH_INTERVAL_SECONDS,
        "error_class": "RuntimeError",
        "error": "collector unavailable",
    }


@pytest.mark.parametrize("stage", ["REPOSITORIES", "PULL_REQUEST_SEARCH"])
@pytest.mark.parametrize("wait,starts", [
    (60, [0, 60]),
    (240, [0, 240]),
    (245, [0, 240, 270]),  # keep the minimum interval between refreshes
    (600, [0, 240, 480, 600]),
])
def test_periodic_github_recovery_honours_deadline_and_refresh_bounds(
    tmp_path: Path, monkeypatch, stage, wait, starts
) -> None:
    replies = [] if stage == "REPOSITORIES" else [control.httpx.Response(200, json=[public_repository()])]
    replies.append(control.httpx.Response(429, headers={"Retry-After": str(wait)}))
    collector, calls = public_github_collector(monkeypatch, [public_repository()], replies=replies)
    service = control.Service(str(tmp_path / "series-a.sqlite3"))
    service.collector = collector
    monkeypatch.setenv("A11OY_SERIES_A_REFRESH_INTERVAL_SECONDS", "240")
    now = 0
    monkeypatch.setattr(control, "time", SimpleNamespace(time=lambda: 1000 + now, monotonic=lambda: now))
    cycles = []
    refresh = service.refresh

    async def timed_refresh(actor):
        nonlocal now
        cycles.append(now)
        result = await refresh(actor)
        now += 12  # work after GitHub responds must not extend the provider wait
        return result

    async def sleep(seconds):
        nonlocal now
        assert not service.refresh_lock.locked()
        snapshot = service.store.latest_snapshot()["manifest"]
        if len(cycles) == len(starts):
            assert snapshot["status"] == "OBSERVED"
            assert snapshot["counts"]["github_repositories"] == 1
            assert snapshot["counts"]["github_open_pull_requests"] == 5
            assert [r.url.path for r in calls[-2:]] == ["/orgs/szl-holdings/repos", "/search/issues"]
            assert seconds == 228
            raise asyncio.CancelledError
        assert len(calls) == (1 if stage == "REPOSITORIES" else 2)
        assert snapshot["status"] == "BLOCKED"
        assert snapshot["counts"]["github_repositories"] is None
        assert snapshot["counts"]["github_open_pull_requests"] is None
        detail = snapshot["github"]["detail"]
        assert detail["stage"] == stage
        assert detail["code"] == ("GITHUB_RATE_LIMITED" if len(cycles) == 1 else "GITHUB_RETRY_DEFERRED")
        now += seconds

    monkeypatch.setattr(service, "refresh", timed_refresh)
    monkeypatch.setattr(control.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service._refresh_loop())
    assert cycles == starts


def test_github_retry_accelerates_once_until_a_complete_observation(tmp_path: Path, monkeypatch) -> None:
    replies = [
        control.httpx.Response(429),
        control.httpx.Response(429),
        control.httpx.Response(403),  # ambiguous refusal cannot rearm the early attempt
        control.httpx.Response(429),
        control.httpx.Response(200, json=[public_repository()]),
        control.httpx.Response(200, json={"total_count": 0, "incomplete_results": False, "items": []}),
        control.httpx.Response(429),
    ]
    collector, calls = public_github_collector(monkeypatch, [], replies=replies)
    service = control.Service(str(tmp_path / "series-a.sqlite3"))
    service.collector = collector
    monkeypatch.setenv("A11OY_SERIES_A_REFRESH_INTERVAL_SECONDS", "240")
    now = 0
    monkeypatch.setattr(control, "time", SimpleNamespace(time=lambda: 1000 + now, monotonic=lambda: now))
    delays = []

    async def sleep(seconds):
        nonlocal now
        delays.append(seconds)
        if len(delays) == 6:
            raise asyncio.CancelledError
        now += seconds

    monkeypatch.setattr(control.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service._refresh_loop())
    assert len(calls) == 7
    assert delays == [60, 240, 240, 240, 240, 60]


def test_periodic_schedule_accounts_for_collection_time(
) -> None:
    assert control._refresh_delay_seconds(240, 75.0) == 165.0
    assert control._refresh_delay_seconds(240, 240.0) == 0.0
    assert control._refresh_delay_seconds(240, 300.0) == 0.0
    assert control._refresh_delay_seconds(240, -1.0) == 240.0


def test_required_storage_mount_fails_closed_when_not_attached(
    tmp_path: Path, monkeypatch
) -> None:
    mount = tmp_path / "data"
    database = mount / "a11oy" / "series-a" / "control-plane.sqlite3"
    monkeypatch.setenv("A11OY_REQUIRE_PERSISTENT_STORAGE", "1")
    monkeypatch.setenv("A11OY_SERIES_A_REQUIRE_MOUNT", str(mount))
    monkeypatch.setattr(control.os.path, "ismount", lambda _: False)

    with pytest.raises(RuntimeError, match="storage mount is not attached"):
        control.Store(str(database))

    assert not database.exists()


def test_persistent_store_identity_and_chain_survive_reopen(
    tmp_path: Path, monkeypatch
) -> None:
    mount = tmp_path / "data"
    database = mount / "a11oy" / "series-a" / "control-plane.sqlite3"
    monkeypatch.setenv("A11OY_REQUIRE_PERSISTENT_STORAGE", "1")
    monkeypatch.setenv("A11OY_SERIES_A_REQUIRE_MOUNT", str(mount))
    monkeypatch.setenv("A11OY_SERIES_A_SQLITE_JOURNAL", "DELETE")
    monkeypatch.setattr(
        control.os.path,
        "ismount",
        lambda value: Path(value).resolve() == mount.resolve(),
    )

    first = control.Store(str(database))
    signer = control.ReceiptSigner()
    receipt = first.append_receipt("restart-proof", {"value": 1}, signer)
    before = first.storage_status()

    reopened = control.Store(str(database))
    after = reopened.storage_status()

    assert before["persistence_required"] is True
    assert before["mount_verified"] is True
    assert before["journal_mode"] == "DELETE"
    assert before["instance_id"] == after["instance_id"]
    assert before["created_at"] == after["created_at"]
    assert after["receipt_count"] == 1
    assert after["last_receipt_sequence"] == 1
    assert after["chain_head"] == receipt["receipt_hash"]


def test_invalid_sqlite_journal_mode_fails_closed(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("A11OY_SERIES_A_SQLITE_JOURNAL", "MEMORY")
    with pytest.raises(RuntimeError, match="must be one of"):
        control.Store(str(tmp_path / "series-a.sqlite3"))


def test_refresh_fails_closed_before_collection_when_governance_denies(
    tmp_path: Path, monkeypatch
) -> None:
    service = control.Service(str(tmp_path / "series-a.sqlite3"))
    collected = False

    async def collect() -> dict[str, object]:
        nonlocal collected
        collected = True
        return {}

    monkeypatch.setattr(service.collector, "collect", collect)
    monkeypatch.setattr(
        service,
        "_governance_gate",
        lambda action: {
            "allowed": False,
            "decision": "DENY",
            "reason_codes": ["TEST_GOVERNANCE_DENY"],
        },
    )

    with pytest.raises(control.HTTPException) as error:
        asyncio.run(service.refresh("periodic"))

    receipts = service.store.list_receipts()
    assert error.value.status_code == 403
    assert collected is False
    assert receipts[0]["kind"] == "estate.refresh.authorization"
    assert receipts[0]["receipt"]["payload"]["decision"] == "DENY"
    assert receipts[0]["receipt"]["payload"]["reason_codes"] == [
        "TEST_GOVERNANCE_DENY"
    ]


def test_snapshot_history_is_bounded_without_pruning_receipts(
    tmp_path: Path,
) -> None:
    service = control.Service(str(tmp_path / "series-a.sqlite3"))
    total = control.MAX_SNAPSHOT_HISTORY + 5
    for index in range(total):
        observed_at = (
            datetime.now(timezone.utc) + timedelta(seconds=index)
        ).isoformat().replace("+00:00", "Z")
        manifest = {
            "schema": control.SCHEMA_MANIFEST,
            "observed_at": observed_at,
            "valid_until": (
                datetime.now(timezone.utc)
                + timedelta(minutes=5, seconds=index)
            ).isoformat().replace("+00:00", "Z"),
            "status": "OBSERVED",
            "counts": {"index": index},
        }
        service.store.save_snapshot(manifest, service.signer.sign(manifest))
        service.store.append_receipt(
            "snapshot.test",
            {"index": index},
            service.signer,
        )

    with service.store.connect() as db:
        snapshot_count = db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        receipt_count = db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]

    assert snapshot_count == control.MAX_SNAPSHOT_HISTORY
    assert receipt_count == total
    assert service.store.latest_snapshot()["manifest"]["counts"]["index"] == total - 1


def test_background_refresh_cancels_cleanly_on_shutdown(
    tmp_path: Path, monkeypatch
) -> None:
    service = control.Service(str(tmp_path / "series-a.sqlite3"))
    monkeypatch.setenv("A11OY_SERIES_A_STARTUP_REFRESH", "1")

    async def scenario() -> None:
        entered = asyncio.Event()

        async def refresh(actor: str) -> dict[str, object]:
            assert actor == "startup"
            entered.set()
            await asyncio.Event().wait()
            return {}

        monkeypatch.setattr(service, "refresh", refresh)
        await service.start()
        await entered.wait()
        task = service.background_task
        assert task is not None
        await service.stop()
        assert task.cancelled()
        assert service.background_task is None
        assert service.started is False

    asyncio.run(scenario())


def test_startup_refresh_zero_disables_periodic_task(
    tmp_path: Path, monkeypatch
) -> None:
    service = control.Service(str(tmp_path / "series-a.sqlite3"))
    monkeypatch.setenv("A11OY_SERIES_A_STARTUP_REFRESH", "0")

    asyncio.run(service.start())

    assert service.background_task is None
    assert service.store.events_since(0)[-1]["kind"] == "estate.refresh.skipped"


def test_canonical_startup_starts_registered_refresh_once(
    tmp_path: Path, monkeypatch
) -> None:
    value = FastAPI()
    monkeypatch.setenv("A11OY_SERIES_A_STARTUP_REFRESH", "1")
    control.register(value, db_path=str(tmp_path / "series-a.sqlite3"))
    service = value.state.szl_series_a_service

    async def scenario() -> None:
        entered = asyncio.Event()

        async def refresh(actor: str) -> dict[str, object]:
            assert actor == "startup"
            entered.set()
            await asyncio.Event().wait()
            return {}

        monkeypatch.setattr(service, "refresh", refresh)
        first = await control.start_registered_service(value)
        task = service.background_task
        second = await control.start_registered_service(value)
        await entered.wait()

        assert first["state"] == "RUNNING"
        assert first["task_running"] is True
        assert second["state"] == "RUNNING"
        assert service.background_task is task
        await service.stop()

    asyncio.run(scenario())


def test_routes_are_front_moved_and_head_is_bodyless(tmp_path: Path) -> None:
    value = app(tmp_path)
    paths = [getattr(route, "path", None) for route in value.routes]
    assert paths.index("/series-a") < paths.index("/openapi.json")
    with TestClient(value) as client:
        page = client.get("/series-a")
        head = client.head("/series-a")
        status = client.get("/api/a11oy/v1/series-a/status")
    assert page.status_code == 200
    assert "Series‑A Live Control Plane" in page.text
    assert head.status_code == 200 and head.content == b""
    assert status.status_code == 200
    assert status.json()["terminal"] is True


def test_direct_refresh_is_restricted_to_the_passport_flow(
    tmp_path: Path, monkeypatch
) -> None:
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    observed_evidence(service)
    collected = False

    async def collect() -> dict[str, object]:
        nonlocal collected
        collected = True
        return {}

    monkeypatch.setattr(service.collector, "collect", collect)

    with TestClient(value) as client:
        before_receipts = service.store.list_receipts()
        before_events = service.store.events_since(0)
        response = client.post(
            "/api/a11oy/v1/series-a/refresh",
            json={"actor": "browser-shortcut"},
        )
        after_receipts = service.store.list_receipts()
        after_events = service.store.events_since(0)

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "DIRECT_REFRESH_DISABLED",
        "required_flow": [
            "/api/a11oy/v1/series-a/passports/evaluate",
            "/api/a11oy/v1/series-a/passports/execute",
        ],
    }
    assert collected is False
    assert after_receipts == before_receipts
    assert after_events == before_events


def test_governed_refresh_passport_executes_once(
    tmp_path: Path, monkeypatch
) -> None:
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    evidence = observed_evidence(service)
    collected = 0

    async def collect() -> dict[str, object]:
        nonlocal collected
        collected += 1
        now = datetime.now(timezone.utc)
        manifest: dict[str, object] = {
            "schema": control.SCHEMA_MANIFEST,
            "observed_at": now.isoformat().replace("+00:00", "Z"),
            "valid_until": (now + timedelta(minutes=5))
            .isoformat()
            .replace("+00:00", "Z"),
            "source_revision": "a" * 40,
            "status": "OBSERVED",
            "critical_failures": [],
            "counts": {"github_repositories": 57},
        }
        manifest["manifest_digest"] = control._sha(manifest)
        return manifest

    monkeypatch.setattr(service.collector, "collect", collect)

    with TestClient(value) as client:
        evaluated = client.post(
            "/api/a11oy/v1/series-a/passports/evaluate",
            json={
                "principal_id": "series-a-ui",
                "action": {
                    "type": "estate.refresh",
                    "target": "szl://estate/current",
                    "impact": "MODERATE",
                    "irreversible": False,
                },
                "evidence": evidence,
            },
        )
        assert evaluated.status_code == 200
        digest = evaluated.json()["passport_digest"]
        executed = client.post(
            "/api/a11oy/v1/series-a/passports/execute",
            json={"passport_digest": digest},
        )
        replay = client.post(
            "/api/a11oy/v1/series-a/passports/execute",
            json={"passport_digest": digest},
        )

    assert evaluated.json()["passport"]["decision"] == "ALLOW"
    assert executed.status_code == 200
    assert executed.json()["outcome"]["status"] == "SUCCEEDED"
    assert executed.json()["outcome"]["estate_status"] == "OBSERVED"
    assert service.store.load_passport(digest)["attempts"] == 1
    assert collected == 1
    assert replay.status_code == 409


def test_passport_blocks_unknown_evidence_and_writes_signed_or_honestly_unsigned_receipt(tmp_path: Path) -> None:
    value = app(tmp_path)
    observed_evidence(value.state.szl_series_a_service)
    with TestClient(value) as client:
        response = client.post(
            "/api/a11oy/v1/series-a/passports/evaluate",
            json={
                "principal_id": "tester",
                "action": {
                    "type": "estate.refresh",
                    "target": "szl://estate/current",
                    "impact": "MODERATE",
                    "irreversible": False,
                },
                "evidence": [
                    {
                        "evidence_id": "e1",
                        "label": "UNKNOWN",
                        "content_digest": "e" * 64,
                    }
                ],
            },
        )
        receipts = client.get("/api/a11oy/v1/series-a/receipts").json()["items"]
    assert response.status_code == 200
    body = response.json()
    assert body["passport"]["decision"] == "BLOCK"
    assert "NON_ACTIONABLE_EVIDENCE" in body["passport"]["reason_codes"]
    assert receipts[0]["envelope"]["signature_status"] in {
        "SIGNED",
        "UNSIGNED_UNAVAILABLE",
        "UNSIGNED_ERROR",
    }


def test_receipt_readback_honors_bounded_limit_without_caching(
    tmp_path: Path,
) -> None:
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    appended = [
        service.store.append_receipt(
            "test.receipt",
            {"index": index},
            service.signer,
        )
        for index in range(60)
    ]

    with TestClient(value) as client:
        default = client.get("/api/a11oy/v1/series-a/receipts")
        expanded = client.get(
            "/api/a11oy/v1/series-a/receipts?limit=200"
        )
        head = client.head(
            "/api/a11oy/v1/series-a/receipts?limit=200"
        )
        duplicate = client.get(
            "/api/a11oy/v1/series-a/receipts?limit=50&limit=200"
        )
        invalid = client.get(
            "/api/a11oy/v1/series-a/receipts?limit=201"
        )
        recovered = client.get(
            "/api/a11oy/v1/series-a/receipts/"
            + appended[0]["receipt_hash"]
        )
        recovered_head = client.head(
            "/api/a11oy/v1/series-a/receipts/"
            + appended[0]["receipt_hash"]
        )
        recovered_query = client.get(
            "/api/a11oy/v1/series-a/receipts?receipt_hash="
            + appended[0]["receipt_hash"]
        )
        recovered_query_head = client.head(
            "/api/a11oy/v1/series-a/receipts?receipt_hash="
            + appended[0]["receipt_hash"]
        )
        duplicate_query = client.get(
            "/api/a11oy/v1/series-a/receipts?receipt_hash="
            + appended[0]["receipt_hash"]
            + "&receipt_hash="
            + appended[1]["receipt_hash"]
        )
        mixed_query = client.get(
            "/api/a11oy/v1/series-a/receipts?receipt_hash="
            + appended[0]["receipt_hash"]
            + "&limit=200"
        )
        missing_query = client.get(
            "/api/a11oy/v1/series-a/receipts?receipt_hash=" + ("f" * 64)
        )
        malformed_query = client.get(
            "/api/a11oy/v1/series-a/receipts?receipt_hash=not-a-hash"
        )
        missing = client.get(
            "/api/a11oy/v1/series-a/receipts/" + ("f" * 64)
        )
        malformed = client.get(
            "/api/a11oy/v1/series-a/receipts/not-a-hash"
        )

    assert default.status_code == 200
    assert default.json()["limit"] == 50
    assert len(default.json()["items"]) == 50
    assert expanded.status_code == 200
    assert expanded.headers["cache-control"] == "no-store"
    assert expanded.json()["limit"] == 200
    assert len(expanded.json()["items"]) == 60
    assert appended[0]["receipt_hash"] in {
        item["receipt_hash"] for item in expanded.json()["items"]
    }
    assert head.status_code == 200
    assert head.headers["cache-control"] == "no-store"
    assert duplicate.status_code == 400
    assert invalid.status_code == 422
    assert recovered.status_code == 200
    assert recovered.headers["cache-control"] == "no-store"
    assert recovered.json()["schema"] == (
        "szl.series-a-receipt-recovery/v1"
    )
    assert recovered.json()["item"]["receipt_hash"] == (
        appended[0]["receipt_hash"]
    )
    assert recovered.json()["storage"]["receipt_count"] == 60
    assert recovered_head.status_code == 200
    assert recovered_head.headers["cache-control"] == "no-store"
    assert recovered_query.status_code == 200
    assert recovered_query.headers["cache-control"] == "no-store"
    assert recovered_query.json() == recovered.json()
    assert recovered_query_head.status_code == 200
    assert recovered_query_head.headers["cache-control"] == "no-store"
    assert duplicate_query.status_code == 400
    assert mixed_query.status_code == 400
    assert missing_query.status_code == 404
    assert missing_query.headers["cache-control"] == "no-store"
    assert missing_query.json()["schema"] == (
        "szl.series-a-receipt-recovery-miss/v1"
    )
    assert missing_query.json()["queried_receipt_hash"] == "f" * 64
    assert missing_query.json()["storage"]["receipt_count"] == 60
    assert missing_query.json()["item"] is None
    assert malformed_query.status_code == 422
    assert missing.status_code == 404
    assert missing.headers["cache-control"] == "no-store"
    assert missing.json() == missing_query.json()
    assert malformed.status_code == 422


def test_allow_passport_is_one_attempt(tmp_path: Path) -> None:
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    evidence = observed_evidence(service)
    passport = service.evaluate_passport(
        {
            "principal_id": "tester",
            "action": {
                "type": "probe.public_surface",
                "target": "https://a-11-oy.com/healthz",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": evidence,
        }
    )
    digest = passport["passport_digest"]
    assert passport["passport"]["decision"] == "ALLOW"
    assert passport["passport"]["governance"]["allowed"] is True
    assert service.store.load_passport(digest)["attempts"] == 0
    service.store.begin_execution(
        digest,
        service.runtime_boot_id,
        "2026-07-28T16:00:00Z",
    )
    assert service.store.load_passport(digest)["attempts"] == 1
    assert service.store.execution_status(digest)["state"] == "PENDING"
    try:
        service.store.begin_execution(
            digest,
            service.runtime_boot_id,
            "2026-07-28T16:00:01Z",
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("second attempt was accepted")


def test_action_target_binding_fails_closed(tmp_path: Path) -> None:
    service = app(tmp_path).state.szl_series_a_service
    evidence = observed_evidence(service)
    mismatched_refresh = service.evaluate_passport(
        {
            "action": {
                "type": "estate.refresh",
                "target": "https://a-11-oy.com/healthz",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": evidence,
        }
    )
    unapproved_probe = service.evaluate_passport(
        {
            "action": {
                "type": "probe.public_surface",
                "target": "https://example.com/",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": evidence,
        }
    )
    assert mismatched_refresh["passport"]["decision"] == "BLOCK"
    assert mismatched_refresh["passport"]["reason_codes"] == ["TARGET_NOT_ALLOWLISTED"]
    assert unapproved_probe["passport"]["decision"] == "BLOCK"
    assert unapproved_probe["passport"]["reason_codes"] == ["TARGET_NOT_ALLOWLISTED"]


def test_browser_claimed_observation_cannot_authorize_execution(tmp_path: Path) -> None:
    service = app(tmp_path).state.szl_series_a_service
    observed_evidence(service)
    result = service.evaluate_passport(
        {
            "action": {
                "type": "estate.refresh",
                "target": "szl://estate/current",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": [
                {
                    "evidence_id": "browser-claim",
                    "label": "OBSERVED",
                    "content_digest": "e" * 64,
                }
            ],
        }
    )
    assert result["passport"]["decision"] == "BLOCK"
    assert "SERVER_OBSERVED_EVIDENCE_REQUIRED" in result["passport"]["reason_codes"]


def test_blocked_server_snapshot_cannot_authorize_execution(tmp_path: Path) -> None:
    service = app(tmp_path).state.szl_series_a_service
    evidence = observed_evidence(service, status="BLOCKED")
    result = service.evaluate_passport(
        {
            "action": {
                "type": "estate.refresh",
                "target": "szl://estate/current",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": evidence,
        }
    )
    assert result["passport"]["decision"] == "BLOCK"
    assert (
        "OBSERVED_SERVER_EVIDENCE_REQUIRED"
        in result["passport"]["reason_codes"]
    )


def test_server_critical_failure_cannot_be_relabelled_observed(
    tmp_path: Path,
) -> None:
    service = app(tmp_path).state.szl_series_a_service
    evidence = observed_evidence(
        service,
        status="OBSERVED",
        critical_failures=["canonical_a11oy_singleton_failed"],
    )
    assert evidence[0]["label"] == "OBSERVED"

    result = service.evaluate_passport(
        {
            "action": {
                "type": "estate.refresh",
                "target": "szl://estate/current",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": evidence,
        }
    )

    assert result["passport"]["decision"] == "BLOCK"
    assert result["passport"]["reason_codes"] == [
        "BOUNDED_REVERSIBLE_ACTION",
        "CRITICAL_FAILURE_FREE_SERVER_EVIDENCE_REQUIRED",
    ]


def test_event_cursor_resumes_from_last_event_id_and_validates_range() -> None:
    resumed = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/events",
            "query_string": b"",
            "headers": [(b"last-event-id", b"12000")],
        }
    )
    delivered_event_wins = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/events",
            "query_string": b"after=12000",
            "headers": [(b"last-event-id", b"12001")],
        }
    )
    malformed = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/events",
            "query_string": b"",
            "headers": [(b"last-event-id", b"not-a-sequence")],
        }
    )

    assert control._event_cursor(resumed) == 12000
    assert control._event_cursor(delivered_event_wins) == 12001
    with pytest.raises(control.HTTPException) as error:
        control._event_cursor(malformed)
    assert error.value.status_code == 400


def test_frontend_wires_one_attempt_execution_and_live_events(tmp_path: Path) -> None:
    value = app(tmp_path)
    app_digest = control._asset_digest("app.js")
    style_digest = control._asset_digest("styles.css")
    with TestClient(value) as client:
        page = client.get("/series-a")
        script = client.get(f"/series-a/app.js?v={app_digest}")
        style = client.get(f"/series-a/styles.css?v={style_digest}")
        unversioned_script = client.get("/series-a/app.js")
    assert 'id="execute"' in page.text
    assert 'id="execution-result"' in page.text
    assert 'id="events"' in page.text
    assert "szl://estate/current" in page.text
    assert "server-signed snapshot" in page.text
    assert f'/series-a/app.js?v={app_digest}' in page.text
    assert f'/series-a/styles.css?v={style_digest}' in page.text
    assert "__APP_ASSET_DIGEST__" not in page.text
    assert "__STYLE_ASSET_DIGEST__" not in page.text
    assert hashlib.sha256(script.content).hexdigest() == app_digest
    assert hashlib.sha256(style.content).hexdigest() == style_digest
    assert script.headers["cache-control"] == "public,max-age=31536000,immutable"
    assert style.headers["cache-control"] == "public,max-age=31536000,immutable"
    assert unversioned_script.headers["cache-control"] == "no-store"
    assert 'request("/passports/execute"' in script.text
    assert 'request("/refresh"' not in script.text
    assert script.text.count('request("/passports/evaluate"') == 2
    assert script.text.count('request("/passports/execute"') == 2
    assert 'new EventSource(API + "/events")' in script.text
    assert "EVENT_KINDS.forEach" in script.text
    assert "EXECUTION_TIMEOUT_MS = 135000" in script.text
    assert "const revision = ++evaluationRevision" in script.text
    assert "revision !== evaluationRevision" in script.text
    assert 'label: "UNKNOWN"' in script.text
    assert 'selectedLabel === "OBSERVED" && currentEvidence' in script.text
    assert "recoverOutcome" in script.text
    assert "/passports/outcomes/${encodeURIComponent(passportDigest)}" in script.text
    assert "PENDING_RECONCILIATION" in script.text
    assert 'value.outcome?.status !== "SUCCEEDED"' in script.text
    assert "SERIES_A_REFRESH_FAILED" in script.text


def test_source_revision_cannot_make_mismatched_assets_immutable(
    tmp_path: Path, monkeypatch
) -> None:
    source_revision = "a" * 40
    monkeypatch.setenv("SZL_GIT_SHA", source_revision)
    value = app(tmp_path)
    with TestClient(value) as client:
        source_versioned = client.get(f"/series-a/app.js?v={source_revision}")
        content_versioned = client.get(
            f"/series-a/app.js?v={control._asset_digest('app.js')}"
        )
    assert source_versioned.headers["cache-control"] == "no-store"
    assert (
        content_versioned.headers["cache-control"]
        == "public,max-age=31536000,immutable"
    )


def test_asset_cache_digest_and_response_share_one_read(
    tmp_path: Path, monkeypatch
) -> None:
    original = control._asset_bytes
    reads = 0

    def changing_asset(name: str) -> bytes:
        nonlocal reads
        if name != "app.js":
            return original(name)
        reads += 1
        return b"first bytes" if reads == 1 else b"different bytes"

    monkeypatch.setattr(control, "_asset_bytes", changing_asset)
    expected = hashlib.sha256(b"first bytes").hexdigest()
    value = app(tmp_path)
    with TestClient(value) as client:
        response = client.get(f"/series-a/app.js?v={expected}")
    assert reads == 1
    assert response.content == b"first bytes"
    assert hashlib.sha256(response.content).hexdigest() == expected
    assert response.headers["cache-control"] == "public,max-age=31536000,immutable"


def test_execute_rechecks_governance_and_terminalizes_attempt_on_deny(
    tmp_path: Path, monkeypatch
) -> None:
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    passport = service.evaluate_passport(
        {
            "principal_id": "tester",
            "action": {
                "type": "probe.public_surface",
                "target": "https://a-11-oy.com/healthz",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": observed_evidence(service),
        }
    )
    digest = passport["passport_digest"]
    monkeypatch.setattr(
        service,
        "_governance_gate",
        lambda action: {
            "allowed": False,
            "decision": "DENY",
            "reason_codes": ["TEST_GOVERNANCE_DENY"],
            "colang": {"allowed": False},
            "codename_gate": {"allowed": True},
        },
    )

    with TestClient(value) as client:
        first = client.post(
            "/api/a11oy/v1/series-a/passports/execute",
            json={"passport_digest": digest},
        )
        after_first_receipts = client.get(
            "/api/a11oy/v1/series-a/receipts"
        ).json()["items"]
        after_first_events = service.store.events_since(0)
        second = client.post(
            "/api/a11oy/v1/series-a/passports/execute",
            json={"passport_digest": digest},
        )
        after_second_receipts = client.get(
            "/api/a11oy/v1/series-a/receipts"
        ).json()["items"]
        after_second_events = service.store.events_since(0)

    assert first.status_code == 403
    assert first.json()["detail"]["code"] == "GOVERNANCE_DENY"
    assert service.store.load_passport(digest)["attempts"] == 1
    assert after_first_receipts[0]["kind"] == "passport.execution-denied"
    assert after_first_receipts[0]["envelope"]["signature_status"] == "SIGNED"
    assert second.status_code == 409
    assert second.json()["detail"] == "passport attempt already consumed"
    assert after_second_receipts == after_first_receipts
    assert after_second_events == after_first_events


def test_blocked_passport_first_execute_is_terminal_and_replay_is_read_only(
    tmp_path: Path,
) -> None:
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    passport = service.evaluate_passport(
        {
            "principal_id": "tester",
            "action": {
                "type": "probe.public_surface",
                "target": "https://a-11-oy.com/healthz",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": [
                {
                    "evidence_id": "caller-relabel",
                    "label": "OBSERVED",
                    "content_digest": "e" * 64,
                }
            ],
        }
    )
    digest = passport["passport_digest"]
    assert passport["passport"]["decision"] == "BLOCK"

    with TestClient(value) as client:
        first = client.post(
            "/api/a11oy/v1/series-a/passports/execute",
            json={"passport_digest": digest},
        )
        after_first_receipts = client.get(
            "/api/a11oy/v1/series-a/receipts"
        ).json()["items"]
        after_first_events = service.store.events_since(0)
        second = client.post(
            "/api/a11oy/v1/series-a/passports/execute",
            json={"passport_digest": digest},
        )
        after_second_receipts = client.get(
            "/api/a11oy/v1/series-a/receipts"
        ).json()["items"]
        after_second_events = service.store.events_since(0)

    assert first.status_code == 403
    assert first.json()["detail"]["code"] == "PASSPORT_DECISION_DENY"
    assert first.json()["detail"]["reason_codes"] == ["PASSPORT_DECISION_BLOCK"]
    assert service.store.load_passport(digest)["attempts"] == 1
    assert after_first_receipts[0]["kind"] == "passport.execution-denied"
    assert second.status_code == 409
    assert after_second_receipts == after_first_receipts
    assert after_second_events == after_first_events


def test_denied_attempt_compare_and_swap_allows_one_writer(
    tmp_path: Path,
) -> None:
    service = app(tmp_path).state.szl_series_a_service
    passport = service.evaluate_passport(
        {
            "action": {
                "type": "probe.public_surface",
                "target": "https://a-11-oy.com/healthz",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": observed_evidence(service),
        }
    )
    digest = passport["passport_digest"]

    def deny() -> str:
        try:
            service.store.consume_denied_attempt(
                digest,
                {
                    "passport_digest": digest,
                    "reason_codes": ["CONCURRENT_TEST_DENY"],
                },
                service.signer,
            )
        except RuntimeError:
            return "ALREADY_CONSUMED"
        return "TERMINALIZED"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: deny(), range(2)))

    assert sorted(results) == ["ALREADY_CONSUMED", "TERMINALIZED"]
    assert service.store.load_passport(digest)["attempts"] == 1
    denials = [
        item
        for item in service.store.list_receipts()
        if item["kind"] == "passport.execution-denied"
    ]
    assert len(denials) == 1


def test_successful_execution_is_recoverable_by_passport_digest(
    tmp_path: Path, monkeypatch
) -> None:
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    passport = service.evaluate_passport(
        {
            "principal_id": "tester",
            "action": {
                "type": "probe.public_surface",
                "target": "https://a-11-oy.com/healthz",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": observed_evidence(service),
        }
    )
    digest = passport["passport_digest"]

    async def probe(target: str) -> dict[str, object]:
        return {
            "status": "SUCCEEDED",
            "target": target,
            "http_status": 200,
            "latency_ms": 1,
        }

    monkeypatch.setattr(service, "_probe", probe)

    with TestClient(value) as client:
        missing = client.get(
            "/api/a11oy/v1/series-a/passports/outcomes/" + ("f" * 64)
        )
        executed = client.post(
            "/api/a11oy/v1/series-a/passports/execute",
            json={"passport_digest": digest},
        )
        recovered = client.get(
            f"/api/a11oy/v1/series-a/passports/outcomes/{digest}"
        )

    assert missing.status_code == 404
    assert executed.status_code == 200
    assert recovered.status_code == 200
    assert recovered.json()["outcome"] == executed.json()["outcome"]
    assert (
        recovered.json()["outcome_receipt"]["receipt_hash"]
        == executed.json()["outcome_receipt"]["receipt_hash"]
    )
    assert recovered.headers["cache-control"] == "no-store"
    assert recovered.json()["outcome"]["status"] == "SUCCEEDED"
    assert recovered.json()["outcome_receipt"]["kind"] == "passport.outcome"
    execution = service.store.execution_status(digest)
    assert execution["state"] == "COMPLETED"
    assert (
        execution["outcome_receipt_hash"]
        == recovered.json()["outcome_receipt"]["receipt_hash"]
    )


def test_start_reconciles_interrupted_execution_without_replaying_action(
    tmp_path: Path, monkeypatch
) -> None:
    database = tmp_path / "series-a.sqlite3"
    first = control.Service(str(database))
    evidence = observed_evidence(first)
    passport = first.evaluate_passport(
        {
            "principal_id": "tester",
            "action": {
                "type": "probe.public_surface",
                "target": "https://a-11-oy.com/healthz",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": evidence,
        }
    )
    digest = passport["passport_digest"]
    started_at = "2026-07-28T16:00:00Z"
    first.store.begin_execution(
        digest,
        first.runtime_boot_id,
        started_at,
    )
    assert first.store.outcome_for_passport(digest) is None

    second = control.Service(str(database))
    probes = 0

    async def probe(_target: str) -> dict[str, object]:
        nonlocal probes
        probes += 1
        return {"status": "SUCCEEDED"}

    monkeypatch.setattr(second, "_probe", probe)
    monkeypatch.setenv("A11OY_SERIES_A_STARTUP_REFRESH", "0")
    asyncio.run(second.start())

    recovered = second.store.outcome_for_passport(digest)
    execution = second.store.execution_status(digest)
    assert probes == 0
    assert recovered is not None
    assert recovered["outcome"]["status"] == "FAILED"
    assert recovered["outcome"]["error_class"] == "ExecutionInterrupted"
    assert (
        recovered["outcome"]["reconciliation"]
        == "INTERRUPTED_EXECUTION_RECONCILED"
    )
    assert recovered["outcome"]["started_at"] == started_at
    assert recovered["outcome"]["previous_runtime_boot_id"] == first.runtime_boot_id
    assert "may have started or partially completed" in recovered["outcome"][
        "uncertainty"
    ]
    assert execution["state"] == "RECONCILED"
    assert (
        execution["outcome_receipt_hash"]
        == recovered["outcome_receipt"]["receipt_hash"]
    )
    assert second.store.load_passport(digest)["attempts"] == 1

    receipt_count = len(second.store.list_receipts(200))
    third = control.Service(str(database))
    monkeypatch.setattr(third, "_probe", probe)
    asyncio.run(third.start())
    assert probes == 0
    assert len(third.store.list_receipts(200)) == receipt_count
    assert (
        third.store.outcome_for_passport(digest)["outcome_receipt"][
            "receipt_hash"
        ]
        == recovered["outcome_receipt"]["receipt_hash"]
    )


def test_overlapping_runtime_does_not_reconcile_live_execution(
    tmp_path: Path, monkeypatch
) -> None:
    database = tmp_path / "series-a.sqlite3"
    first = control.Service(str(database))
    passport = first.evaluate_passport(
        {
            "principal_id": "tester",
            "action": {
                "type": "probe.public_surface",
                "target": "https://a-11-oy.com/healthz",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": observed_evidence(first),
        }
    )
    digest = passport["passport_digest"]
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_probe(target: str) -> dict[str, object]:
        entered.set()
        await release.wait()
        return {
            "status": "SUCCEEDED",
            "target": target,
            "http_status": 200,
            "latency_ms": 1,
        }

    monkeypatch.setattr(first, "_probe", slow_probe)
    monkeypatch.setenv("A11OY_SERIES_A_STARTUP_REFRESH", "0")

    async def scenario() -> None:
        execution = asyncio.create_task(
            first.execute({"passport_digest": digest})
        )
        await entered.wait()
        second = control.Service(str(database))
        await second.start()
        assert second.store.execution_status(digest)["state"] == "PENDING"
        assert second.store.outcome_for_passport(digest) is None
        release.set()
        completed = await execution
        assert completed["outcome"]["status"] == "SUCCEEDED"
        assert second.store.execution_status(digest)["state"] == "COMPLETED"
        assert (
            second.store.outcome_for_passport(digest)["outcome"]["status"]
            == "SUCCEEDED"
        )
        await second.stop()

    asyncio.run(scenario())


def test_receipt_chain_links_exact_previous_hash(tmp_path: Path) -> None:
    value = app(tmp_path)
    service = value.state.szl_series_a_service
    first = service.store.append_receipt("one", {"value": 1}, service.signer)
    second = service.store.append_receipt("two", {"value": 2}, service.signer)
    assert second["receipt"]["previous_receipt_hash"] == first["receipt_hash"]
    decoded = json.loads(base64.b64decode(second["envelope"]["payload"]))
    assert decoded["previous_receipt_hash"] == first["receipt_hash"]


def test_private_reasoning_and_secret_values_are_absent(tmp_path: Path) -> None:
    source = Path(control.__file__).read_text(encoding="utf-8")
    assert "chain_of_thought" not in source
    service = app(tmp_path).state.szl_series_a_service
    value = service.evaluate_passport(
        {
            "action": {
                "type": "estate.refresh",
                "target": "szl://estate/current",
                "impact": "MODERATE",
                "irreversible": False,
            },
            "evidence": observed_evidence(service),
        }
    )
    assert value["passport"]["private_reasoning_collected"] is False
    assert "secret_value" not in control._canonical({"secret_name": "HF_TOKEN"}).decode()
