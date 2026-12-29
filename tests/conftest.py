"""Test-collection support for isolated file-module imports.

Only the universal frontend controller test uses importlib's low-level execution
path. Register that exact module name before execution so dataclass annotation
resolution sees the real module namespace. Normal repository imports are unchanged.
"""
from __future__ import annotations

import importlib.util
import sys

import pytest

_ORIGINAL_MODULE_FROM_SPEC = importlib.util.module_from_spec


def _registered_module_from_spec(spec):
    module = _ORIGINAL_MODULE_FROM_SPEC(spec)
    if getattr(spec, "name", None) == "hf_universal_frontend_control":
        sys.modules[spec.name] = module
    return module


importlib.util.module_from_spec = _registered_module_from_spec


@pytest.fixture(autouse=True)
def _isolated_frontier_fabric_flights():
    """A real sweep can outlive the test that began it; never let it answer the next one.

    Do not request monkeypatch here. An autouse fixture would create it before every
    other fixture and undo it after them, which writes a test's deleted environment
    variables back once patch.dict has already restored the real environment.
    """
    manifest = sys.modules.get("szl_frontier_manifest")
    if manifest is None:
        yield
        return
    flights = manifest._FABRIC_FLIGHTS
    manifest._FABRIC_FLIGHTS = {}
    try:
        yield
    finally:
        manifest._FABRIC_FLIGHTS = flights
