# Governed operator lifecycle (separate from GET-only collection)

<!-- SPDX-License-Identifier: Apache-2.0 -->

Status: implementation contract. It attests nothing by itself.

Canonical run [51983512504](https://github.com/szl-holdings/a11oy/actions/runs/51983512504)
failed job `160728126861` with `OPERATOR_REQUIRED`. That refusal is correct: no
independently admitted execution existed for the pinned nonce. This lifecycle is
the separate operator path that can produce such an export. It does not change
`.github/scripts/collect_execution_readiness.py`, does not retry `OPERATOR_REQUIRED`,
and does not let CI admit its own execution.

## Stages

1. **Request** — `tools/governed_operator_lifecycle.py request` writes an immutable
   `szl.governed-operator-request/v1` binding the candidate SHA, runtime revision,
   boot ID, tenant, approved infrastructure target, nonce and TTL (at most 15 minutes).
   A request grants nothing.
2. **Independent signed authorization** — an offline approver signs
   `szl.governed-operator-authorization/v1` as DSSE
   `application/vnd.szl.governed-operator-authorization.v1+json` with the pinned
   approval key. Verification uses the existing P-256 DSSE verifier, requires the
   pinned key ID, canonical base64 (non-zero pad bits refused), canonical payload
   bytes, exact request digest, tenant equality, exact live source and runtime
   revisions, validity window, and a signed revocation check. An unverifiable
   revocation record refuses.
3. **Bounded execution** — one admission per nonce (`NONCE_REPLAYED` on reuse),
   `max_requests: 5`, `retries: 0`, only on the request's infrastructure target.
   `PRODUCTION` additionally requires a qualification envelope signed by the pinned
   approval key for that exact target and revisions. This module never dispatches.
4. **Immutable completed export** — `szl.governed-operator-export/v1` binds the
   request, authorization, execution contract, native
   `szl.execution-observation-export/v1` and storage bracket by SHA-256.
5. **GET-only collection** — delegated unchanged to the existing collector, which
   keeps `OPERATOR_REQUIRED` distinct from `EXPORT_ACCESS_DENIED` (401/403) and
   checks source, runtime, boot, nonce and the storage bracket.
6. **Independent verification** — re-checks every digest, the authorization,
   revocation, contract, equality of the collected bundle with the sealed export,
   native signatures, and storage drift.
7. **Protected-main re-admission** — requires exact protected `main` equal to the
   candidate and no revocation. A `SYNTHETIC_FIXTURE` lifecycle always returns
   `SYNTHETIC_FIXTURE_NOT_PRODUCTION`. The gate never merges.

## What remains external

Real execution evidence still needs the offline approval private key held by the
owner, the operator credential and tenant, and qualified approved infrastructure.
Passing synthetic fixture tests is not production execution proof.
