const assert = require('assert');
const api = require('../console/assets/szl-release-lifecycle.js');

const ORDER = ['PUBLISHED', 'RUNNING', 'EVALUATED', 'EXECUTION_AUTHORIZED', 'VERIFIED'];
assert.deepStrictEqual(api.ORDER, ORDER);

const unknown = api.unknownStates();
assert.strictEqual(unknown.length, 5);
assert.ok(unknown.every((s) => s.value === 'UNKNOWN'));

const asset = {
  asset_id: 'a1',
  source_revision: 'rev-2',
  stale: true,
  rolled_back: false,
  scientific_status: 'UNKNOWN',
  revenue_status: 'UNKNOWN',
  states: [
    { name: 'PUBLISHED', value: 'PUBLISHED', tone: 'neutral' },
    { name: 'RUNNING', value: 'GPU_UNAVAILABLE', tone: 'negative' },
    { name: 'EVALUATED', value: 'STALE', tone: 'attention' },
    { name: 'EXECUTION_AUTHORIZED', value: 'NOT_AUTHORIZED', tone: 'neutral' },
    { name: 'VERIFIED', value: 'STALE', tone: 'positive' },
  ],
};
const norm = api.normalize(asset);
assert.deepStrictEqual(norm.map((s) => s.name), ORDER);
assert.strictEqual(norm.length, 5);
assert.strictEqual(norm.find((s) => s.name === 'VERIFIED').value, 'STALE');
assert.notStrictEqual(norm.find((s) => s.name === 'VERIFIED').tone, 'positive');
assert.strictEqual(norm.find((s) => s.name === 'RUNNING').value, 'GPU_UNAVAILABLE');

const missing = api.normalize({ states: [{ name: 'PUBLISHED', value: 'PUBLISHED', tone: 'neutral' }] });
assert.strictEqual(missing.length, 5);
assert.strictEqual(missing.find((s) => s.name === 'VERIFIED').value, 'UNKNOWN');

console.log('ui renderer ok');

const current = {
  observed_at: '2026-12-29T00:00:00Z', observation_valid_for_ms: 1000,
  stale: false, rolled_back: false,
  states: ORDER.map((name, index) => ({
    name, value: index === 3 ? 'AUTHORIZED' : name, tone: 'positive'
  }))
};
assert.strictEqual(api.normalize(current, 0)[4].tone, 'positive');
for (const inconsistent of [
  { ...current, stale: true }, { ...current, rolled_back: true },
  { ...current, states: current.states.slice(1) },
  { ...current, states: current.states.concat(current.states[4]) },
  { ...current, states: current.states.map(s => s.name === 'RUNNING' ? { ...s, value: 'QUEUED' } : s) }
]) {
  assert.strictEqual(api.normalize(inconsistent, 0)[4].value, 'UNKNOWN');
  assert.ok(api.normalize(inconsistent, 0).every(s => s.tone !== 'positive'));
}
