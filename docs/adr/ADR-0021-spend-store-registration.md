<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# ADR-0021: register the spend store, isolated from the process-wide write fence

- **Status:** Proposed 2026-12-29. The owner chose "keep the rest of a11oy saving" when the spend store breaks, which also approved the two-PR plan below. Both PRs are **ROADMAP** until they merge. Nothing calls the ledger in either PR, the cap stays $0 and no provider is priced, so spending stays BLOCKED.
- **Implements:** ADR-0020 rollout step 1.
- **Amends:** ADR-0001, Decision item "A store that still cannot be restored is BLOCKED" (the process-wide fence) and the list of store paths.
- **Code:**
  - PR A: the six deploy checks listed under Context, their tests, and the deploy-helper pins in `tools/check_copy_sync_lockstep.py`.
  - PR B: `a11oy_state_store.py`, `szl_spend_admission.py`, their tests and docs.

## Context

ADR-0020's ledger opens its database only through `a11oy_state_store`. Until a store named `spend` is registered, `open_default()` answers `SPEND_STORE_NOT_REGISTERED`. Registering it touches four things that a new store has never had to handle before:

1. **The write fence.** `StateStore.writable()` refuses every managed write when any store other than `gdw` is BLOCKED. `fence_reason()` and the write permit use the same rule. A store becomes BLOCKED only at boot: when none of its snapshots verify (`_restore_label`, `NO_VERIFIED_SNAPSHOT`), or when a legacy copy fails its checks (`_bootstrap_legacy`). Nothing un-blocks a store while the process runs. Registered like the others, a spend store whose snapshots fail to verify would stop receipts, council, Unay and Series A writes too.
2. **Clean handover.** `_release` takes the final snapshot with `require_complete=True`, and `_snapshot_labels` counts any BLOCKED store as incomplete, `gdw` included. So a BLOCKED spend store would turn every deploy's handover unclean, and every store would restart from its last periodic snapshot.
3. **The deploy checks.** Six checks compare the store list exactly or require a snapshot for every store. A store nothing has written has no snapshot and comes back FRESH, so it fails all six.
   - `.github/scripts/verify_canonical_a11oy.py`, `validate_state_store_status`. It requires the reported stores to equal its seven labels, each with `integrity`, `sha16` and a snapshot at most 900 s old. The configuration-handover check, the fenced-runtime admission and the readiness collector all call it.
   - `.github/scripts/await_hf_configuration_handover.py`. It requires the reported stores and the claim's origins to equal its seven labels. After a configuration restart it also requires every origin to be RESTORED.
   - `.github/scripts/admit_hf_fenced_runtime.py`. It requires every reported store to come back RESTORED.
   - `scripts/configure_hf_series_a_runtime.py`. At a release it requires the reported stores and the RELEASED HEAD's snapshots to equal `a11oy_state_store.STORES`, row by row.
   - `scripts/request_state_store_handover.py`, the operator's handover tool. It requires HEAD's snapshots to equal `a11oy_state_store.STORES`.
   - `scripts/rehearse_current_state_snapshots.py`. It requires HEAD's snapshots to equal `a11oy_state_store.STORES`.

   The first four are deploy helpers pinned by SHA-256 in `tools/check_copy_sync_lockstep.py`. `hf-sync` runs on every push to main. It runs the new commit's checks against the running (old) image before the restart and against the new image after it. The three scripts that import `a11oy_state_store` would read the new commit's eight-store list while the old image still reports seven.

   Two readers need no change. `scripts/szl_runtime_observation.py` accepts extra stores and requires each to be healthy. `szl_admit_horizon.py` scores each store by health and skips absent ages.
4. **Rollback.** `validate_head` rejects a HEAD whose snapshots or history name a label missing from the module's `STORES` (`STATE_HEAD_SNAPSHOT_INVALID`). Once HEAD names a spend snapshot, an image from before registration cannot start storage at all, and every managed write stops. PRs here are squash-merged, so reverting one combined PR would also revert the check changes. The old checks would then refuse the running image, and the rollback would stall at the deploy check.

Nothing writes the ledger until rollout step 2 calls `observe_epoch()` at boot. Until then the spend database never exists. Both snapshot paths skip a store whose file is absent and which has no entry (`signature is None`), so HEAD never names `spend`. The store can never be BLOCKED, and none of the four hazards can occur in production. They all start with step 2, so this ADR settles them first.

## Decision

Two PRs, in order. PR B merges only after the deploy run for PR A's merge has passed.

### PR A: the deploy checks accept the spend store

No runtime change: no served module, image or route changes.

- **One rule, stated in each check.** `spend` is the one optional store, of kind `sqlite`. "Core" means every other store.
  - Checks with hard-coded labels keep their seven.
  - Checks that import `a11oy_state_store` take core as `STORES` without `spend`, so the same code works before and after PR B.
  - A test pins all six checks to the same optional label and kind. After PR B it also pins them to the registered spec.
- **Store set.** A check accepts the reported stores, and HEAD's snapshot labels, only when they equal core or core plus `spend`. HEAD may name `spend` only where the reported stores include it, and the claim's origins must name the same set as the reported stores. Any other set is refused, as today.
- **Health.** Unchanged, and applied to `spend` too. Every reported store must be `health: OK`, with no `blocked_code` and no `last_error_code`. A broken spend store therefore still holds the deploy.
- **Never written.** A reported `spend` row with no snapshot must show exactly this shape, and any other mix is refused:
  - origin FRESH, `health` OK;
  - no blocked code, no last error, zero snapshot failures;
  - `sha16`, `integrity`, `last_snapshot_age_s` and `unsnapshotted_change_age_s` all null.

  Once `spend` has a snapshot, it must meet every rule the other stores meet: in `validate_state_store_status`, and row against entry at a release.
- **FRESH after a restart.** Where a check requires every origin to be RESTORED (`await_hf_configuration_handover.py`, `admit_hf_fenced_runtime.py`), `spend` may instead be FRESH. That holds only when HEAD names no spend entry, current or in history, from an epoch before the current one. FRESH means the boot had nothing to restore. A spend entry from an earlier epoch means there was something to restore, so FRESH is refused.
- **Pins.** The four pinned helpers get their new SHA-256 values in `tools/check_copy_sync_lockstep.py`, in the same PR, so the change stays visible to review.

These exceptions name `spend` alone. The seven existing stores keep exactly today's rules, so no existing gate is relaxed.

### PR B: register `spend`, isolated

- **The store.**
  - `StoreSpec("spend", "sqlite", "spend/spend_a11oy.sqlite3", ...)` joins `STORES`.
  - It has no legacy copy. Its spec names no legacy path, so seeding without a HEAD never looks for one under `/data`.
- **Isolation.**
  - The store's spec marks it isolated. A BLOCKED isolated store refuses only its own connections. `sqlite_connection` already raises `STATE_STORE_SQLITE_BLOCKED` for a BLOCKED label.
  - It does not count for `writable()`, `fence_reason()` or the write permit.
  - It does not make a release or a periodic pass incomplete. Its connections were refused for the whole boot, so nothing new can be in its file. Its last good HEAD entry carries forward as its final state, as ADR-0001 already keeps it.
  - `gdw` keeps its current behaviour exactly: it is exempt from the fence but still makes a release incomplete.
- **The ledger.** `ManagedConnections` checks its own store's health. A BLOCKED spend store answers `UNAVAILABLE: STATE_STORE_BLOCKED_SPEND`, the code `fence_reason()` would have given, for writes and in `status()`.
- **Status.** `/api/a11oy/v1/storage/status` shows a `spend` row.
- **Tests and docs.**
  - The ledger's state-store tests use the real registration instead of patching `STORES`.
  - The test that pinned the unregistered production store now pins the registered spec.
  - ADR-0001's path list and fence rule point here.
  - ADR-0020's status line says the store is registered and still unused.
  - The deploy-handover runbook lists eight stores.

### Rollback

- **Revert order.** Revert PR B before PR A. PR A's checks accept both store sets, so reverting PR B deploys cleanly. PR A alone changes no runtime.
- **Until step 2 ships**, HEAD never names `spend`, so reverting PR B is safe. HEAD's claim origins do gain a `spend` key, but `validate_head` does not check those keys.
- **From step 2 on**, the ledger writes at boot and HEAD names spend snapshots. Any image without PR B then fails `validate_head` and stops every managed write, so PR B's image becomes the oldest safe rollback target. Step 2 must repeat this note.

## Approaches considered

- **Delivery.**
  - One PR: rejected. A squash revert also reverts the checks, and the old checks refuse the running image.
  - Two PRs, checks first: chosen.
- **A broken spend store.**
  - Keep the process-wide fence: rejected by the owner. It stops receipts and council writes and adds no safety for spending, because the ledger already refuses on its own.
  - Isolate spend: chosen.
- **How to express isolation.**
  - A second hard-coded label next to `gdw`: rejected, because the rule would stay hidden in four call sites.
  - A property of the store's spec, read by the fence and both snapshot passes: chosen.
- **How the checks accept spend.**
  - Accept any extra store: rejected, because it relaxes every check.
  - Write an empty ledger at boot, so `spend` always has a snapshot: rejected, because that is a write. It would make HEAD name `spend` and end step 1's safe rollback.
  - Name `spend` as the one optional store: chosen.

## Honest limits

- **Repair is ROADMAP.** A BLOCKED spend store stays BLOCKED across restarts, because HEAD keeps naming its last good entry, and spending is refused until an operator repairs it. The repair path belongs to step 2's operator routes.
- **The checks are transitional.** They accept both store sets until step 2 makes PR B the rollback floor. Step 2 should then require `spend` in every store set. The FRESH rule stays, because it is exactly "nothing to restore".
- **An empty ledger is not held.** If the ledger starts empty after the store's first epoch, it records EPOCH without a HOLD (`_hold_reason` holds only on UNCLEAN, an unknown claim or an epoch gap). Step 2 must hold a ledger that starts empty after epoch 1 until an operator arms it, so a lost spend store can never restart spending from $0 unnoticed. Step 1 cannot reach this, because nothing writes the ledger.

## Carried to step 2

- Hold a ledger that starts empty after epoch 1 (above).
- Require `spend` in the deploy checks.
- Fix ADR-0020's deferred minors 1 and 2 before the status and verify routes ship.
- Settle whether ledger events must also be Khipu receipts that `/khipu/verify` can check.
