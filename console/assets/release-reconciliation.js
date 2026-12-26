/* Release reconciliation dashboard — read-only, verified registry data only.
 * The production console has no hardcoded services or production badges.  All
 * rows and graph nodes come from GET /api/a11oy/v1/release/reconciliation.
 * The table is a native, keyboard-accessible fallback for the SVG graph.
 * SPDX-License-Identifier: Apache-2.0
 */
(function () {
  'use strict';

  var ENDPOINT = '/api/a11oy/v1/release/reconciliation';
  var STAGES = ['BUILD', 'PUBLISH', 'DEPLOY', 'VERIFY'];
  var current = { offset: 0, limit: 50, payload: null };

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] || c;
    });
  }
  function el(id) { return document.getElementById(id); }
  function html(id, value) { var node = el(id); if (node) node.innerHTML = value; }
  function text(id, value) { var node = el(id); if (node) node.textContent = value == null ? 'UNKNOWN' : String(value); }
  function stateClass(state) {
    if (state === 'PRODUCTION_READY' || state === 'PASS') return 'b-live';
    if (state === 'DENIED' || state === 'FAIL') return 'b-err';
    if (state === 'DEGRADED' || state === 'STALE' || state === 'NOT_READY') return 'b-gold';
    return '';
  }
  function badge(state, reason) {
    return '<span class="badge ' + stateClass(state) + '">' + esc(state || 'UNKNOWN') + '</span>' +
      (reason ? '<div class="mono dim" style="font-size:10px;margin-top:.25rem">' + esc(reason) + '</div>' : '');
  }
  function revision(value) {
    var v = value == null ? 'UNKNOWN' : String(value);
    return '<code title="' + esc(v) + '" style="word-break:break-all">' + esc(v) + '</code>';
  }
  function age(seconds) {
    if (seconds == null || isNaN(Number(seconds))) return 'UNKNOWN';
    var n = Math.max(0, Number(seconds));
    if (n < 60) return n + 's';
    if (n < 3600) return Math.floor(n / 60) + 'm ' + (n % 60) + 's';
    if (n < 86400) return Math.floor(n / 3600) + 'h ' + Math.floor((n % 3600) / 60) + 'm';
    return Math.floor(n / 86400) + 'd ' + Math.floor((n % 86400) / 3600) + 'h';
  }
  function valueText(value) {
    return typeof value === 'string' ? value : JSON.stringify(value);
  }
  function link(value, label) {
    if (!value || !/^https:\/\//i.test(String(value))) return '<span class="mono dim">UNKNOWN</span>';
    return '<a href="' + esc(value) + '" target="_blank" rel="noopener noreferrer">' + esc(label || value) + '</a>';
  }
  function stageBadges(item) {
    var stages = item.stages || {};
    return STAGES.map(function (name) {
      var stage = stages[name] || { state: 'UNKNOWN' };
      return '<span class="badge ' + stateClass(stage.state) + '" style="margin:.15rem" title="' + esc(name) + ' stage">' +
        esc(name) + ': ' + esc(stage.state || 'UNKNOWN') + '</span>' +
        (stage.evidence_link ? ' ' + link(stage.evidence_link, 'evidence') : '');
    }).join(' ');
  }
  function evidenceSummary(item) {
    var accessibility = item.accessibility || {};
    var provenance = item.provenance || {};
    return '<div class="mono dim" style="font-size:10px;margin-top:.25rem">Accessibility: ' +
      esc(accessibility.state || 'UNKNOWN') +
      (accessibility.wcag_version ? ' · WCAG ' + esc(accessibility.wcag_version) : '') +
      '<br>Provenance: ' + esc(provenance.state || 'UNKNOWN') +
      (provenance.commit_sha ? ' · ' + esc(provenance.commit_sha) : '') + '</div>';
  }
  function evidenceDetails(item) {
    var evidence = Array.isArray(item.evidence) ? item.evidence : [];
    var rows = evidence.map(function (entry) {
      return '<li>' + esc(entry.kind || 'EVIDENCE') + ': ' + badge(entry.state || 'UNKNOWN') +
        ' ' + link(entry.link, 'open evidence') + '</li>';
    }).join('');
    if (!rows) rows = '<li class="mono dim">UNKNOWN — no evidence link was returned</li>';
    var publication = item.publication || {};
    var differences = Array.isArray(publication.differences) ? publication.differences : [];
    if (differences.length) {
      rows += differences.map(function (difference) {
        return '<li>Difference ' + esc(difference.field || 'UNKNOWN') +
          ': existing=' + esc(valueText(difference.existing)) +
          ' · intended=' + esc(valueText(difference.intended)) + '</li>';
      }).join('');
    }
    var accessibility = item.accessibility || {};
    var provenance = item.provenance || {};
    var attestation = provenance.attestation || {};
    rows += '<li>Accessibility: ' + badge(accessibility.state || 'UNKNOWN') +
      ' · WCAG ' + esc(accessibility.wcag_version || 'UNKNOWN') +
      ' · automated ' + esc(accessibility.automated_result || 'UNKNOWN') +
      ' · owner ' + esc(accessibility.owner || 'UNKNOWN') + '</li>';
    rows += '<li>Provenance: ' + badge(provenance.state || 'UNKNOWN') +
      ' · commit ' + esc(provenance.commit_sha || 'UNKNOWN') +
      ' · artifact ' + esc(provenance.artifact_sha256 || 'UNKNOWN') + '</li>';
    rows += '<li>Attestation: ' + esc(attestation.kind || 'UNKNOWN') +
      ' · SBOM ' + esc(attestation.sbom_sha256 || 'UNKNOWN') +
      ' · human approval ' + esc(provenance.human_approved_by || 'UNKNOWN') + '</li>';
    return '<details class="raw"><summary>Evidence drill-down</summary>' +
      '<ul style="margin:.5rem 0;padding-left:1.2rem">' + rows + '</ul>' +
      '<div class="mono dim" style="font-size:10px">Registry record: ' + esc(item.registry_record_id || 'UNKNOWN') +
      '<br>Last successful verification: ' + esc(item.last_successful_verification || 'UNKNOWN') +
      '<br>Exact-byte retry: ' + esc(publication.exact_byte_retry ? 'YES — no duplicate side effect' : 'NO / UNKNOWN') + '</div></details>';
  }
  function tableRow(item) {
    var freshness = item.freshness || {};
    return '<tr><th scope="row">' + esc(item.service || 'UNKNOWN') + '</th>' +
      '<td>' + esc((item.dependencies || []).join(', ') || 'NONE') + '</td>' +
      '<td>' + badge(item.state, item.reason_code) + '</td>' +
      '<td>' + revision(item.expected_revision) + '</td>' +
      '<td>' + revision(item.observed_revision) + '</td>' +
      '<td>' + esc(age(item.age_seconds)) + '<br><span class="mono dim">' + esc(freshness.state || 'UNKNOWN') + '</span></td>' +
      '<td>' + esc(item.last_successful_verification || 'UNKNOWN') + '</td>' +
      '<td>' + stageBadges(item) + '</td>' +
      '<td>' + link(item.evidence_link, 'registry evidence') + evidenceSummary(item) + evidenceDetails(item) + '</td></tr>';
  }
  function unresolvedFooter(payload) {
    var graph = payload.graph || {};
    var unresolved = Array.isArray(graph.unresolved_dependencies) ? graph.unresolved_dependencies : [];
    if (!unresolved.length) return '';
    return '<p class="mono dim" style="margin-top:.6rem">Unresolved or off-page dependencies: ' +
      unresolved.map(function (entry) { return esc(entry.source) + ' → ' + esc(entry.target); }).join('; ') +
      '. No placeholder nodes were created.</p>';
  }
  function renderTable(payload) {
    var items = Array.isArray(payload.items) ? payload.items : [];
    var pagination = payload.pagination || {};
    if (!items.length) {
      return '<table class="dtbl"><caption>Accessible release evidence table — no verified rows on this page</caption>' +
        '<thead><tr><th scope="col">Service</th><th scope="col">Dependencies</th><th scope="col">State</th><th scope="col">Expected</th><th scope="col">Observed</th>' +
        '<th scope="col">Age</th><th scope="col">Last verification</th><th scope="col">Stages</th><th scope="col">Evidence</th></tr></thead>' +
        '<tbody><tr><td colspan="9" role="status">' + esc(payload.reason_code || 'UNKNOWN') + ' — no verified registry rows</td></tr></tbody></table>' + unresolvedFooter(payload);
    }
    return '<table class="dtbl"><caption>Accessible release evidence table — ' +
      esc(pagination.count || items.length) + ' of ' + esc(pagination.total || items.length) + ' verified records</caption>' +
      '<thead><tr><th scope="col">Service</th><th scope="col">Dependencies</th><th scope="col">State / reason</th><th scope="col">EXPECTED revision</th>' +
      '<th scope="col">OBSERVED revision</th><th scope="col">Actual age / freshness</th><th scope="col">Last successful verification</th>' +
      '<th scope="col">BUILD · PUBLISH · DEPLOY · VERIFY</th><th scope="col">Evidence</th></tr></thead><tbody>' +
      items.map(tableRow).join('') + '</tbody></table>' + unresolvedFooter(payload);
  }
  function renderGraph(graph) {
    var nodes = Array.isArray(graph.nodes) ? graph.nodes : [];
    var edges = Array.isArray(graph.edges) ? graph.edges : [];
    if (graph.verified_only !== true) {
      return '<p role="status" class="mono dim">UNKNOWN — graph is not marked verified-only; no nodes were rendered.</p>';
    }
    if (!nodes.length) {
      return '<p role="status" class="mono dim">UNKNOWN — no verified registry graph nodes. The accessible table remains available.</p>';
    }
    // A small deterministic layout; the table below is the accessible equivalent.
    var positions = {};
    nodes.forEach(function (node, index) {
      positions[node.id] = { x: 90 + (index % 3) * 250, y: 65 + Math.floor(index / 3) * 135 };
    });
    var height = Math.max(180, 100 + Math.ceil(nodes.length / 3) * 135);
    var lines = edges.map(function (edge) {
      var from = positions[edge.source], to = positions[edge.target];
      if (!from || !to) return '';
      return '<line x1="' + from.x + '" y1="' + from.y + '" x2="' + to.x + '" y2="' + to.y +
        '" stroke="#5fb3a3" stroke-width="2" aria-hidden="true" />';
    }).join('');
    var shapes = nodes.map(function (node) {
      var p = positions[node.id];
      var color = node.state === 'PRODUCTION_READY' ? '#5fb3a3' : node.state === 'DENIED' ? '#b06a5a' : '#c9a05f';
      return '<g transform="translate(' + p.x + ',' + p.y + ')"><title>' + esc(node.service + ' — ' + node.state + ' — ' + node.reason_code) + '</title>' +
        '<rect x="-82" y="-38" width="164" height="76" rx="8" fill="#0e1626" stroke="' + color + '" stroke-width="2" />' +
        '<text x="0" y="-10" text-anchor="middle" fill="#f5f5f5" font-size="13">' + esc(node.service) + '</text>' +
        '<text x="0" y="12" text-anchor="middle" fill="' + color + '" font-size="11">' + esc(node.state) + '</text>' +
        '<text x="0" y="29" text-anchor="middle" fill="#9a9a9a" font-size="9">' + esc(node.reason_code) + '</text></g>';
    }).join('');
    return '<svg viewBox="0 0 760 ' + height + '" role="img" aria-labelledby="rr-graph-title rr-graph-desc" style="width:100%;max-width:760px;height:auto">' +
      '<title id="rr-graph-title">Verified release dependency graph — current page</title>' +
      '<desc id="rr-graph-desc">' + esc(nodes.length) + ' graph nodes on this page, all from verified registry records. The accessible table contains the same page rows and unresolved dependencies.</desc>' +
      lines + shapes + '</svg>' +
      (graph.unresolved_dependencies && graph.unresolved_dependencies.length ?
        '<p class="mono dim">Unresolved dependencies are listed in the table; no placeholder nodes were created.</p>' : '');
  }
  function renderPagination(payload) {
    var p = payload.pagination || {};
    var offset = Number(p.offset || 0), limit = Number(p.limit || 50), total = Number(p.total || 0);
    var previous = Math.max(0, offset - limit), next = offset + limit;
    return '<button class="btn" onclick="releaseReconciliationLoad(' + previous + ')" ' + (offset <= 0 ? 'disabled' : '') + '>Previous</button>' +
      '<span class="mono dim" style="align-self:center">offset ' + esc(offset) + ' · ' + esc(total) + ' total</span>' +
      '<button class="btn" onclick="releaseReconciliationLoad(' + next + ')" ' + (!p.has_more ? 'disabled' : '') + '>Next</button>' +
      '<button class="btn teal" onclick="releaseReconciliationLoad(' + offset + ')">Refresh</button>';
  }
  function renderPayload(payload) {
    current.payload = payload;
    var registry = payload.registry || {};
    text('rr-registry-state', registry.status || 'UNKNOWN');
    text('rr-registry-reason', registry.reason_code || 'UNKNOWN');
    text('rr-observed-at', payload.observed_at || 'UNKNOWN');
    text('rr-overall-state', payload.state || 'UNKNOWN');
    text('rr-overall-reason', payload.reason_code || 'UNKNOWN');
    var counts = payload.state_counts || {};
    text('rr-state-counts', Object.keys(counts).map(function (key) { return key + '=' + counts[key]; }).join(' · ') || 'UNKNOWN');
    html('rr-summary', '<p role="status"><strong>' + esc(payload.state || 'UNKNOWN') + '</strong> · ' +
      esc(payload.reason_code || 'UNKNOWN') + ' · registry ' + esc(registry.status || 'UNKNOWN') +
      ' · ' + esc(registry.record_count || 0) + ' verified records</p>' +
      '<p class="mono dim">Read-only observation at ' + esc(payload.observed_at || 'UNKNOWN') +
      '. No placeholder data or unsigned production badge is rendered.</p>');
    html('rr-graph', renderGraph(payload.graph || {}));
    html('rr-table', renderTable(payload));
    html('rr-pagination', renderPagination(payload));
  }
  function renderUnavailable(message, reasonCode) {
    var reason = reasonCode || 'REGISTRY_UNAVAILABLE';
    text('rr-registry-state', 'UNKNOWN');
    text('rr-registry-reason', reason);
    text('rr-overall-state', 'UNKNOWN');
    text('rr-overall-reason', reason);
    text('rr-observed-at', 'UNKNOWN');
    text('rr-state-counts', 'UNKNOWN');
    html('rr-summary', '<p role="alert">UNKNOWN — ' + esc(message) + ' · ' + esc(reason) + '. No release badge or graph node was fabricated.</p>');
    html('rr-graph', '<p role="status" class="mono dim">UNKNOWN — verified graph unavailable.</p>');
    html('rr-table', renderTable({ items: [], reason_code: reason, pagination: {} }));
    html('rr-pagination', '<button class="btn" onclick="releaseReconciliationLoad(0)">Retry</button>');
  }
  async function load(offset) {
    var requested = Number.isFinite(Number(offset)) ? Math.max(0, Number(offset)) : 0;
    current.offset = requested;
    text('rr-overall-state', 'UNKNOWN');
    text('rr-overall-reason', 'LOADING_VERIFIED_REGISTRY');
    html('rr-summary', '<p role="status">Loading verified release evidence…</p>');
    try {
      var response = await fetch(ENDPOINT + '?limit=' + encodeURIComponent(current.limit) + '&offset=' + encodeURIComponent(requested), {
        method: 'GET',
        headers: { Accept: 'application/json' },
        cache: 'no-store'
      });
      var payload = await response.json();
      // Only a successful HTTP response may render a positive readiness state.
      // Error payloads are downgraded to UNKNOWN with their actual reason.
      if (!response.ok) {
        var reason = payload.reason_code || (response.status === 422 ? 'INVALID_PAGINATION' : 'HTTP_' + response.status);
        renderUnavailable('HTTP ' + response.status, reason);
        return;
      }
      renderPayload(payload);
    } catch (error) {
      renderUnavailable(error && error.message ? error.message : 'endpoint unavailable');
    }
  }

  window.releaseReconciliationLoad = load;
  window.releaseReconciliationRender = async function (container) {
    container.innerHTML =
      '<div class="kpis">' +
        '<div class="kpi"><div class="k">Registry</div><div class="v" id="rr-registry-state">UNKNOWN</div><div class="d" id="rr-registry-reason">loading verified registry</div></div>' +
        '<div class="kpi"><div class="k">Overall</div><div class="v" id="rr-overall-state">UNKNOWN</div><div class="d" id="rr-overall-reason">not evaluated</div></div>' +
        '<div class="kpi"><div class="k">Observed at</div><div class="v" id="rr-observed-at" style="font-size:1rem">UNKNOWN</div><div class="d">request-time UTC</div></div>' +
        '<div class="kpi"><div class="k">States</div><div class="v" id="rr-state-counts" style="font-size:1rem">UNKNOWN</div><div class="d">per-service evidence</div></div>' +
      '</div>' +
      '<div class="card"><div class="card-h"><span class="card-t">Release reconciliation</span><span class="card-ep">read-only · verified registry only</span></div><div id="rr-summary"></div></div>' +
      '<div class="card"><div class="card-h"><span class="card-t">Dependency graph</span><span class="card-ep">verified nodes only</span></div><div id="rr-graph"></div></div>' +
      '<div class="card"><div class="card-h"><span class="card-t">Accessible evidence table</span><span class="card-ep">EXPECTED vs OBSERVED · stages · freshness</span></div><div id="rr-table"></div></div>' +
      '<div class="btns" id="rr-pagination"></div>' +
      '<div class="honesty"><b>Honesty boundary.</b> Every graph node must originate from a verified registry record. ' +
      'DEGRADED, STALE, UNKNOWN, and DENIED are explicit states; no fake production badge or placeholder service is shown.</div>';
    await load(0);
  };
})();
