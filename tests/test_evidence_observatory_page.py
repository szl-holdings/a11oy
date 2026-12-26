from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web" / "evidence-observatory.html"


def test_observatory_page_is_bound_to_real_evidence_api() -> None:
    html = PAGE.read_text(encoding="utf-8")
    assert "Evidence Observatory" in html
    assert "/api/a11oy/v1/evidence/graph" in html
    assert "https://a11oy.net/record.json" in html
    assert "Inspect a decision" in html
    assert 'href="/verify"' in html
    assert "Optional 3D view" in html
    assert "2D graph" in html
    assert "empty listing is UNAVAILABLE, not zero" in html
    assert "a11oy.com" not in html.replace("a-11-oy.com", "").replace("a11oy.net", "")
    assert "viewport" in html


def test_observatory_route_is_registered_before_spa_fallback() -> None:
    serve = (ROOT / "serve.py").read_text(encoding="utf-8")
    assert 'app.add_api_route("/observatory"' in serve
    assert "evidence-observatory.html" in serve
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "web/evidence-observatory.html" in docker
    lock = (ROOT / ".github" / "copy-sync-lockstep.json").read_text(encoding="utf-8")
    assert "web/evidence-observatory.html" in lock


def test_landing_primary_action_opens_observatory() -> None:
    landing = (ROOT / "a11oy_landing.html").read_text(encoding="utf-8")
    assert 'href="/observatory"' in landing
    assert "Inspect a decision" in landing
    assert landing.count('class="hero-artifact"') >= 1
