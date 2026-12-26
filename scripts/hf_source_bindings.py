#!/usr/bin/env python3
"""Reviewed GitHub source bindings for the Hugging Face ecosystem manifest.

Issue szl-holdings/a11oy#4619. A curated, reviewed JSON file declares, for
published Hub items whose canonical GitHub source is established, the exact
GitHub repository, the exact source commit (or a protected-main tracking
probe that is verified at every check), the release/CI evidence, the claim
status, and the limitations. Items without a declared binding are UNBOUND:
still inventoried, still counted, never silently presented as source-mirrors.

Fail-closed rules enforced here and by the generator's --check:

* a binding entry is structurally valid or nothing loads;
* a BOUND entry requires a valid GitHub repository id, an exact 40-hex source
  commit (or an explicit protected-main tracking probe), and an https
  backlink;
* claim status is a closed set; a value outside it is an unauthorized
  readiness inference and is rejected;
* entries marked required must be BOUND or the check fails;
* a protected-main tracking probe that no longer matches the manifest's
  recorded observation is a stale binding and drifts the check.

Pure stdlib; no network in this module.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

SCHEMA = "szl.hf-github-source-bindings/v1"
DEFAULT_PATH = Path(__file__).resolve().parents[1] / "docs" / "hf-github-source-bindings.v1.json"

GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")
URL_RE = re.compile(r"^https://[^\s]+$")
REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")

TRACKING_PROTECTED_MAIN = "protected-main"

# Closed claim-status set. Anything outside it — in particular any value that
# asserts production readiness from Hugging Face runtime state — is rejected
# as an unauthorized readiness inference.
CLAIM_INVENTORY = "inventory"
CLAIM_SOURCE_MIRROR = "source-mirror"
CLAIM_GENERATED_MIRROR = "generated-mirror"
CLAIM_RESTRICTED_INVENTORY = "restricted-inventory"
CLAIM_FOLDED_SOURCE_ONLY = "folded-source-only"
CLAIM_REVIVED_PUBLIC_BY_OWNER_DIRECTION = "revived-public-by-owner-direction"
CLAIM_STATUSES = frozenset({
    CLAIM_INVENTORY,
    CLAIM_SOURCE_MIRROR,
    CLAIM_GENERATED_MIRROR,
    CLAIM_RESTRICTED_INVENTORY,
    CLAIM_FOLDED_SOURCE_ONLY,
    CLAIM_REVIVED_PUBLIC_BY_OWNER_DIRECTION,
})

BINDING_BOUND = "BOUND"
BINDING_UNBOUND = "UNBOUND"


class BindingError(ValueError):
    """A binding file or entry cannot support a source-binding claim."""


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise BindingError(message)


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise BindingError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise BindingError("non-finite JSON number")


def load_bindings(path: Path | None = None) -> dict[str, Any]:
    """Load and fully validate the curated binding file."""
    target = Path(path) if path is not None else DEFAULT_PATH
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise BindingError(f"binding file is missing: {target}: {exc}") from exc
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                              parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise BindingError(f"binding file is not strict JSON: {target}: {exc}") from exc
    validate_binding_document(document)
    return document


def validate_binding_document(document: Any) -> None:
    _require(isinstance(document, Mapping), "binding document must be an object")
    _require(document.get("schema") == SCHEMA, "binding schema mismatch")
    entries = document.get("entries")
    _require(isinstance(entries, list), "binding entries must be a list")
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        validate_binding_entry(entry)
        key = (entry["repoType"], entry["id"])
        _require(key not in seen, f"duplicate binding entry for {key}")
        seen.add(key)
    required = document.get("required_ids")
    _require(isinstance(required, list), "required_ids must be a list")
    for required_entry in required:
        _require(isinstance(required_entry, Mapping), "required_ids entries must be objects")
        key = (required_entry.get("repoType"), required_entry.get("id"))
        _require(key in seen, f"required binding {key} is not declared")
    governance = document.get("governanceExceptions")
    _require(isinstance(governance, list), "governanceExceptions must be a list")
    for exception in governance:
        validate_governance_exception(exception)


def validate_binding_entry(entry: Any) -> None:
    _require(isinstance(entry, Mapping), "binding entry must be an object")
    repo_type = entry.get("repoType")
    _require(repo_type in ("model", "dataset", "space", "kernel"), "binding repoType invalid")
    item_id = entry.get("id")
    _require(isinstance(item_id, str) and REPO_ID_RE.fullmatch(item_id) is not None,
             f"binding id invalid: {item_id!r}")
    claim_status = entry.get("claimStatus")
    _require(claim_status in CLAIM_STATUSES,
             f"binding claimStatus {claim_status!r} is not an admitted status "
             "(unauthorized readiness inference is rejected)")
    limitations = entry.get("limitations")
    _require(isinstance(limitations, str) and limitations.strip() != "",
             f"binding {item_id} limitations must be a non-empty string")
    github = entry.get("github")
    _require(isinstance(github, Mapping), f"binding {item_id} github block required")
    repository = github.get("repository")
    _require(isinstance(repository, str) and GITHUB_REPO_RE.fullmatch(repository) is not None,
             f"binding {item_id} github.repository invalid")
    backlink = github.get("backlinkUrl")
    _require(isinstance(backlink, str) and URL_RE.fullmatch(backlink) is not None,
             f"binding {item_id} requires an https backlink")
    release_evidence = entry.get("releaseEvidence")
    if release_evidence is not None:
        _require(isinstance(release_evidence, Mapping),
                 f"binding {item_id} releaseEvidence must be an object")
        evidence_url = release_evidence.get("url")
        _require(isinstance(evidence_url, str) and URL_RE.fullmatch(evidence_url) is not None,
                 f"binding {item_id} releaseEvidence.url must be https")
        _require(isinstance(release_evidence.get("note"), str),
                 f"binding {item_id} releaseEvidence.note must be a string")
    commit = github.get("commit")
    tracking = github.get("tracking")
    unbound_reason = github.get("unboundReason")
    if tracking == TRACKING_PROTECTED_MAIN:
        _require(commit is None,
                 f"binding {item_id} tracks protected main and must not pin a commit")
        probe = entry.get("runtimeProbe")
        _require(isinstance(probe, Mapping) and isinstance(probe.get("url"), str)
                 and URL_RE.fullmatch(probe["url"]) is not None,
                 f"binding {item_id} tracking {TRACKING_PROTECTED_MAIN} requires a runtimeProbe url")
        _require(probe.get("kind") == "build-info",
                 f"binding {item_id} runtimeProbe kind must be build-info")
    else:
        _require(tracking is None, f"binding {item_id} tracking value invalid")
        _require(commit is None or (isinstance(commit, str) and GIT_SHA_RE.fullmatch(commit) is not None),
                 f"binding {item_id} github.commit must be a 40-character Git SHA")
        _require((commit is None) != (unbound_reason is None),
                 f"binding {item_id} requires exactly one of github.commit or github.unboundReason")
    required = entry.get("required")
    _require(required is None or type(required) is bool, f"binding {item_id} required flag invalid")
    if required is True:
        _require(commit is not None or tracking == TRACKING_PROTECTED_MAIN,
                 f"binding {item_id} is required and must be bound exactly")


def validate_governance_exception(exception: Any) -> None:
    _require(isinstance(exception, Mapping), "governance exception must be an object")
    item_id = exception.get("id")
    _require(isinstance(item_id, str) and REPO_ID_RE.fullmatch(item_id) is not None,
             "governance exception id invalid")
    history = exception.get("historicalDisposition")
    _require(isinstance(history, Mapping), f"governance exception {item_id} needs historicalDisposition")
    _require(isinstance(history.get("action"), str) and history["action"].strip() != "",
             f"governance exception {item_id} historical action required")
    _require(isinstance(history.get("registry"), str) and history["registry"].strip() != "",
             f"governance exception {item_id} registry path required")
    current = exception.get("currentState")
    _require(isinstance(current, str) and current.strip() != "",
             f"governance exception {item_id} currentState required")
    review = exception.get("review")
    _require(isinstance(review, Mapping), f"governance exception {item_id} review required")
    _require(isinstance(review.get("record"), str) and URL_RE.fullmatch(review["record"]) is not None,
             f"governance exception {item_id} review.record must be https")
    limitations = exception.get("limitations")
    _require(isinstance(limitations, str) and limitations.strip() != "",
             f"governance exception {item_id} limitations required")


def binding_index(document: Mapping[str, Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
    return {(entry["repoType"], entry["id"]): entry
            for entry in document.get("entries", [])}


def required_missing(document: Mapping[str, Any],
                     inventory: Mapping[str, Any]) -> list[str]:
    """Ids marked required whose item is absent from the live inventory."""
    missing = []
    for entry in document.get("required_ids", []):
        repo_type, item_id = entry.get("repoType"), entry.get("id")
        rows = inventory.get({"model": "models", "dataset": "datasets",
                              "space": "spaces", "kernel": "kernels"}[repo_type], [])
        if not any(isinstance(row, Mapping) and row.get("id") == item_id for row in rows):
            missing.append(f"{repo_type}:{item_id}")
    return missing


def main() -> int:
    """Load, validate, and report the curated binding file; exit 0 only when valid."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bindings", type=Path, default=None)
    parser.add_argument("--manifest", type=Path, default=None,
                        help="Also verify required ids against this manifest.")
    args = parser.parse_args()
    try:
        document = load_bindings(args.bindings)
        summary = {
            "schema": SCHEMA,
            "state": "VALID",
            "entries": len(document["entries"]),
            "required": len(document["required_ids"]),
            "governanceExceptions": len(document["governanceExceptions"]),
        }
        if args.manifest is not None:
            manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
            missing = required_missing(document, manifest.get("inventory", {}))
            summary["requiredMissing"] = missing
            if missing:
                summary["state"] = "INVALID"
        print(json.dumps(summary, indent=2))
        return 0 if summary["state"] == "VALID" else 1
    except BindingError as exc:
        print(json.dumps({"schema": SCHEMA, "state": "INVALID", "reason": str(exc)}, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
