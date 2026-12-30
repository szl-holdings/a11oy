# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · Doctrine v11
"""test_szl_energy_operator.py — guards the press-play ENERGY OPERATOR daemon.

Doctrine v11 — proves, OFFLINE and deterministically (no real GPU needed):
  (1) the operator runs >= 3 REAL jobs against a REACHABLE node (a faithful local
      HTTP stub of the Ollama OpenAI-compatible API + a fake NVML joule-meter that
      advances cumulative joules each call) and measures joules_measured > 0;
  (2) jobs_done increments and tokens_total grows from real responses;
  (3) start() / stop() are clean and idempotent; the loop is graceful;
  (4) a restart RESUMES cumulative counts from the persisted ledger;
  (5) an UNREACHABLE node is marked DEGRADED — never a fabricated job or joule;
  (6) the no-GPU sandbox path falls back to a clearly-marked STUB whose energy is
      ALWAYS SAMPLE and NEVER billable (no fabricated measured joule);
  (7) the JobRecord interface Dev2/3/4 consume is stable and self-verifying;
  (8) a STALE meter sample (>30s) downgrades a job's energy to SAMPLE (not billable).

Run: python test_szl_energy_operator.py   (also collectable by pytest)
"""
from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import secrets
import tempfile
import threading
import time
from unittest import mock

import szl_energy_operator as OP
import szl_joules_truth as J


# ---------------------------------------------------------------------------
# A faithful local stand-in for an Ollama GPU node: an OpenAI-compatible
# /v1/chat/completions + /v1/models + native /api/embeddings, AND a joule-meter
# JSON endpoint whose cumulative joules ADVANCE on every inference call (so the
# operator's before/after NVML delta is a real positive measured number).
# ---------------------------------------------------------------------------
class _FakeNode:
    def __init__(self):
        self._joules = 1000.0          # cumulative joules counter (advances per call)
        self._lock = threading.Lock()
        self._server = None
        self._thread = None
        self.port = None

    def _advance(self, j: float) -> None:
        with self._lock:
            self._joules += j

    def meter_json(self) -> dict:
        with self._lock:
            j = self._joules
        return {"engines": [{"engine": "betterwithage", "power_source": "nvml",
                             "joules": j,
                             "gpus": [{"gpu": 0, "name": "RTX", "power_w": 210.0,
                                       "gpu_uuid": "GPU-fixture",
                                       "counter_epoch": "fixture-segment",
                                       "sample_ts": time.time(),
                                       "joules_method": "NVML_COUNTER_DELTA",
                                       "live": True, "joules": j}]}],
                "totals": {"joules": j, "kwh": j / 3_600_000.0, "eur_per_mwh": 62.08},
                "generated_at": "now"}

    def start(self) -> str:
        node = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def _send(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.rstrip("/") == "/v1/models" or self.path == "/v1/models":
                    self._send({"object": "list", "data": [{"id": "llama3.1:8b"}]})
                elif self.path.rstrip("/") in ("", "/v1"):
                    self._send({"ok": True})
                elif self.path.rstrip("/") == "/meter":
                    self._send(node.meter_json())
                else:
                    self._send({"ok": True})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                _ = self.rfile.read(length)
                # Every real inference call burns measurable energy on this "GPU".
                node._advance(15.0)
                if self.path.endswith("/chat/completions"):
                    self._send({
                        "id": "cmpl-test", "object": "chat.completion",
                        "choices": [{"message": {"role": "assistant",
                                                 "content": "Sovereign compute is metered."}}],
                        "usage": {"completion_tokens": 7, "prompt_tokens": 9,
                                  "total_tokens": 16}})
                elif self.path.endswith("/api/embeddings"):
                    self._send({"embedding": [0.1, 0.2, 0.3, 0.4]})
                else:
                    self._send({"ok": True})

        self._server = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.port = self._server.server_port
        # Ephemeral fixture capability: native meter transport denies unconfigured
        # clients. This fake reading remains synthetic, never a hardware receipt.
        self._auth_env = mock.patch.dict(os.environ, {"SZL_METER_HMAC_TARGETS": json.dumps({
            f"http://127.0.0.1:{self.port}": {
                "client_id": "synthetic-operator-test", "key_hex": secrets.token_hex(32)}})})
        self._auth_env.start()
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self.port}/v1"

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._auth_env.stop()


def _node_cfg(base_url: str) -> OP.NodeCfg:
    return OP.NodeCfg(name="rtx-betterwithage", base_url=base_url,
                      gen_model="llama3.1:8b", embed_model="bge-large",
                      exporter_node="betterwithage")


def _window_sum(status: dict) -> float:
    return sum(r.get("window_joules_measured") or 0.0
               for r in status["recent_jobs"])


@contextlib.contextmanager
def _probe_server(respond):
    """A bounded loopback read endpoint; no operator, inference, or meter work."""
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append((self.command, self.path,
                             self.headers.get("Authorization")))
            status, headers = respond(self)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1.0)
        assert not thread.is_alive()


def test_http_probe_uses_configured_gpu_auth_without_dispatch(monkeypatch):
    token = secrets.token_hex(24)
    monkeypatch.setenv("A11OY_GPU_TOKEN", token)

    def respond(request):
        accepted = request.headers.get("Authorization") == f"Bearer {token}"
        return (200 if accepted else 401), {}

    with _probe_server(respond) as (base, requests):
        with mock.patch.object(OP, "get_operator", side_effect=AssertionError("operator access")), \
             mock.patch.object(OP, "_ollama_generate", side_effect=AssertionError("inference")), \
             mock.patch.object(OP, "_ollama_embed", side_effect=AssertionError("embedding")), \
             mock.patch.object(OP, "_fetch_joule_meter", side_effect=AssertionError("meter access")):
            assert OP._http_reachable(base, timeout=0.5) is True
        assert requests == [("GET", "/v1/models", f"Bearer {token}")]


def test_http_probe_auth_denial_cannot_fall_back_to_public_root(monkeypatch):
    token = secrets.token_hex(24)
    denied_status = 401

    def respond(request):
        if request.path == "/v1":
            return 200, {}
        return denied_status, {}

    with _probe_server(respond) as (base, requests):
        for denied_status in (401, 403):
            for presented in (None, "wrong-" + token):
                if presented is None:
                    monkeypatch.delenv("A11OY_GPU_TOKEN", raising=False)
                else:
                    monkeypatch.setenv("A11OY_GPU_TOKEN", presented)
                requests.clear()
                output = io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    assert OP._http_reachable(base, timeout=0.5) is False
                assert output.getvalue() == ""
                expected = f"Bearer {presented}" if presented else None
                assert requests == [("GET", "/v1/models", expected)]


def test_http_probe_redirects_never_forward_credentials_or_use_public_root(monkeypatch):
    token = secrets.token_hex(24)
    monkeypatch.setenv("A11OY_GPU_TOKEN", token)
    redirect_status = 302
    destination = ""

    def redirect(request):
        if request.path == "/v1/models":
            return redirect_status, {"Location": destination}
        return 200, {}

    with _probe_server(lambda request: (200, {})) as (other_base, other_requests), \
         _probe_server(redirect) as (base, requests):
        for redirect_status in (301, 302, 303, 307, 308):
            for destination in (base + "/redirected", other_base + "/redirected"):
                requests.clear()
                other_requests.clear()
                assert OP._http_reachable(base, timeout=0.5) is False
                assert requests == [("GET", "/v1/models", f"Bearer {token}")]
                assert other_requests == []


def test_http_probe_public_endpoint_needs_no_token(monkeypatch):
    monkeypatch.delenv("A11OY_GPU_TOKEN", raising=False)
    with _probe_server(lambda request: (200, {})) as (base, requests):
        assert OP._http_reachable(base, timeout=0.5) is True
        assert requests == [("GET", "/v1/models", None)]


def test_http_probe_missing_models_falls_back_with_same_gpu_auth(monkeypatch):
    token = secrets.token_hex(24)
    monkeypatch.setenv("A11OY_GPU_TOKEN", token)

    def respond(request):
        if request.headers.get("Authorization") != f"Bearer {token}":
            return 401, {}
        return (404 if request.path == "/v1/models" else 200), {}

    with _probe_server(respond) as (base, requests):
        assert OP._http_reachable(base, timeout=0.5) is True
        assert requests == [("GET", "/v1/models", f"Bearer {token}"),
                            ("GET", "/v1", f"Bearer {token}")]


# ---------------------------------------------------------------------------
# (1)+(2) >= 3 REAL jobs against a REACHABLE node, measures joules > 0.
# ---------------------------------------------------------------------------
def test_real_jobs_measure_joules(monkeypatch):
    node = _FakeNode()
    base = node.start()
    try:
        meter_url = f"http://127.0.0.1:{node.port}/meter"
        monkeypatch.setattr(OP, "_JOULE_METER_URL", meter_url)
        with tempfile.TemporaryDirectory() as d:
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                   state_path=os.path.join(d, "ledger.json"),
                                   allow_stub=False)
            # Two sweeps => 4 jobs (generate+embed each) — well over the >=3 mandate.
            op.run_once()
            op.run_once()
            st = op.status()
            assert st["jobs_done"] >= 3, st
            assert st["tokens_total"] > 0, st
            assert st["stub_mode"] is False, st
            # A real NVML host-window delta is not exclusive job attribution.
            assert st["joules_measured_total"] == 0, st
            assert st["measured_jobs"] == 0, st
            assert _window_sum(st) > 0, st
            # status() scrubs raw tailnet hostnames at egress -> public display name.
            assert "Sovereign GPU 1" in st["nodes_computing"], st
            assert st["nodes_degraded"] == [], st
    finally:
        node.stop()


# ---------------------------------------------------------------------------
# (3) start()/stop() clean + idempotent; loop is graceful.
# ---------------------------------------------------------------------------
def test_start_stop_clean(monkeypatch):
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        with tempfile.TemporaryDirectory() as d:
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                   state_path=os.path.join(d, "ledger.json"),
                                   job_interval_s=0.01, allow_stub=False)
            assert op.is_running() is False
            op.start()
            assert op.is_running() is True
            worker = op._thread
            assert worker is not None and worker.is_alive()
            op.start()  # idempotent: second start does not spawn a second thread
            assert op._thread is worker
            # One sweep records two jobs. Wait until a later sweep records the
            # third, and fail at the deadline instead of assuming a fixed sleep.
            deadline = time.monotonic() + 10.0
            st = op.status()
            while st["jobs_done"] < 3 and time.monotonic() < deadline:
                time.sleep(0.02)
                st = op.status()
            assert st["jobs_done"] >= 3, st
            op.stop()
            worker.join(timeout=2.0)
            assert worker.is_alive() is False
            assert op.is_running() is False
            op.stop()  # idempotent stop
            st = op.status()
            assert st["running"] is False
            assert st["jobs_done"] >= 3, st
            assert st["joules_measured_total"] == 0, st
            assert _window_sum(st) > 0, st
    finally:
        node.stop()


# ---------------------------------------------------------------------------
# (4) restart RESUMES cumulative counts from the persisted ledger.
# ---------------------------------------------------------------------------
def test_restart_resumes_state(monkeypatch):
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ledger.json")
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)], state_path=path,
                                   allow_stub=False)
            op.run_once()
            st1 = op.status()
            assert st1["jobs_done"] >= 2
            assert os.path.exists(path), "ledger must be persisted"
            # Fresh daemon, same ledger path => counts resume (not reset to zero).
            op2 = OP.OperatorDaemon(nodes=[_node_cfg(base)], state_path=path,
                                    allow_stub=False)
            st2 = op2.status()
            assert st2["jobs_done"] == st1["jobs_done"], (st1, st2)
            assert st2["joules_measured_total"] == st1["joules_measured_total"]
            assert st2["tokens_total"] == st1["tokens_total"]
            # And it keeps counting up from the resumed baseline.
            op2.run_once()
            assert op2.status()["jobs_done"] > st1["jobs_done"]
    finally:
        node.stop()


# ---------------------------------------------------------------------------
# (5) UNREACHABLE node => DEGRADED, never a fabricated job/joule.
# ---------------------------------------------------------------------------
def test_unreachable_node_degraded_not_faked():
    with tempfile.TemporaryDirectory() as d:
        # 192.0.2.1 is TEST-NET-1 (RFC 5737) — guaranteed unreachable.
        op = OP.OperatorDaemon(
            nodes=[OP.NodeCfg("rtx-betterwithage", "http://192.0.2.1:11434/v1",
                              "llama3.1:8b", "bge-large", "betterwithage")],
            state_path=os.path.join(d, "ledger.json"), allow_stub=False)
        produced = op.run_once()
        assert produced == [], "unreachable node must produce NO job records"
        st = op.status()
        assert "Sovereign GPU 1" in st["nodes_degraded"], st  # public display name
        assert st["jobs_done"] == 0, st
        assert st["joules_measured_total"] == 0.0, st  # never fabricated


# ---------------------------------------------------------------------------
# (5b) STANDBY node (configured but intentionally not started): unreachable reads
#      "standby" (NOT DEGRADED), produces no fabricated job/joule. A standby node
#      that DOES respond still computes normally — only the unreachable label changes.
# ---------------------------------------------------------------------------
def test_standby_node_unreachable_reads_standby_not_degraded():
    with tempfile.TemporaryDirectory() as d:
        # 192.0.2.1 is TEST-NET-1 (RFC 5737) — guaranteed unreachable.
        op = OP.OperatorDaemon(
            nodes=[OP.NodeCfg("chaski", "http://192.0.2.1:11434/v1",
                              "qwen2.5:32b", "mistral", "chaski", standby=True)],
            state_path=os.path.join(d, "ledger.json"), allow_stub=False)
        produced = op.run_once()
        assert produced == [], "standby+unreachable must produce NO job records"
        st = op.status()
        # chaski -> public display name; intentionally not started reads "standby".
        assert "Sovereign GPU 3 (tailnet)" in st["nodes_standby"], st
        assert "Sovereign GPU 3 (tailnet)" not in st["nodes_degraded"], st  # NOT DEGRADED
        assert st["jobs_done"] == 0, st
        assert st["joules_measured_total"] == 0.0, st        # never fabricated


def test_standby_node_reachable_still_computes(monkeypatch):
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        with tempfile.TemporaryDirectory() as d:
            # standby=True but the node IS reachable => must compute normally.
            op = OP.OperatorDaemon(
                nodes=[OP.NodeCfg("chaski", base, "llama3.1:8b", "bge-large",
                                  "betterwithage", standby=True)],
                state_path=os.path.join(d, "ledger.json"), allow_stub=False)
            op.run_once()
            st = op.status()
            pub = "Sovereign GPU 3 (tailnet)"               # chaski -> public name
            assert pub in st["nodes_computing"], st           # reachable => computes
            assert pub not in st["nodes_standby"], st         # not parked when up
            assert pub not in st["nodes_degraded"], st
            assert st["jobs_done"] >= 2, st
            assert st["joules_measured_total"] == 0, st  # no attributed job joules
            assert _window_sum(st) > 0, st               # real bounded GPU window
    finally:
        node.stop()


# ---------------------------------------------------------------------------
# (5c) OMEN eligible energy lung — the always-on home anchor. Mirrors chaski:
#      env-gated (default standby), distinct exporter label so its joules are
#      metered SEPARATELY (never merged), joins ONLY by a real probe.
# ---------------------------------------------------------------------------
def _clear_omen_env():
    for k in list(os.environ):
        if k.startswith("A11OY_OMEN") or k == "A11OY_ENERGY_OMEN_ENABLED":
            os.environ.pop(k, None)


def test_omen_is_third_default_node_standby_by_default():
    _clear_omen_env()
    try:
        names = [n.name for n in OP._default_nodes()]
        assert "omen-betterwithage" in names, names
        omen = [n for n in OP._default_nodes() if n.name == "omen-betterwithage"][0]
        assert omen.standby is True, "OMEN defaults to standby until env-enabled"
        # DISTINCT exporter label keeps OMEN joules separate from the laptop's.
        assert omen.exporter_node == "omen", omen.exporter_node
    finally:
        _clear_omen_env()


def test_omen_default_endpoint_matches_hardened_single_source_of_truth():
    """Regression guard for the divergent-list class: with no OMEN env set, the energy
    loop's OMEN base_url MUST fall back to the HARDENED fabric pool's OMEN endpoint
    (szl_backend_hardening.OMEN_FABRIC_ENDPOINT) — not a bare hostname that won't resolve
    on the box. This keeps the two node lists from silently diverging. Honest: it only
    fixes the ADDRESS the probe targets; a real probe still decides reachable/standby."""
    import szl_backend_hardening as H
    _clear_omen_env()
    try:
        omen = [n for n in OP._default_nodes() if n.name == "omen-betterwithage"][0]
        # _default_nodes normalizes a bare host:port to an OpenAI-compatible /v1 base.
        assert omen.base_url == H.OMEN_FABRIC_ENDPOINT + "/v1", (
            omen.base_url, H.OMEN_FABRIC_ENDPOINT)
        # the hardened pool descriptor and the energy loop must target the SAME host.
        hardened_omen = [n for n in H.DEFAULT_FABRIC_NODES
                         if n["name"] == "omen-betterwithage"][0]
        assert hardened_omen["endpoint"] == H.OMEN_FABRIC_ENDPOINT, hardened_omen["endpoint"]
        assert omen.base_url == hardened_omen["endpoint"] + "/v1", (
            omen.base_url, hardened_omen["endpoint"])
        # posture stays HONEST: the corrected address does not force the lung up.
        assert omen.standby is True, "address fix must not flip OMEN out of standby"
    finally:
        _clear_omen_env()


def test_omen_energy_enabled_flips_live_via_runbook_alias():
    _clear_omen_env()
    try:
        os.environ["A11OY_ENERGY_OMEN_ENABLED"] = "1"
        os.environ["A11OY_OMEN_BASE_URL"] = "http://100.70.130.45:11434"
        omen = [n for n in OP._default_nodes() if n.name == "omen-betterwithage"][0]
        assert omen.standby is False, "A11OY_ENERGY_OMEN_ENABLED=1 must un-standby OMEN"
        # bare host:port normalized to an OpenAI-compatible /v1 base, never doubled.
        assert omen.base_url == "http://100.70.130.45:11434/v1", omen.base_url
    finally:
        _clear_omen_env()


def test_omen_standby_unreachable_reads_standby_not_degraded():
    _clear_omen_env()
    try:
        with tempfile.TemporaryDirectory() as d:
            # 192.0.2.2 is TEST-NET-1 (RFC 5737) — guaranteed unreachable.
            op = OP.OperatorDaemon(
                nodes=[OP.NodeCfg("omen-betterwithage", "http://192.0.2.2:11434/v1",
                                  "llama3.1:8b", "bge-large", "omen", standby=True)],
                state_path=os.path.join(d, "ledger.json"), allow_stub=False)
            produced = op.run_once()
            assert produced == [], "standby+unreachable OMEN must produce NO job records"
            st = op.status()
            pub = "Sovereign GPU 2 (always-on anchor)"      # omen -> public name
            assert pub in st["nodes_standby"], st
            assert pub not in st["nodes_degraded"], st
            assert st["joules_measured_total"] == 0.0, st   # never a fabricated joule
    finally:
        _clear_omen_env()


def test_omen_reachable_joins_computing_with_real_joules(monkeypatch):
    _clear_omen_env()
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        with tempfile.TemporaryDirectory() as d:
            # _FakeNode's meter reports an "omen" engine so the exporter sample matches.
            op = OP.OperatorDaemon(
                nodes=[OP.NodeCfg("omen-betterwithage", base, "llama3.1:8b", "bge-large",
                                  "omen", standby=True)],
                state_path=os.path.join(d, "ledger.json"), allow_stub=False)
            op.run_once()
            st = op.status()
            pub = "Sovereign GPU 2 (always-on anchor)"      # omen -> public name
            assert pub in st["nodes_computing"], st           # joined by REAL probe
            assert pub not in st["nodes_standby"], st
            assert st["jobs_done"] >= 2, st
    finally:
        node.stop()
        _clear_omen_env()


# ---------------------------------------------------------------------------
# (6) no reachable node => STUB fallback; real work, energy SAMPLE, NOT billable.
# ---------------------------------------------------------------------------
def test_stub_mode_real_work_no_billable_joules():
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(
            nodes=[OP.NodeCfg("rtx-betterwithage", "http://192.0.2.1:11434/v1",
                              "llama3.1:8b", "bge-large", "betterwithage")],
            state_path=os.path.join(d, "ledger.json"), stub_work=5000, allow_stub=True)
        produced = op.run_once()
        assert len(produced) >= 2, produced
        st = op.status()
        assert st["stub_mode"] is True, st
        assert st["jobs_done"] >= 2 and st["tokens_total"] > 0, st
        # Stub energy is SAMPLE by construction — NEVER billable.
        assert st["joules_measured_total"] == 0.0, st
        assert st["sample_jobs"] >= 2, st
        for rec in produced:
            assert rec["joules_label"] == OP.LABEL_SAMPLE, rec
            assert rec["joules_measured"] is None, rec
            assert rec["node"] == "local-stub", rec


# ---------------------------------------------------------------------------
# (7) JobRecord interface is stable + self-verifying (the Dev2/3/4 contract).
# ---------------------------------------------------------------------------
def test_jobrecord_interface_contract():
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(nodes=[], state_path=os.path.join(d, "l.json"))
        captured = []
        op.subscribe(lambda r: captured.append(r))
        sampled_at = time.time() - 2.0
        def meter(joules, ts):
            return {"engines": [{"engine": "betterwithage", "gpus": [{
                "gpu_uuid": "GPU-fixture", "counter_epoch": "fixture-segment",
                "sample_ts": ts, "joules_method": "NVML_COUNTER_DELTA",
                "live": True, "joules": joules, "power_w": 210.0,
            }]}]}
        before = OP._exporter_sample_for_node(meter(500.0, sampled_at),
                                               "betterwithage")
        sample = OP._exporter_sample_for_node(meter(515.0, sampled_at + 1.0),
                                               "betterwithage")
        rec = op._commit("betterwithage", "llama3.1:8b", "generate", 7, 0.9,
                         sample, 15.0, exporter_before_sample=before,
                         job_start_ts=sampled_at + 0.25,
                         job_end_ts=sampled_at + 0.75)
        d_rec = rec.to_dict()
        for key in ("node", "model", "kind", "tokens", "wall_s", "joules_measured",
                    "joules_label", "joules_evidence", "ts", "seq"):
            assert key in d_rec, (key, d_rec)
        assert d_rec["joules_label"] == OP.LABEL_SAMPLE
        assert d_rec["joules_measured"] is None
        assert d_rec["joules_reason"] == "ATTRIBUTION_UNVERIFIED"
        assert d_rec["window_joules_measured"] == 15.0
        assert d_rec["joules_scope"] == "BOUNDED_METER_WINDOW"
        assert d_rec["joules_evidence"] == {}
        # The subscribe() callback (Dev2 receipts hook) fired with the same record.
        assert captured and captured[-1]["seq"] == d_rec["seq"]


# ---------------------------------------------------------------------------
# (8) STALE meter sample (>30s) => job energy SAMPLE, not billable.
# ---------------------------------------------------------------------------
def test_stale_sample_not_billable():
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(nodes=[], state_path=os.path.join(d, "l.json"))
        stale_ts = time.time() - (J.FRESHNESS_WINDOW_S + 60.0)
        stale = {"joules_measured_total": 500.0, "exporter_node": "betterwithage",
                 "exporter_last_seen_ts": stale_ts, "power_w_sample": 210.0}
        rec = op._commit("betterwithage", "llama3.1:8b", "generate", 7, 0.9, stale, 15.0)
        assert rec.joules_label == OP.LABEL_SAMPLE, rec
        assert rec.joules_measured is None, rec
        st = op.status()
        assert st["joules_measured_total"] == 0.0, st
        assert st["sample_jobs"] == 1, st


# ---------------------------------------------------------------------------
# (9) endpoints register (dual-namespace) on a FastAPI app.
# ---------------------------------------------------------------------------
def test_register_dual_namespace():
    from fastapi import FastAPI
    app = FastAPI()
    res = OP.register(app, ns="a11oy")
    assert res["ok"] is True
    paths = {r.path for r in app.routes}
    for p in ("/api/a11oy/v1/energy/operator/start",
              "/api/a11oy/v1/energy/operator/stop",
              "/api/a11oy/v1/energy/operator/status",
              "/v1/energy/operator/start",
              "/v1/energy/operator/stop",
              "/v1/energy/operator/status"):
        assert p in paths, (p, sorted(paths))


# ---------------------------------------------------------------------------
# (10) AUTO-START on boot (Doctrine v11 — the redeploy-stall fix). The loop must
#      come up RUNNING when a lung is reachable + autostart is on, stay CLEANLY
#      IDLE (running=false, never faked) when no lung is reachable, and honor the
#      A11OY_ENERGY_AUTOSTART off switch.
# ---------------------------------------------------------------------------
def _swap_singleton(op):
    """Install `op` as the module singleton the module-level autostart/readiness
    helpers drive, returning the previous one so the caller can restore it."""
    prev = OP._OPERATOR
    OP._OPERATOR = op
    return prev


def test_any_lung_reachable_true_when_node_up(monkeypatch):
    node = _FakeNode()
    base = node.start()
    try:
        with tempfile.TemporaryDirectory() as d:
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                   state_path=os.path.join(d, "l.json"), allow_stub=False)
            assert op.any_lung_reachable() is True
    finally:
        node.stop()


def test_any_lung_reachable_false_when_all_unreachable():
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(
            nodes=[OP.NodeCfg("rtx-betterwithage", "http://192.0.2.1:11434/v1",
                              "llama3.1:8b", "bge-large", "betterwithage")],
            state_path=os.path.join(d, "l.json"), allow_stub=False)
        assert op.any_lung_reachable() is False


def test_autostart_starts_loop_when_lung_reachable(monkeypatch):
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
        with tempfile.TemporaryDirectory() as d:
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                   state_path=os.path.join(d, "ledger.json"),
                                   job_interval_s=0.01, allow_stub=False)
            prev = _swap_singleton(op)
            try:
                assert op.is_running() is False
                report = OP.autostart_if_lung_reachable()
                assert report["autostarted"] is True, report
                assert report["reason"] == "lung_reachable", report
                assert op.is_running() is True
                # Idempotent: a second call is a no-op (already running).
                again = OP.autostart_if_lung_reachable()
                assert again["autostarted"] is False and again["running"] is True, again
            finally:
                op.stop()
                _swap_singleton(prev)
    finally:
        node.stop()


def test_autostart_stays_idle_when_no_lung_reachable():
    with tempfile.TemporaryDirectory() as d:
        # All nodes on TEST-NET-1 (RFC 5737) → unreachable → honest idle.
        op = OP.OperatorDaemon(
            nodes=[OP.NodeCfg("rtx-betterwithage", "http://192.0.2.1:11434/v1",
                              "llama3.1:8b", "bge-large", "betterwithage")],
            state_path=os.path.join(d, "ledger.json"), allow_stub=False)
        prev = _swap_singleton(op)
        try:
            os.environ["A11OY_ENERGY_AUTOSTART"] = "1"
            report = OP.autostart_if_lung_reachable()
            assert report["autostarted"] is False, report
            assert report["reason"] == "no_lung_reachable", report
            assert report["running"] is False, report
            assert op.is_running() is False  # never a faked running loop
        finally:
            os.environ.pop("A11OY_ENERGY_AUTOSTART", None)
            _swap_singleton(prev)


def test_autostart_disabled_by_env(monkeypatch):
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "0")
        with tempfile.TemporaryDirectory() as d:
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                   state_path=os.path.join(d, "ledger.json"),
                                   allow_stub=False)
            prev = _swap_singleton(op)
            try:
                report = OP.autostart_if_lung_reachable()
                assert report["autostarted"] is False, report
                assert report["reason"] == "autostart_disabled", report
                assert op.is_running() is False
            finally:
                _swap_singleton(prev)
    finally:
        node.stop()


def test_readiness_503_state_lung_up_loop_stopped(monkeypatch):
    """The EXACT redeploy stall: a lung is reachable but the loop is STOPPED →
    readiness().ready must be False (serve.py maps that to /readyz 503)."""
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        with tempfile.TemporaryDirectory() as d:
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                   state_path=os.path.join(d, "ledger.json"),
                                   job_interval_s=0.01, allow_stub=False)
            prev = _swap_singleton(op)
            try:
                # Lung up, loop stopped → NOT ready.
                r = OP.readiness()
                assert r["lung_reachable"] is True, r
                assert r["operator_running"] is False, r
                assert r["ready"] is False, r
                assert r["reason"] == "operator_stopped_while_lung_reachable", r
                # Start the loop → ready flips to True.
                op.start()
                r2 = OP.readiness()
                assert r2["operator_running"] is True, r2
                assert r2["ready"] is True, r2
            finally:
                op.stop()
                _swap_singleton(prev)
    finally:
        node.stop()


def test_readiness_optional_no_lung_is_service_degraded(monkeypatch):
    """Optional missing capability stays explicit while service may remain ready."""
    monkeypatch.delenv("A11OY_ENERGY_OPERATOR_REQUIRED", raising=False)
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(
            nodes=[OP.NodeCfg("rtx-betterwithage", "http://192.0.2.1:11434/v1",
                              "llama3.1:8b", "bge-large", "betterwithage")],
            state_path=os.path.join(d, "ledger.json"), allow_stub=False)
        prev = _swap_singleton(op)
        try:
            r = OP.readiness()
            assert r["lung_reachable"] is False, r
            assert r["operator_running"] is False, r
            assert r["ready"] is False, r
            assert r["service_ready"] is True, r
            assert r["required"] is False, r
            assert r["state"] == "unavailable", r
            assert r["reason"] == "optional_lung_unreachable", r
        finally:
            _swap_singleton(prev)


def test_readiness_required_no_lung_fails_closed(monkeypatch):
    """Required missing capability makes deployment readiness fail closed."""
    monkeypatch.setenv("A11OY_ENERGY_OPERATOR_REQUIRED", "1")
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(
            nodes=[OP.NodeCfg("rtx-betterwithage", "http://192.0.2.1:11434/v1",
                              "llama3.1:8b", "bge-large", "betterwithage")],
            state_path=os.path.join(d, "ledger.json"), allow_stub=False)
        prev = _swap_singleton(op)
        try:
            r = OP.readiness()
            assert r["lung_reachable"] is False, r
            assert r["operator_running"] is False, r
            assert r["ready"] is False, r
            assert r["service_ready"] is False, r
            assert r["required"] is True, r
            assert r["state"] == "unavailable", r
            assert r["reason"] == "required_lung_unreachable", r
        finally:
            _swap_singleton(prev)


# ---------------------------------------------------------------------------
# (11) USEFUL-WORK: an embed job embeds a REAL un-embedded corpus chunk and WRITES
#      its dense vector into the live RAG index — the index GROWS, the produced
#      record carries useful_work=True + a rag_chunk_id, and the joule label path
#      stays EXACTLY the MEASURED gate (useful work changes WHAT is computed, not
#      HOW joules are measured). Honest: the vector stored is the real embed output.
# ---------------------------------------------------------------------------
def _build_tiny_rag_index(rag, db_path, n=3):
    """Build a minimal REAL RAG index: n lexical org_chunks rows, no dense vectors
    yet (so they are the un-embedded backlog). Marks _BUILD_META built=True so the
    public helpers operate. Returns the chunk_ids inserted."""
    rag.RAG_DB_PATH = db_path
    conn = rag._db()
    try:
        rag._init_schema(conn)
        conn.execute("DELETE FROM org_chunks")
        conn.execute("DELETE FROM org_vectors")
        ids = []
        for i in range(n):
            cid = f"test-chunk-{i}"
            ids.append(cid)
            conn.execute(
                "INSERT INTO org_chunks(chunk_id,node_id,repo,path,kind,corpus,source,"
                "title,body,sha256) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (cid, f"n{i}", "szl-holdings/a11oy", f"docs/d{i}.md", "doc",
                 "szl", "github", f"Doc {i}",
                 f"Sovereign metered compute doctrine paragraph number {i}.", f"sha{i}"))
        conn.commit()
    finally:
        conn.close()
    rag._BUILD_META = {"built": True, "ts": "test", "repos": 1, "chunks": n,
                       "vectors": 0}
    return ids


def test_useful_work_embed_advances_rag_index(monkeypatch):
    import a11oy_org_rag as RAG
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        monkeypatch.setenv("A11OY_ENERGY_USEFUL_WORK", "1")
        monkeypatch.setenv("A11OY_ENERGY_FORCE_POSTURE", "baseline")
        with tempfile.TemporaryDirectory() as d:
            db_path = os.path.join(d, "rag.db")
            prev_db = RAG.RAG_DB_PATH
            prev_meta = RAG._BUILD_META
            try:
                ids = _build_tiny_rag_index(RAG, db_path, n=3)
                # Force a REAL (fake) embedder so useful-work gating is satisfied;
                # the actual embed VECTOR comes from the node's /api/embeddings.
                monkeypatch.setattr(RAG, "_maybe_embedder",
                                    lambda: (lambda t: [0.1, 0.2, 0.3, 0.4]))
                before = RAG.dense_vector_count()
                assert before == 0, before
                assert sorted(c["chunk_id"] for c in
                              RAG.next_unembedded_chunks(limit=9)) == sorted(ids)

                op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                       state_path=os.path.join(d, "ledger.json"),
                                       allow_stub=False)
                op.run_once()
                st = op.status()
                after = RAG.dense_vector_count()
                # The live RAG dense index GREW from a real metered embed job.
                assert after > before, (before, after, st)
                assert st["rag_vectors_written"] >= 1, st
                assert st["corpus_embeds"] >= 1, st
                # A produced embed record is honestly tagged useful_work + chunk_id,
                # and that chunk now has a stored vector.
                useful = [r for r in st["recent_jobs"]
                          if r.get("kind") == "embed" and r.get("useful_work")]
                assert useful, st["recent_jobs"]
                cid = useful[0]["rag_chunk_id"]
                assert cid in ids, useful[0]
                # A fresh NVML delta proves only a bounded host window.
                assert st["joules_measured_total"] == 0, st
                assert st["measured_jobs"] == 0, st
                assert _window_sum(st) > 0, st
                for r in useful:
                    assert r["joules_label"] == OP.LABEL_SAMPLE
            finally:
                RAG.RAG_DB_PATH = prev_db
                RAG._BUILD_META = prev_meta
    finally:
        node.stop()


# ---------------------------------------------------------------------------
# (12) ENERGY HARNESS: work_mode modulates on the harvest/grid posture. Flipping
#      A11OY_ENERGY_FORCE_POSTURE across baseline -> soak -> throttle changes both
#      status().work_mode AND the embed-job rate honestly: soak runs an EXTRA
#      bounded corpus-embed batch (more embed jobs), throttle adds no batch. The
#      should_soak / grid_price_posture signals surface in status.
# ---------------------------------------------------------------------------
def _count_embed_jobs(produced):
    return sum(1 for r in produced if r.get("kind") == "embed")


def test_work_mode_modulation_responds_to_posture(monkeypatch):
    import a11oy_org_rag as RAG
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        monkeypatch.setenv("A11OY_ENERGY_USEFUL_WORK", "1")
        monkeypatch.setenv("A11OY_ENERGY_SOAK_BATCH", "3")
        with tempfile.TemporaryDirectory() as d:
            db_path = os.path.join(d, "rag.db")
            prev_db = RAG.RAG_DB_PATH
            prev_meta = RAG._BUILD_META
            try:
                # Plenty of backlog so a soak has real chunks to drain.
                _build_tiny_rag_index(RAG, db_path, n=24)
                monkeypatch.setattr(RAG, "_maybe_embedder",
                                    lambda: (lambda t: [0.1, 0.2, 0.3, 0.4]))

                def _sweep(posture):
                    monkeypatch.setenv("A11OY_ENERGY_FORCE_POSTURE", posture)
                    op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                           state_path=os.path.join(d, f"l-{posture}.json"),
                                           allow_stub=False)
                    produced = op.run_once()
                    return op.status(), produced

                st_base, p_base = _sweep("baseline")
                st_soak, p_soak = _sweep("soak")
                st_thr, p_thr = _sweep("throttle")

                # status reflects the mode ACTUALLY applied this sweep.
                assert st_base["work_mode"] == "baseline", st_base
                assert st_soak["work_mode"] == "soak", st_soak
                assert st_thr["work_mode"] == "throttle", st_thr
                # honest reason strings name the driver.
                assert "baseline" in st_base["work_mode_reason"], st_base
                assert "soak" in st_soak["work_mode_reason"].lower(), st_soak
                assert "forced" in st_thr["work_mode_reason"], st_thr
                # posture signals surface honestly.
                assert "grid_price_posture" in st_base, st_base
                assert "should_soak" in st_base, st_base
                # SOAK does MORE embed jobs than baseline; THROTTLE adds no extra batch.
                assert _count_embed_jobs(p_soak) > _count_embed_jobs(p_base), \
                    (_count_embed_jobs(p_soak), _count_embed_jobs(p_base))
                assert _count_embed_jobs(p_thr) <= _count_embed_jobs(p_base), \
                    (_count_embed_jobs(p_thr), _count_embed_jobs(p_base))
            finally:
                RAG.RAG_DB_PATH = prev_db
                RAG._BUILD_META = prev_meta
                monkeypatch.delenv("A11OY_ENERGY_FORCE_POSTURE")
    finally:
        node.stop()


# ---------------------------------------------------------------------------
# (13) RAG write-path honesty: embed_and_store_chunk REFUSES a chunk_id that is not
#      already in org_chunks (never fabricates an indexed chunk), and
#      next_unembedded_chunks returns ONLY chunks that still lack a dense vector.
# ---------------------------------------------------------------------------
def test_rag_write_path_refuses_fabricated_chunk(monkeypatch):
    import a11oy_org_rag as RAG
    with tempfile.TemporaryDirectory() as d:
        db_path = os.path.join(d, "rag.db")
        prev_db = RAG.RAG_DB_PATH
        prev_meta = RAG._BUILD_META
        try:
            ids = _build_tiny_rag_index(RAG, db_path, n=3)
            # Refuse a vector for a non-existent chunk (no fabricated indexed chunk).
            res = RAG.embed_and_store_chunk("does-not-exist", [0.1, 0.2, 0.3, 0.4])
            assert res["ok"] is False, res
            assert "honest_error" in res, res
            assert RAG.chunk_count() == 3, RAG.chunk_count()  # no row created
            assert RAG.dense_vector_count() == 0, RAG.dense_vector_count()
            # Store a REAL vector for an existing chunk → backlog shrinks by one.
            ok = RAG.embed_and_store_chunk(ids[0], [0.1, 0.2, 0.3, 0.4])
            assert ok["ok"] is True, ok
            assert RAG.dense_vector_count() == 1, RAG.dense_vector_count()
            remaining = {c["chunk_id"] for c in RAG.next_unembedded_chunks(limit=9)}
            assert ids[0] not in remaining, remaining
            assert set(ids[1:]) == remaining, remaining
        finally:
            RAG.RAG_DB_PATH = prev_db
            RAG._BUILD_META = prev_meta


# ---------------------------------------------------------------------------
# (14) GENTLE LOOP: the harvest posture feed (which may hit live external feeds)
#      must be refreshed at most once per TTL — NEVER on every sweep — so a fast
#      inter-job interval can't turn into a per-sweep network call (the regression
#      that starved jobs_done). A forced posture skips the feed entirely.
# ---------------------------------------------------------------------------
def test_posture_feed_is_ttl_throttled_not_per_sweep(monkeypatch):
    import sys, types
    calls = {"n": 0}
    fake = types.ModuleType("a11oy_harvest_endpoints")

    def handle_posture():
        calls["n"] += 1
        return {"ok": True, "soak_hard": False, "wasted_energy_available": False,
                "readings": []}
    fake.handle_posture = handle_posture
    monkeypatch.setitem(sys.modules, "a11oy_harvest_endpoints", fake)

    def _drain():
        # The feed refresh runs on a background daemon thread (NEVER on the dispatch
        # path), so wait for any in-flight refresh to settle before asserting counts.
        for _ in range(200):
            with op._lock:
                busy = op._harvest_refreshing
            if not busy:
                return
            time.sleep(0.005)

    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(nodes=[], state_path=os.path.join(d, "l.json"))
        # Forced posture: deterministic, MUST NOT touch the feed at all.
        monkeypatch.setenv("A11OY_ENERGY_FORCE_POSTURE", "baseline")
        for _ in range(5):
            op._resolve_posture()
        _drain()
        assert calls["n"] == 0, calls
        # Live posture with the default (long) TTL: many rapid sweeps => ONE feed call.
        monkeypatch.delenv("A11OY_ENERGY_FORCE_POSTURE")
        calls["n"] = 0
        for _ in range(8):
            op._resolve_posture()
            _drain()
        assert calls["n"] == 1, calls
        # TTL=0 proves the knob: the feed refreshes every sweep when asked.
        monkeypatch.setenv("A11OY_ENERGY_POSTURE_TTL_S", "0")
        calls["n"] = 0
        for _ in range(3):
            op._resolve_posture()
            _drain()
        assert calls["n"] == 3, calls


# ---------------------------------------------------------------------------
# (9) GOVERNED COMPUTE — each completed REAL GPU job is additionally run through the
#     EXISTING governed turn (Λ aggregator + locked formulas + Khipu/DSSE receipt sealed
#     into the Lake) as ADDITIVE metadata. Honest: when governance is unavailable the job
#     still completes and is labeled governed=False with NO fabricated Λ score or receipt,
#     and energy measurement is BYTE-IDENTICAL whether governance is on or off.
# ---------------------------------------------------------------------------
def _hexish(s) -> bool:
    return isinstance(s, str) and len(s) >= 32 and all(c in "0123456789abcdef" for c in s.lower())


def test_governed_job_emits_real_lambda_and_receipt(monkeypatch):
    """A completed GPU job carries a REAL Λ score and a REAL sealed Khipu receipt id when
    the governance modules are present — NOT a fabricated stand-in."""
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        monkeypatch.setenv("A11OY_GOVERN_COMPUTE", "1")
        with tempfile.TemporaryDirectory() as d:
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                   state_path=os.path.join(d, "ledger.json"),
                                   allow_stub=False)
            produced = op.run_once()
            assert produced, "expected real job records"
            # Every real job record carries governance metadata (additive field).
            for rec in produced:
                assert "governance" in rec, rec
                g = rec["governance"]
                assert isinstance(g, dict), rec
                assert g["governed"] is True, g           # fully governed
                lam = g["lambda_score"]
                assert isinstance(lam, (int, float)) and 0.0 <= lam <= 1.0, g  # REAL Λ
                assert _hexish(g["receipt_id"]), g        # REAL sealed receipt id (Lake)
                assert g["decision"] in ("allow", "review", "deny"), g
                assert "dsse_signed" in g, g              # honest signed/unsigned disclosure
                # Conjecture-1 label carried (Λ is never a theorem).
                assert "Conjecture 1" in (g.get("doctrine_lambda") or ""), g
            # Observable in status(): the governed-compute block reports real governed jobs.
            st = op.status()
            gc = st["governed_compute"]
            assert gc["enabled"] is True, gc
            assert gc["recent_governed"] >= 1, gc
            assert gc["last"] and gc["last"]["governed"] is True, gc
            # The job records still carry the unchanged energy contract alongside governance.
            assert st["joules_measured_total"] == 0, st
            assert _window_sum(st) > 0, st
    finally:
        node.stop()


def test_governance_unavailable_is_honest_ungoverned(monkeypatch):
    """When the governance modules are unavailable, the job STILL completes and is honestly
    labeled governed=False with NO fabricated Λ score and NO fabricated receipt."""
    import sys as _sys
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        monkeypatch.setenv("A11OY_GOVERN_COMPUTE", "1")
        # Force the governance import to fail (module mocked-unavailable).
        monkeypatch.setitem(_sys.modules, "a11oy_vertical_feeds", None)
        with tempfile.TemporaryDirectory() as d:
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                   state_path=os.path.join(d, "ledger.json"),
                                   allow_stub=False)
            produced = op.run_once()
            assert produced, "job must still complete when governance is unavailable"
            for rec in produced:
                g = rec["governance"]
                assert g["governed"] is False, g          # honestly ungoverned
                assert g["lambda_score"] is None, g       # NO fabricated Λ
                assert g["receipt_id"] is None, g         # NO fabricated receipt
                assert "reason" in g and g["reason"], g    # says WHY it could not be governed
            # Energy stays nonbillable without job-attribution proof.
            st = op.status()
            assert st["jobs_done"] >= 2, st
            assert st["joules_measured_total"] == 0, st
            assert _window_sum(st) > 0, st
            assert st["governed_compute"]["recent_governed"] == 0, st
    finally:
        node.stop()


def test_governance_is_additive_energy_unchanged(monkeypatch):
    """Governance is ADDITIVE: turning it on must NOT change the meter window.
    Two identical sweeps (governance OFF vs ON) against the same deterministic node/meter
    yield byte-identical jobs_done, tokens_total and bounded-window deltas."""
    def _run(govern: str) -> dict:
        node = _FakeNode()
        base = node.start()
        try:
            monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
            monkeypatch.setenv("A11OY_GOVERN_COMPUTE", govern)
            with tempfile.TemporaryDirectory() as d:
                op = OP.OperatorDaemon(nodes=[_node_cfg(base)],
                                       state_path=os.path.join(d, "ledger.json"),
                                       allow_stub=False)
                op.run_once()
                op.run_once()
                return op.status()
        finally:
            node.stop()

    off = _run("0")
    on = _run("1")
    # Energy measurement is identical regardless of governance.
    assert off["jobs_done"] == on["jobs_done"], (off["jobs_done"], on["jobs_done"])
    assert off["tokens_total"] == on["tokens_total"], (off["tokens_total"], on["tokens_total"])
    assert off["joules_measured_total"] == on["joules_measured_total"], (
        off["joules_measured_total"], on["joules_measured_total"])
    assert off["measured_jobs"] == on["measured_jobs"]
    assert _window_sum(off) == _window_sum(on)
    # But only the ON run records governance metadata.
    assert off["governed_compute"]["enabled"] is False, off["governed_compute"]
    assert on["governed_compute"]["enabled"] is True, on["governed_compute"]
    assert on["governed_compute"]["recent_governed"] >= 1, on["governed_compute"]


# ---------------------------------------------------------------------------
# (11) BOUNDED-WINDOW READINESS. A fresh NVML counter window that brackets a real
#      job is counted for this process. It is MEASURED host-window energy, never
#      billable job energy, and it is never persisted or inherited by a restart.
# ---------------------------------------------------------------------------
def _counter_sample(ts: float, joules: float):
    return OP._exporter_sample_for_node({"engines": [{"engine": "betterwithage", "gpus": [{
        "gpu_uuid": "GPU-fixture", "counter_epoch": "fixture-segment", "sample_ts": ts,
        "joules_method": "NVML_COUNTER_DELTA", "live": True, "joules": joules}]}]},
        "betterwithage")


def test_verified_windows_are_counted_without_billing(monkeypatch):
    node = _FakeNode()
    base = node.start()
    try:
        monkeypatch.setattr(OP, "_JOULE_METER_URL", f"http://127.0.0.1:{node.port}/meter")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ledger.json")
            op = OP.OperatorDaemon(nodes=[_node_cfg(base)], state_path=path,
                                   allow_stub=False)
            before = op.status()
            assert before["window_measured_jobs"] == 0, before
            assert before["window_joules_label"] == "UNAVAILABLE", before
            assert before["window_joules_reason"] == "NO_VERIFIED_NVML_COUNTER_WINDOW", before
            assert before["last_window_measured_at"] is None, before
            op.run_once()
            st = op.status()
            assert st["window_measured_jobs"] >= 1, st
            assert st["window_joules_label"] == "MEASURED", st
            assert st["window_joules_reason"] is None, st
            assert st["window_joules_scope"] == "BOUNDED_METER_WINDOW", st
            assert abs(st["window_joules_measured_total"] - _window_sum(st)) < 1e-6, st
            assert st["last_window_measured_at"], st
            # A host window is not exclusive job attribution: billing stays closed.
            assert st["measured_jobs"] == 0 and st["joules_measured_total"] == 0, st
            assert st["joules_measured_label"] == "UNAVAILABLE", st
            assert st["joules_measured_reason"] == "NO_VERIFIED_EXCLUSIVE_JOB_ATTRIBUTION", st
            with open(path, encoding="utf-8") as fh:
                persisted = json.load(fh)
            assert not any(key.startswith("window_") for key in persisted), persisted
            restarted = OP.OperatorDaemon(nodes=[_node_cfg(base)], state_path=path,
                                          allow_stub=False)
            assert restarted.status()["window_measured_jobs"] == 0
    finally:
        node.stop()


def test_job_without_a_verified_window_is_not_counted():
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(nodes=[], state_path=os.path.join(d, "l.json"))
        rec = op._commit("rtx-betterwithage", "llama3.1:8b", "generate", 5, 0.5,
                         None, None)
        assert rec.window_joules_measured is None, rec
        st = op.status()
        assert st["jobs_done"] == 1, st
        assert st["window_measured_jobs"] == 0, st
        assert st["window_joules_measured_total"] == 0.0, st
        assert st["window_joules_label"] == "UNAVAILABLE", st
        assert st["joules_measured_reason"] == "NO_VERIFIED_NVML_COUNTER_WINDOW", st


def test_one_bracketed_job_counts_one_window():
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(nodes=[], state_path=os.path.join(d, "l.json"))
        t = time.time() - 2
        rec = op._commit("rtx-betterwithage", "llama3.1:8b", "generate", 42, 0.5,
                         _counter_sample(t + 1, 112.5), 12.5,
                         exporter_before_sample=_counter_sample(t, 100.0),
                         job_start_ts=t + 0.25, job_end_ts=t + 0.75)
        assert rec.window_joules_measured == 12.5 and rec.joules_measured is None, rec
        st = op.status()
        assert st["window_measured_jobs"] == 1, st
        assert st["window_joules_measured_total"] == 12.5, st
        assert st["measured_jobs"] == 0 and st["joules_measured_total"] == 0.0, st


# ---------------------------------------------------------------------------
# (12) LUNG PROBE DIAGNOSTICS. The latest liveness outcome per configured node is
#      reported as a bounded reason code under the public node name. No URL, host,
#      port, or credential reaches status() or readiness().
# ---------------------------------------------------------------------------
def test_energy_anchor_is_separate_from_gateway(monkeypatch):
    from szl_model_access import ModelAccessConfigurationError

    anchor = "https://anchor.example.org"
    gateway = "https://gateway.example.org"
    monkeypatch.setenv("A11OY_OMEN_BASE_URL", anchor + "/v1/")
    for role, host in (("MODEL", gateway), ("OMEN", anchor)):
        prefix = "A11OY_" + role + "_CF_ACCESS_"
        monkeypatch.setenv(prefix + "ORIGIN", host)
        monkeypatch.setenv(prefix + "CLIENT_ID", role + "-id")
        monkeypatch.setenv(prefix + "CLIENT_SECRET", role + "-secret")

    base = {"Authorization": "Bearer example"}
    for path in ("/v1", "/v1/chat/completions", "/api/embeddings"):
        for host, role in ((gateway, "MODEL"), (anchor, "OMEN")):
            assert OP._with_model_access_headers(base, host + path) == {
                **base, "CF-Access-Client-Id": role + "-id",
                "CF-Access-Client-Secret": role + "-secret",
            }
    for url in (anchor + ".invalid/v1", anchor + "/other", anchor + "/v1?x=1",
                "http://anchor.example.org/v1", "https://anchor.example.org:8443/v1"):
        assert OP._with_model_access_headers(base, url) == base
    assert base == {"Authorization": "Bearer example"}

    for field, value in (("ORIGIN", gateway), ("ORIGIN", anchor + "/v1"),
                         ("ORIGIN", "http://anchor.example.org"), ("CLIENT_ID", ""),
                         ("CLIENT_SECRET", "MODEL-secret"), ("CLIENT_ID", "MODEL-id"),
                         ("CLIENT_SECRET", "bad\nheader")):
        with mock.patch.dict(os.environ, {"A11OY_OMEN_CF_ACCESS_" + field: value}):
            with mock.patch("urllib.request.build_opener") as transport:
                assert OP._http_reachable(anchor + "/v1") is False
                transport.assert_not_called()
            assert OP._with_model_access_headers(base, gateway + "/v1")["CF-Access-Client-Id"] == "MODEL-id"
    monkeypatch.setenv("A11OY_MODEL_CF_ACCESS_ORIGIN", anchor)
    try:
        OP._with_model_access_headers(base, anchor + "/v1")
    except ModelAccessConfigurationError as exc:
        assert str(exc) == "ENERGY_ACCESS_ORIGIN_COLLISION"
    else:
        raise AssertionError("two credential sets for the same origin")


def test_missing_anchor_base_blocks_only_anchor_requests(monkeypatch):
    from szl_model_access import ModelAccessConfigurationError

    gateway = "https://gateway.example.org"
    anchor = "https://anchor.example.org"
    private = "http://192.0.2.23:11434"
    fallback = "http://192.0.2.24:11434"
    monkeypatch.setattr(OP, "_OMEN_HARDENED_ENDPOINT", fallback)
    settings = {"A11OY_MODEL_CF_ACCESS_ORIGIN": gateway,
                "A11OY_MODEL_CF_ACCESS_CLIENT_ID": "primary-id",
                "A11OY_MODEL_CF_ACCESS_CLIENT_SECRET": "primary-secret"}
    for partial in ({"CLIENT_ID": "secondary-id"}, {"ORIGIN": anchor},
                    {"ORIGIN": anchor, "CLIENT_ID": "secondary-id",
                     "CLIENT_SECRET": "secondary-secret"}):
        env = {**settings, **{"A11OY_OMEN_CF_ACCESS_" + k: v for k, v in partial.items()}}
        with mock.patch.dict(os.environ, env, clear=True):
            for path in ("/v1", "/v1/chat/completions", "/api/embeddings"):
                primary = OP._with_model_access_headers({}, gateway + path)
                assert primary["CF-Access-Client-Id"] == "primary-id"
                for host in (private, anchor + ".invalid"):
                    assert OP._with_model_access_headers({}, host + path) == {}
                for host in ([fallback, anchor, anchor + ":443"] if "ORIGIN" in partial else [fallback]):
                    try:
                        OP._with_model_access_headers({}, host + path)
                    except ModelAccessConfigurationError as exc:
                        assert str(exc) == "ENERGY_ACCESS_BASE_REQUIRED"
                    else:
                        raise AssertionError("missing base permitted an anchor request")
            with mock.patch("urllib.request.build_opener") as transport:
                assert OP._http_reachable(fallback + "/v1") is False
                transport.assert_not_called()


def test_empty_sweeps_sleep_reset_and_persist_once(monkeypatch, tmp_path):
    op = OP.OperatorDaemon(nodes=[_node_cfg("https://unused.invalid/v1")],
                           state_path=str(tmp_path / "state.json"),
                           job_interval_s=0.5, allow_stub=False)
    waits = []
    saves = []
    def wait(seconds):
        waits.append(seconds)
        if len(waits) >= 9:
            op._stop.set()
    monkeypatch.setattr(op._stop, "wait", wait)
    monkeypatch.setattr(op, "_persist", lambda: saves.append(True))
    monkeypatch.setattr(op, "_get_rag", lambda: None)
    monkeypatch.setattr(op, "_resolve_posture", lambda: (OP.WORK_MODE_BASELINE, "test"))
    monkeypatch.setattr(OP, "_fetch_joule_meter", lambda: None)
    monkeypatch.setattr(OP, "_http_reachable", lambda url: len(waits) == 7)
    monkeypatch.setattr(op, "_run_real_job", lambda node, kind: {"kind": kind})
    op._run()
    assert waits == [1, 2, 4, 8, 16, 30, 30, 0.5, 1]
    assert len(saves) == len(waits) + 1  # one per sweep, plus shutdown


def test_private_preflight_preserves_worker_save(monkeypatch, tmp_path):
    op = OP.OperatorDaemon(nodes=[_node_cfg("https://unused.invalid/v1")],
                           state_path=str(tmp_path / "state.json"), allow_stub=False)
    op._blackwell_only = True
    op._blackwell = None
    saves = []
    waits = []
    def wait(delay):
        waits.append(delay)
        op._stop.set()
    monkeypatch.setattr(op._stop, "wait", wait)
    monkeypatch.setattr(op, "_persist", lambda: saves.append(True))
    op._run()
    assert waits == [1]
    assert saves == [True, True]  # failed preflight and shutdown
    assert op.status()["jobs_done"] == 0


def test_outage_never_reduces_grid_throttle(monkeypatch, tmp_path):
    op = OP.OperatorDaemon(nodes=[_node_cfg("https://unused.invalid/v1")],
                           state_path=str(tmp_path / "state.json"),
                           job_interval_s=15, allow_stub=False)
    op._work_mode = OP.WORK_MODE_THROTTLE
    waits = []
    def wait(seconds):
        waits.append(seconds)
        op._stop.set()
    monkeypatch.setattr(op._stop, "wait", wait)
    monkeypatch.setattr(op, "run_once", lambda: [])
    monkeypatch.setattr(OP, "_throttle_sleep_mult", lambda: 3)
    op._run()
    assert waits == [45]


def test_dispatch_status_strict_and_redacted(monkeypatch, tmp_path):
    import httpx
    node = _node_cfg("https://unused.invalid/v1")
    op = OP.OperatorDaemon(nodes=[node], state_path=str(tmp_path / "state.json"),
                           allow_stub=False)
    req = httpx.Request("POST", "https://private.invalid/prompt")
    monkeypatch.setattr(OP, "_fetch_joule_meter", lambda: None)
    for status in (300, 400, 405, 422, 429, 503, 599):
        response = httpx.Response(status, request=req, text="sensitive body")
        err = httpx.HTTPStatusError("private detail", request=req, response=response)
        with mock.patch.object(OP, "_ollama_generate", side_effect=err):
            assert op._run_real_job(node, "generate") is None
        state = op.status()
        rows = state["dispatch_failures"]
        assert len(rows) == 1 and rows[0]["http_status"] == status
        assert "private" not in json.dumps(rows) and "sensitive" not in json.dumps(rows)
        assert state["window_measured_jobs"] == state["jobs_done"] == 0
    with mock.patch.object(OP, "_ollama_generate", side_effect=TimeoutError("private")):
        assert op._run_real_job(node, "generate") is None
    assert "http_status" not in op.status()["dispatch_failures"][0]
    for invalid in (200, 600, "422", True, None):
        exc = httpx.HTTPStatusError("private", request=req, response=mock.Mock(status_code=invalid))
        assert OP._dispatch_http_status(exc) == {}


def test_metered_catalog_does_not_authorize_energy_io(monkeypatch):
    from szl_model_access import ModelAccessConfigurationError
    monkeypatch.setenv("A11OY_GPU_TOKEN", "fixture-only")
    with mock.patch("urllib.request.build_opener") as opener, mock.patch("httpx.Client") as client:
        for base in ("https://inference.a-11-oy.com/v1",
                     "https://INFERENCE.A-11-OY.COM.:443/v1/",
                     "https://inference.a-11-oy.com:8443/v1"):
            prior = [frozenset({"previous-sweep"})]
            assert not OP._http_reachable(base, catalog=prior)
            assert prior == []
            assert not OP._http_reachable(base)
            assert OP._probe_outcome(base)["reason"] == "metered_endpoint_excluded"
            for send in (OP._ollama_generate, OP._ollama_embed):
                try:
                    send(base, "fixture", "test")
                except ModelAccessConfigurationError as exc:
                    assert "fixture" not in str(exc)
                else:
                    raise AssertionError("metered energy dispatch allowed")
        opener.assert_not_called()
        client.assert_not_called()


def test_metered_guard_scoped_to_managed_host():
    for other in ("https://inference.a-11-oy.com.example.invalid/v1",
                  "https://example.invalid/inference.a-11-oy.com",
                  "http://127.0.0.1:11434/v1"):
        assert not OP._metered_inference_origin(other)


def test_energy_dispatch_codes_are_bounded():
    import httpx

    request = httpx.Request("POST", "https://secret.invalid/private")
    for status, reason in ((401, "auth_refused"), (403, "auth_refused"),
                           (300, "redirect_refused"), (399, "redirect_refused"),
                           (404, "route_or_model_not_found"), (429, "rate_limited"),
                           (500, "upstream_error"), (599, "upstream_error"),
                           (422, "http_error")):
        response = httpx.Response(status, request=request, text="private provider body")
        exc = httpx.HTTPStatusError("private detail", request=request, response=response)
        assert OP._dispatch_failure_reason(exc) == reason
    for exc, reason in ((httpx.TimeoutException("private"), "timeout"),
                        (httpx.ConnectError("private"), "network_error"),
                        (ValueError("private"), "invalid_response"),
                        (RuntimeError("private"), "dispatch_error")):
        assert OP._dispatch_failure_reason(exc) == reason


def test_energy_dispatch_failure_is_per_kind_and_never_a_job(monkeypatch):
    node = _node_cfg("https://private.invalid/v1")
    monkeypatch.setattr(OP, "_fetch_joule_meter", lambda: None)
    monkeypatch.setattr(OP, "_govern_turn", lambda *args: None)
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(nodes=[node], state_path=os.path.join(d, "state.json"),
                               allow_stub=False)
        monkeypatch.setattr(op, "_pick_corpus_embed_job", lambda: ("input", None))
        with mock.patch.object(OP, "_ollama_generate", side_effect=TimeoutError("private")), \
                mock.patch.object(OP, "_ollama_embed", side_effect=ValueError("private")):
            for kind in ("generate", "embed", "generate"):
                assert op._run_real_job(node, kind) is None
        status = op.status()
        assert status["jobs_done"] == status["window_measured_jobs"] == 0
        assert not status["recent_jobs"]
        rows = status["dispatch_failures"]
        assert [(r["kind"], r["reason"]) for r in rows] == [
            ("embed", "invalid_response"), ("generate", "timeout")]
        assert all(r["node"] == "Sovereign GPU 1" and r["observed_at"] for r in rows)
        assert "private" not in json.dumps(rows)
        rows.clear()
        assert len(op.status()["dispatch_failures"]) == 2
        with mock.patch.object(OP, "_ollama_generate", return_value=(1, "ok")):
            assert op._run_real_job(node, "generate") is not None
        status = op.status()
        assert [r["kind"] for r in status["dispatch_failures"]] == ["embed"]
        assert status["jobs_done"] == 1
        assert status["window_measured_jobs"] == 0
        assert not status["window_fresh"]


def test_shared_gateway_checks_exact_models_per_sweep_before_jobs_and_soak(monkeypatch, tmp_path):
    origin = "https://gateway.invalid/v1"
    monkeypatch.setenv("A11OY_MODEL_BASE_URL", origin)
    monkeypatch.setenv("A11OY_BTW_GEN_MODEL", "chat-fixture")
    monkeypatch.setenv("A11OY_BTW_EMBED_MODEL", "embed-fixture")
    node, *others = OP._default_nodes()
    assert node.require_catalog and not any(n.require_catalog for n in others)
    _exercise_catalog_node(monkeypatch, tmp_path, node)


def test_protected_anchor_checks_exact_models_before_jobs_and_soak(monkeypatch, tmp_path):
    monkeypatch.delenv("A11OY_MODEL_BASE_URL", raising=False)
    monkeypatch.setenv("A11OY_OMEN_BASE_URL", "https://anchor.invalid/v1")
    monkeypatch.setenv("A11OY_OMEN_CF_ACCESS_ORIGIN", "https://anchor.invalid")
    monkeypatch.setenv("A11OY_OMEN_GEN_MODEL", "chat-fixture")
    monkeypatch.setenv("A11OY_OMEN_EMBED_MODEL", "embed-fixture")
    *others, node = OP._default_nodes()
    assert node.require_catalog and not any(n.require_catalog for n in others)
    _exercise_catalog_node(monkeypatch, tmp_path, node)


def _exercise_catalog_node(monkeypatch, tmp_path, node):
    from email.message import Message

    origin = node.base_url
    public = OP._public_node(node.name)
    monkeypatch.setattr(OP, "_with_model_access_headers", lambda headers, url: headers)
    monkeypatch.setattr(OP, "_fetch_joule_meter", lambda: None)
    monkeypatch.setattr(OP, "_soak_batch_size", lambda: 3)
    op = OP.OperatorDaemon(nodes=[node], state_path=str(tmp_path / "state.json"), allow_stub=True)
    monkeypatch.setattr(op, "_resolve_posture", lambda: (OP.WORK_MODE_SOAK, "fixture"))
    monkeypatch.setattr(op, "_get_rag", lambda: None)
    monkeypatch.setattr(op, "_update_grid_price", lambda meter: None)
    jobs = []
    batches = []
    monkeypatch.setattr(op, "_run_real_job", lambda n, kind: jobs.append(kind))
    monkeypatch.setattr(op, "_run_corpus_embed_batch",
                        lambda n, count: batches.append(count) or [])
    reads = []

    def catalog(request, **kwargs):
        reads.append((request.get_method(), request.full_url))
        response = io.BytesIO(raw)
        response.status = 200
        response.getcode = lambda: 200
        response.length = 0
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        return response

    op._dispatch_failures[(node.name, "embed")] = {
        "reason": "route_or_model_not_found", "observed_at": "earlier"}
    with mock.patch("urllib.request.build_opener") as opener:
        opener.return_value.open.side_effect = catalog
        for ids, expected, extra in [
            (["other", "chat-fixture:latest"], [], []),
            (["chat-fixture"], ["generate"], []),
            (["embed-fixture"], ["embed"], [3]),
            (["chat-fixture", "embed-fixture"], ["generate", "embed"], [3]),
            ([], [], []),
        ]:
            jobs.clear()
            batches.clear()
            reads.clear()
            raw = json.dumps({"data": [{"id": name} for name in ids]}).encode()
            assert op.any_lung_reachable() is True
            readback = op.status()["lung_probe"][public]
            assert readback["configured_generate_advertised"] == ("generate" in expected)
            assert readback["configured_embed_advertised"] == ("embed" in expected)
            assert jobs == [] and batches == [] and "fixture" not in json.dumps(readback)
            other = OP.NodeCfg(node.name, node.base_url, "another-selection", node.embed_model,
                               node.exporter_node, require_catalog=True)
            shared_url = OP._lung_probe_rows([other])[public]
            assert shared_url["reachable"] and "configured_generate_advertised" not in shared_url
            assert "configured_embed_advertised" not in shared_url and "fixture" not in json.dumps(shared_url)
            assert reads == [("GET", origin + "/models")]
            reads.clear()
            assert op.run_once() == []
            assert reads == [("GET", origin + "/models")]
            assert jobs == expected and batches == extra
            status = op.status()
            blocks = status["catalog_blocks"]
            assert {r["kind"] for r in blocks} == {"generate", "embed"} - set(expected)
            assert all(r["reason"] == "model_not_advertised" for r in blocks)
            assert "fixture" not in json.dumps(blocks) and "gateway" not in json.dumps(blocks)
            assert status["dispatch_failures"][0]["observed_at"] == "earlier"
            assert status["jobs_done"] == status["window_measured_jobs"] == 0
            if blocks:
                assert status["node_status"][public] == "DEGRADED"
        raw = b'{"data":[{"id":"chat-fixture"}],"data":[]}'
        jobs.clear()
        assert op.run_once() == [] and jobs == []
        assert {r["reason"] for r in op.status()["catalog_blocks"]} == {"catalog_unavailable"}
        readback = op.status()["lung_probe"][public]
        assert readback["reachable"] is True
        assert "configured_generate_advertised" not in readback
        assert "configured_embed_advertised" not in readback


def test_shared_gateway_rejects_invalid_catalog_and_never_uses_root(monkeypatch):
    from email.message import Message

    for raw, status, media, remainder in [
        (b'{"data":[]}', 206, "application/json", 0),
        (b'{"data":[]}', 200, "text/html", 0),
        (b'{"data":[]}', 200, "application/json", 1),
        (b'{"data":[]}' + b" " * 65536, 200, "application/json", 0),
        (b'{"data":[{"id":" x"}]}', 200, "application/json", 0),
        (b'{"data":[{"id":"x"},{"id":"x"}]}', 200, "application/json", 0),
        (b'{"data":[{"id":true}]}', 200, "application/json", 0),
        (b'{"data":[],"error":{}}', 200, "application/json", 0),
        (b'{"data":[],"x":NaN}', 200, "application/json", 0),
    ]:
        response = io.BytesIO(raw)
        response.status, response.length = status, remainder
        response.headers = Message()
        response.headers["Content-Type"] = media
        try:
            OP._read_dispatch_catalog(response)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid model inventory accepted")

    monkeypatch.delenv("A11OY_GPU_TOKEN", raising=False)
    with _probe_server(lambda req: (404 if req.path.endswith("/models") else 200, {})) as (base, calls):
        old = [frozenset({"chat-fixture"})]
        assert OP._http_reachable(base, timeout=0.5, catalog=old) is False
        assert old == []
        assert calls == [("GET", "/v1/models", None)]


def test_probe_failure_reasons_are_bounded_codes():
    import socket
    import ssl
    import urllib.error

    reason = OP._probe_failure_reason
    assert reason(urllib.error.URLError(socket.gaierror(-2, "unknown"))) == "dns_failure"
    assert reason(socket.gaierror(-2, "unknown")) == "dns_failure"
    assert reason(urllib.error.URLError(ConnectionRefusedError(111, "refused"))) == "connection_refused"
    assert reason(ConnectionRefusedError(111, "refused")) == "connection_refused"
    assert reason(urllib.error.URLError(socket.timeout("timed out"))) == "timeout"
    assert reason(TimeoutError("timed out")) == "timeout"
    assert reason(urllib.error.URLError(ssl.SSLError("certificate"))) == "tls_error"
    assert reason(OSError("unreachable")) == "network_error"
    assert reason(ValueError("malformed")) == "probe_error"


def test_probe_outcome_is_reported_under_the_public_name_only(monkeypatch):
    # Loopback ports can be reused by earlier tests. This test owns a fresh
    # probe history; keep the production cache and all assertions unchanged.
    monkeypatch.setattr(OP, "_PROBE_OUTCOMES", {})
    monkeypatch.delenv("A11OY_GPU_TOKEN", raising=False)
    answer = 401

    def respond(request):
        return answer, ({"Location": "/elsewhere"} if 300 <= answer < 400 else {})

    with _probe_server(respond) as (base, _requests):
        with tempfile.TemporaryDirectory() as d:
            op = OP.OperatorDaemon(
                nodes=[OP.NodeCfg("omen-betterwithage", base, "llama3.1:8b",
                                  "bge-large", "omen", standby=True)],
                state_path=os.path.join(d, "l.json"), allow_stub=False)
            public = "Sovereign GPU 2 (always-on anchor)"
            assert op.status()["lung_probe"] == {
                public: {"reachable": None, "reason": "not_probed", "observed_at": None}}
            prev = _swap_singleton(op)
            try:
                for answer, expected, reachable in ((401, "auth_refused", False),
                                                    (302, "redirect_refused", False),
                                                    (500, "http_error", False),
                                                    (200, "ok", True)):
                    assert op.any_lung_reachable() is reachable
                    rows = op.status()["lung_probe"]
                    assert set(rows) == {public}, rows
                    assert rows[public]["reachable"] is reachable, rows
                    assert rows[public]["reason"] == expected, rows
                    assert rows[public]["observed_at"], rows
                    probed = OP.readiness()
                    assert probed["lung_probe"][public]["reason"] == expected, probed
                    blob = json.dumps({"status": op.status(), "readiness": probed})
                    assert "127.0.0.1" not in blob and base not in blob, blob
            finally:
                _swap_singleton(prev)


# ---------------------------------------------------------------------------
# (13) AUTOSTART RETRY. After boot, a lung-gated start is retried on a bounded
#      interval. It never fabricates a running loop, honors the global off switch,
#      and never overrides an operator's explicit stop.
# ---------------------------------------------------------------------------
def _idle_operator(d: str) -> "OP.OperatorDaemon":
    op = OP.OperatorDaemon(nodes=[_node_cfg("http://192.0.2.1:11434/v1")],
                           state_path=os.path.join(d, "l.json"),
                           job_interval_s=60, allow_stub=False)
    op.run_once = lambda: []  # the worker must not dispatch work in these tests
    return op


def test_autostart_retry_starts_only_after_a_lung_answers(monkeypatch):
    answers = []
    monkeypatch.setattr(OP, "_http_reachable",
                        lambda *a, **k: answers.pop(0) if answers else False)
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        try:
            first = OP.autostart_retry_once(op)
            assert first == {"attempted": True, "started": False,
                             "reason": "no_lung_reachable", "running": False}, first
            assert op.is_running() is False
            answers.append(True)
            second = OP.autostart_retry_once(op)
            assert second["attempted"] is True and second["started"] is True, second
            assert op.is_running() is True
            third = OP.autostart_retry_once(op)
            assert third == {"attempted": False, "started": False,
                             "reason": "already_running", "running": True}, third
        finally:
            op.stop()


def test_autostart_retry_never_overrides_an_operator_stop(monkeypatch):
    monkeypatch.setattr(OP, "_http_reachable", lambda *a, **k: True)
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        try:
            stopped = op.operator_stop()
            assert stopped["operator_hold"] is True, stopped
            held = OP.autostart_retry_once(op)
            assert held == {"attempted": False, "started": False,
                            "reason": "operator_stop_requested", "running": False}, held
            assert op.is_running() is False
            started = op.operator_start()
            assert started["started"] is True, started
            assert started["operator_hold"] is False, started
        finally:
            op.stop()


def test_autostart_retry_cannot_start_after_a_racing_operator_stop(monkeypatch):
    monkeypatch.setattr(OP, "_http_reachable", lambda *a, **k: True)
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        op.operator_stop()
        # The retry read the hold just before an operator's stop landed.
        monkeypatch.setattr(op, "operator_hold_active", lambda: False)
        result = OP.autostart_retry_once(op)
        assert result == {"attempted": True, "started": False,
                          "reason": "operator_stop_requested", "running": False}, result
        assert op.is_running() is False


def test_operator_stop_during_the_retry_probe_wins(monkeypatch):
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)

        def stop_while_probing(*_args, **_kwargs):
            op.operator_stop()
            return True

        monkeypatch.setattr(OP, "_http_reachable", stop_while_probing)
        result = OP.autostart_retry_once(op)
        assert result["started"] is False, result
        assert op.is_running() is False
        assert op.operator_hold_active() is True


def test_operator_stop_landing_during_an_operator_start_wins_and_holds(monkeypatch):
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    entered = threading.Event()
    release = threading.Event()

    def blocked_probe(*_args, **_kwargs):
        entered.set()
        release.wait(5)
        return True

    monkeypatch.setattr(OP, "_http_reachable", blocked_probe)
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        results = {}
        worker = threading.Thread(
            target=lambda: results.setdefault("start", op.operator_start()))
        worker.start()
        try:
            assert entered.wait(5)
            stopped = op.operator_stop()
        finally:
            release.set()
            worker.join(5)
        assert results["start"]["started"] is False, results
        assert results["start"]["reason"] == "start_cancelled_by_stop", results
        assert stopped["operator_hold"] is True, stopped
        assert op.is_running() is False and op.operator_hold_active() is True
        assert OP.autostart_retry_once(op)["reason"] == "operator_stop_requested"


def test_window_label_requires_a_recent_window(monkeypatch):
    monkeypatch.setenv("A11OY_ENERGY_WINDOW_MAX_AGE_S", "120")
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(nodes=[], state_path=os.path.join(d, "l.json"))
        t = time.time() - 2
        op._commit("rtx-betterwithage", "llama3.1:8b", "generate", 42, 0.5,
                   _counter_sample(t + 1, 112.5), 12.5,
                   exporter_before_sample=_counter_sample(t, 100.0),
                   job_start_ts=t + 0.25, job_end_ts=t + 0.75)
        fresh = op.status()
        assert fresh["window_fresh"] is True, fresh
        assert fresh["window_max_age_s"] == 120.0, fresh
        assert 0 <= fresh["window_age_s"] <= 120, fresh
        assert fresh["window_joules_label"] == "MEASURED", fresh
        op._last_window_measured_ts -= 1000  # the meter went quiet long ago
        stale = op.status()
        assert stale["window_fresh"] is False, stale
        assert stale["window_joules_label"] == "UNAVAILABLE", stale
        assert stale["window_joules_reason"] == "NO_RECENT_VERIFIED_NVML_COUNTER_WINDOW", stale
        assert stale["window_measured_jobs"] == 1, stale
        assert stale["joules_measured_reason"] == "NO_VERIFIED_EXCLUSIVE_JOB_ATTRIBUTION", stale


def test_window_max_age_configuration(monkeypatch):
    for raw, expected in (("", 900.0), ("abc", 900.0), ("nan", 900.0), ("inf", 900.0),
                          ("-5", 900.0), ("0", 900.0), ("30", 60.0), ("600", 600.0),
                          ("999999", 86400.0)):
        monkeypatch.setenv("A11OY_ENERGY_WINDOW_MAX_AGE_S", raw)
        assert OP.window_max_age_s() == expected, (raw, expected)


def test_external_jobs_are_marked_apart_from_operator_jobs():
    with tempfile.TemporaryDirectory() as d:
        op = OP.OperatorDaemon(nodes=[], state_path=os.path.join(d, "l.json"))
        external = op.submit_external_job("local-governed-kernel", "python", "code_cell",
                                          0, 0.1)
        own = op._commit("rtx-betterwithage", "llama3.1:8b", "generate", 5, 0.5,
                         None, None)
        assert external.to_dict()["origin"] == "external"
        assert own.to_dict()["origin"] == "operator"


def test_operator_start_clears_the_hold_even_without_a_lung(monkeypatch):
    monkeypatch.setattr(OP, "_http_reachable", lambda *a, **k: False)
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        op.operator_stop()
        refused = op.operator_start()
        assert refused["started"] is False, refused
        assert refused["reason"] == "no_lung_reachable", refused
        assert refused["operator_hold"] is False, refused


def test_autostart_retry_honors_the_global_off_switch(monkeypatch):
    monkeypatch.setattr(OP, "_http_reachable", lambda *a, **k: True)
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "0")
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        assert OP.autostart_retry_once(op) == {
            "attempted": False, "started": False,
            "reason": "autostart_disabled", "running": False}
        assert op.is_running() is False


def test_operator_routes_set_and_clear_the_stop_hold(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(OP, "_http_reachable", lambda *a, **k: True)
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        prev = _swap_singleton(op)
        try:
            app = FastAPI()
            OP.register(app, ns="a11oy")
            client = TestClient(app)
            stopped = client.post("/api/a11oy/v1/energy/operator/stop")
            assert stopped.status_code == 200, stopped.text
            assert stopped.json()["operator_hold"] is True, stopped.json()
            assert OP.autostart_retry_once(op)["reason"] == "operator_stop_requested"
            started = client.post("/v1/energy/operator/start")
            assert started.status_code == 200, started.text
            assert started.json()["started"] is True, started.json()
            assert started.json()["operator_hold"] is False, started.json()
        finally:
            op.stop()
            _swap_singleton(prev)


def test_autostart_retry_interval_configuration(monkeypatch):
    for raw, expected in (("", 300.0), ("not-a-number", 300.0), ("nan", 300.0),
                          ("inf", 300.0), ("120", 120.0), ("5", 60.0),
                          ("999999", 3600.0), ("0", None), ("off", None),
                          ("-30", None)):
        monkeypatch.setenv("A11OY_ENERGY_AUTOSTART_RETRY_S", raw)
        assert OP.autostart_retry_interval_s() == expected, (raw, expected)
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART_RETRY_S", "0")
    assert OP.start_autostart_watchdog() == {
        "started": False, "reason": "retry_disabled", "interval_s": None}


def test_autostart_watchdog_starts_the_loop_once_a_lung_answers(monkeypatch):
    reachable = []
    monkeypatch.setattr(OP, "_http_reachable", lambda *a, **k: bool(reachable))
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    # A retry thread left by another suite in this process would answer
    # already_scheduled and tick against the wrong operator.
    assert OP.stop_autostart_watchdog(timeout=2.0) is True
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        prev = _swap_singleton(op)
        try:
            report = OP.start_autostart_watchdog(interval_s=0.02)
            assert report == {"started": True, "reason": "retry_scheduled",
                              "interval_s": 0.02}, report
            again = OP.start_autostart_watchdog(interval_s=0.02)
            assert again["started"] is False and again["reason"] == "already_scheduled", again
            time.sleep(0.1)
            assert op.is_running() is False
            reachable.append(True)
            deadline = time.monotonic() + 5.0
            while not op.is_running() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert op.is_running() is True
        finally:
            assert OP.stop_autostart_watchdog(timeout=2.0) is True
            op.stop()
            _swap_singleton(prev)


def test_stopped_watchdog_cannot_start_the_loop_from_an_in_flight_probe(monkeypatch):
    # The stop's join can give up while a retry is still probing a lung; the probe
    # answering afterwards must not start the loop for a lifespan that has ended.
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    entered = threading.Event()
    release = threading.Event()

    def slow_probe(*_args, **_kwargs):
        entered.set()
        release.wait(5)
        return True

    monkeypatch.setattr(OP, "_http_reachable", slow_probe)
    assert OP.stop_autostart_watchdog(timeout=2.0) is True
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        prev = _swap_singleton(op)
        try:
            assert OP.start_autostart_watchdog(interval_s=0.02)["started"] is True
            retry_thread = OP._WATCHDOG_THREAD
            assert entered.wait(5)
            assert OP.stop_autostart_watchdog(timeout=0.05) is False
            release.set()
            retry_thread.join(5)
            assert not retry_thread.is_alive()
            assert op.is_running() is False
        finally:
            release.set()
            OP.stop_autostart_watchdog(timeout=2.0)
            op.stop()
            _swap_singleton(prev)


def test_cancelled_retry_never_probes_or_starts(monkeypatch):
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    probes = []
    monkeypatch.setattr(OP, "_http_reachable", lambda *a, **k: probes.append(1) or True)
    cancel = threading.Event()
    cancel.set()
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        result = OP.autostart_retry_once(op, cancel=cancel)
        assert result == {"attempted": False, "started": False,
                          "reason": "retry_cancelled", "running": False}, result
        assert op.start(cancel=cancel)["reason"] == "retry_cancelled"
        assert probes == [] and op.is_running() is False


def test_a_start_that_joined_a_cancelled_retry_still_starts_the_loop(monkeypatch):
    # An operator start that arrives while a retry probes is told start_in_progress;
    # cancelling that retry must not silently drop the operator's start.
    monkeypatch.setenv("A11OY_ENERGY_AUTOSTART", "1")
    entered = threading.Event()
    release = threading.Event()

    def slow_probe(*_args, **_kwargs):
        entered.set()
        release.wait(5)
        return True

    monkeypatch.setattr(OP, "_http_reachable", slow_probe)
    cancel = threading.Event()
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        results = {}
        leader = threading.Thread(target=lambda: results.setdefault(
            "retry", OP.autostart_retry_once(op, cancel=cancel)))
        leader.start()
        try:
            assert entered.wait(5)
            joined = op.operator_start()
            cancel.set()
        finally:
            release.set()
            leader.join(5)
        try:
            assert joined["started"] is False and joined["reason"] == "start_in_progress", joined
            assert results["retry"]["started"] is True, results
            assert op.is_running() is True
        finally:
            op.stop()


def test_watchdog_stop_waits_out_a_retry_inside_the_commit_section():
    # Holding the operator lock stands in for a retry between its last cancel check
    # and its commit: the stop must not return until that section has finished.
    assert OP.stop_autostart_watchdog(timeout=2.0) is True
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        prev = _swap_singleton(op)
        try:
            assert OP.start_autostart_watchdog(interval_s=3600)["started"] is True
            returned = threading.Event()
            stopper = threading.Thread(target=lambda: (
                OP.stop_autostart_watchdog(timeout=2.0), returned.set()))
            with op._lock:
                stopper.start()
                assert returned.wait(0.3) is False
            stopper.join(5)
            assert returned.is_set()
        finally:
            OP.stop_autostart_watchdog(timeout=2.0)
            _swap_singleton(prev)


def test_watchdog_stop_stays_bounded_while_the_operator_lock_is_held():
    # A slow persist (fsync under the operator lock) must not hang app shutdown:
    # the lock wait and the join share the one timeout.
    assert OP.stop_autostart_watchdog(timeout=2.0) is True
    with tempfile.TemporaryDirectory() as d:
        op = _idle_operator(d)
        prev = _swap_singleton(op)
        release = threading.Event()
        holding = threading.Event()

        def hold_the_operator_lock():
            with op._lock:
                holding.set()
                release.wait(3)

        holder = threading.Thread(target=hold_the_operator_lock)
        try:
            assert OP.start_autostart_watchdog(interval_s=3600)["started"] is True
            holder.start()
            assert holding.wait(5)
            began = time.monotonic()
            OP.stop_autostart_watchdog(timeout=0.3)
            assert time.monotonic() - began < 1.5
        finally:
            release.set()
            holder.join(5)
            OP.stop_autostart_watchdog(timeout=2.0)
            _swap_singleton(prev)


if __name__ == "__main__":
    import sys
    from pathlib import Path
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]

    class _MP:
        _UNSET = object()

        def __init__(self):
            self._undo = []
            self._env_undo = []
            self._item_undo = []
        def setattr(self, obj, name, val):
            self._undo.append((obj, name, getattr(obj, name)))
            setattr(obj, name, val)
        def setenv(self, name, val):
            self._env_undo.append((name, os.environ.get(name, self._UNSET)))
            os.environ[name] = val
        def delenv(self, name, raising=False):
            self._env_undo.append((name, os.environ.get(name, self._UNSET)))
            os.environ.pop(name, None)
        def setitem(self, mapping, key, val):
            self._item_undo.append((mapping, key, mapping.get(key, self._UNSET)))
            mapping[key] = val
        def undo(self):
            for obj, name, old in reversed(self._undo):
                setattr(obj, name, old)
            self._undo = []
            for name, old in reversed(self._env_undo):
                if old is self._UNSET:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = old
            self._env_undo = []
            for mapping, key, old in reversed(self._item_undo):
                if old is self._UNSET:
                    mapping.pop(key, None)
                else:
                    mapping[key] = old
            self._item_undo = []

    passed = 0
    for fn in fns:
        mp = _MP()
        try:
            params = fn.__code__.co_varnames[:fn.__code__.co_argcount]
            kwargs = {"monkeypatch": mp} if "monkeypatch" in params else {}
            if "tmp_path" in params:
                with tempfile.TemporaryDirectory() as directory:
                    fn(tmp_path=Path(directory), **kwargs)
            else:
                fn(**kwargs)
            print(f"  PASS {fn.__name__}")
            passed += 1
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {e}")
            raise
        finally:
            mp.undo()
    print(f"\n{passed}/{len(fns)} tests passed")
    sys.exit(0 if passed == len(fns) else 1)
