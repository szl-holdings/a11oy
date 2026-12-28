// SPDX-License-Identifier: Apache-2.0
// Run with node --test tests/nemo_dashboard.test.cjs. No network or browser required.
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const html = readFileSync(join(__dirname, '../web/nemo.html'), 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
const dashboard = scripts.find(m => m[1].includes('function showRuntime('))[1];

function diag() {
  return {
    checked_at: new Date().toISOString(), status: 'ok',
    runtime: {
      schema: 'szl.nemo.runtime-status/v1', state: 'READY', transport: 'OLLAMA_LOOPBACK',
      upstream_manifest_match: true, recipe_manifest_match: true,
      upstream_registry_manifest_sha256: 'a'.repeat(64), expected_registry_manifest_sha256: 'a'.repeat(64),
      served_model_digest: 'b'.repeat(64), expected_recipe_sha256: 'b'.repeat(64),
    },
    tiers: {tiers: [{tier_id: 'sovereign-local', sovereign: false, probe_note: {state: 'READY'}}]},
  };
}

async function openPanel(reply) {
  const requests = [];
  const node = () => ({style: {}, dataset: {}, addEventListener() {}, appendChild() {}});
  const controls = Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(m => [m[1], node()]));
  const timers = new Set();
  const context = vm.createContext({
    document: {getElementById: k => controls[k], querySelectorAll: () => [], createElement: node},
    window: {addEventListener() {}}, AbortController,
    setTimeout(fn) { timers.add(fn); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    async fetch(url, options = {}) {
      requests.push({url, options});
      return {ok: true, json: async () => {
        if (url.endsWith('/_diag')) return reply;
        if (url.endsWith('/card')) return {base: {}, version: 'fixture'};
        return {};
      }};
    },
  });
  const settled = await vm.runInContext(dashboard, context, {timeout: 1500});
  for (const result of settled) assert.equal(result.status, 'fulfilled', String(result.reason));
  return {controls, requests, timers, context};
}

test('opening is read-only and one observation expires across all panels', async () => {
  const {controls, requests, timers} = await openPanel(diag());
  assert.ok(requests.every(r => (r.options.method || 'GET') === 'GET'));
  assert.equal(requests.filter(r => r.url.endsWith('/_diag')).length, 1);
  assert.equal(requests.find(r => r.url.endsWith('/_diag')).options.cache, 'no-store');
  assert.equal(controls.livelbl.textContent, 'MANIFESTS MATCH');
  assert.equal(controls.c_sov.textContent, 'Unverified');
  assert.doesNotMatch(controls.c_sovsub.textContent, /object Object/);
  assert.equal(timers.size, 1);
  [...timers][0]();
  assert.equal(controls.livelbl.textContent, 'UNAVAILABLE');
  assert.equal(controls.recipeMatch.textContent, 'Unverified');
  assert.equal(controls.tiers.textContent, 'Tier information unavailable');
});

test('unavailable, stale, incomplete and contradictory diagnostics stay unavailable', async () => {
  const {context, controls} = await openPanel(null);
  for (const change of [
    d => { d.runtime.state = 'UNAVAILABLE'; },
    d => { d.checked_at = new Date(Date.now() - 61000).toISOString(); },
    d => { d.checked_at = new Date(Date.now() + 60000).toISOString(); },
    d => { delete d.runtime; },
    d => { d.runtime.recipe_manifest_match = 'true'; },
    d => { d.runtime.served_model_digest = 'f'.repeat(64); },
    d => { d.runtime.expected_registry_manifest_sha256 = 'f'.repeat(64); },
    d => { d.runtime.transport = 'CLOUD'; },
  ]) {
    const row = diag();
    change(row);
    context.showRuntime(row);
    assert.equal(controls.livelbl.textContent, 'UNAVAILABLE');
    assert.equal(controls.runtimeStatus.dataset.ready, 'no');
  }
});
