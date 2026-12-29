#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Offline preflight for the image manifest, OTLP lock and P4 test profile."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "requirements-runtime.txt"
LOCK = "requirements-runtime-lock.txt"
PROFILE = ".github/requirements/ci-p4.in"
P4_LOCK = ".github/requirements/ci-p4.txt"
PRIMARY = ("fastapi", "starlette", "httpx", "cryptography", "psycopg")
PIN = re.compile(r"([a-zA-Z0-9_.-]+)(\[[a-zA-Z0-9_.,-]+\])?==([0-9][a-zA-Z0-9.+!-]*)")
HASH = re.compile(r"--hash=sha256:[a-f0-9]{64}")


def parse(path, text):
    locked = path in (LOCK, P4_LOCK)
    pins = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        spec, *hashes = line.split()
        match = PIN.fullmatch(spec)
        if not match or bool(hashes) != locked or not all(map(HASH.fullmatch, hashes)):
            raise ValueError(f"{path}:{number} invalid exact pin or SHA-256 list")
        name, extras, version = match.groups()
        name = re.sub("[-_.]+", "-", name).lower()
        if name in pins:
            raise ValueError(f"{path}:{number} duplicate {name}")
        pins[name] = (extras or "", version, frozenset(hashes))
    return pins


def check(files):
    runtime, lock, profile, p4 = (
        parse(path, files[path]) for path in (MANIFEST, LOCK, PROFILE, P4_LOCK)
    )
    errors = []
    for name, (extras, version, _) in runtime.items():
        if lock.get(name, ())[:2] != (extras, version):
            errors.append(f"{LOCK} must match {name}{extras}=={version}")
    for name in PRIMARY:
        if name not in runtime:
            errors.append(f"{MANIFEST} missing {name}")
            continue
        if profile.get(name) != runtime[name]:
            errors.append(f"{PROFILE} must match {name} in {MANIFEST}")
    if "pytest" not in profile:
        errors.append(f"{PROFILE} missing pytest")
    for name, (_, version, _) in profile.items():
        if name not in p4 or p4[name][1] != version:
            errors.append(f"{P4_LOCK} must pin {name}=={version}")
    if "psycopg" in runtime:
        extras, version, _ = runtime["psycopg"]
        if extras != "[binary]":
            errors.append(f"{MANIFEST} must request psycopg[binary]")
        for path, pins in ((LOCK, lock), (P4_LOCK, p4)):
            if pins.get("psycopg-binary", ())[:2] != ("", version):
                errors.append(f"{path} must pin psycopg-binary=={version}")
    for name in (*PRIMARY, "psycopg-binary"):
        if name in p4 and name in lock and not p4[name][2] <= lock[name][2]:
            errors.append(f"{P4_LOCK} has {name} hashes outside {LOCK}")
    return errors


class RuntimeLockParity(unittest.TestCase):
    def setUp(self):
        self.files = {path: (ROOT / path).read_text(encoding="utf-8")
                      for path in (MANIFEST, LOCK, PROFILE, P4_LOCK)}

    def test_checked_in_closures(self):
        errors = check(self.files)
        self.assertFalse(errors, "\n".join(errors))

    def test_manifest_and_lock_drift(self):
        for path, name in ((LOCK, "huggingface-hub"), (PROFILE, "fastapi"),
                           (P4_LOCK, "starlette"), (P4_LOCK, "pytest"),
                           (LOCK, "psycopg-binary"), (P4_LOCK, "psycopg-binary")):
            with self.subTest(path=path, name=name):
                changed = re.sub(rf"(?m)^{name}==\S+", f"{name}==0.0.0", self.files[path])
                self.assertNotEqual(changed, self.files[path])
                self.assertIn(name, "\n".join(check({**self.files, path: changed})))

    def test_missing_driver_or_extra(self):
        for path in (LOCK, PROFILE):
            with self.subTest(path=path):
                changed = self.files[path].replace("psycopg[binary]", "psycopg")
                self.assertIn("psycopg", "\n".join(check({**self.files, path: changed})))
        for path in (LOCK, P4_LOCK):
            with self.subTest(path=path):
                changed = re.sub(r"(?m)^psycopg-binary==.*$", "", self.files[path])
                self.assertIn("psycopg-binary", "\n".join(check({**self.files, path: changed})))

    def test_unrecognized_wheel(self):
        changed = re.sub(r"(?m)^(httpx==\S+) .+$", r"\1 --hash=sha256:" + "0" * 64, self.files[P4_LOCK])
        self.assertIn("httpx hashes", "\n".join(check({**self.files, P4_LOCK: changed})))

    def test_duplicate_aliases_and_invalid_pins(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            parse(MANIFEST, "huggingface_hub==1\nHuggingFace.Hub==2")
        for line in ("fastapi>=1", "fastapi==1", "fastapi==1 --hash=sha256:abc"):
            with self.subTest(line=line), self.assertRaises(ValueError):
                parse(LOCK, line)


if __name__ == "__main__":
    unittest.main(verbosity=2)
