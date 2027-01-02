#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Exporter reachability alone cannot establish an energy measurement."""

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

import szl_energy_live as energy


@pytest.mark.parametrize("invalid", [None, True, False, -1, float("nan"), float("inf")])
def test_json_meter_rejects_invalid_readings(invalid):
    parsed = energy.parse_meter_metrics(json.dumps({
        "engines": [{"engine": "test", "gpus": [{
            "index": 0, "power_w": invalid, "joules": invalid,
        }]}],
        "totals": {"joules": invalid},
    }))
    assert parsed["gpus"][0]["watts"] is None
    assert parsed["gpus"][0]["joules"] is None
    assert parsed["total_watts"] is None
    assert parsed["total_joules"] is None
    json.dumps(parsed, allow_nan=False)


@pytest.mark.parametrize("body", [
    "# unrelated exporter\nprocess_uptime_seconds 12\n",
    'szl_gpu_power_watts{gpu="0"} -1\nszl_gpu_energy_joules{gpu="0"} -3\n',
    '{"engines":[],"totals":{}}',
])
def test_empty_or_invalid_exporter_does_not_fabricate_zero(body):
    parsed = energy.parse_meter_metrics(body)
    assert parsed["total_watts"] is None
    assert parsed["total_joules"] is None


def test_valid_zero_and_per_gpu_fallback_require_counter_provenance():
    sample_ts = time.time()
    parsed = energy.parse_meter_metrics(json.dumps({
        "engines": [{"engine": "test", "gpus": [{
            "index": 0, "power_w": 0, "joules": 0, "live": True,
            "sample_ts": sample_ts, "gpu_uuid": "GPU-zero",
            "counter_epoch": "epoch-zero", "joules_method": "NVML_COUNTER_DELTA",
        }, {"index": 1, "power_w": 12.5, "joules": 40.25, "live": True,
            "sample_ts": sample_ts, "gpu_uuid": "GPU-one",
            "counter_epoch": "epoch-one", "joules_method": "NVML_COUNTER_DELTA"}]}],
        "totals": {"joules": float("nan")},
    }))
    assert parsed["gpus"][0]["watts"] == 0.0
    assert parsed["gpus"][0]["joules"] == 0.0
    assert parsed["total_watts"] == 12.5
    assert parsed["total_joules"] == 40.25
    json.dumps(parsed, allow_nan=False)


def test_finite_values_cannot_overflow_into_nonfinite_aggregate():
    parsed = energy.parse_meter_metrics(json.dumps({
        "engines": [{"gpus": [
            {"index": 0, "power_w": 1e308, "joules": 1e308},
            {"index": 1, "power_w": 1e308, "joules": 1e308},
        ]}],
    }))
    assert parsed["total_watts"] is None
    assert parsed["total_joules"] is None
    json.dumps(parsed, allow_nan=False)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(energy, "govern_posture", lambda: {"nodes": []})
    monkeypatch.setattr(energy, "_fetch_grid_intensity", lambda: (400.0, "MODELED", "test"))
    app = Starlette()
    energy.register(app)
    with TestClient(app) as session:
        yield session


def test_http_200_power_only_exporter_does_not_claim_measured_joules(client, monkeypatch):
    monkeypatch.setattr(energy, "meter_snapshot", lambda: {
        "reachable": True, "status": "ok", "total_watts": 12.5,
        "total_joules": None, "gpus": [{"gpu": "0", "watts": 12.5, "joules": None}],
    })
    response = client.get("/api/a11oy/v1/energy/live")
    assert response.status_code == 200
    body = response.json()
    assert body["label"] == "UNAVAILABLE"
    assert body["joules_label"] == "UNAVAILABLE"
    assert body["total_joules"] is None
    assert body["watts_label"] == "MEASURED"
    assert body["total_watts"] == 12.5
    assert body["nodes"][0]["joules_label"] == "UNAVAILABLE"


@pytest.mark.parametrize("invalid", [True, -1, float("nan"), float("inf")])
def test_live_and_sci_routes_sanitize_invalid_energy(client, monkeypatch, invalid):
    monkeypatch.setattr(energy, "meter_snapshot", lambda: {
        "reachable": True, "status": "ok", "total_watts": invalid,
        "total_joules": invalid, "gpus": [{"gpu": "0", "watts": invalid, "joules": invalid}],
    })
    for path in ("live", "sci"):
        response = client.get(f"/api/a11oy/v1/energy/{path}")
        assert response.status_code == 200
        body = response.json()
        assert body["label"] == "UNAVAILABLE"
        if path == "live":
            assert body["total_joules"] is None
            assert body["total_watts"] is None
            assert body["nodes"][0]["joules"] is None
        else:
            assert body["energy_joules"] is None
            assert body["carbon_gco2eq"] is None
            assert body["sci_score_gco2_per_call"] is None


def test_offline_cached_reading_does_not_enter_sci_receipt(client, monkeypatch):
    monkeypatch.setattr(energy, "meter_snapshot", lambda: {
        "reachable": False, "status": "offline", "total_joules": 40.25,
    })
    body = client.get("/api/a11oy/v1/energy/sci").json()
    assert body["energy_joules"] is None
    assert body["energy_label"] == "UNAVAILABLE"
    assert energy.build_sci_receipt_fields()["energy_joules"] is None


@pytest.mark.parametrize("joules", [0.0, 40.25])
def test_live_route_preserves_valid_numeric_measurements(client, monkeypatch, joules):
    monkeypatch.setattr(energy, "meter_snapshot", lambda: {
        "reachable": True, "status": "ok", "total_watts": 0.0,
        "total_joules": joules, "gpus": [{"gpu": "0", "watts": 0.0, "joules": joules}],
    })
    body = client.get("/api/a11oy/v1/energy/live").json()
    assert body["label"] == "MEASURED"
    assert body["joules_label"] == "MEASURED"
    assert body["total_joules"] == joules
    assert body["nodes"][0]["joules_label"] == "MEASURED"


def test_sci_zero_is_measured_cumulative_energy_not_per_call_carbon(client, monkeypatch):
    monkeypatch.setattr(energy, "meter_snapshot", lambda: {
        "reachable": True, "total_joules": 0.0,
    })
    monkeypatch.setattr(energy, "_fetch_grid_intensity", lambda: (400.0, "MEASURED", "test"))
    body = client.get("/api/a11oy/v1/energy/sci").json()
    assert body["energy_joules"] == 0.0
    assert body["energy_kwh"] == 0.0
    assert body["energy_label"] == "MEASURED"
    assert body["carbon_gco2eq"] is None
    assert body["cumulative_operational_carbon_gco2eq_est"] == 0.0
    assert body["cumulative_operational_carbon_label"] == "MODELED"
    assert body["label"] == "UNAVAILABLE"
    assert body["per_inference_attribution"] == "UNAVAILABLE"
    receipt = energy.build_sci_receipt_fields()
    assert receipt["energy_scope"] == "cumulative_exporter_reading"
    assert receipt["per_inference_attribution"] == "UNAVAILABLE"
    assert "cumulative" in receipt["sci_note"]


@pytest.mark.parametrize("invalid", [True, -1, float("nan"), float("inf")])
def test_sci_invalid_carbon_input_cannot_poison_json(client, monkeypatch, invalid):
    monkeypatch.setattr(energy, "meter_snapshot", lambda: {
        "reachable": True, "total_joules": 40.25,
    })
    monkeypatch.setattr(energy, "_fetch_grid_intensity", lambda: (invalid, "MEASURED", "test"))
    body = client.get("/api/a11oy/v1/energy/sci").json()
    assert body["energy_label"] == "MEASURED"
    assert body["grid_intensity_gco2_per_kwh"] is None
    assert body["grid_intensity_label"] == "UNAVAILABLE"
    assert body["carbon_gco2eq"] is None
    assert body["sci_score_gco2_per_call"] is None
    assert body["label"] == "UNAVAILABLE"
    monkeypatch.setattr(energy, "_fetch_grid_intensity", lambda: (400.0, "MEASURED", "test"))
    monkeypatch.setattr(energy, "_SCI_EMBODIED_GCO2_PER_CALL", invalid)
    body = client.get("/api/a11oy/v1/energy/sci").json()
    assert body["embodied_gco2eq_per_call"] is None
    assert body["embodied_label"] == "UNAVAILABLE"
    assert body["sci_score_gco2_per_call"] is None
    assert body["label"] == "UNAVAILABLE"
    assert energy.build_sci_receipt_fields()["embodied_label"] == "UNAVAILABLE"


def test_sci_overflow_is_unavailable_without_erasing_valid_energy(client, monkeypatch):
    monkeypatch.setattr(energy, "meter_snapshot", lambda: {
        "reachable": True, "total_joules": 1e308,
    })
    monkeypatch.setattr(energy, "_fetch_grid_intensity", lambda: (1e308, "MEASURED", "test"))
    body = client.get("/api/a11oy/v1/energy/sci").json()
    assert body["energy_label"] == "MEASURED"
    assert body["carbon_gco2eq"] is None
    assert body["sci_score_gco2_per_call"] is None
    assert body["label"] == "UNAVAILABLE"


@pytest.mark.parametrize("invalid", [True, -1, float("nan"), float("inf")])
def test_mesh_invalid_node_and_model_readings_do_not_claim_measurement(client, monkeypatch, invalid):
    import szl_surface_fidelity as fidelity

    monkeypatch.setattr(energy, "meter_snapshot", lambda: {"reachable": True})
    monkeypatch.setattr(energy, "govern_posture", lambda: {"nodes": [{
        "name": "test", "exporter": "test", "is_glm": True, "model": "test:local",
    }]})
    monkeypatch.setattr(energy, "_merged_engine_readings", lambda: {
        "test": {"watts": invalid, "joules": invalid},
    })
    monkeypatch.setattr(energy, "_merged_model_readings", lambda: {
        "test": {"label": "MEASURED", "joules_per_token": invalid},
    })
    monkeypatch.setattr(fidelity, "meter_gate", lambda: {"label": "MEASURED"})
    body = client.get("/api/a11oy/v1/energy/mesh").json()
    assert body["label"] == "STRUCTURAL-ONLY"
    assert body["nodes"][0]["watts"] is None
    assert body["nodes"][0]["joules"] is None
    assert body["nodes"][0]["joules_label"] == "UNAVAILABLE"
    assert body["nodes"][0]["joules_per_token"] is None
    assert body["nodes"][0]["joules_per_token_label"] == "UNAVAILABLE"
    assert body["total_joules"] is None
    assert body["any_node_reading_this_request"] is False


def _power_sample(**overrides):
    return dict({"live": True, "sample_ts": 100, "power_w": 10.5,
                 "gpu_uuid": "GPU-A", "index": 0}, **overrides)


@pytest.mark.parametrize("second", [
    None, {}, _power_sample(index=1), _power_sample(sample_ts=87, gpu_uuid="GPU-B"),
    _power_sample(live=False, gpu_uuid="GPU-B"), _power_sample(power_w=None, gpu_uuid="GPU-B"),
    *[_power_sample(power_w=x, gpu_uuid="GPU-B") for x in (True, -1, 10**500, "23", float("inf"))],
])
def test_partial_or_duplicate_gpu_is_not_a_fleet_reading(second):
    data = {"engines": [{"gpus": [_power_sample(), second]}]}
    parsed = energy.parse_meter_metrics(json.dumps(data), now=100)
    assert parsed["gpus"][0]["watts"] == 10.5
    assert parsed["total_watts"] is None
    assert parsed["total_joules"] is None


def test_live_reports_stale_row_and_empty_meter(client, monkeypatch):
    data = {"engines": [{"gpus": [_power_sample(), _power_sample(
        gpu_uuid="GPU-B", index=1, sample_ts=87)]}]}
    monkeypatch.setattr(energy, "meter_snapshot", lambda: {
        "reachable": True, "status": "ok", **energy.parse_meter_metrics(json.dumps(data), now=100),
    })
    body = client.get("/api/a11oy/v1/energy/live").json()
    assert [n["live"] for n in body["nodes"]] == [True, False]
    assert body["total_watts"] is None and body["watts_label"] == "UNAVAILABLE"
    assert body["measurement_status"] == "POWER_UNAVAILABLE"
    data["engines"] = []
    body = client.get("/api/a11oy/v1/energy/live").json()
    assert body["meter_status"] == "ok"
    assert body["measurement_status"] == "NO_GPU_ROWS"


def test_json_power_only_zero_malformed_engine_and_overflow():
    rows = [_power_sample(power_w=0), _power_sample(index=1, gpu_uuid="GPU-B", power_w=0)]

    def total(*other):
        return energy.parse_meter_metrics(json.dumps({"engines": [{"gpus": rows}, *other]}), now=100)

    assert total()["total_watts"] == 0 and total()["total_joules"] is None
    assert total(None)["total_watts"] is None
    assert total({"gpus": []})["total_watts"] is None
    for row in rows:
        row["power_w"] = 1e308
    assert total()["total_watts"] is None


@pytest.mark.parametrize("other", [
    'szl_gpu_power_watts{gpu="1",live="true",sample_ts="100"} +Inf',
    'szl_gpu_power_watts{gpu="1",live="false",sample_ts="100"} 3',
    'szl_gpu_power_watts{gpu="1",live="true",sample_ts="87"} 3',
    'szl_gpu_power_watts{gpu="0",live="true",sample_ts="100"} 3',
    'szl_gpu_power_watts{gpu="1",gpu_uuid="GPU-A",live="true",sample_ts="100"} 3',
    'szl_gpu_energy_joules{gpu="1",live="true",sample_ts="100"} 4',
])
def test_prometheus_does_not_sum_partial_fleet(other):
    reading = 'szl_gpu_power_watts{gpu="0",gpu_uuid="GPU-A",live="true",sample_ts="100"} 0\n'
    assert energy.parse_meter_metrics(reading, now=100)["total_watts"] == 0
    assert energy.parse_meter_metrics(reading + other, now=100)["total_watts"] is None


@pytest.mark.parametrize("invalid", [None, "20", 10**500, float("inf"), True, -1])
def test_meter_gate_invalid_power_preserves_joules_only(monkeypatch, invalid):
    import szl_surface_fidelity as fidelity

    gpu = dict(live=True, sample_ts=time.time(), counter_epoch="ok",
               joules_method="NVML_COUNTER_DELTA", joules=1)
    doc = {"engines": [
        {"engine": "one", "gpus": [dict(gpu, gpu_uuid="GPU-A", power_w=2)]},
        {"engine": "two", "gpus": [dict(gpu, gpu_uuid="GPU-B", power_w=invalid)]},
    ]}
    monkeypatch.setattr(fidelity, "meter_urls_configured", lambda: ["test"])
    monkeypatch.setattr(fidelity, "_read_one_meter", lambda u, t: {"url": u, "ok": True, "doc": doc})
    gate = fidelity.meter_gate()
    assert gate["joules_total"] == 2 and gate["watts_total"] is None
    assert energy._qualified_gate_totals(gate) == (2, None)
    json.dumps(gate, allow_nan=False)
    doc["engines"][1]["gpus"][0]["joules"] = 10**500
    assert fidelity.meter_gate()["joules_total"] is None


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_surface_loses_meter_and_recovers_without_stale_readings():
    # Exercise the shipped poll handlers with a minimal display and no network.
    surface = Path(__file__).resolve().parents[1] / "static/3d/surfaces/energy.js"
    code = "\n".join(line for line in surface.read_text(encoding="utf-8").splitlines()
                     if not line.startswith("import "))
    assertions = r"""
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
const load = path => import("data:text/javascript;base64," + readFileSync(path).toString("base64"));
const {fleetReading, buildShowcase} = await load("energy_showcase/showcase.js");
const live = await load("szl3d/szl3d_live.js");
const label = await load("szl3d/szl3d_label.js");
for (const token of ["UNMEASURED", "MEASURED_SHARED_BOUNDED", "NOT MEASURED"]) {
  assert.notEqual(live.readHonestyLabel({label:token}), "MEASURED");
  assert.notEqual(label.normalize(token), "MEASURED");
}
const color = {setHex() {}};
const box = () => ({style:{}, appendChild(){}, remove(){ this.removed = true; }});
globalThis.document = {createElement: box};
_ctx = {label: {chip: box, updateChip(chip, label){ chip.label = label; },
               billboard(_, label){ return {label}; }}};
_scene = {RES: {group:{add(){}, remove(){}}, chip:{}, fluidMat:{color, emissive:color}},
          NEG:{cols:[]}, HEALTH:{nodes:[]}};
_hud = {nodeBox:box(), nodeRows:Object.create(null)};
for (const key of ["power", "joules", "fleet"]) _hud[key] = {chip:{}, val:{}};
const ok = {state:"live"};
const node = {live:true, name:"gpu", joules:12, watts:3, joules_label:"MEASURED"};
const fleet = {nodes:[node], label:"MEASURED", joules_label:"MEASURED",
               total_watts:3, total_joules:12, totals_from_meter_gate:true,
               totals_from_node_readings:false, fleet_sample_basis:"METER_GATE_PER_REQUEST_GPU_EVIDENCE"};
onMesh(fleet, ok);
assert.equal(_hud.power.chip.label, "MEASURED");
const row = _hud.nodeRows.gpu;
_anim.fill = _anim.powerW = 0.3;
onMesh(null, {state:"error"});
assert.equal(_hud.power.chip.label, "STRUCTURAL-ONLY");
assert.equal(_hud.joules.chip.label, "STRUCTURAL-ONLY");
assert.equal(_scene.RES.chip.label, "STRUCTURAL-ONLY");
assert.equal(row.wrap.removed, true);
assert.deepEqual([_anim.powerW, _anim.powerWT, _anim.fill, _anim.fillT], [0,0,0,0]);
for (const bad of [{joules_label:"UNMEASURED"}, {label:"UNMEASURED"}, {totals_from_meter_gate:1},
                   {total_joules:"12x"}, {total_joules:-1}, {fleet_sample_basis:null},
                   {totals_from_node_readings:true}]) {
  onMesh(fleet, ok);
  onMesh({...fleet, ...bad}, ok);
  assert.equal(_meshMeasured, false);
  assert.equal(_hud.power.chip.label, "STRUCTURAL-ONLY");
}
onMesh({...fleet, nodes:[], total_watts:0}, ok);
assert.equal(_hud.power.val.textContent, "0.0 W (fleet)");
for (const bad of [null, NaN, Infinity, -1, true, "3W"]) {
  onMesh({...fleet, total_watts:bad}, ok);
  assert.equal(_hud.power.chip.label, "STRUCTURAL-ONLY");
  assert.equal(_hud.joules.chip.label, "MEASURED");
}
onPosture(null, {state:"missing"});
assert.equal(_meshMeasured, true);
onMesh({}, ok);
const posture = {joules_label:"measured", joules_evidence:{joules_measured_total:4, power_w_sample:2}};
onPosture(posture, ok);
onMesh(null, {state:"missing"});
assert.equal(_hud.power.val.textContent, "2.0 W");
onPosture({...posture, joules_label:"unmeasured"}, ok);
assert.equal(_hud.power.chip.label, "STRUCTURAL-ONLY");
assert.equal(_scene.RES.chip.label, "STRUCTURAL-ONLY");
onPosture(posture, ok);
onPosture(null, {state:"error"});
assert.equal(_hud.joules.chip.label, "STRUCTURAL-ONLY");
assert.equal(_scene.RES.chip.label, "STRUCTURAL-ONLY");
const [rejected] = _meshNodes({nodes:[{...node, joules_label:"UNMEASURED",
                                     joules_per_token:1, joules_per_token_label:"UNMEASURED"}]});
assert.equal(rejected.measured || rejected.jptMeasured, false);
onMesh(fleet, ok);
assert.equal(_hud.power.chip.label, "MEASURED");

// Drive the actual poller, including failures that only deliver onState.
const ctx = {live:{poll:(...args) => live.poll(...args.slice(0,3), {...args[3], immediate:false})}};
const handle = _pollEnergy(ctx, MESH_EP, onMesh);
try {
  for (const status of [404, 503, 200]) {
    globalThis.fetch = async () => ({ok:true, status:200, json:async () => fleet});
    await handle.refresh();
    assert.equal(_meshMeasured, true);
    globalThis.fetch = async () => ({status, ok:status === 200, json:async () => { throw Error(); }});
    await handle.refresh();
    assert.equal(_meshMeasured, false);
  }
  let finish;
  globalThis.fetch = () => new Promise(resolve => { finish = resolve; });
  const inFlight = handle.refresh();
  handle.stop();
  finish({ok:true, status:200, json:async () => fleet});
  await inFlight;
  assert.equal(_meshMeasured, false);
} finally { handle.stop(); }

// Mount both views with the vendored Three.js scene graph, without a display.
const THREE = await load("vendor/three/three.module.min.js");
const {createShowcase} = await load("surfaces/_showcase.js");
const elem = () => ({
  style:{}, classList:{add(){}, toggle(){}}, children:[], setAttribute(k,v){this[k]=v;},
  addEventListener(){}, appendChild(c){ c.parentNode = this; this.children.push(c); },
  prepend(c){ c.parentNode = this; this.children.unshift(c); },
  removeChild(c){ this.children = this.children.filter(x => x !== c); c.parentNode = null; },
  remove(){ this.parentNode?.removeChild(this); },
  getContext(){ return {measureText:()=>({width:120}), fillText(){}, beginPath(){}, moveTo(){},
                        arcTo(){}, closePath(){}, fill(){}}; },
});
globalThis.document = {createElement:elem, head:elem(), body:elem(), getElementById:()=>null};
const requests = new Map();
const frames = [];
const stage = {scene:new THREE.Scene(), onFrame:fn => frames.push(fn), setBloom(){}};
const scheduled = {...live, poll(endpoint, ms, data, opts) {
  assert.equal(requests.has(endpoint), false);
  requests.set(endpoint, {data, opts});
  return {stop:() => requests.delete(endpoint)};
}};
mount({stage, THREE, live:scheduled, label, container:document.body});
assert.equal(requests.size, 3);
let sheetTop = 735;
document.body.getBoundingClientRect = () => ({bottom:844, height:844});
_show.el.getBoundingClientRect = () => ({top:sheetTop});
const observers = new Set(), listeners = new Set();
const media = {matches:true, addEventListener:(_,fn)=>listeners.add(fn),
               removeEventListener:(_,fn)=>listeners.delete(fn)};
globalThis.matchMedia = query => { assert.equal(query, "(max-width: 640px)"); return media; };
globalThis.ResizeObserver = class {
  constructor(fn) { this.notify = fn; this.targets = new Set(); observers.add(this); }
  observe(target) { this.targets.add(target); }
  disconnect() { observers.delete(this); }
};
const toggle = _show.pills.children[0];
for (let i=0; i<2; ++i) {
  requests.get(MESH_EP).data(fleet, ok);
  frames[0]();
  toggle.onclick();
  assert.equal(_charts.count, 18);
  const grid = document.body.children.find(c => c.className === "szl3d-showcase-hud");
  assert.equal(grid.style.bottom, "109px");
  assert.equal(observers.size, 1);
  const watcher = [...observers][0];
  assert.deepEqual(watcher.targets, new Set([_show.el, document.body]));
  sheetTop = 320;
  watcher.notify();
  assert.equal(grid.style.bottom, "524px");
  assert.equal(grid.style.maxHeight, "320px");
  media.matches = false;
  listeners.forEach(fn => fn());
  assert.equal(grid.style.bottom, "0px");
  assert.equal(grid.style.maxHeight, "46%");
  sheetTop = 735;
  media.matches = true;
  assert.equal(requests.size, 6);
  assert.equal(frames.length, 1);
  const chart = _charts.cards.find(c => c.id === "power-gauge");
  const {data, opts} = requests.get(MESH_EP);
  data(fleet, ok);
  frames[0]();
  assert.equal(chart.card.children[1].textContent, "3.00 W");
  opts.onState({state:"error"});
  assert.equal(chart.group.visible, false);
  assert.equal(chart.card.children[1].textContent, "NO-LIVE-DATA");
  data({...fleet, total_watts:0}, ok);
  assert.equal(chart.card.children[1].textContent, "0.00 W");
  toggle.onclick();
  assert.equal(observers.size, 0);
  assert.equal(listeners.size, 0);
  assert.equal(requests.size, 3);
  assert.equal(stage.scene.children.length, 1);
}
unmount();
assert.equal(requests.size, 0);
assert.equal(stage.scene.children.length, 0);
assert.equal(document.body.children.length, 0);
"""
    subprocess.run(["node", "--input-type=module"], input=code + "\n" + assertions,
                   text=True, check=True, cwd=surface.parents[1], timeout=10)
