"""Organ copies of szl_rag.py must pin rag-corpus-v2 at an immutable revision.

These files (organs/amaru/szl_rag.py and organs/sentra/szl_rag.py) are not the
shared root szl_rag.py; they are a shorter organ-local copy. The pin still has
to be explicit: an unpinned snapshot_download would silently follow dataset main.

Static (AST) contract: no network, no Hub, no model load.
Stephen's named yes (2026-12-04 6:06 AM ET): move the leftover amaru and sentra
pins from rag-corpus-v1 to rag-corpus-v2.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ORGAN_SOURCES = (
    ROOT / "organs" / "amaru" / "szl_rag.py",
    ROOT / "organs" / "sentra" / "szl_rag.py",
)
V2_REPO = "SZLHOLDINGS/rag-corpus-v2"
V2_REVISION = "4d830f3214d5895c61c1eb1bf4793eba3dcbd2e9"


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _module_const(tree: ast.Module, name: str):
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not defined at module level")


@pytest.mark.parametrize("src", ORGAN_SOURCES, ids=lambda p: p.parent.name)
def test_dataset_repo_is_rag_corpus_v2(src: Path):
    assert src.is_file(), src
    assert _module_const(_tree(src), "DATASET_REPO") == V2_REPO


@pytest.mark.parametrize("src", ORGAN_SOURCES, ids=lambda p: p.parent.name)
def test_dataset_revision_is_the_pinned_v2_revision(src: Path):
    rev = _module_const(_tree(src), "DATASET_REVISION")
    assert isinstance(rev, str) and len(rev) == 40 and set(rev) <= set("0123456789abcdef"), rev
    assert rev == V2_REVISION


@pytest.mark.parametrize("src", ORGAN_SOURCES, ids=lambda p: p.parent.name)
def test_every_dataset_snapshot_download_passes_the_pinned_revision(src: Path):
    calls = [
        n
        for n in ast.walk(_tree(src))
        if isinstance(n, ast.Call)
        and getattr(n.func, "id", getattr(n.func, "attr", "")) == "snapshot_download"
        and n.args
        and isinstance(n.args[0], ast.Name)
        and n.args[0].id == "DATASET_REPO"
    ]
    assert calls, "expected a snapshot_download(DATASET_REPO, ...) call"
    for call in calls:
        kw = {k.arg: k.value for k in call.keywords}
        assert "revision" in kw, f"unpinned snapshot_download at line {call.lineno}"
        assert isinstance(kw["revision"], ast.Name) and kw["revision"].id == "DATASET_REVISION"


@pytest.mark.parametrize("src", ORGAN_SOURCES, ids=lambda p: p.parent.name)
def test_status_surface_reports_the_pinned_revision(src: Path):
    assert '"dataset_revision": DATASET_REVISION' in src.read_text(encoding="utf-8")


def test_amaru_and_sentra_organ_copies_stay_byte_identical():
    a, b = (p.read_bytes() for p in ORGAN_SOURCES)
    assert a == b
