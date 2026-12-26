<!--
SPDX-License-Identifier: Apache-2.0
(c) Stephen P. Lutar Jr. (ORCID 0009-0001-0110-4173) - Doctrine v11 LOCKED
-->

# QUARANTINE — legacy laptop-targeted training box lane (former `training/box/`)

Status: **QUARANTINED, removed from the active tree on 2026-12-25.**
Scope: the complete former `training/box/` lane (`RUN_ON_BOX.md`,
`requirements-box.txt`, `train_sft.py`, `train_orpo.py`, `export_gguf.py`,
`.gitignore`) plus the laptop admission path that referenced it
(`model_release/szl-forge/training-contract.json` runtime lock source).
Nothing else moved. Nothing was deleted from git history.

## Why this lane is quarantined instead of patched

GHSA-p9cj-vqc4-6qf6 (transformers, fixed in 5.25.0) has no reachable fix
inside this lane:

- The lane is cascade-locked to `unsloth`. The newest unsloth release
  checked against PyPI metadata on 2026-12-25 (2026.12.16) caps
  transformers at 5.18.0 in its base dependency constraint; a transformers
  5.25.0 lock is ResolutionImpossible with any current unsloth release.
  Installing with `--no-deps` is prohibited: it fabricates a compatibility
  the resolver cannot produce.
- The lane targets a single obsolete laptop GPU profile (RTX 5050 Laptop
  GPU, CUDA 12.8) that is not the qualified training environment.
- The lane is not deployed: nothing under `training/` is imported by
  `serve.py`, `COPY`-ed into the runtime image, or published to the Hub.
  It existed only as operator instructions and a laptop admission
  contract.

Pinning transformers below the patched floor to keep an unpatchable,
non-deployed, obsolete lane installable is a worse outcome than removing
the lane. The 2026-12-25 owner work order (dev payload, section 2) names
this exact disposition: quarantine the obsolete laptop-targeted training
instructions and admission path explicitly, retain historical research
receipts, and migrate legitimate training work to supported lanes. The
interim Grype allowlist entry for this advisory (merged in #4720) is
removed with the lane itself: the finding no longer exists to suppress.

## Where the historical lane and its receipts live now

- The former tree is retained, immutable, in git history. The last commit
  that carries `training/box/` in full is the parent of the quarantine
  commit; `git log --all -- training/box/` recovers every version, and
  `git revert` of the quarantine commit restores the lane verbatim.
- Receipts produced by the former `RUN_ON_BOX.md` flow were never
  committed to this repository; any that were published live where they
  were published. This quarantine moves and deletes no receipts.
- `model_release/szl-forge/training-contract.json` keeps its
  `contract_id`, pinned base identity, and measured profile untouched;
  only the lock-source pointer and an explicit `laptop_lane_state` field
  change, so historical receipts remain interpretable against the
  contract they recorded.

## Enforcement (fail-closed, not documentation-only)

The runner refuses training, resume, capacity probes and GPU preflight
before device access. Missing or unknown migration state also refuses.
Plain preflight still checks inputs and source identity. A valid input
set on a quarantined profile reports `BLOCKED` with exit code 5. The
queue also refuses launches before creating state or building inputs.

A reviewed migration requires the explicit `MIGRATED_TO_FORGE_ENV` state,
a named successor, a non-laptop device and an exact stable Transformers
pin at or above the [patched floor](https://github.com/advisories/GHSA-p9cj-vqc4-6qf6).
The existing runtime, source, GPU and confirmation checks still apply.
The pinned historical laptop contract remains quarantined.

`tests/test_legacy_training_box_quarantine.py` holds the negative
controls:

1. `training/box/` must not exist.
2. No `requirements*.txt` in the active tree may pin transformers below
   the GHSA-p9cj-vqc4-6qf6 patched floor (5.25.0).
3. No requirements file may reintroduce `unsloth` while its published
   transformers ceiling sits below that floor.
4. The laptop admission path refuses workloads (fail-closed gate test).

## Migration — where legitimate training work goes

- `sovereign-weights/` (Stage B lane): supported Transformers/PEFT/TRL
  floors (`transformers>=5.26.0`), no unsloth, dry-runnable without a GPU.
- The independent Forge-owned, Blackwell-qualified environment
  (szl-holdings/szl-forge evidence-lab qualification lane) with supported
  Transformers/Hub/tokenizers/kernels pins and full resolver evidence.
- Relaunching an unsloth-based laptop lane requires unsloth to publish
  transformers >= 5.25.0 support, or a separately qualified alternative
  to be implemented and admitted by review.
