# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added - offline claim review
- [Inspect the v26 draft](examples/claim-review/README.md) from a pinned local
  report, including the scope and axiom lists for each formula.

### Added - isolated spend storage
- Storage status gains an eighth row, `spend`. An unwritten ledger has no
  snapshot. Clients must allow this healthy FRESH row during migration.
- A blocked ledger refuses its own writes and keeps the last good snapshot.
  Unrelated stores can save and hand over. GDW retains its existing behavior.
- Registration leaves spending disabled. Roll back registration before the
  compatibility checks in #5049. Once spend snapshots exist, every rollback
  image must understand the store. See [ADR-0021](docs/adr/ADR-0021-spend-store-registration.md).

### Fixed - deploy checks accept the spend store (no runtime change)
- ADR-0021, PR A. Six deploy checks treat `spend` as the one optional store,
  of kind `sqlite`. The reported stores and HEAD's snapshots must be the seven
  existing stores, or the seven plus `spend`. The seven keep exactly today's
  rules, and any other extra store is still refused.
- A `spend` row that nothing has written must be FRESH and healthy, with every
  snapshot field null. After a restart, `spend` may come back FRESH only when
  HEAD names no spend snapshot from an earlier epoch. Otherwise the deploy
  holds.
- No runtime change: no served module, image or route changes, nothing calls
  the spend ledger, and spending stays blocked. The four pinned deploy helpers
  carry new SHA-256 pins in `tools/check_copy_sync_lockstep.py`. Registering
  the store follows in a separate PR, after this one has deployed.

### Added - Dispatch-only keyless signer for Hugging Face receipt files (no signature minted yet)
- `.github/workflows/sign-hf-receipt.yml` signs one file per manual dispatch on `main`. The
  dispatch names an `SZLHOLDINGS` repository, a full 40-character revision, a path and the
  expected sha256. `scripts/sign_hf_receipt.py` refuses any mismatch, then signs a canonical
  subject naming that location, the file hash and the workflow, using GitHub OIDC with a
  Fulcio certificate and a Rekor entry. It re-verifies the signature and the exact signed
  subject, then appends the envelope to `governance-receipts` under `attestations/hf-receipts/`.
- A signature attests only that this workflow fetched those bytes from that revision, not that
  the file's contents are true. SLSA stays L1. Outside CI the signer refuses and writes no
  placeholder. `rekor-recheck.yml` does not yet re-check `attestations/hf-receipts/`. Files in
  private repositories cannot be fetched because the workflow uses no secrets.
- Pull requests touching the signer run its 44 tests only; nothing is signed from a PR.

### Fixed - second reader refuses proposer answers that carry leaked reasoning
- A live second read on 2026-12-28 (forever-home Ollama, `kimi-k3.1-pro:cloud`, with
  `think=false`) returned Kimi's chain of thought inside the answer, wrapped in
  chat-template control tokens (`<|close|>think<|sep|><|open|>response<|sep|>`).
  Nemotron still scored that text 0.97 and the read was ADMITTED.
- `szl_second_reader` now refuses an answer that contains chat-template control
  tokens (`<|name|>`) or think tags. The result is UNAVAILABLE with reason
  `PROPOSER_REASONING_LEAKED`, and the reader is not called. The answer is never
  trimmed or spliced. Ordinary angle brackets in an answer are unaffected.

### Added - Ollama Cloud route for the Kimi and Nemotron voters (still BLOCKED through a11oy)
- The two voters also accept `OLLAMA_API_KEY`, which posts to `https://ollama.com/api/chat`
  with the plain model names, so `vote()` can reach a model from a host off the tailnet,
  such as the hosted Space. `A11OY_OLLAMA_ALLOW_CLOUD=1` is still required before any
  request on either route, and is now checked before the endpoint or key is read.
  `A11OY_OLLAMA_URL` still wins when set; a blank or malformed one is an error rather than
  a switch to the key, and the key is never sent to it. Every existing reply check applies
  on both routes. `/api/a11oy/v4/agent/ask` still returns BLOCKED for every non-sovereign
  voter: this changes only which hosts the library path can reach. No live call to
  `ollama.com` is recorded in the tree.
- Context windows are the values Ollama 0.40.11 `/api/show` reported on 2026-12-28 on the
  operator laptop (1,048,576 and 262,144) instead of unknown.

### Added - Spend admission ledger (ROADMAP, library only)
- `szl_spend_admission.py` is a durable, fail-closed spend ledger for paid
  model calls (ADR-0020): reserve the worst-case cost before a call, then
  commit the provider-reported tokens, refund, or abandon. A reservation that
  never reports back expires and is charged in full. The cap defaults to $0
  and a provider without an operator price is refused, so it admits nothing
  until an operator configures both. The kill-file that `szl_spend_cap.py`
  honours refuses new reservations here too.
- In production the ledger opens its file only through `a11oy_state_store`
  and refuses an unfenced store. Every write first re-confirms the writer's
  lease against the dataset, so a superseded or cut-off writer stops
  admitting. After an unclean takeover, an unknown claim or a skipped epoch it
  holds new reservations until an operator re-arms it with an estimate of
  what the lost writes spent. A database file that belongs to something else
  is refused, never adopted.
- Every state change appends a hash-chained event with a DSSE envelope:
  signed only when the signing key is present, otherwise honestly UNSIGNED.
  `status()` and `verify()` are read-only, never sign, and each reads one
  consistent snapshot.
- Not wired anywhere: nothing imports it, it serves no route, the spend store
  is not registered with the state store, and `/ask` fan-out stays BLOCKED.
  Tests: `tests/test_spend_admission.py` and
  `tests/test_spend_admission_state_store.py`, both in the demo-critical job.

### Added - runtime source identity recovery diagnostics
- Source identity snapshots now include a `recovery` object describing the startup
  worker state, attempts started, and the remaining admitted retry delay. This
  additive field distinguishes a rate-limit wait from exhausted or terminal
  recovery. Readers that validate exact field sets should accept the new object.
  Verification, fixed retry bounds, and execution authority remain unchanged.

### Fixed - Ollama voters name the missing cloud opt-in when unavailable
- With `A11OY_OLLAMA_URL` set and `A11OY_OLLAMA_ALLOW_CLOUD` not exactly `"1"`,
  `kimi-k3.1-pro` and `nemotron-3.5-super` were unavailable for the right
  reason but reported `token_not_present — none of ['A11OY_OLLAMA_URL'] found`,
  so `szl_second_reader` showed that text in `result["proposer"]["reason"]`.
  They now report `cloud_opt_in_absent`, naming `A11OY_OLLAMA_ALLOW_CLOUD` and
  whichever route variable is set (`A11OY_OLLAMA_URL` or `OLLAMA_API_KEY`).
  With no route variable and no opt-in, the `token_not_present` reason names
  the route variables and the opt-in; with only the opt-in set it names only
  the route variables, as before. `BaseVoter` gains an overridable `unavailable_reason()` whose default is the
  old text. Reasons name variables, never their values. The voters stay
  unavailable and send no request; the public agent route remains BLOCKED.

### Fixed - second reader sends only PUBLIC and INTERNAL text to a model
- `szl_second_reader` gated text with the Colang flows and the codename scan
  but never classified its sensitivity, so a SECRET or RESTRICTED prompt
  reached both voters (2 requests each, with stub voters). The prompt, and
  the exact text sent to the reader, must now be rated PUBLIC or INTERNAL by
  `szl_governance_gateway.classify`, the allow-list the local Atelier route
  applies. Anything else, or a classifier failure, is BLOCKED with no model
  request and still mints a receipt. A caller's `declared` class can only
  raise the rating. The classifier is a keyword list and can miss sensitive
  text. The no-route test now scans every tracked Python file.

### Fixed - second reader uses the registered Ollama voter IDs
- `szl_second_reader` defaulted to `kimi-k3.1-pro-ollama` and
  `nemotron-3.5-super-ollama`, the ids of szl-holdings/a11oy#4964, which was
  closed without merging before #4965 merged. The defaults are now
  `kimi-k3.1-pro` and `nemotron-3.5-super`, the ids szl-holdings/a11oy#4962
  registered. The operator must configure A11OY_OLLAMA_URL and explicitly
  allow cloud calls with A11OY_OLLAMA_ALLOW_CLOUD=1. A URL alone leaves both
  voters unavailable. The public agent route remains blocked. The reader
  rejects aliases of the proposer model, missing model identities and requests
  outside the prompt or token limits. The credential-free test clears the
  credentials declared by the registered voters.

### Added - Kimi K3.1 Pro and Nemotron 3.5 Super voters (BLOCKED through a11oy)
- Two catalogue voters, `kimi-k3.1-pro` and `nemotron-3.5-super`, call an operator's Ollama
  server (`A11OY_OLLAMA_URL`) for `kimi-k3.1-pro:cloud` and `nemotron-3.5-super:cloud`.
  `/api/a11oy/v4/agent/ask` still returns BLOCKED for every non-sovereign voter, so through
  a11oy they are BLOCKED; calling `vote()` directly is an operator-side library path. The
  hosted Space joins no tailnet, so a tailnet-only endpoint is UNAVAILABLE there. No live run
  is recorded in the tree.
- The reply is bounded while it streams (1,000,000 bytes, checked against `Content-Length`
  first), must not be compressed, must finish within 120 s in total, and is not sent through
  proxy variables. Redirects, other models' replies, duplicate JSON keys, non-final replies
  (`done` not true), empty answers and answers cut off at the token budget are errors, not
  votes. Error reasons clip upstream text.
- `tests/test_ollama_voters.py` runs in the demo-critical job.

### Fixed - one unreachable GPU node no longer hides every Frontier capability
- A reachability sweep with one dead node takes about 7 s, and the manifest waited
  for it, so `/healthz` (2.5 s budget) returned `HEALTH_PROBE_DEADLINE` with no
  capability evidence at all. The compute tile now waits at most 1.5 s, then says
  UNAVAILABLE with `reachability sweep in progress`; the other tiles keep their
  evidence. One sweep per inventory runs in the background, and the first read
  after it finishes recomposes the page. No old or partial node data is served,
  and every readiness predicate is unchanged.

### Fixed - restraint canary records why its one POST was refused
- A wrong operator key, a missing operator key and an unavailable signer all ended
  as `HTTP_RESPONSE_REJECTED`, because the status check ran before the refusal body
  was read. The result now adds `post_refusal` with the HTTP status and one fixed
  reason, or `UNCLASSIFIED`. The error code, `post_effect`, the single-POST rule and
  every readiness predicate are unchanged.

### Fixed - Solo Green Merge lane reads the check inventory again when it moves mid-read
- GitHub can report a different `total_count` between two pages of the exact-head
  check-run listing while checks are still being created. The lane ended that run
  with a hold, and the pull request stayed unmerged until something triggered the
  lane again. It now discards the partial read, waits one poll interval and reads
  the inventory again inside the same bounded loop. Admission is unchanged: a
  complete, consistent inventory in which every check is completed and green, zero
  unresolved threads and a `--match-head-commit` merge. A failed peer check still
  holds, and an inventory that never settles ends as a timeout.
- `tests/test_solo_green_merge_admission.py` gains three cases for this and now
  runs in the demo-critical job of `tests.yml`; no workflow ran it before.

### Added - Khipu audit-trail export and an advisory second reader (ROADMAP, library only)
- `szl_khipu_aat.py` exports a Khipu receipt chain as Agent Audit Trail
  records (draft-sharif-agent-audit-trail-11, an individual Internet-Draft,
  not an RFC), with `prev_hash` as SHA-256 over RFC 8785 canonical JSON, a
  synthesized `session_start` genesis and a `session_end` close record. It
  re-walks the Khipu chain first and returns BLOCKED with no records on any
  break. Records are UNSIGNED at trust level L0 and `post_execution`; the
  export lists what it does not claim, including EU AI Act Article 12
  automatic recording. `verify_records` re-checks the chain offline.
- `szl_second_reader.py` runs one model's answer past a second model. Input
  and answer both clear the deterministic doctrine gate; the reader scores
  checks fixed before the answer exists; only its numbers feed the locked
  geometric-mean admit, capped at the 0.97 trust ceiling. The result is
  advisory, never ALLOW, and every outcome mints a Khipu receipt. Default
  voters are Kimi K3.1 Pro and Nemotron 3.5 Super from #4962. Without an
  operator endpoint and explicit cloud opt-in, the result is UNAVAILABLE.
  No route serves either module.

### Added - `/healthz` names the last known blocked frontier tiles beside a missed probe
- When the frontier probe misses the 2.5 s health budget, the response is
  unchanged: `rollup.frontier` is `unavailable` with `HEALTH_PROBE_DEADLINE`,
  `frontier-probe-unavailable` is a service blocker, and
  `operational_readiness` is `UNAVAILABLE` with no frontier evidence.
- `rollup.frontier.last_known` is added beside it for diagnosis only
  (`scope` `DIAGNOSTIC_ONLY`, `readiness_asserted` false). It lists the names
  of the tiles that were blocked when the manifest was last composed, with
  `composed_at` and `age_seconds` measured from that composition time. It
  never lists a ready tile or a count. It is present only when the previous
  completed frontier read was NOT_READY and was composed at most 90 s ago; a
  failed, cancelled, READY or unusable read clears it.

### Fixed - Finance Space preserves upstream 429 and readiness cooldown
- The public Finance projection treated an upstream HTTP 429 as
  `CANONICAL_SOURCE_UNAVAILABLE` because `_finance_get` only admitted
  200/403/404/422/503. Shared Hugging Face Space egress can receive A11oy's
  sliding-window 429 even when an independent anonymous GET of
  `/api/a11oy/v1/finance/contract` is 200.
- Finance now returns 429 `CANONICAL_SOURCE_RATE_LIMITED` on data routes,
  keeps `/readyz` at 503 with `upstream.http_status` 429, honors bounded
  `Retry-After` / reset hints, and withholds further upstream reads during
  the cooldown. Last-good contract evidence is diagnostic only and does not
  make `/readyz` ready. `/healthz` remains process liveness.

### Fixed - restore the SPA front door in the runtime image
- Drop `COPY index.html szl-holo-v2.css szl-holo-v2.js ./static/`. It overwrote
  `static/index.html` — the shell that `INDEX_HTML` and the `/*` history fallback
  serve for every deep client route — with the root landing page. The root CSS and
  JS were byte-identical duplicates of `console/assets/*` and are only referenced
  as `/assets/szl-holo-v2.*`, so the static-root copies were never requested.
- Restore `RUNTIME_LAYER_BUDGET` to 118 and remove `SPA_WIRE_COPY_ADDITIONS`. The
  Space deploy set is derived from Dockerfile COPY sources in the pinned reusable
  controller, which carries no hand-maintained required-file list.
- This re-applies #4396, which #4344 silently reverted, and keeps #4344's
  `solo-green-merge` peer-selection repair.

### Changed - public Hugging Face inventory, 2026-12-10
- Record two public test datasets (`szl-armor-deterministic-null-fixtures` and
  `szl-eval-harness-contamination-fixtures`) and classify the `szl-cosmos-holo`
  Space as inventory only under the existing keep policy.
- Refresh card digests for `cosmos3-nano-vlm-forge-run2` and `training-ledger`
  and regenerate the stage matrix, public documents and pretraining projection.
  This snapshot records 137 models, 178 datasets, 84 Spaces including the
  organization profile, and 14 native kernels. It grants no release authority.

### Changed - reviewed public inventory refresh: receiptagent governed revision (third) and five new spaces classified
- The governed model `SZLHOLDINGS/SZL-Khipu-1.5B` also advanced its public
  revision during this refresh window (second-brain navigator profile tensor
  replay repository; observed 2026-12-09); the same source review records the
  new exact governed revision in the tracked manifest.


- Cures the reopened "HF Ecosystem manifest drift" INVALID (issue #1282,
  reopened 2026-12-09T04:19:20Z against protected source a450f4ae): the
  governed model `SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent` advanced its
  public revision on the Hub again (observed 2026-12-09T02:19:44Z;
  `86c8da07ced80a33fba53e7547dd84e63a28b33b` becomes
  `f5c82c43546c72f3e0c70fa6c89bce87ef448bae`). This source review records
  the new exact governed revision in the tracked manifest; the rolling
  refresh lane's GOVERNED_REVISION_PREFLIGHT stop is the designed
  source-review demand, satisfied here.
- Five new public static Spaces, first observed 2026-12-08/09
  (`SZLHOLDINGS/commander-bridge`, `SZLHOLDINGS/estate-ops-dashboard`,
  `SZLHOLDINGS/estate-release-heatmap`, `SZLHOLDINGS/leanproof-heatmap`,
  `SZLHOLDINGS/trace-receipts`), are classified `INVENTORY_ONLY` /
  `governedKeep: false` / disposition `FOLD` with policySource
  `docs/series-a/hf-space-keep-list.yaml`, mirroring the conservative
  classification of every unlisted Space. The keep-list is unchanged and no
  new keepers were added. The public-estate alignment test list is extended
  to cover the new Spaces.
- `docs/huggingface-ecosystem-manifest.json` is regenerated and committed
  (observedAt 2026-12-09): 137 models (46 new public models published by the
  estate's training lanes since the prior snapshot), 176 datasets (new:
  `commander-bridge`, `lutar-lean`, `szl-frontier-receipts-holo`,
  `szl-solvability-margins`), 83 Spaces (new: the five classified above),
  and 14 kernels. Lockstep consumers are regenerated together: the ecosystem
  stage matrix, the three public-estate Markdown projections, and the model
  pretraining snapshot. The model inference support source
  (`docs/model-inference-support.json`) is extended with bounded anonymous
  public metadata reads to cover the 46 newly published public models
  (dated record: `docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-12-09.md`).
  The
  collector `--check` is CURRENT against the live Hub, the renderer
  `--check` gates pass, and the offline admission suites pass against the
  committed snapshot.

### Changed - reviewed public inventory refresh: receiptagent governed revision and szl-cosmos classification

- Cures the standing "HF Ecosystem manifest drift" INVALID (issue #1282): the
  governed model `SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent` advanced its public
  revision on the Hub (observed 2026-12-07T01:05:50Z; `5ed71aa42605ae31bf51402f1263440b0cc38ba3`
  becomes `86c8da07ced80a33fba53e7547dd84e63a28b33b`, cardSemanticSha256
  `9ab1e57655e21ff1ee85cc6736a877e87a5b087882f7248226942e7e1e4f90b2`). This
  source review records the new exact governed revision in the tracked
  manifest; the rolling refresh lane's GOVERNED_REVISION_PREFLIGHT stop is the
  designed source-review demand, satisfied here.
- `SZLHOLDINGS/szl-cosmos`, a public docker Space first observed 2026-12-06,
  is classified `INVENTORY_ONLY` / `governedKeep: false` / disposition `FOLD`
  with policySource `docs/series-a/hf-space-keep-list.yaml`, mirroring the
  conservative classification of every unlisted Space. The keep-list is
  unchanged and no new keepers were added. The public-estate alignment test
  list is extended to cover the new Space.
- `docs/huggingface-ecosystem-manifest.json` is regenerated and committed at
  2026-12-07T22:06:42Z: 91 models, 172 datasets (new:
  `SZLHOLDINGS/szl-evidence-schemas`), 78 Spaces (new: `szl-cosmos`), and 14
  kernels. Lockstep consumers are regenerated together: the ecosystem stage
  matrix, the three public-estate Markdown projections, and the model
  pretraining snapshot. The collector `--check` is CURRENT against the live
  Hub, the renderer `--check` gates pass, and the offline admission suites
  pass against the committed snapshot.

### Changed - refresh the tracked public inventory snapshot (2026-12-01, second pass)

- Regenerated `docs/huggingface-ecosystem-manifest.json` from the anonymous
  collector at 12:20:31Z UTC on 1 December 2026. Public counts are unchanged
  (79 models, 173 datasets, 76 Spaces, 14 kernels); the snapshot refresh
  records the observed public evidence that advanced after the 05:48:56Z
  pass: card/tag updates on `SZL-Khipu-1.5B-abstain`,
  `a11oy-code-r1-candidate`, `szl-receiptagent-qwen35-0.8b-v2-merged`,
  `david-leads-data`, `szl-brand-campaign`, `szl-marketing-1-1`, and
  `szl-seismic-review`. No repositories were added or removed, no new
  keepers were added, and the public-estate contract required no edits.
- The lockstep generated consumers were regenerated together: the ecosystem
  stage matrix, the model pretraining snapshot, and the three public-estate
  Markdown projections. `scripts/render_public_estate_alignment.py --check`,
  the stage-matrix and projection checks, the catalog check (79 of 79), and
  the public-estate alignment suite all pass against the committed snapshot.

### Changed - public Hugging Face inventory snapshot (2026-12-01)

- Regenerated `docs/huggingface-ecosystem-manifest.json` from the official
  anonymous collector (`scripts/audit_huggingface_ecosystem.py`) at
  05:48:56Z UTC on 1 December 2026. Public counts are now 79 models,
  173 datasets, 76 Spaces (75 listed Spaces plus the reserved
  `SZLHOLDINGS/README` org card), and 14 kernels. Six public model
  repositories are in the anonymous public API again or newly created and
  are added to the inventory: `SZL-Forge-1.5B-ReceiptAgent`,
  `SZL-Khipu-1.5B`, and `brain-navigator-r2` (each previously HTTP 401
  unauthenticated and removed on 26 November; publicly listed again),
  plus `anatomy-tutor-r1`, `oac-ops-health-v2`, and
  `oac-system-health-v1` (new). One dataset was added
  (`szl-second-brain-holo-card`) and one is no longer publicly listed
  (`szl-seismic-review-state`). The governed model `szl-lambda-gate`
  advanced its public revision (content and card change observed
  2026-12-01T04:57:33Z); the snapshot records the new exact revision.
  Space classifications are unchanged: no new keepers were added and the
  public-estate contract required no edits.
- `docs/model-inference-support.json` was regenerated through the
  reviewed eligibility audit path (`--bootstrap-audit` then `--refresh`):
  the six new model IDs received source-reviewed rows assessed from public
  metadata only (four `adapter_bundle` rows and two `non_provider_artifact`
  rows; all six report empty provider mappings, and the three with prior
  InferenceSupport discussions keep their recorded requests), while the
  73 existing assessments and requests were carried forward verbatim and
  their provider observations re-read live (79 of 79 clean); the three
  re-entered repositories' retired-model prior discussions (11056, 12781,
  12782) leave the unmatched list and are recorded in their model rows
  again. The dated source-review record is
  `docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-12-01.md`. Derived
  views (stage matrix, org cards, pre-training projection) were
  regenerated in lockstep. Routing, qualification, promotion, and
  deployment authority stay false for every row.

### Changed - public Hugging Face inventory snapshot (2026-11-26)

- Regenerated `docs/huggingface-ecosystem-manifest.json` from the official
  anonymous collector (`scripts/audit_huggingface_ecosystem.py`) at
  9:51:54 PM ET on 26 November 2026. Public counts are now 72 models,
  174 datasets, 76 Spaces (75 listed Spaces plus the reserved
  `SZLHOLDINGS/README` org card), and 14 kernels. Datasets, Spaces and
  kernels are unchanged in membership; 35 public models were added and
  three previously tracked models are no longer in the anonymous public
  API (`SZL-Forge-1.5B-ReceiptAgent`, `SZL-Khipu-1.5B`,
  `brain-navigator-r2`; each returned HTTP 401 unauthenticated). No
  keepers were added. Space classifications and the non-public treatment
  of `SZLHOLDINGS/immune` were already on `main` and are unchanged.
  Derived views (stage matrix, org cards, pre-training projection) were
  regenerated. `docs/model-inference-support.json` was not rewritten;
  inventory coverage for the new and removed model IDs still needs source
  review.

### Fixed - storage block names a rejected provider credential

- The public GDW storage block (`/api/a11oy/healthz` rollup, `/readyz`, GDW
  health) now reports `error_code` `STORAGE_CREDENTIAL_REJECTED` for a provider
  HTTP 401 and `STORAGE_ACCESS_FORBIDDEN` for a 403, instead of the transport
  class name. An explicit failure code still takes precedence. Readiness
  semantics are unchanged: the block still answers 503.

### Changed - compute-pool receipt ingest and khipu-os verify (breaking for some callers)

- `POST /api/a11oy/v1/compute-pool/receipts` now refuses, with HTTP 422
  "receipt outside freshness window", any receipt whose `observed_at` is more
  than 30 s ahead of the server clock or older than the freshness window.
  Nothing is stored. Migration: a minter that re-posts old envelopes, or runs
  with a skewed clock, must re-mint with a current `observed_at`.
- `GET /khipu-os/verify` no longer mints a signed receipt per request. It now
  returns `receipt: null` and `recorded: false`. Migration: a caller that read
  the receipt from this GET must stop relying on it; verification results are
  unchanged.
- Optional `A11OY_POOL_RECEIPT_TRUST_ROOTS` adds pool attester keys bound to
  named nodes. Unset, behaviour is unchanged. No second node is claimed live.

### Fixed - energy frontier tiles can become ready from real evidence

- The Energy operator tile required a billable `measured_jobs` count that no NVML
  host window can produce, and the Energy provenance tile was hard-coded
  unsatisfied with no production writer. Both now gate on the runtime-verifiable
  subset: a job bracketed by a verified NVML counter window, MEASURED only within
  the `BOUNDED_METER_WINDOW` scope and, for the operator, only while the latest
  window is younger than `A11OY_ENERGY_WINDOW_MAX_AGE_S` (default 900 s). Billable
  per-job energy keeps its own label and stays unavailable without exclusive
  attribution. Both counts are process-local and restart at zero.
- The operator's completed-job stream appends hash-bound v2 entries to the energy
  provenance chain, so a label cannot be promoted after append. Only jobs the
  operator dispatched to its configured GPU nodes are recorded, and they carry no
  joules estimate. v1 entries keep their encoding; the chain is bounded, and
  entries are verified as they are evicted so tampering stays detected.
- The operator reports a bounded `lung_probe` reason per node (no URL, host or
  credential) and retries its lung-gated autostart (`A11OY_ENERGY_AUTOSTART_RETRY_S`,
  default 300 s). An operator's explicit stop holds the retry off. The retry
  thread is stopped at app shutdown. A retry still probing a lung finishes that
  probe but cannot start the loop on its own; until it returns, another start in
  the same process answers `start_in_progress` and is decided by that probe.
- Contract: `docs/frontier-readiness-contract.md`, "Energy readiness: the
  bounded-window scope". Gotcha: `KNOWN_GOTCHAS.md` section 10.

### Added - admit horizon: when an admitted claim lapses, and through which evidence

- `szl_admit_horizon` (governance layer, stdlib, read-only, no route) analyses
  an evidence DAG under the locked admit rule from `szl_verify_nine`. Per claim
  it reports the margin over tau, each evidence item's admit floor, an exact
  additive attribution of the score deficit, and the lapse horizon under
  declared exponential decay or hard expiry. Horizons are MODELED projections.
- Claims are gated deny-by-default: a parent admits only if every child claim
  admits. Withdrawing evidence is a veto (score 0), never removal and
  renormalisation.
- Undeclared freshness makes a horizon UNKNOWN, never infinite. Bound to the
  live `/api/a11oy/v1/storage/status` payload, the storage horizon is UNKNOWN
  because the payload publishes no lease staleness bound; the declared-only
  upper bound is each store's own `alert_after_s` deadline.
- The module signs nothing and mints no receipt. Prior art is cited in its
  docstring; only the binding to the locked contract is SZL's.

### Fixed - honesty wall UNKNOWN label and console Ask & Act badge

- The honesty wall no longer reports VIOLATED for a sovereign node that is
  reachable but unverified. GET /api/a11oy/v1/llm/sovereign/health labels that
  state UNKNOWN, which is in the public-estate contract truthVocabulary, so every
  honest-label vocabulary copy now lists it. UNKNOWN counts only as the whole
  label value: free text that merely contains the word stays VIOLATED.
- Label changes in the frontier-index catalog, and in /api/a11oy/v1/status and
  /api/a11oy/v1/whatsnew/feed, which copy its labels verbatim:
  - router moves from MODELED to UNKNOWN, taken from the unprobed sovereign
    sub-node on /api/a11oy/v1/llm/router/status. This is a weaker claim, not an
    upgrade.
  - sovereign, only while the node is reachable but unverified (the live case),
    moves from ROADMAP (/api/a11oy/v1/energy/sovereign) to UNKNOWN, the node's
    own label on /api/a11oy/v1/llm/sovereign/health. Otherwise it is unchanged
    from before: UNAVAILABLE when the node refuses, ROADMAP when the health
    probe times out. Neither case claims LIVE or MEASURED.
- The console Ask & Act badge drops its LIVE token and reads GDW UNAVAILABLE,
  EXECUTION ROADMAP, DRAFT ONLY, matching the console tab liveness check.

### Fixed - governed CPU lab operator integration

- The authenticated CPU form at /command-centre#cpu-work now uses the pinned
  governed v3 inference contract. The existing Atelier request body is unchanged;
  successful responses carry PROPOSAL, UNSIGNED_LOCAL, grounding-required and
  no-action-authority metadata, plus validated public source handles.
  ABSTAIN, REVIEW and BLOCKED remain explicit non-answer outcomes.
- Migration: replace legacy POST /api/a11oy/v1/khipu/chat and the brainserve
  generation/probe routes with POST /api/a11oy/v1/atelier/cpu-lab/turn, using
  operator authentication and a fresh acknowledgment for the exact PUBLIC prompt.
  Retired generation routes return HTTP 410. Khipu status and brainserve metadata
  reads do not generate, sign, forward prompts or probe the retired service.
  The old Khipu voter remains discoverable but unavailable.
- Provider calls enforce absolute I/O deadlines, bounded response/error bodies,
  exact declared success status and no POST address replay after uncertain outcomes.
  The CPU form has a 90-second allowance and displays bounded contract reason codes.
- The historical fabrication evaluator is explicitly unavailable (exit 2) until
  qualified for the governed contract. Its scheduled failure gate remains strict;
  unavailability no longer passes as a skip or creates a fabricated-model finding.
  See docs/reviews/model-serving-closure-2026-11-16.md for evidence and limits.


### Fixed - source-pinned Lean snapshot labels

- Retained Yachay source and evidence docs now cite the historical authority
  snapshot at `c7c0ba17` with its measurement timestamp, rather than calling
  752/160 a live census.
- The legacy `doctrine_locked.live_regen` and `putnam_green` fields are now null.
  Explicit integrations should read `lean_snapshot`, including its historical
  status and `current_head_verified: false`.
- Yachay remains unmounted and absent from the production image; no chat route
  is activated by this correction. Current HEAD proof counts remain unverified.

### Added - serve the estate-trained lora adapter as the `lora` effort

- The governed inference edge (`cloudflare/a11oy-governed-inference-worker.mjs`)
  now accepts `effort: "lora"`, serving the Salad-trained
  `szl-lora-mistral7b-quant-v1` adapter (Workers AI finetune
  `21892cd9-b4ca-4032-8058-280835c0402a`) through the existing `szl-router`
  AI Gateway binding. Proposal-only authority is unchanged: no tools, no
  execution; receipts label `SZL_TRAINED_LORA_ADAPTER_ON_CLOUDFLARE` and
  record the finetune id + adapter repository; `owned_model_served` stays
  `false` (the adapter is not the Khipu GGUF). Lora requests omit
  `reasoning_effort`/`store` (unsupported by the mistral LoRA base). The
  public contract and health surfaces list the new effort.

### Changed - declare the four 2026-11-14 Spaces in the public-estate contract

- Four public Spaces first observed in the committed 2026-11-14T04:09:48Z
  manifest (52 Spaces) had no classification rows in
  `static/shared/public-estate-contract.v1.json`, so the gated public-inventory
  preflight failed closed (`SOURCE_REVIEW_REQUIRED`). They are now declared:
  `SZLHOLDINGS/khipu-playground`, `SZLHOLDINGS/szl-bench-suite`, and
  `SZLHOLDINGS/szl-marketing` follow the standard `INVENTORY_ONLY` / `FOLD`
  row their peers use; the reserved organization card `SZLHOLDINGS/README` is
  declared `INVENTORY_ONLY` / `ORG_CARD` exactly as the validator and the
  `org_card:` keep-policy line already require. The keep-list file is
  unchanged and no Space visibility was changed on the Hub.
- The three public-estate Markdown projections in `docs/generated/` are
  regenerated in lockstep (52 Spaces, 138 model repositories, 68 datasets,
  14 kernels as of 2026-11-14T04:09:48Z), including the reserved
  organization-card sentence and the new alignment receipt. The stage matrix
  is already current and is unchanged.
- The public-estate alignment test lists are extended to cover the four
  Spaces, and the reserved org-card test now asserts the observed state
  instead of a synthetic rehearsal. The contract version stays `1.0.2`:
  additive classification rows do not change the contract schema.

### Changed - classify szl-receipts-chain and refresh the public inventory

- `SZLHOLDINGS/szl-receipts-chain`, a public docker demo Space first observed at
  2026-11-11T15:49:44Z, is classified `INVENTORY_ONLY` / `FOLD` in
  `static/shared/public-estate-contract.v1.json`, following the classification
  pattern its 33 peer Spaces already use. The keep-list file is unchanged; the
  policy already treats non-keepers as FOLD. No Space visibility was changed on
  the Hub.
- `docs/huggingface-ecosystem-manifest.json` is regenerated and committed at
  2026-11-11T16:54:31Z with 90 models, 65 datasets, 48 Spaces, and 14 kernels,
  with its lockstep generated consumers regenerated together: the stage matrix,
  the three public-estate Markdown projections, and the model pretraining
  snapshot. `SZLHOLDINGS/physics-master-v1-candidate` advanced to revision
  `9118c9e2ea577bf5abd91b13ed3f8cf6235d653e` (checkpoint content, provider
  mapping still empty); its catalog row keeps the revision it was observed at.
  This closes the two drift items recorded in issue #1282.
- The public-estate alignment test lists are extended to cover the new Space.
  The contract version stays `1.0.2`: the 2026-11-10 classification batch added
  20 rows under the same version, and additive classification rows do not
  change the contract schema.

### Changed - public inventory regeneration, 2026-11-11, and catalog coverage

- `docs/huggingface-ecosystem-manifest.json` is regenerated and committed at
  2026-11-11T15:08:20Z with 90 models, 65 datasets, 47 Spaces, and 14 kernels.
  The lockstep generated consumers are regenerated together: the stage matrix,
  the three public-estate Markdown projections, and the model pretraining
  snapshot. `scripts/render_public_estate_alignment.py` passes against the
  committed contract: the 20 Spaces it declares are present and every public
  Space is classified. `SZLHOLDINGS/immune-lattice` and
  `SZLHOLDINGS/salad-worker-smoke` are absent from the measured Hub inventory,
  so the earlier blockers they caused are resolved at the Hub level.
- `docs/model-inference-support.json` lists 90 model-namespace repositories.
  The 2 added on 2026-11-11 come from the committed regeneration and are
  HTTP 200 empty `inferenceProviderMapping` observations
  (`NO_PROVIDER_MAPPING`). `SZLHOLDINGS/abstention-v2-candidate` is an
  `adapter_bundle` row by its recursive revision file list, and
  `SZLHOLDINGS/physics-master-v1-candidate` is a `non_provider_artifact` row.
  Both returned HTTP 404 for `README.md` at their revision root. Routing,
  qualification, promotion, and deployment authority stay false. All live
  revisions match the committed regeneration. The 90 catalog ids equal its
  model ids, so `scripts/collect_model_inference_support.py --check` exits 0.
  The dated record is
  `docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-11-11.md`.

### Changed - model inference catalog coverage, 2026-11-10 gap

- `docs/model-inference-support.json` lists 88 model-namespace repositories.
  The 14 added on 2026-11-10 come from two local inventory regenerations
  (2026-11-10T11:13:26Z for 12 rows, 2026-11-10T17:55:29Z for
  `SZLHOLDINGS/a11oy-code-r1-candidate` and
  `SZLHOLDINGS/hatun-24-doctrine-math-r1-candidate`) and are HTTP 200 empty
  `inferenceProviderMapping` observations (`NO_PROVIDER_MAPPING`). The last two
  are `adapter_bundle` rows by revision file names. `SZLHOLDINGS/szl-brain`
  returned HTTP 404 for `README.md` at its observed revision. Routing,
  qualification, promotion, and deployment authority stay false. The inventory
  file was not changed. All 14 live revisions match the regeneration each row
  was read against. The 88 catalog ids equal the later regeneration's model ids,
  so `scripts/collect_model_inference_support.py --check` exits 0 against it.
  A local run of the reviewed public-inventory refresh still stops earlier, at
  `scripts/render_public_estate_alignment.py`, because the Space
  `SZLHOLDINGS/immune-lattice` is public and has no contract classification
  (BLOCKED; owner decision).

### Changed - model inference catalog coverage

- `docs/model-inference-support.json` lists the 74 public model-namespace
  repositories from the 2026-11-06 inventory. The 33 repositories added on
  2026-11-07 are HTTP 200 empty `inferenceProviderMapping` observations
  (`NO_PROVIDER_MAPPING`). Routing, qualification, promotion, and deployment
  authority stay false. The inventory file was not changed. Four live revisions
  differ from that inventory snapshot.

### Fixed - model pretraining snapshot lockstep digest

- The 2026-11-14 manifest refresh (#3394) committed
  `docs/huggingface-ecosystem-manifest.json` without regenerating its lockstep
  `routers/data/model-pretraining-snapshot.json` projection, so the projection
  still embedded the previous manifest digest and only 90 of the observed
  models, and the container feature contract check "model API and source
  declarations" failed closed for every pull request. The projection is
  regenerated with the sanctioned generator
  `scripts/build_model_pretraining_projection.py --write` (the same step
  `public-inventory-refresh.yml` runs) and now embeds the current manifest
  digest with all 138 observed models. No provider, Hub, or Space state was
  mutated.

### Fixed - development URI parser dependency

- Resolve Ajv's development-only `fast-uri` dependency to 3.1.9 in both npm
  and pnpm lockfiles, addressing the host, scheme, path-equivalence, and suffix
  reference advisories
  [GHSA-wjr9-j795-jxcr](https://github.com/advisories/GHSA-wjr9-j795-jxcr),
  [GHSA-w74x-v6f9-j3xg](https://github.com/advisories/GHSA-w74x-v6f9-j3xg),
  [GHSA-xhq7-xmqj-769h](https://github.com/advisories/GHSA-xhq7-xmqj-769h), and
  [GHSA-333x-w4r6-6crp](https://github.com/advisories/GHSA-333x-w4r6-6crp).
  Keep Ajv and the application runtime unchanged.

### Fixed - Rosie cross-link receipt verification

- Separate receipt observation from schema-, role-, identity-, and digest-bound
  verification. Only validated digest leaves enter cross-link Merkle roots;
  unverified attestation claims are stripped from retained receipt evidence.
- Use `chain_observed` for remote receipt presence. `chain_verified` now stays
  false until both receipt digests and cryptographic signatures are verified.

### Fixed - Windows PowerShell authorization helper

- Keep Cloudflare authorization prompts compatible with Windows PowerShell 5.1
  when cloned or downloaded without a UTF-8 BOM. Validate both Windows bootstrap
  scripts with the native parser without executing installation, secret writes
  or deployment.

### Fixed - root test-tooling minimatch dependency

- Resolve the root Jest discovery and coverage tooling through `glob` 14.0.3
  and `minimatch` 11.0.3 in both npm and pnpm lockfiles, addressing
  [GHSA-g3hv-75wg-m249](https://github.com/advisories/GHSA-g3hv-75wg-m249).
  Keep the existing Jest/ts-jest versions, tests, and coverage configuration.
- Include the pinned `glob` major in its override selector so CI's npm 10
  resolver accepts the same patched dependency tree during `npm ci`.

### Fixed - meter authentication preflight

- Include the meter HMAC client mapping in the secret registry. An inference
  bearer alone no longer hides missing meter credentials from the energy
  preflight. Configuration presence does not establish measured execution.
### Fixed - lean health signer diagnostics

- Label the legacy signer fields on `/api/health` and `/api/a11oy/v1/health`
  as unevaluated liveness sentinels, and expose the same cached `signing_state`
  as `/healthz`. Reads do not load keys, sign receipts, or grant readiness.

### Fixed - release-train repair deploy window

- The manual estate release-train repair can now forward the operator's
  maintenance window to hf-sync through a new `open_deploy_window` input. It
  defaults to false, and nothing opens it automatically. With the window
  closed, the repair still fails, now with `DEPLOY_WINDOW_CLOSED` instead of
  a generic missing or skipped completion job.

### Added - read-only current state snapshot rehearsal

- Verify the seven snapshots named by the current v2 HEAD in scratch.
  The Space keeps running. A pass does not admit restore, deployment, or
  execution, and it does not repair a failed snapshot.

### Fixed - code receipt verification binding

- Bind code-receipt verification to the authenticated chain prefix and its
  terminal event. Report chain integrity, signature validity, and payload
  binding separately; missing verifiers keep the composite result false.

### Fixed - state store shutdown preservation

- Await the existing state-store final snapshot and lease release during ASGI
  shutdown, before Uvicorn re-raises a termination signal. Other cleanup failures
  cannot skip this finalizer; the outer runtime cleanup remains a fallback.

### Fixed - atomic inbound replication replay

- Commit the foreign receipt index and local mirror wrapper together, so an
  exact replay uses the existing wrapper after a restart. Validate bounded
  historical backfill and refuse corrupt history or conflicting origin bytes.
- Update only the canonical Khipu-LMDB vendor entries using immutable per-file
  revisions. The full strict vendor gate still checks every manifest entry.
- Keep outbound replication disabled by default. This source repair does not
  qualify provider persistence or sender recovery; see
  [the replication integration receipt](docs/replication-origin-index-20261017.md).

### Added - bounded operator observations

- Add a GET-only preflight and explicitly admitted three-case HTTP runner with
  a durable intent journal, fixed payloads, no retries, and source checks.
- Add an offline artifact/nonce/source/semantic verifier. Model execution stays
  blocked; unsigned scoped observations do not clear the five required release
  contracts or modify the passive readiness probe.

### Changed - Python command-centre presentation

- Render the existing command-centre routes from escaped Python components
  and the canonical public ownership contract. Keep existing guarded browser
  actions; this is a Python-rendered core, not a conversion of every frontend.
  Ayllu remains inventory-only with a planned logical fold, not a completed
  migration or a promoted production service.
- Add source-bound, local mobile/desktop browser verification and a free-first
  production roadmap. Presentation checks do not qualify live model execution,
  independent receipt verification or whole-product production readiness.

### Fixed - governed-loop completion evidence

- Report orchestration and model completion separately. Preserve generation
  and evaluation evidence from every retry in the receipt chain, and reject
  missing, modeled, denied, mismatched or malformed completion evidence.
  Completion remains upstream-reported and unverified; no model qualification,
  provider-budget enforcement or production acceptance is implied.

### Fixed - storage error recovery evidence

- Track unresolved storage failures per operation and store. Clear only the
  matching confirmed recovery, preserve a bounded per-component diagnostic
  history, and retain failures through unrelated successes or missing source
  data. Status reads remain available while provider I/O is stalled.
- Keep the existing fenced-writer, snapshot-integrity, freshness and terminal
  failure requirements. This runtime source repair does not establish a live
  deployment or durability qualification.

### Changed - native identity on the substrate card

- Render the approved SZL Orbit artwork at 40 px with attribution on the
  substrate payload card. Its original source/evidence, no-weight status,
  license metadata and publication checks remain intact. This source change
  does not establish a new Hub publication or model capability.

### Fixed - civilian UI Tailwind compatibility

- Restore forced-colors focus outlines and tooltip transform origins using
  Tailwind 4-compatible utilities. Keep the existing UI behavior and evidence
  labels, and align class merging with the installed framework while preserving
  the current selector-parser security override.
- Rebuild the served civilian assets with exact dependency-only doctrine
  exceptions and payload hashes. Add generated-CSS negative guards and isolated
  browser contracts; hosted and production qualification remain separate checks.

### Added - materials retrospective/OOD and discovery evaluator (R09, not wired)

- Add `szl_materials_eval.py`, a stdlib-only, read-only evaluator for sealed
  materials prediction records. It rejects NaN, infinity, bool, integers
  beyond 2**53, unit mismatches and identifiers padded with whitespace. It
  reports id, group, material_id and reduced-composition leakage across
  splits (groups and material ids compare case-insensitively, in the
  per-group table too). The leakage report names the splits it was given:
  without both train and test records it reads UNKNOWN, never
  NO_LEAKAGE_DETECTED. Missing predictions stay in coverage and are never
  dropped. Regression error comes with per-group support. Discovery
  metrics need an `e_above_hull` target, follow the task's declared
  threshold and missing-prediction policy, and every ratio with a zero
  denominator reads UNDEFINED. Acceleration is `random_budget /
  model_budget`. A competitor comparison is admissible only with equal
  conditions and no known or unknown training overlap; relaxed inputs are
  noted in the output.
- `evaluate()` returns SAMPLE, UNKNOWN or BLOCKED, and never PASS
  or MEASURED: provenance digests are format-checked, not recomputed. A
  missing or malformed hash or license gives UNKNOWN, and so does a
  placeholder from a fixed screen: license words such as `unknown`, `TODO`
  or `NOASSERTION`, a license with no letter or digit, a digest that repeats
  with a period of 32 characters or fewer, the digest of empty input, or
  one digest reused across artifacts. Other stubs can pass the screen and
  still reach SAMPLE, which never claims verified provenance. A bundle
  without both train and test records is UNKNOWN, with metrics still
  reported. The module fits no model, runs no benchmark, makes no discovery
  claim, and is not imported by `serve.py` or any route. Tests:
  `tests/test_materials_eval_r09.py`, synthetic fixtures only. Reject unknown
  element symbols and non-exact competitor budgets; scale MAE/RMSE arithmetic
  so representable large metrics do not overflow intermediate sums or squares.

### Fixed - private backup qualification

- Recognize verified fallback backup copies using their exact capture-local
  paths and manifest-bound copy mode; malformed or mixed references still fail
  closed. Add a manual, read-only historical recovery rehearsal that leaves the
  running Space untouched and publishes only a bounded status. Historical
  success does not admit a current restore or deployment and does not qualify
  continuity of later acknowledged writes.

### Fixed - RAG status evidence scope

- The passive RAG status route labels a stored index `cached`, not `live`, and
  explicitly separates configured corpus entries from source freshness and
  complete corpus coverage. Missing indexes remain `unavailable`; reads do not
  build an index, refresh sources, or mint receipts. Existing generation and
  build timestamps remain unchanged.

### Added - source-bound Platform candidate preview

- Serve the reviewed Platform A11oy static candidate beneath the isolated
  `/preview/platform-a11oy/` prefix. The Python router owns the complete HTTP
  and WebSocket namespace before prior dynamic routes: GET and HEAD serve only
  the exact build, assets and reviewed deep links, other HTTP methods return 405,
  and WebSocket handshakes close before acceptance. Missing assets and path
  traversal fail closed.
- Bind the candidate to an exact Platform revision and per-file digest manifest.
  Path-scoped content security policy sources confine scripts and styles to the
  candidate prefix on the product and Space origins; other browser fetch classes
  cannot reach the live homepage or `/api/*` routes. Response headers label every
  page `CANDIDATE_DEMO` and prevent search indexing.
  The preview does not establish production operation, authentication, durable
  execution, deployment qualification or customer evidence.
- Verify the deployed POST rejection at the application boundary. Live probes
  show Hugging Face Envoy terminating OPTIONS before the Space application on
  candidate, API and nonexistent paths, so live verification does not mislabel
  that provider response as candidate ownership; the local assembled-app suite
  still verifies the router's OPTIONS 405.
- Run both live candidate probes inside the existing read-only readiness job,
  without a Hugging Face provider token. The deploy guard byte-binds that job,
  its helper closure, the canonical target/origin, the exact deploy and relock
  authority scopes, and inherited workflow context. Repository Python entrypoints
  in token-bearing deployment jobs run in isolated mode.
- Preserve digest-bound GET and HEAD responses through the existing navigation
  middleware, reject cyclic roots and FIFO files without blocking startup, and
  verify the bare prefix, trailing-slash route, explicit index, reviewed deep
  link, exact unknown-route body, and every manifest asset at both live origins.
- Extend the bundle-integrity guard to recognize Vite's static backtick dynamic
  imports, so omitting the reviewed `/security-agents` lazy chunk fails CI.

### Fixed - payload manifest input validation

- Reject missing or non-directory payload roots before creating or verifying a
  manifest, preserving any existing output. An existing empty directory remains
  valid. Manifest write and verification commands now report output paths outside
  the working directory without raising an error after successful work.

### Added - exact-source Finance projection witness

- Build the seven Finance runtime files and their separate projection manifest
  from the canonical source before provider mutation. Require exact bytes at one
  immutable Hub revision, including configuration, before existing publication
  qualification can pass; retain the existing functional and runtime gates.
- Reject redirects, late results and malformed evidence. Keep authorization
  denials terminal, preserve the legacy artifact manifest without treating it as
  current attestation, and add isolated negative contracts to native Finance CI.
  This source contract does not establish signatures, deployment or live readiness.

### Fixed - PAC-Bayes certification inputs validated before any receipt

- Validate every `/materials/certify` input before a Khipu receipt can be
  minted: `n` must be a JSON integer (no truncation of `1000.9`, no coercion of
  `true` or `"1000"`) with `8 <= n <= 2**53`, `empirical_risk` in `[0,1]`, `kl`
  finite and `>= 0`, `delta` in `(0,1)`, and every value finite. A rejected
  request answers HTTP 400 with the reason and emits nothing; previously a
  `kl = NaN` request minted a receipt and then failed to serialize.
- Accept only the normalized dimensionless-loss label
  `"normalized risk (dimensionless, [0,1])"` as `risk_units`; a caller label such
  as `eV/atom` no longer flows into the signed `certificate_text`. The bound is a
  statement about a loss in `[0,1]`.
- Reject a `delta` so small that the complexity term `2*sqrt(n)/delta` overflows
  IEEE-754 double precision (below about `3.1e-308` for `n = 8`, `3.5e-307` for
  `n = 1000`, `1.1e-300` for `n = 2**53`): HTTP 400 naming the smallest
  admissible `delta` for that `n`, no receipt. With that check every input the
  validator accepts yields a finite bound from the shared formula; the
  non-finite-bound and `json.dumps(allow_nan=False)` guards stay as defence in
  depth (500, no receipt) against a formula module that changes under this caller.
- Validate the caller labels that are copied into the signed receipt: `model`
  must be a non-blank printable string of at most 128 characters (objects,
  arrays, booleans, numbers and control characters are rejected rather than
  receipted) and `family`/`preset` must name a preset. A body carries either the
  four explicit inputs or a preset, never both: stray or invalid explicit keys
  beside a preset are a 400 instead of being silently ignored, and explicit
  values are no longer receipted under a preset's name. Unknown keys are ignored
  and never receipted. Rejection errors echo at most 60 characters of a caller
  value.
- Describe the bound as the Maurer (2004) form of the McAllester PAC-Bayes bound
  evaluated in closed form in IEEE-754 double precision; the wire and the source
  no longer call the computation exact, and the certificate's probability
  statement is tied to repeated i.i.d. samples from a fixed data-generating
  distribution. Preset vectors and their bound values are unchanged bit for bit.
  `szl_formulas.pac_bayes_mcallester` is untouched.
- Migration note (public API change): `GET /api/a11oy/v1/materials/certify` and
  `GET /v1/materials/certify`, with or without query parameters, now answer
  HTTP 405 with a JSON usage body and `Allow: POST`; they used to resolve query
  inputs and mint a receipt on a read path. Use `POST` with a JSON body, or the
  read-only `GET .../materials/certify/presets`. The stricter `POST` contract
  also rejects bodies that mix a preset with explicit keys and non-string
  `model`/`family`/`preset` values, and the `inputs.family` field of an
  explicit-input response is now always `null`. The CI wiring for
  `tests/test_materials_certify_inputs.py` is a follow-up on the materials
  governance job.

### Fixed - materials calibration bound to the served predictor; unknown hull evidence never favorable

- `_Calibrator.conformal_radius` in `szl_materials_predict` returns `math.inf`
  when the split-conformal rank `ceil((n+1)(1-alpha))` exceeds `n` instead of
  substituting `max|z|` for the quantile. `predict_property` then abstains:
  verdict `RED`, `value_eV_atom` and `interval95_eV_atom` `null`, refusal
  `calibration set too small for a finite split-conformal interval`. The served
  calibrator is `n=52`, rank `k=51`, so no current output changes; `alpha`
  outside `(0, 1)` (or a bool or string) now raises `ValueError`.
- `convex_hull_distance` reports `competing_phases` (embedded phases in the same
  binary system at a composition other than the query) and
  `same_composition_phases_excluded`. With zero competing phases it returns
  `applicable: false` with a reason, `delta_hull_eV_atom: null`, and the
  energy relative to the elemental endpoints under the informational key
  `delta_vs_elements_eV_atom`. A non-binary query also carries
  `delta_hull_eV_atom: null` (the old mismatched `delta_hull` key is gone).
- `GREEN` now requires a checked hull (`applicable` and a finite delta). An
  inapplicable or missing hull yields `YELLOW` with the gate reason
  `hull gate not applicable - plausibility unverified (...)` and a Lambda hull
  factor of `0.2`; responses and receipts carry `hull_checked`.
- A `calibration_artifact` (`szl.materials.calibration_artifact/v1`) is built
  at fit time and returned on `POST /materials/predict`, on
  `GET /materials/health` once built, and (compact) inside the receipt:
  `predictor_hash` (sha256 over the fitted standardizer, every member's
  coefficients and the fit config), `data_hash` (embedded sample),
  `calibration_state_hash` (actual scores, diagnostic CDF, count and alpha), protocol
  and split ids, `score_definition`, `alpha`, `n_calibration`, `rank_k`,
  `unbounded`, `radius_abs_z`, `evaluation_provenance`. The pure helper
  `validate_calibration_artifact` checks the actual calibrator and current data,
  including exact metadata types and count/rank/radius/boundedness consistency.
  Changed scores (even below the displayed radius precision), a changed alpha,
  malformed or missing metadata, and stale predictor/data bindings fail closed
  before artifact indexing or receipt construction (HTTP 500, nothing signed
  or ledgered). Unvalidated artifacts are not echoed in that error response.
  These hashes establish internal consistency, not authenticity or statistical
  validity; in-sample calibration does not confer a split-conformal guarantee.
- Honest wording (option A, no served number changes): the model is a
  "5-member bootstrap ridge (linear) ensemble"; the deep ensemble UQ pattern
  (Lakshminarayanan et al. 2017) is cited as prior art, not claimed. Served
  intervals are described as the symmetric split-conformal |z| radius from an
  in-sample calibrator; the isotonic CDF fit is labelled a diagnostic and the
  unused "~95% isotonic" claim is removed. The existing CV coverage (0.9619 on
  420 held-out predictions, 60 split trials, 52 unique materials) keeps its
  value and gains a protocol label stating it evaluates split models, not the
  served pair. A serving-protocol held-out coverage (fit plus in-sample
  calibration on the kept records, 60 trials holding out 7 of 52, seed 4321;
  0.9333 on 420 predictions when measured locally) is computed in memory at
  build time and reported beside it as `serving_protocol_coverage` with its
  own protocol label. Both are labelled MEASURED in-memory at build time,
  deterministic and ephemeral.

#### Migration - materials demo preset and verdict semantics (public API change)

- `POST {"demo": "green"}` now predicts Fe2O3 (`{"Fe": 2, "O": 3}`; GREEN,
  two embedded competing Fe-O phases, `delta_hull_eV_atom` about -0.211)
  instead of MgO. MgO stays reachable as an explicit composition and answers
  `YELLOW` with the hull-not-applicable reason: it is the only embedded Mg-O
  phase, so its hull cannot be checked. Its value and interval are unchanged.
- Every binary whose system has no other embedded phase (for example Al2O3,
  CaO, NaCl) and every non-binary composition now answers `YELLOW` at best,
  never `GREEN`. Verdict headers (`x-szl-materials-verdict`) follow.
- `convex_hull_gate` always carries `applicable`, `competing_phases` and
  `delta_hull_eV_atom` (`null` unless applicable); consumers reading the old
  non-binary key `delta_hull` must switch to `delta_hull_eV_atom`.
- `calibration` blocks gain `interval_method`, `measured_coverage_protocol`,
  `uncalibrated_coverage_protocol`, `serving_protocol_coverage`,
  `serving_protocol_coverage_n`, `serving_protocol_coverage_protocol`,
  `coverage_measurement`, `coverage_note` and `unique_materials`; existing keys
  keep their names and values. `measured_coverage` is `null` with a `NOT_RUN`
  `coverage_note` only when the split protocol cannot run (too few records).

### Fixed - governed materials predictor inputs and inert read paths

- Reject malformed `composition` counts in `szl_materials_predict` (NaN,
  infinities, booleans, negative counts, integer overflow, an empty or
  non-object composition, a non-positive total) before any model fit. Such
  requests answer HTTP 400 `{ok:false, error, honesty}` with no fit, no
  signature, no receipt and no ledger write. An exact zero count is dropped as
  an absent species. Responses and receipts now carry the sanitized counts,
  never the raw request object. The unknown-element out-of-distribution
  refusal keeps its RED verdict and its receipt.
- Validate `property` and `options` before the first-use fit (`sign` must be a
  boolean; `radius_m` and `energy_j` must be finite and positive), and fail
  closed, signing and ledgering nothing, if a response or receipt payload would
  not serialize as strict JSON.
- `GET /materials/health` no longer fits the surrogate on first use. Until the
  first `POST /materials/predict` it reports
  `calibration: {state: "NOT_BUILT", note: "health never fits; built on first POST /predict"}`
  and stays `ok: true` / HTTP 200, so the engine-status skeleton probe is
  unchanged.
- The materials page summary poll (`loadCards`, every 12 s per open tab) probes
  `GET /materials/certify/presets`, which emits nothing, instead of posting a
  PAC-Bayes certificate that minted one Khipu receipt per tick. The explicit
  Certify button still posts `/materials/certify`.

#### Migration - `/materials/predict` is POST-only (public API change)

- `GET /api/a11oy/v1/materials/predict` and `GET /v1/materials/predict` now
  answer HTTP 405 with `Allow: POST` and a JSON usage body. They used to run the
  `green` demo and sign a receipt on a read path. Send `POST {"demo": "green"}`
  (or a `composition`) instead; `GET /materials/health` remains the read-only
  status route.
- An empty, non-JSON or non-object POST body now answers HTTP 400
  `supply {composition} or {demo}` instead of silently running the `green` demo.
- Negative element counts are rejected (HTTP 400) instead of being dropped.

### Fixed - additive, parent-bound A11oy model payload publication

- Replace the existing publisher's separate prune/upload operations with one
  explicit-parent additive commit to the fixed model repository. Default to a
  read-only plan, retain the existing BOM and provider attributes byte for byte,
  and reject other unmanaged paths before mutation.
- Require current signed canonical source and exact existing-stager closure,
  then verify every resulting file at the immutable Hub commit. Keep existing
  workflow and local CLI entry points, credentials and qualification gates.

### Changed - governed benchmark dataset card

- Add the shared SZL mark, source links and visible evidence labels to the
  canonical dataset card. Preserve its original metadata and technical body,
  sample/reference boundary, benchmark data and existing publication gates.

### Changed - model-namespace payload card presentation

- Add the shared SZL mark, Command Lab and source links, software artifact type,
  and visible qualification limits to the A11oy payload card. Preserve its complete
  original metadata and technical body; retain the existing manual payload writer
  and all deployment, doctrine and publication gates.

### Changed - source-owned Hugging Face card presentation

- Lead the A11oy card with the shared SZL mark, clear exploration and build paths,
  and visible capability limits. Preserve all original front matter and technical
  documentation within an expandable source section. The canonical publisher and
  runtime qualification rules are unchanged.
- Apply the same presentation to the existing generated Terra, Sentra, Counsel
  and Finance cards, retaining exact prior card metadata and evidence.

### Added - provider support observations in the model catalog
- Record public provider mappings and actual support-request evidence for every
  model-namespace repository in the source inventory. Keep immutable assessment
  notes, artifact types, prior discussions, and verified submissions separate.
- Expose the same dated source through model intelligence and its estate/Series A
  records. Expired or failed provider observations report unavailable; support
  requests never grant routing, qualification, promotion, or deployment authority.
- Add a bounded anonymous metadata collector and strict offline identity checks.

### Fixed - estate retrieval lifecycle and shared source parity
- Initialize the bounded estate seed index through the deployment lifecycle and
  reuse verified generations. Public retrieval reads the published index without
  creating storage, loading a model, or signing; missing indexes remain unavailable.
- Recognize the runtime's optional public GitHub reader and report repository
  counts from indexed sources. Keep receipt creation on the operator-gated estate
  query route, and bind the shared retrieval/auth files to the matching peer PR.
- Run the RAG, Ayllu, and route contracts with a hashed dependency extension in CI.
- Use fully durable rollback journaling so retrieval never creates WAL sidecars.
  Legacy WAL indexes stay unavailable until an explicit lifecycle/operator write
  migrates them; readers may delay writer commits within the existing busy timeout.

### Fixed - typed Brain frontier research metadata
- Accept the two source-bound, operator-reviewed forum summaries and bounded
  arXiv/Crossref metadata captures from Second Brain. Validate the exact metadata
  projection, source identity, capture digest, and review-only authority.
- Distinguish metadata SHA-256 revisions from Git commits in the public instrument.
  Keep its 72 handles, 61 formula handles, seven reserved repositories, and the
  existing limits on public content and execution authority.

### Fixed - complete public Hugging Face namespace inventory
- Count native kernel repositories in their own namespace, alongside models,
  datasets and Spaces. A shared name in two namespaces remains two repositories,
  and the counts do not imply unique projects, trained models or readiness.
- Use anonymous, origin-bound, bounded pagination for the canonical collector,
  retain the public README Space, and carry the predicate through source refresh
  and the profile release contract.

### Fixed - frontier health app observation
- Pass the registered application to the frontier health manifest so its governance
  rollup reads that process's restraint observation. Missing signer readiness,
  unverified receipts, and placeholder signatures continue to block readiness.
- Use the manifest's app-aware cache directly so a cached health verdict cannot
  outlive the manifest's signer readiness and identity recheck.

### Fixed - proof HTML provider injection admission
- Add a read-only default Cloudflare RUM audit for the exact `a11oy.net` property.
  A separate manual apply requires the previous settings hash, permits one
  `auto_install: false` update, and verifies preservation by provider readback.
  Exact public proof delivery remains a separate verification gate.

### Fixed - offline receipt verification boundaries
- Restore browser-local DSSE P-256 verification against a supplied public key,
  with exact decoded payload bytes and an optional independently supplied digest.
- Keep signer trust and parent-chain evidence separate from signature validity;
  online verification remains explicit and uses the deployment's runtime keys.
- Bound inputs and online requests, and invalidate results when inputs change.

### Added - Foundation Confirmation trial workbench handoff
- `/research/confirmation/workbench` redirects only to the separate synthetic CPU
  model workbench. The Frontier research block links fresh exploratory trials,
  explains on-demand availability and temporary receipt retention, and preserves
  the frozen registered experiment's FAILED result.
- Retain that exact qualified laboratory in both governed Space lifecycle policies,
  so consolidation does not privatize the advertised workbench. Other inventory-only
  and unknown Spaces keep their existing pause/private policy.

### Fixed - evaluation results require governed selected-model execution
- Live evaluation now uses the existing canonical router after governance and
  binds the selected registry model, eligible plan, provider and completion.
  Expected answers and scoring rules remain outside generation. Failed or
  unavailable calls have no model score; partial coverage is explicit.
- Explicit modeled runs exercise only the reference pipeline. Unsupported
  harness profiles fail closed, and a failed sovereign call cannot return a
  reference answer. Blocking transport runs off the serving event loop.
- Per-case receipt evidence binds governance and generation digests. This
  software contract is not model qualification or a live-provider witness.

### Fixed - passive readiness JSON contracts
- Passive readiness now separates transport reachability from successful health
  and research JSON contracts. Missing routes, HTML responses, invalid payloads,
  failed refreshes, and expired cached observations cannot count as ready.
  This check does not grant operational authority or validate research claims.

### Fixed - command release qualification
- Make Command v2 own its response with no-store/no-transform; verify actual
  middleware composition preserves its bytes without changing legacy pages.
- Restore the command quarantine marker and test canonical origin, redirects,
  and embedded replacements without rejecting ordinary provider links.
- Keep a local reduced-motion fallback and run the full command origin/read-only
  regressions. Add an opt-in, exact-source public browser witness with fixed GET
  allowlists, redirect rejection, desktop/mobile inspection and retained evidence.

### Fixed - consistent public Space HTTP diagnostics
- Preserve and close HTTP error responses without reading or returning their
  bodies. Application reachability requires a 2xx response with either transport
  adapter; provider RUNNING metadata cannot override a failed application probe.
- Keep existing retry, circuit and cache policy. Retained status lets its
  nontransient rejection and transient retry rules classify errors correctly.
- Include the existing inventory regressions in the required backend check,
  alongside its previous targets. HTTP metadata does not diagnose an upstream
  cause or qualify every application feature.

### Added - experimental software lab discovery
- TypeSafe Triage is linked from the product landing and listed separately under
  `software_labs` in `/api/a11oy/v1/experimental/index`. Its source contract is
  Python deterministic triage with `model_loaded=false`, promotion HOLD, and
  runtime NOT_PROBED on this surface. Current version and source binding are
  linked through the lab's `/readyz` contract. The theorem counts are preserved.

### Fixed - read-only agent health and grounded operator health answers
- Agent-loop health reads an explicit signer capability without creating a
  signature. Missing or failed capability observations remain `UNAVAILABLE`.
- Operator health questions on GET and POST cite the current health rollup,
  including reported dependencies and degradation reasons. A missing report
  returns `UNAVAILABLE` evidence with a `DEGRADED` envelope; an overall health
  observation does not assert individual model or tool readiness.

### Fixed - root dependency security closure
- Pin the root npm and pnpm brace-expansion resolutions to the reviewed patched
  version 5.0.12 and regenerate both package-manager locks with install scripts
  disabled.
- Pin the compatible fast-uri 3.x resolution to 3.1.8 across npm and pnpm,
  including the conditional selector, closing the percent-encoded uppercase
  host normalization advisory GHSA-hrr3-gc8f-f4qj.
- Extend dependency-policy regressions to reject affected, prerelease or missing
  locked resolutions and verify the actually installed Ajv parser's parse,
  normalize and equal behavior. Separate RAE1 tooling changes remain outside
  this root dependency repair.

### Added - command observation context
- `/command-v2` adds read-only source inspection, explicit refresh, per-source
  60-second client expiry and truthful missing-value states. Existing backend
  contracts and action authorization remain unchanged.
- Uses local, hash-verified KANCHAY operator styles. The loopback preview labels
  synthetic software QA and rejects all writes.

### Fixed - receipt-record count and read-only pcai/run
- `GET /api/a11oy/v1/pcai/run` no longer appends a MODELED probe to the
  `szl.lake.receipt/v1` chain and reports `receipt_minted: false`. Records
  already on the append-only chain stay: they are included in `receipt_records`
  and broken out as `modeled_probe_records`.
- `/api/a11oy/v1/org/overview` replaces `thesis_stats.signed_receipts` with
  `receipt_records` (hash-chained record count), `dsse_sig_bytes_records`
  (records whose DSSE envelope stores base64 signature bytes; counted, not
  verified) and `modeled_probe_records` (legacy GET probes). The front-door
  chain panel shows the split.

### Added - canonical Finance source workbench and advisory analytics
- Sixteen bounded market-data adapters serve source-bound observations from
  A11oy. The existing Finance Space projects only public canonical reads and
  stateless v2 calculations; owner-only feeds require the canonical access gate.
- Add `/api/a11oy/v1/finance/analytics/v2/{signals,quote,portfolio,receipts}`
  and `/api/finance/v2` Space equivalents, composing the exact reviewed
  vertical-services math component. Outputs are modeled, advisory and paper-only;
  receipts are unsigned integrity evidence. Existing routes stay available.
- The existing flagship publisher supports explicit Finance-only publication
  after an exact-main canonical computation preflight. See
  [release boundaries](docs/FINANCE_RELEASE_BOUNDARIES.md) for endpoint methods,
  source binding, synthetic and provider lanes, and release verification.

### Fixed - DEV-A readiness source wrappers
- Treasury rates on real-estate pulse/deal and SEC full-text on ownership
  use the existing public-source normalizer. Cold failures remain
  `UNAVAILABLE` with an observation clock; cached values retain their
  original source timestamp. The `SIMULATED` forecast and its fallback
  are unchanged. Registered-route fixtures cover cold, cached, and live inputs.
  Source repair is not a claim that deployment or estate alignment passed.

### Added - explicit governed SZL Router consumer
- `POST /api/a11oy/v1/govern/infer` accepts `effort: szl-router` after the
  existing governance gates. The services adapter verifies the pinned source,
  completion hash receipt, request binding, and provider attempt. Gateway errors
  and refusals return without fallback; default engine selection is unchanged.
  Configuration admission, unsigned integrity, and unavailable energy remain
  distinct from live inference and deployment evidence. See
  [the operator runbook](docs/SZL_ROUTER_INTEGRATION.md).

### Fixed - landing source has one kernel writer
- `a11oy_landing.html` no longer paints `#nv-kernel` as `locked-8`, adds
  `.is-live`, or writes `read live · N/3 endpoints`. Those fields stay with
  `/static/landing-honest-bind.js`. Surfaces / spectrum / policy / digest /
  verdict remain in the inline instrument. HTTP success is not readiness.
  Does not stamp LIVE. Λ = Conjecture 1.

### Added - Unify flock ledger on /unify
- GET `/unify` and GET `/a11oy/unify` are the product Unify flock tab. KEEP is
  the five FLOCK doors. Four stragglers sink into a11oy `/console`. First paint
  never LIVE/RUNNING/PASS. winner=null. proven_trust=false. Does not create
  Space SZLHOLDINGS/unify. Hub write stays off in-repo.

### Changed - Spaces KEEP is five FLOCK doors
- `/spaces` tiles KEEP=live dots for a11oy, killinchu, immune, lyte, and
  vertical-services. FOLD and UNIFY rows are destination ledger only. Health
  still degrades honestly. RECORD remains a11oy.net/spaces.json.

### Changed - five-space operator cited as a Bound package
- `/five-space` is cited in Bound packages (`#bound`) and the footer, same class
  as `/lyte`. Console surface strip lists the bind. Primary nav unchanged. Not a
  fifth flagship. Does not replace `/console`. N1–N25 landing copy no longer
  says blanket Honesty LIVE.

### Fixed - N1–N25 post-merge runtime and evidence relock
- The N1–N25 module is copied into the canonical runtime image, every
  receipt and catalog row preserves its per-organ evidence class, and
  public copy no longer describes simulated or modeled organs as a
  blanket LIVE capability. Focused safety, denial, and integrity tests
  are included. The router schema regression now matches the existing
  truthful MODELED tier-display contract.

### Added - public Command Center BIND on /command
- `/command` is a 0-CDN public SPA (receipt lake, proof lab, estate, investor,
  developer). Pathname routing under `/command/*`. Does not replace `/console`.
  Not a landing card. Not a second flagship. Product door stays Products /
  Catalog / Proof. `/command-center` 307s to `/command`. Proof stays on
  a11oy.net. Λ = Conjecture 1. Estate labels are SOFTWARE/REPORTED. Range
  circuit SAT is local MEASURED. Never a11oy.com.

### Added - five-space operator BIND on /five-space
- `/five-space` is a 0-CDN BIND hologram of Command · Loop · Queue · Memory · Ledger.
  Status from `/api/a11oy/v1/five-space/{healthz,status}`. First paint CONNECTING.
  STRUCTURAL-ONLY, SAMPLE loop, UNSIGNED-honest receipts. Energy UNAVAILABLE.
  sovereign=false. Does not replace `/console`. Not a Vite dump onto the flagship.
  Not a second flagship. Not a production certificate. Lasting RECORD is
  `https://a11oy.net/five-space/`. Λ = Conjecture 1. Never a11oy.com.

### Changed - Hub Spaces public cut is 7 KEEP
- `GET /spaces` is the operator desk for the MEASURED Hub cut: 7 public
  keepers, not the historical 26-tile registry. Inventory health compares
  that KEEP set to the public Hugging Face Spaces API (README excluded).
- Folded Spaces are PAUSED+PRIVATE on Hub. Legacy `/spaces/<slug>` 307s to
  existing product (`a-11-oy.com`) and proof (`a11oy.net`) destinations from
  https://a11oy.net/spaces.json. `/verify` is not cloned. Killinchu-named
  resources stay off the proof front door. Occupancy stays UNAVAILABLE.
  Energy-attested-runs remains `8/8 SIMULATED`. Forge lab stays SNAPSHOT —
  not a trainer, not Serve Studio. Λ = Conjecture 1.
- This is not a second Command Center. `/console` stays the operator body.

### Changed - IMMUNE command-center lattice on /immune
- `/immune` is now a 0-CDN cinematic command-center HUD: canvas lattice globe
  (drag to orbit), live kernel/field/organ chips, inspect-to-verdict, gates,
  and decision feed — bound only to same-origin `/api/a11oy/v1/immune/*`.
- Honesty contract unchanged: first paint CONNECTING, failed probe UNAVAILABLE,
  never fabricates LIVE or PASS. Channel A/B embeds stay operator-initiated.
  Hunt / isolate / deceive — never strike people. Λ = Conjecture 1.
  This tab cites the lattice; it is not a second COP.

### Fixed - readiness honesty relock
- The readiness harness now admits truthful `SAMPLE`, `DEGRADED`, and
  `MODELED` endpoint classes only where their source contracts explicitly
  declare them. Mixed live KEV enrichment is canonicalized to one `live`
  source label while preserving field-level detail. No operational traffic,
  customer event, runtime receipt, or built RAG index is inferred.

### Fixed - live UI stale product names
- Remaining flagship web/src copy no longer presents KORA, LUMINA, or
  PARAGON as current products (Intelligence / Briefing / Defense).
  Vendor datasets already landed in #1416 from platform@de08cf8e.
  	ools/lexicon_gate.py bans stay. Organs/sentra remain a separate hole.
  Lambda = Conjecture 1.

### Fixed - finance feed omits unofficial Yahoo misses
- `/api/a11oy/v1/vert/finance/feed` no longer emits Yahoo v8 rows whose
  freshness is `unavailable` or missing `fetched_at`. Official Polygon
  SPY remains required. Last-good unofficial cache is `cached` with
  `age_s`. Failed fetches still stamp observation-time `fetched_at` on
  the internal envelope so other surfaces stay clock-honest. Probe
  `allowLabels` are unchanged.

### Added - Series A holographic models + kernels estate
- Command Center first-fold and a dedicated `/estate` surface bind
  the public SZL model and kernel inventory as KANCHAY holographic cards
  (void `#080c14`, proof `#3af4c8`, lattice `#5b8dee`, gold `#d7b96b`).
- Live Hub listing metadata is **REPORTED**. No weights = **ROADMAP**. Fetch
  fail = **UNAVAILABLE**. A11OY-MINI GGUF filenames are observed from the Hub
  listing; evals stay none this run. Sage INT8/FP8 is a ROADMAP fourth kernel,
  not shipped. YARQA-ATTN is KERNEL-owned, not a fourth Triton stack.
  Killinchu-named Hub IDs stay outside this inventory. Lean-8 still reads
  `/api/a11oy/v1/honest` `locked_formula_count` (exactly 8 else UNAVAILABLE).
  Λ stays Conjecture 1. No Dockerfile change; cards reuse `szl_command_bar.*`.
  Every card shows exact Hub id, GitHub source (or UNAVAILABLE), evidence class
  (REPORTED / SOFTWARE / ROADMAP; MEASURED is never stamped here because this
  endpoint does not re-hash), Hub listing SHA, and what it is not.
  `/estate` is contracted in `tools/readiness-harness/tabs.json`. `pages/estate.html`
  ships via wholesale `COPY pages/ ./pages/` (HF COPY parity, no allowlist).

### Fixed - kevgate omits incomplete CVSS rows
- `/api/a11oy/v1/sec/kevgate` no longer emits `cached`/`live` items whose
  CVSS is derived or stale. Incomplete enrichment is omitted fail-closed
  so the post-deploy probe cannot score `cvss_evidence=derived/missing`
  as a doctrine lie.

### Fixed - readiness honesty clocks and SAMPLE labels
- Required probe surfaces no longer return SAMPLE/DEGRADED/UNAVAILABLE as
  root evidence labels on HTTP 200. Bundled CISA/MITRE snapshots are
  `cached` with a request-time `observed_at` clock. Mixed KEV enrichment
  stays `cached` (never promoted to `live`). `/ledger` and
  `/receipt/export` serve live-empty operational envelopes; the
  deterministic SAMPLE chain remains on `/api/a11oy/v2/command-log`.
- Observability summary root `state`/`data_kind` is the live mesh probe;
  empty DAG metrics stay omitted (not a live zero). RAG status is a live
  observation of index posture (`built` remains explicit).
- Phase-B middleware stamps `observed_at` on the remaining required
  ledger/sec paths. Fail-closed: unknown kinds and HTTP 5xx are not
  rewritten into cached evidence.

### Changed - KANCHAY command bar and Lean-8 kernel chip
- Console chrome uses the KANCHAY house palette (void `#080c14`, proof teal
  `#3af4c8`, lattice `#5b8dee`, gold `#d7b96b`, Space Grotesk + JetBrains Mono).
  The last `:root` cascade does not restore gold/tan `#c9b787` / `#5fb3a3` on
  `#0a0a0a`. Honest UNKNOWN / ROADMAP / UNAVAILABLE empty states stay.
- Public header is Command | Proof registry ↗ (`https://a11oy.net`). Sidebar IA
  is Home / Operate / Build / Observe / Govern / Research / More. Investor View
  is an in-console `?view=investor` surface; `/investor` 307-aliases onto that
  same chrome (no stub page, no second IA).
- `go()` writes `?view=` (hash still resolves so legacy `/console#ask` links
  keep working). First fold is receipt stream + gate + Verify on a11oy.net;
  kernel pull and 13-axis radar sit below the fold. Λ stays Conjecture 1, gray.
- Kernel / locked-8 chips read `/api/a11oy/v1/honest` `locked_formula_count`
  (exactly 8). Genome LOCKED-PROVEN is labelled catalog, never the kernel.
  Public `/` and `/landing` no longer inject the operator widget.

### Added - investor smoke gate
- Added a fail-closed S1–S12 / L1–L6 / D1–D10 investor smoke gate
  (`.github/workflows/investor-smoke-gate.yml`, `scripts/investor_smoke_gate.py`).
  S7 is a kernel-chip bind: landing `#pt-locked` via `loadLockedKernel` or
  1394 `loadKernelLocked`, plus trust/console `#cnt-locked`, must read
  `/api/a11oy/v1/honest` `locked_formula_count` (8 or N/A). Genome
  `LOCKED-PROVEN=25` is a catalog tier. Bind job PASSes after #1396 console
  `#cnt-locked` on main. S1 HEAD and S2 signer product landed in 1394 on
  main; this PR only probes. Live origin is measured, never invented.
  Live S3 retries one ISS TimeoutError then stays FAIL. L1–L6 are
  SNAPSHOT 2026-08-28. S4/S6/S9 are UNAVAILABLE (no POST). See
  `docs/INVESTOR_SMOKE_GATE.md`. Proposed required-check names live in that
  doc; `.github/BRANCH_PROTECTION.md` is Frontier v2-guarded and is not
  edited here.

### Changed - Spaces honesty chips (killinchu byte lock)
- `szl_spaces_proxy.py` and `szl_spaces_surface.py` match killinchu main:
  energy-attested-runs is `8/8 SIMULATED` (not MEASURED joules); szl-forge-lab
  is `SNAPSHOT — not a trainer, not Serve Studio`. Shared-file drift stays
  fail-closed (no allowlist).

### Changed - public ecosystem map
- `/ecosystem` is now an in-app map of command-center surfaces on a-11-oy.com.
  Hub atlas inventory, ROADMAP cuts, and the canonical stored receipt RECORD
  are linked to https://a11oy.net rather than duplicated here. Interactive
  `/verify` stays on this origin. Product | Proof origin header is on that
  page only. Console tiles use `?view=` keys (Home/Operate/Build/Observe/
  Govern/Research/More); hash fragments are not emitted here. ROADMAP
  chips parse `a11oy.net` as a hostname, not a URL prefix.

### Fixed - public identity lock

### Fixed - public identity lock
- Trust Center canonical (and og:url / twitter:url) is the product origin
  `https://a-11-oy.com/trust`. The unhyphenated third-party host is never
  emitted as canonical, og:url, twitter:url, or sameAs.
- HEAD on `/console`, `/trust`, and `/assurance` now matches GET (HTTP 200,
  same content-type, empty body) so crawlers and monitors that probe with
  HEAD no longer see JSON 405.
- This app no longer treats `a11oy.net` as sunset and no longer 301s that
  host onto `a-11-oy.com`. Two origins, two jobs: product command center vs
  public proof/registry. No `.com` → `.net` redirect was added.
- Hugging Face Space `runtime.domains` reports `a-11-oy.com` PENDING while
  Cloudflare still serves the apex (MEASURED 2026-08-28). That is an open
  DNS/provider defect (KALLPA / Stephen). This change does not claim the
  custom domain is verified and does not move HTML canonicals off
  `https://a-11-oy.com` to paper it over.
- HEAD on `/robots.txt` now matches GET (HTTP 200, empty body). FastAPI
  GET-only FileResponse / SPA catch-all had been returning JSON 405.
- HEAD on health JSON (`/healthz`, `/readyz`, `/api/health`,
  `/api/a11oy/healthz`, `/api/a11oy/v1/health`) now matches GET. QHAPAQ
  MEASURED GET 200 / HEAD 405 or 404 (the `/api/a11oy/{path}` proxy already
  accepted HEAD, so GET-only probes 404'd). Starlette `methods=["GET"]` was
  the cause.
- Lean health JSON (`/healthz`, `/api/health`, `/api/a11oy/v1/health`) now
  carries an honest signer enum (`ABSENT` / `UNAVAILABLE`). `DSSE-LIVE` stays
  only on `/api/a11oy/healthz` rollup.signer when `szl_dsse.signing_available()`
  is true. Never copy that stamp onto a probe that does not share the signer.
- ISS live feed labels units (degrees, km, km/h) or returns UNAVAILABLE.
  `GET /v1/live-fetch/status` stays an honest 404 (undeclared path); no fake
  status payload.
- killinchu inference runtime is labelled UNAVAILABLE on the landing (Hub
  page HTTP 200; `szlholdings-killinchu.hf.space` timed out). Do not treat
  a11oy's defense Λ as killinchu-live.
- Empty observability DAG (depth 0 / IDLE) and an empty compute-fabric
  probe are labelled UNAVAILABLE. Process-local zero is not a live number.
- `/api/a11oy/v1/observability/summary` does not feed SAMPLE chain depth 24
  as live `dag_depth`, and does not invent `organs_reachable` while
  `observation_state` is inventory / unobserved. `/landing` paints
  UNAVAILABLE in that case and no longer links killinchu at `*.hf.space`.
- `/killinchu` 307s to the Hub inventory page, not the timed-out inference
  Space. Runtime stays UNAVAILABLE. `hf-sync.yml`: staging Space ≠ prod DNS;
  GitHub SHA and Space runtime SHA can drift.
- Trust Center and `/verify` now say in plain language: the lasting public
  RECORD belongs on `a11oy.net`; `/verify` is the interactive tool on
  `a-11-oy.com`. The two hosts stay separate.
- Kernel locked-proven chip is bound from `GET /api/a11oy/v1/honest`
  (`locked_formula_count=8`, ids F1,F4,F7,F11,F12,F18,F19,F22). Genome
  `tier_counts.LOCKED-PROVEN=25` of 144 stays a catalog tag, labelled
  genome, never the kernel chip, never green. Lean-8 ≠ genome-144. The
  8 and the 25 are unchanged.
- Trust `#cnt-locked` and home `#pt-locked` bind
  `GET /api/a11oy/v1/honest` `locked_formula_count` only. Genome
  `tier_counts.LOCKED-PROVEN` stays a gray catalog tag (`#cnt-genome-locked` /
  `#pt-genome-locked`), never the kernel chip, never green. Λ stays
  Conjecture 1. No `/investor` stub.
- HEAD 405 is the app (`Server: szl`), including on
  `szlholdings-a11oy.hf.space`. `/sitemap.xml` now accepts HEAD.
  OPTIONS `/` and `/console` send `Allow` and `Access-Control-Allow-Methods`.
  HTTP `Link` rel=canonical is Host-aware in this app (not a Cloudflare
  transform): on Host `a-11-oy.com` / `www`, `https://a-11-oy.com{path}`;
  on `*.hf.space` the Space Hub canonical is omitted. Never
  `huggingface.co/spaces`, never the furniture host. HF custom domain stays PENDING/UNAVAILABLE.
  Keep orange-cloud (proxied apex). Do not grey-cloud. This PR does not
  change DNS; Stephen may add `_huggingface.a-11-oy.com` TXT later without
  dropping the Cloudflare proxy. www GET / is Cloudflare HTTP 404
  (UNAVAILABLE until Cloudflare 301 www → apex); this PR does not mint DNS
  and does not add a second HF custom domain.
  `x-szl-wire-d: LIVE` is DSSE Wire D provenance, not domain LIVE; that
  distinction lives in a11oy-only DX comments (`a11oy_canonical_domain.py`),
  not in shared `szl_provenance.py` (killinchu byte identity).

### Changed - ATELIER lock
- Try Khipu and `khipu-gguf` call only
  `https://szlholdings-szl-model-inference-lab.hf.space/v1`. Forge lab stays
  SNAPSHOT — not a trainer, not Serve Studio. Energy-attested-runs 8/8 is
  SIMULATED. Ask & Act on `/console` is not a live control plane.
  Console chrome, landing header, and the 7-module rail stay with PR 1396.
  Λ = Conjecture 1.

### Added - investor-hittable Khipu CPU lab
- Sovereign ensemble voter is now `khipu-gguf` against the pinned SZL-Khipu
  GGUF CPU lab (`/v1/chat/completions`, max_tokens<=32, temperature=0, no
  stream). Llama / Mistral / Qwen Hugging Face voters stay optional cloud
  voters, not the sovereign path.
- Same-origin `GET /api/a11oy/v1/khipu/status` and `POST /api/a11oy/v1/khipu/chat`
  so `/console` Try Khipu can reach the lab without CORS. Dummy Bearer
  `not-a-secret`; GET does not sign; POST passes through UNSIGNED
  `record_sha256`. GPU Inference Endpoint remains ROADMAP; Forge lab is
  SNAPSHOT; killinchu detector stays SIMULATED; Λ = Conjecture 1.

### Added - runtime evidence hardening
- Added the responsive `/frontier-now` and `/now` read-only estate cockpit with
  no-store summary/inventory projections, explicit unavailable capability and
  source/runtime binding states, and held public claims while equivalence proof
  is absent.
- Added separate process liveness, fail-closed dependency readiness, build
  identity, and OpenTelemetry posture endpoints. Unknown file-like and
  discovery paths now return a real 404 instead of the SPA shell.
- Replaced the Quant claim panel's placeholder rows with a validated,
  content-addressed local execution receipt covering real Ollama runs and CPU
  numerical references. Vendor-scale GPU comparisons remain explicitly
  unavailable unless a distinct execution receipt exists.
- Added a bounded, no-effector EvidenceOS involution probe derived clean-room
  from cited primary research, with deterministic digests and explicit
  PROVEN/MODELED/REPORTED boundaries.

### Changed - operational honesty
- Frontier now reports source reachability separately from operational
  readiness; a stopped operator, empty chain, modeled hardware, or unminted
  artifact can no longer produce a green compatibility rollup.
- Downgraded the operator action contract from `verified-runtime` to `roadmap`.
  Manifest and receipt-envelope validation no longer imply an authenticated,
  idempotent, durable action lifecycle.
- Removed author-supplied JUnit as action-contract promotion evidence.
  `verified-runtime` now requires execution of a digest-pinned qualification
  program already present byte-for-byte on protected `main`; the current
  program fails closed while the runtime remains `roadmap`.
- Hatun and Immune surfaces now start at unknown/probing and expose only signer,
  chain, verdict, and invocation evidence actually observed by the backend.
- Added mobile overflow, touch-target, and narrow-viewport handling to Hatun and
  Immune.

### Changed - HF Dockerfile COPY pin
- Stacked successor for PR 1396: this PR lands first on protected `main` with
  the shared COPY line tokens `static/shared/szl_command_bar.js` and
  `static/shared/szl_command_bar.css` (byte-identical to 1396 head `41443b93`)
  plus the protected-base admission pin for that insertion. ÑAWI keeps chrome
  (`pages/console.html`, serve allowlist, lockstep extra_mirror). After merge,
  1396 rebases with no Dockerfile delta. Ordinary candidates still fail closed
  on any other Dockerfile SHA change. The pin applies only while protected
  base still lacks those two tokens; once they are on `main` it does not
  intercept later Dockerfile edits. This PR's own Immutable HF repository byte
  parity is named-RED (baseline controller is unchanged; candidate changes
  that controller and Dockerfile). That RED is the gate, not a skip. PR 1363
  remains HOLD.

### Added - civilian evidence and review surface
- FACT: Add `/civilian/` and a reserved GET-only Python namespace for public
  vulnerability evidence, exact-scope web-header observations, official weather
  alerts, and a dated public repository inventory. Empty and failed observations
  remain unavailable; source times and digests are retained.
- FACT: Review exports are unsigned checksum bundles. Response rehearsals have
  zero external action adapters and load no models.
- FACT: Package bytes, isolated UI reconstruction, scope rejection, cache leases,
  and parent route-table compatibility have regression checks. The existing
  canonical publisher remains the only automatic Space writer.
- BLOCKED: This addition does not qualify models, grant scan authority, change
  operator permissions, or establish government or emergency-service readiness.

## [1.1.0] — 2026-07-13

Release record of the capabilities shipped by the post-1.0.0 "waves" of work.
Every item carries an HONEST capability label per Doctrine v11 (MEASURED /
MODELED / SIMULATION / ROADMAP / SAMPLE). Λ remains **Conjecture 1** (never a
theorem); the locked-8 set stays at 8. No label is upgraded here.

### Added — operational evidence
- **Brain evidence reranker** — three content-addressed canonical source
  families (SZL-Lake, Lean/Mathlib, formulas) produce eight deterministic,
  licensed rows across train/eval/test. Those rows are derived from the three
  canonical manifests, not admitted from the raw graph. All 9,464 raw graph
  nodes remain quarantined where license, revision, or freshness evidence is
  absent. Proof credit remains zero; the model and evaluation remain
  **BLOCKED** pending real receipts.
- **Preregistered numerical-computing dataset** — 1,328 deterministic cases
  spanning declared matrix families, dimensions, condition strata, seeds, and
  tolerances. Dataset readiness is distinct from external MATLAB/Octave engine
  availability and benchmark claims.
- **M1 model gate** — corpus, tokenizer, training receipt, offline reload,
  evaluation, provider identity, and GPU admission are evaluated independently.
  A valid adapter package does not become promoted or operational without a
  loadable local PEFT runtime and passing inference receipt.
- **Formal conjecture lab** — machine-readable proof obligations preserve
  theorem/conjecture boundaries and fail closed when formal evidence is absent.
- **Release identity surface** — canonical and legacy domains, associated
  research DOIs, GitHub release state, and the software-version DOI are exposed
  as separate fields. The v1.1.0 DOI remains `PENDING_ZENODO_READBACK` until a
  GitHub release is archived and a resolvable Zenodo version record is returned.

### Added — governed-AI capabilities
- **Governed behavior-transfer harness** — model behavior-transfer harness wired
  into the `/code` run-loop and `/llm/route` (PRs #759, #763).
- **Governed eval / red-team arena** — `szl_eval_arena` + `evalarena` surface, a
  scored eval/red-team arena with a negative-control gate (PR #766).
- **Governed RAG (retrieval-with-receipts)** — retrieval whose answers carry
  provenance receipts (PR #776).
- **Governed agent loop** — composes `/code` + harness + eval into ONE signed
  run (PR #773); kernel-gated agentic loop / loop-forge surface (PR #757).
- **Governed VQC / QML frontier tab** — parameter-shift hybrid VQC, labeled
  **SIMULATION-ONLY** (PRs #764, #782). Not a physical quantum device.
- **Attested inference** — TEE attestation bound to a Λ-gated inference receipt;
  `tee_attestation` is **SAMPLE** when evidence is merely observed on a live
  TDX/Nitro node and becomes **MEASURED** only after the configured verifier
  authenticates a fresh, request-bound, non-debug, allowlisted measurement;
  otherwise it is honest **UNAVAILABLE** on CPU Spaces (PR #767).
- **Durable bounded receipt/energy ledger** — durable, size-bounded store with an
  honest **storage-pressure** signal (OK / PRESSURE / UNAVAILABLE), surfaced on
  `/healthz` (PR #774).
- **Measured energy channel** — real MEASURED joules via a live NVML
  counter-delta on the sovereign GLM node; **UNAVAILABLE** (never fabricated)
  when no meter is reachable; fleet-wide measured summary across both nodes
  (PRs #785, #789, #790). EU AI Act Art. 53 signed energy disclosure hook wired
  (honest UNAVAILABLE until a live meter + GPU node).
- **Frontier surfaces** — additive governed-provenance frontier tiles:
  zkinfer (zkML proof-of-inference), fmverif (proof-carrying inference),
  supplychain (model-artifact provenance), aigov (AI-governance conformance),
  hybridssm, edgefusion, agentmem — each labeled MODELED/ROADMAP, none
  overclaimed (PRs #734, #748, #754, #777, #778, #779, #780).
- **Substrate consolidation ("substrate finish")** — serve.py import sites
  repointed to the shared `szl_substrate` package via the guarded-fallback
  pattern (prefer shared package, fall back to the vendored root copy); the
  shared package now holds 68/68 movable modules with the drift allow-list
  reconciled (PR #792, tracking szl-substrate PR #8).
- **79 frontier board surfaces wired + verified** with a WIRED/LIVE matrix
  (PR #788); governed flywheel panels wired into the console UI (PR #793).

### Added — release engineering / observability
- **TRANSITIVE COPY-completeness guard** — the CI COPY guard now follows the
  transitive local-import closure from `serve.py`, so a module imported by a
  *registered submodule* (e.g. `szl_energy_measured` via
  `a11oy_harvest_endpoints`) is ALSO required in the Dockerfile per-file COPY
  set. Closes the recurring "forgot to COPY module X" class (bit a11oy 3x) that
  the old direct-only guard let through. The HF deploy DERIVES its pushed file
  set from the Dockerfile COPY sources, so this guard is the load-bearing gate
  for what actually ships.
- **Health rollup on `/api/a11oy/healthz`** — an honest observability roll-up:
  durable-ledger **storage pressure**, DSSE **signer availability** (live vs
  `UNSIGNED-LOCAL`), and a **frontier-endpoint liveness count** (live vs
  degraded tiles). No fabrication: a down sub-source reports UNAVAILABLE.
- **Versioned v1.1.0 release record** (this section) + the
  `GET /api/a11oy/v1/version` inspection endpoint.

### Security / honesty
- Λ = **Conjecture 1** (never "green"); locked-8 stays at 8; no gate weakened.
- VQC is **SIMULATION-ONLY**; TEE attestation is **UNAVAILABLE** on CPU Spaces;
  energy joules are **MEASURED only** behind a live meter, else UNAVAILABLE.

---

## [1.0.0] — 2026-06-09

### Added
- Doctrine v11 compliance — kernel commit `c7c0ba17` (749 declarations / 14 axioms / 163 sorries)
- SLSA Build Level 1 provenance — honest declaration, not overclaimed
- Section 889 attestation — exactly 5 vendors assessed (Huawei, ZTE, Hytera, Hikvision, Dahua)
- DCO `Signed-off-by:` trailers on all commits per Linux Foundation DCO policy
- OpenTelemetry `traceparent` W3C header propagated end-to-end
- `/api/health` endpoint returning structured JSON with `sovereign: true`
- SBOM (CycloneDX) generated and attached to release
- Cosign keyless OIDC signing for container images
- OpenSSF Scorecard GHA workflow
- SECURITY.md with 90-day responsible disclosure policy
- SUPPORT.md with issue triage SLAs
- CODEOWNERS covering all critical paths
- Dependabot weekly dependency updates
- Trivy/Grype container vulnerability scanning gate
- SLO documentation (p50/p95/p99 targets + error budget)
- Threat model (STRIDE format)
- CITATION.cff for academic citeability

### Security
- Section 889 — no covered telecommunications equipment from Huawei, ZTE, Hytera, Hikvision, or Dahua
- No Iron Bank, FedRAMP, CMMC, or SWFT claims (capability honesty per Anthropic RSP)
- Λ = Conjecture 1 (never a theorem) — mathematical honesty enforced

### Notes
- Warhacker June 9, 2026 release

[Unreleased]: https://github.com/szl-holdings/a11oy/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/szl-holdings/a11oy/releases/tag/v1.1.0
[1.0.0]: https://github.com/szl-holdings/a11oy/releases/tag/v1.0.0
