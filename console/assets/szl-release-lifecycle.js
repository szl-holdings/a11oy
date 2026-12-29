/* console/szl-release-lifecycle.js — distinct lifecycle state renderer.
 * Renders PUBLISHED, RUNNING, EVALUATED, EXECUTION_AUTHORIZED and VERIFIED
 * as five separate chips. Never collapses them into one green badge.
 * Missing or unreachable data renders UNKNOWN, never success.
 * SPDX-License-Identifier: Apache-2.0
 */
(function (root) {
  'use strict';

  var ORDER = ['PUBLISHED', 'RUNNING', 'EVALUATED', 'EXECUTION_AUTHORIZED', 'VERIFIED'];

  function chip(name, value, tone) {
    var span = root.document.createElement('span');
    span.className = 'chip';
    span.setAttribute('data-state', name);
    span.setAttribute('data-value', value);
    span.setAttribute('data-tone', tone || 'neutral');
    span.textContent = name + ': ' + value;
    return span;
  }

  function unknownStates() {
    return ORDER.map(function (name) {
      return { name: name, value: 'UNKNOWN', tone: 'attention', reason: 'state unavailable' };
    });
  }

  function observationRemaining(asset, ageMs) {
    var budget = asset && asset.observation_valid_for_ms;
    if (!asset || typeof asset.observed_at !== 'string' || !Number.isFinite(Date.parse(asset.observed_at)) ||
        !Number.isInteger(budget) || budget <= 0 || budget > 15000 ||
        !Number.isFinite(ageMs) || ageMs < 0) return 0;
    return Math.max(0, budget - ageMs);
  }

  function normalize(asset, ageMs) {
    var byName = Object.create(null);
    var states = asset && Array.isArray(asset.states) ? asset.states : [];
    states.forEach(function (s) {
      if (!s || ORDER.indexOf(s.name) === -1) return;
      byName[s.name] = s.name in byName ? null : s;
    });
    return ORDER.map(function (name) {
      var s = byName[name];
      if (!s || typeof s.value !== 'string' || !s.value) {
        return { name: name, value: 'UNKNOWN', tone: 'attention', reason: 'missing state' };
      }
      var tone = s.tone === 'positive' ? 'neutral' : s.tone;
      if (s.value === 'VERIFIED') {
        var complete = observationRemaining(asset, ageMs) > 0 && name === 'VERIFIED' && asset.stale === false && asset.rolled_back === false &&
          ['PUBLISHED', 'RUNNING', 'EVALUATED', 'AUTHORIZED'].every(function (expected, i) {
            var fact = byName[ORDER[i]];
            return fact && fact.value === expected;
          });
        if (!complete) {
          return { name: name, value: 'UNKNOWN', tone: 'attention', reason: 'inconsistent verification state' };
        }
        tone = 'positive';
      }
      return { name: name, value: s.value, tone: tone || 'neutral', reason: s.reason || '' };
    });
  }

  function renderAsset(asset, ageMs) {
    var wrap = root.document.createElement('section');
    wrap.className = 'lifecycle-asset';
    wrap.setAttribute('data-asset-id', asset && asset.asset_id ? String(asset.asset_id) : 'UNKNOWN');
    var title = root.document.createElement('div');
    title.className = 'meta';
    var stale = asset && asset.stale ? ' · STALE' : '';
    var rolled = asset && asset.rolled_back ? ' · ROLLED_BACK' : '';
    title.textContent = (asset && asset.asset_id ? asset.asset_id : 'UNKNOWN') +
      ' · rev ' + (asset && asset.source_revision ? asset.source_revision : 'UNKNOWN') + stale + rolled;
    wrap.appendChild(title);
    var row = root.document.createElement('div');
    row.setAttribute('data-lifecycle-row', 'distinct');
    normalize(asset, ageMs).forEach(function (s) {
      var c = chip(s.name, s.value, s.tone);
      c.title = s.reason || '';
      row.appendChild(c);
      row.appendChild(root.document.createTextNode(' '));
    });
    wrap.appendChild(row);
    var honesty = root.document.createElement('div');
    honesty.className = 'meta';
    var sci = asset && asset.scientific_status === 'UNKNOWN' ? 'UNKNOWN' : 'UNKNOWN';
    var rev = asset && asset.revenue_status === 'UNKNOWN' ? 'UNKNOWN' : 'UNKNOWN';
    honesty.textContent = 'scientific status: ' + sci + ' · revenue status: ' + rev +
      ' · price quote: UNKNOWN · payment request: UNKNOWN · delivery receipt: UNKNOWN · settlement: UNKNOWN';
    wrap.appendChild(honesty);
    return wrap;
  }

  function renderInto(host, payload, ageMs) {
    host.textContent = '';
    var assets = payload && Array.isArray(payload.assets) ? payload.assets : null;
    if (!assets) {
      host.appendChild(renderAsset({ asset_id: 'UNKNOWN', states: unknownStates(), scientific_status: 'UNKNOWN', revenue_status: 'UNKNOWN' }));
      return;
    }
    if (assets.length === 0) {
      var empty = root.document.createElement('p');
      empty.className = 'meta';
      empty.textContent = 'No assets for this tenant.';
      host.appendChild(empty);
      return;
    }
    assets.forEach(function (asset) { host.appendChild(renderAsset(asset, ageMs)); });
  }

  function mountConsole(doc) {
    if (!doc || doc.getElementById('szl-release-lifecycle')) return;
    var host = doc.createElement('section');
    host.id = 'szl-release-lifecycle';
    host.setAttribute('aria-label', 'Release lifecycle states');
    host.style.cssText = 'margin:1rem;padding:.8rem;border:1px solid #333;border-radius:8px;';
    var h = doc.createElement('strong');
    h.textContent = 'Release lifecycle';
    host.appendChild(h);
    var link = doc.createElement('a');
    link.href = '/release-lifecycle';
    link.textContent = ' open distinct states';
    link.style.marginLeft = '.5rem';
    host.appendChild(link);
    var body = doc.createElement('div');
    body.id = 'szl-release-lifecycle-body';
    host.appendChild(body);
    var foot = doc.querySelector('footer') || doc.body;
    foot.appendChild(host);
    renderInto(body, null);
  }

  function bindPage(doc) {
    var button = doc.getElementById('load');
    var host = doc.getElementById('host');
    var banner = doc.getElementById('banner');
    var token = doc.getElementById('token');
    if (!button || !host || !banner || !token) return;
    var generation = 0;
    var pending;
    var observationTimer;
    function invalidate() {
      generation += 1;
      if (pending) pending.abort();
      pending = null;
      root.clearTimeout(observationTimer);
      observationTimer = null;
      host.textContent = '';
      banner.textContent = 'Load this tenant to see current states.';
    }
    token.addEventListener('input', invalidate);
    doc.addEventListener('visibilitychange', invalidate);
    if (root.addEventListener) {
      root.addEventListener('pageshow', invalidate);
      root.addEventListener('pagehide', invalidate);
    }
    button.addEventListener('click', function () {
      invalidate();
      if (!token.value.trim()) {
        banner.textContent = 'Enter a tenant token.';
        return;
      }
      var current = generation;
      var started = root.performance && typeof root.performance.now === 'function' ? root.performance.now() : NaN;
      if (!Number.isFinite(started)) {
        banner.textContent = 'Observation clock unavailable. States UNKNOWN.';
        renderInto(host, null);
        return;
      }
      var controller = new AbortController();
      pending = controller;
      var timer = root.setTimeout(function () { controller.abort(); }, 8000);
      banner.textContent = 'Loading…';
      root.fetch('/api/a11oy/v1/release-lifecycle/assets', {
        signal: controller.signal, cache: 'no-store', redirect: 'error',
        headers: { Accept: 'application/json', Authorization: 'Bearer ' + (token.value || '') }
      }).then(function (res) {
        return res.json().then(function (payload) { return { ok: res.ok, status: res.status, payload: payload }; });
      }).then(function (result) {
        if (current !== generation) return;
        if (!result.ok) {
          banner.textContent = 'Unavailable (' + result.status + '): ' + ((result.payload && result.payload.error) || 'UNKNOWN');
          renderInto(host, null);
          return;
        }
        if (!result.payload || result.payload.ok !== true || !Array.isArray(result.payload.assets)) throw new Error('Incomplete response');
        var age = root.performance.now() - started;
        var remaining = result.payload.assets.map(function (asset) { return observationRemaining(asset, age); });
        if (!Number.isFinite(age) || age < 0 || remaining.some(function (ms) { return ms <= 0; })) {
          banner.textContent = 'Observation expired or incomplete. Reload this tenant. States UNKNOWN.';
          renderInto(host, null);
          return;
        }
        banner.textContent = 'Loaded ' + result.payload.assets.length + ' asset(s). States are shown separately.';
        renderInto(host, result.payload, age);
        if (remaining.length) {
          observationTimer = root.setTimeout(function () {
            if (current !== generation) return;
            banner.textContent = 'Observation expired. Reload this tenant. States UNKNOWN.';
            renderInto(host, null);
          }, Math.min.apply(Math, remaining));
        }
      }).catch(function () {
        if (current !== generation) return;
        banner.textContent = 'Request failed. States UNKNOWN.';
        renderInto(host, null);
      }).finally(function () {
        root.clearTimeout(timer);
        if (current === generation) pending = null;
      });
    });
  }

  var api = { ORDER: ORDER, normalize: normalize, renderAsset: renderAsset, renderInto: renderInto, unknownStates: unknownStates, observationRemaining: observationRemaining };
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.SZLReleaseLifecycle = api;

  if (root.document) {
    var start = function () {
      if (root.document.getElementById('load') && root.document.getElementById('host')) bindPage(root.document);
      else mountConsole(root.document);
    };
    if (root.document.readyState === 'loading') root.document.addEventListener('DOMContentLoaded', start);
    else start();
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);
