#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline startup checks: pins, strict config, rehash, credentials, unit, reuse."""

import http.client
import importlib.util
import inspect
import json
import os
import pathlib
import secrets
import socket
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import forever_home_config as config  # noqa: E402
import forever_home_gateway as gateway  # noqa: E402
import forever_home_preflight as preflight  # noqa: E402
from test_forever_home_gateway import UpstreamFixture, QuietServer, completion, fixture_pem, start, \
    write_fixture_models  # noqa: E402

VM_DIR = HERE.parent / "vm-model-gateway"
UNIT = (HERE / "forever-home-gateway.service").read_text(encoding="utf-8")
SECRET_FREE_ENV = {name: value for name, value in os.environ.items()
                   if name not in gateway.SIGNER_ENV_NAMES and name != "CREDENTIALS_DIRECTORY"}


def load_vm_gateway():
    saved = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location("vm_model_gateway_reference", VM_DIR / "gateway.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # inspect.getsource resolves classes through sys.modules
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path[:] = saved


def readme_example_config():
    text = (HERE / "README.md").read_text(encoding="utf-8")
    block = text.split("<!-- example-config -->", 1)[1].split("```json\n", 1)[1].split("```", 1)[0]
    return block.encode("utf-8")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def config_bytes(listeners=None, upstreams=None, receipts_dir="/var/lib/szl-forever-home-gateway", **extra):
    document = {
        "schema": config.CONFIG_SCHEMA,
        "listeners": listeners or {"cloudflare_access": 18400, "tailscale": 18401},
        "upstreams": upstreams or {
            pin.alias: {"port": 18410 + index, "gguf_path": "/srv/szl-models/" + pin.filename}
            for index, pin in enumerate(config.MODEL_PINS)},
        "receipts_dir": receipts_dir,
        **extra,
    }
    return json.dumps(document).encode("utf-8")


class PinTests(unittest.TestCase):
    def test_exactly_two_aliases_with_hugging_face_lfs_pins(self):
        self.assertEqual([(pin.alias, pin.source, pin.size_bytes, pin.sha256) for pin in config.MODEL_PINS], [
            ("khipu:latest",
             "SZLHOLDINGS/SZL-Khipu-1.5B-GGUF@67d60ec577730747055491640cfb91fc4a4b5d25/SZL-Khipu-1.5B-Q4_K_M.gguf",
             986047904, "13c1a1993063e1dff92f7413ccf48eaca6d48efc8801ae9af35961ae3396623a"),
            ("receiptagent:latest",
             "SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent-GGUF@5f6a439a67c3eac250b90a21238892405f47c94c"
             "/SZL-Forge-1.5B-ReceiptAgent-Q4_K_M.gguf",
             986048416, "5b890429a4059e78fc52831a2cdedb52667f27f9c2d433804050c9ff7b8da252"),
        ])
        for pin in config.MODEL_PINS:
            self.assertRegex(pin.revision, r"\A[0-9a-f]{40}\Z")
            self.assertRegex(pin.sha256, r"\A[0-9a-f]{64}\Z")

    def test_client_profile_defaults_name_the_same_two_aliases(self):
        source = (HERE.parents[1] / "a11oy_code_orchestrator.py").read_text(encoding="utf-8")
        self.assertIn('"ReceiptAgent-v1": "receiptagent:latest"', source)
        self.assertIn('"BrainNavigator-v1": "khipu:latest"', source)
        self.assertIn("not 1 <= limit <= 2048", source)
        self.assertEqual(gateway.MAX_TOKENS, 2048)


class ConfigTests(unittest.TestCase):
    def test_readme_example_parses(self):
        parsed = config.parse_config(readme_example_config())
        self.assertEqual([name for name, _port in parsed.listeners], list(config.INGRESSES))
        self.assertEqual(len({port for _name, port in parsed.listeners} | {u.port for u in parsed.upstreams}), 4)

    def test_strict_config_refusals(self):
        default_upstreams = json.loads(config_bytes())["upstreams"]
        khipu, receiptagent = (pin.alias for pin in config.MODEL_PINS)
        bad = {
            "duplicate_key": b'{"schema":"a","schema":"b"}',
            "nonfinite": config_bytes().replace(b"18400", b"NaN"),
            "not_utf8": b"\xff\xfe",
            "too_large": b" " * (config.MAX_CONFIG_BYTES + 1),
            "unknown_top": config_bytes(host="0.0.0.0"),
            "schema": config_bytes().replace(config.CONFIG_SCHEMA.encode(), b"szl.other/v1"),
            "missing_listener": config_bytes(listeners={"cloudflare_access": 18400}),
            "extra_listener": config_bytes(listeners={"cloudflare_access": 18400, "tailscale": 18401,
                                                      "public": 18402}),
            "port_bool": config_bytes(listeners={"cloudflare_access": True, "tailscale": 18401}),
            "port_string": config_bytes(listeners={"cloudflare_access": "18400", "tailscale": 18401}),
            "port_privileged": config_bytes(listeners={"cloudflare_access": 80, "tailscale": 18401}),
            "port_range": config_bytes(listeners={"cloudflare_access": 65536, "tailscale": 18401}),
            "port_collision": config_bytes(listeners={"cloudflare_access": 18410, "tailscale": 18401}),
            "third_alias": config_bytes(upstreams={**default_upstreams, "szl1:latest": default_upstreams[khipu]}),
            "upstream_host": config_bytes(upstreams={**default_upstreams, khipu: {
                **default_upstreams[khipu], "host": "100.113.110.60"}}),
        }
        for label, path in (("relative", "srv/x/"), ("dotdot", "/srv/../srv/"), ("double", "/srv//"),
                            ("trailing", "/srv/szl-models/x/../"), ("control", "/srv/\n/")):
            bad["path_" + label] = config_bytes(upstreams={**default_upstreams, khipu: {
                "port": 18410, "gguf_path": path + config.MODEL_PINS[0].filename}})
        bad["wrong_filename"] = config_bytes(upstreams={**default_upstreams, khipu: {
            "port": 18410, "gguf_path": "/srv/szl-models/" + config.MODEL_PINS[1].filename}})
        bad["same_file"] = config_bytes(upstreams={**default_upstreams, receiptagent: {
            "port": 18411, "gguf_path": default_upstreams[khipu]["gguf_path"]}})
        bad["receipts_relative"] = config_bytes(receipts_dir="var/lib/x")
        for label, raw in bad.items():
            with self.subTest(case=label):
                with self.assertRaises(config.StartupRefusal):
                    config.parse_config(raw)

    def test_config_file_must_be_a_regular_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            with open(path, "wb") as handle:
                handle.write(config_bytes())
            self.assertEqual(len(config.load_config(path).upstreams), 2)
            link = os.path.join(directory, "link.json")
            os.symlink(path, link)
            for target, code in ((link, "config_unavailable"), (directory, "config_not_regular_file"),
                                 (os.path.join(directory, "missing.json"), "config_unavailable")):
                with self.subTest(target=target):
                    with self.assertRaisesRegex(config.StartupRefusal, code):
                        config.load_config(target)


class RehashTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pins, self.paths = write_fixture_models(self.tmp.name)
        self.pin, self.path = self.pins[0], self.paths[self.pins[0].alias]

    def tearDown(self):
        self.tmp.cleanup()

    def test_match_records_identity(self):
        record = config.rehash_one(self.path, self.pin, chunk=7)
        self.assertEqual((record.sha256, record.size_bytes), (self.pin.sha256, self.pin.size_bytes))
        self.assertTrue(record.unchanged())

    def test_size_digest_symlink_and_missing_refuse(self):
        wrong_size = config.ModelPin(**{**self.pin.__dict__, "size_bytes": self.pin.size_bytes + 1})
        wrong_sha = config.ModelPin(**{**self.pin.__dict__, "sha256": "0" * 64})
        link = os.path.join(self.tmp.name, "link.gguf")
        os.symlink(self.path, link)
        for path, pin, code in ((self.path, wrong_size, "gguf_size_mismatch"),
                                (self.path, wrong_sha, "gguf_sha256_mismatch"),
                                (link, self.pin, "gguf_unavailable"),
                                (self.tmp.name, self.pin, "gguf_not_regular_file"),
                                (os.path.join(self.tmp.name, "missing"), self.pin, "gguf_unavailable")):
            with self.subTest(code=code, path=path):
                with self.assertRaisesRegex(config.StartupRefusal, code + ":khipu:latest"):
                    config.rehash_one(path, pin)

    def test_concurrent_change_or_short_read_refuses(self):
        real_fstat = os.fstat
        calls = []

        def changing_fstat(fd):
            result = real_fstat(fd)
            calls.append(1)
            if len(calls) == 2:
                return types.SimpleNamespace(st_mode=result.st_mode, st_dev=result.st_dev, st_ino=result.st_ino,
                                             st_size=result.st_size, st_mtime_ns=result.st_mtime_ns + 1)
            return result

        with mock.patch.object(config.os, "fstat", side_effect=changing_fstat):
            with self.assertRaisesRegex(config.StartupRefusal, "gguf_changed_during_rehash"):
                config.rehash_one(self.path, self.pin)
        with mock.patch.object(config.os, "read", return_value=b""):
            with self.assertRaisesRegex(config.StartupRefusal, "gguf_size_mismatch"):
                config.rehash_one(self.path, self.pin)

    def test_unchanged_detects_rewrite_and_replacement(self):
        record = config.rehash_one(self.path, self.pin)
        os.replace(self.paths[self.pins[1].alias], self.path)
        self.assertFalse(record.unchanged())
        os.unlink(self.path)
        self.assertFalse(record.unchanged())

    def test_rehash_pinned_files_covers_both_aliases(self):
        cfg = config.GatewayConfig((("cloudflare_access", 18400), ("tailscale", 18401)), tuple(
            config.UpstreamConfig(pin.alias, 18410 + i, self.paths[pin.alias]) for i, pin in enumerate(self.pins)),
            "/var/lib/x")
        self.assertEqual(sorted(config.rehash_pinned_files(cfg, self.pins)), sorted(p.alias for p in self.pins))


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.key = secrets.token_urlsafe(36)
        self.write(gateway.CREDENTIAL_BEARER, (self.key + "\n").encode("ascii"))
        self.write(gateway.CREDENTIAL_SIGNER, fixture_pem().encode("ascii"))

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        path = os.path.join(self.dir, name)
        if os.path.lexists(path):
            os.unlink(path)
        with open(path, "wb") as handle:
            handle.write(data)
        os.chmod(path, 0o400)
        return path

    def test_reads_bearer_and_p256_signer_from_credentials_directory(self):
        key, pem, public_pem = gateway.load_credentials({"CREDENTIALS_DIRECTORY": self.dir})
        self.assertEqual(key, self.key)
        self.assertIn("BEGIN PRIVATE KEY", pem)
        self.assertIn("BEGIN PUBLIC KEY", public_pem)

    def test_directory_and_bearer_refusals(self):
        for environ in ({}, {"CREDENTIALS_DIRECTORY": ""}, {"CREDENTIALS_DIRECTORY": "relative"},
                        {"CREDENTIALS_DIRECTORY": os.path.join(self.dir, "missing")}):
            with self.subTest(environ=environ):
                with self.assertRaisesRegex(config.StartupRefusal, "credentials_directory_unavailable"):
                    gateway.load_credentials(environ)
        for value in (b"short\n", b"x" * 31, (self.key + "\r\n").encode(), (self.key + " ").encode(),
                      ("\u00e9" * 40).encode("utf-8"), b"", b"x" * 4097, (self.key + "\n\n").encode()):
            with self.subTest(value=value[:12]):
                self.write(gateway.CREDENTIAL_BEARER, value)
                with self.assertRaises(config.StartupRefusal):
                    gateway.load_credentials({"CREDENTIALS_DIRECTORY": self.dir})

    def test_signer_refusals(self):
        p384 = ec.generate_private_key(ec.SECP384R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        for value in (p384, b"not a key", b"x" * 16385):
            with self.subTest(value=value[:12]):
                self.write(gateway.CREDENTIAL_SIGNER, value)
                with self.assertRaisesRegex(config.StartupRefusal, "gateway-signing-key.pem"):
                    gateway.load_credentials({"CREDENTIALS_DIRECTORY": self.dir})

    def test_symlinked_credential_refused(self):
        target = self.write("elsewhere", (self.key + "\n").encode("ascii"))
        os.unlink(os.path.join(self.dir, gateway.CREDENTIAL_BEARER))
        os.symlink(target, os.path.join(self.dir, gateway.CREDENTIAL_BEARER))
        with self.assertRaisesRegex(config.StartupRefusal, "credential_unavailable:gateway-bearer"):
            gateway.load_credentials({"CREDENTIALS_DIRECTORY": self.dir})

    def test_secret_environment_is_refused(self):
        for name in gateway.SIGNER_ENV_NAMES:
            with self.subTest(name=name):
                with self.assertRaisesRegex(config.StartupRefusal, "secret_environment_refused"):
                    gateway.refuse_preconfigured_secrets({name: ""})
        gateway.refuse_preconfigured_secrets({"PATH": "/usr/bin"})

    def test_install_signer_binds_the_credential_key(self):
        _key, pem, public_pem = gateway.load_credentials({"CREDENTIALS_DIRECTORY": self.dir})
        with mock.patch.dict(os.environ, SECRET_FREE_ENV, clear=True):
            keyid = gateway.install_signer(pem, public_pem)
            self.assertEqual(os.environ["SZL_COSIGN_PRIVATE_PEM"], pem)
            self.assertEqual(keyid, gateway.szl_dsse.keyid_for_public_pem(gateway.szl_dsse.active_public_key_pem()))
        other = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
        with mock.patch.dict(os.environ, SECRET_FREE_ENV, clear=True), \
                mock.patch.object(gateway.szl_dsse, "active_public_key_pem", return_value=other):
            with self.assertRaisesRegex(config.StartupRefusal, "signer_identity_mismatch"):
                gateway.install_signer(pem, public_pem)


class MainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="szl-fh-main-")
        root = self.tmp.name
        self.pins, paths = write_fixture_models(root)
        self.creds = os.path.join(root, "credentials")
        os.mkdir(self.creds, 0o700)
        self.key = secrets.token_urlsafe(36)
        for name, data in ((gateway.CREDENTIAL_BEARER, self.key.encode("ascii")),
                           (gateway.CREDENTIAL_SIGNER, fixture_pem().encode("ascii"))):
            with open(os.path.join(self.creds, name), "wb") as handle:
                handle.write(data)
        self.receipts = os.path.join(root, "receipts")
        os.mkdir(self.receipts, 0o700)
        self.upstreams = {}
        for pin in self.pins:
            state = {"gets": [], "posts": 0, "busy": False, "mode": "ok", "response": completion(pin.alias),
                     "model_id": pin.alias, "stall": None, "posted": threading.Event(), "sentinel_port": 9}
            self.upstreams[pin.alias] = start(QuietServer(
                ("127.0.0.1", 0), type("Upstream", (UpstreamFixture,), {"state": state})))
        self.listener_ports = {"cloudflare_access": free_port(), "tailscale": free_port()}
        self.config_path = os.path.join(root, "config.json")
        with open(self.config_path, "wb") as handle:
            handle.write(config_bytes(
                listeners=self.listener_ports, receipts_dir=self.receipts,
                upstreams={pin.alias: {"port": self.upstreams[pin.alias].server_port, "gguf_path": paths[pin.alias]}
                           for pin in self.pins}))
        self.env = mock.patch.dict(os.environ, {**SECRET_FREE_ENV, "CREDENTIALS_DIRECTORY": self.creds}, clear=True)
        self.env.start()
        self.patches = [mock.patch.object(gateway, "MODEL_PINS", self.pins),
                        mock.patch.object(gateway, "rehash_pinned_files",
                                          lambda cfg: config.rehash_pinned_files(cfg, self.pins))]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.env.stop()
        for server in self.upstreams.values():
            server.shutdown()
            server.server_close()
        self.tmp.cleanup()

    def get(self, port, path, auth=False):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", path, headers={"Authorization": "Bearer " + self.key} if auth else {})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_main_serves_one_listener_per_ingress_until_stopped(self):
        stop = threading.Event()
        worker = threading.Thread(target=gateway.main, args=(["--config", self.config_path], stop))
        worker.start()
        try:
            for ingress, port in self.listener_ports.items():
                for _attempt in range(100):
                    try:
                        status, body = self.get(port, "/health")
                        break
                    except OSError:
                        threading.Event().wait(0.05)
                self.assertEqual((status, body["ingress"]), (200, ingress))
                status, body = self.get(port, "/v1/models", auth=True)
                self.assertEqual([row["id"] for row in body["data"]], [pin.alias for pin in self.pins])
        finally:
            stop.set()
            worker.join(60)
        self.assertFalse(worker.is_alive())
        for port in self.listener_ports.values():
            with self.assertRaises(OSError):
                self.get(port, "/health")

    def test_secret_environment_refuses_before_reading_credentials(self):
        with mock.patch.dict(os.environ, {"SZL_COSIGN_PRIVATE_PEM": "fixture"}), \
                mock.patch.object(gateway, "load_credentials") as credentials:
            with self.assertRaisesRegex(config.StartupRefusal, "secret_environment_refused"):
                gateway.main(["--config", self.config_path], threading.Event())
        credentials.assert_not_called()

    def test_rehash_mismatch_refuses_before_any_listener(self):
        bad = tuple(config.ModelPin(**{**pin.__dict__, "sha256": "0" * 64}) for pin in self.pins)
        with mock.patch.object(gateway, "rehash_pinned_files", lambda cfg: config.rehash_pinned_files(cfg, bad)), \
                mock.patch.object(gateway, "start_listeners") as listeners:
            with self.assertRaisesRegex(config.StartupRefusal, "gguf_sha256_mismatch"):
                gateway.main(["--config", self.config_path], threading.Event())
        listeners.assert_not_called()

    def test_occupied_port_refuses_without_adoption(self):
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", self.listener_ports["tailscale"]))
            holder.listen(1)
            with self.assertRaisesRegex(config.StartupRefusal, "listener_port_unavailable:tailscale"):
                gateway.main(["--config", self.config_path], threading.Event())
        with self.assertRaises(OSError):
            self.get(self.listener_ports["cloudflare_access"], "/health")

    def test_stop_holds_the_inference_lock(self):
        class Fake:
            lock = threading.Lock()
        stop = threading.Event()
        stop.set()
        server = mock.MagicMock()
        gateway.serve_until_stopped(Fake, [server], stop)
        server.shutdown.assert_called_once_with()
        self.assertTrue(Fake.lock.locked())

    def test_refusal_code_never_echoes_free_text(self):
        self.assertEqual(gateway.refusal_code(config.StartupRefusal("gguf_size_mismatch:khipu:latest")),
                         "gguf_size_mismatch:khipu:latest")
        self.assertEqual(gateway.refusal_code(ValueError("Expecting value: line 1")), "startup_refused")
        self.assertEqual(gateway.refusal_code(FileNotFoundError("/secret/path")), "FileNotFoundError")


class UnitFileTests(unittest.TestCase):
    def directives(self):
        rows = [line.split("=", 1) for line in UNIT.splitlines() if line and not line.startswith(("#", "["))]
        return [(name, value) for name, value in rows]

    def test_secrets_only_through_load_credential(self):
        rows = self.directives()
        credentials = [value for name, value in rows if name == "LoadCredential"]
        self.assertEqual(credentials, [name + ":" + path for (_token, path), name in zip(
            preflight.CREDENTIAL_SOURCES, (gateway.CREDENTIAL_BEARER, gateway.CREDENTIAL_SIGNER))])
        for forbidden in ("Environment", "EnvironmentFile", "PassEnvironment", "SetCredential",
                          "ExecStartPre", "ExecStartPost"):
            self.assertNotIn(forbidden, [name for name, _value in rows])
        for name in gateway.SIGNER_ENV_NAMES + ("SZL_LITELLM_KEY", "A11OY_MODEL_API_KEY", "Bearer"):
            self.assertNotIn(name, UNIT)

    def test_exec_start_is_isolated_and_points_at_reviewed_layout(self):
        exec_start = dict(self.directives())["ExecStart"].split()
        self.assertEqual(exec_start[:3], ["/usr/bin/python3", "-I", "-B"])
        self.assertEqual(exec_start[3], preflight.INSTALL_ROOT + "/" + preflight.SOURCE_FILES[0])
        self.assertEqual(exec_start[4:], ["--config", "/etc/szl/forever-home-gateway/config.json"])
        self.assertTrue((HERE.parents[1] / preflight.SOURCE_FILES[0]).is_file())

    def test_hardening_and_loopback_only_network(self):
        rows = self.directives()
        values = dict(rows)
        for name, value in (("User", "szl-fh-gateway"), ("NoNewPrivileges", "yes"),
                            ("ProtectSystem", "strict"), ("ProtectHome", "yes"), ("Restart", "no"),
                            ("StateDirectoryMode", "0700"), ("UMask", "0077"), ("IPAddressDeny", "any"),
                            ("IPAddressAllow", "localhost"), ("CapabilityBoundingSet", ""),
                            ("RestrictAddressFamilies", "AF_INET AF_UNIX")):
            self.assertEqual(values.get(name), value, name)
        self.assertGreater(int(values["TimeoutStopSec"]), gateway.STOP_GRACE_SECONDS)
        self.assertEqual(len([name for name, _value in rows if name == "ExecStart"]), 1)


class ReuseParityTests(unittest.TestCase):
    """Copied vm-model-gateway code must stay byte-identical to its source."""

    def test_copied_blocks_match_vm_model_gateway(self):
        vm = load_vm_gateway()
        pairs = [(config.unique_pairs, vm.unique_pairs), (config.strict_json, vm.strict_json),
                 (gateway.now, vm.now), (gateway.canonical, vm.canonical), (gateway.digest, vm.digest),
                 (gateway.Gateway.authorized, vm.Gateway.authorized),
                 (gateway._UnavailableSigner, vm._UnavailableSigner)]
        for name in ("_watchdog", "_remaining_timeout", "_read_bounded"):
            pairs.append((inspect.getattr_static(gateway.Gateway, name).__func__,
                          inspect.getattr_static(vm.Gateway, name).__func__))
        for name in ("setup", "_abort_socket", "parse_request", "handle_expect_100", "log_message",
                     "send_json", "auth_ok"):
            pairs.append((getattr(gateway.Handler, name), getattr(vm.Handler, name)))
        for name in ("__init__", "get_request", "process_request", "process_request_thread"):
            pairs.append((getattr(gateway.BoundedServer, name), getattr(vm.BoundedServer, name)))
        for ours, theirs in pairs:
            with self.subTest(name=ours.__qualname__):
                self.assertEqual(inspect.getsource(ours), inspect.getsource(theirs))
        for name in ("MAX_REQUEST", "MAX_RESPONSE", "ALLOWED_REQUEST", "ALLOWED_MESSAGE"):
            self.assertEqual(getattr(gateway, name), getattr(vm, name), name)
        self.assertEqual(gateway.Gateway.post_deadline_seconds, 30)
        self.assertEqual(gateway.Gateway.get_deadline_seconds, 5)
        self.assertIn("deadline = time.monotonic() + 30", inspect.getsource(vm.Gateway.generate))
        self.assertIn("deadline = time.monotonic() + 5", inspect.getsource(vm.Gateway.upstream_get))


if __name__ == "__main__":
    unittest.main()
