#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Exercise release verification arguments offline; no signatures are minted."""
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
IMAGE = "ghcr.io/szl-holdings/a11oy@sha256:" + "a" * 64
IDENTITY = "https://github.com/szl-holdings/a11oy/.github/workflows/cosign.yml@refs/tags/v1.2.3"


def invoke_verification(tmp_path, workflow_ref, exit_code=0):
    workflow = yaml.safe_load((ROOT / ".github/workflows/cosign.yml").read_text())
    steps = workflow["jobs"]["sign"]["steps"]
    step = next(step for step in steps if step.get("name") == "Verify signature")
    script = step["run"].replace("${{ steps.img.outputs.ref }}", IMAGE)
    script = script.replace("${{ github.repository }}", "szl-holdings/a11oy")
    recorder = tmp_path / "cosign"
    recorder.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "pathlib.Path(os.environ['ARGV_LOG']).write_text(json.dumps(sys.argv[1:]))\n"
        "sys.exit(int(os.environ['VERIFY_EXIT']))\n"
    )
    recorder.chmod(0o755)
    log = tmp_path / "args.json"
    # Verify reads a non-empty bundle from COSIGN_BUNDLE (CI writes this
    # artifact). The fixture supplies one so the argument contract can run
    # offline; it does not mint or check a live signature.
    bundle = tmp_path / "cosign-bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    # No runner credentials or network are needed by this command-argument test.
    env = {"PATH": str(tmp_path) + os.pathsep + os.defpath,
           "ARGV_LOG": str(log), "VERIFY_EXIT": str(exit_code),
           "COSIGN_BUNDLE": str(bundle)}
    if workflow_ref is not None:
        env["GITHUB_WORKFLOW_REF"] = workflow_ref
    result = subprocess.run(["/bin/bash", "-c", script], env=env,
                            capture_output=True, text=True, timeout=5)
    return result, json.loads(log.read_text()) if log.exists() else None, bundle


@pytest.mark.parametrize("tag", ["v1.2.3", "v1.2.3-rc.1", "v1.2.3+build.5"])
def test_release_verification_requires_exact_workflow_and_tag(tmp_path, tag):
    ref = f"szl-holdings/a11oy/.github/workflows/cosign.yml@refs/tags/{tag}"
    result, argv, bundle = invoke_verification(tmp_path, ref)
    assert result.returncode == 0, result.stderr
    assert "--bundle" not in argv  # cosign v3 verify has no --bundle flag
    assert argv == ["verify",
                    "--certificate-identity=https://github.com/" + ref,
                    "--certificate-oidc-issuer=https://token.actions.githubusercontent.com", IMAGE]


@pytest.mark.parametrize("workflow_ref", [None, ""])
def test_missing_workflow_identity_fails_before_cosign(tmp_path, workflow_ref):
    result, argv, _bundle = invoke_verification(tmp_path, workflow_ref)
    assert result.returncode != 0
    assert argv is None


def test_verification_failure_is_not_masked(tmp_path):
    ref = "szl-holdings/a11oy/.github/workflows/cosign.yml@refs/tags/v1.2.3"
    result, argv, _bundle = invoke_verification(tmp_path, ref, exit_code=7)
    assert result.returncode == 7
    assert argv[-1] == IMAGE


def test_workflow_verify_step_does_not_pass_bundle_flag():
    """Source contract: cosign v3.1.4/3.1.5/3.1.6 reject `verify --bundle`."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/cosign.yml").read_text())
    step = next(step for step in workflow["jobs"]["sign"]["steps"] if step.get("name") == "Verify signature")
    script = step["run"]
    # The script may still mention the local bundle artifact (test -s).
    # It must not pass --bundle to `cosign verify`.
    verify_lines = []
    in_verify = False
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("cosign verify") or in_verify:
            verify_lines.append(stripped)
            in_verify = stripped.endswith("\\")
    joined = " ".join(verify_lines)
    assert "cosign verify" in joined
    assert "--bundle" not in joined
    assert "--certificate-identity=" in joined
    assert "--certificate-oidc-issuer=" in joined


def test_provenance_script_never_passes_bundle_to_cosign_verify(tmp_path):
    """cosign v3 `verify` rejects --bundle; the script must pin identity instead."""
    script = ROOT / ".github/scripts/verify_model_provenance.py"
    recorder = tmp_path / "cosign"
    recorder.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "pathlib.Path(os.environ['ARGV_LOG']).write_text(json.dumps(sys.argv[1:]))\n"
    )
    recorder.chmod(0o755)
    log = tmp_path / "args.json"
    env = {"PATH": str(tmp_path) + os.pathsep + os.defpath, "ARGV_LOG": str(log)}
    code = (
        "import importlib.util, pathlib, sys;"
        f"s=importlib.util.spec_from_file_location('m', {str(script)!r});"
        "m=importlib.util.module_from_spec(s); s.loader.exec_module(m);"
        "sys.exit(0 if m.maybe_cosign_verify(pathlib.Path('b.json'), "
        f"{IMAGE!r}, {IDENTITY!r}) else 3)"
    )
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    argv = json.loads(log.read_text())
    assert "--bundle" not in argv
    assert argv == ["verify", "--certificate-identity", IDENTITY,
                    "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com", IMAGE]


def test_provenance_script_requires_identity_with_image_ref(tmp_path):
    script = ROOT / ".github/scripts/verify_model_provenance.py"
    code = (
        "import importlib.util, pathlib;"
        f"s=importlib.util.spec_from_file_location('m', {str(script)!r});"
        "m=importlib.util.module_from_spec(s); s.loader.exec_module(m);"
        f"m.maybe_cosign_verify(pathlib.Path('b.json'), {IMAGE!r}, '')"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10)
    assert result.returncode == 1
    assert "certificate identity is required" in result.stderr


def test_structural_only_run_does_not_claim_cryptographic_pass():
    script = ROOT / ".github/scripts/verify_model_provenance.py"
    result = subprocess.run([sys.executable, "-I", "-B", str(script), "--self-check"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "STRUCTURAL-ONLY" in result.stdout
    assert "model-provenance PASS" not in result.stdout


def test_real_cosign_v3_rejects_verify_bundle_flag():
    """If a real cosign is on PATH, confirm `verify --bundle` is unknown.

    This is the check the stubbed argv test cannot perform. Skip when the
    binary is absent so unit CI without cosign still passes.
    """
    found = shutil.which("cosign")
    if not found:
        if os.environ.get("SZL_REQUIRE_REAL_COSIGN") == "1":
            pytest.fail("SZL_REQUIRE_REAL_COSIGN=1 but cosign is not on PATH")
        pytest.skip("cosign binary not on PATH")
    help_result = subprocess.run([found, "verify", "--help"], capture_output=True, text=True, timeout=10)
    help_text = (help_result.stdout or "") + (help_result.stderr or "")
    # Flag listings look like "    --bundle='':". Ignore the word "bundle" in
    # unrelated help sentences such as "bundle verification material".
    flag_lines = [ln.strip() for ln in help_text.splitlines() if ln.strip().startswith("--bundle")]
    assert flag_lines == [], flag_lines
    probe = subprocess.run(
        [found, "verify", "--bundle", "/tmp/does-not-exist.json", "ghcr.io/example/img@sha256:" + "a" * 64],
        capture_output=True, text=True, timeout=10,
    )
    combined = (probe.stderr or "") + (probe.stdout or "")
    assert probe.returncode != 0
    assert "unknown flag: --bundle" in combined


# ---- provenance hardening (follow-up to the --bundle fix) -------------------

GOOD_MLBOM = {"bomFormat": "CycloneDX", "specVersion": "1.5",
              "components": [{"type": "machine-learning-model", "name": "example"}]}


def _load_script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("vmp", ROOT / ".github/scripts/verify_model_provenance.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fixtures(tmp_path):
    digest = "a" * 64
    (tmp_path / "bundle.json").write_text(json.dumps({"mediaType": "application/vnd.dev.sigstore.bundle+json"}))
    (tmp_path / "mlbom.json").write_text(json.dumps(GOOD_MLBOM))
    (tmp_path / "lineage.json").write_text(json.dumps({
        "base_model": {"rev": "abc123"}, "datasets": [{"rev": "ds-1", "sha256": digest}],
        "decontam_verdict": "PASS", "training_receipt_digest": digest}))
    return tmp_path / "bundle.json", tmp_path / "mlbom.json", tmp_path / "lineage.json"


def _recorder_env(tmp_path):
    recorder = tmp_path / "cosign"
    recorder.write_text(f"#!{sys.executable}\nimport os, pathlib\n"
                        "pathlib.Path(os.environ['ARGV_LOG']).write_text('called')\n")
    recorder.chmod(0o755)
    log = tmp_path / "called.txt"
    return {"PATH": str(tmp_path) + os.pathsep + os.defpath, "ARGV_LOG": str(log)}, log


@pytest.mark.parametrize("identity", [
    "https://github.com/evil/a11oy/.github/workflows/cosign.yml@refs/tags/v1.2.3",
    "https://github.com/szl-holdings/other/.github/workflows/cosign.yml@refs/tags/v1.2.3",
    "https://github.com/szl-holdings/a11oy/.github/workflows/other.yml@refs/tags/v1.2.3",
    "https://github.com/szl-holdings/a11oy/.github/workflows/cosign.yml@refs/heads/main",
    "https://github.com/szl-holdings/a11oy/.github/workflows/cosign.yml@refs/tags/",
    "https://github.com/szl-holdings/a11oy/.github/workflows/cosign.yml@refs/tags/v1 ",
    "szl-holdings/a11oy/.github/workflows/cosign.yml@refs/tags/v1.2.3",
    "https://github.com/szl-holdings/a11oy/.github/workflows/cosign.yml.*",
    "https://github.com/szl-holdings/a11oy/.github/workflows/cosign.yml@refs/tags/v1\nextra",
])
def test_free_text_certificate_identity_is_rejected_before_cosign(tmp_path, identity):
    env, log = _recorder_env(tmp_path)
    code = ("import importlib.util, pathlib;"
            f"s=importlib.util.spec_from_file_location('m', {str(ROOT / '.github/scripts/verify_model_provenance.py')!r});"
            "m=importlib.util.module_from_spec(s); s.loader.exec_module(m);"
            f"m.maybe_cosign_verify(pathlib.Path('b.json'), {IMAGE!r}, {identity!r})")
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1
    assert not log.exists(), "cosign must not run for an unpinned identity"


@pytest.mark.parametrize("tag", ["v1.2.3", "v1.2.3-rc.1", "v1.2.3+build.5", "release-2026-06-08"])
def test_pinned_certificate_identity_accepts_a11oy_cosign_workflow_tags(tag):
    mod = _load_script()
    assert mod.CERT_IDENTITY_RE.fullmatch(
        f"https://github.com/szl-holdings/a11oy/.github/workflows/cosign.yml@refs/tags/{tag}")


@pytest.mark.parametrize("image", [
    "ghcr.io/szl-holdings/a11oy:latest",
    "ghcr.io/szl-holdings/a11oy",
    "ghcr.io/szl-holdings/a11oy@sha256:" + "a" * 63,
    "ghcr.io/szl-holdings/a11oy@sha256:" + "A" * 64,
    " ghcr.io/szl-holdings/a11oy@sha256:" + "a" * 64,
])
def test_image_ref_must_be_an_immutable_digest(tmp_path, image):
    env, log = _recorder_env(tmp_path)
    code = ("import importlib.util, pathlib;"
            f"s=importlib.util.spec_from_file_location('m', {str(ROOT / '.github/scripts/verify_model_provenance.py')!r});"
            "m=importlib.util.module_from_spec(s); s.loader.exec_module(m);"
            f"m.maybe_cosign_verify(pathlib.Path('b.json'), {image!r}, {IDENTITY!r})")
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1
    assert not log.exists()


def test_live_run_without_image_ref_is_not_verified_and_fails(tmp_path):
    bundle, mlbom, lineage = _fixtures(tmp_path)
    script = ROOT / ".github/scripts/verify_model_provenance.py"
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(script), "--bundle", str(bundle), "--mlbom", str(mlbom),
         "--lineage", str(lineage)], capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert "NOT-VERIFIED" in result.stdout + result.stderr
    assert "model-provenance PASS" not in result.stdout


def test_live_run_with_recorded_cosign_passes_only_with_pinned_inputs(tmp_path):
    bundle, mlbom, lineage = _fixtures(tmp_path)
    env, log = _recorder_env(tmp_path)
    script = ROOT / ".github/scripts/verify_model_provenance.py"
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(script), "--bundle", str(bundle), "--mlbom", str(mlbom),
         "--lineage", str(lineage), "--image-ref", IMAGE, "--certificate-identity", IDENTITY],
        env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert log.exists()
    assert "model-provenance PASS" in result.stdout


def test_model_provenance_workflow_requires_image_and_identity_inputs():
    wf = yaml.safe_load((ROOT / ".github/workflows/model-provenance.yml").read_text())
    inputs = wf[True]["workflow_dispatch"]["inputs"]  # PyYAML parses the `on:` key as True
    assert inputs["image_ref"]["required"] is True
    assert inputs["certificate_identity"]["required"] is True
    assert "cosign.yml@refs/tags/" in inputs["certificate_identity"]["description"]


def test_receipt_monitor_job_installs_pinned_cosign_and_requires_real_binary():
    wf = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())
    job = wf["jobs"]["python-receipt-monitor"]
    uses = [s.get("uses", "") for s in job["steps"]]
    pinned = [u for u in uses if u.startswith("sigstore/cosign-installer@")]
    assert pinned, "tests.yml must install cosign so the real-binary test runs"
    assert all(len(u.split("@")[1].split()[0]) == 40 for u in pinned), "installer must be SHA-pinned"
    step = next(s for s in job["steps"] if "test_cosign_workflow_identity.py" in s.get("run", ""))
    assert step["env"]["SZL_REQUIRE_REAL_COSIGN"] == "1"


def test_cosign_experimental_is_only_kept_where_it_gates_a_flag():
    """COSIGN_EXPERIMENTAL only gates --registry-referrers-mode oci-1-1 in cosign v3."""
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        text = path.read_text()
        if "COSIGN_EXPERIMENTAL" in text:
            assert "registry-referrers-mode" in text, f"{path.name}: inert COSIGN_EXPERIMENTAL"

