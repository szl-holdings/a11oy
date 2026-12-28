// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { test } from "node:test";
import { createHash } from "node:crypto";
import worker from "./src/index.mjs";
import { checkGateway } from "./check-readiness.mjs";

const requestWorker = (url, init) => worker.fetch(new Request(url, init), { HF_TOKEN: "fixture" });
const stub = () => Response.json({ label: "SAMPLE", value: 42 });
const proofRoute = (url, path) => {
  const target = new URL(url);
  return target.origin === "https://a11oy.net" &&
    target.pathname === "/api/estate/receipts/" + path &&
    !target.username && !target.password && !target.search && !target.hash;
};
const flat = "2026-11-22/w25-model-receipts-coverage-matrix-proposal-r1.json";
const nested = "2026-12-12/ouroboros/lap214-joule-tape/lap214_receipt.json";

test("fixture selection requires exact proof origin and canonical receipt path", () => {
  const pathname = "/api/estate/receipts/" + flat;
  assert.equal(proofRoute("https://a11oy.net" + pathname, flat), true);
  for (const origin of ["https://a11oy.net.example.invalid", "https://example.invalid",
    "https://a11oy.net:8443", "http://a11oy.net", "https://user@a11oy.net"]) {
    assert.equal(proofRoute(origin + pathname, flat), false);
  }
  assert.equal(proofRoute("https://a11oy.net" + pathname + "?source=fixture", flat), false);
  assert.equal(proofRoute("https://a11oy.net" + pathname, nested), false);
});

test("the real worker can report healthy while both layouts fail upstream authentication", async t => {
  const fetchMock = t.mock.method(globalThis, "fetch", () => Response.json({}, { status: 401 }));
  const report = await checkGateway(requestWorker);
  assert.equal(report.transport, "HOLD");
  assert.equal(fetchMock.mock.callCount(), 4);
  assert.equal(report.results.filter(r => r.kind === "health" && r.http === 200 && r.ok).length, 2);
  assert.equal(report.results.filter(r => r.http === 502 && r.reason === "upstream_401").length, 4);
  assert.equal(JSON.stringify(report).includes("fixture"), false);
});

test("all six public reads pass through the real handler without sending credentials to the gateway", async t => {
  t.mock.method(globalThis, "fetch", stub);
  const calls = [];
  const digest = createHash("sha256").update(await stub().text()).digest("hex");
  const report = await checkGateway((url, init) => {
    calls.push({ url, init });
    return requestWorker(url, init);
  }, { flat: digest, nested: digest });
  assert.equal(calls.length, 6);
  assert.equal(new Set(calls.map(c => c.url)).size, 6);
  for (const {url, init} of calls) {
    assert.match(url, /^https:\/\/(?:a11oy\.net|a-11-oy\.com)\/api\/estate\/[^?#]+$/);
    assert.equal(init.method, "GET");
    assert.equal(init.redirect, "manual");
    assert.equal(init.credentials, "omit");
    assert.equal(new Headers(init.headers).has("authorization"), false);
    assert.equal(new Headers(init.headers).get("user-agent"), "SZL-public-readiness/1.0");
    assert.ok(init.signal instanceof AbortSignal);
  }
  assert.equal(report.transport, "PASS");
  assert.equal(report.signature, "NOT_RUN");
  assert.equal(report.chain, "NOT_RUN");
  assert.equal(report.originFreshness, "UNKNOWN");
  assert.equal(report.results.filter(r => r.sha256?.length === 64).length, 4);
  assert.equal(JSON.stringify(report).includes("SAMPLE"), false);
});

test("absent binding prevents all upstream calls and fails the health contract", async t => {
  const fetchMock = t.mock.method(globalThis, "fetch", stub);
  const report = await checkGateway((url, init) => worker.fetch(new Request(url, init), {}));
  assert.equal(report.transport, "HOLD");
  assert.equal(fetchMock.mock.callCount(), 0);
  assert.equal(report.results.filter(r => r.reason === "health_contract").length, 2);
  assert.equal(report.results.filter(r => r.reason === "upstream_credential_absent").length, 4);
});

test("different bytes for the same receipt on two hosts prevent a pass", async t => {
  t.mock.method(globalThis, "fetch", stub);
  const report = await checkGateway((url, init) => proofRoute(url, nested)
    ? Response.json({ value: 41 }, { headers: { "x-estate-source": "hf-wave-logs" } })
    : requestWorker(url, init));
  assert.equal(report.transport, "HOLD");
  assert.deepEqual(report.mismatches, ["nested"]);
});

for (const [reason, response] of [
  ["unexpected_content_type", () => new Response("<html>fallback</html>")],
  ["invalid_json", () => new Response("!", { headers: { "content-type": "application/json" } })],
  ["unexpected_shape", () => Response.json({})],
  ["unexpected_source", () => Response.json({ ok: true })],
  ["oversized_body", () => Response.json({ data: "x".repeat(262144) })],
  ["gateway_error", () => Response.json({ error: "private-error-text" })],
  ["read_failed", () => { throw new Error("private-error-text"); }],
]) {
  test("one bad response prevents readiness: " + reason, async t => {
    t.mock.method(globalThis, "fetch", stub);
    const report = await checkGateway((url, init) => proofRoute(url, flat)
      ? response() : requestWorker(url, init));
    assert.equal(report.transport, "HOLD");
    assert.deepEqual(report.results.filter(r => !r.ok).map(r => r.reason), [reason]);
    assert.equal(JSON.stringify(report).includes("private-error-text"), false);
  });
}

test("identical unexpected bytes from both hosts cannot pass the pinned source check", async t => {
  t.mock.method(globalThis, "fetch", stub);
  const report = await checkGateway(requestWorker);
  assert.equal(report.transport, "HOLD");
  assert.deepEqual(report.mismatches, []);
  assert.equal(report.sourceMismatches.length, 4);
  assert.match(report.sourceRevision, /^[0-9a-f]{40}$/);
  assert.equal(report.results.some(r => r.url.includes("lap118_receipt")), false);
});
