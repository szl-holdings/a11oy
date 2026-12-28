# SPDX-License-Identifier: Apache-2.0
"""Contract tests for the fixed-origin SZL public-estate witness."""
from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "public_estate_live_witness.py"
MANIFEST = ROOT / "governance" / "public-estate.v1.json"

spec = importlib.util.spec_from_file_location("public_estate_live_witness", SCRIPT)
assert spec is not None and spec.loader is not None
witness = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = witness
spec.loader.exec_module(witness)


def raw_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def write_manifest(tmp_path: Path, value: dict) -> Path:
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def test_manifest_declares_one_platform_and_six_public_products():
    manifest = witness.load_and_validate_manifest(MANIFEST)
    assert manifest["schema"] == "szl.public-estate/v1"
    assert manifest["platform_count"] == 1
    assert manifest["public_vertical_product_count"] == 6
    assert {item["id"] for item in manifest["public_products"]} == {
        "killinchu",
        "sentra",
        "lyte",
        "finance",
        "terra",
        "counsel",
    }
    assert len(manifest["manifest_sha256"]) == 64


def test_capability_planes_cannot_reappear_as_public_products():
    manifest = witness.load_and_validate_manifest(MANIFEST)
    planes = {item["id"]: item for item in manifest["capability_planes"]}
    public_ids = {
        item["id"]
        for item in manifest["platforms"] + manifest["public_products"]
    }
    assert not public_ids.intersection(planes)
    assert "sentra" in public_ids
    assert planes["vessels"]["runtime"] == "killinchu"
    assert planes["aegis"]["status"] == "portfolio-label"
    assert planes["aegis"]["runtime"] == "sentra"
    assert planes["immune"]["status"] == "migration-required"
    assert planes["immune"]["runtime"] is None
    assert planes["immune"]["target_runtime"] == "sentra"
    assert all(
        plane["independent_public_space_allowed"] is False
        for plane in planes.values()
    )


def test_manifest_rejects_silent_immune_runtime(tmp_path: Path):
    value = raw_manifest()
    immune = next(item for item in value["capability_planes"] if item["id"] == "immune")
    immune["runtime"] = "sentra"
    with pytest.raises(witness.ContractError, match="IMMUNE cannot silently alias"):
        witness.load_and_validate_manifest(write_manifest(tmp_path, value))


def test_manifest_rejects_folded_plane_as_seventh_product(tmp_path: Path):
    value = raw_manifest()
    duplicate = copy.deepcopy(value["public_products"][0])
    duplicate.update(
        {
            "id": "vessels",
            "title": "Vessels",
            "hf_repository": "SZLHOLDINGS/vessels",
            "base_url": "https://szlholdings-vessels.hf.space",
        }
    )
    value["allowed_hosts"].append("szlholdings-vessels.hf.space")
    value["public_products"].append(duplicate)
    value["public_vertical_product_count"] = 7
    with pytest.raises(witness.ContractError, match="exactly six"):
        witness.load_and_validate_manifest(write_manifest(tmp_path, value))


def test_manifest_rejects_caller_like_absolute_route(tmp_path: Path):
    value = raw_manifest()
    value["public_products"][0]["required_paths"].append(
        "https://untrusted.example.invalid/probe"
    )
    with pytest.raises(witness.ContractError, match="must begin with"):
        witness.load_and_validate_manifest(write_manifest(tmp_path, value))


def test_manifest_rejects_non_https_or_unknown_origin(tmp_path: Path):
    value = raw_manifest()
    value["public_products"][0]["base_url"] = "http://example.invalid"
    with pytest.raises(witness.ContractError, match="HTTPS"):
        witness.load_and_validate_manifest(write_manifest(tmp_path, value))


def test_build_field_normalization_accepts_nested_source_contract():
    fields = witness.selected_build_fields(
        {
            "build": {
                "repository": "szl-holdings/example",
                "git_sha": "a" * 40,
                "run_id": "123",
            },
            "deployment": {
                "space_repository": "SZLHOLDINGS/example",
                "space_revision": "b" * 40,
                "artifact_sha256": "c" * 64,
            },
        }
    )
    assert fields == {
        "source_repository": "szl-holdings/example",
        "source_revision": "a" * 40,
        "workflow_run_id": "123",
        "hf_repository": "SZLHOLDINGS/example",
        "hf_revision": "b" * 40,
        "artifact_set_sha256": "c" * 64,
    }


def test_join_fixed_never_accepts_another_origin():
    assert witness.join_fixed("https://example.com", "/healthz") == (
        "https://example.com/healthz"
    )
    with pytest.raises(witness.ContractError, match="escaped"):
        witness.join_fixed("https://example.com", "https://other.example/healthz")


def test_offline_receipt_is_deterministic_in_shape_and_not_a_live_claim():
    manifest = witness.load_and_validate_manifest(MANIFEST)
    receipt = witness.build_receipt(
        manifest,
        mode="offline-contract",
        observations=[],
        attempt=1,
    )
    assert receipt["schema"] == "szl.public-estate-witness/v1"
    assert receipt["complete"] is False
    assert receipt["public_surface_count"] == 0
    assert receipt["network_contract"]["method"] == "GET_ONLY"
    assert receipt["network_contract"]["caller_supplied_urls"] is False
    assert receipt["network_contract"]["credentials_sent_to_public_products"] is False
    asserted_hash = receipt.pop("receipt_sha256")
    expected_hash = hashlib.sha256(witness.canonical_json(receipt)).hexdigest()
    assert asserted_hash == expected_hash


def test_live_receipt_is_complete_only_when_every_surface_is_verified():
    manifest = witness.load_and_validate_manifest(MANIFEST)
    observations = [
        {"id": item["id"], "verified": True, "failures": []}
        for item in manifest["platforms"] + manifest["public_products"]
    ]
    complete = witness.build_receipt(
        manifest,
        mode="live",
        observations=observations,
        attempt=2,
    )
    assert complete["complete"] is True
    observations[-1]["verified"] = False
    observations[-1]["failures"] = ["route unavailable"]
    incomplete = witness.build_receipt(
        manifest,
        mode="live",
        observations=observations,
        attempt=3,
    )
    assert incomplete["complete"] is False
    assert incomplete["verified_surface_count"] == 6


def test_killinchu_and_lyte_identity_policies_are_explicit_and_narrow():
    manifest = witness.load_and_validate_manifest(MANIFEST)
    killinchu = next(
        item for item in manifest["public_products"] if item["id"] == "killinchu"
    )
    assert killinchu["source_repository_policy"] == "manifest-fixed-runtime-revision"
    assert killinchu["hf_revision_policy"] == "provider-observed"
    for item in manifest["platforms"] + manifest["public_products"]:
        if item["id"] == "lyte":
            assert item["source_repository_policy"] == "lyte-source-bound-build"
            assert item["hf_revision_policy"] == "provider-observed"
            assert item["deployment_source_repository"] == "szl-holdings/lyte-services"
            assert item["revision_policy"] == "exact-default-branch"
            assert "/api/source" not in item["required_paths"]
            assert "/readyz" in item["required_paths"]
        elif item["id"] in {"a11oy", "killinchu"}:
            assert item["source_repository_policy"] == "manifest-fixed-runtime-revision"
            assert item["hf_revision_policy"] == "provider-observed"
        else:
            assert item["source_repository_policy"] == "runtime-declared"
            assert item["hf_revision_policy"] == "runtime-declared"


def test_killinchu_runtime_shape_requires_fixed_service_and_deployer_origin():
    manifest = witness.load_and_validate_manifest(MANIFEST)
    surface = next(
        item for item in manifest["public_products"] if item["id"] == "killinchu"
    )
    payload = {
        "status": "OBSERVED",
        "service": "killinchu",
        "build": {
            "state": "OBSERVED",
            "revision": "d" * 40,
            "revision_source": "env:SZL_GIT_SHA",
        },
    }
    fields = witness.apply_source_repository_policy(
        witness.selected_build_fields(payload), payload, surface
    )
    assert fields["source_revision"] == "d" * 40
    assert fields["source_repository"] == "szl-holdings/killinchu"
    assert fields["source_repository_evidence"] == "MANIFEST_FIXED_RUNTIME_REVISION"

    wrong_service = copy.deepcopy(payload)
    wrong_service["service"] = "other"
    with pytest.raises(witness.ContractError, match="service mismatch"):
        witness.apply_source_repository_policy(
            witness.selected_build_fields(wrong_service), wrong_service, surface
        )

    wrong_origin = copy.deepcopy(payload)
    wrong_origin["build"]["revision_source"] = "request:caller"
    with pytest.raises(witness.ContractError, match="untrusted origin"):
        witness.apply_source_repository_policy(
            witness.selected_build_fields(wrong_origin), wrong_origin, surface
        )


def test_manifest_rejects_unknown_identity_policies(tmp_path: Path):
    value = raw_manifest()
    value["public_products"][0]["source_repository_policy"] = "guess"
    with pytest.raises(witness.ContractError, match="unknown source-repository policy"):
        witness.load_and_validate_manifest(write_manifest(tmp_path, value))

    value = raw_manifest()
    value["public_products"][0]["hf_revision_policy"] = "trust-me"
    with pytest.raises(witness.ContractError, match="unknown Hugging Face revision policy"):
        witness.load_and_validate_manifest(write_manifest(tmp_path, value))


def test_nested_build_revision_is_not_generic_source_identity():
    payload = {
        "service": "another-surface",
        "build": {
            "state": "OBSERVED",
            "revision": "e" * 40,
            "revision_source": "env:SZL_GIT_SHA",
        },
    }
    assert "source_revision" not in witness.selected_build_fields(payload)


def lyte_surface() -> dict:
    manifest = witness.load_and_validate_manifest(MANIFEST)
    return next(item for item in manifest["public_products"] if item["id"] == "lyte")


def lyte_payload() -> dict:
    # Synthetic values in the producer's exact v2 identity shape; not live data.
    # lyte-services@445c24c5a2ad314775af9a463a7d26acb910a5f1
    # lyte/api/routes_health.py blob b0e981fb04d616ae8fcc076a5f4ca0bd866418f5
    repository = "szl-holdings/lyte-services"
    revision = "d" * 40
    return {
        "schema": "szl.lyte-build/v2",
        "service": "lyte-signal-lattice",
        "source_repository": repository,
        "source_revision": revision,
        "runtime_repository": repository,
        "runtime_source_revision": revision,
        "effectors_enabled": False,
        "human_approval_required": True,
        "build": {"state": "OBSERVED", "revision": revision, "repository": repository},
        "source_binding": {
            "bindings_agree": True,
            "product_repository": repository,
            "product_revision": revision,
            "hub_surface": "SZLHOLDINGS/lyte",
            "evidence_sources": ["LYTE_SOURCE_REVISION", "source_revision.txt"],
            "invalid_sources": [],
            "distinct_revision_count": 1,
        },
    }


def test_lyte_declared_repository_and_observed_revision_normalize_without_hf_claim():
    payload = lyte_payload()
    fields = witness.apply_source_repository_policy(
        witness.selected_build_fields(payload), payload, lyte_surface()
    )
    assert fields["source_revision"] == "d" * 40
    assert fields["source_repository"] == "szl-holdings/lyte-services"
    assert fields["source_repository_evidence"] == "LYTE_RUNTIME_AGREEING_SOURCE_BINDINGS"
    assert "hf_revision" not in fields


@pytest.mark.parametrize("path,value", [
    (("schema",), "other"),
    (("service",), "generic-shell"),
    (("source_repository",), "szl-holdings/a11oy"),
    (("build", "state"), "UNBOUND"),
    (("build", "state"), "MISMATCH"),
    (("build", "revision"), "short"),
    (("source_binding", "bindings_agree"), False),
    (("source_binding", "bindings_agree"), "true"),
    (("source_binding", "evidence_sources"), []),
    (("source_binding", "evidence_sources"), ["request:caller"]),
    (("source_binding", "evidence_sources"), ["env:LYTE_SOURCE_REVISION", "request:caller"]),
    (("source_revision",), "e" * 40),
])
def test_lyte_ambiguous_or_untrusted_identity_is_rejected(path, value):
    payload = lyte_payload()
    target = payload
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    with pytest.raises(witness.ContractError):
        witness.apply_source_repository_policy(
            witness.selected_build_fields(payload), payload, lyte_surface()
        )


@pytest.mark.parametrize("field,value", [
    ("id", "finance"),
    ("deployment_source_repository", "szl-holdings/a11oy"),
    ("revision_policy", "declared-commit"),
    ("hf_revision_policy", "runtime-declared"),
])
def test_lyte_policy_cannot_be_reused_for_another_identity(tmp_path, field, value):
    manifest = raw_manifest()
    item = next(row for row in manifest["public_products"] if row["id"] == "lyte")
    item[field] = value
    with pytest.raises(witness.ContractError, match="Lyte source policy requires"):
        witness.load_and_validate_manifest(write_manifest(tmp_path, manifest))


def test_kept_sentra_cannot_return_to_retirement_candidates(tmp_path):
    manifest = raw_manifest()
    manifest["retirement_candidates"].append({
        "hf_repository": "SZLHOLDINGS/sentra",
        "state": "evidence-gated",
        "retire_only_after": ["source-snapshot-recorded"],
    })
    with pytest.raises(witness.ContractError, match="kept public Space"):
        witness.load_and_validate_manifest(write_manifest(tmp_path, manifest))


def install_lyte_observations(monkeypatch, payload, tip="d" * 40):
    def read(_opener, url, *, timeout, token=None):
        assert token is None  # Never send GitHub authority to a public app.
        body = json.dumps(payload if url.endswith("/api/build-info") else {}).encode()
        return witness.HttpObservation(url, 200, "application/json", witness.sha256_hex(body), body)

    def github_tip(_opener, repository, branch, *, timeout, token):
        assert repository == "szl-holdings/lyte-services"
        assert branch == "main"
        return tip, {"status": 200}

    monkeypatch.setattr(witness, "request_bytes", read)
    monkeypatch.setattr(witness, "github_default_tip", github_tip)
    monkeypatch.setattr(witness, "hf_space_revision", lambda *a, **kw: ("f" * 40, {"status": 200}))


def test_lyte_surface_is_verified_only_at_exact_default_tip(monkeypatch):
    install_lyte_observations(monkeypatch, lyte_payload())
    row = witness.observe_surface(None, lyte_surface(), timeout=1, token="test-only-github")
    assert row["verified"] is True
    assert row["hf_proof"]["declared_revision"] is None
    assert row["build"]["hf_revision_observed_by_witness"] == "f" * 40
    install_lyte_observations(monkeypatch, lyte_payload(), tip="e" * 40)
    row = witness.observe_surface(None, lyte_surface(), timeout=1, token=None)
    assert row["verified"] is False
    assert any("expected default tip" in message for message in row["failures"])


def test_invalid_identity_retains_failed_surface_row(monkeypatch):
    payload = lyte_payload()
    payload["build"]["state"] = "MISMATCH"
    install_lyte_observations(monkeypatch, payload)
    row = witness.observe_surface(None, lyte_surface(), timeout=1, token=None)
    assert row["id"] == "lyte"
    assert row["verified"] is False
    assert len(row["routes"]) == len(lyte_surface()["required_paths"])
    assert any("source identity policy:" in message for message in row["failures"])


@pytest.mark.parametrize("alteration", ["missing", "duplicate", "foreign", "nonstring"])
def test_partial_or_ambiguous_inventory_cannot_be_complete(alteration):
    manifest = witness.load_and_validate_manifest(MANIFEST)
    rows = [{"id": row["id"], "verified": True} for row in manifest["platforms"] + manifest["public_products"]]
    if alteration == "missing":
        rows.pop()
    elif alteration == "duplicate":
        rows[-1] = dict(rows[0])
    elif alteration == "foreign":
        rows[-1]["id"] = "foreign"
    else:
        rows[-1]["id"] = {"not": "an identifier"}
    receipt = witness.build_receipt(manifest, mode="live", observations=rows, attempt=1)
    assert receipt["complete"] is False
    assert receipt["inventory_complete"] is False


def test_a11oy_runtime_shape_uses_observed_deployer_revision():
    manifest = witness.load_and_validate_manifest(MANIFEST)
    surface = manifest["platforms"][0]
    # Runtime shape from source plus immutable relock artifact 9955879039.
    payload = {
        "status": "OBSERVED", "service": "a11oy", "receipt_minted": False,
        "build": {"state": "OBSERVED", "revision": "a" * 40,
                  "revision_source": "env:SZL_GIT_SHA"},
    }
    fields = witness.apply_source_repository_policy(
        witness.selected_build_fields(payload), payload, surface
    )
    assert fields["source_repository"] == "szl-holdings/a11oy"
    assert fields["source_revision"] == "a" * 40
    assert "hf_revision" not in fields
    payload["build"]["revision_source"] = "request:caller"
    with pytest.raises(witness.ContractError, match="untrusted origin"):
        witness.apply_source_repository_policy(
            witness.selected_build_fields(payload), payload, surface
        )


@pytest.mark.parametrize("origins", [
    ["LYTE_SOURCE_REVISION"],
    ["LYTE_SOURCE_REVISION", "SOURCE_REVISION"],
    ["GITHUB_SHA", "LYTE_SOURCE_REVISION", "SOURCE_REVISION", "source_revision.txt"],
])
def test_lyte_v2_literal_producer_origins_are_supported_without_alias_rewriting(origins):
    payload = lyte_payload()
    payload["source_binding"]["evidence_sources"] = origins
    before = copy.deepcopy(payload)
    fields = witness.apply_source_repository_policy(
        witness.selected_build_fields(payload), payload, lyte_surface()
    )
    assert fields["source_revision"] == "d" * 40
    assert payload == before
    assert "hf_revision" not in fields


@pytest.mark.parametrize("path,value", [
    (("schema",), "szl.build-info/v1"),
    (("schema",), "szl.lyte-build/v3"),
    (("source_revision",), None),
    (("source_revision",), "D" * 40),
    (("runtime_repository",), "szl-holdings/a11oy"),
    (("runtime_source_revision",), "e" * 40),
    (("runtime_source_revision",), None),
    (("build", "repository"), "szl-holdings/a11oy"),
    (("build", "revision"), "D" * 40),
    (("build", "revision"), "d" * 40 + "\n"),
    (("build", "revision"), True),
    (("source_binding", "product_repository"), "szl-holdings/a11oy"),
    (("source_binding", "product_revision"), "e" * 40),
    (("source_binding", "hub_surface"), "SZLHOLDINGS/other"),
    (("source_binding", "invalid_sources"), ["GITHUB_SHA"]),
    (("source_binding", "invalid_sources"), None),
    (("source_binding", "invalid_sources"), ""),
    (("source_binding", "distinct_revision_count"), 0),
    (("source_binding", "distinct_revision_count"), 2),
    (("source_binding", "distinct_revision_count"), True),
    (("source_binding", "distinct_revision_count"), 1.0),
    (("source_binding", "distinct_revision_count"), "1"),
    (("source_binding", "evidence_sources"), ["env:LYTE_SOURCE_REVISION"]),
    (("source_binding", "evidence_sources"), ["LYTE_SOURCE_REVISION", "container-file"]),
    (("source_binding", "evidence_sources"), ["LYTE_SOURCE_REVISION", "LYTE_SOURCE_REVISION"]),
    (("source_binding", "evidence_sources"), [" LYTE_SOURCE_REVISION"]),
    (("source_binding", "evidence_sources"), ["LYTE_SOURCE_REVISION", 1]),
    (("source_binding", "evidence_sources"), ["GITHUB_SHA"]),
    (("source_binding", "evidence_sources"), ["source_revision.txt"]),
    (("effectors_enabled",), True),
    (("effectors_enabled",), 0),
    (("effectors_enabled",), None),
    (("human_approval_required",), False),
    (("human_approval_required",), 1),
])
def test_lyte_v2_tuple_must_be_consistent_and_nonauthorizing(path, value):
    payload = lyte_payload()
    target = payload
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    with pytest.raises(witness.ContractError):
        witness.apply_source_repository_policy(
            witness.selected_build_fields(payload), payload, lyte_surface()
        )


@pytest.mark.parametrize("key", [
    "runtime_repository", "runtime_source_revision", "source_revision",
    "effectors_enabled", "human_approval_required",
])
def test_lyte_v2_missing_identity_field_is_not_inferred(key):
    payload = lyte_payload()
    del payload[key]
    with pytest.raises(witness.ContractError):
        witness.apply_source_repository_policy(
            witness.selected_build_fields(payload), payload, lyte_surface()
        )


@pytest.mark.parametrize("field,value", [
    ("id", "finance"), ("hf_repository", "SZLHOLDINGS/other"),
    ("revision_policy", "declared-commit"), ("hf_revision_policy", "runtime-declared"),
    ("default_branch", "preview"),
])
def test_lyte_v2_policy_rechecks_surface_at_use(field, value):
    surface = lyte_surface()
    surface[field] = value
    payload = lyte_payload()
    with pytest.raises(witness.ContractError):
        witness.apply_source_repository_policy(
            witness.selected_build_fields(payload), payload, surface
        )


@pytest.mark.parametrize("proof", ["github", "hf"])
def test_lyte_v2_valid_source_shape_never_substitutes_for_provider_proof(monkeypatch, proof):
    import urllib.error

    install_lyte_observations(monkeypatch, lyte_payload())

    def unavailable(*args, **kwargs):
        raise urllib.error.HTTPError("https://example.invalid", 500, "fixture", {}, None)

    monkeypatch.setattr(witness, "github_default_tip" if proof == "github" else "hf_space_revision", unavailable)
    row = witness.observe_surface(None, lyte_surface(), timeout=1, token=None)
    assert row["verified"] is False
    assert len(row["routes"]) == len(lyte_surface()["required_paths"])
    expected = "source proof:" if proof == "github" else "Hugging Face proof:"
    assert any(message.startswith(expected) for message in row["failures"])


def test_lyte_v2_route_failure_is_not_hidden_by_valid_identity(monkeypatch):
    install_lyte_observations(monkeypatch, lyte_payload())
    original = witness.request_bytes

    def read(opener, url, *, timeout, token=None):
        value = original(opener, url, timeout=timeout, token=token)
        if url.endswith("/readyz"):
            return witness.HttpObservation(url, 503, value.content_type, value.body_sha256, value.body)
        return value

    monkeypatch.setattr(witness, "request_bytes", read)
    row = witness.observe_surface(None, lyte_surface(), timeout=1, token=None)
    assert row["verified"] is False
    assert "/readyz: HTTP 503" in row["failures"]


def test_lyte_v2_policy_does_not_mutate_selected_fields():
    payload = lyte_payload()
    fields = witness.selected_build_fields(payload)
    before = copy.deepcopy(fields)
    result = witness.apply_source_repository_policy(fields, payload, lyte_surface())
    assert fields == before
    assert result is not fields


A11OY_REVISION = "a" * 40
A11OY_TIP = "b" * 40
SHIPPED_DOCKERFILE = (
    b"FROM python:3.12-slim AS runtime\n"
    b"WORKDIR /app\n"
    b"COPY app.py szl_master_workcell.py ./\n"
    b"COPY routers/ ./routers/\n"
    b"COPY .github/workflows/hf-sync.yml ./.github/scripts/\n"
)


def a11oy_surface() -> dict:
    manifest = witness.load_and_validate_manifest(MANIFEST)
    return next(item for item in manifest["platforms"] if item["id"] == "a11oy")


def install_a11oy_observations(monkeypatch, *, tip, compare=None, dockerfile=SHIPPED_DOCKERFILE):
    payload = {
        "status": "OBSERVED", "service": "a11oy", "receipt_minted": False,
        "build": {"state": "OBSERVED", "revision": A11OY_REVISION,
                  "revision_source": "env:SZL_GIT_SHA"},
    }

    def read(_opener, url, *, timeout, token=None):
        assert token is None  # Never send GitHub authority to a public app.
        body = json.dumps(payload if url.endswith("/api/build-info") else {}).encode()
        return witness.HttpObservation(url, 200, "application/json", witness.sha256_hex(body), body)

    def github_tip(_opener, repository, branch, *, timeout, token):
        assert (repository, branch) == ("szl-holdings/a11oy", "main")
        return tip, {"status": 200}

    def github_compare(_opener, repository, base, head, *, timeout, token):
        assert (repository, base, head) == ("szl-holdings/a11oy", A11OY_REVISION, tip)
        assert compare is not None, "an exact default tip needs no compare"
        return compare, {"status": 200}

    def github_file(_opener, repository, path, revision, *, timeout, token):
        assert (repository, path, revision) == ("szl-holdings/a11oy", "Dockerfile", tip)
        return dockerfile, {"status": 200}

    monkeypatch.setattr(witness, "request_bytes", read)
    monkeypatch.setattr(witness, "github_default_tip", github_tip)
    monkeypatch.setattr(witness, "github_compare", github_compare)
    monkeypatch.setattr(witness, "github_file_bytes", github_file)
    monkeypatch.setattr(witness, "hf_space_revision", lambda *a, **kw: ("f" * 40, {"status": 200}))


def ahead_by_one(*files: dict) -> dict:
    return {"status": "ahead", "ahead_by": 1, "behind_by": 0, "files": list(files)}


def test_a11oy_uses_the_payload_equivalent_policy_only_for_its_own_space(tmp_path):
    assert a11oy_surface()["revision_policy"] == "payload-equivalent-default-branch"
    manifest = raw_manifest()
    item = next(row for row in manifest["public_products"] if row["id"] == "killinchu")
    item["revision_policy"] = "payload-equivalent-default-branch"
    with pytest.raises(witness.ContractError, match="limited to the a11oy Space"):
        witness.load_and_validate_manifest(write_manifest(tmp_path, manifest))


def test_a11oy_exact_default_tip_needs_no_compare(monkeypatch):
    install_a11oy_observations(monkeypatch, tip=A11OY_REVISION)
    row = witness.observe_surface(None, a11oy_surface(), timeout=1, token=None)
    assert row["verified"] is True, row["failures"]
    assert row["source_proof"]["match"] == "EXACT"
    assert "payload_equivalence" not in row["source_proof"]


def test_a11oy_tip_that_ships_nothing_new_is_payload_equivalent(monkeypatch):
    compare = ahead_by_one(
        {"filename": ".github/workflows/tests.yml", "status": "modified"},
        {"filename": "tests/test_evidence_reconcile_identity.py", "status": "added"},
        {"filename": "tools/evidence_reconcile.py", "status": "modified"},
    )
    install_a11oy_observations(monkeypatch, tip=A11OY_TIP, compare=compare)
    row = witness.observe_surface(None, a11oy_surface(), timeout=1, token=None)
    assert row["verified"] is True, row["failures"]
    proof = row["source_proof"]
    assert proof["match"] == "PAYLOAD_EQUIVALENT"
    assert proof["expected_revision"] == A11OY_TIP
    assert row["build"]["source_revision"] == A11OY_REVISION
    assert proof["payload_equivalence"]["shipped_paths_changed"] == []
    assert len(proof["payload_equivalence"]["changed_paths"]) == 3


@pytest.mark.parametrize("changed", [
    {"filename": "szl_master_workcell.py", "status": "modified"},
    {"filename": "routers/new_route.py", "status": "added"},
    {"filename": ".github/workflows/hf-sync.yml", "status": "modified"},
    {"filename": "Dockerfile", "status": "modified"},
    {"filename": "README.md", "status": "modified"},
    {"filename": "docs/moved.py", "status": "renamed", "previous_filename": "app.py"},
])
def test_a11oy_tip_that_changes_a_shipped_path_is_drift(monkeypatch, changed):
    install_a11oy_observations(monkeypatch, tip=A11OY_TIP, compare=ahead_by_one(changed))
    row = witness.observe_surface(None, a11oy_surface(), timeout=1, token=None)
    assert row["verified"] is False
    assert row["source_proof"]["match"] == "NONE"
    assert any("shipped paths changed" in message for message in row["failures"])


@pytest.mark.parametrize("compare", [
    {"status": "diverged", "ahead_by": 1, "behind_by": 2, "files": []},
    {"status": "behind", "ahead_by": 0, "behind_by": 1, "files": []},
    {"status": "ahead", "ahead_by": 1, "behind_by": 0},
    {"status": "ahead", "ahead_by": 1, "behind_by": 0,
     "files": [{"filename": f"tests/test_{index}.py"} for index in range(300)]},
])
def test_a11oy_unprovable_ancestry_or_file_list_is_not_equivalent(monkeypatch, compare):
    install_a11oy_observations(monkeypatch, tip=A11OY_TIP, compare=compare)
    row = witness.observe_surface(None, a11oy_surface(), timeout=1, token=None)
    assert row["verified"] is False
    assert row["source_proof"]["match"] == "NONE"


def test_a11oy_unparsable_dockerfile_fails_closed(monkeypatch):
    compare = ahead_by_one({"filename": "tests/test_only.py", "status": "modified"})
    install_a11oy_observations(
        monkeypatch, tip=A11OY_TIP, compare=compare,
        dockerfile=b"FROM python:3.12-slim\nRUN echo unreviewed\n",
    )
    row = witness.observe_surface(None, a11oy_surface(), timeout=1, token=None)
    assert row["verified"] is False
    assert row["source_proof"]["match"] == "NONE"
    assert any("Dockerfile COPY sources are not provable" in message for message in row["failures"])


def test_real_dockerfile_copy_sources_separate_shipped_from_repository_only_paths():
    sources = witness.dockerfile_copy_sources((ROOT / "Dockerfile").read_bytes())
    for shipped in ("szl_master_workcell.py", ".github/workflows/hf-sync.yml", "data/genome.json"):
        assert shipped in sources
    for path in (".github/workflows/tests.yml", "tests/test_public_estate_live_witness.py"):
        assert not any(path == source or path.startswith(source + "/") for source in sources)


def test_github_file_bytes_requires_the_matching_blob_sha(monkeypatch):
    data = b"FROM python:3.12-slim\n"
    payload = {
        "type": "file", "encoding": "base64",
        "content": base64.b64encode(data).decode(),
        "sha": hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest(),
    }

    def read_json(_opener, url, *, timeout, token=None):
        body = json.dumps(payload).encode()
        return witness.HttpObservation(url, 200, "application/json", witness.sha256_hex(body), body), payload

    monkeypatch.setattr(witness, "request_json", read_json)
    assert witness.github_file_bytes(None, "szl-holdings/a11oy", "Dockerfile", A11OY_TIP,
                                     timeout=1, token=None)[0] == data
    payload["sha"] = "0" * 40
    with pytest.raises(witness.ContractError, match="blob proof mismatch"):
        witness.github_file_bytes(None, "szl-holdings/a11oy", "Dockerfile", A11OY_TIP,
                                  timeout=1, token=None)



@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_witness_ci_tracks_real_dockerfile_and_its_parser(event):
    """A wheel verification change must be caught before the next schedule."""
    workflow = ROOT / ".github" / "workflows" / "public-estate-live-witness.yml"
    # The witness job only installs pytest. Inspect the pinned block-list
    # format directly so this contract does not depend on a YAML dependency.
    lines = workflow.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"  {event}:") + 1
    block = []
    for line in lines[start:]:
        if line.strip() and not line.startswith("    "):
            break
        block.append(line)
    paths = block.index("    paths:") + 1
    included = set()
    for line in block[paths:]:
        if not line.startswith("      - "):
            break
        included.add(line[8:])
    assert {
        "Dockerfile",
        "scripts/build_gdw_installed_source_manifest.py",
        "scripts/public_estate_live_witness.py",
        "governance/public-estate.v1.json",
        "tests/test_public_estate_live_witness.py",
        "tests/test_public_estate_availability_readiness_boundary.py",
        ".github/workflows/public-estate-live-witness.yml",
    } <= included


def test_hf_space_revision_passes_read_token_to_provider_api(monkeypatch):
    calls = []

    def fake_request_json(opener, url, *, timeout, token=None):
        calls.append((url, timeout, token))
        return (
            type("Observation", (), {"receipt": lambda self: {"status": 200}})(),
            {"sha": "a" * 40},
        )

    monkeypatch.setattr(witness, "request_json", fake_request_json)
    revision, _proof = witness.hf_space_revision(
        None,
        "SZLHOLDINGS/example",
        timeout=7,
        token="read-token",
    )

    assert revision == "a" * 40
    assert calls == [
        ("https://huggingface.co/api/spaces/SZLHOLDINGS/example", 7, "read-token")
    ]


@pytest.mark.parametrize("reader", [None, "hf-test-reader"])
def test_live_witness_isolates_provider_credentials(monkeypatch, reader):
    manifest = witness.load_and_validate_manifest(MANIFEST)
    manifest["platforms"] = []
    manifest["public_products"] = [lyte_surface()]
    install_lyte_observations(monkeypatch, lyte_payload())
    monkeypatch.setenv("GITHUB_TOKEN", "github-test-reader")
    monkeypatch.setenv("HF_ORG_TOKEN", "unused-org-token")
    monkeypatch.setenv("HF_TOKEN", "unused-general-token")
    monkeypatch.setenv("HF_INVENTORY_READ_TOKEN", reader or "  ")
    seen = []

    def github_tip(_opener, repository, branch, *, timeout, token):
        seen.append(("github", token))
        return "d" * 40, {"status": 200}

    def hf_revision(_opener, repository, *, timeout, token):
        seen.append(("hf", token))
        return "f" * 40, {"status": 200}

    monkeypatch.setattr(witness, "github_default_tip", github_tip)
    monkeypatch.setattr(witness, "hf_space_revision", hf_revision)
    receipt = witness.run_live(manifest, timeout=1, retry_seconds=0, retry_interval=1)
    assert seen == [("github", "github-test-reader"), ("hf", reader)]
    assert receipt["surfaces"][0]["verified"] is True
    assert "test-reader" not in json.dumps(receipt)


def test_provider_unauthorized_cannot_verify_or_fall_back_to_another_token(monkeypatch):
    install_lyte_observations(monkeypatch, lyte_payload())
    calls = []

    def denied(_opener, repository, *, timeout, token):
        calls.append(token)
        raise witness.urllib.error.HTTPError(
            "https://huggingface.co/api/spaces/SZLHOLDINGS/lyte",
            401, "Unauthorized", {}, None,
        )

    monkeypatch.setattr(witness, "hf_space_revision", denied)
    row = witness.observe_surface(
        None, lyte_surface(), timeout=1, token="github-test-reader", hf_token="hf-test-reader"
    )
    assert calls == ["hf-test-reader"]
    assert row["verified"] is False
    assert any("Hugging Face proof" in msg and "401" in msg for msg in row["failures"])
    assert "test-reader" not in json.dumps(row)



def test_hf_reader_stays_on_initial_metadata_request():
    class CheckRedirect:
        def open(self, req, *, timeout):
            assert req.get_header("Authorization") == "Bearer hf-test-reader"
            redirected = witness.SameHostRedirectHandler().redirect_request(
                req, None, 302, "Found", {}, "https://huggingface.co/another-path"
            )
            assert redirected.get_header("Authorization") is None
            with pytest.raises(witness.urllib.error.HTTPError):
                witness.SameHostRedirectHandler().redirect_request(
                    req, None, 302, "Found", {}, "https://example.org/another-host"
                )
            raise TimeoutError("checked before network")

    with pytest.raises(TimeoutError, match="checked before network"):
        witness.hf_space_revision(
            CheckRedirect(), "SZLHOLDINGS/lyte", timeout=1, token="hf-test-reader"
        )
