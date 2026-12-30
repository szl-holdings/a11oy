// SPDX-License-Identifier: Apache-2.0
// (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
// Run with node --test tests/test_willay_code_ui.mjs (Node 20+).
import assert from "node:assert/strict";
import {createHash, webcrypto} from "node:crypto";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {runInNewContext} from "node:vm";

const html = readFileSync(new URL("../web/code.html", import.meta.url), "utf8");
const script = html.match(/<script id="willayClient">([\s\S]*?)<\/script>/)[1];
const sample = html.match(/<textarea id="willayDeclaration"[^>]*>([\s\S]*?)<\/textarea>/)[1];
const revision = "560dc7538e4b11e4f27b1ec071fb36db28cc6628";
const ir = "3ffa657e52739e410cca679648416351943c1e5ce25983f6fe2250993cbfea6f";
const sha = value => createHash("sha256").update(value).digest("hex");

function response(request, changes = {}, http = 200) {
  return Response.json({
    schema:"a11oy.code.willay-static-check/v1", request_id:request.headers["X-Willay-Request-ID"],
    expected_checker_source_revision:revision, checker_binding:"PINNED_LOCAL_BYTES",
    declaration_sha256:sha(request.body), declaration_bytes:request.body.length, ir_sha256:ir,
    status:"STATIC_CHECKED_UNQUALIFIED", reason:null, line:null,
    outputs:[{id:"result", source_labels:["Synthetic", "Unavailable"], contains_unavailable:true}],
    signature:"NOT_EMITTED", archive:"NOT_EMITTED", projection:"NOT_EMITTED",
    measurement_verified:false, proof_verified:false, production_authority:false,
    identity_verified:false, freshness_verified:false, deployment:"HOLD", execution_authority:"NONE",
    ...changes
  }, {status:http});
}

// The client gets only its own controls and the two explicitly shared auth inputs.
function harness(reply = req => response(req), crypto = webcrypto) {
  const events = {}, calls = [], timers = new Set();
  const listen = id => (type, fn) => { events[id + "." + type] = fn; };
  const fields = {};
  for (const [,id] of html.matchAll(/ id="(willay\w+|operatorToken|tenant)"/g)) {
    assert.ok(!fields[id], "duplicate id " + id);
    fields[id] = {
      addEventListener:listen(id), value:"", dataset:{}, textContent:"",
      set innerHTML(_) { assert.fail("executable markup"); }
    };
  }
  fields.willayDeclaration.value = sample;
  fields.willayStatus.textContent = "DRAFT";
  fields.operatorToken.value = "synthetic-fixture";
  fields.tenant.value = "tenant-fixture";
  runInNewContext(script, {
    document:{getElementById:id => { assert.ok(fields[id], id); return fields[id]; }},
    window:{addEventListener:listen("window")}, TextEncoder, crypto, AbortController,
    fetch:(url, request) => { calls.push({url,request}); return reply(request); },
    setTimeout:(fn, delay) => { assert.ok(delay > 0 && delay <= 15000); timers.add(fn); return fn; },
    clearTimeout:fn => timers.delete(fn)
  });
  return {
    ...fields, calls, timers, submit:events["willayCheck.click"], hide:events["window.pagehide"],
    state:() => fields.willayStatus.textContent,
    edit(id, text, event = "input") { fields[id].value = text; events[id+"."+event](); }
  };
}

function noPreview(ui) {
  assert.equal(ui.willayPreview.hidden, true);
  assert.equal(ui.willayOutputs.textContent, "");
  assert.equal(ui.willayIR.textContent, "\u2014");
}

test("authoring is inert and the exact sample checks once on the dedicated route", async () => {
  assert.match(html, /<a href="\/willay" referrerpolicy="no-referrer">Willay safety gateway<\/a>/);
  assert.match(html, /<button id="willayCheck"[^>]*type="button"/);
  assert.match(html, /<div id="willayPreview" hidden>/);
  assert.equal(sample, "source demo is Synthetic\nsource missing is Unavailable\njoin result from demo and missing\nshow result\n");
  const ui = harness();
  assert.equal(ui.state(), "DRAFT");
  assert.equal(ui.calls.length, 0);
  await Promise.all([ui.submit(), ui.submit()]);
  assert.equal(ui.calls.length, 1);
  const [{url,request}] = ui.calls;
  assert.equal(url, "/api/a11oy/v1/code/willay/check");
  assert.equal(request.method, "POST");
  assert.equal(request.mode, "same-origin");
  assert.equal(request.redirect, "error");
  assert.equal(request.credentials, "omit");
  assert.equal(request.cache, "no-store");
  assert.equal(request.referrerPolicy, "no-referrer");
  assert.equal(Buffer.from(request.body).toString(), sample);
  assert.match(request.headers["X-Willay-Request-ID"], /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.deepEqual({...request.headers}, {
    "Content-Type":"text/plain", "X-Willay-Request-ID":request.headers["X-Willay-Request-ID"],
    "X-Willay-Source-Revision":revision, "Authorization":"Bearer synthetic-fixture", "X-A11oy-Tenant":"tenant-fixture"
  });
  assert.equal(ui.state(), "STATIC_CHECKED_UNQUALIFIED");
  assert.equal(ui.willayPreview.hidden, false);
  assert.equal(ui.willayRevision.textContent, revision);
  assert.equal(ui.willayDigest.textContent, sha(sample));
  assert.equal(ui.willayIR.textContent, ir);
  assert.match(ui.willayOutputs.textContent, /result .* Synthetic, Unavailable \(includes unavailable evidence\)/);
  assert.equal(ui.timers.size, 0);
  ui.edit("willayDeclaration", sample+" ");
  assert.equal(ui.state(), "HOLD");
  assert.equal(ui.willayDigest.textContent, "\u2014");
  noPreview(ui);
  assert.equal(ui.calls.length, 1);
});

test("committed access or source changes clear the previous result without an input event", async () => {
  for (const id of ["tenant","operatorToken","willayDeclaration"]) {
    const ui = harness();
    await ui.submit();
    assert.equal(ui.state(), "STATIC_CHECKED_UNQUALIFIED");
    ui.edit(id, "replacement", "change");
    assert.equal(ui.state(), "HOLD");
    assert.equal(ui.calls.length, 1);
    assert.equal(ui.willayDigest.textContent, "\u2014");
    noPreview(ui);
  }
});

test("bounds reject oversize without truncating and blank access fields cause no requests", async () => {
  for (const [id, text] of [["tenant"," "],["operatorToken",""],...["","A".repeat(65537),"\t","\u2603"]
    .map(x => ["willayDeclaration", x])]) {
    const ui = harness();
    ui.edit(id, text);
    await ui.submit();
    assert.equal(ui.state(), "HOLD");
    assert.equal(ui.calls.length, 0);
    noPreview(ui);
  }
  const ui = harness();
  ui.edit("willayDeclaration", "A".repeat(65536));
  await ui.submit();
  assert.equal(ui.calls[0].request.body.length, 65536);
});

test("stale editors and unsupported requests hold without replaying the draft", async () => {
  for (const status of [400, 409, 415]) {
    const ui = harness(() => new Response("private", {status}));
    await ui.submit();
    assert.equal(ui.state(), "HOLD");
    assert.equal(ui.calls.length, 1);
    assert.doesNotMatch(ui.willayMessage.textContent, /private/);
    if (status !== 415) assert.match(ui.willayMessage.textContent, /refresh/);
    noPreview(ui);
  }
});

test("bound syntax failures and missing checker remain distinct", async () => {
  const failure = {outputs:[], ir_sha256:null, status:"HOLD", reason:"INVALID_LABEL", line:2};
  const ui = harness(req => response(req, failure));
  await ui.submit();
  assert.equal(ui.state(), "HOLD");
  assert.match(ui.willayMessage.textContent, /Line 2 .* INVALID_LABEL/);
  assert.equal(ui.willayDigest.textContent, sha(sample));
  noPreview(ui);
  const missing = harness(req => response(req, {
    ...failure, checker_binding:"UNAVAILABLE", status:"UNAVAILABLE", line:null, reason:"CHECKER_UNAVAILABLE"
  }, 503));
  await missing.submit();
  assert.equal(missing.state(), "UNAVAILABLE");
  assert.equal(missing.willayMessage.textContent, "CHECKER_UNAVAILABLE");
  noPreview(missing);
});

test("only the requested show names in declaration order can render", async () => {
  const draft = "source z is Synthetic\nsource a is Unavailable\n  show z  \n \nshow a";
  const z = {id:"z", source_labels:["Synthetic"], contains_unavailable:false};
  const a = {id:"a", source_labels:["Unavailable"], contains_unavailable:true};
  const other = {...z, id:"other"};
  const ui = harness(req => response(req, {outputs:[z, a]}));
  ui.edit("willayDeclaration", draft);
  await ui.submit();
  assert.equal(ui.state(), "STATIC_CHECKED_UNQUALIFIED");
  assert.match(ui.willayOutputs.textContent, /^z .*Synthetic\na .*Unavailable/);
  for (const outputs of [[a, z], [z], [z, a, other], [other, a], [{...z, id:"Z"}, a]]) {
    const wrong = harness(req => response(req, {outputs}));
    wrong.edit("willayDeclaration", draft);
    await wrong.submit();
    assert.equal(wrong.state(), "HOLD");
    assert.equal(wrong.willayDigest.textContent, "\u2014");
    noPreview(wrong);
  }
});

test("wrong bindings, malformed outputs, lost Unavailable, or authority claims never render", async () => {
  const row = {id:"result", source_labels:["Synthetic","Unavailable"], contains_unavailable:true};
  for (const changes of [
    {request_id:"wrong"}, {schema:"wrong"}, {declaration_bytes:1}, {declaration_sha256:sha(sample+" ")},
    {expected_checker_source_revision:revision.slice(1)}, {checker_binding:"UNAVAILABLE"},
    {execution_authority:"LIVE"}, {production_authority:true}, {proof_verified:true}, {identity_verified:true},
    {signature:"VERIFIED"}, {archive:"EMITTED"}, {projection:"PUBLISHED"}, {measurement_verified:true},
    {deployment:"LIVE"}, {freshness_verified:true}, {status:"VERIFIED"}, {ir_sha256:null},
    {reason:"<img>"}, {line:0}, {extra:true}, {reason:undefined}, {outputs:[{...row,extra:true}]},
    {outputs:[]}, {outputs:[row,row]}, {outputs:[{...row,id:"<script>"}]},
    {outputs:[{...row,source_labels:["Unknown"]}]}, {outputs:[{...row,contains_unavailable:false}]}
  ]) {
    const ui = harness(req => response(req, changes));
    await ui.submit();
    assert.equal(ui.state(), "HOLD", JSON.stringify(changes));
    noPreview(ui);
  }
});

test("each checker reason belongs to one status and unrecognized diagnostics never render", async () => {
  const adapter = readFileSync(new URL("../a11oy_willay_static_adapter.py", import.meta.url), "utf8");
  const holdSet = adapter.match(/_HOLD_CODES\s*=\s*frozenset\(\{([\s\S]*?)\}\)/)[1];
  const allowed = [...holdSet.matchAll(/"([A-Z_]+)"/g)].map(match => match[1]);
  assert.ok(allowed.includes("INVALID_LABEL"));
  const unavailable = ["CHECKER_IMPORT_UNAVAILABLE","CHECKER_UNAVAILABLE"];
  for (const [http, status, checker_binding, reasons, mismatches] of [
    [200, "HOLD", "PINNED_LOCAL_BYTES", allowed, unavailable],
    [503, "UNAVAILABLE", "UNAVAILABLE", unavailable, ["INVALID_LABEL"]]
  ]) {
    for (const reason of [...reasons, ...mismatches, "UNREGISTERED_BACKEND_REASON"]) {
      const ui = harness(req => response(req, {status, checker_binding, reason, outputs:[], ir_sha256:null}, http));
      await ui.submit();
      assert.equal(ui.state(), status);
      assert.equal(ui.calls.length, 1);
      noPreview(ui);
      if (reasons.includes(reason)) {
        assert.equal(ui.willayMessage.textContent, reason);
        assert.equal(ui.willayDigest.textContent, sha(sample));
      } else {
        assert.doesNotMatch(ui.willayMessage.textContent, new RegExp(reason));
        assert.equal(ui.willayDigest.textContent, "\u2014");
      }
    }
  }
});

test("HTTP denials, HTML fallthrough and transport errors hide stale results and raw errors", async () => {
  for (const reply of [
    () => new Response("private", {status:401}), () => new Response("private", {status:403}),
    () => new Response("<html>private</html>"), () => new Response("private", {status:503}),
    () => new Response("private", {headers:{"Content-Type":"application/json"}}),
    () => { throw Error("private"); }
  ]) {
    let first = true;
    const ui = harness(req => { if (first) { first = false; return response(req); } return reply(); });
    await ui.submit();
    assert.equal(ui.willayPreview.hidden, false);
    await ui.submit();
    assert.match(ui.state(), /^(HOLD|UNAVAILABLE)$/);
    assert.doesNotMatch(ui.willayMessage.textContent, /private/);
    assert.equal(ui.willayCheck.disabled, false);
    noPreview(ui);
  }
});

test("edits during async hashing prevent transport", async () => {
  const ui = harness();
  const attempt = ui.submit();
  ui.edit("operatorToken","other");
  await attempt;
  assert.equal(ui.calls.length, 0);
  assert.equal(ui.state(), "HOLD");
  noPreview(ui);
});

test("an obsolete completion cannot overwrite the next check, even after restoring the draft", async () => {
  for (const id of ["willayDeclaration","tenant","operatorToken"]) {
    let release, started;
    const sent = new Promise(resolve => { started = resolve; });
    const ui = harness(req => {
      if (release) return response(req, {status:"HOLD", reason:"INVALID_LABEL", outputs:[], ir_sha256:null});
      started();
      return new Promise(resolve => { release = () => resolve(response(req)); });
    });
    const previous = ui.submit();
    await sent;
    assert.equal(ui.state(), "PREPARED");
    const old = ui[id].value;
    ui.edit(id, "new");
    ui.edit(id, old);
    assert.equal(ui.calls[0].request.signal.aborted, true);
    await ui.submit();
    release();
    await previous;
    assert.equal(ui.state(), "HOLD");
    assert.equal(ui.willayMessage.textContent, "INVALID_LABEL");
    assert.equal(ui.calls.length, 2);
    noPreview(ui);
  }
});

test("timeout and page exit invalidate delayed responses", async () => {
  for (const mode of ["timeout","hide","silent"]) {
    let release, started;
    const sent = new Promise(resolve => { started = resolve; });
    const ui = harness(req => new Promise(resolve => {
      started();
      release = () => resolve(response(req));
    }));
    const attempt = ui.submit();
    await sent;
    if (mode === "timeout") [...ui.timers][0]();
    if (mode === "hide") ui.hide();
    if (mode === "silent") ui.tenant.value = "other";
    release();
    await attempt;
    assert.equal(ui.state(), mode === "timeout" ? "UNAVAILABLE" : "HOLD");
    assert.equal(ui.willayCheck.disabled, false);
    assert.equal(ui.timers.size, 0);
    noPreview(ui);
  }
});
