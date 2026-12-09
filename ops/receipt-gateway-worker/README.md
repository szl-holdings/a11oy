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
