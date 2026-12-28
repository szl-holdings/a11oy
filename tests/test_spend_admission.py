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
    assert led.verify()["chain_intact"] is False
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_foreign_schema_is_unavailable(db, no_kill, clock, unsigned):
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("CREATE TABLE spend_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO spend_meta VALUES ('schema', 'szl.spend_admission/v0')")
        connection.commit()
    d = reserve(make_ledger(db, make_policy(no_kill), clock))
    assert (d.status, d.reason) == ("UNAVAILABLE", "SPEND_SCHEMA_MISMATCH")
