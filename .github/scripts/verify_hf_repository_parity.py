#!/usr/bin/env python3
"""Fail-closed GitHub/Hugging Face repository parity orchestration.

The pinned organization comparator is retained for its Dockerfile COPY
expansion. Strict mode proves exact protected-source parity. Candidate mode
first proves that same exact baseline, then permits only comparator drift that
is byte-bound to the reviewed GitHub base-to-head delta. Neither mode accepts a
persisted allowlist. The comparator's dot-prefix normalization gap is covered
by deriving literal hidden COPY sources from the immutable Dockerfile and
checking each against its Git blob and immutable HF bytes. The one generated
runtime marker instead requires the canonical publisher's exact OIDC binding;
it is reported separately and never described as source-byte equality.
"""

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import random
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPORT_SCHEMA = 1
CANDIDATE_AHEAD_VALUES = frozenset(
    {"github", "github?", "huggingface", "huggingface?", "tied", "unknown"}
)
EXPECTED_COMPATIBILITY_WARNING = {
    "kind": "missing-both",
    "path": "well-known/security.txt",
    "severity": "warn",
}
PROTECTED_CANDIDATE_INPUTS = (
    "Dockerfile",
    ".dockerignore",
    ".well-known/security.txt",
    ".github/scripts/verify_hf_repository_parity.py",
)
RUNTIME_MARKER = ".szl-runtime-marker.json"
RUNTIME_PLACEHOLDER = b'{"schema":"szl.runtime-source-marker/unavailable"}\n'
RUNTIME_SIGNER = "szl-holdings/.github/.github/workflows/reusable-hf-deploy.yml"
# #3770: the canonical publisher replaces only this committed placeholder with
# a GENERATED release manifest. Every value is re-derived here from immutable
# GitHub bytes; it is reported as derived, never as source-byte equality.
RELEASE_MANIFEST = ".szl-release-manifest.json"
RELEASE_MANIFEST_KIND = "szl.release-manifest/v1"
RELEASE_SERVED_ARTIFACT = "console/index.html"
RELEASE_API_CONTRACT = "docs/api-contract.md"
RELEASE_MODEL_ARGS = ("A11OY_ALLOY_GGUF_REPO", "A11OY_ALLOY_GGUF_REV")
RELEASE_MAX_BYTES = 64 * 1024


class ParityError(RuntimeError):
    """Raised when immutable repository parity cannot be proved."""


_IMMUTABLE_SOURCE = re.compile(
    r"https://(?:raw\.githubusercontent\.com/[^/?#]+/[^/?#]+"
    r"|huggingface\.co/spaces/[^/?#]+/[^/?#]+/resolve)/[0-9a-f]{40}/[^?#]+"
)


def _open_source(request: urllib.request.Request, opener: Callable[..., Any]) -> Any:
    """Retry a saturated immutable source without repeating admission or metadata reads."""
    timeout = 30.0
    deadline = time.monotonic() + timeout
    retries = 0
    while True:
        try:
            return opener(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            error.close()
            if (error.code != 503 or retries >= 2 or request.get_method() != "GET"
                    or not _IMMUTABLE_SOURCE.fullmatch(request.full_url)):
                raise
            delay = 2**retries + random.uniform(0, 0.5)
            retry_after = (error.headers or {}).get("Retry-After")
            if retry_after is not None:
                # Unsupported hints (including dates) fail closed instead of retrying early.
                if not re.fullmatch(r"[0-9]{1,2}", retry_after):
                    raise
                delay = max(delay, int(retry_after))
            if delay >= deadline - time.monotonic():
                raise
            retries += 1
            print(f"HTTP 503 on pinned source GET, retry {retries}/2 in {delay:.2f}s",
                  file=sys.stderr)
            time.sleep(delay)
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                raise


def _read_url(
    url: str,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
    max_bytes: int | None = None,
) -> bytes:
    headers = {"User-Agent": "szl-hf-parity/1"}
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
        headers["Accept"] = "application/vnd.github+json"
    request = urllib.request.Request(url, headers=headers)
    with _open_source(request, opener) as response:
        body = response.read() if max_bytes is None else response.read(max_bytes + 1)
        if max_bytes is not None and len(body) > max_bytes:
            raise ParityError("immutable derived-artifact input exceeds byte bound")
        return body


def _space_revision(
    hf_repo: str,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    url = f"https://huggingface.co/api/spaces/{hf_repo}"
    try:
        payload = json.loads(_read_url(url, opener=opener))
    except Exception as exc:  # urllib and malformed JSON both fail closed
        raise ParityError(
            f"cannot resolve Hugging Face repository revision: {exc}"
        ) from exc
    revision = payload.get("sha") if isinstance(payload, dict) else None
    if not isinstance(revision, str) or not SHA_RE.fullmatch(revision):
        raise ParityError(
            "Hugging Face API did not return an exact lowercase 40-character SHA"
        )
    return revision


def resolve_stable_revision(
    hf_repo: str,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
    pause: Callable[[float], None] = time.sleep,
) -> str:
    first = _space_revision(hf_repo, opener=opener)
    pause(1.0)
    second = _space_revision(hf_repo, opener=opener)
    if first != second:
        raise ParityError(
            f"Hugging Face repository moved during admission: {first} -> {second}"
        )
    return first


def validate_report(
    report: object,
    *,
    github_repo: str,
    github_ref: str,
    hf_repo: str,
    hf_ref: str,
    guarded_dot_paths: tuple[str, ...] = (".well-known/security.txt",),
) -> None:
    if not isinstance(report, dict):
        raise ParityError("comparator report must be an object")
    if type(report.get("schema")) is not int or report["schema"] != REPORT_SCHEMA:
        raise ParityError(
            f"comparator schema must be the exact integer {REPORT_SCHEMA}"
        )
    if (
        report.get("github_repo") != github_repo
        or report.get("hf_repo") != hf_repo
    ):
        raise ParityError("comparator report is not bound to the admitted repositories")
    for counter in ("error_count", "warn_count", "files_compared"):
        if type(report.get(counter)) is not int:
            raise ParityError(f"comparator {counter} must be an exact integer")
    if report.get("status") != "ok" or report.get("error_count") != 0:
        raise ParityError("comparator did not produce an exact zero-error result")
    if report.get("github_ref") != github_ref or report.get("hf_ref") != hf_ref:
        raise ParityError(
            "comparator report is not bound to the admitted immutable revisions"
        )
    if report["files_compared"] <= 0:
        raise ParityError("comparator did not prove any managed files")

    findings = report.get("findings")
    if not isinstance(findings, list):
        raise ParityError("comparator findings must be an array")
    if len(findings) != len(guarded_dot_paths) or not all(
        isinstance(finding, dict) for finding in findings
    ):
        raise ParityError("comparator findings do not match the verified dot-prefixed sources")
    normalized = [
        {key: finding.get(key) for key in ("kind", "path", "severity")}
        for finding in findings
    ]
    if sorted(normalized, key=lambda finding: str(finding["path"])) != dot_copy_warnings(guarded_dot_paths):
        raise ParityError(f"unexpected comparator findings: {normalized!r}")
    if report.get("warn_count") != len(guarded_dot_paths):
        raise ParityError(
            "comparator warning count does not match the guarded compatibility gap"
        )


def validate_candidate_report(
    report: object,
    *,
    base_ref: str,
    github_repo: str,
    github_ref: str,
    hf_repo: str,
    hf_ref: str,
    base_tree: dict[str, str],
    head_tree: dict[str, str],
    expected_files_compared: int,
    guarded_dot_paths: tuple[str, ...] = (".well-known/security.txt",),
) -> list[str]:
    """Return the exact review-bound drift paths or fail closed.

    The protected base has already been proved byte-identical to ``hf_ref``.
    Consequently, a candidate finding is admissible only when it is an ordinary
    byte modification on a path whose Git blob changed between the exact
    reviewed base and head. The comparator's ``ahead`` label is date-derived
    metadata, not content authority. Additions, deletions, lineage conflicts
    and drift on unchanged paths remain hard failures.
    """

    if not isinstance(report, dict):
        raise ParityError("candidate comparator report must be an object")
    if base_ref == github_ref:
        raise ParityError(
            "candidate head must be a strict descendant of the reviewed protected base"
        )
    if type(report.get("schema")) is not int or report["schema"] != REPORT_SCHEMA:
        raise ParityError(
            f"candidate comparator schema must be the exact integer {REPORT_SCHEMA}"
        )
    if (
        report.get("github_repo") != github_repo
        or report.get("hf_repo") != hf_repo
    ):
        raise ParityError(
            "candidate comparator report is not bound to the admitted repositories"
        )
    for counter in ("error_count", "warn_count", "files_compared"):
        if type(report.get(counter)) is not int:
            raise ParityError(f"candidate comparator {counter} must be an exact integer")
    if report.get("github_ref") != github_ref or report.get("hf_ref") != hf_ref:
        raise ParityError(
            "candidate comparator report is not bound to the admitted immutable revisions"
        )
    if report["files_compared"] != expected_files_compared:
        raise ParityError(
            "candidate comparator managed-file count does not match the "
            f"proved protected base: expected {expected_files_compared}, "
            f"received {report['files_compared']}"
        )

    findings = report.get("findings")
    if not isinstance(findings, list) or not all(
        isinstance(finding, dict) for finding in findings
    ):
        raise ParityError("candidate comparator findings must be an object array")

    warnings = [finding for finding in findings if finding.get("severity") == "warn"]
    errors = [finding for finding in findings if finding.get("severity") == "error"]
    normalized_warnings = [
        {key: finding.get(key) for key in ("kind", "path", "severity")}
        for finding in warnings
    ]
    if sorted(normalized_warnings, key=lambda finding: str(finding["path"])) != dot_copy_warnings(guarded_dot_paths):
        raise ParityError(f"unexpected candidate comparator warnings: {normalized_warnings!r}")
    if report["warn_count"] != len(guarded_dot_paths) or report["error_count"] != len(errors):
        raise ParityError("candidate comparator counters do not match its findings")
    if len(findings) != len(warnings) + len(errors):
        raise ParityError("candidate comparator contains an untyped finding")

    expected_status = "drift" if errors else "ok"
    if report.get("status") != expected_status:
        raise ParityError(
            f"candidate comparator status must be {expected_status!r} for its findings"
        )

    reviewed_paths = {
        path
        for path in set(base_tree) | set(head_tree)
        if base_tree.get(path) != head_tree.get(path)
    }
    admitted: list[str] = []
    for finding in errors:
        path = finding.get("path")
        ahead = finding.get("ahead")
        if (
            finding.get("kind") != "drift"
            or not isinstance(ahead, str)
            or ahead not in CANDIDATE_AHEAD_VALUES
            or finding.get("lineage_conflict") is not False
            or not isinstance(path, str)
        ):
            raise ParityError(f"unexplained candidate comparator finding: {finding!r}")
        if (
            path not in reviewed_paths
            or path not in base_tree
            or path not in head_tree
        ):
            raise ParityError(
                f"candidate drift is not an exact reviewed byte modification: {path!r}"
            )
        if (
            finding.get("github_sha") != head_tree[path]
            or finding.get("hf_oid") != base_tree[path]
        ):
            raise ParityError(
                f"candidate drift hashes are not bound to the reviewed trees: {path!r}"
            )
        admitted.append(path)

    if len(admitted) != len(set(admitted)):
        raise ParityError("candidate comparator repeated a drift path")
    return sorted(admitted)


def validate_candidate_exit_code(returncode: int, admitted: list[str]) -> None:
    """Bind the comparator process result to the validated report semantics."""

    if type(returncode) is not int:
        raise ParityError("candidate comparator exit code must be an exact integer")
    expected = 1 if admitted else 0
    if returncode != expected:
        raise ParityError(
            "candidate comparator exit/report mismatch: "
            f"expected {expected}, received {returncode}"
        )


def validate_protected_candidate_inputs(
    base_tree: dict[str, str], head_tree: dict[str, str]
) -> None:
    """Prevent a candidate from changing the authority used to admit it."""

    for protected_path in PROTECTED_CANDIDATE_INPUTS:
        base_sha = base_tree.get(protected_path)
        head_sha = head_tree.get(protected_path)
        if (
            not isinstance(base_sha, str)
            or not SHA_RE.fullmatch(base_sha)
            or head_sha != base_sha
        ):
            raise ParityError(
                f"candidate protected admission input is missing or changed: "
                f"{protected_path!r}; "
                "use a dedicated deployment-contract successor"
            )


def github_blob_tree(
    github_repo: str,
    *,
    github_ref: str,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, str]:
    url = (
        f"https://api.github.com/repos/{github_repo}/git/trees/{github_ref}?recursive=1"
    )
    try:
        tree = json.loads(_read_url(url, opener=opener))
    except Exception as exc:
        raise ParityError(f"cannot read exact GitHub tree: {exc}") from exc
    if not isinstance(tree, dict) or tree.get("truncated") is not False:
        raise ParityError("exact GitHub recursive tree is absent or truncated")
    entries = tree.get("tree")
    if not isinstance(entries, list) or not entries:
        raise ParityError("exact GitHub recursive tree contains no entries")

    blobs: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "blob":
            continue
        path = entry.get("path")
        sha = entry.get("sha")
        if not isinstance(path, str) or not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            raise ParityError("exact GitHub tree contains an invalid blob entry")
        if path in blobs:
            raise ParityError(f"exact GitHub tree repeats blob path: {path}")
        blobs[path] = sha
    if not blobs:
        raise ParityError("exact GitHub recursive tree contains no blobs")
    return blobs


def verify_ancestry(
    github_repo: str,
    *,
    base_ref: str,
    github_ref: str,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> None:
    if base_ref == github_ref:
        raise ParityError(
            "candidate head must be a strict descendant of the reviewed protected base"
        )
    url = f"https://api.github.com/repos/{github_repo}/compare/{base_ref}...{github_ref}"
    try:
        comparison = json.loads(_read_url(url, opener=opener))
    except Exception as exc:
        raise ParityError(f"cannot prove exact GitHub ancestry: {exc}") from exc
    if not isinstance(comparison, dict) or comparison.get("status") != "ahead":
        raise ParityError(
            "candidate head is not a strict descendant of the reviewed protected base"
        )


def verify_github_tree_complete(
    github_repo: str,
    *,
    github_ref: str,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> None:
    blobs = github_blob_tree(
        github_repo, github_ref=github_ref, opener=opener
    )
    if ".well-known/security.txt" not in blobs:
        raise ParityError(
            "exact GitHub tree does not contain one dot-prefixed security source"
        )


def run_comparator(
    *,
    tools_script: Path,
    github_repo: str,
    github_ref: str,
    hf_repo: str,
    hf_ref: str,
    report_out: Path,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    # The downloaded comparator is immutable and stdlib-only.  Isolated mode
    # prevents the checkout or ambient Python path from shadowing its imports;
    # bytecode suppression keeps the tools checkout unchanged for later proof.
    command = [
        sys.executable,
        "-I",
        "-B",
        str(tools_script),
        "--github-remote",
        "--github-repo",
        github_repo,
        "--hf-repo",
        hf_repo,
        "--github-ref",
        github_ref,
        "--hf-ref",
        hf_ref,
        "--allow",
        "",
        "--report-out",
        str(report_out),
    ]
    return subprocess.run(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
    )


def verify_leading_dot_copy(
    *,
    github_repo: str,
    github_ref: str,
    hf_repo: str,
    hf_ref: str,
    relative: str = ".well-known/security.txt",
    expected_blob: str | None = None,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    encoded_path = urllib.parse.quote(relative, safe="/")
    github_url = (
        f"https://raw.githubusercontent.com/{github_repo}/{github_ref}/{encoded_path}"
    )
    hf_url = f"https://huggingface.co/spaces/{hf_repo}/resolve/{hf_ref}/{encoded_path}"
    try:
        github_bytes = _read_url(github_url, opener=opener)
        hf_bytes = _read_url(hf_url, opener=opener)
    except Exception as exc:
        raise ParityError(f"cannot read immutable dot-prefixed sources: {exc}") from exc
    if expected_blob is not None:
        require_blob_bytes(relative, github_bytes, expected_blob)
    if github_bytes != hf_bytes:
        raise ParityError(
            "dot-prefixed COPY source drift: "
            f"github={hashlib.sha256(github_bytes).hexdigest()} "
            f"hf={hashlib.sha256(hf_bytes).hexdigest()}"
        )
    return hashlib.sha256(github_bytes).hexdigest()


def require_blob_bytes(path: str, body: bytes, expected: str | None) -> None:
    framed = f"blob {len(body)}\0".encode("ascii") + body
    actual = hashlib.sha1(framed, usedforsecurity=False).hexdigest()
    if expected is None or actual != expected:
        raise ParityError(f"immutable source bytes do not match Git tree: {path}")


def docker_dot_copy_paths(dockerfile: str, tree: dict[str, str]) -> tuple[str, ...]:
    """Derive literal hidden sources; unsupported hidden syntax fails closed.

    The pinned comparator strips initial dots/slashes. Never infer that its
    resulting missing-both warning proves the real hidden source is present.
    Directory/glob/variable hidden sources need a separately reviewed expander.
    """
    paths = set()
    logical = re.sub(r"\\\r?\n", " ", dockerfile)
    for line in logical.splitlines():
        match = re.match(r"^\s*(?:COPY|ADD)\s+(.*)$", line, re.IGNORECASE)
        if not match:
            continue
        rest = match.group(1).strip()
        if re.match(r"--from(?:=|\s)", rest, re.IGNORECASE):
            continue
        while rest.startswith("--"):
            option, _, rest = rest.partition(" ")
            if option.lower().startswith("--from"):
                rest = ""
                break
            if "=" not in option:
                raise ParityError("unsupported COPY option in immutable Dockerfile")
            rest = rest.lstrip()
        if not rest:
            continue
        try:
            values = json.loads(rest) if rest.startswith("[") else shlex.split(rest)
        except (ValueError, json.JSONDecodeError) as exc:
            raise ParityError("cannot parse immutable Dockerfile COPY sources") from exc
        if not isinstance(values, list) or len(values) < 2 or not all(isinstance(v, str) for v in values):
            raise ParityError("invalid immutable Dockerfile COPY sources")
        for source in values[:-1]:
            while source.startswith("./"):
                source = source[2:]
            if not source.startswith("."):
                continue
            if (source in {".", ".."} or any(part in {"", ".", ".."} for part in source.split("/"))
                    or any(character in source for character in "*?[$\\") or source not in tree):
                raise ParityError(f"dot-prefixed COPY source is not one literal tracked file: {source!r}")
            paths.add(source)
    if ".well-known/security.txt" not in paths:
        raise ParityError("immutable Dockerfile does not COPY the required security source")
    return tuple(sorted(paths))


def dot_copy_warnings(paths: tuple[str, ...]) -> list[dict[str, str]]:
    normalized = [path.lstrip("./") for path in paths]
    if not paths or len(set(normalized)) != len(paths):
        raise ParityError("dot-prefixed COPY normalization is empty or ambiguous")
    return [{"kind": "missing-both", "path": path, "severity": "warn"}
            for path in sorted(normalized)]


def runtime_verification_contract(*, github_repo, github_ref, tree, opener):
    """Reuse exact source validators without importing application startup code.

    Every loaded definition is bound to this immutable Git tree. The selected
    functions have no import-time effects; only the explicit verifier invocation
    runs the fixed, bounded GitHub CLI command. No caller module is imported.
    """
    namespace = {"__name__": "immutable_runtime_verification_contract",
                 "json": json, "math": math, "re": re, "os": os,
                 "tempfile": tempfile, "threading": threading, "time": time,
                 "Path": Path, "subprocess": subprocess,
                 "MAX_JSON": 2 * 1024 * 1024, "MAX_FILE": 32 * 1024 * 1024,
                 "REPOSITORY": "szl-holdings/a11oy", "TARGET": "SZLHOLDINGS/a11oy",
                 "SIGNER": RUNTIME_SIGNER,
                 "REQUIRED": {"observer_runtime.py", "szl_runtime_identity.py", "serve.py",
                              "gdw_runtime.py", ".github/scripts/hf-sync.yml"}}
    for path, wanted, constants in (
        ("szl_readiness_artifact.py", {"EvidenceBlocked", "require", "digest", "strict"}, ()),
        ("szl_runtime_identity.py",
         {"marker_document", "validate_binding", "verify_attestation",
          "verification_open", "stop_verifier"},
         ("VERIFIER_TIMEOUT", "VERIFIER_POLL", "VERIFIER_CLEANUP_TIMEOUT", "MAX_VERIFIER_OUTPUT")),
    ):
        raw = _read_url(f"https://raw.githubusercontent.com/{github_repo}/{github_ref}/{path}",
                        opener=opener, max_bytes=128 * 1024)
        require_blob_bytes(path, raw, tree.get(path))
        definitions = [node for node in ast.parse(raw).body
                       if (isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in wanted)
                       or (isinstance(node, ast.Assign) and len(node.targets) == 1
                           and isinstance(node.targets[0], ast.Name)
                           and node.targets[0].id in constants)]
        names = {node.name for node in definitions
                 if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
        if names != wanted or len(definitions) != len(wanted) + len(constants):
            raise ParityError("immutable runtime verification contract is incomplete")
        exec(compile(ast.Module(body=definitions, type_ignores=[]),
                     "<immutable-runtime-verification-contract>", "exec"), namespace)
    return namespace


def verify_derived_runtime_marker(*, github_repo, github_ref, hf_repo, hf_ref, tree, opener):
    """Authenticate derived bytes; never exempt a marker from verification."""
    if (github_repo != "szl-holdings/a11oy" or hf_repo != "SZLHOLDINGS/a11oy"
            or not SHA_RE.fullmatch(github_ref) or not SHA_RE.fullmatch(hf_ref)):
        raise ParityError("runtime marker requires exact canonical repositories and revisions")
    source_root = f"https://raw.githubusercontent.com/{github_repo}/{github_ref}/"
    placeholder = _read_url(source_root + RUNTIME_MARKER, opener=opener, max_bytes=1024)
    require_blob_bytes(RUNTIME_MARKER, placeholder, tree.get(RUNTIME_MARKER))
    if placeholder != RUNTIME_PLACEHOLDER:
        raise ParityError("runtime marker source is not the exact unavailable placeholder")
    workflow_path = ".github/workflows/hf-sync.yml"
    workflow = _read_url(source_root + workflow_path, opener=opener, max_bytes=256 * 1024)
    require_blob_bytes(workflow_path, workflow, tree.get(workflow_path))
    pins = re.findall(r"(?m)^\s*uses:\s*" + re.escape(RUNTIME_SIGNER)
                      + r"@([0-9a-f]{40})\s*$", workflow.decode("utf-8"))
    if len(pins) != 1:
        raise ParityError("runtime marker publisher pin is unavailable or ambiguous")
    raw = _read_url(f"https://huggingface.co/spaces/{hf_repo}/resolve/{hf_ref}/{RUNTIME_MARKER}",
                    opener=opener, max_bytes=1024 * 1024)
    contract = runtime_verification_contract(github_repo=github_repo, github_ref=github_ref,
                                             tree=tree, opener=opener)
    try:
        marker = contract["marker_document"](raw)
        canonical = json.dumps(marker, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        if canonical != raw or marker["publisher_sha"] != pins[0]:
            raise ParityError("runtime marker differs from canonical source or publisher")
        if marker["source_sha"] != github_ref:
            # Honest MEASURED lag: HF still carries an older publisher binding.
            raise ParityError(
                "PUBLICATION_LAG: runtime marker source_sha="
                f"{marker['source_sha']} does not equal protected github_ref="
                f"{github_ref}; pause the Space or dispatch hf-sync.yml with "
                "open_deploy_window=true"
            )
        binding = json.dumps({"schema": "szl.runtime-source-binding/v1", "marker": marker,
                              "hf_revision": hf_ref, "scope": "FINAL_APP_SOURCE_COPY_FILES",
                              "image_attestation": False, "hardware_attestation": False,
                              "execution_authority": False},
                             sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        contract["validate_binding"](binding, marker)
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token or any(character.isspace() for character in token):
            raise ParityError("runtime marker requires the job's GitHub read credential")
        contract["verify_attestation"](binding, marker, token)
    except ParityError:
        raise
    except Exception as exc:
        # Provider and subprocess errors may contain credentials or URLs, so the
        # message is never the exception text. The contract loaded from the
        # immutable tree raises EvidenceBlocked with a fixed upper-case reason
        # code; that code names a decision and carries no URL and no credential,
        # so it is safe to keep, and keeping it is the difference between a
        # diagnosable failure and an opaque one.
        kind = contract.get("EvidenceBlocked")
        code = str(exc) if isinstance(kind, type) and isinstance(exc, kind) else ""
        if re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", code) is None:
            code = type(exc).__name__
        raise ParityError(
            "runtime marker publisher attestation was not verified: " + code
        ) from None
    return {"path": RUNTIME_MARKER, "sha256": hashlib.sha256(raw).hexdigest(),
            "source_placeholder_sha256": hashlib.sha256(placeholder).hexdigest(),
            "binding_sha256": hashlib.sha256(binding).hexdigest(),
            "status": "authenticated-derived", "evidence_class": "REPORTED",
            "source_byte_equality": False, "execution_authority": False,
            "publisher_sha": pins[0], "run_id": marker["run_id"],
            "run_attempt": marker["run_attempt"]}


def _strict_release_document(raw: bytes) -> dict:
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ParityError("release manifest has duplicate keys")
            out[key] = value
        return out
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (UnicodeDecodeError, ValueError):
        raise ParityError("release manifest is not strict JSON") from None
    if not isinstance(value, dict) or value.get("kind") != RELEASE_MANIFEST_KIND:
        raise ParityError("release manifest kind mismatch")
    return value


def _dockerfile_arg_default(dockerfile: str, name: str) -> str:
    values = set()
    for line in dockerfile.splitlines():
        match = re.fullmatch(rf"ARG\s+{re.escape(name)}=(\S+)", line.strip())
        if match:
            values.add(match.group(1).strip("\"'"))
    values.discard("")
    if len(values) != 1:
        raise ParityError(f"release model ARG {name} is not a single pinned default")
    return values.pop()


def _published_manifest(hf_repo, hf_ref, opener):
    raw = _read_url(f"https://huggingface.co/spaces/{hf_repo}/resolve/{hf_ref}/{RELEASE_MANIFEST}",
                    opener=opener, max_bytes=RELEASE_MAX_BYTES)
    document = _strict_release_document(raw)
    if json.dumps(document, indent=2, sort_keys=True).encode() + b"\n" != raw:
        raise ParityError("release manifest is not the publisher's canonical serialization")
    if document.get("status") != "GENERATED":
        raise ParityError("published release manifest is not GENERATED")
    return raw, document


def _await_pr_publication(github_repo, github_ref, hf_repo, *, opener=urllib.request.urlopen,
                          pause=time.sleep, clock=time.monotonic):
    """Preflight only. A stable revision and the full proof are still required."""
    # Keep the eight-sample ceiling. A queued main publish can take several
    # minutes. Reserve at least seven of the job's 15 minutes for checkout,
    # the independent stable revision proof, full byte comparison and upload.
    deadline = clock() + 480
    initial = _space_revision(hf_repo, opener=opener)

    def published(revision):
        _, document = _published_manifest(hf_repo, revision, opener)
        source = document.get("source")
        sha = source.get("git_commit") if isinstance(source, dict) else None
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            raise ParityError("release manifest lacks an exact source commit")
        return sha

    def require_current_base():
        url = f"https://api.github.com/repos/{github_repo}/git/ref/heads/main"
        ref = json.loads(_read_url(url, opener=opener, max_bytes=16 * 1024))
        target = ref.get("object") if isinstance(ref, dict) else None
        if (not isinstance(target, dict) or target.get("type") != "commit"
                or target.get("sha") != github_ref or ref.get("ref") != "refs/heads/main"):
            raise ParityError("PUBLICATION_LAG: cannot confirm PR base is still protected main")

    previous = published(initial)
    if previous == github_ref:
        return initial
    # A newer, unrelated or unprovable publication cannot be explained by lag.
    require_current_base()
    verify_ancestry(github_repo, base_ref=previous, github_ref=github_ref, opener=opener)
    print(f"PUBLICATION_LAG: waiting for {github_ref} after {previous}", file=sys.stderr)
    for delay in (15, 15, 30, 60, 75, 75, 90, 90):
        if clock() + delay >= deadline:
            break
        pause(delay)
        if clock() >= deadline:
            break
        if delay >= 60:
            # Stop polling a superseded base even when the Space is unchanged.
            require_current_base()
            if clock() >= deadline:
                break
        current = _space_revision(hf_repo, opener=opener)
        if current != initial:
            if published(current) != github_ref:
                raise ParityError("PUBLICATION_LAG: next publication is not the exact PR base")
            require_current_base()
            if clock() <= deadline:
                return current
            break
    raise ParityError(f"PUBLICATION_LAG: timed out waiting for protected github_ref={github_ref}")


def _admit_revision(args):
    expected = None
    # Only the base-controlled pull request job can wait. Post-deploy proofs,
    # candidate comparisons and direct CLI invocations remain single-shot.
    if (not args.base_ref and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
            and os.environ.get("GITHUB_JOB") == "hf-module-drift"
            and os.environ.get("SOURCE_REF") == args.github_ref):
        expected = _await_pr_publication(args.github_repo, args.github_ref, args.hf_repo)
    revision = resolve_stable_revision(args.hf_repo)
    if expected is not None and revision != expected:
        raise ParityError("Hugging Face repository moved after publication preflight")
    return revision


def verify_derived_release_manifest(*, github_repo, github_ref, hf_repo, hf_ref, tree, opener):
    """Re-derive every GENERATED release-manifest value from immutable bytes."""
    if not SHA_RE.fullmatch(github_ref) or not SHA_RE.fullmatch(hf_ref):
        raise ParityError("release manifest requires exact canonical revisions")
    source_root = f"https://raw.githubusercontent.com/{github_repo}/{github_ref}/"
    placeholder = _read_url(source_root + RELEASE_MANIFEST, opener=opener, max_bytes=RELEASE_MAX_BYTES)
    require_blob_bytes(RELEASE_MANIFEST, placeholder, tree.get(RELEASE_MANIFEST))
    if _strict_release_document(placeholder).get("status") != "PLACEHOLDER_UNTIL_CI_GENERATED":
        raise ParityError("release manifest source is not the committed placeholder")
    raw, document = _published_manifest(hf_repo, hf_ref, opener)
    source = document.get("source") if isinstance(document.get("source"), dict) else {}
    if source.get("git_commit") != github_ref:
        raise ParityError(
            "PUBLICATION_LAG: release manifest git_commit="
            f"{source.get('git_commit')} does not equal protected github_ref={github_ref}")
    dockerfile = _read_url(source_root + "Dockerfile", opener=opener).decode("utf-8")
    served = _read_url(source_root + RELEASE_SERVED_ARTIFACT, opener=opener)
    require_blob_bytes(RELEASE_SERVED_ARTIFACT, served, tree.get(RELEASE_SERVED_ARTIFACT))
    contract = _read_url(source_root + RELEASE_API_CONTRACT, opener=opener)
    require_blob_bytes(RELEASE_API_CONTRACT, contract, tree.get(RELEASE_API_CONTRACT))
    expected = {
        "served_frontend_sha256": hashlib.sha256(served).hexdigest(),
        "api_contract_sha256": hashlib.sha256(contract).hexdigest(),
        "model_identity": "@".join(_dockerfile_arg_default(dockerfile, n) for n in RELEASE_MODEL_ARGS),
        "deployment_identity": f"{hf_repo}@{github_ref}",
    }
    if document.get("runtime") != expected:
        raise ParityError("release manifest runtime values differ from immutable source derivation")
    return {"path": RELEASE_MANIFEST, "sha256": hashlib.sha256(raw).hexdigest(),
            "status": "authenticated-derived", "source_sha": github_ref,
            "derivation": "release-manifest-recomputed-from-source"}


def verify_docker_dot_copies(
    *, github_repo: str, github_ref: str, hf_repo: str, hf_ref: str,
    tree: dict[str, str], opener: Callable[..., Any] = urllib.request.urlopen,
    derived_artifacts: dict | None = None,
) -> dict[str, str]:
    if "Dockerfile" not in tree:
        raise ParityError("immutable Git tree has no Dockerfile")
    dockerfile = _read_url(
        f"https://raw.githubusercontent.com/{github_repo}/{github_ref}/Dockerfile", opener=opener)
    require_blob_bytes("Dockerfile", dockerfile, tree["Dockerfile"])
    paths = docker_dot_copy_paths(dockerfile.decode("utf-8"), tree)
    dot_copy_warnings(paths)  # Reject normalization collisions before HTTP reads.
    verified = {}
    for path in paths:
        if path == RUNTIME_MARKER:
            proof = verify_derived_runtime_marker(
                github_repo=github_repo, github_ref=github_ref, hf_repo=hf_repo, hf_ref=hf_ref,
                tree=tree, opener=opener)
            verified[path] = proof["sha256"]
            if derived_artifacts is not None:
                derived_artifacts[path] = proof
        elif path == RELEASE_MANIFEST:
            proof = verify_derived_release_manifest(
                github_repo=github_repo, github_ref=github_ref, hf_repo=hf_repo, hf_ref=hf_ref,
                tree=tree, opener=opener)
            verified[path] = proof["sha256"]
            if derived_artifacts is not None:
                derived_artifacts[path] = proof
        else:
            verified[path] = verify_leading_dot_copy(
                github_repo=github_repo, github_ref=github_ref, hf_repo=hf_repo, hf_ref=hf_ref,
                relative=path, expected_blob=tree[path], opener=opener)
    return verified


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tools-script", type=Path, required=True)
    parser.add_argument("--github-repo", required=True)
    parser.add_argument("--base-ref", default="")
    parser.add_argument("--github-ref", required=True)
    parser.add_argument("--hf-repo", required=True)
    parser.add_argument("--report-out", type=Path, required=True)
    args = parser.parse_args(argv)

    evidence = {
        "schema": "szl.hf-repository-parity-failure/v1",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "github_repo": args.github_repo,
        "github_ref": args.github_ref,
        "base_ref": args.base_ref or None,
        "hf_repo": args.hf_repo,
        "immutable_hf_ref": None,
        "status": "blocked",
        "proof_status": "unproved",
        "complete": False,
        "comparators": {},
    }
    try:
        return verify_parity(args, evidence)
    except (OSError, ParityError, subprocess.CalledProcessError, json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        evidence["error_type"] = type(exc).__name__
        evidence["reason"] = str(exc)[:500]
        args.report_out.parent.mkdir(parents=True, exist_ok=True)
        args.report_out.write_text(
            json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        raise


def read_comparator_report(path: Path, evidence: dict, stage: str) -> object:
    """Retain the raw report digest and findings without admitting them as proof."""
    raw = path.read_bytes()
    observed = {"sha256": hashlib.sha256(raw).hexdigest()}
    evidence["comparators"][stage] = observed
    value = json.loads(raw)
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > 32:
            raise ParityError("comparator JSON nesting exceeds evidence bound")
        if isinstance(item, dict):
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
    observed["report"] = value
    return value


def verify_parity(args: argparse.Namespace, evidence: dict) -> int:
    if not SHA_RE.fullmatch(args.github_ref):
        raise ParityError("github-ref must be an exact lowercase 40-character SHA")
    if args.base_ref and not SHA_RE.fullmatch(args.base_ref):
        raise ParityError("base-ref must be an exact lowercase 40-character SHA")
    if args.base_ref and args.base_ref == args.github_ref:
        raise ParityError(
            "candidate head must be a strict descendant of the reviewed protected base"
        )
    if not args.tools_script.is_file():
        raise ParityError("pinned comparator script is absent")

    args.report_out.unlink(missing_ok=True)

    hf_ref = _admit_revision(args)
    evidence["immutable_hf_ref"] = hf_ref
    head_tree = github_blob_tree(args.github_repo, github_ref=args.github_ref)
    derived_artifacts = {}

    if args.base_ref:
        verify_ancestry(
            args.github_repo,
            base_ref=args.base_ref,
            github_ref=args.github_ref,
        )
        base_tree = github_blob_tree(args.github_repo, github_ref=args.base_ref)
        validate_protected_candidate_inputs(base_tree, head_tree)
        dot_copies = verify_docker_dot_copies(
            github_repo=args.github_repo, github_ref=args.base_ref,
            hf_repo=args.hf_repo, hf_ref=hf_ref, tree=base_tree,
            derived_artifacts=derived_artifacts,
        )
        for path in dot_copies:
            if head_tree.get(path) != base_tree[path]:
                raise ParityError(f"candidate changed a guarded dot-prefixed COPY source: {path}")

        with tempfile.TemporaryDirectory() as temporary:
            base_report_path = Path(temporary) / "base-parity.json"
            base_run = run_comparator(
                tools_script=args.tools_script,
                github_repo=args.github_repo,
                github_ref=args.base_ref,
                hf_repo=args.hf_repo,
                hf_ref=hf_ref,
                report_out=base_report_path,
                capture=True,
            )
            try:
                base_report = read_comparator_report(base_report_path, evidence, "protected-base")
                validate_report(
                    base_report,
                    github_repo=args.github_repo,
                    github_ref=args.base_ref,
                    hf_repo=args.hf_repo,
                    hf_ref=hf_ref,
                    guarded_dot_paths=tuple(dot_copies),
                )
            except (OSError, json.JSONDecodeError, ParityError):
                if base_run.stdout:
                    print(base_run.stdout, file=sys.stderr)
                raise
            if base_run.returncode != 0:
                raise ParityError("protected-base comparator exited non-zero")

        with tempfile.TemporaryDirectory() as temporary:
            candidate_report_path = Path(temporary) / "candidate-parity.json"
            candidate_run = run_comparator(
                tools_script=args.tools_script,
                github_repo=args.github_repo,
                github_ref=args.github_ref,
                hf_repo=args.hf_repo,
                hf_ref=hf_ref,
                report_out=candidate_report_path,
                capture=True,
            )
            try:
                report = read_comparator_report(candidate_report_path, evidence, "candidate")
                admitted = validate_candidate_report(
                    report,
                    base_ref=args.base_ref,
                    github_repo=args.github_repo,
                    github_ref=args.github_ref,
                    hf_repo=args.hf_repo,
                    hf_ref=hf_ref,
                    base_tree=base_tree,
                    head_tree=head_tree,
                    expected_files_compared=base_report["files_compared"],
                    guarded_dot_paths=tuple(dot_copies),
                )
            except (OSError, json.JSONDecodeError, ParityError):
                if candidate_run.stdout:
                    print(candidate_run.stdout, file=sys.stderr)
                raise
        validate_candidate_exit_code(candidate_run.returncode, admitted)
        report["admission_status"] = "ok"
        report["base_ref"] = args.base_ref
        report["candidate_changed_path_count"] = sum(
            base_tree.get(path) != head_tree.get(path)
            for path in set(base_tree) | set(head_tree)
        )
        report["review_bound_drift_paths"] = admitted
        report["proof_status"] = "review-bound-candidate-delta"
    else:
        with tempfile.TemporaryDirectory() as temporary:
            strict_report_path = Path(temporary) / "strict-parity.json"
            strict_run = run_comparator(
                tools_script=args.tools_script,
                github_repo=args.github_repo,
                github_ref=args.github_ref,
                hf_repo=args.hf_repo,
                hf_ref=hf_ref,
                report_out=strict_report_path,
                capture=True,
            )
            report = read_comparator_report(strict_report_path, evidence, "strict")
            if strict_run.returncode != 0:
                if strict_run.stdout:
                    print(strict_run.stdout, file=sys.stderr)
                raise ParityError("strict repository comparator exited non-zero")
            dot_copies = verify_docker_dot_copies(
                github_repo=args.github_repo, github_ref=args.github_ref,
                hf_repo=args.hf_repo, hf_ref=hf_ref, tree=head_tree,
                derived_artifacts=derived_artifacts,
            )
            validate_report(
                report,
                github_repo=args.github_repo,
                github_ref=args.github_ref,
                hf_repo=args.hf_repo,
                hf_ref=hf_ref,
                guarded_dot_paths=tuple(dot_copies),
            )
        report["proof_status"] = ("exact-source-and-authenticated-derived"
                                  if derived_artifacts else "exact")

    report["immutable_hf_ref"] = hf_ref
    report["leading_dot_copy"] = {
        "path": ".well-known/security.txt",
        "sha256": dot_copies[".well-known/security.txt"],
        "status": "exact",
    }
    report["leading_dot_copies"] = [
        {"path": path, "sha256": digest, "status": "exact"}
        for path, digest in sorted(dot_copies.items()) if path not in derived_artifacts
    ]
    report["derived_artifacts"] = list(derived_artifacts.values())
    args.report_out.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if args.base_ref:
        print(
            f"HF candidate delta review-bound: base={args.base_ref} "
            f"head={args.github_ref} hf={hf_ref} "
            f"admitted={len(report['review_bound_drift_paths'])}"
        )
        for path in report["review_bound_drift_paths"]:
            print(f"::notice title=Review-bound HF candidate drift::{path}")
    else:
        print(
            f"HF repository source parity verified: github={args.github_ref} "
            f"hf={hf_ref} files={report['files_compared']} authenticated_derived={len(derived_artifacts)}"
        )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ParityError, subprocess.CalledProcessError, json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
