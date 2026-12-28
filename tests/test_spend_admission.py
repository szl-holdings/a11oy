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
