"""Negative controls for the quarantined legacy laptop training lane.

Enforces the 2026-12-25 owner work order (dev payload, section 2): the
obsolete laptop-targeted unsloth-cascade training lane stays out of the
active tree, no requirements file reintroduces a transformers pin below
the GHSA-p9cj-vqc4-6qf6 patched floor (5.25.0), and the laptop admission
path refuses to launch workloads (a fail-closed quarantine, not a doc
note). Offline and stdlib-only, mirroring tests/test_grype_gate_contract.py.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
TRAINING_BOX = ROOT / "training" / "box"
QUARANTINE_RECORD = ROOT / "training" / "QUARANTINE-legacy-box-20261225.md"
CONTRACT_PATH = ROOT / "model_release" / "szl-forge" / "training-contract.json"

ADVISORY = "GHSA-p9cj-vqc4-6qf6"
PATCHED_FLOOR = (5, 25, 0)
PIN_SPECIFIER = re.compile(r"(==|>=|<=|~=|!=|<|>)\s*([0-9]+(?:\.[0-9]+)*)")


def _version_tuple(text: str) -> tuple[int, int, int]:
    parts = [int(part) for part in text.strip(".").split(".")]
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


def _requirement_files() -> list[Path]:
    files = {path for path in ROOT.glob("**/requirements*.txt") if ".git" not in path.parts}
    files.update(ROOT.glob(".github/requirements/*.txt"))
    return sorted(files)


def _transformers_pins(contents: str) -> list[tuple[str, tuple[int, int, int]]]:
    pins: list[tuple[str, tuple[int, int, int]]] = []
    for raw_line in contents.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line.lower().startswith("transformers"):
            continue
        for operator, version in PIN_SPECIFIER.findall(line):
            pins.append((operator, _version_tuple(version)))
    return pins


def _admits_below_floor(pins: list[tuple[str, tuple[int, int, int]]]) -> bool:
    for operator, version in pins:
        if operator in {"==", ">=", ">", "~="} and version < PATCHED_FLOOR:
            return True
        if operator in {"<", "<="} and version <= PATCHED_FLOOR:
            return True
    return False


class LegacyTrainingBoxQuarantineTests(unittest.TestCase):
    def test_training_box_directory_is_absent_or_retired_markers_only(self) -> None:
        if not TRAINING_BOX.exists():
            return
        requirements = TRAINING_BOX / "requirements-box.txt"
        self.assertTrue(requirements.is_file(), "retired training/box must keep a provenance marker")
        raw = requirements.read_text(encoding="utf-8")
        self.assertIn("RETIRED", raw)
        installable = [
            line for line in raw.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(installable, [], "retired requirements must not install dependencies")
        for script in ("train_sft.py", "train_orpo.py", "export_gguf.py"):
            body = (TRAINING_BOX / script).read_text(encoding="utf-8")
            self.assertIn("LEGACY_BOX_RETIRED", body)

    def test_quarantine_record_names_advisory_and_unsloth_ceiling(self) -> None:
        record = QUARANTINE_RECORD.read_text(encoding="utf-8")
        self.assertIn(ADVISORY, record)
        self.assertIn("unsloth", record.lower())
        self.assertIn("5.25.0", record)
        self.assertIn("QUARANTINED", record)

    def test_no_requirements_file_pins_transformers_below_patched_floor(self) -> None:
        offenders: list[str] = []
        for path in _requirement_files():
            pins = _transformers_pins(path.read_text(encoding="utf-8", errors="replace"))
            if _admits_below_floor(pins):
                offenders.append(f"{path.relative_to(ROOT)}: {pins}")
        self.assertEqual(
            offenders,
            [],
            "requirements files pinning transformers below the "
            f"{ADVISORY} patched floor 5.25.0: " + "; ".join(offenders),
        )

    def test_no_requirements_file_reintroduces_unsloth(self) -> None:
        offenders = [
            str(path.relative_to(ROOT))
            for path in _requirement_files()
            if "unsloth" in path.read_text(encoding="utf-8", errors="replace").lower()
        ]
        self.assertEqual(
            offenders,
            [],
            "no requirements file may reintroduce unsloth while its published "
            "transformers ceiling sits below the patched floor 5.25.0: "
            + "; ".join(offenders),
        )

    def test_no_scanner_waiver_for_removed_training_lock(self) -> None:
        config = (ROOT / ".github/grype-gate-ignore.yaml").read_text(encoding="utf-8")
        active = "\n".join(line.split("#", 1)[0] for line in config.splitlines())
        self.assertNotIn(ADVISORY, active)

    def test_contract_declares_the_lane_quarantined(self) -> None:
        contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        runtime = contract["runtime"]
        self.assertTrue(
            str(runtime.get("laptop_lane_state", "")).startswith("QUARANTINED"),
            "training-contract.json runtime.laptop_lane_state must declare the "
            "quarantine while the legacy laptop lane is out of service",
        )
        self.assertIn("QUARANTINE-legacy-box-20261225.md", str(runtime.get("lock_source", "")))
        self.assertIn("REMOVED_FROM_TREE", str(runtime.get("lock_source_state", "")))


class LaptopAdmissionRefusalTests(unittest.TestCase):
    """The admission path must refuse workloads while quarantined."""

    @classmethod
    def setUpClass(cls) -> None:
        module_path = ROOT / "model_release" / "szl-forge" / "szl_forge_training.py"
        spec = importlib.util.spec_from_file_location("szl_forge_training_quarantine", module_path)
        assert spec and spec.loader
        cls.forge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.forge)

    def test_train_launch_is_refused(self) -> None:
        with self.assertRaisesRegex(self.forge.GateRefused, "quarantined"):
            self.forge.run_training(
                base_snapshot=Path("does-not-matter"),
                output_dir=Path("does-not-matter"),
                confirmation="whatever",
            )

    def test_capacity_probe_launch_is_refused(self) -> None:
        with self.assertRaisesRegex(self.forge.GateRefused, "quarantined"):
            self.forge.run_capacity_probe(
                base_snapshot=Path("does-not-matter"),
                output_path=Path("does-not-matter.json"),
                confirmation="whatever",
                sequence_length=512,
            )

    def test_missing_or_unrecognized_lane_is_never_clearance(self) -> None:
        for runtime in (None, [], {}, {"laptop_lane_state": "TYPO"},
                        {"laptop_lane_state": None}, {"laptop_lane_state": True}):
            with self.subTest(runtime=runtime), self.assertRaises(self.forge.GateRefused):
                self.forge.enforce_lane_quarantine({"runtime": runtime})
        with self.assertRaises(self.forge.GateRefused):
            self.forge.enforce_lane_quarantine({})

    def test_state_change_alone_cannot_clear_the_obsolete_profile(self) -> None:
        contract = self.forge.load_json(CONTRACT_PATH)
        runtime = contract["runtime"]
        runtime["laptop_lane_state"] = "MIGRATED_TO_FORGE_ENV"
        with self.assertRaises(self.forge.GateRefused):
            self.forge.enforce_lane_quarantine(contract)
        runtime["required_device_name"] = "fixture accelerator"
        with self.assertRaises(self.forge.GateRefused):
            self.forge.enforce_lane_quarantine(contract)
        runtime["package_exact"]["transformers"] = "5.25.0"
        self.forge.enforce_lane_quarantine(contract)
        runtime.pop("superseded_by")
        with self.assertRaises(self.forge.GateRefused):
            self.forge.enforce_lane_quarantine(contract)

    def test_migrated_fixture_still_runs_normal_gpu_admission(self) -> None:
        f = self.forge
        load = f.load_json
        fixture = load(CONTRACT_PATH)
        runtime = fixture["runtime"]
        runtime["laptop_lane_state"] = "MIGRATED_TO_FORGE_ENV"
        runtime["required_device_name"] = "fixture accelerator"
        runtime["package_exact"]["transformers"] = "5.25.0"
        query = mock.Mock(return_value={"temperature_c": 45, "utilization_pct": 0, "memory_free_mib": 8000})
        with mock.patch.object(f, "load_json", side_effect=lambda p: fixture if p == CONTRACT_PATH else load(p)), \
                mock.patch.object(f, "_verify_base", return_value=[]), mock.patch.object(f, "_git_identity", return_value={}):
            receipt = f.preflight(ROOT, True, gpu_samples=3, query=query, sleeper=lambda _: None)
            self.assertEqual(receipt["state"], "PASS", receipt)
            self.assertEqual(query.call_count, 3)
            query.return_value["temperature_c"] = 95
            refused = f.preflight(ROOT, True, gpu_samples=3, query=query, sleeper=lambda _: None)
            self.assertEqual(refused["state"], "BLOCKED")
            self.assertEqual(refused["checks"][-1]["id"], "GPU_ADMISSION")
            self.assertEqual(query.call_count, 4)

    def test_quarantine_is_nonretryable_and_precedes_lease_and_gpu_access(self) -> None:
        f = self.forge
        training = f.load_json(CONTRACT_PATH)["training"]
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
            f, "training_mutex"
        ) as lease, mock.patch.object(f, "sample_gpu") as sample, contextlib.redirect_stderr(io.StringIO()):
            base = ["--base-snapshot", directory]
            out = ["--output-dir", directory, "--confirmation", training["confirmation_phrase"]]
            for args in (["check-lane"], ["train", *base, *out], ["resume", *base, *out],
                         ["capacity-probe", *base, "--output", str(Path(directory) / "probe.json"),
                          "--confirmation", training["capacity_probe_confirmation_phrase"]]):
                with self.subTest(command=args[0]):
                    self.assertEqual(f.main(args), 5)
            lease.assert_not_called()
            sample.assert_not_called()
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_preflight_retains_read_only_checks_without_claiming_gpu_readiness(self) -> None:
        f = self.forge
        with mock.patch.object(f, "_verify_base", return_value=[]) as base, mock.patch.object(
            f, "_git_identity", return_value={}
        ) as git, mock.patch.object(f, "sample_gpu") as sample:
            for flags in ([], ["--check-gpu"], ["--check-gpu", "--probe"]):
                with self.subTest(flags=flags), contextlib.redirect_stdout(io.StringIO()) as stream:
                    self.assertEqual(f.main(["preflight", "--base-snapshot", str(ROOT), *flags]), 5)
                    report = json.loads(stream.getvalue())
                    self.assertEqual(report["state"], "BLOCKED")
                    checks = {row["id"]: row["state"] for row in report["checks"]}
                    self.assertEqual(checks["LANE_ADMISSION"], "BLOCKED")
                    self.assertEqual(checks["GPU_ADMISSION"], "NOT_EVALUATED")
                    if not flags:
                        for check in ("CURRICULUM_ADMISSION", "IMMUTABLE_BASE", "SOURCE_CONTROL"):
                            self.assertEqual(checks[check], "PASS")
                    self.assertFalse(any(report["external_mutations"].values()))
            base.assert_called_once()
            git.assert_called_once()
            sample.assert_not_called()

    def test_locked_work_rechecks_contract_before_source_or_output(self) -> None:
        f = self.forge
        profile = f.load_json(CONTRACT_PATH)["training"]
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(f, "_git_identity") as git:
            root = Path(directory)
            with self.assertRaisesRegex(f.GateRefused, "quarantined"):
                f._run_training_locked(root, root / "run", profile["confirmation_phrase"])
            with self.assertRaisesRegex(f.GateRefused, "quarantined"):
                f._run_capacity_probe_locked(root, root / "probe.json",
                                             profile["capacity_probe_confirmation_phrase"], 512)
            git.assert_not_called()
            self.assertEqual(list(root.iterdir()), [])

    def test_queue_rejects_work_before_writing_or_building(self) -> None:
        script = (CONTRACT_PATH.parent / "Invoke-SZLForgeQueue.ps1").read_text(encoding="utf-8")
        guard = script.index("& $Python $Runner check-lane")
        self.assertIn("if ($Mode -ne 'status')", script[:guard])
        self.assertLess(guard, script.index("New-Item"))
        self.assertLess(guard, script.index("& $Python $Runner build"))
        self.assertIn("exit $LASTEXITCODE", script[guard:script.index("New-Item")])


if __name__ == "__main__":
    unittest.main()
