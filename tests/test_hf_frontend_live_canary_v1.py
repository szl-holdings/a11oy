from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "audit_hf_frontend_live_canary_v1.py"
WORKFLOW = ROOT / ".github" / "workflows" / "hf-frontend-live-canary-v1.yml"
LANDING = ROOT / "a11oy_landing.html"
SPEC = importlib.util.spec_from_file_location("hf_frontend_live_canary_v1", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _page_result(**overrides):
    result = {
        "surface": "fixture",
        "viewport": {"width": 390, "height": 844},
        "http_status": 200,
        "load_error": None,
        "page_errors": [],
        "console_errors": [],
        "metrics": {
            "viewport_meta": "width=device-width, initial-scale=1",
            "inner_width": 390,
            "scroll_width": 390,
            "horizontal_overflow": False,
            "primary_targets": 1,
            "undersized_primary_targets": [],
        },
    }
    result.update(overrides)
    return result


def _build_payload(revision: str):
    return {
        "status": "OBSERVED",
        "build": {
            "revision": revision,
            "revision_source": "env:SZL_GIT_SHA",
        },
    }


def _organization_deployment(revision: str):
    return {
        "schema": "szl.hf-static-deployment/v1",
        "source": {
            "repository": "szl-holdings/.github",
            "manifest": "huggingface/org-card.manifest.json",
            "revision": revision,
        },
        "target": {
            "repo_id": "SZLHOLDINGS/README",
            "repo_type": "space",
            "live_base_url": "https://szlholdings-readme.static.hf.space",
        },
    }


def test_page_contract_passes_clean_fixture() -> None:
    assert MODULE.evaluate_page_result(_page_result()) == []


def test_page_contract_rejects_overflow_and_undersized_targets() -> None:
    result = _page_result(
        metrics={
            "viewport_meta": "width=device-width, initial-scale=1",
            "inner_width": 390,
            "scroll_width": 430,
            "horizontal_overflow": True,
            "primary_targets": 1,
            "undersized_primary_targets": [
                {"tag": "A", "text": "Open", "width": 36, "height": 30}
            ],
        }
    )
    codes = {failure["code"] for failure in MODULE.evaluate_page_result(result)}
    assert codes == {"HORIZONTAL_OVERFLOW", "PRIMARY_TARGET_UNDERSIZED"}


def test_page_contract_rejects_missing_viewport_and_script_error() -> None:
    result = _page_result(
        page_errors=["ReferenceError: fixture"],
        metrics={
            "viewport_meta": None,
            "inner_width": 390,
            "scroll_width": 390,
            "horizontal_overflow": False,
            "primary_targets": 1,
            "undersized_primary_targets": [],
        },
    )
    codes = {failure["code"] for failure in MODULE.evaluate_page_result(result)}
    assert codes == {"VIEWPORT_META_MISSING", "PAGE_SCRIPT_ERROR"}


def _space_metadata(
    revision: str,
    stage: str = "RUNNING",
    *,
    include_runtime_sha: bool = True,
    space_id: str = "SZLHOLDINGS/a11oy",
    sdk: str = "docker",
):
    runtime = {"stage": stage}
    if include_runtime_sha:
        runtime["sha"] = revision
    return {
        "id": space_id,
        "sha": revision,
        "sdk": sdk,
        "runtime": runtime,
    }


def test_page_contract_rejects_fixed_width_and_blank_shell() -> None:
    result = _page_result(
        metrics={
            "viewport_meta": "width=1024",
            "inner_width": 390,
            "scroll_width": 390,
            "horizontal_overflow": False,
            "primary_targets": 0,
            "undersized_primary_targets": [],
        }
    )
    codes = {failure["code"] for failure in MODULE.evaluate_page_result(result)}
    assert codes == {"VIEWPORT_META_UNSAFE", "PRIMARY_TARGETS_MISSING"}


def test_browser_probe_counts_only_actionable_in_view_targets() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    for contract in (
        "rect.bottom > 0",
        "rect.top < window.innerHeight",
        "Number(style.opacity) <= 0",
        "filter.matchAll(/opacity[(]([^)]*)[)]/gi)",
        "filterMakesTransparent(style.filter)",
        "style.pointerEvents === 'none'",
        "node.hasAttribute('inert')",
        "node.getAttribute('aria-disabled') === 'true'",
        "document.elementFromPoint(x, y)",
        "hit === el || el.contains(hit)",
        "style.overflowX !== 'visible'",
        "const bounds = effectiveBounds(el)",
        "hasMinimumHitArea(el, bounds)",
        "window.devicePixelRatio || 1",
        "const maxHitCoverageCells = 1000000",
        "coverageCells > remainingHitCoverageCells",
        "new Uint32Array((rows + 1) * stride)",
        "if (!hitAt(el, x, y)) blockedInRow += 1",
        "blockedPrefix[bottom * stride + right]",
        "if (blocked === 0) return true",
        "Math.floor((bounds.width - 44) / sampleStep) + 1",
        "Math.floor((bounds.height - 44) / sampleStep) + 1",
        "originX < originCountX",
        "originY < originCountY",
        "hit_area_scan_exhausted: hitArea === null",
        "hit_area_samples_reserved: maxHitCoverageCells - remainingHitCoverageCells",
        "item.hit_testable_44 !== true",
        "el.matches(':disabled')",
        "el.getAttribute('aria-disabled') === 'true'",
        "if (el.getAttribute('role') === 'button') return el.tabIndex >= 0",
        ".filter(actionable)",
    ):
        assert contract in source
    assert "const hitTestable" not in source
    assert "!hitTestable(el)" not in source
    assert "[x + 1, y + 1]" not in source
    assert "const startsX =" not in source
    assert "const startsY =" not in source


def test_page_contract_fails_distinctly_when_hit_scan_budget_is_exhausted() -> None:
    result = _page_result(
        metrics={
            "viewport_meta": "width=device-width, initial-scale=1",
            "inner_width": 390,
            "scroll_width": 390,
            "horizontal_overflow": False,
            "primary_targets": 1,
            "undersized_primary_targets": [
                {
                    "tag": "BUTTON",
                    "width": 1000,
                    "height": 1000,
                    "hit_testable_44": None,
                    "hit_area_scan_exhausted": True,
                }
            ],
        }
    )
    codes = {failure["code"] for failure in MODULE.evaluate_page_result(result)}
    assert codes == {"PRIMARY_TARGET_HIT_SCAN_EXHAUSTED"}


def test_hit_area_coverage_search_is_exact_reusable_and_bounded() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    probes = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "const maxHitCoverageCells" in node.value
    ]
    assert len(probes) == 1
    source = probes[0]
    fragment = source[
        source.index("const maxHitCoverageCells") : source.index("const actionable")
    ]

    space_script = ROOT / "scripts" / "audit_hf_space_frontends_v1.py"
    space_spec = importlib.util.spec_from_file_location("space_probe_parity", space_script)
    assert space_spec and space_spec.loader
    space_module = importlib.util.module_from_spec(space_spec)
    space_spec.loader.exec_module(space_module)

    class CapturePage:
        value = ""

        def evaluate(self, value: str):
            self.value = value
            return {}

    capture = CapturePage()
    space_module._page_metrics(capture)
    space_fragment = capture.value[
        capture.value.index("const maxHitCoverageCells") : capture.value.index(
            "const actionable"
        )
    ]
    assert re.sub(r"\s+", "", fragment) == re.sub(r"\s+", "", space_fragment)
    actionable_fragment = source[
        source.index("const actionable") : source.index("const selectors")
    ]
    space_actionable_fragment = capture.value[
        capture.value.index("const actionable") : capture.value.index("const selectors")
    ]
    assert re.sub(r"\s+", "", actionable_fragment) == re.sub(
        r"\s+", "", space_actionable_fragment
    )

    program = (
        "const makeProbe = (hitAt, dpr) => {\n"
        "  const window = {devicePixelRatio: dpr};\n"
        + fragment
        + "  return hasMinimumHitArea;\n};\n"
        "const makeActionable = (visible, hitTestable) => {\n"
        + actionable_fragment
        + "  return actionable;\n};\n"
        "const element = (tagName, attributes = {}, tabIndex = -1) => ({\n"
        "  tagName, tabIndex, matches: () => false,\n"
        "  hasAttribute: (name) => Object.hasOwn(attributes, name),\n"
        "  getAttribute: (name) => Object.hasOwn(attributes, name) ? attributes[name] : null,\n"
        "});\n"
        "const bounds = (width, height) => ({left: 0, top: 0, width, height});\n"
        "const shifted = makeProbe((_el, x, y) => x >= 10 && x < 54 && y >= 0 && y < 44, 1)(null, bounds(200, 44));\n"
        "const striped = makeProbe((_el, _x, y) => !(y >= 20 && y < 21), 1)(null, bounds(100, 44));\n"
        "const coarseRejected = makeActionable(() => true, () => false);\n"
        "const normallyVisible = makeActionable(() => true, () => true);\n"
        "const offCenterButton = coarseRejected(element('BUTTON'));\n"
        "const roleAnchor = normallyVisible(element('A', {role: 'button'}, 0));\n"
        "const hrefAnchor = normallyVisible(element('A', {href: '/go'}));\n"
        "const inertAnchor = normallyVisible(element('A'));\n"
        "let boundedCalls = 0;\n"
        "const bounded = makeProbe(() => { boundedCalls += 1; return false; }, 4)(null, bounds(200, 200));\n"
        "let exhaustedCalls = 0;\n"
        "const exhausted = makeProbe(() => { exhaustedCalls += 1; return true; }, 4)(null, bounds(1440, 1000));\n"
        "process.stdout.write(JSON.stringify({shifted, striped, offCenterButton, roleAnchor, hrefAnchor, inertAnchor, bounded, boundedCalls, exhausted, exhaustedCalls}));\n"
    )
    completed = subprocess.run(
        ["node", "-e", program],
        check=True,
        capture_output=True,
        text=True,
    )
    observed = json.loads(completed.stdout)
    assert observed == {
        "shifted": True,
        "striped": False,
        "offCenterButton": True,
        "roleAnchor": True,
        "hrefAnchor": True,
        "inertAnchor": False,
        "bounded": False,
        "boundedCalls": 640000,
        "exhausted": None,
        "exhaustedCalls": 0,
    }


def test_viewport_clipped_target_is_remeasured_without_weakening_hit_test() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    probes = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "const measureTarget" in node.value
    ]
    assert len(probes) == 1
    source = probes[0]
    hit_scan = source[
        source.index("const effectiveBounds") : source.index("const actionable")
    ]
    measure = source[source.index("const measureTarget") : source.index("const nodes")]

    program = """
const run = (config) => {
  class Element {
    contains(other) { return other === this; }
  }
  const window = {
    innerWidth: 360, innerHeight: 800, devicePixelRatio: 1,
    scrollX: 0, scrollY: 0, scrollCalls: 0,
    scrollBy({left, top}) {
      this.scrollCalls += 1;
      this.scrollX = Math.max(0, Math.min(1000, this.scrollX + left));
      this.scrollY = Math.max(0, Math.min(config.maxScroll ?? 1000, this.scrollY + top));
    },
    scrollTo({left, top}) { this.scrollX = left; this.scrollY = top; },
  };
  const target = new Element();
  const overlay = new Element();
  const parent = new Element();
  const top = () => config.top - (config.fixed ? 0 : window.scrollY);
  const rect = () => ({
    left: 20, right: 20 + config.size, width: config.size,
    top: top(), bottom: top() + config.size, height: config.size,
  });
  target.getBoundingClientRect = rect;
  target.parentElement = config.innerClip ? parent : null;
  parent.parentElement = null;
  parent.getBoundingClientRect = () => ({
    left: 20, right: 20 + config.size,
    top: top(), bottom: top() + 30,
  });
  const getComputedStyle = (node) => ({
    contain: 'none', clipPath: 'none',
    overflowX: 'visible', overflowY: node === parent ? 'hidden' : 'visible',
  });
  const inside = (box, x, y) => x >= box.left && x < box.right && y >= box.top && y < box.bottom;
  const document = {
    elementFromPoint(x, y) {
      if (x < 0 || x >= window.innerWidth || y < 0 || y >= window.innerHeight) return null;
      if (!inside(rect(), x, y)) return null;
      if (config.innerClip && !inside(parent.getBoundingClientRect(), x, y)) return null;
      if (config.overlay && y >= top() + 20 && y < top() + 28) return overlay;
      return target;
    },
  };
  /* HIT_SCAN */
  /* MEASURE */
  const observed = measureTarget(target);
  return {
    width: observed.bounds.width,
    height: observed.bounds.height,
    hitArea: observed.hitArea,
    scrollCalls: window.scrollCalls,
    scrollRestored: window.scrollX === 0 && window.scrollY === 0,
  };
};
const results = {
  scrollableEdge: run({top: 790, size: 48}),
  fixedEdge: run({top: 790, size: 48, fixed: true}),
  noScrollEdge: run({top: 790, size: 48, maxScroll: 0}),
  innerClip: run({top: 790, size: 48, innerClip: true}),
  genuinelySmall: run({top: 100, size: 40}),
  overlay: run({top: 100, size: 48, overlay: true}),
  revealedOverlay: run({top: 790, size: 48, overlay: true}),
};
process.stdout.write(JSON.stringify(results));
""".replace("/* HIT_SCAN */", hit_scan).replace("/* MEASURE */", measure)
    completed = subprocess.run(
        ["node", "-e", program],
        check=True,
        capture_output=True,
        text=True,
    )
    observed = json.loads(completed.stdout)
    assert observed == {
        "scrollableEdge": {
            "width": 48, "height": 48, "hitArea": True,
            "scrollCalls": 1, "scrollRestored": True,
        },
        "fixedEdge": {
            "width": 48, "height": 10, "hitArea": False,
            "scrollCalls": 1, "scrollRestored": True,
        },
        "noScrollEdge": {
            "width": 48, "height": 10, "hitArea": False,
            "scrollCalls": 1, "scrollRestored": True,
        },
        "innerClip": {
            "width": 48, "height": 30, "hitArea": False,
            "scrollCalls": 1, "scrollRestored": True,
        },
        "genuinelySmall": {
            "width": 40, "height": 40, "hitArea": False,
            "scrollCalls": 0, "scrollRestored": True,
        },
        "overlay": {
            "width": 48, "height": 48, "hitArea": False,
            "scrollCalls": 0, "scrollRestored": True,
        },
        "revealedOverlay": {
            "width": 48, "height": 48, "hitArea": False,
            "scrollCalls": 1, "scrollRestored": True,
        },
    }


def test_identity_contract_accepts_exact_source_and_running_runtime() -> None:
    source = "a" * 40
    hf_sha = "b" * 40
    org_sha = "c" * 40
    identity = {
        "organization_deployment": _organization_deployment(org_sha),
        "a11oy_space_build": _build_payload(source),
        "a11oy_domain_build": _build_payload(source),
        "a11oy_space_metadata": _space_metadata(hf_sha),
        "organization_space_metadata": _space_metadata(
            org_sha,
            include_runtime_sha=False,
            space_id="SZLHOLDINGS/README",
            sdk="static",
        ),
    }
    assert MODULE.evaluate_identity(identity, source) == []


def test_identity_contract_rejects_equal_but_stale_source() -> None:
    expected = "f" * 40
    stale = "a" * 40
    identity = {
        "organization_deployment": _organization_deployment("c" * 40),
        "a11oy_space_build": _build_payload(stale),
        "a11oy_domain_build": _build_payload(stale),
        "a11oy_space_metadata": _space_metadata("b" * 40),
        "organization_space_metadata": _space_metadata(
            "c" * 40,
            include_runtime_sha=False,
            space_id="SZLHOLDINGS/README",
            sdk="static",
        ),
    }
    codes = {
        failure["code"] for failure in MODULE.evaluate_identity(identity, expected)
    }
    assert {"SPACE_SOURCE_BINDING_FAILED", "DOMAIN_SOURCE_BINDING_FAILED"}.issubset(codes)


def test_identity_contract_rejects_divergence_and_unbound_runtime() -> None:
    identity = {
        "organization_deployment": {},
        "a11oy_space_build": _build_payload("a" * 40),
        "a11oy_domain_build": _build_payload("b" * 40),
        "a11oy_space_metadata": {
            "sha": "c" * 40,
            "runtime": {"stage": "PAUSED", "sha": "d" * 40},
        },
        "organization_space_metadata": _space_metadata(
            "e" * 40,
            stage="PAUSED",
            include_runtime_sha=False,
            space_id="SZLHOLDINGS/README",
            sdk="static",
        ),
    }
    codes = {
        failure["code"]
        for failure in MODULE.evaluate_identity(identity, "a" * 40)
    }
    assert {
        "ORG_DEPLOYMENT_IDENTITY_FAILED",
        "DOMAIN_SPACE_SOURCE_DIVERGENCE",
        "HF_RUNTIME_IDENTITY_FAILED",
        "ORG_HF_RUNTIME_IDENTITY_FAILED",
    }.issubset(codes)


def test_organization_deployment_rejects_unrelated_sha() -> None:
    payload = {"unrelated": {"cache_key": "b" * 40}}
    assert MODULE._organization_deployment_revision(payload) is None


def test_workflow_separates_pr_contract_from_trusted_live_authority() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    pr_contract = workflow.split("\n  contract:\n", 1)[1].split(
        "\n  trusted-contract:\n", 1
    )[0]
    trusted_contract = workflow.split("\n  trusted-contract:\n", 1)[1].split(
        "\n  live-canary:\n", 1
    )[0]
    live_canary = workflow.split("\n  live-canary:\n", 1)[1]

    assert '--expected-source-sha "$EXPECTED_SOURCE_SHA"' in workflow
    assert workflow.count("- a11oy_landing.html") == 1
    assert workflow.count("- scripts/audit_hf_space_frontends_v1.py") == 1
    assert "workflows: [\"Sync and Relock Canonical Hugging Face Space\"]" in workflow
    assert "\n  push:\n" not in workflow

    assert "if: ${{ github.event_name == 'pull_request' }}" in pr_contract
    assert "permissions:\n      contents: read" in pr_contract
    assert "Checkout pull-request source" in pr_contract
    assert "\n          ref:" not in pr_contract
    assert "\n          cache:" not in pr_contract
    assert "GH_TOKEN" not in pr_contract
    assert "issues: write" not in pr_contract
    assert "actions/cache" not in pr_contract

    assert "if: ${{ github.event_name != 'pull_request' }}" in trusted_contract
    assert trusted_contract.startswith(
        "    name: HF frontend live canary trusted contract\n"
    ), (
        "this job must not report the required 'trusted-contract' context: it "
        "skips on pull requests, and a skipped duplicate shadowed the required "
        "context from wave4-trusted-contract-pr-v1.yml, which blocked merges of "
        "pull requests whose checks were otherwise green"
    )
    assert "\n    name: trusted-contract\n" not in trusted_contract
    assert "source_sha: ${{ steps.verify-source.outputs.source_sha }}" in trusted_contract
    assert "Resolve current protected main before checkout" in trusted_contract
    assert "ref: refs/heads/main" in trusted_contract
    assert trusted_contract.index("git/ref/heads/main") < trusted_contract.index(
        "Checkout literal protected main"
    )
    assert trusted_contract.index("Verify protected main did not move across checkout") < (
        trusted_contract.index("Install pinned focused-test dependencies")
    )
    assert 'test "$SYNC_CONCLUSION" = success' in trusted_contract
    assert 'test "$SYNC_HEAD_BRANCH" = main' in trusted_contract
    assert '[[ "$SYNC_HEAD_SHA" =~ ^[0-9a-f]{40}$ ]]' in trusted_contract
    assert 'test "$SYNC_HEAD_SHA" = "$current_main"' in trusted_contract
    assert 'test "$checked_out" = "$PRECHECK_SOURCE_SHA"' in trusted_contract
    assert 'test "$current_main" = "$PRECHECK_SOURCE_SHA"' in trusted_contract

    assert "needs: trusted-contract" in live_canary
    assert "needs.trusted-contract.result == 'success'" in live_canary
    preflight = live_canary.split(
        "- name: Require exact current protected main\n", 1
    )[1].split("- name: Set up Python\n", 1)[0]
    stale_gate = preflight.index(
        'if [ "$current_main" != "$EXPECTED_SOURCE_SHA" ]'
    )
    checkout_gate = preflight.index(
        'test "$checked_out" = "$EXPECTED_SOURCE_SHA"'
    )
    assert stale_gate < checkout_gate
    assert 'echo "stale=true" >> "$GITHUB_OUTPUT"' in preflight
    assert preflight.index('echo "stale=true" >> "$GITHUB_OUTPUT"') < checkout_gate
    assert (
        "EXPECTED_SOURCE_SHA: ${{ needs.trusted-contract.outputs.source_sha }}"
        in live_canary
    )
    assert "ref: refs/heads/main" in live_canary
    assert "ref: ${{" not in workflow
    assert trusted_contract.count("git/ref/heads/main") == 2
    assert live_canary.count("git/ref/heads/main") == 2
    assert 'issue_output="$(gh issue list' in workflow
    assert "mapfile -t issue_matches < <(" not in workflow
    assert 'gh issue reopen "$number" --repo "$GITHUB_REPOSITORY" || true' not in workflow
    assert '--comment "All live viewport' in workflow
    assert 'actions/runs/${GITHUB_RUN_ID}." || true' not in workflow
    assert "id: evidence" in workflow
    assert "if: ${{ always() && steps.evidence.outcome == 'success' }}" in workflow


def _owned_landing_css() -> str:
    landing = LANDING.read_text(encoding="utf-8")
    binding = '<link rel="stylesheet" href="/assets/a11oy-homepage.css?v=61c132098e06" id="szl-homepage-shell" />'
    assert landing.count(binding) == 1
    assert landing.index('/assets/szl/szl-design-system.css') < landing.index(binding)
    # Inspect the fixed shipped path, never an arbitrary URL extracted from HTML.
    return (LANDING.parent / "console/assets/a11oy-homepage.css").read_text(encoding="utf-8")


def test_measured_frontdoor_targets_have_minimum_touch_height() -> None:
    landing = LANDING.read_text(encoding="utf-8")
    css = re.sub(r"\s+", "", _owned_landing_css())
    nav = css.split('.navnava{', 1)[1].split('}', 1)[0]
    for declaration in ("display:inline-flex", "align-items:center", "min-width:44px", "min-height:48px"):
        assert declaration in nav
    assert 'id="fw-hash-btn"' in landing


def test_summary_is_fail_closed() -> None:
    clean = _page_result()
    clean["failures"] = []
    summary = MODULE.build_summary([clean], [])
    assert summary["status"] == "PASS"
    blocked = _page_result()
    blocked["failures"] = [{"code": "HORIZONTAL_OVERFLOW"}]
    summary = MODULE.build_summary([blocked], [{"code": "SOURCE"}])
    assert summary["status"] == "BLOCKED"
    assert summary["page_failures"] == 1
    assert summary["identity_failures"] == 1


def test_landing_mobile_controls_reserve_a_full_live_canary_hit_area() -> None:
    css = re.sub(r"\s+", "", _owned_landing_css())
    menu = re.search(r"\.menu-toggle\{[^}]+\}", css)
    assert menu is not None
    contract = menu.group(0)
    for token in ("width:48px", "min-width:48px", "min-height:48px", "border-radius:6px"):
        assert token in contract
    # A minimum preserves enlargement; a fixed height would clip resized text.
    assert "width:44px" not in contract
    assert "height:44px" not in contract
    assert ".cta-row.btn{width:100%;min-height:52px;border-radius:6px;white-space:normal;text-align:center}" in css
    assert "overflow:visible!important" in css
    assert "env(safe-area-inset-left,0px)" in css
    assert "env(safe-area-inset-right,0px)" in css


def test_public_experience_gate_uses_the_stylesheets_actually_shipped() -> None:
    import yaml

    landing = LANDING.read_text(encoding="utf-8")
    workflow = yaml.safe_load((LANDING.parent / ".github/workflows/public-experience-frontier-v4.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["public-experience-frontier"]["steps"]
    command = next(step["run"] for step in steps if step.get("name") == "Enforce root mobile/accessibility contract")
    stylesheets = re.findall(r'href="(/assets/[^\"?]+\.css)(?:\?[^\"]+)?"', landing)
    assert len(stylesheets) == 5
    for href in stylesheets:
        assert "target/console" + href in command
    assert "target/a11oy_landing.html" in command
    assert "apex-v2.css" not in command
    assert "--allow-no-skip-link" not in command


def _asset_inputs():
    from hashlib import sha256

    blobs = {ext: (ROOT / f"console/assets/szl-governed-proposal.{ext}").read_bytes()
             for ext in ("css", "js")}
    digests = {ext: sha256(data).hexdigest() for ext, data in blobs.items()}
    html = (
        f'<link rel="stylesheet" href="/assets/szl-governed-proposal.css?v={digests["css"]}">'
        f'<script defer src="/assets/szl-governed-proposal.js?v={digests["js"]}"></script>'
    )
    return blobs, digests, html


def _exercise_assets(monkeypatch, *, transform=lambda h: h, after=None, stale=False, offline=False):
    blobs, digests, html = _asset_inputs()
    identity = {f"a11oy_{side}_build": _build_payload("a" * 40) for side in ("space", "domain")}
    domain = "https://a-11-oy.com/"
    space = "https://szlholdings-a11oy.hf.space/"
    calls = []

    def read(url, *args, **kwargs):
        calls.append(url)
        root = domain if url.startswith(domain) else space
        if url == root + "api/build-info":
            return json.dumps(after if root == domain and after is not None else _build_payload("a" * 40)).encode()
        if url == root + "console?view=ask":
            return (transform(html) if root == domain else html).encode()
        for ext in blobs:
            if url == root + f'assets/szl-governed-proposal.{ext}?v={digests[ext]}':
                if root == domain and ext == "js":
                    if offline:
                        raise TimeoutError("untrusted transport detail")
                    if stale:
                        return blobs["css"]
                return blobs[ext]
        raise AssertionError("unexpected network destination")

    monkeypatch.setattr(MODULE, "_read_console_bytes", read)
    evidence, failures = MODULE.check_proposal_assets(identity, "a" * 40)
    assert evidence["space"]["status"] == "match"
    assert all(url.startswith((domain, space)) for url in calls)
    assert "untrusted transport detail" not in json.dumps([evidence, failures])
    return evidence["domain"], failures


def test_proposal_asset_match_and_stale_cache(monkeypatch):
    item, failures = _exercise_assets(monkeypatch)
    assert item["status"] == "match" and not failures
    item, failures = _exercise_assets(monkeypatch, stale=True)
    assert item["status"] == "drift"
    assert item["observed"]["js"] != item["expected"]["js"]
    assert MODULE.build_summary([], failures)["status"] == "BLOCKED"


def test_proposal_asset_read_is_bracketed_by_build_observations(monkeypatch):
    item, failures = _exercise_assets(monkeypatch, after=_build_payload("b" * 40))
    assert item["status"] == "changed" and failures
    item, failures = _exercise_assets(monkeypatch, after={})
    assert item["status"] == "unknown" and failures
    item, failures = _exercise_assets(monkeypatch, offline=True)
    assert item["status"] == "unknown" and failures


def test_proposal_references_must_be_unique_and_canonical(monkeypatch):
    for change in (
        lambda h: h + h,
        lambda h: h.replace("stylesheet", "preload"),
        lambda h: h.replace(" src=", ' src="/other" src='),
        lambda h: h.replace("defer", "nomodule"),
        lambda h: h.replace("defer", 'defer type="text/plain"'),
        lambda h: h.replace("defer", "defer async"),
        lambda h: h.replace("<link ", '<link media="print" '),
        lambda h: h.replace("<link ", '<link disabled '),
        lambda h: h.replace("/assets/", "https://example.org/assets/"),
        lambda h: h.replace("?v=", "?extra=1&amp;v="),
        lambda h: '<base href="https://example.org/">' + h,
        lambda h: "<template>" + h + "</template>",
        lambda h: h.split("<script")[0],
    ):
        item, failures = _exercise_assets(monkeypatch, transform=change)
        assert item["status"] != "match" and failures
    _, digests, _ = _asset_inputs()
    item, failures = _exercise_assets(
        monkeypatch, transform=lambda h: h.replace(digests["js"], "0" * 64)
    )
    assert item["status"] == "drift" and failures


def test_proposal_asset_observation_priorities():
    expected = {"js": "1" * 64, "css": "2" * 64}
    other = {"js": "2" * 64, "css": "1" * 64}
    a, b = "a" * 40, "b" * 40
    for start, end, refs, bodies, status in (
        (a, a, expected, expected, "match"),
        (a, b, expected, expected, "changed"),
        (b, b, expected, expected, "drift"),
        (None, a, expected, expected, "unknown"),
        (a, None, expected, expected, "unknown"),
        (a, a, expected, other, "drift"),
        (a, a, other, expected, "drift"),
        (a, a, expected, {}, "unknown"),
        (a, a, {}, expected, "unknown"),
        (b, b, {}, expected, "unknown"),
    ):
        assert MODULE.asset_status(a, start, end, expected, refs, bodies) == status


def test_proposal_fetch_rejects_wrong_status_type_size_and_redirects(monkeypatch):
    import io
    from email.message import Message
    import pytest

    class Response(io.BytesIO):
        def __init__(self, status, mime, body):
            super().__init__(body)
            self.status = status
            self.headers = Message()
            self.headers["Content-Type"] = mime

    class Opener:
        def open(self, req, timeout):
            assert req.get_header("Accept-encoding") == "identity"
            assert timeout == 12
            return Response(*case)

    def opener(*handlers):
        assert any(isinstance(h, MODULE._NoRedirect) for h in handlers)
        return Opener()

    monkeypatch.setattr(MODULE.urllib.request, "build_opener", opener)
    url = MODULE.TARGETS["a11oy-domain"] + "assets/szl-governed-proposal.css"
    case = (200, "text/css; charset=utf-8", b"1234")
    assert MODULE._read_console_bytes(url, ("text/css",), 4) == b"1234"
    for case in (
        (206, "text/css", b"1234"),
        (200, "text/html", b"oops"),
        (200, "text/css", b""),
        (200, "text/css", b"12345"),
    ):
        with pytest.raises(ValueError):
            MODULE._read_console_bytes(url, ("text/css",), 4)
    with pytest.raises(ValueError):
        MODULE._NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.org/")


def test_both_build_reads_reject_ambiguous_or_non_object_json(monkeypatch):
    import pytest

    for side in ("space", "domain"):
        url = MODULE.IDENTITY_URLS[f"a11oy_{side}_build"]
        for raw in (b'{"build":{"revision":"a","revision":"b"}}', b'[]'):
            monkeypatch.setattr(MODULE, "_read_console_bytes", lambda *args: raw)
            for read in (MODULE._read_json, MODULE._read_console_build):
                with pytest.raises(ValueError):
                    read(url)
    assert MODULE._observed_revision(_build_payload("A" * 40)) is None


def test_missing_protected_files_block_both_origins(monkeypatch, tmp_path):
    _, _, html = _asset_inputs()
    monkeypatch.setattr(MODULE, "_ASSET_DIR", tmp_path)
    build = _build_payload("a" * 40)
    identity = {f"a11oy_{side}_build": build for side in ("domain", "space")}

    def read(url, *args):
        if url.endswith("/api/build-info"):
            return json.dumps(build).encode()
        assert url.endswith("/console?view=ask")
        return html.encode()

    monkeypatch.setattr(MODULE, "_read_console_bytes", read)
    evidence, failures = MODULE.check_proposal_assets(identity, "a" * 40)
    assert len(failures) == 2
    assert all(item["status"] == "unknown" for item in evidence.values())
    assert MODULE.build_summary([], failures)["status"] == "BLOCKED"


def test_proposal_references_inside_inactive_text_do_not_admit_assets(monkeypatch):
    for tag in ("textarea", "title", "xmp", "iframe", "noembed", "noframes", "plaintext"):
        item, failures = _exercise_assets(
            monkeypatch,
            transform=lambda html, tag=tag: f"<{tag}>" + html + f"</{tag}>",
        )
        assert item["status"] != "match" and failures, tag


def test_active_proposal_references_after_closed_text_still_match(monkeypatch):
    for tag in ("textarea", "title", "xmp", "iframe", "noembed", "noframes"):
        item, failures = _exercise_assets(
            monkeypatch,
            transform=lambda html, tag=tag: f"<{tag}>" + html + f"</{tag}>" + html,
        )
        assert item["status"] == "match" and not failures, tag


def test_self_closing_nonvoid_containers_keep_proposal_assets_inactive(monkeypatch):
    for tag in ("textarea", "title", "xmp", "iframe", "noembed", "noframes", "style", "template", "noscript"):
        item, failures = _exercise_assets(
            monkeypatch,
            transform=lambda html, tag=tag: f"<{tag}/>" + html,
        )
        assert item["status"] != "match" and failures, tag


def test_plaintext_inside_an_inert_container_cannot_reactivate_assets(monkeypatch):
    for tag in ("template", "noscript"):
        item, failures = _exercise_assets(
            monkeypatch,
            transform=lambda html, tag=tag: f"<{tag}><plaintext></{tag}>" + html,
        )
        assert item["status"] != "match" and failures, tag
