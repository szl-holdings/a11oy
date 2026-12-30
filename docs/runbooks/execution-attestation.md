# Execution attestation for an A11oy deployment

<!-- SPDX-License-Identifier: Apache-2.0 -->

## Diagnose the failed check

The `execution-readiness` job in `hf-sync.yml` can only read a completed export
for an independently admitted run. It does not issue a challenge, sign a plan or
start model work. The collector uses a single authenticated endpoint for the export.

```
GET /api/a11oy/v1/series-a/execution-observations/exports/<run_nonce>
```

[The runtime](../../observer_runtime.py) checks the operator and tenant before
looking up the nonce. Read the collector's fixed error code before taking action.
The Actions step summary gives guidance for common export refusals. The CLI
still returns exit code 2 if the summary is unavailable. A metadata timestamp
comparison alone cannot establish that the approved credentials match.

| Code | Meaning | Next step |
|---|---|---|
| `SERIES_A_GITHUB_INVENTORY_UNAVAILABLE` or `SERIES_A_HF_INVENTORY_UNAVAILABLE` | The terminal snapshot names exactly one unavailable inventory. | Match the status digest to the manifest and check the named observation. Wait for a fresh observation before verification. |
| `SERIES_A_SINGLETON_FAILED` | The snapshot reports a canonical Space identity failure. | Reconcile the expected Space with the observed inventory before continuing. |
| `SERIES_A_ESTATE_UNAVAILABLE` | The estate observation is incomplete, stale, ambiguous or has multiple failures. | Inspect the matching public manifest. The code does not identify a single provider. |
| `SERIES_A_PERSISTENCE_UNAVAILABLE` | The storage descriptor, database, mount or journal contract failed validation. | Verify the configured database path, required mount and journal mode. |
| `SERIES_A_IDENTITY_UNAVAILABLE` | The validator rejected the source, schema or signing identity. | Recheck the exact deployed source and approved runtime identity. |
| `SERIES_A_STORE_IDENTITY_REQUIRED` | Store identity, creation time or receipt counters are invalid. | Confirm a positive receipt count no greater than the last sequence. |
| `SERIES_A_CHAIN_HEAD_INVALID` | The receipt chain head is absent or malformed. | Compare the current chain with independently retained receipts. |
| `SERIES_A_VALIDATION_UNAVAILABLE` | Validation failed outside the known refusal classes. | Investigate the exact validator revision in isolation; keep execution blocked. |
| `HF_METADATA_RATE_LIMITED` | The Hub metadata read returned HTTP 429. | Wait for the provider's quota window before a fresh verification. |
| `READ_RATE_LIMITED` | A public runtime read returned HTTP 429. | Hold verification. If this happened after collection, the export has no completed runtime check. |
| `EXPORT_RATE_LIMITED` | The authenticated export read returned HTTP 429. Export availability and operator identity remain unconfirmed. | Wait for capacity. Recheck the protected revision, boot, pins and retained admission before a later verification. |
| `EXISTING_EXPORT_CREDENTIALS_REQUIRED` | Local access settings failed validation before the export request. | Check the approved operator and tenant settings in GitHub Actions. |
| `OPERATOR_REQUIRED` | The runtime did not recognize the caller as an operator. | Compare the approved provisioning record with the GitHub and Space bindings. Tenant and export status remain unknown. |
| `EXPORT_NOT_FOUND` | The endpoint returned HTTP 404. Export existence remains unknown. | Check the deployed route and original admission record before further verification. |
| `TENANT_REQUIRED` | The tenant check failed. | Verify that the operator and the collector use the configured tenant. |
| `OPERATOR_BINDING_CHANGED` | The current operator reference differs from the original one. | Stop and verify the original tenant and admission record. |
| `EXPORT_ACCESS_DENIED` | The authenticated export request returned HTTP 401 or 403. | Check the authorized collector configuration without logging headers. |
| `OBSERVATION_EXPORT_UNAVAILABLE` | The observer found no retained export for that nonce. | Check the admission record, completion, current boot, expiry and cancellation. A healthy runtime alone cannot supply the export. |
| `OBSERVATION_CHALLENGE_EXPIRED` or `OBSERVATION_CANCELLED` | The observation cannot be reused. | Obtain a new independent admission before running again. |
| `RUNTIME_IDENTITY_CHANGED` or `STATE_MANAGER_REPLACED` | The original process or storage binding no longer holds. | Confirm the new deployment identity and obtain new admission. |
| `EXPORT_CONFLICT` | HTTP 409 supplied no recognized, safely readable reason. | Inspect the trusted operator record. Keep publication blocked. |
| `READ_RESPONSE_UNAVAILABLE` | A read failed outside the named export refusals. | Check provider stage, route and content type. The collector already waits through bounded startup conditions. |

The collector checks the live state before and after reading an export. A refusal
on the second check invalidates this collection even if the export was readable.
Keep the original observation and review the deployment identity before another
verification. A failed collection does not justify repeating the execution.

Re-running verification cannot manufacture missing evidence. A past export with
`archive_only: true` is ineligible even if its signatures remain valid.

## Compare operator settings after a refusal

From a trusted checkout with the GitHub and Hugging Face CLIs already signed
in, run `python -I -B tools/check_execution_binding_times.py`. This optional
diagnostic lists metadata for GitHub repository Actions secrets and the
canonical Space. It compares update times for the operator and tenant
separately. It does not read values, send credentials to the application,
request an export or write settings. Organization and environment overrides
are outside this comparison.

Exit 0 means both comparisons were possible. `SPACE_NEWER` or `GITHUB_NEWER`
identifies which record changed last. Even `SAME_TIMESTAMP` cannot establish
value equality. Exit 2 indicates missing or inconclusive metadata. Check
listing access, pagination and the approved provisioning record. Do not
overwrite either side based on timestamps. Verify the approved operator
binding and tenant before checking an existing export. Never replay a job
because the collector could not read it.

## Operator procedure

1. **Confirm the release window.** Keep protected main, the HF revision, and the
   serving boot stable through final verification. Confirm the runtime reports
   `RUNNING`, the writer is fenced and the independent approval and runtime
   public pins match the configuration selected before this run. Use
   [the readiness handoff](../execution-readiness.md) for release freeze and
   verification settings. Do not open a deployment window to repair a missing
   export.

2. **Verify identities.** Compare `/api/build-info` at `build.revision` and
   `/api/a11oy/v1/series-a/status` at `source_revision`, `runtime_boot_id` and
   `runtime_source_identity.hf_revision` with the independently expected source,
   boot and immutable HF revision. Health responses cannot select the expected
   pins. Stop on disagreement or a superseding main.

3. **Request the challenge through the approved operator client.** The
   [observer control routes](../execution-observer.md) require the existing
   operator and tenant credentials. Send an empty body to
   `POST /api/a11oy/v1/series-a/execution-observations/challenge`. Verify
   the signed `receipt` against the pinned runtime identity and compare its
   payload to `challenge`. Check the nonce, operator reference, source, runtime,
   boot, both key IDs and validity times. The challenge grants no approval.
   Keep credentials, challenge contents and signed artifacts out of logs.

4. **Obtain independent approval.** The authorized custodian reviews and signs
   the exact five-case plan defined by
   [the acceptance contract](../../tools/execution_acceptance.py). Bind it to
   the challenge, including the operator reference and nonce. The maximum
   validity interval is 15 minutes and must fit within the challenge. The
   request budget is five cases with zero retries. Both model-bearing cases
   require explicit model and execution limits. CI receives public pins and
   cannot grant its own approval.

5. **Run once.** The authorized operator sends the signed plan and its nonce
   to `POST /api/a11oy/v1/series-a/execution-observations/run` with the
   original credentials. The runtime burns the challenge before dispatch.
   Stop on cancellation, ambiguous completion or failure. Never replay the
   POST. Confirm completion and storage acknowledgment for the current boot.

6. **Bind the independently admitted context to CI.** The designated operator
   records `A11OY_EXECUTION_HF_REVISION`, `A11OY_EXECUTION_BOOT_ID` and
   `A11OY_EXECUTION_RUN_NONCE` through the established repository configuration
   process. Do not copy values from an untrusted export or change the approval
   authority to make evidence match.

7. **Verify the unchanged deployment before evidence expires.** Keep deployment
   and flagship publishing options off.

   ```bash
   gh workflow run hf-sync.yml --repo szl-holdings/a11oy --ref main \
     -f verify_current_deployment=true
   ```

8. **Check the final result.** Confirm passive coverage, execution evidence,
   relock, live and immutable repository parity, and terminal source
   authorization all refer to the same deployment and successful attempt.
   Verification mode skips deployment and runtime configuration. The separate
   PR check compares the protected base to an immutable HF repository and can
   pass while execution evidence is still unavailable.
