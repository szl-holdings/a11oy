# Hugging Face alignment audit, 2026-12-12

## Live account and surfaces

The connected Hugging Face identity is betterwithage. It has administrator
access to the SZLHOLDINGS organization. The inspected organization surfaces
were:

- Models: SZL-Khipu-1.5B, SZL-Forge-1.5B-ReceiptAgent, szl-nemo,
  a11oy-v19-substrate, SZL-Nemotron-Mini-4B-Estate-v1, khipu-r3, and
  SZL-Khipu-1.5B-GGUF.
- Datasets: szl-quant-sft-v1, readiness-runs, frontier-54-runs,
  szl-skills-ci-evidence, training-ledger, and
  frontier-negative-results-2026-12.
- Spaces: szl-command-lab and a11oy.

The SZLHOLDINGS/szl-papers Space identifier was not found by the live repository
inspection. That is recorded as UNKNOWN, not repaired by creating a new Space.

## Research alignment

The existing Hub cards already carry the right governance boundaries for the
new scientific-discovery contract:

- Khipu is proposal-only and its card records the 2/6 abstention result as a
  release blocker. The card does not establish current tensor equality,
  runtime qualification, or autonomous authority.
- szl-quant-sft-v1 is marked training-held pending counsel review. It must not
  be used as an automatic training input.
- readiness-runs, frontier-54-runs, and training-ledger are evidence and receipt
  surfaces. Their publication does not authorize a model release.
- szl-nemo is software and a deterministic witness, not an NVIDIA Nemotron
  checkpoint.

The a11oy Space is running, but the Hub metadata read did not return an exact
source revision for this PR. GitHub-to-Hub parity therefore remains UNKNOWN
until the canonical publisher returns an exact source SHA through the live
build-info contract.

## Required next binding

After PR 4346 is merged through the normal review and check policy:

1. Dispatch the canonical a11oy publisher from the merged GitHub SHA.
2. Read back the Space build-info endpoint and require the exact merged SHA.
3. Record the scientific-discovery contract revision and test receipt in the
   corresponding Hub evidence record.
4. Keep model promotion and training eligibility blocked until those receipts
   and the existing rights, reproduction, and authority gates pass.

This audit performs no Hub mutation and makes no release or publication claim.
