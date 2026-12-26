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
        self.env["PROTECTED_MAIN_SHA"] = SOURCE
        self.env["GITHUB_REF"] = "refs/heads/main"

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

    def install_gh(self, release_mode="missing", upload_fail=False, asset_digest_mismatch=False, target=None, paginate=False, missing_target=False):
        target = SOURCE if target is None else target
        write_exec(self.bin / "gh", f'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
log = Path(os.environ["MOCK_LOG"])
state = Path(os.environ["MOCK_STATE"])
args = sys.argv[1:]
log.write_text((log.read_text() if log.exists() else "") + " ".join(args) + "\\n")
mode = {release_mode!r}
upload_fail = {str(upload_fail)}
mismatch = {str(asset_digest_mismatch)}
paginate = {str(paginate)}
missing_target = {str(missing_target)}
target = {target!r}

def hashlib_sha(path):
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()

def header(code, body, link=None):
    extra = f"Link: {{link}}\\n" if link else ""
    sys.stdout.write(f"HTTP/2.0 {{code}} X\\n{{extra}}\\n" + body)
    sys.exit(0 if code == 200 else 1)

joined = " ".join(args)
if args[:2] == ["api", "-i"] and args[2] == "repos/szl-holdings/a11oy":
    if mode == "denied":
        header(403, '{{"message":"Resource not accessible by integration"}}')
    if mode == "timeout":
        time.sleep(5)
        header(200, '{{"full_name":"szl-holdings/a11oy"}}')
    if mode == "hidden404":
        header(404, '{{"message":"Not Found"}}')
    header(200, '{{"full_name":"szl-holdings/a11oy","permissions":{{"pull":true}}}}')
if args[:2] == ["api", "-i"] and args[2].startswith("orgs/szl-holdings/packages/container/a11oy"):
    if os.environ.get("MOCK_PACKAGE_SCOPE", "proven") == "denied":
        header(403, '{{"message":"denied"}}')
    header(200, '{{"name":"a11oy"}}')
if args[:2] == ["api", "-i"] and "/releases/" in joined and "/assets" in joined:
    draft = state / "draft.json"
    assets = json.loads(draft.read_text()).get("assets", []) if draft.exists() else []
    page = "2" if "page=2" in joined else "1"
    if paginate and page == "1":
        header(200, json.dumps(assets[:1]), '<https://api.github.com/x?page=2>; rel="next"')
    if paginate and page == "2":
        header(200, json.dumps(assets[1:]))
    header(200, json.dumps(assets))
if args[:2] == ["api", "-i"] and "/releases?" in args[2]:
    releases = []
    if mode == "exists":
        releases.append({{"id": 7, "tag_name": "uds-v0.3.1-rc.1", "name": "uds-v0.3.1-rc.1", "draft": False, "target_commitish": target}})
    draft = state / "draft.json"
    if draft.exists():
        releases.append(json.loads(draft.read_text()))
    page = "2" if "page=2" in joined else "1"
    if paginate and page == "1":
        filler = [{{"id": 1, "tag_name": "other", "name": "other"}}]
        header(200, json.dumps(filler), '<https://api.github.com/repos/szl-holdings/a11oy/releases?page=2>; rel="next"')
    if paginate and page == "2":
        header(200, json.dumps(releases))
    header(200, json.dumps(releases))
if args[:2] == ["api", "-i"] and args[2] == "repos/szl-holdings/a11oy/git/ref/heads/main":
    if mode == "denied":
        header(403, '{{"message":"denied"}}')
    main = os.environ.get("MOCK_MAIN_SHA", target)
    header(200, json.dumps({{"object": {{"type": "commit", "sha": main}}}}))
if args[:2] == ["api", "-i"] and "/git/ref/tags/" in args[2]:
    tag = state / "tag.json"
    if not tag.exists():
        header(404, '{{"message":"Not Found"}}')
    header(200, tag.read_text())
if args[:2] == ["release", "create"]:
    if "--draft" not in args or "--prerelease" in args:
        sys.stderr.write("release was not created as draft")
        sys.exit(3)
    record = {{"id": 42, "tag_name": args[2], "draft": True, "assets": []}}
    if not missing_target:
        record["target_commitish"] = target
    (state / "draft.json").write_text(json.dumps(record))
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
        path = Path(item)
        digest = hashlib_sha(path)
        if mismatch:
            digest = "00" * 32
        assets.append({{"name": path.name, "digest": "sha256:" + digest}})
        (state / ("asset-" + path.name)).write_bytes(path.read_bytes())
    draft["assets"] = assets
    (state / "draft.json").write_text(json.dumps(draft))
    sys.exit(0)
if args[:2] == ["release", "download"]:
    pattern = args[args.index("--pattern") + 1]
    dest = Path(args[args.index("--dir") + 1])
    dest.mkdir(parents=True, exist_ok=True)
    (dest / pattern).write_bytes((state / ("asset-" + pattern)).read_bytes())
    sys.exit(0)
if args[:1] == ["api"] and "-X" in args and "PATCH" in args and "/releases/" in joined:
    draft = json.loads((state / "draft.json").read_text())
    draft["draft"] = False
    (state / "draft.json").write_text(json.dumps(draft))
    print(json.dumps(draft))
    sys.exit(0)
if args[:1] == ["api"] and len(args) == 2 and "/releases/" in args[1] and "/assets" not in args[1] and "?" not in args[1]:
    draft = json.loads((state / "draft.json").read_text())
    if os.environ.get("MOCK_READBACK_ID"):
        draft["id"] = int(os.environ["MOCK_READBACK_ID"])
    print(json.dumps(draft))
    sys.exit(0)
if args[:2] == ["release", "edit"]:
    draft = json.loads((state / "draft.json").read_text())
    if "--draft=false" in args:
        draft["draft"] = False
    (state / "draft.json").write_text(json.dumps(draft))
    sys.exit(0)
sys.stderr.write("unexpected gh " + joined)
sys.exit(9)
''')

    def prepare_assets(self):
        assets = self.dir / "assets"
        assets.mkdir()
        (assets / "package.tar.zst").write_bytes(b"package-bytes")
        (assets / "package.tar.zst.sha256").write_text("checksum")
        (assets / "governance.dsse.json").write_text("receipt")
        (assets / "khipu.node.json").write_text("node")
        records = []
        for path in sorted(assets.iterdir()):
            records.append({"name": path.name, "path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        (assets / "canonical-release-manifest.json").write_text(json.dumps({"assets": records}))
        downloads = self.dir / "downloads"
        downloads.mkdir()
        return assets, downloads

    def seed_tag(self, sha=SOURCE):
        (Path(self.env["MOCK_STATE"]) / "tag.json").write_text(json.dumps({"object": {"type": "commit", "sha": sha}}))

    def test_publish_creates_draft_then_publishes(self):
        self.install_gh()
        self.seed_tag()
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        state = json.loads((Path(self.env["MOCK_STATE"]) / "draft.json").read_text())
        self.assertFalse(state["draft"])
        calls = (self.log).read_text()
        self.assertIn("release create", calls)
        self.assertIn("--draft", calls)
        self.assertNotIn("--prerelease", calls.split("release edit")[0])
        self.assertIn("PATCH repos/szl-holdings/a11oy/releases/42", calls)

    def test_partial_upload_failure_stays_draft(self):
        self.install_gh(upload_fail=True)
        self.seed_tag()
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        state = json.loads((Path(self.env["MOCK_STATE"]) / "draft.json").read_text())
        self.assertTrue(state["draft"])
        self.assertNotIn("release edit", self.log.read_text())

    def test_remote_asset_digest_mismatch_stays_draft(self):
        self.install_gh(asset_digest_mismatch=True)
        self.seed_tag()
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
        self.env["ZARF_GUARD_TIMEOUT"] = "1"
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
        g = envelope("application/vnd.szl.governance-log+json", {"subject": "szl-governance-decision-log", "repo_commit": SOURCE})
        k = envelope("application/vnd.szl.gate-decision+json", {"gate": "ci-deploy-release", "repo_commit": SOURCE})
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



    def test_real_timeout_bytes_are_normalized(self):
        self.env["ZARF_GUARD_TIMEOUT"] = "1"
        self.env["ZARF_GUARD_TIMEOUT"] = "1"
        self.install_gh(release_mode="timeout")
        proc = self.run_guard("classify-release", "--name", "uds-v0.3.1-rc.1")
        self.assertNotEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["kind"], "timeout")

    def test_pagination_releases_and_assets(self):
        self.install_gh(paginate=True)
        self.seed_tag()
        missing = self.run_guard("classify-release", "--name", "uds-v0.3.1-rc.1")
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.assertEqual(json.loads(missing.stdout)["kind"], "not_found")
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        calls = self.log.read_text()
        self.assertIn("page=2", calls)
        self.assertIn("/assets", calls)

    def test_duplicate_basename_flatten_collision(self):
        assets = self.dir / "assets"
        (assets / "governance").mkdir(parents=True)
        (assets / "khipu").mkdir(parents=True)
        (assets / "governance" / "same.dsse.json").write_text("{}")
        (assets / "khipu" / "same.dsse.json").write_text("{}")
        downloads = self.dir / "downloads"
        downloads.mkdir()
        self.install_gh()
        self.seed_tag()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("basename", proc.stderr)
        root = self.dir / "receipts-dup"
        gov = root / "attestations" / "governance"
        khipu = root / "attestations" / "khipu"
        gov.mkdir(parents=True)
        khipu.mkdir(parents=True)
        (gov / "same.dsse.json").write_text(json.dumps(envelope("application/vnd.szl.governance-log+json", {"subject": "szl-governance-decision-log", "repo_commit": SOURCE})))
        (khipu / "same.dsse.json").write_text(json.dumps(envelope("application/vnd.szl.gate-decision+json", {"gate": "ci-deploy-release", "repo_commit": SOURCE})))
        receipts = self.run_guard("verify-receipts", "--dir", str(root), "--identity", "https://github.com/szl-holdings/a11oy/.github/workflows/zarf-build-and-sign.yml@refs/heads/main")
        self.assertNotEqual(receipts.returncode, 0)
        self.assertIn("basename", receipts.stderr)

    def test_concurrent_different_head_same_release_name(self):
        workflow = (ROOT / ".github" / "workflows" / "zarf-build-and-sign.yml").read_text()
        group = [line.strip() for line in workflow.splitlines() if line.strip().startswith("group: zarf-release-")]
        self.assertEqual(group, ["group: zarf-release-" + chr(36) + "{{ inputs.release_name }}-uds-v0.3.1-rc.1"])
        self.assertNotIn("github.sha", group[0])
        self.install_gh(release_mode="exists", target=OTHER)
        self.seed_tag(OTHER)
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((Path(self.env["MOCK_STATE"]) / "draft.json").exists())

    def test_missing_draft_target_stays_draft(self):
        self.install_gh(missing_target=True)
        self.seed_tag()
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        state = json.loads((Path(self.env["MOCK_STATE"]) / "draft.json").read_text())
        self.assertTrue(state["draft"])
        self.assertNotIn("release edit", self.log.read_text())

    def test_cosign_signature_policy_failure(self):
        write_exec(self.bin / "cosign", '''#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if "--certificate-identity" not in args or "--certificate-oidc-issuer" not in args:
    sys.stderr.write("missing exact signer policy")
    sys.exit(2)
if "wrong-identity" in args:
    sys.stderr.write("certificate identity mismatch")
    sys.exit(1)
sys.exit(0)
''')
        package = self.dir / "pkg.tar.zst"
        package.write_bytes(b"pkg")
        receipts = self.dir / "receipts.json"
        receipts.write_text(json.dumps({"receipts": [{"path": "governance/g.dsse.json", "group": "governance", "sha256": "aa", "payloadType": "x"}]}))
        out = self.dir / "manifest.json"
        written = self.run_guard("write-manifest", "--package", str(package), "--source-sha", SOURCE, "--oci-digest", OCI, "--receipts-json", str(receipts), "--out", str(out))
        self.assertEqual(written.returncode, 0, written.stderr)
        bundle = self.dir / "bundle.json"
        bundle.write_text("{}")
        bad = self.run_guard("verify-manifest", "--manifest", str(out), "--package", str(package), "--source-sha", SOURCE, "--oci-digest", OCI, "--receipts-json", str(receipts), "--bundle", str(bundle), "--certificate-identity", "wrong-identity", "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com")
        self.assertNotEqual(bad.returncode, 0)
        good = self.run_guard("verify-manifest", "--manifest", str(out), "--package", str(package), "--source-sha", SOURCE, "--oci-digest", OCI, "--receipts-json", str(receipts), "--bundle", str(bundle), "--certificate-identity", "https://github.com/szl-holdings/a11oy/.github/workflows/zarf-build-and-sign.yml@refs/heads/main", "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com")
        self.assertEqual(good.returncode, 0, good.stderr)

    def test_post_admission_base_drift(self):
        self.install_gh()
        self.seed_tag()
        self.env["MOCK_MAIN_SHA"] = OTHER
        self.env["PROTECTED_MAIN_SHA"] = SOURCE
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("drifted", proc.stderr)
        self.assertFalse((Path(self.env["MOCK_STATE"]) / "draft.json").exists())

    def test_hidden_404_is_not_absence(self):
        self.install_gh(release_mode="hidden404")
        proc = self.run_guard("classify-release", "--name", "uds-v0.3.1-rc.1")
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotEqual(json.loads(proc.stdout)["kind"], "not_found")

    def test_oci_byte_equivalence(self):
        def layout(root, payload):
            blobs = root / "blobs" / "sha256"
            blobs.mkdir(parents=True)
            config = b"config-" + payload
            layer = b"layer-" + payload
            config_d = hashlib.sha256(config).hexdigest()
            layer_d = hashlib.sha256(layer).hexdigest()
            manifest = json.dumps({"config": {"digest": "sha256:" + config_d}, "layers": [{"digest": "sha256:" + layer_d}]}, sort_keys=True).encode()
            man_d = hashlib.sha256(manifest).hexdigest()
            (blobs / config_d).write_bytes(config)
            (blobs / layer_d).write_bytes(layer)
            (blobs / man_d).write_bytes(manifest)
            (root / "index.json").write_text(json.dumps({"manifests": [{"digest": "sha256:" + man_d}]}))
        left = self.dir / "left"
        right = self.dir / "right"
        other = self.dir / "other"
        layout(left, b"a")
        layout(right, b"a")
        layout(other, b"b")
        ok = self.run_guard("oci-equivalent", "--layout", str(left), "--remote-layout", str(right))
        self.assertEqual(ok.returncode, 0, ok.stderr)
        bad = self.run_guard("oci-equivalent", "--layout", str(left), "--remote-layout", str(other))
        self.assertNotEqual(bad.returncode, 0)



    def test_protected_main_env_override_is_ignored(self):
        self.install_gh()
        self.seed_tag()
        self.env["PROTECTED_MAIN_SHA"] = OTHER
        self.env["MOCK_MAIN_SHA"] = SOURCE
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("git/ref/heads/main", self.log.read_text())

    def test_missing_github_ref_fails_closed(self):
        self.install_gh()
        self.seed_tag()
        self.env.pop("GITHUB_REF", None)
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("GITHUB_REF is missing", proc.stderr)

    def test_denied_main_lookup_fails_closed(self):
        self.install_gh(release_mode="denied")
        self.seed_tag()
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((Path(self.env["MOCK_STATE"]) / "draft.json").exists())

    def test_receipt_source_claim_mismatch_fails(self):
        identity = "https://github.com/szl-holdings/a11oy/.github/workflows/zarf-build-and-sign.yml@refs/heads/main"
        root = self.dir / "claim-mismatch"
        gov = root / "attestations" / "governance"
        khipu = root / "attestations" / "khipu"
        gov.mkdir(parents=True)
        khipu.mkdir(parents=True)
        (gov / "g.dsse.json").write_text(json.dumps(envelope("application/vnd.szl.governance-log+json", {"source_sha": OTHER})))
        (khipu / "k.dsse.json").write_text(json.dumps(envelope("application/vnd.szl.gate-decision+json", {"repo_commit": SOURCE})))
        proc = self.run_guard("verify-receipts", "--dir", str(root), "--identity", identity, "--source-sha", SOURCE)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("source", proc.stderr)

    def test_exact_identity_rejects_pattern(self):
        root = self.make_receipts()
        proc = self.run_guard("verify-receipts", "--dir", str(root), "--identity", "https://github.com/szl-holdings/a11oy/.github/workflows/zarf-build-and-sign.yml.*")
        self.assertNotEqual(proc.returncode, 0)
        workflow = (ROOT / ".github" / "workflows" / "zarf-build-and-sign.yml").read_text()
        self.assertNotIn("certificate-identity-regexp", workflow)
        self.assertNotIn("push_image", workflow)

    def test_immutable_draft_id_readback_mismatch(self):
        self.install_gh()
        self.seed_tag()
        self.env["MOCK_READBACK_ID"] = "99"
        assets, downloads = self.prepare_assets()
        proc = self.run_guard("publish-draft", "--name", "uds-v0.3.1-rc.1", "--source-sha", SOURCE, "--assets-dir", str(assets), "--download-dir", str(downloads))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("read-back release id mismatch", proc.stderr)

    def test_embedded_tarball_byte_parity_failure(self):
        import io
        import tarfile
        def oci_bytes(marker: bytes):
            config = b"config-" + marker
            layer = b"layer-" + marker
            config_d = hashlib.sha256(config).hexdigest()
            layer_d = hashlib.sha256(layer).hexdigest()
            manifest = json.dumps({"config": {"digest": "sha256:" + config_d}, "layers": [{"digest": "sha256:" + layer_d}]}, sort_keys=True).encode()
            man_d = hashlib.sha256(manifest).hexdigest()
            return {"index.json": json.dumps({"manifests": [{"digest": "sha256:" + man_d}]}).encode(), "blobs/sha256/" + man_d: manifest, "blobs/sha256/" + config_d: config, "blobs/sha256/" + layer_d: layer}
        def write_package(path, members):
            with tarfile.open(path, "w") as archive:
                for name, data in members.items():
                    info = tarfile.TarInfo("images/" + name)
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
        good = self.dir / "good.tar"
        bad = self.dir / "bad.tar"
        write_package(good, oci_bytes(b"a"))
        tampered = oci_bytes(b"a")
        layer_name = [name for name in tampered if name.startswith("blobs/")][-1]
        tampered[layer_name] = b"tampered-layer"
        write_package(bad, tampered)
        out_good = self.dir / "out-good"
        extracted = self.run_guard("embedded-oci", "--package", str(good), "--out", str(out_good))
        self.assertEqual(extracted.returncode, 0, extracted.stderr)
        out_bad = self.dir / "out-bad"
        failed = self.run_guard("embedded-oci", "--package", str(bad), "--out", str(out_bad))
        self.assertNotEqual(failed.returncode, 0)

    def test_timeout_and_denial_are_distinct_root_causes(self):
        self.env["ZARF_GUARD_TIMEOUT"] = "1"
        self.install_gh(release_mode="timeout")
        timeout = self.run_guard("classify-release", "--name", "uds-v0.3.1-rc.1")
        self.install_gh(release_mode="denied")
        denied = self.run_guard("classify-release", "--name", "uds-v0.3.1-rc.1")
        self.assertEqual(json.loads(timeout.stdout)["kind"], "timeout")
        self.assertEqual(json.loads(denied.stdout)["kind"], "denied")
        self.assertNotEqual(json.loads(timeout.stdout)["kind"], json.loads(denied.stdout)["kind"])
        self.assertNotEqual(timeout.returncode, 0)
        self.assertNotEqual(denied.returncode, 0)


if __name__ == "__main__":
    unittest.main()
