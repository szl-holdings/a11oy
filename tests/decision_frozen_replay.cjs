// SPDX-License-Identifier: Apache-2.0
// Run from repository root with node --test tests/decision_frozen_replay.cjs.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { chromium } = require('playwright');

const fixture = require('../verticals/vessels/evals/VESSELS-E-ABSTAIN.json');
function kernel(envelope) {
  const script = `
import json, sys
from unittest.mock import patch
import a11oy_decision_integrity as s
case, data = json.load(sys.stdin)
with patch.object(s, 'load_vertical', return_value={'cases': [case]}):
    if 'receipt' in data:
        result = s.replay_frozen_case('vessels', case['eval_id'], data)
    else:
        result = s._load_kernel().evaluate(data)
        result.update(ok=True, data_label='SAMPLE', vertical_id='vessels')
    print(json.dumps(result))
`;
  return JSON.parse(execFileSync('python3', ['-c', script], {input: JSON.stringify([fixture, envelope])}));
}

test('sample citation, frozen replay, delayed response and unavailable states', async t => {
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({reducedMotion: 'reduce'});
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  let mode = 'normal';
  let unblock;
  const blocked = new Promise(resolve => { unblock = resolve; });
  await page.route('**/*', async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path === '/vessels') return route.fulfill({path: 'pages/decision.html'});
    if (path.endsWith('/decision')) return route.fulfill({json: {verticals: [{id: 'vessels'}]}});
    if (path.endsWith('/decision/vessels')) return route.fulfill({
      json: {id: 'vessels', data_label: 'SAMPLE', cases: [fixture]}
    });
    if (path.endsWith('/evaluate')) return route.fulfill({json: kernel(req.postDataJSON())});
    if (path.endsWith('/replay')) {
      if (mode === '503') return route.fulfill({status: 503, json: {}});
      if (mode === 'slow') await blocked;
      const json = kernel(req.postDataJSON());
      if (mode === 'wrong') json.computed = '0'.repeat(64);
      return route.fulfill({json});
    }
    return route.fulfill({status: 404});
  });
  await page.goto('https://decision.invalid/vessels');
  const pick = page.locator('#cases button');
  const run = page.locator('#primary');
  const status = page.locator('#status');
  await pick.click();
  assert.match(await page.locator('#review').innerText(), /AIS cache/);
  assert.match(await page.locator('#review').innerText(), /STALE/);
  await run.click();
  await status.getByText(/SAMPLE · ABSTAINED/).waitFor();
  for (const width of [320, 375, 1280]) {
    await page.setViewportSize({width, height: 800});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), String(width));
  }
  for (mode of ['wrong', '503']) {
    await run.click();
    await status.filter({hasText: mode === 'wrong' ? 'HOLD' : 'UNAVAILABLE'}).waitFor();
    assert.equal(await page.locator('#out').innerText(), '');
  }
  mode = 'slow';
  const response = page.waitForResponse(r => r.url().includes('/replay?'));
  await run.click();
  await status.filter({hasText: 'Checking'}).waitFor();
  await pick.press('Enter');
  unblock();
  await (await response).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.match(await status.innerText(), /NOT_VERIFIED/);
  assert.equal(await page.locator('#out').innerText(), '');
  assert.deepEqual(errors, []);
});
