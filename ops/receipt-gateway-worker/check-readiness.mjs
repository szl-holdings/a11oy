// SPDX-License-Identifier: Apache-2.0
// Read-only transport check. No credentials, worker changes, user URLs or receipt bodies in logs.
import { createHash } from "node:crypto";
import { pathToFileURL } from "node:url";

const HOSTS = ["a-11-oy.com", "a11oy.net"];
const PATHS = {
  health: "healthz",
  flat: "receipts/2026-12-06/lap118_receipt.json",
  nested: "receipts/2026-12-12/ouroboros/lap214-joule-tape/lap214_receipt.json",
};
const LIMIT = 256 * 1024;
const service = "szl-receipt-gateway";

// Keep the deadline in force through the streamed body. Bound decompressed bytes.
async function readBounded(response) {
  const chunks = [];
  let length = 0;
  for await (const chunk of response.body) {
    length += chunk.length;
    if (length > LIMIT) return null;
    chunks.push(chunk);
  }
  return Buffer.concat(chunks, length);
}

async function probe(host, kind, get) {
  const url = "https://" + host + "/api/estate/" + PATHS[kind];
  const result = { host, kind, url, http: null, ok: false };
  const fail = reason => ({ ...result, reason });
  const signal = AbortSignal.timeout(15000);
  try {
    const response = await get(url, {
      method: "GET", redirect: "manual", credentials: "omit", cache: "no-store",
      headers: { Accept: "application/json", "User-Agent": "SZL-public-readiness/1.0" }, signal,
    });
    result.http = response.status;
    if (!/^application\/json(?:\s*;|$)/i.test(response.headers.get("content-type") || "")) {
      await response.body?.cancel();
      return fail("unexpected_content_type");
    }
    const bytes = await readBounded(response);
    if (!bytes) return fail("oversized_body");
    let data;
    try {
      data = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
    } catch {
      return fail("invalid_json");
    }
    if (!data || typeof data !== "object" || Array.isArray(data) || !Object.keys(data).length) {
      return fail("unexpected_shape");
    }
    if (response.status !== 200 || "error" in data) {
      const reason = data.error;
      // Return only known gateway codes. Do not echo arbitrary upstream messages.
      return fail(typeof reason === "string" && /^upstream_(?:[1-5]\d\d|credential_absent|not_json|timeout|fetch_failed|too_large|redirect_rejected)$/.test(reason)
        ? reason : "gateway_error");
    }
    if (kind === "health") {
      const valid = data.status === "ok" && data.service === service &&
        data.upstream === "hf:SZLHOLDINGS/wave-logs" && data.auth_binding === true &&
        Array.isArray(data.layouts) && ["flat", "nested"].every(layout => data.layouts.includes(layout));
      return valid ? { ...result, ok: true } : fail("health_contract");
    }
    if (response.headers.get("x-estate-source") !== "hf-wave-logs" || data.service === service) {
      return fail("unexpected_source");
    }
    return { ...result, ok: true, bytes: bytes.length,
      sha256: createHash("sha256").update(bytes).digest("hex") };
  } catch {
    return fail(signal.aborted ? "timeout" : "read_failed");
  }
}

export async function checkGateway(get = fetch) {
  const results = await Promise.all(HOSTS.flatMap(host =>
    Object.keys(PATHS).map(kind => probe(host, kind, get))));
  const mismatches = ["flat", "nested"].filter(kind => {
    const reads = results.filter(row => row.kind === kind && row.ok);
    return new Set(reads.map(row => row.sha256)).size > 1;
  });
  const passed = results.every(row => row.ok) && mismatches.length === 0;
  return {
    observedAt: new Date().toISOString(),
    scope: "Public sample retrieval and cross-host byte agreement only",
    transport: passed ? "PASS" : "HOLD",
    signature: "NOT_RUN", chain: "NOT_RUN", originFreshness: "UNKNOWN",
    mismatches, results,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const report = await checkGateway();
  console.log(JSON.stringify(report, null, 2));
  if (report.transport !== "PASS") process.exitCode = 1;
}
