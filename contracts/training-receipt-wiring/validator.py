#!/usr/bin/env python3
"""Training-receipt wiring contract validator (szl.training_receipt_wiring.v1).

Covers four wiring surfaces: Living Anatomy, second brain, COFFEE, and
Lambda (Conjecture 1). CPU-only, deterministic, standard library only.

Honesty rules enforced here:
  * A missing training receipt is NOT_RUN / UNKNOWN. Nothing is substituted
    (no mock, placeholder or fallback data); fallback_used=true is rejected.
  * The receipt is bound by sha256 of its exact bytes. A mismatch is REJECTED.
  * A signature counts only if it verifies against a trust root supplied by the
    caller from outside the receipt. An embedded key is not a trust root.
    Without that, the state stays UNVERIFIED (or TRUST_ROOT_UNKNOWN).
  * LIVE, MEASURED, publication_eligible or wired=true claims are rejected
    unless the receipt is signature-verified against an external trust root.
  * Second brain: training_authority stays NONE; all-rights-reserved,
    review-only, held-out-eval and unknown-rights sources are DENIED; a missing
    read receipt keeps the surface NOT_WIRED.
  * COFFEE: a material certificate (coffee_tmm_1d) is not evidence that COFFEE
    entered model training. Training wiring needs a training_binding whose
    training_receipt_sha256 equals the bound training receipt.
  * Lambda (Conjecture 1): advisory only, provenance CONJECTURE_1, gate_effect
    NONE. It can never be publication_eligible and never changes a gate.
  * This module never signs, never writes receipts, and never touches trainers.

Usage:
  python3 validator.py ENVELOPE.json [--receipt RECEIPT_FILE]
      [--trust-roots TRUST_ROOTS.json] [--artifact NAME=PATH ...]
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

SCHEMA_ID = "szl.training_receipt_wiring.v1"
SURFACES = ("living_anatomy", "second_brain", "coffee", "lambda_conjecture_1")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
UTC_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$")
CLAIM_KEYS = ("live", "measured", "publication_eligible", "wired")
DENIED_RIGHTS = ("all-rights-reserved", "review-only", "held-out-eval", "unknown")
ALLOWED_RIGHTS = ("public-open", "internal-approved")
LAMBDA_FORMULA = "Lambda (Conjecture 1 \u2014 advisory, NOT a theorem)"

TOP_KEYS = {"schema", "surface", "subject", "training_receipt", "claims", "fallback_used",
            "living_anatomy", "second_brain", "coffee", "lambda_conjecture_1"}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class _Result:
    def __init__(self, surface: Any) -> None:
        self.surface = surface if surface in SURFACES else "UNKNOWN"
        self.errors: list[str] = []
        self.reasons: list[str] = []
        self.receipt_state = "NOT_RUN"
        self.signature_state = "UNKNOWN"
        self.trust_root_state = "TRUST_ROOT_UNKNOWN"
        self.surface_state = "UNKNOWN"
        self.decision = "ABSTAIN"

    def err(self, msg: str) -> None:
        self.errors.append(msg)

    def out(self) -> dict[str, Any]:
        if self.errors:
            self.decision = "REJECT"
        evidence = "UNKNOWN"
        if self.decision == "ACCEPT_BOUND" and self.signature_state == "SIGNED_VERIFIED":
            evidence = "VERIFIED"
        elif self.receipt_state == "PRESENT":
            evidence = "UNVERIFIED"
        return {
            "schema": SCHEMA_ID,
            "surface": self.surface,
            "decision": self.decision,
            "receipt_state": self.receipt_state,
            "signature_state": self.signature_state,
            "trust_root_state": self.trust_root_state,
            "surface_state": self.surface_state,
            "evidence_state": evidence,
            "live": False,
            "measured": False,
            "publication_eligible": False,
            "training_authority": "NONE",
            "advisory_only": self.surface == "lambda_conjecture_1",
            "errors": list(self.errors),
            "reasons": list(self.reasons),
        }


def _is_sha(v: Any) -> bool:
    return isinstance(v, str) and bool(SHA256_RE.fullmatch(v))


def _check_keys(obj: dict, allowed: set[str], where: str, r: _Result) -> None:
    extra = sorted(set(obj) - allowed)
    if extra:
        r.err(f"SCHEMA_DRIFT: unexpected field(s) in {where}: {', '.join(extra)}")


def _verify_ed25519(pubkey_b64: str, sig_b64: str, message: bytes) -> bool | None:
    """True/False if verification ran; None if no Ed25519 implementation exists."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except Exception:
        return None
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(pubkey_b64, validate=True))
        key.verify(base64.b64decode(sig_b64, validate=True), message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _claims(env: dict, r: _Result, verified: bool) -> dict[str, bool]:
    claims = env.get("claims")
    out = {k: False for k in CLAIM_KEYS}
    if not isinstance(claims, dict):
        r.err("SCHEMA_DRIFT: claims must be an object")
        return out
    _check_keys(claims, set(CLAIM_KEYS), "claims", r)
    for k, v in claims.items():
        if k in CLAIM_KEYS:
            if not isinstance(v, bool):
                r.err(f"SCHEMA_DRIFT: claims.{k} must be boolean")
            else:
                out[k] = v
    for k in CLAIM_KEYS:
        if out[k] and not verified:
            r.err(f"OVERCLAIM: claims.{k}=true without a training receipt signature verified against an external trust root")
    if out["publication_eligible"] and r.surface == "lambda_conjecture_1":
        r.err("ADVISORY_BOUNDARY: Lambda (Conjecture 1) is advisory and can never be publication_eligible")
    return out


def _receipt(env: dict, receipt_bytes: bytes | None, trust_roots: dict | None, r: _Result) -> bool:
    """Returns True only when the receipt signature verified against an external trust root."""
    tr = env.get("training_receipt")
    if tr is None and receipt_bytes is None:
        r.receipt_state = "NOT_RUN"
        r.signature_state = "UNKNOWN"
        r.reasons.append("training receipt missing: state NOT_RUN, evidence UNKNOWN; no substitute data used")
        return False
    if tr is None or receipt_bytes is None:
        r.receipt_state = "UNKNOWN"
        r.err("RECEIPT_UNBOUND: envelope receipt reference and receipt bytes must both be present or both absent")
        return False
    if not isinstance(tr, dict):
        r.err("SCHEMA_DRIFT: training_receipt must be an object or null")
        return False
    _check_keys(tr, {"sha256", "kind", "source", "signature"}, "training_receipt", r)
    if not _is_sha(tr.get("sha256")):
        r.err("SCHEMA_DRIFT: training_receipt.sha256 must be 64 lowercase hex characters")
        return False
    if not isinstance(tr.get("kind"), str) or not tr.get("kind"):
        r.err("SCHEMA_DRIFT: training_receipt.kind must be a non-empty string")
    actual = sha256_bytes(receipt_bytes)
    if actual != tr["sha256"]:
        r.receipt_state = "HASH_MISMATCH"
        r.err(f"HASH_MISMATCH: training receipt bytes sha256 {actual} != declared {tr['sha256']}")
        return False
    r.receipt_state = "PRESENT"

    sig = tr.get("signature")
    if sig is None:
        r.signature_state = "SIGNATURE_ABSENT"
        r.reasons.append("training receipt unsigned: UNVERIFIED")
        return False
    if not isinstance(sig, dict):
        r.err("SCHEMA_DRIFT: training_receipt.signature must be an object or null")
        return False
    _check_keys(sig, {"alg", "key_id", "value_b64"}, "training_receipt.signature", r)
    if sig.get("alg") != "ed25519" or not isinstance(sig.get("key_id"), str) or not isinstance(sig.get("value_b64"), str):
        r.err("SCHEMA_DRIFT: signature must carry alg=ed25519, key_id and value_b64")
        r.signature_state = "UNVERIFIED"
        return False
    roots = (trust_roots or {}).get("keys") if isinstance(trust_roots, dict) else None
    if not isinstance(roots, dict) or sig["key_id"] not in roots:
        r.signature_state = "SIGNED_UNVERIFIED"
        r.trust_root_state = "TRUST_ROOT_UNKNOWN"
        r.reasons.append("signature present but no external trust root for key_id: UNVERIFIED (an embedded key is not a trust root)")
        return False
    r.trust_root_state = "TRUST_ROOT_PRESENT"
    ok = _verify_ed25519(roots[sig["key_id"]], sig["value_b64"], receipt_bytes)
    if ok is None:
        r.signature_state = "SIGNED_UNVERIFIED"
        r.reasons.append("no Ed25519 verifier available: signature NOT_RUN, state UNVERIFIED")
        return False
    if not ok:
        r.signature_state = "SIGNATURE_INVALID"
        r.err("SIGNATURE_INVALID: signature does not verify against the external trust root")
        return False
    r.signature_state = "SIGNED_VERIFIED"
    return True


def _artifact(artifacts: dict[str, bytes] | None, name: str) -> bytes | None:
    if not artifacts:
        return None
    return artifacts.get(name)


def _living_anatomy(env: dict, r: _Result, claims: dict[str, bool]) -> None:
    la = env.get("living_anatomy", {})
    if not isinstance(la, dict):
        r.err("SCHEMA_DRIFT: living_anatomy must be an object")
        return
    _check_keys(la, {"rendered_from", "snapshot_manifest_sha256"}, "living_anatomy", r)
    rendered = la.get("rendered_from", "training_receipt" if r.receipt_state == "PRESENT" else "none")
    if rendered not in ("training_receipt", "snapshot", "none"):
        r.err("SCHEMA_DRIFT: living_anatomy.rendered_from invalid")
    if "snapshot_manifest_sha256" in la and not _is_sha(la["snapshot_manifest_sha256"]):
        r.err("SCHEMA_DRIFT: living_anatomy.snapshot_manifest_sha256 must be sha256")
    if r.receipt_state != "PRESENT":
        if rendered == "training_receipt":
            r.err("SILENT_FALLBACK: rendered_from=training_receipt but no bound training receipt")
        r.surface_state = "NOT_RUN" if r.receipt_state == "NOT_RUN" else "UNKNOWN"
        return
    if rendered != "training_receipt":
        r.surface_state = "UNKNOWN"
        r.reasons.append("bound receipt present but view not rendered from it")
        return
    r.surface_state = "RECEIPT_BOUND_VERIFIED" if r.signature_state == "SIGNED_VERIFIED" else "RECEIPT_BOUND_UNVERIFIED"


def _second_brain(env: dict, r: _Result, claims: dict[str, bool], artifacts) -> None:
    sb = env.get("second_brain")
    if not isinstance(sb, dict):
        r.err("SCHEMA_DRIFT: second_brain object required for surface second_brain")
        return
    _check_keys(sb, {"read_receipt", "training_authority"}, "second_brain", r)
    if sb.get("training_authority") != "NONE":
        r.err("AUTHORITY: second_brain.training_authority must stay NONE (use of second-brain content in training needs Stephen's named yes)")
    rr = sb.get("read_receipt")
    if rr is None:
        r.surface_state = "NOT_WIRED"
        r.reasons.append("no second-brain read receipt: training read of the second brain is NOT_RUN")
        if claims["wired"]:
            r.err("OVERCLAIM: claims.wired=true without a second-brain read receipt")
        return
    if not isinstance(rr, dict):
        r.err("SCHEMA_DRIFT: second_brain.read_receipt must be an object or null")
        return
    _check_keys(rr, {"target", "sha256", "read_at_utc", "derived_from"}, "second_brain.read_receipt", r)
    if rr.get("target") not in ("feed", "training_index"):
        r.err("DENIED_NOT_IN_CONTRACT: read_receipt.target must be feed or training_index")
    if not _is_sha(rr.get("sha256")):
        r.err("SCHEMA_DRIFT: read_receipt.sha256 must be sha256")
    if not isinstance(rr.get("read_at_utc"), str) or not UTC_RE.fullmatch(rr.get("read_at_utc", "")):
        r.err("SCHEMA_DRIFT: read_receipt.read_at_utc must be a UTC timestamp ending in Z")
    derived = rr.get("derived_from")
    denied = False
    if not isinstance(derived, list) or not derived:
        r.err("LINEAGE_MISSING: read_receipt.derived_from must list at least one source")
    else:
        for i, src in enumerate(derived):
            if not isinstance(src, dict):
                r.err(f"SCHEMA_DRIFT: derived_from[{i}] must be an object")
                continue
            _check_keys(src, {"source", "sha256", "rights"}, f"derived_from[{i}]", r)
            if not isinstance(src.get("source"), str) or not src.get("source"):
                r.err(f"SCHEMA_DRIFT: derived_from[{i}].source required")
            if not _is_sha(src.get("sha256")):
                r.err(f"SCHEMA_DRIFT: derived_from[{i}].sha256 must be sha256")
            rights = src.get("rights")
            if rights in DENIED_RIGHTS:
                denied = True
                r.err(f"DENIED_RIGHTS: derived_from[{i}] rights={rights} stays denied for training")
            elif rights not in ALLOWED_RIGHTS:
                denied = True
                r.err(f"DENIED_RIGHTS: derived_from[{i}] rights={rights!r} not an allowed rights label")
    content = _artifact(artifacts, "second_brain_read")
    if content is not None and _is_sha(rr.get("sha256")) and sha256_bytes(content) != rr["sha256"]:
        r.err("HASH_MISMATCH: second-brain read content bytes do not match read_receipt.sha256")
    if denied:
        r.surface_state = "DENIED"
        return
    if r.errors:
        r.surface_state = "UNKNOWN"
        return
    if r.receipt_state != "PRESENT":
        r.surface_state = "READ_RECEIPT_UNBOUND"
        r.reasons.append("read receipt present but no bound training receipt")
        return
    if content is None:
        r.surface_state = "READ_RECEIPT_CONTENT_NOT_CHECKED"
        r.reasons.append("read receipt content bytes not supplied: content hash NOT_RUN")
        return
    r.surface_state = "READ_RECEIPT_BOUND"


def _coffee(env: dict, r: _Result, claims: dict[str, bool], artifacts) -> None:
    cf = env.get("coffee")
    if not isinstance(cf, dict):
        r.err("SCHEMA_DRIFT: coffee object required for surface coffee")
        return
    _check_keys(cf, {"abstained", "material_binding", "training_binding"}, "coffee", r)
    if "abstained" in cf and not isinstance(cf["abstained"], bool):
        r.err("SCHEMA_DRIFT: coffee.abstained must be boolean")
    mb = cf.get("material_binding")
    if mb is not None:
        if not isinstance(mb, dict):
            r.err("SCHEMA_DRIFT: coffee.material_binding must be an object or null")
        else:
            _check_keys(mb, {"binding_sha256", "receipt_sha256", "coffee_program_sha256", "contract_id",
                             "physical_validation", "honesty"}, "coffee.material_binding", r)
            for k in ("binding_sha256", "receipt_sha256", "coffee_program_sha256"):
                if not _is_sha(mb.get(k)):
                    r.err(f"SCHEMA_DRIFT: coffee.material_binding.{k} must be sha256")
            if not isinstance(mb.get("contract_id"), str) or not mb.get("contract_id"):
                r.err("SCHEMA_DRIFT: coffee.material_binding.contract_id required")
            data = _artifact(artifacts, "coffee_binding")
            if data is None:
                r.reasons.append("COFFEE material binding bytes not supplied: binding hash NOT_RUN")
            elif _is_sha(mb.get("binding_sha256")) and sha256_bytes(data) != mb["binding_sha256"]:
                r.err("HASH_MISMATCH: COFFEE material binding bytes do not match binding_sha256")
            else:
                try:
                    doc = json.loads(data)
                    inner = doc.get("receipt_sha256")
                    prog = ((doc.get("receipt") or {}).get("inputs_sha256") or {}).get("coffee_program")
                    if inner != mb.get("receipt_sha256"):
                        r.err("HASH_MISMATCH: COFFEE binding receipt_sha256 differs from the binding file")
                    if prog != mb.get("coffee_program_sha256"):
                        r.err("HASH_MISMATCH: COFFEE program sha256 differs from the binding file")
                except (ValueError, AttributeError):
                    r.err("SCHEMA_DRIFT: COFFEE material binding file is not the expected JSON object")
    tb = cf.get("training_binding")
    if cf.get("abstained") is True:
        r.surface_state = "ABSTAINED"
        r.reasons.append("COFFEE abstention preserved: UNKNOWN, not a pass")
        if claims["wired"] or tb is not None:
            r.err("ABSTENTION_OVERRIDDEN: abstained COFFEE cannot also claim wiring")
        return
    if tb is None:
        r.surface_state = "NOT_WIRED"
        r.reasons.append("no COFFEE training binding: a COFFEE material certificate is not evidence that COFFEE entered model training")
        if claims["wired"]:
            r.err("OVERCLAIM: claims.wired=true without a COFFEE training binding")
        return
    if not isinstance(tb, dict):
        r.err("SCHEMA_DRIFT: coffee.training_binding must be an object or null")
        return
    _check_keys(tb, {"training_receipt_sha256", "coffee_corpus_sha256", "coffee_corpus_id"}, "coffee.training_binding", r)
    for k in ("training_receipt_sha256", "coffee_corpus_sha256"):
        if not _is_sha(tb.get(k)):
            r.err(f"SCHEMA_DRIFT: coffee.training_binding.{k} must be sha256")
    declared = (env.get("training_receipt") or {}).get("sha256") if isinstance(env.get("training_receipt"), dict) else None
    if r.receipt_state != "PRESENT":
        r.surface_state = "UNKNOWN"
        r.err("COFFEE_BINDING_UNBOUND: COFFEE training binding without a bound training receipt")
        return
    if tb.get("training_receipt_sha256") != declared:
        r.err("HASH_MISMATCH: coffee.training_binding.training_receipt_sha256 != bound training receipt sha256")
        r.surface_state = "UNKNOWN"
        return
    if r.errors:
        r.surface_state = "UNKNOWN"
        return
    r.surface_state = "TRAINING_BINDING_PRESENT_UNVERIFIED" if r.signature_state != "SIGNED_VERIFIED" else "TRAINING_BINDING_VERIFIED"


def _lambda(env: dict, r: _Result, claims: dict[str, bool]) -> None:
    lm = env.get("lambda_conjecture_1")
    if not isinstance(lm, dict):
        r.err("SCHEMA_DRIFT: lambda_conjecture_1 object required for surface lambda_conjecture_1")
        return
    _check_keys(lm, {"role", "provenance", "advisory_only", "formula", "lambda_value", "gate_effect"}, "lambda_conjecture_1", r)
    if lm.get("role") != "advisory":
        r.err("ADVISORY_BOUNDARY: lambda_conjecture_1.role must be advisory")
    if lm.get("provenance") != "CONJECTURE_1":
        r.err("ADVISORY_BOUNDARY: lambda_conjecture_1.provenance must be CONJECTURE_1")
    if lm.get("advisory_only") is not True:
        r.err("ADVISORY_BOUNDARY: lambda_conjecture_1.advisory_only must be true")
    if "formula" in lm and lm.get("formula") != LAMBDA_FORMULA:
        r.err("LOCKED_FORMULA: lambda_conjecture_1.formula text differs from the locked advisory label")
    if "gate_effect" in lm and lm.get("gate_effect") != "NONE":
        r.err("GATE_PRESERVATION: lambda_conjecture_1.gate_effect must be NONE")
    v = lm.get("lambda_value")
    if v is not None:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not (0 <= v < 1):
            r.err("ADVISORY_BOUNDARY: lambda_value must be null or a number 0 <= v < 1 (never 100%)")
    if r.receipt_state != "PRESENT":
        r.surface_state = "ADVISORY_NOT_RUN"
    elif r.signature_state == "SIGNED_VERIFIED":
        r.surface_state = "ADVISORY_RECEIPT_BOUND_VERIFIED"
    else:
        r.surface_state = "ADVISORY_RECEIPT_BOUND_UNVERIFIED"


def validate(envelope: Any, receipt_bytes: bytes | None = None, trust_roots: dict | None = None,
             artifacts: dict[str, bytes] | None = None) -> dict[str, Any]:
    """Validate one wiring envelope. Pure function; deterministic; never raises on bad input."""
    surface = envelope.get("surface") if isinstance(envelope, dict) else None
    r = _Result(surface)
    if not isinstance(envelope, dict):
        r.err("SCHEMA_DRIFT: envelope must be a JSON object")
        return r.out()
    _check_keys(envelope, TOP_KEYS, "envelope", r)
    if envelope.get("schema") != SCHEMA_ID:
        r.err(f"SCHEMA_DRIFT: schema must be {SCHEMA_ID}")
    if surface not in SURFACES:
        r.err(f"SCHEMA_DRIFT: surface must be one of {', '.join(SURFACES)}")
    for k in ("subject", "training_receipt", "claims"):
        if k not in envelope:
            r.err(f"SCHEMA_DRIFT: missing required field {k}")
    subj = envelope.get("subject")
    if not isinstance(subj, dict):
        r.err("SCHEMA_DRIFT: subject must be an object")
    else:
        _check_keys(subj, {"kind", "id"}, "subject", r)
        if subj.get("kind") not in ("model", "student", "run", "organ", "dataset"):
            r.err("SCHEMA_DRIFT: subject.kind invalid")
        if not isinstance(subj.get("id"), str) or not subj.get("id"):
            r.err("SCHEMA_DRIFT: subject.id must be a non-empty string")
    if "fallback_used" in envelope:
        if envelope["fallback_used"] is True:
            r.err("SILENT_FALLBACK: fallback_used=true; mock or placeholder data is never accepted")
        elif envelope["fallback_used"] is not False:
            r.err("SCHEMA_DRIFT: fallback_used must be boolean")
    for s in SURFACES:
        if s in envelope and s != surface and not (s == "living_anatomy" and surface == "living_anatomy"):
            r.err(f"SCHEMA_DRIFT: block {s} present but surface is {surface}")

    verified = _receipt(envelope, receipt_bytes, trust_roots, r)
    claims = _claims(envelope, r, verified)

    if surface == "living_anatomy":
        _living_anatomy(envelope, r, claims)
    elif surface == "second_brain":
        _second_brain(envelope, r, claims, artifacts)
    elif surface == "coffee":
        _coffee(envelope, r, claims, artifacts)
    elif surface == "lambda_conjecture_1":
        _lambda(envelope, r, claims)

    if not r.errors:
        if r.receipt_state == "PRESENT" and r.surface_state not in ("NOT_WIRED", "ABSTAINED", "READ_RECEIPT_UNBOUND"):
            r.decision = "ACCEPT_BOUND" if verified else "ACCEPT_UNVERIFIED"
        else:
            r.decision = "ABSTAIN"
    return r.out()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate a training-receipt wiring envelope (CPU-only, read-only).")
    ap.add_argument("envelope")
    ap.add_argument("--receipt")
    ap.add_argument("--trust-roots")
    ap.add_argument("--artifact", action="append", default=[], help="NAME=PATH, e.g. coffee_binding=receipts/coffee-material-binding.json")
    a = ap.parse_args(argv)
    try:
        env = json.loads(Path(a.envelope).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(json.dumps({"decision": "REJECT", "errors": [f"envelope unreadable: {e}"]}))
        return 2
    receipt = Path(a.receipt).read_bytes() if a.receipt else None
    roots = json.loads(Path(a.trust_roots).read_text(encoding="utf-8")) if a.trust_roots else None
    arts = {}
    for item in a.artifact:
        name, _, p = item.partition("=")
        arts[name] = Path(p).read_bytes()
    res = validate(env, receipt, roots, arts)
    print(json.dumps(res, indent=2, sort_keys=True))
    return 1 if res["decision"] == "REJECT" else 0


if __name__ == "__main__":
    sys.exit(main())
