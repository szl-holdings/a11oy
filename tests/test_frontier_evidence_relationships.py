"""Browser contract for the declared-parent relationship table on /frontier (W24 draft).

Reuses the isolated browser_view fixture from test_frontier_evidence_explorer.
No external network.
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.test_frontier_evidence_explorer import (  # noqa: F401
    MISSING_ID,
    RUNTIME_ID,
    WITNESS_ID,
    _payload,
    browser_view,
    client,
)

LIVE = Path(__file__).resolve().parent / "fixtures" / "command_observed" / "api_a11oy_v1_evidence_graph.json"


def test_relationship_table_lists_only_declared_parents(browser_view):
    page, _, _, expect = browser_view
    rows = page.locator("#ceg-relationships tbody tr")
    expect(rows).to_have_count(2)
    expect(page.locator("#ceg-rel-count")).to_contain_text("2 declared parent links across 3 returned edges")
    expect(page.locator("#ceg-rel-count")).to_contain_text("2 returned edges declare no parent")
    text = page.locator("#ceg-relationships").text_content()
    assert WITNESS_ID in text and RUNTIME_ID in text and MISSING_ID in text
    missing_row = rows.filter(has_text=MISSING_ID)
    expect(missing_row).to_contain_text("Not in returned snapshot")
    assert missing_row.locator("button", has_text=MISSING_ID).count() == 0


def test_relationship_parent_button_selects_returned_parent(browser_view):
    page, _, _, expect = browser_view
    page.locator("#ceg-relationships button", has_text=RUNTIME_ID).first.click()
    expect(page.locator("#ceg-details h3")).to_have_text("runtime / fixture-runtime")


def test_failed_refresh_clears_relationship_table(browser_view):
    page, state, _, expect = browser_view
    expect(page.locator("#ceg-relationships tbody tr")).to_have_count(2)
    state.update(status=503, body='{"state":"UNAVAILABLE"}')
    page.locator("#ceg-refresh").click()
    expect(page.locator("#ceg-status")).to_contain_text("UNAVAILABLE")
    expect(page.locator("#ceg-relationships tbody tr")).to_have_count(0)
    expect(page.locator("#ceg-relationships")).to_contain_text("No evidence snapshot is available.")


def test_relationship_strings_render_as_text(browser_view):
    page, state, _, expect = browser_view
    payload = _payload()
    payload["graph"]["edges"][2]["subject"]["id"] = '<img src=x onerror="window.__relInjected=1">'
    state.update(payload=payload)
    page.locator("#ceg-refresh").click()
    expect(page.locator("#ceg-relationships tbody tr")).to_have_count(2)
    assert page.locator("#ceg-relationships img").count() == 0
    assert page.evaluate("window.__relInjected || null") is None


def test_live_capture_relationships_match_parents_field(browser_view):
    page, state, _, expect = browser_view
    live = json.loads(LIVE.read_text(encoding="utf-8"))
    declared = sum(len(e.get("parents", [])) for e in live["graph"]["edges"])
    state.update(payload=live)
    page.locator("#ceg-refresh").click()
    expect(page.locator("#ceg-status")).to_contain_text("Received by this browser")
    expect(page.locator("#ceg-relationships tbody tr")).to_have_count(declared)
    assert declared >= 1


def test_relationship_region_has_no_horizontal_page_overflow_at_320(browser_view):
    page, _, _, expect = browser_view
    page.set_viewport_size({"width": 320, "height": 720})
    expect(page.locator("#ceg-relationships tbody tr")).to_have_count(2)
    assert page.evaluate("document.documentElement.scrollWidth") <= 320
