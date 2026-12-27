"""Private local diagnostic; does not fetch, publish, mutate or grant authority.

Inputs must be authenticated GitHub metadata and pinned source packet. Use complete
archive hash, not a lossy normalization of rejected and potentially malformed data.
"""
from datetime import datetime
import hashlib
from typing import Any

from scripts import observe_ouroboros_frontier as observer

# Only a reviewed fixed error code may become an internal dedup candidate.
# Do not promote other observer errors without a reviewed classification.
QUALIFIED_REASONS = frozenset({"EXECUTION_PROVIDER_BINDING_INVALID"})


def diagnose(archive: bytes, *, expected: dict, run: dict, artifact: dict,
             observation: dict, now: datetime) -> dict[str, Any] | None:
    """Return bounded diagnostics only on exact rejected observation revalidation.

    No raw source, recommendation or exception text leaves this function.
    Equality of distinct complete archives is not inferred.
    """
    try:
        if observer.validate_run_status(expected, run, now) is not None:
            return None
        projected, observed = observer._run_identity(run, observer._clock(now))
        archive_sha = observer._artifact_metadata(archive, run, artifact)
        if len(archive) != artifact["size_in_bytes"]:
            return None
        public = observer._summary(expected, "REJECTED", "REVIEW_RECEIPT_REJECTED",
                                   run=projected, observed=observed)
        if not observer._same(public, observation):
            return None
        try:
            observer.observe_receipt(archive, expected=expected, run=run,
                                     artifact=artifact, now=now)
        except observer.ObservationError as exc:
            if len(exc.args) != 1 or type(exc.args[0]) is not str or exc.args[0] not in QUALIFIED_REASONS:
                return None
            return {"reason": exc.args[0], "archive_sha256": archive_sha,
                    "observation_sha256": public["observation_sha256"],
                    "artifact_id": artifact["id"], "run_id": run["id"],
                    "controller_revision": expected["controller_revision"],
                    "candidate_set_sha256": expected["candidate_set_sha256"]}
        return None
    except (observer.ObservationError, KeyError, TypeError, ValueError, OverflowError, RecursionError, AttributeError):
        return None


def classify_pair(old: dict, new: dict, *, old_archive: bytes, new_archive: bytes,
                  old_run: dict, new_run: dict, old_artifact: dict, new_artifact: dict,
                  expected: dict, old_base: str, new_base: str, now: datetime) -> str:
    """Revalidate both archives; no external authority tokens or side effects.

    Exact archive identity is mandatory until a non-lossy reviewed evidence
    equivalence specification exists. This never executes the proposal action.
    """
    from scripts.brain_frontier_rejected_rollover import classify
    try:
        a = diagnose(old_archive, expected=expected, run=old_run, artifact=old_artifact,
                     observation=old["ouroboros_observation"], now=now)
        b = diagnose(new_archive, expected=expected, run=new_run, artifact=new_artifact,
                     observation=new["ouroboros_observation"], now=now)
        if a is None or b is None:
            return "REVIEW"
        # An immutable artifact cannot be owned by both distinct run IDs.
        # A repository transfer or replacement requires fresh review as well.
        if (a["artifact_id"] == b["artifact_id"]
                or old_run["repository"]["id"] != new_run["repository"]["id"]):
            return "REVIEW"
        return classify(old, new, old_base=old_base, new_base=new_base, now=now,
                        old_rejection=(a["reason"], a["archive_sha256"]),
                        new_rejection=(b["reason"], b["archive_sha256"]))
    except (KeyError, TypeError, ValueError):
        return "REVIEW"
