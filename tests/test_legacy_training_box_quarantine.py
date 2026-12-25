"""Negative controls for the quarantined legacy laptop training lane.

Enforces the 2026-12-25 owner work order (dev payload, section 2): the
obsolete laptop-targeted unsloth-cascade training lane stays out of the
active tree, no requirements file reintroduces a transformers pin below
the GHSA-p9cj-vqc4-6qf6 patched floor (5.25.0), and the laptop admission
path refuses to launch workloads (a fail-closed quarantine, not a doc
note). Offline and stdlib-only, mirroring tests/test_grype_gate_contract.py.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import unittest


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
    def test_training_box_directory_is_absent(self) -> None:
        self.assertFalse(
            TRAINING_BOX.exists(),
            "training/box/ must not return to the active tree while the "
            "legacy laptop lane is quarantined (see "
            "training/QUARANTINE-legacy-box-20261225.md)",
        )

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

    def test_contract_declares_the_lane_quarantined(self) -> None:
        import json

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

    def test_enforce_gate_is_satisfied_by_a_cleared_lane(self) -> None:
        contract = {"runtime": {"laptop_lane_state": "MIGRATED_TO_FORGE_ENV"}}
        self.forge.enforce_lane_quarantine(contract)  # must not raise
        self.forge.enforce_lane_quarantine({})  # legacy contracts: no field, no refusal


if __name__ == "__main__":
    unittest.main()
