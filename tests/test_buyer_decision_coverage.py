import base64
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))
import verify_decision_coverage as coverage
from verify_chain_offline import canonical_json, key_fingerprint, pae


class BuyerFixtureTests(unittest.TestCase):
    def setUp(self):
        self.scope = dict(cohort_id="a"*64, workflow_id="b"*64,
                          source_revision="c"*40, policy_sha256="d"*64)
        self.start = "2026-12-25T00:00:00Z"
        self.end = "2026-12-25T01:00:00Z"
        self.stamp = "2026-12-25T00:20:00Z"
        self.published = "2026-12-25T01:01:00Z"
        self.as_of = "2026-12-25T01:05:00Z"
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.pem = self.key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.manifest = dict(schema=coverage.SCHEMA, scope=self.scope, window_start=self.start,
                             window_end=self.end, grace_seconds=120, expected=[
            dict(decision_id=str(i)*64, disposition=x, decision_at=self.stamp)
            for i,x in enumerate(("ALLOW","DENY","ABSTAIN","MANUAL_REVIEW_COMPLETED"),1)])
        self.receipts = [dict(schema=coverage.SCHEMA, scope=copy.deepcopy(self.scope), **r)
                         for r in copy.deepcopy(self.manifest["expected"])]

    def bundle(self, receipts=None, published=None):
        chain, prev = [], "0"*64
        pt = coverage.PAYLOAD_TYPE
        for i, receipt in enumerate(self.receipts if receipts is None else receipts):
            body = canonical_json(dict(seq=i, prev_beat_hash=prev, receipt=receipt,
                                       ts=published or self.published))
            signed = pae(pt.encode(), body)
            sig = self.key.sign(signed, ec.ECDSA(hashes.SHA256()))
            chain.append(dict(payloadType=pt,payload=base64.b64encode(body).decode(),
                              signatures=[dict(keyid=key_fingerprint(self.pem),
                              sig=base64.b64encode(sig).decode())]))
            prev = hashlib.sha256(signed).hexdigest()
        return dict(payloadType=pt, beats=chain, genesis="0"*64, expected_root=prev)

    def run_cli(self, bundle=None, expected=None, expected_pin=None, signer_pin=None, as_of=None):
        raw = json.dumps(self.manifest).encode() if expected is None else expected
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/"b").write_bytes(json.dumps(bundle if bundle is not None else self.bundle()).encode())
            (p/"m").write_bytes(raw)
            (p/"k").write_bytes(self.pem)
            args = [sys.executable]
            if sys.flags.optimize:
                args.append("-O")
            result = subprocess.run(args+[str(ROOT/"examples/verify_decision_coverage.py"),
                "--bundle",str(p/"b"),"--expected",str(p/"m"),"--pubkey",str(p/"k"),
                "--expected-sha256",expected_pin or hashlib.sha256(raw).hexdigest(),
                "--pubkey-sha256",signer_pin or hashlib.sha256(self.pem).hexdigest(),
                "--as-of",as_of or self.as_of],capture_output=True,text=True)
        self.assertFalse(result.stderr)
        parsed = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0 if parsed["coverage"]=="PASS" else 1)
        self.assertFalse(parsed["production_qualified"])
        return parsed

    def test_pass(self):
        r=self.run_cli()
        self.assertEqual((r["integrity"],r["coverage"],r["matched"]),("PASS","PASS",4))

    def test_missing(self):
        r=self.run_cli(bundle=self.bundle(self.receipts[:3]))
        self.assertEqual((r["integrity"],r["coverage"],r["matched"],r["missing"]),
                         ("PASS","HOLD",3,1))

    def test_duplicate(self):
        r=self.run_cli(bundle=self.bundle(self.receipts+[self.receipts[0]]))
        self.assertEqual((r["duplicate_ids"],r["matched"],r["missing"]),(1,3,1))

    def test_orphan(self):
        extra=dict(self.receipts[0],decision_id="e"*64)
        r=self.run_cli(bundle=self.bundle(self.receipts+[extra]))
        self.assertEqual((r["orphan_ids"],r["coverage"]),(1,"HOLD"))

    def test_conflicting_and_scope(self):
        for edit in [dict(disposition="DENY"),dict(scope=dict(self.scope,policy_sha256="e"*64)),
                     dict(scope=dict(self.scope,workflow_id="e"*64)),
                     dict(decision_at="2026-12-25T02:00:00Z")]:
            with self.subTest(edit=edit):
                r=self.run_cli(bundle=self.bundle([dict(self.receipts[0],**edit)]+self.receipts[1:]))
                self.assertEqual((r["integrity"],r["conflicting_ids"],r["coverage"]),("PASS",1,"HOLD"))

    def test_grace_and_late(self):
        self.assertIn("GRACE_OPEN",self.run_cli(as_of="2026-12-25T01:01:30Z")["reasons"])
        r=self.run_cli(bundle=self.bundle(published="2026-12-25T01:03:00Z"))
        self.assertEqual(r["late_ids"],4)

    def test_pending_and_zero(self):
        self.manifest["expected"][0].update(disposition="PENDING",decision_at=None)
        r=self.run_cli(bundle=self.bundle(self.receipts[1:]))
        self.assertEqual((r["expected_pending"],r["matched"],r["coverage"]),(1,3,"HOLD"))
        self.manifest["expected"]=[]
        r=self.run_cli()
        self.assertIn("NO_TERMINAL_DENOMINATOR",r["reasons"])

    def test_pin(self):
        self.assertEqual(self.run_cli(expected_pin="e"*64)["integrity"],"PASS")
        self.assertIn("PIN_MISMATCH",self.run_cli(expected_pin="e"*64)["reasons"])
        self.assertEqual(self.run_cli(signer_pin="e"*64)["integrity"],"UNQUALIFIED")

    def test_tamper(self):
        b=self.bundle()
        sig=b["beats"][0]["signatures"][0]["sig"]
        b["beats"][0]["signatures"][0]["sig"]=base64.b64encode(b"bad").decode()
        self.assertEqual(self.run_cli(bundle=b)["integrity"],"FAIL")

    def test_invalid_expected(self):
        for raw in [b'{"schema":1,"schema":2}',b'{}',b'{"x":NaN}']:
            self.assertEqual(self.run_cli(expected=raw)["coverage"],"HOLD")
        self.manifest["grace_seconds"]=True
        self.assertEqual(self.run_cli()["coverage"],"HOLD")

    def test_duplicate_expected(self):
        self.manifest["expected"].append(self.manifest["expected"][0])
        self.assertIn("DUPLICATE_EXPECTED_ID",self.run_cli()["reasons"])

    def test_manifest_schema(self):
        self.manifest["schema"]="production"
        self.assertEqual(self.run_cli()["coverage"],"HOLD")


if __name__=="__main__":
    unittest.main()
