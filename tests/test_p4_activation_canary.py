"""Deterministic P4 observation and credential-confinement regressions."""
import copy
from email.message import Message
import json
import urllib.request

import pytest

from tools import p4_activation_canary as canary

SHA = "a" * 40
TENANT = "tenant-private-識別"
TOKEN = "private-canary-token"


def payloads():
    build = {"status": "OBSERVED", "build": {"state": "OBSERVED", "revision": SHA,
             "revision_source": "env:SZL_GIT_SHA"}, "receipt_minted": False}
    ready = {"ok": True, "schema": {"ok": True, "state": "SCHEMA_CURRENT",
             "expected_versions": canary.VERSIONS[:], "applied_versions": canary.VERSIONS[:],
             "detail": "applied versions and checksums match"},
             "auth": {"state": "TENANT_AUTH_CONFIGURED"}, "gpu_available": False,
             "scientific_status": "UNKNOWN", "money": {"settlement_record": "UNKNOWN"}}
    assets = {"ok": True, "tenant_id": TENANT, "assets": [], "collapsed_badge": None}
    return [build, ready, assets, copy.deepcopy(build)]


def check(report, status="HOLD"):
    assert report["status"] == status
    assert report["production_ready"] is False
    assert report["execution_authority"] is False
    assert report["same_process_binding"] == "NOT_ESTABLISHED"
    encoded = json.dumps(report, ensure_ascii=False)
    assert TENANT not in encoded and TOKEN not in encoded
    assert canary.ORIGIN not in encoded and "assets" not in report
    return report


def grade(values=None, source=SHA, tenant=TENANT):
    return canary.assess(*(payloads() if values is None else values), source, tenant)


def test_actual_api_extra_fields_and_unicode_are_accepted_without_authority():
    check(grade(), "P4_ACTIVATION_OBSERVED")


@pytest.mark.parametrize("source", ["", None, True, 1, "A" * 40, "a" * 39, "a" * 41, "a" * 40 + "\n"])
def test_invalid_operator_source(source):
    assert check(grade(source=source))["reason"] == "EXPECTED_SOURCE_INVALID"


@pytest.mark.parametrize("tenant", ["", None, True, 1, "x\x00y", "\ud800"])
def test_invalid_operator_tenant(tenant):
    assert check(grade(tenant=tenant))["reason"] == "EXPECTED_TENANT_INVALID"


@pytest.mark.parametrize("index", range(4))
@pytest.mark.parametrize("value", [None, [], True, 1, "true"])
def test_invalid_top_level_payloads(index, value):
    values = payloads()
    values[index] = value
    check(grade(values))


@pytest.mark.parametrize("index", [0, 3])
@pytest.mark.parametrize("value", [None, [], {}, True, {"revision": 1}, {"revision": "b" * 40}])
def test_build_missing_malformed_or_source_moves(index, value):
    values = payloads()
    values[index]["build"] = value
    check(grade(values))


@pytest.mark.parametrize("field", ["ok", "schema.ok"])
@pytest.mark.parametrize("value", [1, 1.0, "true", False, None, {}, []])
def test_boolean_laundering(field, value):
    values = payloads()
    obj = values[1] if field == "ok" else values[1]["schema"]
    obj["ok"] = value
    check(grade(values))


@pytest.mark.parametrize("field", ["expected_versions", "applied_versions"])
@pytest.mark.parametrize("value", [[], None, {}, "0001_release_lifecycle", [True],
    canary.VERSIONS[:-1], canary.VERSIONS + [canary.VERSIONS[0]], list(reversed(canary.VERSIONS))])
def test_exact_migration_inventory(field, value):
    values = payloads()
    values[1]["schema"][field] = value
    assert check(grade(values))["reason"] == "MIGRATION_VERSION_MISMATCH"


@pytest.mark.parametrize("field,value", [
    ("schema", None), ("schema", []), ("auth", None), ("auth", []),
    ("auth", {"state": "TENANT_AUTH_UNCONFIGURED"}),
    ("auth", {"state": True}),
])
def test_nested_schema_and_auth_types(field, value):
    values = payloads()
    values[1][field] = value
    check(grade(values))


def test_schema_drift_is_not_accepted_even_with_three_versions():
    values = payloads()
    values[1]["schema"]["state"] = "SCHEMA_CHECKSUM_DRIFT"
    assert check(grade(values))["reason"] == "SCHEMA_INVALID"


@pytest.mark.parametrize("field,value", [
    ("ok", 1), ("ok", 1.0), ("ok", "true"),
    ("tenant_id", "other-private-tenant"), ("tenant_id", None), ("tenant_id", 1),
    ("assets", {}), ("assets", None), ("assets", [True]), ("assets", ["x"]),
])
def test_asset_response_contract(field, value):
    values = payloads()
    values[2][field] = value
    check(grade(values))


def test_asset_payload_never_enters_report():
    values = payloads()
    values[2]["assets"] = [{"asset_id": "private-asset-name", "data": TOKEN}]
    report = check(grade(values), "P4_ACTIVATION_OBSERVED")
    assert "private-asset-name" not in json.dumps(report)


@pytest.mark.parametrize("body", [
    b'{"ok":true,"ok":false}', b'{"x":NaN}', b'{"x":Infinity}', b'{"x":1e400}',
    b'{"nested":{"x":1,"x":2}}', b"null trailing", b"\xff", b"[" * 2000,
])
def test_strict_json(body):
    with pytest.raises((ValueError, UnicodeError, RecursionError)):
        canary.decode_json(body)


def test_json_body_cap():
    with pytest.raises(ValueError):
        canary.decode_json(b" " * (canary.MAX_BYTES + 1))


def test_collection_is_read_only_sequential_and_token_scoped():
    values = iter(payloads())
    calls = []
    def fetch(path, token, timeout):
        calls.append((path, token, timeout))
        return 200, next(values)
    check(canary.collect(SHA, TENANT, TOKEN, fetch=fetch), "P4_ACTIVATION_OBSERVED")
    assert [x[0] for x in calls] == [canary.BUILD, canary.READY, canary.ASSETS, canary.BUILD]
    assert [x[1] for x in calls] == [None, None, TOKEN, None]
    assert all(0 < x[2] <= 8 for x in calls)


@pytest.mark.parametrize("token", [None, "", "bad\r\nheader", "contains space", "x" * 4097, "\u00e9"])
def test_bad_token_never_starts_network(token):
    def forbidden(*args):
        raise AssertionError("network must not run")
    assert check(canary.collect(SHA, TENANT, token, fetch=forbidden))["reason"] == "CANARY_TOKEN_INVALID"


@pytest.mark.parametrize("status", [503, 302, 401, True, 200.0, "200"])
def test_http_failure_stops_before_auth_request(status):
    calls = []
    def fetch(*args):
        calls.append(args)
        return status, payloads()[0]
    assert check(canary.collect(SHA, TENANT, TOKEN, fetch=fetch))["reason"] == "HTTP_STATUS"
    assert len(calls) == 1


def test_raw_exception_is_redacted():
    def fetch(*args):
        raise RuntimeError(TOKEN + TENANT)
    assert check(canary.collect(SHA, TENANT, TOKEN, fetch=fetch))["reason"] == "OBSERVATION_UNAVAILABLE"


def test_elapsed_deadline_cannot_return_success():
    times = iter([0, 0, 31])
    def fetch(*args):
        return 200, payloads()[0]
    assert check(canary.collect(SHA, TENANT, TOKEN, fetch=fetch, clock=lambda: next(times)))["reason"] == "OBSERVATION_TIMEOUT"


def test_redirect_cannot_forward_bearer():
    req = urllib.request.Request(canary.ORIGIN + canary.ASSETS,
                                 headers={"Authorization": "Bearer " + TOKEN})
    with pytest.raises(ValueError, match="REDIRECT_REFUSED"):
        canary.NoRedirect().redirect_request(req, None, 302, "", {}, "https://other.example/")


def test_unapproved_path_and_token_scope_never_connect():
    for path, token in [("/other", None), (canary.BUILD, TOKEN), (canary.READY, TOKEN)]:
        with pytest.raises(ValueError):
            canary._fetch(path, token, 1)


@pytest.mark.parametrize("which", ["build", "ready"])
def test_failed_public_prerequisite_never_sends_bearer(which):
    values = payloads()
    if which == "build":
        values[0]["build"]["revision"] = "b" * 40
    else:
        values[1]["auth"]["state"] = "TENANT_AUTH_UNCONFIGURED"
    iterator = iter(values)
    calls = []
    def fetch(path, token, timeout):
        calls.append((path, token))
        return 200, next(iterator)
    check(canary.collect(SHA, TENANT, TOKEN, fetch=fetch))
    assert len(calls) == (1 if which == "build" else 2)
    assert all(token is None for _, token in calls)


class Response:
    status = 200
    def __init__(self, lengths=(), body=b"{}", transfer=None):
        self.headers = Message()
        for length in lengths:
            self.headers["Content-Length"] = length
        if transfer is not None:
            self.headers["Transfer-Encoding"] = transfer
        self.body = body
        self.read_sizes = []
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, size):
        self.read_sizes.append(size)
        return self.body


def install_response(monkeypatch, response):
    calls = []
    class Opener:
        def open(self, request, timeout):
            calls.append((request, timeout))
            return response
    def build(handler):
        assert isinstance(handler, canary.NoRedirect)
        return Opener()
    monkeypatch.setattr(canary.urllib.request, "build_opener", build)
    return calls


@pytest.mark.parametrize("lengths,transfer", [
    (("3",), None), (("1",), None), (("not-a-length",), None),
    (("-1",), None), (("2", "2"), None), (("2",), "chunked"), (("2",), ""),
    ((str(canary.MAX_BYTES + 1),), None),
])
def test_incomplete_oversized_or_ambiguous_response_is_refused(monkeypatch, lengths, transfer):
    response = Response(lengths, transfer=transfer)
    install_response(monkeypatch, response)
    with pytest.raises(ValueError):
        canary._fetch(canary.BUILD, None, 1)


@pytest.mark.parametrize("lengths", [(), ("2",)])
def test_fetch_uses_fixed_origin_get_body_cap_and_auth_scope(monkeypatch, lengths):
    response = Response(lengths)
    calls = install_response(monkeypatch, response)
    assert canary._fetch(canary.ASSETS, TOKEN, 1) == (200, {})
    request, timeout = calls[0]
    assert request.full_url == canary.ORIGIN + canary.ASSETS
    assert request.get_method() == "GET" and timeout == 1
    assert request.get_header("Authorization") == "Bearer " + TOKEN
    assert response.read_sizes == [canary.MAX_BYTES + 1]


def test_public_fetch_has_no_authorization(monkeypatch):
    calls = install_response(monkeypatch, Response())
    canary._fetch(canary.BUILD, None, 1)
    assert calls[0][0].get_header("Authorization") is None


def test_empty_first_transfer_encoding_cannot_hide_second_header(monkeypatch):
    response = Response(("2",), transfer="")
    response.headers["Transfer-Encoding"] = "chunked"
    install_response(monkeypatch, response)
    with pytest.raises(ValueError, match="AMBIGUOUS_CONTENT_LENGTH"):
        canary._fetch(canary.BUILD, None, 1)
