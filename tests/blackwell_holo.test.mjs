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
const { inspect, specs } = runInNewContext(
  script.slice(0, script.indexOf('new ResizeObserver')) + '\n({ inspect, specs });',
  { document: { getElementById }, location: { origin: 'https://example.test' } },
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
