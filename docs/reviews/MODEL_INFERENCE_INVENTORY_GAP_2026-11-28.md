<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Model inference inventory gap review - 2026-11-28

Source review required by the coverage gate after the committed
`docs/huggingface-ecosystem-manifest.json` refresh (72 public
model-namespace repositories) differed from the committed catalog
(40 rows). Performed 2026-11-28 with live anonymous public metadata
reads (Hub provider-mapping endpoint and revision file lists) by the
owner-directed governed-AI estate agent; provenance is disclosed on the
pull request. No inference was requested, no provider was changed, and
no support discussion was submitted in this pass.

## Additions assessed (35)

Each row lists the repository, the revision observed at read time, the
root file list, and the artifact class derived from it. Every
provider-mapping response was HTTP 200 with an empty object, so each
new row is `NO_PROVIDER_MAPPING`.

| # | Repository | Observed revision | Artifact class | Root files |
|---|---|---|---|---|
| R01 | SZLHOLDINGS/A11OY-MINI | ccb89fa9bb6f378ae73a7815d9bc14b3edb91bda | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json, train_log.txt |
| R02 | SZLHOLDINGS/MiniEmbed-Nano | 4ea8f46f0afe035a62f0b7f766bcdfd1ceff7b2e | numpy_model_bundle | .gitattributes, README.md, RESURRECTION_RECEIPT.json, TRAINING_RECEIPT.json, mini_embed... |
| R03 | SZLHOLDINGS/Moons-Nano | 8041cb5faba08de11c1236d37997987962002cd9 | numpy_model_bundle | .gitattributes, README.md, RESURRECTION_RECEIPT.json, TRAINING_RECEIPT.json, moons.npz |
| R04 | SZLHOLDINGS/ReceiptAgent-Nano | acfb0123f42144b1452bdca445906f0aeb949ceb | numpy_model_bundle | .gitattributes, README.md, RESURRECTION_RECEIPT.json, TRAINING_RECEIPT.json, receipt_ag... |
| R05 | SZLHOLDINGS/SZL-Nemotron-Mini-4B-Estate-v1 | c9dfbd17118b168fa297f65d93a977cb7d21d97f | adapter_bundle | .gitattributes, LICENSE, NOTICE, README.md, adapter_config.json, adapter_model.safetens... |
| R06 | SZLHOLDINGS/TinyKhipu-Nano | 2db2f729fcfa49948d4f21f35708cb8f17ed248b | numpy_model_bundle | .gitattributes, README.md, RESURRECTION_RECEIPT.json, TRAINING_RECEIPT.json, tiny_khipu... |
| R07 | SZLHOLDINGS/YARQA-ATTN | 8da47fade5d35f5254e87b879ecc0607c09acac6 | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R08 | SZLHOLDINGS/a11oy-r2 | 153a0667925e47fcec1a51f551f578eae567cce0 | adapter_bundle | .gitattributes, README.md, adapter_config.json, adapter_model.safetensors, chat_templat... |
| R09 | SZLHOLDINGS/a11oy-v19-substrate | 8e0511524e6a6fe608f95b1f4d09544cb96d5f8f | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R10 | SZLHOLDINGS/counsel-r2 | 3e4416931b2d83a13f1ea3ea357dd5db81e3f94b | adapter_bundle | .gitattributes, README.md, adapter_config.json, adapter_model.safetensors, chat_templat... |
| R11 | SZLHOLDINGS/finance-r2 | 010ded4cd5d64a04686321dd3466e41b515ec716 | adapter_bundle | .gitattributes, README.md, adapter_config.json, adapter_model.safetensors, chat_templat... |
| R12 | SZLHOLDINGS/governed-inference-meter | 3faaf6bc9faa24b75791edc5d9ce1fc4585c5f7c | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R13 | SZLHOLDINGS/killinchu-r2 | 7d6ce05b34b63b2e8c6ae0d5d701fefb9665ee58 | adapter_bundle | .gitattributes, README.md, adapter_config.json, adapter_model.safetensors, chat_templat... |
| R14 | SZLHOLDINGS/lyte-r2 | 652dab0e690d107b33b5f03cacd1bd55f9f2e5c6 | adapter_bundle | .gitattributes, README.md, adapter_config.json, adapter_model.safetensors, chat_templat... |
| R15 | SZLHOLDINGS/salad-flagship54-v2 | d25fea026cee8dc36fb544524f6e0259ea663d5a | non_provider_artifact | .gitattributes, LICENSE, NOTICE, README.md |
| R16 | SZLHOLDINGS/sentra-r2 | 79ab71ae27b2d7888cb6416e6825a980431c7132 | adapter_bundle | .gitattributes, README.md, adapter_config.json, adapter_model.safetensors, chat_templat... |
| R17 | SZLHOLDINGS/szl-block-kv | 08541eb34411d039ea7718a952e00730b28b602a | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R18 | SZLHOLDINGS/szl-blocked | b8b034ec670006b6cd6fc222ff6767f016680d21 | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R19 | SZLHOLDINGS/szl-energy-attest | 2ec0198f644eefb99c5b68809ca90d66ba26fb59 | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R20 | SZLHOLDINGS/szl-formulas | fba406f8362160d31fad991397e24ab720645a1d | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R21 | SZLHOLDINGS/szl-governed-norm | 4b4fe71b173bf3708ea9eb00003add9939253998 | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R22 | SZLHOLDINGS/szl-govsign | 1d575b584a633ef1360f23f98ff1f9ab819f0faa | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R23 | SZLHOLDINGS/szl-invariants | 16de9326a87066180890974d6faca97be66c7db6 | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R24 | SZLHOLDINGS/szl-khipu | e8744db8ac07f331e98fee3dad386bf6e623a541 | non_provider_artifact | .gitattributes, LICENSE, MODEL_SOURCE_BINDING.json, README.md, RESURRECTION_RECEIPT.jso... |
| R25 | SZLHOLDINGS/szl-khipu-kernels | f3d49649a770ae693094cee2f5173f04a7d263ee | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R26 | SZLHOLDINGS/szl-lambda-gate | 0f8aac3924a452be5eb38b192558c8311b5a38ec | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R27 | SZLHOLDINGS/szl-maskmod | 95a85aed6af16ee3c489ec5bea9320a29e20301e | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R28 | SZLHOLDINGS/szl-nemo | f789268dd89b2b6476c67d7c12603462cfff238f | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R29 | SZLHOLDINGS/szl-ouroboros | 518de0a12faea7ca354ea930ad2f67f0540844bd | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R30 | SZLHOLDINGS/szl-provctl | 3f131005b8c0b08fa4bcd97416a5746a98eb519a | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R31 | SZLHOLDINGS/szl-receipt-attn | 570914374735779a57f737dae17cc5b3a4d0b648 | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R32 | SZLHOLDINGS/szl-receiptagent-qwen35-0.8b-v2-merged | 81b3effacf6091f3efa0692bdacd0c15e9c54cee | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R33 | SZLHOLDINGS/szl-triage-qwen3.5-0.8b-lora | 25f901f93379c7813c0dc71a95661b73e0aa30df | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R34 | SZLHOLDINGS/szl-triage-qwen3.5-0.8b-lora-study5 | 6cafdf8492c684e40a9c39fc581aeacde3148e1b | non_provider_artifact | .gitattributes, README.md, RESURRECTION_RECEIPT.json |
| R35 | SZLHOLDINGS/terra-r2 | eca0c553ead3974fb314f65f50bdb6e47f72e3fe | adapter_bundle | .gitattributes, README.md, adapter_config.json, adapter_model.safetensors, chat_templat... |

## Retirements (3)

`SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent`, `SZLHOLDINGS/SZL-Khipu-1.5B` and
`SZLHOLDINGS/brain-navigator-r2` are absent from the measured inventory
and their rows were removed after review. The prior discussion 11056
(SZL-Forge-1.5B-ReceiptAgent) returns to the unmatched list. The verified
submissions 12781 (SZL-Khipu-1.5B) and 12782 (brain-navigator-r2) are
recorded as prior discussions with their proof fields set to null. Their
full verified readback evidence, preserved verbatim from the previous
catalog revision, is:

```json
{"author": "betterwithage", "body_sha256": null, "discussion_number": 11056, "evidence_kind": "PRIOR_DISCUSSION", "model_id": "SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent", "model_revision": null, "readback_at": null, "readback_body_sha256": null, "readback_normalization": null, "recorded_status": "open", "requested_at": null, "url": "https://huggingface.co/spaces/huggingface/InferenceSupport/discussions/11056"}
{"author": "betterwithage", "body_sha256": "351353c6fc35ea786cc2c482954784e23e382220535d8669e72a946ad20112a3", "discussion_number": 12781, "evidence_kind": "VERIFIED_SUBMISSION", "model_id": "SZLHOLDINGS/SZL-Khipu-1.5B", "model_revision": "fe1b7dbf81162e586e4dd32845ed17f048b54329", "readback_at": "2026-10-04T15:56:31.455467+00:00", "readback_body_sha256": "c91d7f96f90ad75dc5452dcbc6d24257f11a8e5f92dd7eefb99a6e40880185c0", "readback_normalization": "HUB_REMOVED_ONE_TERMINAL_NEWLINE", "recorded_status": "open", "requested_at": "2026-10-04T15:51:03.839603+00:00", "url": "https://huggingface.co/spaces/huggingface/InferenceSupport/discussions/12781"}
{"author": "betterwithage", "body_sha256": "694e73c8eb06a4f080d1a6573c2232f6d21df22f16bd9f1dceb4c03e52aeb23b", "discussion_number": 12782, "evidence_kind": "VERIFIED_SUBMISSION", "model_id": "SZLHOLDINGS/brain-navigator-r2", "model_revision": "8f7d67af9c2f8315dc3a63afa9ebf23a3f60ca01", "readback_at": "2026-10-04T15:56:32.019263+00:00", "readback_body_sha256": "8c4161a55646dc9e8c39341a42808af6a6e0039e9a4936f795a31a96438d98b2", "readback_normalization": "HUB_REMOVED_ONE_TERMINAL_NEWLINE", "recorded_status": "open", "requested_at": "2026-10-04T15:56:31.894122+00:00", "url": "https://huggingface.co/spaces/huggingface/InferenceSupport/discussions/12782"}
```

## Re-entries (4)

`SZLHOLDINGS/a11oy-v19-substrate` (10649), `SZLHOLDINGS/szl-governed-norm`
(10652), `SZLHOLDINGS/szl-nemo` (11021) and
`SZLHOLDINGS/szl-receiptagent-qwen35-0.8b-v2-merged` (12788) re-entered
the public namespace and were assessed with fresh reads above; their
prior discussions moved from the unmatched list back into their model
rows as `PRIOR_DISCUSSION` evidence without invented submission proof.

## Catalog state after this review

- 72 model rows, each `NO_PROVIDER_MAPPING`.
- 5 in-row verified submissions: 12783, 12784, 12785, 12787, 12789.
- 5 in-row prior discussions: 10649, 10652, 11021, 11166, 12788.
- 6 unmatched prior discussions: 11056, 11072, 12781, 12782, 12786, 12790.
- `scripts/collect_model_inference_support.py --check` exits 0 against the
  committed inventory.
