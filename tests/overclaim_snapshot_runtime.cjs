const assert = require("node:assert/strict");
const { createHash, webcrypto } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const html = fs.readFileSync(path.resolve(__dirname, "../a11oy_landing.html"), "utf8");
const script = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script\b[^>]*>/gi)]
  .map(match => match[1]).find(source => source.includes("async function loadOverclaimMetrics()"));
// Isolate the real hydration path from the landing page's unrelated network requests.
const block = script.slice(script.indexOf("  const $ ="), script.indexOf("  function lamChip("));
const now = Date.parse("2026-12-01T02:00:00Z");
class Clock extends Date { static now() { return now; } }

async function hydrate(observedAt, corruptDigest = false) {
  const elements = new Map();
  const document = {getElementById(id) {
    if (!elements.has(id)) {
      const classes = new Set();
      elements.set(id, {textContent: "", innerHTML: "", classes, classList: {
        add: value => classes.add(value), remove: value => classes.delete(value),
        toggle: (value, set) => set ? classes.add(value) : classes.delete(value)
      }});
    }
    return elements.get(id);
  }};
  const ledger = JSON.stringify({maturity: "MEASURED",
    snapshot: {state: "SNAPSHOT", exhaustive: false, observed_at: observedAt},
    metrics: {ci_detected_incidents: 1, correction_time_sample_size: 1,
      observed_correction_time_display: "10h", aggregation: "single_observation"}});
  const manifest = {maturity: "MEASURED", snapshot: {
    state: "SNAPSHOT", remote_refresh_required_for_current_state: true
  }, ledger: {sha256: corruptDigest ? "0".repeat(64) : createHash("sha256").update(ledger).digest("hex")}};
  const fetch = async url => url.endsWith(".evidence.json")
    ? {ok: true, json: async () => manifest} : {ok: true, text: async () => ledger};
  await vm.runInNewContext(block + "\nloadOverclaimMetrics();", {
    document, fetch, crypto: webcrypto, TextEncoder, Date: Clock
  });
  return {chip: elements.get("hs-overclaims-chip").innerHTML, count: elements.get("hs-overclaims")};
}

for (const [label, observation, stale, expectedDate] of [
  ["source ledger", "2026-07-25T23:50:00Z", true, "2026-07-25"],
  ["15 UTC days", "2026-11-16T23:59:59Z", true, "2026-11-16"],
  ["14 UTC days", "2026-11-17T00:00:00Z", false, "2026-11-17"],
  ["UTC-offset boundary", "2026-11-17T00:15:00+01:00", true, "2026-11-16"],
  ["same instant", "2026-12-01T02:00:00Z", false, "2026-12-01"]
]) test(label, async () => {
  const {chip, count} = await hydrate(observation);
  assert.equal(chip.includes("STALE SNAPSHOT"), stale);
  assert.ok(chip.includes("SNAPSHOT " + expectedDate + " · DIGEST OK · HTTP 200 is REACHABLE"));
  assert.equal(count.textContent, "1");
  assert.equal(count.classes.has("proof"), !stale);
});

for (const [label, observation, badDigest] of [
  ["future", "2026-12-01T02:00:01Z", false],
  ["invalid calendar date", "2026-02-30T01:00:00Z", false],
  ["ambiguous timestamp", "2026-11-16T05:00:00", false],
  ["unparseable", "yesterday", false],
  ["missing", null, false],
  ["tampered digest", "2026-11-20T01:00:00Z", true]
]) test(label, async () => {
  const {chip, count} = await hydrate(observation, badDigest);
  assert.ok(chip.includes("SOURCE UNAVAILABLE"));
  assert.ok(!chip.includes("DIGEST OK"));
  assert.equal(count.textContent, "—");
  assert.ok(!count.classes.has("proof"));
});
