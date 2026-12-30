# SPDX-License-Identifier: Apache-2.0
"""Private chat-only operator. Only ephemeral loopback peers and synthetic GPU data."""
import importlib.util
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import szl_energy_operator as op
import szl_energy_provenance as ep
from szl_meter_access import MeterRequestVerifier

GPU = "GPU-11223344-5566-7788-99aa-bbccddeeff00"
MODEL = "qwen3-8b"


@pytest.fixture
def peers(tmp_path):
    state = SimpleNamespace(calls=[], status=200, inventory={"data": [{"id": MODEL}]},
                            before={}, after={}, completion={
                                "model": MODEL, "usage": {"prompt_tokens": 7, "completion_tokens": 2},
                                "choices": [{"finish_reason": "stop", "message": {
                                    "role": "assistant", "content": "READY"}}]})

    class Chat(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, doc):
            state.calls.append((self.command, self.path, self.headers))
            raw = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
            self.send_response(state.status)
            if state.status == 302:
                self.send_header("Location", "/forbidden")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self.respond(state.properties if self.path == "/props" else state.inventory)

        def do_POST(self):
            state.request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.respond(state.completion)

    path = Path(__file__).resolve().parents[1] / "box-scripts" / "omen_joule_exporter.py"
    spec = importlib.util.spec_from_file_location("test_private_meter", path)
    exporter = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, {"OMEN_ENGINE_NAME": "blackwell-primary",
                                 "OLLAMA_ENERGY_JSON": str(tmp_path / "absent")}, clear=True):
        spec.loader.exec_module(exporter)
    real_json = exporter._meter_json

    def poll(mj):
        ts = time.time()
        exporter._record_sample([(0, GPU, "synthetic", 42.0)], now=ts, dt=0.25,
                                counters_mj={0: {"mj": mj, "uuid": GPU, "ts": ts}})

    def read():
        completed = hasattr(state, "request")
        if hasattr(state, "probe_readings"):
            poll(next(state.probe_readings))
        else:
            poll(42500 if completed else 40000)
        payload = real_json()
        payload["engines"][0]["gpus"][0].update(state.after if completed else state.before)
        return payload

    poll(30000)
    exporter._meter_json = read
    with (ThreadingHTTPServer(("127.0.0.1", 0), Chat) as model,
          ThreadingHTTPServer(("127.0.0.1", 0), exporter.Handler) as meter):
        origin = f"http://127.0.0.1:{meter.server_port}"
        key = secrets.token_hex(32)
        meter.meter_verifier = MeterRequestVerifier(origin, json.dumps({"client": key}))
        config = {
            "A11OY_ENERGY_BLACKWELL_ONLY": "1", "A11OY_BLACKWELL_MODEL_ID": MODEL,
            "A11OY_BLACKWELL_GPU_UUID": GPU, "A11OY_BLACKWELL_MODEL_SHA256": "a" * 64,
            "A11OY_BLACKWELL_FORWARD_PORT": str(model.server_port),
            "A11OY_BLACKWELL_METER_FORWARD_PORT": str(meter.server_port),
            "SZL_METER_HMAC_TARGETS": json.dumps({origin: {"client_id": "client", "key_hex": key}}),
            "A11OY_GOVERN_COMPUTE": "1", "A11OY_GPU_TOKEN": "never-send",
            "HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": "",
            "A11OY_ENERGY_AUTOSTART": "1",
        }
        threads = [threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
                   for server in (model, meter)]
        for thread in threads:
            thread.start()
        try:
            with patch.dict(os.environ, config, clear=True):
                state.daemon = op.OperatorDaemon(state_path=str(tmp_path / "operator.json"))
                state.chain = ep.EnergyProvenanceChain()
                ep.wire_operator_to_provenance(state.daemon, state.chain)
                yield state
        finally:
            state.daemon.operator_stop()
            for server in model, meter:
                server.shutdown()
            for thread in threads:
                thread.join()


def test_private_chat_measures_only_host_window(peers):
    daemon = peers.daemon
    assert not op.autostart_enabled() and not daemon.allow_stub
    assert daemon.start()["reason"] == "operator_start_required"
    assert peers.calls == [] and daemon.any_lung_reachable()
    assert not hasattr(peers, "request")
    job, = daemon.run_once()
    assert [(method, path) for method, path, _ in peers.calls] == [
        ("GET", "/v1/models"), ("GET", "/v1/models"), ("POST", "/v1/chat/completions"),
        ("GET", "/v1/models")]
    for _, _, headers in peers.calls:
        assert not any(key.lower().startswith(("authorization", "x-szl-", "cf-")) for key in headers)
    assert peers.request["model"] == MODEL and peers.request["stream"] is False
    assert peers.request["chat_template_kwargs"] == {"enable_thinking": False}
    assert peers.request["chat_template_kwargs"]["enable_thinking"] is False
    assert peers.request["messages"] == [{"role": "user", "content": op._BLACKWELL_PROMPT}]
    assert peers.request["max_tokens"] == 64 and peers.request["temperature"] == 0
    assert job["tokens"] == 2 and job["window_joules_measured"] == 2.5
    assert job["joules_measured"] is None and job["joules_label"] == "SAMPLE"
    assert job["window_evidence"]["gpu_windows"][0]["gpu_uuid"] == GPU
    assert job["governance"]["governed"] is True and job["governance"]["receipt_id"]
    assert peers.chain.verify()["ok"] and peers.chain.measured_window_entries() == 1
    status = daemon.status()
    assert status["window_fresh"] and status["measured_jobs"] == 0
    assert status["node_status"] == {"Sovereign GPU 4": "computing"}
    for value in (MODEL, GPU, "127.0.0.1", "counter_epoch", "never-send", "blackwell-primary"):
        assert value not in json.dumps(status)


def test_operator_start_only(peers):
    event = threading.Event()
    peers.daemon.subscribe(lambda _: event.set())
    assert peers.daemon.operator_start()["started"]
    assert event.wait(3)
    assert not peers.daemon.operator_stop()["running"]
    assert peers.daemon.operator_hold_active() and len(peers.chain) == 1


@pytest.mark.parametrize("key,value", [
    ("ENERGY_BLACKWELL_ONLY", "true"), ("BLACKWELL_FORWARD_PORT", "11434"),
    ("BLACKWELL_METER_FORWARD_PORT", "0"), ("BLACKWELL_MODEL_SHA256", ""),
    ("BLACKWELL_MODEL_ID", "/host/path"), ("BLACKWELL_GPU_UUID", "GPU-1"),
    ("BLACKWELL_FORWARD_PORT", "same"),
])
def test_bad_config_never_falls_back(peers, monkeypatch, tmp_path, key, value):
    if value == "same":
        value = os.environ["A11OY_BLACKWELL_METER_FORWARD_PORT"]
    monkeypatch.setenv("A11OY_" + key, value)
    daemon = op.OperatorDaemon(state_path=str(tmp_path / "no-operator.json"))
    assert not daemon.nodes and not daemon.any_lung_reachable()
    assert daemon.operator_start()["reason"] == "access_configuration_error"
    assert daemon.run_once() == [] and not daemon.allow_stub and not peers.calls


@pytest.mark.parametrize("case", [
    "missing_auth", "bad_auth", "redirect", "wrong_model", "multiple", "duplicate", "oversize",
    "stale", "wrong_gpu", "modeled", "non_live", "alternate_alias", "malformed_aliases",
])
def test_no_dispatch_without_verified_preflight(peers, case):
    if case == "missing_auth":
        del os.environ["SZL_METER_HMAC_TARGETS"]
    elif case == "bad_auth":
        config = json.loads(os.environ["SZL_METER_HMAC_TARGETS"])
        next(iter(config.values()))["key_hex"] = secrets.token_hex(32)
        os.environ["SZL_METER_HMAC_TARGETS"] = json.dumps(config)
    elif case == "redirect":
        peers.status = 302
    elif case == "wrong_model":
        peers.inventory = {"data": [{"id": "wrong"}]}
    elif case == "multiple":
        peers.inventory["data"] *= 2
    elif case in {"alternate_alias", "malformed_aliases"}:
        peers.inventory["data"][0]["aliases"] = [MODEL, "other"] if case == "alternate_alias" else MODEL
    elif case == "duplicate":
        peers.inventory = b'{"data":[],"data":[{"id":"qwen3-8b"}]}'
    elif case == "oversize":
        peers.inventory["pad"] = "x" * 65536
    else:
        peers.before = {"stale": {"sample_ts": time.time() - 30}, "wrong_gpu": {"gpu_uuid": "other"},
                        "modeled": {"joules_method": "POWER_INTEGRAL"}, "non_live": {"live": 1}}[case]
    assert peers.daemon.run_once() == []
    assert len(peers.calls) == 1 and not hasattr(peers, "request")
    assert not peers.chain and peers.daemon.status()["nodes_degraded"] == ["Sovereign GPU 4"]


@pytest.mark.parametrize("model", ["qwen3-8b-instruct", "qwen3-4b", "qwen2.5-8b", "other"])
def test_template_override_is_specific_to_exact_probe_model(peers, monkeypatch, model):
    # Test request serialization only. These models do not pass the restricted route.
    monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", model)
    peers.completion["model"] = model
    assert op._Blackwell.configured().generate() == 2
    assert peers.request == {
        "model": model, "messages": [{"role": "user", "content": op._BLACKWELL_PROMPT}],
        "stream": False, "max_tokens": 64, "temperature": 0,
    }


@pytest.mark.parametrize("content", ["", "<think></think>READY", "READY later"])
def test_probe_does_not_recover_or_retry_inexact_answers(peers, content):
    peers.completion["choices"][0]["message"]["content"] = content
    assert peers.daemon.run_once() == []
    assert [p for m, p, _ in peers.calls if m == "POST"] == ["/v1/chat/completions"]
    assert not peers.chain and peers.daemon.status()["jobs_done"] == 0


@pytest.mark.parametrize("case", [
    "tool", "truncated", "bool_tokens", "missing_usage", "model", "epoch", "reset", "zero", "gpu",
    "tool_calls", "function_call", "refusal", "excessive_input",
])
def test_invalid_completion_or_window_cannot_create_receipts(peers, case):
    doc = peers.completion
    if case == "tool":
        doc["choices"][0]["message"]["role"] = "tool"
    elif case in {"tool_calls", "function_call", "refusal"}:
        doc["choices"][0]["message"][case] = "unexpected"
    elif case == "excessive_input":
        doc["usage"]["prompt_tokens"] = 257
    elif case == "truncated":
        doc["choices"][0]["finish_reason"] = "length"
    elif case == "bool_tokens":
        doc["usage"]["completion_tokens"] = True
    elif case == "missing_usage":
        doc.pop("usage")
    elif case == "model":
        doc["model"] = "wrong"
    else:
        peers.after = {"epoch": {"counter_epoch": "reset"}, "reset": {"joules": 0},
                       "zero": {"joules": 10.0}, "gpu": {"gpu_uuid": "other"}}[case]
    assert peers.daemon.run_once() == []
    assert hasattr(peers, "request") and not peers.chain
    assert peers.daemon.status()["jobs_done"] == 0 and not peers.daemon.status()["window_fresh"]


@pytest.mark.parametrize("row", [
    {"id": "other"}, {"id": MODEL, "aliases": ["other"]}, {"id": MODEL, "aliases": None},
])
def test_changed_inventory_after_completion_cannot_create_receipts(peers, monkeypatch, row):
    original = op._Blackwell.generate

    def rotate(node):
        tokens = original(node)
        peers.inventory = {"data": [row]}
        return tokens

    monkeypatch.setattr(op._Blackwell, "generate", rotate)
    assert peers.daemon.run_once() == []
    assert [method for method, _, _ in peers.calls] == ["GET", "POST", "GET"]
    assert not peers.chain and peers.daemon.status()["jobs_done"] == 0
    assert not peers.daemon.status()["window_fresh"]


@pytest.mark.parametrize("when", ["before", "after"])
def test_contradictory_inventory_blocks_dispatch_or_receipt(peers, monkeypatch, when):
    conflict = {"data": [{"id": MODEL}], "models": [{"name": MODEL, "model": "other"}]}
    if when == "before":
        peers.inventory = conflict
    else:
        original = op._Blackwell.generate

        def rotate(node):
            tokens = original(node)
            peers.inventory = conflict
            return tokens

        monkeypatch.setattr(op._Blackwell, "generate", rotate)
    assert peers.daemon.run_once() == []
    assert [m for m, _, _ in peers.calls] == (["GET"] if when == "before" else ["GET", "POST", "GET"])
    assert not peers.chain and peers.daemon.status()["jobs_done"] == 0
    assert not peers.daemon.status()["window_fresh"]


def test_default_remains_legacy_without_opt_in(peers, monkeypatch, tmp_path):
    monkeypatch.delenv("A11OY_ENERGY_BLACKWELL_ONLY")
    daemon = op.OperatorDaemon(nodes=[], state_path=str(tmp_path / "legacy.json"))
    assert op.autostart_enabled() and daemon.allow_stub and not daemon.nodes
    assert not daemon.any_lung_reachable() and peers.calls == []


def test_digest_only_is_not_governance(peers, monkeypatch):
    import a11oy_vertical_feeds as feeds

    monkeypatch.setattr(feeds, "_HAS_KHIPU", False)
    monkeypatch.setenv("A11OY_GOVERN_COMPUTE", "1")
    job, = peers.daemon.run_once()
    assert job["governance"]["governed"] is False
    assert job["governance"]["receipt_id"] is None


def test_stop_during_probe_aborts_before_post(peers, monkeypatch):
    original = op._Blackwell.probe

    def interrupted(node):
        result = original(node)
        peers.daemon.operator_stop()
        return result

    monkeypatch.setattr(op._Blackwell, "probe", interrupted)
    assert peers.daemon.run_once() == []
    assert not hasattr(peers, "request") and not peers.chain


@pytest.mark.parametrize("reset,offset,increment", [
    (True, 0.75, 1.5),   # changed epoch
    (False, 0.25, 1.5),  # time moved backwards
    (False, 0.75, 0.5),  # energy moved backwards
    (False, 0.5, 1.5),   # different energy at the same timestamp
])
def test_discontinuity_before_final_poll_cannot_be_hidden(
        peers, monkeypatch, reset, offset, increment):
    # The endpoints alone form a valid positive window. Both intermediate
    # polls predate completion, so a last-reading-only check would miss this.
    original = op._Blackwell.sample
    polls = []

    def poll(node, **kwargs):
        if len(polls) >= 3:
            return original(node, **kwargs)
        first = polls[0] if polls else original(node, **kwargs)
        gpu, epoch, ts, joules = first["gpu_readings"][0]
        if not polls:
            ts -= 1.0
        elif len(polls) == 1:
            ts += 0.5
            joules += 1.0
        else:
            ts += offset
            joules += increment
            if reset:
                epoch = "other"
        sample = dict(first, gpu_readings=((gpu, epoch, ts, joules),),
                      exporter_last_seen_ts=ts, joules_measured_total=joules)
        polls.append(sample)
        return sample

    monkeypatch.setattr(op._Blackwell, "sample", poll)
    monkeypatch.setattr(peers.daemon._stop, "wait", lambda delay: False)
    assert peers.daemon.run_once() == []
    assert hasattr(peers, "request") and len(polls) == 3
    assert not peers.chain and peers.daemon.status()["jobs_done"] == 0


def test_wait_for_first_actual_post_poll(peers, monkeypatch):
    original = op._Blackwell.sample
    samples = []

    def cached_once(node, **kwargs):
        samples.append(samples[0] if len(samples) == 1 else original(node, **kwargs))
        return samples[-1]

    monkeypatch.setattr(op._Blackwell, "sample", cached_once)
    job, = peers.daemon.run_once()
    assert len(samples) == 3 and job["window_joules_measured"] == 2.5


@pytest.mark.parametrize("elapsed,accepted", [(5.999, True), (6.0, False), (6.001, False)])
def test_post_poll_must_return_before_deadline(peers, monkeypatch, elapsed, accepted):
    original = op._Blackwell.sample
    clock = SimpleNamespace(now=0.0)
    # Keep real wall timestamps and isolate the deadline clock from the loopback servers.
    monkeypatch.setattr(op, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock.now))

    def timed_sample(node, **kwargs):
        sample = original(node, **kwargs)
        if hasattr(peers, "request"):
            clock.now = elapsed
        return sample

    monkeypatch.setattr(op._Blackwell, "sample", timed_sample)
    jobs = peers.daemon.run_once()
    assert clock.now == elapsed
    if accepted:
        job, = jobs
        assert job["governance"]["receipt_id"] and len(peers.chain) == 1
    else:
        assert jobs == [] and not peers.chain
        assert peers.daemon.status()["jobs_done"] == 0
        assert peers.daemon.status()["nodes_degraded"] == ["Sovereign GPU 4"]
        assert op._probe_outcome(peers.daemon._blackwell.base_url)["reason"] == "timeout"


def test_post_poll_retry_wait_uses_only_remaining_budget(peers, monkeypatch):
    original = op._Blackwell.sample
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(op, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock.now))
    samples, waits = [], []

    def cached_sample(node, **kwargs):
        if not samples:
            samples.append(original(node, **kwargs))
        else:
            assert len(samples) == 1, "unexpected poll after budget exhaustion"
            clock.now = 5.875
            samples.append(samples[0])
        return samples[-1]

    def wait(delay):
        waits.append(delay)
        clock.now += delay
        return False

    monkeypatch.setattr(op._Blackwell, "sample", cached_sample)
    monkeypatch.setattr(peers.daemon._stop, "wait", wait)
    assert peers.daemon.run_once() == []
    assert waits == [0.125] and len(samples) == 2
    assert not peers.chain and peers.daemon.status()["jobs_done"] == 0
    assert op._probe_outcome(peers.daemon._blackwell.base_url)["reason"] == "timeout"


def test_private_mode_cannot_redirect_a_selftest_or_explicit_nodes(peers, tmp_path):
    node = op.NodeCfg("fixture", "http://127.0.0.1:1/v1", "fake", "fake", "fixture")
    for explicit in ([], [node]):
        daemon = op.OperatorDaemon(nodes=explicit, state_path=str(tmp_path / "isolated.json"))
        assert not daemon.any_lung_reachable()
        assert daemon.run_once() == [] and not daemon.allow_stub and not peers.calls


def test_real_preflight_precedes_post_and_completion_receipt(peers, monkeypatch):
    import a11oy_vertical_feeds as feeds

    calls, original = [], feeds.governed_turn

    def observe(vertical, text, **kwargs):
        result = original(vertical, text, **kwargs)
        calls.append((hasattr(peers, "request"), text, result["mutation"], result["decision"]))
        return result

    monkeypatch.setattr(feeds, "governed_turn", observe)
    job, = peers.daemon.run_once()
    assert calls == [(False, op._BLACKWELL_PROMPT, "none", "allow"),
                     (True, op._BLACKWELL_PROMPT + "\nREADY", "ledger_append", "allow")]
    assert job["governance"]["receipt_id"] and len(peers.chain) == 1


@pytest.mark.parametrize("failure", [
    "disabled", "missing_module", "gateway_fallback", "exception", "missing_decision", "review",
    "deny", "empty", "fired", "missing_guard", "wrong_model", "cloud", "constitution",
    "nonfinite", "below_floor", "advisory_only", "tripwire", "codename", "policy_missing",
    "policy_deny", "policy_invalid",
])
def test_no_private_dispatch_or_receipt_without_clearance(peers, monkeypatch, failure):
    import sys
    import a11oy_constitution as constitution
    import a11oy_vertical_feeds as feeds
    import szl_codename_gate as names
    import szl_colang_policy as colang
    import szl_lambda_tripwire as tripwire

    original = feeds.governed_turn

    def rejected(*args, **kwargs):
        assert kwargs["emit_receipt"] is False
        if failure == "exception":
            raise RuntimeError("unavailable")
        turn = original(*args, **kwargs)
        if failure == "empty":
            return None
        if failure == "missing_decision":
            del turn["decision"]
        if failure in ("review", "deny"):
            turn["decision"] = failure
        if failure == "fired":
            turn["gates"][0]["fired"] = True
        if failure == "missing_guard":
            turn["gates"].pop()
        if failure in ("wrong_model", "cloud"):
            chosen = {"id": "different"} if failure == "wrong_model" else {"zone": "CLOUD"}
            turn["route"]["chosen"] = {**turn["route"]["chosen"], **chosen}
        if failure == "nonfinite":
            turn["lambda"] = float("nan")
        if failure == "below_floor":
            turn["lambda"] = 0.8
        if failure == "advisory_only":
            turn["lambda_pass"] = 1
        return turn

    monkeypatch.setattr(feeds, "governed_turn", rejected)
    if failure == "disabled":
        monkeypatch.setenv(op.GOVERN_COMPUTE_ENV, "0")
    elif failure == "missing_module":
        monkeypatch.setitem(sys.modules, "a11oy_vertical_feeds", None)
    elif failure == "gateway_fallback":
        monkeypatch.setattr(feeds, "_HAS_GW", False)
    elif failure == "constitution":
        monkeypatch.setattr(constitution, "LOCKED_8", [])
    elif failure == "tripwire":
        monkeypatch.setattr(tripwire, "run_gate_check", lambda *args: {"verdict": "FLAG"})
    elif failure == "codename":
        monkeypatch.setattr(names, "scan_text", lambda text: ["blocked"])
    elif failure == "policy_missing":
        monkeypatch.setattr(colang, "get_policy", lambda: None)
    elif failure in ("policy_deny", "policy_invalid"):
        evaluate = colang.ColangPolicy.evaluate

        def refused(self, action):
            result = evaluate(self, action)
            result["allow"] = False if failure == "policy_deny" else "true"
            return result

        monkeypatch.setattr(colang.ColangPolicy, "evaluate", refused)
    assert peers.daemon.operator_start()["reason"] == "governance_denied"
    assert peers.daemon.run_once() == []
    assert all(method == "GET" for method, _, _ in peers.calls)
    assert not hasattr(peers, "request") and len(peers.chain) == 0
    assert peers.daemon.status()["jobs_done"] == 0


@pytest.mark.parametrize("mode,expected", [([], "ROUTE_MATCH_ONLY"), (["--probe"], "PROBE_ONLY")])
def test_operator_check_is_passive_and_redacted(peers, capsys, mode, expected):
    from tools import check_blackwell_operator as check
    assert check.main(mode) == 0
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert result["result"] == expected and result["route"] == "MATCH"
    assert result["meter_and_inventory"] == ("OBSERVED" if mode else "NOT_CHECKED")
    assert [(method, path) for method, path, _ in peers.calls] == ([("GET", "/v1/models")] if mode else [])
    assert all(result[key] is False for key in (
        "artifact_verified", "production_ready", "execution_authority", "billable",
        "inference_requested", "receipt_emitted"))
    assert all(value not in raw for value in (MODEL, GPU, "127.0.0.1", "never-send", "a" * 64))
    assert not hasattr(peers, "request") and not peers.chain


@pytest.mark.parametrize("case,expected", [
    ("alias", "ROUTE_MODEL_MISMATCH"), ("path", "MODEL_ID_INVALID"),
    ("misconfigured", "CONFIGURATION_INVALID"), ("disabled", "GOVERNANCE_DENIED"),
    ("meter_key", "METER_AUTH_CONFIGURATION_INVALID"), ("gpu", "INVENTORY_OR_METER_UNAVAILABLE"),
    ("inventory", "INVENTORY_OR_METER_UNAVAILABLE"), ("route", "PRIVATE_ROUTE_UNAVAILABLE"),
])
def test_operator_check_refuses_unusable_inputs(peers, monkeypatch, capsys, case, expected):
    import szl_governance_gateway as gateway
    from tools import check_blackwell_operator as check
    if case in ("alias", "path"):
        monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", "unlisted-model" if case == "alias" else "a/b")
    elif case == "misconfigured":
        monkeypatch.delenv("A11OY_BLACKWELL_MODEL_SHA256")
    elif case == "disabled":
        monkeypatch.setenv(op.GOVERN_COMPUTE_ENV, "0")
    elif case == "meter_key":
        monkeypatch.delenv("SZL_METER_HMAC_TARGETS")
    elif case == "gpu":
        peers.before = {"gpu_uuid": "other"}
    elif case == "inventory":
        peers.inventory = {"data": [{"id": "unlisted-model"}]}
    elif case == "route":
        monkeypatch.setattr(gateway, "route", lambda *a, **k: {"chosen": None})
    assert check.main(["--probe"]) == 2
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert result["result"] == expected
    assert result["execution_authority"] is False and result["production_ready"] is False
    assert "unlisted-model" not in raw and "127.0.0.1" not in raw
    assert len(peers.calls) == int(case in {"gpu", "inventory"})
    assert all(method == "GET" for method, _, _ in peers.calls)
    assert not hasattr(peers, "request") and not peers.chain


def _captured(monkeypatch, capsys, raw, expected_exit):
    import io
    import sys

    from tools import check_blackwell_operator as check

    with monkeypatch.context() as m:
        m.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw)))
        m.setattr(op, "_forward_json", lambda *a, **kw: pytest.fail("unexpected network request"))
        m.setattr(op._Blackwell, "configured", lambda: pytest.fail("unexpected worker lookup"))
        assert check.main(["--inventory-stdin"]) == expected_exit
    output = capsys.readouterr()
    assert not output.err and MODEL not in output.out and "private" not in output.out
    result = json.loads(output.out)
    assert result["schema"] == "szl.blackwell-inventory-check/v1"
    for key in ("execution_authority", "production_ready", "artifact_verified",
                "inference_requested", "receipt_emitted", "billable"):
        assert result[key] is False
    return result


@pytest.mark.parametrize("raw", [
    b"", b"[]", b"{}", b"invalid", b"\xff", b'{"data":42}', b'{"data":[]}',
    b'{"data":[null]}', b'{"data":[{}]}', b'{"data":[{"id":42}]}',
    b'{"data":[{"id":"private/other"}]}',
    b'{"data":[{"id":"private"},{"id":"private"}]}',
    b'{"data":[{"id":"private","aliases":["other"]}]}',
    b'{"data":[{"id":"private","id":"private"}]}',
    b'{"data":[{"id":"private"}],"error":null}',
    b'{"data":[{"id":"private"}],"value":NaN}', b"[" * 10000,
    b'{"data":[{"id":"private"}]}'.ljust(65537),
])
def test_inventory_refuses_ambiguous_input(monkeypatch, capsys, raw):
    monkeypatch.setattr(op, "_blackwell_route_check", lambda _: pytest.fail("invalid input routed"))
    doc = _captured(monkeypatch, capsys, raw, 2)
    assert doc["result"] == "INVENTORY_INVALID"
    assert doc["pin"] == doc["observed_route"] == "NOT_CHECKED"


@pytest.mark.parametrize("extra", [
    {"models": None}, {"models": []}, {"models": [None]}, {"models": [{}]},
    {"models": [{"name": MODEL, "model": MODEL}, {"name": MODEL, "model": MODEL}]},
    {"models": [{"name": MODEL, "model": "other"}]},
    {"models": [{"name": "other", "model": MODEL}]},
    {"models": [{"name": MODEL, "model": MODEL, "error": None}]},
])
def test_inventory_rejects_conflicting_companion_list(monkeypatch, capsys, extra):
    monkeypatch.setattr(op, "_blackwell_route_check", lambda _: pytest.fail("invalid input routed"))
    raw = json.dumps({"data": [{"id": MODEL}], **extra}).encode()
    result = _captured(monkeypatch, capsys, raw, 2)
    assert result["result"] == "INVENTORY_INVALID"
    assert result["pin"] == result["observed_route"] == "NOT_CHECKED"


@pytest.mark.parametrize("configured,observed,pin,route,expected", [
    (MODEL, MODEL, "MATCH", "ROUTE_MATCH_ONLY", "INVENTORY_MATCH_ONLY"),
    ("", MODEL, "MISSING", "ROUTE_MATCH_ONLY", "MODEL_ID_MISSING"),
    ("invalid/id", MODEL, "INVALID", "ROUTE_MATCH_ONLY", "MODEL_ID_INVALID"),
    ("private", MODEL, "MISMATCH", "ROUTE_MATCH_ONLY", "MODEL_ID_MISMATCH"),
    (MODEL, "private", "MISMATCH", "ROUTE_MODEL_MISMATCH", "ROUTE_MODEL_MISMATCH"),
    ("private", "private", "MATCH", "ROUTE_MODEL_MISMATCH", "ROUTE_MODEL_MISMATCH"),
    ("", "private", "MISSING", "ROUTE_MODEL_MISMATCH", "ROUTE_MODEL_MISMATCH"),
])
def test_inventory_compares_observed_model_independently(
        monkeypatch, capsys, configured, observed, pin, route, expected):
    monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", configured)
    raw = json.dumps({"data": [{"id": observed, "aliases": [observed]}]}).encode()
    doc = _captured(monkeypatch, capsys, raw.ljust(65536), 0 if expected == "INVENTORY_MATCH_ONLY" else 2)
    assert (doc["pin"], doc["observed_route"], doc["result"]) == (pin, route, expected)
    assert os.environ["A11OY_BLACKWELL_MODEL_ID"] == configured


@pytest.mark.parametrize("changed", [True, False])
def test_inventory_discards_changed_configuration(monkeypatch, capsys, changed):
    monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", MODEL)

    def route(model):
        if changed:
            monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", "other")
            return "ROUTE_MATCH_ONLY"
        return "PRIVATE_ROUTE_UNAVAILABLE"

    monkeypatch.setattr(op, "_blackwell_route_check", route)
    raw = json.dumps({"data": [{"id": MODEL}]}).encode()
    doc = _captured(monkeypatch, capsys, raw, 2)
    if changed:
        assert doc["result"] == "CONFIGURATION_CHANGED"
        assert doc["observed_route"] == doc["pin"] == "NOT_CHECKED"
    else:
        assert doc["result"] == doc["observed_route"] == "PRIVATE_ROUTE_UNAVAILABLE"
        assert doc["pin"] == "MATCH"


@pytest.mark.parametrize("other", ["--configuration", "--probe", "--preflight", "--enrollment-probe", "--model-file"])
def test_inventory_is_exclusive(other):
    from tools import check_blackwell_operator as check

    with pytest.raises(SystemExit) as exc:
        check.main(["--inventory-stdin", other, *(["fixture"] if other == "--model-file" else [])])
    assert exc.value.code == 2


@pytest.mark.parametrize("model,expected", [
    (None, "MODEL_ID_MISSING"), ("private/name", "MODEL_ID_INVALID"),
    ("unlisted-private", "ROUTE_MODEL_MISMATCH"), (MODEL, "ROUTE_MATCH_ONLY"),
])
def test_public_route_check_is_passive_and_redacted(monkeypatch, model, expected):
    import asyncio
    from datetime import datetime
    import httpx
    from fastapi import FastAPI

    if model is None:
        monkeypatch.delenv("A11OY_BLACKWELL_MODEL_ID", raising=False)
    else:
        monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", model)
    monkeypatch.setattr(op, "get_operator", lambda: None)
    monkeypatch.setattr(op, "_forward_json", lambda *a, **kw: pytest.fail("GPU network call"))
    monkeypatch.setattr(op._Blackwell, "configured", lambda: pytest.fail("operator probe"))
    app = FastAPI()
    op.register(app)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            for prefix in ("/api/a11oy/v1", "/v1"):
                path = prefix + "/energy/operator/blackwell-route"
                r = await client.get(path, params={"model": "ignored", "probe": "1"})
                assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
                doc = r.json()
                assert doc == {"schema": "szl.blackwell-route/v1", "result": expected,
                               "checked_at": doc["checked_at"]}
                assert datetime.fromisoformat(doc["checked_at"].replace("Z", "+00:00")).tzinfo
                assert (await client.post(path)).status_code == 405
                assert all(v not in r.text for v in (MODEL, "private", "ignored", "127.0.0.1"))

    asyncio.run(run())


def test_public_route_check_rejects_ambiguous_or_changing_selection(monkeypatch):
    import szl_governance_gateway as gateway
    from tools import check_blackwell_operator as check

    monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", MODEL)
    selection = {"airgap_required": True, "sensitivity": {"class": "RESTRICTED"},
                 "chosen": {"zone": "AIRGAP"}}
    monkeypatch.setattr(gateway, "route", lambda *a, **kw: selection)
    for invalid in (None, "", ["x"], "not/a/model"):
        selection["chosen"]["id"] = invalid
        assert op._blackwell_route_snapshot()["result"] == "PRIVATE_ROUTE_UNAVAILABLE"
        assert check.check()["result"] == "PRIVATE_ROUTE_UNAVAILABLE"

    def change(*args, **kwargs):
        monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", "changed")
        selection["chosen"]["id"] = MODEL
        return selection

    monkeypatch.setattr(gateway, "route", change)
    assert op._blackwell_route_snapshot()["result"] == "PRIVATE_ROUTE_UNAVAILABLE"

    monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", MODEL)
    assert check.check()["result"] == "PRIVATE_ROUTE_UNAVAILABLE"


def _local_settings():
    return {
        "A11OY_ENERGY_BLACKWELL_ONLY": "1",
        "A11OY_BLACKWELL_MODEL_ID": MODEL,
        "A11OY_BLACKWELL_MODEL_SHA256": "a" * 64,
        "A11OY_BLACKWELL_GPU_UUID": GPU,
        "A11OY_BLACKWELL_FORWARD_PORT": "1024",
        "A11OY_BLACKWELL_METER_FORWARD_PORT": "65535",
    }


@pytest.mark.parametrize("model_port,meter_port,expected", [
    ("1024", "65535", ()),
    ("65535", "1024", ()),
    ("1024", "1024", ("PORTS_NOT_DISTINCT",)),
    ("11434", "11434", ("MODEL_PORT_INVALID", "METER_PORT_INVALID")),
    ("01024", "65536", ("MODEL_PORT_INVALID", "METER_PORT_INVALID")),
    ("1023", "1024", ("MODEL_PORT_INVALID",)),
    ("1024", "\uff11\uff10\uff12\uff14", ("METER_PORT_INVALID",)),
    pytest.param("9" * 5000, "1024", ("MODEL_PORT_INVALID",), id="oversized-port"),
])
def test_config_port_rules_match_node_construction(model_port, meter_port, expected):
    env = _local_settings()
    env.update(A11OY_BLACKWELL_FORWARD_PORT=model_port, A11OY_BLACKWELL_METER_FORWARD_PORT=meter_port)
    assert op._blackwell_config_errors(env) == expected
    with patch.dict(os.environ, env, clear=True):
        assert (op._Blackwell.configured() is None) == bool(expected)


@pytest.mark.parametrize("key,code", [
    ("A11OY_ENERGY_BLACKWELL_ONLY", "MODE_DISABLED"),
    ("A11OY_BLACKWELL_MODEL_ID", "MODEL_ID_INVALID"),
    ("A11OY_BLACKWELL_MODEL_SHA256", "DIGEST_INVALID"),
    ("A11OY_BLACKWELL_GPU_UUID", "GPU_UUID_INVALID"),
    ("A11OY_BLACKWELL_FORWARD_PORT", "MODEL_PORT_INVALID"),
    ("A11OY_BLACKWELL_METER_FORWARD_PORT", "METER_PORT_INVALID"),
])
def test_blackwell_config_missing_keys(key, code):
    env = _local_settings()
    del env[key]
    assert op._blackwell_config_errors(env) == (code,)


@pytest.mark.parametrize("model,status,public_code", [
    (None, "MISSING", "MODEL_ID_MISSING"),
    ("", "MISSING", "MODEL_ID_MISSING"),
    ("  ", "INVALID", "MODEL_ID_INVALID"),
    ("not/a-local-alias", "INVALID", "MODEL_ID_INVALID"),
])
@pytest.mark.parametrize("args", [
    [], ["--probe"], ["--model-file", "unused"],
    ["--configuration"], ["--preflight"], ["--enrollment-probe"],
])
def test_operator_distinguishes_missing_from_malformed(monkeypatch, capsys, model, status, public_code, args):
    from tools import check_blackwell_operator as check

    monkeypatch.setattr(op, "_forward_json", lambda *a, **kw: pytest.fail("unexpected forward"))
    monkeypatch.setattr(check, "_check_file", lambda *a, **kw: pytest.fail("unexpected file check"))
    with patch.dict(os.environ, {}, clear=True):
        if model is not None:
            monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", model)
        assert op._blackwell_route_snapshot()["result"] == public_code
        assert check.main(args) == 2
        raw = capsys.readouterr().out
        doc = json.loads(raw)
        assert doc["model_id_status"] == status
        detailed = args in (["--configuration"], ["--preflight"], ["--enrollment-probe"])
        assert doc["result"] == ("CONFIGURATION_INVALID" if detailed else "MODEL_ID_INVALID")
        if detailed:
            assert doc["route_result"] == "MODEL_ID_INVALID"
            assert "MODEL_ID_INVALID" in doc["configuration_errors"]
        assert not doc["execution_authority"] and not doc["production_ready"]
        assert not doc["inference_requested"] and not doc["receipt_emitted"]
        assert "not/a-local-alias" not in raw


def test_route_only_discards_id_status_on_rotation(monkeypatch):
    from tools import check_blackwell_operator as check

    def rotate(model):
        monkeypatch.delenv("A11OY_BLACKWELL_MODEL_ID")
        return "ROUTE_MATCH_ONLY"

    monkeypatch.setenv("A11OY_BLACKWELL_MODEL_ID", MODEL)
    monkeypatch.setattr(op, "_blackwell_route_check", rotate)
    report = check.check()
    assert report["result"] == "PRIVATE_ROUTE_UNAVAILABLE"
    assert report["model_id_status"] == report["route"] == "NOT_CHECKED"


def test_configuration_cli_reports_all_errors_and_route_independently(monkeypatch, capsys):
    from tools import check_blackwell_operator as check

    monkeypatch.setattr(op, "_forward_json", lambda *a, **kw: pytest.fail("unexpected HTTP call"))
    monkeypatch.setattr(op._Blackwell, "configured", lambda: pytest.fail("unexpected probe"))
    with patch.dict(os.environ, {}, clear=True):
        assert check.main(["--configuration"]) == 2
        missing = json.loads(capsys.readouterr().out)
        assert missing["configuration_errors"] == [
            "MODE_DISABLED", "MODEL_ID_INVALID", "DIGEST_INVALID", "GPU_UUID_INVALID",
            "MODEL_PORT_INVALID", "METER_PORT_INVALID",
        ]
        assert missing["route_result"] == "MODEL_ID_INVALID"

    env = _local_settings()
    env.update(A11OY_BLACKWELL_MODEL_ID="private-alias", A11OY_BLACKWELL_MODEL_SHA256="F" * 64,
               A11OY_BLACKWELL_GPU_UUID="private-gpu", A11OY_BLACKWELL_FORWARD_PORT="65535")
    with patch.dict(os.environ, env, clear=True):
        assert check.main(["--configuration"]) == 2
        raw = capsys.readouterr().out
        report = json.loads(raw)
        assert report["result"] == "CONFIGURATION_INVALID"
        assert report["route_result"] == "ROUTE_MODEL_MISMATCH"
        assert report["model_id_status"] == "VALID_FORMAT"
        assert report["configuration_errors"] == ["DIGEST_INVALID", "GPU_UUID_INVALID", "PORTS_NOT_DISTINCT"]
        assert all(value not in raw for value in ("private-alias", "private-gpu", "65535", "F" * 64))

    with patch.dict(os.environ, _local_settings(), clear=True):
        assert check.main(["--configuration"]) == 0
        raw = capsys.readouterr().out
        report = json.loads(raw)
        assert report["result"] == "CONFIGURATION_ONLY" and report["configuration_errors"] == []
        assert report["policy"] == report["meter_and_inventory"] == "NOT_CHECKED"
        assert all(report[k] is False for k in ("production_ready", "execution_authority", "billable",
                                                "artifact_verified", "inference_requested", "receipt_emitted"))
        assert all(value not in raw for value in (GPU, MODEL, "1024", "65535", "a" * 64))
        os.environ["A11OY_BLACKWELL_MODEL_ID"] = "other-private"
        assert check.check(configuration=True)["result"] == "ROUTE_MODEL_MISMATCH"

    with pytest.raises(SystemExit) as error:
        check.main(["--configuration", "--probe"])
    assert error.value.code == 2
    with pytest.raises(ValueError):
        check.check(configuration=True, probe=True)


def test_configuration_change_during_route_prevents_success(monkeypatch):
    from tools import check_blackwell_operator as check

    def change(_model):
        os.environ["A11OY_BLACKWELL_METER_FORWARD_PORT"] = "5678"
        return "ROUTE_MATCH_ONLY"

    monkeypatch.setattr(op, "_blackwell_route_check", change)
    with patch.dict(os.environ, _local_settings(), clear=True):
        report = check.check(configuration=True)
    assert report["result"] == "CONFIGURATION_CHANGED"
    assert report["route"] == report["route_result"] == "NOT_CHECKED"
    assert report["configuration_errors"] == ["CONFIGURATION_CHANGED"]
    assert report["model_id_status"] == "NOT_CHECKED"



@pytest.mark.parametrize("roots,node_id,expected", [
    (None, "node-a", False),
    ({}, "node-a", False),
    ({"r": (object(), None)}, "node-a", False),
    ({"r": (object(), frozenset({"node-a", "node-b"}))}, "node-a", False),
    ({"r": (object(), frozenset({"node-b"}))}, "node-a", False),
    ({"r": (object(), frozenset({"node-a"}))}, "node-a", True),
    ({"r1": (object(), None), "r2": (object(), frozenset({"node-a"}))}, "node-a", True),
])
def test_dedicated_root_configured(roots, node_id, expected):
    from tools.check_blackwell_operator import dedicated_root_configured

    assert dedicated_root_configured(roots, node_id) is expected


@pytest.fixture
def enrollment(peers, monkeypatch):
    import hashlib
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    public = ec.generate_private_key(ec.SECP256R1()).public_key()
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    root = {
        "keyid": "a11oy-pool-attester-fixture-v1",
        "public_key_pem": public.public_bytes(serialization.Encoding.PEM, fmt).decode(),
        "sha256": hashlib.sha256(public.public_bytes(serialization.Encoding.DER, fmt)).hexdigest(),
        "node_ids": ["blackwell-primary"],
    }
    monkeypatch.setenv("A11OY_POOL_RECEIPT_TRUST_ROOTS", json.dumps([root]))
    peers.probe_readings = iter((40000, 42500))
    return peers, root


def test_enrollment_probe_uses_only_authenticated_reads(enrollment, capsys):
    from tools import check_blackwell_operator as check

    peers, root = enrollment
    assert check.main(["--enrollment-probe"]) == 0
    out = capsys.readouterr().out
    doc = json.loads(out)
    assert doc["result"] == "ENROLLMENT_PROBE_ONLY"
    assert doc["trust"] == "DEDICATED_ROOT"
    assert doc["meter"] == "ADVANCING"
    assert doc["inventory"] == "MATCHED_TWICE"
    assert doc["policy"] == "PASSED"
    assert doc["meter_and_inventory"] == "OBSERVED"
    assert all(doc[k] is False for k in ("artifact_verified", "inference_requested", "receipt_emitted",
                                         "production_ready", "billable", "execution_authority"))
    assert all(value not in out for value in (MODEL, GPU, root["keyid"], root["sha256"],
                                               "BEGIN PUBLIC KEY", "key_hex", "never-send"))
    assert [(m, p) for m, p, _ in peers.calls] == [("GET", "/v1/models")] * 2
    assert not hasattr(peers, "request") and len(peers.chain) == 0


@pytest.mark.parametrize("case", ["absent", "shared", "bad-pin", "duplicate", "wrong-node"])
def test_bad_enrollment_root_stops_before_network(enrollment, case, monkeypatch):
    from tools import check_blackwell_operator as check

    peers, root = enrollment
    if case == "shared":
        root["node_ids"].append("other")
    elif case == "wrong-node":
        root["node_ids"] = ["other"]
    elif case == "bad-pin":
        root["sha256"] = "0" * 64
    roots = [root, root] if case == "duplicate" else [root]
    monkeypatch.setenv("A11OY_POOL_RECEIPT_TRUST_ROOTS", "" if case == "absent" else json.dumps(roots))
    monkeypatch.setattr(op, "_forward_json", lambda *a, **kw: pytest.fail("unexpected network"))
    doc = check.check_enrollment()
    assert doc["result"] == "DEDICATED_ROOT_UNAVAILABLE"
    assert doc["policy"] == "NOT_CHECKED"
    assert peers.calls == []


def test_mismatched_meter_audience_never_qualifies(enrollment, monkeypatch):
    from tools import check_blackwell_operator as check

    peers, _ = enrollment
    targets = json.loads(os.environ["SZL_METER_HMAC_TARGETS"])
    monkeypatch.setenv("SZL_METER_HMAC_TARGETS", json.dumps({"http://127.0.0.1:1": next(iter(targets.values()))}))
    assert check.check_enrollment()["result"] == "METER_AUTH_CONFIGURATION_INVALID"
    assert not hasattr(peers, "request") and len(peers.chain) == 0


def test_enrollment_refuses_configuration_rotation(enrollment, monkeypatch):
    from tools import check_blackwell_operator as check

    peers, _ = enrollment

    def rotate(self):
        monkeypatch.delenv("A11OY_POOL_RECEIPT_TRUST_ROOTS")
        return True

    monkeypatch.setattr(op._Blackwell, "approved", rotate)
    doc = check.check_enrollment()
    assert doc["result"] == "CONFIGURATION_CHANGED"
    assert doc["policy"] == doc["trust"] == doc["meter"] == "NOT_CHECKED"
    assert doc["model_id_status"] == "NOT_CHECKED"
    assert peers.calls == []


def test_enrollment_inventory_change_blocks_success(enrollment, monkeypatch):
    from tools import check_blackwell_operator as check

    peers, _ = enrollment
    original = op._Blackwell.check_inventory

    def change(self):
        original(self)
        peers.inventory = {"data": [{"id": "different"}]}

    monkeypatch.setattr(op._Blackwell, "check_inventory", change)
    doc = check.check_enrollment()
    assert doc["result"] == "FINAL_INVENTORY_UNAVAILABLE"
    assert doc["inventory"] == "INITIAL_MATCH"
    assert not hasattr(peers, "request") and len(peers.chain) == 0


@pytest.mark.parametrize("second,delay,expected", [
    ((GPU, "restart", 2, 8), 0, "COUNTER_DISCONTINUITY"),
    ((GPU, "same", 2, 6), 0, "COUNTER_DISCONTINUITY"),
    ((GPU, "same", 1, 8), 0, "COUNTER_DISCONTINUITY"),
    ((GPU, "same", 0, 8), 0, "COUNTER_DISCONTINUITY"),
    ((GPU, "same", 2, 7), 0, "NO_COUNTER_PROGRESS"),
    ((GPU, "same", 2, 8), 6, "NO_COUNTER_PROGRESS"),
])
def test_enrollment_polling_boundary(second, delay, expected, monkeypatch):
    from tools import check_blackwell_operator as check

    now = [0.0]

    def advance(s):
        now[0] += s

    def sample(timeout=None):
        if timeout is not None:
            advance(delay)
        return {"gpu_readings": [second if timeout is not None else (GPU, "same", 1, 7)]}

    monkeypatch.setattr(check, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=advance))
    assert check._check_meter_progress(SimpleNamespace(sample=sample), check._enrollment_inputs()) == expected


def test_enrollment_denial_stops_before_network(enrollment, monkeypatch):
    from tools import check_blackwell_operator as check

    peers, _ = enrollment
    monkeypatch.setenv("A11OY_GOVERN_COMPUTE", "0")
    monkeypatch.setattr(op, "_forward_json", lambda *a, **kw: pytest.fail("unexpected network"))
    assert check.check_enrollment()["result"] == "GOVERNANCE_DENIED"
    assert peers.calls == []


def test_missing_enrollment_and_conflicting_cli_options(monkeypatch, capsys):
    from tools import check_blackwell_operator as check

    with patch.dict(os.environ, {}, clear=True):
        monkeypatch.setattr(op, "_forward_json", lambda *a, **kw: pytest.fail("unexpected network"))
        assert check.main(["--enrollment-probe"]) == 2
        report = json.loads(capsys.readouterr().out)
        assert report["result"] == "CONFIGURATION_INVALID"
        assert report["configuration_errors"]
        assert report["trust"] == "DEDICATED_ROOT_UNAVAILABLE"
        for option in ("--probe", "--configuration"):
            with pytest.raises(SystemExit) as exc:
                check.main(["--enrollment-probe", option])
            assert exc.value.code == 2


@pytest.mark.parametrize("expected,measured,status", [
    ("a" * 64, "a" * 64, "MATCH"),
    ("a" * 64, "b" * 64, "MISMATCH"),
    ("a" * 63, "a" * 63, "INVALID_EXPECTED"),
    ("a" * 64, "a" * 64 + "\n", "INVALID_MEASURED"),
    ("a" * 64, 123, "INVALID_MEASURED"),
    ("a" * 64, "\uff11" * 64, "INVALID_MEASURED"),
    ("A" * 64, "a" * 64, "INVALID_EXPECTED"),
    (None, "a" * 64, "INVALID_EXPECTED"),
])
def test_pin_comparison_requires_complete_digests(expected, measured, status):
    from tools import check_blackwell_operator as check

    assert check._compare_digest(expected, measured) == status


@pytest.mark.parametrize("fault,expected", [
    ("ok", "FILE_DIGEST_MATCH_ONLY"), ("different", "FILE_DIGEST_MISMATCH"),
    ("missing", "FILE_UNAVAILABLE"), ("empty", "FILE_UNAVAILABLE"),
    ("directory", "FILE_UNAVAILABLE"), ("invalid", "DIGEST_INVALID"),
    ("route", "ROUTE_MODEL_MISMATCH"), ("rotated", "CONFIGURATION_CHANGED"),
    ("replaced", "FILE_CHANGED"), ("growing", "FILE_CHANGED"),
])
def test_model_file_is_local_stable_and_redacted(tmp_path, monkeypatch, capsys, fault, expected):
    import hashlib
    from tools import check_blackwell_operator as check

    path = tmp_path / "private-artifact.gguf"
    data = b"fixture" * 200000
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    env = {"A11OY_BLACKWELL_MODEL_ID": MODEL, "A11OY_BLACKWELL_MODEL_SHA256": digest}
    if fault == "different":
        path.write_bytes(b"other")
    if fault == "invalid":
        env["A11OY_BLACKWELL_MODEL_SHA256"] = digest + " "
    if fault == "missing":
        path = tmp_path / "not-present"
    if fault == "directory":
        path = tmp_path
    if fault == "empty":
        path.write_bytes(b"")
    if fault == "route":
        env["A11OY_BLACKWELL_MODEL_ID"] = "another-model"
    if fault in {"replaced", "growing", "rotated"}:
        real = check._hash_bytes

        def rotate(stream, size):
            value = real(stream, size)
            if fault == "rotated":
                os.environ["A11OY_BLACKWELL_MODEL_SHA256"] = "b" * 64
            elif fault == "replaced":
                alias = tmp_path / "different-inode"
                alias.write_bytes(data)
                alias.replace(path)
            else:
                with path.open("ab") as target:
                    target.write(b"+")
            return value

        monkeypatch.setattr(check, "_hash_bytes", rotate)
    monkeypatch.setattr(op, "_forward_json", lambda *a, **kw: pytest.fail("unexpected HTTP call"))
    monkeypatch.setattr(op._Blackwell, "configured", lambda: pytest.fail("unexpected probe"))
    with patch.dict(os.environ, env, clear=True):
        assert check.main(["--model-file", str(path)]) == (0 if fault == "ok" else 2)
    out = capsys.readouterr()
    report = json.loads(out.out)
    assert report["result"] == expected
    assert report["mode"] == "model_file"
    assert report["policy"] == report["meter_and_inventory"] == "NOT_CHECKED"
    assert all(report[key] is False for key in (
        "artifact_verified", "production_ready", "execution_authority", "billable",
        "inference_requested", "receipt_emitted"))
    assert not out.err
    assert all(secret not in out.out for secret in (digest, str(tmp_path), path.name, MODEL, "another-model"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX special files")
@pytest.mark.parametrize("kind", ["fifo", "symlink"])
def test_model_file_refuses_special_paths(tmp_path, kind):
    from tools import check_blackwell_operator as check

    path = tmp_path / "linked"
    if kind == "fifo":
        os.mkfifo(path)
    else:
        target = tmp_path / "target"
        target.write_bytes(b"fixture")
        path.symlink_to(target)
    with patch.dict(os.environ, _local_settings(), clear=True):
        assert check.check(model_file=path)["result"] == "FILE_UNAVAILABLE"


def test_model_file_modes_cannot_be_combined(tmp_path):
    from tools import check_blackwell_operator as check

    for flag in ("--probe", "--configuration", "--enrollment-probe"):
        with pytest.raises(SystemExit) as error:
            check.main([flag, "--model-file", str(tmp_path)])
        assert error.value.code == 2
    with pytest.raises(ValueError):
        check.check(model_file=tmp_path, probe=True)


@pytest.mark.parametrize("phase", ["policy", "inventory", "meter"])
@pytest.mark.parametrize("setting", [
    "A11OY_BLACKWELL_FORWARD_PORT", op.GOVERN_COMPUTE_ENV, "SZL_METER_HMAC_TARGETS",
])
def test_probe_reports_a_changed_binding(peers, monkeypatch, phase, setting):
    from tools import check_blackwell_operator as check

    calls = []

    def observe(name):
        calls.append(name)
        if phase == name:
            monkeypatch.setenv(setting, "changed")
        return True

    monkeypatch.setattr(op._Blackwell, "approved", lambda self: observe("policy"))
    monkeypatch.setattr(op._Blackwell, "check_inventory", lambda self: observe("inventory"))
    monkeypatch.setattr(op._Blackwell, "sample", lambda self: observe("meter"))
    report = check.check(probe=True)
    order = ["policy", "inventory", "meter"]
    assert calls == order[:order.index(phase) + 1]
    assert report["result"] == "CONFIGURATION_CHANGED"
    assert report["route"] == report["policy"] == report["meter_and_inventory"] == "NOT_CHECKED"


@pytest.mark.parametrize("configuration,dedicated,enabled,bound,expected", [
    ("CONFIGURATION_INVALID", False, False, False, "CONFIGURATION_INVALID"),
    ("ROUTE_MODEL_MISMATCH", True, True, True, "ROUTE_MODEL_MISMATCH"),
    ("CONFIGURATION_ONLY", False, False, False, "DEDICATED_ROOT_UNAVAILABLE"),
    ("CONFIGURATION_ONLY", True, False, False, "GOVERNANCE_DENIED"),
    ("CONFIGURATION_ONLY", True, True, False, "METER_AUTH_CONFIGURATION_INVALID"),
    ("CONFIGURATION_ONLY", 1, True, True, "DEDICATED_ROOT_UNAVAILABLE"),
    ("CONFIGURATION_ONLY", True, "1", True, "GOVERNANCE_DENIED"),
    ("CONFIGURATION_ONLY", True, True, 1, "METER_AUTH_CONFIGURATION_INVALID"),
    ("CONFIGURATION_ONLY", True, True, None, "METER_AUTH_CONFIGURATION_INVALID"),
    ("CONFIGURATION_ONLY", True, True, True, "PREFLIGHT_ONLY"),
])
def test_preflight_result(configuration, dedicated, enabled, bound, expected):
    from tools import check_blackwell_operator as check

    assert check._preflight_result(configuration, dedicated, enabled, bound) == expected


def test_preflight_offline_and_redacted(enrollment, monkeypatch, capsys):
    import szl_meter_access as auth
    from tools import check_blackwell_operator as check

    peers, root = enrollment
    original = auth.meter_request_headers
    captured = []

    def sign(url):
        headers = original(url)
        captured.append((url, headers))
        return headers

    def forbidden(*args, **kwargs):
        pytest.fail("offline check called the policy or a forward")

    monkeypatch.setattr(auth, "meter_request_headers", sign)
    monkeypatch.setattr(op._Blackwell, "approved", forbidden)
    monkeypatch.setattr(op, "_forward_json", forbidden)
    assert check.main(["--preflight"]) == 0
    raw = capsys.readouterr()
    doc = json.loads(raw.out)
    assert doc["result"] == "PREFLIGHT_ONLY" and doc["mode"] == "preflight"
    assert doc["governance_setting"] == "ENABLED" and doc["trust"] == "DEDICATED_ROOT"
    assert doc["meter_auth"] == "CONFIGURED_LOCALLY"
    assert doc["policy"] == doc["inventory"] == doc["meter"] == doc["meter_and_inventory"] == "NOT_CHECKED"
    assert all(doc[k] is False for k in ("artifact_verified", "inference_requested", "receipt_emitted",
                                         "production_ready", "billable", "execution_authority"))
    origin, entry = next(iter(json.loads(os.environ["SZL_METER_HMAC_TARGETS"]).items()))
    assert len(captured) == 1 and captured[0][0] == origin + "/"
    assert not raw.err and not peers.calls and not peers.chain
    assert all(v not in raw.out for v in (origin, MODEL, GPU, root["keyid"], root["sha256"],
                                           entry["key_hex"], "BEGIN PUBLIC KEY", "never-send",
                                           *captured[0][1].values()))


def test_preflight_accumulates_independent_errors(enrollment, monkeypatch, capsys):
    from tools import check_blackwell_operator as check

    monkeypatch.delenv("A11OY_BLACKWELL_MODEL_SHA256")
    monkeypatch.delenv("A11OY_POOL_RECEIPT_TRUST_ROOTS")
    monkeypatch.delenv("SZL_METER_HMAC_TARGETS")
    monkeypatch.setenv(op.GOVERN_COMPUTE_ENV, "off")
    assert check.main(["--preflight"]) == 2
    doc = json.loads(capsys.readouterr().out)
    assert doc["result"] == "CONFIGURATION_INVALID"
    assert doc["configuration_errors"] == ["DIGEST_INVALID"] and doc["route_result"] == "ROUTE_MATCH_ONLY"
    assert doc["trust"] == "DEDICATED_ROOT_UNAVAILABLE" and doc["governance_setting"] == "DISABLED"
    assert doc["meter_auth"] == "INVALID" and not enrollment[0].calls


@pytest.mark.parametrize("mode", ["--preflight", "--probe", "--enrollment-probe"])
@pytest.mark.parametrize("case", ["missing", "wrong-audience", "duplicate", "broken-signer", "invalid-header"])
def test_invalid_meter_stops_before_inventory(enrollment, monkeypatch, capsys, mode, case):
    import szl_meter_access as auth
    from tools import check_blackwell_operator as check

    def fail_signing(url):
        raise RuntimeError("sensitive signer error")

    origin, entry = next(iter(json.loads(os.environ["SZL_METER_HMAC_TARGETS"]).items()))
    if case == "missing":
        monkeypatch.delenv("SZL_METER_HMAC_TARGETS")
    elif case == "wrong-audience":
        monkeypatch.setenv("SZL_METER_HMAC_TARGETS", json.dumps({"http://127.0.0.1:1": entry}))
    elif case == "duplicate":
        pair = json.dumps(origin) + ":" + json.dumps(entry)
        monkeypatch.setenv("SZL_METER_HMAC_TARGETS", "{" + pair + "," + pair + "}")
    elif case == "invalid-header":
        monkeypatch.setattr(auth, "meter_request_headers", lambda url: {"X-SZL-Meter-Signature": True})
    else:
        monkeypatch.setattr(auth, "meter_request_headers", fail_signing)
    monkeypatch.setattr(op, "_forward_json", lambda *a, **kw: pytest.fail("unexpected network"))
    assert check.main([mode]) == 2
    raw = capsys.readouterr()
    assert json.loads(raw.out)["result"] == "METER_AUTH_CONFIGURATION_INVALID"
    assert not raw.err and not enrollment[0].calls
    assert all(v not in raw.out for v in (origin, entry["key_hex"], "sensitive signer error"))


@pytest.mark.parametrize("mode", ["--preflight", "--probe", "--enrollment-probe"])
def test_changed_signer_clears_observations(enrollment, monkeypatch, capsys, mode):
    import szl_meter_access as auth
    from tools import check_blackwell_operator as check

    sign = auth.meter_request_headers

    def rotate(url):
        headers = sign(url)
        monkeypatch.delenv("SZL_METER_HMAC_TARGETS")
        return headers

    monkeypatch.setattr(auth, "meter_request_headers", rotate)
    assert check.main([mode]) == 2
    doc = json.loads(capsys.readouterr().out)
    assert doc["result"] == "CONFIGURATION_CHANGED" and not enrollment[0].calls
    for field in ("route", "policy", "inventory", "meter", "trust", "meter_auth", "governance_setting"):
        assert doc.get(field, "NOT_CHECKED") == "NOT_CHECKED"


@pytest.mark.parametrize("other", ["--probe", "--configuration", "--enrollment-probe", "--model-file"])
def test_preflight_is_exclusive(other):
    from tools import check_blackwell_operator as check

    with pytest.raises(SystemExit) as exc:
        check.main(["--preflight", other, *(["fixture"] if other == "--model-file" else [])])
    assert exc.value.code == 2


def test_probe_rechecks_route_after_meter(peers, monkeypatch):
    from tools import check_blackwell_operator as check

    outcomes = iter(["ROUTE_MATCH_ONLY", "ROUTE_MODEL_MISMATCH"])
    monkeypatch.setattr(op, "_blackwell_route_check", lambda model: next(outcomes))
    report = check.check(probe=True)
    assert report["result"] == "ROUTE_CHANGED"
    assert report["route"] == report["meter_and_inventory"] == "NOT_CHECKED"


@pytest.mark.parametrize("port", ["", "11434", "1024"])
def test_preflight_skips_invalid_or_shared_meter_port(monkeypatch, port):
    from tools import check_blackwell_operator as check

    monkeypatch.setattr(check, "_meter_binding", lambda port: pytest.fail("wrong port"))
    with patch.dict(os.environ, _local_settings(), clear=True):
        os.environ["A11OY_BLACKWELL_METER_FORWARD_PORT"] = port
        doc = check.check_enrollment(preflight=True)
    assert doc["result"] == "CONFIGURATION_INVALID" and doc["meter_auth"] == "NOT_CHECKED"


def test_enrollment_rechecks_route_after_meter(enrollment, monkeypatch):
    from tools import check_blackwell_operator as check

    outcomes = iter(["ROUTE_MATCH_ONLY", "ROUTE_MODEL_MISMATCH"])
    monkeypatch.setattr(op, "_blackwell_route_check", lambda model: next(outcomes))
    doc = check.check_enrollment()
    assert doc["result"] == doc["route_result"] == "ROUTE_CHANGED"
    assert doc["route"] == doc["meter_and_inventory"] == "NOT_CHECKED"


@pytest.mark.parametrize("key,value", [
    ("ENERGY_BLACKWELL_ONLY", "0"), ("BLACKWELL_MODEL_ID", "other-model"),
    ("BLACKWELL_MODEL_SHA256", "b" * 64), ("BLACKWELL_GPU_UUID", GPU[:-1] + "1"),
    ("BLACKWELL_FORWARD_PORT", "19000"), ("BLACKWELL_METER_FORWARD_PORT", "19001"),
])
def test_worker_rejects_changed_binding_before_contact(peers, monkeypatch, key, value):
    monkeypatch.setenv("A11OY_" + key, value)
    daemon = peers.daemon
    assert not daemon.any_lung_reachable()
    assert daemon.run_once() == []
    assert daemon.operator_start()["reason"] == "access_configuration_error"
    assert not peers.calls and not peers.chain


@pytest.mark.parametrize("method,occurrence,posted", [
    ("check_inventory", 1, False), ("sample", 1, False), ("approved", 1, False),
    ("generate", 1, True), ("sample", 2, True), ("check_inventory", 2, True),
])
def test_worker_rejects_binding_change_during_sweep(peers, monkeypatch, method, occurrence, posted):
    original = getattr(op._Blackwell, method)
    calls = 0

    def change_after(*args, **kwargs):
        nonlocal calls
        result = original(*args, **kwargs)
        calls += 1
        if calls == occurrence:
            monkeypatch.setenv("A11OY_BLACKWELL_MODEL_SHA256", "b" * 64)
        return result

    monkeypatch.setattr(op._Blackwell, method, change_after)
    assert peers.daemon.run_once() == []
    assert calls == occurrence and hasattr(peers, "request") == posted
    assert not peers.chain
    status = peers.daemon.status()
    assert status["jobs_done"] == 0 and not status["window_fresh"]
    assert status["work_mode_reason"] == "access_configuration_error"
    assert "b" * 64 not in json.dumps(status)


def test_worker_rechecks_binding_at_start_commit(peers, monkeypatch):
    original = op._Blackwell.approved

    def change_after(node):
        result = original(node)
        monkeypatch.setenv("A11OY_BLACKWELL_MODEL_SHA256", "b" * 64)
        return result

    monkeypatch.setattr(op._Blackwell, "approved", change_after)
    result = peers.daemon.operator_start()
    assert not result["started"] and result["reason"] == "access_configuration_error"
    assert not peers.daemon.is_running() and not hasattr(peers, "request")


def test_worker_preserves_completed_window_on_stop(peers, monkeypatch):
    original = op._Blackwell.generate

    def stop_after(node):
        result = original(node)
        peers.daemon._stop.set()
        return result

    monkeypatch.setattr(op._Blackwell, "generate", stop_after)
    assert len(peers.daemon.run_once()) == 1
    assert peers.chain.measured_window_entries() == 1


def test_worker_skips_energy_commit_on_binding_change_in_completion(peers, monkeypatch):
    def change_on_completion(*args, **kwargs):
        monkeypatch.setenv("A11OY_BLACKWELL_MODEL_SHA256", "b" * 64)
        return {}

    monkeypatch.setattr(op, "_govern_turn", change_on_completion)
    assert peers.daemon.run_once() == []
    assert hasattr(peers, "request") and not peers.chain
    assert peers.daemon.status()["jobs_done"] == 0


@pytest.mark.parametrize("start", [True, False])
def test_worker_rechecks_governance_switch_after_policy(peers, monkeypatch, start):
    def disable_after_policy(node):
        monkeypatch.setenv("A11OY_GOVERN_COMPUTE", "0")
        return True

    monkeypatch.setattr(op._Blackwell, "approved", disable_after_policy)
    if start:
        assert peers.daemon.operator_start()["reason"] == "governance_denied"
    else:
        assert peers.daemon.run_once() == []
        assert peers.daemon.status()["work_mode_reason"] == "governance_denied"
    assert not hasattr(peers, "request") and not peers.chain


@pytest.mark.parametrize("change,ok", [
    ({}, True), ({"aliases": [], "model_aliases": [MODEL]}, True),
    ({"model_alias": [MODEL]}, False), ({"model_alias": None}, False),
    ({"model_alias": "other"}, False), ({"aliases": [MODEL, "other"]}, False),
    ({"model_aliases": None}, False), ({"aliases": MODEL}, False),
    ({"model_path": "private.gguf"}, False), ({"model_path": None}, False),
    ({"error": None}, False),
])
def test_listener_file_properties(change, ok):
    from tools import check_blackwell_operator as check

    path = "/private.gguf"
    props = {"model_path": path, "model_alias": MODEL, **change}
    assert check._props_match(props, MODEL, path) is ok


@pytest.mark.parametrize("fault,expected,count", [
    ("ok", "LISTENER_FILE_MATCH_ONLY", 4),
    ("bad_pin", "DIGEST_INVALID", 0), ("route", "ROUTE_MODEL_MISMATCH", 0),
    ("ollama", "MODEL_PORT_INVALID", 0), ("shared", "PORTS_NOT_DISTINCT", 0),
    ("invalid_meter", "METER_PORT_INVALID", 0),
    ("relative", "FILE_UNAVAILABLE", 0), ("shard", "FILE_UNAVAILABLE", 0),
    ("missing", "FILE_UNAVAILABLE", 0), ("link", "FILE_UNAVAILABLE", 0),
    ("inventory", "INVENTORY_MISMATCH", 1), ("alias", "PROPERTIES_MISMATCH", 2),
    ("rotate", "CONFIGURATION_CHANGED", 1), ("exception", "LISTENER_UNAVAILABLE", 2),
    ("header", "INVALID_GGUF_HEADER", 2), ("digest", "FILE_DIGEST_MISMATCH", 2),
    ("other_id", "INVENTORY_MISMATCH", 3), ("switched", "PROPERTIES_MISMATCH", 4),
    ("replaced", "FILE_CHANGED", 4), ("late_config", "CONFIGURATION_CHANGED", 4),
    ("late_route", "ROUTE_CHANGED", 4),
])
def test_listener_file_checks_both_sides(tmp_path, monkeypatch, capsys, fault, expected, count):
    import hashlib
    from tools import check_blackwell_operator as check

    path = tmp_path.resolve() / "private.gguf"
    if fault == "shard":
        path = path.with_name("private-00001-of-00002.gguf")
    data = b"bad!" if fault == "header" else b"GGUFfixture"
    if fault != "missing":
        path.write_bytes(data)
    if fault == "link":
        link = path.with_name("link.gguf")
        link.symlink_to(path)
        path = link
    supplied = path.name if fault == "relative" else str(path)
    digest = hashlib.sha256(data).hexdigest()
    env = _local_settings()
    env.pop("A11OY_ENERGY_BLACKWELL_ONLY")
    env.pop("A11OY_BLACKWELL_GPU_UUID")
    env.pop("A11OY_BLACKWELL_METER_FORWARD_PORT")
    env["A11OY_BLACKWELL_MODEL_SHA256"] = {"bad_pin": "x", "digest": "b" * 64}.get(fault, digest)
    if fault == "route":
        env["A11OY_BLACKWELL_MODEL_ID"] = "other-model"
    if fault == "ollama":
        env["A11OY_BLACKWELL_FORWARD_PORT"] = "11434"
    if fault in {"shared", "invalid_meter"}:
        env["A11OY_BLACKWELL_METER_FORWARD_PORT"] = "1024" if fault == "shared" else "bad"
    calls = []

    def get(port, endpoint):
        assert port == 1024
        calls.append(endpoint)
        if (len(calls) == 1 and fault == "rotate") or (len(calls) == 4 and fault == "late_config"):
            os.environ["A11OY_BLACKWELL_FORWARD_PORT"] = "3000"
        if endpoint == "/v1/models":
            if fault == "inventory" or (fault == "other_id" and len(calls) == 3):
                return {"data": [{"id": MODEL, "aliases": ["other"]}]}
            return {"data": [{"id": MODEL}]}
        assert endpoint == "/props"
        if fault == "exception":
            raise ValueError(str(path))
        if len(calls) == 4:
            if fault == "late_route":
                monkeypatch.setattr(op, "_blackwell_route_check", lambda _: "PRIVATE_ROUTE_UNAVAILABLE")
            if fault == "replaced":
                new = path.with_suffix(".new")
                new.write_bytes(data)
                new.replace(path)
        return {"model_path": "other" if fault == "switched" and len(calls) == 4 else str(path),
                "model_alias": "other" if fault == "alias" else MODEL}

    monkeypatch.setattr(op, "_forward_json", get)
    if count < 2 or fault in {"exception", "alias"}:
        monkeypatch.setattr(check, "_hash_bytes", lambda *_: pytest.fail("unexpected read"))
    with patch.dict(os.environ, env, clear=True):
        assert check.main(["--listener-file", supplied]) == (0 if fault == "ok" else 2)
    out = capsys.readouterr()
    report = json.loads(out.out)
    assert report["mode"] == "listener_file" and report["result"] == expected
    assert calls == (["/v1/models", "/props"] * 2)[:count]
    if expected in {"ROUTE_CHANGED", "CONFIGURATION_CHANGED"}:
        assert report["route"] == "NOT_CHECKED"
    assert report["policy"] == report["meter_and_inventory"] == "NOT_CHECKED"
    assert all(report[key] is False for key in (
        "artifact_verified", "production_ready", "execution_authority", "billable",
        "inference_requested", "receipt_emitted"))
    assert not out.err and all(s not in out.out for s in (digest, path.name, MODEL, "1024", "other-model"))


@pytest.mark.parametrize("fault,passed", [
    ("ok", True), ("duplicate", False), ("large", False), ("redirect", False),
])
def test_listener_file_real_loopback(peers, tmp_path, capsys, fault, passed):
    import hashlib
    from tools import check_blackwell_operator as check

    path = tmp_path.resolve() / "local.gguf"
    path.write_bytes(b"GGUFtest")
    os.environ["A11OY_BLACKWELL_MODEL_SHA256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    peers.properties = {"model_alias": MODEL, "model_path": str(path)}
    if fault == "duplicate":
        peers.properties = b'{"model_path":"wrong",' + json.dumps(peers.properties).encode()[1:]
    if fault == "large":
        peers.properties["extra"] = "x" * 65536
    if fault == "redirect":
        peers.status = 302
    assert check.main(["--listener-file", str(path)]) == (0 if passed else 2)
    value = json.loads(capsys.readouterr().out)["result"]
    assert value == ("LISTENER_FILE_MATCH_ONLY" if passed else "LISTENER_UNAVAILABLE")
    count = 4 if passed else 1 if fault == "redirect" else 2
    assert [(m, p) for m, p, _ in peers.calls] == ([("GET", "/v1/models"), ("GET", "/props")] * 2)[:count]
    for _, _, headers in peers.calls:
        assert "Authorization" not in headers and "X-SZL-Meter-Signature" not in headers
        assert "never-send" not in str(headers)
    assert not hasattr(peers, "request") and not peers.chain


def test_listener_file_excludes_other_modes():
    from tools import check_blackwell_operator as check

    with pytest.raises(SystemExit):
        check.main(["--listener-file", "x", "--probe"])
    with pytest.raises(ValueError, match="choose one"):
        check.check(listener_file="x", model_file="x")
