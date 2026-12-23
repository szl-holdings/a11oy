#!/usr/bin/env python3
"""Generate a GitHub-backed Hugging Face ecosystem manifest for SZLHOLDINGS."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import datetime as dt
import hashlib
import http.client
import json
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

try:
    from scripts.hf_public_inventory import KINDS, MAX_PAGES, MAX_ITEMS, InventoryError, REPO, public_get, next_url, reserved_readme, validate_url
    from scripts import hf_revision_classes as revision_classes
    from scripts import hf_source_bindings as source_bindings
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from hf_public_inventory import KINDS, MAX_PAGES, MAX_ITEMS, InventoryError, REPO, public_get, next_url, reserved_readme, validate_url
    import hf_revision_classes as revision_classes
    import hf_source_bindings as source_bindings


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "huggingface-ecosystem-manifest.json"
ORG = "SZLHOLDINGS"
PAGE_LIMIT = 100
GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RFC3339_UTC_RE = re.compile(
    r"^\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])"
    r"T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|\+00:00)$"
)
RETRY_ATTEMPTS = 6
MAX_RETRY_DELAY = 60.0
RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
CHECK_REPORT_SCHEMA = "szl.hf-ecosystem-check/v1"
# Every result except CURRENT exits 1, as before; the label only says why.
CHECK_RESULTS = ("CURRENT", "DRIFT", "INVALID", "UNAVAILABLE")

# Item keys the manifest may carry — nothing else. A generated item cannot
# smuggle a readiness, approval, or production field past --check, so no
# readiness claim can ever be inferred from Hugging Face runtime state.
ITEM_KEYS = frozenset({
    "id", "repoType", "private", "gated", "disabled", "sdk", "license",
    "sha", "lastModified", "cardSemanticSha256", "cardObservation",
    "createdAt", "tags", "claimStatus", "evidenceUrls", "unsafeFlags",
    "sourceBinding", "limitations",
})

SOURCE_BINDING_POLICY = (
    "Each item carries a reviewed GitHub source binding: BOUND names the "
    "exact GitHub repository and either an exact 40-hex source commit or a "
    "protected-main tracking probe verified at every check, with release/CI "
    "evidence and limitations; UNBOUND is an honest inventory record and is "
    "counted in bindingCoverage, never presented as a source claim. Claim "
    "status is a closed set; readiness or production claims may not be "
    "inferred from Hugging Face runtime state such as a RUNNING stage or an "
    "anonymous HTTP 200."
)


class BindingDrift(ValueError):
    """A reviewed source binding no longer matches the live observation."""


def load_source_bindings() -> dict[str, Any]:
    """Load the reviewed binding file; a broken file is a hard failure."""
    return source_bindings.load_bindings()


def probe_build_info(url: str) -> dict[str, Any]:
    """Observe the deployed build identity of a tracked runtime (read-only)."""
    try:
        with open_url_with_retry(url, timeout=20) as response:
            raw = response.read(2_000_000 + 1)
        if len(raw) > 2_000_000:
            raise ValueError("build identity response exceeded the byte budget")
        payload = json.loads(raw.decode("utf-8"))
        build = payload.get("build") if isinstance(payload, dict) else None
        revision = build.get("revision") if isinstance(build, dict) else None
        state = build.get("state") if isinstance(build, dict) else None
        if isinstance(revision, str) and GIT_SHA_RE.fullmatch(revision) and isinstance(state, str):
            return {"state": "OBSERVED", "revision": revision, "buildState": state.upper()}
        return {"state": "INVALID", "revision": None, "buildState": None}
    except Exception as exc:
        if hub_unavailable(exc):
            raise HubUnavailable(f"build identity probe {url} could not be observed: {exc}") from exc
        return {"state": "INVALID", "revision": None, "buildState": None}


class HubUnavailable(Exception):
    """Live Hub evidence could not be observed: drift is UNKNOWN, never current."""


def hub_unavailable(error: BaseException) -> bool:
    """True only for transport failures, never for policy or evidence failures.

    401/403/404/410 and malformed or policy-violating responses are evidence
    (INVALID); only connection, timeout and 429/5xx failures are UNAVAILABLE.
    """
    if isinstance(error, HubUnavailable):
        return True
    if isinstance(error, urllib.error.HTTPError):
        return error.code in RETRYABLE_HTTP_CODES
    if isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException)):
        return True
    if isinstance(error, InventoryError) and str(error) == "HTTP_UNAVAILABLE":
        cause = error.__cause__
        return isinstance(cause, urllib.error.HTTPError) and cause.code in RETRYABLE_HTTP_CODES
    return False


class ApiItems(list[dict[str, Any]]):
    """Public rows with the endpoints actually consulted to enumerate them."""

    def __init__(self, rows: list[dict[str, Any]], endpoints: list[str]) -> None:
        super().__init__(rows)
        self.endpoints = endpoints


def retry_delay(error: BaseException, attempt: int) -> float:
    """Return a bounded provider-aware delay for one retry."""

    delay = float(min(2**attempt, MAX_RETRY_DELAY))
    if isinstance(error, urllib.error.HTTPError) and error.headers is not None:
        raw = error.headers.get("Retry-After")
        if raw:
            try:
                delay = max(delay, min(float(raw), MAX_RETRY_DELAY))
            except (TypeError, ValueError):
                pass
    return delay


def open_url_with_retry(
    url: str,
    *,
    timeout: float = 30,
    attempts: int = RETRY_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Open a live evidence URL with bounded retries and fail closed."""

    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    for attempt in range(attempts):
        try:
            return urllib.request.urlopen(url, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRYABLE_HTTP_CODES or attempt + 1 == attempts:
                raise
            retry_error: BaseException = exc
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            if attempt + 1 == attempts:
                raise
            retry_error = exc
        sleep(retry_delay(retry_error, attempt))
    raise RuntimeError("unreachable retry state")


def fetch_page(url: str) -> tuple[Any, str | None]:
    with open_url_with_retry(url) as response:
        data = json.load(response)
        link = response.headers.get("Link", "")
    next_url = None
    for part in link.split(","):
        match = re.search(r'<([^>]+)>\s*;\s*rel="?next"?', part, re.IGNORECASE)
        if match:
            next_url = match.group(1)
            break
    return data, next_url


def semantic_public_api_endpoint(url: str) -> str:
    """Validate request provenance, masking only an opaque continuation value.

    Keep all other URL bytes, and keep the ordered endpoint list unchanged.
    The raw URL remains the snapshot evidence and the actual request target.
    """
    if (
        not isinstance(url, str)
        or len(url) > 16_384
        or not re.fullmatch(r"[A-Za-z0-9._~:/?\[\]@!$&'()*+,;=%-]+", url)
        or re.search(r"%(?![0-9A-Fa-f]{2})", url)
    ):
        raise InventoryError("INVALID_PUBLIC_API_ENDPOINT")
    if url == f"https://huggingface.co/api/spaces/{ORG}/README":
        return url
    try:
        parsed = urllib.parse.urlsplit(url)
        params = urllib.parse.parse_qsl(
            parsed.query, keep_blank_values=True, strict_parsing=True,
            encoding="utf-8", errors="strict",
        )
    except ValueError as exc:
        raise InventoryError("INVALID_PUBLIC_API_ENDPOINT") from exc
    kind = parsed.path.removeprefix("/api/")
    if kind not in KINDS:
        raise InventoryError("UNSAFE_OR_CHANGED_PAGINATION_SCOPE")
    validate_url(url, ORG, kind)
    prefix, _, raw_query = url.partition("?")
    parts = raw_query.split("&")
    for index, (name, value) in enumerate(params):
        if name == "cursor":
            if any(ord(char) < 33 or ord(char) > 126 for char in value):
                raise InventoryError("INVALID_PUBLIC_API_CURSOR")
            # Do not decode provider-internal cursor structure or rebuild the
            # URL: either could conceal changes to request scope or syntax.
            parts[index] = parts[index].partition("=")[0] + "=__opaque_cursor__"
    return prefix + "?" + "&".join(parts)


def api_items(kind: str) -> ApiItems:
    """Enumerate one public namespace without inheriting credentials or redirects."""
    if kind not in KINDS:
        raise InventoryError("UNSUPPORTED_NAMESPACE")
    url: str | None = (
        f"https://huggingface.co/api/{kind}?author={ORG}"
        f"&limit={PAGE_LIMIT}&full=true"
    )
    items: dict[str, dict[str, Any]] = {}
    seen_urls: set[str] = set()
    endpoints: list[str] = []
    while url:
        semantic_public_api_endpoint(url)
        if url in seen_urls or len(seen_urls) >= MAX_PAGES:
            raise InventoryError("PAGINATION_CYCLE_OR_BUDGET")
        seen_urls.add(url)
        endpoints.append(url)
        response = public_get(url)
        if response.get("status") != 200:
            raise InventoryError("HTTP_UNAVAILABLE")
        data = response.get("json")
        if not isinstance(data, list) or len(data) > PAGE_LIMIT:
            raise InventoryError("INVALID_LIST_PAGE")
        for item in data:
            if not isinstance(item, dict):
                raise InventoryError("INVALID_REPOSITORY_ROW")
            item_id = item.get("id") or item.get("modelId")
            if (not isinstance(item_id, str) or not REPO.fullmatch(item_id)
                    or not item_id.startswith(f"{ORG}/") or item_id in items):
                raise InventoryError("DUPLICATE_OR_FOREIGN_REPOSITORY")
            if item.get("private") is not False:
                raise InventoryError("PUBLIC_VISIBILITY_UNOBSERVED")
            items[item_id] = {**item, "id": item_id}
            if len(items) > MAX_ITEMS:
                raise InventoryError("ITEM_BUDGET")
        url = next_url(response.get("link"), ORG, kind)
    if kind == "spaces" and f"{ORG}/README" not in items:
        endpoints.append(f"https://huggingface.co/api/spaces/{ORG}/README")
        reserved, _ = reserved_readme(ORG)
        if reserved is not None:
            items[f"{ORG}/README"] = dict(reserved)
            if len(items) > MAX_ITEMS:
                raise InventoryError("ITEM_BUDGET")
    return ApiItems(sorted(items.values(), key=lambda item: item["id"]), endpoints)


def observed_at_now() -> str:
    return (
        dt.datetime.now(dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def parse_rfc3339_utc(value: Any, *, field: str) -> dt.datetime:
    if not isinstance(value, str) or not RFC3339_UTC_RE.fullmatch(value):
        raise ValueError(f"{field} must be an RFC 3339 UTC timestamp")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"{field} must be an RFC 3339 UTC timestamp") from exc
    if parsed.utcoffset() != dt.timedelta(0):
        raise ValueError(f"{field} must be an RFC 3339 UTC timestamp")
    return parsed


def validate_observed_at(
    value: Any, *, now: dt.datetime | None = None
) -> dt.datetime:
    observed_at = parse_rfc3339_utc(value, field="observedAt")
    current = now or dt.datetime.now(dt.timezone.utc)
    if observed_at > current:
        raise ValueError("observedAt must not be in the future")
    return observed_at


def fetch_revision(
    item_id: str, repo_type: str, revision: str
) -> dict[str, Any]:
    plural = {"model": "models", "dataset": "datasets", "space": "spaces", "kernel": "kernels"}[
        repo_type
    ]
    encoded_id = urllib.parse.quote(item_id, safe="/")
    encoded_revision = urllib.parse.quote(revision, safe="")
    data, _ = fetch_page(
        f"https://huggingface.co/api/{plural}/{encoded_id}/revision/{encoded_revision}"
    )
    if not isinstance(data, dict):
        raise TypeError(
            f"Expected object from Hugging Face {repo_type} revision API"
        )
    return data


def fetch_card_markdown(
    item_id: str, repo_type: str, revision: str
) -> str:
    """Fetch the card at an exact repository revision.

    Repositories without a README are represented by the digest of an empty
    card so creating a card later is still detected as a semantic change.
    """

    prefix = {"model": "", "dataset": "datasets/", "space": "spaces/", "kernel": "kernels/"}[
        repo_type
    ]
    encoded_id = urllib.parse.quote(item_id, safe="/")
    encoded_revision = urllib.parse.quote(revision, safe="")
    url = (
        f"https://huggingface.co/{prefix}{encoded_id}/resolve/"
        f"{encoded_revision}/README.md"
    )
    try:
        with open_url_with_retry(url) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return ""
        raise


def normalize_card_markdown(markdown: str) -> str:
    """Normalize transport-only differences without changing card claims."""

    normalized = markdown.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in normalized.split("\n")]
    return "\n".join(lines).strip()


def card_semantic_sha256(markdown: str) -> str:
    normalized = normalize_card_markdown(markdown)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _gate_mode(value: Any) -> str | None:
    """Normalize only provider-documented gate states; unknown states fail closed."""
    if value is None or value is False:
        return None
    if value is True:
        return "enabled"
    if isinstance(value, str) and value in {"auto", "manual"}:
        return value
    raise ValueError("gated must be false, true, auto, manual, or absent")


def _public_metadata_digest(value: Any) -> str:
    """Commit public API metadata only, never substitute it for README bytes."""
    if value is not None and not isinstance(value, dict):
        raise ValueError("public card metadata must be an object or null")
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    if len(encoded) > 262144:
        raise ValueError("public card metadata exceeds the 256 KiB evidence budget")
    return hashlib.sha256(encoded).hexdigest()


def _restricted_card_observation(item: dict[str, Any], mode: str) -> dict[str, Any]:
    """Record the declared gate without attempting any protected file download."""
    metadata = item.get("cardData")
    digest = _public_metadata_digest(metadata)
    # Copy canonical JSON so mutable provider dictionaries cannot alter evidence.
    metadata = json.loads(json.dumps(metadata, allow_nan=False))
    return {
        "state": "ACCESS_RESTRICTED",
        "scope": "PUBLIC_METADATA_ONLY",
        "gateMode": mode,
        "metadata": metadata,
        "metadataSha256": digest,
    }


def _validate_card_evidence(item: dict[str, Any], *, label: str) -> None:
    digest = item.get("cardSemanticSha256")
    observation = item.get("cardObservation")
    if item.get("gated") is True:
        if digest is not None:
            raise ValueError(f"{label} gated card must not claim a README digest")
        expected_keys = {"state", "scope", "gateMode", "metadata", "metadataSha256"}
        if not isinstance(observation, dict) or set(observation) != expected_keys:
            raise ValueError(f"{label} gated card requires explicit restricted evidence")
        if (observation["state"] != "ACCESS_RESTRICTED"
                or observation["scope"] != "PUBLIC_METADATA_ONLY"
                or observation["gateMode"] not in {"auto", "manual", "enabled"}):
            raise ValueError(f"{label} restricted card scope or gate mode is invalid")
        actual = _public_metadata_digest(observation["metadata"])
        if observation["metadataSha256"] != actual:
            raise ValueError(f"{label} public metadata digest mismatch")
        return
    if observation is not None:
        raise ValueError(f"{label} ungated card cannot declare restricted evidence")
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        raise ValueError(f"{label} cardSemanticSha256 must be a SHA-256 digest")


def validate_snapshot_revisions(
    existing: dict[str, Any],
    live: dict[str, Any],
    *,
    observed_at: dt.datetime,
    now: dt.datetime | None = None,
    classes: revision_classes.RevisionClasses | None = None,
) -> None:
    """Validate retained revision fields.

    The live head may differ only for SOURCE_TRACKED rows; gated and
    GOVERNED_EXACT rows must keep their exact stored revision. Every check
    that needs no network runs for every row before any historical revision
    is fetched, so a Hub outage on one row is reported as UNAVAILABLE only
    when no revision change was already visible in the listing.
    """

    current = now or dt.datetime.now(dt.timezone.utc)
    if classes is None:
        classes = revision_classes.load_revision_classes()
    advanced: list[tuple[str, str, str, dt.datetime, Any]] = []
    for plural, repo_type in (
        ("models", "model"),
        ("datasets", "dataset"),
        ("spaces", "space"),
        ("kernels", "kernel"),
    ):
        live_items = {
            item.get("id"): item
            for item in live.get("inventory", {}).get(plural, [])
            if isinstance(item, dict)
        }
        for item in existing.get("inventory", {}).get(plural, []):
            if not isinstance(item, dict):
                raise ValueError(f"inventory.{plural} entries must be objects")
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id:
                raise ValueError(f"inventory.{plural} entry has no repository id")
            stored_sha = item.get("sha")
            stored_last_modified = item.get("lastModified")
            stored_card_digest = item.get("cardSemanticSha256")
            if stored_sha is None and stored_last_modified is None:
                raise ValueError(
                    f"{item_id} sha and lastModified must both be present"
                )
            if stored_sha is None or stored_last_modified is None:
                raise ValueError(
                    f"{item_id} sha and lastModified must both be present"
                )
            if not isinstance(stored_sha, str) or not GIT_SHA_RE.fullmatch(
                stored_sha
            ):
                raise ValueError(f"{item_id} sha must be a 40-character Git SHA")
            _validate_card_evidence(item, label=item_id)
            stored_modified_at = parse_rfc3339_utc(
                stored_last_modified,
                field=f"{item_id} lastModified",
            )
            if stored_modified_at > observed_at:
                raise ValueError(
                    f"{item_id} lastModified must not be later than observedAt"
                )

            live_item = live_items.get(item_id)
            if live_item is None:
                raise ValueError(f"{item_id} is missing from the live inventory")
            live_sha = live_item.get("sha")
            live_last_modified = live_item.get("lastModified")
            if live_sha is None or live_last_modified is None:
                raise ValueError(
                    f"live {item_id} sha and lastModified must both be present"
                )
            if not isinstance(live_sha, str) or not GIT_SHA_RE.fullmatch(live_sha):
                raise ValueError(
                    f"live {item_id} sha must be a 40-character Git SHA"
                )
            _validate_card_evidence(live_item, label=f"live {item_id}")
            live_modified_at = parse_rfc3339_utc(
                live_last_modified,
                field=f"live {item_id} lastModified",
            )
            if live_modified_at > current:
                raise ValueError(
                    f"live {item_id} lastModified must not be in the future"
                )
            if item.get("gated") or live_item.get("gated"):
                if item.get("gated") != live_item.get("gated"):
                    raise ValueError(f"{item_id} gate policy changed; refresh the snapshot")
                # Unreadable README changes cannot be called source-only changes.
                # Pin every restricted revision, even when public metadata matches.
                if live_sha != stored_sha:
                    raise ValueError(
                        f"{item_id} restricted revision changed; refresh the snapshot"
                    )
            if classes.governed(repo_type, item_id) and live_sha != stored_sha:
                # A release binding names this repository: a head move is a
                # source review, never a tolerated source-only advance.
                raise ValueError(
                    f"{item_id} governed revision changed ({repo_type}, "
                    f"{revision_classes.GOVERNED_EXACT}, policySource "
                    f"{'; '.join(classes.policy_source(repo_type, item_id))}); "
                    "source review required"
                )
            if live_sha == stored_sha:
                if live_modified_at != stored_modified_at:
                    raise ValueError(
                        f"{item_id} unchanged revision has conflicting lastModified"
                    )
                continue
            if live_modified_at <= stored_modified_at:
                raise ValueError(
                    f"{item_id} live revision differs but is not newer than "
                    "the checked-in snapshot"
                )
            advanced.append(
                (item_id, repo_type, stored_sha, stored_modified_at, stored_card_digest)
            )

    # Only SOURCE_TRACKED rows reach here; their advance needs a historical proof.
    for item_id, repo_type, stored_sha, stored_modified_at, stored_card_digest in advanced:
        try:
            historical = fetch_revision(item_id, repo_type, stored_sha)
        except Exception as exc:
            if hub_unavailable(exc):
                raise HubUnavailable(
                    f"{item_id} historical revision {stored_sha} could not be observed: {exc}"
                ) from exc
            raise ValueError(
                f"{item_id} historical revision {stored_sha} is not verifiable: {exc}"
            ) from exc
        if historical.get("sha") != stored_sha:
            raise ValueError(
                f"{item_id} historical revision did not resolve to {stored_sha}"
            )
        if historical.get("id") != item_id:
            raise ValueError(
                f"{item_id} historical revision resolved to another repository"
            )
        historical_modified_at = parse_rfc3339_utc(
            historical.get("lastModified"),
            field=f"{item_id} historical lastModified",
        )
        if historical_modified_at != stored_modified_at:
            raise ValueError(
                f"{item_id} lastModified does not match its historical revision"
            )
        historical_card_digest = card_semantic_sha256(
            fetch_card_markdown(item_id, repo_type, stored_sha)
        )
        if historical_card_digest != stored_card_digest:
            raise ValueError(
                f"{item_id} cardSemanticSha256 does not match its "
                "historical revision"
            )


def validate_generated_revision_evidence(
    manifest: dict[str, Any],
    *,
    observed_at: dt.datetime,
) -> None:
    """Require complete revision evidence that existed by the observation time."""

    for plural in KINDS:
        for item in manifest.get("inventory", {}).get(plural, []):
            item_id = item.get("id") if isinstance(item, dict) else None
            if not isinstance(item_id, str) or not item_id:
                raise ValueError(f"inventory.{plural} entry has no repository id")
            sha = item.get("sha")
            last_modified = item.get("lastModified")
            if sha is None or last_modified is None:
                raise ValueError(
                    f"{item_id} sha and lastModified must both be present"
                )
            if not isinstance(sha, str) or not GIT_SHA_RE.fullmatch(sha):
                raise ValueError(f"{item_id} sha must be a 40-character Git SHA")
            _validate_card_evidence(item, label=item_id)
            modified_at = parse_rfc3339_utc(
                last_modified,
                field=f"{item_id} lastModified",
            )
            if modified_at > observed_at:
                raise ValueError(
                    f"{item_id} lastModified must not be later than observedAt"
                )
            validate_item_binding_shape(item, plural)


def validate_item_binding_shape(item: dict[str, Any], plural: str) -> None:
    """Every item: closed key set, closed claim statuses, valid binding shape.

    The key allow-list means no generated item can smuggle a readiness,
    approval, or production field past --check; claim status outside the
    reviewed closed set is an unauthorized readiness inference.
    """
    item_id = item.get("id")
    unknown = sorted(set(item) - set(ITEM_KEYS))
    if unknown:
        raise ValueError(f"{item_id} carries fields outside the manifest contract: {unknown}")
    claim_status = item.get("claimStatus")
    if claim_status not in source_bindings.CLAIM_STATUSES:
        raise ValueError(
            f"{item_id} claimStatus {claim_status!r} is not an admitted status "
            "(unauthorized readiness inference is rejected)"
    )
    binding = item.get("sourceBinding")
    if not isinstance(binding, dict):
        raise ValueError(f"{item_id} sourceBinding must be an object")
    state = binding.get("state")
    if state == "BOUND":
        repository = binding.get("repository")
        if not isinstance(repository, str) or not GITHUB_REPO_ID_RE.fullmatch(repository):
            raise ValueError(f"{item_id} bound sourceBinding needs a valid GitHub repository")
        backlink = binding.get("backlinkUrl")
        if not isinstance(backlink, str) or not backlink.startswith("https://"):
            raise ValueError(f"{item_id} bound sourceBinding needs an https backlink")
        claim = binding.get("claimStatus")
        if claim not in source_bindings.CLAIM_STATUSES:
            raise ValueError(f"{item_id} bound sourceBinding claimStatus {claim!r} is not admitted")
        limitations = binding.get("limitations")
        if not isinstance(limitations, str) or not limitations.strip():
            raise ValueError(f"{item_id} bound sourceBinding needs limitations")
        commit = binding.get("commit")
        tracking = binding.get("tracking")
        if commit is None and tracking == source_bindings.TRACKING_PROTECTED_MAIN:
            probe_url = binding.get("runtimeProbeUrl")
            observation = binding.get("probeObservation")
            if not isinstance(probe_url, str) or not probe_url.startswith("https://"):
                raise ValueError(f"{item_id} protected-main tracking needs a probe URL")
            if not isinstance(observation, dict) or observation.get("state") not in ("OBSERVED", "UNAVAILABLE", "INVALID"):
                raise ValueError(f"{item_id} protected-main tracking needs a recorded probe observation")
        elif not (isinstance(commit, str) and GIT_SHA_RE.fullmatch(commit)):
            raise ValueError(
                f"{item_id} bound sourceBinding needs a 40-character commit or protected-main tracking"
            )
    elif state == "UNBOUND":
        if not isinstance(binding.get("reason"), str) or not binding["reason"].strip():
            raise ValueError(f"{item_id} unbound sourceBinding needs a reason")
    else:
        raise ValueError(f"{item_id} sourceBinding state {state!r} is invalid")


GITHUB_REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")


def validate_source_bindings(
    existing: dict[str, Any],
    bindings: dict[str, Any],
) -> None:
    """Fail closed on invalid, required-missing, or stale reviewed bindings.

    A protected-main tracking probe recorded OBSERVED in the tracked manifest
    must still match the live observation: a drift means the tracked binding
    is stale (for example the canonical Space was redeployed from a newer
    protected main) and the snapshot must be refreshed by review.
    """
    for entry in bindings.get("required_ids", []):
        plural = {"model": "models", "dataset": "datasets",
                  "space": "spaces", "kernel": "kernels"}[entry["repoType"]]
        item_id = entry["id"]
        item = next((row for row in existing.get("inventory", {}).get(plural, [])
                     if isinstance(row, dict) and row.get("id") == item_id), None)
        if item is None:
            raise ValueError(f"required binding {item_id} is absent from the tracked manifest")
        if (item.get("sourceBinding") or {}).get("state") != "BOUND":
            raise ValueError(f"required binding {item_id} is not BOUND in the tracked manifest")
    for entry in bindings.get("entries", []):
        if entry.get("runtimeProbe") is None:
            continue
        plural = {"model": "models", "dataset": "datasets",
                  "space": "spaces", "kernel": "kernels"}[entry["repoType"]]
        item = next((row for row in existing.get("inventory", {}).get(plural, [])
                     if isinstance(row, dict) and row.get("id") == entry["id"]), None)
        if item is None:
            continue
        observation = (item.get("sourceBinding") or {}).get("probeObservation") or {}
        recorded = observation.get("observedCommit")
        probe_url = entry["runtimeProbe"]["url"]
        live_observation = probe_build_info(probe_url)
        live_revision = live_observation.get("revision")
        if observation.get("state") == "OBSERVED":
            if live_observation["state"] != "OBSERVED" or not live_revision:
                raise HubUnavailable(
                    f"{entry['id']} tracking probe {probe_url} could not be re-observed"
                )
            if live_revision != recorded:
                raise BindingDrift(
                    f"{entry['id']} source binding is stale: tracked observation {recorded} "
                    f"no longer matches the live deployed revision {live_revision}"
                )


def evidence_url(item_id: str, repo_type: str) -> str:
    prefix = {"model": "", "dataset": "datasets/", "space": "spaces/", "kernel": "kernels/"}[repo_type]
    return f"https://huggingface.co/{prefix}{item_id}"


def display_path(path: Path) -> Path:
    try:
        return path.relative_to(REPO_ROOT)
    except ValueError:
        return path


def semantic_manifest(
    manifest: dict[str, Any],
    classes: revision_classes.RevisionClasses | None = None,
) -> dict[str, Any]:
    """Return the stable public-estate contract used by ``--check``.

    ``observedAt``, ``sha``, and ``lastModified`` remain truthful snapshot
    evidence in the checked-in file; ``sha`` and ``lastModified`` stay in the
    comparison for gated and GOVERNED_EXACT rows. Hugging Face's content-derived dataset
    ``size_categories:*``, ``modality:*``, ``format:*``, and ``library:*`` tags
    are also excluded because Hugging Face derives them from dataset content and
    may temporarily omit them while metadata is converging. Curated tags and
    ``cardSemanticSha256`` remain in this comparison, so claim or policy drift
    still fails closed. Only validated opaque pagination cursor values are
    masked in endpoint comparison; exact request URLs remain snapshot evidence.
    Endpoint order, count, and all other URL bytes remain significant.
    A write refreshes every snapshot field.
    """
    if classes is None:
        classes = revision_classes.load_revision_classes()
    stable = json.loads(json.dumps(manifest))
    if "publicApiEndpoints" in stable:
        if not isinstance(stable["publicApiEndpoints"], list):
            raise InventoryError("INVALID_PUBLIC_API_ENDPOINTS")
        stable["publicApiEndpoints"] = [
            semantic_public_api_endpoint(url) for url in stable["publicApiEndpoints"]
        ]
    for repo_type in KINDS:
        for item in stable.get("inventory", {}).get(repo_type, []):
            # A restricted README is unobserved and a governed row is release
            # bound: never ignore revision drift for either.
            if item.get("gated") is not True and not classes.governed(
                revision_classes.PLURALS[repo_type], item.get("id")
            ):
                item.pop("sha", None)
                item.pop("lastModified", None)
            # The recorded tracking-probe observation is volatile evidence: its
            # staleness is caught by validate_source_bindings with a specific
            # stale-binding reason, so it stays out of the row comparison.
            binding = item.get("sourceBinding")
            if isinstance(binding, dict):
                binding.pop("probeObservation", None)
            if repo_type == "datasets" and isinstance(item.get("tags"), list):
                item["tags"] = [
                    tag
                    for tag in item["tags"]
                    if not (
                        isinstance(tag, str)
                        and tag.startswith(
                            (
                                "size_categories:",
                                "modality:",
                                "format:",
                                "library:",
                            )
                        )
                    )
                ]
    return stable


def source_binding_fields(
    item_id: str,
    repo_type: str,
    bindings: Mapping[tuple[str, str], Mapping[str, Any]],
    probe_observations: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Resolve the reviewed GitHub source binding for one item.

    BOUND requires an exact source commit, or a protected-main tracking probe
    whose observation succeeded; a declared repository without either is
    honestly UNBOUND while still naming the referred repository. Claim status
    and limitations always come from the reviewed binding, never from
    Hugging Face runtime state.
    """
    entry = bindings.get((repo_type, item_id))
    if entry is None:
        return {
            "sourceBinding": {
                "state": "UNBOUND",
                "reason": "no reviewed GitHub source binding is declared for this item yet",
            },
            "claimStatus": "inventory",
            "limitations": "Inventory-only membership record; no GitHub source claim is made.",
        }
    github = entry["github"]
    claim_status = entry["claimStatus"]
    limitations = entry["limitations"]
    tracking = github.get("tracking")
    probe = entry.get("runtimeProbe")
    observation = None
    if probe is not None:
        observation = probe_observations.get(probe["url"], {"state": "UNAVAILABLE"})
    commit = github.get("commit")
    exact = commit is not None
    tracked = tracking == source_bindings.TRACKING_PROTECTED_MAIN and (
        observation or {"state": "UNAVAILABLE"}
    ).get("state") == "OBSERVED"
    if exact or tracked:
        binding: dict[str, Any] = {
            "state": "BOUND",
            "repository": github["repository"],
            "backlinkUrl": github["backlinkUrl"],
            "tracking": tracking,
            "claimStatus": claim_status,
            "limitations": limitations,
        }
        if commit is not None:
            binding["commit"] = commit
        if probe is not None:
            binding["runtimeProbeUrl"] = probe["url"]
            binding["probeObservation"] = {
                "state": observation["state"],
                "observedCommit": observation.get("revision"),
            }
        return {"sourceBinding": binding, "claimStatus": claim_status, "limitations": limitations}
    binding = {
        "state": "UNBOUND",
        "repository": github["repository"],
        "backlinkUrl": github["backlinkUrl"],
        "claimStatus": claim_status,
        "limitations": limitations,
        "reason": (
            github.get("unboundReason")
            or "the reviewed binding names the repository but no exact source commit is established yet"
        ),
    }
    if probe is not None:
        binding["runtimeProbeUrl"] = probe["url"]
        binding["probeObservation"] = {
            "state": observation["state"] if observation else "UNAVAILABLE",
            "observedCommit": observation.get("revision") if observation else None,
        }
    return {"sourceBinding": binding, "claimStatus": claim_status, "limitations": limitations}


def item_summary(
    item: dict[str, Any],
    repo_type: str,
    *,
    bindings: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
    probe_observations: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    item_id = item.get("id") or item.get("modelId")
    tags = item.get("tags") or []
    card = item.get("cardData") or {}
    revision = item.get("sha")
    if not isinstance(revision, str) or not GIT_SHA_RE.fullmatch(revision):
        raise ValueError(
            f"{item_id} sha must be a 40-character Git SHA before card fetch"
        )
    mode = _gate_mode(item.get("gated"))
    if mode is not None:
        card_fields = {
            "cardSemanticSha256": None,
            "cardObservation": _restricted_card_observation(item, mode),
        }
    else:
        card_fields = {"cardSemanticSha256": card_semantic_sha256(
            fetch_card_markdown(str(item_id), repo_type, revision)
        )}
    resolved = source_binding_fields(
        str(item_id), repo_type, bindings or {}, probe_observations or {}
    )
    return {
        "id": item_id,
        "repoType": repo_type,
        "private": bool(item.get("private", False)),
        "gated": bool(item.get("gated", False)),
        "disabled": bool(item.get("disabled", False)),
        "sdk": item.get("sdk"),
        "license": card.get("license") or next((tag.removeprefix("license:") for tag in tags if isinstance(tag, str) and tag.startswith("license:")), None),
        "sha": item.get("sha"),
        "lastModified": item.get("lastModified"),
        **card_fields,
        "createdAt": item.get("createdAt"),
        "tags": tags,
        "claimStatus": resolved["claimStatus"],
        "evidenceUrls": [
            evidence_url(str(item_id), repo_type),
        ],
        "unsafeFlags": unsafe_flags(str(item_id), repo_type, tags, card),
        "sourceBinding": resolved["sourceBinding"],
        "limitations": resolved["limitations"],
    }


def unsafe_flags(item_id: str, repo_type: str, tags: list[Any], card: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    text = json.dumps({"id": item_id, "tags": tags, "card": card}, sort_keys=True).lower()
    if any(name in text for name in ["kora", "lumina", "paragon", "lyte"]):
        flags.append("stale-product-name-review")
    if item_id in {
        "SZLHOLDINGS/counsel-source",
        "SZLHOLDINGS/terra-source",
        "SZLHOLDINGS/carlota-jo-source",
    }:
        flags.append("funded-roadmap-scaffold-not-active-demo")
    if item_id == "SZLHOLDINGS/SZLHOLDINGS":
        flags.append("org-profile-duplicate-review")
    if repo_type == "space" and any(fragment in item_id for fragment in ["deep-dive", "platform"]):
        flags.append("space-card-should-link-github-commit")
    return flags


def build_manifest(*, observed_at: str | None) -> dict[str, Any]:
    binding_document = load_source_bindings()
    bindings = source_bindings.binding_index(binding_document)
    probe_observations: dict[str, dict[str, Any]] = {}
    for entry in binding_document["entries"]:
        probe = entry.get("runtimeProbe")
        if probe is not None and probe["url"] not in probe_observations:
            probe_observations[probe["url"]] = probe_build_info(probe["url"])
            observation = probe_observations[probe["url"]]
            if observation["state"] != "OBSERVED" or not observation.get("revision"):
                # A tracked runtime that cannot be observed must not be
                # written as if its binding were current: fail closed.
                raise HubUnavailable(
                    f"{entry['id']} tracking probe {probe['url']} did not return "
                    f"an observable build identity (state {observation['state']})"
                )
    model_rows = api_items("models")
    dataset_rows = api_items("datasets")
    space_rows = api_items("spaces")
    kernel_rows = api_items("kernels")
    # Bound the observation window without unbounded task or worker fan-out.
    # executor.map preserves the provider-independent sorted input order.
    with ThreadPoolExecutor(max_workers=8) as executor:
        models = list(executor.map(partial(item_summary, repo_type="model", bindings=bindings, probe_observations=probe_observations), model_rows))
        datasets = list(executor.map(partial(item_summary, repo_type="dataset", bindings=bindings, probe_observations=probe_observations), dataset_rows))
        spaces = list(executor.map(partial(item_summary, repo_type="space", bindings=bindings, probe_observations=probe_observations), space_rows))
        kernels = list(executor.map(partial(item_summary, repo_type="kernel", bindings=bindings, probe_observations=probe_observations), kernel_rows))
    public_api_endpoints = [
        endpoint
        for kind, rows in (("models", model_rows), ("datasets", dataset_rows), ("spaces", space_rows), ("kernels", kernel_rows))
        for endpoint in getattr(rows, "endpoints", [
            f"https://huggingface.co/api/{kind}?author={ORG}"
            f"&limit={PAGE_LIMIT}&full=true"
        ])
    ]
    observed_at = observed_at or observed_at_now()
    counts = {
        "models": len(models),
        "datasets": len(datasets),
        "spaces": len(spaces),
        "kernels": len(kernels),
    }
    all_items = [
        (repo_type, item)
        for plural, repo_type in (("models", "model"), ("datasets", "dataset"), ("spaces", "space"), ("kernels", "kernel"))
        for item in {"models": models, "datasets": datasets, "spaces": spaces, "kernels": kernels}[plural]
    ]
    bound = sum(1 for _, item in all_items if item["sourceBinding"]["state"] == "BOUND")
    unbound = len(all_items) - bound
    required_missing = source_bindings.required_missing(
        binding_document,
        {"models": models, "datasets": datasets, "spaces": spaces, "kernels": kernels},
    )
    return {
        "schemaVersion": 2,
        "generatedBy": "scripts/audit_huggingface_ecosystem.py",
        "observedAt": observed_at,
        "org": ORG,
        "inventoryScope": {
            "visibility": "public-only",
            "authenticated": False,
            "privateAssetsIncluded": False,
            "countMeaning": (
                "Anonymous author-filtered public API membership, supplemented by "
                "the reserved SZLHOLDINGS/README Space when publicly observable; "
                "each (namespace, repository ID) is counted once. Native kernels use the "
                "kernels API separately from model repositories, including legacy kernel "
                "mirrors. Cross-namespace IDs may overlap; the sum is not a unique-project "
                "or trained-model total. Not the authenticated organization total."
            ),
            "cardEvidenceBoundary": (
                "Gated repositories are inventoried from public API metadata only. "
                "Their cardObservation is ACCESS_RESTRICTED and cardSemanticSha256 "
                "is null; metadataSha256 is not a README or weight digest. "
                "No access request, authentication, or protected download is attempted. "
                "Restricted revisions remain exact-pinned in --check."
            ),
            "revisionFields": (
                "Every item has sha and lastModified snapshot evidence. Ungated "
                "cards have a cardSemanticSha256 claim digest at observedAt; "
                "gated cards have explicit restricted metadata evidence. --check verifies "
                "retained revisions, rejects card and curated-tag drift, and "
                "ignores only complete, valid later source-only revision changes "
                "and Hugging Face-generated dataset size, modality, format, "
                "or library tags."
            ),
            "readinessBoundary": (
                "No readiness, approval, or production status is derived from "
                "Hugging Face runtime state. A RUNNING stage, an HTTP 200, or a "
                "live endpoint is liveness evidence only; item fields are "
                "allow-listed so no readiness field can be smuggled in, and "
                "claim status is a closed set without production values."
            ),
        },
        "canonicalGitHubRepo": "https://github.com/szl-holdings/a11oy",
        "canonicalRule": "GitHub releases, CI, manifests, checksums, and DOI records are canonical; Hugging Face is a generated discovery and diligence mirror.",
        "sourceBindingPolicy": SOURCE_BINDING_POLICY,
        "bindingCoverage": {
            "bound": bound,
            "unbound": unbound,
            "requiredMissing": required_missing,
            "policySource": "docs/hf-github-source-bindings.v1.json",
            "meaning": (
                "BOUND items carry a reviewed exact GitHub source binding; "
                "UNBOUND items are honest inventory records with no source "
                "claim. requiredMissing lists ids whose reviewed binding is "
                "required and must be BOUND; --check fails closed on any "
                "required-missing, structurally invalid, stale, or "
                "readiness-inferring binding."
            ),
        },
        "publicApiEndpoints": public_api_endpoints,
        "counts": counts,
        "guardrails": [
            "Do not present Counsel, Terra, or Carlota Jo as active demo surfaces.",
            "Do not use KORA, LUMINA, PARAGON, or active Lyte framing.",
            "Do not claim zero-sorry or all-green Lean proof status without current machine-readable proof evidence.",
            "Do not claim signed UDS release assets exist unless tarball, signature, sha256, and public key assets are present and verify.",
            "Do not label any asset production-ready because Hugging Face reports RUNNING or an endpoint answers HTTP 200.",
        ],
        "governanceExceptions": binding_document["governanceExceptions"],
        "inventory": {
            "models": models,
            "datasets": datasets,
            "spaces": spaces,
            "kernels": kernels,
        },
        "recommendedActions": [
            {
                "target": "SZLHOLDINGS/a11oy-v19-substrate",
                "action": "Republish from dist/huggingface/a11oy after every GitHub canonical-source change.",
            },
            {
                "target": "SZLHOLDINGS/SZLHOLDINGS",
                "action": "Replace duplicate org-profile model/dataset copy with generated counts and GitHub source links, or deprecate.",
            },
            {
                "target": "source mirrors",
                "action": "Add generated card section: GitHub repo, exact commit, release/CI, DOI, claim status, limitations.",
            },
            {
                "target": "counsel-source/terra-source/carlota-jo-source",
                "action": "Mark funded-roadmap scaffold and remove from active-demo collections until funded.",
            },
        ],
    }


def validate_model_rename(
    manifest: dict[str, Any], rename: list[str] | None
) -> None:
    """Require provider-observed identity before updating a rename snapshot."""
    if rename is None:
        return
    old_id, new_id, expected_revision = rename
    repo_pattern = rf"{re.escape(ORG)}/[A-Za-z0-9][A-Za-z0-9_.-]*"
    if (
        old_id == new_id
        or re.fullmatch(repo_pattern, old_id) is None
        or re.fullmatch(repo_pattern, new_id) is None
        or GIT_SHA_RE.fullmatch(expected_revision) is None
    ):
        raise ValueError("model rename requires distinct organization IDs and an exact 40-hex revision")
    models = manifest["inventory"]["models"]
    if any(item["id"] == old_id for item in models):
        raise ValueError(f"model rename is not reflected in the public inventory: {old_id}")
    matches = [item for item in models if item["id"] == new_id]
    if len(matches) != 1 or matches[0].get("sha") != expected_revision:
        raise ValueError(f"renamed model is absent or revision differs: {new_id}")


def changed_rows(
    existing: dict[str, Any],
    live: dict[str, Any],
    classes: revision_classes.RevisionClasses,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Name each semantically different row with its revision class."""
    before = semantic_manifest(existing, classes)
    after = semantic_manifest(live, classes)
    rows: list[dict[str, Any]] = []
    for plural in KINDS:
        repo_type = revision_classes.PLURALS[plural]
        old = {item.get("id"): item for item in before.get("inventory", {}).get(plural, []) if isinstance(item, dict)}
        new = {item.get("id"): item for item in after.get("inventory", {}).get(plural, []) if isinstance(item, dict)}
        for item_id in sorted(set(old) | set(new), key=str):
            first, second = old.get(item_id), new.get(item_id)
            if first == second:
                continue
            if first is None or second is None:
                change, fields = ("ADDED" if first is None else "REMOVED"), []
            else:
                change = "CHANGED"
                fields = sorted(key for key in set(first) | set(second) if first.get(key) != second.get(key))
            rows.append({
                "repoType": repo_type,
                "id": item_id,
                "class": classes.class_of(repo_type, item_id),
                "policySource": classes.policy_source(repo_type, item_id),
                "change": change,
                "fields": fields,
            })
    top_level = sorted(
        key for key in set(before) | set(after)
        if key != "inventory" and before.get(key) != after.get(key)
    )
    return rows, top_level


RESULT_MEANING = {
    "CURRENT": "tracked manifest matches current public Hub evidence",
    "DRIFT": "tracked manifest differs from current public Hub evidence",
    "INVALID": "tracked manifest, revision classes or Hub evidence failed validation",
    "UNAVAILABLE": "public Hub evidence could not be observed; drift was not evaluated (UNKNOWN); not current",
}


def finish_check(
    result: str,
    message: str,
    *,
    output: Path,
    report: Path | None,
    classes: revision_classes.RevisionClasses | None = None,
    rows: list[dict[str, Any]] | None = None,
    top_level: list[str] | None = None,
) -> int:
    """Print a labelled result; only CURRENT exits 0."""
    if result not in CHECK_RESULTS:
        raise ValueError(f"unknown check result {result!r}")
    code = 0 if result == "CURRENT" else 1
    if report is not None:
        document = {
            "schema": CHECK_REPORT_SCHEMA,
            "result": result,
            "exitCode": code,
            "meaning": RESULT_MEANING[result],
            "manifest": str(display_path(output)),
            "reason": message,
            "revisionClasses": None if classes is None else {
                "path": classes.path,
                "sha256": classes.sha256,
                "governedExact": len(classes.governed_keys()),
            },
            "changedRows": rows or [],
            "changedTopLevelFields": top_level or [],
        }
        try:
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n")
        except OSError as exc:
            # Without the requested evidence the run cannot be called current.
            print(message)
            print(f"Hugging Face ecosystem check report could not be written: {report}: {exc}")
            print(f"Hugging Face ecosystem check result: INVALID ({RESULT_MEANING['INVALID']})")
            return 1
    print(message)
    for row in rows or []:
        print(
            f"  {row['change']} {row['repoType']} {row['id']} [{row['class']}]"
            + (f" fields={','.join(row['fields'])}" if row["fields"] else "")
        )
    print(f"Hugging Face ecosystem check result: {result} ({RESULT_MEANING[result]})")
    return code


def check_manifest(output: Path, rename: list[str] | None, report: Path | None) -> int:
    done = partial(finish_check, output=output, report=report)
    if not output.exists():
        return done("INVALID", f"Hugging Face ecosystem manifest is missing: {output}")
    try:
        existing = json.loads(output.read_text(encoding="utf-8"))
        observed_at = existing["observedAt"]
        parsed_observed_at = validate_observed_at(observed_at)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        return done("INVALID", f"Hugging Face ecosystem manifest is invalid: {output}: {exc}")
    # Checked before any network read, so an outage cannot hide it.
    canonical_existing = json.dumps(existing, indent=2, sort_keys=False) + "\n"
    if output.read_text(encoding="utf-8") != canonical_existing:
        return done("INVALID", f"Hugging Face ecosystem manifest is not canonically rendered: {output}")
    try:
        # Loaded before any network read; a broken policy is never a default.
        classes = revision_classes.load_revision_classes()
        revision_classes.validate_manifest_coverage(classes, existing, label="tracked manifest")
    except (TypeError, ValueError) as exc:
        return done("INVALID", f"Hugging Face revision classes or coverage are invalid: {exc}")
    done = partial(done, classes=classes)
    try:
        # Validate tracked endpoint evidence before an outage can obscure it.
        stable_existing = semantic_manifest(existing, classes)
        live = build_manifest(observed_at=observed_at)
        stable_live = semantic_manifest(live, classes)
        revision_classes.validate_manifest_coverage(classes, live, label="live inventory")
        validate_model_rename(live, rename)
        validate_snapshot_revisions(
            existing,
            live,
            observed_at=parsed_observed_at,
            classes=classes,
        )
    except Exception as exc:
        if hub_unavailable(exc):
            return done("UNAVAILABLE", f"Hugging Face ecosystem evidence is unavailable: {output}: {exc}")
        detail = str(exc)
        if not isinstance(exc, (TypeError, ValueError, urllib.error.HTTPError)):
            traceback.print_exc()
            detail = f"{type(exc).__name__}: {exc}"
        return done("INVALID", f"Hugging Face ecosystem manifest is invalid: {output}: {detail}")
    try:
        # Reviewed source bindings: structure, required coverage, closed claim
        # statuses (no unauthorized readiness inference), and tracked-probe
        # staleness. A drifted tracking probe is DRIFT, not INVALID: the
        # snapshot is refreshable evidence, not a broken contract.
        binding_document = load_source_bindings()
        for plural in KINDS:
            for item in existing.get("inventory", {}).get(plural, []):
                if isinstance(item, dict):
                    validate_item_binding_shape(item, plural)
        missing_required = source_bindings.required_missing(
            binding_document, existing.get("inventory", {}))
        if missing_required:
            raise ValueError(
                f"required source bindings are missing from the tracked manifest: {missing_required}"
            )
        validate_source_bindings(existing, binding_document)
    except BindingDrift as exc:
        return done("DRIFT", f"Hugging Face ecosystem manifest has a stale source binding: {exc}")
    except Exception as exc:
        if hub_unavailable(exc):
            return done("UNAVAILABLE", f"Hugging Face ecosystem source-binding evidence is unavailable: {output}: {exc}")
        return done("INVALID", f"Hugging Face ecosystem source bindings are invalid: {output}: {exc}")
    if stable_existing != stable_live:
        rows, top_level = changed_rows(existing, live, classes)
        return done("DRIFT", f"Hugging Face ecosystem manifest is stale: {output}", rows=rows, top_level=top_level)
    return done("CURRENT", f"Hugging Face ecosystem manifest is current: {display_path(output)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--model-rename",
        nargs=3,
        metavar=("OLD_ID", "NEW_ID", "EXPECTED_REVISION"),
        help="Require a completed public model rename and exact destination revision before writing or checking.",
    )
    parser.add_argument(
        "--observed-at",
        help="Explicit RFC 3339 observation time for deterministic generation.",
    )
    parser.add_argument(
        "--report",
        help="With --check, also write the labelled result as JSON to this path.",
    )
    args = parser.parse_args()
    output = Path(args.output)
    if args.check:
        return check_manifest(output, args.model_rename, Path(args.report) if args.report else None)
    if args.report:
        parser.error("--report requires --check")
    observed_at = args.observed_at
    if observed_at is not None:
        try:
            validate_observed_at(observed_at)
        except ValueError as exc:
            print(f"Invalid Hugging Face ecosystem observation time: {exc}")
            return 1
    manifest = build_manifest(observed_at=observed_at)
    try:
        validate_model_rename(manifest, args.model_rename)
        parsed_observed_at = validate_observed_at(manifest["observedAt"])
        validate_generated_revision_evidence(
            manifest,
            observed_at=parsed_observed_at,
        )
    except (KeyError, TypeError, ValueError) as exc:
        print(f"Invalid Hugging Face ecosystem snapshot evidence: {exc}")
        return 1
    rendered = json.dumps(manifest, indent=2, sort_keys=False) + "\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"Wrote Hugging Face ecosystem manifest: {display_path(output)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
