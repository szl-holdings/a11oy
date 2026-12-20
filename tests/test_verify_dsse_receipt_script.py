# SPDX-License-Identifier: Apache-2.0
import os
import subprocess
import sys

import pytest

pytest.importorskip("cryptography")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "verify_dsse_receipt.py")


def test_self_test_passes_and_rejects_unknown_keys():
    out = subprocess.run([sys.executable, SCRIPT, "--self-test"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "unknown_key_rejected=True" in out.stdout
    assert "wrong_key_rejected=True" in out.stdout
    assert "tamper_rejected=True" in out.stdout


def test_missing_key_id_is_refused():
    out = subprocess.run([sys.executable, SCRIPT, "nonexistent.json"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 2
