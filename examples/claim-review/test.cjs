"use strict";

const assert = require("node:assert/strict");
const { webcrypto } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { verify, checkShape } = require("./review.js");

async function run() {
  const raw = readFileSync(process.argv[2]);
  const report = await verify(raw, webcrypto.subtle);
  assert.equal(report.claims.length, 8);
  assert.equal(report.claims.flatMap(c => c.carriers).length, 24);
  assert.deepEqual(report.claims[0].carriers[0].axioms, []);
  assert.deepEqual(report.claims.at(-1).carriers.at(-1).axioms, ["Quot.sound", "propext"]);

  const invalid = [
    r => { r.source = "0".repeat(40); },
    r => { r.lean_pin = "1".repeat(40); },
    r => { r.normative = true; },
    r => { r.claims[2] = r.claims[0]; },
    r => { r.claims[1].carriers.pop(); },
    r => { r.claims[1].carriers[0].allowed = false; },
    r => { r.claims[0].carriers[0].axioms.push("sorryAx"); },
    r => { r.claims[0].carriers[1] = r.claims[0].carriers[0]; },
  ];
  for (const change of invalid) {
    const altered = JSON.parse(raw.toString("utf8"));
    change(altered);
    assert.throws(() => checkShape(altered));
  }
  // A different but well-shaped verdict or dependency must also fail.
  for (const altered of [
    raw.toString("utf8").replace("EXCEEDS", "PARTIAL"),
    raw.toString("utf8").replace("propext", "Quot.sound"),
    raw.toString("utf8").replace("reflexive equality", "replay guarantee"),
    raw.toString("utf8").trimEnd(),
  ]) {
    await assert.rejects(verify(Buffer.from(altered), webcrypto.subtle), /differs/);
  }
  await assert.rejects(verify(Buffer.alloc(65537), webcrypto.subtle), /size/);
  await assert.rejects(verify(raw, undefined), /unavailable/);
  console.log("Pinned claims.json matched, 8 claims and 24 carriers. All refusal checks passed.");
}

run().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
