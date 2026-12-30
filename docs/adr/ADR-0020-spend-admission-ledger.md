<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# ADR-0020: spend admission ledger (reserve, commit, refund on a durable single-writer store)

- **Status:** Proposed 2026-12-28. The owner chose "ledger first, spending still blocked". The code is a **library only** and is **ROADMAP** in production. Nothing imports it, it serves no route, and the state store does not list it yet. `/ask` fan-out in `a11oy_v4_agent.py` stays BLOCKED.
- **Code:** `szl_spend_admission.py` (governance layer: a deny-by-default admission guard).
- **Tests:** `tests/test_spend_admission.py` (policy, reserve, closing, receipts, races) and `tests/test_spend_admission_state_store.py` (a real `StateStore` on a fake CAS dataset: unclean takeover, hold, rearm, fencing, `open_default`). All offline. They cover processes racing for the last dollars, and a real state store taken over uncleanly.
- **Related:** `szl_spend_cap.py` (in-process cap, unchanged), ADR-0001 (state store).

## Context

`a11oy_v4_agent.py` refuses every non-sovereign voter with `non-sovereign hard budget admission unavailable`. Credential presence does not qualify spend, quota or concurrency. `szl_spend_cap.py` keeps its total, lock and admission map in one process, so a restart or a second container starts from zero. Its own docstring says it is not a durable or fleet-wide cap.

A hard budget needs three things that cap lacks. It must survive restarts and deploys. Only one writer may decide at a time. Every decision needs a record.

## Decision

A new module, `szl_spend_admission.py`, keeps a spend ledger in one SQLite database. Each paid call goes through three steps:

1. **Reserve** the worst-case cost before the call. The ledger computes that cost from the operator's price for the provider and the caller's token bounds. Admission is refused when:
   - the cap would be passed;
   - the kill-file is present;
   - the provider has no price;
   - the provider already has its maximum calls open;
   - the ledger is on hold;
   - the store cannot be written.
2. **Commit** the actual cost from the provider-reported token counts. The reserved remainder returns to the budget.
3. Or close the reservation another way:
   - **Refund** it when the provider was never reached. Nothing is charged.
   - **Abandon** it when the outcome is unknown. The full reservation is charged now.

A reservation that is not closed by its deadline **expires**. It is then charged in full: a call that never reports back counts as fully spent.

This is the authorize-then-capture flow that card payments use. It is not new.

### Rules

- **Default cap is $0.** `A11OY_SPEND_LEDGER_CAP_USD` (decimal string, at most 6 decimals, 0 to 1,000,000). With the default, and with no provider priced, every reservation is refused. The cap is cumulative; there is no daily or monthly reset.
- **Prices are the operator's.** `A11OY_SPEND_LEDGER_PROVIDERS` is a JSON object. Each provider entry has five fields:
  - `usd_per_call`, `usd_per_1m_input_tokens` and `usd_per_1m_output_tokens`: decimal strings.
  - `max_concurrent`: 1 to 64.
  - `max_call_seconds`: 1 to 3600.

  An unpriced provider is refused (`PROVIDER_NOT_PRICED`). A malformed policy refuses everything (`SPEND_POLICY_INVALID`). The repository holds no model prices.
- **Money is integer micro-USD.** Costs round up. The cap rounds down. A reservation records the price it was admitted at, so a later policy change does not reprice it.
- **Overruns are recorded, not hidden.** A commit above its reservation is charged in full and flagged `overrun`. Later reservations then see less headroom.
- **Idempotent.** An `operation_id` names one call. The same id with the same payload digest, provider and bounds returns the existing reservation. Any difference is `OPERATION_REUSE_CONFLICT`. Commit, refund and abandon replay the same way.
- **One kill switch.** The ledger honours the kill-file that `szl_spend_cap.py` already uses (`SZL_SPEND_KILL_FILE`, default `/opt/alloyscape/.spend-KILL`). A stat error other than "not found" counts as engaged. Closing an existing reservation still works while the kill-file or a hold is engaged, because it records what already happened.
- **Fail closed.** Any storage error, fence or unexpected exception returns `UNAVAILABLE`. Callers must treat anything but `ADMITTED` as "do not call".

### Storage

- In production the ledger opens its database only through `a11oy_state_store.StateStore.sqlite_connection(..., write=True)`. That inherits the write permit, the handover fence and the snapshots of ADR-0001.
- Each write is one `BEGIN IMMEDIATE` transaction, so racing processes serialise on SQLite's own lock.
- The ledger requires a **fenced** writer (CAS lease, epoch at least 1). A store running `SNAPSHOT_ONLY_UNFENCED` is refused, because two containers could each admit up to the cap.
- A writer's local role cannot show a takeover it has not heard about yet. So every managed write first calls `StateStore.confirmed_writer()`, outside the write permit. That call re-reads HEAD from the dataset and the writer's own heartbeat from the bucket. A writer that has been superseded, or cannot reach the dataset, refuses with the store's code, for example `STATE_CONFIRMED_HEAD_CHANGED` or `STATE_DATASET_UNREACHABLE`.
- A database file that holds other tables but no `spend_meta` is refused (`SPEND_SCHEMA_MISMATCH`), never adopted. A write transaction that records no event is rolled back, so a refusal never creates the schema either.
- With the state store disabled (tests, local development), `A11OY_SPEND_LEDGER_DB` names a local file. That path is refused under `/data`, and refused when `A11OY_REQUIRE_PERSISTENT_STORAGE=1`.

### Hold after an unclean takeover

The state store snapshots a store 30 s after a write and every 5 min. An unclean takeover restores the latest snapshot, so anything written after it is lost (the RPO that `tests/test_state_store_handover.py` proves for GDW). For a budget that loss under-counts spend.

So the first write in each epoch records an `EPOCH` event. It also records a `HOLD` event when:
- the claim was `UNCLEAN_HANDOVER`;
- the claim kind is unknown;
- epochs were skipped since the last one the ledger saw.

The `EPOCH` and `HOLD` events record what the store reported, so they are kept even when the write that observed them is refused. `observe_epoch()` records them without any other change; rollout step 2 calls it at boot. An epoch lower than the last one recorded means the store and the ledger disagree. Every write, closings included, then answers `UNAVAILABLE: STATE_STORE_EPOCH_REGRESSED` until an operator looks.

While held, new reservations are refused (`SPEND_HELD`). An operator lifts the hold with `rearm(operator_id, reason, unrecorded_usd)`. `unrecorded_usd` books an estimate of what may have been lost. A hold persists in the ledger, so a later clean deploy does not lift it silently. The ledger does not authenticate the operator; the route that calls `rearm` must.

### Receipts

Every state change appends an event to a SHA-256 hash chain (`prev` to `digest`, genesis 64 zeros). The changes are reserve, commit, refund, abandon, expire, epoch, hold and rearm. Each event carries a DSSE envelope from `szl_dsse.sign_payload`: ECDSA-P256 when the signing key is present, otherwise an honest UNSIGNED envelope. If signing raises, the event is stored UNSIGNED with the failure named. No signature is ever fabricated.

Refusals change no state and write nothing of their own. The one exception is the `EPOCH` and `HOLD` events above, which a write records before it is refused, at most once per epoch. A flood of refused requests cannot grow the database.

`status()` and `verify()` are read paths. They open the database read-only, never create it and never sign. Each reads inside one read transaction, so a write that lands mid-read waits instead of mixing two states. `verify()` recomputes the chain and cross-checks the running totals against the reservations and the event log. It counts signatures that verify against the trust ring separately from signatures that are merely present.

## Approaches considered

1. **Extend `szl_spend_cap.py`.** Rejected: its state lives in one process. Making it durable would rewrite it, and it already serves routes with its own contract.
2. **A ledger store managed by `a11oy_state_store` (chosen).** The state store already provides durability, the single writer and the fence. AGENTS.md routes all new storage to it.
3. **An external database or a provider-side quota.** Rejected: the Space has no such service, and a provider quota gives no per-call record or concurrency limit that we control.

## Not registered with the state store yet

`a11oy_state_store.STORES` is unchanged in this step, deliberately. Registering a store changes the live `/api/a11oy/v1/storage/status` payload and the HEAD claim origins. `.github/scripts/await_hf_configuration_handover.py` and `.github/scripts/verify_canonical_a11oy.py` both compare those against an exact store list. The capture step in `hf-sync.yml` runs the new script against the old image, so registering needs a transition that accepts both lists. HEAD validation also rejects labels it does not know. Once a spend snapshot exists, an image without the label cannot boot from that HEAD. That rollback rule belongs in the same step.

Until then, `open_default()` returns `UNAVAILABLE: SPEND_STORE_NOT_REGISTERED` whenever the state store is enabled. The managed path is tested against a real `StateStore` built with an extra spec. Because HEAD validation reads the module's store list, those tests also add the label to `a11oy_state_store.STORES` for their own duration. That simulates the registration; it does not test it.

## Reserving for a provider call

Use `SpendLedger.reserve_for_call` immediately before one call. Supply a stable operation ID, a digest of the request, the provider, conservative token bounds and a positive integer `call_timeout_ms`. The caller must enforce that timeout and leave room to record the outcome. A successful decision belongs to that single invocation. Never cache it or use it twice.

The lower-level `reserve` method returns the original accounting record on an identical retry. Its `ADMITTED` status can describe an existing hold. The call method refuses this replay without touching the first caller's funds. After a fresh reservation commits, it rechecks the kill file and the remaining window. If either check fails before dispatch, it attempts a refund and propagates any failure. An expired hold remains fully charged.

Keep the independent caller, authorization and data policy checks. The new method makes no network request to a model and does not enable a route. Once a provider might have received a request, an uncertain outcome requires abandonment or expiry.

## Honest limits

- **Not live.** The ledger admits nothing in production until the wiring step below. Spending stays BLOCKED.
- **Snapshot RPO.** A hold covers an unclean takeover. A restore that falls back to an older snapshot, because the newest one failed verification, is not detected. Spend recorded after that older snapshot can be lost.
- **Late reports.** After its deadline, a reservation is charged in full. A later commit cannot lower the charge, and a later overrun above the reservation is not recorded. The caller's own hard timeout must be shorter than the deadline.
- **Wall clock.** Deadlines use the writer's wall clock. Skew between containers moves expiry by the skew.
- **Handover.** While the state store drains for a handover, commits are refused like other new writes. Those reservations expire and are charged in full.
- **Lease confirmation.** Every managed write costs two remote reads, and nothing is admitted until the writer's first heartbeat after boot. While the dataset is unreachable, closings are refused as well, so those reservations are charged in full at their deadline. Confirmation and write are not atomic: a takeover that lands between the two is not seen. A successor can only take over once the old heartbeat is older than `stale_s`.
- **False holds.** The ledger cannot see the claim of an epoch it never wrote in. So it holds after skipped epochs even when every handover was clean, until `observe_epoch()` runs at each boot (rollout step 2).
- **No periodic budget.** The cap only grows when an operator raises it.

## Rollout (ROADMAP, each a separate PR with the owner's approval)

1. Register the `spend` store, with deploy scripts that accept the old and new store lists during the transition, and the rollback note.
2. Call `observe_epoch()` at boot, so every epoch is recorded. Add operator-only routes for status and re-arm. They need operator auth, the governance gate and no-store caching, and they do not sign on GET.
3. Wire `/ask` fan-out: reserve before each non-sovereign voter, then commit from the provider's token counts, or refund or abandon. Set real prices and a non-zero cap. Mirror the change in the honest-status surfaces.
