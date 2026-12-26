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
3. **Bounded execution** — `admit_bounded_execution` takes the **signed DSSE
   authorization envelope** (never a payload dict or a previously verified result)
   and re-verifies it itself against the pinned approval key, tenant, live source
   and runtime revisions, expiry and signed revocations before the nonce is
   consumed. An unsigned, tampered or untrusted authorization is refused and the
   nonce is not burned. One admission per nonce (`NONCE_REPLAYED` on reuse),
   `max_requests: 5`, `retries: 0`, only on the request's infrastructure target.
   `PRODUCTION` additionally requires a qualification envelope signed by the pinned
   approval key for that exact target and revisions. This module never dispatches.
   The qualification must also be fresh: `qualified_at` may not be older than
   `max_qualification_age_seconds` (default 24 h, limit 30 days) before the
   checking clock, nor further ahead than `max_qualification_clock_skew_seconds`
   (default 5 min, limit 15 min). Stale qualifications are refused with
   `QUALIFICATION_STALE`, future-dated ones with `QUALIFICATION_FROM_FUTURE`, and
   out-of-range bounds with `QUALIFICATION_FRESHNESS_BOUND_INVALID`.
   Nonce ledger: the in-memory `NonceLedger` is for unit tests and
   `SYNTHETIC_FIXTURE` only. `PRODUCTION` admission, stage-6 verification and
   re-admission require the durable `SqliteNonceLedger(path)`
   (`DURABLE_NONCE_LEDGER_REQUIRED` otherwise). It uses stdlib `sqlite3` with
   `PRIMARY KEY (tenant_id, nonce)`, an atomic `BEGIN IMMEDIATE` insert, WAL
   journaling and `synchronous=FULL`, so a burned nonce stays burned across
   process restarts and concurrent processes (`NONCE_REPLAYED`). Rows are only
   inserted; storage errors refuse with `NONCE_LEDGER_UNAVAILABLE`. Point every
   production process at the same ledger file on local durable storage.
4. **Immutable completed export** — `szl.governed-operator-export/v1` binds the
   request, authorization, execution contract (`execution_contract_sha256`), native
   `szl.execution-observation-export/v1` and storage bracket by SHA-256. The signed
   authorization also carries `execution_contract_binding_sha256`, the SHA-256 of
   the canonical contract identity (schema, nonce, candidate SHA, runtime revision,
   boot ID, tenant, target, budget, expiry, mode, dispatch flag).
5. **GET-only collection** — delegated unchanged to the existing collector, which
   keeps `OPERATOR_REQUIRED` distinct from `EXPORT_ACCESS_DENIED` (401/403) and
   checks source, runtime, boot, nonce and the storage bracket.
6. **Independent verification** — re-checks every digest, the authorization,
   revocation, contract, equality of the collected bundle with the sealed export,
   native signatures, and storage drift. A nonce ledger is required
   (`NONCE_LEDGER_REQUIRED` for `None` or a non-ledger), and the request nonce
   must be recorded as admitted in it (`EXECUTION_NOT_ADMITTED`). The contract must have exactly the closed
   field set and equal, byte for byte after canonicalization, the contract rebuilt
   from the verified request, the signed authorization and the verified
   qualification; its identity digest must equal the signed
   `execution_contract_binding_sha256`. Mutating the contract's candidate SHA, boot
   ID, expiry or any other field after signing is refused even if the stored
   contract digest is recomputed.
7. **Protected-main re-admission** — `readmit_protected_main` takes the sealed
   export record plus the collected bundle, collection report, pins, tenant, live
   revisions, current storage bracket and nonce ledger, and re-runs stage 6 itself.
   A caller-supplied verification result dict, including a synthetic result edited
   to look like production, is refused (`SEALED_EXPORT_RECORD_REQUIRED`). It then
   requires exact protected `main` equal to the candidate and no revocation. A
   `SYNTHETIC_FIXTURE` lifecycle always returns
   `SYNTHETIC_FIXTURE_NOT_PRODUCTION`. Because re-admission re-verifies at its own
   clock, an authorization that has expired by then is refused. The gate never
   merges.

## What remains external

Real execution evidence still needs the offline approval private key held by the
owner, the operator credential and tenant, and qualified approved infrastructure.
Passing synthetic fixture tests is not production execution proof.
