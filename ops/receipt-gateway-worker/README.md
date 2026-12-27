# szl-receipt-gateway

Read-only public proxy for estate receipts stored in the Hugging Face dataset
`SZLHOLDINGS/wave-logs`, served behind the zone route
`a-11-oy.com/api/estate/*`.

## Provenance (LAP119B, 2026-12-08)

The worker deployed as `szl-receipt-gateway` had no source-of-truth in the
org. The deployed bundle was captured byte-exact from the Cloudflare API and
is preserved at `deployed/2026-12-bundle.mjs`. `src/index.mjs` in this
directory is the authored v2 that supersedes the deployed bundle.

## Why v2 was needed (root cause, measured 2026-12-08)

Live probe of the deployed worker returned `502 {"error":"upstream_401"}`
for a real receipt path. Root cause chain, all measured:

1. `SZLHOLDINGS/wave-logs` is a PRIVATE dataset: unauthenticated
   `huggingface.co/datasets/SZLHOLDINGS/wave-logs/resolve/main/...`
   returns HTTP 401.
2. The deployed worker fetched upstream WITHOUT credentials (its settings
   show zero bindings), so every receipt request failed with
   `upstream_401`.
3. The deployed path regex only matched the FLAT layout
   (`mesh/<date>/<name>.json`, 1857 files); the NESTED layout
   (`mesh/<date>/ouroboros/<lap>/<name>.json`, 800 files) was unservable.
4. The `/healthz` check compared `url.pathname === "/healthz"`, which can
   never match behind the route `a-11-oy.com/api/estate/*`.

## v2 fixes

1. `HF_TOKEN` secret binding; Authorization header on upstream fetches;
   fail-closed `503 upstream_credential_absent` when the binding is absent.
2. Both receipt layouts served (flat + nested `ouroboros` paths).
3. `/api/estate/healthz` reachable behind the route (plus the original
   `/healthz` for direct invocation).
4. Added: upstream responses must parse as JSON (refuse HTML error pages).

Unchanged hardening: GET only, no query strings, canonical-path check,
percent-encoding rejected, path traversal rejected, redirect host allowlist
(huggingface.co / *.huggingface.co / *.hf.co), 256 KiB response cap,
10s upstream timeout, 5-minute public cache.

## Check the public receipt paths

A successful `/api/estate/healthz` response means the Worker can report its
configuration. The `auth_binding` flag checks only whether a value is present.
On December 25, 2026, both domains reported HTTP 200 with the binding present,
while both flat and nested receipt requests returned HTTP 502 with
`upstream_401`. The health endpoint does not test upstream access.

Run from this directory with Node 22 or later. The first command runs offline
tests with the real Worker handler and a simulated upstream. The second is an
explicit, read-only live check.

```sh
node --test check-readiness.test.mjs
node check-readiness.mjs
```

The live check issues six anonymous GETs, one per route and host, without
redirects, retries or user-supplied paths. Both sample files were read directly from the
[pinned Hub revision](https://huggingface.co/datasets/SZLHOLDINGS/wave-logs/tree/8ea87d8cf7a8205c73e10dabfa5b43fe8313758b/mesh)
on December 25. The flat sample is an existing JSON coverage proposal used only
to test transport. The nested sample is the lap214 receipt. The older lap118
flat example returned 404 at that revision. Expect 2,306 and 5,465 bytes
respectively. The live check reads the gateway only. It compares both hosts
against the two independently recorded SHA-256 digests and each other.
A legitimate source update requires a new review of the pinned samples.

Exit 0 means both health contracts passed and both sampled JSON objects
were retrievable with the expected source header and identical bytes across
hosts. Other outcomes return 1 and report HOLD. A successful read may come
from cache. It cannot establish upstream freshness, signature validity,
chain integrity, completeness or readiness of any other service. This follows
[Google SRE's guidance on monitoring user-visible symptoms](https://sre.google/sre-book/monitoring-distributed-systems/).

For `upstream_401`, check that the deployed secret still grants read access
to the intended dataset. The December 26 read showed that anonymous metadata
access was denied. An authenticated monitor read both pinned samples and
matched their digests. That separate identity does not verify the Worker
credential. Confirm recovery through the existing
owner-controlled release process. Re-run after the five-minute cache window.
Do not print credentials or broaden dataset visibility for a passing check.

## Deploy

```bash
npx wrangler secret put HF_TOKEN   # read-capable HF token for SZLHOLDINGS/wave-logs
npx wrangler deploy
```

Route (already live, points at the script name):
`a-11-oy.com/api/estate/* -> szl-receipt-gateway`

## Credential note (owner decision)

The v1 design intended receipts to be publicly readable via this gateway.
The deployed Worker requires a read-capable credential regardless of the
current dataset visibility. Use a dedicated read-only binding through the
owner-managed rotation process.
