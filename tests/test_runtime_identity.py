# SPDX-License-Identifier: Apache-2.0
"""Local filesystem/protocol tests. OIDC verifier responses are synthetic here."""
import copy
import hashlib
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import szl_runtime_identity as identity
FETCH_BINDING = identity.fetch_binding
VERIFY_ATTESTATION = identity.verify_attestation


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


@pytest.fixture
def world(tmp_path, monkeypatch):
    marker = {"schema": "szl.runtime-source-marker/v1", "source_repository": identity.REPOSITORY,
              "source_sha": "a" * 40, "target": identity.TARGET, "run_id": 123,
              "run_attempt": 2, "publisher_sha": "c" * 40, "nonce": "d" * 64, "catalog": {}}
    for name in identity.REQUIRED:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = ("uses: " + identity.SIGNER + "@" + "c" * 40 + "\n").encode() if name.endswith(".yml") else b"# fixture\n"
        path.write_bytes(raw)
        marker["catalog"][name] = {"source_path": name, "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
    (tmp_path / identity.MARKER).write_bytes(canonical(marker))
    env = {"SZL_GIT_SHA": "a" * 40, "SZL_READINESS_GH_TOKEN": "test-read-credential"}
    body = {"schema": "szl.runtime-source-binding/v1", "marker": marker, "hf_revision": "b" * 40,
            "scope": "FINAL_APP_SOURCE_COPY_FILES", "image_attestation": False,
            "hardware_attestation": False, "execution_authority": False}
    transport = Mock(deadline=float("inf"))
    monkeypatch.setattr(identity, "Transport", lambda *a: transport)
    fetch = Mock(side_effect=lambda *a: canonical(body))
    verifier = Mock(return_value=None)
    monkeypatch.setattr(identity, "fetch_binding", fetch)
    monkeypatch.setattr(identity, "verify_attestation", verifier)
    subject = identity.ProcessIdentity("boot-one", root=tmp_path, marker_root=tmp_path, environ=env)
    return SimpleNamespace(root=tmp_path, marker=marker, body=body, env=env, subject=subject,
                           verifier=verifier, fetch=fetch, transport=transport)


def test_recovery_snapshot_starts_without_io_and_queues_one_worker(world, lifecycle, monkeypatch):
    expected = {"state": "NOT_STARTED", "attempts_started": 0,
                "next_attempt_in_seconds": None}
    assert world.subject.snapshot()["recovery"] == expected
    world.subject.start()
    world.subject.start()
    assert len(lifecycle.workers) == 1
    expected["state"] = "QUEUED"
    forbidden = Mock(side_effect=AssertionError("snapshot started work"))
    for name in ("regular", "measure_catalog", "Transport"):
        monkeypatch.setattr(identity, name, forbidden)
    assert world.subject.snapshot()["recovery"] == expected
    assert world.subject.snapshot()["status"] == "BLOCKED"
    forbidden.assert_not_called()
    world.fetch.assert_not_called()


@pytest.mark.parametrize("failure,state", [
    (identity.EvidenceBlocked("GITHUB_READ_RATE_LIMITED", retry_after=4000), "EXHAUSTED"),
    (identity.EvidenceBlocked("GITHUB_READ_ACCESS_DENIED"), "TERMINAL"),
])
def test_recovery_snapshot_explains_why_no_retry_was_scheduled(world, lifecycle, failure, state):
    world.fetch.side_effect = failure
    world.subject.start()
    lifecycle.workers[0]()
    result = world.subject.snapshot()
    assert result["recovery"] == {"state": state, "attempts_started": 1,
                                  "next_attempt_in_seconds": None}
    assert result["status"] == "BLOCKED" and result["error"] == str(failure)
    assert result["execution_authority"] is False
    assert world.fetch.call_count == 1 and not lifecycle.clock.waits


def test_recovery_snapshot_counts_down_without_retry_or_rearming(world, lifecycle, monkeypatch):
    world.fetch.side_effect = [
        identity.EvidenceBlocked("GITHUB_READ_RATE_LIMITED", retry_after=600),
        canonical(world.body),
    ]

    def wait(delay):
        assert delay == 600
        assert world.subject.snapshot()["recovery"] == {
            "state": "WAITING", "attempts_started": 1, "next_attempt_in_seconds": 600}
        lifecycle.clock.now += 1.1
        world.subject.start()
        for _ in range(3):
            result = world.subject.snapshot()
            assert result["recovery"]["next_attempt_in_seconds"] == 599
            assert result["status"] == "BLOCKED" and result["execution_authority"] is False
        assert world.fetch.call_count == 1 and len(lifecycle.workers) == 1
        lifecycle.clock.now = 600
        return False

    monkeypatch.setattr(world.subject._stop, "wait", wait)
    world.subject.start()
    lifecycle.workers[0]()
    assert world.subject.snapshot()["recovery"] == {
        "state": "VERIFIED", "attempts_started": 2, "next_attempt_in_seconds": None}
    assert world.fetch.call_count == 2
    assert world.subject.snapshot()["execution_authority"] is False


def test_recovery_snapshot_distinguishes_attempt_cap_from_active_wait(world, lifecycle, monkeypatch):
    monkeypatch.setattr(identity, "MAX_RECOVERY_ATTEMPTS", 2)
    world.fetch.side_effect = identity.EvidenceBlocked("GITHUB_READ_TIMEOUT")
    world.subject.start()
    lifecycle.workers[0]()
    assert world.subject.snapshot()["recovery"] == {
        "state": "EXHAUSTED", "attempts_started": 2, "next_attempt_in_seconds": None}
    assert lifecycle.clock.waits == [10]
    assert world.subject.error == "GITHUB_READ_TIMEOUT"


@pytest.mark.parametrize("invalid", ["marker", "credential", "stopped"])
def test_recovery_snapshot_captured_startup_faults_are_not_pending(world, monkeypatch, invalid):
    if invalid == "marker":
        (world.root / identity.MARKER).write_bytes(b"not JSON")
    elif invalid == "credential":
        world.env.pop("SZL_READINESS_GH_TOKEN")
    subject = identity.ProcessIdentity("boot", root=world.root, marker_root=world.root,
                                       environ=world.env)
    if invalid == "stopped":
        subject.stop()
    thread = Mock(side_effect=AssertionError("invalid startup spawned worker"))
    monkeypatch.setattr(identity.threading, "Thread", thread)
    subject.start()
    assert subject.snapshot()["recovery"] == {
        "state": "STOPPED" if invalid == "stopped" else "TERMINAL",
        "attempts_started": 0, "next_attempt_in_seconds": None}
    thread.assert_not_called()


def test_recovery_snapshot_does_not_report_queued_after_thread_start_failure(world, monkeypatch):
    thread = Mock()
    thread.start.side_effect = RuntimeError("thread start failed")
    monkeypatch.setattr(identity.threading, "Thread", lambda **kwargs: thread)
    with pytest.raises(RuntimeError, match="thread start failed"):
        world.subject.start()
    assert world.subject.snapshot()["recovery"] == {
        "state": "TERMINAL", "attempts_started": 0, "next_attempt_in_seconds": None}
    world.subject.start()
    thread.start.assert_called_once()
    world.fetch.assert_not_called()


def test_recovery_snapshot_cannot_call_a_drifted_identity_verified(world):
    world.subject.verify_once()
    assert world.subject.snapshot()["recovery"]["state"] == "VERIFIED"
    (world.root / "serve.py").write_bytes(b"# changed source\n")
    with pytest.raises(identity.EvidenceBlocked):
        world.subject.admitted()
    result = world.subject.snapshot()
    assert result["status"] == "BLOCKED" and result["recovery"]["state"] == "TERMINAL"
    assert result["recovery"]["next_attempt_in_seconds"] is None
    world.fetch.assert_called_once()
    world.verifier.assert_called_once()


def test_authenticated_binding_latches_and_environment_cannot_replace_it(world):
    observed = world.subject.verify_once()
    assert observed.source_revision == "a" * 40 and observed.hf_revision == "b" * 40
    assert observed.publication_evidence == "REPORTED" and observed.local_bytes_evidence == "MEASURED"
    world.env["SZL_GIT_SHA"] = "e" * 40
    world.body["hf_revision"] = "e" * 40
    assert world.subject.verify_once() is observed
    assert world.subject.admitted() is observed
    assert world.fetch.call_count == 1 and world.verifier.call_count == 1
    assert world.subject.snapshot()["execution_authority"] is False


@pytest.mark.parametrize("field,value", [("target", "SZLHOLDINGS/other"), ("run_attempt", 1),
    ("run_id", 124), ("source_sha", "e" * 40), ("publisher_sha", "e" * 40), ("nonce", "e" * 64)])
def test_old_or_wrong_publication_cannot_bind_this_boot(world, field, value):
    world.body["marker"] = copy.deepcopy(world.marker)
    world.body["marker"][field] = value
    with pytest.raises(identity.EvidenceBlocked, match="PUBLICATION_BINDING_MISMATCH"):
        world.subject.verify_once()
    world.verifier.assert_not_called()


def test_rejected_attestation_leaves_execution_closed(world):
    world.verifier.side_effect = identity.EvidenceBlocked("RUNTIME_ATTESTATION_REJECTED")
    with pytest.raises(identity.EvidenceBlocked, match="ATTESTATION_REJECTED"):
        world.subject.verify_once()
    with pytest.raises(identity.EvidenceBlocked, match="IMMUTABLE_PROCESS"):
        world.subject.admitted()


def test_missing_artifact_is_not_replaced_by_environment(world, monkeypatch):
    monkeypatch.setenv("SPACE_REPOSITORY_COMMIT", "b" * 40)
    world.fetch.side_effect = identity.EvidenceBlocked("RUNTIME_BINDING_ARTIFACT_UNAVAILABLE")
    with pytest.raises(identity.EvidenceBlocked, match="ARTIFACT_UNAVAILABLE"):
        world.subject.verify_once()
    assert world.subject.snapshot()["status"] == "BLOCKED"


@pytest.mark.parametrize("moment", ["before_verify", "after_verify"])
def test_tampered_local_bytes_block_and_cannot_be_repaired_into_admission(world, moment):
    path = world.root / "serve.py"
    old = path.read_bytes()
    if moment == "after_verify":
        world.subject.verify_once()
    path.write_bytes(b"# changed\n")
    with pytest.raises(identity.EvidenceBlocked, match="BYTES_MISMATCH"):
        world.subject.admitted() if moment == "after_verify" else world.subject.verify_once()
    path.write_bytes(old)
    with pytest.raises(identity.EvidenceBlocked, match="DRIFT_LATCHED"):
        world.subject.verify_once()


def test_marker_tamper_is_refused(world):
    world.subject.verify_once()
    (world.root / identity.MARKER).write_bytes(canonical({**world.marker, "nonce": "f" * 64}))
    with pytest.raises(identity.EvidenceBlocked, match="MARKER_CHANGED"):
        world.subject.admitted()


@pytest.mark.parametrize("path", ["../escape", "/etc/passwd", "nested/../../x", "C:/secrets", "x\\y", "./serve.py"])
def test_catalog_cannot_escape_root(world, path):
    with pytest.raises(identity.EvidenceBlocked, match="PATH"):
        identity.regular(world.root, path, 100)


def test_symlinked_parent_is_refused(world):
    link = world.root / "link"
    try:
        link.symlink_to(world.root, target_is_directory=True)
    except OSError:
        pytest.skip("host cannot create symlinks")
    with pytest.raises(identity.EvidenceBlocked, match="SYMLINK"):
        identity.regular(world.root, "link/serve.py", 100)


def test_wrong_publisher_pin_cannot_start(world):
    world.marker["publisher_sha"] = "f" * 40
    (world.root / identity.MARKER).write_bytes(canonical(world.marker))
    subject = identity.ProcessIdentity("boot", root=world.root, marker_root=world.root, environ=world.env)
    assert subject.error == "RUNTIME_PUBLISHER_PIN_MISMATCH"


def test_verifier_enforces_source_and_signer_certificate_policy(tmp_path, monkeypatch):
    # Actual subprocess boundary; no synthetic JSON return value is trusted.
    observed = []
    def popen(command, **kwargs):
        observed.append((command, kwargs))
        assert Path(command[3]).read_bytes() == b"subject bytes"
        kwargs["stdout"].write(json.dumps([{"verificationResult": {"signature": {"certificate": {
            "runInvocationURI": "https://github.com/szl-holdings/a11oy/actions/runs/123/attempts/2"
        }}}}]).encode())
        return SimpleNamespace(poll=lambda: 0)
    monkeypatch.setattr(identity.subprocess, "Popen", popen)
    marker = {"publisher_sha": "c" * 40, "source_sha": "a" * 40, "run_id": 123, "run_attempt": 2}
    identity.verify_attestation(b"subject bytes", marker, "read-token")
    command, kwargs = observed[0]
    for flag, value in [("--signer-workflow", identity.SIGNER), ("--signer-digest", "c" * 40),
                        ("--source-digest", "a" * 40), ("--source-ref", "refs/heads/main"),
                        ("--repo", identity.REPOSITORY), ("--hostname", "github.com"),
                        ("--cert-oidc-issuer", "https://token.actions.githubusercontent.com")]:
        assert command[command.index(flag) + 1] == value
    assert "--deny-self-hosted-runners" in command
    assert identity.VERIFIER_TIMEOUT == 45 and "HF_TOKEN" not in kwargs["env"]
    assert kwargs["stdin"] == identity.subprocess.DEVNULL
    assert kwargs["stderr"] == identity.subprocess.DEVNULL
    for field in ("run_id", "run_attempt"):
        with pytest.raises(identity.EvidenceBlocked, match="INVOCATION_MISMATCH"):
            identity.verify_attestation(b"subject bytes", {**marker, field: 999}, "read-token")
    monkeypatch.setattr(identity.subprocess, "Popen", lambda *a, **k: SimpleNamespace(poll=lambda: 1))
    with pytest.raises(identity.EvidenceBlocked, match="ATTESTATION_REJECTED"):
        identity.verify_attestation(b"subject bytes", marker, "read-token")


@pytest.mark.parametrize("field,value", [("run_attempt", 1), ("head_sha", "f" * 40),
    ("path", ".github/workflows/untrusted.yml"), ("event", "pull_request"), ("head_branch", "feature")])
def test_fetch_rejects_wrong_run_attempt_workflow_or_source(world, field, value):
    run = {"id": 123, "run_attempt": 2, "head_sha": "a" * 40, "head_branch": "main",
           "path": identity.WORKFLOW, "event": "push", "repository": {"id": identity.REPOSITORY_ID},
           "head_repository": {"id": identity.REPOSITORY_ID}}
    run[field] = value
    transport = Mock()
    transport.json.return_value = run
    with pytest.raises(identity.EvidenceBlocked, match="PUBLISHER_RUN_MISMATCH"):
        FETCH_BINDING(transport, world.marker)
    transport.archive.assert_not_called()


def test_fetch_rejects_foreign_repository_and_duplicate_artifact(world):
    run = {"id": 123, "run_attempt": 2, "head_sha": "a" * 40, "head_branch": "main",
           "path": identity.WORKFLOW, "event": "push", "repository": {"id": identity.REPOSITORY_ID},
           "head_repository": {"id": 1}}
    transport = Mock()
    transport.json.return_value = run
    with pytest.raises(identity.EvidenceBlocked, match="RUN_MISMATCH"):
        FETCH_BINDING(transport, world.marker)
    run["head_repository"]["id"] = identity.REPOSITORY_ID
    item = {"id": 7, "name": "hf-runtime-identity-123-2"}
    transport.json.side_effect = [run, {"artifacts": [item, item], "total_count": 2}]
    with pytest.raises(identity.EvidenceBlocked, match="ARTIFACT_AMBIGUOUS"):
        FETCH_BINDING(transport, world.marker)


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "workflow_run"])
def test_fetch_binds_exact_attempt_artifact_and_validates_zip(world, event):
    import io
    import zipfile
    if event == "workflow_run":
        from szl_readiness_artifact import COMPLETION_PUBLISHER
        world.marker["publisher_sha"] = COMPLETION_PUBLISHER
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as writer:
        writer.writestr("hf-runtime-binding.json", canonical(world.body))
    archive = buffer.getvalue()
    run = {"id": 123, "run_attempt": 2, "head_sha": "a" * 40, "head_branch": "main",
           "path": identity.WORKFLOW, "event": "push", "repository": {"id": identity.REPOSITORY_ID},
           "head_repository": {"id": identity.REPOSITORY_ID}}
    meta = {"id": 7, "expired": False, "name": "hf-runtime-identity-123-2",
            "digest": "sha256:" + hashlib.sha256(archive).hexdigest(), "size_in_bytes": len(archive),
            "workflow_run": {"id": 123, "head_sha": "a" * 40, "head_branch": "main",
                             "repository_id": identity.REPOSITORY_ID, "head_repository_id": identity.REPOSITORY_ID}}
    transport = Mock()
    run["event"] = event
    prefix = [run]
    if event == "workflow_run":
        from szl_readiness_artifact import ADMISSION_JOB, SOURCE_ADMISSION
        run.update(workflow_id=288177871, status="in_progress", conclusion=None)
        run["referenced_workflows"] = [{"path": identity.SIGNER + "@" + COMPLETION_PUBLISHER,
                                       "sha": COMPLETION_PUBLISHER}]
        job = dict(id=10, name=ADMISSION_JOB, run_id=123, run_attempt=2,
                   head_sha=run["head_sha"], head_branch="main",
                   status="completed", conclusion="success")
        source = dict(job, id=9, name=SOURCE_ADMISSION)
        prefix.append({"total_count": 2, "jobs": [source, job]})
    transport.json.side_effect = prefix + [{"artifacts": [meta], "total_count": 1}, meta]
    transport.archive.return_value = archive
    assert FETCH_BINDING(transport, world.marker) == canonical(world.body)
    transport.archive.assert_called_once_with(7)
    transport.json.side_effect = prefix + [{"artifacts": [meta], "total_count": 1}, {**meta, "expired": True}]
    with pytest.raises(identity.EvidenceBlocked, match="METADATA_MISMATCH"):
        FETCH_BINDING(transport, world.marker)
    for name in ["hf-runtime-identity-123-1", "other"]:
        transport.json.side_effect = prefix + [{"artifacts": [{**meta, "name": name}], "total_count": 1}]
        with pytest.raises(identity.EvidenceBlocked, match="ARTIFACT_UNAVAILABLE"):
            FETCH_BINDING(transport, world.marker)


def test_duplicate_json_selector_and_oversized_file_are_refused(world):
    with pytest.raises(identity.EvidenceBlocked, match="DUPLICATE"):
        identity.marker_document(b'{"schema":"x","schema":"y"}')
    (world.root / "serve.py").write_bytes(b"x" * 100)
    with pytest.raises(identity.EvidenceBlocked, match="TOO_LARGE"):
        identity.measure_catalog(world.root, world.marker)


class Clock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def __call__(self):
        return self.now

    def wait(self, delay):
        self.waits.append(delay)
        self.now += delay
        return False


class VerifierProcess:
    def __init__(self, *, stubborn=False, unkillable=False):
        self.returncode = None
        self.stubborn, self.unkillable = stubborn, unkillable
        self.actions = []

    def poll(self):
        return self.returncode

    def terminate(self):
        self.actions.append("terminate")
        if not self.stubborn:
            self.returncode = -15

    def kill(self):
        self.actions.append("kill")
        if not self.unkillable:
            self.returncode = -9

    def wait(self, timeout):
        self.actions.append(("wait", timeout))
        if self.returncode is None:
            raise identity.subprocess.TimeoutExpired("gh", timeout)
        return self.returncode


@pytest.mark.parametrize("boundary", ["stop", "attempt", "recovery"])
def test_actual_verifier_boundary_cancels_and_reaps_child(monkeypatch, boundary):
    clock = Clock()
    stop = threading.Event()
    process = VerifierProcess(stubborn=True)
    monkeypatch.setattr(identity.time, "monotonic", clock)
    monkeypatch.setattr(identity.subprocess, "Popen", lambda *a, **k: process)
    def wait(delay):
        clock.wait(delay)
        if boundary == "stop":
            stop.set()
        return stop.is_set()
    monkeypatch.setattr(stop, "wait", wait)
    deadline = 3 if boundary == "recovery" else 100
    code = {"stop": "IDENTITY_STOPPED", "attempt": "VERIFIER_UNAVAILABLE",
            "recovery": "RECOVERY_EXHAUSTED"}[boundary]
    with pytest.raises(identity.EvidenceBlocked, match=code):
        identity.verify_attestation(b"subject", {"publisher_sha": "c" * 40, "source_sha": "a" * 40,
            "run_id": 123, "run_attempt": 2}, "read-token", stop=stop, deadline=deadline)
    assert process.actions == ["terminate", ("wait", 1), "kill", ("wait", 1)]
    assert clock.now <= min(deadline, 45)
    if boundary == "stop":
        assert clock.now == identity.VERIFIER_POLL


def test_verifier_cleanup_failure_is_terminal_and_bounded(monkeypatch):
    clock = Clock()
    stop = threading.Event()
    process = VerifierProcess(stubborn=True, unkillable=True)
    monkeypatch.setattr(identity.time, "monotonic", clock)
    monkeypatch.setattr(stop, "wait", lambda delay: stop.set())
    monkeypatch.setattr(identity.subprocess, "Popen", lambda *a, **k: process)
    with pytest.raises(identity.EvidenceBlocked, match="CLEANUP_INCOMPLETE"):
        identity.verify_attestation(b"subject", {"publisher_sha": "c" * 40, "source_sha": "a" * 40,
            "run_id": 123, "run_attempt": 2}, "read-token", stop=stop)
    assert process.actions == ["terminate", ("wait", 1), "kill", ("wait", 1)]
    assert "RUNTIME_VERIFIER_CLEANUP_INCOMPLETE" not in identity.RECOVERABLE_ERRORS


@pytest.mark.parametrize("moment", ["spawn", "parse"])
def test_verifier_success_returning_after_its_own_deadline_is_refused(monkeypatch, moment):
    clock = Clock()
    monkeypatch.setattr(identity.time, "monotonic", clock)
    def popen(*args, **kwargs):
        kwargs["stdout"].write(json.dumps([{"verificationResult": {"signature": {"certificate": {
            "runInvocationURI": "https://github.com/szl-holdings/a11oy/actions/runs/123/attempts/2"
        }}}}]).encode())
        if moment == "spawn":
            clock.now = 45
        return SimpleNamespace(poll=lambda: 0)
    monkeypatch.setattr(identity.subprocess, "Popen", popen)
    strict = identity.strict
    def parse(data, bound):
        result = strict(data, bound)
        clock.now = 45
        return result
    if moment == "parse":
        monkeypatch.setattr(identity, "strict", parse)
    with pytest.raises(identity.EvidenceBlocked, match="VERIFIER_UNAVAILABLE"):
        identity.verify_attestation(b"subject", {"publisher_sha": "c" * 40, "source_sha": "a" * 40,
            "run_id": 123, "run_attempt": 2}, "read-token")


def test_verifier_output_overflow_kills_child_without_parsing(monkeypatch):
    process = VerifierProcess()
    def popen(*args, **kwargs):
        kwargs["stdout"].write(b"x" * (identity.MAX_VERIFIER_OUTPUT + 1))
        kwargs["stdout"].flush()
        return process
    monkeypatch.setattr(identity.subprocess, "Popen", popen)
    parser = Mock(side_effect=AssertionError("oversize output reached parser"))
    monkeypatch.setattr(identity, "strict", parser)
    with pytest.raises(identity.EvidenceBlocked, match="OUTPUT_TOO_LARGE"):
        identity.verify_attestation(b"subject", {"publisher_sha": "c" * 40, "source_sha": "a" * 40,
            "run_id": 123, "run_attempt": 2}, "read-token")
    assert process.actions == ["terminate", ("wait", 1)]
    parser.assert_not_called()


def test_stopped_verifier_cannot_spawn_a_child(monkeypatch):
    stop = threading.Event()
    stop.set()
    spawn = Mock(side_effect=AssertionError("spawn after stop"))
    monkeypatch.setattr(identity.subprocess, "Popen", spawn)
    with pytest.raises(identity.EvidenceBlocked, match="IDENTITY_STOPPED"):
        identity.verify_attestation(b"subject", {}, "read-token", stop=stop)
    spawn.assert_not_called()


@pytest.fixture
def lifecycle(world, monkeypatch):
    clock = Clock()
    workers = []
    def thread(**kwargs):
        workers.append(kwargs["target"])
        return Mock()
    monkeypatch.setattr(identity.threading, "Thread", thread)
    monkeypatch.setattr(identity.time, "monotonic", clock)
    monkeypatch.setattr(world.subject._stop, "wait", clock.wait)
    return SimpleNamespace(clock=clock, workers=workers)


@pytest.mark.parametrize("pending", ["RUNTIME_BINDING_ARTIFACT_UNAVAILABLE", "RUNTIME_ATTESTATION_REJECTED"])
def test_late_publication_recovers_the_same_boot_without_rearming(world, lifecycle, pending):
    target = world.fetch if pending.endswith("ARTIFACT_UNAVAILABLE") else world.verifier
    def unavailable_until_published(*args, **kwargs):
        if lifecycle.clock.now < 600:
            assert world.subject.snapshot()["status"] == "BLOCKED"
            raise identity.EvidenceBlocked(pending)
        return canonical(world.body) if target is world.fetch else None
    target.side_effect = unavailable_until_published
    world.subject.start()
    world.subject.start()
    assert len(lifecycle.workers) == 1
    world.env.update(SZL_GIT_SHA="e" * 40, SZL_READINESS_GH_TOKEN="changed-credential")
    lifecycle.workers[0]()
    admitted = world.subject.admitted()
    assert admitted.runtime_boot_id == "boot-one"
    assert admitted.source_revision == "a" * 40 and admitted.hf_revision == "b" * 40
    assert admitted.marker_sha256 == hashlib.sha256(canonical(world.marker)).hexdigest()
    assert world.verifier.call_args.args[2] == "test-read-credential"
    assert world.subject.snapshot()["execution_authority"] is False
    count = world.fetch.call_count
    world.subject.snapshot()
    world.subject.admitted()
    world.subject.start()
    assert world.fetch.call_count == count and len(lifecycle.workers) == 1


def test_unresolved_attestation_never_admits_and_cannot_extend_window(world, lifecycle):
    world.verifier.side_effect = identity.EvidenceBlocked("RUNTIME_ATTESTATION_REJECTED")
    world.subject.start()
    deadline = world.subject._deadline
    lifecycle.workers[0]()
    assert world.fetch.call_count == world.verifier.call_count <= identity.MAX_RECOVERY_ATTEMPTS
    assert lifecycle.clock.waits[:5] == [10, 20, 40, 80, 120]
    assert max(lifecycle.clock.waits) == 120
    assert lifecycle.clock.now < deadline
    assert lifecycle.clock.now + lifecycle.clock.waits[-1] >= deadline
    assert world.subject.snapshot()["status"] == "BLOCKED"
    with pytest.raises(identity.EvidenceBlocked, match="IMMUTABLE_PROCESS"):
        world.subject.admitted()
    world.verifier.side_effect = None
    lifecycle.clock.now = deadline + 1
    world.subject.start()
    assert len(lifecycle.workers) == 1 and world.subject._deadline == deadline


@pytest.mark.parametrize("code", [
    "RUNTIME_PUBLICATION_BINDING_MISMATCH", "RUNTIME_PUBLISHER_RUN_MISMATCH",
    "RUNTIME_BINDING_ARTIFACT_AMBIGUOUS", "ARTIFACT_ARCHIVE_MISMATCH",
    "ARTIFACT_METADATA_MISMATCH", "RUNTIME_ATTESTATION_INVOCATION_MISMATCH",
    "RUNTIME_VERIFIER_OUTPUT_INVALID", "GITHUB_READ_AUTHENTICATION_FAILED",
    "GITHUB_READ_ACCESS_DENIED", "UNRECOGNIZED_FAILURE",
])
def test_identity_structure_policy_and_unknown_failures_are_terminal(world, lifecycle, code):
    world.fetch.side_effect = identity.EvidenceBlocked(code)
    world.subject.start()
    lifecycle.workers[0]()
    assert world.fetch.call_count == 1 and not lifecycle.clock.waits
    assert world.subject.error == code and world.subject.snapshot()["status"] == "BLOCKED"
    world.subject.start()
    assert len(lifecycle.workers) == 1


def test_error_changes_do_not_reset_deadline_or_attempt_cap(world, lifecycle, monkeypatch):
    monkeypatch.setattr(identity, "RECOVERY_WINDOW", 100000)
    failures = iter(["GITHUB_READ_RATE_LIMITED", "RUNTIME_BINDING_ARTIFACT_UNAVAILABLE",
                     "ARTIFACT_DOWNLOAD_TIMEOUT", "RUNTIME_ATTESTATION_REJECTED"] * 10)
    world.fetch.side_effect = lambda *a: (_ for _ in ()).throw(identity.EvidenceBlocked(next(failures)))
    world.subject.start()
    lifecycle.workers[0]()
    assert world.fetch.call_count == identity.MAX_RECOVERY_ATTEMPTS == 40
    assert len(lifecycle.clock.waits) == 39
    assert world.subject._deadline == 100000
    assert world.subject.snapshot()["status"] == "BLOCKED"


@pytest.mark.parametrize("retry_after", [4000, float("inf"), float("nan"), -1, True, "10"])
def test_invalid_or_unaffordable_retry_after_cannot_create_unbounded_work(world, lifecycle, retry_after):
    failure = identity.EvidenceBlocked("GITHUB_READ_RATE_LIMITED")
    failure.retry_after = retry_after
    world.fetch.side_effect = failure
    world.subject.start()
    lifecycle.workers[0]()
    assert world.fetch.call_count == 1 and not lifecycle.clock.waits
    assert world.subject.snapshot()["status"] == "BLOCKED"


@pytest.mark.parametrize("code", ["GITHUB_READ_RATE_LIMITED", "ARTIFACT_DOWNLOAD_RATE_LIMITED"])
def test_full_hour_reset_leaves_room_for_one_verified_binding(world, lifecycle, code):
    world.fetch.side_effect = [identity.EvidenceBlocked(code, retry_after=3600), canonical(world.body)]
    world.subject.start()
    lifecycle.workers[0]()
    assert lifecycle.clock.waits == [3600]
    assert world.subject._deadline == 3900
    assert world.subject.admitted().runtime_boot_id == "boot-one"
    world.verifier.assert_called_once()
    assert world.subject.snapshot()["execution_authority"] is False


@pytest.mark.parametrize("code", [
    "GITHUB_READ_RATE_LIMITED", "ARTIFACT_DOWNLOAD_RATE_LIMITED",
    "GITHUB_READ_UPSTREAM_UNAVAILABLE", "ARTIFACT_DOWNLOAD_UPSTREAM_UNAVAILABLE",
])
def test_competing_caller_during_provider_hold_cannot_fetch(world, lifecycle, code):
    world.fetch.side_effect = [identity.EvidenceBlocked(code, retry_after=120),
                               canonical(world.body)]
    with pytest.raises(identity.EvidenceBlocked, match=code):
        world.subject.verify_once()
    lifecycle.clock.now = 29
    for _ in range(3):
        assert world.subject.snapshot()["status"] == "BLOCKED"
        with pytest.raises(identity.EvidenceBlocked, match=code) as caught:
            world.subject.verify_once()
        assert caught.value.retry_after == 91
    assert world.fetch.call_count == 1 and not world.verifier.called
    lifecycle.clock.now = 120
    assert world.subject.verify_once().runtime_boot_id == "boot-one"
    assert world.fetch.call_count == 2


def test_http_503_holds_other_callers_until_retry_after(world, lifecycle, monkeypatch):
    import httpx
    from szl_readiness_artifact import Transport

    requests = []

    def respond(request):
        requests.append(request.method)
        if len(requests) == 1:
            return httpx.Response(503, headers={"Retry-After": "300"})
        return httpx.Response(200, json=world.body)

    def transport(token, stop):
        return Transport(token, stop, clock=lifecycle.clock,
                         client=httpx.Client(transport=httpx.MockTransport(respond)))

    monkeypatch.setattr(identity, "Transport", transport)
    world.fetch.side_effect = lambda transport, marker: canonical(transport.json("/fixture"))
    world.subject.start()

    def wait(delay):
        assert delay == 300
        lifecycle.clock.now = 299
        with pytest.raises(identity.EvidenceBlocked, match="GITHUB_READ_UPSTREAM_UNAVAILABLE") as held:
            world.subject.verify_once()
        assert held.value.retry_after == 1
        assert requests == ["GET"] and not world.verifier.called
        lifecycle.clock.now = 300
        return False

    monkeypatch.setattr(world.subject._stop, "wait", wait)
    lifecycle.workers[0]()
    assert requests == ["GET", "GET"]
    assert world.subject.admitted().runtime_boot_id == "boot-one"
    assert world.subject._deadline == 3600
    assert world.subject.snapshot()["execution_authority"] is False


@pytest.mark.parametrize("code", ["GITHUB_READ_RATE_LIMITED", "ARTIFACT_DOWNLOAD_RATE_LIMITED"])
def test_reset_just_before_cutoff_can_finish_verification(world, lifecycle, code):
    world.fetch.side_effect = [identity.EvidenceBlocked(code, retry_after=3599), canonical(world.body)]

    def verify(*args, **kwargs):
        assert kwargs["deadline"] == 3900
        lifecycle.clock.now += 2

    world.verifier.side_effect = verify
    world.subject.start()
    lifecycle.workers[0]()
    assert lifecycle.clock.waits == [3599]
    assert lifecycle.clock.now == 3601
    assert world.fetch.call_count == 2
    world.verifier.assert_called_once()
    assert world.subject.admitted().runtime_boot_id == "boot-one"
    assert world.subject.snapshot()["execution_authority"] is False


@pytest.mark.parametrize("code,remaining,extended", [
    ("GITHUB_READ_RATE_LIMITED", 75, True),
    ("GITHUB_READ_RATE_LIMITED", 76, False),
    ("GITHUB_READ_UPSTREAM_UNAVAILABLE", 1, False),
    ("ARTIFACT_DOWNLOAD_UPSTREAM_UNAVAILABLE", 1, False),
])
def test_only_a_rate_reset_short_on_verification_time_uses_grace(
        world, lifecycle, code, remaining, extended):
    delay = identity.RECOVERY_WINDOW - remaining
    world.fetch.side_effect = [identity.EvidenceBlocked(code, retry_after=delay), canonical(world.body)]
    world.subject.start()
    lifecycle.workers[0]()
    assert lifecycle.clock.waits == [delay]
    assert world.subject._deadline == (3900 if extended else 3600)
    assert world.subject.admitted().runtime_boot_id == "boot-one"


def test_rate_reset_cannot_admit_a_late_verification(world, lifecycle):
    world.fetch.side_effect = [identity.EvidenceBlocked("GITHUB_READ_RATE_LIMITED", retry_after=3599),
                               canonical(world.body)]

    def verify(*args, **kwargs):
        lifecycle.clock.now = 3900

    world.verifier.side_effect = verify
    world.subject.start()
    lifecycle.workers[0]()
    assert lifecycle.clock.waits == [3599]
    world.verifier.assert_called_once()
    assert world.subject._deadline == 3900
    assert world.subject.snapshot()["status"] == "BLOCKED"


def test_reset_grace_is_fixed_and_cannot_roll_forward(world, lifecycle):
    world.fetch.side_effect = [identity.EvidenceBlocked("GITHUB_READ_RATE_LIMITED", retry_after=3600),
                               identity.EvidenceBlocked("ARTIFACT_DOWNLOAD_RATE_LIMITED", retry_after=300)]
    world.subject.start()
    lifecycle.workers[0]()
    world.subject.start()
    assert len(lifecycle.workers) == 1
    assert lifecycle.clock.waits == [3600]
    assert world.subject._deadline == 3900 and not world.verifier.called
    assert world.subject.snapshot()["status"] == "BLOCKED"


@pytest.mark.parametrize("code,delay", [
    ("GITHUB_READ_UPSTREAM_UNAVAILABLE", 3600),
    ("ARTIFACT_DOWNLOAD_UPSTREAM_UNAVAILABLE", 3600),
    ("ARTIFACT_DOWNLOAD_RATE_LIMITED", 3900),
    ("GITHUB_READ_ACCESS_DENIED", 3600),
])
def test_other_failures_and_out_of_budget_reset_cannot_unlock_grace(world, lifecycle, code, delay):
    world.fetch.side_effect = identity.EvidenceBlocked(code, retry_after=delay)
    world.subject.start()
    lifecycle.workers[0]()
    assert world.subject._deadline == 3600 and not lifecycle.clock.waits
    assert world.fetch.call_count == 1 and not world.verifier.called
    assert world.subject.snapshot()["status"] == "BLOCKED"


def test_finite_retry_after_is_not_shortened(world, lifecycle):
    failure = identity.EvidenceBlocked("GITHUB_READ_RATE_LIMITED")
    failure.retry_after = 600
    world.fetch.side_effect = [failure, canonical(world.body)]
    world.subject.start()
    lifecycle.workers[0]()
    assert lifecycle.clock.waits == [600]
    assert world.subject.admitted().runtime_boot_id == "boot-one"


@pytest.mark.parametrize("retry_after,expected_attempts", [(600, 2), (3600, 2), (4000, 1)])
def test_real_http_retry_delay_reaches_startup_worker(world, lifecycle, monkeypatch, retry_after, expected_attempts):
    import httpx
    from szl_readiness_artifact import Transport
    seen = []
    transports = []
    def respond(request):
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(429, headers={"retry-after": str(retry_after)}, content=b"private body")
        return httpx.Response(200, json=world.body)
    def transport(token, stop):
        value = Transport(token, stop, clock=lifecycle.clock,
            client=httpx.Client(transport=httpx.MockTransport(respond)))
        transports.append(value)
        return value
    monkeypatch.setattr(identity, "Transport", transport)
    # Exercise the actual GET/error adapter; exact run/archive identity is
    # independently exercised by the existing fetch_binding fixtures above.
    world.fetch.side_effect = lambda transport, marker: canonical(transport.json("/fixture"))
    world.subject.start()
    lifecycle.workers[0]()
    assert len(seen) == expected_attempts
    assert all(request.method == "GET" for request in seen)
    assert all(value.client.is_closed for value in transports)
    if expected_attempts == 2:
        assert lifecycle.clock.waits == [retry_after]
        assert world.subject.admitted().runtime_boot_id == "boot-one"
    else:
        assert not lifecycle.clock.waits
        assert world.subject.snapshot()["status"] == "BLOCKED"


@pytest.mark.parametrize("moment", ["fetch", "verifier", "measurement"])
@pytest.mark.parametrize("boundary", ["stop", "deadline"])
def test_late_success_cannot_latch_after_cancellation_or_deadline(world, lifecycle, monkeypatch, moment, boundary):
    def close():
        if boundary == "stop":
            world.subject.stop()
        else:
            lifecycle.clock.now = world.subject._deadline
    if moment == "fetch":
        def fetch(*a):
            close()
            return canonical(world.body)
        world.fetch.side_effect = fetch
    elif moment == "verifier":
        world.verifier.side_effect = lambda *a, **k: close()
    else:
        measure = identity.measure_catalog
        def measure_then_close(*a):
            measure(*a)
            close()
        monkeypatch.setattr(identity, "measure_catalog", measure_then_close)
    world.subject.start()
    lifecycle.workers[0]()
    assert world.subject.snapshot()["status"] == "BLOCKED"
    assert world.subject.error == ("RUNTIME_IDENTITY_STOPPED" if boundary == "stop"
                                    else "RUNTIME_IDENTITY_RECOVERY_EXHAUSTED")
    assert not lifecycle.clock.waits
    with pytest.raises(identity.EvidenceBlocked, match="IMMUTABLE_PROCESS"):
        world.subject.admitted()


def test_transport_and_verifier_share_the_fixed_remaining_budget(world, lifecycle):
    world.subject.start()
    lifecycle.clock.now = world.subject._deadline - 1
    world.subject.verify_once()
    assert world.transport.deadline == world.subject._deadline
    assert world.verifier.call_args.kwargs == {"stop": world.subject._stop,
                                               "deadline": world.subject._deadline}


def test_late_verifier_return_is_blocked_even_if_deadline_passes_during_call(world, lifecycle):
    def delayed_verification(*args, **kwargs):
        lifecycle.clock.now = 3601
    world.verifier.side_effect = delayed_verification
    world.subject.start()
    lifecycle.workers[0]()
    assert world.subject.snapshot()["status"] == "BLOCKED"
    with pytest.raises(identity.EvidenceBlocked, match="IMMUTABLE_PROCESS"):
        world.subject.admitted()


def test_stop_interrupts_backoff_and_prevents_restart(world, lifecycle, monkeypatch):
    world.fetch.side_effect = identity.EvidenceBlocked("GITHUB_READ_UPSTREAM_UNAVAILABLE")
    def wait(delay):
        world.subject.stop()
        return True
    monkeypatch.setattr(world.subject._stop, "wait", wait)
    world.subject.start()
    lifecycle.workers[0]()
    world.subject.start()
    assert world.fetch.call_count == 1 and len(lifecycle.workers) == 1
    assert world.subject._stop.is_set() and world.subject.snapshot()["status"] == "BLOCKED"


@pytest.mark.parametrize("invalid", ["marker", "credential", "stopped"])
def test_invalid_startup_inputs_cannot_be_repaired_into_a_worker(world, lifecycle, invalid):
    if invalid == "marker":
        (world.root / identity.MARKER).write_bytes(b"not JSON")
    elif invalid == "credential":
        world.env.pop("SZL_READINESS_GH_TOKEN")
    subject = identity.ProcessIdentity("boot", root=world.root, marker_root=world.root, environ=world.env)
    if invalid == "stopped":
        subject.stop()
    (world.root / identity.MARKER).write_bytes(canonical(world.marker))
    world.env["SZL_READINESS_GH_TOKEN"] = "later-credential"
    subject.start()
    subject.start()
    assert not lifecycle.workers and subject.snapshot()["status"] == "BLOCKED"
    world.fetch.assert_not_called()


def test_concurrent_start_creates_one_worker(world, monkeypatch):
    original_thread = threading.Thread
    barrier = threading.Barrier(9)
    workers = []
    def thread(**kwargs):
        workers.append(kwargs["target"])
        return Mock()
    monkeypatch.setattr(identity.threading, "Thread", thread)
    def start():
        barrier.wait(timeout=2)
        world.subject.start()
    callers = [original_thread(target=start) for _ in range(8)]
    for caller in callers:
        caller.start()
    barrier.wait(timeout=2)
    for caller in callers:
        caller.join(timeout=2)
        assert not caller.is_alive()
    assert len(workers) == 1


def test_stop_serializes_with_inflight_verifier_and_prevents_duplicate_io(world):
    entered = threading.Event()
    release = threading.Event()
    failures = []
    def verify(*a, **k):
        entered.set()
        assert release.wait(timeout=2)
    world.verifier.side_effect = verify
    def attempt():
        try:
            world.subject.verify_once()
        except identity.EvidenceBlocked as exc:
            failures.append(str(exc))
    first, second = threading.Thread(target=attempt), threading.Thread(target=attempt)
    first.start()
    assert entered.wait(timeout=2)
    second.start()
    world.subject.stop()
    release.set()
    for thread in (first, second):
        thread.join(timeout=2)
        assert not thread.is_alive()
    assert failures == ["RUNTIME_IDENTITY_STOPPED"] * 2
    assert world.fetch.call_count == world.verifier.call_count == 1
    assert world.subject.snapshot()["status"] == "BLOCKED"


def test_opened_file_is_bounded_even_if_it_grows_after_path_check(world, monkeypatch):
    original = identity.os.open
    path = world.root / "serve.py"
    def racing_open(name, *args, **kwargs):
        if str(name) in ("serve.py", str(path)):
            path.write_bytes(b"x" * 100)
        return original(name, *args, **kwargs)
    monkeypatch.setattr(identity.os, "open", racing_open)
    with pytest.raises(identity.EvidenceBlocked, match="TOO_LARGE"):
        identity.regular(world.root, "serve.py", 10)


def test_completion_rejects_marker_pin_before_artifact_read(world):
    from szl_readiness_artifact import COMPLETION_PUBLISHER
    run = dict(id=123, run_attempt=2, head_sha="a" * 40, head_branch="main",
               path=identity.WORKFLOW, event="workflow_run", workflow_id=288177871,
               status="in_progress", conclusion=None, repository={"id": identity.REPOSITORY_ID},
               head_repository={"id": identity.REPOSITORY_ID},
               referenced_workflows=[{"path": identity.SIGNER + "@" + COMPLETION_PUBLISHER,
                                      "sha": COMPLETION_PUBLISHER}])
    transport = Mock()
    transport.json.return_value = run
    with pytest.raises(identity.EvidenceBlocked, match="PUBLISHER_PIN_MISMATCH"):
        FETCH_BINDING(transport, world.marker)
    transport.json.assert_called_once_with("/actions/runs/123/attempts/2")


# These names are the pinned canonical/reusable workflow contract, independent
# of the implementation's additional source-only admission tuple.
COMPLETED_SOURCE_JOBS = (
    "Admit the queued source before provider mutation",
    "Classify the canonical runtime and converge configuration before deploy",
    "Deploy, source-bind, and attest exact surface / "
    "Admit only canonical A11oy or read-only source witness",
    "Deploy, source-bind, and attest exact surface / "
    "Deploy derived COPY set, bind source, and attest live state",
    "Deploy, source-bind, and attest exact surface / Attest the exact published source binding",
    "Deploy, source-bind, and attest exact surface / "
    "Verify exact runtime commit and source after attestation",
    "Verify or converge deployed runtime configuration",
)
COMPLETED_PIN_JOB = "Refresh execution pins from the attested deployed runtime"


@pytest.fixture
def completed_pin_failure(world, monkeypatch):
    import io
    import zipfile
    from szl_readiness_artifact import COMPLETION_PUBLISHER

    world.marker["publisher_sha"] = COMPLETION_PUBLISHER
    name = ".github/scripts/hf-sync.yml"
    raw = ("uses: " + identity.SIGNER + "@" + COMPLETION_PUBLISHER + "\n").encode()
    (world.root / name).write_bytes(raw)
    world.marker["catalog"][name].update(sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
    (world.root / identity.MARKER).write_bytes(canonical(world.marker))
    subject = identity.ProcessIdentity("boot-one", root=world.root, marker_root=world.root,
                                       environ=world.env)
    world.subject = subject
    run = dict(id=123, run_attempt=2, head_sha="a" * 40, head_branch="main",
               path=identity.WORKFLOW, event="workflow_run", workflow_id=288177871,
               status="completed", conclusion="failure", repository={"id": identity.REPOSITORY_ID},
               head_repository={"id": identity.REPOSITORY_ID},
               referenced_workflows=[{"path": identity.SIGNER + "@" + COMPLETION_PUBLISHER,
                                      "sha": COMPLETION_PUBLISHER}])
    common = dict(run_id=123, run_attempt=2, head_sha=run["head_sha"], head_branch="main",
                  status="completed", conclusion="success",
                  started_at="2026-12-29T03:53:00Z", completed_at="2026-12-29T03:58:05Z")
    jobs = [dict(common, id=20 + i, name=name) for i, name in enumerate(COMPLETED_SOURCE_JOBS)]
    jobs += [dict(common, id=41, name=COMPLETED_PIN_JOB, conclusion="failure",
                  started_at="2026-12-29T03:59:00Z", completed_at="2026-12-29T03:59:05Z"),
             dict(common, id=42, name="Probe and ingest exact post-deploy readiness verdict",
                  conclusion="skipped", started_at=None, completed_at=None)]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as writer:
        writer.writestr("hf-runtime-binding.json", canonical(world.body))
    archive = buffer.getvalue()
    meta = dict(id=7, expired=False, name="hf-runtime-identity-123-2",
                digest="sha256:" + hashlib.sha256(archive).hexdigest(), size_in_bytes=len(archive),
                workflow_run=dict(id=123, head_sha="a" * 40, head_branch="main",
                                  repository_id=identity.REPOSITORY_ID,
                                  head_repository_id=identity.REPOSITORY_ID))
    case = SimpleNamespace(world=world, subject=subject, run=run, jobs=jobs, meta=meta,
                           artifacts=[meta], total_count=None, archive=archive)

    def read(path):
        if path == "/actions/runs/123/attempts/2":
            return case.run
        if path == "/actions/runs/123/attempts/2/jobs?per_page=100":
            return {"jobs": case.jobs,
                    "total_count": len(case.jobs) if case.total_count is None else case.total_count}
        if path == "/actions/runs/123/artifacts?per_page=100":
            return {"artifacts": case.artifacts, "total_count": len(case.artifacts)}
        if path == "/actions/artifacts/7":
            return case.meta
        raise AssertionError("unexpected fixture path")

    world.transport.json.side_effect = read
    world.transport.archive.side_effect = lambda artifact_id: case.archive
    monkeypatch.setattr(identity, "fetch_binding", FETCH_BINDING)
    return case


def collection_failure(case):
    pin = next(job for job in case.jobs if job["name"] == COMPLETED_PIN_JOB)
    pin["conclusion"] = "success"
    passive = case.jobs.pop()
    assert passive["name"] == "Probe and ingest exact post-deploy readiness verdict"
    for index, name in enumerate((
        "Admit the unchanged runtime and freeze independent execution context",
        passive["name"],
        "Collect and verify admitted execution evidence",
    )):
        case.jobs.append(dict(pin, id=50 + index, name=name,
                              conclusion="failure" if index == 2 else "success",
                              started_at=f"2026-12-29T04:0{index}:00Z",
                              completed_at=f"2026-12-29T04:0{index}:50Z"))
    for index, name in enumerate((
        "Deploy, source-bind, and attest exact surface / Reusable publisher exact-source witness",
        "Publish and live-verify six domain-native flagship Spaces",
        "Prove exact live source, runtime, routes, and singleton state",
        "Await strict live and repository parity",
        "Re-authorize exact protected main after all publication proofs",
    )):
        case.jobs.append(dict(passive, id=60 + index, name=name))
    return case


@pytest.mark.parametrize("stage", ["pin", "collection"])
def test_completed_publication_preserves_verified_source_without_execution_authority(
        completed_pin_failure, monkeypatch, stage):
    if stage == "collection":
        collection_failure(completed_pin_failure)
    from szl_readiness_artifact import publisher_event
    case = completed_pin_failure
    invoked = []

    def verifier_process(command, **kwargs):
        invoked.append(command)
        assert Path(command[3]).read_bytes() == canonical(case.world.body)
        assert command[command.index("--source-digest") + 1] == case.run["head_sha"]
        assert command[command.index("--signer-digest") + 1] == case.world.marker["publisher_sha"]
        kwargs["stdout"].write(canonical_verification())
        return SimpleNamespace(poll=lambda: 0)

    def canonical_verification():
        return json.dumps([{"verificationResult": {"signature": {"certificate": {
            "runInvocationURI": "https://github.com/szl-holdings/a11oy/actions/runs/123/attempts/2"
        }}}}]).encode()

    monkeypatch.setattr(identity, "verify_attestation", VERIFY_ATTESTATION)
    monkeypatch.setattr(identity.subprocess, "Popen", verifier_process)
    assert publisher_event(case.run) is False  # Generic readiness still refuses this run.
    admitted = case.subject.verify_once()
    assert admitted.source_revision == "a" * 40 and admitted.hf_revision == "b" * 40
    assert len(invoked) == 1
    assert case.subject.admitted() is admitted
    snapshot = case.subject.snapshot()
    assert snapshot["status"] == "REPORTED" and snapshot["local_bytes_evidence"] == "MEASURED"
    assert snapshot["execution_authority"] is False and snapshot["recovery"]["state"] == "VERIFIED"
    case.world.transport.archive.assert_called_once_with(7)


@pytest.mark.parametrize("name", COMPLETED_SOURCE_JOBS)
@pytest.mark.parametrize("mutation", ["missing", "duplicate", "skipped", "failed", "running"])
def test_failed_completion_requires_every_successful_publication_job(completed_pin_failure, name, mutation):
    case = completed_pin_failure
    job = next(job for job in case.jobs if job["name"] == name)
    if mutation == "missing":
        case.jobs.remove(job)
    elif mutation == "duplicate":
        case.jobs.append(dict(job, id=99))
    elif mutation == "skipped":
        job["conclusion"] = "skipped"
    elif mutation == "failed":
        job["conclusion"] = "failure"
    else:
        job.update(status="in_progress", conclusion=None)
    with pytest.raises(identity.EvidenceBlocked):
        FETCH_BINDING(case.world.transport, case.world.marker)
    case.world.transport.archive.assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("id", True), ("run_id", 124), ("run_attempt", 1),
    ("head_sha", "e" * 40), ("head_branch", "feature"),
    ("completed_at", "2026-12-29T04:00:00Z"), ("started_at", None),
])
def test_failed_completion_publication_jobs_are_bound_to_the_attempt_and_precede_pins(completed_pin_failure,
                                                                                   field, value):
    case = completed_pin_failure
    case.jobs[-4][field] = value  # The exact post-attestation runtime readback job.
    with pytest.raises(identity.EvidenceBlocked):
        FETCH_BINDING(case.world.transport, case.world.marker)
    case.world.transport.archive.assert_not_called()


@pytest.mark.parametrize("mutation", ["incomplete", "duplicate_id", "second_failure", "different_failure",
                                     "missing_failure", "duplicate_pin", "cancelled_job", "pin_before_readback"])
def test_failed_completion_rejects_incomplete_or_other_failure_evidence(completed_pin_failure, mutation):
    case = completed_pin_failure
    pin = next(job for job in case.jobs if job["name"] == COMPLETED_PIN_JOB)
    if mutation == "incomplete":
        case.total_count = len(case.jobs) + 1
    elif mutation == "duplicate_id":
        case.jobs[-1]["id"] = case.jobs[0]["id"]
    elif mutation == "second_failure":
        case.jobs[-1]["conclusion"] = "failure"
    elif mutation == "different_failure":
        pin["name"] = "Unrelated failed job"
    elif mutation == "missing_failure":
        pin["conclusion"] = "success"
    elif mutation == "duplicate_pin":
        case.jobs.append(dict(pin, id=99, conclusion="success"))
    elif mutation == "cancelled_job":
        case.jobs[-1]["conclusion"] = "cancelled"
    else:
        pin["started_at"] = "2026-12-29T03:54:00Z"
    with pytest.raises(identity.EvidenceBlocked):
        FETCH_BINDING(case.world.transport, case.world.marker)
    case.world.transport.archive.assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("started_at", "invalid timestamp"), ("started_at", "2026-12-29T03:59:00"),
    ("completed_at", None), ("completed_at", "2026-12-29T03:58:59Z"),
])
def test_failed_completion_requires_valid_ordered_pin_times(completed_pin_failure, field, value):
    case = completed_pin_failure
    pin = next(job for job in case.jobs if job["name"] == COMPLETED_PIN_JOB)
    pin[field] = value
    with pytest.raises(identity.EvidenceBlocked):
        FETCH_BINDING(case.world.transport, case.world.marker)
    case.world.transport.archive.assert_not_called()


def test_later_pin_failure_evidence_does_not_rearm_a_terminal_startup(completed_pin_failure, lifecycle):
    case = completed_pin_failure
    case.run["head_branch"] = "feature"
    case.subject.start()
    lifecycle.workers[0]()
    assert case.subject.snapshot()["recovery"]["state"] == "TERMINAL"
    requests = case.world.transport.json.call_count
    case.run["head_branch"] = "main"
    case.subject.start()
    assert len(lifecycle.workers) == 1 and case.world.transport.json.call_count == requests
    assert case.subject.snapshot()["status"] == "BLOCKED"
    assert case.subject.snapshot()["execution_authority"] is False
    case.world.transport.archive.assert_not_called()
    case.world.verifier.assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("workflow_id", 1), ("run_attempt", 1), ("head_sha", "e" * 40),
    ("head_branch", "feature"), ("path", ".github/workflows/other.yml"),
    ("event", "pull_request"), ("status", "in_progress"), ("conclusion", "cancelled"),
    ("conclusion", "timed_out"), ("repository", {"id": 1}), ("head_repository", {"id": 1}),
    ("referenced_workflows", []),
])
def test_completed_failure_does_not_widen_run_or_publisher_identity(completed_pin_failure, field, value):
    case = completed_pin_failure
    case.run[field] = value
    with pytest.raises(identity.EvidenceBlocked, match="PUBLISHER_RUN_MISMATCH"):
        FETCH_BINDING(case.world.transport, case.world.marker)
    case.world.transport.archive.assert_not_called()


@pytest.mark.parametrize("mutation", ["duplicate_reference", "wrong_reference_sha", "wrong_reference_path",
                                     "wrong_marker_pin"])
def test_failed_completion_preserves_the_immutable_publisher_pin(completed_pin_failure, mutation):
    case = completed_pin_failure
    refs = case.run["referenced_workflows"]
    if mutation == "duplicate_reference":
        refs.append(dict(refs[0]))
    elif mutation == "wrong_reference_sha":
        refs[0]["sha"] = "e" * 40
    elif mutation == "wrong_reference_path":
        refs[0]["path"] = identity.SIGNER + "@main"
    else:
        case.world.marker["publisher_sha"] = "e" * 40
    with pytest.raises(identity.EvidenceBlocked, match="RUNTIME_PUBLISHER_(RUN|PIN)_MISMATCH"):
        FETCH_BINDING(case.world.transport, case.world.marker)
    case.world.transport.archive.assert_not_called()


@pytest.mark.parametrize("mutation", ["expired", "missing", "duplicate", "digest", "attestation", "local_bytes"])
@pytest.mark.parametrize("stage", ["pin", "collection"])
def test_completed_publication_still_needs_the_binding_attestation_and_local_bytes(
        completed_pin_failure, mutation, stage):
    case = completed_pin_failure
    if stage == "collection":
        collection_failure(case)
    if mutation == "expired":
        case.meta["expired"] = True
    elif mutation == "missing":
        case.artifacts.clear()
    elif mutation == "duplicate":
        case.artifacts.append(dict(case.meta, id=8))
    elif mutation == "digest":
        case.meta["digest"] = "sha256:" + "0" * 64
    elif mutation == "attestation":
        case.world.verifier.side_effect = identity.EvidenceBlocked("RUNTIME_ATTESTATION_REJECTED")
    else:
        (case.world.root / "serve.py").write_bytes(b"changed source")
    with pytest.raises(identity.EvidenceBlocked):
        case.subject.verify_once()
    assert case.subject.snapshot()["status"] == "BLOCKED"
    assert case.subject.snapshot()["execution_authority"] is False


@pytest.mark.parametrize("job_index", range(16))
@pytest.mark.parametrize("change", ["missing", "duplicate", "renamed", "wrong_result", "foreign_attempt"])
def test_collection_failure_needs_exact_completed_graph(completed_pin_failure, job_index, change):
    case = collection_failure(completed_pin_failure)
    job = case.jobs[job_index]
    if change == "missing":
        case.jobs.pop(job_index)
    elif change == "duplicate":
        case.jobs.append(dict(job, id=99))
    elif change == "renamed":
        job["name"] = "Unrelated job"
    elif change == "wrong_result":
        job["conclusion"] = "success" if job["conclusion"] == "skipped" else "skipped"
    else:
        job["run_attempt"] += 1
    with pytest.raises(identity.EvidenceBlocked):
        FETCH_BINDING(case.world.transport, case.world.marker)
    case.world.transport.archive.assert_not_called()


@pytest.mark.parametrize("job_id", [41, 50, 51, 52])
@pytest.mark.parametrize("change", ["overlap", "inverted", "missing_end"])
def test_collection_failure_requires_ordered_timestamps(completed_pin_failure, job_id, change):
    case = collection_failure(completed_pin_failure)
    job = next(item for item in case.jobs if item["id"] == job_id)
    if change == "overlap":
        job["started_at"] = "2026-12-29T03:54:00Z"
    elif change == "inverted":
        job["completed_at"] = "2026-12-29T03:00:00Z"
    else:
        job.pop("completed_at")
    with pytest.raises(identity.EvidenceBlocked):
        FETCH_BINDING(case.world.transport, case.world.marker)
    case.world.transport.archive.assert_not_called()


@pytest.mark.parametrize("state,conclusion", [("in_progress", None), ("completed", "success")])
def test_normal_completion_path_does_not_require_later_pin_failure(completed_pin_failure, state, conclusion):
    case = completed_pin_failure
    case.run.update(status=state, conclusion=conclusion)
    # The normal source-only startup path has always required both admissions;
    # it may run before the publication/readback jobs have completed.
    case.jobs = [case.jobs[0], case.jobs[2]]
    assert FETCH_BINDING(case.world.transport, case.world.marker) == canonical(case.world.body)
