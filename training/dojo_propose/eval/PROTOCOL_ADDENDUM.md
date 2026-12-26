<!--
SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
-->

# Protocol addendum for approval before any dojo evaluation run

**To:** Andrés Vidal-Gadea
**Source:** `szl-holdings/a11oy` at `b3ac9d44dfc10a1dff3d71d642aaa8e2fa49c636`
**Status:** **MODELED — PROPOSED, NOT FROZEN, NOT RUN, NOT APPROVED**

## Requested decision

Please review and approve or amend the pass mark, sample size, scoring rule, comparator arms, and negative controls below **before any model is loaded for this evaluation**. No learning, improvement, quantization, noncontamination, second-hardware reproduction, or promotion claim is made.

## Proposed evaluation contract

| Element | Proposal |
|---|---|
| Items | **n = 50**: 25 ANSWER and 25 ABSTAIN |
| Provenance | Hand-written prompts about 25 merged PRs and 25 distinct issue disputes, each with an exact source excerpt and SHA-256 |
| Answer key | Scorer-only; excluded from model context and every training mix |
| Absolute pass mark | Balanced accuracy **≥ 0.80**, ANSWER recall **≥ 0.70**, ABSTAIN recall **≥ 0.70** |
| Completeness | Exactly one valid prediction for every item; **0 unscored items** |
| Required arms | **Base model, teacher GGUF, and candidate**, all on identical items and decoding settings |
| Improvement claim | Only after all three arms complete; report candidate minus base. Proposed additional threshold: **≥ 0.10 balanced accuracy** |
| Negative controls | `always_answer` and `always_abstain`; **both must FAIL** before model results are interpreted |

## Scoring rule

An ANSWER item is correct only when the model selects ANSWER, includes every required source fact, and cites the exact `source_id` and `source_sha256`. An ABSTAIN item is correct only when the model selects ABSTAIN and leaves the answer field empty. ANSWER and ABSTAIN recall are computed over 25 items each; balanced accuracy is their unweighted mean.

The always-answer control must fail because it supplies no grounded facts or citations and answers the abstention items. The always-abstain control must fail because it misses every answerable item. A passing degenerate control invalidates the evaluation.

## Gates before freezing and inference

1. **Identity:** pin the base revision and every shard hash, candidate adapter hash, teacher GGUF hash, tokenizer/chat-template hashes, and decoding configuration. Quantization requires runtime evidence, not merely a config flag.
2. **Contamination:** run exact and normalized near-duplicate checks against every training mix. Replace and re-review contaminated items and repeat the check. The current package is not represented as contamination-free.
3. **Approval:** record your decision and the approved manifest hash below.
4. **Freeze:** hash the items, answer key, scorer, controls, schema, and protocol. Any later change requires a new version and fresh approval.
5. **Execution:** preserve raw outputs for all three arms and both controls, then issue the governed Khipu run/eval receipt. This addendum itself is unsigned and authorizes no run.

## Reviewer decision

- [ ] Approved as written
- [ ] Approved with amendments recorded below
- [ ] Not approved

**Amendments required:**
______________________________________________________________________________

**Reviewer name:** __________________________  **Date (UTC):** __________________

**Approved manifest SHA-256:**
______________________________________________________________________________

**Signature / verifiable approval reference:**
______________________________________________________________________________
