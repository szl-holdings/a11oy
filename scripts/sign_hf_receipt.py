#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Keyless-sign one file pinned at an immutable Hugging Face revision.

Three subcommands, run in order by .github/workflows/sign-hf-receipt.yml:

  fetch   download exactly one file from an SZLHOLDINGS repository at a 40-hex
          commit revision, bounded in size
  sign    refuse unless the bytes match the expected sha256, then mint a real
          Sigstore keyless DSSE envelope over a canonical subject that names the
          repository, revision, path, file sha256 and the signing workflow
  verify  re-verify the Fulcio chain, Rekor inclusion and DSSE signature against
          the pinned workflow identity, then require the signed subject to match
          the file and its location byte for byte

What a signature here attests: this workflow, on main, fetched these exact
bytes from that immutable revision. It does not attest that the file's
contents are true, that any training or evaluation happened as the file says,
or any SLSA level beyond L1. Outside a CI context with an ambient OIDC token,
`sign` refuses (exit 2) and never writes a placeholder.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

SUBJECT_SCHEMA = "szl.hf-receipt-file-subject/v1"
PAYLOAD_TYPE = "application/vnd.szl.hf-receipt-file-subject+json"
IN_TOTO_PAYLOAD_TYPE = "application/vnd.in-toto+json"
IN_TOTO_STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
GOVERNANCE_PREDICATE_TYPE = "https://szl-holdings.dev/attestations/governance-receipt/v1"
OIDC_ISSUER = "https://token.actions.githubusercontent.com"
HF_HOST = "huggingface.co"
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_RECEIPT_BYTES = 32 * 1024 * 1024
MAX_PROTOBUF_INT64 = (1 << 63) - 1
CLAIM = (
    "Attests only that the signing workflow fetched these exact bytes from this "
    "immutable Hugging Face revision. Does not attest that the contents are true, "
    "that any training or evaluation happened as described, or any SLSA level beyond L1."
)

_REPO_RE = re.compile(r"SZLHOLDINGS/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
_REVISION_RE = re.compile(r"[0-9a-f]{40}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_PATH_RE = re.compile(r"[A-Za-z0-9._=+-]+(/[A-Za-z0-9._=+-]+)*")
_REPO_TYPES = ("dataset", "model")


class Refusal(Exception):
    """An input or check that must stop the run before anything is signed."""


def validate_location(repo_type: str, repo: str, revision: str, path: str) -> None:
    if repo_type not in _REPO_TYPES:
        raise Refusal(f"repo_type must be one of {_REPO_TYPES}")
    if not _REPO_RE.fullmatch(repo) or repo.endswith(".") or ".." in repo:
        raise Refusal("repo must be SZLHOLDINGS/<name> with a plain name")
    if not _REVISION_RE.fullmatch(revision):
        raise Refusal("revision must be a full 40-character lowercase commit id, not a branch")
    if len(path) > 300 or not _PATH_RE.fullmatch(path):
        raise Refusal("path must be a relative file path of plain characters")
    if any(seg in (".", "..") or seg.startswith(".") for seg in path.split("/")):
        raise Refusal("path segments may not be '.' or '..' or start with '.'")


def validate_sha256(value: str) -> None:
    if not _SHA256_RE.fullmatch(value):
        raise Refusal("sha256 must be 64 lowercase hex characters")


def hf_uri(repo_type: str, repo: str, revision: str, path: str) -> str:
    return f"hf://{repo_type}s/{repo}@{revision}/{path}"


def resolve_url(repo_type: str, repo: str, revision: str, path: str) -> str:
    validate_location(repo_type, repo, revision, path)
    prefix = "datasets/" if repo_type == "dataset" else ""
    return f"https://{HF_HOST}/{prefix}{repo}/resolve/{revision}/{urllib.parse.quote(path)}"


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise Refusal("refusing a redirect away from https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, out: Path, *, max_bytes: int = MAX_FILE_BYTES, opener=None) -> tuple[str, int]:
    """Stream url to out, refusing anything over max_bytes. Returns (sha256, size)."""
    opener = opener or urllib.request.build_opener(_HttpsOnlyRedirects)
    digest = hashlib.sha256()
    size = 0
    out.parent.mkdir(parents=True, exist_ok=True)
    with opener.open(urllib.request.Request(url, headers={"User-Agent": "szl-hf-receipt-signer"}), timeout=60) as resp:
        with open(out, "xb") as fh:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    fh.close()
                    out.unlink()
                    raise Refusal(f"file is larger than {max_bytes} bytes")
                digest.update(chunk)
                fh.write(chunk)
    return digest.hexdigest(), size


def read_bounded(path: Path, max_bytes: int) -> bytes:
    if not path.is_file() or path.is_symlink():
        raise Refusal(f"{path} is not a regular file")
    with open(path, "rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise Refusal(f"{path} is larger than {max_bytes} bytes")
    return data


def subject_payload(
    *, repo_type: str, repo: str, revision: str, path: str, file_bytes: bytes,
    workflow_identity: str, github_repository: str, source_revision: str,
) -> bytes:
    """Canonical bytes that get signed. Deterministic, so verify can rebuild them."""
    validate_location(repo_type, repo, revision, path)
    if not _REVISION_RE.fullmatch(source_revision):
        raise Refusal("source_revision must be a full 40-character commit id")
    subject = {
        "schemaVersion": SUBJECT_SCHEMA,
        "hf": {"repo_type": repo_type, "repo": repo, "revision": revision, "path": path,
               "uri": hf_uri(repo_type, repo, revision, path)},
        "file": {"sha256": hashlib.sha256(file_bytes).hexdigest(), "size_bytes": len(file_bytes)},
        "signer": {"workflow_identity": workflow_identity, "github_repository": github_repository,
                   "source_revision": source_revision, "oidc_issuer": OIDC_ISSUER},
        "claim": CLAIM,
    }
    return json.dumps(subject, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def load_envelope(path: Path) -> dict:
    raw = read_bounded(path, MAX_RECEIPT_BYTES)
    try:
        envelope = json.loads(raw, object_pairs_hook=_no_duplicates)
    except (ValueError, UnicodeDecodeError) as exc:
        raise Refusal("receipt is not valid duplicate-free UTF-8 JSON") from exc
    if not isinstance(envelope, dict):
        raise Refusal("receipt root must be a JSON object")
    return envelope


def _protobuf_nonnegative_int64(value: object, *, field: str) -> int:
    if isinstance(value, bool):
        raise Refusal(f"invalid {field}")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal() and not (len(value) > 1 and value.startswith("0")):
        parsed = int(value, 10)
    else:
        raise Refusal(f"invalid {field}")
    if parsed < 0 or parsed > MAX_PROTOBUF_INT64:
        raise Refusal(f"invalid {field}")
    return parsed


def rekor_log_index(envelope: dict) -> int:
    entries = (((envelope.get("_sigstore") or {}).get("bundle") or {})
               .get("verificationMaterial", {}).get("tlogEntries", []))
    if not isinstance(entries, list) or len(entries) != 1:
        raise Refusal("bundle must contain exactly one Rekor entry")
    return _protobuf_nonnegative_int64(entries[0].get("logIndex"), field="Rekor log index")


def check_binding(envelope: dict, expected_payload: bytes, expected_subject_name: str) -> None:
    """Require the bundle that Sigstore verified to sign exactly expected_payload."""
    bundled = ((envelope.get("_sigstore") or {}).get("bundle") or {}).get("dsseEnvelope")
    if not isinstance(bundled, dict):
        raise Refusal("receipt has no bundled DSSE envelope")
    for field in ("payloadType", "payload", "signatures"):
        if envelope.get(field) != bundled.get(field):
            raise Refusal(f"outer {field} does not match the verified bundle")
    if bundled.get("payloadType") != IN_TOTO_PAYLOAD_TYPE:
        raise Refusal("bundled payload is not an in-toto statement")
    try:
        statement = json.loads(base64.b64decode(bundled["payload"], validate=True), object_pairs_hook=_no_duplicates)
    except (KeyError, ValueError, TypeError) as exc:
        raise Refusal("bundled payload is not a valid statement") from exc
    if not isinstance(statement, dict) or statement.get("_type") != IN_TOTO_STATEMENT_TYPE:
        raise Refusal("statement has the wrong in-toto type")
    if statement.get("predicateType") != GOVERNANCE_PREDICATE_TYPE:
        raise Refusal("statement has the wrong predicate type")
    predicate = statement.get("predicate") or {}
    if predicate.get("dsse_payload_type") != PAYLOAD_TYPE:
        raise Refusal("predicate has the wrong payload type")
    try:
        signed = base64.b64decode(predicate["payload_b64"], validate=True)
    except (KeyError, ValueError, TypeError) as exc:
        raise Refusal("predicate has no valid payload") from exc
    if signed != expected_payload:
        raise Refusal("signed subject does not match this file, location and signer")
    subjects = statement.get("subject") or []
    if len(subjects) != 1:
        raise Refusal("statement must have exactly one subject")
    if subjects[0].get("name") != expected_subject_name:
        raise Refusal("statement subject name does not match the file location")
    if (subjects[0].get("digest") or {}).get("sha256") != hashlib.sha256(expected_payload).hexdigest():
        raise Refusal("statement subject digest does not match the signed subject")


def _location_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--repo-type", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--revision", required=True)
    ap.add_argument("--path", required=True)


def _signer_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--file", required=True)
    ap.add_argument("--identity", required=True)
    ap.add_argument("--github-repository", required=True)
    ap.add_argument("--source-revision", required=True)


def cmd_fetch(a) -> int:
    url = resolve_url(a.repo_type, a.repo, a.revision, a.path)
    digest, size = fetch(url, Path(a.out))
    print(f"[hf-sign] fetched {hf_uri(a.repo_type, a.repo, a.revision, a.path)} size={size} sha256={digest}")
    return 0


def cmd_sign(a) -> int:
    validate_sha256(a.sha256)
    data = read_bounded(Path(a.file), MAX_FILE_BYTES)
    actual = hashlib.sha256(data).hexdigest()
    if actual != a.sha256:
        raise Refusal(f"sha256 mismatch: expected {a.sha256}, fetched {actual}")
    payload = subject_payload(
        repo_type=a.repo_type, repo=a.repo, revision=a.revision, path=a.path, file_bytes=data,
        workflow_identity=a.identity, github_repository=a.github_repository, source_revision=a.source_revision,
    )
    from szl_formulas import DsseSigningUnavailable, dsse_envelope_real

    try:
        envelope = dsse_envelope_real(payload, PAYLOAD_TYPE,
                                      subject_name=hf_uri(a.repo_type, a.repo, a.revision, a.path))
    except DsseSigningUnavailable as exc:
        print(f"[hf-sign] REFUSING to fabricate a signature: {exc}", file=sys.stderr)
        return 2
    if envelope.get("_mode") != "SIGSTORE-KEYLESS":
        print("[hf-sign] REFUSING: signer did not return a keyless envelope", file=sys.stderr)
        return 2
    index = rekor_log_index(envelope)
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{hashlib.sha256(payload).hexdigest()}.dsse.json"
    with open(out, "x", encoding="utf-8") as fh:
        fh.write(json.dumps(envelope, indent=2, sort_keys=True) + "\n")
    print(f"[hf-sign] file_sha256={actual} rekor_log_index={index}")
    print(f"[hf-sign] wrote {out}")
    return 0


def cmd_verify(a) -> int:
    from szl_formulas import verify_dsse_real

    envelope = load_envelope(Path(a.envelope))
    if envelope.get("_mode") != "SIGSTORE-KEYLESS":
        raise Refusal("receipt is not a real Sigstore keyless envelope")
    verify_dsse_real(envelope, identity=a.identity, issuer=a.issuer)
    index = rekor_log_index(envelope)
    data = read_bounded(Path(a.file), MAX_FILE_BYTES)
    payload = subject_payload(
        repo_type=a.repo_type, repo=a.repo, revision=a.revision, path=a.path, file_bytes=data,
        workflow_identity=a.identity, github_repository=a.github_repository, source_revision=a.source_revision,
    )
    check_binding(envelope, payload, hf_uri(a.repo_type, a.repo, a.revision, a.path))
    print(f"[hf-sign] VERIFIED {hf_uri(a.repo_type, a.repo, a.revision, a.path)}")
    print(f"[hf-sign] file_sha256={hashlib.sha256(data).hexdigest()} rekor_log_index={index}")
    print(f"[hf-sign] identity={a.identity}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    _location_args(f)
    f.add_argument("--out", required=True)
    s = sub.add_parser("sign")
    _location_args(s)
    _signer_args(s)
    s.add_argument("--sha256", required=True)
    s.add_argument("--out-dir", required=True)
    v = sub.add_parser("verify")
    v.add_argument("envelope")
    _location_args(v)
    _signer_args(v)
    v.add_argument("--issuer", default=OIDC_ISSUER)
    a = ap.parse_args(argv)
    try:
        return {"fetch": cmd_fetch, "sign": cmd_sign, "verify": cmd_verify}[a.cmd](a)
    except Refusal as exc:
        print(f"[hf-sign] REFUSE: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # any verification or fetch failure must be loud and non-zero
        print(f"[hf-sign] FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
