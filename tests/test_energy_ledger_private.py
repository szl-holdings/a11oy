# SPDX-License-Identifier: Apache-2.0
"""Public ledger views must protect private models without rewriting evidence."""
from copy import deepcopy

from fastapi import FastAPI
from fastapi.testclient import TestClient

import szl_energy_ledger as ledger
import szl_energy_operator as operator


def test_private_job_redacted_on_all_ledger_reads(tmp_path, monkeypatch):
    path = tmp_path / "energy.jsonl"
    writer = ledger.EnergyLedger(path=str(path))
    daemon = operator.OperatorDaemon(nodes=[], state_path=str(tmp_path / "operator.json"))
    assert ledger.wire_operator_to_ledger(daemon, ledger=writer)["subscribed"]
    model = "fixture-private-chat-id"
    daemon.submit_external_job(operator._BLACKWELL, model, "generate", 3, 0.25)
    daemon.submit_external_job("fixture-node", "public-model", "generate", 4, 0.5)
    private, ordinary = deepcopy(writer.entries())
    assert private["job"]["model"] == model
    idem = private["idempotency_key"]
    expected = deepcopy(private)
    expected["job"]["model"] = "private chat model"
    original = path.read_bytes()

    # Historical rows must remain protected after the operator changes configuration.
    monkeypatch.delenv("A11OY_BLACKWELL_MODEL_ID", raising=False)
    app = FastAPI()
    ledger.register(app)
    base = "/api/a11oy/v1/energy"
    with TestClient(app) as client:
        for reader in (writer, ledger.EnergyLedger(path=str(path))):
            monkeypatch.setattr(ledger, "_LEDGER", reader)
            assert ledger.handle_ledger()["receipts"] == [expected, ordinary]
            for url in (f"{base}/ledger", f"{base}/ledger/summary?limit=1&before_seq=1"):
                response = client.get(url)
                assert response.status_code == 200 and model not in response.text
                assert response.json()["receipts"][0] == expected
                assert response.json()["chain"]["ok"]
            for url in (f"{base}/receipt/{idem}", f"/energy/receipt/{idem}"):
                response = client.get(url)
                assert response.status_code == 200 and model not in response.text
                assert response.json()["entry"] == expected
                assert response.json()["rehash"]["matches"]
            assert reader.get_by_idem(idem) == private
            assert reader.entries() == [private, ordinary]
            assert reader.verify()["ok"]
            assert path.read_bytes() == original
