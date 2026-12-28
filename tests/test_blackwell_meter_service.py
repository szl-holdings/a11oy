"""Linux service boundary, using an ephemeral IPv4 listener and synthetic observations."""
from contextlib import ExitStack, redirect_stderr
import http.client
import io
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

BOX = Path(__file__).resolve().parents[1] / "box-scripts"
sys.path.insert(0, str(BOX))
import run_blackwell_meter as launcher
import szl_meter_access as auth


class BlackwellMeterService(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.gpu = "GPU-12345678-abcd-abcd-abcd-123456789abc"
        self.audience = "http://127.0.0.1:31972"
        self.key = secrets.token_hex(32)
        self.inputs = {"audience": self.audience, "gpu-uuid": self.gpu,
                       "client-keys.json": json.dumps({"test-reader": self.key})}
        for name, value in self.inputs.items():
            (self.root / name).write_text(value)
        self.stack.enter_context(patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(self.root),
            "SZL_METER_HMAC_TARGETS": json.dumps({self.audience: {"client_id": "test-reader", "key_hex": self.key}})}))
        self.stack.enter_context(redirect_stderr(io.StringIO()))

    def test_invalid_or_missing_inputs_block_before_hardware(self):
        for name, values in {"audience": ["https://other.test", "http://0.0.0.0:9471", "http://127.0.0.1:11434"],
                             "gpu-uuid": ["GPU-unknown"], "client-keys.json": ["{}", "invalid", None]}.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    path = self.root / name
                    if value is None:
                        path.unlink()
                    else:
                        path.write_text(value)
                    with patch.dict(sys.modules, {"omen_joule_exporter": None}):
                        self.assertEqual(launcher.main(), os.EX_CONFIG)
                    path.write_text(self.inputs[name])

    def test_preflight_needs_matching_power_and_counter_before_listen(self):
        import omen_joule_exporter as exporter
        rows = [(0, self.gpu, "test", 15.0)]
        with patch.object(exporter, "main", side_effect=AssertionError("listener started")):
            for power, counters, status in [(rows, {0: {"uuid": self.gpu}}, 0),
                                            (rows, {0: {"uuid": "other"}}, os.EX_TEMPFAIL),
                                            (rows, {}, os.EX_TEMPFAIL), ([], {}, os.EX_TEMPFAIL)]:
                with self.subTest(status=status), patch.object(exporter, "_read_gpu_power", return_value=power), \
                        patch.object(exporter, "_read_gpu_energy_counters", return_value=counters):
                    self.assertEqual(launcher.main(check=True), status)

    def test_real_sampler_selects_one_gpu_and_restarts_continuity_after_replacement(self):
        import omen_joule_exporter as exporter
        other = "GPU-99999999-abcd-abcd-abcd-123456789abc"
        timeline = [
            [(0, self.gpu), (1, other)], [(0, self.gpu), (1, other)],
            [(0, other)], [(0, self.gpu), (1, self.gpu)],
            [(1, self.gpu), (0, other)], [(1, self.gpu), (0, other)],
        ]
        i = -1
        observed = []

        def next_poll(interval):
            nonlocal i
            if i >= 0:
                observed.append(exporter._local_engine(now=10 + i))
            i += 1
            if i == len(timeline):
                raise StopIteration

        def power():
            return [(index, uuid, uuid, 10.0) for index, uuid in timeline[i]]

        def counters():
            return {index: {"uuid": uuid, "mj": (10+i)*1000, "ts": 10+i}
                    for index, uuid in timeline[i]}

        clock = SimpleNamespace(time=lambda: 10+i, sleep=next_poll)
        with patch.object(exporter, "time", clock), patch.object(exporter, "_last_sample", {}), \
                patch.object(exporter, "_cum_joules", {}), patch.object(exporter, "_cum_counter_joules", {}), \
                patch.object(exporter, "_read_gpu_power", side_effect=power), \
                patch.object(exporter, "_read_gpu_energy_counters", side_effect=counters), self.assertRaises(StopIteration):
            exporter._sampler(self.gpu)

        self.assertEqual([total for _, total in observed], [None, 1.0, None, None, None, 1.0])
        self.assertEqual([[row["name"] for row in engine["gpus"]] for engine, _ in observed],
                         [[self.gpu], [self.gpu], [], [], [self.gpu], [self.gpu]])
        first, last = (observed[index][0]["gpus"][0] for index in (1, 5))
        self.assertEqual((first["gpu_uuid"], last["gpu_uuid"]), (self.gpu, self.gpu))
        self.assertNotEqual(first["counter_epoch"], last["counter_epoch"])

    def test_launch_uses_ipv4_only_and_real_request_verifier(self):
        # Import a fresh exporter through the real launcher, with hostile inherited settings.
        from http.server import ThreadingHTTPServer

        state = {}
        ready = threading.Event()
        def server_factory(address, handler):
            state["address"] = address
            server = ThreadingHTTPServer((address[0], 0), handler)
            state["server"] = server
            ready.set()
            return server

        config = {"OMEN_ENGINE_NAME": "other", "OMEN_EXPORTER_PORT": "invalid",
                  "OMEN_EXPORTER_BIND": "0.0.0.0", "PEER_EXPORTERS": "https://wrong.test"}
        load_exporter = launcher.configured_exporter
        def synthetic_hardware():
            module = load_exporter()
            module._read_gpu_power = lambda: [(0, self.gpu, "synthetic", 15.0)]
            module._read_gpu_energy_counters = lambda: {0: {"uuid": self.gpu, "mj": 120, "ts": 1}}
            module.ThreadingHTTPServer = server_factory
            module._sampler = lambda gpu_uuid: None
            state["exporter"] = module
            return module

        with patch.dict(os.environ, config), patch.dict(sys.modules), \
                patch.object(launcher, "configured_exporter", side_effect=synthetic_hardware):
            sys.modules.pop("omen_joule_exporter", None)
            worker = threading.Thread(target=launcher.main, daemon=True)
            worker.start()
            self.assertTrue(ready.wait(3))
            server = state["server"]
            try:
                self.assertEqual(state["address"], ("127.0.0.1", 9471))
                self.assertEqual(state["exporter"].PEER_EXPORTERS, [])
                for signed, expected in [(False, 403), (True, 200)]:
                    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    try:
                        headers = auth.meter_request_headers(self.audience + "/") if signed else {}
                        conn.request("GET", "/", headers={**headers, "Host": "127.0.0.1:31972"})
                        response = conn.getresponse()
                        self.assertEqual(response.status, expected)
                        body = response.read()
                        if signed:
                            self.assertEqual(json.loads(body)["engines"][0]["engine"], "blackwell-primary")
                            self.assertNotIn(self.key.encode(), body)
                    finally:
                        conn.close()
            finally:
                server.shutdown()
                worker.join(3)
                server.server_close()
            self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()
