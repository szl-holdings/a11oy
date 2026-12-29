// SPDX-License-Identifier: Apache-2.0
// node --test tests/blackwell_holo.test.mjs
import { strict as assert } from 'node:assert';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const read = (path) => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const html = read('static/3d/blackwell.html');
const script = html.split('<script>')[1].split('</script>')[0];
const dom = new Map();
const getElementById = (id) => {
  if (!dom.has(id)) dom.set(id, { getContext: () => null });
  return dom.get(id);
};
let request;
const requests = [];
const { inspect, specs, utcKey, read: fetchEvidence } = runInNewContext(
  script.slice(0, script.indexOf('new ResizeObserver')) + '\n({ inspect, specs, utcKey, read });',
  {
    document: { getElementById },
    location: { protocol: 'https:', origin: 'https://example.test' },
    URL,
    fetch(url, options) {
      requests.push({ url, options });
      return request(url);
    },
  },
  { timeout: 1500 },
);
const stamp = (ago = 0) => new Date(Date.now() - ago).toISOString();

function fixture() {
  // Synthetic response fields used only in this test.
  const m = {
    ok: true, service: 'a11oy.frontier.manifest', endpoint: 'frontier/manifest',
    timestamp_utc: stamp(),
    capabilities: specs.map(([name]) => ({
      name,
      operational_readiness: { ready: true, state: 'READY', reasons: [], source_reachable: true },
      operational_evidence: { satisfied: true },
    })),
  };
  Object.assign(m.capabilities[0], {
    running: true, label: 'MEASURED', measurement_scope: 'BOUNDED_METER_WINDOW',
    jobs_done: 2, gpu_nodes_reachable: 1, window_measured_jobs: 1, window_joules_measured_total: 17.25,
    window_age_s: 1, window_max_age_s: 900, window_observed_at: m.timestamp_utc,
    last_window_measured_at: new Date(Date.parse(m.timestamp_utc) - 1000).toISOString(),
    window_expires_at: new Date(Date.parse(m.timestamp_utc) + 899000).toISOString(),
  });
  const r = {
    evidence_class: 'MEASURED', verified: true, fresh: true, bounded: true,
    observed_at: stamp(), model_id: 'fixture', model_digest_sha256: 'a'.repeat(64), receipt_sha256: 'b'.repeat(64),
  };
  const n = {
    node_id: 'blackwell-primary', kind: 'sovereign-gpu', sovereign: true,
    configuration: { value: true }, state: 'QUALIFIED', ready: true, inference_receipt: r,
    reachability: { value: true, evidence_class: 'MEASURED', observed_at: stamp() },
  };
  const p = {
    generated_at: stamp(), schema_version: 'szl.compute-pool/v1',
    source_surface: 'szl_backend_hardening.probe_fabric_pool', receipt_freshness_seconds: 300,
    counts: { declared: 1, configured: 1, reachable: 1, discovered: 1, qualified: 1, serving: 0, ready: 1 },
    nodes: [n],
  };
  return { m, p, n, r };
}

test('Energy 3D links to the packaged viewer and reads stay on origin', () => {
  assert.match(read('web/energy-3d.html'), /href="\/static\/3d\/blackwell\.html"/);
  assert.ok(read('Dockerfile').includes('COPY static/3d/ ./static/3d/'));
  assert.equal(dom.get('manifest').href, 'https://example.test/api/a11oy/v1/frontier/manifest');
  assert.equal(dom.get('pool').href, 'https://example.test/api/a11oy/v1/compute-pool/v1');
});

test('fetch only accepts direct responses from the serving origin', async () => {
  const valid = (url) => ({
    ok: true, url, redirected: false, headers: { get: () => 'application/json' }, json: () => 'read',
  });
  request = valid;
  assert.equal(await fetchEvidence('manifest'), 'read');
  assert.equal(requests[0].options.mode, 'same-origin');
  assert.equal(requests[0].options.credentials, 'omit');
  assert.equal(requests[0].options.cache, 'no-store');
  assert.equal(requests[0].options.redirect, 'error');
  request = (url) => ({ ...valid(url), redirected: true });
  await assert.rejects(fetchEvidence('pool'), /Unverified response/);
  request = () => valid('https://other.test/api');
  await assert.rejects(fetchEvidence('manifest'), /Unverified response/);
  const pool = dom.get('pool');
  const original = pool.href;
  try {
    pool.href = 'https://other.test/api';
    await assert.rejects(fetchEvidence('pool'), /Unverified response/);
    assert.equal(requests.length, 3);
  } finally {
    pool.href = original;
  }
});

test('expiry follows the oldest measured transport even on a new response', () => {
  const { m, p, n } = fixture();
  n.reachability.observed_at = stamp(90000);
  assert.equal(Date.parse(inspect(m, p).expires_at), Date.parse(n.reachability.observed_at) + 120000);
});

test('a 29-second gap preserves the earlier expiry, while a 31-second gap fails', () => {
  const { m, p } = fixture();
  m.timestamp_utc = new Date(Date.parse(p.generated_at) - 29000).toISOString();
  m.capabilities[0].window_observed_at = m.timestamp_utc;
  m.capabilities[0].last_window_measured_at = new Date(Date.parse(m.timestamp_utc) - 1000).toISOString();
  assert.equal(Date.parse(inspect(m, p).expires_at), Date.parse(m.timestamp_utc) + 120000);
  m.timestamp_utc = new Date(Date.parse(p.generated_at) - 31000).toISOString();
  assert.throws(() => inspect(m, p), /Unverified response/);
});

test('even five passes and a qualifying receipt do not authorize a release', () => {
  const { m, p } = fixture();
  const result = inspect(m, p);
  assert.equal(result.pool.node, 'Qualified');
  assert.equal(result.checks.filter((c) => c.ready).length, 5);
  assert.equal(result.release_authorized, false);
  assert.ok(!JSON.stringify(result).includes('fixture'));
});

test('transport without credentials is not configured reachability or Blackwell enrollment', () => {
  const { m, p, n } = fixture();
  Object.assign(n, { node_id: 'example', ready: false, state: 'DECLARED', inference_receipt: {} });
  n.configuration.value = false;
  Object.assign(p.counts, { configured: 0, reachable: 0, discovered: 0, qualified: 0, ready: 0 });
  const result = inspect(m, p);
  assert.equal(result.pool.node, 'Absent');
  assert.equal(result.pool.reachable, 0);
});

test('inventory alone cannot qualify the GPU and untrusted detail never enters exports', () => {
  const { m, p, n } = fixture();
  Object.assign(n, { ready: false, state: 'REACHABLE', inference_receipt: {} });
  Object.assign(p.counts, { discovered: 0, qualified: 0, ready: 0 });
  Object.assign(m.capabilities[0].operational_readiness, {
    ready: false, state: 'NOT_READY', reasons: ['hidden detail'],
  });
  const result = inspect(m, p);
  assert.equal(result.pool.node, 'Reachable');
  assert.equal(result.pool.qualified, 0);
  assert.equal(result.checks[0].ready, false);
  assert.ok(!JSON.stringify(result).includes('hidden detail'));
});

for (const [name, mutate] of Object.entries({
  'receipt from after the pool snapshot': ({ m, p, r }) => {
    p.generated_at = m.timestamp_utc = stamp(65000);
    p.nodes[0].reachability.observed_at = p.generated_at;
    r.observed_at = stamp();
  },
  'probe from after the pool snapshot': ({ m, p, n, r }) => {
    p.generated_at = m.timestamp_utc = r.observed_at = stamp(65000);
    n.reachability.observed_at = stamp();
  },
  'unconfigured serving node': ({ n }) => n.configuration.value = false,
  'duplicate node': ({ p, n }) => p.nodes.push(n),
  'wrong node class': ({ n }) => n.sovereign = false,
  'malformed counters': ({ p }) => p.counts.ready = '1',
  'stale pool cache': ({ n }) => n.reachability.observed_at = stamp(130000),
  'misaligned samples': ({ p }) => p.generated_at = stamp(45000),
  'future sample': ({ p }) => p.generated_at = stamp(-70000),
  'stale receipt': ({ r }) => r.observed_at = stamp(310000),
  'unbounded receipt': ({ r }) => r.bounded = false,
  'unverified receipt': ({ r }) => r.verified = false,
  'missing digest': ({ r }) => delete r.model_digest_sha256,
  'missing check': ({ m }) => m.capabilities.pop(),
  'duplicate check': ({ m }) => m.capabilities.push(m.capabilities[0]),
  'unsatisfied ready check': ({ m }) => m.capabilities[0].operational_evidence.satisfied = false,
})) {
  test('rejects ' + name, () => {
    const data = fixture();
    mutate(data);
    assert.throws(() => inspect(data.m, data.p), /Unverified response/);
  });
}

test('operator evidence expires before either fetched envelope and never bills the shared GPU', () => {
  const { m, p } = fixture();
  const operator = m.capabilities[0];
  operator.window_max_age_s = 9;
  operator.window_expires_at = new Date(Date.parse(operator.window_observed_at) + 8000).toISOString();
  const result = inspect(m, p);
  assert.equal(result.expires_at, operator.window_expires_at);
  assert.match(result.checks[0].reading, /2 jobs · 1 metered window\. Whole-GPU/);
  assert.ok(!JSON.stringify(result).includes('17.25'));
  assert.equal(result.release_authorized, false);
});

test('a stopped operator is visible even if the network is healthy', () => {
  const { m, p } = fixture();
  const operator = m.capabilities[0];
  Object.assign(operator, { running: false, jobs_done: 0, window_measured_jobs: 0 });
  Object.assign(operator.operational_readiness, {
    state: 'NOT_READY', ready: false, reasons: ['operator_stopped'],
  });
  const data = inspect(m, p);
  assert.match(data.checks[0].reading, /^Stopped/);
  assert.equal(data.checks[0].ready, false);
  assert.equal(data.pool.node, 'Qualified');
});

for (const [key, value] of Object.entries({
  window_max_age_s: 0, window_expires_at: 'bad', window_age_s: 901,
  window_observed_at: null, running: false, gpu_nodes_reachable: 0,
  window_measured_jobs: true, measurement_scope: 'SAMPLE',
})) {
  test('rejects a ready operator with invalid ' + key, () => {
    const { m, p } = fixture();
    m.capabilities[0][key] = value;
    assert.throws(() => inspect(m, p), /Unverified response/);
  });
}

test('reported age shortens a later declared meter deadline', () => {
  const { m, p } = fixture();
  const op = m.capabilities[0];
  const t = Date.parse(op.window_observed_at);
  op.last_window_measured_at = new Date(t - 1000).toISOString();
  op.window_max_age_s = 40;
  op.window_age_s = 34;
  op.window_expires_at = new Date(t + 39000).toISOString();
  const result = inspect(m, p);
  assert.equal(Date.parse(result.expires_at), t + 6000);
  assert.equal(result.release_authorized, false);
});

// Use an independent DOM and fake timer queue, leaving the existing viewer tests unchanged.
function routePanel(fetch) {
  const nodes = new Map();
  const document = {
    getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, { getContext: () => null, dataset: {} });
      return nodes.get(id);
    },
  };
  let now = Date.now();
  const api = runInNewContext(
    script.slice(0, script.indexOf('new ResizeObserver')) +
      '\n({ refreshRoute, snapshot, validateRoute, expireRoute });',
    {
      document, location: { origin: 'https://example.test', protocol: 'https:' }, fetch, URL,
      AbortController, setTimeout: () => 1, clearTimeout() {},
      Date: class extends Date { static now() { return now; } },
    },
    { timeout: 1500 },
  );
  return { ...api, nodes, advance(ms) { now += ms; } };
}
const routeResponse = (url, result, checked_at = stamp()) => ({
  url, ok: true, redirected: false, headers: { get: () => 'application/json' },
  json: () => ({ schema: 'szl.blackwell-route/v1', result, checked_at, model: 'omit-private-id' }),
});

test('Space route selection stays distinct from pool and never grants release authority', async () => {
  const { m, p } = fixture();
  const data = inspect(m, p);
  const panel = routePanel((url, options) => {
    assert.equal(url, 'https://example.test/api/a11oy/v1/energy/operator/blackwell-route');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.redirect, 'error');
    assert.equal(options.cache, 'no-store');
    return routeResponse(url, 'ROUTE_MATCH_ONLY');
  });
  await panel.refreshRoute();
  const exported = panel.snapshot(data);
  assert.equal(exported.route_configuration.result, 'ROUTE_MATCH_ONLY');
  assert.equal(exported.release_authorized, false);
  assert.ok(!JSON.stringify(exported).includes('omit-private-id'));
  assert.equal(panel.snapshot({ ...data, pool_at: stamp(65000) }).route_configuration, null);
  panel.advance(121000);
  panel.expireRoute();
  assert.equal(panel.nodes.get('routeState').textContent, 'Unverified');
  assert.equal(panel.snapshot(data).route_configuration, null);
});

test('old route response cannot overwrite a newer mismatch', async () => {
  let resolve;
  const panel = routePanel((url) => {
    if (!resolve) return new Promise((done) => { resolve = () => done(routeResponse(url, 'ROUTE_MATCH_ONLY')); });
    return routeResponse(url, 'ROUTE_MODEL_MISMATCH');
  });
  const older = panel.refreshRoute();
  await panel.refreshRoute();
  resolve();
  await older;
  assert.equal(panel.nodes.get('routeState').textContent, 'Model mismatch');
});

test('missing configuration, malformed payload and transport failure stay distinct', async () => {
  let send = (url) => routeResponse(url, 'MODEL_ID_MISSING');
  const panel = routePanel((url) => send(url));
  await panel.refreshRoute();
  assert.equal(panel.nodes.get('routeState').textContent, 'Not configured');
  const { m, p } = fixture();
  const data = inspect(m, p);
  for (send of [
    (url) => routeResponse(url, 'unknown value'),
    (url) => routeResponse(url, 'ROUTE_MATCH_ONLY', stamp(121000)),
    (url) => routeResponse(url, 'ROUTE_MATCH_ONLY', stamp(-60000)),
    (url) => ({ ...routeResponse(url, 'ROUTE_MATCH_ONLY'), redirected: true }),
    () => routeResponse('https://other.test', 'ROUTE_MATCH_ONLY'),
    () => { throw Error('unavailable'); },
  ]) {
    await panel.refreshRoute();
    assert.equal(panel.nodes.get('routeState').textContent, 'Unverified');
    const result = panel.snapshot(data);
    assert.equal(result.route_configuration, null);
    assert.equal(result.pool.node, 'Qualified');
  }
});

// Drive the shipped handlers with a manually advanced clock. The fetch stub
// deliberately ignores cancellation so the deadline must stand on its own.
function deadlineViewer(location = { protocol: 'https:', origin: 'https://example.test' }) {
  let wall = Date.now();
  let elapsed = 0;
  const timers = new Map();
  const nodes = new Map();
  const pending = [];
  const routes = [];
  const snapshots = [];
  const element = () => ({
    dataset: {},
    getContext: () => null,
    getBoundingClientRect: () => ({ width: 0, height: 0 }),
    classList: { toggle(_key, value) { this.active = value; } },
    append() {}, replaceChildren() {}, click() {}, querySelectorAll: () => [],
  });
  function get(id) {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  }
  class SnapshotURL extends URL {
    static createObjectURL(blob) {
      snapshots.push(blob);
      return 'blob:fixture';
    }
  }
  const context = {
    document: { getElementById: get, createElement: element, createTextNode: (s) => s, addEventListener() {} },
    window: { addEventListener() {} },
    location,
    ResizeObserver: class { observe() {} },
    devicePixelRatio: 1, AbortController, URL: SnapshotURL, Blob,
    Date: class extends Date { static now() { return wall; } },
    performance: { now: () => elapsed },
    setTimeout(fn, delay) { timers.set(fn, delay); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    fetch(url, options) {
      const queue = url.endsWith('/blackwell-route') ? routes : pending;
      return new Promise((resolve) => queue.push({
        url, options, signal: options.signal,
        finish: (data) => resolve({
          ok: true, url, redirected: false,
          headers: { get: () => 'application/json' },
          json: async () => data,
        }),
      }));
    },
  };
  return {
    loaded: runInNewContext(script, context, { timeout: 1500 }),
    get, pending, routes, snapshots,
    advance(ms, wallMs = ms) { elapsed += ms; wall += wallMs; },
    deadline(budget = 18000) {
      const active = [...timers].filter(([, delay]) => delay === budget);
      assert.equal(active.length, 1);
      active[0][0]();
    },
  };
}

test('an expired meter reading disables export even before its timer fires', async () => {
  const h = deadlineViewer();
  const { m, p } = fixture();
  const op = m.capabilities[0];
  op.window_max_age_s = 9;
  op.window_expires_at = new Date(Date.parse(op.window_observed_at) + 8000).toISOString();
  h.routes[0].finish(null);
  h.pending[0].finish(m);
  h.pending[1].finish(p);
  await h.loaded;
  h.get('save').onclick();
  assert.equal(h.snapshots.length, 1);
  h.advance(9000);
  h.get('save').onclick();
  assert.equal(h.snapshots.length, 1);
  assert.equal(h.get('save').disabled, true);
  assert.equal(h.get('poolState').textContent, 'Unknown');
  assert.match(h.get('notice').textContent, /expired/);
});

for (const [protocol, origin] of [
  ['file:', 'null'], ['data:', 'null'], ['https:', 'null'], ['blob:', 'https://example.test'],
]) {
  test('offline viewer on ' + protocol + ' ' + origin + ' has no requests, links, or exports', async () => {
    const h = deadlineViewer({ protocol, origin });
    assert.equal(h.routes.length + h.pending.length, 0);
    await h.loaded;
    await h.get('reload').onclick();
    h.get('save').onclick();
    assert.equal(h.routes.length + h.pending.length, 0);
    assert.equal(h.snapshots.length, 0);
    for (const id of ['back', 'manifest', 'pool']) assert.equal(h.get(id).href, undefined);
    assert.equal(h.get('save').disabled, true);
    assert.equal(h.get('reload').disabled, true);
    assert.equal(h.get('stamp').textContent, 'Unverified');
    assert.equal(h.get('routeState').textContent, 'Unverified');
    assert.equal(h.get('routeState').dataset.match, 'false');
    assert.doesNotMatch(h.get('routeMsg').textContent, /refresh/i);
    assert.match(h.get('notice').textContent, /Open this view/);
  });
}

for (const origin of ['https://example.test', 'http://localhost:8080']) {
  test('hosted viewer checks all three sources and clears stale exports on ' + origin, async () => {
    const h = deadlineViewer(new URL(origin));
    const { m, p } = fixture();
    assert.equal(h.get('back').href, origin + '/energy-3d');
    const requests = [...h.routes, ...h.pending];
    assert.deepEqual(requests.map((r) => r.url), [
      origin + '/api/a11oy/v1/energy/operator/blackwell-route',
      origin + '/api/a11oy/v1/frontier/manifest', origin + '/api/a11oy/v1/compute-pool/v1',
    ]);
    for (const { options } of requests) {
      assert.equal(options.mode, 'same-origin');
      assert.equal(options.credentials, 'omit');
      assert.equal(options.redirect, 'error');
      assert.equal(options.cache, 'no-store');
      assert.equal(options.referrerPolicy, 'no-referrer');
    }
    h.routes[0].finish({ schema: 'szl.blackwell-route/v1', result: 'ROUTE_MATCH_ONLY', checked_at: stamp() });
    h.pending[0].finish(m);
    h.pending[1].finish(p);
    await h.loaded;
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(h.get('poolState').textContent, 'Qualified');
    assert.equal(h.get('routeState').dataset.match, 'true');
    assert.equal(h.get('save').disabled, false);

    const retry = h.get('reload').onclick();
    assert.equal(h.get('save').disabled, true);
    assert.equal(h.get('routeState').dataset.match, 'false');
    h.routes[1].finish(null);
    h.pending[2].finish(m);
    h.pending[3].finish(null);
    await retry;
    await new Promise((resolve) => setImmediate(resolve));
    h.get('save').onclick();
    assert.equal(h.snapshots.length, 0);
    assert.equal(h.get('save').disabled, true);
    assert.equal(h.get('poolState').textContent, 'Unknown');
    assert.equal(h.get('routeState').textContent, 'Unverified');
    assert.equal(h.get('reload').disabled, false);
  });
}

test('counts keep serving separate and never attribute a peer receipt to Blackwell', async () => {
  for (const target of ['qualified', 'peer', 'serving']) {
    const { m, p, n } = joined();
    if (target === 'serving') {
      n.state = 'SERVING';
      p.counts.serving = 1;
    } else if (target === 'peer') {
      p.nodes.push({ ...n, node_id: 'peer', state: 'SERVING' });
      for (const key of Object.keys(p.counts)) p.counts[key]++;
    }
    const h = deadlineViewer();
    h.pending[0].finish(m);
    h.pending[1].finish(p);
    await h.loaded;
    const node = target === 'serving' ? 'Serving' : 'Qualified';
    assert.equal(h.get('poolState').textContent, node);
    assert.equal(h.get('poolState').classList.active, target === 'serving');
    assert.equal(h.get('qualified').textContent, p.counts.qualified);
    assert.equal(h.get('serving').textContent, p.counts.serving);
    h.get('save').onclick();
    const saved = JSON.parse(await h.snapshots[0].text());
    assert.equal(saved.pool.node, node);
    assert.equal(saved.pool.serving, p.counts.serving);
    assert.equal(saved.release_authorized, false);
    h.advance(121000);
    h.get('save').onclick();
    assert.equal(h.snapshots.length, 1);
    assert.equal(h.get('serving').textContent, '—');
    assert.equal(h.get('save').disabled, true);
  }
});

test('an uncooperative reader cannot block retry or overwrite the next snapshot', async () => {
  const h = deadlineViewer();
  const first = fixture();
  first.n.state = 'SERVING';
  first.p.counts.serving = 1;
  h.advance(18000);
  h.deadline();
  await h.loaded;
  assert.equal(h.pending.length, 2);
  assert.ok(h.pending.every((r) => r.signal.aborted));
  assert.match(h.get('notice').textContent, /timed out/);
  assert.equal(h.get('reload').disabled, false);
  h.get('save').onclick();
  assert.equal(h.snapshots.length, 0);
  const second = fixture();
  const retry = h.get('reload').onclick();
  h.pending[2].finish(second.m);
  h.pending[3].finish(second.p);
  await retry;
  h.pending[0].finish(first.m);
  h.pending[1].finish(first.p);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.get('poolState').textContent, 'Match unconfirmed');
  assert.equal(h.get('node').textContent, 'Qualified');
  assert.equal(h.get('serving').textContent, 0);
  assert.equal(h.get('save').disabled, false);
});

test('timer delay, wall clock rollback and suspension cannot revive late evidence', async () => {
  for (const [elapsed, wall] of [[18000, 18000], [18001, -1000], [1000, 18001]]) {
    const h = deadlineViewer();
    const { m, p } = fixture();
    h.pending[0].finish(m);
    h.advance(elapsed, wall);
    h.pending[1].finish(p);
    await h.loaded;
    assert.match(h.get('notice').textContent, /timed out/);
    assert.equal(h.get('poolState').textContent, 'Unknown');
    assert.equal(h.get('save').disabled, true);
    assert.equal(h.get('reload').disabled, false);
  }
});

test('route timeout leaves pool evidence usable but cannot enter a later export', async () => {
  const h = deadlineViewer();
  const { m, p } = fixture();
  assert.equal(h.routes.length, 1);
  h.advance(4000);
  h.deadline(4000);
  h.pending[0].finish(m);
  h.pending[1].finish(p);
  await h.loaded;
  assert.equal(h.routes[0].signal.aborted, true);
  assert.equal(h.get('routeState').textContent, 'Unverified');
  h.routes[0].finish({ schema: 'szl.blackwell-route/v1', result: 'ROUTE_MATCH_ONLY', checked_at: stamp() });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.get('routeState').textContent, 'Unverified');
  assert.equal(h.get('poolState').textContent, 'Match unconfirmed');
  assert.equal(h.get('node').textContent, 'Qualified');
  h.get('save').onclick();
  const saved = JSON.parse(await h.snapshots[0].text());
  assert.equal(saved.pool.serving, 0);
  assert.equal(saved.route_configuration, null);
  assert.equal(saved.release_authorized, false);
});

test('route configuration can expire independently of a healthy pool', async () => {
  const h = deadlineViewer();
  const { m, p } = fixture();
  h.routes[0].finish({ schema: 'szl.blackwell-route/v1', result: 'ROUTE_MATCH_ONLY', checked_at: stamp(20000) });
  h.pending[0].finish(m);
  h.pending[1].finish(p);
  await h.loaded;
  await new Promise((resolve) => setImmediate(resolve));
  h.get('save').onclick();
  const first = JSON.parse(await h.snapshots[0].text());
  assert.equal(first.route_configuration.result, 'ROUTE_MATCH_ONLY');
  assert.equal(first.pool.serving, 0);
  h.advance(105000);
  h.get('save').onclick();
  const second = JSON.parse(await h.snapshots[1].text());
  assert.equal(h.get('routeState').textContent, 'Unverified');
  assert.equal(second.route_configuration, null);
  assert.equal(second.pool.node, 'Qualified');
  assert.equal(second.release_authorized, false);
});

test('late configuration and refresh cannot carry an older export into a new request', async () => {
  const h = deadlineViewer();
  const { m, p } = fixture();
  // Resolve both sources before testing the snapshot. Hold the timeout callback
  // back to check the independent deadline after the route body is parsed.
  h.advance(4001);
  h.routes[0].finish({ schema: 'szl.blackwell-route/v1', result: 'ROUTE_MATCH_ONLY', checked_at: stamp() });
  h.pending[0].finish(m);
  h.pending[1].finish(p);
  await h.loaded;
  await new Promise((resolve) => setImmediate(resolve));
  h.get('save').onclick();
  const saved = JSON.parse(await h.snapshots[0].text());
  assert.equal(saved.route_configuration, null);
  assert.equal(saved.pool.serving, 0);
  assert.equal(saved.release_authorized, false);
  const retry = h.get('reload').onclick();
  assert.equal(h.get('save').disabled, true);
  assert.equal(h.get('serving').textContent, '—');
  h.get('save').onclick();
  assert.equal(h.snapshots.length, 1);
  h.routes[1].finish({ schema: 'szl.blackwell-route/v1', result: 'ROUTE_MATCH_ONLY', checked_at: stamp() });
  h.pending[2].finish(m);
  h.pending[3].finish(p);
  await retry;
  await new Promise((resolve) => setImmediate(resolve));
  h.get('save').onclick();
  const current = JSON.parse(await h.snapshots[1].text());
  assert.equal(current.route_configuration.result, 'ROUTE_MATCH_ONLY');
  assert.equal(current.pool.node, 'Qualified');
  assert.equal(current.pool.serving, 0);
  assert.equal(current.release_authorized, false);
});

test('clock rollback cannot extend an exported route or a displayed pool', async () => {
  const { m, p } = fixture();
  const h = deadlineViewer();
  h.routes[0].finish({
    schema: 'szl.blackwell-route/v1', result: 'ROUTE_MATCH_ONLY',
    checked_at: new Date(Date.parse(m.timestamp_utc) - 20000).toISOString(),
  });
  h.pending[0].finish(m);
  h.pending[1].finish(p);
  await h.loaded;
  await new Promise((resolve) => setImmediate(resolve));
  const save = () => h.get('save').onclick();
  save();
  assert.equal(JSON.parse(await h.snapshots[0].text()).route_configuration.result, 'ROUTE_MATCH_ONLY');

  // Hold timer callbacks back as they would be in a suspended tab.
  h.advance(105000, -5000);
  save();
  assert.equal(h.get('routeState').textContent, 'Unverified');
  const second = JSON.parse(await h.snapshots[1].text());
  assert.equal(second.route_configuration, null);
  assert.equal(second.release_authorized, false);
  assert.equal(second.pool.node, 'Qualified');

  h.advance(16000, 16000);
  save();
  assert.equal(h.snapshots.length, 2);
  assert.equal(h.get('save').disabled, true);
  assert.equal(h.get('poolState').textContent, 'Unknown');
  assert.equal(h.get('qualified').textContent, '—');
});

test('time spent fetching counts against the shortest meter window', async () => {
  const { m, p } = fixture();
  const op = m.capabilities[0];
  op.window_max_age_s = 9;
  op.window_expires_at = new Date(Date.parse(op.window_observed_at) + 8000).toISOString();
  const h = deadlineViewer();
  h.pending[0].finish(m);
  h.advance(9000, -1000);
  h.pending[1].finish(p);
  await h.loaded;
  assert.match(h.get('notice').textContent, /expired/);
  assert.equal(h.get('poolState').textContent, 'Unknown');
  h.get('save').onclick();
  assert.equal(h.snapshots.length, 0);
  assert.equal(h.get('save').disabled, true);
  assert.equal(h.get('reload').disabled, false);
});

test('sleep followed by a wall correction never restores consumed time', async () => {
  const { m, p } = fixture();
  const h = deadlineViewer();
  h.pending[0].finish(m);
  h.pending[1].finish(p);
  await h.loaded;
  // Some elapsed clocks pause during sleep. The next observation sees the wall jump.
  h.advance(100, 110000);
  h.get('save').onclick();
  assert.equal(h.snapshots.length, 1);
  h.advance(11000, -100000);
  h.get('save').onclick();
  assert.equal(h.snapshots.length, 1);
  assert.equal(h.get('save').disabled, true);
  assert.equal(h.get('poolState').textContent, 'Unknown');
});

test('a separate serving worker does not promote Blackwell or authorize release', () => {
  const { m, p, n } = fixture();
  p.nodes.push({ ...n, node_id: 'worker-b', state: 'SERVING' });
  for (const k of Object.keys(p.counts)) p.counts[k]++;
  const r = inspect(m, p);
  assert.equal(r.pool.node, 'Qualified');
  assert.equal(r.pool.reason, 'qualified');
  assert.equal(r.pool.qualified, 2);
  assert.equal(r.pool.serving, 1);
  assert.equal(r.release_authorized, false);
  n.state = 'SERVING';
  p.counts.serving = 2;
  const r2 = inspect(m, p);
  assert.equal(r2.pool.reason, 'serving');
  assert.equal(r2.release_authorized, false);
  p.counts.serving = 3;
  assert.throws(() => inspect(m, p), /Unverified response/);
});

test('a failed probe ages out and unknown transport stays distinct', () => {
  const { m, p, n } = fixture();
  Object.assign(p.counts, { reachable: 0, discovered: 0, qualified: 0, ready: 0 });
  Object.assign(n, { state: 'CONFIGURED', ready: false });
  n.reachability.value = false;
  assert.equal(inspect(m, p).pool.reason, 'offline');
  assert.equal(inspect(m, p).pool.unknown, 0);
  n.reachability.observed_at = stamp(121000);
  assert.throws(() => inspect(m, p), /Unverified response/);
  Object.assign(n.reachability, { value: null, evidence_class: 'UNKNOWN' });
  const result = inspect(m, p);
  assert.equal(result.pool.reason, 'unknown');
  assert.equal(result.pool.unknown, 1);
  assert.equal(result.pool.reachable, 0);
  assert.equal(result.pool.qualified, 0);
  n.state = 'DECLARED';
  n.configuration.value = false;
  p.counts.configured = 0;
  assert.equal(inspect(m, p).pool.reason, 'unconfigured');
  assert.equal(inspect(m, p).pool.unknown, 0);
});

test('discovery distinguishes a failed request from an expired receipt', () => {
  const { m, p, n, r } = fixture();
  Object.assign(p.counts, { qualified: 0, ready: 0 });
  Object.assign(n, { state: 'DISCOVERED', ready: false });
  assert.equal(inspect(m, p).pool.reason, 'unsuccessful');
  Object.assign(r, { fresh: false, observed_at: stamp(400000) });
  assert.equal(inspect(m, p).pool.reason, 'expired');
  r.verified = false;
  assert.throws(() => inspect(m, p), /Unverified response/);
});

test('a new snapshot cannot extend the receipt deadline', () => {
  const { m, p, r } = fixture();
  r.observed_at = new Date(Date.parse(p.generated_at) - 290000).toISOString();
  assert.equal(Date.parse(inspect(m, p).expires_at), Date.parse(p.generated_at) + 10000);
  r.observed_at = new Date(Date.parse(p.generated_at) - 300000).toISOString();
  assert.throws(() => inspect(m, p), /Unverified response/);
});

function joined() {
  const data = fixture();
  const { m, r, n } = data;
  const tile = m.capabilities.find((c) => c.name === 'Sovereign compute fabric');
  const row = {
    node: n.node_id, model_id: r.model_id, observed_at: r.observed_at, receipt_sha256: r.receipt_sha256,
  };
  Object.assign(tile, {
    category: 'compute', sovereign_inference_verified: true, inference_verified: true, inference_verified_nodes: 1, inference_evidence: [row],
  });
  return { ...data, tile, row };
}

test('the same receipt distinguishes a qualified probe from a serving observation', () => {
  const { m, p, n, r } = joined();
  const first = inspect(m, p);
  assert.equal(first.pool.receipt_match, 'qualified');
  n.state = 'SERVING';
  p.counts.serving = 1;
  const live = inspect(m, p);
  assert.equal(live.pool.receipt_match, 'serving');
  assert.equal(live.release_authorized, false);
  for (const secret of [r.model_id, r.receipt_sha256, r.model_digest_sha256, n.node_id])
    assert.ok(!JSON.stringify(live).includes(secret));
});

test('a pool receipt by itself has no matching manifest observation', () => {
  const { m, p } = fixture();
  const result = inspect(m, p);
  assert.equal(result.pool.receipt_match, 'unconfirmed');
  assert.equal(result.pool.node, 'Qualified');
});

test('a different healthy GPU does not qualify an absent Blackwell', () => {
  const { m, p, n, row } = joined();
  row.node = n.node_id = 'other-gpu';
  const data = inspect(m, p);
  assert.equal(data.pool.node, 'Absent');
  assert.equal(data.pool.receipt_match, 'none');
  assert.equal(data.pool.qualified, 1);
});

test('same UTC instant in two precision formats matches without losing microseconds', () => {
  const { m, p, row, r } = joined();
  row.observed_at = r.observed_at.replace('Z', '000+00:00');
  assert.equal(inspect(m, p).pool.receipt_match, 'qualified');
  row.observed_at = r.observed_at.replace('Z', '001+00:00');
  assert.equal(inspect(m, p).pool.receipt_match, 'unconfirmed');
});

for (const [name, change] of Object.entries({
  'different node': ({ row }) => row.node = 'peer',
  'node case collision': ({ tile, row }) => {
    tile.inference_verified_nodes = 2;
    tile.inference_evidence.push({ ...row, node: row.node.toUpperCase() });
  },
  'duplicate evidence': ({ tile, row }) => {
    tile.inference_verified_nodes = 2;
    tile.inference_evidence.push({ ...row });
  },
  'mismatched model': ({ row }) => row.model_id = 'other',
  'different receipt': ({ row }) => row.receipt_sha256 = 'd'.repeat(64),
  'missing observed time': ({ row }) => delete row.observed_at,
  'wrong count': ({ tile }) => tile.inference_verified_nodes = 2,
  'unverified inference': ({ tile }) => tile.inference_verified = false,
  'sovereign evidence missing': ({ tile }) => delete tile.sovereign_inference_verified,
  'missing evidence': ({ tile }) => delete tile.inference_evidence,
  'blocked fabric': ({ tile }) => {
    Object.assign(tile.operational_readiness, { ready: false, state: 'NOT_READY', reasons: ['down'] });
  },
  'missing category': ({ tile }) => delete tile.category,
  'unrelated compute category': ({ m }) => m.capabilities.push({ name: 'Unrelated', category: 'compute' }),
})) {
  test('no receipt match for ' + name, () => {
    const data = joined();
    change(data);
    const result = inspect(data.m, data.p);
    assert.equal(result.pool.receipt_match, 'unconfirmed');
    assert.equal(result.release_authorized, false);
  });
}

// Normalization uses the same page script as inspect, including submillisecond precision.
test('UTC receipt keys preserve microseconds and reject invalid calendar values', () => {
  for (const [value, expected] of [
    ['2023-10-27T10:30:00Z', '2023-10-27T10:30:00.000000Z'],
    ['2023-10-27T10:30:00.123456+00:00', '2023-10-27T10:30:00.123456Z'],
    ['2023-02-29T12:00:00Z', null],
    ['2023-10-27T10:30:00.1234567Z', null],
    ['2023-10-27T10:30:00Z ', null],
    ['2023-13-01T00:00:00Z', null],
    ['2023-10-27T25:00:00Z', null],
    ['0096-02-29T10:30:00.1Z', '0096-02-29T10:30:00.100000Z'],
    ['2024-02-29T10:30:00.000001Z', '2024-02-29T10:30:00.000001Z'],
  ]) assert.equal(utcKey(value), expected);
});
