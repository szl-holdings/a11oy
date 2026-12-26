"""Offline fixtures for the guarded Zarf release draft.

These tests use synthetic files only. They do not dispatch a workflow, create a
release, push an image, or contact GitHub.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/zarf-build-and-sign.yml"
ZARF = ROOT / "deploy/zarf.yaml"
DEPLOY = ROOT / "deploy/manifests/a11oy-deployment.yaml"
ACTION = ROOT / ".github/actions/sign-receipts/action.yml"

IMAGE_TAG = "uds-v0.3.1-rc.1"
IMAGE = f"ghcr.io/szl-holdings/a11oy:{IMAGE_TAG}"
SOURCE = "82e0062c9677195cadc5f3e52c4b287db8f706ad"
OTHER = "a4b0909b20bc2995879de6f6e7fad7e8aab0ae75"
DIGEST = "sha256:" + ("ab" * 32)
OTHER_DIGEST = "sha256:" + ("cd" * 32)


def load_yaml(path: Path):
    return yaml.safe_load(path.read_text())


def workflow_text() -> str:
    return WORKFLOW.read_text()


class DraftFixture:
    def __init__(self, root: Path):
        self.root = root
        self.package = root / "draft-package"
        self.receipts = root / "draft-receipts"
        self.package.mkdir()
        (self.receipts / "attestations" / "governance").mkdir(parents=True)
        (self.receipts / "attestations" / "khipu").mkdir(parents=True)
        self.tarball = self.package / f"zarf-package-a11oy-amd64-{IMAGE_TAG}.tar.zst"
        self.tarball.write_bytes(b"synthetic-zarf-package")
        digest = hashlib.sha256(self.tarball.read_bytes()).hexdigest()
        (self.package / f"{self.tarball.name}.sha256").write_text(f"{digest}  {self.tarball.name}\n")
        (self.package / f"{self.tarball.name}.sigstore.json").write_text('{"synthetic": true}\n')
        (self.package / "draft-release-receipt.json").write_text(json.dumps({
            "source_sha": SOURCE,
            "release_name": IMAGE_TAG,
            "image": IMAGE,
            "image_digest": DIGEST,
            "zarf_version": IMAGE_TAG,
            "deployment_image": IMAGE,
            "publish": "false",
        }))
        (self.receipts / "attestations" / "governance" / "governance.dsse.json").write_text("{}\n")
        (self.receipts / "attestations" / "khipu" / "khipu.dsse.json").write_text("{}\n")

    def verify(self, expected_sha: str, expected_digest: str) -> None:
        receipt = json.loads((self.package / "draft-release-receipt.json").read_text())
        if receipt.get("source_sha") != expected_sha:
            raise ValueError("draft receipt source SHA mismatch")
        if receipt.get("image_digest") != expected_digest:
            raise ValueError("draft receipt OCI digest mismatch")
        if receipt.get("image") != IMAGE or receipt.get("deployment_image") != IMAGE:
            raise ValueError("draft receipt image binding mismatch")
        checksum = self.package / f"{self.tarball.name}.sha256"
        bundle = self.package / f"{self.tarball.name}.sigstore.json"
        if not self.tarball.is_file() or not checksum.is_file():
            raise ValueError("incomplete draft: missing checksum")
        if not bundle.is_file():
            raise ValueError("incomplete draft: missing cosign bundle")
        proc = subprocess.run(
            ["sha256sum", "-c", checksum.name],
            cwd=self.package,
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise ValueError("incomplete draft: checksum mismatch")
        governance = list((self.receipts / "attestations" / "governance").glob("*.dsse.json"))
        khipu = list((self.receipts / "attestations" / "khipu").glob("*.dsse.json"))
        if not governance:
            raise ValueError("incomplete draft: missing governance evidence group")
        if not khipu:
            raise ValueError("incomplete draft: missing Khipu evidence group")


def classify_release_lookup(status: int, output: str) -> str:
    if status == 0:
        return "exists"
    lowered = output.lower()
    if any(token in lowered for token in ("release not found", "http 404", "not found")):
        return "absent"
    return "denied"


def classify_tag_lookup(status: int) -> str:
    if status == 0:
        return "exists"
    if status == 2:
        return "absent"
    return "denied"


class ZarfReleaseGuardTests(unittest.TestCase):
    def test_package_and_deployment_bind_one_image(self):
        zarf = load_yaml(ZARF)
        deploy = load_yaml(DEPLOY)
        images = []
        for component in zarf.get("components", []):
            images.extend(component.get("images") or [])
        self.assertEqual(zarf["metadata"]["version"], IMAGE_TAG)
        self.assertEqual(images, [IMAGE])
        self.assertEqual(deploy["spec"]["template"]["spec"]["containers"][0]["image"], IMAGE)
        self.assertNotIn("uds-v0.2.0", ZARF.read_text())
        self.assertNotIn("v1.0.0-alpha", DEPLOY.read_text())

    def test_commit_and_digest_mismatch_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = DraftFixture(Path(tmp))
            fixture.verify(SOURCE, DIGEST)
            with self.assertRaisesRegex(ValueError, "source SHA mismatch"):
                fixture.verify(OTHER, DIGEST)
            with self.assertRaisesRegex(ValueError, "OCI digest mismatch"):
                fixture.verify(SOURCE, OTHER_DIGEST)
        text = workflow_text()
        self.assertIn('test "${{ github.sha }}" = "${{ needs.build-sign-draft.outputs.source_sha }}"'.replace("${{ github.sha }}", "$" + "{GITHUB_SHA}").replace("${{ needs.build-sign-draft.outputs.source_sha }}", "$" + "{EXPECTED_SOURCE_SHA}"), text)
        self.assertIn("draft receipt source SHA mismatch", text)
        self.assertIn("draft receipt OCI digest mismatch", text)
        self.assertIn("ref: ${{ github.sha }}", text)

    def test_incomplete_draft_fails_closed(self):
        cases = {
            "checksum": lambda f: (f.package / f"{f.tarball.name}.sha256").unlink(),
            "bundle": lambda f: (f.package / f"{f.tarball.name}.sigstore.json").unlink(),
            "governance": lambda f: (f.receipts / "attestations" / "governance" / "governance.dsse.json").unlink(),
            "khipu": lambda f: (f.receipts / "attestations" / "khipu" / "khipu.dsse.json").unlink(),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as tmp:
                    fixture = DraftFixture(Path(tmp))
                    mutate(fixture)
                    with self.assertRaisesRegex(ValueError, "incomplete draft"):
                        fixture.verify(SOURCE, DIGEST)
        text = workflow_text()
        self.assertIn("Draft is missing a receipt evidence group", text)
        self.assertIn("Draft is missing the cosign bundle", text)
        self.assertIn("sha256sum -c", text)
        action = ACTION.read_text()
        self.assertIn("Missing governance receipt evidence group", action)
        self.assertIn("Missing Khipu receipt evidence group", action)
        self.assertIn("sigstore==4.6.0", action)

    def test_denied_lookup_and_existing_release_fail_closed(self):
        self.assertEqual(classify_release_lookup(0, "ok"), "exists")
        self.assertEqual(classify_release_lookup(1, "release not found"), "absent")
        self.assertEqual(classify_release_lookup(1, "HTTP 403: Resource not accessible"), "denied")
        self.assertEqual(classify_tag_lookup(0), "exists")
        self.assertEqual(classify_tag_lookup(2), "absent")
        self.assertEqual(classify_tag_lookup(128), "denied")
        text = workflow_text()
        self.assertIn("already exists; refusing to clobber", text)
        self.assertIn("was denied or failed; refusing to treat it as absent", text)
        self.assertIn("refusing retag", text)
        self.assertNotIn("--clobber", text)
        self.assertNotIn("--target main", text)
        self.assertIn('--target "$' + '{GITHUB_SHA}"', text)

    def test_dry_run_has_zero_remote_writes(self):
        doc = load_yaml(WORKFLOW)
        on = doc.get("on", doc.get(True))
        self.assertEqual(list(on), ["workflow_dispatch"])
        self.assertIs(on["workflow_dispatch"]["inputs"]["publish"]["default"], False)
        jobs = doc["jobs"]
        self.assertEqual(jobs["publish-verified-draft"]["if"], "${{ inputs.publish }}")
        self.assertEqual(jobs["build-sign-draft"]["permissions"]["contents"], "read")
        self.assertNotIn("packages", jobs["build-sign-draft"]["permissions"])
        self.assertEqual(jobs["sign-receipts"]["permissions"]["contents"], "read")
        text = workflow_text()
        draft = text.split("  publish-verified-draft:")[0]
        self.assertNotIn("gh release create", draft)
        self.assertNotIn("gh release upload", draft)
        self.assertNotIn("docker push", draft)
        self.assertIn("push: false", draft)
        publish = text.split("  publish-verified-draft:")[1]
        self.assertIn("gh release create", publish)
        self.assertNotIn("--clobber", publish)

    def test_actions_are_sha_pinned_and_inputs_stay_in_env(self):
        text = workflow_text() + "\n" + ACTION.read_text()
        uses = re.findall(r"uses:\s+(\S+)", text)
        unpinned = [u for u in uses if not u.startswith("./") and not re.search(r"@[0-9a-f]{40}$", u)]
        self.assertEqual(unpinned, [])
        doc = load_yaml(WORKFLOW)
        for job in doc["jobs"].values():
            for step in job.get("steps", []):
                run = step.get("run")
                if isinstance(run, str):
                    self.assertNotRegex(run, r"\$\{\{\s*inputs\.")


if __name__ == "__main__":
    unittest.main()
