# SPDX-License-Identifier: Apache-2.0
"""Contracts for crawler and security discovery files served outside the SPA."""
from pathlib import Path
import struct


ROOT = Path(__file__).resolve().parents[1]


def test_robots_and_sitemap_are_real_machine_readable_files() -> None:
    robots = (ROOT / "console" / "robots.txt").read_text(encoding="utf-8")
    sitemap = (ROOT / "console" / "sitemap.xml").read_text(encoding="utf-8")

    assert "User-agent: *" in robots
    assert "Sitemap: https://a-11-oy.com/sitemap.xml" in robots
    assert sitemap.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' in sitemap
    for path in (
        "/ecosystem", "/anatomy-v5", "/models", "/kernels",
        "/ecosystem/brain", "/ecosystem/anatomy", "/ecosystem/holographic", "/spaces",
    ):
        assert f"<loc>https://a-11-oy.com{path}</loc>" in sitemap
    assert "<!doctype html>" not in robots.lower()
    assert "<!doctype html>" not in sitemap.lower()


def test_llms_txt_is_a_real_text_file_naming_both_origins() -> None:
    llms = (ROOT / "console" / "llms.txt").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert llms.startswith("# A11oy by SZL Holdings\n")
    assert "https://a-11-oy.com/" in llms
    assert "https://a11oy.net/" in llms
    assert "https://a-11-oy.com/.well-known/security.txt" in llms
    assert "security.szlholdings.com" not in llms
    assert "docs.szlholdings.com" not in llms
    assert "<!doctype html>" not in llms.lower()
    assert "COPY console/ static/aup.html ./static/" in dockerfile


def test_security_txt_is_canonical_and_copied_into_runtime_static_tree() -> None:
    security = (ROOT / ".well-known" / "security.txt").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert (
        "Contact: https://github.com/szl-holdings/a11oy/security/advisories/new"
        in security
    )
    assert "Contact: mailto:security@szlholdings.com" in security
    assert (
        "szlholdings.ai" not in security
    ), "szlholdings.ai does not resolve; never advertise a dead disclosure channel"
    assert "Encryption:" not in security, "do not advertise a nonexistent public key"
    assert "Canonical: https://a-11-oy.com/.well-known/security.txt" in security
    assert "Policy: https://github.com/szl-holdings/a11oy/blob/main/SECURITY.md" in security
    # Batched with the x402 price manifest so the runtime layer budget is unchanged.
    assert (
        "COPY .well-known/security.txt .well-known/x402-pricing.json "
        ".well-known/szl-price-card.json ./static/.well-known/"
        in dockerfile
    )


def test_social_preview_is_honest_discoverable_and_exact_size() -> None:
    landing = (ROOT / "a11oy_landing.html").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    svg = (ROOT / "console" / "social-preview-v5-banner.svg").read_text(encoding="utf-8")
    png = (ROOT / "console" / "social-preview-series-a.png").read_bytes()

    assert 'width="1280" height="640" viewBox="0 0 1280 640"' in svg
    assert "Evidence in. Receipts out." in svg
    # The actual PNG is already deployed on both product and HF origins; source
    # metadata must advertise that exact, canonical asset once per protocol.
    preview = "https://a-11-oy.com/social-preview-series-a.png"
    assert landing.count('property="og:image" content="' + preview + '"') == 1
    assert landing.count('name="twitter:image" content="' + preview + '"') == 1
    assert 'property="og:image:type" content="image/png"' in landing
    assert 'property="og:image:alt" content="a11oy — SZL Holdings"' in landing
    assert landing.count('name="twitter:card" content="summary_large_image"') == 1
    assert 'property="og:image:width" content="1774"' in landing
    assert 'property="og:image:height" content="887"' in landing
    assert '<link rel="icon" type="image/svg+xml" href="/social-preview-v5.svg"' in landing
    assert "COPY console/ static/aup.html ./static/" in dockerfile

    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert png[12:16] == b"IHDR"
    assert struct.unpack(">II", png[16:24]) == (1774, 887)
