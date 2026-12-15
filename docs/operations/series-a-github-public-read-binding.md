<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Series-A installed signing authority and optional GitHub public reader

## Founder decision record

- Date: 2026-09-30
- Decision maker: Stephen Lutar, CEO, SZL Holdings
- Recorded instruction: "you are the CTO, I want it all"
- Decision: the canonical deploy stops holding on an unknown-authority state
  that no automated consumer could ever clear. It now proves one exact
  fact: the installed signing key matches the pinned runtime key. The
  GitHub public-read token becomes optional.

## Required and optional Space secrets

For the exact canonical Space `SZLHOLDINGS/a11oy`:

| Name | Status | Check |
| --- | --- | --- |
| `SZL_COSIGN_PRIVATE_PEM` | required | live public key must match the pinned runtime key |
| `GDW_CREDENTIALS_JSON` | required | name must be present; the downstream GDW live proof validates it at runtime |
| `A11OY_GITHUB_PUBLIC_READ_TOKEN` | optional | never blocking; if absent, the inventory runs `PUBLIC_ANONYMOUS` |

None of these names may appear as public Space variables. If one does, the
check reports `PUBLIC_VARIABLE_COLLISION` and blocks. The publisher still must
not forward `DOCS_AUTOMATION_TEAM_READ_TOKEN`, the workflow `github.token`, a
personal CLI credential or `GDW_OPERATOR_TOKEN` into Space secrets. It also
must not derive a replacement registry or delete `GDW_PRINCIPALS_JSON`. A
legacy principal registry still needs the owner to resolve it, and existing
credentials and principals are preserved.

## Verifier design

`scripts/verify_installed_authority.py` is stdlib-only, plus `cryptography`,
which it uses to parse the public key.

1. It fetches `GET <CANONICAL_ORIGIN>/cosign.pub`. Only the exact origin
   `https://szlholdings-a11oy.hf.space` is accepted. The fetch does not follow
   redirects, has a timeout and caps the body at 4 KiB. Any non-200 status,
   redirect, timeout, transport error, empty body or oversized body yields
   `ORIGIN_UNAVAILABLE`, reported as `credential_authority_state: UNKNOWN`.
   That state never counts as verified.
2. It parses the served key as a P-256 SubjectPublicKeyInfo and takes the
   SHA-256 of its DER encoding.
3. It compares that fingerprint with two independent pins. Both must agree:
   - the repository file `ayllu/keys/council-runtime-2026-12-14.pub`, the key
     the live Space serves after the owner-approved rotation of 2026-12-14
     (see the rotation log in `ayllu/keys/README.md`; the 2026-07-21 key is
     retired as runtime authority)
   - the hardcoded fingerprint
     `473dc52e171c4fdeeed4d0679fce912b314b0c0ba57d37f5d8f66aa477f4e25b`
   If the pin file and the hardcoded fingerprint disagree, or the pin file is
   missing, malformed or equal to the static fallback key, the check fails
   closed as `SIGNING_KEY_MISMATCH` / `PINNED_KEY_INCONSISTENT`.
4. It reads the static fallback key `szl_dsse.COSIGN_PUBLIC_PEM` from source
   with `ast`; the module is never imported. If the runtime serves this key,
   the installed private key is absent: `SIGNING_KEY_NOT_INSTALLED`.
5. Any other key, including an ephemeral per-boot key, is reported as
   `SIGNING_KEY_MISMATCH`.
6. It reads the `git_sha` from `/api/a11oy/v1/honest` for information only.
   This value never grants authority.

Both `configure_hf_series_a_runtime.py --check-only` and
`configure_hf_gdw_runtime.py --check-only` read secret names only, never
values. They then call the verifier. They report `state: READY`,
`credential_authority_state: VERIFIED`, `converged: true` and exit 0 only when
all of the following hold:

- the signing key is `VERIFIED_PINNED_RUNTIME_KEY`
- the required names are present
- there is no public-variable collision
- the storage and mount checks pass
- every variable in that command's full nonsecret contract matches the Hub
  readback, including the GDW-only quotas, retention, retry and policy settings

After authority verifies, check-only performs one bounded parity attempt and
writes nothing. Configuration drift is `RUNTIME_CONFIG_DRIFT`; an unavailable readback
is `RUNTIME_CONFIG_UNAVAILABLE`. Installed signing authority alone does not
establish configuration convergence.

`check_hf_manual_prerequisites.py` accepts a READY report only with exit code
0, a strict schema and the pinned fingerprints echoed back. The aggregate
summary is `READY` only when both reports are READY and the source SHA is
valid. A forged `PASS`, a boolean exit code, duplicate fields and oversized
reports all stay `SETUP_REQUIRED`. Ordinary (non-check-only) configuration
proceeds only after the same verified authority result.

Both configuration commands use the existing Series-A `ReleasedStateGuard`
and `RuntimeMutationClient` for actual writes. For an enabled state store,
each write requires matching public RELEASED status and the current private
RELEASE head, pinned to the same release throughout the invocation. Protected
main is rechecked before and after each release observation; dispatch retains
the existing deadline, no-redirect and no-retry restrictions. The existing
explicitly disabled-store path remains unchanged. These checks do not perform
a handover or form an atomic provider transaction.

A fully converged ACTIVE runtime passes without constructing the mutation
guard or transport. A changed ACTIVE runtime is refused before a write. An
uncertain response stops subsequent writes and retains bounded
`mutation_outcome` metadata in the CLI report, including attempted and
acknowledged variable names; it is never automatically retried. Successful
configuration readback leaves `runtime_boot_verified` and
`storage_preservation_verified` false. Those claims still require their
separate runtime and preservation evidence.

## What this proves (measured)

At observation time, the key the live runtime derives and serves from its
installed signing material has the same public key as the pinned council
runtime key. Serving the pinned key requires the installed private key to
derive it, unless the runtime is hostile (see below). A live run on
2026-09-30 measured `VERIFIED_PINNED_RUNTIME_KEY`, served-key DER SHA-256
`8e2d106c…6f4ea8ba` (the 2026-07-21 key, since retired; the pin is now
`473dc52e…f4e25b` after the 2026-12-14 rotation).

## What this does not prove

- **No proof of private-key possession.** There is no fresh challenge
  signature, so a hostile or modified runtime could serve a copied public key
  without holding the private key. This risk is mitigated, not eliminated, by
  the single-writer guard (`tests/test_hf_single_writer.py`), exact-source and
  default-branch-tip admission, drift, security and live-proof jobs, all of
  which remain unchanged. A signed challenge endpoint would close the gap;
  that is future work and needs its own review.
- **GDW credentials are checked by name only here.** Their runtime validity is
  measured later by the GDW live proof, not by this check.
- **The GitHub reader's value is never verified.** Without the token the
  inventory is `PUBLIC_ANONYMOUS` (public repositories and PRs only; no
  private organization completeness). A rejected token stays `UNAVAILABLE`,
  with no anonymous retry.
- This check does not show hosted readiness, successful deployment or any
  Series-A outcome. Where no measurement exists, reports say unavailable
  rather than modeled. Λ remains Conjecture 1. Nothing outside the locked-8
  proofs is described as proven.

## Unchanged boundaries

- Source-ownership, exact-head, drift, single-writer, security and live-proof
  jobs are not weakened.
- The `--blocked-proof` entrypoint of `check_hf_manual_prerequisites.py`
  stays in place for the standalone `series-a-restart-proof.yml` workflow,
  which still fails closed before any credential reads. `hf-sync.yml` no
  longer calls it (see "Live proofs" below).
- Evidence belongs in Actions artifacts and summaries. Issue #1043 is not
  edited, closed, reopened or commented on.

## Live proofs (admitted 2026-09-30, bounded)

Status: admitted into `hf-sync.yml` job `runtime-config`, after the two
converge steps. The founder decision above (wave 2 of the unfreeze) replaced
the two blocked-report steps with real, bounded invocations:

1. `Prove live Series-A restart persistence (bounded)` runs
   `scripts/prove_hf_series_a_restart.py` (reads `HF_TOKEN` only).
2. `Prove live GDW write, drain, and receipt integrity (bounded)` runs
   `scripts/prove_hf_gdw_runtime.py` (reads `GDW_OPERATOR_TOKEN` only, as a
   step-level env; it is never forwarded into Space secrets).
3. `Admit bounded live proof reports and fail closed` runs
   `check_hf_manual_prerequisites.py --admit-live-proofs`. It exits 0 only
   when both reports are exact `PASS` reports with the reviewed bounds. It
   rejects missing, malformed, oversized (>16 KiB), duplicate-field and
   wrongly typed reports.

All three reports plus `/tmp/live-proof-admission.json` go to the existing
runtime-configuration artifact. No new secret names were added. A missing
secret yields `SETUP_REQUIRED` with the secret name only, and exit 1.

Bounds (shared, `scripts/hf_live_proof_bounds.py`, covered by offline tests):

- Destination: only `https://szlholdings-a11oy.hf.space/api/...` and
  `https://huggingface.co/api/spaces/SZLHOLDINGS/a11oy[/...]`, compared by
  exact host. Redirects are never followed; any 3xx is
  `REDIRECT_REJECTED`.
- Error text: provider bodies are never read on error, and exception text is
  never written. Reports carry fixed `diagnostic_code` values only, and
  evidence strings that are not short safe tokens become `[REDACTED_TEXT]`.
- Retry: only 429/502/503/504 (booting runtime, GDW admission pending) are
  retried, at most 8 attempts within 10 minutes per request. Everything else
  fails closed on the first response. GDW has a 10-minute proof deadline.
  Series-A has a 20-minute deadline because it performs two restarts.
- Effect scope, Series-A: stop-the-world pause then restart (never factory
  reboot) of exactly `SZLHOLDINGS/a11oy`, plus runtime read-back. The pause
  is part of the single-writer SQLite restart and is not a separate effect.
  After each restart the proof waits for `runtime.stage == RUNNING` and for
  `/api/a11oy/v1/honest` `git_sha` to equal the deployed SHA. If that never
  happens it fails with `RESTART_PROOF_TIMEOUT`. There is no secret, variable,
  volume, hardware or other-Space capability.
- Effect scope, GDW: calls go to `/api/a11oy/v1/gdw/*` only, and writes are
  limited to `step`, `drain` and `recovery/transient-effects`. The session
  must be in namespace `a11oy`. After drain convergence, one proof-tagged
  (`gdw-proof-...`) recovery audit record is written. It must be
  `SIGNED_KHIPU_DSSE` in namespace `a11oy`, and its signature must verify
  against `ayllu/keys/council-runtime-2026-12-14.pub`, the only trusted key.
  Otherwise the proof fails with `RECEIPT_UNSIGNED` or
  `RECEIPT_SIGNATURE_INVALID`.

What a `PASS` measures: at run time, restart persistence (same signing key,
database instance and chain head across two restarts, with no writer overlap).
It also measures a hash-bound GDW write, drain quiescence and integrity, and
one pinned-key-verified receipt, all bound to the exact deployed SHA.

What remains unproven or unavailable:

- The GDW step receipt is `UNSIGNED_ATOMIC` (hash-bound). Only the
  proof-tagged recovery audit record is signature-checked.
- The principal behind `GDW_OPERATOR_TOKEN` is whoever that token binds. Only
  its namespace (`a11oy`) is pinned. Its owner id is recorded, not verified.
- A PASS is a point-in-time measurement. It does not prove durability under
  other workloads, provider SLA, hosted readiness or any Series-A outcome.
  Private-key possession is still not challenged (see above).
- These are measured runtime facts, not modeled ones. Anything not measured
  is reported as unavailable. Λ remains Conjecture 1.

Local check (public, no secrets):
`python scripts/verify_installed_authority.py` exits 0 only on
`VERIFIED_PINNED_RUNTIME_KEY`.
