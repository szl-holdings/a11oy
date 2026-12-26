"""routers/p4_outbox_dispatcher.py — idempotent dispatcher for p4_release.outbox.

Claims due PENDING rows (and LEASED rows whose lease expired after a worker
crash) with FOR UPDATE SKIP LOCKED, a lease owner, a lease expiry and a
monotonically increasing fence. Each event is delivered with a stable
idempotency key ``p4:<tenant>:<idempotency_key>:<event_type>`` so a consumer
can drop duplicates if a worker crashes after delivery but before recording
DISPATCHED.

A worker records DISPATCHED, a retry (back to PENDING with backoff) or
DEAD_LETTER only while it still holds the current fence and an unexpired
lease. A stale worker that lost its lease cannot mark, retry or dead-letter
the row.

Delivery is injected. The default sink is unconfigured and fails closed, so
nothing is marked DISPATCHED unless a real sink accepted it.

SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

MAX_ATTEMPTS_DEFAULT = 5
LEASE_SECONDS_DEFAULT = 30
BACKOFF_SECONDS_DEFAULT = 15


class DispatchError(Exception):
    """Delivery failed; the event is retried or dead-lettered."""


class PermanentDispatchError(DispatchError):
    """Delivery can never succeed; the event is dead-lettered immediately."""


@dataclass(frozen=True)
class OutboxEvent:
    event_id: str
    tenant_id: str
    asset_id: str
    event_type: str
    idempotency_key: str
    payload: dict[str, Any]
    fence: int
    attempts: int

    @property
    def delivery_key(self) -> str:
        return f"p4:{self.tenant_id}:{self.idempotency_key}:{self.event_type}"


Sink = Callable[[OutboxEvent], "str | None"]


def unconfigured_sink(event: OutboxEvent) -> str | None:
    raise DispatchError("OUTBOX_SINK_UNCONFIGURED")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_sink_from_env() -> Sink:
    """POST events to A11OY_P4_OUTBOX_SINK_URL with the delivery idempotency key."""
    url = (os.environ.get("A11OY_P4_OUTBOX_SINK_URL") or "").strip()
    if not url:
        return unconfigured_sink
    timeout = float(os.environ.get("A11OY_P4_OUTBOX_SINK_TIMEOUT", "5"))
    token = os.environ.get("A11OY_P4_OUTBOX_SINK_TOKEN", "")
    opener = urllib.request.build_opener(_NoRedirect())

    def sink(event: OutboxEvent) -> str | None:
        body = json.dumps(
            {
                "event_id": event.event_id,
                "tenant_id": event.tenant_id,
                "asset_id": event.asset_id,
                "event_type": event.event_type,
                "payload": event.payload,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        headers = {"Content-Type": "application/json", "Idempotency-Key": event.delivery_key}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with opener.open(req, timeout=timeout) as resp:  # noqa: S310
                if not 200 <= resp.status < 300:
                    raise DispatchError(f"SINK_HTTP_{resp.status}")
                receipts = resp.headers.get_all("X-Dispatch-Receipt") or []
                receipt = receipts[0].strip() if len(receipts) == 1 else ""
                if resp.status == 202 and (not receipt or len(receipt) > 256):
                    raise DispatchError("SINK_ACCEPTANCE_UNCONFIRMED")
                return receipt[:256] or None
        except urllib.error.HTTPError as exc:
            exc.close()
            if 400 <= exc.code < 500 and exc.code not in (408, 409, 425, 429):
                raise PermanentDispatchError(f"SINK_HTTP_{exc.code}") from None
            raise DispatchError(f"SINK_HTTP_{exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise DispatchError("SINK_UNREACHABLE:" + type(exc).__name__) from None

    return sink


def claim_batch(conn, worker_id: str, limit: int, lease_seconds: int) -> list[OutboxEvent]:
    rows = conn.execute(
        """
        WITH due AS (
            SELECT event_id FROM p4_release.outbox
            WHERE (status = 'PENDING' AND next_attempt_at <= now())
               OR (status = 'LEASED' AND lease_expires_at IS NOT NULL AND lease_expires_at <= now())
            ORDER BY created_at, event_id
            LIMIT %s
            FOR UPDATE SKIP LOCKED
        )
        UPDATE p4_release.outbox o
           SET status = 'LEASED',
               lease_owner = %s,
               lease_expires_at = clock_timestamp() + make_interval(secs => %s),
               fence = o.fence + 1,
               attempts = o.attempts + 1
          FROM due
         WHERE o.event_id = due.event_id
        RETURNING o.event_id, o.tenant_id, o.asset_id, o.event_type, o.idempotency_key,
                  o.payload_json, o.fence, o.attempts
        """,
        (limit, worker_id, lease_seconds),
    ).fetchall()
    events = []
    for r in rows:
        payload = r[5] if isinstance(r[5], dict) else json.loads(r[5])
        events.append(OutboxEvent(r[0], r[1], r[2], r[3], r[4], payload, int(r[6]), int(r[7])))
    return events


_CURRENT_LEASE = """ AND status = 'LEASED' AND lease_owner = %s AND fence = %s
                      AND lease_expires_at > clock_timestamp()"""


def _owns_delivery(conn, event: OutboxEvent, worker_id: str) -> bool:
    # A slow earlier item can outlive every lease in a batch. Never hold a
    # database lock across delivery. A sink must still deduplicate retries.
    row = conn.execute(
        "SELECT 1 FROM p4_release.outbox WHERE event_id = %s" + _CURRENT_LEASE,
        (event.event_id, worker_id, event.fence),
    ).fetchone()
    return row is not None


def _finish(conn, event: OutboxEvent, worker_id: str, sql: str, params: tuple) -> bool:
    cur = conn.execute(
        sql + _CURRENT_LEASE,
        (*params, event.event_id, worker_id, event.fence),
    )
    return cur.rowcount == 1


def mark_dispatched(conn, event: OutboxEvent, worker_id: str, receipt: str | None) -> bool:
    return _finish(
        conn,
        event,
        worker_id,
        """UPDATE p4_release.outbox
              SET status = 'DISPATCHED', dispatched_at = now(), dispatch_receipt = %s,
                  lease_owner = NULL, lease_expires_at = NULL, last_error = NULL
            WHERE event_id = %s""",
        (receipt,),
    )


def mark_retry(conn, event: OutboxEvent, worker_id: str, error: str, backoff_seconds: int) -> bool:
    return _finish(
        conn,
        event,
        worker_id,
        """UPDATE p4_release.outbox
              SET status = 'PENDING', next_attempt_at = now() + make_interval(secs => %s),
                  lease_owner = NULL, lease_expires_at = NULL, last_error = %s
            WHERE event_id = %s""",
        (backoff_seconds, error[:500]),
    )


def mark_dead_letter(conn, event: OutboxEvent, worker_id: str, error: str) -> bool:
    return _finish(
        conn,
        event,
        worker_id,
        """UPDATE p4_release.outbox
              SET status = 'DEAD_LETTER', lease_owner = NULL, lease_expires_at = NULL,
                  last_error = %s
            WHERE event_id = %s""",
        (error[:500],),
    )


def dispatch_once(
    dsn: str,
    worker_id: str,
    sink: Sink,
    *,
    limit: int = 20,
    lease_seconds: int = LEASE_SECONDS_DEFAULT,
    max_attempts: int = MAX_ATTEMPTS_DEFAULT,
    backoff_seconds: int = BACKOFF_SECONDS_DEFAULT,
    connect: Callable[[str], Any] | None = None,
) -> dict[str, int]:
    """Claim one batch, deliver each event, and record the fenced outcome."""
    if connect is None:
        import psycopg

        connect = psycopg.connect
    counts = {"claimed": 0, "dispatched": 0, "retried": 0, "dead_lettered": 0, "lease_lost": 0}
    with connect(dsn) as conn:
        events = claim_batch(conn, worker_id, limit, lease_seconds)
        conn.commit()
    counts["claimed"] = len(events)
    for event in events:
        with connect(dsn) as conn:
            if not _owns_delivery(conn, event, worker_id):
                counts["lease_lost"] += 1
                continue
            if event.attempts > max_attempts:
                ok = mark_dead_letter(conn, event, worker_id, "ATTEMPT_BUDGET_EXHAUSTED")
                conn.commit()
                counts["dead_lettered" if ok else "lease_lost"] += 1
                continue
        try:
            receipt = sink(event)
            outcome = ("dispatched", receipt)
        except PermanentDispatchError as exc:
            outcome = ("dead", str(exc))
        except Exception as exc:  # delivery failure: retry or dead-letter
            outcome = ("retry", f"{type(exc).__name__}: {exc}")
        with connect(dsn) as conn:
            if outcome[0] == "dispatched":
                ok = mark_dispatched(conn, event, worker_id, outcome[1])
                key = "dispatched"
            elif outcome[0] == "dead" or event.attempts >= max_attempts:
                ok = mark_dead_letter(conn, event, worker_id, outcome[1] or "DELIVERY_FAILED")
                key = "dead_lettered"
            else:
                ok = mark_retry(conn, event, worker_id, outcome[1] or "DELIVERY_FAILED", backoff_seconds)
                key = "retried"
            conn.commit()
        counts[key if ok else "lease_lost"] += 1
    return counts


def main() -> int:
    import argparse
    import time

    parser = argparse.ArgumentParser(description="Dispatch p4_release.outbox events")
    parser.add_argument("--worker-id", default=os.environ.get("HOSTNAME", "p4-outbox-dispatcher"))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args()
    dsn = os.environ.get("A11OY_P4_DATABASE_URL")
    if not dsn:
        print(json.dumps({"ok": False, "error": "DB_UNCONFIGURED"}))
        return 2
    sink = http_sink_from_env()
    if sink is unconfigured_sink:
        print(json.dumps({"ok": False, "error": "OUTBOX_SINK_UNCONFIGURED"}))
        return 2
    while True:
        print(json.dumps(dispatch_once(dsn, args.worker_id, sink), sort_keys=True), flush=True)
        if args.once:
            return 0
        time.sleep(max(args.interval, 0.5))


if __name__ == "__main__":
    raise SystemExit(main())
