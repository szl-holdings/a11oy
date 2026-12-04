"""The a11oy_hf_assets rag-corpus entry must resolve rag-corpus-v2 at a pinned revision.

This file is shared byte-identically by a11oy and killinchu. Default _ds()
URLs still follow /resolve/main/; only the rag-corpus entry is pinned.

Static contract: no network. Stephen's named yes (2026-12-04 6:06 AM ET).
"""

from __future__ import annotations

from pathlib import Path

import a11oy_hf_assets as hf_assets

V2_DATASET = "rag-corpus-v2"
V2_REVISION = "4d830f3214d5895c61c1eb1bf4793eba3dcbd2e9"
V2_PREFIX = (
    f"https://huggingface.co/datasets/SZLHOLDINGS/{V2_DATASET}/resolve/{V2_REVISION}/"
)


def test_module_constants_name_the_pinned_v2_revision():
    assert hf_assets._RAG_CORPUS_DATASET == V2_DATASET
    assert hf_assets._RAG_CORPUS_REVISION == V2_REVISION


def test_rag_corpus_resolve_urls_are_pinned_to_v2():
    entry = hf_assets.ASSETS["rag-corpus"]
    urls = entry["resolve"]
    assert urls == [
        V2_PREFIX + "indexes/manifest.json",
        V2_PREFIX + "corpus.jsonl",
    ]
    assert "rag-corpus-v1" not in " ".join(urls)
    assert "/resolve/main/" not in " ".join(urls)


def test_other_asset_resolve_urls_still_use_main():
    for key, entry in hf_assets.ASSETS.items():
        if key == "rag-corpus":
            continue
        for url in entry.get("resolve", []):
            assert "/resolve/main/" in url, (key, url)


def test_shared_source_file_is_present():
    # Guard the path the drift check vendors; both repos keep this filename.
    assert (Path(__file__).resolve().parents[1] / "a11oy_hf_assets.py").is_file()
