# SPDX-License-Identifier: Apache-2.0
"""Run the shipped 3D surface against the Python handler without network access."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

import szl_brainserve

ROOT = Path(__file__).resolve().parents[1]


def test_brainserve_surface_does_not_call_retired_transport():
    node = shutil.which("node")
    if node is None:
        pytest.skip("the 3D surface integration test requires Node.js")
    run = subprocess.run(
        [node, "--input-type=module", "-e", SCRIPT],
        cwd=ROOT,
        input=json.dumps(szl_brainserve.handle_info()),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert run.returncode == 0, run.stderr[-1800:]


SCRIPT = r"""
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const load = path => import("data:text/javascript;base64," + readFileSync(path).toString("base64"));
const THREE = await load("static/3d/vendor/three/three.module.min.js");
const surface = (await load("static/3d/surfaces/brainserve.js")).default;
const info = JSON.parse(readFileSync(0, "utf8"));
const path = "/api/a11oy/v1/brain/serve/info";
assert.deepEqual(surface.endpoints, [path]);
const nodes = new Set();
const doc = {
  createElement(tag) {
    return {
      tag, ownerDocument: doc, style: {}, children: [],
      setAttribute(k, v) { this[k] = v; },
      appendChild(x) { this.children.push(x); },
      remove() { nodes.delete(this); },
    };
  }
};
const stage = { scene: new THREE.Scene(), camera: new THREE.PerspectiveCamera() };
const container = { ownerDocument: doc, appendChild(el) { nodes.add(el); } };
const ctx = { stage, container, THREE };
const requests = [];
let reply;
globalThis.fetch = (url, options) => {
  requests.push([url, options]);
  return reply();
};
const ok = data => ({ ok: true, json: async () => data });
function mounted() {
  assert.equal(nodes.size, 1);
  assert.equal(stage.scene.children.length, 1);
  const panel = [...nodes][0];
  assert.equal(panel.role, "status");
  assert.match(panel.textContent, /RETIRED/);
  return panel;
}
function clear() {
  surface.unmount();
  surface.unmount();
  assert.equal(nodes.size, 0);
  assert.equal(stage.scene.children.length, 0);
}
reply = async () => ok(info);
await surface.mount(ctx);
const panel = mounted();
assert.equal(panel.children.length, 1);
assert.equal(panel.children[0].href, "/command-centre#cpu-work");
assert.match(panel.textContent, /public sharing consent/);
const disposed = new Set();
for (const child of stage.scene.children[0].children) {
  for (const obj of [child.geometry, child.material]) {
    obj.addEventListener("dispose", () => disposed.add(obj));
  }
}
clear();
assert.equal(disposed.size, 3);

const invalid = [
  null,
  { ...info, label: "MEASURED" },
  { ...info, state: "LIVE" },
  { ...info, receipt_emitted: 0 },
  { ...info, inference_performed: true },
  { ...info, successor: null },
  { ...info, successor: { ...info.successor, ui: "https://example.invalid" } },
  { ...info, successor: { ...info.successor, automatic_forwarding: true } },
  { ...info, successor: { ...info.successor, public_share_acknowledged: false } },
  { ...info, successor: { ...info.successor, operator_authentication_required: false } },
];
for (const get of [
  ...invalid.map(value => async () => ok(value)),
  async () => ({ ...ok(info), ok: false }),
  async () => { throw new Error("offline"); },
  async () => ({ ok: true, json: async () => { throw new Error("invalid JSON"); } }),
]) {
  reply = get;
  await surface.mount(ctx);
  assert.match(mounted().textContent, /unavailable/);
  assert.equal(mounted().children.length, 0);
  clear();
}

let finish;
reply = () => new Promise(resolve => { finish = resolve; });
const slow = surface.mount(ctx);
const prior = requests.at(-1)[1].signal;
reply = async () => ok(null);
await surface.mount(ctx);
assert.equal(prior.aborted, true);
finish(ok(info));
await slow;
assert.equal(mounted().children.length, 0);
assert.match(mounted().textContent, /unavailable/);
clear();
assert.equal(requests.length, invalid.length + 6);
for (const [url, opt] of requests) {
  assert.equal(url, path);
  assert.equal(opt.method ?? "GET", "GET");
  assert.equal(opt.redirect, "error");
  assert.equal(opt.cache, "no-store");
  assert.equal(opt.body, undefined);
}
"""
