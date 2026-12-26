"""Regression floors for the transitive dependency bumps in the security posture work.

Each row pins a lockfile package to the first version that fixes a tracked
advisory (Dependabot alert or Scorecard VulnerabilitiesID finding, issue #1714).
Any version at or above the floor passes, so unrelated upgrades are unaffected;
regressing below a floor fails this test instead of waiting for the next scan.

Covered advisories and where they were fixed:

- GHSA-37g9-w4hg-h9qr (npm ws, DoS in header parsing)      -> ws >= 8.23.0
- GHSA-rfgr-cjwv-66j6 (npm semver ReDoS)                    -> semver >= 6.3.2 / >= 7.8.6
- Dependabot #338 (es-toolkit prototype pollution family)   -> es-toolkit >= 1.53.1
- Dependabot #339 (postcss-selector-parser quadratic parse) -> postcss-selector-parser >= 7.1.8
"""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FLOORS = [
    # (lockfile, package, minimum_major, floor) — floors are scoped per major
    # line: GHSA-rfgr-cjwv-66j6 is fixed by 5.7.3 / 6.3.2 / 7.8.6 on their
    # respective majors, so a 6.x entry only has to satisfy the 6.x floor.
    ("ops/alert-relay-worker/package-lock.json", "ws", 8, (8, 23, 0)),
    ("ops/email-sender-worker/package-lock.json", "ws", 8, (8, 23, 0)),
    ("ops/x402-bazaar-worker/verification/package-lock.json", "ws", 8, (8, 23, 0)),
    ("web/civilian-observatory/package-lock.json", "postcss-selector-parser", 7, (7, 1, 8)),
    ("web/civilian-observatory/package-lock.json", "semver", 6, (6, 3, 2)),
    ("docs/site/package-lock.json", "es-toolkit", 1, (1, 53, 1)),
    ("package-lock.json", "semver", 6, (6, 3, 2)),
    ("package-lock.json", "semver", 7, (7, 8, 6)),
]

NUMERIC = re.compile(r"^[0-9]+(?:\.[0-9]+)*$")


def numeric_key(version):
    return tuple(int(part) for part in version.split("."))


class LockfileSecurityFloorTests(unittest.TestCase):
    def test_no_lockfile_entry_below_a_security_floor(self):
        violations = []
        for lock_rel, package, minimum_major, floor in FLOORS:
            lock_path = ROOT / lock_rel
            self.assertTrue(lock_path.is_file(), f"missing lockfile: {lock_rel}")
            packages = json.loads(lock_path.read_text(encoding="utf-8")).get("packages", {})
            for entry_path, meta in packages.items():
                base = entry_path.rsplit("node_modules/", 1)[-1]
                if base != package:
                    continue
                version = str(meta.get("version") or "")
                if not NUMERIC.fullmatch(version):
                    violations.append(f"{lock_rel}: {package}@{version!r} is not a plain semver")
                    continue
                key = numeric_key(version)
                if key[0] != minimum_major:
                    # A different major line is governed by its own floor row.
                    continue
                if key < floor:
                    violations.append(
                        f"{lock_rel}: {package}@{version} is below the security floor "
                        f"{'.'.join(map(str, floor))}"
                    )
        self.assertEqual(violations, [], "security floor regressions:\n  " + "\n  ".join(violations))

    def test_security_overrides_stay_declared(self):
        # The bumped versions are enforced by npm overrides in the consuming
        # package.json files (miniflare/viem exact-pin ws@8.21.0; the
        # civilian-observatory override held postcss-selector-parser at 7.1.6).
        # If an override is removed, the next resolution silently reintroduces
        # the vulnerable versions.
        expected = [
            ("ops/alert-relay-worker/package.json", "ws", "8.23.0"),
            ("ops/email-sender-worker/package.json", "ws", "8.23.0"),
            ("ops/x402-bazaar-worker/verification/package.json", "ws", "8.23.0"),
            ("web/civilian-observatory/package.json", "postcss-selector-parser", "7.1.8"),
        ]
        for pkg_rel, key, value in expected:
            doc = json.loads((ROOT / pkg_rel).read_text(encoding="utf-8"))
            self.assertEqual(
                (doc.get("overrides") or {}).get(key),
                value,
                f"{pkg_rel}: overrides['{key}'] must stay pinned at {value}",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
