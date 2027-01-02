"""Static source contracts for the production console dashboard."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_console_loads_dashboard_before_the_view_router():
    document = (ROOT / "console/index.html").read_text(encoding="utf-8")
    script = '<script src="/assets/release-reconciliation.js"></script>'
    assert script in document
    assert document.index(script) < document.index("const VIEWS=")
    assert "'release-reconciliation':{title:'Release Reconciliation'" in document
    assert "label:'RELEASES'" in document


def test_dashboard_uses_real_endpoint_and_accessible_fallback():
    script = (ROOT / "console/assets/release-reconciliation.js").read_text(encoding="utf-8")
    assert "GET /api/a11oy/v1/release/reconciliation" in script
    assert "EXPECTED revision" in script
    assert "OBSERVED revision" in script
    assert "Accessible evidence table" in script
    assert "Evidence drill-down" in script
    assert "verified_only" in script
    assert "graph.verified_only !== true" in script
    assert "unresolvedFooter" in script
    assert "if (!response.ok)" in script
    assert "renderUnavailable('HTTP ' + response.status, reason)" in script
    for stage in ("BUILD", "PUBLISH", "DEPLOY", "VERIFY"):
        assert stage in script
    for state in ("DEGRADED", "STALE", "UNKNOWN", "DENIED", "PRODUCTION_READY"):
        assert state in script
    for label in ("Accessibility:", "Provenance:", "WCAG", "Attestation:", "SBOM"):
        assert label in script
    # No synthetic production service or vendored release rows are embedded.
    assert "service-a" not in script
    assert "Spring Data Grid Refresh" not in script
    assert "SZLHOLDINGS/" not in script


def test_runtime_module_and_static_script_are_in_the_image():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "szl_release_reconciliation.py" in dockerfile
    assert "COPY console/ static/aup.html ./static/" in dockerfile
    router = (ROOT / "routers/build_receipt.py").read_text(encoding="utf-8")
    assert '"/api/a11oy/v1/release/reconciliation"' in router
    assert '"/api/build/reconciliation"' in router
