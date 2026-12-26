"""Entry-point tests for scripts/zarf_release_guard.py using mock CLIs."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "scripts" / "zarf_release_guard.py"
SOURCE = "56d7224119b74ce5ecaf85cd5a414a98161296d4"
OTHER = "82e0062c9677195cadc5f3e52c4b287db8f706ad"
OCI = "sha256:" + ("11" * 32)
CONFIG = "sha256:" + ("22" * 32)


def write_exec(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def envelope(payload_type: str, payload: dict, mode: str = "SIGSTORE-KEYLESS") -> dict:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return {
        "payloadType": payload_type,
        "payload": base64.b64encode(raw).decode(),
        "signatures": [{"sig": "c2ln"}],
        "_mode": mode,
    }


class GuardCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.log = self.dir / "calls.log"
        self.env = os.environ.copy()
        self.env["PATH"] = f"{self.bin}:{self.env['PATH']}"
        self.env["MOCK_LOG"] = str(self.log)
        self.env["MOCK_STATE"] = str(self.dir / "state")
        Path(self.env["MOCK_STATE"]).mkdir()
        verifier = self.dir / "verify_dsse_real.py"
        verifier.write_text(
            "import sys\n"
            "from pathlib import Path\n"
            "text = Path(sys.argv[1]).read_text()\n"
            "sys.exit(1 if 'TAMPER' in text else 0)\n"
        )
        self.env["DSSE_VERIFIER"] = str(verifier)

    def tearDown(self):
        self.tmp.cleanup()

    def run_guard(self, *args):
        return subprocess.run(
            [sys.executable, str(GUARD), *args],
            cwd=ROOT,
            env=self.env,
            text=True,
            capture_output=True,
        )

    def install_gh(self, release_mode="missing", upload_fail=False, asset_digest_mismatch=False):
        write_exec(self.bin / "gh", f'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
log = Path(os.environ["MOCK_LOG"])
state = Path(os.environ["MOCK_STATE"])
args = sys.argv[1:]
log.write_text(log.read_text() + " ".join(args) + "\\n" if log.exists() else " ".join(args) + "\\n")
mode = {release_mode!r}
upload_fail = {str(upload_fail)}
mismatch = {str(asset_digest_mismatch)}

def hashlib_sha(path):
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()

def header(code, body):
    sys.stdout.write(f"HTTP/2.0 {{code}} X\\n\\n" + body)
    sys.exit(0 if code == 200 else 1)

if args[:2] == ["api", "-i"] and "/releases/tags/" in args[2]:
    if mode == "missing":
        header(404, '{{"message":"Not Found"}}')
    if mode == "denied":
        header(403, '{{"message":"Resource not accessible by integration"}}')
    if mode == "timeout":
        sys.stderr.write("timeout")
        sys.exit(124)
    if mode == "exists":
        header(200, '{{"tag_name":"uds-v0.3.1-rc.1","draft":false}}')
if args[:2] == ["api", "-i"] and "/releases?" in args[2]:
    releases = []
    draft = state / "draft.json"
    if draft.exists():
        releases.append(json.loads(draft.read_text()))
    header(200, json.dumps(releases))
if args[:1] == ["api"] and "/releases?" in args[1]:
    draft = state / "draft.json"
    print(json.dumps([json.loads(draft.read_text())] if draft.exists() else []))
    sys.exit(0)
if args[:2] == ["api", "-i"] and "/git/ref/tags/" in args[2]:
    tag = state / "tag.json"
    if not tag.exists():
        header(404, '{{"message":"Not Found"}}')
    header(200, tag.read_text())
if args[:2] == ["release", "create"]:
    if "--draft" not in args or "--prerelease" in args:
        sys.stderr.write("release was not created as draft")
        sys.exit(3)
    (state / "draft.json").write_text(json.dumps({{"tag_name": args[2], "draft": True, "assets": []}}))
    sys.exit(0)
if args[:2] == ["release", "upload"]:
    if upload_fail:
        sys.stderr.write("upload failed")
        sys.exit(1)
    draft = json.loads((state / "draft.json").read_text())
    assets = []
    for item in args[3:]:
        if item.startswith("--"):
            break
        p = Path(item)
        digest = hashlib_sha(p)
        if mismatch:
            digest = "00" * 32
        assets.append({{"name": p.name, "digest": "sha256:" + digest}})
        (state / ("asset-" + p.name)).write_bytes(p.read_bytes())
    draft["assets"] = assets
    (state / "draft.json").write_text(json.dumps(draft))
    sys.exit(0)
if args[:2] == ["release", "download"]:
    pattern = args[args.index("--pattern") + 1]
    dest = Path(args[args.index("--dir") + 1])
    dest.mkdir(parents=True, exist_ok=True)
    (dest / pattern).write_bytes((state / ("asset-" + pattern)).read_bytes())
    sys.exit(0)
if args[:2] == ["release", "edit"]:
    draft = json.loads((state / "draft.json").read_text())
    if "--draft=false" in args:
        draft["draft"] = False
        (state / "tag.json").write_text(json.dumps({{"object": {{"type": "commit", "sha": os.environ.get("MOCK_TAG_SHA", "{SOURCE}")}}}}))
    (state / "draft.json").write_text(json.dumps(draft))
    sys.exit(0)
sys.stderr.write("unexpected gh " + " ".join(args))
sys.exit(9)

def hashlib_sha(path):
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()
''')

    def prepare_assets(self):
        assets = self.dir / "assets"
        assets.mkdir()
        (assets / "package.tar.zst").write_bytes(b"package-bytes")
        (assets / "canonical-release-manifest.json").write_text("{}\n")
        downloads = self.dir / "downloads"
        downloads.mkdir()
        return assets, downloads

    def test_publish_creates_draft_then_publishes(self):
        self.install_gh()
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        state = json.loads((Path(self.env["MOCK_STATE"]) / "draft.json").read_text())
        self.assertFalse(state["draft"])
        calls = (self.log).read_text()
        self.assertIn("release create", calls)
        self.assertIn("--draft", calls)
        self.assertNotIn("--prerelease", calls.split("release edit")[0])
        self.assertIn("--draft=false", calls)

    def test_partial_upload_failure_stays_draft(self):
        self.install_gh(upload_fail=True)
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        state = json.loads((Path(self.env["MOCK_STATE"]) / "draft.json").read_text())
        self.assertTrue(state["draft"])
        self.assertNotIn("release edit", self.log.read_text())

    def test_remote_asset_digest_mismatch_stays_draft(self):
        self.install_gh(asset_digest_mismatch=True)
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        state = json.loads((Path(self.env["MOCK_STATE"]) / "draft.json").read_text())
        self.assertTrue(state["draft"])

    def test_existing_release_refuses_clobber(self):
        self.install_gh(release_mode="exists")
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((Path(self.env["MOCK_STATE"]) / "draft.json").exists())

    def test_existing_tag_commit_mismatch_refuses_write(self):
        self.install_gh()
        tag = Path(self.env["MOCK_STATE"]) / "tag.json"
        tag.write_text(json.dumps({"object": {"type": "commit", "sha": OTHER}}))
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((Path(self.env["MOCK_STATE"]) / "draft.json").exists())
        self.assertNotIn("release create", self.log.read_text())

    def test_denied_timeout_and_verified_404(self):
        self.install_gh(release_mode="denied")
        denied = self.run_guard("classify-release", "--name", "uds-v0.3.1-rc.1")
        self.assertNotEqual(denied.returncode, 0)
        self.assertEqual(json.loads(denied.stdout)["kind"], "denied")
        self.install_gh(release_mode="timeout")
        timeout = self.run_guard("classify-release", "--name", "uds-v0.3.1-rc.1")
        self.assertNotEqual(timeout.returncode, 0)
        self.assertEqual(json.loads(timeout.stdout)["kind"], "timeout")
        self.install_gh(release_mode="missing")
        missing = self.run_guard("classify-release", "--name", "uds-v0.3.1-rc.1")
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.assertEqual(json.loads(missing.stdout)["kind"], "not_found")

    def test_registry_classification(self):
        cases = {
            "denied": ("denied", 1, "unauthorized: authentication required 403"),
            "timeout": ("timeout", 1, "timeout awaiting response"),
            "missing": ("not_found", 1, "manifest unknown: manifest unknown"),
            "exists": ("exists", 0, "{}"),
        }
        for name, (kind, code, message) in cases.items():
            with self.subTest(name=name):
                write_exec(self.bin / "docker", f'''#!/usr/bin/env python3
import sys
sys.stderr.write({message!r})
sys.exit({code})
''')
                proc = self.run_guard("classify-registry", "--image", "ghcr.io/szl-holdings/a11oy:uds-v0.3.1-rc.1")
                self.assertEqual(json.loads(proc.stdout)["kind"], kind)

    def make_receipts(self, tamper=False, swap=False):
        root = self.dir / f"receipts-{tamper}-{swap}"
        gov = root / "attestations" / "governance"
        khipu = root / "attestations" / "khipu"
        gov.mkdir(parents=True)
        khipu.mkdir(parents=True)
        g = envelope("application/vnd.szl.governance-log+json", {"subject": "szl-governance-decision-log"})
        k = envelope("application/vnd.szl.gate-decision+json", {"gate": "ci-deploy-release"})
        if swap:
            g, k = k, g
        if tamper:
            g["signatures"][0]["sig"] = "TAMPER"
        (gov / "g.dsse.json").write_text(json.dumps(g))
        (khipu / "k.dsse.json").write_text(json.dumps(k))
        return root

    def test_tampered_and_swapped_receipts_fail(self):
        identity = "https://github.com/szl-holdings/a11oy/.github/workflows/zarf-build-and-sign.yml@refs/heads/main"
        good = self.make_receipts()
        ok = self.run_guard("verify-receipts", "--dir", str(good), "--identity", identity)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        bad = self.make_receipts(tamper=True)
        tampered = self.run_guard("verify-receipts", "--dir", str(bad), "--identity", identity)
        self.assertNotEqual(tampered.returncode, 0)
        swapped_root = self.dir / "swapped"
        # rebuild swapped into a fresh directory
        import shutil
        if swapped_root.exists():
            shutil.rmtree(swapped_root)
        src = self.make_receipts(swap=True)
        shutil.move(src, swapped_root)
        swapped = self.run_guard("verify-receipts", "--dir", str(swapped_root), "--identity", identity)
        self.assertNotEqual(swapped.returncode, 0)

    def test_manifest_rejects_source_and_oci_mismatch_and_config_identity(self):
        package = self.dir / "pkg.tar.zst"
        package.write_bytes(b"pkg")
        receipts = self.dir / "receipts.json"
        receipts.write_text(json.dumps({"receipts": [{"path": "g.dsse.json", "group": "governance", "sha256": "aa", "payloadType": "x"}]}))
        out = self.dir / "manifest.json"
        written = self.run_guard("write-manifest", "--package", str(package), "--source-sha", SOURCE, "--oci-digest", OCI, "--config-digest", CONFIG, "--receipts-json", str(receipts), "--out", str(out))
        self.assertEqual(written.returncode, 0, written.stderr)
        bad_source = self.run_guard("verify-manifest", "--manifest", str(out), "--package", str(package), "--source-sha", OTHER, "--oci-digest", OCI, "--receipts-json", str(receipts))
        self.assertNotEqual(bad_source.returncode, 0)
        bad_oci = self.run_guard("verify-manifest", "--manifest", str(out), "--package", str(package), "--source-sha", SOURCE, "--oci-digest", "sha256:" + ("33" * 32), "--receipts-json", str(receipts))
        self.assertNotEqual(bad_oci.returncode, 0)
        same = self.run_guard("write-manifest", "--package", str(package), "--source-sha", SOURCE, "--oci-digest", CONFIG, "--config-digest", CONFIG, "--receipts-json", str(receipts), "--out", str(out))
        self.assertNotEqual(same.returncode, 0)

    def test_plan_only_does_not_call_remote_clis(self):
        write_exec(self.bin / "gh", "#!/usr/bin/env python3\nimport os\nfrom pathlib import Path\nPath(os.environ['MOCK_LOG']).write_text('gh')\n")
        write_exec(self.bin / "docker", "#!/usr/bin/env python3\nimport os\nfrom pathlib import Path\nPath(os.environ['MOCK_LOG']).write_text('docker')\n")
        write_exec(self.bin / "cosign", "#!/usr/bin/env python3\nimport os\nfrom pathlib import Path\nPath(os.environ['MOCK_LOG']).write_text('cosign')\n")
        proc = self.run_guard("plan-only", "--require", str(ROOT / "deploy" / "zarf.yaml"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["remote_writes"], 0)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
