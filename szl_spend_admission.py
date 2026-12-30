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

a11oy_state_store registers the isolated spend store (ADR-0021). The runtime
does not open this ledger at boot or use it for provider calls. The /ask
fan-out in a11oy_v4_agent stays BLOCKED. The default cap is $0 and no provider
is priced by default, so every reservation is refused under that policy.
"""
import base64
import contextlib
import functools
import hashlib
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterator, Mapping, Optional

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


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #

SCHEMA = "szl.spend_admission/v1"
EVENT_SCHEMA = "szl.spend_admission.event/v1"
EVENT_PAYLOAD_TYPE = "application/vnd.szl.spend-admission.event.v1+json"
# Registered in a11oy_state_store, isolated from the process-wide fence (ADR-0021).
STORE_LABEL = "spend"
GENESIS = "0" * 64
MAX_TOKENS = 10_000_000
MAX_PROBLEMS = 20
MAX_EXPIRE_BATCH = 1000
MAX_REASON = 200
PERSISTENT_ENV = "A11OY_REQUIRE_PERSISTENT_STORAGE"
STATE_STORE_MODE = "STATE_STORE"
# AGENTS.md: never open a database under the /data bucket mount for writing.
BUCKET_MOUNT = Path("/data")
# Mirrors a11oy_state_store CLAIM_CLEAN, CLAIM_FIRST_BOOT, CLAIM_UNCLEAN (pinned by a test).
CLAIM_KINDS = ("CLEAN", "FIRST_BOOT", "UNCLEAN_HANDOVER")

ADMITTED, REFUSED, UNAVAILABLE, RECORDED = "ADMITTED", "REFUSED", "UNAVAILABLE", "RECORDED"
RESERVED, COMMITTED, REFUNDED, ABANDONED, EXPIRED = (
    "RESERVED", "COMMITTED", "REFUNDED", "ABANDONED", "EXPIRED")

_OPERATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CODE = re.compile(r"[A-Z][A-Z0-9_]{2,79}")
_OPERATOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}")

_SCHEMA_SQL = (
    "CREATE TABLE spend_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE spend_totals (id INTEGER PRIMARY KEY CHECK (id = 1),"
    " charged_micros INTEGER NOT NULL CHECK (charged_micros >= 0),"
    " reserved_micros INTEGER NOT NULL CHECK (reserved_micros >= 0))",
    "CREATE TABLE spend_reservations (operation_id TEXT PRIMARY KEY,"
    " payload_digest TEXT NOT NULL, provider TEXT NOT NULL,"
    " max_input_tokens INTEGER NOT NULL, max_output_tokens INTEGER NOT NULL,"
    " price_json TEXT NOT NULL, reserved_micros INTEGER NOT NULL CHECK (reserved_micros >= 0),"
    " state TEXT NOT NULL CHECK (state IN"
    " ('RESERVED', 'COMMITTED', 'REFUNDED', 'ABANDONED', 'EXPIRED')),"
    " charged_micros INTEGER CHECK (charged_micros IS NULL OR charged_micros >= 0),"
    " input_tokens INTEGER, output_tokens INTEGER, created_at_ms INTEGER NOT NULL,"
    " expires_at_ms INTEGER NOT NULL, closed_at_ms INTEGER,"
    " reserve_seq INTEGER NOT NULL, close_seq INTEGER)",
    "CREATE INDEX spend_reservations_open ON spend_reservations (state, provider, expires_at_ms)",
    "CREATE TABLE spend_events (seq INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
    " body TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, envelope TEXT NOT NULL)",
    "CREATE INDEX spend_events_kind ON spend_events (kind, seq)",
    # Charges booked outside a reservation (rearm's unrecorded estimate), keyed by event seq.
    "CREATE TABLE spend_adjustments (seq INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
    " charged_micros INTEGER NOT NULL CHECK (charged_micros >= 0))",
)


class LedgerUnavailable(Exception):
    """The ledger cannot decide. Callers see UNAVAILABLE with this fixed code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Decision:
    """Use reserve_for_call for dispatch. Raw reserve can replay a prior admission."""

    status: str
    reason: Optional[str] = None
    operation_id: Optional[str] = None
    state: Optional[str] = None
    reserved_usd: Optional[str] = None
    charged_usd: Optional[str] = None
    replayed: bool = False
    receipt: Optional[dict[str, Any]] = None
    detail: Mapping[str, Any] = field(default_factory=dict)

    @property
    def admitted(self) -> bool:
        return self.status == ADMITTED

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "reason": self.reason, "operation_id": self.operation_id,
                "state": self.state, "reserved_usd": self.reserved_usd,
                "charged_usd": self.charged_usd, "replayed": self.replayed,
                "receipt": dict(self.receipt) if self.receipt else None,
                "detail": dict(self.detail)}


class _Refused(Exception):
    """Inside a write: answer with this decision. Rolled back unless keep is set."""

    def __init__(self, decision: Decision, keep: bool = False):
        super().__init__(decision.reason)
        self.decision = decision
        self.keep = keep


def _safe_operation(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and _OPERATION.fullmatch(value) else None


def _valid_tokens(value: Any) -> bool:
    return type(value) is int and 0 <= value <= MAX_TOKENS


def _valid_reason(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= MAX_REASON and value.isprintable()


def _expired(row: sqlite3.Row) -> Decision:
    held = int(row["reserved_micros"])
    return Decision(REFUSED, "OPERATION_EXPIRED", row["operation_id"], EXPIRED, usd_text(held),
                    usd_text(held if row["charged_micros"] is None else row["charged_micros"]))


def _is_busy(error: BaseException) -> bool:
    name = getattr(error, "sqlite_errorname", "") or ""
    return name in ("SQLITE_BUSY", "SQLITE_LOCKED") or "locked" in str(error).lower()


def _error_code(error: BaseException) -> str:
    if isinstance(error, LedgerUnavailable):
        return error.code
    if isinstance(error, sqlite3.OperationalError) and _is_busy(error):
        return "SPEND_LEDGER_BUSY"
    if isinstance(error, sqlite3.Error):
        return "SPEND_LEDGER_DB_ERROR"
    code = getattr(error, "code", None)
    # State-store fences (StateWriteUnavailable) carry fixed codes; pass them through.
    if isinstance(code, str) and _CODE.fullmatch(code):
        return code
    return "SPEND_LEDGER_ERROR"


def _refused(reason: str, operation_id: Any = None, **fields: Any) -> Decision:
    return Decision(REFUSED, reason, _safe_operation(operation_id), **fields)


def _guarded(method: Callable[..., Decision]) -> Callable[..., Decision]:
    """Public write methods never raise: any failure is UNAVAILABLE, which callers treat as no."""

    @functools.wraps(method)
    def wrapper(self: "SpendLedger", *args: Any, **kwargs: Any) -> Decision:
        try:
            return method(self, *args, **kwargs)
        except Exception as error:  # noqa: BLE001 - fail closed, never into the caller
            return Decision(UNAVAILABLE, _error_code(error), _safe_operation(kwargs.get("operation_id")))
    return wrapper


def _dsse_signer(body: dict[str, Any]) -> dict[str, Any]:
    import szl_dsse
    return szl_dsse.sign_payload(body, payload_type=EVENT_PAYLOAD_TYPE)


class FileConnections:
    """A local SQLite file, for tests and local development only (no snapshot, no lease)."""

    mode = "LOCAL_FILE"

    def __init__(self, path: Path, *, busy_timeout_s: float = 30.0):
        self.path = Path(path).absolute()
        self.busy_timeout_s = float(busy_timeout_s)

    def epoch(self) -> Optional[tuple[int, str]]:
        return None

    def exists(self) -> bool:
        return self.path.is_file()

    def write_blocked(self) -> Optional[str]:
        return None

    @contextlib.contextmanager
    def open(self, write: bool) -> Iterator[sqlite3.Connection]:
        # Mirrors a11oy_state_store.sqlite_connection: reads never create the file.
        mode = "rwc" if write else "ro"
        connection = sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True,
                                     timeout=self.busy_timeout_s)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA synchronous=FULL" if write else "PRAGMA query_only=ON")
            yield connection
            if write:
                connection.commit()
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                connection.rollback()
            raise
        finally:
            connection.close()


class ManagedConnections:
    """The ledger file as one a11oy_state_store store: permit, fence and snapshots (ADR-0001)."""

    mode = STATE_STORE_MODE

    def __init__(self, store: Any, label: str = STORE_LABEL):
        self._store = store
        self.label = label

    def _store_error(self) -> Optional[str]:
        state = self._store.stores.get(self.label)
        if state is None:
            return "SPEND_STORE_NOT_REGISTERED"
        if state.health == "BLOCKED":
            return "STATE_STORE_BLOCKED_" + self.label.upper()
        return None

    def _fence_code(self) -> Optional[str]:
        import a11oy_state_store as ss
        store = self._store
        if store.mode != ss.MODE_FENCED or type(store.epoch) is not int or store.epoch < 1:
            # Two unfenced containers could each admit up to the cap.
            return "STATE_STORE_UNFENCED"
        return None

    def epoch(self) -> tuple[int, str]:
        store = self._store
        epoch = store.epoch if type(store.epoch) is int else 0
        return epoch, str(store.claim_kind or "")

    def exists(self) -> bool:
        code = self._store_error()
        if code is not None:
            raise LedgerUnavailable(code)
        return self._store.local_path(self.label).is_file()

    def write_blocked(self) -> Optional[str]:
        code = self._store_error() or self._fence_code()
        if code is None and not self._store.writable():
            code = self._store.fence_reason()
        return code

    @contextlib.contextmanager
    def open(self, write: bool) -> Iterator[sqlite3.Connection]:
        store = self._store
        code = self.write_blocked() if write else self._store_error()
        if code is not None:
            raise LedgerUnavailable(code)
        if write:
            # The local role cannot see a takeover this writer has not heard about,
            # so confirm the lease against the dataset; never while holding the permit.
            store.confirmed_writer()
        with store.sqlite_connection(self.label, store.local_path(self.label), write=write) as connection:
            yield connection


class _Unavailable:
    """Connections for a ledger that could not be opened: every call answers the same code."""

    mode = "UNAVAILABLE"

    def __init__(self, code: str):
        self.code = code if isinstance(code, str) and _CODE.fullmatch(code) else "SPEND_LEDGER_ERROR"

    def epoch(self) -> None:
        return None

    def exists(self) -> bool:
        raise LedgerUnavailable(self.code)

    def write_blocked(self) -> str:
        return self.code

    @contextlib.contextmanager
    def open(self, write: bool) -> Iterator[sqlite3.Connection]:
        raise LedgerUnavailable(self.code)
        yield  # pragma: no cover - makes this a generator


def _hold_reason(epoch: int, claim: str, previous: Optional[int]) -> Optional[str]:
    if claim == "UNCLEAN_HANDOVER":
        return "UNCLEAN_HANDOVER"
    if claim not in CLAIM_KINDS:
        return "CLAIM_UNKNOWN"
    if previous is not None and epoch > previous + 1:
        # An epoch the ledger never saw may have ended in an unclean handover.
        return "EPOCH_GAP"
    return None


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


class SpendLedger:
    """Reserve before a paid call; commit, refund, abandon or expire after it."""

    def __init__(self, connections: Any, policy: Policy, *,
                 clock: Callable[[], float] = time.time,
                 signer: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None):
        self._connections = connections
        self._policy = policy
        self._clock = clock
        self._signer = signer or _dsse_signer

    @classmethod
    def unavailable(cls, code: str, policy: Policy) -> "SpendLedger":
        """A ledger that answers UNAVAILABLE with ``code`` to every write and in status()."""
        return cls(_Unavailable(code), policy)

    # -- plumbing ------------------------------------------------------------

    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    def _write(self, operation: Callable[[sqlite3.Connection, int], Decision]) -> Decision:
        with self._connections.open(write=True) as connection:
            # Take the write lock before reading anything, so racing processes
            # serialise on SQLite's own lock instead of on stale reads.
            connection.execute("BEGIN IMMEDIATE")
            self._ensure_schema(connection)
            recorded = self._head_seq(connection)
            now_ms = self._now_ms()
            # EPOCH and HOLD record what the store observed, so they outlive a refusal.
            self._observe_epoch(connection, now_ms)
            connection.execute("SAVEPOINT spend_operation")
            try:
                decision = operation(connection, now_ms)
            except _Refused as refusal:
                if not refusal.keep:
                    connection.execute("ROLLBACK TO spend_operation")
                decision = refusal.decision
            if self._head_seq(connection) == recorded:
                # Every change carries a receipt, so a transaction with no event changes nothing.
                connection.execute("ROLLBACK")
            return decision

    @staticmethod
    def _head_seq(connection: sqlite3.Connection) -> int:
        return connection.execute("SELECT COALESCE(MAX(seq), 0) FROM spend_events").fetchone()[0]

    @staticmethod
    def _last_epoch(connection: sqlite3.Connection) -> Optional[int]:
        row = connection.execute("SELECT body FROM spend_events WHERE kind = 'EPOCH'"
                                 " ORDER BY seq DESC LIMIT 1").fetchone()
        return None if row is None else int(json.loads(row[0])["data"]["epoch"])

    @staticmethod
    def _hold(connection: sqlite3.Connection) -> Optional[tuple[int, str]]:
        """(seq, reason) of the HOLD in force: held while the last HOLD is newer than the last REARM."""
        hold = connection.execute("SELECT seq, body FROM spend_events WHERE kind = 'HOLD'"
                                  " ORDER BY seq DESC LIMIT 1").fetchone()
        if hold is None:
            return None
        rearm = connection.execute("SELECT MAX(seq) FROM spend_events WHERE kind = 'REARM'").fetchone()[0]
        if rearm is not None and rearm > hold[0]:
            return None
        return int(hold[0]), str(json.loads(hold[1])["data"]["reason"])

    def _observe_epoch(self, connection: sqlite3.Connection, now_ms: int) -> None:
        observed = self._connections.epoch()
        if observed is None:
            return
        epoch, claim = observed
        if type(epoch) is not int or epoch < 1 or not isinstance(claim, str):
            raise LedgerUnavailable("STATE_STORE_EPOCH_INVALID")
        previous = self._last_epoch(connection)
        if previous is not None and epoch < previous:
            raise LedgerUnavailable("STATE_STORE_EPOCH_REGRESSED")
        if previous == epoch:
            return
        self._append_event(connection, "EPOCH",
                           {"epoch": epoch, "claim": claim, "previous_epoch": previous}, now_ms)
        reason = _hold_reason(epoch, claim, previous)
        if reason is not None:
            self._append_event(connection, "HOLD", {"reason": reason, "epoch": epoch, "claim": claim,
                                                    "previous_epoch": previous}, now_ms)

    @staticmethod
    def _has_schema(connection: sqlite3.Connection) -> bool:
        """True for a spend ledger, False for an empty database; any other file is refused."""
        names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
        if "spend_meta" in names:
            return True
        if names:
            raise LedgerUnavailable("SPEND_SCHEMA_MISMATCH")
        return False

    @staticmethod
    def _check_schema(connection: sqlite3.Connection) -> None:
        row = connection.execute("SELECT value FROM spend_meta WHERE key = 'schema'").fetchone()
        if row is None or row[0] != SCHEMA:
            raise LedgerUnavailable("SPEND_SCHEMA_MISMATCH")

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        if self._has_schema(connection):
            self._check_schema(connection)
            return
        for statement in _SCHEMA_SQL:
            connection.execute(statement)
        connection.execute("INSERT INTO spend_meta (key, value) VALUES ('schema', ?)", (SCHEMA,))
        connection.execute("INSERT INTO spend_totals (id, charged_micros, reserved_micros)"
                           " VALUES (1, 0, 0)")

    def _envelope(self, body: dict[str, Any]) -> dict[str, Any]:
        encoded = canonical_json(body)
        try:
            envelope = self._signer(body)
            if (type(envelope) is not dict or envelope.get("payloadType") != EVENT_PAYLOAD_TYPE
                    or base64.b64decode(envelope.get("payload", ""), validate=True) != encoded):
                raise ValueError("EnvelopeMismatch")
            json.dumps(envelope)
            return envelope
        except Exception as error:  # noqa: BLE001 - never fabricate; store an honest UNSIGNED
            name = str(error) if str(error) == "EnvelopeMismatch" else type(error).__name__
            return {"payloadType": EVENT_PAYLOAD_TYPE,
                    "payload": base64.b64encode(encoded).decode("ascii"),
                    "signatures": [], "signed": False,
                    "honesty": f"UNSIGNED — signing failed ({name}); no signature fabricated."}

    def _append_event(self, connection: sqlite3.Connection, kind: str,
                      data: dict[str, Any], now_ms: int) -> dict[str, Any]:
        last = connection.execute("SELECT seq, digest FROM spend_events"
                                  " ORDER BY seq DESC LIMIT 1").fetchone()
        seq, prev = (last[0] + 1, last[1]) if last else (1, GENESIS)
        body = {"schema": EVENT_SCHEMA, "seq": seq, "kind": kind, "at_ms": now_ms,
                "prev": prev, "data": data}
        encoded = canonical_json(body)
        digest = hashlib.sha256(encoded).hexdigest()
        envelope = self._envelope(body)
        connection.execute("INSERT INTO spend_events (seq, kind, body, digest, envelope)"
                           " VALUES (?, ?, ?, ?, ?)",
                           (seq, kind, encoded.decode("utf-8"), digest,
                            json.dumps(envelope, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False)))
        return {"seq": seq, "digest": digest, "signed": envelope.get("signed") is True}

    @staticmethod
    def _receipt_at(connection: sqlite3.Connection, seq: Optional[int]) -> Optional[dict[str, Any]]:
        if seq is None:
            return None
        row = connection.execute("SELECT digest, envelope FROM spend_events WHERE seq = ?",
                                 (seq,)).fetchone()
        if row is None:
            return None
        return {"seq": seq, "digest": row[0], "signed": json.loads(row[1]).get("signed") is True}

    @staticmethod
    def _totals(connection: sqlite3.Connection) -> tuple[int, int]:
        row = connection.execute("SELECT charged_micros, reserved_micros FROM spend_totals"
                                 " WHERE id = 1").fetchone()
        if row is None:
            raise LedgerUnavailable("SPEND_LEDGER_DB_ERROR")
        return int(row[0]), int(row[1])

    # -- admission -----------------------------------------------------------

    @_guarded
    def reserve(self, *, operation_id: str, payload_digest: str, provider: str,
                max_input_tokens: int, max_output_tokens: int,
                deadline_seconds: Optional[int] = None) -> Decision:
        if (not _safe_operation(operation_id) or not isinstance(payload_digest, str)
                or not _DIGEST.fullmatch(payload_digest) or not isinstance(provider, str)
                or not _valid_tokens(max_input_tokens) or not _valid_tokens(max_output_tokens)):
            return _refused("INPUT_INVALID", operation_id)
        policy = self._policy
        if policy.error:
            return _refused(policy.error, operation_id)
        price = policy.providers.get(provider)
        if price is None:
            return _refused("PROVIDER_NOT_PRICED", operation_id)
        deadline = price.max_call_seconds if deadline_seconds is None else deadline_seconds
        if type(deadline) is not int or not 1 <= deadline <= price.max_call_seconds:
            return _refused("INPUT_INVALID", operation_id)
        estimate = price.cost_micros(max_input_tokens, max_output_tokens)
        if kill_file_engaged(policy.kill_file):
            return _refused("KILL_FILE_ENGAGED", operation_id)
        if estimate > policy.cap_micros:
            return _refused("CAP_EXCEEDED", operation_id)
        request = (payload_digest, provider, max_input_tokens, max_output_tokens)

        def operation(connection: sqlite3.Connection, now_ms: int) -> Decision:
            # The operator may have engaged the stop while we waited for the writer lock.
            if kill_file_engaged(policy.kill_file):
                raise _Refused(_refused("KILL_FILE_ENGAGED", operation_id))
            hold = self._hold(connection)
            if hold is not None:
                raise _Refused(_refused("SPEND_HELD", operation_id, detail={"hold_reason": hold[1]}))
            row = connection.execute("SELECT * FROM spend_reservations WHERE operation_id = ?",
                                     (operation_id,)).fetchone()
            if row is not None:
                return self._replay_reserve(connection, row, request, now_ms)
            active = connection.execute(
                "SELECT COUNT(*) FROM spend_reservations WHERE state = 'RESERVED'"
                " AND provider = ? AND expires_at_ms > ?", (provider, now_ms)).fetchone()[0]
            if active >= price.max_concurrent:
                raise _Refused(_refused("PROVIDER_CONCURRENCY_FULL", operation_id))
            charged, reserved = self._totals(connection)
            exposure = charged + reserved + estimate
            if exposure > policy.cap_micros:
                raise _Refused(_refused("CAP_EXCEEDED", operation_id))
            expires_at_ms = now_ms + deadline * 1000
            receipt = self._append_event(connection, "RESERVE", {
                "operation_id": operation_id, "payload_digest": payload_digest,
                "provider": provider, "max_input_tokens": max_input_tokens,
                "max_output_tokens": max_output_tokens, "reserved_micros": estimate,
                "cap_micros": policy.cap_micros, "exposure_after_micros": exposure,
                "expires_at_ms": expires_at_ms, "price": price.to_json(),
                "policy_sha256": policy.digest()}, now_ms)
            connection.execute(
                "INSERT INTO spend_reservations (operation_id, payload_digest, provider,"
                " max_input_tokens, max_output_tokens, price_json, reserved_micros, state,"
                " created_at_ms, expires_at_ms, reserve_seq)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'RESERVED', ?, ?, ?)",
                (operation_id, payload_digest, provider, max_input_tokens, max_output_tokens,
                 json.dumps(price.to_json(), sort_keys=True), estimate, now_ms, expires_at_ms,
                 receipt["seq"]))
            connection.execute("UPDATE spend_totals SET reserved_micros = reserved_micros + ?"
                               " WHERE id = 1", (estimate,))
            return Decision(ADMITTED, None, operation_id, RESERVED, usd_text(estimate),
                            receipt=receipt,
                            detail={"provider": provider, "expires_at_ms": expires_at_ms})

        return self._write(operation)

    @_guarded
    def reserve_for_call(self, *, operation_id: str, payload_digest: str, provider: str,
                         max_input_tokens: int, max_output_tokens: int, call_timeout_ms: int,
                         deadline_seconds: Optional[int] = None) -> Decision:
        """Reserve for one immediate provider call, never for a retry.

        Use the result once, under the caller's hard timeout. Only this call's
        fresh reservation may be refunded here. A concurrent caller may already
        be using an identical reservation returned by reserve().
        """
        if type(call_timeout_ms) is not int or call_timeout_ms <= 0:
            return _refused("INPUT_INVALID", operation_id)
        if isinstance(provider, str) and provider in self._policy.providers:
            price = self._policy.providers[provider]
            seconds = price.max_call_seconds if deadline_seconds is None else deadline_seconds
            if type(seconds) is not int or not 1 <= seconds <= price.max_call_seconds:
                return _refused("INPUT_INVALID", operation_id)
            if call_timeout_ms >= seconds * 1000:
                return _refused("CALL_TIMEOUT_EXCEEDS_HOLD", operation_id)
        hold = self.reserve(operation_id=operation_id, payload_digest=payload_digest,
                            provider=provider, max_input_tokens=max_input_tokens,
                            max_output_tokens=max_output_tokens, deadline_seconds=deadline_seconds)
        if not hold.admitted:
            return hold
        if hold.replayed is True:
            return _refused("RESERVATION_REPLAYED", operation_id, replayed=True)
        expires = hold.detail.get("expires_at_ms")
        if (hold.replayed is not False or hold.state != RESERVED or hold.reason is not None
                or hold.operation_id != operation_id
                or hold.detail.get("provider") != provider or type(expires) is not int):
            return Decision(UNAVAILABLE, "RESERVATION_MISMATCH", _safe_operation(operation_id))

        # A lock wait or durable commit can consume the available window.
        # Check again after the transaction, before handing off to the caller.
        if kill_file_engaged(self._policy.kill_file):
            reason = "KILL_FILE_ENGAGED"
        elif self._now_ms() + call_timeout_ms >= expires:
            reason = "CALL_WINDOW_ELAPSED"
        else:
            return hold
        closed = self.refund(operation_id=operation_id, reason=reason)
        if closed.status in (REFUSED, UNAVAILABLE):
            return closed
        if closed.status != RECORDED or closed.state != REFUNDED:
            return Decision(UNAVAILABLE, "REFUND_UNCONFIRMED", operation_id)
        return _refused(reason, operation_id, state=REFUNDED,
                        charged_usd=closed.charged_usd, receipt=closed.receipt)

    def _replay_reserve(self, connection: sqlite3.Connection, row: sqlite3.Row,
                        request: tuple[str, str, int, int], now_ms: int) -> Decision:
        operation_id = row["operation_id"]
        stored = (row["payload_digest"], row["provider"], row["max_input_tokens"],
                  row["max_output_tokens"])
        if stored != request:
            raise _Refused(_refused("OPERATION_REUSE_CONFLICT", operation_id))
        if row["state"] == EXPIRED:
            raise _Refused(_expired(row))
        if row["state"] != RESERVED:
            raise _Refused(_refused("OPERATION_ALREADY_CLOSED", operation_id, state=row["state"]))
        if row["expires_at_ms"] <= now_ms:
            self._expire_row(connection, row, now_ms, "RESERVE")
            raise _Refused(_expired(row), keep=True)
        return Decision(ADMITTED, None, operation_id, RESERVED, usd_text(row["reserved_micros"]),
                        replayed=True, receipt=self._receipt_at(connection, row["reserve_seq"]),
                        detail={"provider": row["provider"], "expires_at_ms": row["expires_at_ms"]})

    # -- closing: records what already happened, so no admission gate applies --

    @_guarded
    def commit(self, *, operation_id: str, input_tokens: int, output_tokens: int) -> Decision:
        if (not _safe_operation(operation_id) or not _valid_tokens(input_tokens)
                or not _valid_tokens(output_tokens)):
            return _refused("INPUT_INVALID", operation_id)

        def charge(row: sqlite3.Row) -> tuple[int, dict[str, Any]]:
            # The price the reservation was admitted at, not today's policy.
            price = Price.from_json(json.loads(row["price_json"]))
            charged = price.cost_micros(input_tokens, output_tokens)
            return charged, {"overrun": charged > int(row["reserved_micros"]), "price": price.to_json()}

        return self._close("COMMIT", operation_id,
                           {"input_tokens": input_tokens, "output_tokens": output_tokens}, charge)

    @_guarded
    def refund(self, *, operation_id: str, reason: str) -> Decision:
        if not _safe_operation(operation_id) or not _valid_reason(reason):
            return _refused("INPUT_INVALID", operation_id)
        return self._close("REFUND", operation_id, {"reason": reason}, lambda row: (0, {}))

    @_guarded
    def abandon(self, *, operation_id: str, reason: str) -> Decision:
        if not _safe_operation(operation_id) or not _valid_reason(reason):
            return _refused("INPUT_INVALID", operation_id)
        return self._close("ABANDON", operation_id, {"reason": reason},
                           lambda row: (int(row["reserved_micros"]), {}))

    @_guarded
    def expire_due(self, *, limit: int = 64) -> Decision:
        """Charge in full every reservation whose deadline has passed (oldest first)."""
        if type(limit) is not int or not 1 <= limit <= MAX_EXPIRE_BATCH:
            return _refused("INPUT_INVALID")
        if not self._connections.exists():
            return Decision(RECORDED, None, None, EXPIRED, charged_usd=usd_text(0), detail={"expired": 0})

        def operation(connection: sqlite3.Connection, now_ms: int) -> Decision:
            due = connection.execute(
                "SELECT * FROM spend_reservations WHERE state = 'RESERVED' AND expires_at_ms <= ?"
                " ORDER BY expires_at_ms, operation_id LIMIT ?", (now_ms, limit)).fetchall()
            receipt = None
            for row in due:
                receipt = self._expire_row(connection, row, now_ms, "EXPIRE_DUE")
            return Decision(RECORDED, None, None, EXPIRED,
                            charged_usd=usd_text(sum(int(row["reserved_micros"]) for row in due)),
                            receipt=receipt, detail={"expired": len(due)})

        return self._write(operation)

    def _close(self, kind: str, operation_id: str, request: dict[str, Any],
               charge: Callable[[sqlite3.Row], tuple[int, dict[str, Any]]]) -> Decision:
        if not self._connections.exists():
            return _refused("OPERATION_UNKNOWN", operation_id)
        state = _CLOSED_STATE[kind]

        def operation(connection: sqlite3.Connection, now_ms: int) -> Decision:
            row = connection.execute("SELECT * FROM spend_reservations WHERE operation_id = ?",
                                     (operation_id,)).fetchone()
            if row is None:
                raise _Refused(_refused("OPERATION_UNKNOWN", operation_id))
            if row["state"] == RESERVED and row["expires_at_ms"] <= now_ms:
                # A late report cannot lower the charge (ADR-0020, honest limits).
                self._expire_row(connection, row, now_ms, kind)
                raise _Refused(_expired(row), keep=True)
            if row["state"] == EXPIRED:
                raise _Refused(_expired(row))
            if row["state"] != RESERVED:
                return self._replay_close(connection, row, state, request)
            held = int(row["reserved_micros"])
            charged, extra = charge(row)
            receipt = self._append_event(connection, kind, {
                "operation_id": operation_id, "reserved_micros": held, "charged_micros": charged,
                **request, **extra}, now_ms)
            connection.execute(
                "UPDATE spend_reservations SET state = ?, charged_micros = ?, input_tokens = ?,"
                " output_tokens = ?, closed_at_ms = ?, close_seq = ? WHERE operation_id = ?",
                (state, charged, request.get("input_tokens"), request.get("output_tokens"), now_ms,
                 receipt["seq"], operation_id))
            connection.execute("UPDATE spend_totals SET charged_micros = charged_micros + ?,"
                               " reserved_micros = reserved_micros - ? WHERE id = 1", (charged, held))
            return Decision(RECORDED, None, operation_id, state, usd_text(held), usd_text(charged),
                            receipt=receipt, detail=_close_detail(extra))

        return self._write(operation)

    def _replay_close(self, connection: sqlite3.Connection, row: sqlite3.Row, state: str,
                      request: dict[str, Any]) -> Decision:
        operation_id = row["operation_id"]
        if row["state"] != state:
            raise _Refused(_refused("OPERATION_ALREADY_CLOSED", operation_id, state=row["state"]))
        stored = connection.execute("SELECT body FROM spend_events WHERE seq = ?",
                                    (row["close_seq"],)).fetchone()
        data = json.loads(stored[0]).get("data", {}) if stored else {}
        if any(data.get(key) != value for key, value in request.items()):
            raise _Refused(_refused("OPERATION_REUSE_CONFLICT", operation_id, state=row["state"]))
        return Decision(RECORDED, None, operation_id, state, usd_text(row["reserved_micros"]),
                        usd_text(row["charged_micros"]), replayed=True,
                        receipt=self._receipt_at(connection, row["close_seq"]),
                        detail=_close_detail(data))

    def _expire_row(self, connection: sqlite3.Connection, row: sqlite3.Row, now_ms: int,
                    trigger: str) -> dict[str, Any]:
        held = int(row["reserved_micros"])
        receipt = self._append_event(connection, "EXPIRE", {
            "operation_id": row["operation_id"], "reserved_micros": held, "charged_micros": held,
            "expires_at_ms": row["expires_at_ms"], "trigger": trigger}, now_ms)
        connection.execute(
            "UPDATE spend_reservations SET state = 'EXPIRED', charged_micros = ?, closed_at_ms = ?,"
            " close_seq = ? WHERE operation_id = ?",
            (held, now_ms, receipt["seq"], row["operation_id"]))
        connection.execute("UPDATE spend_totals SET charged_micros = charged_micros + ?,"
                           " reserved_micros = reserved_micros - ? WHERE id = 1", (held, held))
        return receipt

    # -- epochs and holds ------------------------------------------------------

    @_guarded
    def observe_epoch(self) -> Decision:
        """Record this writer's epoch (and a HOLD if it calls for one). Meant to run at boot."""
        if self._connections.epoch() is None:
            s = self.status()
            if not s["available"]:
                return Decision(UNAVAILABLE, s["reason"])
            return Decision(RECORDED, detail={"epoch": None, "claim": None, "held": s["held"],
                                              "hold_reason": s["hold_reason"]})

        def operation(connection: sqlite3.Connection, now_ms: int) -> Decision:
            epoch, claim = self._connections.epoch()
            hold = self._hold(connection)
            return Decision(RECORDED, detail={"epoch": epoch, "claim": claim, "held": hold is not None,
                                              "hold_reason": hold[1] if hold else None})

        return self._write(operation)

    @_guarded
    def rearm(self, *, operator_id: str, reason: str, unrecorded_usd: str = "0") -> Decision:
        """Lift a HOLD and book an estimate of what the lost writes may have spent.

        The ledger does not authenticate the operator; the caller must (ADR-0020).
        """
        if (not isinstance(operator_id, str) or not _OPERATOR.fullmatch(operator_id)
                or not _valid_reason(reason) or not isinstance(unrecorded_usd, str)):
            return _refused("INPUT_INVALID")
        try:
            unrecorded = _whole(parse_usd(unrecorded_usd) * MICROS, ROUND_CEILING)
        except ValueError:
            return _refused("INPUT_INVALID")
        if self._connections.epoch() is None and not self._connections.exists():
            return _refused("NOT_HELD")

        def operation(connection: sqlite3.Connection, now_ms: int) -> Decision:
            hold = self._hold(connection)
            if hold is None:
                raise _Refused(_refused("NOT_HELD"))
            observed = self._connections.epoch()
            receipt = self._append_event(connection, "REARM", {
                "operator_id": operator_id, "reason": reason, "unrecorded_micros": unrecorded,
                "hold_seq": hold[0], "hold_reason": hold[1],
                "epoch": observed[0] if observed else None}, now_ms)
            connection.execute("INSERT INTO spend_adjustments (seq, kind, charged_micros)"
                               " VALUES (?, 'REARM', ?)", (receipt["seq"], unrecorded))
            connection.execute("UPDATE spend_totals SET charged_micros = charged_micros + ?"
                               " WHERE id = 1", (unrecorded,))
            return Decision(RECORDED, None, None, None, None, usd_text(unrecorded), receipt=receipt,
                            detail={"hold_reason": hold[1], "operator_id": operator_id})

        return self._write(operation)

    # -- read paths: read-only, never create the file, never sign -------------

    def status(self) -> dict[str, Any]:
        policy = self._policy
        out: dict[str, Any] = {
            "schema": SCHEMA, "mode": self._connections.mode, "available": True, "reason": None,
            "database": "ABSENT", "cap_usd": usd_text(policy.cap_micros),
            "charged_usd": usd_text(0), "reserved_usd": usd_text(0),
            "headroom_usd": usd_text(policy.cap_micros), "open_reservations": 0,
            "overdue_reservations": 0, "held": False, "hold_reason": None, "epoch": None,
            "kill_file_engaged": kill_file_engaged(policy.kill_file),
            "policy_valid": policy.error is None, "providers": sorted(policy.providers),
            "events": 0, "head": GENESIS}
        try:
            blocked = self._connections.write_blocked()
            if blocked is not None:
                out.update(available=False, reason=blocked)
            observed = self._connections.epoch()
            if observed is not None and type(observed[0]) is int and observed[0] >= 1:
                out["epoch"] = observed[0]
            else:
                observed = None
            if not self._connections.exists():
                _pending_hold(out, observed, None)
                return out
            out["database"] = "PRESENT"
            with self._connections.open(write=False) as connection:
                # One read transaction: a write that lands mid-read must not mix two states.
                connection.execute("BEGIN")
                if not self._has_schema(connection):
                    _pending_hold(out, observed, None)
                    return out
                self._check_schema(connection)
                # Read-only: report the hold the next write would record, then any in force.
                _pending_hold(out, observed, self._last_epoch(connection))
                hold = self._hold(connection)
                if hold is not None:
                    out.update(held=True, hold_reason=hold[1])
                charged, reserved = self._totals(connection)
                head = connection.execute("SELECT COUNT(*), (SELECT digest FROM spend_events"
                                          " ORDER BY seq DESC LIMIT 1) FROM spend_events").fetchone()
                now_ms = self._now_ms()
                # Overdue reservations still count as reserved until expire_due charges them.
                live, overdue = connection.execute(
                    "SELECT COALESCE(SUM(expires_at_ms > ?), 0), COALESCE(SUM(expires_at_ms <= ?), 0)"
                    " FROM spend_reservations WHERE state = 'RESERVED'", (now_ms, now_ms)).fetchone()
                out.update(
                    charged_usd=usd_text(charged), reserved_usd=usd_text(reserved),
                    headroom_usd=usd_text(policy.cap_micros - charged - reserved),
                    open_reservations=live, overdue_reservations=overdue,
                    events=head[0], head=head[1] or GENESIS)
        except Exception as error:  # noqa: BLE001 - a status read reports, never raises
            out.update(available=False, reason=_error_code(error))
        return out

    def verify(self) -> dict[str, Any]:
        """Recompute the chain and the totals. Read-only; never signs."""
        out: dict[str, Any] = {"chain_intact": True, "events": 0, "head": GENESIS,
                               "signed_events": 0, "unsigned_events": 0, "signatures_verified": 0,
                               "totals_consistent": True, "problems": []}
        try:
            if not self._connections.exists():
                return out
            with self._connections.open(write=False) as connection:
                connection.execute("BEGIN")  # one snapshot for the chain and the totals
                if not self._has_schema(connection):
                    return out
                self._check_schema(connection)
                self._verify_chain(connection, out)
                self._verify_totals(connection, out)
        except Exception as error:  # noqa: BLE001 - a broken ledger is a finding, not a crash
            out.update(chain_intact=False, totals_consistent=False)
            out["problems"].append(_error_code(error))
        out["problems"] = out["problems"][:MAX_PROBLEMS]
        return out

    def _verify_chain(self, connection: sqlite3.Connection, out: dict[str, Any]) -> None:
        expected_seq, prev = 1, GENESIS
        charged = reserved = 0
        for seq, kind, text, digest, envelope_text in connection.execute(
                "SELECT seq, kind, body, digest, envelope FROM spend_events ORDER BY seq"):
            out["events"] += 1
            problem = None
            body: Any = None
            try:
                body = json.loads(text)
                encoded = text.encode("utf-8")
                if canonical_json(body) != encoded or hashlib.sha256(encoded).hexdigest() != digest:
                    problem = "digest does not match body"
                elif (seq != expected_seq or body.get("schema") != EVENT_SCHEMA
                      or body.get("seq") != seq or body.get("kind") != kind
                      or body.get("prev") != prev):
                    problem = "link broken"
                envelope = json.loads(envelope_text)
                if (envelope.get("payloadType") != EVENT_PAYLOAD_TYPE
                        or base64.b64decode(envelope.get("payload", ""), validate=True) != encoded):
                    problem = problem or "envelope does not bind the body"
                if envelope.get("signatures"):
                    out["signed_events"] += 1
                    out["signatures_verified"] += int(self._signature_verified(envelope))
                else:
                    out["unsigned_events"] += 1
            except (ValueError, TypeError, AttributeError):
                problem = "unreadable event"
            if not problem and out["chain_intact"]:
                try:
                    charged, reserved = _apply_event(kind, body["data"], charged, reserved)
                except (KeyError, TypeError, ValueError):
                    problem = "unreadable event data"
            if problem:
                out["chain_intact"] = False
                out["problems"].append(f"event {seq}: {problem}")
            expected_seq, prev = seq + 1, digest
        out["head"] = prev
        out["_events_totals"] = (charged, reserved)

    @staticmethod
    def _signature_verified(envelope: dict[str, Any]) -> bool:
        try:
            import szl_dsse
            return szl_dsse.verify_envelope(envelope).get("verified") is True
        except Exception:  # noqa: BLE001 - unverifiable is not verified
            return False

    def _verify_totals(self, connection: sqlite3.Connection, out: dict[str, Any]) -> None:
        events_totals = out.pop("_events_totals")
        rows = connection.execute(
            "SELECT COALESCE(SUM(CASE WHEN state != 'RESERVED' THEN charged_micros END), 0),"
            " COALESCE(SUM(CASE WHEN state = 'RESERVED' THEN reserved_micros END), 0)"
            " FROM spend_reservations").fetchone()
        adjusted = connection.execute(
            "SELECT COALESCE(SUM(charged_micros), 0) FROM spend_adjustments").fetchone()[0]
        from_rows = (int(rows[0]) + int(adjusted), int(rows[1]))
        if self._totals(connection) != from_rows:
            out["totals_consistent"] = False
            out["problems"].append("totals row does not match the reservations")
        if out["chain_intact"] and events_totals != from_rows:
            out["totals_consistent"] = False
            out["problems"].append("reservations do not match the event log")


_CLOSED_STATE = {"COMMIT": COMMITTED, "REFUND": REFUNDED, "ABANDON": ABANDONED, "EXPIRE": EXPIRED}


def _close_detail(data: Mapping[str, Any]) -> dict[str, Any]:
    return {"overrun": data["overrun"]} if "overrun" in data else {}


def _apply_event(kind: str, data: Mapping[str, Any], charged: int, reserved: int) -> tuple[int, int]:
    if kind == "RESERVE":
        return charged, reserved + int(data["reserved_micros"])
    if kind in _CLOSED_STATE:
        return charged + int(data["charged_micros"]), reserved - int(data["reserved_micros"])
    if kind == "REARM":
        return charged + int(data["unrecorded_micros"]), reserved
    return charged, reserved


def _pending_hold(out: dict[str, Any], observed: Optional[tuple[int, str]],
                  previous: Optional[int]) -> None:
    if observed is None:
        return
    epoch, claim = observed
    if previous is not None and epoch < previous:
        raise LedgerUnavailable("STATE_STORE_EPOCH_REGRESSED")
    if previous == epoch:
        return
    reason = _hold_reason(epoch, claim, previous)
    if reason is not None:
        out.update(held=True, hold_reason=reason)


def open_default(environ: Optional[Mapping[str, str]] = None) -> SpendLedger:
    """The ledger this process should use. Anything unusable answers UNAVAILABLE, never a guess."""
    env = os.environ if environ is None else environ
    policy = Policy.from_environ(env)
    import a11oy_state_store as ss
    if ss.enabled(env):
        store = ss.active()
        if store is None:
            return SpendLedger.unavailable("STATE_STORE_NOT_ACTIVE", policy)
        if STORE_LABEL not in store.stores:
            return SpendLedger.unavailable("SPEND_STORE_NOT_REGISTERED", policy)
        return SpendLedger(ManagedConnections(store), policy)
    raw = (env.get(DB_ENV) or "").strip()
    if not raw:
        return SpendLedger.unavailable("SPEND_LEDGER_PATH_UNSET", policy)
    try:
        path = Path(raw)
        if not path.is_absolute():
            return SpendLedger.unavailable("SPEND_LEDGER_PATH_INVALID", policy)
        candidates = (Path(os.path.normpath(path)), Path(os.path.realpath(path)))
    except (OSError, ValueError):
        return SpendLedger.unavailable("SPEND_LEDGER_PATH_INVALID", policy)
    if any(_within(candidate, BUCKET_MOUNT) for candidate in candidates):
        return SpendLedger.unavailable("SPEND_LEDGER_PATH_ON_BUCKET_MOUNT", policy)
    if _truthy(env.get(PERSISTENT_ENV)):
        # A plain local file does not survive a container restart.
        return SpendLedger.unavailable("SPEND_LEDGER_NOT_DURABLE", policy)
    return SpendLedger(FileConnections(candidates[1]), policy)
