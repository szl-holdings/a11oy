#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Spend admission ledger, file mode: policy, prices, the kill switch and the
reserve / commit / refund / abandon / expire lifecycle. All offline.

Spec: docs/adr/ADR-0020-spend-admission-ledger.md.
"""
import json
from decimal import Decimal

import pytest

import szl_spend_admission as sa
from szl_spend_admission import Policy, Price, kill_file_engaged, parse_usd, usd_text

PRICE = {"usd_per_call": "0.001", "usd_per_1m_input_tokens": "0.15",
         "usd_per_1m_output_tokens": "0.60", "max_concurrent": 2, "max_call_seconds": 120}


def _providers(value) -> dict:
    return {"A11OY_SPEND_LEDGER_PROVIDERS": value if isinstance(value, str) else json.dumps(value)}


# --------------------------------------------------------------------------- #
# Task 1: policy, prices and the kill switch
# --------------------------------------------------------------------------- #

def test_default_policy_is_zero_cap_and_unpriced():
    p = Policy.from_environ({})
    assert (p.cap_micros, dict(p.providers), p.error) == (0, {}, None)
    assert p.kill_file == "/opt/alloyscape/.spend-KILL"


def test_kill_file_default_matches_spend_cap(monkeypatch):
    import szl_spend_cap
    monkeypatch.delenv("SZL_SPEND_KILL_FILE", raising=False)
    assert Policy.from_environ({}).kill_file == szl_spend_cap._kill_file()
    monkeypatch.setenv("SZL_SPEND_KILL_FILE", "/tmp/one-switch")
    assert Policy.from_environ({"SZL_SPEND_KILL_FILE": "/tmp/one-switch"}).kill_file \
        == szl_spend_cap._kill_file() == "/tmp/one-switch"


def test_cost_rounds_up_to_a_micro_usd():
    price = Price.from_json(PRICE)
    assert price.cost_micros(1000, 500) == 1450 and usd_text(1450) == "0.001450"
    assert Price.from_json({**price.to_json(), "usd_per_call": "0"}).cost_micros(1, 0) == 1
    assert Price.from_json({**PRICE, "usd_per_call": "0", "usd_per_1m_input_tokens": "0",
                            "usd_per_1m_output_tokens": "0"}).cost_micros(10_000_000, 10_000_000) == 0


def test_price_round_trips_through_json():
    price = Price.from_json(PRICE)
    assert price.to_json() == PRICE
    assert Price.from_json(price.to_json()) == price
    assert price.usd_per_1m_output_tokens == Decimal("0.60")


@pytest.mark.parametrize("cap,micros", [("0", 0), ("25", 25_000_000), ("0.000001", 1),
                                        ("0.010000", 10_000), ("1000000", 1_000_000_000_000)])
def test_valid_caps_convert_exactly(cap, micros):
    p = Policy.from_environ({"A11OY_SPEND_LEDGER_CAP_USD": cap})
    assert (p.cap_micros, p.error) == (micros, None)


@pytest.mark.parametrize("cap", ["-1", "1e3", "NaN", "0.0000001", "1000000.000001", " 5", "05", "", "1,5"])
def test_bad_cap_invalidates_policy(cap):
    p = Policy.from_environ({"A11OY_SPEND_LEDGER_CAP_USD": cap, **_providers({"ollama-cloud": PRICE})})
    assert p.error == "SPEND_POLICY_INVALID"
    assert (p.cap_micros, dict(p.providers)) == (0, {})


def test_provider_policy_parses():
    p = Policy.from_environ({"A11OY_SPEND_LEDGER_CAP_USD": "25", **_providers({"ollama-cloud": PRICE})})
    assert p.error is None and list(p.providers) == ["ollama-cloud"]
    assert p.providers["ollama-cloud"].cost_micros(1000, 500) == 1450


def _too_big() -> str:
    body = json.dumps({"ollama-cloud": PRICE})
    return body + " " * (16385 - len(body.encode()))


@pytest.mark.parametrize("raw", [
    "not json",
    json.dumps([PRICE]),
    json.dumps({"ollama-cloud": {**PRICE, "surcharge": "1"}}),
    json.dumps({"ollama-cloud": {k: v for k, v in PRICE.items() if k != "max_call_seconds"}}),
    json.dumps({"ollama-cloud": {**PRICE, "usd_per_call": 0.1}}),
    json.dumps({"ollama-cloud": {**PRICE, "usd_per_call": "-0.1"}}),
    json.dumps({"ollama-cloud": {**PRICE, "max_concurrent": 0}}),
    json.dumps({"ollama-cloud": {**PRICE, "max_concurrent": 65}}),
    json.dumps({"ollama-cloud": {**PRICE, "max_concurrent": True}}),
    json.dumps({"ollama-cloud": {**PRICE, "max_call_seconds": 3601}}),
    json.dumps({"Bad Name": PRICE}),
    json.dumps({f"p{i}": PRICE for i in range(65)}),
    _too_big(),
    '{"ollama-cloud": %s, "ollama-cloud": %s}' % (json.dumps(PRICE), json.dumps(PRICE)),
    '{"ollama-cloud": {"usd_per_call": "0.001", %s}}' % json.dumps(PRICE)[1:-1],
], ids=["not-json", "list", "unknown-key", "missing-key", "float-price", "negative-price",
        "concurrency-0", "concurrency-65", "concurrency-bool", "seconds-3601", "bad-name",
        "65-providers", "16385-bytes", "duplicate-provider", "duplicate-field"])
def test_bad_provider_json_invalidates_policy(raw):
    p = Policy.from_environ({"A11OY_SPEND_LEDGER_CAP_USD": "25", **_providers(raw)})
    assert p.error == "SPEND_POLICY_INVALID"
    assert dict(p.providers) == {} and p.cap_micros == 0


def test_policy_digest_tracks_prices_not_key_order():
    a = Policy.from_environ({"A11OY_SPEND_LEDGER_CAP_USD": "25", **_providers({"ollama-cloud": PRICE})})
    reordered = dict(reversed(list(PRICE.items())))
    b = Policy.from_environ({"A11OY_SPEND_LEDGER_CAP_USD": "25", **_providers({"ollama-cloud": reordered})})
    c = Policy.from_environ({"A11OY_SPEND_LEDGER_CAP_USD": "25",
                             **_providers({"ollama-cloud": {**PRICE, "usd_per_call": "0.002"}})})
    assert a.digest() == b.digest() != c.digest()
    assert len(a.digest()) == 64 and int(a.digest(), 16) >= 0


def test_parse_usd_is_exact_and_strict():
    assert parse_usd("0.15") == Decimal("0.15") and parse_usd("1000000") == Decimal(1_000_000)
    for bad in ("0.15 ", "+1", "1.", ".5", "1e-3", "inf"):
        with pytest.raises(ValueError):
            parse_usd(bad)


def test_kill_file_states(tmp_path):
    absent = tmp_path / "absent" / ".spend-KILL"
    present = tmp_path / ".spend-KILL"
    present.write_text("")
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    assert kill_file_engaged(str(absent)) is False
    assert kill_file_engaged(str(present)) is True
    assert kill_file_engaged(str(blocker / ".spend-KILL")) is True


# --------------------------------------------------------------------------- #
# Task 2: reserve, with a hash-chained, receipted event log (file mode)
# --------------------------------------------------------------------------- #

import base64
import hashlib
import sqlite3
from contextlib import closing

import szl_dsse

DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64
FLAT = {**PRICE, "usd_per_1m_input_tokens": "0", "usd_per_1m_output_tokens": "0", "max_concurrent": 64}
T0 = 1_798_761_600.0  # 2027-01-01T00:00:00Z


class Clock:
    def __init__(self, now: float = T0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def db(tmp_path):
    return tmp_path / "spend.sqlite3"


@pytest.fixture
def no_kill(tmp_path):
    return str(tmp_path / "no-such-dir" / ".spend-KILL")


def make_policy(no_kill: str, cap: str = "0.010000", providers=None) -> Policy:
    return Policy.from_environ({"A11OY_SPEND_LEDGER_CAP_USD": cap, "SZL_SPEND_KILL_FILE": no_kill,
                                **_providers({"ollama-cloud": PRICE} if providers is None else providers)})


def make_ledger(db, policy, clock, **kwargs) -> "sa.SpendLedger":
    timeout = kwargs.pop("busy_timeout_s", 30.0)
    return sa.SpendLedger(sa.FileConnections(db, busy_timeout_s=timeout), policy, clock=clock, **kwargs)


@pytest.fixture
def unsigned(monkeypatch):
    # No signing key in this runtime: szl_dsse must answer with an honest UNSIGNED envelope.
    monkeypatch.setattr(szl_dsse, "_load_private_key", lambda: None)


@pytest.fixture
def ledger(db, no_kill, clock, unsigned):
    return make_ledger(db, make_policy(no_kill), clock)


def reserve(ledger, op="op-00000001", tokens=(1000, 500), provider="ollama-cloud", digest=DIGEST, **kwargs):
    return ledger.reserve(operation_id=op, payload_digest=digest, provider=provider,
                          max_input_tokens=tokens[0], max_output_tokens=tokens[1], **kwargs)


def rows(db, sql, *args):
    with closing(sqlite3.connect(db)) as connection:
        return connection.execute(sql, args).fetchall()


def events(db):
    return [(kind, json.loads(body)) for kind, body in rows(db, "SELECT kind, body FROM spend_events ORDER BY seq")]


def test_reserve_admits_within_cap(ledger, db, no_kill, clock):
    d = reserve(ledger)
    assert (d.status, d.reason, d.admitted, d.state, d.reserved_usd, d.replayed) == \
        ("ADMITTED", None, True, "RESERVED", "0.001450", False)
    (kind, body), = events(db)
    assert kind == "RESERVE"
    assert (body["schema"], body["seq"], body["kind"], body["prev"], body["at_ms"]) == \
        ("szl.spend_admission.event/v1", 1, "RESERVE", "0" * 64, 1_798_761_600_000)
    data = body["data"]
    assert (data["operation_id"], data["payload_digest"], data["provider"]) == ("op-00000001", DIGEST, "ollama-cloud")
    assert (data["max_input_tokens"], data["max_output_tokens"], data["reserved_micros"]) == (1000, 500, 1450)
    assert (data["cap_micros"], data["exposure_after_micros"]) == (10_000, 1450)
    assert data["expires_at_ms"] == 1_798_761_600_000 + 120_000
    assert data["price"] == PRICE and data["policy_sha256"] == make_policy(no_kill).digest()
    (digest,), = rows(db, "SELECT digest FROM spend_events")
    assert digest == hashlib.sha256(szl_dsse.canonical_json(body)).hexdigest() == d.receipt["digest"]
    assert d.receipt["seq"] == 1
    v = ledger.verify()
    assert (v["chain_intact"], v["totals_consistent"], v["events"], v["head"]) == (True, True, 1, digest)
    s = ledger.status()
    assert (s["database"], s["reserved_usd"], s["charged_usd"], s["headroom_usd"], s["open_reservations"]) == \
        ("PRESENT", "0.001450", "0.000000", "0.008550", 1)
    assert json.loads(json.dumps(d.to_dict()))["status"] == "ADMITTED"


def test_explicit_deadline_is_honoured(ledger, db):
    reserve(ledger, deadline_seconds=30)
    assert events(db)[0][1]["data"]["expires_at_ms"] == 1_798_761_600_000 + 30_000


def test_default_policy_refuses_everything(db, no_kill, clock, unsigned):
    led = make_ledger(db, Policy.from_environ({"SZL_SPEND_KILL_FILE": no_kill}), clock)
    d = reserve(led)
    assert (d.status, d.reason, d.admitted) == ("REFUSED", "PROVIDER_NOT_PRICED", False)
    assert not db.exists()


def test_zero_cap_refuses_a_priced_call(db, no_kill, clock, unsigned):
    d = reserve(make_ledger(db, make_policy(no_kill, cap="0"), clock))
    assert (d.status, d.reason) == ("REFUSED", "CAP_EXCEEDED")
    assert not db.exists()


def test_invalid_policy_refuses_everything(db, no_kill, clock, unsigned):
    policy = Policy.from_environ({"A11OY_SPEND_LEDGER_PROVIDERS": "not json", "SZL_SPEND_KILL_FILE": no_kill})
    led = make_ledger(db, policy, clock)
    assert (reserve(led).status, reserve(led).reason) == ("REFUSED", "SPEND_POLICY_INVALID")
    assert led.status()["policy_valid"] is False
    assert not db.exists()


def test_cap_counts_open_reservations(db, no_kill, clock, unsigned):
    led = make_ledger(db, make_policy(no_kill, cap="0.003", providers={"ollama-cloud": FLAT}), clock)
    got = [reserve(led, op=f"op-0000000{i}", tokens=(0, 0)) for i in range(4)]
    assert [(d.status, d.reason) for d in got] == [("ADMITTED", None)] * 3 + [("REFUSED", "CAP_EXCEEDED")]
    assert (led.status()["reserved_usd"], led.status()["headroom_usd"]) == ("0.003000", "0.000000")
    assert len(events(db)) == 3


def test_concurrency_limit_per_provider(db, no_kill, clock, unsigned):
    led = make_ledger(db, make_policy(no_kill, providers={"ollama-cloud": PRICE, "other-cloud": PRICE}), clock)
    got = [reserve(led, op=f"op-0000000{i}") for i in range(3)]
    assert [(d.status, d.reason) for d in got] == \
        [("ADMITTED", None), ("ADMITTED", None), ("REFUSED", "PROVIDER_CONCURRENCY_FULL")]
    assert reserve(led, op="op-00000009", provider="other-cloud").status == "ADMITTED"


def test_kill_file_refuses_new_reservations(db, tmp_path, clock, unsigned):
    kill = tmp_path / ".spend-KILL"
    led = make_ledger(db, make_policy(str(kill)), clock)
    assert reserve(led).status == "ADMITTED"
    kill.write_text("")
    d = reserve(led, op="op-00000002")
    assert (d.status, d.reason) == ("REFUSED", "KILL_FILE_ENGAGED")
    assert len(events(db)) == 1 and led.status()["kill_file_engaged"] is True
    db.unlink()
    assert reserve(led, op="op-00000003").reason == "KILL_FILE_ENGAGED" and not db.exists()


@pytest.mark.parametrize("op", ["op-00000001", "op-00000002"], ids=["replay", "new"])
def test_stop_during_writer_wait(db, tmp_path, clock, unsigned, op):
    from concurrent.futures import ThreadPoolExecutor

    kill = tmp_path / ".spend-KILL"
    policy = make_policy(str(kill))
    led = make_ledger(db, policy, clock)
    assert reserve(led).admitted
    before = events(db)
    reserved = led.status()["reserved_usd"]
    started = threading.Event()

    def trace(sql):
        if sql.strip().lower() == "begin immediate":
            started.set()

    class TracedConnections(sa.FileConnections):
        @contextlib.contextmanager
        def open(self, write):
            with super().open(write) as connection:
                if write:
                    connection.set_trace_callback(trace)
                yield connection

    waiting = sa.SpendLedger(TracedConnections(db, busy_timeout_s=10), policy, clock=clock)
    with closing(sqlite3.connect(db)) as writer, ThreadPoolExecutor(max_workers=1) as pool:
        writer.execute("BEGIN IMMEDIATE")
        try:
            pending = pool.submit(reserve, waiting, op=op)
            assert started.wait(5), "reserve never attempted to acquire the writer lock"
            assert not pending.done()
            kill.touch()
        finally:
            writer.rollback()
        result = pending.result(timeout=10)

    assert (result.status, result.reason) == ("REFUSED", "KILL_FILE_ENGAGED")
    assert not result.admitted and not result.replayed and result.receipt is None
    assert events(db) == before
    assert led.status()["reserved_usd"] == reserved


def test_observe_epoch_on_local_file_is_read_only(ledger, db):
    assert reserve(ledger).admitted
    before = events(db)
    boot = ledger.observe_epoch()
    assert boot.status == "RECORDED" and boot.detail["epoch"] is None
    assert not boot.detail["held"] and events(db) == before


def call_slot(ledger, timeout_ms=30_000, **kwargs):
    return ledger.reserve_for_call(
        operation_id="op-00000001", payload_digest=DIGEST, provider="ollama-cloud",
        max_input_tokens=1000, max_output_tokens=500, call_timeout_ms=timeout_ms, **kwargs)


def test_reservation_replay_cannot_start_or_release_someone_elses_call(ledger, db):
    first = call_slot(ledger)
    assert first.admitted and first.state == sa.RESERVED and first.replayed is False
    duplicate = call_slot(ledger)
    assert (duplicate.status, duplicate.reason, duplicate.replayed) == (
        sa.REFUSED, "RESERVATION_REPLAYED", True)
    assert not duplicate.admitted
    assert totals(db) == (0, 1450) and len(events(db)) == 1
    assert ledger.commit(operation_id=first.operation_id, input_tokens=500, output_tokens=250).state == sa.COMMITTED
    assert call_slot(ledger).reason == "OPERATION_ALREADY_CLOSED"


def test_call_slot_race_only_one_winner(ledger, db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    start = Barrier(16)

    def attempt(_):
        start.wait(timeout=60)
        return call_slot(ledger)

    with ThreadPoolExecutor(max_workers=16) as pool:
        replies = list(pool.map(attempt, range(16)))
    assert sum(reply.admitted for reply in replies) == 1
    assert sum(reply.reason == "RESERVATION_REPLAYED" for reply in replies) == 15
    assert totals(db) == (0, 1450) and len(events(db)) == 1


@pytest.mark.parametrize("bad", [None, True, 0, -1, 10.0, "1"])
def test_invalid_timeout_never_reserves(ledger, db, bad):
    assert call_slot(ledger, bad).reason == "INPUT_INVALID"
    assert not db.exists()


def test_timeout_requires_strict_slack(ledger, db):
    assert call_slot(ledger, 1000, deadline_seconds=1).reason == "CALL_TIMEOUT_EXCEEDS_HOLD"
    assert not db.exists()
    assert call_slot(ledger, 999, deadline_seconds=1).admitted


def test_call_slot_timeout_after_slow_reserve(ledger, clock, db, monkeypatch):
    reserve_once = ledger.reserve

    def delayed(**kwargs):
        result = reserve_once(**kwargs)
        clock.advance(90)
        return result

    monkeypatch.setattr(ledger, "reserve", delayed)
    result = call_slot(ledger)
    assert (result.status, result.reason, result.state) == (
        sa.REFUSED, "CALL_WINDOW_ELAPSED", sa.REFUNDED)
    assert totals(db) == (0, 0)
    assert ledger.verify()["chain_intact"]


def test_no_late_refund_for_expired_call_slot(ledger, clock, db, monkeypatch):
    reserve_once = ledger.reserve

    def delayed(**kwargs):
        result = reserve_once(**kwargs)
        clock.advance(121)
        return result

    monkeypatch.setattr(ledger, "reserve", delayed)
    result = call_slot(ledger)
    assert not result.admitted and result.state == sa.EXPIRED
    assert totals(db) == (1450, 0)


def test_kill_during_commit_blocks_call_and_releases_fresh_hold(db, tmp_path, clock, unsigned, monkeypatch):
    kill = tmp_path / "stop"
    ledger = make_ledger(db, make_policy(str(kill)), clock)
    reserve_once = ledger.reserve

    def stopped(**kwargs):
        result = reserve_once(**kwargs)
        kill.touch()
        return result

    monkeypatch.setattr(ledger, "reserve", stopped)
    result = call_slot(ledger)
    assert result.reason == "KILL_FILE_ENGAGED" and not result.admitted
    assert totals(db) == (0, 0)


def test_unsuccessful_reservation_is_propagated(db, no_kill, clock, unsigned):
    ledger = make_ledger(db, make_policy(no_kill, cap="0"), clock)
    assert call_slot(ledger).reason == "CAP_EXCEEDED"
    assert not db.exists()


@pytest.mark.parametrize("change", [
    {"state": sa.COMMITTED}, {"operation_id": "op-other-id"}, {"replayed": None},
    {"detail": {}}, {"detail": {"provider": "ollama-cloud", "expires_at_ms": True}},
    {"detail": {"provider": "another-cloud", "expires_at_ms": 9_999_999_999_999}},
])
def test_call_slot_mismatches_never_release_another_hold(ledger, db, monkeypatch, change):
    from dataclasses import replace

    first = reserve(ledger)
    monkeypatch.setattr(ledger, "reserve", lambda **kwargs: replace(first, **change))
    decision = call_slot(ledger)
    assert (decision.status, decision.reason) == (sa.UNAVAILABLE, "RESERVATION_MISMATCH")
    assert totals(db) == (0, 1450) and len(events(db)) == 1


def test_call_slot_failed_refund_stays_unavailable(ledger, db, clock, monkeypatch):
    reserve_once = ledger.reserve

    def delayed(**kwargs):
        result = reserve_once(**kwargs)
        clock.advance(90)
        return result

    monkeypatch.setattr(ledger, "reserve", delayed)
    monkeypatch.setattr(ledger, "refund", lambda **kwargs: sa.Decision(sa.UNAVAILABLE, "STORE_BUSY"))
    decision = call_slot(ledger)
    assert (decision.status, decision.reason) == (sa.UNAVAILABLE, "STORE_BUSY")
    assert totals(db) == (0, 1450)
    clock.advance(31)
    assert ledger.expire_due().detail["expired"] == 1
    assert totals(db) == (1450, 0)


def test_replay_returns_the_same_reservation(ledger, db):
    first, again = reserve(ledger), reserve(ledger)
    assert (again.status, again.replayed, again.reserved_usd) == ("ADMITTED", True, "0.001450")
    assert again.receipt == first.receipt
    assert len(events(db)) == 1 and ledger.status()["reserved_usd"] == "0.001450"


@pytest.mark.parametrize("change", [{"digest": OTHER_DIGEST}, {"tokens": (1000, 501)}, {"provider": "other-cloud"}])
def test_reuse_with_other_payload_conflicts(db, no_kill, clock, unsigned, change):
    led = make_ledger(db, make_policy(no_kill, providers={"ollama-cloud": PRICE, "other-cloud": PRICE}), clock)
    reserve(led)
    d = reserve(led, **change)
    assert (d.status, d.reason) == ("REFUSED", "OPERATION_REUSE_CONFLICT")
    assert len(events(db)) == 1


@pytest.mark.parametrize("kwargs", [
    {"op": "op-0001"}, {"op": "op 00000001"}, {"op": "-op-00000001"}, {"op": "x" * 129},
    {"digest": "A" * 64}, {"digest": "a" * 63}, {"tokens": (True, 1)}, {"tokens": (-1, 1)},
    {"tokens": (1, 10_000_001)}, {"tokens": (1.0, 1)}, {"deadline_seconds": 0}, {"deadline_seconds": 121},
    {"deadline_seconds": True}, {"provider": 7},
], ids=["short-id", "space-id", "dash-first", "long-id", "upper-digest", "short-digest", "bool-tokens",
        "negative-tokens", "too-many-tokens", "float-tokens", "deadline-0", "deadline-121",
        "deadline-bool", "provider-int"])
def test_invalid_input_is_refused_before_storage(ledger, db, kwargs):
    d = reserve(ledger, **kwargs)
    assert (d.status, d.reason, d.admitted) == ("REFUSED", "INPUT_INVALID", False)
    assert not db.exists()


def stored_envelope(db, seq=1):
    (text,), = rows(db, "SELECT envelope FROM spend_events WHERE seq = ?", seq)
    return json.loads(text)


def test_receipt_unsigned_without_key(ledger, db):
    d = reserve(ledger)
    env = stored_envelope(db)
    assert env["signed"] is False and env["signatures"] == [] and "UNSIGNED" in env["honesty"]
    assert "signing failed" not in env["honesty"]  # szl_dsse's own no-key answer, not the fallback
    assert env["payloadType"] == "application/vnd.szl.spend-admission.event.v1+json"
    assert json.loads(base64.b64decode(env["payload"])) == events(db)[0][1]
    assert d.receipt["signed"] is False
    v = ledger.verify()
    assert (v["signed_events"], v["unsigned_events"], v["signatures_verified"]) == (0, 1, 0)


def test_receipt_signed_by_a_real_key(db, no_kill, clock):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())

    def signer(body):
        payload = szl_dsse.canonical_json(body)
        sig = key.sign(szl_dsse.pae(sa.EVENT_PAYLOAD_TYPE, payload), ec.ECDSA(hashes.SHA256()))
        return {"payloadType": sa.EVENT_PAYLOAD_TYPE, "payload": base64.b64encode(payload).decode(),
                "signatures": [{"keyid": "test-only", "sig": base64.b64encode(sig).decode()}], "signed": True}

    led = make_ledger(db, make_policy(no_kill), clock, signer=signer)
    d = reserve(led)
    env = stored_envelope(db)
    key.public_key().verify(base64.b64decode(env["signatures"][0]["sig"]),
                            szl_dsse.pae(env["payloadType"], base64.b64decode(env["payload"])),
                            ec.ECDSA(hashes.SHA256()))
    assert json.loads(base64.b64decode(env["payload"])) == events(db)[0][1]
    assert d.receipt["signed"] is True
    v = led.verify()
    # A signature by a key outside the trust ring is present, not verified.
    assert (v["signed_events"], v["unsigned_events"], v["signatures_verified"]) == (1, 0, 0)


def test_signer_failure_is_stored_unsigned(db, no_kill, clock):
    def broken(body):
        raise RuntimeError("hsm offline at 10.0.0.7")

    d = reserve(make_ledger(db, make_policy(no_kill), clock, signer=broken))
    env = stored_envelope(db)
    assert d.status == "ADMITTED" and env["signed"] is False and env["signatures"] == []
    assert env["honesty"].startswith("UNSIGNED — signing failed (RuntimeError)")
    assert "10.0.0.7" not in env["honesty"]
    assert json.loads(base64.b64decode(env["payload"])) == events(db)[0][1]


@pytest.mark.parametrize("tamper,chain,totals", [
    ("UPDATE spend_events SET body = replace(body, '\"reserved_micros\":1450', '\"reserved_micros\":1451') "
     "WHERE seq = 2", False, True),
    ("UPDATE spend_totals SET reserved_micros = reserved_micros - 1", True, False),
    ("UPDATE spend_reservations SET reserved_micros = 1 WHERE operation_id = 'op-00000002'", True, False),
    ("DELETE FROM spend_events WHERE seq = 2", False, True),
], ids=["event-body", "totals-row", "reservation-row", "deleted-event"])
def test_tamper_breaks_the_chain(db, no_kill, clock, unsigned, tamper, chain, totals):
    led = make_ledger(db, make_policy(no_kill, providers={"ollama-cloud": {**PRICE, "max_concurrent": 64}}), clock)
    for i in range(3):
        assert reserve(led, op=f"op-0000000{i}").admitted
    assert led.verify()["chain_intact"] is True
    with closing(sqlite3.connect(db)) as connection:
        connection.execute(tamper)
        connection.commit()
    v = led.verify()
    assert (v["chain_intact"], v["totals_consistent"]) == (chain, totals)
    assert v["problems"]


def test_read_paths_never_write_or_sign(db, no_kill, clock, unsigned):
    def forbidden(body):
        raise AssertionError("a read path called the signer")

    reader = make_ledger(db, make_policy(no_kill), clock, signer=forbidden)
    assert reader.status()["database"] == "ABSENT" and reader.verify()["events"] == 0
    assert not db.exists()
    assert reserve(make_ledger(db, make_policy(no_kill), clock)).admitted
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    assert reader.status()["available"] is True and reader.verify()["chain_intact"] is True
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_canonical_json_matches_dsse():
    sample = {"b": [1, "é", None, {"z": True}], "a": {"y": 2, "x": "\u2014"}}
    assert sa.canonical_json(sample) == szl_dsse.canonical_json(sample)


def test_busy_database_is_unavailable_not_raised(db, no_kill, clock, unsigned):
    assert reserve(make_ledger(db, make_policy(no_kill), clock)).admitted
    led = make_ledger(db, make_policy(no_kill), clock, busy_timeout_s=0.2)
    blocker = sqlite3.connect(db)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        d = reserve(led, op="op-00000002")
        assert (d.status, d.reason, d.admitted) == ("UNAVAILABLE", "SPEND_LEDGER_BUSY", False)
    finally:
        blocker.rollback()
        blocker.close()
    assert reserve(led, op="op-00000002").admitted


def test_corrupt_database_is_unavailable(db, no_kill, clock, unsigned):
    db.write_bytes(b"this is not a database\n" * 64)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    led = make_ledger(db, make_policy(no_kill), clock)
    d = reserve(led)
    assert (d.status, d.reason) == ("UNAVAILABLE", "SPEND_LEDGER_DB_ERROR")
    s = led.status()
    assert (s["available"], s["reason"]) == (False, "SPEND_LEDGER_DB_ERROR")
    boot = led.observe_epoch()
    assert (boot.status, boot.reason) == ("UNAVAILABLE", s["reason"])
    assert led.verify()["chain_intact"] is False
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_foreign_schema_is_unavailable(db, no_kill, clock, unsigned):
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("CREATE TABLE spend_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO spend_meta VALUES ('schema', 'szl.spend_admission/v0')")
        connection.commit()
    d = reserve(make_ledger(db, make_policy(no_kill), clock))
    assert (d.status, d.reason) == ("UNAVAILABLE", "SPEND_SCHEMA_MISMATCH")


# --------------------------------------------------------------------------- #
# Task 3: close a reservation: commit, refund, abandon, expire; races
# --------------------------------------------------------------------------- #

import multiprocessing
import threading
from collections import Counter
from pathlib import Path

WIDE = {**PRICE, "max_concurrent": 64}


def reservation(db, op="op-00000001"):
    (row,) = rows(db, "SELECT state, reserved_micros, charged_micros, input_tokens, output_tokens"
                      " FROM spend_reservations WHERE operation_id = ?", op)
    return row


def totals(db):
    (row,) = rows(db, "SELECT charged_micros, reserved_micros FROM spend_totals")
    return row


def commit(ledger, op="op-00000001", tokens=(200, 100)):
    return ledger.commit(operation_id=op, input_tokens=tokens[0], output_tokens=tokens[1])


def test_commit_charges_actual_and_returns_the_rest(ledger, db):
    reserve(ledger)
    d = commit(ledger)
    assert (d.status, d.reason, d.state, d.reserved_usd, d.charged_usd, d.replayed) == \
        ("RECORDED", None, "COMMITTED", "0.001450", "0.001090", False)
    assert totals(db) == (1090, 0)
    assert reservation(db) == ("COMMITTED", 1450, 1090, 200, 100)
    (_, first), (kind, body) = events(db)
    assert (kind, body["seq"], d.receipt["seq"]) == ("COMMIT", 2, 2)
    assert body["prev"] == hashlib.sha256(szl_dsse.canonical_json(first)).hexdigest()
    assert body["data"] == {"operation_id": "op-00000001", "reserved_micros": 1450, "charged_micros": 1090,
                            "input_tokens": 200, "output_tokens": 100, "overrun": False, "price": PRICE}
    s = ledger.status()
    assert (s["charged_usd"], s["reserved_usd"], s["headroom_usd"], s["open_reservations"]) == \
        ("0.001090", "0.000000", "0.008910", 0)
    v = ledger.verify()
    assert (v["chain_intact"], v["totals_consistent"], v["events"]) == (True, True, 2)


def test_overrun_is_charged_and_flagged(ledger, db):
    reserve(ledger)
    d = commit(ledger, tokens=(5000, 500))
    assert (d.status, d.charged_usd, d.detail["overrun"]) == ("RECORDED", "0.002050", True)
    assert events(db)[-1][1]["data"]["overrun"] is True
    assert totals(db) == (2050, 0)
    assert ledger.status()["headroom_usd"] == "0.007950"


def test_overrun_past_the_cap_is_still_recorded(db, no_kill, clock, unsigned):
    led = make_ledger(db, make_policy(no_kill, cap="0.0015"), clock)
    reserve(led)
    assert commit(led, tokens=(5000, 500)).charged_usd == "0.002050"
    assert led.status()["headroom_usd"] == "-0.000550"
    assert reserve(led, op="op-00000002", tokens=(0, 0)).reason == "CAP_EXCEEDED"
    assert led.verify()["totals_consistent"] is True


def test_refund_charges_nothing_and_frees_the_slot(ledger, db):
    reserve(ledger), reserve(ledger, op="op-00000002")
    assert reserve(ledger, op="op-00000003").reason == "PROVIDER_CONCURRENCY_FULL"
    d = ledger.refund(operation_id="op-00000001", reason="provider unreachable")
    assert (d.status, d.state, d.reserved_usd, d.charged_usd) == ("RECORDED", "REFUNDED", "0.001450", "0.000000")
    assert events(db)[-1] == ("REFUND", events(db)[-1][1])
    assert events(db)[-1][1]["data"] == {"operation_id": "op-00000001", "reserved_micros": 1450,
                                         "charged_micros": 0, "reason": "provider unreachable"}
    assert totals(db) == (0, 1450)
    assert reserve(ledger, op="op-00000003").admitted


def test_abandon_charges_the_full_reservation(ledger, db):
    reserve(ledger)
    d = ledger.abandon(operation_id="op-00000001", reason="worker lost the response")
    assert (d.status, d.state, d.charged_usd) == ("RECORDED", "ABANDONED", "0.001450")
    assert events(db)[-1][0] == "ABANDON" and totals(db) == (1450, 0)
    assert reservation(db)[:3] == ("ABANDONED", 1450, 1450)


def test_expired_reservation_is_charged_in_full(ledger, db, clock):
    reserve(ledger), reserve(ledger, op="op-00000002")
    assert reserve(ledger, op="op-00000003").reason == "PROVIDER_CONCURRENCY_FULL"
    clock.advance(120)
    s = ledger.status()
    assert (s["open_reservations"], s["overdue_reservations"], s["reserved_usd"]) == (0, 2, "0.002900")
    assert reserve(ledger, op="op-00000003").admitted
    d = ledger.expire_due()
    assert (d.status, d.state, d.detail["expired"], d.charged_usd) == ("RECORDED", "EXPIRED", 2, "0.002900")
    assert [kind for kind, _ in events(db)] == ["RESERVE", "RESERVE", "RESERVE", "EXPIRE", "EXPIRE"]
    assert events(db)[-1][1]["data"]["trigger"] == "EXPIRE_DUE"
    assert totals(db) == (2900, 1450)
    late = commit(ledger)
    assert (late.status, late.reason, late.state) == ("REFUSED", "OPERATION_EXPIRED", "EXPIRED")
    assert totals(db) == (2900, 1450) and len(events(db)) == 5
    assert ledger.expire_due().detail["expired"] == 0 and len(events(db)) == 5
    assert ledger.verify()["totals_consistent"] is True


def test_expire_due_honours_its_limit(db, no_kill, clock, unsigned):
    led = make_ledger(db, make_policy(no_kill, providers={"ollama-cloud": WIDE}), clock)
    for i in range(5):
        reserve(led, op=f"op-0000000{i}")
    clock.advance(121)
    assert [led.expire_due(limit=2).detail["expired"] for _ in range(4)] == [2, 2, 1, 0]


@pytest.mark.parametrize("late", ["commit", "refund", "abandon", "reserve"])
def test_late_report_expires_the_row_first(ledger, db, clock, late):
    reserve(ledger)
    clock.advance(121)
    d = commit(ledger) if late == "commit" else reserve(ledger) if late == "reserve" else \
        getattr(ledger, late)(operation_id="op-00000001", reason="late")
    assert (d.status, d.reason, d.state, d.charged_usd) == ("REFUSED", "OPERATION_EXPIRED", "EXPIRED", "0.001450")
    assert [kind for kind, _ in events(db)] == ["RESERVE", "EXPIRE"]
    assert events(db)[-1][1]["data"]["trigger"] == late.upper()
    assert totals(db) == (1450, 0) and ledger.verify()["totals_consistent"] is True


def test_commit_replay_and_conflict(ledger, db):
    reserve(ledger)
    first, again = commit(ledger), commit(ledger)
    assert (again.status, again.replayed, again.charged_usd, again.receipt) == \
        ("RECORDED", True, "0.001090", first.receipt)
    other = commit(ledger, tokens=(201, 100))
    assert (other.status, other.reason) == ("REFUSED", "OPERATION_REUSE_CONFLICT")
    assert commit(ledger, op="op-00000009").reason == "OPERATION_UNKNOWN"
    closed = ledger.refund(operation_id="op-00000001", reason="never mind")
    assert (closed.reason, closed.state) == ("OPERATION_ALREADY_CLOSED", "COMMITTED")
    assert len(events(db)) == 2 and totals(db) == (1090, 0)


@pytest.mark.parametrize("close", ["refund", "abandon"])
def test_refund_and_abandon_replay_by_reason(ledger, db, close):
    reserve(ledger)
    first = getattr(ledger, close)(operation_id="op-00000001", reason="provider unreachable")
    again = getattr(ledger, close)(operation_id="op-00000001", reason="provider unreachable")
    assert (again.status, again.replayed, again.receipt) == ("RECORDED", True, first.receipt)
    other = getattr(ledger, close)(operation_id="op-00000001", reason="something else")
    assert other.reason == "OPERATION_REUSE_CONFLICT"
    assert commit(ledger).reason == "OPERATION_ALREADY_CLOSED"
    assert len(events(db)) == 2


def test_closing_on_an_absent_ledger_writes_nothing(ledger, db):
    assert commit(ledger).reason == "OPERATION_UNKNOWN"
    assert ledger.abandon(operation_id="op-00000001", reason="x").reason == "OPERATION_UNKNOWN"
    d = ledger.expire_due()
    assert (d.status, d.detail["expired"]) == ("RECORDED", 0)
    assert not db.exists()


@pytest.mark.parametrize("call", [
    lambda led: commit(led, tokens=(True, 1)),
    lambda led: commit(led, tokens=(-1, 1)),
    lambda led: commit(led, tokens=(1, 10_000_001)),
    lambda led: commit(led, tokens=(1.0, 1)),
    lambda led: commit(led, op="op 00000001"),
    lambda led: led.refund(operation_id="op-00000001", reason=""),
    lambda led: led.refund(operation_id="op-00000001", reason="x" * 201),
    lambda led: led.refund(operation_id="op-00000001", reason="two\nlines"),
    lambda led: led.abandon(operation_id="op-00000001", reason=7),
    lambda led: led.abandon(operation_id="op-00000001", reason="nul\x00"),
    lambda led: led.expire_due(limit=0),
    lambda led: led.expire_due(limit=True),
    lambda led: led.expire_due(limit=1001),
    lambda led: led.expire_due(limit="5"),
], ids=["bool-tokens", "negative-tokens", "too-many-tokens", "float-tokens", "bad-id", "empty-reason",
        "long-reason", "newline-reason", "int-reason", "nul-reason", "limit-0", "limit-bool", "limit-1001",
        "limit-str"])
def test_invalid_close_input_is_refused(ledger, db, call):
    reserve(ledger)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    d = call(ledger)
    assert (d.status, d.reason) == ("REFUSED", "INPUT_INVALID")
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_closing_works_while_kill_file_engaged(db, tmp_path, clock, unsigned):
    kill = tmp_path / ".spend-KILL"
    led = make_ledger(db, make_policy(str(kill), providers={"ollama-cloud": WIDE}), clock)
    for i in range(1, 5):
        assert reserve(led, op=f"op-0000000{i}").admitted
    kill.write_text("")
    assert reserve(led, op="op-00000009").reason == "KILL_FILE_ENGAGED"
    assert commit(led, op="op-00000001").status == "RECORDED"
    assert led.refund(operation_id="op-00000002", reason="stopped by the kill-file").status == "RECORDED"
    assert led.abandon(operation_id="op-00000003", reason="stopped mid-call").status == "RECORDED"
    clock.advance(121)
    assert led.expire_due().detail["expired"] == 1
    assert [kind for kind, _ in events(db)][-4:] == ["COMMIT", "REFUND", "ABANDON", "EXPIRE"]


@pytest.mark.parametrize("later", [
    {"A11OY_SPEND_LEDGER_PROVIDERS": "not json"},
    {"A11OY_SPEND_LEDGER_PROVIDERS": "{}"},
    {"A11OY_SPEND_LEDGER_CAP_USD": "0"},
], ids=["policy-invalid", "provider-removed", "cap-zero"])
def test_closing_ignores_the_current_policy(db, no_kill, clock, unsigned, later):
    reserve(make_ledger(db, make_policy(no_kill), clock))
    env = {"A11OY_SPEND_LEDGER_CAP_USD": "0.010000", "SZL_SPEND_KILL_FILE": no_kill,
           **_providers({"ollama-cloud": PRICE}), **later}
    d = commit(make_ledger(db, Policy.from_environ(env), clock))
    assert (d.status, d.charged_usd) == ("RECORDED", "0.001090")


def test_commit_uses_the_reservation_time_price(db, no_kill, clock, unsigned):
    reserve(make_ledger(db, make_policy(no_kill), clock))
    pricier = {**PRICE, "usd_per_call": "0.005", "usd_per_1m_input_tokens": "9", "usd_per_1m_output_tokens": "9"}
    d = commit(make_ledger(db, make_policy(no_kill, providers={"ollama-cloud": pricier}), clock))
    assert (d.status, d.charged_usd) == ("RECORDED", "0.001090")
    assert events(db)[-1][1]["data"]["price"] == PRICE


def test_closed_operation_cannot_be_reserved_again(ledger, db):
    reserve(ledger)
    commit(ledger)
    d = reserve(ledger)
    assert (d.status, d.reason, d.state) == ("REFUSED", "OPERATION_ALREADY_CLOSED", "COMMITTED")
    assert totals(db) == (1090, 0) and len(events(db)) == 2


def test_clock_step_back_never_uncharges(ledger, db, clock):
    reserve(ledger)
    clock.advance(121)
    assert ledger.expire_due().detail["expired"] == 1
    clock.advance(-3600 - 121)
    s = ledger.status()
    assert (s["charged_usd"], s["reserved_usd"], s["open_reservations"]) == ("0.001450", "0.000000", 0)
    assert commit(ledger).reason == "OPERATION_EXPIRED"
    assert ledger.expire_due().detail["expired"] == 0
    assert reservation(db)[0] == "EXPIRED" and totals(db) == (1450, 0)


def test_tampered_charge_is_caught_by_the_event_log(ledger, db):
    reserve(ledger)
    commit(ledger)
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("UPDATE spend_reservations SET charged_micros = 1")
        connection.execute("UPDATE spend_totals SET charged_micros = 1")
        connection.commit()
    v = ledger.verify()
    assert (v["chain_intact"], v["totals_consistent"]) == (True, False)
    assert "reservations do not match the event log" in v["problems"]


def _race_reserve(db, kill, barrier, results, index):
    szl_dsse._load_private_key = lambda: None
    led = sa.SpendLedger(sa.FileConnections(Path(db)),
                         make_policy(kill, cap="0.003", providers={"ollama-cloud": FLAT}))
    barrier.wait(timeout=60)
    d = led.reserve(operation_id=f"op-race-{index:04d}", payload_digest=DIGEST, provider="ollama-cloud",
                    max_input_tokens=0, max_output_tokens=0)
    results.put((d.status, d.reason))


def test_processes_race_for_the_last_dollars(db, no_kill, clock, unsigned):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(8), ctx.Queue()
    workers = [ctx.Process(target=_race_reserve, args=(str(db), no_kill, barrier, results, i)) for i in range(8)]
    for process in workers:
        process.start()
    got = Counter(results.get(timeout=120) for _ in workers)
    for process in workers:
        process.join(60)
        assert process.exitcode == 0
    assert got == Counter({("ADMITTED", None): 3, ("REFUSED", "CAP_EXCEEDED"): 5})
    assert totals(db) == (0, 3000)
    v = make_ledger(db, make_policy(no_kill), clock).verify()
    assert (v["chain_intact"], v["totals_consistent"], v["events"]) == (True, True, 3)


def test_threads_race_on_one_operation_id(ledger, db):
    barrier, replies = threading.Barrier(16), []

    def worker():
        barrier.wait(timeout=60)
        replies.append(reserve(ledger))

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert [d.status for d in replies] == ["ADMITTED"] * 16
    assert sorted(d.replayed for d in replies) == [False] + [True] * 15
    assert len({d.receipt["digest"] for d in replies}) == 1
    assert len(events(db)) == 1 and totals(db) == (0, 1450)


# --------------------------------------------------------------------------- #
# Final review: foreign files, refusals on an empty file, one read snapshot
# --------------------------------------------------------------------------- #
import contextlib


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_foreign_database_is_refused_and_left_untouched(db, no_kill, clock, unsigned):
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("CREATE TABLE owners (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        connection.execute("INSERT INTO owners VALUES (1, 'a11oy')")
        connection.commit()
    before = _sha(db)
    led = make_ledger(db, make_policy(no_kill), clock)
    d = reserve(led)
    assert (d.status, d.reason) == ("UNAVAILABLE", "SPEND_SCHEMA_MISMATCH")
    assert commit(led).reason == "SPEND_SCHEMA_MISMATCH"
    status = led.status()
    assert (status["available"], status["reason"]) == (False, "SPEND_SCHEMA_MISMATCH")
    check = led.verify()
    assert (check["chain_intact"], check["problems"]) == (False, ["SPEND_SCHEMA_MISMATCH"])
    assert _sha(db) == before
    assert rows(db, "SELECT name FROM sqlite_master") == [("owners",)]


def test_refusals_on_an_empty_file_write_nothing(db, no_kill, clock, unsigned):
    db.write_bytes(b"")
    led = make_ledger(db, make_policy(no_kill), clock)
    assert commit(led).reason == "OPERATION_UNKNOWN"
    assert led.refund(operation_id="op-00000001", reason="caller gave up").reason == "OPERATION_UNKNOWN"
    assert led.rearm(operator_id="operator-1", reason="nothing is held").reason == "NOT_HELD"
    assert db.read_bytes() == b""
    assert reserve(led).admitted  # an empty file is still a fresh ledger
    assert [kind for kind, _ in events(db)] == ["RESERVE"]


class _Proxy:
    def __init__(self, connection, owner):
        self._connection, self._owner = connection, owner

    def execute(self, sql, *args):
        owner = self._owner
        if not owner.fired and sql.startswith(owner.prefix):
            owner.fired = True
            owner.thread = threading.Thread(target=owner.writer)
            owner.thread.start()
            # Without one read transaction the write commits here, mid-read.
            owner.thread.join(0.5)
        return self._connection.execute(sql, *args)


class _HookedConnections(sa.FileConnections):
    """Starts a concurrent reserve just before one chosen read statement."""

    def __init__(self, path, prefix, writer):
        super().__init__(path)
        self.prefix, self.writer, self.fired, self.thread = prefix, writer, False, None

    @contextlib.contextmanager
    def open(self, write):
        with super().open(write) as connection:
            yield connection if write else _Proxy(connection, self)


@pytest.mark.parametrize("method,prefix", [
    ("verify", "SELECT COALESCE(SUM(CASE WHEN state"),
    ("verify", "SELECT COALESCE(SUM(charged_micros), 0) FROM spend_adjustments"),
    ("status", "SELECT COALESCE(SUM(expires_at_ms > ?)"),
])
def test_reads_see_one_snapshot_while_a_write_lands(db, no_kill, clock, unsigned, method, prefix):
    policy = make_policy(no_kill, cap="1", providers={"ollama-cloud": {**PRICE, "max_concurrent": 64}})
    writer = make_ledger(db, policy, clock)
    ops = iter(f"op-{n:08d}" for n in range(1, 100))
    landed = []

    def concurrent_reserve():
        landed.append(reserve(writer, next(ops)))

    for _ in range(3):
        concurrent_reserve()
    hooked = _HookedConnections(db, prefix, concurrent_reserve)
    out = getattr(sa.SpendLedger(hooked, policy, clock=clock), method)()
    hooked.thread.join(60)
    assert hooked.fired and [d.status for d in landed] == ["ADMITTED"] * 4
    if method == "verify":
        assert (out["chain_intact"], out["totals_consistent"], out["problems"]) == (True, True, [])
    else:
        assert int(Decimal(out["reserved_usd"]) * 1_000_000) == 1450 * out["open_reservations"]
