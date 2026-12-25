/*
 * SPDX-License-Identifier: Apache-2.0
 * © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
 *
 * szl-identity-badge v1 — the one reusable runtime-identity component.
 *
 * Contract (docs/HF_UNIVERSAL_FRONTEND_CONTRACT.md, "Runtime identity contract"):
 * every frontend shows the exact live backend identity reported by the same
 * origin's GET /api/build-info (schema szl.build-info/v1).
 *
 * Honest-state rules:
 * - Renders only what the endpoint reports. A missing endpoint, a malformed
 *   body, or an UNAVAILABLE state is shown as such — never substituted with a
 *   build-time label, a stored previous answer, or an invented revision.
 * - No caching: every page load re-reads the live endpoint (no-store). A
 *   stale cached identity label is a defect, not a convenience.
 * - Zero dependencies, zero CDN reads, no build step. Any shell mounts it
 *   with one element and one script tag.
 *
 * Mount (opt-in):
 *   <div data-szl-identity></div>
 *   <script src="/assets/szl-identity-badge.js" defer></script>
 * Optional auto-badge without a mount element: <body data-szl-identity-auto>
 */
(function () {
  'use strict';

  var ENDPOINT = '/api/build-info';
  var MOUNT_ATTR = 'data-szl-identity';
  var AUTO_ATTR = 'data-szl-identity-auto';
  var STYLE_ID = 'szl-identity-badge-style';

  var STYLE_TEXT =
    '.szl-identity-badge{display:inline-block;max-width:100%;padding:2px 8px;' +
    'border:1px solid rgba(127,127,127,.45);border-radius:999px;' +
    'font:500 11px/1.6 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;' +
    'color:inherit;text-decoration:none;white-space:nowrap;overflow:hidden;' +
    'text-overflow:ellipsis;vertical-align:middle}' +
    '.szl-identity-badge--observed{border-color:rgba(80,160,110,.55)}' +
    '.szl-identity-badge--unavailable{border-color:rgba(200,120,60,.6);' +
    'border-style:dashed}' +
    '@media (prefers-reduced-motion: no-preference){' +
    '.szl-identity-badge{transition:border-color .15s ease}}' +
    '.szl-identity-badge:focus-visible{outline:2px solid currentColor;' +
    'outline-offset:2px}';

  function ensureStyle(document) {
    if (document.getElementById(STYLE_ID)) return;
    var style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = STYLE_TEXT;
    document.head.appendChild(style);
  }

  function shortSha(revision) {
    return typeof revision === 'string' && revision.length >= 8 ? revision.slice(0, 8) : null;
  }

  function readBody(body) {
    if (!body || typeof body !== 'object') return null;
    var build = body.build || {};
    // The flagship's current envelope carries no schema field; require the
    // evidence fields both shapes share (status + build) and keep the
    // schema string as optional detail.
    if (typeof body.status !== 'string' || !build || typeof build !== 'object') return null;
    return {
      status: body.status,
      service: typeof body.service === 'string' ? body.service : null,
      spaceId: typeof body.space_id === 'string' ? body.space_id : null,
      state: typeof build.state === 'string' ? build.state : null,
      revision: typeof build.revision === 'string' ? build.revision : null,
      revisionSource:
        typeof build.revision_source === 'string' ? build.revision_source : null,
      schema: typeof body.schema === 'string' ? body.schema : null,
    };
  }

  function fetchIdentity() {
    if (typeof fetch !== 'function') return Promise.resolve({ kind: 'ENDPOINT_UNREACHABLE' });
    return fetch(ENDPOINT, {
      method: 'GET',
      cache: 'no-store',
      credentials: 'omit',
      headers: { Accept: 'application/json' },
    }).then(
      function (response) {
        if (!response.ok) return { kind: 'ENDPOINT_UNAVAILABLE', httpStatus: response.status };
        return response
          .json()
          .then(
            function (body) {
              var identity = readBody(body);
              if (!identity) return { kind: 'IDENTITY_MALFORMED' };
              return { kind: 'READ', identity: identity };
            },
            function () {
              return { kind: 'IDENTITY_MALFORMED' };
            }
          );
      },
      function () {
        return { kind: 'ENDPOINT_UNREACHABLE' };
      }
    );
  }

  function labelFor(result) {
    var identity = result && result.identity;
    if (!identity) {
      // Endpoint missing, unreachable, or non-JSON. Said, never faked.
      return {
        text: 'backend identity unavailable',
        detail:
          result && result.kind === 'ENDPOINT_UNAVAILABLE' && result.httpStatus
            ? 'GET ' + ENDPOINT + ' returned HTTP ' + result.httpStatus
            : 'GET ' + ENDPOINT + ' did not return a readable identity',
        state: 'unavailable',
      };
    }
    if (identity.status === 'OBSERVED' && identity.state === 'OBSERVED' && identity.revision) {
      var short = shortSha(identity.revision);
      var who = identity.service || identity.spaceId || 'backend';
      return {
        text: who + ' · build ' + short,
        detail:
          'revision ' +
          identity.revision +
          ' · ' +
          (identity.revisionSource || 'revision_source unavailable'),
        state: 'observed',
      };
    }
    return {
      text: 'backend identity unavailable',
      detail:
        'endpoint reachable but the build revision is ' +
        (identity.state || identity.status || 'not observed'),
      state: 'unavailable',
    };
  }

  function render(mount, result) {
    var label = labelFor(result);
    mount.textContent = '';
    mount.setAttribute('data-szl-identity-state', label.state);
    var link = document.createElement('a');
    link.href = ENDPOINT;
    link.className = 'szl-identity-badge szl-identity-badge--' + label.state;
    link.textContent = label.text;
    link.setAttribute('aria-label', 'Live backend identity: ' + label.detail);
    link.title = label.detail;
    mount.appendChild(link);
  }

  function mountPoints(root) {
    var mounts = Array.prototype.slice.call(
      (root || document).querySelectorAll('[' + MOUNT_ATTR + ']')
    );
    if (mounts.length === 0) {
      var host = document.querySelector('[' + AUTO_ATTR + ']') || document.body;
      if (host && host.hasAttribute(AUTO_ATTR)) {
        var created = document.createElement('div');
        created.setAttribute(MOUNT_ATTR, '');
        host.appendChild(created);
        mounts = [created];
      }
    }
    return mounts;
  }

  function init() {
    ensureStyle(document);
    var mounts = mountPoints(document);
    if (mounts.length === 0) return;
    fetchIdentity().then(function (result) {
      mounts.forEach(function (mount) {
        render(mount, result);
      });
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
})();
