#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Strict offline verifier for an a11oy DSSE receipt envelope.

    python3 scripts/verify_dsse_receipt.py ENVELOPE.json --key-id <64-hex> --pubkey cosign.pub
    python3 scripts/verify_dsse_receipt.py ENVELOPE.json --keymap keymap.json
    python3 scripts/verify_dsse_receipt.py --self-test

Rules:
  * Trust comes ONLY from the key map you pass in (key id -> public PEM file).
  * The key id is SHA-256 of the stripped ASCII public PEM, and the script checks
    that every mapped key really hashes to the id it is filed under.
  * A signature whose key id is not in the map is REJECTED. There is no
    fallback and no trial against other keys.
  * Exit 0 only when every signature verifies. Exit 1 otherwise. Exit 2 on bad input.
Needs the 'cryptography' package. Network is never used.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import tempfile
from pathlib import Path


def keyid_for_pem(pem_text: str) -> str:
    return hashlib.sha256(pem_text.strip().encode("ascii")).hexdigest()


def pae(payload_type: str, body: bytes) -> bytes:
    t = payload_type.encode("utf-8")
    return b"DSSEv1 " + str(len(t)).encode() + b" " + t + b" " + str(len(body)).encode() + b" " + body


def load_keymap(pairs: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for keyid, pem_text in pairs.items():
        actual = keyid_for_pem(pem_text)
        if actual != keyid:
            raise ValueError(f"key filed under {keyid[:16]}... hashes to {actual[:16]}...; refusing a mislabelled key")
        out[keyid] = pem_text
    return out


def verify_envelope(env: dict, keymap: dict[str, str]) -> tuple[bool, list[dict]]:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    results: list[dict] = []
    sigs = env.get("signatures") or []
    if not sigs or not env.get("payload") or not env.get("payloadType"):
        return False, [{"keyid": None, "verified": False, "reason": "no signature, payload or payloadType"}]
    body = base64.b64decode(env["payload"], validate=True)
    signed = pae(env["payloadType"], body)
    for s in sigs:
        keyid = str(s.get("keyid") or "")
        if keyid not in keymap:
            results.append({"keyid": keyid, "verified": False, "reason": "unknown key id (rejected, no fallback)"})
            continue
        try:
            pub = load_pem_public_key(keymap[keyid].encode("ascii"))
            if not isinstance(pub, ec.EllipticCurvePublicKey) or pub.curve.name != "secp256r1":
                raise ValueError("not a P-256 key")
            pub.verify(base64.b64decode(s["sig"], validate=True), signed, ec.ECDSA(hashes.SHA256()))
            results.append({"keyid": keyid, "verified": True})
        except InvalidSignature:
            results.append({"keyid": keyid, "verified": False, "reason": "signature mismatch"})
        except Exception as exc:  # malformed input is a failure, never a pass
            results.append({"keyid": keyid, "verified": False, "reason": type(exc).__name__})
    return all(r["verified"] for r in results), results


def self_test() -> int:
    """Prove the verifier on a THROWAWAY key. This is not an a11oy receipt."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    def mk():
        priv = ec.generate_private_key(ec.SECP256R1())
        pem = priv.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        return priv, pem

    priv, pem = mk()
    other, other_pem = mk()
    keyid = keyid_for_pem(pem)
    body = b'{"self_test":true}'
    ptype = "application/vnd.szl.khipu+json"

    def env_for(signer, kid):
        sig = signer.sign(pae(ptype, body), ec.ECDSA(hashes.SHA256()))
        return {"payloadType": ptype, "payload": base64.b64encode(body).decode(),
                "signatures": [{"keyid": kid, "sig": base64.b64encode(sig).decode()}]}

    km = load_keymap({keyid: pem})
    good, _ = verify_envelope(env_for(priv, keyid), km)
    unknown, r_unknown = verify_envelope(env_for(other, keyid_for_pem(other_pem)), km)
    wrong, _ = verify_envelope(env_for(other, keyid), km)  # claims the trusted id, wrong key
    tampered = env_for(priv, keyid)
    tampered["payload"] = base64.b64encode(b'{"self_test":false}').decode()
    tamp, _ = verify_envelope(tampered, km)
    ok = good and not unknown and not wrong and not tamp \
        and "no fallback" in r_unknown[0]["reason"]
    print(f"valid={good} unknown_key_rejected={not unknown} wrong_key_rejected={not wrong} tamper_rejected={not tamp}")
    print("SELF-TEST " + ("PASS" if ok else "FAIL") + " (throwaway key; not an a11oy receipt)")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("envelope", nargs="?")
    ap.add_argument("--key-id")
    ap.add_argument("--pubkey")
    ap.add_argument("--keymap", help="JSON file {key_id: path-to-public-pem}")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    try:
        if not a.envelope:
            raise ValueError("envelope path required")
        env = json.loads(Path(a.envelope).read_text())
        if a.keymap:
            raw = json.loads(Path(a.keymap).read_text())
            pairs = {k: Path(v).read_text() for k, v in raw.items()}
        elif a.key_id and a.pubkey:
            pairs = {a.key_id: Path(a.pubkey).read_text()}
        else:
            raise ValueError("pass --keymap, or --key-id with --pubkey (explicit key id required)")
        ok, results = verify_envelope(env, load_keymap(pairs))
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    for r in results:
        print(("VERIFIED " if r["verified"] else "REJECTED ") + (r["keyid"] or "-") + ("" if r["verified"] else "  " + r["reason"]))
    print("RESULT: " + ("VERIFIED" if ok else "NOT VERIFIED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
