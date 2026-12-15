# AYLLU council verifying keys

## Rotation log

| Date (ET) | Change | Key file | DER SHA-256 | Approved by |
|---|---|---|---|---|
| 2026-07-21 | Pinned (recovered from two live council signatures) | `council-runtime-2026-07-21.pub` | `8e2d106c6995e11dbf7cbedfa9e5800bb50c82a635756e40dcd330364f6ea8ba` | (initial pin) |
| 2026-12-14 21:38 | **Intentional rotation** of the runtime signing authority to the key the live Space now serves | `council-runtime-2026-12-14.pub` | `473dc52e171c4fdeeed4d0679fce912b314b0c0ba57d37f5d8f66aa477f4e25b` | Stephen P. Lutar Jr. (named yes, 2026-12-14 9:38 PM ET) |

## `council-runtime-2026-12-14.pub` (ECDSA P-256): CURRENT runtime authority

The public key served at `https://szlholdings-a11oy.hf.space/cosign.pub` on
2026-12-14 (DER SHA-256 `473dc52e...f4e25b`; PEM file SHA-256
`2c594604ba56a06046c507572652b207f83ab35cfaf9ef998661a4544f41e3e0`). In
`hf-sync` runs 49395776915 and 49396935338 the Space's installed
`SZL_COSIGN_PRIVATE_PEM` derived this key instead of the 2026-07-21 key, so
`configure_hf_series_a_runtime.py` failed closed with `SIGNING_KEY_MISMATCH`.
The original 2026-07-21 private key was not available to reinstall, so the
owner chose to rotate on purpose rather than restore.

Pinned (both independent pins) by:
`scripts/verify_installed_authority.py`, `scripts/check_hf_manual_prerequisites.py`,
`scripts/hf_live_proof_bounds.py` (and so `scripts/prove_hf_gdw_runtime.py`),
plus the deploy-helper lockstep in `tools/check_copy_sync_lockstep.py`.

Provenance, stated honestly: this pin was taken from the Space's public
`/cosign.pub` route. It proves "the runtime serves this key", not custody of
the private half, and it is not the published org key
`szl-holdings/.github/cosign.pub` (that one equals the static fallback
`szl_dsse.COSIGN_PUBLIC_PEM`, DER `580ed9a9...`, which the verifier still
refuses as `SIGNING_KEY_NOT_INSTALLED`). A fresh challenge signature verified
against this key is the follow-up that closes that gap.

## `council-runtime-2026-07-21.pub` (ECDSA P-256): RETIRED as runtime authority 2026-12-14

Kept in place, byte-for-byte unchanged, because it is still the only key that
verifies the four committed historical council decisions
(`ayllu/decisions/index.json`), the council wall (`a11oy_ayllu_wall.py`,
built-in pin `f8ee566d...`), the offline verifier default
(`scripts/verify_ayllu_council_receipt.py`) and the GDW recovery historical
anchors (`scripts/qualify_gdw_store_recovery.py`). Those artifacts were signed
by this key; re-pointing them at the new key would make honest receipts fail.
Council decisions signed after the rotation need the wall and index to learn
the 2026-12-14 key (follow-up; not done here).

Original notes (2026-07-21):


The public key that verifies the DSSE council receipts emitted by the live
a11oy Space (`POST /api/a11oy/v1/ayllu/council`), pinned here so the wall
(`/api/ayllu/wall`) and the offline verifier
(`scripts/verify_ayllu_council_receipt.py`) can fail closed against it.

**Provenance (stated honestly, 2026-07-21):**

- The live Space signs with the `SZL_COSIGN_PRIVATE_KEY_PEM` runtime secret.
  Its envelopes carry the keyid **label** `szlholdings-cosign`, but the
  signatures do **NOT** verify against the published org key at
  `szl-holdings/.github/cosign.pub` — the Space's own public verifier
  (`/api/a11oy/v1/verify/receipt`) reports the same `MISMATCH`.
- This public key was therefore **recovered from two independent live council
  signatures** (ECDSA public-key recovery over the DSSE PAE bytes; the two
  candidate sets intersect in exactly ONE point) and cross-checked against
  both receipts. Recovery uses only public signature material.
- **Owner action pending:** reconcile the Space's signing secret with the
  published `cosign.pub` (or rotate/republish), then re-pin here. Until then,
  verification against this pin proves "signed by the a11oy runtime key and
  unaltered" — it does not prove custody of the published org key.

Fingerprint (sha256 of the PEM bytes as committed):
see `sha256sum council-runtime-2026-07-21.pub`, also surfaced live in the
wall's `keyHonesty.fingerprintSha256`.
