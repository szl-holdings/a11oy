#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""SIMULATED producers test the actual manifest-to-browser readiness boundary."""

from copy import deepcopy
import json
import re
import shutil
import subprocess

import pytest

import a11oy_frontier_page as page
import szl_frontier_manifest as manifest


@pytest.fixture(scope="module")
def browser_validator():
    html = page._page_html("a11oy")
    schema = re.search(r"const CAPABILITY_READINESS_SCHEMA = [^;]+;", html)
    function = re.search(
        r"function capabilityReadiness\(value\) \{.*?^\}", html, re.M | re.S
    )
    assert schema and function, "the served page must expose its readiness validator"
    return (
        "const fs = require('node:fs');\n"
        + schema.group() + "\n" + function.group()
        + "\nprocess.stdout.write(JSON.stringify(capabilityReadiness("
        "JSON.parse(fs.readFileSync(0, 'utf8')))));"
    )


@pytest.mark.parametrize(
    "reasons,expected",
    [
        (["   "], ["invalid_operational_evidence_reason"]),
        ([""], ["invalid_operational_evidence_reason"]),
        ([None], ["invalid_operational_evidence_reason"]),
        ([7], ["invalid_operational_evidence_reason"]),
        ([False], ["invalid_operational_evidence_reason"]),
        ([{}], ["invalid_operational_evidence_reason"]),
        ([["nested"]], ["invalid_operational_evidence_reason"]),
        (
            ["operator_stopped", "  ", 7, "operator_stopped", "signer_not_ready"],
            ["operator_stopped", "invalid_operational_evidence_reason", "signer_not_ready"],
        ),
        ([], ["explicit_operational_evidence_not_satisfied"]),
        (None, ["explicit_operational_evidence_not_satisfied"]),
        ("unstructured", ["explicit_operational_evidence_not_satisfied"]),
    ],
)
def test_unmet_reason_projection_is_accepted_by_the_actual_browser_validator(
    monkeypatch, browser_validator, reasons, expected
):
    source = {
        "name": "SIMULATED blocked source",
        "category": "test",
        "label": manifest.MEASURED,
        "status": "OK",
        "ok": True,
        "provenance": {"endpoint": "/api/test/evidence"},
        "operational_evidence": {
            "predicate": "SIMULATED bounded condition",
            "satisfied": False,
            "reasons": reasons,
        },
    }
    original = deepcopy(source)
    sibling = {
        **source,
        "name": "SIMULATED available sibling",
        "operational_evidence": {
            "predicate": "SIMULATED sibling condition", "satisfied": True, "reasons": []
        },
    }
    monkeypatch.setattr(
        manifest, "_TILE_SPECS",
        [(lambda: source, source["name"], "test", source["provenance"])],
    )
    monkeypatch.setattr(manifest, "_concept_tile_inference_provenance", lambda: sibling)

    result = manifest._build_manifest()
    explanation = result["capabilities"][0]["operational_readiness"]
    summary = result["summary"]["operational_readiness"]

    assert source == original
    assert explanation["ready"] is False and explanation["state"] == "NOT_READY"
    assert explanation["source_reachable"] is True
    assert explanation["reasons"] == expected
    assert summary["ready"] is False
    assert summary["blocked_tiles"] == [
        {"name": source["name"], "ready": False, "reasons": expected}
    ]
    assert summary["ready_tiles"] == [sibling["name"]]

    _assert_browser_accepts(browser_validator, explanation)


def _assert_browser_accepts(browser_validator, explanation):
    node = shutil.which("node")
    assert node, "Node is required to execute the served browser readiness validator"
    run = subprocess.run(
        [node, "-e", browser_validator],
        input=json.dumps(explanation),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads(run.stdout) == explanation


@pytest.mark.parametrize("read_s,change,ready", [
    (29.999999, None, True), (30, None, True), (30.000001, None, False),
    (-30, None, True), (-30.000001, "fresh_probe_expired_receipt", False),
    (29, "same", True), (29, "model", False), (29, "digest", False),
    (29, "missing", False), (29, "disabled", False), (29, "port", False),
    (29, "mid_read", False), (-30, "probe_clock_rollback", True),
])
def test_cached_fabric_tracks_pool_receipt_window(
    monkeypatch, tmp_path, browser_validator, read_s, change, ready,
):
    """A simulated governed probe goes through real ingest, GETs and browser JS."""
    from datetime import datetime, timedelta, timezone
    from hashlib import sha256
    from types import SimpleNamespace

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import szl_backend_hardening as bh
    import szl_compute_pool_contract as pool
    import szl_pool_receipt_ingest as ingest
    from tools import mint_pool_receipt as mint

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)

    class Clock(datetime):
        offset = 0

        @classmethod
        def now(cls, tz=None):
            return (start + timedelta(seconds=cls.offset)).astimezone(tz)

    for module in (mint, ingest, pool):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(manifest, "datetime", SimpleNamespace(datetime=Clock, timezone=timezone))
    ticks = iter((0.0, 0.05))
    monkeypatch.setattr(mint, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key()
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    node, model, key_id = bh.BLACKWELL_ID, "fixture:1", "a11oy-pool-attester-fixture-v1"
    root = {
        "keyid": key_id, "node_ids": [node],
        "public_key_pem": public.public_bytes(serialization.Encoding.PEM, fmt).decode(),
        "sha256": sha256(public.public_bytes(serialization.Encoding.DER, fmt)).hexdigest(),
    }
    for name in ("A11OY_POOL_RECEIPT_PUBLIC_KEY_PEM", "A11OY_POOL_RECEIPT_PUBLIC_KEY_SHA256"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("A11OY_POOL_RECEIPT_TRUST_ROOTS", json.dumps([root]))
    monkeypatch.setenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", str(tmp_path))
    monkeypatch.setenv("A11OY_POOL_RECEIPT_MAX_AGE_S", "30")
    monkeypatch.setenv(ingest.INGEST_TOKEN_ENV, "fixture-only")
    monkeypatch.setenv(bh.BLACKWELL_PORT_ENV, "19765")
    monkeypatch.setenv(bh.BLACKWELL_MODEL_ENV, model)
    monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, "a" * 64)
    fabric = {
        "cached_at": start.isoformat(),
        "nodes": [{"name": node, "kind": "sovereign-gpu", "reachable": True,
                   "sovereign": True, "endpoint": "fixture"}],
        "counts": {"nodes_total": 1, "nodes_reachable": 1, "gpu_nodes_reachable": 1,
                   "sovereign_gpu_nodes_reachable": 1},
    }
    def inventory():
        # The simulated transport answers only through the original forward.
        if bh.blackwell_pin() is None or bh.blackwell_pin()[2] != 19765:
            return {"nodes": [], "counts": {}}
        if change in {"probe_clock_rollback", "fresh_probe_expired_receipt"}:
            # Refresh transport independently of the signed receipt. Otherwise
            # a rollback beyond 30s invalidates the probe and masks the receipt boundary.
            monkeypatch.setattr(bh, "_now_iso", lambda: Clock.now(timezone.utc).isoformat())
            sweep = {k: v for k, v in fabric.items() if k != "cached_at"}
            return bh.TTLCache(ttl=15).get_or_compute(lambda: sweep)
        return fabric

    monkeypatch.setattr(bh, "probe_fabric_pool", inventory)
    monkeypatch.setattr(manifest, "_TILE_SPECS", [
        spec for spec in manifest._TILE_SPECS if spec[2] == "compute"
    ])
    monkeypatch.setattr(manifest, "_tile_governance", lambda app: {})
    monkeypatch.setattr(manifest, "_concept_tile_inference_provenance", lambda: {
        "name": "SIMULATED sibling", "category": "test", "label": manifest.MEASURED,
        "status": "OK", "ok": True, "provenance": {},
        "operational_evidence": {"predicate": "fixture", "satisfied": True, "reasons": []},
    })
    app = FastAPI()
    ingest.register(app)
    pool.register(app)
    manifest.register(app)
    prefix = "/api/a11oy/v1"
    args = SimpleNamespace(
        model=model, key_id=key_id, node_id=node, base_url="https://fixture.invalid",
        token_file="fixture", ingest_token_file="fixture", timeout_ms=5000,
        max_input_tokens=256, max_output_tokens=32, ingest_timeout_s=5,
        ingest_url=prefix + "/compute-pool/receipts",
    )
    sent = []

    def transport(url, *, method="GET", body=None, token=None, **kwargs):
        if url == args.base_url + "/api/tags":
            return 200, json.dumps({"models": [{"name": model, "digest": "a" * 64}]}).encode()
        if url == args.base_url + "/v1/chat/completions":
            assert method == "POST" and json.loads(body)["model"] == model
            return 200, json.dumps({
                "model": model, "usage": {"prompt_tokens": 16, "completion_tokens": 2},
                "choices": [{"finish_reason": "stop",
                             "message": {"role": "assistant", "content": "READY"}}],
            }).encode()
        assert url == args.ingest_url and method == "POST"
        sent.append(body)
        response = client.post(url, content=body, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        })
        return response.status_code, response.content

    monkeypatch.setattr(mint, "_read_secret", lambda _: "fixture-only")
    monkeypatch.setattr(mint, "_http_json", transport)
    with TestClient(app) as client:
        pool_url = prefix + "/compute-pool/v1"
        url = prefix + "/frontier/manifest"
        assert client.get(pool_url).json()["counts"]["ready"] == 0
        assert mint.mint_once(args, key)
        raw, = sent
        stored, = tmp_path.glob("*.dsse.json")
        assert stored.read_bytes() == raw
        Clock.offset = 29
        first = client.get(url).json()
        assert first["summary"]["operational_readiness"]["ready"] is True
        evidence, = first["capabilities"][0]["inference_evidence"]
        assert evidence["receipt_sha256"] == sha256(raw).hexdigest()
        Clock.offset = read_s
        if change == "model":
            monkeypatch.setenv(bh.BLACKWELL_MODEL_ENV, "fixture:2")
        elif change == "digest":
            monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, "b" * 64)
        elif change == "missing":
            monkeypatch.delenv(bh.BLACKWELL_DIGEST_ENV)
        elif change == "disabled":
            for env in (bh.BLACKWELL_MODEL_ENV, bh.BLACKWELL_PORT_ENV, bh.BLACKWELL_DIGEST_ENV):
                monkeypatch.delenv(env)
        elif change == "port":
            monkeypatch.setenv(bh.BLACKWELL_PORT_ENV, "19766")
        elif change == "mid_read":
            def rotate_during_read(app):
                monkeypatch.setenv(bh.BLACKWELL_PORT_ENV, "19766")
                return {}
            monkeypatch.setattr(manifest, "_tile_governance", rotate_during_read)
        elif change == "same":
            monkeypatch.setenv(bh.BLACKWELL_MODEL_ENV, model)
        second = client.get(url).json()
        assert client.get(pool_url).json()["counts"]["ready"] == int(ready)
        card = second["capabilities"][0]
        explanation = card["operational_readiness"]
        assert explanation["ready"] is ready
        assert second["summary"]["operational_readiness"]["ready"] is ready
        assert card["ownership_verified"] is False
        assert card["inference_evidence"] == ([evidence] if ready else [])
        if change == "probe_clock_rollback":
            # The receipt is still valid at -30s. The original sweep at +29s
            # is now 59s in the future and cannot support a cached result.
            assert first["cached_at"] != second["cached_at"]
            assert card["provenance"]["cached_at"] == Clock.now(timezone.utc).isoformat()
        elif change == "fresh_probe_expired_receipt":
            assert card["provenance"]["cached_at"] == Clock.now(timezone.utc).isoformat()
            assert card["sovereign_gpu_reachable"] == 1
            assert "fabric_transport_observation_not_current" not in explanation["reasons"]
            assert "sovereign_gpu_inference_not_verified" in explanation["reasons"]
        elif ready:
            assert first["cached_at"] == second["cached_at"]
        elif change in {"disabled", "missing", "port", "mid_read"}:
            assert "no_sovereign_gpu_reachable" in explanation["reasons"]
        else:
            assert "sovereign_gpu_inference_not_verified" in explanation["reasons"]
        assert len(sent) == 1 and stored.read_bytes() == raw
    _assert_browser_accepts(browser_validator, explanation)


@pytest.mark.parametrize("second,elapsed", [
    (0, False), (31, True), (-300, True), (None, True), ("invalid", True),
])
def test_cached_fabric_checks_every_receipt(monkeypatch, second, elapsed):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setenv("A11OY_POOL_RECEIPT_MAX_AGE_S", "30")
    now = datetime.now(timezone.utc)
    observed = ((now - timedelta(seconds=second)).isoformat()
                if isinstance(second, int) else second)
    evidence = [{"observed_at": now.isoformat()}, {"observed_at": observed}]
    cached = {"capabilities": [{"category": "compute", "inference_verified": True,
                                "provenance": {"cached_at": now.isoformat()},
                                "inference_evidence": evidence}]}
    assert manifest._fabric_window_elapsed(cached) is elapsed


@pytest.mark.parametrize("path", ["rebuild", "fallback", "pin_read"])
@pytest.mark.parametrize("age_us,valid", [
    (30_000_000, True), (30_000_001, False), (-30_000_000, True), (-30_000_001, False),
])
def test_receipts_at_manifest_return(monkeypatch, path, age_us, valid):
    """The last credited row must still qualify when the manifest leaves the handler."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from fastapi import FastAPI

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    clock = [start]
    builds = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    def compose(app):
        builds.append(True)
        observed = clock[0]
        if path != "pin_read":
            # The first composition needs replacement. The second may expire too.
            delta = 31_000_000 if path == "rebuild" and len(builds) == 1 else age_us
            clock[0] += timedelta(microseconds=delta)
        evidence = [{"observed_at": clock[0].isoformat()}, {"observed_at": observed.isoformat()}]
        return {"ok": True, "capabilities": [{"category": "compute", "inference_verified": True,
                                             "provenance": {"cached_at": observed.isoformat()},
                                             "inference_evidence": evidence}]}

    def pin():
        if path == "pin_read" and builds:
            clock[0] = start + timedelta(microseconds=age_us)
        return None

    def unavailable(app):
        raise RuntimeError("cache unavailable")

    monkeypatch.setenv("A11OY_POOL_RECEIPT_MAX_AGE_S", "30")
    monkeypatch.setattr(manifest, "datetime", SimpleNamespace(datetime=Clock, timezone=timezone))
    monkeypatch.setattr(manifest, "_manifest_pin", pin)
    monkeypatch.setattr(manifest, "_build_manifest", compose)
    monkeypatch.setattr(manifest, "_tile_governance", lambda app: {})
    if path == "fallback":
        monkeypatch.setattr(manifest, "_manifest_cache", unavailable)
    result = manifest.handle_manifest(FastAPI())
    assert len(builds) == (2 if path == "rebuild" else 1)
    assert result["ok"] is valid
    if valid:
        assert result["capabilities"][0]["inference_verified"] is True
    else:
        assert "capabilities" not in result and "summary" not in result
        assert "compute evidence outside" in result["error"]


def test_inflight_manifest_cannot_republish_a_previous_binding(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from fastapi import FastAPI
    import szl_backend_hardening as bh

    app = FastAPI()
    monkeypatch.setenv(bh.BLACKWELL_MODEL_ENV, "fixture:1")
    monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, "a" * 64)
    monkeypatch.setenv(bh.BLACKWELL_PORT_ENV, "19765")
    entered, release = Event(), Event()
    observations = []

    def compose(_app):
        _, digest, _ = bh.blackwell_pin()
        observations.append(digest)
        if digest == "a" * 64:
            entered.set()
            assert release.wait(5)
        return {"capabilities": [], "simulated_ready": digest == "a" * 64}

    monkeypatch.setattr(manifest, "_build_manifest", compose)
    monkeypatch.setattr(manifest, "_tile_governance", lambda app: {})
    with ThreadPoolExecutor(max_workers=2) as pool:
        old = pool.submit(manifest.build_manifest, app)
        try:
            assert entered.wait(2)
            monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, "b" * 64)
            current = pool.submit(manifest.build_manifest, app).result(timeout=2)
            assert current["simulated_ready"] is False
        finally:
            release.set()
        assert old.result(timeout=2) is current
    assert manifest.build_manifest(app) is current
    assert observations == ["a" * 64, "b" * 64]
    assert "19765" not in json.dumps(current) and "b" * 64 not in json.dumps(current)


def test_repeated_rotation_is_bounded_and_discloses_no_binding(monkeypatch):
    from fastapi import FastAPI
    import szl_backend_hardening as bh

    app = FastAPI()
    monkeypatch.setenv(bh.BLACKWELL_MODEL_ENV, "fixture:1")
    monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, "a" * 64)
    monkeypatch.setenv(bh.BLACKWELL_PORT_ENV, "19765")
    reads = []

    def rotate(_app):
        reads.append(True)
        monkeypatch.setenv(bh.BLACKWELL_PORT_ENV, str(19765 + len(reads)))
        return {"capabilities": [], "simulated_ready": True}

    monkeypatch.setattr(manifest, "_build_manifest", rotate)
    monkeypatch.setattr(manifest, "_tile_governance", lambda app: {})
    result = manifest.handle_manifest(app)
    assert result["ok"] is False and "capabilities" not in result
    assert "compute inventory changed" in result["error"]
    assert len(reads) == 2
    assert "fixture:1" not in json.dumps(result) and "1976" not in result["error"]


@pytest.mark.parametrize("age,elapsed", [
    (-30, False), (-30.001, True), (119.999, False), (120, True), (None, True),
])
@pytest.mark.parametrize("verified", [False, True])
def test_cached_compute_card_rechecks_transport_before_return(monkeypatch, age, elapsed, verified):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    clock = SimpleNamespace(now=lambda tz: now)
    monkeypatch.setattr(manifest, "datetime", SimpleNamespace(datetime=clock, timezone=timezone))
    stamp = (now - timedelta(seconds=age)).isoformat() if age is not None else None
    card = {"category": "compute", "nodes_reachable": 1, "inference_verified": verified,
            "inference_evidence": [{"observed_at": now.isoformat()}] if verified else [],
            "provenance": {"cached_at": stamp}}
    assert manifest._fabric_window_elapsed({"capabilities": [card]}) is elapsed
