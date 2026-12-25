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
redirects, retries or user-supplied paths. It uses the flat path documented in
[PR 4253](https://github.com/szl-holdings/a11oy/pull/4253) and the path of
[a published nested sample](https://github.com/szl-holdings/szl-mesh/blob/2e7e2ca6dbfe595b1409402920a23336a172fdd2/wave-logs/mesh/2026-12-12/ouroboros/lap214-joule-tape/lap214_receipt.json).
GitHub is a path reference only. The check reads each receipt from the two
public gateway domains and never uses a substitute data source.

Exit 0 means both health contracts passed and both sampled JSON objects
were retrievable with the expected source header and identical bytes across
hosts. Other outcomes return 1 and report HOLD. A successful read may come
from cache. It cannot establish upstream freshness, signature validity,
chain integrity, completeness or readiness of any other service. This follows
[Google SRE's guidance on monitoring user-visible symptoms](https://sre.google/sre-book/monitoring-distributed-systems/).

For `upstream_401`, check that the deployed secret still grants read access
to the intended private dataset. Confirm any recovery through the existing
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
That requires EITHER a read-capable `HF_TOKEN` secret binding (current
design) OR making the dataset public. A dedicated read-only token is
recommended over broad write-capable tokens; rotate when the owner's token
rotation program runs.
