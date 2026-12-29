import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const page = readFileSync(new URL('../pages/energy-ops.html', import.meta.url), 'utf8');

// Run the page's own banner against a deterministic clock. A timer ID of zero
// must behave like any other ID, including when a later success replaces it.
function testLinkExpiry(bannerSource) {
  let now = 0;
  const timers = [];
  const classes = new Set();
  const elements = {
    'conn': { classList: { add: c => classes.add(c), remove: c => classes.delete(c) } },
    'conn-state': { textContent: '' }, 'conn-ts': { textContent: '' },
  };
  const ctx = {
    document: { getElementById: id => elements[id] },
    Date: class { toLocaleTimeString() { return String(now); } },
    setTimeout(fn, ms) { return timers.push({ fn, due: now + ms }) - 1; },
    clearTimeout(id) { timers[id] = null; },
  };
  vm.runInNewContext(bannerSource, ctx);
  function advance(ms) {
    now += ms;
    timers.forEach((timer, id) => {
      if (timer && timer.due <= now) {
        timers[id] = null;
        timer.fn();
      }
    });
  }
  function check(live, stamp) {
    assert.equal(elements['conn-state'].textContent, live ? 'LIVE' : 'NO-LIVE-DATA');
    assert.equal(classes.has('degraded'), !live);
    assert.equal(elements['conn-ts'].textContent, live ? String(stamp) : '—');
    assert.equal(timers.filter(Boolean).length, live ? 1 : 0);
  }
  ctx.markLive(false);
  check(false);
  ctx.markLive(true);
  advance(1000);
  ctx.markLive(false);
  check(true, 0);
  ctx.markLive(true);
  advance(15000);
  check(true, 1000);
  ctx.markLive(false);
  advance(999);
  check(true, 1000);
  advance(1);
  check(false);
  ctx.markLive(true);
  check(true, 17000);
  advance(16000);
  check(false);
}
const bannerStart = page.indexOf('var linkExpiry = null;');
assert.ok(bannerStart >= 0);
testLinkExpiry(page.slice(bannerStart, page.indexOf('</script>', bannerStart)));

// Bound telemetry reads so a stalled fetch also clears the last operator state.
// Leave the lifecycle POST alone. An aborted write might have been applied.
const calls = [];
const pollRead = vm.runInNewContext(
  page.slice(page.indexOf('function poll(url, opts)'), bannerStart) + '\npoll;',
  { AbortSignal: { timeout: ms => ({ ms }) }, fetch: async (_url, opts) => {
    calls.push(opts);
    throw new Error('offline fixture');
  } },
);
assert.equal((await pollRead('/read')).__error, true);
assert.equal(calls[0].signal.ms, 12000);
assert.equal(calls[0].cache, 'no-store');
await pollRead('/write', { method: 'POST', body: '{}' });
assert.equal(calls[1].signal, undefined);
assert.equal(calls[1].body, '{}');

const declaration = page.match(/function renderTodayStatus\(t\) \{[\s\S]*?\n  \}/)?.[0];
assert.ok(declaration, 'operator status renderer exists');
assert.match(page, /id="big-joules-chip">UNAVAILABLE/);
assert.match(page, /id="m-joules-chip">UNAVAILABLE/);
assert.match(page, /class="chip chip-unavailable" id="stream-chip">UNAVAILABLE/,
  'power stream must not claim a measurement before the first read');

const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, { textContent: '' });
  return elements.get(id);
}
function counter() {
  return { value: null, clear() { this.value = null; }, set(value) { this.value = value; } };
}
const mTokens = counter();
const mJobs = counter();
const mJoules = counter();
const bigJoules = counter();
const context = {
  document: { getElementById: element },
  mTokens, mJobs, mJoules, bigJoules,
  isErr: (value) => !value || value.__error === true,
  num: (value) => { const parsed = typeof value === 'number' ? value : parseFloat(value);
    return Number.isFinite(parsed) ? parsed : null; },
  setChip: (chip, label) => { chip.textContent = label; },
};
const fn = vm.runInNewContext(`(${declaration})`, context);

fn({ tokens_total: 8, jobs_done: 2, joules_measured_total: 0,
  joules_measured_label: 'UNAVAILABLE' });
assert.equal(mTokens.value, 8);
assert.equal(mJobs.value, 2);
assert.equal(mJoules.value, null);
assert.equal(bigJoules.value, null);
assert.equal(element('m-joules-chip').textContent, 'UNAVAILABLE');
assert.equal(element('big-joules-chip').textContent, 'UNAVAILABLE');

fn({ tokens_total: 9, jobs_done: 3, joules_measured_total: 12,
  joules_measured_label: 'MEASURED', attribution_verified: true,
  attribution_method: 'exclusive-job-window-v1', attribution_version: 1 });
assert.equal(mJoules.value, 12);
assert.equal(bigJoules.value, 12);
assert.equal(element('big-joules-chip').textContent, 'MEASURED');

fn({ __error: true });
assert.equal(mJoules.value, null);
assert.equal(bigJoules.value, null);
assert.equal(element('big-joules-chip').textContent, 'UNAVAILABLE');

const liveDeclaration = page.match(/function renderLive\(d\) \{[\s\S]*?\n  \}\n\n  function renderNodeCards\(/)?.[0];
assert.ok(liveDeclaration, 'live power renderer exists');
const liveElements = new Map();
function liveElement(id) {
  if (!liveElements.has(id)) {
    const classes = new Set();
    liveElements.set(id, {
      textContent: '',
      classList: {
        add: (name) => classes.add(name),
        remove: (name) => classes.delete(name),
        toggle: (name, enabled) => enabled ? classes.add(name) : classes.delete(name),
        contains: (name) => classes.has(name),
      },
    });
  }
  return liveElements.get(id);
}
const samples = [];
const gaugeReads = [];
const liveContext = {
  document: { getElementById: liveElement },
  isErr: context.isErr,
  num: context.num,
  setChip: context.setChip,
  markLive: () => {},
  gTotal: { set: (watts, available) => gaugeReads.push({ watts, available }) },
  fmt: (value, decimals) => value.toFixed(decimals),
  esc: String,
  pushSample: (watts, offline) => samples.push({ watts, offline }),
  renderNodeCards: () => {},
};
const renderLive = vm.runInNewContext(
  `(${liveDeclaration.replace(/\n\n  function renderNodeCards\($/, '')})`, liveContext);

const qualified = {
  label: 'MEASURED', watts_label: 'MEASURED', joules_label: 'MEASURED',
  meter_status: 'ok', total_watts: 100, total_joules: 5, exporter: 'NVML', nodes: [],
};
renderLive(qualified);
assert.equal(samples.at(-1).offline, false, 'successful ok meter must not become offline');
assert.equal(samples.at(-1).watts, 100);
assert.equal(gaugeReads.at(-1).available, true);
assert.equal(liveElement('stream-chip').textContent, 'MEASURED');
assert.equal(liveElement('gauge-total-val').textContent, '100.0');

renderLive({ ...qualified, label: 'UNAVAILABLE', joules_label: 'UNAVAILABLE',
  total_watts: 80, total_joules: null });
assert.equal(samples.at(-1).offline, false, 'valid power remains visible without joules');
assert.equal(samples.at(-1).watts, 80);
assert.equal(liveElement('stream-chip').textContent, 'MEASURED');
assert.match(liveElement('gauge-total-sub').textContent, /Σ joules —/);
assert.equal(liveElement('stream-note').textContent, 'on-box NVML power, live');

renderLive({ ...qualified, watts_label: 'UNAVAILABLE' });
assert.equal(samples.at(-1).offline, true, 'unqualified watts must not be graphed');
assert.equal(liveElement('stream-chip').textContent, 'UNAVAILABLE');

renderLive({ ...qualified, meter_status: 'http-530' });
assert.equal(samples.at(-1).offline, true, 'failed meter read must fail closed');
assert.equal(liveElement('stream-chip').textContent, 'UNAVAILABLE');
assert.equal(liveElement('gauge-total-val').textContent, '—');
renderLive({ __error: true, status: 530 });
assert.equal(samples.at(-1).offline, true, 'failed API fetch must fail closed');
assert.equal(gaugeReads.at(-1).available, false);
console.log('energy ops downgrade and attribution truth: ok');

// Exercise the same poll and DOM updates as the page, without a browser or a POST.
const controls = page.slice(page.indexOf('  var running = null;'), page.indexOf('  // ===== LEDGER:'));
assert.match(controls, /function refreshStatus/);
assert.equal(page.split('poll(API + "/energy/operator/status")').length - 1, 1);
function mockNode() {
  return {
    children: [], textContent: '', classList: { add() {}, remove() {} },
    setAttribute() {}, addEventListener() {},
    appendChild(child) { this.children.push(child); },
    set innerHTML(html) { this.children = []; this.html = html; },
  };
}
const dom = new Map();
function get(id) {
  if (!dom.has(id)) dom.set(id, mockNode());
  return dom.get(id);
}
const queue = [];
let totals;
const dashboard = {
  document: { getElementById: get, createElement: mockNode },
  API: '/api/a11oy/v1', isErr: context.isErr, esc: String, markLive() {},
  renderTodayStatus(d) { totals = d; },
  poll(url) {
    assert.equal(url, '/api/a11oy/v1/energy/operator/status');
    return new Promise(resolve => queue.push(resolve));
  },
};
const refresh = vm.runInNewContext(controls + '\nrefreshStatus;', dashboard);
async function show(d) {
  const pending = refresh();
  queue.shift()(d);
  await pending;
}
const name = 'Sovereign GPU 1';
const blocked = {
  running: true, jobs_done: 0, node_status: { [name]: 'DEGRADED' },
  catalog_blocks: [
    { node: name, kind: 'embed', reason: 'model_not_advertised' },
    { node: name, kind: 'generate', reason: 'catalog_unavailable' },
    { node: 'other', kind: 'generate', reason: 'model_not_advertised' },
  ],
  dispatch_failures: [{ node: name, kind: 'generate', reason: 'do-not-display' }],
};
const notes = () => get('nodes').children[0].children.map(node => node.textContent);
const oldRequest = refresh();
const delayed = queue.shift();
await show(blocked);
assert.equal(get('run-text').textContent, 'Operator running');
assert.equal(totals, blocked);
assert.deepEqual(notes(), [
  'Generation skipped · catalog unavailable', 'Generation · last request failed',
  'Embedding skipped · model absent',
]);
delayed({ running: false });
await oldRequest;
assert.equal(totals, blocked, 'a late poll must not rewind operator state');
await show({ running: true, node_status: blocked.node_status,
  lung_probe: { [name]: { reason: 'metered_endpoint_excluded' } } });
assert.deepEqual(notes(), ['Metered endpoint excluded']);
await show({ running: false, node_status: { A: 'idle', B: 'idle', C: 'idle' },
  lung_probe: {
    A: { reachable: false, reason: 'redirect_refused' },
    B: { reachable: false, reason: 'dns_failure' },
    C: { reachable: false, reason: 'metered_endpoint_excluded' },
    unrelated: { reachable: true, reason: 'ok' },
  } });
assert.equal(get('probe-detail').textContent, 'Last probes · 0 reached · 2 failed · 1 excluded');
assert.match(notes()[0], /Redirect refused/);
for (const [reason, message] of [
  ['auth_refused', /Authorization refused/], ['access_configuration_error', /check preflight/],
  ['timeout', /timed out/], ['<do-not-display>', /^Probe failed$/],
]) {
  await show({ running: true, node_status: { A: 'idle', B: 'idle', C: 'idle' },
    lung_probe: { A: { reachable: false, reason }, B: { reachable: true, reason: 'ok' } } });
  assert.match(notes()[0], message);
  assert.equal(get('probe-detail').textContent, 'Last probes · 1 reached · 1 failed · 1 unknown');
}
await show({ running: true, stub_mode: true, node_status: blocked.node_status });
assert.match(get('probe-detail').textContent, /Sample mode/);
assert.match(get('run-text').textContent, /sample mode/);
assert.deepEqual(notes(), [], 'last poll diagnostics must clear');
for (const invalid of [{ __error: true }, {}, { running: true, nodes_degraded: 'bad' }]) {
  await show(invalid);
  assert.equal(get('nodes').children.length, 0);
  assert.equal(get('probe-detail').textContent, '');
  assert.equal(totals, null);
  assert.equal(get('play').disabled, true);
}
await show({ running: false });
assert.equal(get('play').disabled, false);
assert.equal(get('run-text').textContent, 'Operator stopped');
console.log('operator polling and dispatch diagnostics passed');

// Test the route display with the real page code, including out-of-order reads.
{
  const source = page.slice(page.indexOf('  var routeLabels ='), page.indexOf('  // ---- poll loop ---'));
  assert.match(page, /function tickSlow\(\) \{[^}]*refreshRoute\(\)/);
  const controls = new Map();
  for (const id of ['route-label', 'route-time', 'route-help']) {
    assert.ok(page.includes('id="' + id + '"'));
    controls.set(id, {});
  }
  const pending = [];
  const timers = new Map();
  let id = 0;
  const now = Date.parse('2026-12-01T12:00:00Z');
  const ctx = vm.createContext({
    API: '/api/a11oy/v1', Date: class extends Date { static now() { return now; } },
    document: { getElementById: key => controls.get(key) },
    setTimeout(fn, delay) { timers.set(id, { fn, delay }); return id++; },
    clearTimeout(key) { timers.delete(key); },
    poll(url, opts) {
      assert.equal(url, '/api/a11oy/v1/energy/operator/blackwell-route');
      assert.equal(opts, undefined);
      return new Promise(resolve => pending.push(resolve));
    },
  });
  vm.runInContext(source, ctx);
  const good = { schema: 'szl.blackwell-route/v1', result: 'ROUTE_MATCH_ONLY', checked_at: '2026-12-01T11:59:59.123456Z' };
  const code = patch => ctx.projectRoute({ ...good, ...patch }, now);
  for (const result of ['ROUTE_MATCH_ONLY', 'MODEL_ID_MISSING', 'MODEL_ID_INVALID',
    'PRIVATE_ROUTE_UNAVAILABLE', 'ROUTE_MODEL_MISMATCH']) assert.equal(code({ result }), result);
  for (const patch of [{ result: 'constructor' }, { result: ['ROUTE_MATCH_ONLY'] }, { result: 'READY' },
    { extra: 'hidden' }, { schema: 'unknown' }, { checked_at: '2026-02-30T12:00:00Z' },
    { checked_at: '2026-12-01T12:00:01Z' }, { checked_at: 'bad' }]) assert.equal(code(patch), 'unavailable');
  assert.equal(code({ checked_at: '2026-12-01T11:57:59Z' }), 'stale');
  const label = controls.get('route-label');
  async function show(data) {
    const done = ctx.refreshRoute();
    pending.pop()(data);
    await done;
  }
  await show(good);
  assert.equal(label.textContent, 'Catalog match only');
  assert.equal(controls.get('route-time').textContent, '11:59:59 UTC');
  assert.equal(timers.get(0).delay, 20000);
  const late = ctx.refreshRoute();
  await show({ ...good, result: 'MODEL_ID_MISSING' });
  pending.pop()(good);
  await late;
  assert.equal(label.textContent, 'Model ID missing');
  assert.equal(controls.get('route-help').hidden, false);
  assert.equal(timers.has(0), false);
  await show({ __error: true });
  assert.equal(timers.size, 0);
  assert.equal(label.textContent, 'Check unavailable');
  assert.equal(controls.get('route-time').textContent, '');
  assert.equal(controls.get('route-help').hidden, true);
  await show({ ...good, checked_at: '2026-12-01T11:58:00Z' });
  const [expiry] = timers.values();
  assert.equal(expiry.delay, 1);
  expiry.fn();
  assert.equal(label.textContent, 'Check expired');
}

// Start the complete operator script. Extracting functions alone cannot detect
// references crossing the page's separate telemetry and operator closures.
{
  const tick = page.indexOf('function tickSlow()');
  const start = page.lastIndexOf('<script>', tick);
  const end = page.indexOf('</script>', tick);
  assert.ok(start >= 0 && start < tick && end > tick);
  const script = page.slice(start + '<script>'.length, end);
  const reads = [];
  const intervals = new Map();
  const api = '/api/a11oy/v1';
  vm.runInNewContext(script, {
    API: api, REDUCED: true,
    document: { getElementById: () => ({ addEventListener() {} }) },
    setInterval(fn, ms) { intervals.set(ms, fn); },
    poll(url, opts) {
      assert.equal(opts, undefined);
      reads.push(url);
      return new Promise(() => {});
    },
  });
  assert.deepEqual([...intervals.keys()], [3000, 8000]);
  intervals.get(3000)();
  intervals.get(8000)();
  for (const path of ['/energy/operator/status', '/energy/ledger', '/energy/projection?window=running',
    '/harvest/posture', '/energy/operator/blackwell-route']) {
    assert.equal(reads.filter(url => url === api + path).length, 2, path);
  }
}

// The chart should fit the content box at both phone and desktop widths.
{
  const source = page.match(/function chartWidth\(\) \{[^}]+\}/)?.[0];
  assert.ok(source);
  const chartEl = { clientWidth: 258 };
  const width = vm.runInNewContext('(' + source + ')', { chartEl });
  assert.equal(width(), 258);
  chartEl.clientWidth = 302;
  assert.equal(width(), 302);
  chartEl.clientWidth = 1100;
  assert.equal(width(), 1100);
}
