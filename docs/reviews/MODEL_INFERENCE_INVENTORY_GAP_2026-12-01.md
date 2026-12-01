<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Model inference inventory gap review - 2026-12-01

Source review required by the coverage gate after the committed
`docs/huggingface-ecosystem-manifest.json` refresh (79 public
model-namespace repositories) differed from the committed catalog
(73 rows). Performed 2026-12-01 with live anonymous public metadata
reads (Hub author listing with revision file lists and provider-mapping
reads; per-repository detail endpoints intermittently returned HTTP 401
unauthenticated during the pass, so root file lists were taken from the
anonymous author listing expansion) by the owner-directed governed-AI
estate agent; provenance is disclosed on the pull request. No inference
was requested, no provider was changed, and no support discussion was
submitted in this pass.

## Additions assessed (6)

Each row lists the repository, the revision observed at read time, the
root file list, and the artifact class derived from it. Every
provider-mapping response was HTTP 200 with an empty object, so each
new row is `NO_PROVIDER_MAPPING`.

| # | Repository | Observed revision | Artifact class | Root files |
|---|---|---|---|---|
| R01 | SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent | 9dbf6240d26b025805c5619bd01e555d94ce4344 | adapter_bundle | .gitattributes, LICENSE, PROMOTION_READINESS_AUDIT.json, README.md, SZL_ESTATE_MANAGED.json, adapter/adapter_config.json, adapter/adapter_model.safetensors, assets/... |
| R02 | SZLHOLDINGS/SZL-Khipu-1.5B | 8e93459585d75908b78e6eff181d6d396542d835 | adapter_bundle | .gitattributes, LICENSE, PROMOTION_READINESS_AUDIT.json, README.md, SZL_ESTATE_MANAGED.json, adapter_config.json, adapter_model.safetensors, adapter/adapter_config.json, adapter/adapter_model.safetensors, assets/... |
| R03 | SZLHOLDINGS/anatomy-tutor-r1 | 903cd2ee4511d8ae15d12cd720ba2f80f8258368 | adapter_bundle | .gitattributes, README.md, eval/gg-v1/DONE.json, eval/gg-v1/summary.json, final/adapter_config.json, final/adapter_model.safetensors, progress/... |
| R04 | SZLHOLDINGS/brain-navigator-r2 | 6eac44567bfa13bd646c55a3255ac4ebdea2c9cf | adapter_bundle | .gitattributes, LICENSE, README.md, adapter_config.json, adapter_model.safetensors, assets/... |
| R05 | SZLHOLDINGS/oac-ops-health-v2 | cba6e249e1a9eaef3e2e9e2a9569c02c334f244a | non_provider_artifact | .gitattributes, LICENSE, README.md, artifact_receipt.json, example_input.json, model.json, ops_health.py |
| R06 | SZLHOLDINGS/oac-system-health-v1 | 57540238b643f122578a381d3de56db3b7aa762a | non_provider_artifact | .gitattributes, LICENSE, README.md, artifact_receipt.json, example_input.json, model.json, oac_operational_health.py |

## Re-entry bookkeeping

`SZL-Forge-1.5B-ReceiptAgent`, `SZL-Khipu-1.5B` and `brain-navigator-r2`
were retired from the public namespace on 26 November (HTTP 401
unauthenticated) and are publicly listed again as of this pass. Their
retired-model prior discussions (11056, 12781, 12782) leave the
unmatched list and are recorded in their model rows again as prior
discussions with proof fields null. The 2026-11-28 bookkeeping otherwise
stands: five verified submissions (12783, 12784, 12785, 12787, 12789)
and five model-bound prior discussions (10649, 10652, 11021, 11166,
12788) are carried forward verbatim, and the unmatched list retains
11072, 12786 and 12790.

## Authority

Every catalog row keeps routing, qualification, promotion and deployment
authority false. The assessments above are observations of public
metadata only; no hosted neural-model qualification, routing, promotion
or deployment authority is inferred.
