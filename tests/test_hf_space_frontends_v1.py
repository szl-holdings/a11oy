from __future__ import annotations

import importlib.util
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "audit_hf_space_frontends_v1.py"
SPEC = importlib.util.spec_from_file_location("hf_space_frontends_v1", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _space(**overrides):
    record = {
        "id": "SZLHOLDINGS/example-space",
        "sha": "a" * 40,
        "sdk": "docker",
        "cardData": {
            "short_description": "Governed example",
        },
        "runtime": {
            "stage": "RUNNING",
            "sha": "a" * 40,
        },
    }
    record.update(overrides)
    return record


def _page(**overrides):
    result = {
        "http_status": 200,
        "load_error": None,
        "console_errors": [],
        "page_errors": [],
        "metrics": {
            "viewport_meta": "width=device-width, initial-scale=1",
            "inner_width": 390,
            "scroll_width": 390,
            "horizontal_overflow": False,
            "primary_targets": 1,
            "undersized_primary_targets": [],
        },
    }
    result.update(overrides)
    return result


def test_space_url_prefers_observed_host() -> None:
    record = _space(subdomain="szlholdings-custom", host="szlholdings-custom.hf.space")
    assert MODULE.space_url(record) == "https://szlholdings-custom.hf.space/"


def test_space_url_fallback_is_deterministic() -> None:
    record = _space(id="SZLHOLDINGS/Example_Space.v1")
    assert MODULE.space_url(record) == "https://szlholdings-example-space-v1.hf.space/"


def test_static_space_origin_uses_advertised_host_family() -> None:
    for slug in ("khipu-hologram", "szl-bench-suite", "szl-brand-campaign", "szl-safe-stack"):
        record = _space(id=f"SZLHOLDINGS/{slug}", sdk="static", subdomain=f"szlholdings-{slug}")
        expected = f"https://szlholdings-{slug}.static.hf.space/"
        assert MODULE.space_url(record) == expected
        assert MODULE.space_url(dict(record, host=expected[:-1])) == expected
    assert MODULE.space_url(_space(sdk="static")) == "https://szlholdings-example-space.static.hf.space/"


def test_conflicting_or_unbound_origin_fails_closed() -> None:
    for overrides in (
        {"host": "https://szlholdings-example-space.hf.space:443"},
        {"host": "http://szlholdings-example-space.hf.space"},
        {"host": "https://szlholdings-example-space.hf.space/path"},
        {"host": "https://szlholdings-example-space.hf.space/?redirect=1"},
        {"host": "https://user@szlholdings-example-space.hf.space"},
        {"host": "https://szlholdings-example-space.hf.space.evil.test"},
        {"host": "https://other.hf.space"},
        {"sdk": "static", "host": "https://szlholdings-example-space.hf.space"},
        {"subdomain": "someone-else-space"},
        {"subdomain": "szlholdings-example-space.evil.test"},
        {"subdomain": "szlholdings-example-space/"},
        {"id": "OTHER/example-space"},
        {"sdk": None},
    ):
        record = _space(**overrides)
        assert MODULE.space_url(record) is None
        assert "SPACE_ORIGIN_UNAVAILABLE" in {f["code"] for f in MODULE.metadata_failures(record)}


def test_metadata_accepts_bound_running_docker_space() -> None:
    assert MODULE.metadata_failures(_space()) == []


def test_metadata_rejects_runtime_and_revision_drift() -> None:
    record = _space(
        runtime={"stage": "PAUSED", "sha": "b" * 40},
        cardData={"short_description": "x" * 61},
        sdk=None,
    )
    codes = {failure["code"] for failure in MODULE.metadata_failures(record)}
    assert {
        "HF_RUNTIME_SHA_DIVERGENT",
        "SPACE_RUNTIME_NOT_RUNNING",
        "SPACE_SDK_UNAVAILABLE",
        "SHORT_DESCRIPTION_TOO_LONG",
    }.issubset(codes)


def test_static_space_requires_app_file() -> None:
    record = _space(sdk="static")
    codes = {failure["code"] for failure in MODULE.metadata_failures(record)}
    assert "APP_FILE_UNAVAILABLE" in codes


def test_organization_card_must_be_static() -> None:
    record = _space(id="SZLHOLDINGS/README", sdk="docker")
    codes = {failure["code"] for failure in MODULE.metadata_failures(record)}
    assert "ORG_CARD_SDK_DIVERGENT" in codes


def test_page_contract_passes_clean_result() -> None:
    assert MODULE.evaluate_page(_page()) == []


def test_page_contract_rejects_fixed_width_and_blank_shell() -> None:
    result = _page(
        metrics={
            "viewport_meta": "width=1024",
            "inner_width": 390,
            "scroll_width": 390,
            "horizontal_overflow": False,
            "primary_targets": 0,
            "undersized_primary_targets": [],
        }
    )
    codes = {failure["code"] for failure in MODULE.evaluate_page(result)}
    assert codes == {"VIEWPORT_META_UNSAFE", "PRIMARY_TARGETS_MISSING"}


def test_browser_probe_counts_only_actionable_in_view_targets() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    for contract in (
        "rect.bottom > 0",
        "rect.top < window.innerHeight",
        "Number(style.opacity) <= 0",
        "filter.matchAll(/opacity[(]([^)]*)[)]/gi)",
        "filterMakesTransparent(style.filter)",
        "style.pointerEvents === 'none'",
        "node.hasAttribute('inert')",
        "node.getAttribute('aria-disabled') === 'true'",
        "document.elementFromPoint(x, y)",
        "hit === el || el.contains(hit)",
        "style.overflowX !== 'visible'",
        "const bounds = effectiveBounds(el)",
        "hasMinimumHitArea(el, bounds)",
        "window.devicePixelRatio || 1",
        "const maxHitCoverageCells = 1000000",
        "coverageCells > remainingHitCoverageCells",
        "new Uint32Array((rows + 1) * stride)",
        "if (!hitAt(el, x, y)) blockedInRow += 1",
        "blockedPrefix[bottom * stride + right]",
        "if (blocked === 0) return true",
        "Math.floor((bounds.width - 44) / sampleStep) + 1",
        "Math.floor((bounds.height - 44) / sampleStep) + 1",
        "originX < originCountX",
        "originY < originCountY",
        "hit_area_scan_exhausted: hitArea === null",
        "hit_area_samples_reserved: maxHitCoverageCells - remainingHitCoverageCells",
        "item.hit_testable_44 !== true",
        "el.matches(':disabled')",
        "el.getAttribute('aria-disabled') === 'true'",
        "if (el.getAttribute('role') === 'button') return el.tabIndex >= 0",
        ".filter(actionable)",
    ):
        assert contract in source
    assert "const hitTestable" not in source
    assert "!hitTestable(el)" not in source
    assert "[x + 1, y + 1]" not in source
    assert "const startsX =" not in source
    assert "const startsY =" not in source


def test_page_contract_fails_distinctly_when_hit_scan_budget_is_exhausted() -> None:
    result = _page(
        metrics={
            "viewport_meta": "width=device-width, initial-scale=1",
            "inner_width": 390,
            "scroll_width": 390,
            "horizontal_overflow": False,
            "primary_targets": 1,
            "undersized_primary_targets": [
                {
                    "tag": "BUTTON",
                    "width": 1000,
                    "height": 1000,
                    "hit_testable_44": None,
                    "hit_area_scan_exhausted": True,
                }
            ],
        }
    )
    codes = {failure["code"] for failure in MODULE.evaluate_page(result)}
    assert codes == {"PRIMARY_TARGET_HIT_SCAN_EXHAUSTED"}


def test_page_contract_rejects_hard_viewport_failures() -> None:
    result = _page(
        http_status=500,
        page_errors=["ReferenceError: example"],
        metrics={
            "viewport_meta": None,
            "inner_width": 390,
            "scroll_width": 430,
            "horizontal_overflow": True,
            "primary_targets": 1,
            "undersized_primary_targets": [
                {"tag": "BUTTON", "text": "Run", "width": 36, "height": 32}
            ],
        },
    )
    codes = {failure["code"] for failure in MODULE.evaluate_page(result)}
    assert codes == {
        "HTTP_FAILURE",
        "VIEWPORT_META_MISSING",
        "HORIZONTAL_OVERFLOW",
        "PRIMARY_TARGET_UNDERSIZED",
        "UNCAUGHT_PAGE_ERROR",
    }


def test_console_error_is_retained_but_not_automatically_hard_failed() -> None:
    result = _page(console_errors=[{"type": "error", "text": "optional font blocked"}])
    assert MODULE.evaluate_page(result) == []


def test_repository_and_runtime_sha_helpers_are_fail_closed() -> None:
    record = _space(sha="not-a-sha", runtime={"stage": "RUNNING", "sha": "also-bad"})
    assert MODULE.repository_sha(record) is None
    assert MODULE.runtime_sha(record) is None
    codes = {failure["code"] for failure in MODULE.metadata_failures(record)}
    assert "HF_REPOSITORY_SHA_UNAVAILABLE" in codes


def test_space_listing_requests_every_field_the_census_reads(monkeypatch) -> None:
    # The Hub list endpoint returns only the fields named by ``expand``, and
    # ``full=true`` omits ``runtime``; that omission made every Space read as
    # not running. Each field the census reads must be requested explicitly.
    seen: list[str] = []

    def fake_request(url: str, timeout: int = 45):
        seen.append(url)
        return [
            _space(id="SZLHOLDINGS/b-space"),
            _space(id="someone-else/space"),
            _space(id="SZLHOLDINGS/a-space"),
        ]

    monkeypatch.setattr(MODULE, "_request_json", fake_request)
    records = MODULE.fetch_spaces("SZLHOLDINGS")

    assert [record["id"] for record in records] == ["SZLHOLDINGS/a-space", "SZLHOLDINGS/b-space"]
    assert len(seen) == 1
    url = urllib.parse.urlsplit(seen[0])
    query = urllib.parse.parse_qs(url.query)
    assert f"{url.scheme}://{url.netloc}{url.path}" == MODULE.HF_SPACES_API
    assert query["author"] == ["SZLHOLDINGS"]
    assert {"sha", "runtime", "sdk", "cardData", "subdomain"} <= set(query["expand"])
    assert "full" not in query


def test_missing_runtime_is_reported_as_unobserved_not_as_a_stage() -> None:
    record = _space()
    del record["runtime"]
    failures = [
        failure
        for failure in MODULE.metadata_failures(record)
        if failure["code"] == "SPACE_RUNTIME_NOT_RUNNING"
    ]
    assert len(failures) == 1
    assert failures[0]["detail"] == "The Hub record carried no runtime stage; it was not observed."

    paused = _space(runtime={"stage": "PAUSED", "sha": "a" * 40})
    details = [
        failure["detail"]
        for failure in MODULE.metadata_failures(paused)
        if failure["code"] == "SPACE_RUNTIME_NOT_RUNNING"
    ]
    assert details == ["Observed runtime stage is PAUSED."]


def test_primary_selectors_cover_keyboard_and_cta_patterns() -> None:
    """v1.1: in-fold hero CTAs, menu buttons, and ARIA buttons are primary targets.

    Live probes (2026-12-23) showed the flagship front door renders two
    >=44px in-fold CTAs (hero-artifact/hero-tool inside .cta-row) and a 48px
    header menu button at mobile widths, while the v1 selector list matched
    none of them and reported PRIMARY_TARGETS_MISSING on a page that does
    render primary interactions.
    """
    selectors = set(MODULE.PRIMARY_SELECTORS)
    assert {
        "input[type='submit']",
        "[role='button']",
        "header button",
        ".cta-row a",
    } <= selectors
    # The v1 patterns stay: this is coverage, not a replacement.
    assert "header nav a" in selectors and ".btn" in selectors


def test_page_contract_still_rejects_targets_missing() -> None:
    result = _page(metrics={
        "viewport_meta": "width=device-width, initial-scale=1",
        "inner_width": 390,
        "scroll_width": 390,
        "horizontal_overflow": False,
        "primary_targets": 0,
        "undersized_primary_targets": [],
    })
    codes = {failure["code"] for failure in MODULE.evaluate_page(result)}
    assert "PRIMARY_TARGETS_MISSING" in codes
