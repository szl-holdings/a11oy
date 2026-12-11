// SPDX-License-Identifier: Apache-2.0
// (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCI
//
// szl-receipt-gateway - read-only public proxy for estate receipts stored in
// the Hugging Face dataset SZLHOLDINGS/wave-logs.
//
// v3 (LAP120, 2026-12-10): fix layout regex double-.json append; strip
// Authorization on cross-host redirects (HF CDN presign contract).
//
// Provenance (LAP119B, 2026-12-08): the previously deployed worker had NO
// source-of-truth in the org; its deployed bundle was captured byte-exact
// from the Cloudflare API (see deployed/2026-12-bundle.mjs + README sha256).
// This file is the authored v2 that supersedes it, with three fixes:
//   1. HF_TOKEN secret binding - the dataset is PRIVATE, so the old unauth
//      upstream fetch returned 401 (upstream_401) for EVERY receipt. The
//      worker now sends an Authorization header when the binding exists and
//      fails closed (503 upstream_credential_absent) when it does not.
//   2. Nested receipt paths - wave-logs uses BOTH layouts:
//      mesh/<date>/<name>.json                  (1857 flat receipts)
//      mesh/<date>/ouroboros/<lap>/<name>.json  (800 nested receipts)
//      The old worker only served the flat layout.
//   3. /api/estate/healthz - the old healthz check (url === "/healthz") was
//      unreachable behind the zone route a-11-oy.com/api/estate/*.
//
// Contract (unchanged hardening): GET only; query strings rejected;
// non-canonical and percent-encoded paths rejected; path traversal rejected;
// upstream redirects only followed to huggingface.co / *.huggingface.co /
// *.hf.co; responses capped at MAX_BYTES; JSON only.

const ALLOWED_ORIGIN = "https://huggingface.co";
const MAX_BYTES = 262144; // 256 KiB
const JSON_H = { "Content-Type": "application/json" };
const UPSTREAM_TIMEOUT_MS = 10000;

const pathSafe = (p) =>
  !p.includes("..") && !p.includes("%") && !p.includes("\\") && !p.includes("/");

const locAllowed = (u) => {
  try {
    const h = new URL(u).hostname;
    return h === "huggingface.co" || h.endsWith(".huggingface.co") || h.endsWith(".hf.co");
  } catch {
    return false;
  }
};

const err = (status, code) =>
  new Response(JSON.stringify({ error: code }), { status, headers: JSON_H });

// flat: /api/estate/receipts/YYYY-MM-DD/<name>.json
const FLAT =
  /^\/api\/estate\/receipts\/(\d{4}-\d{2}-\d{2})\/([A-Za-z0-9_][A-Za-z0-9_.\-]{0,200})\.json$/;
// nested: /api/estate/receipts/YYYY-MM-DD/ouroboros/<lap>/<name>.json
const NESTED =
  /^\/api\/estate\/receipts\/(\d{4}-\d{2}-\d{2})\/ouroboros\/([A-Za-z0-9_][A-Za-z0-9_.\-]{0,80})\/([A-Za-z0-9_][A-Za-z0-9_.\-]{0,200})\.json$/;

export default {
  async fetch(request, env) {
    if (request.method !== "GET") return err(405, "GET only");
    const url = new URL(request.url);
    if (url.search) return err(400, "query strings rejected");
    if (url.pathname !== url.pathname.normalize())
      return err(400, "non-canonical path rejected");
    if (url.pathname.includes("%")) return err(400, "encoded path rejected");

    const healthz =
      url.pathname === "/healthz" || url.pathname === "/api/estate/healthz";
    if (healthz) {
      return new Response(
        JSON.stringify({
          status: "ok",
          service: "szl-receipt-gateway",
          upstream: "hf:SZLHOLDINGS/wave-logs",
          auth_binding: Boolean(env && env.HF_TOKEN),
          layouts: ["flat", "nested"],
        }),
        { headers: JSON_H }
      );
    }

    const token = env && env.HF_TOKEN ? String(env.HF_TOKEN) : "";
    if (!token) return err(503, "upstream_credential_absent");

    const mFlat = url.pathname.match(FLAT);
    const mNested = url.pathname.match(NESTED);
    if (!mFlat && !mNested) return err(404, "not_found");

    let tail;
    if (mNested) {
      const [, date, lap, name] = mNested;
      if (!pathSafe(date) || !pathSafe(lap) || !pathSafe(name))
        return err(404, "not_found");
      tail = date + "/ouroboros/" + lap + "/" + name + ".json";
    } else {
      const [, date, name] = mFlat;
      if (!pathSafe(date) || !pathSafe(name)) return err(404, "not_found");
      tail = date + "/" + name + ".json";
    }
    const upstream =
      ALLOWED_ORIGIN + "/datasets/SZLHOLDINGS/wave-logs/resolve/main/mesh/" + tail;

    const authHeaders = { Authorization: "Bearer " + token };
    try {
      let resp = await fetch(upstream, {
        method: "GET",
        headers: authHeaders,
        redirect: "manual",
        signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
      });
      if (resp.status >= 300 && resp.status < 400) {
        const loc = resp.headers.get("location") || "";
        const target = loc ? new URL(loc, upstream).toString() : "";
        if (!target || !locAllowed(target))
          return err(502, "upstream_redirect_rejected");
        resp = await fetch(target, {
          method: "GET",
          headers: new URL(target).hostname === "huggingface.co" ? authHeaders : {},
          redirect: "manual",
          signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
        });
        if (resp.status >= 300 && resp.status < 400)
          return err(502, "upstream_redirect_rejected");
      }
      if (!resp.ok) return err(502, "upstream_" + resp.status);
      const text = await resp.text();
      if (text.length > MAX_BYTES) return err(502, "upstream_too_large");
      try {
        JSON.parse(text);
      } catch {
        return err(502, "upstream_not_json");
      }
      return new Response(text, {
        headers: Object.assign({}, JSON_H, {
          "Cache-Control": "public, max-age=300",
          "X-Estate-Source": "hf-wave-logs",
        }),
      });
    } catch (e) {
      return err(
        502,
        e && e.name === "AbortError" ? "upstream_timeout" : "upstream_fetch_failed"
      );
    }
  },
};
