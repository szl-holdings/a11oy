# Model inference inventory refresh: 2026-11-28 (evening follow-up)

## Scope

A follow-up source review reconciled `docs/model-inference-support.json`
with the evening refresh of `docs/huggingface-ecosystem-manifest.json`
(observed at 2026-11-28T21:55:17Z; 73 public models, 173 public datasets,
76 public spaces, 14 kernels).

The manifest delta relative to the earlier 2026-11-28 review
(`MODEL_INFERENCE_INVENTORY_GAP_2026-11-28.md`, 72 models):

- 1 model entered the public namespace:
  `SZLHOLDINGS/SZL-Qwen2.5-7B-Instruct-GGUF`.
- 1 dataset (`SZLHOLDINGS/wave-logs`) left the public-only inventory scope
  (dataset rows are outside this catalog's `PUBLIC_MODEL_NAMESPACE_ONLY`
  scope; no catalog action required).
- Snapshot revisions moved on a number of already-measured repositories
  (card refreshes and dataset updates from other estate lanes); the
  manifest re-observation is snapshot evidence only and confers no
  admission authority on any row.

## Source review of the added repository (live anonymous public reads)

`SZLHOLDINGS/SZL-Qwen2.5-7B-Instruct-GGUF`

- Model API: HTTP 200; `sha` `e016973495381872a3008566610b8126f1941eee`;
  `gated` false; `private` false; `lastModified` 2026-11-27T03:21:35Z.
  This revision equals the reviewer pin recorded by the szl-ouroboros
  continuous frontier review lane at qualification time.
- Provider mapping (`expand[]=inferenceProviderMapping`): HTTP 200 with
  an empty `inferenceProviderMapping` object, so the observation state is
  `NO_PROVIDER_MAPPING`.
- Revision root file list: `.gitattributes`,
  `Qwen2.5-7B-Instruct-Q4_K_M.gguf`, `README.md`, so the artifact class is
  `gguf_bundle`.
- Provenance (public README): the repository is disclosed as a
  server-side republish of `Qwen/Qwen2.5-7B-Instruct` quantized to Q4_K_M
  for the exact-pinned keyless reviewer lane of the szl-ouroboros
  continuous frontier review; no estate training claim and no hosted
  provider claim is made.

Row recorded: `NO_PROVIDER_MAPPING`, `gguf_bundle`, suggested route
"Serve the GGUF bundle locally with a local inference runtime; not a
hosted Transformers model.", `NO_RECORDED_REQUEST`. No support discussion
exists for this repository; no submission was made or claimed.

## Unchanged evidence

- Removed repositories: none.
- Unmatched prior discussions: 6, unchanged (11056, 11072, 12781, 12782,
  12786, 12790).
- In-row verified submissions: 5, unchanged (12783, 12784, 12785, 12787,
  12789).
- In-row prior discussions: 5, unchanged (10649, 10652, 11021, 11166,
  12788).
- All relocations from the earlier 2026-11-28 review (retirements,
  re-entries, preserved verbatim submissions) are untouched.

## Verification

- `scripts/collect_model_inference_support.py --check` exit code 0.
- `scripts/audit_huggingface_ecosystem.py --check`: CURRENT.
- Local pytest: 262 passed, 1 pre-existing skip, 415 subtests passed.
- Receipt (device, not committed):
  `C:\SZL\merge_work\regen_refresh2_receipt.json` (branch
  `refresh/manifest-20261128`, inventory 73, models 73, added 1, removed 0,
  errors 0, check_rc 0).
