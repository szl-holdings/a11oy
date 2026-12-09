<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Model inventory gap observations, 2026-12-09

Forty-six model repositories that are in the reviewed public-inventory regeneration of
`docs/huggingface-ecosystem-manifest.json` at 2026-12-09, absent from the committed
2026-12-07 inventory, and absent from `docs/model-inference-support.json` now have a dated
assessment and a provider-mapping observation. Each repository was assessed from its
public revision file list and one anonymous provider-mapping read
(`https://huggingface.co/api/models/<id>?expand[]=inferenceProviderMapping&expand[]=sha`).
No new support discussion was submitted in this refresh. Two previously unmatched prior
discussions (`SZLHOLDINGS/KHIPU-R2` #12786 and `SZLHOLDINGS/WILLAY` #12790) move into their
catalog rows as `PRIOR_DISCUSSION` evidence with `support.state = PRIOR_DISCUSSION_RECORDED`;
every other row is `NO_RECORDED_REQUEST`. Catalog coverage is not routing, qualification,
promotion, or deployment authority. This record is review documentation only; it does not
admit, exclude, or change coverage beyond the lockstep catalog update in this refresh.

| Repository | Artifact class | Provider mapping | Prior discussions |
| --- | --- | --- | --- |
| `SZLHOLDINGS/ChaskaLLM` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/KHIPU-R2` | adapter_bundle | NO_PROVIDER_MAPPING | 12786 |
| `SZLHOLDINGS/KHIPU-R2-estate-sft-v1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/Nemotron-Mini-4B-Instruct-st` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent-estate-sft-v1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/SZL-Khipu-1.5B-estate-sft-v1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/SZL-Khipu-1.5B-sft-v2` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/SZL-Nemotron-Mini-4B-Doctrine-v1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/SZL-Nemotron-Mini-4B-Estate-DPO-v1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/SZL-Nemotron-Mini-4B-Estate-DPO-v2` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/SZL-Nemotron-Mini-4B-Estate-v3` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/WILLAY` | adapter_bundle | NO_PROVIDER_MAPPING | 12790 |
| `SZLHOLDINGS/WILLAY-estate-sft-v1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/cosmos3-nano-vlm-forge-run2` | standalone_weight_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/nemotron-evolved-r1-lora` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-axiom-invariants-r2` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-best-khipu-r4` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-4b-narrow1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-4b-op1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-narrow1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r19` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r34` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r35` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r35cei` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r36` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r37opc` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r38rs` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r39` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r39dpo` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r40` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-chaski-frontier-9b-op1-r9` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-flagship55-v2` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-frontier-9b-champion-r20shrink25-lora` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-frontier-r33-challenger-lora` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-frontier-r37opc-challenger-lora` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-governed-distill-27b-qlora-r1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-khipu-scholar-4b-v2` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-ring-serve-llama1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-ring-serve-mistral1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-ring-v1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-ring-v1b` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-ring-v2` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-ring-v3` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/salad-x402-frontier-v1` | adapter_bundle | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/storage-probe-public` | non_provider_artifact | NO_PROVIDER_MAPPING | none |
| `SZLHOLDINGS/szl-specdecode` | non_provider_artifact | NO_PROVIDER_MAPPING | none |

