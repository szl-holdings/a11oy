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
const { inspect, specs, read: fetchEvidence } = runInNewContext(
  script.slice(0, script.indexOf('new ResizeObserver')) + '\n({ inspect, specs, read });',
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
  assert.equal(Date.parse(inspect(m, p).expires_at), Date.parse(m.timestamp_utc) + 120000);
  m.timestamp_utc = new Date(Date.parse(p.generated_at) - 31000).toISOString();
  assert.throws(() => inspect(m, p), /Unverified response/);
});

function openViewer(location) {
  const nodes = new Map();
  const calls = [];
  const replies = [];
  const element = () => ({
    getContext: () => null,
    dataset: {},
    getBoundingClientRect: () => ({ width: 0, height: 0 }),
    classList: { toggle() {} },
    append() {},
    replaceChildren() {},
    querySelectorAll: () => [],
  });
  function get(id) {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  }
  const context = {
    document: {
      getElementById: get, createElement: element, createTextNode: (text) => text, addEventListener() {},
    },
    location, URL,
    window: { addEventListener() {} },
    ResizeObserver: class { observe() {} },
    devicePixelRatio: 1,
    AbortController,
    setTimeout: () => 1,
    clearTimeout() {},
    fetch(url, options) {
      calls.push({ url, options });
      return new Promise((resolve) => replies.push((data) => resolve({
        ok: data !== null, url, redirected: false,
        headers: { get: () => 'application/json' },
        json: async () => data,
      })));
    },
  };
  const loaded = runInNewContext(script, context, { timeout: 1500 });
  return { loaded, get, calls, replies };
}

for (const [protocol, origin] of [
  ['file:', 'null'], ['data:', 'null'], ['https:', 'null'], ['blob:', 'https://example.test'],
]) {
  test('no requests, export, or source links on ' + protocol + ' ' + origin, async () => {
    const { loaded, calls, get } = openViewer({ protocol, origin });
    assert.equal(calls.length, 0);
    await loaded;
    await get('reload').onclick();
    assert.equal(calls.length, 0);
    for (const id of ['back', 'manifest', 'pool']) assert.equal(get(id).href, undefined);
    assert.equal(get('save').disabled, true);
    assert.equal(get('reload').disabled, true);
    assert.equal(get('stamp').textContent, 'Unverified');
    assert.equal(get('routeState').textContent, 'Unverified');
    assert.equal(get('routeState').dataset.match, 'false');
    assert.doesNotMatch(get('routeMsg').textContent, /refresh/i);
    assert.match(get('notice').textContent, /Open this view/);
  });
}

for (const origin of ['https://example.test', 'http://localhost:8080']) {
  test('hosted viewer reads three same-origin sources and clears stale exports on ' + origin, async () => {
    const { loaded, calls, get, replies } = openViewer({ origin, protocol: new URL(origin).protocol });
    const { m, p } = fixture();
    assert.equal(get('back').href, origin + '/energy-3d');
    assert.deepEqual(calls.map((c) => c.url), [
      origin + '/api/a11oy/v1/energy/operator/blackwell-route',
      origin + '/api/a11oy/v1/frontier/manifest', origin + '/api/a11oy/v1/compute-pool/v1',
    ]);
    for (const { options } of calls) {
      assert.equal(options.mode, 'same-origin');
      assert.equal(options.credentials, 'omit');
      assert.equal(options.redirect, 'error');
      assert.equal(options.cache, 'no-store');
      assert.equal(options.referrerPolicy, 'no-referrer');
    }
    replies.shift()({ schema: 'szl.blackwell-route/v1', result: 'ROUTE_MATCH_ONLY', checked_at: stamp() });
    replies.shift()(m);
    replies.shift()(p);
    await loaded;
    assert.equal(get('node').textContent, 'Qualified');
    assert.equal(get('routeState').dataset.match, 'true');
    assert.equal(get('save').disabled, false);

    const next = get('reload').onclick();
    assert.equal(get('save').disabled, true);
    assert.equal(get('node').textContent, '—');
    assert.equal(get('routeState').dataset.match, 'false');
    replies.shift()(null);
    replies.shift()(m);
    replies.shift()(null);
    await next;
    assert.equal(get('save').disabled, true);
    assert.equal(get('poolState').textContent, 'Unknown');
    assert.equal(get('routeState').textContent, 'Unverified');
    assert.equal(get('reload').disabled, false);
  });
}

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
