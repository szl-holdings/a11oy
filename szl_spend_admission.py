#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Governance: durable spend admission for paid model calls.

Decision record: docs/adr/ADR-0020-spend-admission-ledger.md.

A paid call reserves its worst-case cost before it runs. Afterwards it commits
the actual cost from the provider's token counts, is refunded when the
provider was never reached, or is abandoned (charged in full) when the outcome
is unknown. A reservation that is never closed expires at its deadline and is
charged in full. The cap counts committed spend plus everything still
reserved, so racing callers cannot overrun it.

Status: ROADMAP in production. Nothing imports this module, it serves no
route, and a11oy_state_store does not list its store yet, so the /ask fan-out
in a11oy_v4_agent stays BLOCKED. Prices and the cap are the operator's: the
default cap is $0 and no provider is priced, so every reservation is refused.
"""
import hashlib
import json
import os
import re
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from types import MappingProxyType
from typing import Any, Mapping, Optional

CAP_ENV = "A11OY_SPEND_LEDGER_CAP_USD"
PROVIDERS_ENV = "A11OY_SPEND_LEDGER_PROVIDERS"
DB_ENV = "A11OY_SPEND_LEDGER_DB"
# The same emergency stop szl_spend_cap honours, so one file stops both.
KILL_FILE_ENV = "SZL_SPEND_KILL_FILE"
DEFAULT_KILL_FILE = "/opt/alloyscape/.spend-KILL"

MICROS = 1_000_000
MAX_USD = Decimal(1_000_000)
MAX_PROVIDERS = 64
MAX_PROVIDERS_BYTES = 16384
POLICY_INVALID = "SPEND_POLICY_INVALID"

_USD = re.compile(r"(0|[1-9][0-9]{0,6})(\.[0-9]{1,6})?")
_PROVIDER = re.compile(r"[a-z0-9][a-z0-9._:-]{0,63}")
_PRICE_FIELDS = ("usd_per_call", "usd_per_1m_input_tokens", "usd_per_1m_output_tokens")
_PRICE_KEYS = frozenset(_PRICE_FIELDS + ("max_concurrent", "max_call_seconds"))


def canonical_json(value: Any) -> bytes:
    """Byte-identical to szl_dsse.canonical_json, so a receipt's payload is the digest preimage."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def parse_usd(text: str) -> Decimal:
    """An exact, unsigned decimal string with at most 6 places, up to 1,000,000.

    Floats and exponents are refused: a price must mean exactly what it says.
    """
    if not isinstance(text, str) or not _USD.fullmatch(text):
        raise ValueError("USD amount must be a plain decimal string with at most 6 places")
    value = Decimal(text)
    if value > MAX_USD:
        raise ValueError("USD amount above 1,000,000")
    return value


def usd_text(micros: int) -> str:
    return format(Decimal(micros) / MICROS, ".6f")


def kill_file_engaged(path: str) -> bool:
    """Only a definite "not found" counts as disengaged; any other error fails closed."""
    try:
        os.stat(path)
    except FileNotFoundError:
        return False
    except (OSError, TypeError, ValueError):
        return True
    return True


def _whole(value: Decimal, rounding: str) -> int:
    with localcontext() as context:
        context.prec = 60
        return int(value.to_integral_value(rounding=rounding))


@dataclass(frozen=True)
class Price:
    """One provider's operator-set price and limits."""

    usd_per_call: Decimal
    usd_per_1m_input_tokens: Decimal
    usd_per_1m_output_tokens: Decimal
    max_concurrent: int
    max_call_seconds: int

    def cost_micros(self, input_tokens: int, output_tokens: int) -> int:
        # USD per 1M tokens times tokens is already micro-USD. Round up: an
        # under-count is the failure that lets spend pass the cap.
        with localcontext() as context:
            context.prec = 60
            exact = (self.usd_per_call * MICROS
                     + self.usd_per_1m_input_tokens * input_tokens
                     + self.usd_per_1m_output_tokens * output_tokens)
        return _whole(exact, ROUND_CEILING)

    def to_json(self) -> dict[str, Any]:
        return {"usd_per_call": str(self.usd_per_call),
                "usd_per_1m_input_tokens": str(self.usd_per_1m_input_tokens),
                "usd_per_1m_output_tokens": str(self.usd_per_1m_output_tokens),
                "max_concurrent": self.max_concurrent,
                "max_call_seconds": self.max_call_seconds}

    @classmethod
    def from_json(cls, value: Any) -> "Price":
        if type(value) is not dict or set(value) != _PRICE_KEYS:
            raise ValueError("a price needs exactly: " + ", ".join(sorted(_PRICE_KEYS)))
        amounts = [parse_usd(value[name]) for name in _PRICE_FIELDS]
        concurrent, seconds = value["max_concurrent"], value["max_call_seconds"]
        if type(concurrent) is not int or not 1 <= concurrent <= 64:
            raise ValueError("max_concurrent must be an integer from 1 to 64")
        if type(seconds) is not int or not 1 <= seconds <= 3600:
            raise ValueError("max_call_seconds must be an integer from 1 to 3600")
        return cls(*amounts, concurrent, seconds)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # json.loads keeps the last duplicate silently; an operator's earlier entry
    # would vanish without a word.
    out: dict[str, Any] = {}
    for key, item in pairs:
        if key in out:
            raise ValueError("duplicate key in the provider policy")
        out[key] = item
    return out


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a price")


def _parse_providers(raw: Any) -> dict[str, Price]:
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_PROVIDERS_BYTES:
        raise ValueError("provider policy missing or above 16384 bytes")
    value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if type(value) is not dict or len(value) > MAX_PROVIDERS:
        raise ValueError("provider policy must be an object of at most 64 providers")
    providers: dict[str, Price] = {}
    for name, entry in value.items():
        if not _PROVIDER.fullmatch(name):
            raise ValueError("provider names are lowercase [a-z0-9._:-], at most 64 characters")
        providers[name] = Price.from_json(entry)
    return providers


@dataclass(frozen=True)
class Policy:
    """Cap, prices and kill-file, read from the environment. Malformed means refuse all."""

    cap_micros: int
    providers: Mapping[str, Price]
    kill_file: str
    error: Optional[str] = None

    @classmethod
    def from_environ(cls, environ: Optional[Mapping[str, str]] = None) -> "Policy":
        values = os.environ if environ is None else environ
        kill_file = (values.get(KILL_FILE_ENV) or "").strip() or DEFAULT_KILL_FILE
        try:
            cap = parse_usd(values.get(CAP_ENV, "0"))
            providers = _parse_providers(values.get(PROVIDERS_ENV, "{}"))
        except (ValueError, TypeError, RecursionError):
            return cls(0, MappingProxyType({}), kill_file, POLICY_INVALID)
        return cls(_whole(cap * MICROS, ROUND_FLOOR), MappingProxyType(providers), kill_file)

    def digest(self) -> str:
        body = {"cap_micros": self.cap_micros, "error": self.error, "kill_file": self.kill_file,
                "providers": {name: price.to_json() for name, price in self.providers.items()}}
        return hashlib.sha256(canonical_json(body)).hexdigest()
