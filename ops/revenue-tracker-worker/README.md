# Request tracker Worker (`szl-revenue-tracker`)

`wrangler.jsonc` declares three routes, all in the `a-11-oy.com` zone:

- `a-11-oy.com/api/a11oy/v1/*`
- `a-11-oy.com/v1/*`
- `inference.a-11-oy.com/v1/*`

The Worker writes one Workers Analytics Engine point per request to the
`x402_revenue` dataset. Despite the dataset name, it records **requests, not
revenue**: it never sees a payment, price or settlement. It forwards every
request to the origin unchanged, with one exception: on the inference paths of
`inference.a-11-oy.com` (`/v1/chat/`, `/v1/completions`, `/v1/responses`) it
answers an `OPTIONS` (CORS preflight) itself with 204 and does not forward it.
On those paths it also adds the x402 CORS headers to the origin's response.
Every response gets an `x-szl-tracker` header. It does not change the body or
`PAYMENT-REQUIRED` header of an x402 challenge (`test/index.test.mjs`).

Which Worker serves `inference.a-11-oy.com/v1/*` is an open question: see
`cloudflare/edge_route_policy.json`, entry `inference-guard-v1`.

Before this source existed, the live Worker wrote only a JSON blob with the
method, path and timestamp, so people could not be told apart from automation.
Those older rows have a JSON string in `blob1`; rows from this source have
`blob1 = 'v2'`.

## What a v2 point holds

| Field | Value |
|---|---|
| `index1` | request path (unchanged from v1) |
| `blob1` | `v2` |
| `blob2`–`blob4` | method, path, host |
| `blob5`–`blob7` | Cloudflare country, ASN, colo |
| `blob8` | client class: `browser`, `crawler`, `cli`, `library`, `verified-bot`, `empty`, `other` |
| `blob9` | Cloudflare verified-bot category, when Cloudflare provides one |
| `blob10` | daily visitor key: first 128 bits of HMAC-SHA256 over the UTC day, client IP and user agent |
| `blob11` | `HMAC_DAILY`, or `UNAVAILABLE` when no secret is configured |
| `double1`–`double3` | start time (ms), origin status (`0` if the origin fetch threw), duration (ms) |

No IP address, user agent, query string or cookie is stored. The visitor key
changes every UTC day and cannot be reversed or linked across days without the
secret. The client class is a heuristic over the user agent, except that a
Cloudflare verified-bot category always wins; treat `browser` as "claims to be
a browser", not as a confirmed person.

The secret is set by the owner, never committed:

```shell
npx wrangler secret put VISITOR_KEY_SECRET --config ops/revenue-tracker-worker/wrangler.jsonc
```

Without it (or with fewer than 32 characters) the Worker still records every
other field and labels the visitor key `UNAVAILABLE`.

## Queries (Analytics Engine SQL API)

People versus automation, last 7 days:

```sql
SELECT blob8 AS client, SUM(_sample_interval) AS requests
FROM x402_revenue
WHERE blob1 = 'v2' AND timestamp > NOW() - INTERVAL '7' DAY
GROUP BY client ORDER BY requests DESC
```

Distinct visitors per day (requires `HMAC_DAILY` rows):

```sql
SELECT toStartOfDay(timestamp) AS day, blob8 AS client, COUNT(DISTINCT blob10) AS visitors
FROM x402_revenue
WHERE blob1 = 'v2' AND blob11 = 'HMAC_DAILY' AND timestamp > NOW() - INTERVAL '7' DAY
GROUP BY day, client ORDER BY day, visitors DESC
```

Requests to the priced route families:

```sql
SELECT blob3 AS path, blob8 AS client, SUM(_sample_interval) AS requests
FROM x402_revenue
WHERE blob1 = 'v2' AND (blob3 LIKE '/v1/data%' OR blob3 LIKE '/v1/acoustic%'
  OR blob3 LIKE '/api/a11oy/v1/experimental%')
GROUP BY path, client ORDER BY requests DESC
```

## Deploy

The intended path is a merged commit on `main`, deployed by
`.github/workflows/revenue-tracker-worker.yml`, which then checks that a live
request carries `x-szl-tracker: written`. **REPORTED (2026-11-24):** the
deployed copy has changed outside that path; see the next section.

## Deployed copy vs source (recorded 2026-12-28)

**REPORTED (2026-11-24):** the deployed `szl-revenue-tracker` differed from
this source. In this tree, only its timing is supported: a version dated
2026-11-15 (REPORTED by `x402/ENFORCEMENT_LIVE_20261210.md`, "tracker unchanged
(v10, 2026-11-15)") and no run of this workflow at that time (MEASURED, below).
Neither shows the content.

**MEASURED** means observed for this record on 2026-12-28 (times are UTC).
**REPORTED** means stated by an earlier session on 2026-11-24, or by the named
repository note, and not re-observed here. Nothing here says who made the
change.

### REPORTED (2026-11-24; the Cloudflare API read-back is not stored in this tree)

- `szl-revenue-tracker` showed `modified_on` 2026-11-15T03:24:47Z, with no run
  of this workflow at that time.
- The deployed bundle was this directory's source plus 88 inserted lines (87
  non-blank): a branch for 402 responses on the inference paths that called
  `injectBazaar`, `bazaarFor` and `BAZAAR_SCHEMA`, and a `MODEL_ID` equal to the
  inference VM's internal GGUF file path.
- On an unpaid x402 v2 challenge, that code added `extensions.bazaar`,
  overwrote `resource.mimeType`, set `content-length` and replaced
  `PAYMENT-REQUIRED` with the base64 of the rewritten body. When the challenge
  had no description it added claims that carried no label: "SZL Holdings
  governed Bonsai-2-27B", "Self-hosted 27B with 32k context on US GPU
  infrastructure", and a self-hosted tag.
- Default-branch code search and commit-message search found no source for
  those lines. That was the whole scope of the 2026-11-24 search: other
  branches, forks, other repositories, local copies and the Cloudflare
  dashboard editor were not searched then. The 2026-12-28 searches are listed
  below.

### MEASURED (2026-12-28)

- GitHub Actions run list: 46 a11oy runs were created at 2026-11-15T03:24:47Z,
  all `push` runs for `a38ce11f` (#3438, which changes only
  `docs/frontier/frontier-scan-2026-11-15.md`). None is this workflow. The
  same-second timing is a correlation only. The last run of this workflow
  before that time, 43671285575 (`pull_request`), ended at 03:14:49Z with its
  deploy job skipped.
- The log of the last deploy by this workflow (run 43633907484, job
  132566471242, 2026-11-14T19:47:24Z) has wrangler's warning "You are about to
  upload a Worker that was last updated via the script API." In the pinned
  `wrangler@4.128.0` source (`wrangler-dist/cli.js`, not run) that warning is
  printed when the Worker's `last_deployed_from` is `api` (the value `dash`,
  for a dashboard edit, takes a separate branch). So Cloudflare recorded the
  last update before that deploy as a script API upload. This is context
  only: the log does not say what changed, when, or who changed it.
- `git log -S` and `git log --grep` over the full history of `main` at
  `09b3eee4` (4,257 commits, back to the root commit `2720d2d0` of
  2026-04-30), and `git grep` of the tree at `09b3eee4`, find none of
  `injectBazaar`, `bazaarFor`, `BAZAAR_SCHEMA` or the two quoted claims.
  `ops/x402-bazaar-worker/` is a separate Worker source and does not contain
  them either. Its first commit (#3474, `62e64f24`) reached `main` at
  2026-11-15T11:36:42Z, about 8 hours after that `modified_on`; a correlation
  only.
- The same `git log -S` and `--grep` searches over all 6 branch heads of
  `szl-holdings/szl-trust` (195 commits) find none of them either. That
  repository holds a second tracker source at `ops/revenue-tracker-worker/`.
  `cloudflare/edge_route_policy.json` (entry `tracker-product-v1-api`) marks it
  NOT CANONICAL, with push deploy disabled and a manual-only operator override
  aimed at the unrouted `szl-revenue-tracker-trust-candidate` (REPORTED).
- GitHub code search over the `szl-holdings` repositories this session can see
  returns 0 results for each of the three identifiers. Not searched: forks,
  other repositories (for example the private `szl-holdings/szl-ops-runbook`),
  local copies and the Cloudflare dashboard editor.
- `GET https://a-11-oy.com/api/a11oy/v1/version` at 21:34:09Z, 22:28:54Z and
  23:44:18Z returned 200 with `x-szl-tracker: written`. This source and the
  reported copy both set that header, so it shows that a tracker serves the
  route and writes points; it does not tell the two copies apart.

### Not observed on 2026-12-28

- The deployed code was not read back, because the Cloudflare connector was
  not authorized in the recording session. Whether the reported copy is still
  deployed is **UNKNOWN**.
- The unpaid probes of `/v1/chat/completions`, `/v1/completions` and
  `/v1/responses` on `inference.a-11-oy.com` did not run (**BLOCKED**): the
  operator machine's memory guard was below its threshold at 21:35:57Z, and the
  container's network policy refused the host (three proxy refusals at
  21:36:22Z; no request reached it). Whether the live challenge is rewritten
  today is **UNKNOWN**.
- **REPORTED** by `x402/ENFORCEMENT_LIVE_20261210.md` (2026-12-10 and
  2026-12-12): `szl-inference-guard` holds `inference.a-11-oy.com/v1/*` and
  `inference.a-11-oy.com/*`, reaches this Worker through a `TRACKER` service
  binding, and the tracker was "unchanged (v10, 2026-11-15)". In the guard copy
  captured on 2026-12-08 (`ops/worker-provenance-captures/szl-inference-guard/`),
  enforce mode answers an unpaid request on a paid path with the guard's own
  402 and does not call `TRACKER`. A later unpaid probe that shows no
  `extensions.bazaar` would therefore not prove that this source is deployed;
  it may only show that the guard answered first.

### Restoring this source

- Merging any change under `ops/revenue-tracker-worker/**` into `main` starts
  the push-triggered production deploy, which restores main's source. It is
  not the only trigger. The `on:` block of
  `.github/workflows/revenue-tracker-worker.yml` also starts a `push` run on
  `main` for a change to that workflow file itself, so merging an edit to it
  alone, such as an Actions pin bump, deploys too. The same block has
  `workflow_dispatch` (a manual run) and a `pull_request` trigger for those
  two paths plus `scripts/resolve_cloudflare_relay_account.py`. The `deploy`
  job has this condition:
  `if: github.event_name != 'pull_request' && github.ref == 'refs/heads/main'`.
  A push to `main` or a manual run on `main` deploys once the `test` job
  passes (below); a pull request run, or a manual run on another branch, only
  tests. A push that changes only
  `scripts/resolve_cloudflare_relay_account.py`, which the `deploy` job runs,
  starts no run. The `deploy` job runs `wrangler deploy` of main's source in
  the `production` environment, which Cloudflare makes a new version serving
  100% of traffic, replacing whatever copy is deployed.
- **MODELED, not run: the next deploy may fail after that step.** In the
  pinned `wrangler@4.128.0` (`wrangler-dist/cli.js`, `deployWorker` and then
  `triggersDeploy`), `wrangler deploy` uploads the new version and deploys it
  at 100% before it publishes any route. It then lists the zone's Workers
  routes and, if another script holds an identical pattern, stops with "Can't
  deploy routes that are assigned to another worker." That check runs when the
  deploy leaves the Worker's `workers.dev` setting as it was (`workers_dev` is
  `false` here). **MEASURED:** the last deploy by this workflow (run
  43633907484, 2026-11-14) published all three routes, including
  `inference.a-11-oy.com/v1/*`, as version `56889f79`. **REPORTED** by
  `x402/ENFORCEMENT_LIVE_20261210.md` (2026-12-10): `szl-inference-guard` now
  holds that exact pattern. `cloudflare/edge_route_policy.json` (entry
  `inference-guard-v1`, from the route discovery of 2026-12-25) also maps the
  pattern to the guard, but its own `known_conflicts` entry says "which of
  szl-revenue-tracker or szl-inference-guard wins the pattern is
  NOT_DETERMINABLE_FROM_EVIDENCE (route precedence and creation order)". If
  the guard holds it, a merge replaces the tracker code, then
  `wrangler deploy` exits non-zero, the `deploy` job fails and its "prove it
  serves" step is skipped. Every later deploy of this config fails the same
  way until the overlap is settled. Wrangler's printed remedy, unassigning the
  other Worker, would move `inference.a-11-oy.com/v1/*` from the payment guard
  to this pass-through Worker, which would likely route unpaid inference past
  x402 enforcement (MODELED). Settling the overlap is an owner decision; this
  change does not touch `wrangler.jsonc`.
- The `deploy` job runs only after the `test` job passes (`needs: test` in
  `.github/workflows/revenue-tracker-worker.yml`). **MEASURED:** at `09b3eee4`
  the config test still expects `compatibility_date` 2024-09-01, while #4018
  set 2026-11-19 in `wrangler.jsonc`. The push run for #4018 (46325986886)
  failed its test job and skipped the deploy. The last deploy by this workflow
  is run 43633907484 (`c7f94397`), deploy job 2026-11-14T19:46:56Z to
  19:47:30Z. A merge that leaves that pin stale starts the workflow but does
  not deploy.
- Whether `production` requires a reviewer is **UNVERIFIED**. Earlier deploy
  jobs started 5 to 6 s after they were created (run 43244552487: 15:08:42Z to
  15:08:48Z on 2026-11-12; run 43633907484: 19:46:51Z to 19:46:56Z on
  2026-11-14), and run 43633907484 lists no approvals. The environment's
  protection rules were not readable from the recording session.
- A deploy also applies the `compatibility_date` in `wrangler.jsonc` to the
  live Worker. The last deploy by this workflow used 2024-09-01 (the value at
  `c7f94397`); the compatibility date of the 2026-11-15 version is **UNKNOWN**.
  `test/index.test.mjs` runs under Node, not the Workers runtime, so the
  runtime effect of moving to 2026-11-19 is untested.

### Prior art

Comparing a deployed copy with its source is the GitOps sync-status check:
Argo CD reports an application as OutOfSync when its live state differs from
the target state in Git
([Argo CD core concepts](https://argo-cd.readthedocs.io/en/stable/core_concepts/)).
Cloudflare keeps each Worker change as a version that records who created it,
when and from where, and a deployment selects which versions serve traffic
([Versions and deployments](https://developers.cloudflare.com/workers/configuration/versions-and-deployments/)).
`wrangler deploy` creates a new version and deploys it to 100% of traffic
([Deployment management](https://developers.cloudflare.com/workers/versions-and-deployments/deployment-management/)),
and `wrangler versions list` shows each version's ID, creation time, author and
source ([Wrangler commands](https://developers.cloudflare.com/workers/wrangler/commands/)).

**MEASURED (2026-12-28):** no automated check in a11oy's `.github/workflows/`
or `scripts/` compares the deployed tracker with this source. The tracker is
named there only by its deploy workflow and by
`scripts/repair_cloudflare_product_edge.py`, which maps routes to scripts and
reads neither the deployed code nor its version. Checks in other repositories,
such as the private `szl-holdings/szl-ops-runbook`, are **UNKNOWN**.
