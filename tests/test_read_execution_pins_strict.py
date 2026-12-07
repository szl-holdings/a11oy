"""Offline regression: execution-pin environment assignments are single-line."""
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "strict_pin_reader",
    Path(__file__).resolve().parents[1] / ".github/scripts/read_execution_pins.py",
)
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)

FIRST = "A11OY_EXECUTION_HF_REVISION"
SECOND = "A11OY_EXECUTION_BOOT_ID"


class Response:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({"value": self.value}).encode("utf-8")


class StrictPinReaderTests(unittest.TestCase):
    def run_reader(self, values, expected, initial=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "env"
            if initial is not None:
                path.write_bytes(initial)
            def reply(request, timeout=None):
                return Response(values[request.full_url.rsplit("/", 1)[-1]])
            args = ["--repository", "fixture/repository", "--names", ",".join(values),
                    "--github-env", str(path)]
            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "fixture-only"}), \
                 mock.patch.object(reader.urllib.request, "urlopen", side_effect=reply), \
                 redirect_stdout(io.StringIO()) as output:
                rc = reader.main(args)
            self.assertEqual(rc, expected)
            if expected == 3:
                self.assertIn("PIN_VARIABLE_INVALID", output.getvalue())
                if initial is None:
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(path.read_bytes(), initial)
            else:
                self.assertIn("PIN_READ_GREEN", output.getvalue())
                self.assertEqual(path.read_text(), "".join(
                    name + "=" + value + "\n" for name, value in values.items()))

    def test_valid_single_line(self):
        self.run_reader({FIRST: "a" * 40, SECOND: "boot-fixture_0:1.2"}, 0)

    def test_trailing_lf(self):
        self.run_reader({SECOND: "boot-fixture\n"}, 3)

    def test_trailing_crlf(self):
        self.run_reader({SECOND: "boot-fixture\r\n"}, 3)

    def test_embedded_lf(self):
        self.run_reader({SECOND: "boot-fixture\nEXTRA=fixture"}, 3)

    def test_unicode_line_separator(self):
        self.run_reader({SECOND: "boot-fixture\u2028"}, 3)

    def test_space(self):
        self.run_reader({SECOND: "boot fixture"}, 3)

    def test_empty(self):
        self.run_reader({SECOND: ""}, 3)

    def test_invalid_second_value_preserves_preexisting_file(self):
        self.run_reader({FIRST: "a" * 40, SECOND: "boot-fixture\n"},
                        3, initial=b"EXISTING=fixture\n")


if __name__ == "__main__":
    unittest.main()
