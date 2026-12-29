# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
# Doctrine v11 LOCKED · Λ = Conjecture 1 (advisory, NOT proven)
"""test_boot_preflight — Wave R Dev 1 boot-resilience self-test (network-free).

Asserts the env/secret PREFLIGHT + /healthz behave under the failure that took
the flagship down on 2026-07-08 ("Collision on variables and secrets names"):

  MODULE (pure, no serve.py needed):
    1. On a TOTALLY EMPTY env the preflight DEGRADES (never UNAVAILABLE, never
       raises) — a missing/renamed secret must never crash the estate.
    2. readiness()/preflight_report() NEVER raise, even on a hostile env object.
    3. NAMES ONLY: a secret VALUE never leaks into any preflight output.
    4. Every registered name has exactly one kind (secret|variable) — the exact
       axis HF forbids from colliding — and collision_names() lists them all.
    5. A subsystem whose secret is PRESENT reports LIVE; absent => DEGRADED.

  IN-PROCESS APP (Starlette TestClient, no network — skipped if deps absent):
    6. /api/a11oy/healthz returns 200 even with the env stripped bare (honest
       degrade, NOT a 503) and surfaces rollup.preflight.
    7. /api/a11oy/v1/preflight returns 200 with per-subsystem readiness and the
       collision registry, and leaks no secret value.

Run: python3 test_boot_preflight.py   (or: pytest test_boot_preflight.py)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import szl_boot_preflight as pf  # noqa: E402

_SECRET_SENTINEL = "sk-THIS-IS-A-SECRET-VALUE-DO-NOT-LEAK-0xDEADBEEF"


def _valid_private_pem():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    return ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


# ---------------------------------------------------------------------------
# 1. Empty env => DEGRADED, never UNAVAILABLE, never crash.
# ---------------------------------------------------------------------------
def test_empty_env_degrades_not_crash():
    ready = pf.readiness(env={})
    assert ready["overall"] == pf.DEGRADED, ready
    # by design there are NO hard-required names, so a bare env is DEGRADED
    # (honest) rather than UNAVAILABLE — the estate still boots and serves.
    assert ready["overall"] != pf.UNAVAILABLE
    assert isinstance(ready["subsystems"], list) and ready["subsystems"]


# ---------------------------------------------------------------------------
# 2. Guarded: never raises, even on a hostile env whose .get() explodes.
# ---------------------------------------------------------------------------
class _HostileEnv:
    def get(self, *a, **k):
        raise RuntimeError("simulated env fault")


def test_preflight_never_raises_on_hostile_env():
    rep = pf.preflight_report(env=_HostileEnv())
    assert rep["ok"] is False and "error" in rep
    ready = pf.readiness(env=_HostileEnv())
    # hostile/broken env probing => honest UNAVAILABLE marker, but NO exception
    assert ready["overall"] in (pf.UNAVAILABLE, pf.DEGRADED)


def test_run_preflight_returns_and_never_raises():
    import io
    out = pf.run_preflight(env={}, stream=io.StringIO())
    assert "report" in out and "readiness" in out
    assert out["readiness"]["overall"] == pf.DEGRADED


# ---------------------------------------------------------------------------
# 3. NAMES ONLY — a secret VALUE never appears in preflight output.
# ---------------------------------------------------------------------------
def test_never_leaks_secret_values():
    env = {"HF_TOKEN": _SECRET_SENTINEL, "ANTHROPIC_API_KEY": _SECRET_SENTINEL,
           "SZL_COSIGN_PRIVATE_PEM": _SECRET_SENTINEL}
    rep = pf.preflight_report(env=env)
    ready = pf.readiness(env=env)
    import io
    stream = io.StringIO()
    pf.run_preflight(env=env, stream=stream)
    blob = repr(rep) + repr(ready) + stream.getvalue() + repr(pf.registry())
    assert _SECRET_SENTINEL not in blob, "secret VALUE leaked into preflight output"
    # the NAME is fine to surface
    assert "HF_TOKEN" in rep["present"]


# ---------------------------------------------------------------------------
# 4. Each name has exactly one kind; collision_names lists them all.
# ---------------------------------------------------------------------------
def test_every_name_single_kind_and_collision_list():
    reg = pf.registry()
    kinds = {}
    for spec in reg:
        assert spec["kind"] in (pf.SECRET, pf.VARIABLE), spec
        kinds.setdefault(spec["name"], set()).add(spec["kind"])
    for name, ks in kinds.items():
        assert len(ks) == 1, f"{name} declared as both secret AND variable: {ks}"
    names = pf.collision_names()
    assert set(names) == set(kinds), "collision_names must cover the whole registry"
    assert len(names) == len(set(names)), "collision_names has duplicates"


# ---------------------------------------------------------------------------
# 5. Present secret => that subsystem LIVE; absent => DEGRADED.
# ---------------------------------------------------------------------------
def test_present_secret_lights_subsystem():
    # Either accepted inline key lights the signing subsystem.
    for name in (
        "SZL_COSIGN_PRIVATE_PEM",
        "SZL_COSIGN_PRIVATE_KEY_PEM",
        "A11OY_RECEIPT_KEY_PEM",
    ):
        ready = pf.readiness(env={name: _valid_private_pem()})
        signing = [s for s in ready["subsystems"]
                   if s["subsystem"] == "signing"][0]
        assert signing["label"] == pf.LIVE, signing
        assert signing["missing_secrets"] == [], signing

    # A mounted key source is an equivalent persistent credential.
    import tempfile
    with tempfile.TemporaryDirectory() as temp_dir:
        path = os.path.join(temp_dir, "receipt.pem")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_valid_private_pem())
        mounted = pf.readiness(env={"A11OY_RECEIPT_KEY_PATH": path})
    signing_mounted = [s for s in mounted["subsystems"]
                       if s["subsystem"] == "signing"][0]
    assert signing_mounted["label"] == pf.LIVE, signing_mounted

    # With every accepted source absent, signing honestly degrades.
    signing_absent = [s for s in pf.readiness(env={})["subsystems"]
                      if s["subsystem"] == "signing"][0]
    assert signing_absent["label"] == pf.DEGRADED


def test_invalid_signing_alternative_never_reports_live():
    missing_path = pf.readiness(
        env={"A11OY_RECEIPT_KEY_PATH": "/definitely/missing/receipt.pem"}
    )
    missing_signing = [s for s in missing_path["subsystems"]
                       if s["subsystem"] == "signing"][0]
    assert missing_signing["label"] == pf.UNAVAILABLE, missing_signing

    malformed = pf.readiness(
        env={"SZL_COSIGN_PRIVATE_PEM": "not a private key"}
    )
    malformed_signing = [s for s in malformed["subsystems"]
                         if s["subsystem"] == "signing"][0]
    assert malformed_signing["label"] == pf.UNAVAILABLE, malformed_signing


def test_empty_string_counts_as_absent():
    # a name set to "" (a common HF mis-config) must count as ABSENT, not present
    rep = pf.preflight_report(env={"HF_TOKEN": "   "})
    assert "HF_TOKEN" in rep["absent"] and "HF_TOKEN" not in rep["present"]


def test_inference_bearer_does_not_hide_missing_meter_credentials():
    env = {"A11OY_GPU_TOKEN": _SECRET_SENTINEL}
    energy = next(s for s in pf.readiness(env=env)["subsystems"]
                  if s["subsystem"] == "energy")
    assert energy["label"] == pf.DEGRADED, energy
    assert energy["missing_secrets"] == ["SZL_METER_HMAC_TARGETS"], energy
    assert "SZL_METER_HMAC_TARGETS" in pf.preflight_report(env=env)["absent"]


def test_meter_credentials_are_secret_names_only_in_preflight():
    import io
    env = {"A11OY_GPU_TOKEN": _SECRET_SENTINEL,
           "SZL_METER_HMAC_TARGETS": _SECRET_SENTINEL}
    stream = io.StringIO()
    out = pf.run_preflight(env=env, stream=stream)
    assert _SECRET_SENTINEL not in repr(out) + stream.getvalue()
    assert "SZL_METER_HMAC_TARGETS" in out["report"]["present"]
    spec = next(s for s in pf.registry()
                if s["name"] == "SZL_METER_HMAC_TARGETS")
    assert spec["kind"] == pf.SECRET
    assert "SZL_METER_HMAC_TARGETS" in pf.collision_names()


def test_optional_energy_access_binding():
    origin = "A11OY_OMEN_CF_ACCESS_ORIGIN"
    ident = "A11OY_OMEN_CF_ACCESS_CLIENT_ID"
    secret = "A11OY_OMEN_CF_ACCESS_CLIENT_SECRET"
    base = "A11OY_OMEN_BASE_URL"
    legacy = {"A11OY_GPU_TOKEN": "fixture", "SZL_METER_HMAC_TARGETS": "fixture"}
    settings = {base: "https://gpu.example/v1", origin: "https://gpu.example",
                ident: "fixture-anchor-id", secret: "fixture-anchor-secret"}
    shared = {"A11OY_MODEL_CF_ACCESS_ORIGIN": "https://gateway.example",
              "A11OY_MODEL_CF_ACCESS_CLIENT_ID": "fixture-gateway-id",
              "A11OY_MODEL_CF_ACCESS_CLIENT_SECRET": "fixture-gateway-secret"}
    kinds = {s["name"]: s["kind"] for s in pf.registry()}
    assert kinds[origin] == pf.VARIABLE and kinds[ident] == kinds[secret] == pf.SECRET

    def check(env, label):
        result = pf._subsystem_label({**legacy, **env}, "energy")
        assert result["label"] == label, result
        assert "fixture-" not in repr(result) and ".example" not in repr(result)
        return result

    check({}, pf.LIVE)
    check({base: settings[base], **shared}, pf.LIVE)
    check({**settings, **shared}, pf.LIVE)
    check({**settings, base: "", "A11OY_ENERGY_OMEN_URL": settings[origin]}, pf.LIVE)
    for key in settings:
        partial = {k: v for k, v in settings.items() if k != key}
        result = check(partial, pf.DEGRADED)
        assert key in result["missing_secrets"] + result["missing_configuration"]
        check({**settings, key: ""}, pf.DEGRADED)
    for change in ({origin: "https://other.example"}, {base: "https://gpu.example/extra/v1"},
                   {ident: "fixture-gateway-id"}, {secret: "fixture-gateway-secret"},
                   {"A11OY_MODEL_CF_ACCESS_ORIGIN": "https://gpu.example:443"}):
        assert check({**shared, **settings, **change}, pf.DEGRADED)["configuration_error"]


def test_series_a_storage_requires_exact_attached_mount():
    env = {
        "A11OY_REQUIRE_PERSISTENT_STORAGE": "1",
        "A11OY_SERIES_A_DB": "/data/a11oy/series-a/control-plane-v2.sqlite3",
        "A11OY_SERIES_A_REQUIRE_MOUNT": "/data",
        "A11OY_SERIES_A_SQLITE_JOURNAL": "DELETE",
    }
    original = pf.os.path.ismount
    try:
        pf.os.path.ismount = lambda value: value == os.path.abspath("/data")
        ready = pf.readiness(env=env)
        storage = [
            item for item in ready["subsystems"]
            if item["subsystem"] == "series-a-storage"
        ][0]
        assert storage["label"] == pf.LIVE, storage

        escaped = dict(env)
        escaped["A11OY_SERIES_A_DB"] = "/tmp/control-plane.sqlite3"
        escaped_ready = pf.readiness(env=escaped)
        escaped_storage = [
            item for item in escaped_ready["subsystems"]
            if item["subsystem"] == "series-a-storage"
        ][0]
        assert escaped_storage["label"] == pf.UNAVAILABLE, escaped_storage

        detached = dict(env)
        pf.os.path.ismount = lambda value: False
        detached_ready = pf.readiness(env=detached)
        detached_storage = [
            item for item in detached_ready["subsystems"]
            if item["subsystem"] == "series-a-storage"
        ][0]
        assert detached_storage["label"] == pf.UNAVAILABLE, detached_storage
    finally:
        pf.os.path.ismount = original

    missing = [
        item for item in pf.readiness(env={})["subsystems"]
        if item["subsystem"] == "series-a-storage"
    ][0]
    assert missing["label"] == pf.DEGRADED
    assert set(missing["missing_configuration"]) == {
        "A11OY_REQUIRE_PERSISTENT_STORAGE",
        "A11OY_SERIES_A_DB",
        "A11OY_SERIES_A_REQUIRE_MOUNT",
        "A11OY_SERIES_A_SQLITE_JOURNAL",
    }


# ---------------------------------------------------------------------------
# 6 + 7. In-process app: /healthz stays 200 and /preflight works on a bare env.
# Skipped (not failed) if fastapi/starlette/httpx are unavailable.
# ---------------------------------------------------------------------------
def _load_testclient():
    try:
        from starlette.testclient import TestClient
    except Exception:
        return None
    try:
        import serve
    except Exception as exc:  # serve import failing IS a real failure to report
        raise AssertionError(f"serve.py failed to import: {exc!r}") from exc
    return TestClient(serve.app)


def test_healthz_200_and_preflight_route_when_env_bare():
    # strip the env down to nothing app-relevant, then boot in-process.
    saved = dict(os.environ)
    try:
        for k in list(os.environ):
            if k in pf._BY_NAME:
                del os.environ[k]
        client = _load_testclient()
        if client is None:
            print("[skip] starlette/httpx unavailable — module tests already cover core")
            return
        r = client.get("/api/a11oy/healthz")
        assert r.status_code == 200, f"/healthz must never 503 on a bare env; got {r.status_code}"
        body = r.json()
        assert "preflight" in body.get("rollup", {}), "healthz rollup must include preflight"
        pr = client.get("/api/a11oy/v1/preflight")
        assert pr.status_code == 200, pr.status_code
        pj = pr.json()
        assert pj["status"] in (pf.LIVE, pf.DEGRADED, pf.UNAVAILABLE)
        assert pj["readiness"]["subsystems"], pj
        assert len(pj["collision_names"]) == len(pf.collision_names())
        # a secret value set now must not leak through the live route
        assert _SECRET_SENTINEL not in pr.text
    finally:
        os.environ.clear()
        os.environ.update(saved)


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------
def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    passed = 0
    for t in tests:
        t()
        passed += 1
        print(f"  ok  {t.__name__}")
    print(f"\ntest_boot_preflight: {passed}/{len(tests)} passed (network-free)")


if __name__ == "__main__":
    _run()
