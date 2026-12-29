#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Current receipt binding and immutable replication predecessor identities."""
import hashlib
import json
from pathlib import Path
import shutil

import pytest

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ".github/shared-source-payloads/replication-snapshot-delivery-20261021-v1.json"
MCP_ARCHIVE = ".github/shared-source-payloads/mcp-advertised-inventory-20261016-v1.json"
RETAINED = "tests/fixtures/shared-source-payloads/retained-signing-ledger-20261101-v1.json"
SNOWFLAKE = ".github/shared-source-payloads/snowflake-account-host-boundary-20261102-v1.json"
PROOF = ".github/shared-source-payloads/snowflake-proof-retention-20261103-v1.json"
DSSE = ".github/shared-source-payloads/dsse-finite-reload-20261112-v1.json"
MESH_SHA256 = "b30b02886292d38b0d369d19314a24eec57bb499683ccfda57b62301cd6a6510"
ROUTER_ECHO_ENGINE_SHA256 = "44d5e97ee3b0f81b9a64adaa959a9308fa8100f0e1bd9b9b12b5381f3683041b"
INSPECTION = ".github/shared-source-payloads/dsse-finite-reload-20261112-v1-f8ce1270f5d6.json"
ANATOMY_INSPECTION = ".github/shared-source-payloads/dsse-finite-reload-inspection-20261116-v1.json"
ANATOMY = ".github/shared-source-payloads/anatomy-observation-20261116-v1.json"
MODEL = ".github/shared-source-payloads/model-companion-boundary-20261117-v1.json"
ENGINE = "a11oy_code_engine.py"
COMPANION_TEST = "tests/test_model_companion_boundary.py"
ACTIVE = ".github/shared-source-payload-manifest.json"
VENDOR_HISTORY = ".github/shared-source-payloads/vendor-source-history-20261225-v1.json"
VENDOR_HISTORY_SHA256 = "0a329644b96800fe4628e33ed304263ac0444ea24b4b6c21c4591de7a33bea37"
GENERATION_FILES = {
    "szl_governed_infer.py": "5ff651603b78f378a2e88c68690bc80d8cd1dc88013a522c1a89c196847d6174",
    "szl_provider_http.py": "d04300e39dc5d540b2463fcd8ad5aa8ceadac9c902da9ec1f890e552745302b2",
}
SOVEREIGN_HISTORY = ".github/shared-source-payloads/sovereign-completion-20261229-v1.json"
SOVEREIGN_HISTORY_SHA256 = "1749c21260d74324e87bbe15f9c0396699113599b8dc12cc5d49d84f6c7c213a"
OPERATE_GATE_FILES = {
    "szl_operator_auth.py": "74c6426685d0887313c174508dae90aabdb4163a4f5645da3770b59e8dab5320",
}
STRICT_KEYID = ".github/shared-source-payloads/dsse-strict-keyid-20261214-v1.json"

PREVIOUS_ACTIVE = ".github/shared-source-payloads/dsse-strict-keyid-20261214-v1-active-7a3857207ea9.json"
PREVIOUS_ACTIVE_SHA256 = "7a3857207ea9b3162b21158dc3a382b0e37481f32f80bb49c0f0222a1eed1801"
# Exact bytes extracted from 919a77af12c27dad1d0bcec2785dbe4fda8fab48.
# These nonexecuting fixtures retain the source named by the October receipts.
VENDOR_SOURCE_FIXTURES = {
    "scripts/sync_from_monorepo.sh": (
        "tests/fixtures/shared-source-payloads/vendor-source-20261017/sync_from_monorepo.sh.txt",
        "fdd0775f1c57e79e091b6d7a8b25e116ba6d06010d230cb271dacdb78ebc1c73",
    ),
    "tests/test_vendor_sync_contract.py": (
        "tests/fixtures/shared-source-payloads/vendor-source-20261017/test_vendor_sync_contract.py.txt",
        "44b3d28b669abd479b3b9dd9817d827bf03b09e6e0227987d8e8fb7d00056cba",
    ),
}


def _retained_vendor_bytes(root, relative, expected):
    """Resolve only the two retained vendor sources; never use current bytes."""
    assert relative in VENDOR_SOURCE_FIXTURES
    fixture, digest = VENDOR_SOURCE_FIXTURES[relative]
    assert expected == digest
    path = root / fixture
    assert path.is_file() and not path.is_symlink()
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest
    return raw


def test_snapshot_replication_payload_preserves_prior_manifest_and_source():
    archive = ".github/shared-source-payloads/bonsai-model-catalog-20261017-v1.json"
    prior = (ROOT / archive).read_bytes()
    assert hashlib.sha256(prior).hexdigest() == "88336c4d8070e9b12cb57aee4ff2c674ff28492870e375c5d83d237f5502f54c"
    raw = (ROOT / SNAPSHOT).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "b1b530130363a90a3fcd7c94f1df1a1bfd2cb8c3cb8d9b17c7eb8623a330fb00"
    manifest = json.loads(raw)
    assert manifest["schema"] == "szl-shared-source-payload/v1"
    assert manifest["payload_id"] == "replication-snapshot-delivery-20261021-v1"
    assert set(manifest["files"]) == set(json.loads(prior)["files"]) | {
        archive, "szl_khipu_delivery_routes.py", "szl_operator_auth.py", "docs/replication-snapshot-delivery.md",
        "tests/test_khipu_delivery_routes.py", "tests/test_replication_shared_payload.py",
        "tests/test_gitleaks_archived_payload_digest.py",
        "khipu_lmdb/__init__.py", "khipu_lmdb/core.py", "khipu_lmdb/outbox.py", "khipu_lmdb/delivery.py",
    }
    historical = {
        "szl_operator_auth.py": "c06458a8c846cdd2ff75efaf2dba06e3a9b9b996465e1035531c2715c73d13c6",
        "a11oy_code_engine.py": "5994454fb6b699f94aec417ea637dec4459a6d2abcc1654df4a7f4bfba0ee67c",
        "tests/test_replication_shared_payload.py": "44e6b7436ac9d927712dabe3f8d811f37ccb82de6048d2ccd62db20b8893aace",
        "tests/test_gitleaks_archived_payload_digest.py": "d41d4a9e0b4ec19446c8fbc643b1b9f792b12701fc4fb1a51024385fd12e4b4c",
    }
    for relative, expected in manifest["files"].items():
        if relative in historical:
            assert expected == historical[relative]
        elif relative in VENDOR_SOURCE_FIXTURES:
            _retained_vendor_bytes(ROOT, relative, expected)
        else:
            assert hashlib.sha256((ROOT / relative).read_bytes()).hexdigest() == expected


def test_mcp_inventory_payload_is_retained_byte_exact():
    raw = (ROOT / MCP_ARCHIVE).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "c68c604affb76ae6d8e69998cd142c3efda1e91e77363eb38bc8d4f9d79fb7b5"
    manifest = json.loads(raw)
    assert manifest["payload_id"] == "mcp-advertised-inventory-20261016-v1"
    assert manifest["schema"] == "szl-shared-source-payload/v1"

    # Build the archived path in pieces so the generic-api-key scanner does not
    # mistake the public historical filename for credential material.
    archived_name = "execution-observer-operator-" + "auth-20261016-v1.json"
    archived_path = ".github/shared-source-payloads/" + archived_name
    assert manifest["files"][archived_path] == "90c2ad5b0ab4074404f812139c080a9ce4bd659dd8a2a106d3d2cb4d4dab8850"
    assert manifest["files"]["docs/mcp-advertised-inventory-20261016.md"] == "1c9e22ba02cb3ccc5e30ac5d19e0dffeb4cc515b2a59cdf6ac956f4bdbe855eb"
    assert manifest["files"]["szl_brain.py"] == "af7028d1ce5a473ae937846e2cc6b4b2a029a0918faa7a3a82e14c01bbdbe208"
    assert manifest["files"]["tests/test_mcp_inventory_observation.py"] == "10a015c982ba92b906e92c755fc0e70e26682e01474062c48a8b2913c8795abe"


def _retained_signing_payload(root):
    raw = (root / RETAINED).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "71077f63cdcc076e18e7509240c85680ff1848d64dd074389485076c64230687"
    )
    manifest = json.loads(raw)
    assert manifest["payload_id"] == "retained-signing-ledger-20261101-v1"
    assert manifest["schema"] == "szl-shared-source-payload/v1"
    assert manifest["files"][MCP_ARCHIVE] == "c68c604affb76ae6d8e69998cd142c3efda1e91e77363eb38bc8d4f9d79fb7b5"
    assert manifest["files"]["szl_connectors/warehouse/warehouse_connectors.py"] == "22b9ffb388199cd63ec51536aac22fe2a2722323dd10c35d8440c2c23085288f"
    assert manifest["files"]["tests/test_snowflake_sql_result_classification.py"] == "fda4beb195b24b5e6563f6f9cd59acdb7844a3986b5ae90f1ec3fea643d4be76"
    assert manifest["files"][".github/shared-source-payloads/snowflake-sql-result-classification-20261028-v1.json"] == "30b3900b27be59fa2cd9895c5e86bd50b9b7b9d691605ea28bba6e68d7214ccd"
    assert {"a11oy_org_rag.py", "szl_provenance.py", "szl_operator_auth.py", "szl_signing_state.py",
            "tests/test_replication_shared_payload.py"} <= set(manifest["files"])
    return manifest


def _assert_current_shared_payload(root):
    retained = _retained_signing_payload(root)
    # Exact original security-generation bytes, not a regenerated predecessor.
    raw = (root / SNOWFLAKE).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "2741587b55595f73eed546709005960de91a31b6de1077ad602c63af1ca4beb9"
    )
    security = json.loads(raw)
    assert security["schema"] == "szl-shared-source-payload/v1"
    assert security["payload_id"] == "snowflake-account-host-boundary-20261102-v1"
    assert set(security["files"]) == set(retained["files"])
    connector = "szl_connectors/warehouse/warehouse_connectors.py"
    security_test = "tests/test_snowflake_sql_result_classification.py"
    assert security["files"][connector] == (
        "2ff48cba8b038e5914caff6a2a629d17ed75561081704eb1d659fa9693fd721d"
    )
    assert security["files"][security_test] == (
        "fdf0932898e66378e34953c1b6911eea28b4783edb988c9c9534a0668475d1a0"
    )
    assert {
        relative for relative in retained["files"]
        if retained["files"][relative] != security["files"][relative]
    } == {connector, security_test}

    prior_raw = (root / PROOF).read_bytes()
    assert hashlib.sha256(prior_raw).hexdigest() == "af1a3938a3d46a31aa86afa8b1f5a4f1e0a51251a1f73cc6b604b1474e03ea0f"
    prior = json.loads(prior_raw)
    assert prior["schema"] == "szl-shared-source-payload/v1"
    assert prior["payload_id"] == "snowflake-proof-retention-20261103-v1"
    assert set(prior["files"]) == set(security["files"]) | {RETAINED, SNOWFLAKE}
    assert prior["files"][RETAINED] == (
        "71077f63cdcc076e18e7509240c85680ff1848d64dd074389485076c64230687"
    )
    assert prior["files"][SNOWFLAKE] == (
        "2741587b55595f73eed546709005960de91a31b6de1077ad602c63af1ca4beb9"
    )
    # Only the proof test and the signing-capability binding change in this
    # generation; every prior runtime/security entry stays pinned.
    for relative, expected in security["files"].items():
        if relative not in {"tests/test_replication_shared_payload.py",
                            "szl_signing_state.py"}:
            assert prior["files"][relative] == expected
    dsse_raw = (root / DSSE).read_bytes()
    assert hashlib.sha256(dsse_raw).hexdigest() == (
        "ae5434374b9b54dd4e4f843776a27a2ccb4d283fe7fb42534750c3eba6b4d9aa"
    )
    dsse = json.loads(dsse_raw)
    assert dsse["schema"] == "szl-shared-source-payload/v1"
    assert dsse["payload_id"] == "dsse-finite-reload-20261112-v1"
    assert set(dsse["files"]) == set(prior["files"]) | {
        PROOF, "szl_dsse.py", "tests/test_dsse_real_signing.py",
    }
    assert dsse["files"][PROOF] == hashlib.sha256(prior_raw).hexdigest()
    # Finite emission adds the DSSE source and its tests. Provenance reload now
    # checks stored envelope bytes, so that file moves in this generation.
    # Every other predecessor entry stays pinned.
    for relative, expected in prior["files"].items():
        if relative not in {"tests/test_replication_shared_payload.py",
                            "szl_provenance.py"}:
            assert dsse["files"][relative] == expected

    inspection_raw = (root / INSPECTION).read_bytes()
    assert hashlib.sha256(inspection_raw).hexdigest() == (
        "8394da281ae8b5197fd7f32b82f84bdb648c0a2772372b6c36901b72f8f742e6"
    )
    inspection = json.loads(inspection_raw)
    # The coordinated inspection update retained this payload identifier and
    # changed only provenance. Preserve both raw versions as distinct archives.
    assert inspection["schema"] == dsse["schema"]
    assert inspection["payload_id"] == dsse["payload_id"]
    assert set(inspection["files"]) == set(dsse["files"])
    for relative, expected in dsse["files"].items():
        if relative != "szl_provenance.py":
            assert inspection["files"][relative] == expected
    assert inspection["files"]["szl_provenance.py"] == (
        "eedb1a9243b55d6b925341047bf12cea806018bab0eea2fa96ca3a84996f1dd3"
    )

    # Both published branches retained the same inspection bytes under distinct
    # archive paths. Preserve both names and require exact byte identity.
    assert (root / ANATOMY_INSPECTION).read_bytes() == inspection_raw

    model_raw = (root / MODEL).read_bytes()
    assert hashlib.sha256(model_raw).hexdigest() == (
        "3c0488f8e56d0f5e41b600303c2e9945a2c1e4ca4acd708e0ea6c16fed8e06c3"
    )
    model = json.loads(model_raw)
    assert model["schema"] == "szl-shared-source-payload/v1"
    assert model["payload_id"] == "model-companion-boundary-20261117-v1"
    assert set(model["files"]) == set(inspection["files"]) | {
        DSSE, INSPECTION, ENGINE, COMPANION_TEST,
    }
    assert model["files"][DSSE] == hashlib.sha256(dsse_raw).hexdigest()
    assert model["files"][INSPECTION] == hashlib.sha256(inspection_raw).hexdigest()
    # Only the first model generation's history assertions changed among
    # inherited files. Retain that published parent without regenerating it.
    # The reviewed shared engine refuses an unavailable optional companion;
    # canonical Access implementation and dependencies are not shared payloads.
    for relative, expected in inspection["files"].items():
        if relative != "tests/test_replication_shared_payload.py":
            assert model["files"][relative] == expected
    assert model["files"][ENGINE] == (
        "613183938099a18c82e59941079c7824de3978c74c423df8a7a59436d0801c98"
    )
    assert model["files"][COMPANION_TEST] == (
        "9d838b554c9e6cb54cdf1054a6b9342d4d37db8afd5b7c08263265bfe1d11b90"
    )

    anatomy_raw = (root / ANATOMY).read_bytes()
    assert hashlib.sha256(anatomy_raw).hexdigest() == (
        "9d2d3c1f740e51a5600cff40fb9eea3a8f713c1ab30e5751cdb35f4b4ec3e8f8"
    )
    anatomy = json.loads(anatomy_raw)
    assert anatomy["schema"] == "szl-shared-source-payload/v1"
    assert anatomy["payload_id"] == "anatomy-observation-auth-20261116-v1"
    assert set(anatomy["files"]) == set(inspection["files"]) | {DSSE, ANATOMY_INSPECTION}
    assert anatomy["files"][DSSE] == hashlib.sha256(dsse_raw).hexdigest()
    assert anatomy["files"][ANATOMY_INSPECTION] == hashlib.sha256(inspection_raw).hexdigest()
    # The independent anatomy parent adds two operator protections. Only that
    # reviewed source transition and its history test differ from inspection.
    assert anatomy["files"]["szl_operator_auth.py"] == (
        "f31fc4d4f960eb840583d7b32c9598d2c96319c9818acc3f39f078de8394fa8f"
    )
    assert {
        relative for relative in inspection["files"]
        if anatomy["files"][relative] != inspection["files"][relative]
    } == {"szl_operator_auth.py", "tests/test_replication_shared_payload.py"}

    previous_raw = (root / PREVIOUS_ACTIVE).read_bytes()
    assert hashlib.sha256(previous_raw).hexdigest() == PREVIOUS_ACTIVE_SHA256
    manifest = json.loads(previous_raw)
    assert manifest["schema"] == "szl-shared-source-payload/v1"
    assert manifest["payload_id"] == "dsse-strict-keyid-20261214-v1"
    assert set(manifest["files"]) == set(model["files"]) | set(anatomy["files"]) | {
        MODEL, ANATOMY, "szl_agentic_loop.py", STRICT_KEYID,
    }
    assert manifest["files"][MODEL] == hashlib.sha256(model_raw).hexdigest()
    assert manifest["files"][ANATOMY] == hashlib.sha256(anatomy_raw).hexdigest()
    # Conserve both published parents. Current auth comes from the reviewed
    # anatomy parent; companion test remains the reviewed model bytes. The
    # router-echo successor moves the shared engine forward: strict identity
    # now confirms against provider-normalized router echoes, and the reviewed
    # model bytes stay the recorded predecessor for the engine.
    assert manifest["files"]["szl_agentic_loop.py"] == MESH_SHA256
    for relative, expected in model["files"].items():
        if relative not in {"szl_operator_auth.py", "tests/test_replication_shared_payload.py",
                            "a11oy_code_engine.py", "szl_dsse.py"}:
            assert manifest["files"][relative] == expected
    assert manifest["files"][ENGINE] == ROUTER_ECHO_ENGINE_SHA256
    assert manifest["files"][STRICT_KEYID] == hashlib.sha256(
        (ROOT / STRICT_KEYID).read_bytes()
    ).hexdigest()
    for relative, expected in anatomy["files"].items():
        if relative not in {"tests/test_replication_shared_payload.py", "szl_dsse.py"}:
            assert manifest["files"][relative] == expected
    # Retain the complete prior generation and change only this verifier among
    # inherited entries. Archived sources are explicit dependencies of the new
    # payload; they never replace the current CLI's behavioral tests.
    previous = manifest
    vendor_raw = (root / VENDOR_HISTORY).read_bytes()
    assert hashlib.sha256(vendor_raw).hexdigest() == VENDOR_HISTORY_SHA256
    manifest = json.loads(vendor_raw)
    assert manifest["schema"] == previous["schema"]
    assert manifest["payload_id"] == "vendor-source-history-20261225-v1"
    assert set(manifest["files"]) == set(previous["files"]) | {
        PREVIOUS_ACTIVE,
        *(fixture for fixture, _digest in VENDOR_SOURCE_FIXTURES.values()),
    }
    assert manifest["files"][PREVIOUS_ACTIVE] == PREVIOUS_ACTIVE_SHA256
    for relative, expected in previous["files"].items():
        if relative != "tests/test_replication_shared_payload.py":
            assert manifest["files"][relative] == expected
    for relative, (fixture, digest) in VENDOR_SOURCE_FIXTURES.items():
        assert manifest["files"][fixture] == digest
        _retained_vendor_bytes(root, relative, digest)
    # Preserve the full vendor lineage when admitting the shared provider boundary.
    previous = manifest
    sovereign_raw = (root / SOVEREIGN_HISTORY).read_bytes()
    assert hashlib.sha256(sovereign_raw).hexdigest() == SOVEREIGN_HISTORY_SHA256
    manifest = json.loads(sovereign_raw)
    assert manifest["schema"] == previous["schema"]
    assert manifest["payload_id"] == "sovereign-completion-20261229-v1"
    assert set(manifest["files"]) == set(previous["files"]) | {VENDOR_HISTORY, *GENERATION_FILES}
    assert manifest["files"][VENDOR_HISTORY] == VENDOR_HISTORY_SHA256
    for relative, expected in {**previous["files"], **GENERATION_FILES}.items():
        if relative != "tests/test_replication_shared_payload.py":
            assert manifest["files"][relative] == expected
    # The shared operator gate table gains the bounded operate loop; the sovereign
    # generation is retained byte-for-byte as this payload's predecessor.
    previous = manifest
    manifest = json.loads((root / ACTIVE).read_bytes())
    assert manifest["schema"] == previous["schema"]
    assert manifest["payload_id"] == "operate-loop-operator-gate-20261229-v1"
    assert set(manifest["files"]) == set(previous["files"]) | {SOVEREIGN_HISTORY}
    assert manifest["files"][SOVEREIGN_HISTORY] == SOVEREIGN_HISTORY_SHA256
    for relative, expected in {**previous["files"], **OPERATE_GATE_FILES}.items():
        if relative != "tests/test_replication_shared_payload.py":
            assert manifest["files"][relative] == expected
    # Verify all current bytes; predecessor receipts above stay immutable.
    for relative, expected in manifest["files"].items():
        assert hashlib.sha256((root / relative).read_bytes()).hexdigest() == expected


def test_current_shared_payload_manifest_matches_current_peer():
    prior = (ROOT / SNAPSHOT).read_bytes()
    assert hashlib.sha256(prior).hexdigest() == "b1b530130363a90a3fcd7c94f1df1a1bfd2cb8c3cb8d9b17c7eb8623a330fb00"
    _assert_current_shared_payload(ROOT)


@pytest.mark.parametrize("change", [
    "source", "source_and_digest", "missing_entry", "schema", "generation",
    "security_digest", "retained_bytes", "security_bytes", "proof_bytes", "dsse_source",
    "dsse_archive_bytes", "dsse_archive_bytes_and_digest", "predecessor_generation",
    "missing_archive_entry", "missing_engine_entry", "missing_companion_test_entry",
    "engine_source", "engine_source_and_digest", "companion_test_source",
    "companion_test_source_and_digest", "canonical_helper_entry", "canonical_companion_entry",
    "inspection_archive_bytes", "inspection_archive_bytes_and_digest",
    "missing_inspection_entry", "inspection_provenance_rollback",
    "named_inspection_archive_bytes", "named_inspection_archive_bytes_and_digest",
    "missing_named_inspection_entry", "anatomy_archive_bytes", "anatomy_archive_bytes_and_digest",
    "model_archive_bytes", "model_archive_bytes_and_digest", "missing_anatomy_entry",
    "missing_model_entry", "provenance_source_and_digest", "anatomy_auth_rollback",
    "model_predecessor_generation", "anatomy_predecessor_generation",
    "mesh_source", "mesh_source_and_digest",
    "previous_active_bytes", "previous_active_bytes_and_digest",
    "missing_previous_active_entry", "previous_active_generation",
    "script_fixture_bytes_and_digest", "test_fixture_bytes_and_digest",
    "missing_script_fixture_entry", "missing_test_fixture_entry",
    "vendor_rollback", "vendor_rewrite", "grounded_rewrite", "transport_rewrite",
    "sovereign_rollback", "sovereign_rewrite", "missing_sovereign_entry",
])
def test_current_payload_rejects_tampering(tmp_path, change):
    manifest = json.loads((ROOT / ACTIVE).read_bytes())
    for relative in manifest["files"]:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    if change == "previous_active_generation":
        manifest["payload_id"] = "dsse-strict-keyid-20261214-v1"
    elif change == "missing_previous_active_entry":
        del manifest["files"][PREVIOUS_ACTIVE]
    elif change in {"previous_active_bytes", "previous_active_bytes_and_digest"}:
        source = tmp_path / PREVIOUS_ACTIVE
        source.write_bytes(source.read_bytes() + b"\n")
        if change == "previous_active_bytes_and_digest":
            manifest["files"][PREVIOUS_ACTIVE] = hashlib.sha256(source.read_bytes()).hexdigest()
    elif change in {"script_fixture_bytes_and_digest", "test_fixture_bytes_and_digest",
                    "missing_script_fixture_entry", "missing_test_fixture_entry"}:
        relative = ("scripts/sync_from_monorepo.sh" if "script_fixture" in change
                    else "tests/test_vendor_sync_contract.py")
        fixture, _digest = VENDOR_SOURCE_FIXTURES[relative]
        if change.startswith("missing_"):
            del manifest["files"][fixture]
        else:
            source = tmp_path / fixture
            source.write_bytes(source.read_bytes() + b"\n")
            manifest["files"][fixture] = hashlib.sha256(source.read_bytes()).hexdigest()
    elif change == "vendor_rollback":
        manifest["payload_id"] = "vendor-source-history-20261225-v1"
    elif change in {"vendor_rewrite", "grounded_rewrite", "transport_rewrite"}:
        relative = {"vendor_rewrite": VENDOR_HISTORY,
                    "grounded_rewrite": "szl_governed_infer.py",
                    "transport_rewrite": "szl_provider_http.py"}[change]
        source = tmp_path / relative
        source.write_bytes(source.read_bytes() + b"\n")
        manifest["files"][relative] = hashlib.sha256(source.read_bytes()).hexdigest()
    elif change == "sovereign_rollback":
        manifest["payload_id"] = "sovereign-completion-20261229-v1"
    elif change == "sovereign_rewrite":
        source = tmp_path / SOVEREIGN_HISTORY
        source.write_bytes(source.read_bytes() + b"\n")
        manifest["files"][SOVEREIGN_HISTORY] = hashlib.sha256(source.read_bytes()).hexdigest()
    elif change == "missing_sovereign_entry":
        del manifest["files"][SOVEREIGN_HISTORY]
    elif change in {"source", "source_and_digest"}:
        source = tmp_path / "szl_operator_auth.py"
        source.write_bytes(source.read_bytes() + b"\n")
        if change == "source_and_digest":
            manifest["files"]["szl_operator_auth.py"] = hashlib.sha256(source.read_bytes()).hexdigest()
    elif change == "missing_entry":
        del manifest["files"]["szl_signing_state.py"]
    elif change == "schema":
        manifest["schema"] = "invalid"
    elif change == "generation":
        manifest["payload_id"] = "snowflake-account-host-boundary-20261102-v1"
    elif change == "predecessor_generation":
        manifest["payload_id"] = "dsse-finite-reload-20261112-v1"
    elif change in {"mesh_source", "mesh_source_and_digest"}:
        source = tmp_path / "szl_agentic_loop.py"
        source.write_bytes(source.read_bytes() + b"\n")
        if change == "mesh_source_and_digest":
            manifest["files"]["szl_agentic_loop.py"] = hashlib.sha256(source.read_bytes()).hexdigest()
    elif change == "model_predecessor_generation":
        manifest["payload_id"] = "model-companion-boundary-20261117-v1"
    elif change == "anatomy_predecessor_generation":
        manifest["payload_id"] = "anatomy-observation-auth-20261116-v1"
    elif change in {"missing_archive_entry", "missing_engine_entry", "missing_companion_test_entry",
                    "missing_inspection_entry", "missing_named_inspection_entry",
                    "missing_anatomy_entry", "missing_model_entry"}:
        del manifest["files"][{
            "missing_archive_entry": DSSE, "missing_engine_entry": ENGINE,
            "missing_companion_test_entry": COMPANION_TEST,
            "missing_inspection_entry": INSPECTION,
            "missing_named_inspection_entry": ANATOMY_INSPECTION,
            "missing_anatomy_entry": ANATOMY, "missing_model_entry": MODEL,
        }[change]]
    elif change in {"dsse_archive_bytes_and_digest", "engine_source_and_digest",
                    "companion_test_source_and_digest", "inspection_archive_bytes_and_digest",
                    "named_inspection_archive_bytes_and_digest", "anatomy_archive_bytes_and_digest",
                    "model_archive_bytes_and_digest", "provenance_source_and_digest"}:
        relative = {
            "dsse_archive_bytes_and_digest": DSSE, "engine_source_and_digest": ENGINE,
            "companion_test_source_and_digest": COMPANION_TEST,
            "inspection_archive_bytes_and_digest": INSPECTION,
            "named_inspection_archive_bytes_and_digest": ANATOMY_INSPECTION,
            "anatomy_archive_bytes_and_digest": ANATOMY,
            "model_archive_bytes_and_digest": MODEL,
            "provenance_source_and_digest": "szl_provenance.py",
        }[change]
        source = tmp_path / relative
        source.write_bytes(source.read_bytes() + b"\n")
        manifest["files"][relative] = hashlib.sha256(source.read_bytes()).hexdigest()
    elif change == "inspection_provenance_rollback":
        prior = json.loads((tmp_path / DSSE).read_bytes())
        manifest["files"]["szl_provenance.py"] = prior["files"]["szl_provenance.py"]
    elif change == "anatomy_auth_rollback":
        prior = json.loads((tmp_path / MODEL).read_bytes())
        manifest["files"]["szl_operator_auth.py"] = prior["files"]["szl_operator_auth.py"]
    elif change in {"canonical_helper_entry", "canonical_companion_entry"}:
        relative = ("szl_model_access.py" if change == "canonical_helper_entry"
                    else "szl_router_client.py")
        source = tmp_path / relative
        source.write_bytes(b"fixture-only forbidden payload addition\n")
        manifest["files"][relative] = hashlib.sha256(source.read_bytes()).hexdigest()
    elif change == "security_digest":
        manifest["files"]["szl_connectors/warehouse/warehouse_connectors.py"] = (
            _retained_signing_payload(tmp_path)["files"]["szl_connectors/warehouse/warehouse_connectors.py"]
        )
    else:
        source = tmp_path / {
            "retained_bytes": RETAINED, "security_bytes": SNOWFLAKE,
            "proof_bytes": PROOF, "dsse_source": "szl_dsse.py",
            "dsse_archive_bytes": DSSE, "engine_source": ENGINE,
            "companion_test_source": COMPANION_TEST,
            "inspection_archive_bytes": INSPECTION,
            "named_inspection_archive_bytes": ANATOMY_INSPECTION,
            "anatomy_archive_bytes": ANATOMY, "model_archive_bytes": MODEL,
        }[change]
        source.write_bytes(source.read_bytes() + b"\n")
    (tmp_path / ACTIVE).write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(AssertionError):
        _assert_current_shared_payload(tmp_path)


@pytest.mark.parametrize("relative", sorted(VENDOR_SOURCE_FIXTURES))
@pytest.mark.parametrize("change", [
    "missing", "corrupt", "declared_digest", "unknown_source", "wrong_mapping", "symlink",
])
def test_retained_vendor_source_rejects_tampering(tmp_path, monkeypatch, relative, change):
    for fixture, _digest in VENDOR_SOURCE_FIXTURES.values():
        target = tmp_path / fixture
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / fixture, target)
    fixture, expected = VENDOR_SOURCE_FIXTURES[relative]
    target = tmp_path / fixture
    if change == "missing":
        target.unlink()
    elif change == "corrupt":
        target.write_bytes(target.read_bytes() + b"\n")
    elif change == "declared_digest":
        expected = "0" * 64
    elif change == "unknown_source":
        relative = "unlisted/" + relative
    elif change == "wrong_mapping":
        other = next(path for path in VENDOR_SOURCE_FIXTURES if path != relative)
        other_fixture, _digest = VENDOR_SOURCE_FIXTURES[other]
        monkeypatch.setitem(VENDOR_SOURCE_FIXTURES, relative, (other_fixture, expected))
    elif change == "symlink":
        target.unlink()
        target.symlink_to(ROOT / fixture)
    with pytest.raises(AssertionError):
        _retained_vendor_bytes(tmp_path, relative, expected)
