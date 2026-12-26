<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Governed operator lifecycle

Status: source implementation plus offline synthetic fixtures. This page
attests nothing by itself and does not claim live execution or protected-main
re-admission.

Canonical run collection still fails closed with `OPERATOR_REQUIRED` until an
independently admitted current-boot export exists. The GET-only collector
`.github/scripts/collect_execution_readiness.py` is unchanged: it does not
issue a challenge, approve a plan, or POST an execution.

## Separate lifecycle

The operator path is deliberately separate from CI collection:

1. **Request.** A structured `szl.governed-execution-request/v1` binds
   `tenant_id`, exact `source_revision` / `runtime_revision` / `boot_id`, a
   single-use `nonce`, `requested_at` / `expires_at`, and the approved
   infrastructure qualification pin.
2. **Independent signed authorization.** A custodian who is not CI signs
   `szl.governed-execution-authorization/v1` as a DSSE envelope. The signature
   uses the same ECDSA P-256 / DSSE PAE / SPKI-SHA-256 key-ID convention as
   `tools/execution_acceptance.py`. Authorization carries `authorized_at`,
   `expires_at`, and is checked against revoked key IDs and approval IDs.
3. **Bounded execution gate.** Execution is refused unless the operator is
   present, the authorization is unexpired and unrevoked, the tenant and exact
   revisions match, the nonce is unused, and the infrastructure pin matches.
   Unqualified infrastructure cannot dispatch. This module does not perform
   live dispatch; a qualified live pin still returns
   `LIVE_DISPATCH_NOT_PERFORMED`.
4. **Immutable completed export.** The completed artifact is DSSE-signed with
   the same ECDSA P-256 convention as authorization, content-addressed with
   SHA-256, and bound to the request digest, authorization `key_id`, tenant,
   revisions, boot, nonce, execution window and storage digest. Bundle fields
   and `storage_acknowledgment.sha256` are cross-checked against the signed
   request. Unknown fields and honesty-label edits fail closed. Synthetic
   fixtures are labeled `SYNTHETIC_FIXTURE` with `live_execution: false`.
5. **GET-only collection.** `.github/scripts/collect_governed_operator_export.py`
   reads a completed fixture export with GET only. Missing operator credentials
   remain `OPERATOR_REQUIRED`. The caller tenant (`A11OY_CODE_TENANT`) must
   match both the independent context tenant and the fetched export tenant.
6. **Independent verification and re-admission.**
   `tools/verify_governed_operator_lifecycle.py` rechecks the full chain
   offline. `--collection` and `--nonce-ledger` are required. A file-backed
   nonce ledger rejects replay across processes. A synthetic fixture can reach
   `SYNTHETIC_CHAIN_VERIFIED`. `protected_main_readmitted` stays `false`. Live
   re-admission still requires the existing independently admitted export and
   `hf-sync` GET-only collection.

## Honest limits

- No production approval key is generated or committed.
- No live model call, Space restart, or protected-main publication is performed
  by this lifecycle.
- Local fixture tests prove implementation behavior. They do not establish
  qualified infrastructure, independent custodian provisioning, or a completed
  live export for the current boot.
