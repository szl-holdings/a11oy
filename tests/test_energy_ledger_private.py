# SPDX-License-Identifier: Apache-2.0
"""Public ledger views must protect private models without rewriting evidence."""
from copy import deepcopy

import pytest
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
    expected["job"]["node"] = "Sovereign GPU 4"
    assert expected["receipt"]["decision"]["node"] == "Sovereign GPU 4"
    assert ledger.sha256_canon(expected["receipt"]["decision"]) == expected["receipt"]["payload_digest"]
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

@pytest.mark.parametrize("decision_node", ["blackwell-primary", "Sovereign GPU 4"])
def test_historical_private_extensions_are_withheld_on_every_read(tmp_path, monkeypatch, decision_node):
    import json

    path = tmp_path / "historical.jsonl"
    source = ledger.EnergyLedger(path=str(path))
    job = ledger.JobRecord.from_dict({"node": "blackwell-primary", "model": "fixture-old-model"})
    entry = deepcopy(source.append_job(job)["entry"])
    # A pre-upgrade receipt committed the private node; this job has no model field.
    del entry["job"]["model"]
    entry["job"]["debug"] = {"gpu": "fixture-private-id"}
    entry["job"]["wall_s"] = {"internal": "fixture-private-id"}
    entry["operator_context"] = "fixture-private-id"
    entry["charge"]["payment_intent"] = "fixture-private-id"
    receipt = entry["receipt"]
    receipt["debug"] = "fixture-private-id"
    decision = receipt["decision"]
    decision["node"] = decision_node
    decision["extra_evidence"] = {"internal": "fixture-private-id"}
    receipt["payload_digest"] = ledger.sha256_canon(decision)
    entry["idempotency_key"] = ledger.d_idem(receipt)
    entry["entry_digest"] = ledger._entry_digest(entry["seq"], entry["prev_digest"], receipt["payload_digest"])
    path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    original = path.read_bytes()
    reader = ledger.EnergyLedger(path=str(path))
    monkeypatch.setattr(ledger, "_LEDGER", reader)
    assert reader.verify()["ok"]
    app = FastAPI()
    ledger.register(app)
    with TestClient(app) as client:
        base = "/api/a11oy/v1/energy"
        for path_suffix in ("/ledger", "/ledger/summary?limit=1", "/receipt/" + entry["idempotency_key"]):
            response = client.get(base + path_suffix)
            assert response.status_code == 200
            assert "fixture-private-id" not in response.text and "blackwell-primary" not in response.text
            doc = response.json()
            view = doc["entry"] if "entry" in doc else doc["receipts"][0]
            assert view["receipt"] == {"decision_withheld": True, "payload_digest": receipt["payload_digest"]}
            assert view["job"]["node"] == "Sovereign GPU 4"
            assert "model" not in view["job"] and "wall_s" not in view["job"]
            if "rehash" in doc:
                assert doc["rehash"]["matches"] is True
    assert reader.entries() == [entry] and path.read_bytes() == original

def test_public_job_metadata_does_not_inherit_unlisted_fields(tmp_path):
    writer = ledger.EnergyLedger(path=str(tmp_path / "ledger.jsonl"))
    raw = writer.append_job(ledger.JobRecord.from_dict({"node": "public-worker", "model": "public-model"}))
    entry = raw["entry"]
    historical = deepcopy(entry)
    historical["job"]["operator_metadata"] = {"secret_fixture": "private"}
    historical["charge"]["payment_intent"] = "private"
    historical["private_extension"] = "private"
    assert ledger._public_entry(historical) == entry
    assert ledger.sha256_canon(entry["receipt"]["decision"]) == entry["receipt"]["payload_digest"]

def test_genuine_reset_and_legacy_extensions_on_public_routes(tmp_path, monkeypatch):
    import json

    path = tmp_path / "forensic.jsonl"
    path.write_bytes(b'{"incomplete":')
    writer = ledger.EnergyLedger(path=str(path))
    original, = writer.entries()
    original = deepcopy(original)
    assert original["receipt"]["decision"]["prior_files"]
    assert original["receipt"]["decision"]["strict_errors"]
    assert original["receipt"]["decision"]["prior_chain"]["first_break"] is None
    app = FastAPI()
    ledger.register(app)
    with TestClient(app) as client:
        for change in ("ordinary", "unsigned", "signed-file", "signed-error", "signed-chain",
                       "shape", "summary-shape", "missing-chain", "unsigned-shape"):
            entry = deepcopy(original)
            receipt = entry["receipt"]
            decision = receipt["decision"]
            if change == "unsigned":
                entry["human_notes"] = "private-fixture"
                entry["job"]["debug"] = "private-fixture"
                entry["charge"]["debug"] = "private-fixture"
                receipt["debug"] = "private-fixture"
            elif change == "signed-file":
                decision["prior_files"][0]["internal_path"] = "private-fixture"
            elif change == "signed-error":
                decision["strict_errors"][0]["internal_message"] = "private-fixture"
            elif change == "signed-chain":
                decision["prior_chain"]["first_break"] = {"index": 0, "note": "private-fixture"}
            elif change == "shape":
                decision["prior_files"] = ["private-fixture"]
            elif change == "summary-shape":
                decision["prior_chain"]["ok"] = {"private": "private-fixture"}
                decision["reset_at"] = {"private": "private-fixture"}
            elif change == "missing-chain":
                decision["prior_chain"] = ["private-fixture"]
            elif change == "unsigned-shape":
                entry["job"] = ["private-fixture"]
                entry["charge"] = ["private-fixture"]
            receipt["payload_digest"] = ledger.sha256_canon(decision)
            entry["entry_digest"] = ledger._entry_digest(entry["seq"], entry["prev_digest"], receipt["payload_digest"])
            path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
            raw = path.read_bytes()
            reader = ledger.EnergyLedger(path=str(path))
            assert reader.verify()["ok"]
            monkeypatch.setattr(ledger, "_LEDGER", reader)
            base = "/api/a11oy/v1/energy"
            for suffix in ("/ledger", "/ledger/summary", "/receipt/" + entry["idempotency_key"]):
                response = client.get(base + suffix)
                assert response.status_code == 200 and "private-fixture" not in response.text
                data = response.json()
                view = data["entry"] if "entry" in data else data["receipts"][0]
                if change in ("ordinary", "unsigned"):
                    assert view == original
                    assert ledger.sha256_canon(view["receipt"]["decision"]) == view["receipt"]["payload_digest"]
                elif change == "unsigned-shape":
                    assert view["job"] == view["charge"] == {}
                    assert view["receipt"] == original["receipt"]
                else:
                    assert view["receipt"] == {"schema": receipt["schema"], "decision_withheld": True,
                                               "payload_digest": receipt["payload_digest"]}
                if "rehash" in data:
                    assert data["rehash"]["matches"]
            assert reader.entries() == [entry] and path.read_bytes() == raw


@pytest.mark.parametrize("field", ["job", "charge", "receipt", "decision"])
def test_nonobject_legacy_metadata_does_not_escape_or_break_projection(field):
    entry = {"receipt": {"decision": {}}, "job": {}, "charge": {}}
    if field == "decision":
        entry["receipt"]["decision"] = ["private-fixture"]
    else:
        entry[field] = ["private-fixture"]
    result = ledger._public_entry(entry)
    assert "private-fixture" not in repr(result)
    assert result["receipt"]["decision_withheld"]
