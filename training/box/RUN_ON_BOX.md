<!-- SPDX-License-Identifier: Apache-2.0 -->
# Legacy training box — RETIRED / HISTORICAL ONLY

This directory no longer supplies an operational training, evaluation, or export route. All three former CLI entrypoints fail closed before model imports, device discovery, artifact loading, or output writes. The requirements file is now a provenance marker, not an installation recipe. Do not launch on a laptop or use an old checkout to bypass this retirement.

## Why

- The historical training lock includes Transformers 5.12.1, affected by [GHSA-p9cj-vqc4-6qf6](https://github.com/advisories/GHSA-p9cj-vqc4-6qf6); do not install the old stack.
- The governed [training contract](../../model_release/szl-forge/training-contract.json) excludes the legacy seed and ORPO candidate from its approved curriculum.
- The governed runtime contract is independent of this box. Its historical laptop device identity must not be used for new training; an exact approved non-laptop profile and compatible, patched dependency closure require qualification before any model load.

## Preserve reproducibility without exposing an active route

The exact pre-retirement package lock, runbook, SFT, ORPO and GGUF source are preserved together in Git history at [482f2f08660903fe1f11d5d0783ff986dccd4182](https://github.com/szl-holdings/a11oy/blob/482f2f08660903fe1f11d5d0783ff986dccd4182/training/box). That snapshot documents historical research only; no training or promotion is authorized by its existence. Historical model and evaluation receipts are not rewritten.

For future approved training work, use the governed Forge source path after explicit profile, curriculum, dependency, artifact and capacity qualification. Do not transfer legacy results to a new runtime.

Publishing, model generation and production authorization are outside this marker.
