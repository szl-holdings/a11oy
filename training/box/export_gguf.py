#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) Stephen P. Lutar Jr. (ORCID 0009-0001-0110-4173) - SZL Holdings
"""Retired historical entrypoint; original implementation is preserved in Git.

https://github.com/szl-holdings/a11oy/blob/482f2f08660903fe1f11d5d0783ff986dccd4182/training/box/export_gguf.py
The legacy laptop and quarantined-input lane is no longer admitted.
"""
import sys


def main() -> int:
    print("LEGACY_BOX_RETIRED: historical only; governed non-laptop profile, "
          "patched dependency closure and curriculum qualification required.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
