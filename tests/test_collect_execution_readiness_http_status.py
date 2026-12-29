import importlib.util
import sys
from pathlib import Path

import httpx
import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / ".github" / "scripts" / "collect_execution_readiness.py"
ORIGIN = "https://szlholdings-a11oy.hf.space"
STATUS_URL = ORIGIN + "/api/a11oy/v1/series-a/status"
EXPORT_PREFIX = "/api/a11oy/v1/series-a/execution-observations/exports/"
EXPORT_URL = ORIGIN + EXPORT_PREFIX + "a" * 64


@pytest.fixture(scope="module")
def collector():
    """Load the collector from its repository path without deployment credentials."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location(
        "collect_execution_readiness_http_status_test", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


def make_client(handler, requests):
    """Create an offline client whose transport records every request."""
    def recording_handler(request):
        requests.append(request)
        return handler(request)

    return httpx.Client(transport=httpx.MockTransport(recording_handler))


def json_response(request, status_code, payload=b'{"accepted":true}', **headers):
    """Build a deterministic JSON response with an explicit content length."""
    response_headers = {
        "Content-Type": "application/json",
        "Content-Length": str(len(payload)),
        **headers,
    }
    return httpx.Response(
        status_code,
        headers=response_headers,
        content=payload,
        request=request,
    )


def blocked_code(excinfo):
    """Return the stable machine-readable collection failure code."""
    assert len(excinfo.value.args) == 1
    return excinfo.value.args[0]


def test_http_202_valid_json_is_not_success(collector):
    """A syntactically valid 202 response must fail as unavailable."""
    requests = []

    def handler(request):
        return json_response(request, 202)

    with make_client(handler, requests) as client:
        with pytest.raises(collector.CollectionBlocked) as excinfo:
            collector.fetch_json(client, STATUS_URL)

    assert blocked_code(excinfo) == "READ_RESPONSE_UNAVAILABLE"
    assert len(requests) == 1


def test_http_200_valid_json_is_parsed(collector):
    """A bounded identity-encoded 200 JSON response is returned as a dictionary."""
    requests = []
    payload = b'{"ready":true,"count":2}'

    def handler(request):
        return json_response(request, 200, payload)

    with make_client(handler, requests) as client:
        result = collector.fetch_json(client, STATUS_URL)

    assert result == {"ready": True, "count": 2}
    assert len(requests) == 1
    assert requests[0].headers["Accept-Encoding"] == "identity"


def test_http_302_is_not_followed_and_redirect_target_is_never_requested(collector):
    """A redirect fails locally and cannot cause a second outbound request."""
    requests = []
    redirect_target = ORIGIN + "/redirect-target-must-not-be-read"

    def handler(request):
        assert request.url != httpx.URL(redirect_target)
        return json_response(
            request,
            302,
            b'{"accepted":true}',
            Location=redirect_target,
        )

    with make_client(handler, requests) as client:
        with pytest.raises(collector.CollectionBlocked) as excinfo:
            collector.fetch_json(client, STATUS_URL)

    assert blocked_code(excinfo) == "READ_RESPONSE_UNAVAILABLE"
    assert len(requests) == 1
    assert str(requests[0].url) == STATUS_URL


@pytest.mark.parametrize("status_code", [401, 403])
def test_export_authentication_failures_have_exact_code(collector, status_code):
    """Export 401 and 403 responses map only to EXPORT_ACCESS_DENIED."""
    requests = []

    def handler(request):
        return json_response(request, status_code, b'{"error":"denied"}')

    with make_client(handler, requests) as client:
        with pytest.raises(collector.CollectionBlocked) as excinfo:
            collector.fetch_json(
                client,
                EXPORT_URL,
                authorization="test-token",
                tenant="test-tenant",
            )

    assert blocked_code(excinfo) == "EXPORT_ACCESS_DENIED"
    assert len(requests) == 1
    assert requests[0].headers["Authorization"] == "Bearer test-token"
    assert requests[0].headers["x-a11oy-tenant"] == "test-tenant"


def test_export_404_has_exact_not_found_code(collector):
    """An authenticated export 404 maps only to EXPORT_NOT_FOUND."""
    requests = []

    def handler(request):
        return json_response(request, 404, b'{"error":"missing"}')

    with make_client(handler, requests) as client:
        with pytest.raises(collector.CollectionBlocked) as excinfo:
            collector.fetch_json(
                client,
                EXPORT_URL,
                authorization="test-token",
                tenant="test-tenant",
            )

    assert blocked_code(excinfo) == "EXPORT_NOT_FOUND"
    assert len(requests) == 1


def test_export_409_valid_error_json_maps_to_export_unavailable(collector):
    """The documented valid 409 export error has its specific blocked code."""
    requests = []
    payload = b'{"error":"OBSERVATION_EXPORT_UNAVAILABLE"}'

    def handler(request):
        return json_response(request, 409, payload)

    with make_client(handler, requests) as client:
        with pytest.raises(collector.CollectionBlocked) as excinfo:
            collector.fetch_json(
                client,
                EXPORT_URL,
                authorization="test-token",
                tenant="test-tenant",
            )

    assert blocked_code(excinfo) == "OBSERVATION_EXPORT_UNAVAILABLE"
    assert len(requests) == 1


@pytest.mark.parametrize("kind,code", [
    ("metadata", "HF_METADATA_RATE_LIMITED"),
    ("build", "READ_RATE_LIMITED"),
    ("export", "EXPORT_RATE_LIMITED"),
])
def test_rate_limited(collector, kind, code, monkeypatch):
    calls = []

    class NeverRead(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("stream should not be read")

    def handler(request):
        calls.append(request.url)
        return httpx.Response(429, headers={"Retry-After": "60"}, stream=NeverRead())

    if kind == "metadata":
        url = collector.HF_INFO
    elif kind == "build":
        url = collector.ORIGIN + "/api/build-info"
    else:
        url = EXPORT_URL

    kwargs = {"authorization": "fixture", "tenant": "fixture"} if kind == "export" else {}

    monkeypatch.setattr(collector.time, "sleep", lambda *_: pytest.fail("unexpected retry"))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(collector.CollectionBlocked) as exc:
            collector.fetch_json(client, url, **kwargs)

    assert str(exc.value) == code
    assert len(calls) == 1


@pytest.mark.parametrize("close_error", [httpx.ReadError, RuntimeError])
@pytest.mark.parametrize("retry_after", [None, "invalid", "9" * 256])
def test_429_survives_stream_close_failure(collector, monkeypatch, close_error, retry_after):
    calls = []

    class BrokenClose(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("a throttled response must never be consumed")

        def close(self):
            raise close_error("fixture-private-detail")

    def handler(request):
        calls.append(request.method)
        headers = {} if retry_after is None else {"Retry-After": retry_after}
        return httpx.Response(429, headers=headers, stream=BrokenClose())

    monkeypatch.setattr(collector.time, "sleep", lambda *_: pytest.fail("unexpected retry"))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(collector.CollectionBlocked) as exc:
            collector.fetch_json(client, EXPORT_URL, authorization="fixture-auth", tenant="fixture-tenant")
    assert str(exc.value) == "EXPORT_RATE_LIMITED"
    assert collector._safe_reason(exc.value) == "EXPORT_RATE_LIMITED"
    assert calls == ["GET"]


@pytest.mark.parametrize("failure_at,code,expected", [
    ("before", "HF_METADATA_RATE_LIMITED", ["metadata"]),
    ("export", "EXPORT_RATE_LIMITED", ["metadata", "export"]),
    ("after", "READ_RATE_LIMITED", ["metadata", "export", "build"]),
])
def test_rate_limited_collection_never_replays_export(collector, monkeypatch, failure_at, code, expected):
    from types import SimpleNamespace

    routes = {"metadata": collector.HF_INFO, "export": EXPORT_URL,
              "build": collector.ORIGIN + "/api/build-info"}
    calls = []
    throttle = {"before": "metadata", "export": "export", "after": "build"}[failure_at]

    def handler(request):
        route = next(key for key, url in routes.items() if url == str(request.url))
        calls.append(route)
        if route == throttle:
            return httpx.Response(429, json={"error": "OPERATOR_REQUIRED"})
        return httpx.Response(200, json={"fixture": True})

    def bracket(client, context, **kwargs):
        return collector.fetch_json(client, routes["metadata" if not calls else "build"])

    monkeypatch.setattr(collector.gate, "_context", lambda *_: None)
    monkeypatch.setattr(collector.gate, "canonical_matrix", lambda: None)
    monkeypatch.setattr(collector, "bracket", bracket)
    monkeypatch.setattr(collector, "validate_current_export", lambda *a, **k: ({}, {}))
    monkeypatch.setattr(collector.time, "sleep", lambda *_: pytest.fail("unexpected retry"))
    context = SimpleNamespace(run_nonce="a" * 64, source_revision="b" * 40)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(collector.CollectionBlocked) as exc:
            collector.collect(client, context, operator_token="fixture-auth", tenant="fixture-tenant")
    assert str(exc.value) == code
    assert code not in collector.SERVING_RETRY_CODES
    assert calls == expected


@pytest.mark.parametrize("status,code", [
    (401, "EXPORT_ACCESS_DENIED"), (403, "EXPORT_ACCESS_DENIED"),
    (404, "EXPORT_NOT_FOUND"), (409, "EXPORT_CONFLICT"),
])
def test_export_refusal_survives_broken_close(collector, monkeypatch, status, code):
    calls = []

    class BrokenClose(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("no diagnostic body was declared")

        def close(self):
            raise httpx.ReadError("fixture-private-detail")

    def handler(request):
        calls.append(request.method)
        return httpx.Response(status, stream=BrokenClose())

    monkeypatch.setattr(collector.time, "sleep", lambda *_: pytest.fail("unexpected retry"))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(collector.CollectionBlocked) as exc:
            collector.fetch_json(client, EXPORT_URL, authorization="fixture-auth", tenant="fixture-tenant")
    assert str(exc.value) == code
    assert calls == ["GET"]


@pytest.mark.parametrize("token,code", [
    (None, "HF_METADATA_CREDENTIALS_REQUIRED"),
    ("fixture-reader", "HF_METADATA_ACCESS_DENIED"),
])
@pytest.mark.parametrize("status", [401, 403])
def test_hub_denial_survives_broken_close(collector, monkeypatch, status, token, code):
    calls = []

    class BrokenClose(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("denial body must not be read")

        def close(self):
            raise httpx.ReadError("fixture-private-detail")

    def handler(request):
        calls.append(request.method)
        return httpx.Response(status, stream=BrokenClose())

    monkeypatch.setattr(collector.time, "sleep", lambda *_: pytest.fail("unexpected retry"))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(collector.CollectionBlocked) as exc:
            collector.fetch_json(client, collector.HF_INFO, hf_token=token)
    assert str(exc.value) == code
    assert calls == ["GET"]


def test_interrupted_named_refusal_stays_generic_until_complete(collector, monkeypatch):
    calls = []

    class BrokenBody(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"error":"OPERATOR_REQUIRED"}'
            raise httpx.ReadError("fixture-private-detail")

    def handler(request):
        calls.append(request.method)
        return httpx.Response(409, stream=BrokenBody(), headers={
            "Content-Type": "application/json", "Content-Length": "30",
        })

    monkeypatch.setattr(collector.time, "sleep", lambda *_: pytest.fail("unexpected retry"))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(collector.CollectionBlocked) as exc:
            collector.fetch_json(client, EXPORT_URL, authorization="fixture-auth", tenant="fixture-tenant")
    assert str(exc.value) == "EXPORT_CONFLICT"
    assert calls == ["GET"]
