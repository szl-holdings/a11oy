// SPDX-License-Identifier: Apache-2.0
// (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {runInNewContext} from "node:vm";

const html = readFileSync(new URL("../web/code.html", import.meta.url), "utf8");
const probe = html.slice(html.indexOf("async function probe()"), html.indexOf("async function probeRouter()"));
const health = {
  engine_available:true, approval_gate_available:true, approval_gate_enabled:true,
  harness_available:true, harness_profile_count:2, signer_live:true,
  signer_scope:"PROCESS_LOCAL_SIGN_VERIFY", sign_on_read:false, execution_authorized:false
};

async function render(response) {
  const ids = ["bEngine","bSig","bApproval","bHarness"];
  const badges = Object.fromEntries(ids.map(id => [id, {}]));
  const calls = [];
  await runInNewContext(probe + "\nprobe();", {
    API:"/api/a11oy/v1/code", document:{getElementById:id => badges[id]},
    fetch:(url, opts) => { calls.push({url,opts}); return response; }
  });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/a11oy/v1/code/runloop/health");
  assert.equal(calls[0].opts.cache, "no-store");
  assert.equal(calls[0].opts.method ?? "GET", "GET");
  for (const badge of Object.values(badges)) assert.ok(badge.textContent);
  return badges;
}

test("health labels describe capability, never execution or a signed step", async () => {
  assert.doesNotMatch(html, /execution: LIVE-when-engine-up|Signatures are REAL/);
  const ok = await render(Response.json(health));
  assert.equal(ok.bSig.textContent, "signer: local self-test observed");
  assert.equal(ok.bEngine.textContent, "engine: loaded");
  assert.equal(ok.bApproval.textContent, "HumanApprovalGate: ON");
  const off = await render(Response.json({...health, signer_live:false, approval_gate_available:false}));
  assert.equal(off.bSig.textContent, "signer: unverified");
  assert.equal(off.bApproval.textContent, "HumanApprovalGate: unavailable");
  assert.doesNotMatch(off.bApproval.className, /live/);
});

test("HTTP errors and unsupported responses cannot light any live badge", async () => {
  for (const response of [
    Response.json(health, {status:503}), Response.json(health, {status:202}), new Response(JSON.stringify(health)),
    ...[{signer_live:"false"}, {engine_available:1}, {approval_gate_enabled:"false"},
        {harness_profile_count:-1}, {sign_on_read:true}, {execution_authorized:true},
        {signer_scope:undefined}].map(delta => Response.json({...health, ...delta}))
  ]) {
    const state = await render(response);
    for (const badge of Object.values(state)) assert.doesNotMatch(badge.className, /live/);
  }
});
