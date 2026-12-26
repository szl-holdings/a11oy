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
- `/szl-release-lifecycle.js` (`console/szl-release-lifecycle.js`)
- `pages/console.html` loads the script, which adds a link and shows the
  five states as UNKNOWN until a tenant loads them.

## Tests

```bash
PYTHONPATH=/tmp/p4-pylib python3 -m pytest -q tests/test_p4_release_lifecycle.py
node tests/p4_release_lifecycle_ui.test.js
```

The tests need PostgreSQL and `psycopg`. `psycopg` is not in
`requirements-runtime.txt`, so the deployed image reports `DB_UNAVAILABLE`
until the database lane adds the driver.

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
