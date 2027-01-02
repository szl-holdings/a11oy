#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""forever-home gateway host preflight: READ-ONLY, never release authority.

One bounded Linux observation, modeled on ops/vm-model-gateway/host_preflight.py.
It reads the non-secret configuration, the two GGUF files (to rehash them),
file metadata, /proc/net/tcp{,6} and four systemd unit properties. It never
opens a credential file, never starts, stops or enables a unit, never binds a
port and never calls a model. A clean result is STRUCTURAL_ONLY.
"""

import argparse
import hashlib
import ipaddress
import json
import os
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from forever_home_config import MODEL_PINS, StartupRefusal, load_config, rehash_one  # noqa: E402

RESULT_SCHEMA = "szl.forever-home-gateway-host-preflight/v1"
UNIT_NAME = "forever-home-gateway.service"
UNIT_PATH = "/etc/systemd/system/" + UNIT_NAME
REVIEWED_UNIT = HERE / UNIT_NAME
INSTALL_ROOT = "/opt/szl/forever-home-gateway/source"
SOURCE_FILES = (
    "ops/forever-home-gateway/forever_home_gateway.py",
    "ops/forever-home-gateway/forever_home_config.py",
    "szl_dsse.py",
    "szl_content_address.py",
)
CREDENTIAL_SOURCES = (
    ("BEARER", "/etc/szl/forever-home-gateway/credentials/gateway-bearer"),
    ("SIGNER", "/etc/szl/forever-home-gateway/credentials/gateway-signing-key.pem"),
)
SYSTEMD_PROPERTIES = ("LoadState", "ActiveState", "FragmentPath", "DropInPaths")
ALIAS_TOKEN = {"khipu:latest": "KHIPU", "receiptagent:latest": "RECEIPTAGENT"}
INGRESS_TOKEN = {"cloudflare_access": "CLOUDFLARE_ACCESS", "tailscale": "TAILSCALE"}
MAX_PROC_BYTES = 64 * 1024 * 1024


class PreflightUnavailable(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Host:
    """Real host paths by default; tests substitute fixture paths."""
    unit_path: str = UNIT_PATH
    reviewed_unit: Path = REVIEWED_UNIT
    install_root: str = INSTALL_ROOT
    reference_root: Path = REPO
    credential_sources: tuple = CREDENTIAL_SOURCES
    credential_owner_uid: int = 0
    proc_tcp: str = "/proc/net/tcp"
    proc_tcp6: str = "/proc/net/tcp6"
    run: object = field(default=subprocess.run, compare=False)
    pins: tuple = MODEL_PINS


def _metadata(path):
    """lstat only. The file is never opened, so credential bytes are never read."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    return info


def parse_proc_net_tcp(text, ipv6):
    """Return (address, port) for every LISTEN row of /proc/net/tcp or tcp6."""
    rows = []
    width = 32 if ipv6 else 8
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4:
            raise ValueError("proc_net_tcp_row_invalid")
        if fields[3] != "0A":
            continue
        address, sep, port = fields[1].partition(":")
        if not sep or len(address) != width or len(port) != 4:
            raise ValueError("proc_net_tcp_row_invalid")
        # The kernel prints each 32-bit word of the address in host byte order.
        raw = b"".join(int(address[i:i + 8], 16).to_bytes(4, sys.byteorder) for i in range(0, width, 8))
        ip = ipaddress.IPv6Address(raw) if ipv6 else ipaddress.IPv4Address(raw)
        rows.append((ip, int(port, 16)))
    return rows


def _is_loopback(ip):
    mapped = getattr(ip, "ipv4_mapped", None)
    return ip.is_loopback or bool(mapped is not None and mapped.is_loopback)


def _read_proc(path, optional):
    try:
        with open(path, "r", encoding="ascii") as handle:
            text = handle.read(MAX_PROC_BYTES + 1)
    except FileNotFoundError:
        if optional:
            return ""
        raise
    if len(text) > MAX_PROC_BYTES:
        raise ValueError("proc_net_tcp_too_large")
    return text


def listening_sockets(host):
    """Every TCP LISTEN socket in this network namespace, or None when unreadable."""
    try:
        return (parse_proc_net_tcp(_read_proc(host.proc_tcp, False), False)
                + parse_proc_net_tcp(_read_proc(host.proc_tcp6, True), True))
    except (OSError, ValueError, UnicodeError):
        return None


def systemd_readback(host):
    """Read four unit properties; never starts, stops, enables or reloads anything."""
    try:
        proc = host.run(["systemctl", "show", UNIT_NAME, "--no-pager",
                         "--property=" + ",".join(SYSTEMD_PROPERTIES)],
                        capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not isinstance(proc.stdout, bytes) or len(proc.stdout) > 16384:
        return None
    try:
        lines = proc.stdout.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None
    values = {}
    for line in lines:
        name, sep, value = line.partition("=")
        if not sep or name not in SYSTEMD_PROPERTIES or name in values:
            return None
        values[name] = value
    # systemctl show omits empty properties unless asked; absent means empty.
    return {name: values.get(name, "") for name in SYSTEMD_PROPERTIES}


def _sha256_file(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read(16 * 1024 * 1024)).hexdigest()


def _same_bytes(installed, reference):
    """Compare two non-secret files; None when the installed copy is missing."""
    try:
        installed_sha = _sha256_file(installed)
    except FileNotFoundError:
        return None
    return installed_sha == _sha256_file(reference)


def observe(config_path, host=None, rehash=True):
    """Return sorted fixed reason codes. An empty list means STRUCTURAL_ONLY."""
    host = host if host is not None else Host()
    codes = []
    try:
        config = load_config(config_path, host.pins)
    except StartupRefusal:
        config = None
        codes.append("CONFIG_INVALID")
    if config is not None:
        for pin in host.pins:
            token = ALIAS_TOKEN[pin.alias]
            path = config.upstream(pin.alias).gguf_path
            info = _metadata(path)
            if info is None:
                codes.append("MODEL_FILE_MISSING_" + token)
                continue
            if not stat.S_ISREG(info.st_mode):
                codes.append("MODEL_FILE_NOT_REGULAR_" + token)
                continue
            if info.st_size != pin.size_bytes:
                codes.append("MODEL_SIZE_MISMATCH_" + token)
                continue
            if stat.S_IMODE(info.st_mode) & 0o022:
                codes.append("MODEL_FILE_WRITABLE_BY_GROUP_OR_OTHER_" + token)
            if not rehash:
                codes.append("MODEL_SHA256_NOT_CHECKED_" + token)
                continue
            try:
                rehash_one(path, pin)
            except StartupRefusal as exc:
                unreadable = str(exc).startswith("gguf_unavailable")
                codes.append(("MODEL_FILE_UNREADABLE_" if unreadable else "MODEL_SHA256_MISMATCH_") + token)
        receipts = _metadata(config.receipts_dir)
        if receipts is None:
            codes.append("RECEIPTS_DIRECTORY_MISSING")
        elif not stat.S_ISDIR(receipts.st_mode):
            codes.append("RECEIPTS_DIRECTORY_NOT_DIRECTORY")
        elif stat.S_IMODE(receipts.st_mode) & 0o077:
            codes.append("RECEIPTS_DIRECTORY_ACCESSIBLE_BY_GROUP_OR_OTHER")
        sockets = listening_sockets(host)
        if sockets is None:
            codes.append("LISTENER_READBACK_UNAVAILABLE")
        else:
            roles = ([("GATEWAY_" + INGRESS_TOKEN[name], port) for name, port in config.listeners]
                     + [("UPSTREAM_" + ALIAS_TOKEN[item.alias], item.port) for item in config.upstreams])
            for role, port in roles:
                addresses = [ip for ip, bound in sockets if bound == port]
                if not addresses:
                    codes.append(role + "_NOT_LISTENING")
                if any(not _is_loopback(ip) for ip in addresses):
                    codes.append(role + "_EXPOSED_BEYOND_LOOPBACK")
    for token, path in host.credential_sources:
        try:
            info = _metadata(path)
        except OSError:
            codes.append("CREDENTIAL_SOURCE_METADATA_UNAVAILABLE_" + token)
            continue
        if info is None:
            codes.append("CREDENTIAL_SOURCE_MISSING_" + token)
        elif not stat.S_ISREG(info.st_mode):
            codes.append("CREDENTIAL_SOURCE_NOT_REGULAR_" + token)
        else:
            if info.st_uid != host.credential_owner_uid:
                codes.append("CREDENTIAL_SOURCE_NOT_ROOT_OWNED_" + token)
            if stat.S_IMODE(info.st_mode) & 0o077:
                codes.append("CREDENTIAL_SOURCE_ACCESSIBLE_BY_GROUP_OR_OTHER_" + token)
    unit_same = _same_bytes(host.unit_path, host.reviewed_unit)
    if unit_same is None:
        codes.append("UNIT_FILE_MISSING")
    elif not unit_same:
        codes.append("UNIT_FILE_DRIFT")
    if Path(host.reference_root).resolve() == Path(host.install_root).resolve():
        codes.append("SOURCE_REFERENCE_IS_INSTALLED_COPY")
    else:
        for relative in SOURCE_FILES:
            same = _same_bytes(os.path.join(host.install_root, relative), Path(host.reference_root) / relative)
            if same is None:
                codes.append("SOURCE_FILE_MISSING")
            elif not same:
                codes.append("SOURCE_FILE_DRIFT")
    unit = systemd_readback(host)
    if unit is None:
        codes.append("SYSTEMD_READBACK_UNAVAILABLE")
    else:
        if unit["LoadState"] != "loaded":
            codes.append("UNIT_NOT_LOADED")
        if unit["ActiveState"] != "active":
            codes.append("UNIT_NOT_ACTIVE")
        if unit["FragmentPath"] != host.unit_path:
            codes.append("UNIT_FRAGMENT_UNEXPECTED")
        if unit["DropInPaths"]:
            codes.append("UNIT_DROP_IN_PRESENT")
    return sorted(set(codes))


def assess(codes, observed_utc, rehashed):
    """Typed structural status only. It never grants execution or production authority."""
    return {
        "schema": RESULT_SCHEMA,
        "observed_utc": observed_utc,
        "state": "HOLD" if codes else "STRUCTURAL_ONLY",
        "reason_count": len(codes),
        "reason_codes": list(codes),
        "model_files_rehashed": bool(rehashed),
        "served_weights_attested": False,
        "signer_verified": False,
        "fresh_signed_receipt_verified": False,
        "authenticated_inference_verified": False,
        "edge_route_verified": False,
        "production_authorized": False,
        "service_started_by_this_tool": False,
        "credentials_read": False,
        "external_effects_performed": False,
    }


def main(argv=None, host=None):
    parser = argparse.ArgumentParser(
        description="Read-only forever-home gateway host preflight; never opens credentials")
    parser.add_argument("--config", required=True, type=Path, help="non-secret gateway configuration")
    parser.add_argument("--output", type=Path, help="private new file outside the Git checkout")
    parser.add_argument("--skip-rehash", action="store_true", help="metadata only; leaves a HOLD")
    args = parser.parse_args(argv)
    try:
        if not sys.platform.startswith("linux"):
            raise PreflightUnavailable("LINUX_HOST_REQUIRED")
        observed = datetime.now(timezone.utc).isoformat()
        result = assess(observe(args.config, host, rehash=not args.skip_rehash), observed,
                        not args.skip_rehash)
        if args.output is not None:
            output = args.output
            if (output.exists() or output.is_symlink() or not output.parent.is_dir()
                    or output.resolve().is_relative_to(REPO)):
                raise PreflightUnavailable("OUTPUT_PATH_DENIED")
            raw = (json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
            with output.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        print(json.dumps({"state": result["state"], "reason_codes": result["reason_codes"],
                          "production_authorized": False, "service_started_by_this_tool": False},
                         sort_keys=True))
        return 2 if result["state"] == "HOLD" else 0
    except PreflightUnavailable as exc:
        code = exc.code
    except Exception:
        code = "PREFLIGHT_UNAVAILABLE"
    print(json.dumps({"state": "UNAVAILABLE", "code": code, "production_authorized": False,
                      "service_started_by_this_tool": False}, sort_keys=True))
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
