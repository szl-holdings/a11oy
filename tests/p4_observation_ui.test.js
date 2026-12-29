// SPDX-License-Identifier: Apache-2.0
// Observable DOM outcomes with a deterministic clock; no real network or credentials.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../console/assets/szl-release-lifecycle.js'), 'utf8');
const ORDER = ['PUBLISHED', 'RUNNING', 'EVALUATED', 'EXECUTION_AUTHORIZED', 'VERIFIED'];
function asset(budget = 1000) {
  return {asset_id: 'fixture', stale: false, rolled_back: false,
    observed_at: '2026-12-29T01:00:00Z', observation_valid_for_ms: budget,
    states: ORDER.map((name, i) => ({name, value: i === 3 ? 'AUTHORIZED' : name, tone: 'positive'}))};
}
class Element {
  constructor() { this.children = []; this.attrs = {}; this.handlers = {}; this.style = {}; this._text = ''; this.value = ''; }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  appendChild(child) { this.children.push(child); return child; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener(k, fn) { (this.handlers[k] ||= []).push(fn); }
  emit(k) { for (const fn of this.handlers[k] || []) fn({type: k}); }
}
function setup(a = asset(), delay = false) {
  let clock = 0, nextTimer = 0, respond, fetches = 0;
  const timers = new Map(), events = new Element(), doc = new Element();
  const nodes = Object.fromEntries(['load', 'host', 'banner', 'token'].map(k => [k, new Element()]));
  nodes.token.value = 'fixture-token';
  doc.readyState = 'complete';
  doc.getElementById = k => nodes[k] || null;
  doc.createElement = () => new Element();
  doc.createTextNode = text => { const el = new Element(); el.textContent = text; return el; };
  const context = {module: {exports: {}}, document: doc, AbortController, console,
    performance: {now: () => clock},
    setTimeout: (fn, ms) => { const id = ++nextTimer; timers.set(id, {fn, due: clock + ms}); return id; },
    clearTimeout: id => timers.delete(id),
    addEventListener: (k, fn) => events.addEventListener(k, fn),
    fetch: () => {
      fetches++;
      const result = {ok: true, status: 200, json: async () => ({ok: true, assets: [a]})};
      return delay ? new Promise(resolve => { respond = () => resolve(result); }) : Promise.resolve(result);
    }};
  vm.runInNewContext(source, context);
  return {nodes, doc, events, api: context.module.exports,
    click: () => nodes.load.emit('click'),
    resolve: () => respond(),
    fetches: () => fetches,
    advance: ms => { clock += ms; for (const [id, timer] of [...timers]) if (timer.due <= clock) { timers.delete(id); timer.fn(); } }};
}
function positives(el) { return Number(el.attrs['data-tone'] === 'positive') + el.children.reduce((n, c) => n + positives(c), 0); }
const flush = () => new Promise(resolve => setImmediate(resolve));
let passed = 0, failed = 0;
async function check(name, action) { try { await action(); passed++; console.log('PASS ' + name); } catch (e) { failed++; console.error('FAIL ' + name + ': ' + e.message); } }
(async () => {
  await check('fresh observation renders one verified chip', async () => {
    const e = setup(); e.click(); await flush();
    assert.equal(positives(e.nodes.host), 1);
  });
  await check('expired observation removes verification without a new request', async () => {
    const e = setup(); e.click(); await flush(); e.advance(1000);
    assert.equal(positives(e.nodes.host), 0); assert.match(e.nodes.banner.textContent, /expired/i);
    assert.equal(e.fetches(), 1); assert.match(e.nodes.host.textContent, /VERIFIED: UNKNOWN/);
  });
  await check('network time consumes the observation budget', async () => {
    const e = setup(asset(), true); e.click(); e.advance(1001); e.resolve(); await flush();
    assert.equal(positives(e.nodes.host), 0); assert.match(e.nodes.banner.textContent, /expired/i);
  });
  await check('missing budget cannot produce a verified chip', async () => {
    const a = asset(); delete a.observation_valid_for_ms;
    const e = setup(a); e.click(); await flush(); assert.equal(positives(e.nodes.host), 0);
  });
  await check('invalid budgets fail closed', async () => {
    for (const value of [0, -1, 15001, '1000', true, NaN, Infinity, 1.5]) {
      const e = setup(asset(value)); e.click(); await flush(); assert.equal(positives(e.nodes.host), 0);
    }
  });
  await check('missing timestamp fails closed', async () => {
    const a = asset(); delete a.observed_at; const e = setup(a); e.click(); await flush();
    assert.equal(positives(e.nodes.host), 0);
  });
  await check('tenant token change suppresses an older response', async () => {
    const e = setup(asset(), true); e.click(); e.nodes.token.value = 'other-fixture-token';
    e.nodes.token.emit('input'); e.resolve(); await flush(); assert.equal(positives(e.nodes.host), 0);
  });
  await check('visibility change invalidates an existing snapshot', async () => {
    const e = setup(); e.click(); await flush(); e.doc.emit('visibilitychange');
    assert.equal(positives(e.nodes.host), 0);
  });
  await check('page hide invalidates an existing snapshot', async () => {
    const e = setup(); e.click(); await flush(); e.events.emit('pagehide');
    assert.equal(positives(e.nodes.host), 0);
  });
  await check('back-forward restore invalidates an existing snapshot', async () => {
    const e = setup(); e.click(); await flush(); e.events.emit('pageshow');
    assert.equal(positives(e.nodes.host), 0);
  });
  console.log('observation UI: ' + passed + ' passed, ' + failed + ' failed');
  process.exitCode = failed ? 1 : 0;
})().catch(e => { console.error(e); process.exitCode = 1; });
