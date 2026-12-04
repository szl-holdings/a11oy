# SPDX-License-Identifier: Apache-2.0
"""Series-A storage path contract (ADR-0001, ADR-0020).

Two distinct paths exist and must not be conflated:

* Live v2 Series-A SQLite: ``A11OY_STATE_ROOT`` (default ``/tmp/a11oy-state``)
  + ``series-a/control-plane-v2.sqlite3``. Local disk; durability is the state
  store's snapshots and lease. It must never be moved onto the ``/data`` FUSE
  mount (ADR-0001, 2026-10-04 incident).
* Legacy Series-A file on the ``/data`` bucket: the one-time, read-only
  bootstrap source, ``/data/a11oy/series-a/control-plane-v2.sqlite3``.

This offline test reads source files only. It does not activate the state
store, open a database, or touch a Space. It freezes both contracts so the
legacy strings in the configure script, the v2-off fallback, the boot-preflight
fixture and the README cannot drift apart again, and so no legacy string is
mistaken for (or rewritten as) the live v2 path.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LIVE_V2_ROOT_DEFAULT = "/tmp/a11oy-state"
LIVE_V2_SERIES_A = "/tmp/a11oy-state/series-a/control-plane-v2.sqlite3"
LEGACY_SERIES_A = "/data/a11oy/series-a/control-plane-v2.sqlite3"

# Historical drift strings that must stay gone from the legacy contract.
STALE_LEGACY_STRINGS = (
    "/data/series-a/control-plane.sqlite3",
    "/data/a11oy/series-a/control-plane.sqlite3",
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_legacy_series_a_path_is_a_single_string() -> None:
    configure = _read("scripts/configure_hf_series_a_runtime.py")
    series = _read("routers/series_a_control_plane.py")
    preflight = _read("test_boot_preflight.py")
    readme = _read("README.md")

    assert f'"A11OY_SERIES_A_DB": "{LEGACY_SERIES_A}"' in configure
    assert f'or "{LEGACY_SERIES_A}"' in series
    assert f'"A11OY_SERIES_A_DB": "{LEGACY_SERIES_A}"' in preflight
    assert f"A11OY_SERIES_A_DB={LEGACY_SERIES_A}" in readme

    for rel, text in (
        ("routers/series_a_control_plane.py", series),
        ("test_boot_preflight.py", preflight),
        ("README.md", readme),
        ("scripts/configure_hf_series_a_runtime.py", configure),
    ):
        for stale in STALE_LEGACY_STRINGS:
            assert stale not in text, f"{rel} still names stale legacy path {stale}"


def test_legacy_path_matches_state_store_legacy_bootstrap_source() -> None:
    store = _read("a11oy_state_store.py")
    assert 'DEFAULT_LEGACY_ROOT = "/data"' in store
    assert (
        'StoreSpec("series_a", "sqlite", "series-a/control-plane-v2.sqlite3",\n'
        '              "A11OY_SERIES_A_DB", None, "a11oy/series-a/control-plane-v2.sqlite3")'
    ) in store


def test_live_v2_default_is_local_disk_not_the_fuse_mount() -> None:
    store = _read("a11oy_state_store.py")
    assert f'DEFAULT_ROOT = "{LIVE_V2_ROOT_DEFAULT}"' in store
    assert LIVE_V2_SERIES_A == f"{LIVE_V2_ROOT_DEFAULT}/series-a/control-plane-v2.sqlite3"
    assert not LIVE_V2_SERIES_A.startswith("/data/")
    assert LEGACY_SERIES_A.startswith("/data/a11oy/")
    assert LIVE_V2_SERIES_A != LEGACY_SERIES_A

    # The v2 live path is resolved from the state store, never from the legacy
    # A11OY_SERIES_A_DB fallback.
    series = _read("routers/series_a_control_plane.py")
    assert 'state_path = self._state_store.local_path("series_a")' in series
