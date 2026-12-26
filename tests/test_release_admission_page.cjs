// SPDX-License-Identifier: Apache-2.0
// Console panel <-> backend status contract. Runs the page's own renderer
// against the fixture the Python test proves equals build_status() output.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");
const html = fs.readFileSync(path.join(ROOT, "pages", "release-admission.html"), "utf8");
const fixture = JSON.parse(fs.readFileSync(path.join(ROOT, "tests", "fixtures", "release_admission", "status.json"), "utf8"));
const script = html.match(/<script id="ra-render">([\s\S]*?)<\/script>/)[1];

function loadRenderer() {
  const ctx = { globalThis: {} };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(script, ctx);
  return ctx.SZLReleaseAdmission;
}

function fakeDoc() {
  const els = {};
  for (const m of html.matchAll(/id="(ra-[a-z]+)"/g)) els[m[1]] = { innerHTML: "" };
  return { els, getElementById: (id) => els[id] || null };
}

test("page fetches the backend status endpoint", () => {
  const ra = loadRenderer();
  assert.equal(ra.ENDPOINT, "/api/a11oy/v1/release-admission/status");
});

test("every rendered section has a container in the page", () => {
  const ra = loadRenderer();
  const out = ra.render(fixture);
  const doc = fakeDoc();
  for (const k of Object.keys(out)) assert.ok(doc.els["ra-" + k], "missing #ra-" + k);
});

test("renders P0-P6 gates, operators, barrier and superseded vs failed", async () => {
  const ra = loadRenderer();
  const doc = fakeDoc();
  await ra.load(doc, async () => ({ ok: true, status: 200, json: async () => fixture }));
  for (const g of ["P0", "P1", "P2", "P3", "P4", "P5", "P6"]) assert.match(doc.els["ra-gates"].innerHTML, new RegExp(">" + g + "<"));
  assert.match(doc.els["ra-operators"].innerHTML, /op-stephen/);
  assert.match(doc.els["ra-barrier"].innerHTML, /lbl SUPERSEDED/);
  assert.match(doc.els["ra-barrier"].innerHTML, /lbl VERIFIED/);
  assert.doesNotMatch(doc.els["ra-barrier"].innerHTML, /lbl FAILED/);
  assert.match(doc.els["ra-events"].innerHTML, /SUPERSEDED/);
  assert.match(doc.els["ra-barrier"].innerHTML, /lbl CANCELLED/);
});

test("backend outage renders NOT_RUN, never live", async () => {
  const ra = loadRenderer();
  const doc = fakeDoc();
  await ra.load(doc, async () => ({ ok: false, status: 503, json: async () => ({}) }));
  assert.match(doc.els["ra-meta"].innerHTML, /NOT_RUN/);
  assert.doesNotMatch(doc.els["ra-meta"].innerHTML, /LIVE|MEASURED/);
});

test("renderer escapes hostile values", () => {
  const ra = loadRenderer();
  const hostile = JSON.parse(JSON.stringify(fixture));
  hostile.gates[0].reason = "<img src=x onerror=alert(1)>";
  assert.doesNotMatch(ra.render(hostile).gates, /<img/);
});
