var __defProp = Object.defineProperty;
var __name = (target, value) => __defProp(target, "name", { value, configurable: true });

// worker.js
var MAX_BYTES = 512e3;
var ALLOWED_ORIGIN = "https://huggingface.co";
var VERSION = "0.2.1";
var UA = "szl-receipt-gateway/" + VERSION;
var HOP_HEADERS = { "User-Agent": UA, Accept: "application/json" };
var JSON_H = {
  "Content-Type": "application/json",
  "Access-Control-Allow-Origin": "*",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer"
};
var ERR_H = Object.assign({}, JSON_H, { "Cache-Control": "no-store" });
function err(status, code) {
  return new Response(JSON.stringify({ error: code }), { status, headers: ERR_H });
}
__name(err, "err");
function pathSafe(p) {
  return !p.includes("..") && !p.includes("%") && !p.includes("\\") && !p.includes("/");
}
__name(pathSafe, "pathSafe");
function locAllowed(loc) {
  if (!loc) return false;
  let u;
  try {
    u = new URL(loc);
  } catch (e) {
    return false;
  }
  if (u.protocol !== "https:") return false;
  if (u.username || u.password) return false;
  if (u.port && u.port !== "443") return false;
  const h = u.hostname.toLowerCase();
  return h === "huggingface.co" || h.endsWith(".huggingface.co") || h.endsWith(".hf.co");
}
__name(locAllowed, "locAllowed");
var worker_default = {
  async fetch(request) {
    if (request.method !== "GET") return err(405, "GET only");
    const url = new URL(request.url);
    if (url.search) return err(400, "query strings rejected");
    if (url.pathname !== url.pathname.normalize()) return err(400, "non-canonical path rejected");
    if (url.pathname.includes("%")) return err(400, "encoded path rejected");
    if (url.pathname === "/healthz") {
      return new Response(JSON.stringify({ ok: true, service: "szl-receipt-gateway", version: VERSION }), { headers: ERR_H });
    }
    const m = url.pathname.match(/^\/api\/estate\/receipts\/(\d{4}-\d{2}-\d{2})\/([A-Za-z0-9_][A-Za-z0-9_.\-]{0,200})$/);
    if (!m || !pathSafe(m[1]) || !pathSafe(m[2])) return err(404, "not_found");
    const upstream = ALLOWED_ORIGIN + "/datasets/SZLHOLDINGS/wave-logs/resolve/main/mesh/" + m[1] + "/" + m[2] + ".json";
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 15e3);
    try {
      let resp = await fetch(upstream, {
        method: "GET",
        redirect: "manual",
        signal: ctrl.signal,
        headers: HOP_HEADERS,
        cf: { cacheTtl: 300, cacheEverything: true }
      });
      if (resp.status >= 300 && resp.status < 400) {
        const loc = resp.headers.get("Location");
        let target = null;
        if (loc) {
          try {
            target = new URL(loc, upstream).toString();
          } catch (e) {
            target = null;
          }
        }
        if (!target || !locAllowed(target)) return err(502, "upstream_redirect_rejected");
        const resp2 = await fetch(target, {
          method: "GET",
          redirect: "manual",
          signal: ctrl.signal,
          headers: HOP_HEADERS
        });
        if (resp2.status >= 300 && resp2.status < 400) return err(502, "upstream_redirect_rejected");
        resp = resp2;
      }
      if (resp.status === 404) return err(404, "not_found");
      if (!resp.ok) return err(502, "upstream_" + resp.status);
      const text = await resp.text();
      if (text.length > MAX_BYTES) return err(502, "upstream_too_large");
      const parsed = JSON.parse(text);
      return new Response(JSON.stringify({ mesh_date: m[1], mesh_file: m[2] + ".json", receipt: parsed }), {
        status: 200,
        headers: Object.assign({}, JSON_H, { "Cache-Control": "public, max-age=300", "X-Estate-Source": "hf-wave-logs" })
      });
    } catch (e) {
      return err(502, e && e.name === "AbortError" ? "upstream_timeout" : "upstream_fetch_failed");
    } finally {
      clearTimeout(timer);
    }
  }
};
export {
  worker_default as default
};
//# sourceMappingURL=worker.js.map
