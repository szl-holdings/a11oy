# Execution attestation — how a publication becomes provable

<!-- SPDX-License-Identifier: Apache-2.0 -->

Status: operator runbook. Establishes the procedure only; it attests nothing by itself.

## Why this exists

`hf-sync` cannot finish its evidence step on its own, and this is deliberate. The
post-deploy step `Collect and verify admitted execution evidence` reads:

```
GET /api/a11oy/v1/series-a/execution-observations/exports/<run_nonce>
```

That export only exists after an execution has been admitted for that exact
nonce. The workflow does not issue challenges and does not POST executions — the
comments in `hf-sync.yml` say so explicitly (*"GET only: this does not issue a
challenge, approve a plan, dispatch POSTs"*). So a healthy deployment with a
green `/readyz` still fails here with:

```json
{"collected": false, "error": "OPERATOR_REQUIRED", "execution_authorized": false}
```

`OPERATOR_REQUIRED` is the runtime's `409 {"status": "BLOCKED", "error":
"OPERATOR_REQUIRED"}` propagated by the collector. It means *no admitted
execution exists for this nonce*, not that a credential is missing or wrong.

## Two keys, deliberately separated

| key | holder | use |
|---|---|---|
| `A11OY_CODE_ADMIN_KEY` | operator secret (repo/CI secret, never readable back) | `Authorization: Bearer …` on the observer control routes |
| approval **private** key (`approval_key_id` in `A11OY_EXECUTION_AUTHORITY_PINS_JSON`) | owner, offline | signs the plan envelope that admits an execution |

CI holds only the **public** halves (`vars.A11OY_EXECUTION_AUTHORITY_PINS_JSON`)
and verifies them; it can never produce the signature that would let it admit its
own execution. `validate_plan` in `tools/execution_acceptance.py` enforces this:
the plan must verify against the approval public key, and its `origin`,
`source_revision`, `runtime_revision`, `runtime_boot_id` and `run_nonce` must
match the runtime's own context exactly.

No GitHub API returns either private value. Secrets are write-only; there is no
read-back path, and asking for one is not a supported operation.

## Procedure

Run in an agreed window. The Space must be `RUNNING`; a run started during a
rebuild fails on the read, not on policy.

0. **Check the operator credential is current.** Compare timestamps only.
   `GET https://huggingface.co/api/spaces/SZLHOLDINGS/a11oy/secrets` lists each
   secret's name and `updatedAt`, never its value. If `A11OY_CODE_ADMIN_KEY`'s
   `updatedAt` is newer than the last-modified time of your local copy, stop:
   the local copy is stale and the challenge will return 401. Refresh it through
   the owner's credential process first. Never print, diff or transmit the value
   to do this check. (2026-12-14: a B1 run failed here because the Space secret
   rotated 2026-12-12 while the local copy dated from 2026-12-01.)

1. **Pin the source.** Note `main`'s SHA; it must not move until step 6 finishes.
   A publish whose `main` moves mid-run ends `SUPERSEDED_BY_NEWER_MAIN` and
   writes nothing — by design.

2. **Read the live context.** `GET /api/build-info` gives `revision`;
   `GET /api/a11oy/v1/series-a/status` gives `runtime_boot_id`,
   `source_revision` and a `valid_until` that is five minutes after
   `observed_at`. The evidence must be collected inside that window.

3. **Challenge.** With the admin key:

   ```bash
   curl -sS -X POST https://szlholdings-a11oy.hf.space/api/a11oy/v1/series-a/execution-observations/challenge \
     -H "Authorization: Bearer $A11OY_CODE_ADMIN_KEY" \
     -H "x-a11oy-tenant: $A11OY_CODE_TENANT"
   ```

   The body carries no payload by contract (`CHALLENGE_BODY_FORBIDDEN`). The
   response contains the nonce, `runtime_boot_id`, `plan_sha256` and
   `execution_authorized: false`.

4. **Sign the plan.** Build `szl.execution-acceptance-plan/v1` for the five
   contract cases in `execution_acceptance.CONTRACTS`, with
   `max_requests: 5`, `retries: 0`, `issued_at`/`expires_at` inside the
   challenge validity, the runtime bindings from step 2, and the
   `operator_reference` used in step 3. Sign it with the approval private key.
   The plan is worthless if any binding is reused from a previous execution.

5. **Admit the execution.** `POST .../execution-observations/run` with
   `{"plan": <signed envelope>, "run_nonce": "<nonce>"}` and the same operator
   headers. Success burns the challenge and creates the export.

6. **Publish the context to CI.** Set the repository variables
   `A11OY_EXECUTION_RUN_NONCE`, `A11OY_EXECUTION_BOOT_ID`,
   `A11OY_EXECUTION_HF_REVISION` to the values from step 3/2. `hf-sync` reads
   them through `read_execution_pins.py`.

7. **Dispatch verification.** With the deployment unchanged:

   ```bash
   gh workflow run hf-sync.yml --repo szl-holdings/a11oy --ref main \
     -f verify_current_deployment=true
   ```

   This path performs no deployment and no configuration writes. It admits the
   exact context, collects the export, writes the release manifest at `main`, and
   reconfirms protected main afterwards.

8. **Confirm parity.** A pull request's `Protected base matches immutable HF
   repository` check compares `main` with the published manifest's `git_commit`.
   It goes green when the manifest names the current `main`; until then it fails
   for every pull request, which is what blocks the merge lane.

## Failure codes and what they mean

| code | meaning | action |
|---|---|---|
| `OPERATOR_REQUIRED` | no admitted execution for this nonce | run this procedure |
| `CHALLENGE_FAILED` (HTTP 401) | the operator credential was rejected; usually a local copy older than the Space secret | stop; do not retry with the same credential; refresh it per step 0, then restart from step 1 |
| `SUPERSEDED_BY_NEWER_MAIN` | `main` advanced mid-run | re-run after the head settles; nothing was written |
| `PUBLICATION_BLOCKED_DEPLOY_WINDOW_CLOSED` | running Space, no window | pause the Space or dispatch with `open_deploy_window=true` |
| `PUBLICATION_HELD_AUTOMATIC_RELEASE_FREEZE` | `vars.A11OY_AUTOMATIC_RELEASE_FREEZE` set | clear it after verification |
| `READ_RESPONSE_UNAVAILABLE` | transient read failure during restart | retry once the Space reports `RUNNING` |

## What this runbook does not do

It does not hold, transport, print or recover any key. It does not hand CI a way
to admit its own execution. A publication that has not been attested stays
unattested — an honest BLOCKED, never a manufactured green.
