# Release reconciliation (read-only)

## Surface

- API: `GET /api/a11oy/v1/release/reconciliation?limit=50&offset=0`
- Alias: `GET /api/build/reconciliation`
- Console: `/console#release-reconciliation`
- Pagination is bounded to `1 <= limit <= 100` and `offset >= 0`.
- Responses use `Cache-Control: no-store`. The route has no POST, signer, storage,
  publisher, deployment, or other effector path.

Each returned service item includes `expected_revision`, `observed_revision`,
`revision`, `age_seconds`, `state`, `reason_code`, `evidence_link`, all four
`BUILD`/`PUBLISH`/`DEPLOY`/`VERIFY` stages, actual freshness, and the last
successful verification timestamp. The response also contains a dependency graph
whose nodes are emitted only from digest-verified, approved public registry
records. The console always provides a native accessible table and evidence
drill-down as the graph fallback.

## Verified registry input

Set `SZL_RELEASE_REGISTRY_PATH` to an approved registry snapshot. If it is not
configured, the endpoint returns `UNKNOWN / REGISTRY_UNAVAILABLE` and no graph
nodes. No placeholder registry is committed to the production image.

The outer JSON document has `schema: szl.release-registry-envelope/v1` and a DSSE
`envelope`. Its signed payload has `schema: szl.release-registry-payload/v1`, a
`body`, and `payload_digest` over that body, matching the existing public DSSE
verifier. The body has `schema: szl.release-registry/v1`, `registry_id`,
`records_sha256`, and `records`.

Every record must contain:

- a stable service ID and approved full revision/artifact identities;
- observed revision, artifact, publisher, upstream, stage, rollback, and proof
  observations (missing values remain `UNKNOWN`);
- an HTTPS evidence link and timezone-aware observation/expiry timestamps;
- `approval: {status: APPROVED, visibility: public, ...}`;
- `registry_verification: {status: VERIFIED, record_sha256, ...}` with a matching
  canonical record digest.

The loader rejects unsigned envelopes, failed signature/digest checks, malformed
records, duplicate services, and digest mismatches. It never turns a declared or
placeholder manifest into verified evidence. The payload builder accepts a
registry path, not a prebuilt registry or caller-supplied verdict, and invokes
this loader itself. Revision relations are required and restricted to `same`,
`older`, `newer`, `diverged`, or `different`; equal revisions require `same`.
Malformed proof, publication-conflict, stable-content, and rollback evidence
fails closed instead of being treated as verified or compatible.

## Accessibility and provenance evidence

When present, `accessibility` must contain a WCAG version, a non-empty unique
`criteria` list, `automated_result` (`PASS` or `FAIL`), HTTPS automated/manual/
monitoring evidence links, an owner, and an accessibility approver/timestamp.
`provenance` must contain an immutable `commit_sha`, `artifact_sha256`, an
`attestation` object (`kind` is `SLSA`, `SIGSTORE`, `GITHUB`, or `DSSE`), an
HTTPS bundle link and bundle digest, an HTTPS workflow-run link, an SBOM digest,
and publisher/human-approval identities and timestamps.

These objects are optional for backward-compatible registry loading, but complete
valid objects are required for `PRODUCTION_READY`. Missing or malformed evidence
returns `UNKNOWN / VERIFICATION_INCOMPLETE`; failed accessibility automation is
`DEGRADED / NOT_READY`; commit or artifact mismatch is `DEGRADED /
INTEGRITY_FAILURE`; and a provenance publisher mismatch is `DENIED / DENIED`.
Future approval timestamps also fail closed. The console renders these fields
and their evidence links without inventing values.

## States and reason codes

The per-service state is one of `PRODUCTION_READY`, `DEGRADED`, `STALE`,
`UNKNOWN`, or `DENIED`. Important reason codes are:

| Condition | Reason code |
|---|---|
| Build green but HF revision is old | `PUBLICATION_LAG` |
| Matching HF revision but wrong artifact hash | `INTEGRITY_FAILURE` |
| Correct artifact but upstream unavailable | `NOT_READY` |
| Expired registry record | `STALE` |
| Unauthorized publisher | `DENIED` |
| Replayed successful publication | no duplicate side effect; `side_effect: NONE` |
| Incompatible rollback migration | `ROLLBACK_BLOCKED` |
| All proofs and checks verified | `PRODUCTION_READY` |

The publication assessment also aligns with Forge draft PR #924
(`szl-holdings/szl-forge#924`): exact-byte retry success is idempotent;
volatile-only differences retain exact `existing`/`intended` fields and produce
`PUBLICATION_LAG`; stable-content mismatch produces `INTEGRITY_FAILURE`; and a
different release identity produces `RELEASE_CONFLICT` / `DENIED`.

## Tests and evidence

The protected PR runs only the offline source-only lane:

```text
python -B -m pytest -q -p no:cacheprovider \
  tests/test_release_reconciliation.py \
  tests/test_release_reconciliation_routes.py \
  tests/test_release_reconciliation_ui.py
node --check console/assets/release-reconciliation.js
```

`tests/test_release_reconciliation_integration.py` is staged but is not invoked
by that lane. It runs only when an approved integration environment explicitly
sets both `SZL_RELEASE_REGISTRY_INTEGRATION=1` and `SZL_RELEASE_REGISTRY_PATH`.
No live registry integration result is claimed in this change.

## Current blocker

There is no approved, signed per-service release registry snapshot in this
repository or configured runtime yet. Until one is supplied through the approved
registry process, the production dashboard intentionally shows `UNKNOWN` and an
empty verified graph rather than fabricated production badges.
