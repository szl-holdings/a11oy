#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Execute the exact deploy-window script with only curl and python stubbed.

WINDOW_RUN is held byte-equal to hf-sync.yml by the preflight exact-step
contract in test_hf_manual_prerequisites_workflow, so these cases exercise the
shipped shell, not a copy. Nothing here reaches a network or a provider.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_hf_manual_prerequisites_workflow import WINDOW_ENV, WINDOW_RUN  # noqa: E402

LIVE = "a" * 40
MAIN = "b" * 40
HOLD = "::error::PUBLICATION_HELD_AUTOMATIC_RELEASE_FREEZE"


def run_window(*, stage="RUNNING", dispatch="false", freeze=None, live=None, responses=None, reads=None):
    bash = shutil.which("bash")
    python3 = shutil.which("python3")
    if bash is None or python3 is None:
        raise unittest.SkipTest("bash and python3 are required to execute the window script")
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        stubs = root / "bin"
        stubs.mkdir()
        calls = root / "python-calls.log"
        responses = responses if responses is not None else [(0, 200, LIVE if live is None else live)]
        (root / "responses.json").write_text(json.dumps(responses))
        (stubs / "curl").write_text("#!" + python3 + "\n" + r"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
assert args[0] == "-q"
assert args[-1] == "https://example.invalid/api/build-info"
assert args[args.index("--max-time") + 1] == "20"
assert args[args.index("--max-filesize") + 1] == "262144"
assert args[args.index("--write-out") + 1] == "%{http_code}"
assert args[args.index("--proto") + 1] == "=https"
out = Path(args[args.index("--output") + 1])
log = out.parent / "curl.log"
count = len(log.read_text().splitlines()) if log.exists() else 0
with log.open("a") as handle:
    print(out.name, file=handle)
rc, status, payload = json.loads((out.parent / "responses.json").read_text())[count]
out.write_text(payload["raw"] if isinstance(payload, dict) else json.dumps({"build": {"revision": payload}}))
print(status, end="")
sys.exit(rc)
""")
        (stubs / "python").write_text("#!/bin/sh\nprintf '%s\\n' \"$*\" >> " + str(calls) + "\n")
        (stubs / "python3").write_text("#!/bin/sh\nexec " + python3 + " \"$@\"\n")
        for stub in stubs.iterdir():
            stub.chmod(0o755)
        output = root / "github-output"
        output.write_text("")
        env = {"PATH": str(stubs) + os.pathsep + "/usr/bin:/bin", "STAGE": stage,
               "DISPATCH_WINDOW": dispatch, "GITHUB_SHA": MAIN, "GITHUB_OUTPUT": str(output),
               "RUNNER_TEMP": str(root), "CANONICAL_ORIGIN": "https://example.invalid"}
        if freeze is not None:
            env["RELEASE_FREEZE"] = freeze
        done = subprocess.run([bash, "-c", WINDOW_RUN], env=env, capture_output=True,
                              text=True, timeout=60, check=False)
        if reads is not None and (root / "curl.log").exists():
            reads.extend((root / "curl.log").read_text().splitlines())
        invoked = calls.read_text() if calls.exists() else ""
        return done.returncode, done.stdout + done.stderr, output.read_text(), invoked


class AutomaticReleaseFreezeTests(unittest.TestCase):
    def test_timeout_discards_partial_data_and_rechecks_the_fresh_result(self):
        reads = []
        rc, text, output, invoked = run_window(
            responses=[(28, 200, LIVE), (0, 200, MAIN)], reads=reads)
        self.assertEqual((rc, output, invoked), (0, "open=false\n", ""), text)
        self.assertEqual(reads, ["window-build-info-1.json", "window-build-info-2.json"])

    def test_timeout_does_not_bypass_fenced_admission_or_freeze(self):
        responses = [(28, 200, MAIN), (0, 200, LIVE)]
        rc, text, output, invoked = run_window(responses=responses)
        self.assertEqual((rc, output), (0, ""), text)
        self.assertEqual(invoked.count("capture --origin"), 1)
        self.assertEqual(invoked.count("--expected-live-sha " + LIVE), 1)
        rc, text, output, invoked = run_window(responses=responses, freeze="true")
        self.assertEqual((rc, output, invoked), (1, "", ""))
        self.assertIn(HOLD, text)

    def test_unavailable_read_never_admits_or_retries_non_timeouts(self):
        for rows in [
            [(28, 200, LIVE), (28, 200, MAIN)],
            [(28, 200, MAIN), (22, 403, LIVE)],
            [(22, 401, MAIN)], [(22, 503, LIVE)], [(60, 0, LIVE)], [(0, 302, MAIN)],
            [(0, 200, {"raw": "partial"})], [(0, 200, "not-a-sha")],
            [(0, 200, {"raw": '{"build":null,"build":{"revision":"' + LIVE + '"}}'})],
            [(0, 200, {"raw": " " * 262145 + '{"build":{"revision":"' + MAIN + '"}}'})],
        ]:
            with self.subTest(status=rows[-1][:2]):
                reads = []
                rc, text, output, invoked = run_window(responses=rows, reads=reads)
                self.assertEqual((rc, output, invoked), (1, "", ""))
                self.assertEqual(len(reads), len(rows))
                self.assertIn("PUBLICATION_BLOCKED_DEPLOY_WINDOW_CLOSED", text)
                self.assertNotIn("Traceback", text)

    def test_freeze_is_read_from_its_own_repository_variable(self):
        self.assertEqual(WINDOW_ENV["RELEASE_FREEZE"], "${{ vars.A11OY_AUTOMATIC_RELEASE_FREEZE }}")

    def test_unset_or_false_freeze_keeps_fenced_admission_path(self):
        for freeze in (None, "", "false"):
            with self.subTest(freeze=freeze):
                code, text, _, invoked = run_window(freeze=freeze)
                self.assertEqual(code, 0, text)
                self.assertIn("capture --origin", invoked)
                self.assertIn("--expected-live-sha " + LIVE, invoked)
                self.assertNotIn(HOLD, text)

    def test_any_other_freeze_value_holds_before_capture_or_admission(self):
        for freeze in ("true", "TRUE", "1", "yes", "review-2026-11-19"):
            with self.subTest(freeze=freeze):
                code, text, output, invoked = run_window(freeze=freeze)
                self.assertEqual(code, 1)
                self.assertIn(HOLD, text)
                self.assertEqual(invoked, "")
                self.assertNotIn("open=true", output)

    def test_freeze_leaves_explicit_operator_paths_and_current_main_unchanged(self):
        self.assertEqual(run_window(stage="PAUSED", freeze="true")[0::2], (0, "open=true\n"))
        self.assertEqual(run_window(dispatch="true", freeze="true")[0::2], (0, "open=true\n"))
        self.assertEqual(run_window(freeze="true", live=MAIN)[0::2], (0, "open=false\n"))

    def test_freeze_with_unreadable_live_revision_still_fails_closed(self):
        code, text, output, invoked = run_window(freeze="true", live="")
        self.assertEqual(code, 1)
        self.assertIn("PUBLICATION_BLOCKED_DEPLOY_WINDOW_CLOSED", text)
        self.assertEqual((output, invoked), ("", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
