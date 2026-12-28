"""Regression: the injected skip link is prepended after the shell rail.

buildRail() uses document.body.prepend, so if addSkipLink() runs first the
rail lands in front of the skip link and the skip link is no longer the first
Tab stop. On /pricing that put "Skip to main content" at the 7th desktop stop.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_skip_link_injected_after_rail():
    copies = []
    for rel in ("console/assets/szl-holo-v2.js", "szl-holo-v2.js"):
        source = (ROOT / rel).read_text(encoding="utf-8")
        copies.append(source)
        match = re.search(r"function\s+boot\s*\([^)]*\)\s*\{", source)
        assert match, f"boot() not found in {rel}"
        body = source[match.end():]
        rail_pos = body.index("buildRail(theme);")
        skip_pos = body.index("addSkipLink();")
        assert skip_pos > rail_pos, (
            f"{rel}: addSkipLink() must run after buildRail(theme) so the "
            "skip link is prepended last and becomes the first focusable element"
        )
    assert copies[0] == copies[1], "the two served copies of szl-holo-v2.js must stay identical"
