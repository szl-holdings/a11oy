from __future__ import annotations

import importlib.util
import copy
import pytest
import httpx
import requests
import huggingface_hub
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "verify_canonical_a11oy.py"
RUNTIME_CONFIG_SCRIPT = ROOT / "scripts" / "configure_hf_series_a_runtime.py"
WORKFLOW = ROOT / ".github" / "workflows" / "hf-sync.yml"

SPEC = importlib.util.spec_from_file_location("verify_canonical_a11oy", SCRIPT)
assert SPEC and SPEC.loader
relock = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relock)
CONFIG_SPEC = importlib.util.spec_from_file_location(
    "configure_hf_series_a_runtime",
    RUNTIME_CONFIG_SCRIPT,
)
assert CONFIG_SPEC and CONFIG_SPEC.loader
runtime_config = importlib.util.module_from_spec(CONFIG_SPEC)
CONFIG_SPEC.loader.exec_module(runtime_config)


from tests.test_combined_consumers import world, combined, FixtureHTTPClient
from tests import test_combined_consumers as execution_fixture

_ACTIVE_EXECUTION = None


@pytest.fixture(autouse=True)
def admitted_canonical_evidence(request, monkeypatch):
    if request.cls is not CanonicalA11oyRelockTests:
        yield
        return
    global _ACTIVE_EXECUTION
    fixture = request.getfixturevalue("combined")
    fixture["matrix"] = execution_fixture.gate.canonical_matrix()
    rows = []
    for path, spec in fixture["matrix"]["endpoints"].items():
        mutation = path in execution_fixture.a.CONTRACTS.values()
        rows.append({"path": path, "method": spec.get("method", "GET"),
            "skipped": mutation, "runtimeState": "NOT_PROBED" if mutation else "OBSERVED",
            "required": spec.get("required", True), "samples": 0 if mutation else 1,
            "status": None if mutation else 200, "lie": False, "unreachable": False,
            "throttled": False, "degraded": False,
            **{name: None if mutation else True for name in ("schemaOk", "citationOk", "labelPolicyOk", "freshOk")}})
    fixture["passive"]["results"] = rows
    fixture["passive"]["summary"].update(endpoints=len(rows), ok=len(rows)-5)
    fixture["compact"] = execution_fixture.compact(fixture)
    _ACTIVE_EXECUTION = fixture
    request.cls.execution_inputs = execution_fixture.inputs(fixture)
    payloads = execution_fixture.collection_payloads(fixture)
    def metadata(request):
        assert request.method == "GET"
        return httpx.Response(200, json=payloads[str(request.url)])
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: FixtureHTTPClient(
        **{**kwargs, "transport": httpx.MockTransport(metadata)}))
    monkeypatch.setenv("A11OY_CODE_ADMIN_KEY", "fixture-only")
    monkeypatch.setenv("A11OY_CODE_TENANT", "fixture-only")
    yield
    _ACTIVE_EXECUTION = None


def evaluate_once(api, session, contract, run_verdict=None):
    return relock.evaluate_once(api, session, contract, run_verdict,
                               execution_inputs=execution_fixture.inputs(_ACTIVE_EXECUTION))


def validate_readiness_summary(payload, source_sha, **kwargs):
    return relock.validate_readiness_summary(payload, source_sha,
        **kwargs, execution_inputs=execution_fixture.inputs(_ACTIVE_EXECUTION))


class FakeResponse:
    def __init__(
        self,
        url: str,
        *,
        status: int = 200,
        payload=None,
        text: str | None = None,
        content: bytes | None = None,
        content_type: str | None = None,
    ) -> None:
        self.url = url
        self.status_code = status
        self._payload = payload
        if text is None and payload is not None:
            text = json.dumps(payload, sort_keys=True)
        if content is None:
            content = (text or "").encode("utf-8")
        self.content = content
        self.text = content.decode("utf-8")
        self.headers = {
            "content-type": content_type
            or ("application/json" if payload is not None else "text/html; charset=utf-8")
        }

    def json(self):
        if self._payload is None:
            raise ValueError("not JSON")
        return self._payload


class FakeSession:
    def __init__(self, responses: dict[tuple[str, str], FakeResponse]) -> None:
        self.responses = responses
        self.headers: dict[str, str] = {}
        self.calls: list[tuple[str, str, dict]] = []

    def head(self, url: str, **kwargs):
        self.calls.append(("HEAD", url, kwargs))
        return self.responses[("HEAD", url)]

    def get(self, url: str, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.responses[("GET", url)]


class FakeApi:
    def __init__(self, source_sha: str) -> None:
        self.source_sha = source_sha
        self.repository_sha = "b" * 40
        self.runtime_sha = self.repository_sha
        self.runtime_revision_shape = "attribute"
        self.private = False
        self.sdk = "docker"
        self.stage = "RUNNING"
        self.files = {*relock.REQUIRED_REMOTE_FILES, "serve.py"}
        self.variables = {
            "SZL_GIT_SHA": SimpleNamespace(value=source_sha),
            **{
                name: SimpleNamespace(value=value)
                for name, value in relock.SERIES_A_VARIABLES.items()
            },
        }
        if _ACTIVE_EXECUTION is not None:
            self.variables["A11OY_STATE_STORE"] = SimpleNamespace(value="v2")
        self.secrets = {
            relock.CANONICAL_SIGNING_SECRET: SimpleNamespace(
                key=relock.CANONICAL_SIGNING_SECRET
            )
        }
        self.volumes = [
            SimpleNamespace(
                type="bucket",
                source=relock.CANONICAL_SERIES_A_BUCKET,
                mount_path="/data",
                read_only=False,
                path=None,
                revision=None,
            )
        ]
        self.clones: dict[str, bool] = {}

    def space_info(self, _repo_id: str):
        if self.runtime_revision_shape == "raw":
            runtime = SimpleNamespace(
                raw={"sha": self.runtime_sha},
                stage=SimpleNamespace(value=self.stage),
                volumes=self.volumes,
            )
        else:
            runtime = SimpleNamespace(
                sha=self.runtime_sha,
                stage=SimpleNamespace(value=self.stage),
                volumes=self.volumes,
            )
        return SimpleNamespace(
            sha=self.repository_sha,
            sdk=self.sdk,
            private=self.private,
            runtime=runtime,
        )

    def list_repo_files(self, _repo_id: str, repo_type: str):
        assert repo_type == "space"
        return sorted(self.files)

    def get_space_variables(self, _repo_id: str):
        return self.variables

    def get_space_secrets(self, _repo_id: str):
        return self.secrets

    def get_space_runtime(self, _repo_id: str):
        return SimpleNamespace(volumes=self.volumes)

    def repo_exists(self, repo_id: str, repo_type: str):
        assert repo_type == "space"
        return self.clones.get(repo_id, False)


def success_session(origin: str, source_sha: str) -> FakeSession:
    verdict_checked_at = datetime.now(timezone.utc).isoformat().replace(
        "+00:00",
        "Z",
    )
    payloads = {
        "livez": {
            "status": "PROCESS_ALIVE",
            "process": {"pid": 1},
            "scope": "process liveness only",
            "production_ready": False,
            "receipt_minted": False,
        },
        "build_info": {
            "status": "OBSERVED",
            "build": {
                "state": "OBSERVED",
                "revision": source_sha,
                "revision_source": "env:SZL_GIT_SHA",
                "version": None,
                "version_source": "UNKNOWN",
                "working_tree": "UNKNOWN",
                "working_tree_source": "UNKNOWN",
                "field_evidence": {
                    "revision": "OBSERVED",
                    "version": "UNKNOWN",
                    "working_tree": "UNKNOWN",
                },
            },
            "runtime": {"python": "3.12", "platform": "linux"},
            "receipt_minted": False,
        },
        "brain_capabilities": {
            "schema": "szl.brain-capabilities.v1",
            "overall_status": "PARTIALLY OPERATIONAL",
            "capabilities": [],
            "claim_policy": {},
        },
        "readiness": {
            "view": "summary",
            "honest": True,
            "available": True,
            "matrix_available": True,
            "probe_verdict_available": True,
            "verdict_source_revision": source_sha,
            "verdict_checked_at": verdict_checked_at,
            "verdict_base": origin,
            "verdict_expected_base": origin,
            "verdict_summary": {
                "endpoints": 5,
                "ok": 5,
                "skippedStateChanging": 0,
                "lies": 0,
                "unreachable": 0,
                "throttled": 0,
                "degraded": 0,
                "blockingDegraded": 0,
                "p95_worst": 1806,
            },
        },
        "series_a_status": {
            "schema": "szl.series-a-status/v1",
            "state": "OBSERVED",
            "critical_failures": [],
            "terminal": True,
            "source_revision": source_sha,
            "signing_key_source": "persistent:env:SZL_COSIGN_PRIVATE_PEM",
            "database": "/data/a11oy/series-a/control-plane-v2.sqlite3",
            "storage": {
                "persistence_required": True,
                "required_mount": "/data",
                "mount_verified": True,
                "journal_mode": "DELETE",
                "instance_id": "store_" + ("1" * 32),
                "created_at": "2026-07-28T15:00:00.000Z",
                "receipt_count": 1,
                "last_receipt_sequence": 1,
                "chain_head": "2" * 64,
            },
        },
    }
    responses: dict[tuple[str, str], FakeResponse] = {}
    for name, path in relock.ROUTES.items():
        url = origin + path
        responses[("HEAD", url)] = FakeResponse(url, status=200, text="")
        if name in relock.HOLOGRAPHIC_ROUTES:
            responses[("GET", url)] = FakeResponse(
                url,
                content=(ROOT / relock.HOLOGRAPHIC_SOURCE_PATH).read_bytes(),
            )
        elif name in relock.BRAIN_SOURCE_PATHS:
            source_path = relock.BRAIN_SOURCE_PATHS[name]
            content_types = relock.ASSET_CONTENT_TYPES[name]
            responses[("GET", url)] = FakeResponse(
                url,
                content=(ROOT / source_path).read_bytes(),
                content_type=content_types[0],
            )
        else:
            responses[("GET", url)] = FakeResponse(url, payload=payloads[name])
    if _ACTIVE_EXECUTION is not None:
        fixture = _ACTIVE_EXECUTION
        readiness = responses[("GET", origin + relock.ROUTES["readiness"])]._payload
        readiness.update(verdict_checked_at=fixture["passive"]["checkedAt"],
            verdict_summary=copy.deepcopy(fixture["compact"]["summary"]),
            execution_coverage=copy.deepcopy(fixture["compact"]["executionCoverage"]))
        series = responses[("GET", origin + relock.ROUTES["series_a_status"])]._payload
        series.update(database="/tmp/a11oy-state/series-a/control-plane-v2.sqlite3",
                      runtime_boot_id=fixture["context"].runtime_boot_id)
        storage_url = origin + relock.STATE_STORE_STATUS_ROUTE
        storage = execution_fixture.collection_payloads(fixture)[storage_url]
        responses[("HEAD", storage_url)] = FakeResponse(storage_url, text="")
        responses[("GET", storage_url)] = FakeResponse(storage_url, payload=storage)
    return FakeSession(responses)


def v2_session(origin: str, source_sha: str):
    api = FakeApi(source_sha)
    api.variables["A11OY_STATE_STORE"] = SimpleNamespace(value="v2")
    session = success_session(origin, source_sha)
    series_a = session.responses[("GET", origin + relock.ROUTES["series_a_status"])]._payload
    series_a["database"] = "/tmp/a11oy-state/series-a/control-plane-v2.sqlite3"
    status = {
        "schema": "szl.a11oy-storage-status/v2",
        "mode": "FENCED", "claim": "CLEAN", "mode_reason": None, "role": "WRITER", "writable": True,
        "unfenced": False, "epoch": 1, "alert": False,
        "lease": {"state": "ACTIVE", "sequence": 52, "heartbeat_age_s": 3.6},
        "pending_publish": [], "last_error": None, "active_errors": {},
        "stores": {
            label: {
                "kind": kind, "health": "OK", "blocked_code": None,
                "last_error_code": None, "snapshot_failures": 0,
                "sha16": "a" * 16,
                "integrity": "lmdb_read" if kind == "lmdb" else "quick_check",
                "last_snapshot_age_s": 120.0, "unsnapshotted_change_age_s": 30.0,
            }
            for label, kind in relock.STATE_STORE_KINDS.items()
        },
    }
    url = origin + relock.STATE_STORE_STATUS_ROUTE
    session.responses[("HEAD", url)] = FakeResponse(url, text="")
    session.responses[("GET", url)] = FakeResponse(url, payload=status)
    return api, session, status


class CanonicalA11oyRelockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = "a" * 40
        self.origin = "https://szlholdings-a11oy.hf.space"
        self.contract = relock.normalize(
            "SZLHOLDINGS/a11oy", self.origin, self.source, "SZL_GIT_SHA"
        )

    def test_normalize_rejects_credentials_non_https_and_bad_sha(self) -> None:
        self.assertEqual(self.contract["source_sha"], self.source)
        for args in (
            ("bad", self.origin, self.source, "SZL_GIT_SHA"),
            ("SZLHOLDINGS/a11oy", "http://example.com", self.source, "SZL_GIT_SHA"),
            ("SZLHOLDINGS/a11oy", "https://u:p@example.com", self.source, "SZL_GIT_SHA"),
            ("SZLHOLDINGS/a11oy", self.origin, "short", "SZL_GIT_SHA"),
            ("SZLHOLDINGS/a11oy", self.origin, self.source, "bad-key"),
        ):
            with self.subTest(args=args), self.assertRaises(relock.RelockError):
                relock.normalize(*args)

    def test_success_requires_exact_source_runtime_routes_and_singleton(self) -> None:
        report = evaluate_once(
            FakeApi(self.source), success_session(self.origin, self.source), self.contract
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["github_source_sha"], self.source)
        self.assertEqual(report["hf_repository_sha"], report["hf_runtime_sha"])
        self.assertTrue(report["source_revision_variable"]["matched"])
        self.assertTrue(
            report["series_a_runtime"]["persistent_contract_matched"]
        )
        self.assertFalse(any(report["clone_presence"].values()))
        self.assertTrue(report["routes"]["build_info"]["source_bound"])
        self.assertEqual(
            report["routes"]["build_info"]["build_identity"]["version_source"],
            "UNKNOWN",
        )

    def test_runtime_config_and_relock_share_exact_durability_contract(self) -> None:
        self.assertEqual(
            relock.CANONICAL_SIGNING_SECRET,
            runtime_config.CANONICAL_SIGNING_SECRET,
        )
        self.assertEqual(
            relock.CANONICAL_SERIES_A_BUCKET,
            runtime_config.CANONICAL_BUCKET,
        )
        self.assertEqual(
            relock.SERIES_A_VARIABLES,
            runtime_config.SERIES_A_VARIABLES,
        )

    def test_v2_local_database_requires_observed_fenced_storage(self) -> None:
        api, session, _ = v2_session(self.origin, self.source)
        report = evaluate_once(api, session, self.contract)
        self.assertTrue(report["ok"])
        self.assertEqual(report["series_a_runtime"]["state_store_mode"], "v2")
        self.assertEqual(report["routes"]["storage_status"]["storage_state"]["epoch"], 1)

    def test_storage_mode_cannot_bypass_database_path_or_root(self) -> None:
        for mode, database, root in (
            (None, "/tmp/a11oy-state/series-a/control-plane-v2.sqlite3", None),
            ("v2", "/data/a11oy/series-a/control-plane-v2.sqlite3", None),
            ("v2", "/tmp/unrelated.sqlite3", None),
            ("v2", "/tmp/a11oy-state/series-a/control-plane-v2.sqlite3", "/data/state"),
            ("unknown", "/tmp/a11oy-state/series-a/control-plane-v2.sqlite3", None),
        ):
            with self.subTest(mode=mode, database=database, root=root):
                api, session, _ = v2_session(self.origin, self.source)
                api.variables["A11OY_STATE_STORE"] = SimpleNamespace(value=mode)
                if root is not None:
                    api.variables["A11OY_STATE_ROOT"] = SimpleNamespace(value=root)
                session.responses[("GET", self.origin + relock.ROUTES["series_a_status"])]._payload["database"] = database
                with self.assertRaises(relock.RelockError):
                    evaluate_once(api, session, self.contract)

    def test_v2_rejects_missing_or_unavailable_status_route(self) -> None:
        for http_status in (404, 503):
            api, session, _ = v2_session(self.origin, self.source)
            session.responses[("GET", self.origin + relock.STATE_STORE_STATUS_ROUTE)].status_code = http_status
            with self.subTest(status=http_status), self.assertRaises(relock.RelockError):
                evaluate_once(api, session, self.contract)

    def test_v2_rejects_unfenced_or_stale_lease_and_unhealthy_snapshots(self) -> None:
        changes = (
            (("schema",), "wrong"), (("mode",), "SNAPSHOT_ONLY_UNFENCED"),
            (("claim",), "UNCLEAN_HANDOVER"), (("claim",), None),
            (("claim",), "UNKNOWN"), (("claim",), []), (("claim",), {}),
            (("mode_reason",), "STATE_DATASET_NOT_PRIVATE"),
            (("mode_reason",), "STATE_DATASET_ABSENT"), (("mode_reason",), False),
            (("role",), "FENCED"), (("writable",), False), (("unfenced",), True),
            (("epoch",), 0), (("epoch",), True), (("alert",), True),
            (("pending_publish",), ["series_a"]), (("last_error",), {"code": "FAILED"}),
            (("active_errors",), {"heartbeat": {"code": "HfHubHTTPError"}}),
            (("active_errors",), None), (("active_errors",), []),
            (("lease", "state"), "RELEASED"), (("lease", "sequence"), 0),
            (("lease", "heartbeat_age_s"), 121), (("lease", "heartbeat_age_s"), float("nan")),
            (("stores", "series_a", "health"), "BLOCKED"),
            (("stores", "gdw", "integrity"), None),
            (("stores", "khipu_lmdb", "integrity"), "quick_check"),
            (("stores", "series_a", "snapshot_failures"), 1),
            (("stores", "series_a", "last_snapshot_age_s"), 901),
            (("stores", "series_a", "unsnapshotted_change_age_s"), 901),
            (("stores", "series_a", "sha16"), None), (("stores",), {}),
        )
        for path, value in changes:
            with self.subTest(path=path, value=value):
                api, session, status = v2_session(self.origin, self.source)
                target = status
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                with self.assertRaises(relock.RelockError):
                    evaluate_once(api, session, self.contract)

    def test_v2_health_accepts_first_boot_only_at_initial_epoch(self) -> None:
        _, _, status = v2_session(self.origin, self.source)
        status["claim"] = "FIRST_BOOT"
        self.assertEqual(relock.validate_state_store_status(status)["claim"], "FIRST_BOOT")
        status["epoch"] = 2
        with self.assertRaises(relock.RelockError):
            relock.validate_state_store_status(status)
        status["claim"] = "CLEAN"
        self.assertEqual(relock.validate_state_store_status(status)["epoch"], 2)
        status.pop("claim")
        with self.assertRaises(relock.RelockError):
            relock.validate_state_store_status(status)

    def test_relock_rejects_any_doctrine_lie(self) -> None:
        session = success_session(self.origin, self.source)
        readiness_url = self.origin + relock.ROUTES["readiness"]
        readiness = session.responses[("GET", readiness_url)]._payload
        readiness["verdict_summary"]["ok"] = len(_ACTIVE_EXECUTION["passive"]["results"]) - 6
        readiness["verdict_summary"]["lies"] = 1

        _ACTIVE_EXECUTION["passive"]["summary"] = copy.deepcopy(readiness["verdict_summary"])
        _ACTIVE_EXECUTION["passive"]["results"][0]["lie"] = True
        with self.assertRaisesRegex(relock.RelockError, "independently verified execution evidence"):
            evaluate_once(FakeApi(self.source), session, self.contract)

    def test_relock_rejects_unreachable_or_throttled_required_endpoints(self) -> None:
        for unreachable, throttled in ((1, 0), (0, 1), (1, 1), (5, 0), (0, 5)):
            with self.subTest(unreachable=unreachable, throttled=throttled):
                session = success_session(self.origin, self.source)
                readiness_url = self.origin + relock.ROUTES["readiness"]
                readiness = session.responses[("GET", readiness_url)]._payload
                readiness["verdict_summary"].update(
                    ok=len(_ACTIVE_EXECUTION["passive"]["results"]) - 5 - unreachable - throttled,
                    unreachable=unreachable,
                    throttled=throttled,
                )
                _ACTIVE_EXECUTION["passive"]["summary"] = copy.deepcopy(readiness["verdict_summary"])
                rows = [row for row in _ACTIVE_EXECUTION["passive"]["results"] if row["method"] == "GET"]
                for index, row in enumerate(rows):
                    row["unreachable"] = index < unreachable
                    row["throttled"] = unreachable <= index < unreachable + throttled
                with self.assertRaisesRegex(
                    relock.RelockError, "independently verified execution evidence",
                ):
                    evaluate_once(FakeApi(self.source), session, self.contract)

    def test_relock_rejects_unavailable_required_sources(self) -> None:
        session = success_session(self.origin, self.source)
        readiness_url = self.origin + relock.ROUTES["readiness"]
        readiness = session.responses[("GET", readiness_url)]._payload
        readiness["verdict_summary"].update(
            ok=len(_ACTIVE_EXECUTION["passive"]["results"]) - 6, degraded=1, blockingDegraded=1
        )

        _ACTIVE_EXECUTION["passive"]["summary"] = copy.deepcopy(readiness["verdict_summary"])
        _ACTIVE_EXECUTION["passive"]["results"][0]["degraded"] = True
        with self.assertRaisesRegex(relock.RelockError, "independently verified execution evidence"):
            evaluate_once(FakeApi(self.source), session, self.contract)

    def test_relock_allows_optional_degradation_with_zero_blocking_degradation(self) -> None:
        session = success_session(self.origin, self.source)
        readiness_url = self.origin + relock.ROUTES["readiness"]
        readiness = session.responses[("GET", readiness_url)]._payload
        readiness["verdict_summary"].update(
            ok=len(_ACTIVE_EXECUTION["passive"]["results"]) - 6, degraded=1, blockingDegraded=0
        )

        _ACTIVE_EXECUTION["passive"]["summary"] = copy.deepcopy(readiness["verdict_summary"])
        optional_path = next(path for path, spec in _ACTIVE_EXECUTION["matrix"]["endpoints"].items()
                             if spec.get("degradedBlocksReadiness", True) is False)
        next(row for row in _ACTIVE_EXECUTION["passive"]["results"] if row["path"] == optional_path)["degraded"] = True
        report = evaluate_once(FakeApi(self.source), session, self.contract)

        self.assertTrue(report["ok"])
        self.assertEqual(
            report["routes"]["readiness"]["verdict"]["summary"]["degraded"],
            1,
        )

    def test_relock_rejects_optional_skip_claim_relabelling_required_posts(self) -> None:
        session = success_session(self.origin, self.source)
        readiness_url = self.origin + relock.ROUTES["readiness"]
        readiness = session.responses[("GET", readiness_url)]._payload
        # The canonical matrix has five required POSTs; a compact summary cannot
        # reclassify one as optional or erase the other four.
        readiness["verdict_summary"].update(
            ok=len(_ACTIVE_EXECUTION["passive"]["results"]) - 1,
            skippedStateChanging=1, requiredNotProbed=0)
        with self.assertRaisesRegex(relock.RelockError, "independently verified execution evidence"):
            evaluate_once(FakeApi(self.source), session, self.contract)

    def test_relock_rejects_required_or_unclassified_skips(self) -> None:
        for count in ("missing", 1, True, -1, 2, 1.5, "1", None):
            with self.subTest(count=count):
                session = success_session(self.origin, self.source)
                readiness_url = self.origin + relock.ROUTES["readiness"]
                summary = session.responses[("GET", readiness_url)]._payload["verdict_summary"]
                summary.update(ok=len(_ACTIVE_EXECUTION["passive"]["results"]) - 5, skippedStateChanging=5)
                if count == "missing":
                    summary.pop("requiredNotProbed")
                else:
                    summary["requiredNotProbed"] = count
                with self.assertRaisesRegex(
                    relock.RelockError, "unprobed required endpoints|required-not-probed count"
                ):
                    evaluate_once(FakeApi(self.source), session, self.contract)

    def test_reviewed_markers_are_bound_to_the_deployed_holographic_source(self) -> None:
        self.assertEqual(relock.ROUTES["holographic"], "/holographic")
        self.assertEqual(relock.ROUTES["holographic_slash"], "/holographic/")
        source = (ROOT / relock.HOLOGRAPHIC_SOURCE_PATH).read_text(encoding="utf-8")
        for marker in relock.HOLOGRAPHIC_SOURCE_MARKERS:
            with self.subTest(marker=marker):
                self.assertIn(marker, source)
        self.assertIn(relock.HOLOGRAPHIC_SOURCE_PATH, relock.REQUIRED_REMOTE_FILES)
        self.assertNotIn(
            "console/3d/holographic.html",
            relock.REQUIRED_REMOTE_FILES,
        )
        self.assertTrue(
            set(relock.BRAIN_SOURCE_PATHS.values())
            <= relock.REQUIRED_REMOTE_FILES
        )

    def test_live_holographic_surface_missing_either_marker_fails_closed(self) -> None:
        for marker in relock.HOLOGRAPHIC_SOURCE_MARKERS:
            session = success_session(self.origin, self.source)
            url = self.origin + relock.ROUTES["holographic"]
            response = session.responses[("GET", url)]
            response.text = response.text.replace(marker, "")
            response.content = response.text.encode("utf-8")
            with self.subTest(marker=marker), self.assertRaisesRegex(
                relock.RelockError,
                "reviewed source markers",
            ):
                evaluate_once(FakeApi(self.source), session, self.contract)

    def test_every_live_frontier_asset_must_match_reviewed_source_bytes(self) -> None:
        for name in relock.BRAIN_SOURCE_PATHS:
            session = success_session(self.origin, self.source)
            url = self.origin + relock.ROUTES[name]
            response = session.responses[("GET", url)]
            response.content += b"\n<!-- drift -->"
            response.text = response.content.decode("utf-8")
            with self.subTest(name=name), self.assertRaisesRegex(
                relock.RelockError,
                "does not match reviewed source bytes",
            ):
                evaluate_once(FakeApi(self.source), session, self.contract)

    def test_holographic_allows_runtime_widget_without_claiming_byte_equality(self) -> None:
        for name in sorted(relock.HOLOGRAPHIC_ROUTES):
            session = success_session(self.origin, self.source)
            response = session.responses[("GET", self.origin + relock.ROUTES[name])]
            response.content = response.content.replace(
                b"</body>", b'<script src="/operator-widget.js"></script></body>'
            )
            response.text = response.content.decode("utf-8")
            report = evaluate_once(FakeApi(self.source), session, self.contract)
            evidence = report["routes"][name]
            self.assertTrue(evidence["reviewed_asset_mounts"])
            self.assertFalse(evidence["source_bytes_matched"])
            self.assertNotEqual(evidence["sha256"], evidence["source_sha256"])

    def test_holographic_rejects_missing_duplicate_changed_or_inert_mounts(self) -> None:
        script = '<script src="/assets/brain-frontier-v7.js" defer data-szl-brain-frontier-v7="script"></script>'
        cases = (
            "", script + script,
            script.replace("/assets/", "https://example.com/assets/"),
            "<!--" + script + "-->",
            "<template>" + script + "</template>",
            "<noscript>" + script + "</noscript>",
            script.replace(" defer", ' src="/alternate.js" defer'),
            *(f"<{tag}>" + script + f"</{tag}>" for tag in (
                "textarea", "title", "xmp", "iframe", "noembed", "noframes", "plaintext", "svg", "math"
            )),
            '<base href="https://example.org/">' + script,
            "<textarea></noscript>" + script + "</textarea>",
            *(f"<{tag}/>" + script + f"</{tag}>" for tag in (
                "textarea", "title", "xmp", "iframe", "noembed", "noframes", "plaintext", "template", "noscript"
            )),
            script.replace("></script>", "/>"),
            script.replace("</script>", ""),
        )
        for name in sorted(relock.HOLOGRAPHIC_ROUTES):
            for replacement in cases:
                session = success_session(self.origin, self.source)
                response = session.responses[("GET", self.origin + relock.ROUTES[name])]
                self.assertIn(script, response.text)
                response.text = response.text.replace(script, replacement)
                response.content = response.text.encode("utf-8")
                with self.subTest(name=name, replacement=replacement), self.assertRaisesRegex(
                    relock.RelockError, "exact active reviewed asset mounts"
                ):
                    evaluate_once(FakeApi(self.source), session, self.contract)

    def test_self_closing_foreign_elements_do_not_hide_the_following_mount(self) -> None:
        for tag in ("svg", "math"):
            session = success_session(self.origin, self.source)
            response = session.responses[("GET", self.origin + relock.ROUTES["holographic"])]
            response.content = response.content.replace(
                b'<script src="/assets/brain-frontier-v7.js"',
                f'<{tag}/><script src="/assets/brain-frontier-v7.js"'.encode(),
            )
            response.text = response.content.decode("utf-8")
            report = evaluate_once(FakeApi(self.source), session, self.contract)
            self.assertTrue(report["routes"]["holographic"]["reviewed_asset_mounts"])

    def test_brain_snapshot_semantics_are_independently_verified(self) -> None:
        source = (ROOT / relock.BRAIN_SOURCE_PATHS["brain_frontier_snapshot"]).read_bytes()
        evidence = relock.validate_brain_snapshot(source)
        self.assertEqual(evidence["selected_handle_count"], 72)
        self.assertEqual(
            set(evidence["source_repositories"]),
            relock.BRAIN_SOURCE_REPOSITORIES,
        )
        self.assertEqual(evidence["kind_distribution"]["attributed-formula"], 30)
        self.assertTrue(evidence["handles_only"])

    def test_brain_snapshot_tampering_fails_closed_before_live_acceptance(self) -> None:
        source_path = ROOT / relock.BRAIN_SOURCE_PATHS["brain_frontier_snapshot"]
        payload = json.loads(source_path.read_text(encoding="utf-8"))
        cases = (
            ("content", "forbidden"),
            ("selected_handle_count", 71),
            ("snapshot_sha256", "0" * 64),
        )
        for key, value in cases:
            candidate = dict(payload)
            candidate[key] = value
            with self.subTest(key=key), self.assertRaises(relock.RelockError):
                relock.validate_brain_snapshot(
                    json.dumps(candidate, sort_keys=True).encode("utf-8")
                )

    def test_frontier_asset_content_type_drift_fails_closed(self) -> None:
        session = success_session(self.origin, self.source)
        name = "brain_frontier_js"
        url = self.origin + relock.ROUTES[name]
        session.responses[("GET", url)].headers["content-type"] = "text/html"
        with self.assertRaisesRegex(relock.RelockError, "invalid content type"):
            evaluate_once(FakeApi(self.source), session, self.contract)

    def test_observed_badge_stays_unverified_until_both_probes_verify(self) -> None:
        source = (ROOT / relock.HOLOGRAPHIC_SOURCE_PATH).read_text(encoding="utf-8")
        self.assertIn(
            'id="estate-observation-badge" data-state="UNVERIFIED">'
            "Evidence status: UNVERIFIED",
            source,
        )
        self.assertIn(
            'estateObservationBadge.textContent = "Evidence status: UNVERIFIED"',
            source,
        )
        self.assertIn(
            "const observed = _hasObservedEvidence(readiness, revision)",
            source,
        )
        self.assertIn(
            'estateObservationBadge.dataset.state = observed ? "OBSERVED" : '
            '"UNVERIFIED"',
            source,
        )
        self.assertIn(
            '? "The estate, observed—not assumed."\n'
            '        : "Evidence status: UNVERIFIED"',
            source,
        )

    def test_observed_evidence_predicate_fails_closed(self) -> None:
        source = (ROOT / relock.HOLOGRAPHIC_SOURCE_PATH).read_text(encoding="utf-8")
        match = re.search(
            r"function _hasObservedEvidence\(readiness, revision,"
            r" nowMs = Date\.now\(\)\) \{.*?^\}",
            source,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        valid = {
            "view": "summary",
            "honest": True,
            "available": True,
            "matrix_available": True,
            "probe_verdict_available": True,
            "verdict_source_revision": "a" * 40,
            "verdict_checked_at": "2026-07-26T05:00:00Z",
            "verdict_base": "https://szlholdings-a11oy.hf.space",
            "verdict_expected_base": "https://szlholdings-a11oy.hf.space",
            "verdict_summary": {
                "endpoints": 5,
                "ok": 5,
                "skippedStateChanging": 0,
                "lies": 0,
                "unreachable": 0,
                "throttled": 0,
                "degraded": 0,
                "blockingDegraded": 0,
                "p95_worst": 1806,
            },
        }
        now_ms = 1785045600000
        cases = [
            {
                "name": "complete verdict",
                "readiness": valid,
                "revision": "a" * 40,
            },
            {
                "name": "probe verdict unavailable",
                "readiness": {**valid, "probe_verdict_available": False},
                "revision": "a" * 40,
            },
            {
                "name": "verdict summary missing",
                "readiness": {**valid, "verdict_summary": None},
                "revision": "a" * 40,
            },
            {
                "name": "verdict counts inconsistent",
                "readiness": {
                    **valid,
                    "verdict_summary": {**valid["verdict_summary"], "endpoints": 6},
                },
                "revision": "a" * 40,
            },
            {
                "name": "doctrine lie",
                "readiness": {
                    **valid,
                    "verdict_summary": {
                        **valid["verdict_summary"],
                        "ok": 3,
                        "lies": 1,
                    },
                },
                "revision": "a" * 40,
            },
            {
                "name": "required source degraded",
                "readiness": {
                    **valid,
                    "verdict_summary": {
                        **valid["verdict_summary"],
                        "ok": 4,
                        "degraded": 1,
                    },
                },
                "revision": "a" * 40,
            },
            {"name": "revision missing", "readiness": valid, "revision": None},
            {
                "name": "revision malformed",
                "readiness": valid,
                "revision": "OBSERVED",
            },
            {
                "name": "verdict revision mismatch",
                "readiness": {
                    **valid,
                    "verdict_source_revision": "b" * 40,
                },
                "revision": "a" * 40,
            },
            {
                "name": "verdict origin mismatch",
                "readiness": {
                    **valid,
                    "verdict_base": "https://unrelated.example",
                },
                "revision": "a" * 40,
            },
            {
                "name": "verdict stale",
                "readiness": {
                    **valid,
                    "verdict_checked_at": "2026-07-24T05:00:00Z",
                },
                "revision": "a" * 40,
            },
            {
                "name": "verdict future",
                "readiness": {
                    **valid,
                    "verdict_checked_at": "2026-07-26T07:00:01Z",
                },
                "revision": "a" * 40,
            },
            {
                "name": "every endpoint skipped",
                "readiness": {
                    **valid,
                    "verdict_summary": {
                        "endpoints": 5,
                        "ok": 0,
                        "skippedStateChanging": 5,
                        "lies": 0,
                        "unreachable": 0,
                        "throttled": 0,
                        "degraded": 0,
                        "p95_worst": 0,
                    },
                },
                "revision": "a" * 40,
            },
        ]
        script = (
            "const EVIDENCE_MAX_AGE_MS = 24 * 60 * 60 * 1000;\n"
            + match.group(0)
            + "\nconst cases = "
            + json.dumps(cases)
            + ";\nconst nowMs = "
            + str(now_ms)
            + ";\nconsole.log(JSON.stringify(cases.map(({readiness, revision}) => "
            "_hasObservedEvidence(readiness, revision, nowMs))));"
        )
        result = subprocess.run(
            ["node", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            json.loads(result.stdout),
            [
                True,
                False,
                False,
                False,
                False,
                False,
                False,
                False,
                False,
                False,
                False,
                False,
                False,
            ],
        )

    def test_observed_evidence_rechecks_at_the_freshness_deadline(self) -> None:
        source = (ROOT / relock.HOLOGRAPHIC_SOURCE_PATH).read_text(encoding="utf-8")
        match = re.search(
            r"function _nextEvidenceRefreshDelay\(readiness,"
            r" nowMs = Date\.now\(\)\) \{.*?^\}",
            source,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        script = (
            "const EVIDENCE_MAX_AGE_MS = 24 * 60 * 60 * 1000;\n"
            "const EVIDENCE_REFRESH_INTERVAL_MS = 5 * 60 * 1000;\n"
            + match.group(0)
            + "\nconst checked = Date.parse('2026-07-26T05:00:00Z');"
            + "\nconsole.log(JSON.stringify(["
            + "_nextEvidenceRefreshDelay({verdict_checked_at:"
            + "'2026-07-26T05:00:00Z'}, checked + EVIDENCE_MAX_AGE_MS - 1000),"
            + "_nextEvidenceRefreshDelay({verdict_checked_at:"
            + "'2026-07-26T05:00:00Z'}, checked + EVIDENCE_MAX_AGE_MS + 1)"
            + "]));"
        )
        result = subprocess.run(
            ["node", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            json.loads(result.stdout),
            [1050, 5 * 60 * 1000],
        )
        self.assertIn(
            "() => _updateEvidenceRail(def, true)",
            source,
        )

    def test_observed_evidence_rechecks_when_a_suspended_page_resumes(self) -> None:
        source = (ROOT / relock.HOLOGRAPHIC_SOURCE_PATH).read_text(encoding="utf-8")
        match = re.search(
            r"function _resumeEvidenceRefresh\(\) \{.*?^\}",
            source,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        script = (
            "const calls = [];\n"
            "const document = {hidden: false};\n"
            "let current = {def: {id: 'brain'}};\n"
            "function _updateEvidenceRail(def, forceRefresh) {"
            "calls.push([def.id, forceRefresh]);}\n"
            + match.group(0)
            + "\n_resumeEvidenceRefresh();"
            + "\ndocument.hidden = true;"
            + "\n_resumeEvidenceRefresh();"
            + "\nconsole.log(JSON.stringify(calls));"
        )
        result = subprocess.run(
            ["node", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(json.loads(result.stdout), [["brain", True]])
        self.assertIn(
            'document.addEventListener("visibilitychange", _resumeEvidenceRefresh)',
            source,
        )
        self.assertIn(
            'window.addEventListener("pageshow", _resumeEvidenceRefresh)',
            source,
        )

    def test_superseded_evidence_fetch_cannot_overwrite_newer_evidence(self) -> None:
        source = (ROOT / relock.HOLOGRAPHIC_SOURCE_PATH).read_text(encoding="utf-8")
        match = re.search(
            r"async function _fetchEvidenceSnapshot\(forceRefresh = false\) \{.*?^\}",
            source,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        script = (
            "let evidenceSnapshotPromise = null;\n"
            "let evidenceRefreshGeneration = 0;\n"
            "const pending = [];\n"
            "function fetch(url) { return new Promise((resolve) => "
            "pending.push(() => resolve({ok:true,json:async()=>({url})}))); }\n"
            + match.group(0)
            + "\n(async () => {"
            + "\n  const oldRequest = _fetchEvidenceSnapshot();"
            + "\n  const newRequest = _fetchEvidenceSnapshot(true);"
            + "\n  pending.slice(2).forEach((resolve) => resolve());"
            + "\n  const newResult = await newRequest;"
            + "\n  pending.slice(0, 2).forEach((resolve) => resolve());"
            + "\n  const oldResult = await oldRequest;"
            + "\n  console.log(JSON.stringify([oldResult.generation,"
            + " newResult.generation, evidenceRefreshGeneration]));"
            + "\n})();"
        )
        result = subprocess.run(
            ["node", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(json.loads(result.stdout), [0, 1, 1])
        self.assertIn(
            "if (generation !== evidenceRefreshGeneration) return;",
            source,
        )

    def test_rejected_verdict_is_visibly_unverified(self) -> None:
        source = (ROOT / relock.HOLOGRAPHIC_SOURCE_PATH).read_text(encoding="utf-8")
        match = re.search(
            r"function _readinessEvidenceText\(readiness, observed\) \{.*?^\}",
            source,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        script = (
            "const SURFACES = Array(139);\n"
            + match.group(0)
            + "\nconst readiness = {matrix_summary:{tabs:139},"
            + "verdict_summary:{endpoints:5,ok:3}};"
            + "\nconsole.log(JSON.stringify(["
            + "_readinessEvidenceText(readiness, false),"
            + "_readinessEvidenceText(readiness, true)]));"
        )
        result = subprocess.run(
            ["node", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )
        labels = json.loads(result.stdout)
        self.assertIn("probe UNVERIFIED", labels[0])
        self.assertNotIn("observed clean", labels[0])
        self.assertIn("complete verdict", labels[1])

    def test_relock_rejects_unavailable_stale_or_unbound_verdicts(self) -> None:
        readiness_url = self.origin + relock.ROUTES["readiness"]
        invalid_updates = (
            {"available": False, "probe_verdict_available": False},
            {"verdict_source_revision": "b" * 40},
            {"verdict_base": "https://unrelated.example"},
            {"verdict_checked_at": "2000-01-01T00:00:00Z"},
            {"verdict_summary": None},
            {
                "verdict_summary": {
                    "endpoints": 5,
                    "ok": 0,
                    "skippedStateChanging": 5,
                    "lies": 0,
                    "unreachable": 0,
                    "throttled": 0,
                    "degraded": 0,
                    "p95_worst": 0,
                }
            },
        )
        for update in invalid_updates:
            session = success_session(self.origin, self.source)
            session.responses[("GET", readiness_url)]._payload.update(update)
            with self.subTest(update=update), self.assertRaises(relock.RelockError):
                evaluate_once(FakeApi(self.source), session, self.contract)

    def test_runtime_revision_is_read_from_current_hub_raw_metadata(self) -> None:
        api = FakeApi(self.source)
        api.runtime_revision_shape = "raw"
        report = evaluate_once(
            api, success_session(self.origin, self.source), self.contract
        )
        self.assertEqual(report["hf_runtime_sha"], api.runtime_sha)
        self.assertEqual(
            report["hf_runtime_sha_source"], "space_info.runtime.raw.sha"
        )

    def test_build_identity_evidence_conflicts_fail_closed(self) -> None:
        session = success_session(self.origin, self.source)
        build_url = self.origin + relock.ROUTES["build_info"]
        build = session.responses[("GET", build_url)]._payload["build"]
        build["working_tree"] = "CLEAN"
        with self.assertRaisesRegex(relock.RelockError, "working-tree"):
            evaluate_once(FakeApi(self.source), session, self.contract)

    def test_source_variable_mismatch_fails_closed(self) -> None:
        api = FakeApi(self.source)
        api.variables["SZL_GIT_SHA"] = SimpleNamespace(value="c" * 40)
        with self.assertRaisesRegex(relock.RelockError, "variable mismatch"):
            evaluate_once(api, success_session(self.origin, self.source), self.contract)

    def test_series_a_runtime_variable_or_volume_drift_fails_closed(self) -> None:
        api = FakeApi(self.source)
        api.variables["A11OY_REQUIRE_PERSISTENT_STORAGE"] = SimpleNamespace(
            value="0"
        )
        with self.assertRaisesRegex(relock.RelockError, "variable drift"):
            evaluate_once(
                api,
                success_session(self.origin, self.source),
                self.contract,
            )

        api = FakeApi(self.source)
        api.volumes[0].source = "SZLHOLDINGS/other"
        with self.assertRaisesRegex(relock.RelockError, "bucket is not attached"):
            evaluate_once(
                api,
                success_session(self.origin, self.source),
                self.contract,
            )

    def test_series_a_status_rejects_ephemeral_or_unmounted_storage(self) -> None:
        status_url = self.origin + relock.ROUTES["series_a_status"]
        for update in (
            {"signing_key_source": "ephemeral"},
            {"storage": {"mount_verified": False}},
            {"storage": {"created_at": None}},
            {
                "storage": {
                    "receipt_count": 0,
                    "last_receipt_sequence": 0,
                    "chain_head": None,
                }
            },
        ):
            session = success_session(self.origin, self.source)
            payload = session.responses[("GET", status_url)]._payload
            if "storage" in update:
                payload["storage"].update(update["storage"])
            else:
                payload.update(update)
            with self.subTest(update=update), self.assertRaisesRegex(
                relock.RelockError,
                "persistent storage contract",
            ):
                evaluate_once(
                    FakeApi(self.source),
                    session,
                    self.contract,
                )

    def test_series_a_status_rejects_blocked_or_critical_estate(self) -> None:
        status_url = self.origin + relock.ROUTES["series_a_status"]
        for update in (
            {"state": "BLOCKED"},
            {"critical_failures": ["github_inventory_unavailable"]},
            {"critical_failures": None},
        ):
            session = success_session(self.origin, self.source)
            session.responses[("GET", status_url)]._payload.update(update)
            with self.subTest(update=update), self.assertRaisesRegex(
                relock.RelockError,
                "estate state",
            ):
                evaluate_once(
                    FakeApi(self.source),
                    session,
                    self.contract,
                )

    def test_stale_runtime_revision_fails_closed(self) -> None:
        api = FakeApi(self.source)
        api.runtime_sha = "c" * 40
        with self.assertRaisesRegex(relock.RelockError, "runtime does not serve"):
            evaluate_once(api, success_session(self.origin, self.source), self.contract)

    def test_head_or_build_identity_failure_is_not_downgraded(self) -> None:
        session = success_session(self.origin, self.source)
        livez_url = self.origin + relock.ROUTES["livez"]
        session.responses[("HEAD", livez_url)].status_code = 405
        with self.assertRaisesRegex(relock.RelockError, "not operational"):
            evaluate_once(FakeApi(self.source), session, self.contract)

        session = success_session(self.origin, self.source)
        build_url = self.origin + relock.ROUTES["build_info"]
        session.responses[("GET", build_url)]._payload["build"]["revision"] = "c" * 40
        with self.assertRaisesRegex(relock.RelockError, "exact protected source"):
            evaluate_once(FakeApi(self.source), session, self.contract)

    def test_clone_reappearance_fails_closed(self) -> None:
        api = FakeApi(self.source)
        api.clones["SZLHOLDINGS/a11oy-clone-1"] = True
        with self.assertRaisesRegex(relock.RelockError, "clone reappeared"):
            evaluate_once(api, success_session(self.origin, self.source), self.contract)

    def unserved_summary(self) -> dict:
        # Exactly what serve.py's tab-matrix summary renders after a deploy
        # that never wrote SZL_PROBE_VERDICT_JSON for the new SZL_GIT_SHA.
        return {
            "layer": "a11oy readiness tab-matrix",
            "view": "summary",
            "honest": True,
            "available": False,
            "matrix_available": True,
            "probe_verdict_available": False,
            "matrix_summary": {},
            "verdict_summary": None,
            "verdict_source_revision": None,
            "verdict_checked_at": None,
            "verdict_base": None,
            "verdict_expected_base": self.origin,
            "checked_at": "2026-10-06T12:00:00Z",
        }

    def run_verdict(self, **overrides) -> dict:
        verdict = copy.deepcopy(_ACTIVE_EXECUTION["compact"])
        verdict.update(overrides)
        return verdict

    def test_unserved_live_verdict_requires_this_runs_verdict(self) -> None:
        # The deploy path no longer writes the verdict into the Space, so the
        # live route honestly serves none. Without this run's verdict relock
        # fails closed; with it, relock re-validates it and passes.
        with self.assertRaisesRegex(relock.RelockError, "unavailable or source-unbound"):
            validate_readiness_summary(
                self.unserved_summary(), self.source, expected_origin=self.origin
            )
        evidence = validate_readiness_summary(
            self.unserved_summary(), self.source, expected_origin=self.origin,
            run_verdict=self.run_verdict(),
        )
        self.assertEqual(evidence["channel"], "run-local")
        self.assertEqual(evidence["source_revision"], self.source)

    def test_run_verdict_is_revalidated_and_fails_closed(self) -> None:
        stale = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat().replace("+00:00", "Z")
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        base_summary = self.run_verdict()["summary"]
        cases = {
            "foreign source": self.run_verdict(sourceRevision="b" * 40),
            "foreign origin": self.run_verdict(base="https://example.com"),
            "wrong schema": self.run_verdict(schema="szl.readiness-verdict/v0"),
            "wrong harness": self.run_verdict(harness="other"),
            "stale": self.run_verdict(checkedAt=stale),
            "future": self.run_verdict(checkedAt=future),
            "lies": self.run_verdict(summary={**base_summary, "ok": 4, "lies": 1}),
            "unreachable": self.run_verdict(summary={**base_summary, "ok": 4, "unreachable": 1}),
            "throttled": self.run_verdict(summary={**base_summary, "ok": 4, "throttled": 1}),
            "degraded": self.run_verdict(summary={**base_summary, "ok": 4, "degraded": 1}),
            "inconsistent": self.run_verdict(summary={**base_summary, "endpoints": 6}),
            "missing summary": self.run_verdict(summary=None),
        }
        for name, verdict in cases.items():
            with self.subTest(case=name), self.assertRaises(relock.RelockError):
                validate_readiness_summary(
                    self.unserved_summary(), self.source, expected_origin=self.origin,
                    run_verdict=verdict,
                )

    def test_run_verdict_never_masks_a_served_foreign_or_dishonest_summary(self) -> None:
        served_foreign = {
            **self.unserved_summary(),
            "available": True,
            "probe_verdict_available": True,
            "verdict_source_revision": "b" * 40,
            "verdict_summary": self.run_verdict()["summary"],
        }
        for name, payload in (
            ("served foreign verdict", served_foreign),
            ("not honest", {**self.unserved_summary(), "honest": False}),
            ("matrix unavailable", {**self.unserved_summary(), "matrix_available": False}),
            ("available without verdict", {**self.unserved_summary(), "available": True}),
        ):
            with self.subTest(case=name), self.assertRaises(relock.RelockError):
                validate_readiness_summary(
                    payload, self.source, expected_origin=self.origin,
                    run_verdict=self.run_verdict(),
                )

    def test_live_relock_passes_with_unserved_verdict_and_this_runs_verdict(self) -> None:
        session = success_session(self.origin, self.source)
        url = self.origin + relock.ROUTES["readiness"]
        session.responses[("GET", url)] = FakeResponse(url, payload=self.unserved_summary())
        with self.assertRaisesRegex(relock.RelockError, "unavailable or source-unbound"):
            evaluate_once(FakeApi(self.source), session, self.contract)
        report = evaluate_once(
            FakeApi(self.source), session, self.contract, self.run_verdict()
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["routes"]["readiness"]["verdict"]["channel"], "run-local")

    def test_run_verdict_file_must_be_present_bounded_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "verdict.json"
            for raw in (b"", b"   ", b"[]", b"{not json", b"{" + b" " * 5000 + b"}"):
                with self.subTest(raw=raw[:12]):
                    path.write_bytes(raw)
                    with self.assertRaises(relock.RelockError):
                        relock.load_run_verdict(str(path))
            path.write_text(json.dumps(self.run_verdict()), encoding="utf-8")
            self.assertEqual(relock.load_run_verdict(str(path))["sourceRevision"], self.source)
            with self.assertRaises(relock.RelockError):
                relock.load_run_verdict(str(Path(temporary) / "missing.json"))

    def test_verifier_source_contains_no_external_mutation(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")
        for forbidden in (
            "add_space_variable",
            "add_space_secret",
            "upload_file",
            "upload_folder",
            "create_commit",
            "restart_space",
            "request_space_hardware",
            "update_repo_settings",
            "gh issue",
        ):
            self.assertNotIn(forbidden, source)


def _never_written() -> dict:
    return {
        "kind": "sqlite", "origin": "FRESH", "health": "OK", "blocked_code": None,
        "last_error_code": None, "snapshot_failures": 0, "sha16": None, "integrity": None,
        "last_snapshot_age_s": None, "unsnapshotted_change_age_s": None,
    }


class SpendStoreContractTests(unittest.TestCase):
    """ADR-0021: spend is the one optional store; the seven keep today's contract."""

    @staticmethod
    def status() -> dict:
        return v2_session("https://szlholdings-a11oy.hf.space", "a" * 40)[2]

    def test_v2_storage_accepts_a_never_written_spend_row(self) -> None:
        status = self.status()
        status["stores"]["spend"] = _never_written()
        self.assertIn("spend", relock.validate_state_store_status(status)["stores"])

    def test_v2_storage_accepts_a_snapshotted_spend_row(self) -> None:
        for origin in ("RESTORED", "FRESH"):
            with self.subTest(origin=origin):
                status = self.status()
                status["stores"]["spend"] = {**status["stores"]["gdw"], "origin": origin}
                relock.validate_state_store_status(status)

    def test_v2_storage_refuses_a_spend_row_that_is_neither(self) -> None:
        for change in ({"origin": "RESTORED"}, {"integrity": "quick_check"},
                       {"last_snapshot_age_s": 1.0}, {"unsnapshotted_change_age_s": 1.0},
                       {"snapshot_failures": 1}, {"health": "BLOCKED"},
                       {"blocked_code": "NO_VERIFIED_SNAPSHOT"},
                       {"last_error_code": "OperationalError"}, {"kind": "lmdb"}):
            with self.subTest(change=change):
                status = self.status()
                status["stores"]["spend"] = {**_never_written(), **change}
                with self.assertRaises(relock.RelockError):
                    relock.validate_state_store_status(status)
        status = self.status()
        status["stores"]["spend"] = {**status["stores"]["gdw"], "last_snapshot_age_s": 901.0}
        with self.assertRaises(relock.RelockError):
            relock.validate_state_store_status(status)

    def test_v2_storage_refuses_any_other_extra_store(self) -> None:
        status = self.status()
        status["stores"]["ledger"] = _never_written()
        with self.assertRaises(relock.RelockError):
            relock.validate_state_store_status(status)
        status = self.status()
        status["stores"]["spend"] = _never_written()
        del status["stores"]["gdw"]
        with self.assertRaises(relock.RelockError):
            relock.validate_state_store_status(status)


class HfSyncWorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = WORKFLOW.read_text(encoding="utf-8")

    def test_deployment_is_one_exact_pinned_reusable_call(self) -> None:
        self.assertIn(
            "uses: szl-holdings/.github/.github/workflows/reusable-hf-deploy.yml@12fd7665c0b925b636efcbecc68c21483d4fa60a",
            self.workflow,
        )
        self.assertIn("ref: ${{ github.sha }}", self.workflow)
        # One Space start per deploy: only a PAUSED Space is started
        # explicitly; a serving or crashed Space is rebuilt by the commit.
        self.assertIn("restart-space: ${{ needs.preflight.outputs.restart_required == 'true' }}", self.workflow)
        self.assertNotIn("restart-space: true", self.workflow)
        self.assertIn("source-revision-variable: SZL_GIT_SHA", self.workflow)
        self.assertIn("source-revision-probe-path: /api/build-info", self.workflow)
        self.assertIn("HF_TOKEN: ${{ secrets.HF_ORG_TOKEN || secrets.HF_TOKEN }}", self.workflow)

    def test_workflow_contains_no_inline_binding_or_verifier_implementation(self) -> None:
        self.assertNotIn("add_space_variable", self.workflow)
        self.assertNotIn("python - <<'PY'", self.workflow)
        self.assertNotIn("def probe(", self.workflow)
        self.assertIn("python -I -B .github/scripts/verify_canonical_a11oy.py", self.workflow)

    def test_post_deploy_probe_is_gated_before_relock_without_a_space_write(self) -> None:
        self.assertIn("readiness-verdict:", self.workflow)
        self.assertIn(
            "node tools/readiness-harness/probe_runner.mjs",
            self.workflow,
        )
        # The verdict gate still fails closed, but a Space-variable write would
        # restart the revision this run just started, so it only validates.
        self.assertIn(
            "python -I -B .github/scripts/publish_readiness_verdict.py\n          --validate-only\n",
            self.workflow,
        )
        self.assertEqual(self.workflow.count("publish_readiness_verdict.py"), 1)
        # Relock re-validates this run's verdict, handed over as a job output,
        # because the live route serves none after a write-free deploy.
        self.assertIn('--github-output "$GITHUB_OUTPUT"', self.workflow.split("  readiness-verdict:", 1)[1].split("\n  relock:", 1)[0])
        self.assertIn("verdict: ${{ steps.gate.outputs.verdict }}", self.workflow)
        relock_block = self.workflow.split("\n  relock:", 1)[1]
        self.assertIn("RUN_READINESS_VERDICT: ${{ needs.execution-readiness.outputs.verdict }}", relock_block)
        self.assertIn('--readiness-verdict-file "$RUNNER_TEMP/run-readiness-verdict.json"', relock_block)
        runtime_config = self.workflow.split(
            "  runtime-config:", 1
        )[1].split("\n  publish-vertical-flagships:", 1)[0]
        self.assertIn("needs: [preflight, deploy]", runtime_config)
        readiness_verdict = self.workflow.split(
            "  readiness-verdict:", 1
        )[1].split("\n  relock:", 1)[0]
        handoff = self.workflow.split("  execution-handoff:", 1)[1].split("\n  readiness-verdict:", 1)[0]
        self.assertIn("needs: [source-admission, runtime-config, execution-pin-refresh]", handoff)
        self.assertIn("needs.runtime-config.result == 'success'", handoff)
        self.assertIn("needs.runtime-config.result == 'skipped'", handoff)
        self.assertIn("needs: execution-handoff", readiness_verdict)
        self.assertIn("always() && needs.execution-handoff.result == 'success'", readiness_verdict)
        self.assertNotIn("HF_TOKEN", readiness_verdict)
        relock_job = self.workflow.split("  relock:", 1)[1]
        self.assertIn(
            "needs: [execution-handoff, execution-readiness]",
            relock_job,
        )
        self.assertIn("--expected-origin \"$CANONICAL_ORIGIN\"", self.workflow)
        self.assertIn("--expected-source-sha \"$SOURCE_SHA\"", self.workflow)
        self.assertIn("--soft", self.workflow)
        self.assertLess(
            self.workflow.index("node tools/readiness-harness/probe_runner.mjs"),
            self.workflow.index("Upload immutable full probe evidence"),
        )
        self.assertLess(
            self.workflow.index("Upload immutable full probe evidence"),
            self.workflow.index(
                "python -I -B .github/scripts/publish_readiness_verdict.py"
            ),
        )
        publisher = (
            ROOT / ".github" / "scripts" / "publish_readiness_verdict.py"
        ).read_text(encoding="utf-8")
        self.assertIn("probe summary contains doctrine lies", publisher)

    def test_bounded_live_proofs_run_only_in_the_manual_restart_drill(self) -> None:
        drill = (ROOT / ".github" / "workflows" / "restart-drill.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("on:\n  workflow_dispatch: {}\n", drill)
        self.assertNotIn("\n  push:", drill)
        self.assertNotIn("\n  schedule:", drill)
        series_name = "Prove live Series-A restart persistence (bounded)"
        gdw_name = "Prove live GDW write, drain, and receipt integrity (bounded)"
        admit_name = "Admit bounded live proof reports and fail closed"
        for script, name, output in (
            ("prove_hf_series_a_restart.py", series_name, "SERIES_A_LIVE_REPORT"),
            ("prove_hf_gdw_runtime.py", gdw_name, "GDW_LIVE_REPORT"),
        ):
            with self.subTest(script=script):
                self.assertNotIn(script, self.workflow)
                step = drill.split(f"      - name: {name}\n", 1)[1].split(
                    "\n      - name:", 1
                )[0]
                self.assertIn(f"python -I -B scripts/{script}", step)
                self.assertIn('--origin "$CANONICAL_ORIGIN"', step)
                self.assertIn('--source-sha "${{ github.sha }}"', step)
                self.assertIn(f'--output "${output}"', step)
                self.assertIn('exit "$code"', step)
                self.assertNotIn("continue-on-error", step)
                self.assertIn(f"${{{{ env.{output} }}}}", drill)
        self.assertNotIn("--blocked-proof", drill)
        admit = drill.split(f"      - name: {admit_name}\n", 1)[1].split(
            "\n      - name:", 1
        )[0]
        self.assertIn("--admit-live-proofs", admit)
        self.assertIn("set -euo pipefail", admit)
        self.assertIn("${{ env.LIVE_PROOF_ADMISSION_REPORT }}", drill)
        self.assertIn("if-no-files-found: error", drill)
        order = [series_name, gdw_name, admit_name,
                 "Upload secret-free restart drill evidence"]
        positions = [drill.index(item) for item in order]
        self.assertEqual(positions, sorted(positions))

    def test_immutable_artifacts_are_unique_across_rerun_attempts(self) -> None:
        self.assertIn(
            "name: canonical-a11oy-readiness-${{ github.run_id }}-${{ github.run_attempt }}",
            self.workflow,
        )
        self.assertIn(
            "name: canonical-a11oy-relock-${{ github.run_id }}-${{ github.run_attempt }}",
            self.workflow,
        )

    def test_issue_effects_are_absent_and_actual_verdict_is_enforced(self) -> None:
        self.assertIn("contents: read", self.workflow)
        for forbidden in ("issues: write", "RELOCK_ISSUE", "gh issue"):
            self.assertNotIn(forbidden, self.workflow)
        relock_job = self.workflow.split("  relock:", 1)[1]
        summary = relock_job.split(
            "      - name: Retain the verification outcome without issue mutation\n", 1
        )[1].split("\n      - name:", 1)[0]
        self.assertIn("if: always()", summary)
        self.assertIn('EXIT_CODE: ${{ steps.verify.outputs.exit_code }}', summary)
        self.assertIn('case "${EXIT_CODE:-2}" in', summary)
        self.assertIn("0) outcome=PASS ;;", summary)
        self.assertIn("*) outcome=FAIL ;;", summary)
        self.assertIn(
            "printf 'Canonical verification outcome: %s. See the immutable relock artifact.\\n'",
            summary,
        )
        self.assertIn('"$outcome" >> "$GITHUB_STEP_SUMMARY"', summary)
        self.assertNotIn('"$EXIT_CODE" >>', summary)
        enforce = relock_job.split("      - name: Enforce exact live state\n", 1)[1].split(
            "\n      - name:", 1
        )[0]
        self.assertIn("if: always()", enforce)
        self.assertIn('code="${EXIT_CODE:-2}"', enforce)
        self.assertIn('if [ "$code" -ne 0 ]; then', enforce)
        self.assertIn('exit "$code"', enforce)
        self.assertIn('CURRENT_MAIN: ${{ steps.post_deploy_owner.outputs.publish }}', enforce)
        self.assertIn('if [ "${CURRENT_MAIN:-false}" != \'true\' ]; then', enforce)
        self.assertNotIn("continue-on-error", enforce)
        self.assertLess(
            relock_job.index("Enforce exact live state"),
            relock_job.index("Await strict live and repository parity"),
        )

    def test_required_routes_and_pruning_remain_enforced(self) -> None:
        for route in (
            "/",
            "/api/livez",
            "/api/build-info",
            "/api/a11oy/v1/brain/capabilities",
            "/api/a11oy/v1/readiness/tab-matrix?view=summary",
            "/api/a11oy/v1/series-a/status",
            "/holographic",
            "/holographic/",
            "/static/3d/holographic.html",
            "/assets/brain-frontier-v7.css",
            "/assets/brain-frontier-v7.js",
            "/assets/brain-frontier-v7.json",
        ):
            self.assertIn(route, self.workflow)
        self.assertIn("prune: true", self.workflow)
        self.assertIn("wait-running: 1200", self.workflow)


if __name__ == "__main__":
    unittest.main(verbosity=2)
