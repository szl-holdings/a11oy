# SPDX-License-Identifier: Apache-2.0
"""The total graph, the non-person graph and the harvest have different scopes."""
from pathlib import Path

import pytest

import a11oy_brain_graph as graph


@pytest.fixture
def sample(monkeypatch):
    records = [
        ("node", {"id": "paper:test", "kind": "paper"}),
        ("node", {"id": "paper:test", "kind": "paper"}),
        ("node", {"id": "author:test", "kind": "author"}),
        ("node", {"id": "person:test", "kind": "person"}),
        ("node", {"id": "estate:" + graph.CANONICAL_DOMAIN, "kind": "repo"}),
    ]
    monkeypatch.setattr(graph, "_iter_harvest_records", lambda: iter(records))
    original = graph.build_brain_graph()
    monkeypatch.setattr(graph, "get_brain_graph", lambda ns: original)
    return original


def test_counts_after_deduplication(sample):
    s = sample["summary"]
    assert s["harvest_node_count"] == 3
    assert sample["harvested_artifacts"] == 1
    assert sample["person_node_count"] == 2
    assert sample["estate_artifacts"] == s["estate_node_count"] > 0
    assert sample["distinct_artifacts"] == s["distinct_artifacts"] == sample["estate_artifacts"] + 1
    assert sample["node_count"] == sample["distinct_artifacts"] + 2
    assert sample["label"] == "MODELED"
    assert "1 harvested" in sample["artifact_note"]


@pytest.mark.parametrize("summary", [True, False])
@pytest.mark.parametrize("filters,expected", [
    ({"layer": -1}, (1, 0, 2)),
    ({"kind": "estate"}, (0, 1, 0)),
    ({"kind": "person"}, (0, 0, 1)),
    ({"kind": "author"}, (0, 0, 1)),
    ({"kind": "missing"}, (0, 0, 0)),
])
def test_filtered_note_matches_selection(sample, summary, filters, expected):
    note = sample["artifact_note"]
    view = graph.filtered_graph(summary=summary, **filters)
    harvested, estate, people = expected
    assert view["harvested_artifacts"] == harvested
    assert view["estate_artifacts"] == estate
    assert view["person_node_count"] == people
    assert view["distinct_artifacts"] == harvested + estate
    assert view["node_count"] == sum(expected)
    assert f"{harvested} harvested" in view["artifact_note"]
    assert f"{estate} estate" in view["artifact_note"]
    assert sample["artifact_note"] == note
    assert view["full_node_count"] == sample["node_count"]
    assert ("nodes" in view) is not summary


def test_surface_uses_current_note_and_no_fixed_share():
    ui = (Path(__file__).resolve().parents[1] / "static/3d/surfaces/brain.js").read_text()
    assert "Every node is a REAL harvested artifact" not in ui
    assert '" (~56%' not in ui
    assert "_noteEl.textContent" in ui and "S.artifactNote" in ui
