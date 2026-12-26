"""Full 256-bit SPKI pin + fail-closed owner key registry for the forge-family wall.

Stdlib unittest, no network. The real SZL-Forge-1.5B-ReceiptAgent owner key and
both owner-signed receipts are committed under tests/fixtures/receipt_agent_owner_receipts
(copied byte-exact from the public HF repo at revision
ef4846e52ee8b9a9e4d2014a1339fb14781e54c8). Attacker keys are synthetic ed25519.
"""
import base64
import copy
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
TARGET = os.environ.get("FORGE_PIN_TARGET") or str(ROOT / "a11oy_forge_family.py")
_spec = importlib.util.spec_from_file_location("forge_spki_under_test", TARGET)
FORGE = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(FORGE)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "receipt_agent_owner_receipts"
REAL_FILES = {name: (FIXTURES / name).read_bytes() for name in FORGE._RECEIPT_FILES}
FIXTURE_DIGESTS = (
    {"name": "owner_pubkey.json", "sha256": "c5b47506f7ccffaf526030274c9f8766c07e6f183255972e9b95ad84f13b75be"},
    {"name": "training_receipt.signed.json", "sha256": "2e9a364a91550a77d4e0a6e20d6c8ff5a9da69defe94f12cd3b62b10a113b323"},
    {"name": "eval_receipt.signed.json", "sha256": "9c190a1b2ded20bdd22b663cb139cbf008ca045a9e361acc265faa60c5053ac2"},
)
RECEIPT_AGENT = next(m for m in FORGE._MODELS if m["model"] == "receiptagent")
KHIPU = next(m for m in FORGE._MODELS if m["model"] == "khipu")
REAL_FULL = "e7f01810aaa97394bd97a292349c9e3b0199d3ae6fece931c1f86a3101ad453d"
ENV_NAMES = [m["pinEnv"] for m in FORGE._MODELS] + ["A11OY_TEST_SPKI_PIN"]


def _signed_files(private_key):
    spki = private_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    spki_b64 = base64.b64encode(spki).decode("ascii")
    full = hashlib.sha256(spki).hexdigest()
    key_id = full[:16]

    def receipt(payload):
        canonical = FORGE._canonical(payload)
        return {"payload": payload, "canonical": canonical,
                "signatureBase64": base64.b64encode(private_key.sign(canonical.encode("utf-8"))).decode("ascii"),
                "publicKeySpkiBase64": spki_b64, "keyId": key_id}

    training = receipt({"kind": "training-receipt", "keyId": key_id, "baseModel": "synthetic",
                        "trainedAt": "2026-12-26T00:00:00Z", "finalTrainLoss": 0.1})
    evaluation = receipt({"kind": "evaluation-receipt", "keyId": key_id, "evaluatedAt": "2026-12-26T00:00:01Z",
                          "trainingReceiptSha256": hashlib.sha256(training["canonical"].encode("utf-8")).hexdigest(),
                          "planValid": 6, "planTotal": 6, "groundingCorrect": 6, "groundingTotal": 6,
                          "abstainCorrect": 6, "abstainTotal": 6, "hallucinatedCitationCount": 0})
    files = {"owner_pubkey.json": json.dumps({"algo": "ed25519", "keyId": key_id, "publicKeySpkiBase64": spki_b64}).encode(),
             "training_receipt.signed.json": json.dumps(training).encode(),
             "eval_receipt.signed.json": json.dumps(evaluation).encode()}
    return files, key_id, full, spki_b64


ATTACKER_FILES, ATTACKER_KEYID, ATTACKER_FULL, ATTACKER_SPKI = _signed_files(Ed25519PrivateKey.generate())
ATTACKER_ENTRY = {"keyId": ATTACKER_KEYID, "spkiSha256": ATTACKER_FULL,
                  "publicKeySpkiBase64": ATTACKER_SPKI, "algo": "ed25519", "status": "active"}


def _env(pin_env=None, value=None):
    env = {k: v for k, v in os.environ.items() if k not in ENV_NAMES}
    if pin_env and value is not None:
        env[pin_env] = value
    return mock.patch.dict(os.environ, env, clear=True)


def _sig_layer(band):
    return band["verificationLayers"]["receiptSignatureValidity"]


def _registry_doc(keys):
    return {"schema": "szl-owner-key-registry/v1", "keys": keys}


def _real_entry():
    doc = json.loads(FORGE._OWNER_KEY_REGISTRY_PATH.read_text(encoding="utf-8"))
    return copy.deepcopy(doc["keys"][0])


class _TmpRegistry:
    def __init__(self, doc):
        self.doc = doc

    def __enter__(self):
        self._dir = tempfile.TemporaryDirectory()
        path = Path(self._dir.name) / "registry.json"
        path.write_text(self.doc if isinstance(self.doc, str) else json.dumps(self.doc), encoding="utf-8")
        self.path = path
        return path

    def __exit__(self, *exc):
        self._dir.cleanup()
        return False


class FixtureIntegrity(unittest.TestCase):
    def test_fixtures_are_the_published_bytes(self):
        for row in FIXTURE_DIGESTS:
            with self.subTest(name=row["name"]):
                self.assertEqual(hashlib.sha256(REAL_FILES[row["name"]]).hexdigest(), row["sha256"])


class FullSpkiPin(unittest.TestCase):
    def test_builtin_full_pins_are_256_bit_and_extend_the_key_id(self):
        for cfg in FORGE._MODELS:
            with self.subTest(model=cfg["model"]):
                self.assertRegex(cfg["builtinSpkiSha256"], r"^[0-9a-f]{64}$")
                self.assertEqual(cfg["builtinSpkiSha256"][:16], cfg["builtinKeyId"])
        self.assertEqual(RECEIPT_AGENT["builtinSpkiSha256"], REAL_FULL)

    def test_real_receipt_agent_receipts_verify_under_full_code_pin(self):
        with _env():
            band = FORGE._band_for_model(RECEIPT_AGENT, REAL_FILES, 0.0)
        layer = _sig_layer(band)
        self.assertEqual(band["keyTrust"], "CODE_PINNED")
        self.assertEqual(band["pinStrength"], "SPKI_SHA256_256BIT")
        self.assertEqual(band["spkiSha256"], REAL_FULL)
        self.assertIs(layer["training"], True)
        self.assertIs(layer["evaluation"], True)
        self.assertIs(layer["verified"], True)
        self.assertEqual(layer["trustBoundary"], "CODE_PINNED_OWNER_KEY")
        self.assertEqual(layer["ownerKeyRegistry"], "REGISTRY_ADMITTED")

    def test_real_receipts_verify_with_full_env_pin(self):
        with _env(RECEIPT_AGENT["pinEnv"], REAL_FULL):
            band = FORGE._band_for_model(RECEIPT_AGENT, REAL_FILES, 0.0)
        self.assertEqual(band["keyTrust"], "PINNED")
        self.assertEqual(band["pinStrength"], "SPKI_SHA256_256BIT")
        self.assertIs(_sig_layer(band)["verified"], True)

    def test_real_receipts_with_legacy_16hex_env_pin_are_upgraded_to_full_check(self):
        with _env(RECEIPT_AGENT["pinEnv"], RECEIPT_AGENT["builtinKeyId"]):
            band = FORGE._band_for_model(RECEIPT_AGENT, REAL_FILES, 0.0)
        self.assertEqual(band["keyTrust"], "PINNED")
        self.assertEqual(band["pinStrength"], "SPKI_SHA256_256BIT")
        self.assertIs(_sig_layer(band)["verified"], True)

    def test_attacker_key_refused_under_full_code_pin(self):
        with _env():
            band = FORGE._band_for_model(RECEIPT_AGENT, ATTACKER_FILES, 0.0)
        self.assertEqual(band["keyTrust"], "PIN_MISMATCH")
        self.assertIs(_sig_layer(band)["verified"], False)
        self.assertIs(band["verified"], False)

    def test_wrong_full_spki_env_pin_refuses_real_key(self):
        for value in (ATTACKER_FULL, "0" * 64, REAL_FULL[:-1] + ("0" if REAL_FULL[-1] != "0" else "1")):
            with self.subTest(pin=value):
                with _env(RECEIPT_AGENT["pinEnv"], value):
                    band = FORGE._band_for_model(RECEIPT_AGENT, REAL_FILES, 0.0)
                self.assertEqual(band["keyTrust"], "PIN_MISMATCH")
                self.assertIs(_sig_layer(band)["verified"], False)

    def test_malformed_full_pin_refuses(self):
        for value in (REAL_FULL.upper(), REAL_FULL[:63], REAL_FULL + "0", REAL_FULL[:32], "g" * 64):
            with self.subTest(pin=value):
                with _env(RECEIPT_AGENT["pinEnv"], value):
                    band = FORGE._band_for_model(RECEIPT_AGENT, REAL_FILES, 0.0)
                self.assertEqual(band["keyTrust"], "PIN_MISMATCH")
                self.assertIsNone(band["pinStrength"])
                self.assertIs(_sig_layer(band)["verified"], False)

    def test_truncated_prefix_collision_cannot_pass_full_pin(self):
        # Simulate a key whose 64-bit keyId collides with the committed pin but
        # whose full SPKI sha256 differs: the full builtin pin must refuse it,
        # both with no env pin and with the legacy 16-hex env pin.
        colliding = dict(KHIPU, builtinKeyId=ATTACKER_KEYID,
                         builtinSpkiSha256=ATTACKER_KEYID + ("f" * 48 if ATTACKER_FULL[16:] != "f" * 48 else "e" * 48),
                         pinEnv="A11OY_TEST_SPKI_PIN")
        for value in (None, ATTACKER_KEYID):
            with self.subTest(pin=value):
                with _env("A11OY_TEST_SPKI_PIN", value):
                    band = FORGE._band_for_model(colliding, ATTACKER_FILES, 0.0)
                self.assertEqual(band["keyTrust"], "PIN_MISMATCH")
                self.assertIs(_sig_layer(band)["verified"], False)

    def test_legacy_16hex_env_pin_still_supported_for_rotation(self):
        # An explicit legacy pin to a key that is not the committed one is the
        # documented rotation path; it is reported as 64-bit, never upgraded.
        cfg = dict(KHIPU, pinEnv="A11OY_TEST_SPKI_PIN")
        with _env("A11OY_TEST_SPKI_PIN", ATTACKER_KEYID):
            band = FORGE._band_for_model(cfg, ATTACKER_FILES, 0.0)
        self.assertEqual(band["keyTrust"], "PINNED")
        self.assertEqual(band["pinStrength"], "KEYID_64BIT_LEGACY")
        self.assertIs(_sig_layer(band)["verified"], True)

    def test_builtin_without_full_pin_reports_legacy_strength(self):
        cfg = {k: v for k, v in KHIPU.items() if k != "builtinSpkiSha256"}
        cfg = dict(cfg, builtinKeyId=ATTACKER_KEYID, pinEnv="A11OY_TEST_SPKI_PIN")
        with _env():
            band = FORGE._band_for_model(cfg, ATTACKER_FILES, 0.0)
        self.assertEqual(band["keyTrust"], "CODE_PINNED")
        self.assertEqual(band["pinStrength"], "KEYID_64BIT_LEGACY")


class OwnerKeyRegistry(unittest.TestCase):
    def test_committed_registry_loads_and_matches_code_pin(self):
        reg = FORGE.load_owner_key_registry()
        self.assertEqual(set(reg), {RECEIPT_AGENT["builtinKeyId"]})
        entry = reg[RECEIPT_AGENT["builtinKeyId"]]
        self.assertEqual(entry["spkiSha256"], RECEIPT_AGENT["builtinSpkiSha256"])
        self.assertEqual(entry["status"], "active")
        owner = json.loads(REAL_FILES["owner_pubkey.json"])
        self.assertEqual(entry["publicKeySpkiBase64"], owner["publicKeySpkiBase64"])

    def assertTrustRoot(self, doc, code):
        with _TmpRegistry(doc) as path:
            with self.assertRaises(FORGE.TrustRootError) as ctx:
                FORGE.load_owner_key_registry(path)
        self.assertEqual(ctx.exception.code, code)

    def test_duplicate_key_id_is_ambiguous_in_either_order(self):
        good = _real_entry()
        other = dict(good, publicKeySpkiBase64=ATTACKER_SPKI, spkiSha256=ATTACKER_FULL)
        for keys in ([good, other], [other, good], [good, copy.deepcopy(good)]):
            with self.subTest(order=[k["spkiSha256"][:8] for k in keys]):
                self.assertTrustRoot(_registry_doc(keys), "TRUST_ROOT_AMBIGUOUS")

    def test_duplicate_spki_under_two_key_ids_is_ambiguous(self):
        good = _real_entry()
        twin = dict(good, keyId="0" * 16)
        self.assertTrustRoot(_registry_doc([good, twin]), "TRUST_ROOT_AMBIGUOUS")

    def test_invalid_registries_fail_closed(self):
        good = _real_entry()
        cases = {
            "not_json": "{",
            "wrong_schema": {"schema": "other", "keys": [good]},
            "no_keys": _registry_doc([]),
            "spki_sha_does_not_recompute": _registry_doc([dict(good, spkiSha256=ATTACKER_FULL)]),
            "key_id_not_prefix": _registry_doc([dict(good, keyId=ATTACKER_KEYID)]),
            "truncated_spki_sha": _registry_doc([dict(good, spkiSha256=good["spkiSha256"][:16])]),
            "uppercase_key_id": _registry_doc([dict(good, keyId=good["keyId"].upper())]),
            "wrong_algo": _registry_doc([dict(good, algo="ecdsa-p256")]),
            "bad_spki": _registry_doc([dict(good, publicKeySpkiBase64="not base64!!")]),
        }
        for name, doc in cases.items():
            with self.subTest(case=name):
                self.assertTrustRoot(doc, "TRUST_ROOT_INVALID")

    def test_missing_registry_fails_closed(self):
        with self.assertRaises(FORGE.TrustRootError) as ctx:
            FORGE.load_owner_key_registry(Path(tempfile.gettempdir()) / "does-not-exist-szl-registry.json")
        self.assertEqual(ctx.exception.code, "TRUST_ROOT_INVALID")

    def _band_with_registry(self, doc):
        with _TmpRegistry(doc) as path, mock.patch.object(FORGE, "_OWNER_KEY_REGISTRY_PATH", path), _env():
            return FORGE._band_for_model(RECEIPT_AGENT, REAL_FILES, 0.0)

    def test_band_fails_closed_on_ambiguous_registry(self):
        good = _real_entry()
        band = self._band_with_registry(_registry_doc([good, copy.deepcopy(good)]))
        self.assertEqual(band["keyTrust"], "TRUST_ROOT_AMBIGUOUS")
        self.assertEqual(_sig_layer(band)["trustBoundary"], "TRUST_ROOT_AMBIGUOUS_FAIL_CLOSED")
        self.assertIs(_sig_layer(band)["verified"], False)
        self.assertIs(band["verified"], False)

    def test_band_fails_closed_on_invalid_registry(self):
        band = self._band_with_registry("{")
        self.assertEqual(band["keyTrust"], "TRUST_ROOT_INVALID")
        self.assertIs(_sig_layer(band)["verified"], False)

    def test_band_fails_closed_when_registry_lacks_committed_pin(self):
        band = self._band_with_registry(_registry_doc([ATTACKER_ENTRY]))
        self.assertEqual(band["keyTrust"], "TRUST_ROOT_INVALID")
        self.assertEqual(_sig_layer(band)["trustBoundary"], "TRUST_ROOT_INVALID_FAIL_CLOSED")
        self.assertIs(_sig_layer(band)["verified"], False)

    def test_band_fails_closed_when_committed_key_revoked(self):
        band = self._band_with_registry(_registry_doc([dict(_real_entry(), status="revoked")]))
        self.assertEqual(band["keyTrust"], "REGISTRY_MISMATCH")
        self.assertEqual(_sig_layer(band)["trustBoundary"], "REGISTRY_MISMATCH_FAIL_CLOSED")
        self.assertIs(_sig_layer(band)["verified"], False)

    def _attacker_band(self, doc, pin):
        with _TmpRegistry(doc) as path, mock.patch.object(FORGE, "_OWNER_KEY_REGISTRY_PATH", path), \
                _env(RECEIPT_AGENT["pinEnv"], pin):
            return FORGE._band_for_model(RECEIPT_AGENT, ATTACKER_FILES, 0.0)

    def test_env_pin_cannot_bypass_registry(self):
        # explicit env pin (legacy or full) to a key NOT in the registry is refused
        for pin in (ATTACKER_KEYID, ATTACKER_FULL):
            with self.subTest(pin=pin):
                band = self._attacker_band(_registry_doc([_real_entry()]), pin)
                self.assertEqual(band["keyTrust"], "REGISTRY_MISMATCH")
                self.assertIs(_sig_layer(band)["verified"], False)

    def test_rotation_key_admitted_only_via_registry_full_spki(self):
        for pin in (ATTACKER_KEYID, ATTACKER_FULL):
            with self.subTest(pin=pin):
                band = self._attacker_band(_registry_doc([_real_entry(), ATTACKER_ENTRY]), pin)
                self.assertEqual(band["keyTrust"], "PINNED")
                self.assertEqual(band["pinStrength"], "SPKI_SHA256_256BIT")
                self.assertEqual(_sig_layer(band)["ownerKeyRegistry"], "REGISTRY_ADMITTED")
                self.assertIs(_sig_layer(band)["verified"], True)

    def test_registry_checked_even_when_pin_refuses(self):
        good = _real_entry()
        band = self._attacker_band(_registry_doc([good, copy.deepcopy(good)]), None)
        self.assertEqual(band["keyTrust"], "TRUST_ROOT_AMBIGUOUS")
        band = self._attacker_band(_registry_doc([good]), None)
        self.assertEqual(band["keyTrust"], "PIN_MISMATCH")
        self.assertEqual(_sig_layer(band)["ownerKeyRegistry"], "REGISTRY_VALID_PIN_REFUSED")

    def test_inconsistent_committed_pins_fail_closed_even_with_env_pin(self):
        bad = dict(KHIPU, builtinKeyId=ATTACKER_KEYID, builtinSpkiSha256=REAL_FULL, pinEnv="A11OY_TEST_SPKI_PIN")
        for pin in (None, ATTACKER_KEYID, ATTACKER_FULL):
            with self.subTest(pin=pin):
                with _env("A11OY_TEST_SPKI_PIN", pin):
                    band = FORGE._band_for_model(bad, ATTACKER_FILES, 0.0)
                self.assertEqual(band["keyTrust"], "PIN_MISMATCH")
                self.assertIs(_sig_layer(band)["verified"], False)

    def test_non_object_entry_is_invalid_in_any_order(self):
        good = _real_entry()
        for keys in (["x", good, copy.deepcopy(good)], [good, copy.deepcopy(good), "x"]):
            with self.subTest(first=type(keys[0]).__name__):
                self.assertTrustRoot(_registry_doc(keys), "TRUST_ROOT_INVALID")

    def test_tampered_real_receipt_still_fails(self):
        training = json.loads(REAL_FILES["training_receipt.signed.json"])
        training["payload"]["finalTrainLoss"] = 0.0
        training["canonical"] = FORGE._canonical(training["payload"])
        files = dict(REAL_FILES, **{"training_receipt.signed.json": json.dumps(training).encode()})
        with _env():
            band = FORGE._band_for_model(RECEIPT_AGENT, files, 0.0)
        self.assertEqual(band["keyTrust"], "CODE_PINNED")
        self.assertIs(_sig_layer(band)["training"], False)
        self.assertIs(_sig_layer(band)["evaluation"], False)  # chain hash no longer matches


if __name__ == "__main__":
    unittest.main(verbosity=2)
