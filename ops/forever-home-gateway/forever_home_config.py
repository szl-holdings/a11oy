#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Pins, strict non-secret configuration and start-time GGUF rehash (PROPOSAL).

No network, no signing, no credentials. Shared by the gateway and the
read-only host preflight so both apply the same parsing rules.
"""

import hashlib
import json
import os
import posixpath
import stat
from dataclasses import dataclass
from datetime import datetime, timezone

LOOPBACK_HOST = "127.0.0.1"
CONFIG_SCHEMA = "szl.forever-home-gateway-config/v1"
INGRESSES = ("cloudflare_access", "tailscale")
MAX_CONFIG_BYTES = 4096
REHASH_CHUNK_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class ModelPin:
    alias: str
    repo_id: str
    revision: str
    filename: str
    size_bytes: int
    sha256: str

    @property
    def source(self):
        return f"{self.repo_id}@{self.revision}/{self.filename}"


# Sizes and digests equal the Hugging Face paths-info LFS metadata (size, oid)
# at these exact revisions, read on 2026-12-28. That read is HF-reported
# metadata, not a local hash; the gateway rehashes the bytes at every start.
MODEL_PINS = (
    ModelPin(
        alias="khipu:latest",
        repo_id="SZLHOLDINGS/SZL-Khipu-1.5B-GGUF",
        revision="67d60ec577730747055491640cfb91fc4a4b5d25",
        filename="SZL-Khipu-1.5B-Q4_K_M.gguf",
        size_bytes=986047904,
        sha256="13c1a1993063e1dff92f7413ccf48eaca6d48efc8801ae9af35961ae3396623a",
    ),
    ModelPin(
        alias="receiptagent:latest",
        repo_id="SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent-GGUF",
        revision="5f6a439a67c3eac250b90a21238892405f47c94c",
        filename="SZL-Forge-1.5B-ReceiptAgent-Q4_K_M.gguf",
        size_bytes=986048416,
        sha256="5b890429a4059e78fc52831a2cdedb52667f27f9c2d433804050c9ff7b8da252",
    ),
)


class StartupRefusal(ValueError):
    """Fixed refusal codes only; never a path, secret or model byte."""


# unique_pairs and strict_json are copied verbatim from
# ops/vm-model-gateway/gateway.py at 38deeb43; test_forever_home_startup.py
# fails if either copy drifts from that source.
def unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate_json_key")
        out[key] = value
    return out


def strict_json(raw):
    def bad_constant(_value):
        raise ValueError("nonfinite_json_number")
    return json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=bad_constant)


@dataclass(frozen=True)
class UpstreamConfig:
    alias: str
    port: int
    gguf_path: str


@dataclass(frozen=True)
class GatewayConfig:
    listeners: tuple
    upstreams: tuple
    receipts_dir: str

    def upstream(self, alias):
        return next(item for item in self.upstreams if item.alias == alias)


def _port(value):
    if type(value) is not int or not 1024 <= value <= 65535:
        raise StartupRefusal("config_port_invalid")
    return value


def _absolute_path(value, code):
    if (not isinstance(value, str) or not 1 < len(value) <= 4096 or not value.startswith("/")
            or "//" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            or posixpath.normpath(value) != value):
        raise StartupRefusal(code)
    return value


def _exact(value, keys, code="config_fields"):
    if type(value) is not dict or set(value) != set(keys):
        raise StartupRefusal(code)
    return value


def parse_config(raw, pins=MODEL_PINS):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_CONFIG_BYTES:
        raise StartupRefusal("config_size_invalid")
    try:
        data = strict_json(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise StartupRefusal("config_json_invalid") from None
    _exact(data, ("schema", "listeners", "upstreams", "receipts_dir"))
    if data["schema"] != CONFIG_SCHEMA:
        raise StartupRefusal("config_schema_invalid")
    listeners = _exact(data["listeners"], INGRESSES)
    upstreams = _exact(data["upstreams"], tuple(pin.alias for pin in pins))
    listener_items = tuple((name, _port(listeners[name])) for name in INGRESSES)
    upstream_items = []
    for pin in pins:
        entry = _exact(upstreams[pin.alias], ("port", "gguf_path"))
        path = _absolute_path(entry["gguf_path"], "config_gguf_path_invalid")
        if posixpath.basename(path) != pin.filename:
            raise StartupRefusal("config_gguf_filename_mismatch")
        upstream_items.append(UpstreamConfig(pin.alias, _port(entry["port"]), path))
    ports = [port for _name, port in listener_items] + [item.port for item in upstream_items]
    if len(set(ports)) != len(ports):
        raise StartupRefusal("config_port_collision")
    if len({item.gguf_path for item in upstream_items}) != len(upstream_items):
        raise StartupRefusal("config_gguf_path_collision")
    receipts_dir = _absolute_path(data["receipts_dir"], "config_receipts_dir_invalid")
    return GatewayConfig(listener_items, tuple(upstream_items), receipts_dir)


def load_config(path, pins=MODEL_PINS):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise StartupRefusal("config_unavailable") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise StartupRefusal("config_not_regular_file")
        raw = os.read(fd, MAX_CONFIG_BYTES + 1)
    finally:
        os.close(fd)
    return parse_config(raw, pins)


def file_identity(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


@dataclass(frozen=True)
class RehashRecord:
    alias: str
    path: str
    sha256: str
    size_bytes: int
    identity: tuple
    at_utc: str

    def unchanged(self):
        """Cheap stat comparison; it cannot detect a same-inode rewrite with a reset mtime."""
        try:
            current = os.stat(self.path, follow_symlinks=False)
        except OSError:
            return False
        return stat.S_ISREG(current.st_mode) and file_identity(current) == self.identity


def rehash_one(path, pin, chunk=REHASH_CHUNK_BYTES):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise StartupRefusal("gguf_unavailable:" + pin.alias) from None
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise StartupRefusal("gguf_not_regular_file:" + pin.alias)
        if before.st_size != pin.size_bytes:
            raise StartupRefusal("gguf_size_mismatch:" + pin.alias)
        hasher = hashlib.sha256()
        remaining = pin.size_bytes
        while remaining:
            data = os.read(fd, min(chunk, remaining))
            if not data:
                raise StartupRefusal("gguf_size_mismatch:" + pin.alias)
            hasher.update(data)
            remaining -= len(data)
        if os.read(fd, 1):
            raise StartupRefusal("gguf_size_mismatch:" + pin.alias)
        after = os.fstat(fd)
        if file_identity(after) != file_identity(before):
            raise StartupRefusal("gguf_changed_during_rehash:" + pin.alias)
        if hasher.hexdigest() != pin.sha256:
            raise StartupRefusal("gguf_sha256_mismatch:" + pin.alias)
        return RehashRecord(pin.alias, path, pin.sha256, pin.size_bytes, file_identity(before),
                            datetime.now(timezone.utc).isoformat())
    finally:
        os.close(fd)


def rehash_pinned_files(config, pins=MODEL_PINS, chunk=REHASH_CHUNK_BYTES):
    """Refuse startup unless every pinned file matches its size and SHA-256 now."""
    return {pin.alias: rehash_one(config.upstream(pin.alias).gguf_path, pin, chunk) for pin in pins}
