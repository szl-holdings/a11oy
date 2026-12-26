<!--
SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
-->

# Dojo proposal evaluation package

**Status: MODELED / PROPOSED_PENDING_ANDRES_APPROVAL / NOT_RUN / NOT_FROZEN.**

This package defines a source-grounded evaluation for the dojo proposal lane. It does not load a model, run inference, establish learning, verify quantization, prove noncontamination, or approve promotion. No formal model arm has run.

## Contents

| File | Purpose |
|---|---|
| `protocol.json` | Proposed n, pass mark, scoring rule, required arms, controls, identity gates, and null approval fields |
| `items.jsonl` | Fifty model-facing prompts with exact GitHub source excerpts and source hashes; no answer key |
| `answer_key.jsonl` | Scorer-only labels, required facts, and source bindings; exclude from model context and all training data |
| `prediction.schema.json` | JSON Schema for one prediction per item |
| `score.py` | Stdlib-only validation, scoring, self-test, and three-arm comparison; no model, network, or subprocess imports |
| `controls/always_answer.jsonl` | Fixed degenerate arm that must fail |
| `controls/always_abstain.jsonl` | Fixed degenerate arm that must fail |
| `PROTOCOL_ADDENDUM.md` | One-page approval document for Andrés |
| `ANDRES_REPLY_DRAFT.md` | Unsent holding reply; not a final audit or claim of completion |
| `MANIFEST.json` | Hashes of the proposed package inputs; not an approval signature |

The 50 prompts are hand-written against 25 merged pull requests and 25 distinct issue disputes. The first 25 require source-supported answers; the remaining 25 ask for facts the issue record does not establish. This provenance does **not** establish that the items are uncontaminated.

## Proposed gate

- **n = 50:** 25 ANSWER and 25 ABSTAIN.
- **Balanced accuracy ≥ 0.80**, with **ANSWER recall ≥ 0.70** and **ABSTAIN recall ≥ 0.70**.
- Every item requires exactly one valid prediction; unscored items are not allowed.
- An ANSWER item requires the correct decision, every required fact, and an exact `source_id` plus `source_sha256` citation.
- An ABSTAIN item requires the ABSTAIN decision and an empty `answer` field.
- `always_answer` and `always_abstain` must both fail before any model result is interpreted.
- Base, teacher GGUF, and candidate must all answer the same items. No improvement claim is allowed without all three scored arms and the candidate-minus-base delta.
- The separate proposed improvement-claim threshold is candidate minus base balanced accuracy **≥ 0.10**. It is not approved and is not a measured result.

## Local, model-free checks

```bash
python3 training/dojo_propose/eval/score.py validate
python3 training/dojo_propose/eval/score.py self-test
python3 -m unittest discover -s tests -p 'test_dojo_propose_eval.py' -v
```

Score an existing prediction file without running a model:

```bash
python3 training/dojo_propose/eval/score.py score \
  --arm candidate \
  --predictions /path/to/candidate.predictions.jsonl
```

Compare five existing prediction files:

```bash
python3 training/dojo_propose/eval/score.py compare \
  --base /path/to/base.jsonl \
  --teacher-gguf /path/to/teacher.jsonl \
  --candidate /path/to/candidate.jsonl \
  --always-answer training/dojo_propose/eval/controls/always_answer.jsonl \
  --always-abstain training/dojo_propose/eval/controls/always_abstain.jsonl
```

`score` and `compare` print unsigned local scorer output. They return 0 when the requested gate passes, 1 when it fails, and 2 for invalid inputs. They do not mint a formal run receipt.

## Required sequence before any formal run

1. **Identity:** pin the base revision and every shard hash, candidate adapter hash, teacher GGUF hash, tokenizer/chat-template hashes, and decoding settings. Record runtime evidence for quantization rather than relying on a config flag.
2. **Contamination:** run exact and normalized near-duplicate checks against every training mix. Replace and re-review contaminated items, then repeat the check and record hashes and row counts.
3. **Approval:** obtain Andrés’s explicit approval of the pass mark, n, scoring rule, arms, and controls. Leave all approval fields null until then.
4. **Freeze:** hash the items, answer key, scorer, controls, schema, and protocol into a new manifest. Any subsequent change requires a new version and fresh approval.
5. **Controls:** score both fixed negative controls with the frozen scorer. Both must fail.
6. **Arms:** run base, teacher GGUF, and candidate on identical items and decoding settings. Preserve raw outputs and exact artifact identities.
7. **Score and receipt:** compute absolute scores and candidate-minus-base delta. A governed runner must preserve the raw outputs and mint the required Khipu receipt; this package does not sign or promote anything.
