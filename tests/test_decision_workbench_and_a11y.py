"""Decision Evidence Workbench route/page contract, Brain keyboard access, observatory pan/zoom."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKBENCH = ROOT / "pages" / "decision-workbench.html"
BRAIN = ROOT / "pages" / "brain-dual.html"
OBS = ROOT / "web" / "evidence-observatory.html"


def test_workbench_routes_registered_and_packaged() -> None:
    serve = (ROOT / "serve.py").read_text(encoding="utf-8")
    assert 'app.add_api_route("/workbench", _decision_workbench' in serve
    assert 'app.add_api_route("/decision-workbench", _decision_workbench' in serve
    assert "decision workbench page is not installed" in serve
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY pages/ ./pages/" in docker


def test_workbench_reads_only_live_endpoints_and_labels_absence() -> None:
    html = WORKBENCH.read_text(encoding="utf-8")
    for ep in ("/api/a11oy/v1/evidence/graph", "/api/a11oy/v1/policy/decisions/feed", "/api/a11oy/v1/ledger"):
        assert ep in html
    fetches = re.findall(r"readJson\('([^']+)', signal\)", html)
    assert sorted(fetches) == sorted(["/api/a11oy/v1/evidence/graph", "/api/a11oy/v1/policy/decisions/feed", "/api/a11oy/v1/ledger"])
    assert "UNAVAILABLE" in html and "IDLE" in html
    assert "refreshController.abort()" in html and "generation !== refreshGeneration" in html
    assert "READ_TIMEOUT_MS" in html and "Promise.race" in html
    assert "innerHTML" not in html
    assert not re.search(r"\son[a-z]+\s*=", html)
    assert "sample" in html.lower()
    for needle in ('href="#main"', "<caption>", 'scope="col"', ":focus-visible", "<main id=\"main\""):
        assert needle in html, needle
    assert html.count("<table>") == 3


def test_brain_nodes_are_keyboard_operable_and_placeholder_is_skipped() -> None:
    html = BRAIN.read_text(encoding="utf-8")
    for node in ("input", "spt", "dorsal", "ventral_mid", "ventral_out"):
        m = re.search(r'<g class="node" data-node="%s"([^>]*)>' % node, html)
        assert m, node
        attrs = m.group(1)
        assert 'tabindex="0"' in attrs and 'role="button"' in attrs and "aria-label=" in attrs and 'aria-pressed="false"' in attrs
    placeholder = re.search(r'<g class="node" data-node="ventral"([^>]*)>', html)
    assert placeholder and "tabindex" not in placeholder.group(1)
    assert ".node:focus-visible .nbox" in html
    assert 'aria-live="polite"' in html
    assert "ev.key === \"Enter\"" in html and "ArrowRight" in html


def test_observatory_has_pan_zoom_and_provenance_label() -> None:
    html = OBS.read_text(encoding="utf-8")
    for needle in ('id="zoom-in"', 'id="zoom-out"', 'id="zoom-reset"', 'id="provenance-label"',
                   'id="stage2d" tabindex="0" role="group"', "ArrowLeft", "pointerdown", "ev.ctrlKey"):
        assert needle in html, needle
    assert "signatures are not verified here" in html
