# Public inventory preflight: one explicit predicate

The estate-release-train count comparison previously inherited whatever Hugging
Face credentials were in its environment and accepted a non-list HTTP 200 body
as an empty inventory. It compared totals only. A same-count substitution or a
partial page could therefore be mistaken for complete membership.

The native release train now additionally runs `scripts/hf_public_inventory.py`.
It makes anonymous, bounded, same-endpoint public GETs; checks explicit public
visibility, organization ownership, page completion and unique repository IDs;
and compares actual membership with the existing public card-audit manifest.
Unavailable, private, truncated or malformed evidence has null counts and null
membership; only an observed empty namespace has zero and an empty list. Both
receipt gates must pass before the existing incident can close or the non-PR
workflow succeeds. PR runs test the collector but preserve real estate drift as
an observation, not a software regression that prevents repairing the collector.

The `hf-public-author-membership/v2` predicate is recorded in config, observations
and issue diagnostics. Native kernels occupy a separate repository namespace;
identity is `(kind, id)`, so cross-namespace totals are not unique-project or
trained-model totals. Gated/disabled public metadata and a public reserved README
are included. Collections and buckets are different asset kinds and stay outside
these four repository totals. Official authenticated
inventory v2 stays separate and unchanged. No asset is deleted, hidden, renamed,
paused, re-licensed, promoted or reclassified as a fleet member by this preflight.

A full card audit is NOT silently refreshed: its observedAt, card semantic hashes,
rights claims and membership remain the source-controlled snapshot. Real current
additions/removals and public/profile/count drift remain blockers until that
snapshot and its generated projections are reviewed together. This implements
szl-holdings/.github#728's precise scoped-delta acceptance path; it does not assert
those old card snapshots are now current or that the entire estate is operational.

The original estate receipt remains byte-preserved. A separate immutable output
binds that input digest, collector/config/manifest bytes, profile/source revisions
and public page evidence. The comparator requires an explicitly empty error map
and verifies the membership digest against sorted IDs in each namespace before
reporting alignment. The checkout identity is not a runtime attestation.
Both membership collectors retain null evidence on failures. Existing canonical
writers, schedules, permissions and runtime/quality/fallback gates are unchanged.
This is read-only membership validation,
not model inference or production authorization.

Tests: `python tests/test_hf_public_inventory.py` (offline fixtures). The native
release workflow also runs the existing release-vector controller tests and
uploads both complete or failed evidence records under the original run/attempt.

## Review diagnostics before branch preparation

When a candidate needs source review, `prepare_hf_inventory_refresh.py` evaluates
all three existing read-only preflights: governed revisions, public Space
classification, and model inference-support coverage. The report keeps each
preflight's evidence and adds `sourceReview.failedSteps` in that order. The
primary failure reason and `preparationStep` remain the first blocked check;
the GitHub annotation also names every blocked check. Malformed topology source
produces a fixed source-review diagnostic, without disclosing raw parser details.

Any failed preflight still stops before writing generated files, running the
projection generators, creating Git objects, or moving a review ref. The
no-semantic-change shortcut remains available only after governed revisions
validate. Collecting the other diagnostics does not approve changed pins,
classify an undeclared Space, infer missing model support, or authorize a runtime.

## Tracked rows and reviewed visibility transitions

The collector observes anonymously by contract, so an absent row is ambiguous:
a repository that became private and one that was deleted return the same
anonymous answer. `require_no_public_row_loss` therefore refuses every
disappearance by default. The public-estate preflight may explicitly review a
declared Space that is absent from the public-only candidate and pass that
Space ID as a visibility transition. Model, dataset and kernel removals remain
blocked, as do Space removals that are not declared and reviewed. The stop
names the namespace and count only, never a repository ID, so a private name
cannot be published through the drift annotation or issue body. Additions are
still handled by the existing public-estate classification preflight.
