# SPDX-License-Identifier: Apache-2.0
"""Private Cosmos video catalog decisions never confer execution authority."""
from unittest.mock import patch

import szl_governance_gateway as gateway


def candidate(**fields):
    return dict(id="nvidia/Cosmos3-Nano", task="cosmos-video", zone="AIRGAP",
                revision="45666784803b3a7ad577e0def405f9afcc3bddb2",
                tier="T1", license="GREEN", ctx=1024) | fields


def test_video_does_not_select_text_or_cloud():
    rows = [candidate(id="qwen3-8b"), candidate(zone="CLOUD"),
            candidate(tier="T0"), candidate(license="AMBER"),
            candidate(revision="a" * 40), candidate(task="reason")]
    with patch.object(gateway, "CATALOG", rows):
        result = gateway.route("", task=" Cosmos-Video ", classification="PUBLIC")
    assert result["task"] == "cosmos-video"
    assert result["sensitivity"]["class"] == "RESTRICTED"
    assert result["airgap_required"] is True
    assert result["chosen"] is None and result["eligible_count"] == 0
    assert result["execution_authorized"] is False
    assert "locked" in result["honest"]


def test_profile_is_exclusive_and_preserves_secret():
    with patch.object(gateway, "CATALOG", [candidate()]):
        result = gateway.route("", task="cosmos-video", classification="SECRET")
        assert result["sensitivity"]["class"] == "SECRET"
        assert result["chosen"] == candidate()
        assert result["execution_authorized"] is False
        assert gateway.route("", task="cosmos-video", min_tier="bad")["chosen"] is None
        assert gateway.route("", task="energy-operator")["chosen"] is None
        assert gateway.route("")["chosen"] is None
    with patch.object(gateway, "CATALOG", [candidate(), candidate()]):
        assert gateway.route("", task="cosmos-video")["chosen"] is None


def test_chat_selection_unchanged():
    previous = gateway.route("hello", classification="RESTRICTED", task="energy-operator")
    with patch.object(gateway, "CATALOG", [candidate(), *gateway.CATALOG]):
        new = gateway.route("hello", classification="RESTRICTED", task="energy-operator")
    assert new["chosen"] == previous["chosen"]
    assert new["eligible_count"] == previous["eligible_count"]
    assert "execution_authorized" not in new


def test_video_receipt_excludes_prompt_and_marks_catalog_scope():
    from types import SimpleNamespace
    calls = []
    dag = SimpleNamespace(emit=lambda kind, row: calls.append((kind, row)))
    with patch.dict("sys.modules", szl_khipu=SimpleNamespace(get_dag=lambda *a, **kw: dag)):
        with patch.object(gateway, "CATALOG", [candidate()]):
            gateway._emit_receipt(gateway.route("example input", task="cosmos-video"))
    kind, payload = calls[0]
    assert kind == "route"
    assert payload["task"] == "cosmos-video"
    assert payload["revision"] == candidate()["revision"]
    assert payload["execution_authorized"] is False
    assert "example input" not in str(payload)


def test_video_option_omits_query():
    page = gateway._PAGE_HTML
    assert '<option value="cosmos-video">' in page
    assert "query:task==='cosmos-video'?'':" in page
    assert "dec.execution_authorized!==false" in page
    assert "/api/a11oy/v1/governance/route" in page
