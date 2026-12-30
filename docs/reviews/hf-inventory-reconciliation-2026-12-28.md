<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Public Hub inventory review, December 28

**State: SOURCE_REVIEW_REQUIRED.** The anonymous collector observed 123 models, 156 datasets, 92 Spaces and 14 native kernels at 22:51:19 UTC. The routine refresh stopped at the governed revision preflight on one row and created no branch. This review proposes the refresh. Accepting the governed head move is the owner's decision at merge. [Drift run 52402730288](https://github.com/szl-holdings/a11oy/actions/runs/52402730288) · [JSON record](hf-inventory-reconciliation-2026-12-28.json)

## The governed row

| Repository | Tracked revision | Candidate revision | Files changed |
| --- | --- | --- | --- |
| SZL-Forge-1.5B-ReceiptAgent | ef4846e52ee8b9a9e4d2014a1339fb14781e54c8 | 271875c2751425ed91a1169cf92dadcd079ef9c1 | README.md only |

The new head is a card wording fix by betterwithage at 21:23:38 UTC that replaces one banned marketing word. The candidate lists the repository as public and ungated. The seven inference-bearing files are byte-identical at five revisions:

- the new head;
- the previous tracked head;
- the qualified revision fa73dc1b;
- the reconciled revision 2e62cb5f;
- the reconciliation's public head 9dbf6240.

The comparison uses the Hub tree API, matching LFS sha256 or Git object ID path by path. The release, qualification and reconciliation records stay unchanged. Their trained, uploaded, promoted and deployed flags remain false. [Existing reconciliation](../../model_release/receipt-agent/reconciliation/receipt-agent-artifact-reconciliation.v1.json)

## The other 29 rows

All 29 are source-tracked. The betterwithage account made 17 card changes between 19:05 and 21:49 UTC:

- 11 models received the same wording fix as the governed row at 21:23 UTC.
- Four `salad-chaski-frontier` model cards changed at 21:49 UTC, under the commit title "card: add measured evaluation from this repo's receipts". The inventory records their card hashes only. This review does not check the evaluation figures.
- The Command Center and Constellation Spaces published new revisions that change their cards.

Twelve more rows changed only their revision, which the semantic check ignores for source-tracked, ungated rows.

## Validation

The publisher archive digest and the manifest digest both match the values the controller recorded. The candidate validators passed, along with three of the four preflights:

- public row retention;
- public estate classification;
- model inference support.

The owning generators rebuilt the stage matrix, the three public estate views and the pretraining snapshot, and their `--check` modes passed. The diff contains these six generated files and this record. With the pinned `ci-core` requirements, 23 related offline test files passed 743 tests. The offline frontier endpoint suite passed 381 tests and skipped 131.

## Limits

This review's network adds an owner token to Hub requests. The organization listing would therefore not be anonymous, so no anonymous `--check` ran here.

Instead, each of the 385 candidate repositories was read individually at 23:15 UTC. 377 kept their revision. Eight receipt datasets and Spaces moved, none of them governed. Two of those also changed checked fields: `uds-governance-receipts` and `uds-spans-receipts` (card and tags). Repositories created after 22:51 UTC are not covered.

The push run of the drift workflow after merge is the anonymous comparison. Expect DRIFT for at least those two rows. With the governed head accepted, the governed preflight no longer stops the routine refresh.

Pull requests #4896, #4664, #4480 and #4458 also touch some of these generated files. Their snapshots are older than #4902, and this change leaves them untouched.
