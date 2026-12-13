# x402 enforcement: LIVE and MEASURED (2026-12-10)

Status snapshot replacing stale "not deployed / not payment-qualified" language
for the *deployed inference guard*. Measured from the estate CTO seat on
2026-12-10 (14:42-18:30Z) with live probes and the Cloudflare API. All numbers
below are MEASURED unless labeled UNKNOWN.

## Deployed topology (Cloudflare, measured via API)

- Worker `szl-inference-guard` on routes `inference.a-11-oy.com/v1/*` and
  `inference.a-11-oy.com/*` (zone a-11-oy.com).
- Binding chain: guard -> service binding `TRACKER` -> `szl-revenue-tracker`
  (x402_revenue analytics), plus `GUARD_EVENTS` -> `szl_guard_events` dataset.
- Deploy annotation (verbatim): "Rimay: GUARD_MODE shadow->enforce (Stephen
  option A: pause public x402 rules, block unpaid inference). Rollback: set
  GUARD_MODE=shadow."
- Config (plain_text bindings, measured): `GUARD_MODE=enforce`,
  `PAY_AMOUNT_ATOMIC=20000` (USDC 6dp = $0.02), `PAY_ASSET=0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`
  (USDC on Base), `PAY_NETWORK=eip155:8453`,
  `PAY_TO=0x7b133ef996852c223379d6d1245430300970291A`,
  `PAYMENT_CONTEXT_ISSUER=""` (empty; see Gaps).
- Observability on the guard: enabled, invocation logs persisted, head sample 1.0.

## Live behavior (probed 2026-12-10 ~18:24-18:25Z)

- `GET /v1/models` -> 200, free catalog: szl-nemotron, szl-large, szl-fast,
  szl-coder, szl-auto, bge-large (`owned_by: szl-router`).
- `POST /v1/chat/completions`, `POST /v1/completions`, `POST /v1/responses`
  -> **402** with `payment-required` header = base64(body JSON), x402Version 2,
  accepts: scheme=exact, network=eip155:8453, amount=20000, asset=USDC, payTo as
  above, maxTimeoutSeconds=3600.
- No payment headers -> `x-szl-guard: pay:no_payment_context`.
- Fake `PAYMENT-CONTEXT` -> `x-szl-guard: pay:malformed` (guard engages and
  rejects malformed contexts; verification path is wired, not bypassable).
- CORS: exposes PAYMENT-REQUIRED / PAYMENT-RESPONSE, allows
  Content-Type, Payment-Signature, Payment-Context, X-PAYMENT.

## Volume (GraphQL workersInvocationsAdaptive, 2026-12-08T00:00Z..2026-12-10T18:00Z)

- `szl-inference-guard`: 9,240 requests, 0 errors, traffic in 67 hourly buckets.
- Paid vs unpaid split: UNKNOWN from this seat (Analytics Engine SQL read not
  in current token scopes; query target: `szl_guard_events` and
  `x402_revenue`).

## 2026-12-12 CTO update (measured, same seat)

- `GET /v1/models` -> 502 (x4, ~02:4xZ) — origin-side, healed by ~23:2xZ (200).
- Parse-valid forged `PAYMENT-CONTEXT` (header/payload valid, garbage
  signature) -> `x-szl-guard: pay:keys_unavailable` (x4, ~02:4xZ; still true
  ~23:2xZ). In the deployed code this maps to a `PAYMENT_KEYS_*` fetch
  failure inside the Worker runtime: the guard hand-fetches
  https://payments.cloudflare.com/certs (redirect:"error", cache:"no-store",
  5s timeout, strict status/content-type/url/size checks).
- The JWKS endpoint is healthy from two external vantage points (200,
  application/json, single Ed25519 key kid "key-1", no redirects). Guard code
  unchanged (v2, deployed 2026-11-19, 100%); tracker unchanged (v10, 2026-11-15).
- Bounded conclusion: the failure is in the Worker-runtime fetch, not the
  endpoint, not the code. Whether this is a Dec 10->12 regression or a latent
  defect never exercised before (the 2026-12-10 forged probe failed at parse,
  never reaching key fetch) is UNKNOWN pending an in-worker measurement
  (diagnostic worker deploy blocked on dash session re-auth at audit time).
- Guard volume ~6,597 invocations in the 24h before 2026-12-12T02:45Z (~2x the
  Dec 8-10 baseline).
- Consequence: paid, non-preflight token-bearing requests — including genuine
  paid ones — would currently 402 with pay:keys_unavailable. Public paths such
  as /v1/models and OPTIONS CORS preflights on paid paths are not rejected by
  the key-fetch failure, so they are out of this consequence's scope. No guard
  changes were fired while degraded (fail-closed). FIRST genuine paid request has still not occurred;
  issuer observation remains pending (see Gaps).

## Gaps / owner calls (fail-closed)

1. `PAYMENT_CONTEXT_ISSUER` — CORRECTED DOCTRINE (measured 2026-12-12): DO NOT
   PIN. Cloudflare's Monetization Gateway corpus documents PAYMENT-CONTEXT
   claims as iat/nbf/exp/aud/scheme/amount with no `iss`; szl-trust fixtures
   carry no `iss`, and the pinned-issuer test rejects an otherwise-valid
   token. Pinning any value today would 402 every genuine payment. Signature
   (pinned Cloudflare Ed25519 JWKS), audience, time, scheme and amount checks
   are enforced with the binding empty. The deployed guard does NOT currently
   record the claims issuer in `szl_guard_events` (decide() discards the
   verifier result; record() writes class/action/reason/request metadata
   only), so the issuer cannot be observed from existing telemetry. Add
   issuer telemetry first; then pin the OBSERVED value after the first genuine
   paid request, not an assumed one now.
2. Docs across the estate still describe the x402 surface as BLOCKED/not
   deployed. This file is the measured counterpoint for the inference guard;
   other surfaces keep their own qualifications.
3. BluePages listing — OWNER DECISION 2026-12-12: no paid placement. The $5
   USDC listing fee is not authorized ("we are the product, not a paying
   customer"). `x402/bluepages-listing-payload.json` stays merged for a
   free-listing path if BluePages offers one; the paid submit is cancelled.

## Companion artifacts

- `x402/bluepages-listing-payload.json`: ready-to-submit listing payload for the
  BluePages x402 directory (endpoint, pricing, catalog, provenance).
