#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Fixture tests for the read-only Linux host preflight (no host, unit or credential)."""

import builtins
import contextlib
import dataclasses
import io
import ipaddress
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import forever_home_preflight as preflight  # noqa: E402
from test_forever_home_gateway import write_fixture_models  # noqa: E402

PORTS = {"cloudflare_access": 18400, "tailscale": 18401, "khipu:latest": 18410, "receiptagent:latest": 18411}
HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
NON_AUTHORITY = ("served_weights_attested", "signer_verified", "fresh_signed_receipt_verified",
                 "authenticated_inference_verified", "edge_route_verified", "production_authorized",
                 "service_started_by_this_tool", "credentials_read", "external_effects_performed")


def proc_row(ip, port, state="0A"):
    packed = ipaddress.ip_address(ip).packed
    words = "".join("%08X" % int.from_bytes(packed[i:i + 4], sys.byteorder) for i in range(0, len(packed), 4))
    remote = "0" * len(words)
    return "   0: %s:%04X %s:0000 %s 00000000:00000000 00:00000000 00000000  0  0 1 1 0 100 0 0 10 0\n" % (
        words, port, remote, state)


class FakeSystemctl:
    def __init__(self, stdout, returncode=0, error=None):
        self.stdout, self.returncode, self.error, self.calls = stdout, returncode, error, []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, b"")


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="szl-fh-preflight-")
        root = pathlib.Path(self.tmp.name)
        self.pins, self.models = write_fixture_models(self.tmp.name)
        for path in self.models.values():
            os.chmod(path, 0o644)
        self.receipts = root / "receipts"
        self.receipts.mkdir(mode=0o700)
        self.config = root / "config.json"
        self.write_config()
        credentials = root / "credentials"
        credentials.mkdir(mode=0o700)
        self.credentials = []
        for token, source in preflight.CREDENTIAL_SOURCES:
            path = credentials / os.path.basename(source)
            path.write_bytes(b"fixture-not-a-secret")
            os.chmod(path, 0o600)
            self.credentials.append((token, str(path)))
        self.unit = root / "forever-home-gateway.service"
        shutil.copyfile(preflight.REVIEWED_UNIT, self.unit)
        self.install = root / "opt-source"
        for relative in preflight.SOURCE_FILES:
            target = self.install / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(preflight.REPO / relative, target)
        self.tcp, self.tcp6 = root / "tcp", root / "tcp6"
        self.write_sockets([("127.0.0.1", port) for port in PORTS.values()], [("::1", 22)])
        self.systemctl = FakeSystemctl(self.systemd_output())
        self.host = preflight.Host(
            unit_path=str(self.unit), install_root=str(self.install), credential_sources=tuple(self.credentials),
            credential_owner_uid=os.geteuid(), proc_tcp=str(self.tcp), proc_tcp6=str(self.tcp6),
            run=self.systemctl, pins=self.pins)

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(self, **changes):
        document = {
            "schema": "szl.forever-home-gateway-config/v1",
            "listeners": {"cloudflare_access": PORTS["cloudflare_access"], "tailscale": PORTS["tailscale"]},
            "upstreams": {pin.alias: {"port": PORTS[pin.alias], "gguf_path": self.models[pin.alias]}
                          for pin in self.pins},
            "receipts_dir": str(self.receipts),
        }
        document.update(changes)
        self.config.write_text(json.dumps(document), encoding="utf-8")

    def write_sockets(self, ipv4, ipv6):
        self.tcp.write_text(HEADER + "".join(proc_row(ip, port) for ip, port in ipv4)
                            + proc_row("127.0.0.1", 40000, state="01"), encoding="ascii")
        self.tcp6.write_text(HEADER + "".join(proc_row(ip, port) for ip, port in ipv6), encoding="ascii")

    def systemd_output(self, **changes):
        values = {"LoadState": "loaded", "ActiveState": "active", "FragmentPath": str(self.unit), **changes}
        return "".join("%s=%s\n" % item for item in values.items()).encode("utf-8")

    def codes(self, host=None, rehash=True):
        return preflight.observe(self.config, host or self.host, rehash=rehash)

    def test_apparently_complete_host_is_structural_only_and_nonauthoritative(self):
        self.assertEqual(self.codes(), [])
        result = preflight.assess([], "2026-12-28T00:00:00+00:00", True)
        self.assertEqual(result["state"], "STRUCTURAL_ONLY")
        for name in NON_AUTHORITY:
            self.assertIs(result[name], False, name)
        argv, kwargs = self.systemctl.calls[0]
        self.assertEqual(argv, ["systemctl", "show", "forever-home-gateway.service", "--no-pager",
                                "--property=LoadState,ActiveState,FragmentPath,DropInPaths"])
        self.assertEqual((kwargs["timeout"], kwargs["check"]), (10, False))

    def test_credential_files_are_never_opened(self):
        opened = []
        real_open, real_os_open = builtins.open, os.open

        def watch_open(path, *args, **kwargs):
            opened.append(os.fspath(path))
            return real_open(path, *args, **kwargs)

        def watch_os_open(path, *args, **kwargs):
            opened.append(os.fspath(path))
            return real_os_open(path, *args, **kwargs)

        with mock.patch.object(builtins, "open", watch_open), mock.patch.object(os, "open", watch_os_open):
            self.assertEqual(self.codes(), [])
        self.assertTrue(opened)
        for _token, path in self.credentials:
            self.assertNotIn(path, opened)

    def test_invalid_config_is_reported_without_model_or_listener_guesses(self):
        self.write_config(host="0.0.0.0")
        self.assertEqual(self.codes(), ["CONFIG_INVALID"])

    def test_model_file_findings(self):
        khipu = self.models[self.pins[0].alias]
        os.chmod(khipu, 0o664)
        self.assertEqual(self.codes(), ["MODEL_FILE_WRITABLE_BY_GROUP_OR_OTHER_KHIPU"])
        os.chmod(khipu, 0o644)
        self.assertEqual(self.codes(rehash=False),
                         ["MODEL_SHA256_NOT_CHECKED_KHIPU", "MODEL_SHA256_NOT_CHECKED_RECEIPTAGENT"])
        data = pathlib.Path(khipu).read_bytes()
        pathlib.Path(khipu).write_bytes(b"X" + data[1:])
        self.assertEqual(self.codes(), ["MODEL_SHA256_MISMATCH_KHIPU"])
        pathlib.Path(khipu).write_bytes(data + b"X")
        self.assertEqual(self.codes(), ["MODEL_SIZE_MISMATCH_KHIPU"])
        os.unlink(khipu)
        os.symlink(self.models[self.pins[1].alias], khipu)
        self.assertEqual(self.codes(), ["MODEL_FILE_NOT_REGULAR_KHIPU"])
        os.unlink(khipu)
        self.assertEqual(self.codes(), ["MODEL_FILE_MISSING_KHIPU"])

    def test_receipts_directory_findings(self):
        os.chmod(self.receipts, 0o750)
        self.assertEqual(self.codes(), ["RECEIPTS_DIRECTORY_ACCESSIBLE_BY_GROUP_OR_OTHER"])
        os.rmdir(self.receipts)
        self.assertEqual(self.codes(), ["RECEIPTS_DIRECTORY_MISSING"])
        self.receipts.write_text("x")
        self.assertEqual(self.codes(), ["RECEIPTS_DIRECTORY_NOT_DIRECTORY"])

    def test_every_port_must_listen_on_loopback_only(self):
        listening = [("127.0.0.1", port) for port in PORTS.values()]
        self.write_sockets(listening[1:], [])
        self.assertEqual(self.codes(), ["GATEWAY_CLOUDFLARE_ACCESS_NOT_LISTENING"])
        for ipv4, ipv6, expected in (
                ([("0.0.0.0", PORTS["khipu:latest"])], [], "UPSTREAM_KHIPU_EXPOSED_BEYOND_LOOPBACK"),
                ([("100.113.110.60", PORTS["tailscale"])], [], "GATEWAY_TAILSCALE_EXPOSED_BEYOND_LOOPBACK"),
                ([], [("::", PORTS["receiptagent:latest"])], "UPSTREAM_RECEIPTAGENT_EXPOSED_BEYOND_LOOPBACK"),
                ([], [("::1", PORTS["cloudflare_access"])], None),
                ([], [("::ffff:127.0.0.1", PORTS["cloudflare_access"])], None)):
            with self.subTest(ipv4=ipv4, ipv6=ipv6):
                self.write_sockets(listening + ipv4, ipv6)
                self.assertEqual(self.codes(), [expected] if expected else [])
        self.write_sockets(listening, [])
        self.tcp6.unlink()
        self.assertEqual(self.codes(), [])
        self.tcp.write_text(HEADER + "   0: 0100007F 00000000:0000 0A\n", encoding="ascii")
        self.assertEqual(self.codes(), ["LISTENER_READBACK_UNAVAILABLE"])
        self.tcp.unlink()
        self.assertEqual(self.codes(), ["LISTENER_READBACK_UNAVAILABLE"])

    def test_credential_source_metadata_findings(self):
        bearer = self.credentials[0][1]
        os.chmod(bearer, 0o640)
        self.assertEqual(self.codes(), ["CREDENTIAL_SOURCE_ACCESSIBLE_BY_GROUP_OR_OTHER_BEARER"])
        os.unlink(bearer)
        self.assertEqual(self.codes(), ["CREDENTIAL_SOURCE_MISSING_BEARER"])
        os.symlink(self.credentials[1][1], bearer)
        self.assertEqual(self.codes(), ["CREDENTIAL_SOURCE_NOT_REGULAR_BEARER"])
        other_owner = dataclasses.replace(self.host, credential_owner_uid=os.geteuid() + 1)
        self.assertEqual(self.codes(other_owner), ["CREDENTIAL_SOURCE_NOT_REGULAR_BEARER",
                                                   "CREDENTIAL_SOURCE_NOT_ROOT_OWNED_SIGNER"])

    def test_unit_and_source_copy_must_match_the_reviewed_checkout(self):
        self.unit.write_text(self.unit.read_text() + "Environment=X=1\n")
        self.assertEqual(self.codes(), ["UNIT_FILE_DRIFT"])
        self.unit.unlink()
        self.assertEqual(self.codes(), ["UNIT_FILE_MISSING"])
        shutil.copyfile(preflight.REVIEWED_UNIT, self.unit)
        copied = self.install / preflight.SOURCE_FILES[0]
        copied.write_text(copied.read_text() + "\n# drift\n")
        self.assertEqual(self.codes(), ["SOURCE_FILE_DRIFT"])
        copied.unlink()
        self.assertEqual(self.codes(), ["SOURCE_FILE_MISSING"])
        same = dataclasses.replace(self.host, install_root=str(preflight.REPO))
        self.assertEqual(self.codes(same), ["SOURCE_REFERENCE_IS_INSTALLED_COPY"])

    def test_systemd_findings_and_unavailable_readbacks(self):
        for output, expected in (
                (self.systemd_output(LoadState="not-found", ActiveState="inactive", FragmentPath=""),
                 ["UNIT_FRAGMENT_UNEXPECTED", "UNIT_NOT_ACTIVE", "UNIT_NOT_LOADED"]),
                (self.systemd_output(ActiveState="failed"), ["UNIT_NOT_ACTIVE"]),
                (self.systemd_output(DropInPaths="/etc/systemd/system/x.d/override.conf"),
                 ["UNIT_DROP_IN_PRESENT"]),
                (self.systemd_output(FragmentPath="/run/systemd/system/forever-home-gateway.service"),
                 ["UNIT_FRAGMENT_UNEXPECTED"])):
            with self.subTest(expected=expected):
                host = dataclasses.replace(self.host, run=FakeSystemctl(output))
                self.assertEqual(self.codes(host), expected)
        for fake in (FakeSystemctl(b"", error=FileNotFoundError("systemctl")),
                     FakeSystemctl(b"", error=subprocess.TimeoutExpired("systemctl", 10)),
                     FakeSystemctl(self.systemd_output(), returncode=1),
                     FakeSystemctl(self.systemd_output() + b"ExecStart=x\n"),
                     FakeSystemctl(self.systemd_output() + b"LoadState=loaded\n"),
                     FakeSystemctl(b"\xff\n"), FakeSystemctl(b"x" * 16385), FakeSystemctl(b"LoadState\n")):
            with self.subTest(stdout=fake.stdout[:20], error=fake.error):
                host = dataclasses.replace(self.host, run=fake)
                self.assertEqual(self.codes(host), ["SYSTEMD_READBACK_UNAVAILABLE"])

    def test_cli_exit_codes_exclusive_output_and_platform(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            target = pathlib.Path(folder) / "preflight.json"
            argv = ["--config", str(self.config), "--output", str(target)]
            self.assertEqual(preflight.main(argv, self.host), 0)
            receipt = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual((receipt["state"], receipt["production_authorized"]), ("STRUCTURAL_ONLY", False))
            self.assertEqual(preflight.main(argv, self.host), 3)
            self.assertEqual(preflight.main(["--config", str(self.config), "--skip-rehash"], self.host), 2)
        inside = preflight.REPO / "ops" / "forever-home-gateway" / "never-written.json"
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(preflight.main(["--config", str(self.config), "--output", str(inside)], self.host), 3)
            with mock.patch.object(preflight.sys, "platform", "win32"):
                self.assertEqual(preflight.main(["--config", str(self.config)], self.host), 3)
        self.assertFalse(inside.exists())
        self.assertIn('"code": "LINUX_HOST_REQUIRED"', printed.getvalue())

    def test_proc_net_parser_decodes_host_order_words(self):
        rows = preflight.parse_proc_net_tcp(HEADER + proc_row("127.0.0.1", 18400) + proc_row("10.0.0.5", 22, "01"),
                                            False)
        self.assertEqual(rows, [(ipaddress.ip_address("127.0.0.1"), 18400)])
        rows = preflight.parse_proc_net_tcp(HEADER + proc_row("::1", 18401), True)
        self.assertEqual(rows, [(ipaddress.ip_address("::1"), 18401)])
        for text, ipv6 in ((HEADER + proc_row("::1", 1), False), (HEADER + "x\n", False),
                           (HEADER + "   0: 0100007F:00ZZ 00000000:0000 0A\n", False)):
            with self.subTest(text=text[-40:]):
                with self.assertRaises(ValueError):
                    preflight.parse_proc_net_tcp(text, ipv6)


if __name__ == "__main__":
    unittest.main()
