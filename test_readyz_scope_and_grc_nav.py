"""Regression: root /readyz labels its scope, and the GRC nav item is a link."""
import os
import tempfile

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

import szl_be_hardening
import a11oy_grc


def _client():
    app = FastAPI()
    tmp = tempfile.mkdtemp(prefix="nb5-khipu-")
    szl_be_hardening.harden(app, organ="a11oy", khipu_path=os.path.join(tmp, "khipu.sqlite3"))
    return TestClient(app)


def test_readyz_declares_khipu_scope_and_product_pointer():
    response = _client().get("/readyz")
    assert response.status_code in (200, 503)
    body = response.json()
    assert body["scope"] == "KHIPU_CHAIN_AND_STORAGE"
    assert body["operational_readiness_endpoint"] == "/api/a11oy/healthz"
    assert body["capability_readiness_asserted"] is False
    assert body["status"] in ("ready", "degraded")
    # The label must not claim product readiness.
    assert body.get("operational_readiness") is None
    assert "product" not in str(body["status"]).lower()


def test_namespaced_readyz_carries_the_same_scope():
    body = _client().get("/api/a11oy/v1/readyz").json()
    assert body["scope"] == "KHIPU_CHAIN_AND_STORAGE"
    assert body["operational_readiness_endpoint"] == "/api/a11oy/healthz"
    assert body["capability_readiness_asserted"] is False


def test_grc_nav_is_a_keyboard_reachable_link():
    a11oy_grc._selftest()


def test_injected_grc_nav_is_an_anchor_not_an_onclick_div():
    app = FastAPI()
    a11oy_grc.register(app, ns="a11oy")

    @app.get("/console", response_class=HTMLResponse)
    def _console():
        return (
            "<html><body><div class=\"nav-group\">Operate</div>"
            "<div class=\"nav-item\" data-view=\"govern\" onclick=\"go('govern')\">"
            "<span class=\"ico\">x</span>Readiness &amp; Compliance</div>"
            "</body></html>"
        )

    html = TestClient(app).get("/console").text
    assert html.count('data-view-grc="grc"') == 1
    assert '<div class="nav-item" data-view-grc="grc"><a href="/grc"' in html
    assert "onclick=\"location.href='/grc'\"" not in html
    assert "Compliance / GRC</a>" in html
