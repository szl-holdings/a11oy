var __defProp = Object.defineProperty;
var __name = (target, value) => __defProp(target, "name", { value, configurable: true });

// index.js
var index_default = {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const CORS = {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET"
    };
    if (request.method !== "GET") {
      return new Response("method not allowed", { status: 405, headers: CORS });
    }
    const cacheTtl = 900;
    const cache = caches.default;
    const cacheKey = new Request(url.toString(), { method: "GET" });
    let cached = await cache.match(cacheKey);
    if (url.pathname === "/healthz") {
      return Response.json({ status: "ok" }, { headers: CORS });
    }
    if (!cached) {
      if (url.pathname === "/v1/summary" || url.pathname === "/v1/snapshot") {
        const [gh, huggingface] = await Promise.all([
          githubInventory(),
          huggingfaceCounts()
        ]);
        const payload = { census_version: 2, github: gh, huggingface, generated_utc: (/* @__PURE__ */ new Date()).toISOString() };
        const complete = gh !== null && Object.values(huggingface).every(Number.isInteger);
        const cacheControl = complete ? `public, max-age=${cacheTtl}` : "no-store";
        const res = Response.json(payload, { headers: { ...CORS, "Cache-Control": cacheControl } });
        if (complete) ctx.waitUntil(cache.put(cacheKey, res.clone()));
        return res;
      }
      return Response.json({ error: "not found" }, { status: 404, headers: CORS });
    }
    return cached;
  }
};
async function githubInventory() {
  const repos = [];
  const ids = /* @__PURE__ */ new Set();
  try {
    for (let page = 1; page <= 10; page++) {
      const response = await fetch(
        `https://api.github.com/orgs/szl-holdings/repos?type=public&sort=created&direction=asc&per_page=100&page=${page}`,
        { headers: { "User-Agent": "szl-portal-worker", Accept: "application/json" } }
      );
      if (!response.ok) return null;
      const batch = await response.json();
      if (!Array.isArray(batch) || batch.length > 100) return null;
      for (const repo of batch) {
        if (!Number.isSafeInteger(repo?.id) || ids.has(repo.id) || repo.owner?.login?.toLowerCase() !== "szl-holdings" || repo.private !== false || typeof repo.archived !== "boolean") return null;
        ids.add(repo.id);
        repos.push(repo);
      }
      const next = /rel="next"/.test(response.headers.get("Link") || "");
      if (!next && batch.length < 100) return { ...summarize(repos), census_complete: true };
      if (next && batch.length !== 100) return null;
    }
  } catch {
  }
  return null;
}
__name(githubInventory, "githubInventory");
async function huggingfaceCounts() {
  async function count(kind) {
    try {
      const response = await fetch(`https://huggingface.co/api/${kind}?author=SZLHOLDINGS&limit=1000`);
      if (!response.ok || response.headers.has("Link")) return null;
      const rows = await response.json();
      if (!Array.isArray(rows) || rows.length >= 1e3) return null;
      const ids = /* @__PURE__ */ new Set();
      for (const row of rows) {
        if (typeof row?.id !== "string" || !row.id.startsWith("SZLHOLDINGS/") || row.id.length <= "SZLHOLDINGS/".length || Object.hasOwn(row, "private") && row.private !== false || ids.has(row.id)) return null;
        ids.add(row.id);
      }
      return ids.size;
    } catch {
      return null;
    }
  }
  __name(count, "count");
  const [models_public, datasets_public, spaces_public] = await Promise.all(
    ["models", "datasets", "spaces"].map(count)
  );
  return { models_public, datasets_public, spaces_public };
}
__name(huggingfaceCounts, "huggingfaceCounts");
function summarize(repos) {
  const active = repos.filter((r) => !r.archived);
  const langs = {};
  for (const r of active) {
    const l = r.language || "Other";
    langs[l] = (langs[l] || 0) + 1;
  }
  return { repos_total: repos.length, repos_active: active.length, repos_archived: repos.length - active.length, languages: langs };
}
__name(summarize, "summarize");
export {
  index_default as default
};
//# sourceMappingURL=index.js.map
