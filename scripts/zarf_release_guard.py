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


def run(cmd, env=None, timeout=60):
    try:
        return subprocess.run(cmd, text=True, capture_output=True, env=env, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        proc = subprocess.CompletedProcess(cmd, 124, exc.stdout or "", (exc.stderr or "") + "\ntimeout")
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
        return "not_found"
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
    if any(token in blob for token in ("manifest_unknown", "name_unknown", "manifest unknown")):
        return "not_found"
    if "404" in blob and "not found" in blob and not any(token in blob for token in ("401", "403")):
        return "not_found"
    return "ambiguous"


def cmd_classify_release(args) -> int:
    proc = run(["gh", "api", "-i", f"repos/{REPO}/releases/tags/{args.name}"])
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    status = http_status(combined)
    kind = classify_http(status, combined, proc.returncode)
    # Draft releases are not always visible by tag. If tag lookup is a verified
    # 404, list releases and match the draft by name without treating errors as absence.
    if kind == "not_found":
        listed = run(["gh", "api", "-i", f"repos/{REPO}/releases?per_page=100"])
        listed_text = (listed.stdout or "") + "\n" + (listed.stderr or "")
        listed_status = http_status(listed_text)
        listed_kind = classify_http(listed_status, listed_text, listed.returncode)
        if listed_kind != "exists":
            kind = listed_kind if listed_kind != "not_found" else "ambiguous"
        else:
            body = listed.stdout.split("\n\n", 1)[-1]
            try:
                releases = json.loads(body)
            except json.JSONDecodeError:
                kind = "ambiguous"
            else:
                matches = [r for r in releases if r.get("tag_name") == args.name or r.get("name") == args.name]
                kind = "exists" if matches else "not_found"
    print(json.dumps({"kind": kind, "http_status": status}))
    return 0 if kind in {"exists", "not_found"} else 2


def cmd_classify_tag(args) -> int:
    proc = run(["gh", "api", "-i", f"repos/{REPO}/git/ref/tags/{args.name}"])
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    status = http_status(combined)
    kind = classify_http(status, combined, proc.returncode)
    print(json.dumps({"kind": kind, "http_status": status}))
    return 0 if kind in {"exists", "not_found"} else 2


def cmd_classify_registry(args) -> int:
    proc = run(["docker", "manifest", "inspect", args.image])
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    kind = classify_registry(proc.returncode, combined)
    print(json.dumps({"kind": kind}))
    return 0 if kind in {"exists", "not_found"} else 2


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
    return governance, khipu


def verify_one_receipt(path: Path, group: str, identity: str) -> dict:
    envelope = json.loads(path.read_text())
    if envelope.get("_mode") != "SIGSTORE-KEYLESS":
        raise ValueError(f"{path.name}: receipt is not a real Sigstore keyless signature")
    payload_type = envelope.get("payloadType")
    allowed = GOVERNANCE_TYPES if group == "governance" else KHIPU_TYPES
    if payload_type not in allowed:
        # Khipu payload types vary; require a typed payloadType string and reject empty.
        if group == "khipu" and isinstance(payload_type, str) and payload_type.startswith("application/"):
            pass
        else:
            raise ValueError(f"{path.name}: unexpected payloadType {payload_type!r}")
    payload = decode_payload(envelope)
    if not payload:
        raise ValueError(f"{path.name}: receipt payload is empty")
    verifier = os.environ.get("DSSE_VERIFIER", "scripts/verify_dsse_real.py")
    proc = run([sys.executable, verifier, str(path), "--identity", identity, "--issuer", "https://token.actions.githubusercontent.com"])
    if proc.returncode != 0:
        raise ValueError(f"{path.name}: DSSE signature verification failed: {(proc.stderr or proc.stdout).strip()}")
    return {
        "path": path.name,
        "group": group,
        "sha256": sha256_file(path),
        "payloadType": payload_type,
    }


def cmd_verify_receipts(args) -> int:
    root = Path(args.dir)
    governance, khipu = receipt_files(root)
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
    if args.bundle:
        proc = run(["cosign", "verify-blob", "--bundle", args.bundle, args.manifest])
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


def release_json(name: str) -> dict:
    proc = run(["gh", "api", f"repos/{REPO}/releases?per_page=100"])
    if proc.returncode != 0:
        raise RuntimeError("release list failed")
    releases = json.loads(proc.stdout)
    for item in releases:
        if item.get("tag_name") == name:
            return item
    raise RuntimeError("draft release not found after creation")


def resolve_tag_commit(name: str) -> str | None:
    proc = run(["gh", "api", "-i", f"repos/{REPO}/git/ref/tags/{name}"])
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    kind = classify_http(http_status(combined), combined, proc.returncode)
    if kind == "not_found":
        return None
    if kind != "exists":
        raise RuntimeError(f"tag lookup {kind}")
    body = proc.stdout.split("\n\n", 1)[-1]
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
        nxt = json.loads(tagged.stdout)["object"]
        sha = nxt["sha"]
        kind_obj = nxt.get("type")
    if kind_obj not in (None, "commit"):
        raise RuntimeError(f"tag resolved to unexpected object {kind_obj}")
    return sha


def cmd_publish_draft(args) -> int:
    name = args.name
    source = args.source_sha
    assets = sorted(Path(args.assets_dir).iterdir())
    assets = [p for p in assets if p.is_file()]
    if not assets:
        print("no assets to upload", file=sys.stderr)
        return 1

    # Re-check admission immediately before any write.
    release_kind = json.loads(subprocess.check_output([sys.executable, __file__, "classify-release", "--name", name], text=True))["kind"]
    if release_kind == "exists":
        print("release already exists; refusing to clobber", file=sys.stderr)
        return 1
    if release_kind != "not_found":
        print(f"release lookup {release_kind}; refusing write", file=sys.stderr)
        return 1
    tag_commit = resolve_tag_commit(name)
    if tag_commit is not None and tag_commit != source:
        print(f"tag points at {tag_commit}, not {source}; refusing retag", file=sys.stderr)
        return 1

    created = run([
        "gh", "release", "create", name,
        "--repo", REPO,
        "--target", source,
        "--draft",
        "--title", f"a11oy {name} draft",
        "--notes", "Draft-first Zarf release. Not published until assets and tag commit verify.",
    ])
    if created.returncode != 0:
        print(created.stderr, file=sys.stderr)
        return 1

    uploaded = run(["gh", "release", "upload", name, *[str(p) for p in assets], "--repo", REPO])
    if uploaded.returncode != 0:
        print("upload failed; release remains draft", file=sys.stderr)
        return 1

    remote = release_json(name)
    if not remote.get("draft", False):
        print("release became visible before verification; refusing", file=sys.stderr)
        return 1
    remote_assets = {a["name"]: a for a in remote.get("assets", [])}
    expected_names = {p.name for p in assets}
    if set(remote_assets) != expected_names:
        print("remote asset membership mismatch; release remains draft", file=sys.stderr)
        return 1
    for path in assets:
        asset = remote_assets[path.name]
        local = sha256_file(path)
        remote_digest = (asset.get("digest") or "").removeprefix("sha256:")
        if remote_digest and remote_digest != local:
            print(f"remote digest mismatch for {path.name}; release remains draft", file=sys.stderr)
            return 1
        downloaded = run(["gh", "release", "download", name, "--repo", REPO, "--pattern", path.name, "--dir", args.download_dir])
        # --clobber here only overwrites the local download directory, never a release asset.
        if downloaded.returncode != 0:
            print("remote asset download failed; release remains draft", file=sys.stderr)
            return 1
        got = sha256_file(Path(args.download_dir) / path.name)
        if got != local:
            print(f"downloaded asset digest mismatch for {path.name}; release remains draft", file=sys.stderr)
            return 1

    tag_commit = resolve_tag_commit(name)
    if tag_commit is not None and tag_commit != source:
        print("draft tag commit mismatch; release remains draft", file=sys.stderr)
        return 1

    published = run(["gh", "release", "edit", name, "--repo", REPO, "--draft=false", "--prerelease"])
    if published.returncode != 0:
        print("publish failed; release remains draft", file=sys.stderr)
        return 1
    tag_commit = resolve_tag_commit(name)
    if tag_commit != source:
        print(f"published tag resolves to {tag_commit}, not {source}", file=sys.stderr)
        return 1
    print("published verified draft")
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

    p = sub.add_parser("plan-only")
    p.add_argument("--require", action="append", default=[])
    p.set_defaults(func=cmd_plan_only)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
