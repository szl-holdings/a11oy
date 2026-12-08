var __defProp = Object.defineProperty;
var __name = (target, value) => __defProp(target, "name", { value, configurable: true });

// src/index.mjs
var N = 9;
var BOX = 3;
var C = 9;
var CELLS = 81;
function buildPeers() {
  const peers = [];
  for (let r = 0; r < N; r++) {
    for (let c = 0; c < N; c++) {
      const s = /* @__PURE__ */ new Set();
      for (let k = 0; k < N; k++) {
        s.add(r * N + k);
        s.add(k * N + c);
      }
      const br = Math.floor(r / BOX) * BOX, bc = Math.floor(c / BOX) * BOX;
      for (let rr = br; rr < br + BOX; rr++)
        for (let cc = bc; cc < bc + BOX; cc++) s.add(rr * N + cc);
      s.delete(r * N + c);
      peers.push([...s]);
    }
  }
  return peers;
}
__name(buildPeers, "buildPeers");
var PEERS = buildPeers();
function conflicts(board) {
  let e = 0;
  for (let i = 0; i < CELLS; i++) {
    if (board[i] < 0) continue;
    for (const j of PEERS[i]) if (j > i && board[j] === board[i]) e++;
  }
  return e;
}
__name(conflicts, "conflicts");
function isValid(board) {
  return board.every((v) => v >= 0) && conflicts(board) === 0;
}
__name(isValid, "isValid");
function solve(puzzle, { chains = 4, maxSweeps = 200, seed = 0 } = {}) {
  let s = seed >>> 0 || 1;
  const rnd = /* @__PURE__ */ __name(() => {
    s ^= s << 13;
    s >>>= 0;
    s ^= s >> 17;
    s ^= s << 5;
    s >>>= 0;
    return s / 4294967296;
  }, "rnd");
  const clueMask = puzzle.map((v) => v >= 0);
  let best = null, bestE = Infinity, sweeps = 0;
  for (let ch = 0; ch < chains; ch++) {
    const board = puzzle.slice();
    for (let i = 0; i < CELLS; i++) if (!clueMask[i]) board[i] = Math.floor(rnd() * C);
    for (let sweep = 0; sweep < maxSweeps; sweep++) {
      sweeps++;
      const beta = 1 + 3 * sweep / maxSweeps;
      let updated = false;
      for (const i of shuffled(CELLS, rnd)) {
        if (clueMask[i]) continue;
        const counts = new Array(C).fill(0);
        for (const j of PEERS[i]) if (board[j] >= 0) counts[board[j]]++;
        if (counts[board[i]] === 0) continue;
        updated = true;
        const logits = counts.map((u) => -beta * u - 0.5 * rnd());
        const mx = Math.max(...logits);
        const ex = logits.map((l) => Math.exp(l - mx));
        const tot = ex.reduce((a, b) => a + b, 0);
        let pick = rnd() * tot, v = C - 1;
        for (let k = 0; k < C; k++) {
          pick -= ex[k];
          if (pick <= 0) {
            v = k;
            break;
          }
        }
        board[i] = v;
      }
      const e = conflicts(board);
      if (e < bestE) {
        bestE = e;
        best = board.slice();
      }
      if (e === 0) break;
      if (!updated) {
        for (let i = 0; i < CELLS; i++) if (!clueMask[i]) board[i] = Math.floor(rnd() * C);
      }
    }
  }
  const valid = isValid(best);
  return {
    answer: best,
    certificate: {
      answer: best,
      E_final: bestE,
      threshold: 0.5,
      margin: 0.5 - bestE,
      sweeps,
      valid,
      model: "handset-1w",
      n: 9,
      box: 3
    }
  };
}
__name(solve, "solve");
function shuffled(n, rnd) {
  const a = Array.from({ length: n }, (_, i) => i);
  for (let i = n - 1; i > 0; i--) {
    const j = Math.floor(rnd() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}
__name(shuffled, "shuffled");
var quota = /* @__PURE__ */ new Map();
var revenue = /* @__PURE__ */ new Map();
var today = /* @__PURE__ */ __name(() => (/* @__PURE__ */ new Date()).toISOString().slice(0, 10), "today");
function clientKey(request) {
  return (request.headers.get("cf-connecting-ip") || "unknown").slice(0, 64);
}
__name(clientKey, "clientKey");
function tierOf(request, env) {
  const keys = (env.PRO_API_KEYS || "").split(",").map((k) => k.trim()).filter(Boolean);
  const presented = request.headers.get("x-szl-api-key") || "";
  return keys.length > 0 && keys.includes(presented) ? "pro" : "free";
}
__name(tierOf, "tierOf");
function allowAndMeter(request, env) {
  const tier = tierOf(request, env);
  if (tier === "pro") {
    bump(revenue, "pro");
    return { ok: true, tier };
  }
  const key = clientKey(request);
  const d = today();
  let rec = quota.get(key);
  if (!rec || rec.day !== d) {
    rec = { day: d, count: 0 };
    quota.set(key, rec);
  }
  const cap = parseInt(env.FREE_DAILY_QUOTA || "20", 10);
  if (rec.count >= cap) return { ok: false, tier };
  rec.count++;
  bump(revenue, "free");
  return { ok: true, tier };
}
__name(allowAndMeter, "allowAndMeter");
function bump(map, k) {
  const d = today();
  const rec = map.get(d) || { free: 0, pro: 0 };
  rec[k]++;
  map.set(d, rec);
}
__name(bump, "bump");
var index_default = {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return Response.json({ ok: true, engine: "handset-1w", params: 0 });
    }
    if (request.method === "GET" && url.pathname === "/usage") {
      return Response.json({ day: today(), requests: [...revenue.entries()] });
    }
    if (request.method === "GET" && url.pathname === "/pricing") {
      return Response.json({
        free: { quota: env.FREE_DAILY_QUOTA || "20", scope: "client-side + limited API" },
        pro: { status: "private-beta", contact: "stephen@szlholdings.com" },
        docs: "https://github.com/szl-holdings/szl-cram/blob/main/docs/MONETIZATION.md"
      });
    }
    if (request.method === "POST" && url.pathname === "/solve") {
      const gate = allowAndMeter(request, env);
      if (!gate.ok) {
        return Response.json(
          { error: "free daily quota exceeded", upgrade: "docs/MONETIZATION.md", tier: gate.tier },
          { status: 429 }
        );
      }
      let body;
      try {
        body = await request.json();
      } catch {
        return bad("body must be JSON");
      }
      const puzzle = body.puzzle;
      if (!Array.isArray(puzzle) || puzzle.length !== CELLS) return bad("puzzle must be 81 cells");
      if (!puzzle.every((v) => Number.isInteger(v) && v >= -1 && v <= 8)) return bad("cells must be ints in -1..8");
      const t0 = Date.now();
      const result = solve(puzzle, {
        chains: Math.min(8, Math.max(1, body.chains || 4)),
        maxSweeps: Math.min(1e3, Math.max(10, body.max_sweeps || 200)),
        seed: Number.isInteger(body.seed) ? body.seed : 0
      });
      return Response.json({
        certificate: result.certificate,
        solve_ms: Date.now() - t0,
        tier: gate.tier
      });
    }
    return new Response("not found", { status: 404 });
  }
};
function bad(msg) {
  return Response.json({ error: msg }, { status: 400 });
}
__name(bad, "bad");
export {
  index_default as default
};
//# sourceMappingURL=index.js.map
