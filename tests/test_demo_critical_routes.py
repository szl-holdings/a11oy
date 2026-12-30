"""Demo-critical route-table regression guard (2026-06-16).

RECURRING REGRESSION: route REGISTRATIONS for several szl_* surfaces keep getting
dropped from serve.py's assembled route table during mesh/rebrand refactors, while
their handler modules stay in-image but unwired — so the live endpoints 404 even
though the code is fine. This has bitten the demo repeatedly:

  * #460 had to "restore dropped szl_energy_operator route registration",
  * an earlier fix restored the PNT routes,
  * 2026-06-16 had to restore energy/ledger, energy/projection, restraint/info
    (dropped during the fabric/TAWANTIN rebrand + status-envelope refactor).

The handlers were never the problem — the wiring was. A test that only exercises
one surface cannot catch the NEXT surface getting dropped. So this guard boots the
REAL app in-process (Starlette TestClient, no mocks, no network) and asserts that
the FULL set of demo-critical routes is present in the assembled route table. If a
future serve.py edit drops ANY of them, this test FAILS — turning a silent live
404 into a red CI gate before the demo.

Add a path here when a new surface becomes demo-critical.
"""
import warnings

import pytest

warnings.filterwarnings("ignore")

# Starlette TestClient is backed by httpx; skip cleanly if the test deps are absent.
pytest.importorskip("starlette.testclient")

import serve  # noqa: E402


# The demo-critical surfaces. Each entry is a substring that MUST appear in some
# assembled route path. (compute-pool ships as BOTH the hardened prober path
# /api/a11oy/v1/compute-pool-hardened AND the authoritative scrubbed plain path
# /api/a11oy/v1/compute-pool — see szl_backend_hardening.register(); either satisfies
# the substring match.)
DEMO_CRITICAL_ROUTES = [
    "/oro/evidence",                            # existing owner pointers; no standalone ORO runtime
    "/api/a11oy/v1/oro/evidence",               # bounded read-only evidence, no sign on GET
    "/anatomy-v6",                              # read-only A11oy evidence view, not Anatomy v7 replacement
    "/api/a11oy/v1/anatomy/evidence",          # summary-only overlay replay, no mint on GET
    "/api/a11oy/v1/anatomy/self-audit",        # demotion preview, never an overlay write
    "/civilian",                               # independent civilian evidence view
    "/api/a11oy/v1/civilian/health",            # GET-only, model-free runtime contract
    "/api/a11oy/v1/civilian/overview",          # public observations, no effectors
    "/oac",                                    # read-only synthetic lab handoff
    "/oac/",                                   # explicit trailing-slash path
    "/eu-ai-act",                              # cited Article 12 technical map, exact page
    "/api/a11oy/v1/steward/status",           # pinned public evidence, honestly 503 when stale
    "/api/a11oy/v1/steward/proposals",        # current deterministic proposals only; no execution
    "/api/a11oy/v1/energy/operator/status",   # #460 — already restored once
    "/api/a11oy/v1/energy/ledger",            # 2026-06-16 restore
    "/api/a11oy/v1/energy/projection",        # 2026-06-16 restore
    "/api/a11oy/v1/restraint/info",           # 2026-06-16 restore
    "/api/a11oy/v1/compute-pool",             # ships as compute-pool-hardened
    "/api/a11oy/v1/verify/receipt",            # canonical public receipt verifier used by SDA
    "/api/a11oy/v1/pnt/limits",               # earlier PNT restore
    "/api/a11oy/v1/orbital/topology",         # MODELED orbital roadmap (no on-orbit hardware)
    "/api/a11oy/v1/orbital/projection",       # MODELED orbital energy from MEASURED ground coeff
    "/orbital",                               # MODELED orbital demo PAGE (renders topology+projection)
    "/api/a11oy/v1/frontier/manifest",        # honest roll-up of every live capability (composed)
    "/frontier",                              # unified ecosystem showcase PAGE (renders the manifest roll-up)
    "/research/confirmation",                 # frozen failed research evidence handoff
    "/research/confirmation/workbench",       # fixed separate synthetic CPU trial workbench handoff
    "/api/a11oy/v1/agent/code/compose",       # GCAK — gated cell compose (hard gate before exec)
    "/api/a11oy/v1/agent/code/inspect",       # GCAK — read-only persistent-var inspect (no receipt)
    "/api/a11oy/v1/agent/code/status",        # GCAK — kernel + gate status
    "/api/a11oy/v1/agent/code/receipts",      # GCAK — signed per-cell receipt chain
    "/api/a11oy/v1/pinn/thermal",             # MODELED thermal field — console energy view probes it (no 404)
    "/investor",                              # Investor View alias → /console?view=investor (same chrome)
    "/ungoverned",                            # investor-WOW deep-link → /console#wowtoggle (V.wowtoggle)
    "/ungoverned-vs-a11oy",                   # investor-WOW deep-link → /console#wowtoggle
    "/vs",                                    # investor-WOW deep-link → /console#wowtoggle
    "/compare",                               # investor-WOW deep-link → /console#wowtoggle
    "/demo-cosign.pub",                        # GAP 1 — demo-signing-key public key for /verify (Option B)
    "/proof",                                  # in-browser Lean 4 proof replay PAGE (Tao-Blueprint graph + live type-check)
    "/formulas",                               # canonical formal evidence and separate numerical demonstrations
    "/api/a11oy/v1/puriq/formulas",             # numerical-demo list, no formal proof transfer
    "/api/a11oy/v1/puriq/formulas/{fid}",       # separately scoped numerical-demo detail
    "/api/a11oy/v1/puriq/formal-registry",       # validated canonical formal evidence
    "/api/a11oy/v1/puriq/formal-registry/{fid}", # exact canonical formal detail
    "/api/a11oy/v1/attest/",                   # prove-our-whole-stack — 6-factor provenance chain for a decision receipt
    "/attest",                                 # KANCHAY prove-the-stack verifier PAGE
    "/api/a11oy/v1/genome",                    # formula-registry genome — console Genome panel reads it (4 honesty tiers)
    "/api/a11oy/v1/status",                    # Wave-R operational-dashboard back-end (honest per-subsystem/surface health rollup)
    "/api/a11oy/v1/frontier-index/catalog",    # Wave-Q honest ecosystem catalog the status aggregate is built on (drift-proof source)
    "/api/a11oy/v1/models/frontier-adoption",  # Wave-26 pinned model-admission contract
    "/api/a11oy/v1/models/estate",             # Wave-26 fail-closed live HF estate merge
    "/api/a11oy/v1/models/series-a",           # Series A holographic models+kernels bind
    "/estate",                                 # dedicated models+kernels surface
    "/atelier",                                # forty-model walk (declared product surface)
    "/command-centre",                          # consolidated Python product entry point
    "/api/a11oy/v1/command-centre/manifest",     # read-only authority/navigation manifest
    "/api/a11oy/v1/command-centre/study",        # pinned research, not model admission
    "/api/a11oy/v1/atelier/health",              # configuration, not inference readiness proof
    "/api/a11oy/v1/atelier/turn",                # authenticated single-turn provider route
    "/api/a11oy/v1/frontier-now/summary",      # read-only estate proof projection
    "/frontier-now",                           # responsive Frontier Now PAGE
    "/spectral",                               # product edge alias to the real holographic page
    "/controller",                             # product edge alias to the honest doctrine JSON
    "/api/a11oy/v1/khipu/status",              # live CPU-lab pin + READY/FAILED (no sign on GET)
    "/api/a11oy/v1/khipu/chat",                # same-origin Try Khipu proxy (max_tokens<=32)
    "/immune",                                 # first-class IMMUNE product tab
    "/api/a11oy/v1/immune/kernel",             # same-origin Channel A /readyz probe
    "/api/a11oy/v1/immune/field",              # same-origin Channel B Field catalog
    "/lyte",                                   # LYTE lattice BIND package (not a flagship)
    "/api/a11oy/v1/lyte/status",               # honest BIND status — never fabricated LIVE
    "/five-space",                             # five-space operator BIND package (not /console)
    "/api/a11oy/v1/five-space/status",         # honest BIND status — never fabricated LIVE
    "/nexus",                                  # NEXUS analog vanity path (not a flagship, not a landing door)
    "/api/a11oy/v1/nexus/status",              # honest BIND status — never fabricated LIVE
    "/.well-known/source.json",                # product source declaration (UNSIGNED-honest)
    "/api/a11oy/v1/storage/status",            # ADR-0001 state store mode/lease/snapshot ages (no paths)
    "/api/a11oy/v1/qbio/flavin-spin-research",  # bounded MODELED radical-pair research, no action/signing
]


def _assembled_paths():
    """Every path Starlette would route, from the REAL booted app (no mocks)."""
    return {
        p
        for r in serve.app.router.routes
        if (p := getattr(r, "path", None))
    }


def _methods(path):
    return {
        method
        for route in serve.app.router.routes
        if getattr(route, "path", None) == path
        for method in getattr(route, "methods", set())
    }


def test_assembled_route_table_is_nonempty():
    """Sanity: the app booted and assembled a non-trivial route table."""
    paths = _assembled_paths()
    assert len(paths) > 50, f"route table suspiciously small ({len(paths)} paths) — app boot likely broke"


@pytest.mark.parametrize("expected", DEMO_CRITICAL_ROUTES)
def test_demo_critical_route_registered(expected):
    """Each demo-critical route MUST be wired into the assembled route table.

    A drop here is the recurring regression: the handler module is still in-image
    but its Route registration vanished from serve.py, so the live endpoint 404s.
    """
    paths = _assembled_paths()
    assert any(expected in p for p in paths), (
        f"DEMO-CRITICAL ROUTE DROPPED: no assembled route matches {expected!r}. "
        f"Its handler module is almost certainly still in-image but its registration "
        f"was dropped from serve.py during a refactor — re-wire it (additive, "
        f"try/except-guarded) the same way the sibling szl_* surfaces are registered."
    )


def test_no_demo_critical_route_dropped_as_a_set():
    """Belt-and-suspenders: assert the WHOLE set at once with a readable diff."""
    paths = _assembled_paths()
    missing = [
        expected
        for expected in DEMO_CRITICAL_ROUTES
        if not any(expected in p for p in paths)
    ]
    assert not missing, f"demo-critical routes missing from the assembled table: {missing}"


def test_confirmation_handoffs_are_owned_before_the_spa_catchall():
    routes = list(serve.app.router.routes)
    catchall = next(i for i, route in enumerate(routes) if getattr(route, 'path', None) == '/{full_path:path}')
    for path, destination in (
        ('/research/confirmation', 'https://a11oy.net/experiments/confirmation/'),
        ('/research/confirmation/workbench', 'https://szlholdings-szl-foundation-confirmation.hf.space'),
    ):
        owned = [(i, route) for i, route in enumerate(routes) if getattr(route, 'path', None) == path]
        assert len(owned) == 1
        index, route = owned[0]
        assert index < catchall
        assert route.endpoint.__module__ == 'a11oy_frontier_page'
        assert 'GET' in route.methods and 'POST' not in route.methods
        from starlette.testclient import TestClient
        response = TestClient(serve.app, follow_redirects=False).get(path + '?url=https://example.invalid')
        assert response.status_code == 307
        assert response.headers['location'] == destination
        assert not response.headers.get('set-cookie')


@pytest.mark.parametrize(
    "path",
    (
        "/verify",
        "/a11oy/verify",
        "/verify-receipt",
        "/holographic",
        "/a11oy/holographic",
        "/",
        "/console",
        "/trust",
        "/assurance",
        "/robots.txt",
        "/healthz",
        "/readyz",
        "/api/health",
        "/api/a11oy/healthz",
        "/api/a11oy/v1/health",
    ),
)
def test_investor_facing_pages_support_get_and_head(path):
    """Public demo links must work in browsers and HEAD-based link monitors."""
    assert {"GET", "HEAD"}.issubset(_methods(path))


def test_agent_page_has_one_owner_and_never_falls_back_to_spa(monkeypatch):
    """Exercise Starlette's first matching route, not just route-table presence."""
    from starlette.testclient import TestClient

    owners = [route for route in serve.app.router.routes
              if getattr(route, "path", None) == "/agent"]
    assert len(owners) == 1
    assert owners[0].endpoint is serve._ptg_agent
    assert {"GET", "HEAD"}.issubset(owners[0].methods)

    client = TestClient(serve.app, follow_redirects=False)
    page = client.get("/agent")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert 'id="voter-responses"' in page.text
    assert 'fetch("/api/a11oy/v4/agent/voters"' in page.text
    assert "/v4/agent/ask" not in page.text and "<textarea" not in page.text
    catalog = client.get("/api/a11oy/v4/agent/voters")
    assert catalog.status_code == 200
    assert catalog.headers["cache-control"] == "no-store"
    entries = {v["voter_id"]: v for v in catalog.json()["voters"]}
    assert entries["khipu-gguf"]["state"] == "RETIRED"
    for voter_id in ("kimi-k3.1-pro", "nemotron-3.5-super"):
        assert entries[voter_id]["status"] == "BLOCKED"
        assert entries[voter_id]["hard_budget_admission"] == "UNAVAILABLE"
    assert page.headers["cache-control"] == "no-store"
    head = client.head("/agent")
    assert head.status_code == 200
    assert head.content == b""

    monkeypatch.setattr(serve, "_V4_AGENT_ERR", "synthetic registration failure")
    unavailable = client.get("/agent")
    assert unavailable.status_code == 503
    assert unavailable.json()["status"] == "UNAVAILABLE"
    assert unavailable.headers["cache-control"] == "no-store"
    assert client.head("/agent").status_code == 503


def test_agent_api_wrong_methods_and_unknown_paths_never_reach_node(monkeypatch):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    async def forbidden_proxy(*_args, **_kwargs):
        raise AssertionError("v4 agent namespace reached Node proxy")

    monkeypatch.setattr(serve, "proxy_to_backend", forbidden_proxy)
    client = TestClient(serve.app, follow_redirects=False)
    for method in ("GET", "HEAD", "PUT", "PATCH", "DELETE"):
        response = client.request(method, "/api/a11oy/v4/agent/ask")
        assert response.status_code == 405, method
        assert response.headers["allow"] == "POST"
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        response = client.request(method, "/api/a11oy/v4/agent/voters")
        assert response.status_code == 405, method
        assert response.headers["allow"] == "GET, HEAD"
    # The app's CORS middleware owns preflight; it must still not invoke Node.
    assert client.options("/api/a11oy/v4/agent/ask").status_code == 200
    assert client.options("/api/a11oy/v4/agent/voters").status_code == 200
    unknown = client.get("/api/a11oy/v4/agent/not-a-route")
    assert unknown.status_code == 404

    # Simulate optional v4 registration failing: the catch-all is then first.
    # Correct methods must report an unavailable local service, not a false 405.
    missing = FastAPI()
    missing.add_api_route(
        "/api/a11oy/{path:path}", serve.api_proxy,
        methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
    )
    missing_client = TestClient(missing, follow_redirects=False)
    for method, path in (("POST", "/api/a11oy/v4/agent/ask"),
                         ("GET", "/api/a11oy/v4/agent/voters"),
                         ("HEAD", "/api/a11oy/v4/agent/voters")):
        response = missing_client.request(method, path)
        assert response.status_code == 503, (method, path)
        assert response.headers["cache-control"] == "no-store"


def test_frontier_now_routes_are_owned_and_precede_production_catchalls():
    """The assembled app must route the cockpit to its owning module, not a fallback."""
    intended = (
        "/frontier-now",
        "/frontier-now/",
        "/now",
        "/now/",
        "/frontier-now/app.js",
        "/frontier-now/app.js/",
        "/frontier-now/styles.css",
        "/frontier-now/styles.css/",
        "/api/a11oy/v1/frontier-now/summary",
        "/api/a11oy/v1/frontier-now/summary/",
        "/api/a11oy/v1/frontier-now/inventory",
        "/api/a11oy/v1/frontier-now/inventory/",
    )
    routes = list(serve.app.router.routes)
    spa_index = next(
        index
        for index, route in enumerate(routes)
        if getattr(route, "path", None) == "/{full_path:path}"
    )
    api_proxy_index = next(
        index
        for index, route in enumerate(routes)
        if getattr(route, "path", None) == "/api/a11oy/{path:path}"
    )

    for path in intended:
        owned = [
            (index, route)
            for index, route in enumerate(routes)
            if getattr(route, "path", None) == path
        ]
        assert len(owned) == 1, f"expected one owning route for {path}, got {len(owned)}"
        index, route = owned[0]
        assert getattr(route.endpoint, "__module__", None) == (
            "routers.frontier_now_control_plane"
        )
        assert {"GET", "HEAD"}.issubset(getattr(route, "methods", set()))
        assert index < spa_index
        if path.startswith("/api/a11oy/"):
            assert index < api_proxy_index


def test_public_steward_routes_are_read_only_json_before_catchalls():
    """Missing evidence may be unavailable; missing registration is a regression."""
    from starlette.testclient import TestClient

    client = TestClient(serve.app, follow_redirects=False)
    for leaf in ("status", "proposals"):
        path = "/api/a11oy/v1/steward/" + leaf
        response = client.get(path)
        assert response.status_code in (200, 503)
        value = response.json()
        assert value["schema_version"] == "szl.a11oy.steward.surface/v1"
        assert value["production_ready"] is False
        assert value["model_invoked"] is False
        assert value["storage_writes"] == 0
        assert client.post(path, json={}).status_code == 405
    unknown = client.get("/api/a11oy/v1/steward/unknown")
    assert unknown.status_code == 404
    assert unknown.json()["state"] == "NOT_FOUND"


def test_product_origin_aliases_serve_canonical_targets(tmp_path, monkeypatch):
    """Source fallbacks must resolve before the SPA and retain honest targets."""
    from starlette.testclient import TestClient

    paths = [getattr(route, "path", None) for route in serve.app.router.routes]
    spa_index = paths.index("/{full_path:path}")
    assert paths.index("/spectral") < spa_index
    assert paths.index("/controller") < spa_index

    client = TestClient(serve.app)
    spectral = client.get("/spectral")
    canonical_page = client.get("/static/3d/holographic.html")
    assert spectral.status_code == canonical_page.status_code == 200
    assert "text/html" in spectral.headers["content-type"]
    # The HTML middleware adds route-specific tails; the underlying asset is
    # the same document and must not turn into the SPA shell.
    assert spectral.content.startswith(canonical_page.content[:8192])
    assert b'data-szl-brain-frontier-v7="script"' in spectral.content
    assert "x-szl-route-state" not in spectral.headers
    assert client.head("/spectral").status_code == 200

    controller = client.get("/controller")
    honest = client.get("/api/a11oy/v1/honest")
    assert controller.status_code == honest.status_code == 200
    assert controller.json() == honest.json()
    assert controller.json()["organ"] == "a11oy"
    assert controller.json()["locked_formula_count"] == 8
    assert client.head("/controller").status_code == 200

    monkeypatch.setattr(serve, "_szl_doc", lambda _rel: tmp_path / "missing.html")
    missing = client.get("/spectral")
    assert missing.status_code == 503
    assert missing.json()["status"] == "UNAVAILABLE"
    assert missing.headers["cache-control"] == "no-store"


def test_investor_alias_is_307_onto_console_view_not_404():
    """GET /investor must 307 onto the same chrome, not a stub or SPA soft-200."""
    from starlette.testclient import TestClient

    client = TestClient(serve.app, follow_redirects=False)
    response = client.get("/investor")
    assert response.status_code == 307, (
        f"/investor must 307 onto /console?view=investor, got {response.status_code}"
    )
    location = response.headers.get("location") or ""
    assert location.endswith("/console?view=investor") or location == "/console?view=investor"


def test_command_centre_survives_real_product_middleware():
    """Owned body and script must survive the real app, not merely a tiny router."""
    from starlette.testclient import TestClient

    client = TestClient(serve.app)
    response = client.get("/command-centre")
    assert response.status_code == 200
    assert 'id="turn-form"' in response.text
    assert 'id="study-models"' in response.text
    assert '</html>' in response.text
    from routers.command_centre import page_bytes
    assert response.content == page_bytes()
    script = client.get("/command-centre/app.js")
    assert script.status_code == 200
    assert 'reasoning_effort' in script.text
    assert 'No automatic retry' in script.text
    import hashlib
    from routers.command_centre import presentation_sources
    digest = presentation_sources()['routers/command_centre_web/app.js']
    bound = client.get('/command-centre/assets/' + digest + '/app.js')
    assert bound.status_code == 200
    assert bound.content == script.content
    assert hashlib.sha256(bound.content).hexdigest() == digest
    assert bound.headers['cache-control'] == 'public, max-age=31536000, immutable, no-transform'
    missing = client.get('/command-centre/assets/' + '0' * 64 + '/app.js')
    assert missing.status_code == 404
    assert missing.json()['code'] == 'ASSET_DIGEST_MISMATCH'


def test_command_centre_and_turn_keep_owning_handlers_before_catchalls():
    routes = list(serve.app.router.routes)
    catchall = next(i for i, route in enumerate(routes) if getattr(route, 'path', None) == '/{full_path:path}')
    for path, owner in (('/command-centre', 'routers.command_centre'),
                        ('/command-centre/assets/{digest}/{filename:path}', 'routers.command_centre'),
                        ('/api/a11oy/v1/command-centre/study', 'routers.command_centre'),
                        ('/api/a11oy/v1/atelier/turn', 'routers.atelier_grok')):
        index, route = next((i, r) for i, r in enumerate(routes) if getattr(r, 'path', None) == path)
        assert index < catchall
        assert route.endpoint.__module__ == owner


def test_puriq_formula_routes_have_exact_owners_before_catchalls_and_return_owned_content():
    """Exercise the real app's first matching routes and middleware for both namespaces."""
    from starlette.routing import Match
    from starlette.testclient import TestClient

    routes = list(serve.app.router.routes)
    spa_index = next(i for i, route in enumerate(routes)
                     if getattr(route, "path", None) == "/{full_path:path}")
    api_proxy_index = next(i for i, route in enumerate(routes)
                           if getattr(route, "path", None) == "/api/a11oy/{path:path}")
    intended = (
        ("/formulas", "/formulas", "text/html"),
        ("/api/a11oy/v1/puriq/formulas", "/api/a11oy/v1/puriq/formulas", "application/json"),
        ("/api/a11oy/v1/puriq/formulas/{fid}", "/api/a11oy/v1/puriq/formulas/F1", "application/json"),
        ("/api/a11oy/v1/puriq/formal-registry", "/api/a11oy/v1/puriq/formal-registry", "application/json"),
        ("/api/a11oy/v1/puriq/formal-registry/{fid}", "/api/a11oy/v1/puriq/formal-registry/F1", "application/json"),
    )
    client = TestClient(serve.app, follow_redirects=False)
    responses = {}
    for declared, requested, content_type in intended:
        owners = [(i, route) for i, route in enumerate(routes)
                  if getattr(route, "path", None) == declared]
        assert len(owners) == 1, f"expected one owning formula route for {declared}"
        index, owner = owners[0]
        assert owner.endpoint.__module__ == "szl_puriq_formulas"
        assert "GET" in owner.methods and "POST" not in owner.methods
        assert index < spa_index
        if requested.startswith("/api/"):
            assert index < api_proxy_index
        scope = {"type": "http", "path": requested, "root_path": "", "method": "GET"}
        first = next(route for route in routes if route.matches(scope)[0] == Match.FULL)
        assert first is owner, f"an earlier route shadows {requested}"

        response = client.get(requested)
        assert response.status_code == 200, (requested, response.status_code)
        assert response.headers["content-type"].startswith(content_type)
        responses[requested] = response

    numerical = responses["/api/a11oy/v1/puriq/formulas"].json()
    formal = responses["/api/a11oy/v1/puriq/formal-registry"].json()
    numerical_f1 = responses["/api/a11oy/v1/puriq/formulas/F1"].json()
    formal_f1 = responses["/api/a11oy/v1/puriq/formal-registry/F1"].json()
    assert formal["state"] == "AVAILABLE"
    assert numerical["formal_registry"]["registry_digest"] == formal["registry_digest"]
    assert numerical_f1 == numerical["numeric_demos"]["F1"]
    assert formal_f1 == formal["formulas"]["F1"]
    assert numerical_f1["record_id"] != formal_f1["record_id"]
    assert 'data-registry-digest="' + formal["registry_digest"] + '"' in responses["/formulas"].text


def test_oro_evidence_routes_are_owned_before_both_catchalls():
    routes = list(serve.app.router.routes)
    fallbacks = [
        index for index, route in enumerate(routes)
        if getattr(route, "path", None) in (
            "/api/a11oy/{path:path}", "/{full_path:path}"
        )
    ]
    assert fallbacks, "canonical application fallback routes not found"
    for path in ("/oro/evidence", "/api/a11oy/v1/oro/evidence"):
        readers = [
            (index, route) for index, route in enumerate(routes)
            if getattr(route, "path", None) == path
            and getattr(route, "methods", set()) == {"GET", "HEAD"}
        ]
        assert len(readers) == 1
        index, route = readers[0]
        assert route.endpoint.__module__ == "oro.evidence_api"
        assert index < min(fallbacks)

def test_amaru_codex_mounted_paths_do_not_duplicate_api_prefix():
    """Source-owned Amaru child routes must resolve at their advertised URLs."""
    import runpy
    from pathlib import Path
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    source = Path(__file__).resolve().parents[1] / "organs" / "amaru" / "szl_papers_codex.py"
    register = runpy.run_path(str(source))["register"]
    root, child = FastAPI(), FastAPI()
    root.mount("/api/amaru", child)
    register(root, ns="amaru", api_app=child)
    with TestClient(root) as client:
        for path in ("/papers", "/api/amaru/v1/papers", "/api/amaru/v1/codex-kernel",
                     "/api/amaru/v1/papers/healthz"):
            assert client.get(path).status_code == 200
        for path in ("/api/amaru/api/amaru/v1/papers",
                     "/api/amaru/api/amaru/v1/codex-kernel",
                     "/api/amaru/api/amaru/v1/papers/healthz"):
            assert client.get(path).status_code == 404

    unmounted = FastAPI()
    register(unmounted, ns="amaru")
    with TestClient(unmounted) as client:
        assert client.get("/api/amaru/v1/papers").status_code == 200
        assert client.get("/api/amaru/v1/codex-kernel").status_code == 200


@pytest.mark.parametrize("suffix", ["", "/"])
def test_x402_pricing_serves_packaged_manifest_without_redirect(suffix):
    from pathlib import Path

    from starlette.testclient import TestClient

    manifest = Path(__file__).resolve().parents[1] / ".well-known" / "x402-pricing.json"
    expected = manifest.read_bytes()
    client = TestClient(serve.app, follow_redirects=False)
    path = "/api/x402/pricing" + suffix
    response = client.get(path, params={"currency": "ignored"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.content == expected
    head = client.head(path)
    assert head.status_code == 200
    assert head.content == b""
    assert int(head.headers["content-length"]) == len(expected)


def test_x402_pricing_is_read_only_and_never_substitutes_the_price_card(tmp_path):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    from routers.pricing_preview import create_pricing_router

    app = FastAPI()
    app.include_router(create_pricing_router(manifest_path=tmp_path / "absent.json"))
    with TestClient(app, follow_redirects=False) as client:
        assert client.get("/api/a11oy/v1/pricing").status_code == 200
        for path in ("/api/x402/pricing", "/api/x402/pricing/"):
            response = client.get(path)
            assert response.status_code == 503
            assert response.json() == {"state": "UNAVAILABLE"}
            assert response.headers["cache-control"] == "no-store"
            assert client.post(path).status_code == 405
        assert client.get("/api/x402/pricing/private").status_code == 404
