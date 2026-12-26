#!/usr/bin/env python3
"""Executable guards for the source-only Zarf release draft.

GitHub draft-first releases stay unpublished until assets are uploaded and
verified: https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository
OCI manifest digest is the digest of the image manifest bytes, not the config
blob identity: https://github.com/opencontainers/image-spec/blob/main/manifest.md
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = "szl-holdings/a11oy"
IMAGE_TAG = "uds-v0.3.1-rc.1"
GOVERNANCE_TYPES = {"application/vnd.szl.governance-log+json"}
KHIPU_TYPES = {
    "application/vnd.szl.khipu-ingest+json",
    "application/vnd.szl.gate-decision+json",
    "application/vnd.szl.governance-log+json",
}


def as_text(value) -> str:
    """Normalize subprocess output. TimeoutExpired may carry bytes even with text=True."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def run(cmd, env=None, timeout=None):
    if timeout is None:
        timeout = float(os.environ.get("ZARF_GUARD_TIMEOUT", "60"))
    try:
        proc = subprocess.run(cmd, text=True, capture_output=True, env=env, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(
            cmd,
            124,
            as_text(exc.stdout),
            as_text(exc.stderr) + "\ntimeout",
        )
    proc.stdout = as_text(proc.stdout)
    proc.stderr = as_text(proc.stderr)
    return proc


def http_status(text: str) -> int | None:
    for line in text.splitlines():
        if line.upper().startswith("HTTP/"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1])
    return None


def classify_http(status: int | None, body: str, exit_code: int) -> str:
    blob = body.lower()
    if exit_code == 124 or "timeout" in blob or "timed out" in blob:
        return "timeout"
    if status == 429 or "rate limit" in blob or "too many requests" in blob:
        return "rate_limited"
    if status in (401, 403) or "denied" in blob or "forbidden" in blob or "unauthorized" in blob:
        return "denied"
    if status == 404:
        # A 404 can be a denied or hidden resource. It is not authoritative absence
        # until repository read scope has been proven separately.
        return "unverified_404"
    if status == 200 and exit_code == 0:
        return "exists"
    if status is None and exit_code == 0:
        return "exists"
    return "ambiguous"


def classify_registry(exit_code: int, output: str) -> str:
    blob = output.lower()
    if exit_code == 124 or "timeout" in blob or "timed out" in blob:
        return "timeout"
    if "429" in blob or "rate limit" in blob or "too many requests" in blob:
        return "rate_limited"
    if any(token in blob for token in ("401", "403", "unauthorized", "denied", "forbidden")):
        return "denied"
    if exit_code == 0:
        return "exists"
    # Broad "not found" text and bare 404 are not authoritative registry absence.
    if "manifest_unknown" in blob or "name_unknown" in blob or "manifest unknown" in blob:
        return "unverified_404"
    return "ambiguous"


def split_http(text: str) -> tuple[int | None, str, str]:
    status = http_status(text)
    if "\r\n\r\n" in text:
        head, body = text.split("\r\n\r\n", 1)
    elif "\n\n" in text:
        head, body = text.split("\n\n", 1)
    else:
        head, body = text, ""
    return status, head, body


def next_page(headers: str) -> int | None:
    for line in headers.splitlines():
        if line.lower().startswith("link:"):
            for part in line.split(","):
                if 'rel="next"' in part and "page=" in part:
                    frag = part.split("page=", 1)[1]
                    digits = ""
                    for ch in frag:
                        if ch.isdigit():
                            digits += ch
                        else:
                            break
                    if digits:
                        return int(digits)
    return None


def prove_repo_read() -> str:
    """Prove the caller can read this repository before any 404 is treated as absence."""
    proc = run(["gh", "api", "-i", f"repos/{REPO}"])
    combined = as_text(proc.stdout) + "\n" + as_text(proc.stderr)
    status, _head, body = split_http(combined)
    kind = classify_http(status, combined, proc.returncode)
    if status != 200 or proc.returncode != 0:
        if kind == "unverified_404":
            return "ambiguous"
        return kind if kind not in {"exists", "not_found"} else "ambiguous"
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return "ambiguous"
    if data.get("full_name") != REPO:
        return "ambiguous"
    perms = data.get("permissions")
    if isinstance(perms, dict) and not any(perms.get(k) for k in ("pull", "push", "admin", "maintain", "triage")):
        return "denied"
    return "proven"


def paginate(path: str) -> tuple[str, list]:
    page = 1
    items = []
    seen = set()
    while page is not None:
        if page in seen or page > 50:
            return "ambiguous", []
        seen.add(page)
        sep = "&" if "?" in path else "?"
        proc = run(["gh", "api", "-i", f"{path}{sep}per_page=100&page={page}"])
        combined = as_text(proc.stdout) + "\n" + as_text(proc.stderr)
        status, headers, body = split_http(combined)
        kind = classify_http(status, combined, proc.returncode)
        if status != 200 or proc.returncode != 0:
            if kind == "unverified_404":
                return "ambiguous", []
            return (kind if kind != "exists" else "ambiguous"), []
        try:
            chunk = json.loads(body)
        except json.JSONDecodeError:
            return "ambiguous", []
        if not isinstance(chunk, list):
            return "ambiguous", []
        items.extend(chunk)
        page = next_page(headers)
    return "ok", items


def list_releases() -> tuple[str, list]:
    proof = prove_repo_read()
    if proof != "proven":
        return proof, []
    return paginate(f"repos/{REPO}/releases")


def release_assets(release_id: int) -> tuple[str, list]:
    return paginate(f"repos/{REPO}/releases/{release_id}/assets")


def find_release(name: str) -> tuple[str, dict | None]:
    kind, releases = list_releases()
    if kind != "ok":
        return kind, None
    matches = [r for r in releases if r.get("tag_name") == name or r.get("name") == name]
    if len(matches) > 1:
        return "ambiguous", None
    if not matches:
        return "not_found", None
    return "exists", matches[0]


def cmd_classify_release(args) -> int:
    kind, found = find_release(args.name)
    payload = {"kind": kind}
    if found is not None:
        payload["id"] = found.get("id")
        payload["target_commitish"] = found.get("target_commitish")
        payload["draft"] = found.get("draft")
    print(json.dumps(payload))
    return 0 if kind in {"exists", "not_found"} else 2


def cmd_classify_tag(args) -> int:
    proof = prove_repo_read()
    if proof != "proven":
        print(json.dumps({"kind": proof}))
        return 2
    proc = run(["gh", "api", "-i", f"repos/{REPO}/git/ref/tags/{args.name}"])
    combined = as_text(proc.stdout) + "\n" + as_text(proc.stderr)
    status = http_status(combined)
    kind = classify_http(status, combined, proc.returncode)
    if kind == "unverified_404":
        # Repository read was proven, so a tag 404 is absence rather than a hidden denial.
        kind = "not_found"
    print(json.dumps({"kind": kind, "http_status": status}))
    return 0 if kind in {"exists", "not_found"} else 2


def prove_registry_scope() -> str:
    proc = run(["gh", "api", "-i", "orgs/szl-holdings/packages/container/a11oy"])
    combined = as_text(proc.stdout) + "\n" + as_text(proc.stderr)
    status, _head, body = split_http(combined)
    kind = classify_http(status, combined, proc.returncode)
    if status != 200 or proc.returncode != 0:
        if kind in {"denied", "timeout", "rate_limited"}:
            return kind
        return "ambiguous"
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return "ambiguous"
    if data.get("name") not in {"a11oy", None} and "a11oy" not in json.dumps(data):
        return "ambiguous"
    return "proven"


def cmd_classify_registry(args) -> int:
    scope = prove_registry_scope()
    proc = run(["docker", "manifest", "inspect", args.image])
    combined = as_text(proc.stdout) + "\n" + as_text(proc.stderr)
    kind = classify_registry(proc.returncode, combined)
    if kind == "unverified_404":
        kind = "not_found" if scope == "proven" else "ambiguous"
    elif kind == "exists" and scope != "proven":
        # Existence is observable, but absence decisions require scope proof.
        pass
    print(json.dumps({"kind": kind, "scope": scope}))
    return 0 if kind in {"exists", "not_found"} else 2


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()



def source_claims(payload: dict) -> dict:
    found = {}
    stack = [payload]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if key in {"repo_commit", "source_sha", "git_commit", "commit"} and isinstance(value, str):
                    found[key] = value
                elif isinstance(value, (dict, list)):
                    stack.append(value)
                elif key in {"predicate", "data"} and isinstance(value, str):
                    try:
                        decoded = json.loads(base64.b64decode(value))
                    except Exception:
                        try:
                            decoded = json.loads(value)
                        except Exception:
                            decoded = None
                    if isinstance(decoded, (dict, list)):
                        stack.append(decoded)
        elif isinstance(item, list):
            stack.extend(item)
    return found


def decode_payload(envelope: dict) -> dict:
    payload = envelope.get("payload")
    if not isinstance(payload, str) or not payload:
        raise ValueError("DSSE envelope missing payload")
    raw = base64.b64decode(payload)
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("DSSE payload is not a JSON object")
    return data


def receipt_files(root: Path) -> tuple[list[Path], list[Path]]:
    governance = sorted(root.glob("**/governance/*.dsse.json"))
    khipu = sorted(root.glob("**/khipu/*.dsse.json"))
    names = [p.name for p in governance + khipu]
    if len(names) != len(set(names)):
        raise ValueError("duplicate receipt basename would collide when flattened")
    rels = [p.relative_to(root).as_posix() for p in governance + khipu]
    if len(rels) != len(set(rels)):
        raise ValueError("duplicate receipt path")
    return governance, khipu


def verify_one_receipt(path: Path, group: str, identity: str) -> dict:
    envelope = json.loads(path.read_text())
    if envelope.get("_mode") != "SIGSTORE-KEYLESS":
        raise ValueError(f"{path.name}: receipt is not a real Sigstore keyless signature")
    payload_type = envelope.get("payloadType")
    allowed = GOVERNANCE_TYPES if group == "governance" else KHIPU_TYPES
    if payload_type not in allowed:
        raise ValueError(f"{path.name}: unexpected payloadType {payload_type!r}")
    payload = decode_payload(envelope)
    if not payload:
        raise ValueError(f"{path.name}: receipt payload is empty")
    claims = source_claims(payload)
    if not claims:
        raise ValueError(f"{path.name}: signed receipt has no source claim")
    for key, value in claims.items():
        if not isinstance(value, str) or len(value) != 40 or any(ch not in "0123456789abcdef" for ch in value):
            raise ValueError(f"{path.name}: source claim {key} is not a commit SHA")
    if "*" in identity or identity.endswith(".*"):
        raise ValueError("signer identity must be exact, not a pattern")
    verifier = os.environ.get("DSSE_VERIFIER", "scripts/verify_dsse_real.py")
    proc = run([sys.executable, verifier, str(path), "--identity", identity, "--issuer", "https://token.actions.githubusercontent.com"])
    if proc.returncode != 0:
        raise ValueError(f"{path.name}: DSSE signature verification failed: {(proc.stderr or proc.stdout).strip()}")
    rel = path.name if path.parent.name not in {"governance", "khipu"} else f"{path.parent.name}/{path.name}"
    return {
        "path": rel,
        "name": path.name,
        "group": group,
        "role": group,
        "source_identity": identity,
        "source_claims": claims,
        "sha256": sha256_file(path),
        "payloadType": payload_type,
    }


def cmd_verify_receipts(args) -> int:
    root = Path(args.dir)
    try:
        governance, khipu = receipt_files(root)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if not governance or not khipu:
        print("missing required receipt evidence group", file=sys.stderr)
        return 1
    records = []
    try:
        for path in governance:
            records.append(verify_one_receipt(path, "governance", args.identity))
        for path in khipu:
            records.append(verify_one_receipt(path, "khipu", args.identity))
    except (ValueError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if getattr(args, "source_sha", None):
        for item in records:
            claims = item.get("source_claims") or {}
            for key in ("source_sha", "git_commit"):
                if key in claims and claims[key] != args.source_sha:
                    print(f"{item['path']}: signed receipt {key} does not match admitted source", file=sys.stderr)
                    return 1
            if item.get("source_identity") != args.identity:
                print(f"{item['path']}: signer identity mismatch", file=sys.stderr)
                return 1
    expected = Path(args.expected) if args.expected else None
    if expected:
        wanted = json.loads(expected.read_text())
        got = {item["path"]: item["sha256"] for item in records}
        if got != wanted:
            print("receipt hashes do not match the expected receipt identities", file=sys.stderr)
            return 1
    print(json.dumps({"receipts": records}, sort_keys=True))
    return 0


def canonical_manifest(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def cmd_write_manifest(args) -> int:
    receipts = json.loads(Path(args.receipts_json).read_text())["receipts"]
    package = Path(args.package)
    manifest = {
        "schema": "szl.zarf-release-manifest/v1",
        "source_sha": args.source_sha,
        "package_sha256": sha256_file(package),
        "oci_manifest_digest": args.oci_digest,
        "receipts": sorted(receipts, key=lambda item: (item["group"], item["path"])),
    }
    if not str(args.oci_digest).startswith("sha256:") or len(args.oci_digest) != 71:
        print("OCI manifest digest is not a sha256 digest", file=sys.stderr)
        return 1
    if args.config_digest and args.config_digest == args.oci_digest:
        print("refusing to treat image config identity as the OCI manifest digest", file=sys.stderr)
        return 1
    out = Path(args.out)
    out.write_bytes(canonical_manifest(manifest) + b"\n")
    print(sha256_file(out))
    return 0


def cmd_verify_manifest(args) -> int:
    manifest = json.loads(Path(args.manifest).read_text())
    errors = []
    if manifest.get("source_sha") != args.source_sha:
        errors.append("canonical manifest source SHA mismatch")
    if manifest.get("oci_manifest_digest") != args.oci_digest:
        errors.append("canonical manifest OCI digest mismatch")
    if manifest.get("package_sha256") != sha256_file(Path(args.package)):
        errors.append("canonical manifest package digest mismatch")
    receipts = json.loads(Path(args.receipts_json).read_text())["receipts"]
    if manifest.get("receipts") != sorted(receipts, key=lambda item: (item["group"], item["path"])):
        errors.append("canonical manifest receipt hashes mismatch")
    if not args.bundle:
        errors.append("canonical manifest signature bundle is required")
    elif not args.certificate_identity or not args.certificate_oidc_issuer:
        errors.append("exact certificate identity and OIDC issuer are required")
    else:
        proc = run([
            "cosign", "verify-blob",
            "--certificate-identity", args.certificate_identity,
            "--certificate-oidc-issuer", args.certificate_oidc_issuer,
            "--bundle", args.bundle,
            args.manifest,
        ])
        if proc.returncode != 0:
            errors.append("canonical manifest signature verification failed")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("canonical manifest verified")
    return 0


def oci_digest_from_layout(layout: Path) -> str:
    index = json.loads((layout / "index.json").read_text())
    manifests = index.get("manifests") or []
    if len(manifests) != 1:
        raise ValueError(f"expected one OCI manifest, found {len(manifests)}")
    digest = manifests[0]["digest"]
    algo, hexdigest = digest.split(":", 1)
    blob = layout / "blobs" / algo / hexdigest
    actual = hashlib.sha256(blob.read_bytes()).hexdigest()
    if actual != hexdigest:
        raise ValueError("OCI manifest bytes do not match recorded digest")
    return digest


def cmd_oci_digest(args) -> int:
    try:
        digest = oci_digest_from_layout(Path(args.layout))
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    config = None
    if args.config_digest_file:
        config = Path(args.config_digest_file).read_text().strip()
        if config == digest:
            print("OCI manifest digest equals config identity; refusing config digest", file=sys.stderr)
            return 1
    print(digest)
    return 0


def protected_main_sha() -> str:
    """Fetch the live protected main ref from the authenticated GitHub API.

    Cached origin/main and PROTECTED_MAIN_SHA are not used. A test may only
    change the answer by replacing the gh transport on PATH.
    """
    proc = run(["gh", "api", "-i", f"repos/{REPO}/git/ref/heads/main"])
    combined = as_text(proc.stdout) + "\n" + as_text(proc.stderr)
    status, _headers, body = split_http(as_text(proc.stdout))
    kind = classify_http(status, combined, proc.returncode)
    if status != 200 or proc.returncode != 0 or kind != "exists":
        raise RuntimeError(f"authenticated protected main lookup {kind}")
    data = json.loads(body)
    obj = data.get("object") or {}
    sha = obj.get("sha")
    if obj.get("type") not in (None, "commit") or not isinstance(sha, str) or len(sha) != 40:
        raise RuntimeError("protected main ref did not resolve to a commit")
    return sha


def require_protected_main(source: str) -> None:
    ref = os.environ.get("GITHUB_REF")
    if not ref:
        raise RuntimeError("GITHUB_REF is missing; refusing remote effect")
    if ref != "refs/heads/main":
        raise RuntimeError(f"refusing remote effect from {ref}")
    main_sha = protected_main_sha()
    if main_sha != source:
        raise RuntimeError(f"protected main {main_sha} drifted from admitted source {source}")


def resolve_tag_commit(name: str) -> str | None:
    proof = prove_repo_read()
    if proof != "proven":
        raise RuntimeError(f"tag lookup scope {proof}")
    proc = run(["gh", "api", "-i", f"repos/{REPO}/git/ref/tags/{name}"])
    combined = as_text(proc.stdout) + "\n" + as_text(proc.stderr)
    kind = classify_http(http_status(combined), combined, proc.returncode)
    if kind == "unverified_404":
        return None
    if kind != "exists":
        raise RuntimeError(f"tag lookup {kind}")
    _status, _headers, body = split_http(as_text(proc.stdout))
    obj = json.loads(body)["object"]
    sha = obj["sha"]
    kind_obj = obj.get("type")
    seen = set()
    while kind_obj == "tag":
        if sha in seen:
            raise RuntimeError("tag recursion cycle")
        seen.add(sha)
        tagged = run(["gh", "api", f"repos/{REPO}/git/tags/{sha}"])
        if tagged.returncode != 0:
            raise RuntimeError("annotated tag lookup failed")
        nxt = json.loads(as_text(tagged.stdout))["object"]
        sha = nxt["sha"]
        kind_obj = nxt.get("type")
    if kind_obj not in (None, "commit"):
        raise RuntimeError(f"tag resolved to unexpected object {kind_obj}")
    return sha


def local_asset_names(assets: list[Path]) -> set[str]:
    names = [p.name for p in assets]
    if len(names) != len(set(names)):
        raise RuntimeError("duplicate asset basename would collide when flattened")
    return set(names)


def cmd_publish_draft(args) -> int:
    name = args.name
    source = args.source_sha
    assets = sorted(p for p in Path(args.assets_dir).rglob("*") if p.is_file())
    if not assets:
        print("no assets to upload", file=sys.stderr)
        return 1
    try:
        expected_names = local_asset_names(assets)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    manifest_path = Path(args.assets_dir) / "canonical-release-manifest.json"
    if not manifest_path.is_file():
        print("canonical release manifest asset is missing", file=sys.stderr)
        return 1
    try:
        manifest = json.loads(manifest_path.read_text())
        records = asset_records(Path(args.assets_dir))
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if manifest.get("assets") != records:
        print("canonical manifest asset membership or digest mismatch", file=sys.stderr)
        return 1
    bound_names = {item["name"] for item in records}
    required_suffixes = (".sha256", ".dsse.json", ".node.json")
    if not any(name.endswith(".sha256") for name in bound_names):
        print("checksum asset is missing from the complete manifest", file=sys.stderr)
        return 1
    if not any(name.endswith(".dsse.json") for name in bound_names):
        print("receipt asset is missing from the complete manifest", file=sys.stderr)
        return 1

    try:
        require_protected_main(source)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    release_kind, _existing = find_release(name)
    if release_kind == "exists":
        print("release already exists; refusing to clobber", file=sys.stderr)
        return 1
    if release_kind != "not_found":
        print(f"release lookup {release_kind}; refusing write", file=sys.stderr)
        return 1
    try:
        tag_commit = resolve_tag_commit(name)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if tag_commit is None:
        print("required protected tag is absent; refusing to create or publish a tag", file=sys.stderr)
        return 1
    if tag_commit != source:
        print(f"tag points at {tag_commit}, not {source}; refusing retag", file=sys.stderr)
        return 1

    try:
        require_protected_main(source)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    created = run([
        "gh", "release", "create", name,
        "--repo", REPO,
        "--target", source,
        "--draft",
        "--title", f"a11oy {name} draft",
        "--notes", "Draft-first Zarf release. Not published until assets, draft id, and existing tag verify.",
    ])
    if created.returncode != 0:
        print(as_text(created.stderr), file=sys.stderr)
        return 1

    kind, remote = find_release(name)
    if kind != "exists" or remote is None:
        print("draft release id not found after creation; release remains draft", file=sys.stderr)
        return 1
    release_id = remote.get("id")
    if not isinstance(release_id, int):
        print("draft release id is missing; release remains draft", file=sys.stderr)
        return 1
    if remote.get("target_commitish") != source:
        print("draft target_commitish does not match admitted source; release remains draft", file=sys.stderr)
        return 1
    if not remote.get("draft", False):
        print("release became visible before verification; refusing", file=sys.stderr)
        return 1

    try:
        require_protected_main(source)
    except RuntimeError as exc:
        print(f"{exc}; release remains draft", file=sys.stderr)
        return 1
    uploaded = run(["gh", "release", "upload", name, *[str(p) for p in assets], "--repo", REPO])
    if uploaded.returncode != 0:
        print("upload failed; release remains draft", file=sys.stderr)
        return 1

    kind, remote = find_release(name)
    if kind != "exists" or remote is None or remote.get("id") != release_id:
        print("draft release id changed; release remains draft", file=sys.stderr)
        return 1
    if remote.get("target_commitish") != source:
        print("draft target_commitish changed; release remains draft", file=sys.stderr)
        return 1
    if not remote.get("draft", False):
        print("release became visible before verification; refusing", file=sys.stderr)
        return 1
    asset_kind, remote_asset_list = release_assets(release_id)
    if asset_kind != "ok":
        print(f"asset listing {asset_kind}; release remains draft", file=sys.stderr)
        return 1
    remote_assets = {}
    for asset in remote_asset_list:
        asset_name = asset.get("name")
        if asset_name in remote_assets:
            print("duplicate remote asset name; release remains draft", file=sys.stderr)
            return 1
        remote_assets[asset_name] = asset
    if set(remote_assets) != expected_names:
        print("remote asset membership mismatch; release remains draft", file=sys.stderr)
        return 1
    for path in assets:
        asset = remote_assets[path.name]
        local = sha256_file(path)
        remote_digest = (asset.get("digest") or "").removeprefix("sha256:")
        if not remote_digest or remote_digest != local:
            print(f"remote digest mismatch for {path.name}; release remains draft", file=sys.stderr)
            return 1
        downloaded = run(["gh", "release", "download", name, "--repo", REPO, "--pattern", path.name, "--dir", args.download_dir])
        if downloaded.returncode != 0:
            print("remote asset download failed; release remains draft", file=sys.stderr)
            return 1
        got = sha256_file(Path(args.download_dir) / path.name)
        if got != local:
            print(f"downloaded asset digest mismatch for {path.name}; release remains draft", file=sys.stderr)
            return 1

    try:
        tag_commit = resolve_tag_commit(name)
    except RuntimeError as exc:
        print(f"{exc}; release remains draft", file=sys.stderr)
        return 1
    if tag_commit != source:
        print("existing tag commit mismatch or tag absent; release remains draft", file=sys.stderr)
        return 1

    try:
        require_protected_main(source)
    except RuntimeError as exc:
        print(f"{exc}; release remains draft", file=sys.stderr)
        return 1
    published = run([
        "gh", "api", "-X", "PATCH", f"repos/{REPO}/releases/{release_id}",
        "-F", "draft=false", "-F", "prerelease=true",
    ])
    if published.returncode != 0:
        print("publish failed; release remains draft", file=sys.stderr)
        return 1
    readback = run(["gh", "api", f"repos/{REPO}/releases/{release_id}"])
    if readback.returncode != 0:
        print("immutable release id read-back failed", file=sys.stderr)
        return 1
    try:
        final = json.loads(as_text(readback.stdout))
    except json.JSONDecodeError:
        print("immutable release id read-back was not JSON", file=sys.stderr)
        return 1
    if final.get("id") != release_id:
        print("read-back release id mismatch", file=sys.stderr)
        return 1
    if final.get("draft", True):
        print("read-back still draft", file=sys.stderr)
        return 1
    if final.get("target_commitish") != source:
        print("read-back target_commitish mismatch", file=sys.stderr)
        return 1
    print(json.dumps({"published": True, "release_id": release_id, "target_commitish": source}))
    return 0


def blob_bytes(layout: Path, digest: str) -> bytes:
    algo, hexdigest = digest.split(":", 1)
    data = (layout / "blobs" / algo / hexdigest).read_bytes()
    if hashlib.sha256(data).hexdigest() != hexdigest:
        raise ValueError(f"blob {digest} does not match its digest")
    return data


def oci_members(layout: Path) -> dict[str, bytes]:
    digest = oci_digest_from_layout(layout)
    manifest = blob_bytes(layout, digest)
    parsed = json.loads(manifest)
    members = {"manifest": manifest, "config": blob_bytes(layout, parsed["config"]["digest"])}
    for index, layer in enumerate(parsed.get("layers") or []):
        members[f"layer:{index}"] = blob_bytes(layout, layer["digest"])
    return members


def cmd_oci_equivalent(args) -> int:
    try:
        local = oci_members(Path(args.layout))
        remote = oci_members(Path(args.remote_layout))
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if local.keys() != remote.keys():
        print("OCI member set differs", file=sys.stderr)
        return 1
    for key in local:
        if local[key] != remote[key]:
            print(f"OCI {key} bytes differ", file=sys.stderr)
            return 1
    print(json.dumps({"equivalent": True, "members": sorted(local)}))
    return 0


def extract_embedded_oci(package: Path, dest: Path) -> Path:
    import tarfile
    import tempfile
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if package.name.endswith('.zst'):
            proc = run(['tar', '--zstd', '-xf', str(package), '-C', str(root)], timeout=120)
            if proc.returncode != 0:
                raise ValueError('failed to extract zstd Zarf package: ' + as_text(proc.stderr).strip())
        else:
            with tarfile.open(package, 'r:*') as archive:
                archive.extractall(root)
        layouts = []
        for index in root.rglob('index.json'):
            if (index.parent / 'blobs').is_dir():
                layouts.append(index.parent)
        if not layouts:
            for image_tar in list(root.rglob('*.tar')):
                nested = image_tar.parent / (image_tar.name + '.d')
                nested.mkdir(exist_ok=True)
                try:
                    with tarfile.open(image_tar, 'r:*') as archive:
                        archive.extractall(nested)
                except tarfile.TarError:
                    continue
                if (nested / 'index.json').exists() and (nested / 'blobs').is_dir():
                    layouts.append(nested)
        if len(layouts) != 1:
            raise ValueError(f'expected one embedded OCI layout, found {len(layouts)}')
        layout = layouts[0]
        for item in layout.rglob('*'):
            target = dest / item.relative_to(layout)
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(item.read_bytes())
    return dest


def cmd_embedded_oci(args) -> int:
    import tarfile
    try:
        extract_embedded_oci(Path(args.package), Path(args.out))
        digest = oci_digest_from_layout(Path(args.out))
        oci_members(Path(args.out))
    except (ValueError, OSError, KeyError, json.JSONDecodeError, tarfile.TarError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(digest)
    return 0


def asset_records(directory: Path) -> list[dict]:
    records = []
    names = []
    for path in sorted(p for p in directory.rglob('*') if p.is_file()):
        if path.name in {"canonical-release-manifest.json", "canonical-release-manifest.json.sigstore.json"}:
            continue
        names.append(path.name)
        records.append({'name': path.name, 'path': path.relative_to(directory).as_posix(), 'sha256': sha256_file(path)})
    if len(names) != len(set(names)):
        raise ValueError('duplicate asset basename would collide when flattened')
    return records


def cmd_bind_assets(args) -> int:
    manifest_path = Path(args.manifest)
    try:
        manifest = json.loads(manifest_path.read_text())
        records = asset_records(Path(args.assets_dir))
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    manifest['assets'] = records
    manifest_path.write_bytes(canonical_manifest(manifest) + b'\n')
    print(json.dumps({'assets': len(records)}))
    return 0


def cmd_verify_assets(args) -> int:
    try:
        manifest = json.loads(Path(args.manifest).read_text())
        records = asset_records(Path(args.assets_dir))
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    expected = manifest.get('assets')
    if not isinstance(expected, list):
        print('canonical manifest does not bind the complete asset set', file=sys.stderr)
        return 1
    if expected != records:
        print('canonical manifest asset membership or digest mismatch', file=sys.stderr)
        return 1
    print('complete asset set verified')
    return 0


def cmd_plan_only(args) -> int:
    # Plan-only validates local inputs and performs no remote writes.
    required = [Path(p) for p in args.require]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        print("plan-only missing local inputs: " + ", ".join(missing), file=sys.stderr)
        return 1
    print(json.dumps({"mode": "plan-only", "remote_writes": 0}))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("classify-release")
    p.add_argument("--name", required=True)
    p.set_defaults(func=cmd_classify_release)

    p = sub.add_parser("classify-tag")
    p.add_argument("--name", required=True)
    p.set_defaults(func=cmd_classify_tag)

    p = sub.add_parser("classify-registry")
    p.add_argument("--image", required=True)
    p.set_defaults(func=cmd_classify_registry)

    p = sub.add_parser("verify-receipts")
    p.add_argument("--dir", required=True)
    p.add_argument("--identity", required=True)
    p.add_argument("--source-sha")
    p.add_argument("--expected")
    p.set_defaults(func=cmd_verify_receipts)

    p = sub.add_parser("write-manifest")
    p.add_argument("--package", required=True)
    p.add_argument("--source-sha", required=True)
    p.add_argument("--oci-digest", required=True)
    p.add_argument("--config-digest")
    p.add_argument("--receipts-json", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_write_manifest)

    p = sub.add_parser("verify-manifest")
    p.add_argument("--manifest", required=True)
    p.add_argument("--package", required=True)
    p.add_argument("--source-sha", required=True)
    p.add_argument("--oci-digest", required=True)
    p.add_argument("--receipts-json", required=True)
    p.add_argument("--bundle")
    p.add_argument("--certificate-identity", required=True)
    p.add_argument("--certificate-oidc-issuer", required=True)
    p.set_defaults(func=cmd_verify_manifest)

    p = sub.add_parser("oci-digest")
    p.add_argument("--layout", required=True)
    p.add_argument("--config-digest-file")
    p.set_defaults(func=cmd_oci_digest)

    p = sub.add_parser("publish-draft")
    p.add_argument("--name", required=True)
    p.add_argument("--source-sha", required=True)
    p.add_argument("--assets-dir", required=True)
    p.add_argument("--download-dir", required=True)
    p.set_defaults(func=cmd_publish_draft)

    p = sub.add_parser("embedded-oci")
    p.add_argument("--package", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_embedded_oci)

    p = sub.add_parser("oci-equivalent")
    p.add_argument("--layout", required=True)
    p.add_argument("--remote-layout", required=True)
    p.set_defaults(func=cmd_oci_equivalent)

    p = sub.add_parser("bind-assets")
    p.add_argument("--manifest", required=True)
    p.add_argument("--assets-dir", required=True)
    p.set_defaults(func=cmd_bind_assets)

    p = sub.add_parser("verify-assets")
    p.add_argument("--manifest", required=True)
    p.add_argument("--assets-dir", required=True)
    p.set_defaults(func=cmd_verify_assets)

    p = sub.add_parser("plan-only")
    p.add_argument("--require", action="append", default=[])
    p.set_defaults(func=cmd_plan_only)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
