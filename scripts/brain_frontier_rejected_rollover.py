from __future__ import annotations

"""Read-only candidate rollover classifier; never grants review or publication."""
import copy
import hashlib
import json
import re
from datetime import datetime, timezone

SCHEMA = "szl.a11oy.brain-frontier-holographic-v7/v1"
OBS_SCHEMA = "szl.ouroboros.frontier-observation/v1"
VOLATILE = (
    ("snapshot_sha256",),
    ("ouroboros_observation","observation_sha256"),
    ("ouroboros_observation","freshness","expires_at"),
    ("ouroboros_observation","freshness","observed_at"),
    ("ouroboros_observation","run","id"),
    ("ouroboros_observation","run","updated_at"),
    ("ouroboros_observation","run","url"),
)
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX40 = re.compile(r"[0-9a-f]{40}")
REASON = re.compile(r"[A-Z][A-Z0-9_]{2,80}")
GENERIC = "REVIEW_RECEIPT_REJECTED"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def pin(value, pattern):
    return type(value) is str and bool(pattern.fullmatch(value)) and any(c != "0" for c in value)


def utc(value):
    if type(value) is not str or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value):
        raise ValueError("timestamp")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def validated(snapshot, now):
    if snapshot["schema"] != SCHEMA or digest({k:v for k,v in snapshot.items() if k!="snapshot_sha256"}) != snapshot["snapshot_sha256"]:
        return None
    obs = snapshot["ouroboros_observation"]
    if (obs["schema"] != OBS_SCHEMA or obs["state"] != "REJECTED" or obs["reason"] != GENERIC
            or obs["artifact"] is not None or digest({k:v for k,v in obs.items() if k!="observation_sha256"}) != obs["observation_sha256"]):
        return None
    if any(value is not None for value in obs["observation"].values()):
        return None
    authority = ("execution","merge","promotion","provider_mutation","training")
    if any(snapshot["authority"][k] != "NONE" or obs["authority"][k] != "NONE" for k in authority):
        return None
    if any(obs["claims"][k] is not False for k in
           ("private_graph_loaded","production_verified","review_is_accepted_truth","signature_verified")):
        return None
    f,r=obs["freshness"],obs["run"]
    observed,expires,updated = utc(f["observed_at"]),utc(f["expires_at"]),utc(r["updated_at"])
    if (type(f["max_age_seconds"]) is not int or f["max_age_seconds"] != 21600
            or (expires-observed).total_seconds()!=21600 or not observed == updated <= now < expires
            or r["status"]!="completed" or r["conclusion"]!="success" or r["attempt"] != 1
            or type(r["attempt"]) is not int or type(r["id"]) is not int or r["id"]<=0
            or r["url"] != f"https://github.com/szl-holdings/szl-ouroboros/actions/runs/{r['id']}"):
        return None
    src=obs["source"]
    if (not pin(r["head_sha"],HEX40) or r["head_sha"] != src["controller_revision"]
            or not pin(src["candidate_set_sha256"],HEX64)
            or src["candidate_set_sha256"] != snapshot["sources"]["second_brain"]["candidate_set_sha256"]):
        return None
    result=copy.deepcopy(snapshot)
    for path in VOLATILE:
        node=result
        for k in path[:-1]: node=node[k]
        del node[path[-1]]
    return result, observed, r["id"]


def classify(old, new, *, old_base, new_base, now, old_rejection=None, new_rejection=None):
    """Audit-only eligibility, not action. Rejection tuples must come from a trusted,
    independently validated observer: (bounded reason code, substantive evidence digest).
    Missing or generic compressed reason, changed evidence, stale input => REVIEW.
    Caller must bind trusted private rejection evidence to exact immutable snapshot.
    """
    try:
        if not pin(old_base, HEX40) or old_base != new_base or not isinstance(now,datetime) or now.utcoffset() != timezone.utc.utcoffset(None):
            return "REVIEW"
        if (type(old_rejection) is not tuple or type(new_rejection) is not tuple
            or len(old_rejection)!=2 or old_rejection!=new_rejection
            or not pin(old_rejection[1],HEX64)
            or type(old_rejection[0]) is not str or not REASON.fullmatch(old_rejection[0])
            or old_rejection[0] in {GENERIC,"UNKNOWN","UNAVAILABLE"}):
            return "REVIEW"
        a,b=validated(old,now),validated(new,now)
        if a is None or b is None or digest(a[0]) != digest(b[0]) or not a[1]<b[1] or not a[2]<b[2]:
            return "REVIEW"
        return "AUDIT_ONLY_CANDIDATE"
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        return "REVIEW"
