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
