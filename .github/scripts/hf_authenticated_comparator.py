#!/usr/bin/env python3
"""Run the pinned parity comparator with narrowly scoped HF read authentication."""

from __future__ import annotations

import os
import runpy
import sys
import urllib.parse
import urllib.request

HF_HOST = "huggingface.co"
_ORIGINAL_URLOPEN = urllib.request.urlopen


def _authenticated_urlopen(request, *args, **kwargs):
    token = os.environ.get("HF_TOKEN")
    if token:
        url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname == HF_HOST:
            if isinstance(request, urllib.request.Request):
                request.add_unredirected_header("Authorization", f"Bearer {token}")
            else:
                request = urllib.request.Request(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                )
    return _ORIGINAL_URLOPEN(request, *args, **kwargs)


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("comparator script path is required")
    comparator = sys.argv[1]
    urllib.request.urlopen = _authenticated_urlopen
    sys.argv = [comparator, *sys.argv[2:]]
    runpy.run_path(comparator, run_name="__main__")


if __name__ == "__main__":
    main()
