"use strict";

// This digest binds the exact ledger wording, verdicts, 24 theorem/axiom
// lists, review status and offline checks, including the final line feed.
const SHA256 = "deed2d76f1a0474eea735def5d1108863fb45d582fdc945e9648f74088b55a69";
const SOURCE = "766f2baf15f3ec6b9182a3da8cf86b9686817b81";
const LEAN = "c4c42baf107f2cd5ec11ac3958fbd8fd06a875c8";
const COUNTS = { F1: 2, F4: 7, F7: 6, F11: 1, F12: 1, F18: 2, F19: 2, F22: 3 };
const LIMIT = 65536;

function checkShape(report) {
  const names = new Set();
  if (report.source !== SOURCE || report.lean_pin !== LEAN ||
      report.status !== "DRAFT_FOR_OWNER_REVIEW" || report.normative !== false ||
      report.ledger !== "reviews/v26-locked-eight-claim-ledger.json" ||
      !Array.isArray(report.claims) || report.claims.length !== 8) {
    throw new Error("Unexpected review metadata.");
  }
  for (const [index, claim] of report.claims.entries()) {
    if (claim.id !== Object.keys(COUNTS)[index] ||
        !["EXCEEDS", "PARTIAL", "MARGINAL"].includes(claim.verdict) ||
        typeof claim.scope !== "string" || !claim.scope.startsWith(claim.id + " [locked]") ||
        !Array.isArray(claim.carriers) || claim.carriers.length !== COUNTS[claim.id]) {
      throw new Error("Unexpected claim or declaration count.");
    }
    for (const item of claim.carriers) {
      if (item.allowed !== true || typeof item.theorem !== "string" ||
          !item.theorem.startsWith("Puriq.Formula.Proved." + claim.id.toLowerCase() + "_") ||
          names.has(item.theorem) || !Array.isArray(item.axioms) ||
          !item.axioms.every(a => a === "propext" || a === "Quot.sound")) {
        throw new Error("Unexpected theorem or dependency.");
      }
      names.add(item.theorem);
    }
  }
}

async function verify(bytes, subtle) {
  if (!subtle) throw new Error("SHA-256 unavailable. Open with a browser that supports Web Crypto.");
  if (bytes.byteLength > LIMIT) throw new Error("Report exceeds the size limit.");
  const copy = new Uint8Array(bytes).slice();
  const digest = new Uint8Array(await subtle.digest("SHA-256", copy));
  const hex = Array.from(digest, b => b.toString(16).padStart(2, "0")).join("");
  if (hex !== SHA256) throw new Error("This file differs from the pinned review. No evidence loaded.");
  const report = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(copy));
  checkShape(report);
  return report;
}

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function showClaim(claim) {
  const article = document.createElement("article");
  const heading = element("h2", claim.id);
  heading.append(element("span", claim.verdict));
  const details = document.createElement("details");
  details.append(element("summary", "Lean declarations and axioms (" + claim.carriers.length + ")"));
  for (const item of claim.carriers) {
    details.append(element("code", item.theorem),
      element("p", item.axioms.length ? item.axioms.join(", ") : "No axioms reported"));
  }
  article.append(heading, element("p", claim.scope), details);
  return article;
}

function connect() {
  const picker = document.getElementById("file");
  const status = document.getElementById("status");
  const filter = document.getElementById("filter");
  const results = document.getElementById("claims");
  const pins = document.getElementById("pins");
  let generation = 0;
  let selected = [];
  const draw = () => {
    const rows = selected.filter(c => !filter.value || c.verdict === filter.value);
    results.replaceChildren(...rows.map(showClaim));
    status.textContent = "Pinned draft matched. Showing " + rows.length + " of 8 claims.";
  };
  filter.addEventListener("change", draw);
  picker.addEventListener("change", async () => {
    const current = ++generation;
    selected = [];
    filter.disabled = true;
    filter.value = "";
    pins.replaceChildren();
    results.replaceChildren();
    const file = picker.files[0];
    status.textContent = file ? "Checking the report…" : "Choose claims.json to begin.";
    if (!file) return;
    try {
      if (file.size > LIMIT) throw new Error("Report exceeds the size limit.");
      const report = await verify(await file.arrayBuffer(), globalThis.crypto?.subtle);
      if (current !== generation) return;
      selected = report.claims;
      pins.append(element("code", "Papers  " + report.source), element("code", "Lean    " + report.lean_pin));
      filter.disabled = false;
      draw();
    } catch (error) {
      if (current === generation) status.textContent = error.message;
    }
  });
}

if (typeof module !== "undefined") module.exports = { verify, checkShape };
else connect();
