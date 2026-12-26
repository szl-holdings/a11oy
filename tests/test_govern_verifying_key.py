"""Offline contract tests for the verifying-key route."""
import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI
from fastapi.testclient import TestClient

import a11oy_govern_verifying_key as vk

PEM = """-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEQ639rDv5yo9fnlD3+MSxYfRfAoDU
03MmtqmYL8LwcbqiDADhXuytNfXIo3+pJGcTD2IoZju/p3KTbIhfcutP7w==
-----END PUBLIC KEY-----
"""
LIVE_FINGERPRINT = "ebba987b7b7809b73441d6a162066866fc4f83b926f01d4179ac0258c8b64e59"


def client(pem_fn):
    app = FastAPI()
    vk.register(app, public_pem_fn=pem_fn)
    return TestClient(app)


class VerifyingKeyRouteTest(unittest.TestCase):
    def test_serves_public_key_with_healthz_fingerprint(self):
        r = client(lambda: PEM).get("/api/a11oy/v1/govern/verifying-key")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["public_key_fingerprint"], LIVE_FINGERPRINT)
        self.assertEqual(
            body["public_key_fingerprint"],
            hashlib.sha256(PEM.strip().encode("ascii")).hexdigest(),
        )
        self.assertEqual(body["public_key_pem"].strip(), PEM.strip())
        self.assertIs(body["independent_trust_anchor"], False)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertNotIn("PRIVATE", r.text)

    def test_missing_key_is_503_not_fabricated(self):
        r = client(lambda: None).get("/api/a11oy/v1/govern/verifying-key")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["status"], "UNAVAILABLE")

    def test_private_key_material_is_refused(self):
        r = client(lambda: "-----BEGIN " + "PRIVATE KEY-----\nabc\n-----END " + "PRIVATE KEY-----").get(
            "/api/a11oy/v1/govern/verifying-key"
        )
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("abc", r.text)

    def test_reader_exception_is_503(self):
        def boom():
            raise RuntimeError("signer unavailable")

        r = client(boom).get("/api/a11oy/v1/govern/verifying-key")
        self.assertEqual(r.status_code, 503)

    def test_route_is_read_only(self):
        c = client(lambda: PEM)
        self.assertEqual(c.post("/api/a11oy/v1/govern/verifying-key").status_code, 405)


if __name__ == "__main__":
    unittest.main()
