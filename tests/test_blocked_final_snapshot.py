# SPDX-License-Identifier: Apache-2.0
"""Offline regression for incomplete final snapshots."""
import pytest
import a11oy_state_store as ss
from tests.state_store_support import FakeClock, FakeHeadBackend, make_db, replica
LABELS=("gdw","series_a","khipu","khipu_council","khipu_lmdb","khipu_repl","unay")
def world(tmp_path):
    objects=ss.LocalDirObjectStore(tmp_path/"bucket")
    backend=FakeHeadBackend()
    a=replica(tmp_path,"a",objects,backend,FakeClock())
    a.boot()
    assert a.role==ss.ROLE_WRITER
    make_db(a.local_path("gdw"),3)
    a.snapshot_once(force=True)
    make_db(a.local_path("series_a"),2)
    return a,backend
def test_healthy_release(tmp_path):
    a,b=world(tmp_path)
    a.close()
    assert a.role==ss.ROLE_RELEASED
    assert b.head()["transition"]=="RELEASE"
@pytest.mark.parametrize("label",LABELS)
def test_blocked_store_cannot_release_cleanly(tmp_path,label):
    a,b=world(tmp_path)
    assert set(a.stores) == set(LABELS) | {"spend"}
    assert {k for k, v in a.stores.items() if v.spec.isolated} == {"spend"}
    a.stores[label].health="BLOCKED"
    a.stores[label].blocked_code="SYNTHETIC_TEST_BLOCKED"
    a.close()
    transitions=[ss.parse_head(body)["transition"] for _,body in b.commits if body is not None]
    assert "RELEASE" not in transitions
    assert a.role==ss.ROLE_FENCED
    assert not a.writable()
    assert a.last_error["code"]=="STATE_FINAL_SNAPSHOT_INCOMPLETE"
    if label!="series_a":
        assert "series_a" in a._unpublished
def test_periodic_capture_can_skip_blocked_store(tmp_path):
    a,b=world(tmp_path)
    a.stores["gdw"].health="BLOCKED"
    a.snapshot_once(force=True)
    assert "series_a" in b.head()["snapshots"]
    assert a.role==ss.ROLE_WRITER
    a._close_watchers()


def test_only_blocked_spend_can_release_cleanly(tmp_path):
    a, backend = world(tmp_path)
    a.stores["spend"].health = "BLOCKED"
    a.stores["spend"].blocked_code = "SYNTHETIC_TEST_BLOCKED"
    assert a.writable()
    a.close()
    assert a.role == ss.ROLE_RELEASED
    head = backend.head()
    assert head["transition"] == "RELEASE"
    assert "series_a" in head["snapshots"]
    assert "spend" not in head["snapshots"]


@pytest.mark.parametrize("label", LABELS)
def test_blocked_spend_cannot_mask_a_blocked_core_store(tmp_path, label):
    a, backend = world(tmp_path)
    for name in ("spend", label):
        a.stores[name].health = "BLOCKED"
        a.stores[name].blocked_code = "SYNTHETIC_TEST_BLOCKED"
    a.close()
    assert a.role == ss.ROLE_FENCED
    assert a.last_error["code"] == "STATE_FINAL_SNAPSHOT_INCOMPLETE"
    assert all(ss.parse_head(data)["transition"] != "RELEASE"
               for _, data in backend.commits if data is not None)
