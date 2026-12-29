# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Synthetic metadata only. No key, receipt, provider or running app required."""

from unittest.mock import Mock, patch

from starlette.applications import Starlette
from starlette.testclient import TestClient

import a11oy_code_runloop as runloop
from szl_signing_state import SigningState


PATH = "/api/a11oy/v1/code/runloop/health"


def test_get_and_head_are_passive_even_when_observations_expire():
    app = Starlette()
    sign = Mock(side_effect=AssertionError("must not sign on read"))
    verify = Mock(side_effect=AssertionError("must not verify on read"))
    runloop.register(app, "a11oy", sign, verify_fn=verify)
    now = [1.0]
    with TestClient(app) as client:
        def check(expected):
            response = client.get(PATH)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            health = response.json()
            assert health["signer_live"] is expected
            assert health["signer_scope"] == "PROCESS_LOCAL_SIGN_VERIFY"
            assert health["sign_on_read"] is False
            assert health["execution_authorized"] is False
            assert "signature_b64" not in health and "SIMULATED" not in response.text
            head = client.head(PATH)
            assert head.status_code == 200 and head.content == b""
            assert head.headers["cache-control"] == "no-store"
            sign.assert_not_called()
            verify.assert_not_called()

        check(False)
        state = app.state.szl_signing_state = SigningState(
            clock=lambda: now[0], max_age_seconds=10)
        state.sample(boot_id="fixture", observed_at="2026-10-22T00:00:00Z",
                     configured=True, key_source="persistent:SIMULATED",
                     backend_loaded=True, backend_state="LOADED_LOCAL",
                     verification_key_fingerprint="a" * 64,
                     loaded_key_fingerprint="a" * 64,
                     expected_key_fingerprint="a" * 64)
        check(False)  # A loaded key does not establish capability.
        state.record_capability_evidence(
            boot_id="fixture", observed_at="2026-10-22T00:00:00Z", verified=True,
            payload_digest="b" * 64, signature_b64="c2ln", key_fingerprint="a" * 64)
        check(True)
        now[0] += 10
        check(False)
        with patch("szl_signing_state.read_state", side_effect=RuntimeError("SIMULATED")):
            check(False)
        with patch("szl_signing_state.read_state", return_value={"signing_ready": True}):
            check(False)
