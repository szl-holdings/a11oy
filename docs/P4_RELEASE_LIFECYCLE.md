# P4 release lifecycle: typed API and distinct status states

Additive surface for Release Admission & Evidence Factory vNext, P4.

## API

`routers/release_lifecycle.py` is registered from `routers/frontier_reads.py`,
before the SPA catch-all. Request bodies are strict Pydantic models
(`extra="forbid"`).

Tenant identity is the bearer token mapped by `A11OY_P4_TENANT_TOKENS`
(JSON object of token to tenant). An unconfigured map fails closed (503).
A caller cannot choose a tenant by header. Reading or mutating another
tenant's asset returns 403 `WRONG_TENANT`.

PostgreSQL is `A11OY_P4_DATABASE_URL`. On startup, and again on each
request, the service applies pending migrations in
`routers/p4_release_migrations/` and verifies applied versions and
SHA-256 checksums in `p4_release.schema_migrations`. Drift or an unknown
version returns 503 and does not serve lifecycle state.

The schema is `p4_release`, separate from the platform Drizzle journal
and from `memory_covenant` tables. Migrations are additive.

Mutations require `Idempotency-Key`. The same key and body replay the
stored response. The same key with a different body returns 409
`IDEMPOTENCY_CONFLICT`. Each mutation writes an outbox row in the same
transaction, unique on `(tenant_id, idempotency_key, event_type)`.

Jobs carry a monotonically increasing fence. Claim increments the fence.
Complete requires the current fence and lease owner; a stale fence is
409 `FENCE_REJECTED`.

Quotas are per tenant: assets, open jobs, and GPU units.

## States

The API returns five separate facts, never one badge:

- `PUBLISHED`
- `RUNNING`
- `EVALUATED`
- `EXECUTION_AUTHORIZED`
- `VERIFIED`

`collapsed_badge` is always null. `scientific_status` and `revenue_status`
are always `UNKNOWN`. `VERIFIED` requires publication, a matching runtime,
a current evaluation, a current execution authorization, and a
`REAL_EXECUTION` proof bound to the current revision and digest.
A `SYNTHETIC_FIXTURE` proof cannot verify. Source movement marks prior
evidence `STALE`. Rollback sets `RUNNING` and `VERIFIED` to `ROLLED_BACK`.
An unavailable GPU returns 503 `GPU_UNAVAILABLE` and records that state.

## UI

- `/release-lifecycle` (`pages/release-lifecycle.html`)
- `/assets/szl-release-lifecycle.js` (`console/assets/szl-release-lifecycle.js`, served by the `/assets` static mount in the image). `/szl-release-lifecycle.js` remains a compatibility alias.
- `pages/console.html` loads the script, which adds a link and shows the
  five states as UNKNOWN until a tenant loads them.

## Tests

```bash
python3 -m pytest -q tests/test_p4_release_lifecycle.py tests/test_p4_runtime_gaps.py
node tests/p4_release_lifecycle_ui.test.js
```

Set `A11OY_P4_TEST_DATABASE_URL` to an empty disposable PostgreSQL database
on loopback or a local socket. Install the pinned psycopg driver. The fixture
refuses an existing lifecycle schema and never drops it. Use a fresh disposable
database for each run. Both HTML pages use the first
16 hexadecimal digits of the script SHA-256 as a version in the URL. Update
both references after changing the script and run the renderer tests.

## Coordination with open platform PRs

- platform#1207 (`feat/payload04-backend-foundation-20261226`) adds read-only
  `/api/v1/version`, `/capabilities`, `/jobs/:id` and `/evidence/:id` on
  `apps/alloy-runtime-api`, reading the existing `durable_jobs` queue. This
  change does not add those routes and does not read or write `durable_jobs`.
- platform#1201 fences the platform durable queue by `(job_id, worker_id)` and
  lease heartbeat. `p4_release.jobs` is a separate lifecycle-run record in
  a11oy with its own monotonic fence. It is not the platform queue. If the
  lifecycle later enqueues platform jobs, completion must use the platform
  fence, not this table.
- platform#1205 defines six-Space startup readiness fixtures. It does not
  define the five lifecycle states.
- a11oy#4804 (merged) fences stale graph/workbench reads. It does not touch
  these files; this branch merges cleanly onto that main.

Money stages are separate fields: `price_quote`, `payment_request`,
`delivery_receipt`, `settlement_record`, each `UNKNOWN`, and
`settled_amount` null. This surface does not read a settlement ledger.

## Follow-up fixes (same draft PR)

- `pages/release-lifecycle.html` is bound by the holographic v2 and frontend flow
  shell rollouts, so both contract checks pass.
- The console loads the lifecycle script from `/assets/`, which the shared shell
  source qualification and the production image both serve.
- `authorize-execution` and `execution-proof` are recorded in
  `REVIEWED_PUBLIC_WRITE_ROUTES`: the operator gate reads the same
  `Authorization` bearer, so gating them would lock out the tenant bearer the
  handler requires. Anonymous callers get 401 and foreign tenants get 403.
- Migration `0002_queued_run_state` adds `QUEUED` to `running_state` and
  `source_revision` to jobs. A run request shows `RUNNING: QUEUED`. Only a
  fenced completion with outcome `COMPLETED`, bound to the current source
  revision, sets `RUNNING`. A failed completion of a queued run sets `STOPPED`.
  Verification refuses a merely queued run.

## Runtime gaps follow-up

- `requirements-runtime.txt` pins `psycopg[binary]==3.3.11` (cp314 manylinux
  wheels for x86_64 and aarch64), so the image can reach PostgreSQL.
- `routers/p4_outbox_dispatcher.py` claims due `PENDING` rows and expired
  `LEASED` rows with `FOR UPDATE SKIP LOCKED`, a lease owner, lease expiry and
  an increasing fence. Delivery carries the idempotency key
  `p4:<tenant>:<idempotency_key>:<event_type>`. Outcomes are `DISPATCHED`,
  retry (`PENDING` with backoff) or `DEAD_LETTER`. A stale worker whose lease
  expired cannot record an outcome. With no `A11OY_P4_OUTBOX_SINK_URL`, the
  sink fails closed and nothing is marked `DISPATCHED`.
  Run `python -m routers.p4_outbox_dispatcher --once` for a single batch.
  The CLI refuses missing sink configuration before claiming rows. A second
  ownership check before delivery skips rows reclaimed during earlier sends.
  Consumers must deduplicate by delivery key across timeouts and lease loss
  during a send. Redirects fail. An HTTP 202 needs one nonblank
  `X-Dispatch-Receipt` up to 256 characters to record acceptance. This
  acknowledgment gives no assurance of processing or settlement.
- `REAL_EXECUTION` requires `governed_export`: the `#4825` runtime-signed
  outer DSSE envelope whose payload is a `szl.governed-operator-export/v1`
  record. The outer signature is verified against the pinned runtime key
  before the inner export is unwrapped. The custodian `approval_key_id`
  (`A11OY_P4_GOVERNED_EXPORT_PUBKEY_PEM` / `A11OY_P4_GOVERNED_EXPORT_KEY_ID`)
  and the runtime `runtime_key_id` (`A11OY_P4_RUNTIME_PUBKEY_PEM` /
  `A11OY_P4_RUNTIME_KEY_ID`) must be distinct. Nested `authorization` must be
  a custodian-signed DSSE envelope; unsigned dicts or strings are refused.
  Observation receipts must be runtime-signed and bound to the same nonce and
  boot ID. Response and readback bytes must match the receipt hashes. Native
  `execution_authorized`, `publication_eligible` and `passive_probe_modified`
  must stay false, and `storage_acknowledgment` must contain literal
  `snapshot_confirmed: true`. PRODUCTION requires `A11OY_P4_RUNTIME_BOOT_ID`,
  a qualification no older than 24 h and no more than 5 min in the future,
  and an approved infrastructure target (`hf-space:SZLHOLDINGS/a11oy` or
  `tailscale:forever-home/100.113.110.60`). When `A11OY_P4_PRODUCTION` is
  truthy, `A11OY_P4_GOVERNED_REVOCATIONS` must be a parseable JSON list;
  unset or unparseable lists fail closed with `REVOCATION_LIST_REQUIRED`.
  An explicitly provided list still refuses a matching authorization.
  Export `completed_at` must be at or after every sealed runtime-signed
  receipt `completed_at` and not after the verifier clock. A verified
  `(tenant_id, run_nonce)` is consumed once with the proof write; a second
  consumption is `RUN_NONCE_REPLAY`. Synthetic
  exports (`execution_mode: SYNTHETIC_FIXTURE`) are refused. The stored
  export is re-verified at `verify`, so a revoked key blocks VERIFIED. No
  live governed export exists yet, so VERIFIED stays unreachable in
  production.
- GPU availability: `A11OY_P4_GPU_AVAILABLE` is honored only while pytest is
  running a unit test. Omitting `A11OY_P4_PRODUCTION` or setting it to `0`
  does not enable the override. `A11OY_P4_GPU_PROBE_URL` must be
  `forever-home`, `forever-home.tail0b9937.ts.net`, or `100.113.110.60`.
  Non-production pytest may also use `127.0.0.1` or `localhost`. Production
  drops loopback and treats an unsigned probe body as unavailable. The GET
  uses `follow_redirects=False` and
  `A11OY_P4_GPU_PROBE_TIMEOUT` (default 2 s). Unconfigured, disallowed
  origin, redirect, unreachable, timed out, non-200, malformed, unsigned in
  production, or not `gpu_available: true` means `GPU_UNAVAILABLE`.
