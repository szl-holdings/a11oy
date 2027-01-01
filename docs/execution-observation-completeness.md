<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Execution-observation completeness (schema-only)

Contract: `szl.execution-observation-completeness/v1`.
Implementation: [szl_observation_completeness.py](../szl_observation_completeness.py).
Fixtures: [tests/test_observation_completeness.py](../tests/test_observation_completeness.py).

Scope: two additive evidence blocks that extend the execution-observation
record surface defined by `observer_runtime.py` and
`tools/execution_acceptance.py`. This change is schema and fixtures only. It
does **not** alter the live observer path, the Series-A runtime, receipts,
the DSSE envelope, admission, publication, or any store.

## Blocks

### `credential_touches`

Redacted metadata about credential accesses during the observed execution.

| Field | Rule |
| --- | --- |
| `credential_reference` | 1–256 characters, stripped; the credential *alias*, never the value |
| `access` | one of `read`, `verify`, `use` |
| `at` | UTC moment (`Z` suffix), `tools/execution_acceptance.moment` rules |

A reference that resembles secret material — JWT structure, `Bearer` header
payloads, known token prefixes (`ghp_`, `hf_`, `sk-`, `xox*`, …), 40+
character high-entropy runs, PEM private-key blocks — is rejected with
`SECRET_VALUE_REJECTED`. The block is refused rather than cleaned: recorded
completeness metadata must never become a secret store. At most 32 touches;
an identical `(reference, access, at)` triple is a duplicate.

### `child_processes`

A bounded, sanitized tree of processes spawned by tool calls during the
execution.

| Field | Rule |
| --- | --- |
| `pid` | integer in `[1, 2^22]`, unique within the block |
| `parent_pid` | `null` for roots, otherwise a pid present in the same block |
| `argv` | 1–32 stripped items, each at most 1024 bytes, no NUL, no secret material |
| `exit_code` | integer in `[0, 255]` |
| `started_at`, `completed_at` | UTC moments, `started_at <= completed_at` |

Environment variables, working directories, and file contents are out of
scope by construction. Unknown parents (`UNKNOWN_PARENT_PID`), pid reuse
(`DUPLICATE_PID`), cycles (`PROCESS_TREE_CYCLE`) and trees deeper than 8
(`TREE_DEPTH_EXCEEDED`) are refused. At most 64 processes per block.

## Evaluation

`evaluate(declared, block)` compares a block against the producing runtime's
own declared counts (`{"credential_touches": n, "child_processes": n}`). The
comparison is closed in both directions:

- fewer entries than declared → the difference is listed under `omissions`;
- more entries than declared → listed under `undeclared_events`;
- any entry on either side → `status: "INCOMPLETE"`.

Every evaluation result carries `publication_eligible: false` and
`execution_authorized: false`. The report is an observation-completeness
record, not an admission, and grants no authority.

## Honesty boundary

The fixtures are offline: no network, no keys, no store, no live runtime.
Passing them proves the schema, redaction, omission and tamper behavior of
the two blocks. It does not prove that any deployment records these blocks,
that receipts bind them, or that an operator reviewed them. Wiring the
blocks into `observer_runtime.py`, binding `digest_of(block)` into the
receipt, and store integration are separate, review-gated changes.
