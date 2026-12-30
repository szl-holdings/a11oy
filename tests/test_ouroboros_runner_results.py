#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Exercise the result adapter and producer formatter without executing modules."""
import ast
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def function(path, name, namespace):
    tree = ast.parse(path.read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


class RunnerResultsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.adapter = staticmethod(function(ROOT / "serve.py", "_ouroboros_run_all_sync", {
            "__file__": str(ROOT / "serve.py"),
            "_OUROBOROS_MODULES": [{"module": "alpha.py"}, {"module": "beta.py"}],
        }))

    def run_output(self, output, code=0):
        with patch.object(Path, "exists", return_value=True), patch.object(
            subprocess, "run", return_value=SimpleNamespace(stdout=output, returncode=code)
        ) as run:
            result = self.adapter()
        self.assertEqual(run.call_count, 1)
        self.assertEqual(result["tests_run"], 2)
        self.assertEqual(sum(result[k] for k in ("tests_pass", "tests_fail", "tests_blocked")), 2)
        return result

    def test_complete_green(self):
        result = self.run_output("[alpha.py]\n Status: GREEN\n[beta.py]\n Status: GREEN\n")
        self.assertEqual(result["verdict"], "GREEN")
        self.assertEqual(result["tests_pass"], 2)

    def test_error_cannot_borrow_next_module_green(self):
        result = self.run_output("[alpha.py]\n ERROR: failed\n[beta.py]\n Status: GREEN\n", 1)
        self.assertEqual(result["receipts"][0]["status"], "BLOCKED")
        self.assertEqual(result["tests_pass"], 0)

    def test_missing_status_cannot_borrow_next_module(self):
        result = self.run_output("[alpha.py]\n no result\n[beta.py]\n Status: GREEN\n")
        self.assertEqual(result["receipts"][0]["status"], "UNAVAILABLE")
        self.assertEqual(result["tests_pass"], 1)

    def test_nonzero_exit_cannot_be_green(self):
        for code in (1, 2, -9):
            with self.subTest(code=code):
                result = self.run_output("[alpha.py]\n Status: GREEN\n[beta.py]\n Status: GREEN\n", code)
                self.assertEqual(result["tests_pass"], 0)
                self.assertEqual(result["verdict"], "BLOCKED")

    def test_exact_status_required(self):
        for value in ("GREENISH", "GREEN trailing", "GREEN RED", "", "UNKNOWN", "REDISH"):
            with self.subTest(value=value):
                result = self.run_output(f"[alpha.py]\n Status: {value}\n[beta.py]\n Status: GREEN\n")
                self.assertEqual(result["receipts"][0]["status"], "BLOCKED")

    def test_conflicting_or_duplicate_status_is_blocked(self):
        for value in ("GREEN", "RED (1 fail)", "ERROR: failed"):
            with self.subTest(value=value):
                result = self.run_output(f"[alpha.py]\n Status: GREEN\n Status: {value}\n[beta.py]\n Status: GREEN\n")
                self.assertEqual(result["receipts"][0]["status"], "BLOCKED")

    def test_duplicate_module_section_is_blocked(self):
        result = self.run_output("[alpha.py]\n Status: GREEN\n[alpha.py]\n Status: GREEN\n[beta.py]\n Status: GREEN\n")
        self.assertEqual(result["receipts"][0]["status"], "BLOCKED")

    def test_error_line_overrides_a_green_line(self):
        result = self.run_output("[alpha.py]\n Status: GREEN\n ERROR: failure\n[beta.py]\n Status: GREEN\n")
        self.assertEqual(result["receipts"][0]["status"], "BLOCKED")

    def test_unknown_module_is_a_boundary(self):
        result = self.run_output("[alpha.py]\n[unknown.py]\n Status: GREEN\n[beta.py]\n Status: GREEN\n")
        self.assertEqual(result["receipts"][0]["status"], "UNAVAILABLE")

    def test_header_must_occupy_its_own_line(self):
        result = self.run_output("prefix [alpha.py]\n Status: GREEN\n[beta.py]\n Status: GREEN\n")
        self.assertEqual(result["receipts"][0]["status"], "UNAVAILABLE")

    def test_malformed_header_cannot_attach_result_to_previous_module(self):
        for header in ("[beta.py] trailing", "[]", "[beta.py", "[[beta.py]]",
                       "[ beta.py]", "[two words.py]", "[\tbad.py", "[  ]", "[UNKNOWN.PY]"):
            with self.subTest(header=header):
                result = self.run_output(f"[alpha.py]\n{header}\n Status: GREEN\n[beta.py]\n Status: GREEN\n")
                self.assertEqual(result["receipts"][0]["status"], "UNAVAILABLE")

    def test_crlf_native_lines(self):
        result = self.run_output("[alpha.py]\r\n Status: GREEN\r\n[beta.py]\r\n Status: GREEN\r\n")
        self.assertEqual(result["verdict"], "GREEN")

    def test_bracketed_diagnostics_preserve_module_result(self):
        result = self.run_output("[alpha.py]\n [v14 A3] OK tests\n [pass]\n [step 3] inspected example.py\n Status: GREEN\n[beta.py]\n Status: GREEN\n")
        self.assertEqual(result["verdict"], "GREEN")

    def test_real_formatter_roundtrip(self):
        for outcome in ("green", "red", "error"):
            with self.subTest(outcome=outcome):
                def module(name, path):
                    if name == "alpha.py" and outcome == "error":
                        raise RuntimeError("fixture failure")
                    return None, int(name == "alpha.py" and outcome == "red")
                producer = function(ROOT / "OUROBOROS_RUN_ALL.py", "_run_all", {
                    "os": os, "tempfile": tempfile, "pathlib": __import__("pathlib"),
                    "time": time, "sys": sys, "_MODULE_FILES": ["alpha.py", "beta.py"],
                    "_MODULE_DOIS": {"alpha.py": "10.0000/fixture", "beta.py": "10.0000/fixture"},
                    "_write_modules": lambda path: None, "_run_module": module,
                })
                output = io.StringIO()
                with patch.dict(os.environ, {"GDW_DURABLE_STORAGE": ""}), contextlib.redirect_stdout(output):
                    with self.assertRaises(SystemExit) as exit_result:
                        producer()
                result = self.run_output(output.getvalue(), exit_result.exception.code)
                self.assertEqual(result["verdict"], {"green": "GREEN", "red": "RED", "error": "BLOCKED"}[outcome])

    def test_absent_runner_is_unavailable(self):
        with patch.object(Path, "exists", return_value=False), patch.object(subprocess, "run") as run:
            result = self.adapter()
        run.assert_not_called()
        self.assertEqual(result["tests_blocked"], 2)
        self.assertEqual(result["verdict"], "BLOCKED")

    def test_timeout_is_blocked(self):
        with patch.object(Path, "exists", return_value=True), patch.object(
            subprocess, "run", side_effect=subprocess.TimeoutExpired("fixture", 120)
        ):
            result = self.adapter()
        self.assertEqual(result["tests_blocked"], 2)
        self.assertEqual(result["verdict"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
