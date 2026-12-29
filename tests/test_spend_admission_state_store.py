#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""The spend ledger on a real a11oy_state_store, offline.

The dataset is FakeHeadBackend (CAS HEAD), the bucket a local directory and the
clock fake, as in tests/test_state_store_handover.py. The spend store is not
registered in production yet (ADR-0020): the ``registered`` fixture registers it
for one test by patching ss.STORES, which is what rollout step 1 will do, and
test_open_default_resolution pins the unregistered production answer.
"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import a11oy_state_store as ss
import szl_dsse
import szl_spend_admission as sa
from tests.state_store_support import FakeClock, FakeHeadBackend

SPEC = ss.StoreSpec("spend", "sqlite", "spend/spend_admission.sqlite3", None, None,
                    "a11oy/spend/spend_admission.sqlite3")
DIGEST = "a" * 64
# A long deadline, so a reservation made before a 200 s takeover is still open after it.
PRICE = {"usd_per_call": "0.001", "usd_per_1m_input_tokens": "0.15",
         "usd_per_1m_output_tokens": "0.60", "max_concurrent": 8, "max_call_seconds": 3600}


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(ss, "_ACTIVE", None)
    monkeypatch.setattr(szl_dsse, "_load_private_key", lambda: None)
    yield
    monkeypatch.setattr(ss, "_ACTIVE", None)


@pytest.fixture
def registered(monkeypatch):
    # validate_head only accepts snapshot labels from the module-level STORES.
    monkeypatch.setattr(ss, "STORES", ss.STORES + (SPEC,))


@pytest.fixture
def world(tmp_path):
    return {"objects": ss.LocalDirObjectStore(tmp_path / "bucket"), "backend": FakeHeadBackend(),
            "clock": FakeClock(), "tmp": tmp_path}


def _local_root(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


class Partition:
    """A fake reached over a network that can be cut: every call then raises ``code``."""

    def __init__(self, inner, code):
        self.inner, self.code, self.cut = inner, code, False

    def __getattr__(self, name):
        attr = getattr(self.inner, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            if self.cut:
                raise ss.StorageBlocked(self.code)
            return attr(*args, **kwargs)
        return call


def make_store(world, name, *, fenced=True, objects=None, backend=None):
    settings = ss.Settings(root=world["tmp"] / name / "state", bucket="TEST/bucket",
                           dataset="TEST/state", legacy_root=world["tmp"] / "legacy", poll_s=3.0,
                           stale_s=120.0, heartbeat_s=15.0, debounce_s=30.0, periodic_s=300.0,
                           boot_deadline_s=600.0, drain_s=1.0)
    clock = world["clock"]
    return ss.StateStore(settings=settings, objects=objects or world["objects"],
                         head_backend=(backend or world["backend"]) if fenced else None, environ={},
                         specs=ss.STORES, clock=clock.time, monotonic=clock.monotonic,
                         sleep=clock.sleep, local_root_check=_local_root, source_revision="a" * 40)


def boot(world, name, **kwargs):
    store = make_store(world, name, **kwargs)
    store.boot()
    # A writer confirms its lease from its own heartbeat (confirmed_writer), as the loop in
    # StateStore.start() publishes it in production.
    store.heartbeat_once()
    return store


def priced_env(world):
    return {"A11OY_SPEND_LEDGER_CAP_USD": "0.010000",
            "SZL_SPEND_KILL_FILE": str(world["tmp"] / "no-such-dir" / ".spend-KILL"),
            "A11OY_SPEND_LEDGER_PROVIDERS": json.dumps({"ollama-cloud": PRICE})}


def ledger(world, store):
    return sa.SpendLedger(sa.ManagedConnections(store), sa.Policy.from_environ(priced_env(world)),
                          clock=world["clock"].time)


def reserve(led, op, tokens=(1000, 500)):
    return led.reserve(operation_id=op, payload_digest=DIGEST, provider="ollama-cloud",
                       max_input_tokens=tokens[0], max_output_tokens=tokens[1])


def events(path):
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as connection:
        return [(kind, json.loads(body)["data"])
                for kind, body in connection.execute("SELECT kind, body FROM spend_events ORDER BY seq")]


def kinds(store):
    return [kind for kind, _ in events(store.local_path("spend"))]


def unclean_takeover(world):
    """A reserves op-00000001 (snapshotted) and op-00000002 (never snapshotted), then dies."""
    a = boot(world, "a")
    led_a = ledger(world, a)
    assert reserve(led_a, "op-00000001").admitted
    a.snapshot_once(force=True)
    a.heartbeat_once()
    assert reserve(led_a, "op-00000002").admitted
    world["clock"].advance(200)
    b = boot(world, "b")
    assert (b.claim_kind, b.epoch) == (ss.CLAIM_UNCLEAN, 2)
    return a, led_a, b, ledger(world, b)


def test_claim_kinds_mirror_the_state_store():
    assert sa.CLAIM_KINDS == (ss.CLAIM_CLEAN, ss.CLAIM_FIRST_BOOT, ss.CLAIM_UNCLEAN)


def test_first_boot_admits_and_snapshots(world, registered):
    a = boot(world, "a")
    led = ledger(world, a)
    path = a.local_path("spend")
    s = led.status()
    assert (s["mode"], s["database"], s["available"], s["held"], s["epoch"]) == \
        ("STATE_STORE", "ABSENT", True, False, 1)
    assert not path.exists()
    assert reserve(led, "op-00000001").status == "ADMITTED"
    assert path.is_file() and path.resolve().is_relative_to((world["tmp"] / "a" / "state").resolve())
    assert events(path)[0] == ("EPOCH", {"epoch": 1, "claim": "FIRST_BOOT", "previous_epoch": None})
    assert kinds(a) == ["EPOCH", "RESERVE"]
    a.snapshot_once(force=True)
    assert "spend" in world["backend"].head()["snapshots"]
    v = led.verify()
    assert (v["chain_intact"], v["totals_consistent"], v["events"]) == (True, True, 2)


def test_unclean_takeover_holds_until_rearm(world, registered):
    _, _, b, led_b = unclean_takeover(world)
    pending = led_b.status()
    assert (pending["held"], pending["hold_reason"]) == (True, "UNCLEAN_HANDOVER")
    d = reserve(led_b, "op-00000003")
    assert (d.status, d.reason, d.detail["hold_reason"]) == ("REFUSED", "SPEND_HELD", "UNCLEAN_HANDOVER")
    assert reserve(led_b, "op-00000001").reason == "SPEND_HELD"  # a replay is refused while held
    assert kinds(b) == ["EPOCH", "RESERVE", "EPOCH", "HOLD"]
    assert events(b.local_path("spend"))[-1] == ("HOLD", {"reason": "UNCLEAN_HANDOVER", "epoch": 2,
                                                           "claim": "UNCLEAN_HANDOVER", "previous_epoch": 1})
    s = led_b.status()
    assert (s["held"], s["open_reservations"], s["reserved_usd"]) == (True, 1, "0.001450")
    assert led_b.commit(operation_id="op-00000002", input_tokens=1, output_tokens=1).reason == \
        "OPERATION_UNKNOWN"  # RPO: the unsnapshotted reservation is gone
    c = led_b.commit(operation_id="op-00000001", input_tokens=200, output_tokens=100)
    assert (c.status, c.charged_usd) == ("RECORDED", "0.001090")
    r = led_b.rearm(operator_id="operator-1", reason="provider dashboard checked", unrecorded_usd="0.002")
    assert (r.status, r.charged_usd, r.detail["hold_reason"]) == ("RECORDED", "0.002000", "UNCLEAN_HANDOVER")
    kind, data = events(b.local_path("spend"))[-1]
    assert (kind, data["operator_id"], data["unrecorded_micros"], data["epoch"]) == \
        ("REARM", "operator-1", 2000, 2)
    s = led_b.status()
    assert (s["held"], s["hold_reason"], s["charged_usd"]) == (False, None, "0.003090")
    assert reserve(led_b, "op-00000004").admitted
    v = led_b.verify()
    assert (v["chain_intact"], v["totals_consistent"]) == (True, True)


def test_observe_epoch_records_the_hold_at_boot(world, registered):
    _, _, b, led_b = unclean_takeover(world)
    d = led_b.observe_epoch()
    assert (d.status, d.detail) == ("RECORDED", {"epoch": 2, "claim": "UNCLEAN_HANDOVER", "held": True,
                                                 "hold_reason": "UNCLEAN_HANDOVER"})
    assert kinds(b) == ["EPOCH", "RESERVE", "EPOCH", "HOLD"]
    assert led_b.observe_epoch().detail["held"] is True
    assert kinds(b) == ["EPOCH", "RESERVE", "EPOCH", "HOLD"]


def test_observe_epoch_in_file_mode_writes_nothing(tmp_path, world):
    led = sa.SpendLedger(sa.FileConnections(tmp_path / "spend.sqlite3"),
                         sa.Policy.from_environ(priced_env(world)))
    d = led.observe_epoch()
    assert (d.status, d.detail) == ("RECORDED", {"epoch": None, "claim": None, "held": False,
                                                 "hold_reason": None})
    assert not (tmp_path / "spend.sqlite3").exists()


def test_hold_survives_a_clean_handover(world, registered):
    _, _, b, led_b = unclean_takeover(world)
    assert reserve(led_b, "op-00000003").reason == "SPEND_HELD"
    b.close()
    assert b.role == ss.ROLE_RELEASED
    c = boot(world, "c")
    assert (c.claim_kind, c.epoch) == (ss.CLAIM_CLEAN, 3)
    led_c = ledger(world, c)
    assert (led_c.status()["held"], led_c.status()["hold_reason"]) == (True, "UNCLEAN_HANDOVER")
    assert reserve(led_c, "op-00000003").reason == "SPEND_HELD"
    assert kinds(c) == ["EPOCH", "RESERVE", "EPOCH", "HOLD", "EPOCH"]


def test_skipped_epochs_hold(world, registered):
    a = boot(world, "a")
    assert reserve(ledger(world, a), "op-00000001").admitted
    a.close()
    b = boot(world, "b")
    b.close()
    c = boot(world, "c")
    assert (c.claim_kind, c.epoch) == (ss.CLAIM_CLEAN, 3)
    led_c = ledger(world, c)
    assert (led_c.status()["held"], led_c.status()["hold_reason"]) == (True, "EPOCH_GAP")
    assert reserve(led_c, "op-00000002").reason == "SPEND_HELD"
    assert events(c.local_path("spend"))[-1] == ("HOLD", {"reason": "EPOCH_GAP", "epoch": 3,
                                                           "claim": "CLEAN", "previous_epoch": 1})


def test_consecutive_clean_epochs_do_not_hold(world, registered):
    a = boot(world, "a")
    assert reserve(ledger(world, a), "op-00000001").admitted
    a.close()
    b = boot(world, "b")
    assert b.claim_kind == ss.CLAIM_CLEAN
    assert reserve(ledger(world, b), "op-00000002").admitted
    assert kinds(b) == ["EPOCH", "RESERVE", "EPOCH", "RESERVE"]


def test_unfenced_store_is_unavailable(world, registered):
    u = boot(world, "u", fenced=False)
    assert u.mode == ss.MODE_UNFENCED
    led = ledger(world, u)
    d = reserve(led, "op-00000001")
    assert (d.status, d.reason, d.admitted) == ("UNAVAILABLE", "STATE_STORE_UNFENCED", False)
    assert (led.status()["available"], led.status()["reason"]) == (False, "STATE_STORE_UNFENCED")
    assert led.observe_epoch().reason == "STATE_STORE_UNFENCED"
    assert not u.local_path("spend").exists()


def test_fenced_old_writer_is_unavailable(world, registered):
    a, led_a, b, _ = unclean_takeover(world)
    a.heartbeat_once()
    assert a.role == ss.ROLE_FENCED
    before = a.local_path("spend").read_bytes()
    d = reserve(led_a, "op-00000003")
    assert (d.status, d.reason) == ("UNAVAILABLE", "STATE_STORE_FENCED")
    assert led_a.commit(operation_id="op-00000001", input_tokens=1, output_tokens=1).reason == \
        "STATE_STORE_FENCED"
    assert (led_a.status()["available"], led_a.status()["reason"]) == (False, "STATE_STORE_FENCED")
    assert a.local_path("spend").read_bytes() == before


def test_unknown_label_is_not_registered(world, registered):
    a = boot(world, "a")
    led = sa.SpendLedger(sa.ManagedConnections(a, "spend_v9"), sa.Policy.from_environ(priced_env(world)))
    assert reserve(led, "op-00000001").reason == "SPEND_STORE_NOT_REGISTERED"
    assert led.status()["reason"] == "SPEND_STORE_NOT_REGISTERED"


def test_rearm_without_a_hold_is_refused(world, registered):
    a = boot(world, "a")
    led = ledger(world, a)
    assert reserve(led, "op-00000001").admitted
    d = led.rearm(operator_id="operator-1", reason="nothing to lift")
    assert (d.status, d.reason) == ("REFUSED", "NOT_HELD")
    assert kinds(a) == ["EPOCH", "RESERVE"]


@pytest.mark.parametrize("bad", [
    {"operator_id": ""}, {"operator_id": "has space"}, {"operator_id": "-lead"},
    {"operator_id": "x" * 65}, {"operator_id": 7}, {"unrecorded_usd": "-1"},
    {"unrecorded_usd": "0.0000001"}, {"unrecorded_usd": 0.5}, {"unrecorded_usd": "1000000.000001"},
    {"reason": ""}, {"reason": "two\nlines"},
], ids=["empty-operator", "space-operator", "dash-operator", "long-operator", "int-operator",
        "negative-usd", "seven-decimals", "float-usd", "too-much-usd", "empty-reason", "newline-reason"])
def test_rearm_validates_input_before_storage(world, registered, bad):
    _, _, b, led_b = unclean_takeover(world)
    before = b.local_path("spend").read_bytes()
    args = {"operator_id": "operator-1", "reason": "checked", "unrecorded_usd": "0", **bad}
    d = led_b.rearm(**args)
    assert (d.status, d.reason) == ("REFUSED", "INPUT_INVALID")
    assert b.local_path("spend").read_bytes() == before


class EpochFile(sa.FileConnections):
    """A local file that reports the epoch and claim a test sets."""

    current = (1, "CLEAN")

    def epoch(self):
        return self.current


def test_unknown_claim_holds(tmp_path, world):
    connections = EpochFile(tmp_path / "spend.sqlite3")
    connections.current = (1, "WEIRD")
    led = sa.SpendLedger(connections, sa.Policy.from_environ(priced_env(world)))
    assert reserve(led, "op-00000001").reason == "SPEND_HELD"
    assert events(tmp_path / "spend.sqlite3")[-1][1]["reason"] == "CLAIM_UNKNOWN"


def test_epoch_regression_is_unavailable(tmp_path, world):
    connections = EpochFile(tmp_path / "spend.sqlite3")
    connections.current = (3, "CLEAN")
    led = sa.SpendLedger(connections, sa.Policy.from_environ(priced_env(world)))
    assert reserve(led, "op-00000001").admitted
    connections.current = (2, "CLEAN")
    d = reserve(led, "op-00000002")
    assert (d.status, d.reason) == ("UNAVAILABLE", "STATE_STORE_EPOCH_REGRESSED")
    assert (led.status()["available"], led.status()["reason"]) == (False, "STATE_STORE_EPOCH_REGRESSED")
    assert [kind for kind, _ in events(tmp_path / "spend.sqlite3")] == ["EPOCH", "RESERVE"]


def resolution(world, monkeypatch, env):
    led = sa.open_default({**priced_env(world), **env})
    boot = led.observe_epoch()
    d = reserve(led, "op-00000001")
    assert (boot.status, boot.reason) == (d.status, d.reason)
    return d.status, d.reason, led.status()["reason"]


@pytest.mark.parametrize("env,code", [
    ({}, "SPEND_LEDGER_PATH_UNSET"),
    ({"A11OY_SPEND_LEDGER_DB": "   "}, "SPEND_LEDGER_PATH_UNSET"),
    ({"A11OY_SPEND_LEDGER_DB": "/data/x.sqlite3"}, "SPEND_LEDGER_PATH_ON_BUCKET_MOUNT"),
    ({"A11OY_SPEND_LEDGER_DB": "/data"}, "SPEND_LEDGER_PATH_ON_BUCKET_MOUNT"),
    ({"A11OY_SPEND_LEDGER_DB": "/srv/../data/x.sqlite3"}, "SPEND_LEDGER_PATH_ON_BUCKET_MOUNT"),
    ({"A11OY_SPEND_LEDGER_DB": "relative/x.sqlite3"}, "SPEND_LEDGER_PATH_INVALID"),
    ({"A11OY_SPEND_LEDGER_DB": "/tmp/x\x00.sqlite3"}, "SPEND_LEDGER_PATH_INVALID"),
    ({"A11OY_STATE_STORE": "v2"}, "STATE_STORE_NOT_ACTIVE"),
], ids=["unset", "blank", "bucket-file", "bucket-root", "bucket-dotdot", "relative", "nul", "v2-inactive"])
def test_open_default_resolution(world, monkeypatch, env, code):
    assert resolution(world, monkeypatch, env) == ("UNAVAILABLE", code, code)


@pytest.mark.parametrize("flag", ["1", "true", "YES", "on"])
def test_open_default_refuses_a_local_file_when_persistence_is_required(world, monkeypatch, flag):
    env = {"A11OY_SPEND_LEDGER_DB": str(world["tmp"] / "spend.sqlite3"),
           "A11OY_REQUIRE_PERSISTENT_STORAGE": flag}
    assert resolution(world, monkeypatch, env)[1] == "SPEND_LEDGER_NOT_DURABLE"
    assert not (world["tmp"] / "spend.sqlite3").exists()


def test_open_default_refuses_the_unregistered_production_store(world, monkeypatch):
    monkeypatch.setattr(ss, "_ACTIVE", make_store(world, "a"))  # production STORES: no "spend"
    assert resolution(world, monkeypatch, {"A11OY_STATE_STORE": "v2"}) == \
        ("UNAVAILABLE", "SPEND_STORE_NOT_REGISTERED", "SPEND_STORE_NOT_REGISTERED")


def test_open_default_uses_a_local_file(world, monkeypatch):
    path = world["tmp"] / "spend.sqlite3"
    led = sa.open_default({**priced_env(world), "A11OY_SPEND_LEDGER_DB": str(path)})
    assert reserve(led, "op-00000001").status == "ADMITTED"
    assert (led.status()["mode"], path.is_file()) == ("LOCAL_FILE", True)


def test_open_default_uses_the_active_registered_store(world, registered, monkeypatch):
    a = boot(world, "a")
    monkeypatch.setattr(ss, "_ACTIVE", a)
    led = sa.open_default({**priced_env(world), "A11OY_STATE_STORE": "v2",
                           "A11OY_SPEND_LEDGER_DB": "/data/ignored-when-v2.sqlite3"})
    assert led.status()["mode"] == "STATE_STORE"
    assert reserve(led, "op-00000001").status == "ADMITTED"
    assert a.local_path("spend").is_file()


def test_epoch_regression_is_reported_while_held(tmp_path, world):
    connections = EpochFile(tmp_path / "spend.sqlite3")
    connections.current = (3, "WEIRD")
    led = sa.SpendLedger(connections, sa.Policy.from_environ(priced_env(world)))
    assert reserve(led, "op-00000001").reason == "SPEND_HELD"
    connections.current = (2, "CLEAN")
    assert (led.status()["available"], led.status()["reason"]) == (False, "STATE_STORE_EPOCH_REGRESSED")
    assert led.commit(operation_id="op-00000001", input_tokens=1, output_tokens=1).reason == \
        "STATE_STORE_EPOCH_REGRESSED"


def test_superseded_writer_is_refused_before_it_learns(world, registered):
    a, led_a, b, _ = unclean_takeover(world)
    assert a.role == ss.ROLE_WRITER  # no heartbeat since B took over, so A still thinks it writes
    before = a.local_path("spend").read_bytes()
    d = reserve(led_a, "op-00000003")
    assert (d.status, d.reason) == ("UNAVAILABLE", "STATE_CONFIRMED_HEAD_CHANGED")
    assert led_a.commit(operation_id="op-00000001", input_tokens=1, output_tokens=1).reason == \
        "STATE_CONFIRMED_HEAD_CHANGED"
    assert a.local_path("spend").read_bytes() == before


@pytest.mark.parametrize("cut", ["dataset", "dataset and bucket"])
def test_writer_cut_off_from_the_dataset_stops_admitting(world, registered, cut):
    backend = Partition(world["backend"], "STATE_DATASET_UNREACHABLE")
    objects = Partition(world["objects"], "STATE_BUCKET_UNREACHABLE")
    a = make_store(world, "a", objects=objects, backend=backend)
    a.boot()
    a.heartbeat_once()
    led_a = ledger(world, a)
    assert reserve(led_a, "op-00000001").admitted
    a.snapshot_once(force=True)
    a.heartbeat_once()
    backend.cut, objects.cut = True, cut == "dataset and bucket"
    world["clock"].advance(200)
    a.heartbeat_once()  # fails quietly: A keeps the WRITER role
    assert a.role == ss.ROLE_WRITER
    b = boot(world, "b")
    assert (b.claim_kind, b.epoch) == (ss.CLAIM_UNCLEAN, 2)
    before = a.local_path("spend").read_bytes()
    d = reserve(led_a, "op-00000002")
    assert (d.status, d.reason) == ("UNAVAILABLE", "STATE_DATASET_UNREACHABLE")
    assert a.local_path("spend").read_bytes() == before
