#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

HF_SPACES_API = "https://huggingface.co/api/spaces"
HF_ORG = "SZLHOLDINGS"
VIEWPORTS = (
    (360, 800),
    (390, 844),
    (768, 1024),
    (1024, 900),
    (1440, 1000),
)
SHA40 = re.compile(r"^[0-9a-f]{40}$")
NON_RUNNING_STAGES = {
    "BUILD_ERROR",
    "CONFIG_ERROR",
    "DELETED",
    "ERROR",
    "NO_APP_FILE",
    "PAUSED",
    "RUNTIME_ERROR",
    "STOPPED",
    "UNAVAILABLE",
}
PRIMARY_SELECTORS = (
    "button[type='submit']",
    "button.primary",
    "button[class*='primary']",
    "a[role='button']",
    "a.btn",
    "a[class*='button']",
    ".btn",
    ".button",
    ".gr-button-primary",
    "[data-testid*='submit']",
    "header nav a",
    # v1.1 coverage, evidence-based on the live estate (2026-12-23 probes):
    # the flagship front door keeps two >=44px in-fold CTAs (hero-artifact /
    # hero-tool) inside .cta-row plus a 48px header menu button; a census that
    # misses them reports PRIMARY_TARGETS_MISSING for pages that do render
    # primary interactions. These selectors still pass the same
    # actionable()+visible() gates, so blank or static pages stay missing.
    "input[type='submit']",
    "[role='button']",
    "header button",
    ".cta-row a",
)


def _request_json(url: str, timeout: int = 45) -> Any:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "SZL-HF-Space-frontend-census/1.0",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


# Fields the census reads from every listed Space. The Hub list endpoint
# returns only the fields named by ``expand`` (plus the identity), and its
# ``full=true`` form does not include ``runtime``: requesting it explicitly is
# what makes the runtime stage and runtime SHA observable at all.
SPACE_LIST_FIELDS = ("sha", "runtime", "sdk", "cardData", "subdomain")


def spaces_query(author: str = HF_ORG) -> str:
    params: list[tuple[str, str]] = [("author", author), ("limit", "100")]
    params.extend(("expand", field) for field in SPACE_LIST_FIELDS)
    return urllib.parse.urlencode(params)


def fetch_spaces(author: str = HF_ORG) -> list[dict[str, Any]]:
    payload = _request_json(f"{HF_SPACES_API}?{spaces_query(author)}")
    if not isinstance(payload, list):
        raise ValueError("Hugging Face Spaces API did not return a list")
    records = [item for item in payload if isinstance(item, dict)]
    prefix = author.lower() + "/"
    records = [
        item
        for item in records
        if isinstance(item.get("id"), str)
        and item["id"].lower().startswith(prefix)
    ]
    records.sort(key=lambda item: item["id"].lower())
    if not records:
        raise ValueError(f"no public Spaces were returned for {author}")
    return records


def _valid_sha(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA40.fullmatch(value.strip().lower()))


def _device_width_viewport_meta(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    directives: dict[str, str] = {}
    for item in value.split(","):
        key, separator, raw_value = item.strip().partition("=")
        if separator:
            directives[key.strip().casefold()] = raw_value.strip().casefold()
    return directives.get("width") == "device-width"


def _runtime(record: dict[str, Any]) -> dict[str, Any]:
    runtime = record.get("runtime")
    return runtime if isinstance(runtime, dict) else {}


def _card_data(record: dict[str, Any]) -> dict[str, Any]:
    for key in ("cardData", "card_data"):
        value = record.get(key)
        if isinstance(value, dict):
            return value
    return {}


def runtime_stage(record: dict[str, Any]) -> str:
    runtime = _runtime(record)
    value = runtime.get("stage") or record.get("runtimeStage") or record.get("stage")
    if isinstance(value, str) and value.strip():
        return value.strip().upper()
    return "UNAVAILABLE"


def runtime_sha(record: dict[str, Any]) -> str | None:
    runtime = _runtime(record)
    raw = runtime.get("raw") if isinstance(runtime.get("raw"), dict) else {}
    for value in (runtime.get("sha"), raw.get("sha")):
        if _valid_sha(value):
            return str(value).strip().lower()
    return None


def repository_sha(record: dict[str, Any]) -> str | None:
    value = record.get("sha")
    return str(value).strip().lower() if _valid_sha(value) else None


def space_url(record: dict[str, Any]) -> str | None:
    """Bind the public browser origin to the listed Space and SDK."""
    repo_id = record.get("id")
    if not isinstance(repo_id, str) or not re.fullmatch(
        r"(?i:SZLHOLDINGS)/[a-zA-Z0-9][a-zA-Z0-9_.-]*", repo_id
    ):
        return None
    space_sdk = sdk(record)
    if space_sdk not in {"static", "docker", "gradio", "streamlit"}:
        return None
    # The list API exposes subdomain, not host (expand=host is unsupported).
    # Static Spaces are served from a separate host family, per the Hub's
    # individual public Space metadata. Do not probe a Docker-style alias.
    slug = re.sub(r"[^a-z0-9-]+", "-", repo_id.lower().replace("/", "-"))
    slug = re.sub(r"-+", "-", slug).strip("-")
    subdomain = record.get("subdomain")
    if subdomain is not None:
        if not isinstance(subdomain, str) or not re.fullmatch(
            r"szlholdings-[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", subdomain
        ) or len(subdomain) > 63:
            return None
        slug = subdomain
    if len(slug) > 63:
        return None
    suffix = ".static.hf.space" if space_sdk == "static" else ".hf.space"
    host = slug + suffix
    url = "https://" + host + "/"
    # An explicitly observed host must agree with this SDK/subdomain binding.
    # Never silently fall back from conflicting host metadata.
    runtime = _runtime(record)
    raw = runtime.get("raw") if isinstance(runtime.get("raw"), dict) else {}
    for value in (record.get("host"), runtime.get("host"), raw.get("host")):
        if value is not None and value not in (host, url, url[:-1]):
            return None
    return url


def sdk(record: dict[str, Any]) -> str | None:
    card = _card_data(record)
    value = record.get("sdk") or card.get("sdk")
    return str(value).strip().lower() if isinstance(value, str) and value.strip() else None


def app_file(record: dict[str, Any]) -> str | None:
    card = _card_data(record)
    for key in ("app_file", "appFile"):
        value = card.get(key) or record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def short_description(record: dict[str, Any]) -> str | None:
    card = _card_data(record)
    for key in ("short_description", "shortDescription"):
        value = card.get(key) or record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def metadata_failures(record: dict[str, Any]) -> list[dict[str, Any]]:
    failures: list[dict[str, Any]] = []
    repo_id = str(record["id"])
    repo_revision = repository_sha(record)
    run_revision = runtime_sha(record)
    stage = runtime_stage(record)
    space_sdk = sdk(record)
    description = short_description(record)

    if not repo_revision:
        failures.append(
            {
                "code": "HF_REPOSITORY_SHA_UNAVAILABLE",
                "priority": "P0",
                "detail": "The public Space record exposes no immutable repository SHA.",
            }
        )
    if run_revision and repo_revision and run_revision != repo_revision:
        failures.append(
            {
                "code": "HF_RUNTIME_SHA_DIVERGENT",
                "priority": "P0",
                "detail": {
                    "repository_sha": repo_revision,
                    "runtime_sha": run_revision,
                },
            }
        )
    if stage != "RUNNING":
        failures.append(
            {
                "code": "SPACE_RUNTIME_NOT_RUNNING",
                "priority": "P1",
                # UNAVAILABLE is this script's sentinel for "no stage in the
                # record"; it is never a Hub stage, so it is not an observation.
                "detail": (
                    "The Hub record carried no runtime stage; it was not observed."
                    if stage == "UNAVAILABLE"
                    else f"Observed runtime stage is {stage}."
                ),
            }
        )
    if not space_sdk:
        failures.append(
            {
                "code": "SPACE_SDK_UNAVAILABLE",
                "priority": "P1",
                "detail": "The public Space record exposes no SDK.",
            }
        )
    if space_url(record) is None:
        failures.append({
            "code": "SPACE_ORIGIN_UNAVAILABLE",
            "priority": "P0",
            "detail": "No SDK-bound public Space origin could be established.",
        })
    if not description:
        failures.append(
            {
                "code": "SHORT_DESCRIPTION_UNAVAILABLE",
                "priority": "P1",
                "detail": "The public Space card exposes no short_description.",
            }
        )
    elif len(description) > 60:
        failures.append(
            {
                "code": "SHORT_DESCRIPTION_TOO_LONG",
                "priority": "P1",
                "detail": {
                    "length": len(description),
                    "maximum": 60,
                },
            }
        )
    if space_sdk in {"static", "gradio", "streamlit"} and not app_file(record):
        failures.append(
            {
                "code": "APP_FILE_UNAVAILABLE",
                "priority": "P2",
                "detail": f"The {space_sdk} Space card exposes no app_file.",
            }
        )
    if repo_id.lower() == f"{HF_ORG.lower()}/readme" and space_sdk != "static":
        failures.append(
            {
                "code": "ORG_CARD_SDK_DIVERGENT",
                "priority": "P0",
                "detail": f"The organization card must be a static Space; observed SDK is {space_sdk!r}.",
            }
        )
    return failures


def evaluate_page(result: dict[str, Any]) -> list[dict[str, Any]]:
    metrics = result.get("metrics") or {}
    failures: list[dict[str, Any]] = []
    status = result.get("http_status")
    if not isinstance(status, int) or status >= 400:
        failures.append(
            {
                "code": "HTTP_FAILURE",
                "priority": "P0",
                "detail": f"HTTP status is {status!r}.",
            }
        )
    if result.get("load_error"):
        failures.append(
            {
                "code": "PAGE_LOAD_FAILURE",
                "priority": "P0",
                "detail": str(result["load_error"]),
            }
        )
    viewport_meta = metrics.get("viewport_meta")
    if not viewport_meta:
        failures.append(
            {
                "code": "VIEWPORT_META_MISSING",
                "priority": "P1",
                "detail": "No viewport metadata was rendered.",
            }
        )
    elif not _device_width_viewport_meta(viewport_meta):
        failures.append(
            {
                "code": "VIEWPORT_META_UNSAFE",
                "priority": "P1",
                "detail": f"Viewport metadata is not device-width bound: {viewport_meta!r}.",
            }
        )
    if metrics.get("horizontal_overflow") is True:
        failures.append(
            {
                "code": "HORIZONTAL_OVERFLOW",
                "priority": "P1",
                "detail": {
                    "inner_width": metrics.get("inner_width"),
                    "scroll_width": metrics.get("scroll_width"),
                },
            }
        )
    undersized = metrics.get("undersized_primary_targets") or []
    exhausted = [
        item
        for item in undersized
        if isinstance(item, dict) and item.get("hit_area_scan_exhausted") is True
    ]
    measured_undersized = [item for item in undersized if item not in exhausted]
    if measured_undersized:
        failures.append(
            {
                "code": "PRIMARY_TARGET_UNDERSIZED",
                "priority": "P1",
                "detail": f"{len(measured_undersized)} primary controls are smaller than 44px.",
                "examples": measured_undersized[:10],
            }
        )
    if exhausted:
        failures.append(
            {
                "code": "PRIMARY_TARGET_HIT_SCAN_EXHAUSTED",
                "priority": "P1",
                "detail": f"{len(exhausted)} primary controls exceeded the bounded hit-area scan.",
                "examples": exhausted[:10],
            }
        )
    primary_targets = metrics.get("primary_targets")
    if (
        not isinstance(primary_targets, int)
        or isinstance(primary_targets, bool)
        or primary_targets <= 0
    ):
        failures.append(
            {
                "code": "PRIMARY_TARGETS_MISSING",
                "priority": "P1",
                "detail": "No visible primary interaction target was rendered.",
            }
        )
    page_errors = result.get("page_errors") or []
    if page_errors:
        failures.append(
            {
                "code": "UNCAUGHT_PAGE_ERROR",
                "priority": "P1",
                "detail": f"{len(page_errors)} uncaught page errors were observed.",
                "examples": page_errors[:10],
            }
        )
    return failures


def _page_metrics(page) -> dict[str, Any]:
    selectors = json.dumps(list(PRIMARY_SELECTORS))
    return page.evaluate(
        f"""() => {{
          const root = document.documentElement;
          const meta = document.querySelector('meta[name="viewport"]');
          const filterMakesTransparent = (filter) => {{
            for (const match of filter.matchAll(/opacity[(]([^)]*)[)]/gi)) {{
              const value = Number.parseFloat(match[1]);
              if (Number.isFinite(value) && value <= 0) return true;
            }}
            return false;
          }};
          const visible = (el) => {{
            const rect = el.getBoundingClientRect();
            if (!(rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.right > 0 && rect.top < window.innerHeight && rect.left < window.innerWidth)) return false;
            for (let node = el; node instanceof Element; node = node.parentElement) {{
              const style = getComputedStyle(node);
              if (style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse' || Number(style.opacity) <= 0 || filterMakesTransparent(style.filter) || style.pointerEvents === 'none') return false;
              if (node.hasAttribute('hidden') || node.hasAttribute('inert') || node.getAttribute('aria-hidden') === 'true' || node.getAttribute('aria-disabled') === 'true') return false;
            }}
            return true;
          }};
          const effectiveBounds = (el) => {{
            const rect = el.getBoundingClientRect();
            let left = Math.max(0, rect.left);
            let right = Math.min(window.innerWidth, rect.right);
            let top = Math.max(0, rect.top);
            let bottom = Math.min(window.innerHeight, rect.bottom);
            for (let node = el.parentElement; node instanceof Element; node = node.parentElement) {{
              const style = getComputedStyle(node);
              const contain = style.contain.split(/\\s+/);
              const clipsPaint = style.clipPath !== 'none' || contain.some(value => value === 'paint' || value === 'strict' || value === 'content');
              const clipsX = clipsPaint || style.overflowX !== 'visible';
              const clipsY = clipsPaint || style.overflowY !== 'visible';
              if (clipsX || clipsY) {{
                const clip = node.getBoundingClientRect();
                if (clipsX) {{ left = Math.max(left, clip.left); right = Math.min(right, clip.right); }}
                if (clipsY) {{ top = Math.max(top, clip.top); bottom = Math.min(bottom, clip.bottom); }}
              }}
            }}
            return {{left, right, top, bottom, width: Math.max(0, right - left), height: Math.max(0, bottom - top)}};
          }};
          const hitAt = (el, x, y) => {{
            const hit = document.elementFromPoint(x, y);
            return hit instanceof Element && (hit === el || el.contains(hit));
          }};
          const maxHitCoverageCells = 1000000;
          let remainingHitCoverageCells = maxHitCoverageCells;
          const hasMinimumHitArea = (el, bounds) => {{
            if (bounds.width < 44 || bounds.height < 44) return false;
            const sampleStep = 1 / Math.max(1, Math.min(4, window.devicePixelRatio || 1));
            const originCountX = Math.floor((bounds.width - 44) / sampleStep) + 1;
            const originCountY = Math.floor((bounds.height - 44) / sampleStep) + 1;
            const windowCells = Math.ceil(44 / sampleStep - 0.5 - 1e-9);
            const columns = originCountX + windowCells - 1;
            const rows = originCountY + windowCells - 1;
            const coverageCells = columns * rows;
            if (!Number.isSafeInteger(coverageCells) || coverageCells > remainingHitCoverageCells) return null;
            remainingHitCoverageCells -= coverageCells;
            const stride = columns + 1;
            const blockedPrefix = new Uint32Array((rows + 1) * stride);
            for (let row = 0; row < rows; row += 1) {{
              let blockedInRow = 0;
              const y = bounds.top + (row + 0.5) * sampleStep;
              for (let column = 0; column < columns; column += 1) {{
                const x = bounds.left + (column + 0.5) * sampleStep;
                if (!hitAt(el, x, y)) blockedInRow += 1;
                blockedPrefix[(row + 1) * stride + column + 1] =
                  blockedPrefix[row * stride + column + 1] + blockedInRow;
              }}
            }}
            for (let originY = 0; originY < originCountY; originY += 1) {{
              for (let originX = 0; originX < originCountX; originX += 1) {{
                const right = originX + windowCells;
                const bottom = originY + windowCells;
                const blocked =
                  blockedPrefix[bottom * stride + right]
                  - blockedPrefix[originY * stride + right]
                  - blockedPrefix[bottom * stride + originX]
                  + blockedPrefix[originY * stride + originX];
                if (blocked === 0) return true;
              }}
            }}
            return false;
          }};
          const actionable = (el) => {{
            if (!visible(el) || el.matches(':disabled') || el.hasAttribute('disabled') || el.getAttribute('aria-disabled') === 'true') return false;
            if (el.getAttribute('role') === 'button') return el.tabIndex >= 0;
            if (el.tagName === 'A') return Boolean((el.getAttribute('href') || '').trim());
            if (el.tagName === 'BUTTON' || el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA') return true;
            return false;
          }};
          const selectors = {selectors};
          const nodes = [...new Set(selectors.flatMap(selector => [...document.querySelectorAll(selector)]))].filter(actionable);
          const undersized = nodes.map((el) => {{
            const bounds = effectiveBounds(el);
            const hitArea = hasMinimumHitArea(el, bounds);
            return {{
              tag: el.tagName,
              text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 80),
              href: el.getAttribute('href'),
              width: Math.round(bounds.width * 100) / 100,
              height: Math.round(bounds.height * 100) / 100,
              hit_testable_44: hitArea,
              hit_area_scan_exhausted: hitArea === null,
            }};
          }}).filter(item => item.width < 44 || item.height < 44 || item.hit_testable_44 !== true);
          return {{
            title: document.title,
            viewport_meta: meta ? meta.getAttribute('content') : null,
            inner_width: window.innerWidth,
            scroll_width: root.scrollWidth,
            horizontal_overflow: root.scrollWidth > window.innerWidth + 2,
            primary_targets: nodes.length,
            undersized_primary_targets: undersized,
            hit_area_sample_budget: maxHitCoverageCells,
            hit_area_samples_reserved: maxHitCoverageCells - remainingHitCoverageCells,
            release_marker: document.documentElement.getAttribute('data-szl-release') || document.body?.getAttribute('data-szl-release') || document.querySelector('[data-szl-release]')?.getAttribute('data-szl-release') || null,
          }};
        }}"""
    )


def audit_spaces(
    records: list[dict[str, Any]],
    output_dir: Path,
    chrome: str | None = None,
) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    output_dir.mkdir(parents=True, exist_ok=True)
    screenshots = output_dir / "screenshots"
    screenshots.mkdir(parents=True, exist_ok=True)
    executable = (
        chrome
        or shutil.which("google-chrome")
        or shutil.which("chromium")
        or shutil.which("chromium-browser")
    )
    results: list[dict[str, Any]] = []

    with sync_playwright() as playwright:
        launch: dict[str, Any] = {"headless": True}
        if executable:
            launch["executable_path"] = executable
        browser = playwright.chromium.launch(**launch)
        for record in records:
            repo_id = str(record["id"])
            stage = runtime_stage(record)
            asset = {
                "space_id": repo_id,
                "url": space_url(record),
                "sdk": sdk(record),
                "app_file": app_file(record),
                "short_description": short_description(record),
                "repository_sha": repository_sha(record),
                "runtime_sha": runtime_sha(record),
                "runtime_stage": stage,
                "metadata_failures": metadata_failures(record),
                "viewport_results": [],
            }
            if stage in NON_RUNNING_STAGES or stage != "RUNNING" or asset["url"] is None:
                results.append(asset)
                continue

            for width, height in VIEWPORTS:
                page = browser.new_page(viewport={"width": width, "height": height})
                console_errors: list[dict[str, str]] = []
                page_errors: list[str] = []
                page.on(
                    "console",
                    lambda message, bucket=console_errors: bucket.append(
                        {"type": message.type, "text": message.text}
                    )
                    if message.type == "error"
                    else None,
                )
                page.on("pageerror", lambda error, bucket=page_errors: bucket.append(str(error)))
                response = None
                load_error = None
                try:
                    response = page.goto(
                        asset["url"],
                        wait_until="domcontentloaded",
                        timeout=35_000,
                    )
                    page.wait_for_timeout(1_000)
                except Exception as error:  # pragma: no cover - public network boundary
                    load_error = str(error)
                try:
                    metrics = _page_metrics(page)
                except Exception as error:  # pragma: no cover - broken page boundary
                    metrics = {
                        "viewport_meta": None,
                        "inner_width": width,
                        "scroll_width": None,
                        "horizontal_overflow": None,
                        "primary_targets": 0,
                        "undersized_primary_targets": [],
                        "metrics_error": str(error),
                    }
                viewport_result = {
                    "viewport": {"width": width, "height": height},
                    "http_status": response.status if response else None,
                    "load_error": load_error,
                    "console_errors": console_errors,
                    "page_errors": page_errors,
                    "metrics": metrics,
                }
                viewport_result["failures"] = evaluate_page(viewport_result)
                if viewport_result["failures"] and width in {390, 1440}:
                    safe = re.sub(r"[^a-zA-Z0-9_.-]+", "-", repo_id).strip("-")
                    path = screenshots / f"{safe}-{width}x{height}.png"
                    try:
                        page.screenshot(path=str(path), full_page=True)
                        viewport_result["screenshot"] = str(path.relative_to(output_dir))
                    except Exception as error:  # pragma: no cover
                        viewport_result["screenshot_error"] = str(error)
                asset["viewport_results"].append(viewport_result)
                page.close()
            results.append(asset)
        browser.close()

    priority_counts: Counter[str] = Counter()
    code_counts: Counter[str] = Counter()
    blocked_assets = 0
    running_assets = 0
    viewport_checks = 0
    for asset in results:
        if asset["runtime_stage"] == "RUNNING":
            running_assets += 1
        failures = list(asset["metadata_failures"])
        for viewport in asset["viewport_results"]:
            viewport_checks += 1
            failures.extend(viewport["failures"])
        asset["failures"] = failures
        asset["status"] = "PASS" if not failures else "BLOCKED"
        if failures:
            blocked_assets += 1
        for failure in failures:
            priority_counts[failure["priority"]] += 1
            code_counts[failure["code"]] += 1

    summary = {
        "spaces_observed": len(results),
        "spaces_running": running_assets,
        "spaces_blocked": blocked_assets,
        "spaces_passing": len(results) - blocked_assets,
        "viewport_classes": len(VIEWPORTS),
        "viewport_checks": viewport_checks,
        "failures_total": sum(priority_counts.values()),
        "failures_by_priority": dict(sorted(priority_counts.items())),
        "failures_by_code": dict(sorted(code_counts.items())),
        "status": "PASS" if blocked_assets == 0 else "BLOCKED",
    }
    return {
        "schema": "szl.hf-space-frontend-census/v1",
        "organization": HF_ORG,
        "remote_mutation": False,
        "viewports": [
            {"width": width, "height": height} for width, height in VIEWPORTS
        ],
        "summary": summary,
        "spaces": results,
    }


def write_csv(report: dict[str, Any], path: Path) -> None:
    rows: list[dict[str, Any]] = []
    for asset in report["spaces"]:
        codes = sorted({failure["code"] for failure in asset["failures"]})
        priorities = sorted({failure["priority"] for failure in asset["failures"]})
        rows.append(
            {
                "space_id": asset["space_id"],
                "status": asset["status"],
                "runtime_stage": asset["runtime_stage"],
                "sdk": asset["sdk"],
                "repository_sha": asset["repository_sha"],
                "runtime_sha": asset["runtime_sha"],
                "failure_priorities": ",".join(priorities),
                "failure_codes": ",".join(codes),
            }
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else ["space_id"])
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=Path("evidence/hf-space-frontend-census"))
    parser.add_argument("--chrome")
    parser.add_argument("--author", default=HF_ORG)
    args = parser.parse_args()

    records = fetch_spaces(args.author)
    report = audit_spaces(records, args.output_dir, args.chrome)
    report_path = args.output_dir / "report.json"
    report_path.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    write_csv(report, args.output_dir / "summary.csv")
    print(json.dumps(report["summary"], indent=2, sort_keys=True))
    return 0 if report["summary"]["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
