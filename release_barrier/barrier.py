# SPDX-License-Identifier: Apache-2.0
"""Release barrier: immutable candidates, parity + execution-proof gating.

Each production candidate is recorded immutably (exact commit SHA,
artifact/bundle digests, target base, timestamps, monotonic sequence) in an
append-only, hash-chained event ledger. The *next* production promotion is
permitted only when the currently promoted candidate has both:

* source + runtime parity (protected source and deployed runtime both report
  the candidate's exact commit and the recorded bundle digest, and the runtime
  has not been rolled back), and
* verified execution proof bound to that exact commit and bundle digest.

Candidate states are explicit and never collapsed:

``RECORDED``, ``PROMOTING``, ``PROMOTED``, ``VERIFIED``, ``SUPERSEDED``,
``FAILED``, ``CANCELLED``, ``ROLLED_BACK``.

``SUPERSEDED`` (a newer candidate revision replaced this one before it was
promoted, or a newer verified promotion displaced it) is distinct from
``FAILED`` (a deploy failed, parity broke, or execution proof was rejected)
and from ``CANCELLED`` (the publisher run was cancelled).

This module never requests, signs, executes or exports anything. It only
consumes execution-proof facts produced elsewhere (P0 operator lifecycle).
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Iterator

SCHEMA = "szl.p1.release-barrier.v1"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
GENESIS = "sha256:" + "0" * 64

RECORDED = "RECORDED"
PROMOTING = "PROMOTING"
PROMOTED = "PROMOTED"
VERIFIED = "VERIFIED"
SUPERSEDED = "SUPERSEDED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"
ROLLED_BACK = "ROLLED_BACK"
STATES = (RECORDED, PROMOTING, PROMOTED, VERIFIED, SUPERSEDED, FAILED, CANCELLED, ROLLED_BACK)


class BarrierError(Exception):
    """Fail-closed refusal. ``code`` is a stable machine-readable reason."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


def utcnow() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def iso(ts: _dt.datetime) -> str:
    if ts.tzinfo is None:
        raise BarrierError("NAIVE_TIMESTAMP", "timestamps must be timezone-aware")
    return ts.astimezone(_dt.timezone.utc).isoformat().replace("+00:00", "Z")


def parse_ts(value: Any) -> _dt.datetime:
    if not isinstance(value, str) or not value:
        raise BarrierError("BAD_TIMESTAMP", repr(value))
    try:
        ts = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BarrierError("BAD_TIMESTAMP", value) from exc
    if ts.tzinfo is None:
        raise BarrierError("NAIVE_TIMESTAMP", value)
    return ts.astimezone(_dt.timezone.utc)


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def sha256_hex(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def require_sha(value: Any, field: str) -> str:
    if not isinstance(value, str) or not SHA_RE.match(value):
        raise BarrierError("BAD_COMMIT_SHA", f"{field} must be a full 40-hex commit SHA")
    return value


def require_digests(digests: Any) -> dict[str, str]:
    if not isinstance(digests, dict) or not digests:
        raise BarrierError("BAD_DIGESTS", "at least one artifact/bundle digest is required")
    out: dict[str, str] = {}
    for key, val in digests.items():
        if not isinstance(key, str) or not key:
            raise BarrierError("BAD_DIGESTS", "digest names must be non-empty strings")
        if not isinstance(val, str) or not DIGEST_RE.match(val):
            raise BarrierError("BAD_DIGESTS", f"{key} must be sha256:<64 hex>")
        out[key] = val
    if "bundle" not in out:
        raise BarrierError("BAD_DIGESTS", "a 'bundle' digest is required")
    return dict(sorted(out.items()))


class ReleaseBarrier:
    """File-backed release barrier; every mutation holds an exclusive lock."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        expected_tenant: str | None = None,
        clock: Callable[[], _dt.datetime] = utcnow,
    ) -> None:
        self.root = Path(root)
        self.ledger_path = self.root / "ledger.jsonl"
        self.lock_path = self.root / "barrier.lock"
        self.expected_tenant = expected_tenant
        self.clock = clock

    # ---------------------------------------------------------------- ledger
    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _read_events(self) -> list[dict[str, Any]]:
        if not self.ledger_path.exists():
            return []
        events: list[dict[str, Any]] = []
        prev = GENESIS
        with open(self.ledger_path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise BarrierError("LEDGER_CORRUPT", f"line {n} is not JSON") from exc
                body = {k: v for k, v in ev.items() if k != "event_digest"}
                if ev.get("prev_digest") != prev or sha256_hex(canonical(body)) != ev.get("event_digest"):
                    raise BarrierError("LEDGER_TAMPERED", f"hash chain broken at line {n}")
                prev = ev["event_digest"]
                events.append(ev)
        return events

    def _append(self, events: list[dict[str, Any]], kind: str, candidate_id: str | None, **data: Any) -> dict[str, Any]:
        prev = events[-1]["event_digest"] if events else GENESIS
        body = {
            "schema": SCHEMA,
            "seq": len(events) + 1,
            "kind": kind,
            "candidate_id": candidate_id,
            "at": iso(self.clock()),
            "prev_digest": prev,
            "data": data,
        }
        ev = dict(body, event_digest=sha256_hex(canonical(body)))
        with open(self.ledger_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        events.append(ev)
        return ev

    # ----------------------------------------------------------------- state
    @staticmethod
    def _replay(events: list[dict[str, Any]]) -> dict[str, Any]:
        cands: dict[str, dict[str, Any]] = {}
        fence: dict[str, Any] | None = None
        production: str | None = None
        nonces: set[str] = set()
        for ev in events:
            kind, cid, d = ev["kind"], ev["candidate_id"], ev["data"]
            if kind == "recorded":
                cands[cid] = {
                    "record": d["record"],
                    "state": RECORDED,
                    "history": [{"at": ev["at"], "state": RECORDED, "reason": "recorded"}],
                    "parity": None,
                    "proof": None,
                    "reason": None,
                }
                continue
            if kind == "deploy_fence_acquired":
                fence = {"candidate_id": cid, "token": d["token"], "publisher_run_id": d["publisher_run_id"]}
            elif kind == "deploy_fence_released":
                if fence is not None and fence["token"] == d["token"]:
                    fence = None
            elif kind == "production_set":
                production = cid
            if kind == "authorization_accepted":
                nonces.add(d["nonce"])
            c = cands.get(cid) if cid else None
            if c is None:
                continue
            if kind == "parity_observed":
                c["parity"] = d
            elif kind == "execution_proof":
                c["proof"] = d
            new_state = d.get("state")
            if new_state:
                c["state"] = new_state
                c["history"].append({"at": ev["at"], "state": new_state, "reason": d.get("reason") or kind})
                if d.get("reason"):
                    c["reason"] = d["reason"]
        return {"candidates": cands, "fence": fence, "production": production, "nonces": nonces}

    @staticmethod
    def _get(st: dict[str, Any], cid: str) -> dict[str, Any]:
        c = st["candidates"].get(cid)
        if c is None:
            raise BarrierError("UNKNOWN_CANDIDATE", str(cid))
        return c

    # ------------------------------------------------------------- commands
    def record_candidate(
        self,
        candidate_id: str,
        commit_sha: str,
        digests: dict[str, str],
        *,
        target_base_sha: str,
        source_ref: str = "refs/heads/main",
    ) -> dict[str, Any]:
        if not isinstance(candidate_id, str) or not ID_RE.match(candidate_id):
            raise BarrierError("BAD_CANDIDATE_ID", repr(candidate_id))
        commit_sha = require_sha(commit_sha, "commit_sha")
        target_base_sha = require_sha(target_base_sha, "target_base_sha")
        digests = require_digests(digests)
        with self._locked():
            events = self._read_events()
            st = self._replay(events)
            if candidate_id in st["candidates"]:
                existing = st["candidates"][candidate_id]["record"]
                code = "DUPLICATE_CANDIDATE" if (
                    existing["commit_sha"] == commit_sha and existing["digests"] == digests
                ) else "IMMUTABLE_CANDIDATE_CONFLICT"
                raise BarrierError(code, f"{candidate_id} is already recorded; candidate records are immutable")
            for other_id, other in st["candidates"].items():
                if other["record"]["commit_sha"] == commit_sha and other["record"]["digests"] != digests:
                    raise BarrierError("DIGEST_DRIFT_FOR_COMMIT", f"{commit_sha} already recorded as {other_id} with different digests")
            seq = 1 + max((c["record"]["sequence"] for c in st["candidates"].values()), default=0)
            record = {
                "schema": SCHEMA,
                "candidate_id": candidate_id,
                "commit_sha": commit_sha,
                "target_base_sha": target_base_sha,
                "source_ref": source_ref,
                "digests": digests,
                "sequence": seq,
                "recorded_at": iso(self.clock()),
            }
            record["record_digest"] = sha256_hex(canonical(record))
            self._append(events, "recorded", candidate_id, record=record, state=RECORDED, reason="recorded")
            # A newer revision supersedes older revisions that were never promoted.
            for other_id, other in st["candidates"].items():
                if other["state"] == RECORDED:
                    self._append(events, "superseded", other_id, state=SUPERSEDED,
                                 reason=f"superseded_by:{candidate_id}", superseded_by=candidate_id)
            return record

    def verify_record(self, candidate_id: str) -> dict[str, Any]:
        with self._locked():
            st = self._replay(self._read_events())
            rec = dict(self._get(st, candidate_id)["record"])
        digest = rec.pop("record_digest")
        if sha256_hex(canonical(rec)) != digest:
            raise BarrierError("RECORD_TAMPERED", candidate_id)
        rec["record_digest"] = digest
        return rec

    def _check_authorization(self, st: dict[str, Any], candidate_id: str, c: dict[str, Any], auth: Any) -> None:
        if not isinstance(auth, dict):
            raise BarrierError("AUTHORIZATION_REQUIRED", "promotion needs a bounded authorization")
        rec = c["record"]
        for field in ("authorization_id", "candidate_id", "commit_sha", "bundle_digest", "expires_at", "nonce", "tenant"):
            if not auth.get(field):
                raise BarrierError("AUTHORIZATION_MALFORMED", f"missing {field}")
        if auth.get("revoked") is True:
            raise BarrierError("AUTHORIZATION_REVOKED", str(auth["authorization_id"]))
        if auth["candidate_id"] != candidate_id or auth["commit_sha"] != rec["commit_sha"]:
            raise BarrierError("AUTHORIZATION_REVISION_MISMATCH", "authorization is bound to a different candidate revision")
        if auth["bundle_digest"] != rec["digests"]["bundle"]:
            raise BarrierError("AUTHORIZATION_DIGEST_MISMATCH", "authorization is bound to a different bundle digest")
        if self.expected_tenant is not None and auth["tenant"] != self.expected_tenant:
            raise BarrierError("AUTHORIZATION_WRONG_TENANT", str(auth["tenant"]))
        # Expiry is evaluated now, at execution time, never at enqueue time.
        if parse_ts(auth["expires_at"]) <= self.clock():
            raise BarrierError("STALE_AUTHORIZATION", "authorization expired; revalidation with a fresh authorization is required")
        if auth["nonce"] in st["nonces"]:
            raise BarrierError("AUTHORIZATION_NONCE_REPLAYED", str(auth["nonce"]))

    def begin_promotion(self, candidate_id: str, *, publisher_run_id: str, authorization: dict[str, Any] | None) -> dict[str, Any]:
        """Acquire the deploy fence and start promoting ``candidate_id``."""
        if not publisher_run_id:
            raise BarrierError("PUBLISHER_RUN_REQUIRED", "publisher_run_id is required")
        with self._locked():
            events = self._read_events()
            st = self._replay(events)
            c = self._get(st, candidate_id)
            if st["fence"] is not None:
                raise BarrierError("OVERLAPPING_DEPLOY", f"deploy fence held by {st['fence']['candidate_id']} (run {st['fence']['publisher_run_id']})")
            if c["state"] != RECORDED:
                raise BarrierError("CANDIDATE_NOT_PROMOTABLE", f"{candidate_id} is {c['state']}")
            prod = st["production"]
            if prod is not None and prod != candidate_id:
                p = st["candidates"][prod]
                if not self._barrier_open(p, self.clock()):
                    raise BarrierError("RELEASE_BARRIER_CLOSED", f"production candidate {prod} is {p['state']}; source+runtime parity and verified execution proof are required before the next promotion")
            self._check_authorization(st, candidate_id, c, authorization)
            token = sha256_hex(canonical({"candidate_id": candidate_id, "run": str(publisher_run_id), "n": len(events)}))
            self._append(events, "authorization_accepted", candidate_id,
                         authorization_id=authorization["authorization_id"], nonce=authorization["nonce"],
                         expires_at=authorization["expires_at"], tenant=authorization["tenant"])
            self._append(events, "deploy_fence_acquired", candidate_id, token=token,
                         publisher_run_id=str(publisher_run_id), state=PROMOTING, reason="deploy_started")
            return {"candidate_id": candidate_id, "fence_token": token, "state": PROMOTING}

    @staticmethod
    def _held_by(st: dict[str, Any], candidate_id: str, token: str) -> None:
        fence = st["fence"]
        if fence is None or fence["candidate_id"] != candidate_id or fence["token"] != token:
            raise BarrierError("FENCE_NOT_HELD", candidate_id)

    def finish_promotion(self, candidate_id: str, *, fence_token: str, deployed_commit_sha: str, deployed_bundle_digest: str) -> dict[str, Any]:
        with self._locked():
            events = self._read_events()
            st = self._replay(events)
            c = self._get(st, candidate_id)
            self._held_by(st, candidate_id, fence_token)
            if c["state"] != PROMOTING:
                raise BarrierError("CANDIDATE_NOT_PROMOTING", f"{candidate_id} is {c['state']}")
            rec = c["record"]
            self._append(events, "deploy_finished", candidate_id, deployed_commit_sha=deployed_commit_sha,
                         deployed_bundle_digest=deployed_bundle_digest)
            if deployed_commit_sha != rec["commit_sha"] or deployed_bundle_digest != rec["digests"]["bundle"]:
                self._append(events, "deploy_mismatch", candidate_id, state=FAILED, reason="deployed_artifact_mismatch")
                self._append(events, "deploy_fence_released", candidate_id, token=fence_token)
                raise BarrierError("DEPLOYED_ARTIFACT_MISMATCH", candidate_id)
            self._append(events, "promoted", candidate_id, state=PROMOTED, reason="deploy_finished")
            prev = st["production"]
            if prev is not None and prev != candidate_id and st["candidates"][prev]["state"] == VERIFIED:
                self._append(events, "superseded", prev, state=SUPERSEDED,
                             reason=f"displaced_by_promotion:{candidate_id}", superseded_by=candidate_id)
            self._append(events, "production_set", candidate_id)
            self._append(events, "deploy_fence_released", candidate_id, token=fence_token)
            return {"candidate_id": candidate_id, "state": PROMOTED}

    def fail_promotion(self, candidate_id: str, *, fence_token: str, reason: str = "deploy_failed") -> dict[str, Any]:
        with self._locked():
            events = self._read_events()
            st = self._replay(events)
            self._get(st, candidate_id)
            self._held_by(st, candidate_id, fence_token)
            self._append(events, "deploy_failed", candidate_id, state=FAILED, reason=reason)
            self._append(events, "deploy_fence_released", candidate_id, token=fence_token)
            return {"candidate_id": candidate_id, "state": FAILED}

    def cancel_publisher(self, candidate_id: str, *, publisher_run_id: str) -> dict[str, Any]:
        """The publisher run was cancelled. Result is CANCELLED, never FAILED or SUPERSEDED."""
        with self._locked():
            events = self._read_events()
            st = self._replay(events)
            c = self._get(st, candidate_id)
            fence = st["fence"]
            if fence is not None and fence["candidate_id"] == candidate_id:
                if fence["publisher_run_id"] != str(publisher_run_id):
                    raise BarrierError("FENCE_PUBLISHER_MISMATCH", str(publisher_run_id))
                self._append(events, "publisher_cancelled", candidate_id, state=CANCELLED,
                             reason=f"publisher_cancelled:{publisher_run_id}")
                self._append(events, "deploy_fence_released", candidate_id, token=fence["token"])
                return {"candidate_id": candidate_id, "state": CANCELLED}
            if c["state"] == RECORDED:
                self._append(events, "publisher_cancelled", candidate_id, state=CANCELLED,
                             reason=f"publisher_cancelled:{publisher_run_id}")
                return {"candidate_id": candidate_id, "state": CANCELLED}
            if c["state"] == CANCELLED:
                return {"candidate_id": candidate_id, "state": CANCELLED}
            raise BarrierError("CANDIDATE_NOT_CANCELLABLE", f"{candidate_id} is {c['state']}")

    def observe_runtime(
        self,
        candidate_id: str,
        *,
        runtime_commit_sha: str | None,
        runtime_bundle_digest: str | None,
        source_commit_sha: str | None,
    ) -> dict[str, Any]:
        """Record a source/runtime parity observation for the production candidate."""
        with self._locked():
            events = self._read_events()
            st = self._replay(events)
            c = self._get(st, candidate_id)
            if st["production"] != candidate_id or c["state"] not in (PROMOTED, VERIFIED):
                raise BarrierError("NOT_PRODUCTION_CANDIDATE", f"{candidate_id} is {c['state']}")
            rec = c["record"]
            obs: dict[str, Any] = {
                "runtime_commit_sha": runtime_commit_sha,
                "runtime_bundle_digest": runtime_bundle_digest,
                "source_commit_sha": source_commit_sha,
                "observed_at": iso(self.clock()),
            }
            if not runtime_commit_sha or not runtime_bundle_digest or not source_commit_sha:
                obs["parity"] = "UNKNOWN"
                self._append(events, "parity_observed", candidate_id, **obs)
                return {"candidate_id": candidate_id, "parity": "UNKNOWN", "state": c["state"]}
            source_ok = source_commit_sha == rec["commit_sha"]
            runtime_ok = runtime_commit_sha == rec["commit_sha"] and runtime_bundle_digest == rec["digests"]["bundle"]
            previously_matched = bool(c["parity"] and c["parity"].get("parity") == "MATCH")
            if source_ok and runtime_ok:
                obs["parity"] = "MATCH"
                self._append(events, "parity_observed", candidate_id, **obs)
                self._maybe_verify(events, candidate_id)
            else:
                obs["parity"] = "BROKEN"
                self._append(events, "parity_observed", candidate_id, **obs)
                if not source_ok:
                    self._append(events, "parity_broken", candidate_id, state=FAILED, reason="source_moved")
                elif previously_matched or c["state"] == VERIFIED:
                    self._append(events, "parity_broken", candidate_id, state=ROLLED_BACK, reason="runtime_rolled_back")
                elif runtime_bundle_digest != rec["digests"]["bundle"] and runtime_commit_sha == rec["commit_sha"]:
                    self._append(events, "parity_broken", candidate_id, state=FAILED, reason="runtime_bundle_drift")
                # else: runtime has not converged yet; candidate stays PROMOTED and the barrier stays closed.
            c2 = self._replay(events)["candidates"][candidate_id]
            return {"candidate_id": candidate_id, "parity": obs["parity"], "state": c2["state"], "reason": c2["reason"]}

    def attach_execution_proof(self, candidate_id: str, proof: dict[str, Any] | None) -> dict[str, Any]:
        """Attach an independently verified execution proof (read-only consumption)."""
        with self._locked():
            events = self._read_events()
            st = self._replay(events)
            c = self._get(st, candidate_id)
            if st["production"] != candidate_id or c["state"] not in (PROMOTED, VERIFIED):
                raise BarrierError("NOT_PRODUCTION_CANDIDATE", f"{candidate_id} is {c['state']}")
            rec = c["record"]
            if not isinstance(proof, dict):
                raise BarrierError("EXECUTION_PROOF_REQUIRED", "no proof supplied")
            reasons = []
            if proof.get("verified") is not True:
                reasons.append("not_verified")
            if proof.get("synthetic") is True:
                reasons.append("synthetic_proof_not_production_evidence")
            if proof.get("commit_sha") != rec["commit_sha"]:
                reasons.append("commit_mismatch")
            if proof.get("bundle_digest") != rec["digests"]["bundle"]:
                reasons.append("bundle_digest_mismatch")
            if self.expected_tenant is not None and proof.get("tenant") != self.expected_tenant:
                reasons.append("wrong_tenant")
            if proof.get("revoked") is True:
                reasons.append("revoked")
            pd = proof.get("proof_digest")
            if not isinstance(pd, str) or not DIGEST_RE.match(pd):
                reasons.append("missing_proof_digest")
            if proof.get("expires_at") is not None and parse_ts(proof["expires_at"]) <= self.clock():
                reasons.append("expired")
            self._append(events, "execution_proof", candidate_id, proof_digest=pd, accepted=not reasons,
                         reasons=reasons, attached_at=iso(self.clock()), expires_at=proof.get("expires_at"))
            if reasons:
                self._append(events, "execution_proof_rejected", candidate_id, state=FAILED,
                             reason="execution_proof_rejected:" + ",".join(reasons))
                raise BarrierError("EXECUTION_PROOF_REJECTED", ",".join(reasons))
            self._maybe_verify(events, candidate_id)
            return {"candidate_id": candidate_id, "state": self._replay(events)["candidates"][candidate_id]["state"]}

    @staticmethod
    def _proof_status(proof: dict[str, Any] | None, now: _dt.datetime) -> str:
        if not proof:
            return "ABSENT"
        if proof.get("accepted") is not True:
            return "REJECTED"
        # Older events discarded expiry. Require fresh evidence for those records.
        if "expires_at" not in proof:
            return "UNKNOWN"
        if proof["expires_at"] is not None and parse_ts(proof["expires_at"]) <= now:
            return "EXPIRED"
        return "VERIFIED"

    @classmethod
    def _evidence_current(cls, candidate: dict[str, Any], now: _dt.datetime) -> bool:
        return ((candidate["parity"] or {}).get("parity") == "MATCH"
                and cls._proof_status(candidate["proof"], now) == "VERIFIED")

    @classmethod
    def _barrier_open(cls, candidate: dict[str, Any], now: _dt.datetime) -> bool:
        # VERIFIED records a past transition. Recheck the latest evidence at admission.
        return candidate["state"] == VERIFIED and cls._evidence_current(candidate, now)

    def _maybe_verify(self, events: list[dict[str, Any]], candidate_id: str) -> None:
        st = self._replay(events)
        c = st["candidates"][candidate_id]
        if c["state"] != PROMOTED or st["production"] != candidate_id:
            return
        if self._evidence_current(c, self.clock()):
            self._append(events, "verified", candidate_id, state=VERIFIED, reason="parity_and_execution_proof")

    # --------------------------------------------------------------- queries
    def status(self) -> dict[str, Any]:
        with self._locked():
            events = self._read_events()
            st = self._replay(events)
        prod = st["production"]
        now = self.clock()
        barrier_open = prod is None or self._barrier_open(st["candidates"][prod], now)
        return {
            "schema": SCHEMA,
            "production_candidate": prod,
            "production_state": st["candidates"][prod]["state"] if prod else None,
            "release_barrier": "OPEN" if barrier_open else "CLOSED",
            "next_promotion_permitted": barrier_open and st["fence"] is None,
            "deploy_fence": st["fence"],
            "candidates": {
                cid: {
                    "state": c["state"],
                    "reason": c["reason"],
                    "commit_sha": c["record"]["commit_sha"],
                    "target_base_sha": c["record"]["target_base_sha"],
                    "digests": c["record"]["digests"],
                    "sequence": c["record"]["sequence"],
                    "recorded_at": c["record"]["recorded_at"],
                    "record_digest": c["record"]["record_digest"],
                    "parity": (c["parity"] or {}).get("parity", "UNKNOWN"),
                    "execution_proof": self._proof_status(c["proof"], now),
                    "history": c["history"],
                }
                for cid, c in sorted(st["candidates"].items(), key=lambda kv: kv[1]["record"]["sequence"])
            },
            "ledger_events": len(events),
        }

    def promotion_decision(self, candidate_id: str) -> dict[str, Any]:
        """Read-only gate used by the workflow hook before any promotion job."""
        s = self.status()
        c = s["candidates"].get(candidate_id)
        base = {"candidate_id": candidate_id, "production_candidate": s["production_candidate"],
                "production_state": s["production_state"]}
        if c is None:
            return dict(base, permitted=False, reason="UNKNOWN_CANDIDATE")
        if c["state"] != RECORDED:
            return dict(base, permitted=False, reason=f"CANDIDATE_{c['state']}")
        if s["deploy_fence"] is not None:
            return dict(base, permitted=False, reason="OVERLAPPING_DEPLOY")
        if not s["next_promotion_permitted"]:
            return dict(base, permitted=False, reason="RELEASE_BARRIER_CLOSED")
        return dict(base, permitted=True, reason="BARRIER_OPEN")
