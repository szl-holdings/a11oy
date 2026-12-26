"""Console assets must be reachable on paths the product-domain bot challenge skips.

On a-11-oy.com, Cloudflare Super Bot Fight Mode static-resource protection
answers /vendor/* and /static/shared/* with 403 + an HTML challenge body for
clients it scores as automated (cf-mitigated: challenge), which made Edge log
"MIME type ('text/html')" refusals for the /console libraries and command bar.
/assets/* is not challenged, so /console loads the same bytes from
/assets/vendor/* and /assets/static/shared/*.
"""
from pathlib import Path

from fastapi.testclient import TestClient

import serve

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = (ROOT / "pages" / "console.html").read_text(encoding="utf-8")
HOLO = (ROOT / "web" / "holo.html").read_text(encoding="utf-8")
client = TestClient(serve.app)

VENDOR = [
    "three.min.js", "chart.umd.min.js", "3d-force-graph.min.js", "echarts.min.js",
    "echarts-gl.min.js", "globe.gl.min.js", "cytoscape.min.js", "d3.min.js",
    "dagre.min.js", "cytoscape-dagre.js", "d3-sankey.min.js", "ngraph.graph.min.js",
    "ngraph.path.min.js", "ngraph.forcelayout.min.js", "panzoom.min.js",
    "ngraph.events.umd.js", "vivagraph.min.js", "katex.min.js", "katex.min.css",
]
SHARED = [
    "szl_label_engine.js", "szl_receipt_cosign.js", "szl_codename_sanitizer.js",
    "szl_command_bar.js", "szl_command_bar.css",
]


def test_console_loads_libraries_from_assets_aliases():
    for name in VENDOR:
        assert f"/assets/vendor/{name}" in CONSOLE, name
        assert f'"/vendor/{name}"' not in CONSOLE, name
    for name in SHARED:
        assert f"/assets/static/shared/{name}" in CONSOLE, name
        assert f'"/static/shared/{name}"' not in CONSOLE, name
    assert "'/assets/vendor/fonts/SpaceGrotesk.woff2'" in CONSOLE
    assert "'/assets/vendor/fonts/JetBrainsMono.woff2'" in CONSOLE
    assert ".globeImageUrl('/vendor/" not in CONSOLE


def test_vendor_aliases_serve_identical_bytes_and_types():
    for name in VENDOR + ["earth-night.jpg"]:
        alias = client.get(f"/assets/vendor/{name}")
        original = client.get(f"/vendor/{name}")
        assert alias.status_code == 200, name
        assert original.status_code == 200, name
        assert alias.content == original.content, name
        assert alias.headers["content-type"] == original.headers["content-type"], name
        assert "html" not in alias.headers["content-type"]
        assert alias.headers.get("x-content-type-options") == "nosniff"


def test_vendor_font_aliases_serve_identical_bytes():
    for name in ["SpaceGrotesk.woff2", "JetBrainsMono.woff2", "KaTeX_Main-Regular.woff2"]:
        alias = client.get(f"/assets/vendor/fonts/{name}")
        original = client.get(f"/vendor/fonts/{name}")
        assert alias.status_code == 200, name
        assert alias.content == original.content, name
        assert alias.headers["content-type"].startswith("font/")


def test_shared_aliases_serve_identical_bytes_and_types():
    for name in SHARED + ["szl_holo3d.js"]:
        alias = client.get(f"/assets/static/shared/{name}")
        original = client.get(f"/static/shared/{name}")
        assert alias.status_code == 200, name
        assert alias.content == original.content, name
        assert alias.headers["content-type"] == original.headers["content-type"], name
        assert "html" not in alias.headers["content-type"]


def test_aliases_reject_unlisted_files_with_json_404():
    for path in ["/assets/vendor/not-allowlisted.js", "/assets/static/shared/not-allowlisted.js",
                 "/assets/vendor/fonts/not-a-font.woff2"]:
        r = client.get(path)
        assert r.status_code == 404, path
        assert r.headers["content-type"].startswith("application/json"), path


def test_existing_assets_mount_still_serves():
    assert client.get("/assets/szl-holo-v2.js").status_code == 200


def test_holo_uses_assets_alias_for_shared_kit():
    assert 'src="/assets/static/shared/szl_holo3d.js"' in HOLO
    assert 'src="/static/shared/' not in HOLO
