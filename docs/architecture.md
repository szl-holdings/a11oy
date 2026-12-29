<!--
SPDX-License-Identifier: Apache-2.0
© Stephen P. Lutar Jr. (ORCID 0009-0001-0110-4173) · Doctrine v11 LOCKED
-->

# a11oy Architecture — the governed agentic substrate

> Companion to the [README](../README.md). This document is the deeper read for an
> engineer, defense buyer, or investor who wants the synthesis thesis, the honest
> capability map, the module-to-moat mapping, and the honest novelty boundary.
>
> **Doctrine v11 LOCKED · 749/14/163 · Λ = Conjecture 1 · HONESTY OVER CHECKLIST.**

a11oy is a full deployable application — UI, runtime, server, and shipped libraries — and also a TypeScript workspace. Its operational Hugging Face surface is produced by `pnpm payload:huggingface`. Its diligence demo is `pnpm test:doctrine` running vitest in web/packages/a11oy-core.

The clean web-application build boundary is the independently released
`szl-holdings/platform` monorepo pinned as the `vendor/platform` gitlink. Run
`git submodule update --init --depth 1`, then `pnpm build:web` and
`pnpm typecheck:web`. Both commands verify the exact platform commit and use
that repository's pinned pnpm version and lockfile before building
`vendor/platform/artifacts/a11oy`.

The `canonical-web` job in **Operational Validation** retains the verified
static output as `canonical-web-review-<run-id>-<attempt>`, with a Python-generated
manifest binding the A11oy source revision, platform gitlink, package/toolchain,
and each admitted file's size and SHA-256. Source maps are excluded. Missing
entrypoints, unsafe file types/links, oversized output, and unresolved local
entrypoint references fail artifact admission.

This build artifact is a release input. The current Python image still ships
the tracked `console/` operator surface. The canonical React application also
requires `/api/graphql`, `/api/graphql/ws`, and an Atelier request contract
which this Python runtime does not implement. Artifact metadata therefore
keeps runtime API binding `UNAVAILABLE` and deployment `BLOCKED`. The existing
`hf-sync.yml` remains the automatic Hugging Face writer; runtime admission needs
those API contracts and exact artifact/source read-back within that publisher.

The root `web/` tree is a retained historical mirror used by the doctrine
package boundary and static-source audits; it is not the canonical SPA build
target. A module-graph audit found 495 unresolved local imports in that mirror,
so it is explicitly **RETIRED** as an application build boundary rather than
being filled with no-op pages or fabricated packages.

---

## Public Frontier Steward bridge

The services-layer `a11oy_steward_surface.py` reserves two fixed read-only routes:
`GET /api/a11oy/v1/steward/status` and `GET /api/a11oy/v1/steward/proposals`.
Its provenance-layer dependency `steward_public.py` is vendored byte-for-byte
from the immutable Estate OS revision declared in `steward-source-lock.json`.
The lock binds both the reader bytes and the complete `steward-public.json` bytes.
All four files are explicit Dockerfile inputs and therefore travel through the
existing canonical `hf-sync.yml` publisher; this bridge adds no Hub writer.

The public snapshot is an allowlisted projection of a retained, credential-free
GitHub/Hugging Face/domain observation and a recorded deterministic proposal.
It contains no private repository inventory, database, local paths, credentials,
model prompt, or model output. Public GETs make no provider call, write no receipt,
and execute no proposal. The snapshot expires two hours after the original audit,
not after publication. Missing, altered, or expired evidence returns JSON HTTP 503;
expired proposals are withheld. Other paths in this namespace return JSON 404,
non-GET methods return 405, and WebSockets are rejected before either fallback.

Refresh is a separate governed source release: retain a new public observation
with canonical Estate OS, export from exact committed producer bytes, verify the
export's retained readback, update the artifact and lock, and pass the normal
signed A11oy source checks before the existing publisher runs. Expiry is not
silenced or renewed by a web request. The unsigned hash chain is local integrity,
not independent witness proof. This bridge does not qualify a model or establish
whole-estate production readiness. A source lock alone also does not prove that
the declared producer revision has reached its canonical branch, nor prove that
producer branch protection is configured. Consumer main protection is separate.

## Operational identity

The additive [Atelier command centre](ATELIER_COMMAND_CENTRE.md) consolidates
existing product and proof entry points at `/command-centre` and `/a11oy/atelier`.
Its Python chat path is authenticated, bounded single-turn third-party inference;
configuration, local contract checks, publication, and live inference are distinct
proof layers. It does not port the platform Turn Capsule or create owned Grok weights.

**MEASURED:** a11oy is a full deployable application — UI, runtime, server, and shipped libraries —
and also a TypeScript workspace. Its operational Hugging Face surface is produced by
`pnpm payload:huggingface`. Its diligence demo is `pnpm test:doctrine` running vitest
in web/packages/a11oy-core.

The broader `web/` workspace still carries parent-monorepo dependencies; that clean-checkout
build gap is tracked separately and is not erased by the deployable Hugging Face payload path.

---

## 1. The synthesis thesis — governed code-as-action

**EXISTS (source-level)** — the runtime source includes a path that
**composes → inspects → revises** code, governance gates, and Khipu provenance
receipt emission. This is a code-presence claim, not a measured runtime outcome.
Energy is **MEASURED** only when externally observed telemetry is present;
otherwise the ledger is explicitly **SAMPLE/DEGRADED**.

The interesting space lives between two things we studied (and copied from neither):

- a clean production-AI repo layout gives you a tidy `agents/` `tools/` `services/` shell
  and a RAG cognition loop — but **no governance**: nothing gates an action before it runs,
  nothing signs it, nothing meters its energy.
- a code-as-action kernel gives you a persistent sandbox the agent writes code into — but
  again **no governance**, no provenance, no energy accounting.

a11oy's position is the inverse: we are **governance-complete and cognitively-partial**. We
already have the organs — energy operator + ledger, signed Khipu provenance, governance /
restraint gates, a UDS signed supply chain. The gap is the **closed cognitive loop** driving
them. Fusing the two — a governed, auditable, energy-metered code-as-action agent — is the
thesis. The novelty is the **governed loop**, not a benchmark score.

```mermaid
graph TD
  A["Incoming action / agent step"] --> G

  subgraph GOV["governance/ — deny-by-default doctrine gate"]
    G["doctrine gate · YUYAY 13-axis · restraint / Λ advisory"]
    GU["guards: input · content · output · EXECUTION (ROADMAP)"]
    G --> GU
  end
  GU -->|admitted| AG

  subgraph BRAIN["agents/ — governed agentic loop"]
    AG["compose → inspect → revise (static-screen + sandboxed subprocess)"]
  end
  AG --> EN

  subgraph EN_["energy/ — joules + carbon"]
    EN["operator → ledger · MEASURED vs SAMPLE · carbon ROADMAP"]
  end
  EN --> PR

  subgraph PR_["provenance/ — signed audit fiber"]
    PR["mint DSSE Khipu receipt · SHA-256 Merkle DAG · receipts.in ≡ receipts.out"]
  end
  PR --> LIVE
  PR --> SC

  subgraph SC_["supply-chain/ — signed deploy"]
    SC["cosign keyless · SLSA L1 · L2/L3 not established · UDS bundle · Rekor · SBOM (ROADMAP)"]
  end

  LIVE["Live surfaces"]
  LIVE --> F["/console · /frontier · /governance · /orbital"]:::live
  LIVE --> H["/api/a11oy/v1/honest · /energy/ledger"]:::live

  classDef live fill:#0B1F3A,stroke:#c9b787,color:#c9b787;
```

---

## 2. Honest capability map (HAVE / PARTIAL / MISSING)

Honesty is structural here: a defense buyer's first question is *what actually works today?*

### MOAT — a11oy HAS these; a clean RAG-app reference does not

| Capability | Status | Evidence |
|---|---|---|
| Signed provenance per action | **UNKNOWN** | hash-chained receipts (`szl_provenance`, `szl_khipu*`; `POST /khipu/verify`); DSSE/ECDSA signature (`szl_dsse`) only when `SZL_COSIGN_PRIVATE_PEM` is set, otherwise UNSIGNED; no signed action envelope has been independently verified, matching the README *Honest status* row |
| Energy / joule per job | **MODELED / MEASURED** | `szl_energy_operator` → `szl_energy_ledger`; externally observed telemetry is environment-dependent, otherwise values are **SAMPLE/DEGRADED** |
| Doctrine gate before act | **HAVE** | `a11oy_constitution`, `szl_governance_gateway`, `szl_lambda_tripwire` |
| Honest labels (MEASURED/SAMPLE/ROADMAP) | **HAVE** | `.doctrine-allowlist` + doctrine-grep CI gate; `szl_joules_truth` |
| Release-scoped signatures and provenance | **HAVE** | selected release assets are independently downloadable and verifiable; this does not promote SBOM coverage beyond **ROADMAP** |
| Governed static-screen + sandboxed code exec | **HAVE** | `a11oy_code_engine.governed_turn` / `_static_screen` / `_sandbox_exec` |

### COGNITION — references have these; a11oy is partial or missing

| Capability | Status | Note |
|---|---|---|
| Per-step signed cost receipt | **PARTIAL** | each `governed_turn` signs a receipt; full per-hop cost ledger is partial |
| Golden-dataset eval | **PARTIAL** | `szl_tau_eval`, `szl_calibration`, `szl_conformal`, `szl_readiness` exist; no single consolidated golden set with doctrine-violation negatives |
| Adaptive energy/carbon routing | **PARTIAL** | energy signal exists (`szl_budget_router`, energy modules); not fully wired into routing |
| Persistent code-as-action kernel (vars across steps) | **MISSING** | `_sandbox_exec` is single-shot; persistent kernel is the headline ROADMAP item |
| Named `execution_guard` 4th-layer wrapper | **MISSING** | the underlying guards exist; the named input→content→output→EXECUTION wrapper does not |
| Self-correcting retrieval / query-decomposition planner | **MISSING** | RAG exists (`szl_rag`, `a11oy_org_rag`); the self-grading planner loop is not built |
| Persistent agent memory / semantic cache | **MISSING** | roadmap |

**Read:** a clean RAG reference is *cognitively-complete and governance-blind*; a11oy is
*governance-complete and cognitively-partial*. The build is to close the cognitive loop on
top of the existing governance organs — a wiring problem, not a capability problem.

---

## 3. Modules → moat layers (the real mapping)

The four moat folders in the README are a **logical** grouping over the flat repo — the
modules already exist and run live. They are named, not invented.

### provenance/ — signed receipts (the audit fiber) `[EXISTS]`
`szl_provenance.py` · `szl_dsse.py` · `szl_khipu.py` · `szl_khipu_consensus.py` ·
`szl_receipt_substrate.py` · `szl_ietf_receipt.py` · `szl_functor_receipt.py` ·
`szl_trajectory_sign.py` · `pq_signing.py` · `a11oy_signing_key.py` · `szl_khipu_verify.py`.
`szl_signing_state.py` owns the versioned, immutable local signer observations
shared by `/healthz`, signing-status, and the service-health signer rollup.
This source contract distinguishes verification keys and loaded key material
from permission, retained observed signing capability and non-repudiation;
the latter remain UNKNOWN. Lifecycle sampling rechecks captured local objects
every 15 seconds, expires after 60 seconds, and never reloads secrets. GET/HEAD
only recompute monotonic freshness; they never sign, refresh or probe a backend.
Verification-key knowledge is scoped to the captured shared-signer identity;
historical and organizational verification-key fallbacks are not evaluated here.
Legacy liveness ABSENT and key-availability DSSE-LIVE fields are deprecated and
explicitly scoped, not production readiness. Source tests do not prove deployment.

Every action (agent step, route hit, eval run, deploy) mints a DSSE-enveloped,
ECDSA-P256-SHA256-signed receipt on a SHA-256 hash-linked Merkle DAG. Invariant
**`receipts.in ≡ receipts.out`**. Real signatures when `SZL_COSIGN_PRIVATE_PEM` is present;
**UNSIGNED + clearly labelled** when absent — never faked.

The `szl_attest` manifest and verification GET routes are read-only exceptions
to action receipt emission: they inspect current evidence without signing,
Rekor submission, or ledger append. The manifest labels its envelope
`UNSIGNED-READ-ONLY` and its ledger action `READ_ONLY`. An explicit write caller
can opt into `build_manifest(read_only=False)` and `lake_receipt`; the latter
uses the shared `szl_lake_store.get_default_ledger()` and distinguishes
`APPENDED`, `DUPLICATE`, and `UNAVAILABLE`. These are source contracts, not a
claim that a new version is deployed or that transparency proofs are independently
verified. The existing canonical HF publisher remains the only release path.

### governance/ — doctrine gate + restraint / Λ (deny-by-default) `[EXISTS]`
`a11oy_constitution.py` · `szl_governance_gateway.py` · `szl_restraint.py` /
`szl_restraint_energy.py` · `szl_lambda_tripwire.py` · `a11oy_grc*.py` ·
`szl_colang_policy.py` · `szl_codename_gate.py` · `forge_governance.py`.
The constitutional + doctrine gate every action clears before execution. Deny-by-default.
The restraint module is a **6-rung frugality ladder** whose ladder reasoning is **adopted from
the open-source Ponytail coding-agent skill (MIT, © DietrichGebert) and re-implemented on our
own stack — cited, not claimed as ours** (see the `szl_restraint.py` header). Gate soundness
is proven over the locked F-set; **Λ-uniqueness is Conjecture 1**, never a theorem.

### energy/ — joule accounting + carbon (the cost moat) `[EXISTS, env gap]`
`szl_energy_operator.py` · `szl_energy_ledger.py` · `szl_energy_projection.py` ·
`szl_energy_provenance.py` · `szl_energy_budget.py` · `joule_billing.py` · `szl_joules_truth.py`.
The operator probes lungs and runs jobs; the ledger is an append-only JobRecord chain;
billing turns joules into cost with an honest MEASURED-vs-SAMPLE split. **Honest gaps:** joules
are MEASURED only when externally observed energy telemetry is returned by a reachable
operator (otherwise SAMPLE/DEGRADED); the ledger is
ephemeral unless `SZL_ENERGY_LEDGER_PATH` is on a persistent volume; **carbon = ROADMAP** (no
live grid-intensity feed). Public CPU-only surfaces leave
`A11OY_ENERGY_OPERATOR_REQUIRED=0` and report `ready_degraded` when the capability is absent.
GPU/operator deployments set `A11OY_ENERGY_OPERATOR_REQUIRED=1`; an unreachable lung,
stopped loop, or readiness-check error then returns HTTP 503.

### supply-chain/ — Sigstore / SBOM / UDS (the deploy moat) `[EXISTS, ceiling]`
`szl_uds_fleet.py` · `szl_uds_portability.py` · `runtime_attestation.py` · `szl_dsse.py` ·
`sign_cert_dsse.py`; configs `.gitleaks.toml`, `.doctrine-allowlist`,
`physical_bounds_certificate.dsse.json`. **HAVE:** selected release-scoped
signatures and provenance assets exist. **ROADMAP:** SBOM coverage and complete
current-image and per-build coverage. **Canonical SLSA posture:** `szl_provenance.SLSA_LEVEL` and `/api/a11oy/provenance` declare L1; L2/L3 are not established. **ROADMAP (not achieved):** FedRAMP, CMMC, Iron Bank, and ATO.

### agents/ — the governed agentic loop `[EXISTS, single-shot]`
`a11oy_agent_loop.py` · `a11oy_react_core.py` · `szl_agentic_loop.py` ·
`a11oy_code_engine.py` · `a11oy_code_orchestrator.py` · `a11oy_v4_agent.py`. The
`governed_turn(...)` path runs `_static_screen` (deny-by-default banned imports/calls) then
`_sandbox_exec` (separate subprocess; `RLIMIT_CPU`/`RLIMIT_AS`/`RLIMIT_CORE`/`RLIMIT_FSIZE=0`/
`RLIMIT_NPROC=0`) and signs a hash-chained receipt. **ROADMAP:** persistent kernel (vars across
cells), named execution-guard wrapper, container/microVM isolation.

---

## 4. Request lifecycle — one action, end to end

A single governed code action, traced through the real modules:

1. **Gate** — the action enters `governance/`. `a11oy_constitution` + `szl_governance_gateway`
   apply the YUYAY 13-axis conjunctive gate (deny-by-default). `szl_codename_gate` screens for
   banned tokens; `szl_colang_policy` applies policy. `szl_lambda_tripwire` contributes a Λ
   **advisory** score (Conjecture 1 — can only *tighten*, never override a hard DENY).
2. **Static screen** — `a11oy_code_engine._static_screen` rejects forbidden imports
   (`socket`, `urllib`, `requests`, …) and forbidden calls (`open(`, `eval(`, `exec(`,
   `__import__`, …) **before any execution**.
3. **Execute** — `a11oy_code_engine._sandbox_exec` runs the admitted code in a separate
   subprocess under rlimits: no file writes (`RLIMIT_FSIZE=0`), no forks (`RLIMIT_NPROC=0`,
   blocking network helpers), bounded CPU + address space.
4. **Meter** — the job's joules are recorded via `szl_energy_operator` → `szl_energy_ledger`
   (`joule_billing`). MEASURED if a GPU lung is reachable, else honest SAMPLE.
5. **Seal** — `governed_turn` mints a DSSE Khipu receipt (`szl_dsse` / `szl_khipu`) on the
   hash-linked Merkle DAG. `POST /khipu/verify` recomputes and re-verifies it; flip a byte and
   `chain_intact=false`.
6. **Surface** — the result appears on the live surfaces (`/console`, `/frontier`,
   `/governance`) and the receipt/ledger are queryable at `/api/a11oy/v1/honest` and
   `/api/a11oy/v1/energy/ledger`.

**The honest demo (governance, not theater):** a BLOCKED malicious action (socket exfil + key
theft → hard-gate DENY, no exec, signed deny-receipt) shown next to an ALLOWED benign compute
(runs in the sandbox, signed receipt, MEASURED/SAMPLE energy) — both through the *same*
`governed_turn` path.

---

## 5. MEASURED vs SAMPLE vs ROADMAP matrix

The honest-label discipline, made into a doc. Every claim links to a checkable artifact or
carries an explicit ROADMAP label.

| Claim | Label | Checkable artifact / honest caveat |
|---|---|---|
| Doctrine v11 LOCKED, Λ = Conjecture 1, locked=8 | **MEASURED** | `GET /api/a11oy/v1/honest` (live JSON) |
| Live surfaces return 200 | **MEASURED** | `curl` `/console` `/frontier` `/governance` `/orbital` `/api/a11oy/v1/honest` |
| DSSE Khipu receipt chain integrity | **MEASURED** | `POST /khipu/verify` recomputes the SHA3-256 hash-chain |
| Release-scoped signatures and provenance | **MEASURED** | selected release assets are independently downloadable and verifiable; current-image coverage is not universal |
| UDS mesh bundle deployable | **MEASURED** | `uds-cli bundle deploy …:uds-v0.2.0` |
| Energy joules per job | **MEASURED** only with externally observed telemetry | otherwise honest **SAMPLE/DEGRADED**; reachability alone is not a measurement |
| Energy ledger durability | **SAMPLE** *(ephemeral)* | durable only when `SZL_ENERGY_LEDGER_PATH` is on a persistent volume |
| Orbital tier (topology + projection) | **MODELED** | no on-orbit hardware; `modeled:true` / `reachable:false`, never a fabricated live reading |
| Carbon (joules × grid intensity) | **ROADMAP** | no live grid-intensity feed |
| Persistent code-as-action kernel | **ROADMAP** | `_sandbox_exec` is single-shot today |
| Named `execution_guard` wrapper | **ROADMAP** | underlying guards exist; named wrapper does not |
| Container / microVM isolation | **ROADMAP** | subprocess + rlimit tier today |
| SBOM (CycloneDX/SPDX) coverage | **ROADMAP** | selected release assets do not change the locked status; complete current-image and every-build coverage is not built |
| SLSA L3 / FedRAMP / CMMC / Iron Bank / ATO | **ROADMAP** | never claimed achieved |
| Λ-uniqueness | **CONJECTURE 1** | F23 open bounty — never a theorem |
| Khipu BFT safety | **CONJECTURE 2** | open |

---

## 6. Honest novelty boundary (what is ours, what we learned from)

We studied two public references **to learn the shape of a clean, governed agent**, and we
copy neither:

- **The "production-ai-app" clean-repo layout** taught us the value of a legible
  `agents/` / `tools/` / `services/` split and named cross-cutting concerns. We borrow the
  *shape of legibility* — but the reference is a clean **RAG** app with **no** provenance,
  governance, energy, or signed supply chain. Those four moat layers are **ours**.
- **The SpatialClaw code-as-action idea** (compose → inspect → revise on a persistent kernel)
  taught us the cognitive loop we were missing. We borrow the *idea of code-as-action* — but
  SpatialClaw has **no** doctrine gate, no signed receipt, no energy meter. Our contribution is
  to make code-as-action **governed**: doctrine-gated before exec, receipted, energy-metered.

**The honest boundary:** the genuine novelty is the *fusion* — a governed, auditable,
energy-metered code-as-action loop — **not** a benchmark score and **not** the persistent
kernel itself (which is still ROADMAP). External prior art (Ponytail restraint) is cited,
never claimed as ours. We do not overclaim: the persistent kernel, execution-guard wrapper,
carbon feed, SBOM, and SLSA L3 are all ROADMAP, and labelled as such everywhere.

---

*Doctrine v11 LOCKED · honest labels: MEASURED / SAMPLE / MODELED / ROADMAP · no banned tokens ·
HONESTY OVER CHECKLIST. Sources: live `/api/a11oy/v1/honest`, the repo's flat module set, and the
`a11oy_code_engine.py` / `szl_restraint.py` headers — not invented.*
</content>
