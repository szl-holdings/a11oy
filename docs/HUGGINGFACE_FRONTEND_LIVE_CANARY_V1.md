# Hugging Face Frontend Live Canary v1

This canary operationalizes the universal frontend contract against the public organization front door and the canonical A11oy application.

## Surfaces

- `https://szlholdings-readme.static.hf.space/`
- `https://szlholdings-a11oy.hf.space/`
- `https://a-11-oy.com/`

## Viewports

- 360 × 800
- 390 × 844
- 768 × 1024
- 1024 × 900
- 1440 × 1000

## Hard gates

- Reachable HTTP response.
- Device-width viewport metadata and at least one visible primary interaction target.
- No document-level horizontal overflow.
- Primary controls at least 44 × 44 CSS pixels.
- No uncaught page-script errors.
- Organization deployment metadata matches the exact static-deployment schema, source manifest, and `SZLHOLDINGS/README` target while exposing an immutable revision.
- Space and canonical domain report the exact expected protected source through `env:SZL_GIT_SHA`; agreement on any other SHA fails closed.
- Hugging Face repository/runtime revision is immutable and the runtime is `RUNNING`.
- The organization-card API identifies the static `SZLHOLDINGS/README` Space, exposes an immutable repository revision, and reports `RUNNING`. When the API exposes a runtime SHA, it must equal the repository SHA; absence remains explicitly recorded rather than reconstructed.

Console errors are preserved as evidence but are not automatically promoted to a hard failure because browser extensions, optional fonts, and third-party network policy may create non-contract noise. Uncaught page errors remain fail-closed.

## Ask panel asset verification

For each A11oy origin, the audit reads `/api/build-info` before and after checking `/console?view=ask`. Both observations must report the expected protected revision through `env:SZL_GIT_SHA`. The HTML must contain one deferred proposal script and one active proposal stylesheet. Their version parameters must match the SHA-256 digests of the corresponding `console/assets/szl-governed-proposal.js` and `.css` files in the checkout.

The audit requests only the two known paths with versions computed from that checkout. It never follows links supplied by the page. Each response must have HTTP 200, the expected media type and the exact source bytes. Redirects, empty bodies and oversized responses fail the check. Limits are 64,000 bytes for build metadata, 4,000,000 for HTML and 1,000,000 per asset.

Inspect `proposal_assets.space` and `proposal_assets.domain` in the JSON report. Each records both build revisions, the last stage reached and the expected, declared and observed digests. Only `match` passes. A deployment moving during observation yields `changed`. Incomplete or ambiguous evidence yields `unknown`. A stable build or complete asset set that differs from the checkout yields `drift`. Every failing origin contributes `PROPOSAL_ASSET_IDENTITY_FAILED` to the existing identity gate and blocks the report.

If a release is in progress, repeat the trusted audit once synchronization settles. For persistent drift, compare the build observations, HTML versions and served bytes on each origin before changing deployment or cache state. This check exercises delivery only. It never submits a generation request or grants serving approval.

## Execution model

Pull requests run deterministic unit and contract tests in a read-only, no-cache job that is never an authority for live execution. For schedules, explicit dispatches, and completed sync events, a separate trusted contract resolves current protected `main` before checkout, checks out the literal `refs/heads/main`, and verifies that both checkout and a second API read still equal the pre-check SHA before executing repository code. A `workflow_run` trigger additionally fails unless the upstream sync succeeded on `main` at that exact current SHA. Only the SHA output by the successful trusted contract can bind the live browser job, which checks out literal protected `main` and re-verifies the source before any audit or issue mutation. The workflow uploads the JSON report and screenshots, synchronizes one deterministic drift issue only after immutable evidence upload succeeds and current main is rechecked, and fails when a hard gate is not satisfied.

The canary is read-only. It does not update any Space, model, dataset, collection, organization card, hardware allocation, secret, signer key, storage mount, visibility setting, or source branch.
