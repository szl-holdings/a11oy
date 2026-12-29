# Offline Second Brain candidates

These Python components evaluate two proposed changes on synthetic inputs. They have no service entry point, network client, signer or release authority. They leave the public weights unchanged. Keep unconstrained completions for the same prompts and report those results separately.

## Khipu guided decoding

Call `guided.guided(tokenizer, model, rows)` inside `torch.inference_mode()` with a left-padded tokenizer, a frozen CPU causal model, and batches of one to six system/user pairs. Use the 1.5B Khipu checkpoint at `8e93459585d75908b78e6eff181d6d396542d835`. The public handle fixtures are in [SZL Forge](https://github.com/szl-holdings/szl-forge/tree/6e15ff9a69ae6d1934e6444c8a54b30ae152754e/khipu). Strip reference messages before inference.

The controller preserves the request and candidates. It requires one complete multiword topic match and blocks ambiguous, unavailable and unsupported requests. If a handle qualifies, the first decision-token scores choose between navigation and refusal. The controller constrains the initial retrieval ID and the model generates the rest. Each observation retains the prefix, eligibility and logit difference. The inner plan uses the schema's model proposal field. The outer observation is essential to identify the result as guided generation.

Treat every output as untrusted. Parse it with the strict navigator parser, require the original schema and cross-field checks, validate the controller offer and evidence binding, then require `route_matches(plan, request)`. Reject any failure. Compare the decision and citations against the evaluation reference separately. A schema pass cannot establish relevance. Synthetic handles supply no live evidence or content.

## ReceiptAgent prototype readout

Use the frozen merged checkpoint at `fa73dc1bd8eeece727d0b5c1db52448ec0703e8b` with a right-padded tokenizer and CPU base model. Pass eligible rows from `model_release/szl-forge/generated/train.jsonl`, an optional dictionary of reviewed synthetic examples by reason code, and the user strings to `readout.classify`. Keep evaluation labels outside inference. Record an independent digest for any additional examples. The split and overlap checks are safeguards. The caller remains responsible for rights and isolation of additional inputs.

The readout combines cosine similarity to the closest example and class mean using frozen layers 14, 21 and 28. It performs no gradient updates. Scores and margins are uncalibrated heuristic signals. A restrictive single-evidence policy maps the predicted reason and a separate mock controller context to a draft.

`draft.compile_draft(request, context, prediction)` accepts controller booleans for runtime availability, authorization, receipt validity, namespace conflict and source conflict, an evidence state, one admitted ID and a bounded claim. The controller must supply these facts independently. A model prediction cannot introduce a claim, evidence ID, proof or tool. Never treat a user assertion as controller input. The tests illustrate the context shape.

Validate each draft with the existing receipt runtime, draft schema and frozen scorer. Keep exact object matches separate from structural validity, reason accuracy, refusal safety and evidence ID matching. Do not substitute compiled drafts for raw model output in a release evaluation.

## Verification

Run from the repository root on an authorized runner.

```sh
python -B -m unittest model_release.second_brain_candidate.test_controls
```

The standard-library tests cover controller behavior without loading weights. Manual inference also requires PyTorch and Transformers, the pinned local snapshots and their checked-in chat templates. No promotion thresholds, production tags, legacy aliases, qrels or runtime configuration change here.
