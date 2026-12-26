'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');

const html = fs.readFileSync(path.resolve(__dirname, '../pages/decision-workbench.html'), 'utf8');
const script = html.match(/<script\b[^>]*>([\s\S]*?)<\/script\b[^>]*>/i)[1];

class Element {
  constructor() { this.textContent = ''; this.dataset = {}; this.children = []; this.handlers = {}; }
  get firstChild() { return this.children[0] || null; }
  append(...els) { this.children.push(...els); }
  removeChild(el) { this.children.splice(this.children.indexOf(el), 1); }
  addEventListener(name, fn) { this.handlers[name] = fn; }
}
function text(el) { return [el.textContent, ...el.children.map(text)].join(' '); }
function harness() {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const requests = [];
  const timers = new Map();
  let serial = 0;
  const ctx = {
    document: { getElementById: get, createElement: () => new Element() },
    AbortController,
    fetch(url, options) {
      // Deliberately do not honor abort, modeling a completion racing
      // cancellation. The generation fence must still prevent stale display.
      return new Promise((resolve, reject) => requests.push({url, options, resolve, reject}));
    },
    setTimeout(fn, ms) { const id = ++serial; timers.set(id, {fn, ms}); return id; },
    clearTimeout(id) { timers.delete(id); },
  };
  vm.runInNewContext(script, ctx);
  return { get, requests, timers, refresh() { get('refresh').handlers.click(); } };
}
const expected = [
  '/api/a11oy/v1/evidence/graph',
  '/api/a11oy/v1/policy/decisions/feed',
  '/api/a11oy/v1/ledger',
];
function value(url, marker) {
  // All responses are synthetic local fixtures, no public/live request.
  if (url.endsWith('/evidence/graph')) return {
    schema:'szl.evidence-graph/v1', state:'OBSERVED', graph:{
      observed_at:'fixture', digest_sha256:marker, bounded:false,
      edges:[{receipt_id:marker, subject:{kind:'fixture'}, parents:[], verdict:'OBSERVED'}]
    }, execution_authority:false,
  };
  if (url.endsWith('/feed')) return {status:'REAL', count:1, verdicts:[{id:marker}]};
  return {state:'OBSERVED', chain_verified:false, receipts:[{digest:marker}]};
}
function finish(req, marker) {
  req.resolve({ok:true, json:async()=>value(req.url,marker)});
}
function flush() { return new Promise(resolve => setImmediate(resolve)); }

test('latest refresh wins even if stale requests finish after cancellation', async () => {
  const h = harness();
  assert.deepEqual(h.requests.map(r=>r.url), expected);
  h.refresh();
  assert.equal(h.requests.length,6);
  assert.ok(h.requests.slice(0,3).every(r=>r.options.signal.aborted));
  for (const r of h.requests.slice(3)) finish(r,'LATEST_SYNTHETIC');
  await flush();
  for (const r of h.requests.slice(0,3)) finish(r,'STALE_SYNTHETIC');
  await flush();
  for (const id of ['evidence-rows','decisions-rows','ledger-rows']) {
    assert.match(text(h.get(id)), /LATEST_SYNTHETIC/);
    assert.doesNotMatch(text(h.get(id)), /STALE_SYNTHETIC/);
  }
});
test('loading removes prior rows and facts; obsolete failures cannot overwrite', async () => {
  const h = harness();
  for (const r of h.requests.slice(0,3)) finish(r,'FIRST_SYNTHETIC');
  await flush();
  h.refresh();
  for (const id of ['evidence-rows','decisions-rows','ledger-rows']) {
    assert.match(text(h.get(id)), /Loading/);
    assert.doesNotMatch(text(h.get(id)), /FIRST_SYNTHETIC/);
  }
  assert.equal(h.get('evidence-facts').children.length,0);
  h.refresh();
  for (const r of h.requests.slice(6)) finish(r,'LATEST_SYNTHETIC');
  await flush();
  for (const r of h.requests.slice(3,6)) r.reject(new Error('obsolete'));
  await flush();
  assert.match(text(h.get('evidence-rows')),/LATEST_SYNTHETIC/);
  assert.doesNotMatch(text(h.get('evidence-state')),/UNAVAILABLE/);
});
test('bounded deadline fails one lane without poisoning other lanes', async () => {
  const h = harness();
  assert.ok([...h.timers.values()].every(t=>t.ms===8000));
  const timer = [...h.timers.values()][0];
  timer.fn();
  await flush();
  assert.ok(h.requests[0].options.signal.aborted);
  assert.match(text(h.get('evidence-state')), /UNAVAILABLE.*timed out/);
  assert.match(text(h.get('evidence-rows')), /UNAVAILABLE/);
  finish(h.requests[1],'DECISIONS_SYNTHETIC');
  finish(h.requests[2],'LEDGER_SYNTHETIC');
  await flush();
  assert.match(text(h.get('decisions-rows')), /DECISIONS_SYNTHETIC/);
  assert.match(text(h.get('ledger-rows')), /LEDGER_SYNTHETIC/);
  // A late resolution after deadline must not put data back.
  finish(h.requests[0],'LATE_SYNTHETIC');
  await flush();
  assert.doesNotMatch(text(h.get('evidence-rows')), /LATE_SYNTHETIC/);
});
test('deadline includes delayed JSON body, not only response headers', async () => {
  const h = harness();
  let resolveBody;
  h.requests[0].resolve({ok:true,json:()=>new Promise(resolve=>{resolveBody=resolve;})});
  await flush();
  const timer=[...h.timers.values()][0];
  timer.fn();
  await flush();
  assert.match(text(h.get('evidence-state')), /UNAVAILABLE.*timed out/);
  resolveBody(value(expected[0],'LATE_BODY_SYNTHETIC'));
  await flush();
  assert.doesNotMatch(text(h.get('evidence-rows')), /LATE_BODY_SYNTHETIC/);
});
