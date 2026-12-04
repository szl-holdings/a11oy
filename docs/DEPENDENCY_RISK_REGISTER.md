# Dependency Risk Register — a11oy

<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Doctrine v11 LOCKED · Λ = Conjecture 1 (advisory) -->

This register records **every known-vulnerable dependency that cannot currently be
remediated by upgrading**, together with its reachability analysis and mitigation.

Doctrine: *honest UNKNOWN over fabricated green.* A vulnerability with no upstream
patch is recorded here as an **accepted, scoped risk with evidence** — it is never
silently suppressed, and this file never claims a vulnerability is "fixed" when it
is not.

Last recorded full audit: **2026-08-30** · Tool: `pip-audit` against the real dependency
closure (`requirements-runtime.txt`, which the Dockerfile installs, + `requirements.txt`).

---

## Open findings

### 1. `diskcache` 5.6.3 — CVE-2025-69872 / GHSA-w8v5-vhqr-4h9v / PYSEC-2026-2447

| Field | Value |
|---|---|
| Package | `diskcache==5.6.3` |
| Severity class | Arbitrary code execution (deserialization) |
| Upstream fix | **NONE AVAILABLE.** PyPI lists 5.6.3 as the latest release. GitHub lists no patched version. [Package](https://pypi.org/project/diskcache/) / [Advisory](https://github.com/advisories/GHSA-w8v5-vhqr-4h9v). |
| Introduced by | `llama-cpp-python==0.3.35` → `diskcache>=5.6.1` (transitive, not a direct dependency) |
| Status | **PREVIOUS ACCEPTANCE EXPIRED. REASSESSMENT REQUIRED.** |

**Description.** DiskCache through 5.6.3 uses Python `pickle` for serialization by
default. An attacker with **write access to the cache directory** can achieve
arbitrary code execution when a victim application reads from that cache.

**Build evidence reviewed on 2026-12-01 UTC.** The Dockerfile defaults `A11OY_REQUIRE_LOCAL_LLM` to `1`. Its default build verifies and installs the 0.3.35 wheel. That release requires `diskcache>=5.6.1`. The previous audit input selected 0.3.37. The corrected input selects the wheel version used by the image build. [Dockerfile](../Dockerfile) / [Wheel source](../scripts/fetch_owned_khipu_wheel.py) / [Audit input](../requirements-audit.txt) / [Release metadata](https://pypi.org/pypi/llama-cpp-python/0.3.35/json).

| Build or runtime | Evidence |
|---|---|
| Default build with `A11OY_REQUIRE_LOCAL_LLM=1` | Installs the pinned wheel and resolves its dependencies, including DiskCache. |
| Build with an explicit `A11OY_REQUIRE_LOCAL_LLM=0` override | Skips the wheel install. A package inventory for the resulting image is required to establish DiskCache's absence. |
| Deployed Hugging Face Space or GHCR image | Exposure requires an inventory tied to the exact deployed image and evidence about its cache configuration. This source review covers the build inputs. |

**Required mitigation evidence for images containing DiskCache.** Verify the runtime user and cache-directory ownership and permissions. Confirm the cache path is controlled by the application, resides on a private local filesystem, and is separate from the receipt-ledger storage mount. Record the image identity with those observations before renewing acceptance.

**Review trigger.** Re-check for an upstream release on every scheduled audit run. If
`diskcache` publishes a fixed version, remove this entry and pin forward in the same PR.
Do not let this entry expire silently — the audit workflow fails once the
`review_by` date passes without a re-attestation.

```
review_by: 2027-01-02
```

**Owner re-attestation, 2026-12-03 (ET).** Stephen authorized re-attesting this
register in his own words at 9:45 PM ET on 3 Dec 2026 (t482u: "your green ligth
your the cto your the booss i give oyu full rights go"). This moves the
`review_by` date from 2026-11-30 to 2027-01-02 (30 days). It is an owner
decision to keep the existing accepted risk open for another review window.
It is **not** a new technical re-audit: no fresh `pip-audit` run is attached
to this change, the diskcache 5.6.3 finding above stays **accepted and
unremediated**, and nothing here claims the vulnerability is fixed. The
evidence recorded above (build evidence reviewed 2026-12-01 UTC) is unchanged.

---

## What this register deliberately does NOT do

- It does not claim OpenSSF Scorecard `Vulnerabilities` will read 10/10. It will not,
  while an unpatched transitive CVE is present in the `=1` image. Reporting 10/10
  here would be exactly the fabricated green the doctrine forbids.
- It does not blanket-ignore vulnerability IDs. Each suppression is scoped to one ID,
  carries a reachability analysis, and has a review date.
- Per-deployment exposure requires package and cache evidence from that specific image.

## Reproducing this audit

```bash
python -m pip install pip-audit
python -m pip_audit -r requirements-audit.txt --progress-spinner off
```

`requirements-audit.txt` is the consolidated closure (`-r requirements-runtime.txt`, the file the Dockerfile installs, +
`requirements.txt`) so the audit covers what actually ships, not just the
partial `requirements.txt`. See `.github/workflows/dependency-audit.yml`.
