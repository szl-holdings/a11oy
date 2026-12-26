# Training-receipt wiring contract v1 (staged)

Schema: `szl.training_receipt_wiring.v1` (`envelope.schema.json`)
Validator: `validator.py` (Python 3, standard library; Ed25519 checks use `cryptography` when installed, otherwise the signature stays UNVERIFIED)
Tests: `tests/test_training_receipt_wiring_contract.py`

Status: STAGED CONTRACT ONLY. Nothing here is wired into a server route, trainer, scheduler or publisher. It does not sign, write receipts, or grant training authority.

## Why

- J62 (Ayni round 13, Dec 20 2026): "COFFEE is still not wired into model training". The dojo ships a COFFEE material certificate (`coffee_tmm_1d:v1`, `physical_validation: NOT_RUN`, `honesty: MODELED`). That certificate checks material-science transfer-matrix math. It is not evidence that COFFEE entered model training.
- J64 (Ayni round 13, Dec 20 2026): "Second brain is not wired into training": no trainer reads a feed, no read receipt, runtime `training_authority NONE`. The staged read contract allows reads of `feed` and `training_index` only and denies Monday eval material.
- Living Anatomy renders training receipts (snapshot SIMI/TARIPIY/pipeline receipts, unsigned). When a receipt or trust root is missing the view must say UNKNOWN / NOT_RUN / UNVERIFIED and must not fall back to mock data.
- Lambda (Conjecture 1) is an advisory trust score, "advisory, NOT a theorem", never a pass/fail oracle. A training receipt bound to it stays advisory.

## Surfaces

| surface | bound evidence required for a wiring claim | honest state when missing |
|---|---|---|
| `living_anatomy` | training receipt bytes whose sha256 equals `training_receipt.sha256`, rendered_from=training_receipt | NOT_RUN / UNKNOWN |
| `second_brain` | read receipt (`feed` or `training_index`) with `derived_from` lineage and allowed rights, plus the bound training receipt | NOT_WIRED |
| `coffee` | `training_binding.training_receipt_sha256` equal to the bound training receipt, plus the COFFEE corpus sha256 | NOT_WIRED (material certificate alone) or ABSTAINED |
| `lambda_conjecture_1` | bound training receipt; role advisory, provenance CONJECTURE_1, advisory_only true, gate_effect NONE, lambda_value < 1 | ADVISORY_NOT_RUN |

## Decisions

- `ACCEPT_BOUND`: receipt bytes match, and the signature verifies against a trust root supplied by the caller from outside the receipt.
- `ACCEPT_UNVERIFIED`: receipt bytes match, but the receipt is unsigned or no external trust root was supplied. Evidence stays UNVERIFIED.
- `ABSTAIN`: nothing to bind (receipt missing, no read receipt, no COFFEE training binding, abstention).
- `REJECT`: hash mismatch, schema drift, invalid signature, denied rights, silent fallback, overclaim, or advisory-boundary violation.

`live`, `measured` and `publication_eligible` in the result are always false. The validator never grants them. A claim of any of them, or of `wired`, is rejected unless the receipt signature is verified against an external trust root. For Lambda (Conjecture 1), `publication_eligible` is rejected even then.

## Command

    python3 contracts/training-receipt-wiring/validator.py ENVELOPE.json [--receipt RECEIPT] [--trust-roots ROOTS.json] [--artifact coffee_binding=PATH] [--artifact second_brain_read=PATH]
    python3 -m pytest -q tests/test_training_receipt_wiring_contract.py

Exit code 1 means REJECT; 2 means the envelope could not be read.
