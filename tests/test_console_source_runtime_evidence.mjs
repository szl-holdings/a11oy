// SPDX-License-Identifier: Apache-2.0
// © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { Script, runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../pages/console.html', import.meta.url), 'utf8');
const start = html.indexOf('/* source-runtime-evidence:begin');
const end = html.indexOf('/* source-runtime-evidence:end */');
assert.ok(start >= 0 && end > start, 'the shipped command console contains the evidence reader');
const script = html.slice(start, end);
const sha = 'a'.repeat(40);
const later = '2030-10-04T00:00:00Z';
const now = Date.parse('2030-10-03T00:00:00Z');
const paths = {
  build: '/api/build-info',
  series: '/api/a11oy/v1/series-a/status',
  steward: '/api/a11oy/v1/steward/status',
};

function inlineScriptBodies(source) {
  return [...source.matchAll(/<script(?:[\s/][^>]*)?>([\s\S]*?)<\/script(?:[\s/][^>]*)?>/gi)].map(match => match[1]);
}

test('the changed inline scripts parse as shipped browser JavaScript', () => {
  const bodies = inlineScriptBodies(html);
  const relevant = bodies.filter(body => body.includes('source-runtime-evidence:begin') ||
    body.includes('id="source-runtime-evidence"'));
  assert.equal(relevant.length, 2);
  for (const body of relevant) assert.doesNotThrow(() => new Script(body));
});

test('script parsing handles browser-accepted closing tags with whitespace and attributes', () => {
  for (const closing of ['</script >', '</script\t>', '</script\r\n>', '</script\t\n bar>', '</script foo="bar">', '</script/>', '</SCRIPT >']) {
    const source = '<script>const first=1;' + closing + '<script>const second=2;' + closing;
    const bodies = inlineScriptBodies(source);
    assert.deepEqual(bodies, ['const first=1;', 'const second=2;']);
    for (const body of bodies) assert.doesNotThrow(() => new Script(body));
  }
});

function reader(fetch, el = () => null) {
  return runInNewContext(`${script}\n({ collect: sourceRuntimeCollect, refresh: sourceRuntimeEvidenceRefresh })`, {
    AbortController, TextDecoder, Uint8Array, Date, setTimeout, clearTimeout, fetch, el,
  });
}

function fixtures() {
  return {
    [paths.build]: {
      status: 'OBSERVED', receipt_minted: false,
      build: { state: 'OBSERVED', revision: sha, revision_source: 'env:SZL_GIT_SHA' },
    },
    [paths.series]: {
      schema: 'szl.series-a-status/v1', state: 'OBSERVED', terminal: true,
      source_revision: sha, valid_until: later, critical_failures: [],
      storage: { persistence_required: true, mount_verified: true },
    },
    [paths.steward]: {
      schema_version: 'szl.a11oy.steward.surface/v1', state: 'CURRENT',
      scope: 'PUBLIC_READ_ONLY', production_ready: false, snapshot_current: true,
      source: { repository: 'szl-holdings/szl-estate-os', revision: 'b'.repeat(40) },
    },
  };
}

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status, headers: { 'content-type': 'application/json' },
  });
}

function fromFixtures(data, overrides = {}) {
  const calls = [];
  const fetch = async (path, options) => {
    calls.push({ path, options });
    return overrides[path] ?? json(data[path]);
  };
  return { fetch, calls };
}

test('reads only the three public same-origin contracts and preserves separate states', async () => {
  const { fetch, calls } = fromFixtures(fixtures());
  const result = await reader(fetch).collect(fetch, now);
  assert.equal(result.build.state, 'OBSERVED');
  assert.equal(result.build.revision, sha);
  assert.equal(result.series.state, 'OBSERVED');
  assert.equal(result.steward.state, 'CURRENT');
  assert.deepEqual(calls.map(x => x.path).sort(), Object.values(paths).sort());
  for (const { options } of calls) {
    assert.equal(options.method, 'GET');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.mode, 'same-origin');
    assert.equal(options.redirect, 'error');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.headers.Accept, 'application/json');
    assert.ok(options.signal);
  }
});

test('rejects an HTML 200 SPA fallback and does not mint a source revision', async () => {
  const data = fixtures();
  const fallback = new Response('<html>not an API</html>', {
    status: 200, headers: { 'content-type': 'text/html' },
  });
  const { fetch } = fromFixtures(data, { [paths.build]: fallback });
  const result = await reader(fetch).collect(fetch, now);
  assert.equal(result.build.state, 'UNAVAILABLE');
  assert.equal(result.build.revision, null);
  assert.equal(result.series.state, 'UNAVAILABLE');
});

test('preserves unavailable, malformed, and bounded response failures', async () => {
  const data = fixtures();
  const overrides = {
    [paths.build]: new Response('{oops', { headers: { 'content-type': 'application/json' } }),
    [paths.series]: new Response('x'.repeat(65537), { headers: { 'content-type': 'application/json' } }),
    [paths.steward]: json({ message: 'do not display this backend detail' }, 503),
  };
  const { fetch } = fromFixtures(data, overrides);
  const result = await reader(fetch).collect(fetch, now);
  assert.equal(result.build.state, 'UNAVAILABLE');
  assert.equal(result.series.state, 'UNAVAILABLE');
  assert.equal(result.steward.state, 'UNAVAILABLE');
  assert.doesNotMatch(JSON.stringify(result), /do not display this backend detail/);
});

test('expires a reported observed Series A status and refuses an unsafe or unbound SHA', async () => {
  const expired = fixtures();
  expired[paths.series].valid_until = '2030-10-02T23:59:59Z';
  const expiredFetch = fromFixtures(expired).fetch;
  assert.equal((await reader(expiredFetch).collect(expiredFetch, now)).series.state, 'STALE');

  const unsafe = fixtures();
  unsafe[paths.build].build.revision = 'https://attacker.example/?key=secret';
  const unsafeFetch = fromFixtures(unsafe).fetch;
  const unsafeResult = await reader(unsafeFetch).collect(unsafeFetch, now);
  assert.equal(unsafeResult.build.revision, null);
  assert.equal(unsafeResult.series.state, 'UNAVAILABLE');

  const unbound = fixtures();
  unbound[paths.build].build.revision_source = 'git:HEAD';
  const unboundFetch = fromFixtures(unbound).fetch;
  assert.equal((await reader(unboundFetch).collect(unboundFetch, now)).build.state, 'UNAVAILABLE');

  const zeros = fixtures();
  zeros[paths.build].build.revision = '0'.repeat(40);
  const zeroFetch = fromFixtures(zeros).fetch;
  const zeroResult = await reader(zeroFetch).collect(zeroFetch, now);
  assert.equal(zeroResult.build.revision, null);
  assert.equal(zeroResult.series.state, 'UNAVAILABLE');
});

test('checks validity at completion, after the API reads return', async () => {
  const data = fixtures();
  data[paths.series].valid_until = '2030-10-03T00:00:01Z';
  let finish;
  const gate = new Promise(resolve => { finish = resolve; });
  const fetch = async path => { await gate; return json(data[path]); };
  let clock = Date.parse('2030-10-03T00:00:00Z');
  const pending = reader(fetch).collect(fetch, () => clock);
  clock = Date.parse('2030-10-03T00:00:02Z');
  finish();
  assert.equal((await pending).series.state, 'STALE');
});

test('network failure keeps every row unavailable', async () => {
  const fetch = async () => { throw new Error('credential=must-not-leak'); };
  const result = await reader(fetch).collect(fetch, now);
  for (const key of ['build', 'series', 'identity', 'steward']) {
    assert.equal(result[key].state, 'UNAVAILABLE');
  }
  assert.doesNotMatch(JSON.stringify(result), /credential=must-not-leak/);
});

test('the visible card starts without a commit link and labels external destinations as links only', () => {
  const finalCommand = html.lastIndexOf('V.command=');
  assert.ok(finalCommand > 0, 'the final Command Center overlay exists');
  const card = html.indexOf('id="source-runtime-evidence"');
  assert.ok(card > finalCommand, 'the card is mounted in the final shipped Command Center render');
  assert.match(html.slice(finalCommand, card), /badge:'READ-ONLY · AUTO-POLL'/);
  const block = html.slice(card, card + 2600);
  assert.match(block, /id="source-runtime-commit"[^>]*hidden/);
  assert.match(block, /Hugging Face Space · link only/);
  assert.match(block, /Product domain · link only/);
  assert.match(block, /Proof domain · link only/);
  assert.match(block, /do not verify provider parity, proof-domain health, or production readiness/);
  assert.match(html.slice(card, card + 3100), /sourceRuntimeEvidenceRefresh\(\)/);
});

test('the rendered commit link appears only for a validated environment-bound revision', async () => {
  const ids = [
    'source-runtime-build-state', 'source-runtime-build-detail',
    'source-runtime-series-state', 'source-runtime-series-detail',
    'source-runtime-identity-state', 'source-runtime-identity-detail',
    'source-runtime-steward-state', 'source-runtime-steward-detail',
    'source-runtime-commit', 'source-runtime-observed',
  ];
  const elements = new Map(ids.map(id => [id, {
    textContent: '', className: '', hidden: false, href: '',
    removeAttribute(name) { if (name === 'href') this.href = ''; },
  }]));
  const validFetch = fromFixtures(fixtures()).fetch;
  await reader(validFetch, id => elements.get(id)).refresh();
  const commit = elements.get('source-runtime-commit');
  assert.equal(commit.hidden, false);
  assert.equal(commit.href, `https://github.com/szl-holdings/a11oy/commit/${sha}`);
  assert.equal(elements.get('source-runtime-build-state').textContent, 'OBSERVED');

  const unsafe = fixtures();
  unsafe[paths.build].build.revision = 'https://attacker.example';
  const unsafeFetch = fromFixtures(unsafe).fetch;
  await reader(unsafeFetch, id => elements.get(id)).refresh();
  assert.equal(commit.hidden, true);
  assert.equal(commit.href, '');
  assert.equal(elements.get('source-runtime-build-state').textContent, 'UNAVAILABLE');
});

test('a delayed earlier refresh cannot overwrite the newer browser read', async () => {
  const ids = [
    'source-runtime-build-state', 'source-runtime-build-detail',
    'source-runtime-series-state', 'source-runtime-series-detail',
    'source-runtime-identity-state', 'source-runtime-identity-detail',
    'source-runtime-steward-state', 'source-runtime-steward-detail',
    'source-runtime-commit', 'source-runtime-observed',
  ];
  const elements = new Map(ids.map(id => [id, {
    textContent: '', className: '', hidden: false, href: '',
    removeAttribute(name) { if (name === 'href') this.href = ''; },
  }]));
  const first = identityFixture();
  const second = identityFixture();
  second[paths.series].runtime_source_identity = {
    runtime_boot_id: second[paths.series].runtime_boot_id, status: 'BLOCKED',
  };
  second[paths.build].build.revision = 'c'.repeat(40);
  second[paths.series].source_revision = 'c'.repeat(40);
  const delayed = [];
  let calls = 0;
  const fetch = (path) => {
    calls += 1;
    if (calls <= 3) return new Promise(resolve => delayed.push(() => resolve(json(first[path]))));
    return Promise.resolve(json(second[path]));
  };
  const page = reader(fetch, id => elements.get(id));
  const firstRead = page.refresh();
  const secondRead = page.refresh();
  await secondRead;
  assert.equal(elements.get('source-runtime-identity-state').textContent, 'BLOCKED');
  assert.equal(elements.get('source-runtime-commit').href,
    `https://github.com/szl-holdings/a11oy/commit/${'c'.repeat(40)}`);
  delayed.forEach(release => release());
  await firstRead;
  assert.equal(elements.get('source-runtime-identity-state').textContent, 'BLOCKED');
  assert.equal(elements.get('source-runtime-commit').href,
    `https://github.com/szl-holdings/a11oy/commit/${'c'.repeat(40)}`);
});

function identityFixture() {
  const data = fixtures();
  const series = data[paths.series];
  series.runtime_boot_id = 'boot_' + '1'.repeat(32);
  series.runtime_source_identity = {
    runtime_boot_id: series.runtime_boot_id, status: 'REPORTED', error: null,
    method: 'GITHUB_ATTESTED_SOURCE_COPY_SET', local_bytes_evidence: 'MEASURED',
    scope: 'FINAL_APP_SOURCE_COPY_FILES', execution_authority: false,
    source_revision: sha, hf_revision: '2'.repeat(40),
    marker_sha256: '3'.repeat(64), binding_sha256: '4'.repeat(64),
  };
  return data;
}

async function readIdentity(data, at = now) {
  const { fetch, calls } = fromFixtures(data);
  const result = await reader(fetch).collect(fetch, at);
  assert.equal(calls.length, 3);
  return result.identity;
}

test('runtime identity is separate from observed Series A status and scoped to one boot', async () => {
  assert.equal((await readIdentity(fixtures())).state, 'UNAVAILABLE');
  assert.equal((await readIdentity(identityFixture())).state, 'REPORTED');
  for (const change of [
    { runtime_boot_id: 'boot_' + '2'.repeat(32) }, { source_revision: 'c'.repeat(40) },
    { hf_revision: '0'.repeat(40) }, { marker_sha256: '0'.repeat(64) }, { binding_sha256: ['3'.repeat(64)] },
    { local_bytes_evidence: 'UNAVAILABLE' }, { scope: 'OTHER' }, { execution_authority: true },
    { method: 'OTHER' }, { status: 'VERIFIED' }, { error: 'PROVIDER_ERROR' },
  ]) {
    const data = identityFixture();
    Object.assign(data[paths.series].runtime_source_identity, change);
    assert.equal((await readIdentity(data)).state, 'UNAVAILABLE');
  }
  assert.equal((await readIdentity(identityFixture(), Date.parse(later))).state, 'UNAVAILABLE');
  const stale = identityFixture();
  stale[paths.build].build.revision = 'c'.repeat(40);
  assert.equal((await readIdentity(stale)).state, 'UNAVAILABLE');
});

test('a rate-limited boot stays blocked in the rendered console without raw diagnostics', async () => {
  const data = identityFixture();
  const s = data[paths.series];
  s.runtime_source_identity = {
    runtime_boot_id: s.runtime_boot_id, status: 'BLOCKED', error: 'GITHUB_READ_RATE_LIMITED',
    recovery: { state: 'WAITING', next_attempt_in_seconds: 772, detail: 'PRIVATE_TEXT' },
  };
  const ids = ['source-runtime-identity-state', 'source-runtime-identity-detail', 'source-runtime-series-state'];
  const elements = new Map(ids.map(id => [id, {}]));
  for (const id of ids) assert.equal(html.split('id="' + id + '"').length, 2);
  const { fetch, calls } = fromFixtures(data);
  await reader(fetch, id => elements.get(id)).refresh();
  assert.equal(calls.length, 3);
  assert.equal(elements.get(ids[2]).textContent, 'OBSERVED');
  assert.equal(elements.get(ids[0]).textContent, 'BLOCKED');
  assert.match(elements.get(ids[0]).className, /b-err/);
  assert.equal(elements.get(ids[1]).textContent, 'Provider rate limit · retry estimate at read 13 min');
  s.runtime_source_identity.runtime_boot_id = 'boot_' + '2'.repeat(32);
  assert.equal((await readIdentity(data)).state, 'UNAVAILABLE');
});

test('retry estimates require bounded waiting evidence and never echo provider strings', async () => {
  const data = identityFixture();
  const id = data[paths.series].runtime_source_identity;
  Object.assign(id, { status: 'BLOCKED', error: '<PRIVATE_TEXT>' });
  for (const seconds of [0, -1, 2.5, '60', 3901, null, {}, [60]]) {
    id.recovery = { state: 'WAITING', next_attempt_in_seconds: seconds };
    assert.equal((await readIdentity(data)).note, 'Source identity check blocked');
  }
  for (const [seconds, minutes] of [[1, 1], [60, 1], [61, 2], [3900, 65]]) {
    id.recovery = { state: 'WAITING', next_attempt_in_seconds: seconds };
    assert.equal((await readIdentity(data)).note,
      'Source identity check blocked · retry estimate at read ' + minutes + ' min');
  }
  id.recovery = { state: 'EXHAUSTED', next_attempt_in_seconds: 60 };
  assert.equal((await readIdentity(data)).note, 'Source identity check blocked · retry window exhausted');
});
