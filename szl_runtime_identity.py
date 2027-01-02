# SPDX-License-Identifier: Apache-2.0
"""Provenance: authenticated publication plus process-local source COPY checks.

The canonical GitHub workflow reports the HF commit (REPORTED). This process
hashes its /app source files (MEASURED), verifies GitHub's OIDC attestation, and
latches their binding once per boot. This is not a provider/VM/image/dependency
attestation, an independent execution witness, or authorization. No GET starts
verification or writes a receipt. Trust includes the OS and this verifier.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
import threading
import time

from szl_readiness_artifact import (EvidenceBlocked, Transport, REPOSITORY_ID, digest,
                                    require, strict, validate_archive, _complete,
                                    publisher_event, require_completion_admission,
                                    COMPLETION_PUBLISHER, timestamp, DEADLINE as FETCH_TIMEOUT)

ROOT = Path(__file__).resolve().parent
MARKER = ".szl-runtime-marker.json"
REPOSITORY = "szl-holdings/a11oy"
TARGET = "SZLHOLDINGS/a11oy"
WORKFLOW = ".github/workflows/hf-sync.yml"
SIGNER = "szl-holdings/.github/.github/workflows/reusable-hf-deploy.yml"
METHOD = "GITHUB_ATTESTED_SOURCE_COPY_SET"
REQUIRED = {"observer_runtime.py", "szl_runtime_identity.py", "serve.py", "gdw_runtime.py",
            ".github/scripts/hf-sync.yml"}
MAX_FILE = 32 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
# One startup-owned horizon covers the publisher's bounded operation. It does
# not restart when an error changes, a request arrives, or start() is repeated.
RECOVERY_WINDOW = 60 * 60
# Allow time after a full one-hour provider reset to verify the binding.
RATE_LIMIT_GRACE = 5 * 60
RATE_LIMIT_CODES = frozenset({"GITHUB_READ_RATE_LIMITED", "ARTIFACT_DOWNLOAD_RATE_LIMITED"})
# 5xx waits also bind callers. Only actual rate limits can extend the startup window.
PROVIDER_WAIT_CODES = RATE_LIMIT_CODES | {"GITHUB_READ_UPSTREAM_UNAVAILABLE", "ARTIFACT_DOWNLOAD_UPSTREAM_UNAVAILABLE"}
MAX_RECOVERY_ATTEMPTS = 40
RECOVERY_BACKOFF = 10
MAX_RECOVERY_BACKOFF = 120
VERIFIER_TIMEOUT = 45
VERIFIER_POLL = 0.1
VERIFIER_CLEANUP_TIMEOUT = 1
MAX_VERIFIER_OUTPUT = 2 * 1024 * 1024
# Only source identity may outlive the specific downstream failures below. Readiness
# still requires the generic publisher_event policy and its complete workflow.
SOURCE_PUBLICATION_JOBS = (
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
PIN_REFRESH_JOB = "Refresh execution pins from the attested deployed runtime"
EXECUTION_COLLECTION_JOB = "Collect and verify admitted execution evidence"
PRE_COLLECTION_JOBS = (
    PIN_REFRESH_JOB,
    "Admit the unchanged runtime and freeze independent execution context",
    "Probe and ingest exact post-deploy readiness verdict",
)
COLLECTION_SKIPS = (
    "Deploy, source-bind, and attest exact surface / Reusable publisher exact-source witness",
    "Publish and live-verify six domain-native flagship Spaces",
    "Prove exact live source, runtime, routes, and singleton state",
    "Await strict live and repository parity",
    "Re-authorize exact protected main after all publication proofs",
)
RECOVERABLE_ERRORS = frozenset(
    stage + "_" + reason
    for stage in ("GITHUB_READ", "ARTIFACT_DOWNLOAD")
    for reason in ("RATE_LIMITED", "TIMEOUT", "TRANSPORT_UNAVAILABLE", "UPSTREAM_UNAVAILABLE")
) | {"READINESS_FETCH_DEADLINE", "GITHUB_READ_RESOURCE_UNAVAILABLE",
     "RUNTIME_BINDING_ARTIFACT_UNAVAILABLE", "RUNTIME_ATTESTATION_VERIFIER_UNAVAILABLE",
     # gh's nonzero result does not distinguish absent from invalid attestation.
     # This is unresolved evidence, never an admission or a proven transient.
     "RUNTIME_ATTESTATION_REJECTED"}


def regular(root, relative, limit):
    require(type(relative) is str and 0 < len(relative) <= 512 and "\\" not in relative,
            "RUNTIME_PATH_INVALID")
    parts = PurePosixPath(relative).parts
    require(parts and not PurePosixPath(relative).is_absolute()
            and all(x not in ("", ".", "..") and ":" not in x for x in parts)
            and "/".join(parts) == relative, "RUNTIME_PATH_INVALID")
    path = root
    for part in parts:
        path = path / part
        require(not path.is_symlink() and not (getattr(path.lstat(), "st_file_attributes", 0) & 0x400),
                "RUNTIME_SYMLINK_FORBIDDEN")
    require(path.resolve().is_relative_to(root.resolve()), "RUNTIME_PATH_ESCAPE")
    descriptor = directory = None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        if os.open in os.supports_dir_fd:
            directory = os.open(root, flags | os.O_DIRECTORY)
            for part in parts[:-1]:
                child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
                os.close(directory)
                directory = child
            descriptor = os.open(parts[-1], flags, dir_fd=directory)
        else:
            descriptor = os.open(path, flags)
        before = os.fstat(descriptor)
        require(stat.S_ISREG(before.st_mode), "RUNTIME_REGULAR_FILE_REQUIRED")
        require(before.st_size <= limit, "RUNTIME_FILE_TOO_LARGE")
        data = bytearray()
        while len(data) <= limit:
            chunk = os.read(descriptor, min(65536, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        require(len(data) <= limit, "RUNTIME_FILE_TOO_LARGE")
        after = os.fstat(descriptor)
        require((before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                == (after.st_size, after.st_mtime_ns, after.st_ctime_ns), "RUNTIME_FILE_CHANGED_DURING_READ")
        return bytes(data)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if directory is not None:
            os.close(directory)


def marker_document(raw):
    marker = strict(raw, 1024 * 1024)
    require(set(marker) == {"schema", "source_repository", "source_sha", "target", "run_id",
                           "run_attempt", "publisher_sha", "nonce", "catalog"}, "RUNTIME_MARKER_FIELDS")
    require(marker["schema"] == "szl.runtime-source-marker/v1"
            and marker["source_repository"] == REPOSITORY and marker["target"] == TARGET,
            "RUNTIME_TARGET_MISMATCH")
    require(digest(marker["source_sha"], 40) and digest(marker["publisher_sha"], 40)
            and digest(marker["nonce"]) and type(marker["run_id"]) is int and marker["run_id"] > 0
            and type(marker["run_attempt"]) is int and marker["run_attempt"] > 0,
            "RUNTIME_SELECTOR_INVALID")
    catalog = marker["catalog"]
    require(type(catalog) is dict and REQUIRED.issubset(catalog) and len(catalog) <= 10000,
            "RUNTIME_CATALOG_INCOMPLETE")
    for name, meta in catalog.items():
        require(type(name) is str and type(meta) is dict and set(meta) == {"source_path", "sha256", "size"}
                and type(meta["source_path"]) is str and digest(meta["sha256"])
                and type(meta["size"]) is int and 0 <= meta["size"] <= MAX_FILE,
                "RUNTIME_CATALOG_INVALID")
    return marker


def measure_catalog(root, marker):
    total = 0
    for name, meta in marker["catalog"].items():
        total += meta["size"]
        require(total <= MAX_TOTAL, "RUNTIME_CATALOG_TOO_LARGE")
        raw = regular(root, name, min(MAX_FILE, meta["size"]))
        require(len(raw) == meta["size"] and hashlib.sha256(raw).hexdigest() == meta["sha256"],
                "RUNTIME_SOURCE_BYTES_MISMATCH")


def pinned_publisher(root):
    text = regular(root, ".github/scripts/hf-sync.yml", 256 * 1024).decode("utf-8")
    matches = re.findall(r"(?m)^\s*uses:\s*" + re.escape(SIGNER) + r"@([0-9a-f]{40})\s*$", text)
    require(len(matches) == 1, "RUNTIME_PUBLISHER_PIN_UNAVAILABLE")
    return matches[0]


def verification_open(stop, deadline):
    require(not stop.is_set(), "RUNTIME_IDENTITY_STOPPED")
    require(deadline is None or time.monotonic() < deadline,
            "RUNTIME_IDENTITY_RECOVERY_EXHAUSTED")


def stop_verifier(process):
    if process.poll() is not None:
        return
    try:
        process.terminate()
    except OSError:
        pass
    try:
        process.wait(timeout=VERIFIER_CLEANUP_TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=VERIFIER_CLEANUP_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise EvidenceBlocked("RUNTIME_VERIFIER_CLEANUP_INCOMPLETE") from None


def verify_attestation(raw, marker, token, *, stop=None, deadline=None):
    """Use the installed GitHub verifier; never accept caller JSON as a verdict."""
    stop = threading.Event() if stop is None else stop
    verification_open(stop, deadline)
    attempt_deadline = time.monotonic() + VERIFIER_TIMEOUT
    if deadline is not None:
        attempt_deadline = min(attempt_deadline, deadline)
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP")}
    env.update(GH_TOKEN=token, GH_HOST="github.com", GH_PROMPT_DISABLED="1")
    with tempfile.TemporaryDirectory(prefix="a11oy-source-verify-") as tmp:
        # Isolate configuration/cache. No inherited GH_CONFIG_DIR or arbitrary
        # trust roots/proxy variables can select a different verification policy.
        env.update(HOME=tmp, USERPROFILE=tmp, GH_CONFIG_DIR=tmp, XDG_CACHE_HOME=tmp)
        path = Path(tmp) / "hf-runtime-binding.json"
        path.write_bytes(raw)
        command = ["gh", "attestation", "verify", str(path), "--repo", REPOSITORY,
                   "--signer-workflow", SIGNER, "--signer-digest", marker["publisher_sha"],
                   "--source-digest", marker["source_sha"], "--source-ref", "refs/heads/main",
                   "--cert-oidc-issuer", "https://token.actions.githubusercontent.com",
                   "--deny-self-hosted-runners", "--hostname", "github.com", "--format", "json",
                   "--limit", "1"]
        try:
            with tempfile.TemporaryFile() as output:
                verification_open(stop, deadline)
                require(time.monotonic() < attempt_deadline, "RUNTIME_ATTESTATION_VERIFIER_UNAVAILABLE")
                process = subprocess.Popen(command, env=env, cwd=tmp, stdin=subprocess.DEVNULL,
                                           stdout=output, stderr=subprocess.DEVNULL)
                try:
                    while True:
                        verification_open(stop, deadline)
                        remaining = attempt_deadline - time.monotonic()
                        require(remaining > 0, "RUNTIME_ATTESTATION_VERIFIER_UNAVAILABLE")
                        require(os.fstat(output.fileno()).st_size <= MAX_VERIFIER_OUTPUT,
                                "RUNTIME_VERIFIER_OUTPUT_TOO_LARGE")
                        result = process.poll()
                        if result is not None:
                            break
                        stop.wait(min(VERIFIER_POLL, remaining))
                    require(result == 0, "RUNTIME_ATTESTATION_REJECTED")
                finally:
                    stop_verifier(process)
                output.seek(0)
                raw_result = output.read(MAX_VERIFIER_OUTPUT + 1)
        except (OSError, subprocess.TimeoutExpired):
            raise EvidenceBlocked("RUNTIME_ATTESTATION_VERIFIER_UNAVAILABLE") from None
        require(len(raw_result) <= MAX_VERIFIER_OUTPUT, "RUNTIME_VERIFIER_OUTPUT_TOO_LARGE")
        results = strict(b'{"results":' + raw_result + b'}', MAX_VERIFIER_OUTPUT + 64)["results"]
        require(type(results) is list and len(results) == 1 and type(results[0]) is dict,
                "RUNTIME_VERIFIER_OUTPUT_INVALID")
        verified = results[0].get("verificationResult")
        require(type(verified) is dict and type(verified.get("signature")) is dict,
                "RUNTIME_VERIFIER_OUTPUT_INVALID")
        cert = verified["signature"].get("certificate")
        expected_run = (f"https://github.com/{REPOSITORY}/actions/runs/{marker['run_id']}"
                        f"/attempts/{marker['run_attempt']}")
        # This certificate field is OIDC-derived. Uploaded artifact metadata or
        # a caller-controlled SLSA predicate cannot prove who signed this run.
        require(type(cert) is dict and cert.get("runInvocationURI") == expected_run,
                "RUNTIME_ATTESTATION_INVOCATION_MISMATCH")
        verification_open(stop, deadline)
        require(time.monotonic() < attempt_deadline, "RUNTIME_ATTESTATION_VERIFIER_UNAVAILABLE")


def completed_source_publication_failure(run):
    """Recognize a pinned completion event; job evidence must still qualify it."""
    if (run.get("event") != "workflow_run"
            or (run.get("status"), run.get("conclusion")) != ("completed", "failure")
            or type(run.get("workflow_id")) is not int or run["workflow_id"] != 288177871
            or type(run.get("id")) is not int or type(run.get("run_attempt")) is not int):
        return False
    refs = run.get("referenced_workflows")
    if (type(refs) is not list
            or not all(type(ref) is dict and type(ref.get("path")) is str for ref in refs)):
        return False
    publishers = [ref for ref in refs if ref["path"].split("@", 1)[0] == SIGNER]
    return (len(publishers) == 1 and publishers[0].get("sha") == COMPLETION_PUBLISHER
            and publishers[0]["path"] == SIGNER + "@" + COMPLETION_PUBLISHER)


def require_completed_source_publication(run, jobs):
    """Retain source identity after a single late pin or collection failure.

    This classifies authenticated job metadata, not an attestation verdict.
    The immutable binding and installed verifier remain mandatory afterwards.
    """
    code = "RUNTIME_PUBLICATION_JOBS_MISMATCH"
    ids = set()
    for job in jobs:
        require(type(job.get("id")) is int and job["id"] > 0 and job["id"] not in ids
                and type(job.get("run_id")) is int and job["run_id"] == run["id"]
                and type(job.get("run_attempt")) is int and job["run_attempt"] == run["run_attempt"]
                and job.get("head_sha") == run["head_sha"] and job.get("head_branch") == "main"
                and type(job.get("name")) is str and job.get("status") == "completed"
                and job.get("conclusion") in ("success", "skipped", "failure"), code)
        ids.add(job["id"])
    failures = [job for job in jobs if job["conclusion"] == "failure"]
    require(len(failures) == 1, code)
    failed = failures[0]["name"]
    require(failed in (PIN_REFRESH_JOB, EXECUTION_COLLECTION_JOB), code)
    pins = [job for job in jobs if job["name"] == PIN_REFRESH_JOB]
    require(len(pins) == 1, code)
    pin_started = timestamp(pins[0].get("started_at"))
    require(pin_started <= timestamp(pins[0].get("completed_at")), code)
    if failed == EXECUTION_COLLECTION_JOB:
        # Only the exact canonical job graph can distinguish a late evidence
        # failure from an incomplete publication. No execution result is inferred.
        expected = SOURCE_PUBLICATION_JOBS + PRE_COLLECTION_JOBS + (failed,) + COLLECTION_SKIPS
        by_name = {job["name"]: job for job in jobs}
        require(len(jobs) == len(expected) and set(by_name) == set(expected), code)
        require(all(by_name[name]["conclusion"] == "skipped" for name in COLLECTION_SKIPS), code)
        previous_end = pin_started
        for name in PRE_COLLECTION_JOBS + (failed,):
            stage = by_name[name]
            require(stage["conclusion"] == ("failure" if name == failed else "success"), code)
            end = timestamp(stage.get("completed_at"))
            require(previous_end <= timestamp(stage.get("started_at")) <= end, code)
            previous_end = end
    for name in SOURCE_PUBLICATION_JOBS:
        matches = [job for job in jobs if job["name"] == name]
        require(len(matches) == 1 and matches[0]["conclusion"] == "success", code)
        job = matches[0]
        require(timestamp(job.get("started_at")) <= timestamp(job.get("completed_at"))
                <= pin_started, code)


def fetch_binding(transport, marker):
    run = transport.json(f"/actions/runs/{marker['run_id']}/attempts/{marker['run_attempt']}")
    completed_failure = completed_source_publication_failure(run)
    require(run.get("id") == marker["run_id"] and run.get("run_attempt") == marker["run_attempt"]
            and run.get("head_sha") == marker["source_sha"] and run.get("head_branch") == "main"
            and run.get("path") == WORKFLOW and (publisher_event(run) or completed_failure)
            and run.get("repository", {}).get("id") == REPOSITORY_ID
            and run.get("head_repository", {}).get("id") == REPOSITORY_ID,
            "RUNTIME_PUBLISHER_RUN_MISMATCH")
    if run["event"] == "workflow_run":
        require(marker["publisher_sha"] == COMPLETION_PUBLISHER, "RUNTIME_PUBLISHER_PIN_MISMATCH")
        jobs = _complete(transport.json(
            f"/actions/runs/{marker['run_id']}/attempts/{marker['run_attempt']}/jobs?per_page=100"
        ), "jobs")
        require_completion_admission(run, jobs)
        if completed_failure:
            require_completed_source_publication(run, jobs)
    listing = transport.json(f"/actions/runs/{marker['run_id']}/artifacts?per_page=100")
    artifacts = listing.get("artifacts")
    require(type(artifacts) is list and listing.get("total_count") == len(artifacts)
            and len(artifacts) <= 100 and all(type(a) is dict for a in artifacts),
            "RUNTIME_ARTIFACT_CENSUS_INCOMPLETE")
    name = f"hf-runtime-identity-{marker['run_id']}-{marker['run_attempt']}"
    selected = [a for a in artifacts if a.get("name") == name]
    require(len(selected) <= 1, "RUNTIME_BINDING_ARTIFACT_AMBIGUOUS")
    require(len(selected) == 1, "RUNTIME_BINDING_ARTIFACT_UNAVAILABLE")
    artifact_id = selected[0].get("id")
    require(type(artifact_id) is int and artifact_id > 0, "RUNTIME_ARTIFACT_ID_INVALID")
    meta = transport.json(f"/actions/artifacts/{artifact_id}")
    archive_digest = str(meta.get("digest", "")).removeprefix("sha256:")
    return validate_archive(meta, transport.archive(artifact_id), artifact_id=artifact_id,
        expected_digest=archive_digest, expected_name=name, source=marker["source_sha"],
        run_id=marker["run_id"], repository_id=REPOSITORY_ID,
        members={"hf-runtime-binding.json"})["hf-runtime-binding.json"]


def validate_binding(raw, marker):
    body = strict(raw, 1024 * 1024)
    require(set(body) == {"schema", "marker", "hf_revision", "scope", "image_attestation",
                          "hardware_attestation", "execution_authority"}, "RUNTIME_BINDING_FIELDS")
    require(body["schema"] == "szl.runtime-source-binding/v1" and body["marker"] == marker
            and digest(body["hf_revision"], 40) and body["scope"] == "FINAL_APP_SOURCE_COPY_FILES"
            and body["image_attestation"] is False and body["hardware_attestation"] is False
            and body["execution_authority"] is False, "RUNTIME_PUBLICATION_BINDING_MISMATCH")
    return body["hf_revision"]


@dataclass(frozen=True)
class VerifiedSourceIdentity:
    source_revision: str
    hf_revision: str
    runtime_boot_id: str
    marker_sha256: str
    binding_sha256: str
    method: str = METHOD
    publication_evidence: str = "REPORTED"
    local_bytes_evidence: str = "MEASURED"


class ProcessIdentity:
    """Startup-owned, one-success latch; no refresh can replace its identity."""
    def __init__(self, boot_id, *, root=ROOT, marker_root=Path("/tmp"), environ=None):
        env = os.environ if environ is None else environ
        self.root, self.boot_id, self.marker_root = Path(root), boot_id, Path(marker_root)
        self._token = str(env.get("SZL_READINESS_GH_TOKEN") or "")
        self._source = str(env.get("SZL_GIT_SHA") or "")
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._attempt_lock = threading.Lock()
        self._thread = None
        self._deadline = None
        self._rate_deadline = None
        self._retry_at = None
        self._retry_code = None
        self._verified = None
        self._poisoned = False
        self._raw = None
        self._recovery_state = "NOT_STARTED"
        self._attempts_started = 0
        self._recovery_wait_until = None
        self.error = "RUNTIME_IDENTITY_NOT_VERIFIED"
        try:
            raw = regular(self.marker_root, MARKER, 1024 * 1024)
            marker = marker_document(raw)
            require(marker["source_sha"] == self._source and bool(self.boot_id), "RUNTIME_SOURCE_MISMATCH")
            require(marker["publisher_sha"] == pinned_publisher(self.root), "RUNTIME_PUBLISHER_PIN_MISMATCH")
            measure_catalog(self.root, marker)
            self._raw = raw  # immutable captured bytes; never reread the selector from env
        except Exception as exc:
            self.error = safe_error(exc)
            self._recovery_state = "TERMINAL"

    def verify_once(self):
        # Only one attempt may use the captured credential or latch this boot,
        # including a concurrent internal call while the startup worker runs.
        with self._attempt_lock:
            verification_open(self._stop, self._deadline)
            if self._retry_at is not None:
                remaining = self._retry_at - time.monotonic()
                if remaining > 0:
                    raise EvidenceBlocked(self._retry_code, retry_after=remaining)
                self._retry_at = self._retry_code = None
            try:
                return self._verify_once()
            except EvidenceBlocked as exc:
                delay = exc.retry_after
                if (str(exc) in PROVIDER_WAIT_CODES and type(delay) in (float, int)
                        and 0 < delay < float("inf")):
                    # Publish the hold before another caller can enter.
                    self._retry_at = time.monotonic() + delay
                    self._retry_code = str(exc)
                raise

    def _verify_once(self):
        require(self._raw is not None, self.error)
        with self._lock:
            verification_open(self._stop, self._deadline)
            require(not self._poisoned, "RUNTIME_IDENTITY_DRIFT_LATCHED")
            if self._verified is not None:
                return self._verified
        require(bool(self._token), "RUNTIME_GITHUB_READ_CREDENTIAL_REQUIRED")
        marker = marker_document(self._raw)
        transport = Transport(self._token, self._stop)
        try:
            if self._deadline is not None:
                transport.deadline = min(transport.deadline, self._deadline)
            raw = fetch_binding(transport, marker)
        finally:
            transport.close()
        verification_open(self._stop, self._deadline)
        revision = validate_binding(raw, marker)
        verify_attestation(raw, marker, self._token, stop=self._stop, deadline=self._deadline)
        with self._lock:
            verification_open(self._stop, self._deadline)
            require(not self._poisoned, "RUNTIME_IDENTITY_DRIFT_LATCHED")
            if self._verified is not None:
                return self._verified
        try:
            measure_catalog(self.root, marker)
            require(regular(self.marker_root, MARKER, 1024 * 1024) == self._raw, "RUNTIME_MARKER_CHANGED")
        except Exception as exc:
            with self._lock:
                self._poisoned = True
                self.error = safe_error(exc)
            raise EvidenceBlocked(self.error) from None
        with self._lock:
            verification_open(self._stop, self._deadline)
            require(not self._poisoned, "RUNTIME_IDENTITY_DRIFT_LATCHED")
            self._verified = VerifiedSourceIdentity(marker["source_sha"], revision, self.boot_id,
                hashlib.sha256(self._raw).hexdigest(), hashlib.sha256(raw).hexdigest())
            self.error = None
            return self._verified

    def admitted(self):
        """Read-only admission: reject local drift, without network or signing."""
        with self._lock:
            require(self._verified is not None, "IMMUTABLE_PROCESS_HF_REVISION_UNAVAILABLE")
            try:
                require(regular(self.marker_root, MARKER, 1024 * 1024) == self._raw, "RUNTIME_MARKER_CHANGED")
                measure_catalog(self.root, marker_document(self._raw))
            except Exception as exc:
                self.error = safe_error(exc)
                self._verified = None
                self._poisoned = True
                raise EvidenceBlocked(self.error) from None
            return self._verified

    def _recovery_progress(self, state, *, waiting_until=None, attempt=False):
        with self._lock:
            self._recovery_state = state
            self._recovery_wait_until = waiting_until
            if attempt:
                self._attempts_started += 1

    def _recover(self):
        backoff = RECOVERY_BACKOFF
        for attempt in range(MAX_RECOVERY_ATTEMPTS):
            try:
                verification_open(self._stop, self._deadline)
                self._recovery_progress("VERIFYING", attempt=True)
                self.verify_once()
                self._recovery_progress("VERIFIED")
                return
            except Exception as exc:
                with self._lock:
                    if self._verified is not None or self._poisoned:
                        return
                    self.error = safe_error(exc)
                if self.error not in RECOVERABLE_ERRORS:
                    state = ("EXHAUSTED" if self.error == "RUNTIME_IDENTITY_RECOVERY_EXHAUSTED"
                             else "TERMINAL")
                    self._recovery_progress(state)
                    return
                delay = backoff
                retry_after = getattr(exc, "retry_after", None)
                if retry_after is not None:
                    if (type(retry_after) not in (int, float) or not math.isfinite(retry_after)
                            or retry_after < 0):
                        self._recovery_progress("TERMINAL")
                        return
                    delay = max(delay, retry_after)
                # A reset just before the cutoff can leave too little time for
                # the bounded fetch and verifier. Use only the original grace
                # from startup, never a fresh window measured from this retry.
                resume_at = time.monotonic() + delay
                if (isinstance(exc, EvidenceBlocked) and self.error in RATE_LIMIT_CODES
                        and retry_after is not None and retry_after > 0
                        and resume_at < self._rate_deadline
                        and self._deadline - resume_at <= FETCH_TIMEOUT + VERIFIER_TIMEOUT):
                    self._deadline = self._rate_deadline
                # Never shorten a provider's requested wait to fit the horizon.
                if (attempt + 1 == MAX_RECOVERY_ATTEMPTS
                        or resume_at >= self._deadline):
                    self._recovery_progress("EXHAUSTED")
                    return
                self._recovery_progress("WAITING", waiting_until=resume_at)
                if self._stop.wait(delay):
                    self._recovery_progress("STOPPED")
                    return
                backoff = min(backoff * 2, MAX_RECOVERY_BACKOFF)

    def start(self):
        with self._lock:
            if self._thread is not None or self._raw is None or self._stop.is_set() or self._poisoned:
                return
            if not self._token:
                self.error = "RUNTIME_GITHUB_READ_CREDENTIAL_REQUIRED"
                return
            self._deadline = time.monotonic() + RECOVERY_WINDOW
            self._rate_deadline = self._deadline + RATE_LIMIT_GRACE
            self._thread = threading.Thread(target=self._recover,
                name="runtime-source-identity", daemon=True)
            self._recovery_state = "QUEUED"
            try:
                self._thread.start()
            except Exception:
                self._recovery_state = "TERMINAL"
                raise

    def stop(self):
        with self._lock:
            self._stop.set()

    def snapshot(self):
        with self._lock:
            value = self._verified
            # Recovery diagnostics describe this worker; they never admit evidence
            # or acquire the attempt lock held across remote verification.
            if value is not None:
                state = "VERIFIED"
            elif self._poisoned:
                state = "TERMINAL"
            elif self._stop.is_set():
                state = "STOPPED"
            elif self._raw is None or not self._token:
                state = "TERMINAL"
            else:
                state = self._recovery_state
            remaining = None
            if state == "WAITING" and self._recovery_wait_until is not None:
                delay = self._recovery_wait_until - time.monotonic()
                if delay > 0:
                    remaining = math.ceil(delay)
            return {"status": "REPORTED" if value else "BLOCKED", "method": METHOD,
                    "source_revision": value.source_revision if value else None,
                    "hf_revision": value.hf_revision if value else None,
                    "runtime_boot_id": self.boot_id, "error": self.error,
                    "marker_sha256": value.marker_sha256 if value else None,
                    "binding_sha256": value.binding_sha256 if value else None,
                    "local_bytes_evidence": "MEASURED" if value else "UNAVAILABLE",
                    "scope": "FINAL_APP_SOURCE_COPY_FILES", "hardware_attestation": False,
                    "image_attestation": False, "execution_authority": False,
                    "recovery": {"state": state, "attempts_started": self._attempts_started,
                                 "next_attempt_in_seconds": remaining}}


def safe_error(exc):
    code = str(exc)
    return code if re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", code) else "RUNTIME_IDENTITY_UNAVAILABLE"
