#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline adversarial evidence fixtures; no fixture authorizes a deployment."""
import ast
import asyncio
import builtins
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import threading
import zipfile

import httpx
import pytest
# Load the TestClient class before the native fixture replaces httpx.Client
# with its transport factory. A lazy import under that fixture cannot subclass it.
from fastapi.testclient import TestClient

import szl_readiness_artifact as subject
from tests.test_combined_consumers import combined, world, stamp

SOURCE = "a" * 40
NOW = datetime(2026, 10, 13, 10, 5, tzinfo=timezone.utc)
START = "2026-10-13T10:00:00Z"
CHECKED = "2026-10-13T10:02:00Z"
DONE = "2026-10-13T10:04:00Z"
MATRIX = {"endpoints": {"/api/livez": {"method": "GET", "schema": "generic_obj"}}}
ENV = {"SPACE_ID": "SZLHOLDINGS/a11oy", "SZL_GIT_SHA": SOURCE, "SZL_READINESS_GH_TOKEN": "fixture"}


def fixture():
    payload = {
        "schema": "szl.readiness-verdict/v1", "harness": "a11oy-readiness probe", "doctrine": "v11",
        "base": subject.ORIGIN, "checkedAt": CHECKED, "sourceRevision": SOURCE,
        "sourceRevisionBefore": SOURCE, "sourceRevisionAfter": SOURCE, "sourceRevisionStatus": "OBSERVED",
        "summary": dict(endpoints=1, ok=1, skippedStateChanging=0, requiredNotProbed=0,
                        lies=0, unreachable=0, throttled=0, degraded=0, blockingDegraded=0, p95_worst=1),
        "results": [dict(path="/api/livez", method="GET", status=200, samples=1,
                         lie=False, unreachable=False, throttled=False, degraded=False,
                         schemaOk=True, citationOk=True, labelPolicyOk=True, freshOk=None)],
    }
    job = dict(name=subject.PRODUCER, run_id=7, run_attempt=2, head_sha=SOURCE,
               status="completed", conclusion="success", started_at=START, completed_at=DONE)
    run = dict(id=7, run_attempt=2, path=subject.WORKFLOW, event="push", head_sha=SOURCE,
               head_branch="main", status="completed", conclusion="success", run_started_at=START,
               repository=dict(id=subject.REPOSITORY_ID, full_name=subject.REPOSITORY),
               head_repository=dict(id=subject.REPOSITORY_ID))
    return payload, job, run


class FakeTransport:
    def __init__(self, combined):
        self.now = combined["now"]
        self.payload = copy.deepcopy(combined["passive"])
        self.payload["checkedAt"] = stamp(self.now-timedelta(seconds=30))
        self.bundle = copy.deepcopy(combined["bundle"])
        self.context = combined["context"]
        self.matrix = combined["matrix"]
        self.job = dict(name=subject.PRODUCER, run_id=7, run_attempt=2, head_sha=SOURCE,
            status="completed", conclusion="success", started_at=stamp(self.now-timedelta(seconds=20)), completed_at=stamp(self.now-timedelta(seconds=5)))
        self.run = dict(id=7, run_attempt=2, path=subject.WORKFLOW, event="push", head_sha=SOURCE,
            head_branch="main", status="completed", conclusion="success", run_started_at=stamp(self.now-timedelta(minutes=1)),
            repository=dict(id=subject.REPOSITORY_ID, full_name=subject.REPOSITORY), head_repository=dict(id=subject.REPOSITORY_ID))
        self.main = {"name": "main", "protected": True, "commit": {"sha": SOURCE}}
        self.passive_job = {**self.job, "name": subject.PASSIVE_PRODUCER,
            "started_at": stamp(self.now-timedelta(minutes=1)), "completed_at": self.job["started_at"]}
        self.relock_job = {**self.job, "name": subject.RELOCK,
            "started_at": self.job["completed_at"], "completed_at": stamp(self.now)}
        self.jobs = [self.passive_job, self.job, self.relock_job]
        self.jobs_count = 3
        self.name = "canonical-a11oy-readiness-7-2"
        self.extra_member = None
        self.meta_change = {}
        self.raw = None
        self.calls = []
        self.closed = False

    def archive(self, _id):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            def write_member(name, content):
                info = zipfile.ZipInfo(name, date_time=(2026, 10, 13, 10, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, content)

            write_member("readiness-verdict.json", self.raw or json.dumps(self.payload))
            write_member("execution-observations.json", json.dumps(self.bundle))
            if self.extra_member:
                write_member(self.extra_member, "{}")
        return output.getvalue()

    def meta(self):
        archive = self.archive(9)
        return {"id": 9, "name": self.name, "expired": False,
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(), "size_in_bytes": len(archive),
                "created_at": stamp(self.now-timedelta(seconds=10)),
                "workflow_run": dict(id=7, head_sha=SOURCE, head_branch="main",
                                     repository_id=subject.REPOSITORY_ID, head_repository_id=subject.REPOSITORY_ID),
                **self.meta_change}

    def json(self, path):
        self.calls.append(path)
        if path == "/branches/main":
            return self.main
        if path.startswith("/actions/workflows/"):
            return {"workflow_runs": [{"id": 7, "run_attempt": 2}]}
        if path.endswith("/jobs?per_page=100"):
            return {"total_count": self.jobs_count, "jobs": self.jobs}
        if path.endswith("/artifacts?per_page=100"):
            return {"total_count": 1, "artifacts": [self.meta()]}
        if path == "/actions/runs/7/attempts/2":
            return self.run
        raise AssertionError(path)

    def owner(self, digest):
        from tests.test_combined_consumers import a
        assert digest == a.digest(a.canonical(self.bundle))
        return self.context

    def close(self):
        self.closed = True


def observe(fake, now=None):
    return subject.acquire(fake, SOURCE, fake.matrix, now=now or fake.now,
                           execution_context_provider=fake.owner)


def test_exact_artifact_retains_original_clock_and_provenance(combined):
    fake = FakeTransport(combined)
    result = observe(fake)
    assert result["verdict"]["checkedAt"] == fake.payload["checkedAt"]
    assert result["verdict"]["summary"]["requiredNotProbed"] == 5
    assert result["evidence"]["artifact_sha256"] == fake.meta()["digest"][7:]
    assert result["evidence"]["signatures_verified"] is True
    assert result["verdict"]["executionCoverage"]["requiredExecutionCovered"] == 5
    assert fake.calls.count("/branches/main") == 2


@pytest.mark.parametrize("field,value", [
    ("event", "pull_request"), ("path", ".github/workflows/foreign.yml"),
    ("head_sha", "b" * 40), ("head_branch", "feature"), ("run_attempt", 1),
    ("conclusion", "failure"), ("status", "in_progress"),
    ("repository", {"id": 2, "full_name": subject.REPOSITORY}),
    ("head_repository", {"id": 2}),
])
def test_reject_foreign_or_failed_run_without_falling_back(combined, field, value):
    fake = FakeTransport(combined)
    fake.run[field] = value
    with pytest.raises(subject.EvidenceBlocked):
        observe(fake)
    assert sum("/workflows/" in path for path in fake.calls) == 1


@pytest.mark.parametrize("mutation", ["skipped", "missing", "duplicate", "incomplete", "old-attempt", "future"])
def test_job_attempt_and_complete_census(combined, mutation):
    fake = FakeTransport(combined)
    if mutation == "skipped": fake.job["conclusion"] = "skipped"
    if mutation == "missing": fake.jobs.pop(); fake.jobs_count = 2
    if mutation == "duplicate": fake.jobs.append(dict(fake.job)); fake.jobs_count = 4
    if mutation == "incomplete": fake.jobs_count = 101
    if mutation == "old-attempt": fake.job["run_attempt"] = 1
    if mutation == "future": fake.job["completed_at"] = stamp(fake.now+timedelta(days=1))
    with pytest.raises(subject.EvidenceBlocked): observe(fake)


@pytest.mark.parametrize("change", [
    {"digest": "sha256:" + "0" * 64}, {"expired": True}, {"size_in_bytes": 1},
    {"digest": "sha256:" + "b" * 64}, {"created_at": "2026-10-12T10:03:00Z"},
    {"workflow_run": {"id": 7, "head_sha": "b" * 40}},
])
def test_archive_metadata_identity_and_digest(combined, change):
    fake = FakeTransport(combined); fake.meta_change = change
    with pytest.raises(subject.EvidenceBlocked): observe(fake)


@pytest.mark.parametrize("member", ["../readiness-verdict.json", "unexpected.json", "dir/"])
def test_archive_does_not_extract_unexpected_members(combined, member):
    fake = FakeTransport(combined); fake.extra_member = member
    with pytest.raises(subject.EvidenceBlocked): observe(fake)


@pytest.mark.parametrize("raw", ['{"x":1,"x":2}', '{"x":NaN}', '{"x":1e999}', '[]'])
def test_artifact_json_is_strict(combined, raw):
    fake = FakeTransport(combined); fake.raw = raw
    with pytest.raises(subject.EvidenceBlocked): observe(fake)


@pytest.mark.parametrize("mutation", ["missing-required", "skipped", "required-bool", "wrong-origin", "wrong-bracket",
                                      "false-summary", "duplicate-row", "missing-row", "bad-schema", "unavailable",
                                      "bad-status", "unknown-freshness"])
def test_unprobed_or_incomplete_verdict_fails_closed(combined, mutation):
    fake = FakeTransport(combined); body = fake.payload; row = body["results"][0]
    if mutation == "missing-required": del body["summary"]["requiredNotProbed"]
    if mutation == "skipped": row["skipped"] = True
    if mutation == "required-bool": body["summary"]["requiredNotProbed"] = False
    if mutation == "wrong-origin": body["base"] = "https://other.invalid"
    if mutation == "wrong-bracket": body["sourceRevisionAfter"] = "b" * 40
    if mutation == "false-summary": body["summary"]["ok"] = 0
    if mutation == "duplicate-row": body["results"].append(copy.deepcopy(row))
    if mutation == "missing-row": body["results"] = []
    if mutation == "bad-schema": row["schemaOk"] = False
    if mutation == "unavailable": row["degraded"] = True
    if mutation == "bad-status": row["status"] = 503
    if mutation == "unknown-freshness": row["freshOk"] = False
    with pytest.raises(subject.EvidenceBlocked): observe(fake)


def test_ingest_expiry_and_observation_job_clock(combined):
    fake = FakeTransport(combined)
    with pytest.raises(subject.EvidenceBlocked): observe(fake, now=fake.now + timedelta(hours=2))
    fake.payload["checkedAt"] = stamp(fake.now-timedelta(minutes=2))
    with pytest.raises(subject.EvidenceBlocked): observe(fake)


def test_transport_only_gets_and_strips_authorization_at_redirect():
    seen = []
    def respond(request):
        seen.append(request)
        if request.url.host == "api.github.com":
            return httpx.Response(302, headers={"location": "https://fixture.blob.core.windows.net/a?sig=private"})
        return httpx.Response(200, content=b"archive")
    transport = subject.Transport("fixture-token", threading.Event(),
                                  client=httpx.Client(transport=httpx.MockTransport(respond)))
    assert transport.archive(9) == b"archive"
    assert [request.method for request in seen] == ["GET", "GET"]
    assert seen[0].headers["authorization"] == "Bearer fixture-token"
    assert "authorization" not in seen[1].headers
    transport.close()


@pytest.mark.parametrize("url", ["http://x.blob.core.windows.net/a", "https://evil.invalid/a",
                                "https://x.blob.core.windows.net.evil.invalid/a",
                                "https://user@x.blob.core.windows.net/a", "https://x.blob.core.windows.net:444/a"])
def test_redirect_allowlist_never_sends_token_elsewhere(url):
    seen = []
    def respond(request):
        seen.append(request); return httpx.Response(302, headers={"location": url})
    transport = subject.Transport("fixture", threading.Event(), client=httpx.Client(transport=httpx.MockTransport(respond)))
    with pytest.raises(subject.EvidenceBlocked): transport.archive(9)
    assert len(seen) == 1
    transport.close()


def test_bounded_transport_and_cancel_before_network(monkeypatch):
    monkeypatch.setattr(subject, "MAX_JSON", 4)
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"12345")))
    stop = threading.Event(); transport = subject.Transport("fixture", stop, client=client)
    with pytest.raises(subject.EvidenceBlocked, match="BYTE_BOUND"): transport.json("/x")
    stop.set()
    with pytest.raises(subject.EvidenceBlocked, match="DEADLINE"): transport.json("/x")
    transport.close()


def test_slow_wire_chunks_cannot_hide_deadline_or_cancellation():
    ticks = [0]
    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(100):
                ticks[0] += 4
                yield b"x"
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, stream=Trickle())))
    transport = subject.Transport("fixture", threading.Event(), client=client, clock=lambda: ticks[0])
    with pytest.raises(subject.EvidenceBlocked, match="DEADLINE"):
        transport.json("/x")
    assert ticks[0] == 32
    transport.close()


def test_unexpected_compression_is_rejected_before_body_decode():
    class NeverRead(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("compressed body was read")
            yield b""
    client = httpx.Client(transport=httpx.MockTransport(lambda request:
        httpx.Response(200, headers={"content-encoding": "gzip"}, stream=NeverRead())))
    transport = subject.Transport("fixture", threading.Event(), client=client)
    with pytest.raises(subject.EvidenceBlocked, match="ENCODING_INVALID"):
        transport.json("/x")
    transport.close()


@pytest.mark.parametrize("status,headers,reason", [
    (401, {}, "AUTHENTICATION_FAILED"),
    (403, {}, "ACCESS_DENIED"),
    (403, {"x-ratelimit-remaining": "0"}, "RATE_LIMITED"),
    (403, {"retry-after": "60"}, "RATE_LIMITED"),
    (404, {}, "RESOURCE_UNAVAILABLE"),
    (429, {}, "RATE_LIMITED"),
    (503, {}, "UPSTREAM_UNAVAILABLE"),
    (302, {}, "UNEXPECTED_RESPONSE"),
])
@pytest.mark.parametrize("stage", ["api", "artifact_redirect", "artifact_object"])
def test_failed_reads_are_classified_without_reading_or_disclosing_the_body(status, headers, reason, stage):
    seen = []
    class NeverRead(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("rejected response body was read")
            yield b"secret response"
    def respond(request):
        seen.append(request)
        if stage == "artifact_object" and request.url.host == "api.github.com":
            return httpx.Response(302, headers={
                "location": "https://fixture.blob.core.windows.net/a?sig=private"})
        # 302 is expected at the redirect hop: a 200 body is the invalid response.
        code = 200 if stage == "artifact_redirect" and status == 302 else status
        return httpx.Response(code, headers=headers, stream=NeverRead())
    transport = subject.Transport("fixture-secret", threading.Event(),
        client=httpx.Client(transport=httpx.MockTransport(respond)))
    prefix = "ARTIFACT_DOWNLOAD" if stage == "artifact_object" else "GITHUB_READ"
    try:
        with pytest.raises(subject.EvidenceBlocked) as error:
            if stage == "api":
                transport.json("/branches/main")
            else:
                transport.archive(9)
        assert str(error.value) == prefix + "_" + reason
        assert error.value.__suppress_context__ or error.value.__context__ is None
        assert len(seen) == (2 if stage == "artifact_object" else 1)
        assert all(request.method == "GET" for request in seen)
        if stage == "artifact_object":
            assert "authorization" not in seen[-1].headers
    finally:
        transport.close()


@pytest.mark.parametrize("exception,reason", [
    (httpx.ReadTimeout, "TIMEOUT"),
    (httpx.ConnectError, "TRANSPORT_UNAVAILABLE"),
    (RuntimeError, "UNAVAILABLE"),
])
@pytest.mark.parametrize("artifact_object", [False, True])
def test_transport_errors_never_disclose_exception_text(exception, reason, artifact_object):
    seen = []
    def respond(request):
        seen.append(request)
        if artifact_object and request.url.host == "api.github.com":
            return httpx.Response(302, headers={
                "location": "https://fixture.blob.core.windows.net/a?sig=private"})
        raise exception("fixture-secret https://fixture.invalid/?sig=private")
    transport = subject.Transport("fixture-secret", threading.Event(),
        client=httpx.Client(transport=httpx.MockTransport(respond)))
    try:
        with pytest.raises(subject.EvidenceBlocked) as error:
            if artifact_object:
                transport.archive(9)
            else:
                transport.json("/branches/main")
        prefix = "ARTIFACT_DOWNLOAD" if artifact_object else "GITHUB_READ"
        assert str(error.value) == prefix + "_" + reason
        assert error.value.__suppress_context__ is True
        assert len(seen) == (2 if artifact_object else 1)
    finally:
        transport.close()


@pytest.mark.parametrize("headers,now,delay", [
    ({"retry-after": "600"}, 1000, 600),
    ({"retry-after": "Thu, 01 Jan 1970 00:26:40 GMT"}, 1000, 600),
    ({"date": "Thu, 01 Jan 1970 00:16:40 GMT", "x-ratelimit-remaining": "0",
      "x-ratelimit-reset": "1600"}, 2000, 600),
    ({"retry-after": "300", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "1900"}, 1000, 900),
    ({"x-ratelimit-remaining": "1", "x-ratelimit-reset": "1900"}, 1000, 60),
    ({"retry-after": "NaN", "date": "sensitive invalid header"}, 1000, 60),
    ({"retry-after": "-1"}, 1000, 60),
    ({}, 1000, 60),
])
def test_real_transport_retains_only_numeric_provider_retry_delay(headers, now, delay):
    class NeverRead(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("rate-limit response body was read")
            yield b"private response"
    transport = subject.Transport("fixture-secret", threading.Event(), wall_clock=lambda: now,
        client=httpx.Client(transport=httpx.MockTransport(lambda request:
            httpx.Response(429, headers=headers, stream=NeverRead()))))
    try:
        with pytest.raises(subject.EvidenceBlocked) as error:
            transport.json("/branches/main")
        assert str(error.value) == "GITHUB_READ_RATE_LIMITED"
        assert error.value.retry_after == delay
        assert vars(error.value) == {"retry_after": float(delay)}
        assert error.value.__context__ is None
    finally:
        transport.close()


@pytest.mark.parametrize("status,reason", [(429, "RATE_LIMITED"), (503, "UPSTREAM_UNAVAILABLE")])
def test_retry_delay_crosses_signed_object_boundary_without_credentials(status, reason):
    seen = []
    def respond(request):
        seen.append(request)
        if request.url.host == "api.github.com":
            return httpx.Response(302, headers={"location": "https://fixture.blob.core.windows.net/a?sig=private"})
        return httpx.Response(status, headers={"retry-after": "600"})
    transport = subject.Transport("fixture-secret", threading.Event(),
        client=httpx.Client(transport=httpx.MockTransport(respond)))
    try:
        with pytest.raises(subject.EvidenceBlocked) as error:
            transport.archive(9)
        assert str(error.value) == "ARTIFACT_DOWNLOAD_" + reason
        assert vars(error.value) == {"retry_after": 600.0}
        assert "authorization" not in seen[1].headers
        assert all(request.method == "GET" for request in seen)
    finally:
        transport.close()


@pytest.mark.parametrize("header", ["retry-after", "date", "x-ratelimit-reset"])
def test_oversized_retry_metadata_is_a_fixed_terminal_refusal(header):
    transport = subject.Transport("fixture-secret", threading.Event(),
        client=httpx.Client(transport=httpx.MockTransport(lambda request:
            httpx.Response(429, headers={header: "9" * 129}))))
    try:
        with pytest.raises(subject.EvidenceBlocked) as error:
            transport.json("/branches/main")
        assert str(error.value) == "READINESS_RETRY_DELAY_INVALID"
        assert vars(error.value) == {"retry_after": None}
    finally:
        transport.close()


def test_no_credential_fails_without_constructing_http_client(monkeypatch):
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: pytest.fail("network client created"))
    reader = subject.Reader(environ={"SPACE_ID": ENV["SPACE_ID"], "SZL_GIT_SHA": SOURCE})
    reader.refresh()
    assert reader.snapshot()["reason"] == "GITHUB_READ_CREDENTIAL_REQUIRED"


def test_new_failure_erases_previous_green_and_snapshot_does_no_work(combined):
    env = dict(ENV); fake = FakeTransport(combined); good = observe(fake)
    reader = subject.Reader(environ=env, transport_factory=lambda *_: fake,
                            fetch=lambda *a, **k: copy.deepcopy(good))
    reader.execution_context_provider = fake.owner
    reader.refresh()
    assert reader.snapshot(now=fake.now)["verdict"]["checkedAt"] == fake.payload["checkedAt"]
    def fail(*a, **k): raise subject.EvidenceBlocked("READINESS_RUN_UNQUALIFIED")
    reader.fetch = fail
    assert reader.snapshot(now=fake.now)["verdict"] is not None
    reader.refresh()
    assert reader.snapshot(now=fake.now)["verdict"] is None
    assert reader.snapshot(now=fake.now)["reason"] == "READINESS_RUN_UNQUALIFIED"


@pytest.mark.parametrize("status,stage", [(429, "GITHUB_READ"), (503, "ARTIFACT_DOWNLOAD")])
def test_reader_obeys_provider_hold_without_serving_old_evidence(monkeypatch, status, stage):
    clock = [10.0]
    monkeypatch.setattr(subject.time, "monotonic", lambda: clock[0])
    requests = []
    clients = []

    def respond(request):
        requests.append(str(request.url))
        return httpx.Response(status, headers={"Retry-After": "901"})

    def transport(token, stop):
        client = httpx.Client(transport=httpx.MockTransport(respond))
        clients.append(client)
        return subject.Transport(token, stop, client=client, clock=lambda: clock[0])

    def fetch(client, *args, **kwargs):
        clock[0] += 2  # Anchor the hold to the response, after the request.
        client._read("https://example.test/resource", {}, 100,
                     artifact_object=stage == "ARTIFACT_DOWNLOAD")

    reader = subject.Reader(environ=dict(ENV), transport_factory=transport, fetch=fetch)
    reader.state = {"verdict": {"old": True}, "evidence": {"old": True}}
    reader.refresh()
    reason = stage + ("_RATE_LIMITED" if status == 429 else "_UPSTREAM_UNAVAILABLE")
    assert reader.snapshot() == {"verdict": None, "reason": reason, "evidence": None}
    clock[0] = 912.99
    reader.refresh()
    assert len(clients) == len(requests) == 1
    assert clients[0].is_closed
    clock[0] = 913.0
    reader.refresh()
    assert len(clients) == len(requests) == 2
    assert all(client.is_closed for client in clients)


@pytest.mark.parametrize("delay", [60.0, 901.0, float("9" * 128)])
def test_worker_wait_preserves_cadence_and_handles_large_provider_delay(monkeypatch, delay):
    monkeypatch.setattr(subject.time, "monotonic", lambda: 20.0)
    reader = subject.Reader(environ=dict(ENV), transport_factory=lambda *_: None)
    fetches = []

    def fail(*args, **kwargs):
        fetches.append(True)
        raise subject.EvidenceBlocked("GITHUB_READ_RATE_LIMITED", retry_after=delay)

    reader.fetch = fail
    waits = []

    def record_wait(value):
        waits.append(value)
        if delay <= threading.TIMEOUT_MAX or len(waits) == 2:
            reader.stop_event.set()
        return reader.stop_event.is_set()

    monkeypatch.setattr(reader.stop_event, "wait", record_wait)
    reader._loop()
    assert len(fetches) == 1
    if delay > threading.TIMEOUT_MAX:
        assert len(waits) == 2
        assert all(reader.interval < wait <= threading.TIMEOUT_MAX for wait in waits)
    else:
        assert waits == [max(reader.interval, delay)]


def test_concurrent_refreshes_share_the_first_provider_hold():
    callers = threading.Barrier(3, timeout=5)
    fetches = []

    def fail(*args, **kwargs):
        fetches.append(True)
        raise subject.EvidenceBlocked("GITHUB_READ_RATE_LIMITED", retry_after=901)

    reader = subject.Reader(environ=dict(ENV), transport_factory=lambda *_: None, fetch=fail)

    def refresh():
        callers.wait()
        reader.refresh()

    workers = [threading.Thread(target=refresh) for _ in range(2)]
    for worker in workers:
        worker.start()
    callers.wait()
    for worker in workers:
        worker.join(timeout=5)
        assert not worker.is_alive()
    assert fetches == [True]
    assert reader.snapshot()["reason"] == "GITHUB_READ_RATE_LIMITED"


def test_stopping_and_restarting_worker_preserves_provider_hold(monkeypatch):
    checked = threading.Event()
    fetches = []

    def fail(*args, **kwargs):
        fetches.append(True)
        raise subject.EvidenceBlocked("GITHUB_READ_RATE_LIMITED", retry_after=901)

    reader = subject.Reader(environ=dict(ENV), transport_factory=lambda *_: None, fetch=fail)
    original_refresh = reader.refresh

    def observe_refresh():
        original_refresh()
        checked.set()

    monkeypatch.setattr(reader, "refresh", observe_refresh)
    for _ in range(2):
        checked.clear()
        assert reader.start()
        try:
            assert checked.wait(timeout=5)
        finally:
            reader.stop()
        assert reader.thread is None
    assert fetches == [True]
    assert reader.snapshot()["reason"] == "READER_STOPPED"


def test_source_change_during_fetch_and_serve_expiry(combined):
    env = dict(ENV); fake = FakeTransport(combined); good = observe(fake)
    def change(*a, **k): env["SZL_GIT_SHA"] = "b" * 40; return good
    reader = subject.Reader(environ=env, fetch=change, transport_factory=lambda *_: fake)
    reader.execution_context_provider = fake.owner
    reader.refresh()
    assert reader.snapshot(now=fake.now)["reason"] == "READINESS_IDENTITY_CHANGED"
    env["SZL_GIT_SHA"] = SOURCE; reader.state = good
    assert reader.snapshot(now=fake.now + timedelta(days=1))["verdict"] is None
    assert reader.state["verdict"]["checkedAt"] == fake.payload["checkedAt"]


def test_snapshot_expires_without_refresh_at_the_admission_horizon():
    reader = subject.Reader(environ=dict(ENV))
    # Isolate passive-clock expiry from the separately bounded execution context.
    payload, _, _ = fixture()
    reader.state = {"verdict": payload, "source": SOURCE, "evidence": None}
    checked = subject.timestamp(CHECKED)
    assert subject.SERVE_AGE == subject._validator().MAX_INGEST_AGE_SECONDS
    assert reader.snapshot(now=checked + timedelta(seconds=3600))["verdict"] is not None
    for elapsed in (3601, 3600 + subject.INTERVAL, 7200):
        assert reader.snapshot(now=checked + timedelta(seconds=elapsed))["verdict"] is None
    assert reader.thread is None
    assert reader.state["verdict"]["checkedAt"] == CHECKED


def test_hosted_route_independently_rejects_stale_cached_verdict(monkeypatch, combined):
    from fastapi import FastAPI
    source = (subject.ROOT / "serve.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    block = next(node for node in tree.body if isinstance(node, ast.Try) and any(
        isinstance(child, ast.AsyncFunctionDef) and child.name == "_a11oy_readiness_tab_matrix"
        for child in node.body))
    monkeypatch.setenv("SPACE_ID", ENV["SPACE_ID"])
    monkeypatch.setenv("SZL_GIT_SHA", SOURCE)
    monkeypatch.setenv("SZL_READINESS_CANONICAL_ORIGIN", subject.ORIGIN)
    fake = FakeTransport(combined)
    cached = observe(fake)
    cached["verdict"]["checkedAt"] = (
        datetime.now(timezone.utc) - timedelta(minutes=30)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    reader = subject.Reader(environ=dict(ENV))
    reader.state = cached
    reader.execution_context_provider = fake.owner
    monkeypatch.setattr(subject, "reader", reader)
    monkeypatch.setattr(reader, "snapshot", lambda: cached)
    monkeypatch.setattr(reader, "refresh", lambda: pytest.fail("GET fetched"))
    app = FastAPI()
    scope = {"app": app, "__file__": str(subject.ROOT / "serve.py")}
    exec(compile(ast.Module(body=[block], type_ignores=[]), "serve.py", "exec"), scope)
    client = TestClient(app)
    response = client.get("/api/a11oy/v1/readiness/tab-matrix?view=summary").json()
    assert response["available"] is True
    assert response["probe_verdict_available"] is True
    cached["verdict"]["checkedAt"] = (
        datetime.now(timezone.utc) - timedelta(hours=2)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    response = client.get("/api/a11oy/v1/readiness/tab-matrix?view=summary").json()
    assert response["available"] is False
    assert response["probe_verdict_available"] is False


def test_manual_refresh_cannot_publish_across_worker_restart():
    """An old response arriving after restart belongs to the stopped lifecycle."""
    from types import SimpleNamespace

    entered, release = threading.Event(), threading.Event()
    restarted, finish = threading.Event(), threading.Event()
    payload, _, _ = fixture()
    old = {"verdict": payload, "source": SOURCE, "evidence": None}
    calls = []

    def fetch(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
            return old
        restarted.set()
        assert finish.wait(5)
        raise subject.EvidenceBlocked("GITHUB_READ_RATE_LIMITED", retry_after=600)

    reader = subject.Reader(environ=dict(ENV), fetch=fetch,
                            transport_factory=lambda *_: SimpleNamespace(close=lambda: None))
    previous = threading.Thread(target=reader.refresh)
    previous.start()
    try:
        assert entered.wait(3)
        reader.stop()
        assert reader.start()
        release.set()
        assert restarted.wait(3)
        previous.join(timeout=3)
        assert not previous.is_alive()
        assert reader.snapshot(now=subject.timestamp(CHECKED)) == {
            "verdict": None, "reason": "NOT_OBSERVED", "evidence": None}
    finally:
        release.set()
        finish.set()
        previous.join(timeout=5)
        reader.stop()
    assert reader.thread is None
    assert len(calls) == 2


def test_lifecycle_single_worker_stop_restart_and_fresh_identity():
    calls = []; ready = threading.Event(); env = dict(ENV)
    reader = subject.Reader(environ=env, interval=60)
    def refresh(): calls.append(env["SZL_GIT_SHA"]); ready.set()
    reader.refresh = refresh
    assert reader.thread is None
    assert reader.start() is True; assert ready.wait(1)
    first = reader.thread
    assert reader.start() is False
    reader.stop(); assert not first.is_alive(); assert reader.snapshot()["reason"] == "READER_STOPPED"
    ready.clear(); env["SZL_GIT_SHA"] = "b" * 40
    assert reader.start() is True; assert ready.wait(1)
    assert reader.thread is not first
    reader.stop(); assert calls == [SOURCE, "b" * 40]


def test_exact_route_reads_memory_without_start_or_env_green_fallback(monkeypatch):
    from fastapi import FastAPI
    source = (subject.ROOT / "serve.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    block = next(node for node in tree.body if isinstance(node, ast.Try) and any(
        isinstance(child, ast.AsyncFunctionDef) and child.name == "_a11oy_readiness_tab_matrix"
        for child in node.body))
    monkeypatch.setenv("SPACE_ID", ENV["SPACE_ID"]); monkeypatch.setenv("SZL_GIT_SHA", SOURCE)
    monkeypatch.setenv("SZL_PROBE_VERDICT_JSON", json.dumps(fixture()[0]))
    reader = subject.Reader(environ=dict(ENV))
    monkeypatch.setattr(subject, "reader", reader)
    monkeypatch.setattr(reader, "start", lambda: pytest.fail("GET started worker"))
    monkeypatch.setattr(reader, "refresh", lambda: pytest.fail("GET fetched"))
    app = FastAPI(); scope = {"app": app, "__file__": str(subject.ROOT / "serve.py")}
    exec(compile(ast.Module(body=[block], type_ignores=[]), "serve.py", "exec"), scope)
    response = TestClient(app).get("/api/a11oy/v1/readiness/tab-matrix?view=summary").json()
    assert response["available"] is False and response["probe_verdict_available"] is False
    assert response["verdict_evidence"]["reason"] == "NOT_OBSERVED"
    assert reader.thread is None


def test_optional_import_failure_leaves_lifecycle_unavailable_without_crashing(monkeypatch):
    from fastapi import FastAPI
    source = (subject.ROOT / "serve.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == "_rd_artifact"
                              for target in node.targets))
    block = next(node for node in tree.body if isinstance(node, ast.Try) and any(
        isinstance(child, ast.AsyncFunctionDef) and child.name == "_a11oy_readiness_tab_matrix"
        for child in node.body))
    original_import = builtins.__import__
    def unavailable(name, *args, **kwargs):
        if name == "szl_readiness_artifact":
            raise ImportError("fixture missing dependency")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", unavailable)
    scope = {"app": FastAPI(), "__file__": str(subject.ROOT / "serve.py"), "asyncio": asyncio}
    lifecycle = []
    for name in ("startup", "shutdown"):
        function = copy.deepcopy(next(node for node in tree.body
                                      if isinstance(node, ast.AsyncFunctionDef) and node.name == name))
        function.decorator_list = []
        # Shutdown guards can sit inside a try/finally that preserves storage.
        # Exercise the same optional-reader guard without depending on its depth.
        function.body = [node for node in ast.walk(function) if isinstance(node, ast.If)
                         and any(isinstance(item, ast.Name) and item.id == "_rd_artifact"
                                 for item in ast.walk(node.test))]
        assert len(function.body) == 1
        lifecycle.append(function)
    exec(compile(ast.Module(body=[assignment, block, *lifecycle], type_ignores=[]), "serve.py", "exec"), scope)
    assert scope["_rd_artifact"] is None
    asyncio.run(scope["startup"]())
    asyncio.run(scope["shutdown"]())
    assert not any(route.path.endswith("/readiness/tab-matrix") for route in scope["app"].routes)


def test_dockerfile_ships_the_dependency_closure():
    dockerfile = (subject.ROOT / "Dockerfile").read_text(encoding="utf-8")
    for name in ("szl_readiness_artifact.py", ".github/scripts/publish_readiness_verdict.py"):
        assert any(name in line.split()[1:-1] for line in dockerfile.splitlines() if line.startswith("COPY "))
    assert any(".github/scripts/publish_readiness_verdict.py" in line.split()[1:-1]
               and line.split()[-1] == "./.github/scripts/"
               for line in dockerfile.splitlines() if line.startswith("COPY "))


@pytest.mark.parametrize("mutation",["missing-passive","failed-passive","skipped-passive","duplicate-passive","old-passive-attempt","passive-overlap","relock-overlap"])
def test_all_three_jobs_and_their_dependency_order_are_required(combined,mutation):
    fake=FakeTransport(combined)
    if mutation=="missing-passive":fake.jobs.remove(fake.passive_job);fake.jobs_count-=1
    elif mutation=="failed-passive":fake.passive_job["conclusion"]="failure"
    elif mutation=="skipped-passive":fake.passive_job["conclusion"]="skipped"
    elif mutation=="duplicate-passive":fake.jobs.append(dict(fake.passive_job));fake.jobs_count+=1
    elif mutation=="old-passive-attempt":fake.passive_job["run_attempt"]=1
    elif mutation=="passive-overlap":fake.passive_job["completed_at"]=stamp(fake.now-timedelta(seconds=19))
    else:fake.relock_job["started_at"]=stamp(fake.now-timedelta(seconds=6))
    with pytest.raises(subject.EvidenceBlocked,match="READINESS_JOB_"):
        observe(fake)


@pytest.mark.parametrize("headers,expected", [
    ({"retry-after": "90"}, 90),
    ({"retry-after": "Thu, 01 Jan 1970 00:31:40 GMT"}, 900),
    ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "4600"}, 3600),
    ({"retry-after": "90", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "4600"}, 3600),
    ({"retry-after": "4000", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "4600"}, 4000),
    ({"retry-after": "90", "x-ratelimit-remaining": "1", "x-ratelimit-reset": "4600"}, 90),
    ({"date": "Thu, 01 Jan 1970 00:15:00 GMT", "x-ratelimit-remaining": "0",
      "x-ratelimit-reset": "4600"}, 3700),
    ({"date": "invalid-private-header", "retry-after": "90"}, 90),
    ({"retry-after": "0", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "1"}, 60),
    ({"retry-after": "Thu, 01 Jan 1970 00:31:40"}, 60),
])
# Oversized (>128-char) retry metadata is NOT an infinite wait here: main's #3647
# contract refuses it terminally as READINESS_RETRY_DELAY_INVALID, which
# test_oversized_retry_metadata_is_a_fixed_terminal_refusal below already proves.
def test_rate_limit_preserves_only_numeric_wait_instructions(headers, expected):
    class NeverRead(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("rate-limit response body was read")
            yield b"private response"
    transport = subject.Transport("fixture-secret", threading.Event(), wall_clock=lambda: 1000,
        client=httpx.Client(transport=httpx.MockTransport(lambda request:
            httpx.Response(429, headers=headers, stream=NeverRead()))))
    try:
        with pytest.raises(subject.EvidenceBlocked) as failure:
            transport.json("/branches/main")
        assert str(failure.value) == "GITHUB_READ_RATE_LIMITED"
        assert failure.value.retry_after == expected
        assert set(vars(failure.value)) == {"retry_after"}
    finally:
        transport.close()


@pytest.mark.parametrize("value", ["NaN", "inf", "-1", "1.5", "private-invalid", ""])
@pytest.mark.parametrize("field", ["retry-after", "x-ratelimit-reset"])
def test_malformed_retry_hints_use_minimum_secondary_limit_wait(field, value):
    headers = httpx.Headers({field: value, "x-ratelimit-remaining": "0"})
    assert subject.provider_retry_delay(headers, 1000) == 60


def completion_run(fake):
    pin = subject.COMPLETION_PUBLISHER
    ref = {"path": subject.PUBLISHER_PATH + "@" + pin, "sha": pin}
    fake.run.update(event="workflow_run", workflow_id=288177871, referenced_workflows=[ref])
    for job_id, name in enumerate((subject.SOURCE_ADMISSION, subject.ADMISSION_JOB), start=10):
        fake.jobs.append({**fake.passive_job, "id": job_id, "head_branch": "main", "name": name})
        fake.jobs_count += 1


def test_completion_requires_exact_admission_and_full_evidence(combined):
    fake = FakeTransport(combined)
    completion_run(fake)
    assert observe(fake)["evidence"]["signatures_verified"] is True
    fake.job["conclusion"] = "failure"
    with pytest.raises(subject.EvidenceBlocked, match="READINESS_JOB_UNQUALIFIED"):
        observe(fake)


@pytest.mark.parametrize("change", [
    {"run_id": 8}, {"run_attempt": 3}, {"head_sha": "b" * 40},
    {"id": 10}, {"id": True}, {"run_id": 7.0}, {"run_attempt": 2.0}, {"head_branch": "topic"},
    {"status": "in_progress"}, {"conclusion": "skipped"}, {"name": "unrelated"},
])
def test_completion_rejects_mismatched_admission(combined, change):
    fake = FakeTransport(combined)
    completion_run(fake)
    fake.jobs[-1].update(change)
    with pytest.raises(subject.EvidenceBlocked, match="COMPLETION_ADMISSION"):
        observe(fake)


@pytest.mark.parametrize("case", ["missing", "duplicate", "wrong_pin", "wrong_path", "ambiguous_job"])
def test_completion_rejects_unbound_publisher(combined, case):
    fake = FakeTransport(combined)
    completion_run(fake)
    refs = fake.run["referenced_workflows"]
    if case == "missing":
        refs.clear()
    elif case == "duplicate":
        refs.append(refs[0])
    elif case == "wrong_pin":
        refs[0]["sha"] = "e" * 40
    elif case == "wrong_path":
        refs[0]["path"] = "foreign@" + subject.COMPLETION_PUBLISHER
    else:
        fake.jobs.append(fake.jobs[-1])
        fake.jobs_count += 1
    with pytest.raises(subject.EvidenceBlocked, match="UNQUALIFIED|COMPLETION_ADMISSION"):
        observe(fake)


@pytest.mark.parametrize("change", [{"workflow_id": 1}, {"workflow_id": 288177871.0},
                                    {"status": "completed", "conclusion": "failure"}])
def test_completion_event_rejects_foreign_or_unsuccessful_workflow(combined, change):
    fake = FakeTransport(combined)
    completion_run(fake)
    fake.run.update(change)
    assert not subject.publisher_event(fake.run)


def test_completion_needs_both_admissions_in_same_attempt(combined):
    fake = FakeTransport(combined)
    completion_run(fake)
    fake.jobs[-2]["run_attempt"] = 1
    with pytest.raises(subject.EvidenceBlocked, match="COMPLETION_ADMISSION"):
        observe(fake)
