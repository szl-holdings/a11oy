# SPDX-License-Identifier: Apache-2.0
"""OP-24 / ADR-0020: organ vsp_otel must not default a missing OTLP endpoint
to http://localhost:4317.

Loads organs/amaru and organs/sentra middleware by file path (the two organ
copies are separate files) and checks:

* with OTEL_EXPORTER_OTLP_ENDPOINT unset, the module endpoint is None and
  _Tracer reports in-process-only:not-configured without importing or building
  the OTLP exporter (whose own SDK default is localhost:4317);
* an explicitly configured endpoint is still passed to the exporter;
* the source no longer contains the localhost:4317 default expression;
* the flagship vsp_otel keeps its honest unset behaviour.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ORGAN_MIDDLEWARE = {
    "amaru": ROOT / "organs" / "amaru" / "vsp_otel" / "middleware.py",
    "sentra": ROOT / "organs" / "sentra" / "vsp_otel" / "middleware.py",
}


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=sorted(ORGAN_MIDDLEWARE))
def organ(request, monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    name = request.param
    return name, _load(f"organ_{name}_vsp_otel_middleware", ORGAN_MIDDLEWARE[name])


@pytest.fixture
def fake_otel_sdk(monkeypatch):
    """Install stub opentelemetry modules that record exporter construction."""
    built: list[dict] = []

    class _Exporter:
        def __init__(self, endpoint=None, insecure=None):
            built.append({"endpoint": endpoint})

    class _Provider:
        def __init__(self, resource=None):
            pass

        def add_span_processor(self, processor):
            pass

    trace = types.ModuleType("opentelemetry.trace")
    trace.set_tracer_provider = lambda provider: None
    trace.get_tracer = lambda name: object()
    otel = types.ModuleType("opentelemetry")
    otel.trace = trace
    resources = types.ModuleType("opentelemetry.sdk.resources")
    resources.Resource = types.SimpleNamespace(create=lambda attrs: attrs)
    sdk_trace = types.ModuleType("opentelemetry.sdk.trace")
    sdk_trace.TracerProvider = _Provider
    export = types.ModuleType("opentelemetry.sdk.trace.export")
    export.BatchSpanProcessor = lambda exporter: exporter
    grpc = types.ModuleType("opentelemetry.exporter.otlp.proto.grpc.trace_exporter")
    grpc.OTLPSpanExporter = _Exporter
    for mod_name, mod in {
        "opentelemetry": otel,
        "opentelemetry.trace": trace,
        "opentelemetry.sdk": types.ModuleType("opentelemetry.sdk"),
        "opentelemetry.sdk.resources": resources,
        "opentelemetry.sdk.trace": sdk_trace,
        "opentelemetry.sdk.trace.export": export,
        "opentelemetry.exporter": types.ModuleType("opentelemetry.exporter"),
        "opentelemetry.exporter.otlp": types.ModuleType("opentelemetry.exporter.otlp"),
        "opentelemetry.exporter.otlp.proto": types.ModuleType("opentelemetry.exporter.otlp.proto"),
        "opentelemetry.exporter.otlp.proto.grpc": types.ModuleType("opentelemetry.exporter.otlp.proto.grpc"),
        "opentelemetry.exporter.otlp.proto.grpc.trace_exporter": grpc,
    }.items():
        monkeypatch.setitem(sys.modules, mod_name, mod)
    return built


def test_unset_endpoint_has_no_localhost_default(organ):
    _, mod = organ
    assert mod._ENDPOINT is None


def test_unset_endpoint_stays_in_process_only_without_exporter(organ, fake_otel_sdk):
    name, mod = organ
    tracer = mod._Tracer(name)
    assert tracer.endpoint is None
    assert tracer.exporter == "in-process-only:not-configured"
    assert tracer._tracer is None
    assert fake_otel_sdk == [], "no OTLP exporter may be built when the endpoint is unset"


def test_blank_endpoint_counts_as_unset(organ, fake_otel_sdk):
    name, mod = organ
    tracer = mod._Tracer(name, "   ")
    assert tracer.exporter == "in-process-only:not-configured"
    assert fake_otel_sdk == []


def test_configured_endpoint_is_still_exported(organ, fake_otel_sdk):
    name, mod = organ
    tracer = mod._Tracer(name, "http://collector.internal:4317")
    assert fake_otel_sdk == [{"endpoint": "http://collector.internal:4317"}]
    assert tracer.exporter == "otlp-grpc:http://collector.internal:4317"


def test_source_has_no_localhost_default_expression(organ):
    name, _ = organ
    source = ORGAN_MIDDLEWARE[name].read_text(encoding="utf-8")
    assert '"http://localhost:4317")' not in source
    assert "default localhost:4317" not in source


def test_flagship_vsp_otel_still_unset_when_env_missing(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    flagship = _load("flagship_vsp_otel_middleware", ROOT / "vsp_otel" / "middleware.py")
    assert flagship._ENDPOINT is None
