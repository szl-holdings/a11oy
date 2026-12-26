# AYLLU council verifying keys

## `council-runtime-2026-07-21.pub` (ECDSA P-256)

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

## `council-runtime-2026-12-14.pub` (ECDSA P-256) — rotation 2026-12-14

The installed-authority pin (`scripts/verify_installed_authority.py`,
`scripts/check_hf_manual_prerequisites.py`, `scripts/hf_live_proof_bounds.py`)
now points at this key (re-pinned in #4470).

**Why (stated honestly, 2026-12-14):**

- The Hugging Face Space `SZLHOLDINGS/a11oy` runtime secret
  `SZL_COSIGN_PRIVATE_PEM` was changed on 2026-12-14 at about 4:20 PM ET by
  someone other than the author of this change.
- After that change the Space serves a different public key at `/cosign.pub`.
  The installed-authority verifier therefore reports `SIGNING_KEY_MISMATCH`
  against the 2026-07-21 pin, and `hf-sync` / B1 stop at `SETUP_REQUIRED`
  (dispatch run 49396935338).
- This file is the public key exactly as the live Space served it on
  2026-12-14. No private material was read or generated to produce it.

| Pin | DER SubjectPublicKeyInfo sha256 | File sha256 |
|-----|---------------------------------|-------------|
| superseded (2026-07-21) | `8e2d106c6995e11dbf7cbedfa9e5800bb50c82a635756e40dcd330364f6ea8ba` | `f8ee566d8f1e8ee8a9bb7eba37c24c18ae73605542fc29f7d3e5366ef75562fe` |
| current (2026-12-14)    | `473dc52e171c4fdeeed4d0679fce912b314b0c0ba57d37f5d8f66aa477f4e25b` | `2c594604ba56a06046c507572652b207f83ab35cfaf9ef998661a4544f41e3e0` |

**Scope of the rotation:**

- The 2026-07-21 key file is **kept**. The committed council decisions in
  `ayllu/decisions/`, the council wall (`a11oy_ayllu_wall.py`) and the
  historical GDW recovery anchors (`scripts/qualify_gdw_store_recovery.py`)
  were signed by, and still verify against, that key.
- Not changed by this rotation: the wall's built-in pin, the historical GDW
  anchors, and the repository variable `A11OY_EXECUTION_AUTHORITY_PINS_JSON`.
  That variable is not in the repository; its `runtime_public_pem` /
  `runtime_key_id` must be updated by the variable's owner if the execution
  authority runtime key is meant to follow this signing key.
- **Owner confirmation required before merge:** someone with Space access
  must confirm that the private key now installed in `SZL_COSIGN_PRIVATE_PEM`
  is the intended signing key. This pin only records which public key is
  served; it does not prove who holds the private half.
