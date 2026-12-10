<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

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

## Gaps / owner calls (fail-closed)

1. `PAYMENT_CONTEXT_ISSUER` is empty: pin the managed-gateway issuer (Cloudflare
   payments JWKS, per `szl-trust/ops/evidence-snapshot-worker/src/payment-context.mjs`)
   before treating PAYMENT-CONTEXT verification as qualified.
2. Docs across the estate still describe the x402 surface as BLOCKED/not
   deployed. This file is the measured counterpoint for the inference guard;
   other surfaces keep their own qualifications.
3. Listing spend (e.g. BluePages $5 USDC on Base) and any email outreach remain
   owner-gated actions.

## Companion artifacts

- `x402/bluepages-listing-payload.json`: ready-to-submit listing payload for the
  BluePages x402 directory (endpoint, pricing, catalog, provenance).
