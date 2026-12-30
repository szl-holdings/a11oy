# SPDX-License-Identifier: Apache-2.0
"""Check a private operator configuration without starting a worker or sending a chat."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import stat
import sys
import time

import szl_energy_operator as operator
from szl_meter_access import MeterAuthConfigurationError


def _valid_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _compare_digest(expected, measured):
    if not _valid_digest(expected):
        return "INVALID_EXPECTED"
    if not _valid_digest(measured):
        return "INVALID_MEASURED"
    return "MATCH" if hmac.compare_digest(expected, measured) else "MISMATCH"


def _hash_bytes(stream, size):
    """Read at most the initial size, with bounded memory even for a growing file."""
    digest = hashlib.sha256()
    while size:
        block = stream.read(min(size, 1024 * 1024))
        if not block:
            return None
        digest.update(block)
        size -= len(block)
    return digest.hexdigest()


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_file(path, expected, *, gguf=False):
    """Compare local bytes only. A match cannot show which weights a process has loaded."""
    if not _valid_digest(expected):
        return "DIGEST_INVALID"
    try:
        initial = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(initial.st_mode) or initial.st_size <= 0:
            return "FILE_UNAVAILABLE"
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        with open(path, "rb", opener=lambda name, _: os.open(name, flags)) as stream:
            current = os.fstat(stream.fileno())
            if not stat.S_ISREG(current.st_mode) or _identity(initial) != _identity(current):
                return "FILE_CHANGED"
            if gguf:
                if stream.read(4) != b"GGUF":
                    return "INVALID_GGUF_HEADER"
                stream.seek(0)
            measured = _hash_bytes(stream, current.st_size)
            if (measured is None or _identity(os.fstat(stream.fileno())) != _identity(initial)
                    or _identity(os.stat(path, follow_symlinks=False)) != _identity(initial)):
                return "FILE_CHANGED"
    except (OSError, ValueError, TypeError):
        return "FILE_UNAVAILABLE"
    if _compare_digest(expected, measured) != "MATCH":
        return "FILE_DIGEST_MISMATCH"
    return "FILE_DIGEST_MATCH_ONLY"


def _props_match(doc, model, path):
    """Compare strings only. Never open a path supplied by the listener."""
    return (isinstance(doc, dict) and "error" not in doc
            and doc.get("model_alias") == model and doc.get("model_path") == path
            and all(doc.get(key, []) in ([], [model]) for key in ("aliases", "model_aliases")))


def _check_listener_file(path, env, changed):
    """Observe the model host on both sides of a single-file digest check."""
    from szl_backend_hardening import blackwell_inventory_matches, valid_blackwell_forward

    model = env["A11OY_BLACKWELL_MODEL_ID"]
    digest = env["A11OY_BLACKWELL_MODEL_SHA256"]
    port = env["A11OY_BLACKWELL_FORWARD_PORT"]
    meter = env["A11OY_BLACKWELL_METER_FORWARD_PORT"]
    if not _valid_digest(digest):
        return "DIGEST_INVALID"
    if not valid_blackwell_forward(port):
        return "MODEL_PORT_INVALID"
    if meter and not valid_blackwell_forward(meter):
        return "METER_PORT_INVALID"
    if meter == port:
        return "PORTS_NOT_DISTINCT"
    try:
        path = os.fspath(path)
        if (not isinstance(path, str) or not os.path.isabs(path) or not path.endswith(".gguf")
                or os.path.realpath(path, strict=True) != path
                or re.search(r"-[0-9]+-of-[0-9]+\.gguf\Z", path)):
            return "FILE_UNAVAILABLE"
        initial = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(initial.st_mode) or initial.st_size < 4:
            return "FILE_UNAVAILABLE"
    except (TypeError, OSError, ValueError):
        return "FILE_UNAVAILABLE"

    def observe():
        try:
            if changed():
                return "CONFIGURATION_CHANGED"
            inventory = operator._forward_json(int(port), "/v1/models")
            if not blackwell_inventory_matches(inventory, model):
                return "INVENTORY_MISMATCH"
            if changed():
                return "CONFIGURATION_CHANGED"
            props = operator._forward_json(int(port), "/props")
            if not _props_match(props, model, path):
                return "PROPERTIES_MISMATCH"
        except Exception:
            return "LISTENER_UNAVAILABLE"
        return "CONFIGURATION_CHANGED" if changed() else None

    failure = observe()
    if failure:
        return failure
    code = _check_file(path, digest, gguf=True)
    if code != "FILE_DIGEST_MATCH_ONLY":
        return code
    failure = observe()
    if failure:
        return failure
    if operator._blackwell_route_check(model) != "ROUTE_MATCH_ONLY":
        return "ROUTE_CHANGED"
    try:
        if (os.path.realpath(path, strict=True) != path
                or _identity(initial) != _identity(os.stat(path, follow_symlinks=False))):
            return "FILE_CHANGED"
    except OSError:
        return "FILE_CHANGED"
    return "LISTENER_FILE_MATCH_ONLY"


def check(*, probe=False, configuration=False, model_file=None, listener_file=None):
    if sum((bool(probe), bool(configuration), model_file is not None, listener_file is not None)) > 1:
        raise ValueError("choose one check mode")
    mode = "configuration" if configuration else "probe" if probe else "route_only"
    if listener_file is not None:
        mode = "listener_file"
    elif model_file is not None:
        mode = "model_file"
    result = {
        "schema": "szl.blackwell-operator-check/v1",
        "mode": mode,
        "route": "NOT_CHECKED", "policy": "NOT_CHECKED", "meter_and_inventory": "NOT_CHECKED",
        "artifact_verified": False, "execution_authority": False, "production_ready": False,
        "inference_requested": False, "receipt_emitted": False, "billable": False,
    }

    snapshot = _enrollment_inputs() if probe else None
    env = snapshot[0] if probe else None
    if configuration or model_file is not None or listener_file is not None:
        env = operator._blackwell_config()

    def changed():
        if probe:
            return _enrollment_inputs() != snapshot
        return env is not None and operator._blackwell_config() != env

    def finish(code):
        if code == "CONFIGURATION_CHANGED" or changed():
            result.update(model_id_status="NOT_CHECKED", route="NOT_CHECKED",
                          policy="NOT_CHECKED", meter_and_inventory="NOT_CHECKED")
            if configuration:
                result.update(configuration_errors=["CONFIGURATION_CHANGED"], route_result="NOT_CHECKED")
            code = "CONFIGURATION_CHANGED"
        return {**result, "result": code}

    model = env["A11OY_BLACKWELL_MODEL_ID"] if env is not None else os.getenv("A11OY_BLACKWELL_MODEL_ID", "")
    # Keep the v1 result codes while making the empty value distinguishable
    # from invalid syntax. Never include the supplied identifier in JSON.
    if not model:
        result["model_id_status"] = "MISSING"
    elif operator._valid_blackwell_model(model):
        result["model_id_status"] = "VALID_FORMAT"
    else:
        result["model_id_status"] = "INVALID"
    code = operator._blackwell_route_check(model)
    if changed():
        return finish("CONFIGURATION_CHANGED")
    if configuration:
        result["configuration_errors"] = list(operator._blackwell_config_errors(env))
        result["route_result"] = code
    elif os.getenv("A11OY_BLACKWELL_MODEL_ID", "") != model:
        result["model_id_status"] = "NOT_CHECKED"
        return finish("PRIVATE_ROUTE_UNAVAILABLE")

    if code == "ROUTE_MATCH_ONLY":
        result["route"] = "MATCH"
    elif code == "ROUTE_MODEL_MISMATCH":
        result["route"] = "MISMATCH"
    if configuration and result["configuration_errors"]:
        return finish("CONFIGURATION_INVALID")
    if code != "ROUTE_MATCH_ONLY":
        return finish(code)
    if listener_file is not None:
        code = _check_listener_file(listener_file, env, changed)
        if code == "ROUTE_CHANGED":
            result["route"] = "NOT_CHECKED"
        return finish(code)
    if model_file is not None:
        return finish(_check_file(model_file, env["A11OY_BLACKWELL_MODEL_SHA256"]))
    if not probe:
        return finish("CONFIGURATION_ONLY" if configuration else "ROUTE_MATCH_ONLY")

    # Use the production checks for the configured node, full governance and both GETs.
    node = operator._Blackwell.configured()
    if node is None or node.model != model:
        return finish("CONFIGURATION_INVALID")
    if changed():
        return finish("CONFIGURATION_CHANGED")
    if node.approved() is not True:
        result["policy"] = "DENIED"
        return finish("GOVERNANCE_DENIED")
    if changed():
        return finish("CONFIGURATION_CHANGED")
    result["policy"] = "PASSED"
    if not _meter_binding(node.meter_port):
        return finish("METER_AUTH_CONFIGURATION_INVALID")
    if changed():
        return finish("CONFIGURATION_CHANGED")
    try:
        node.check_inventory()
        if changed():
            return finish("CONFIGURATION_CHANGED")
        node.sample()
    except MeterAuthConfigurationError:
        return finish("METER_AUTH_CONFIGURATION_INVALID")
    except Exception:
        return finish("INVENTORY_OR_METER_UNAVAILABLE")
    if changed():
        return finish("CONFIGURATION_CHANGED")
    if operator._blackwell_route_check(model) != "ROUTE_MATCH_ONLY":
        result["route"] = "NOT_CHECKED"
        return finish("ROUTE_CHANGED")
    result["meter_and_inventory"] = "OBSERVED"
    return finish("PROBE_ONLY")


def dedicated_root_configured(roots, node_id) -> bool:
    """Check only for a root bound solely to node_id, excluding legacy and shared roots."""
    if roots is None:
        return False
    dedicated = frozenset((node_id,))
    return any(binding == dedicated for _, binding in roots.values())


def _enrollment_inputs():
    """Compare inputs within this process. Never attach their contents to a report."""
    return (operator._blackwell_config(), tuple(os.getenv(name) for name in (
        operator.GOVERN_COMPUTE_ENV, "SZL_METER_HMAC_TARGETS",
        "A11OY_POOL_RECEIPT_TRUST_ROOTS", "A11OY_POOL_RECEIPT_PUBLIC_KEY_PEM",
        "A11OY_POOL_RECEIPT_PUBLIC_KEY_SHA256",
    )))


def _check_meter_progress(node, snapshot):
    """Wait for a later poll of the same GPU and epoch, with a bounded retry window."""
    deadline = time.monotonic() + 6.0
    first = node.sample()["gpu_readings"][0]
    if time.monotonic() >= deadline:
        return "NO_COUNTER_PROGRESS"
    while (remaining := deadline - time.monotonic()) > 0:
        time.sleep(min(0.25, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if _enrollment_inputs() != snapshot:
            return "CONFIGURATION_CHANGED"
        second = node.sample(timeout=min(4.0, remaining))["gpu_readings"][0]
        if time.monotonic() >= deadline:
            break
        # sample() already validates the configured UUID and the NVML method.
        if first[:2] != second[:2] or second[2] < first[2] or second[3] < first[3]:
            return "COUNTER_DISCONTINUITY"
        if second[2] == first[2]:
            if second[3] != first[3]:
                return "COUNTER_DISCONTINUITY"
            continue
        if second[3] > first[3]:
            return "ADVANCING"
        first = second
    return "NO_COUNTER_PROGRESS"


def _meter_binding(port):
    """Exercise the actual loopback signer locally. Never send or return its headers."""
    from szl_meter_access import meter_request_headers

    try:
        headers = meter_request_headers(f"http://127.0.0.1:{port}/")
        return _valid_digest(headers.get("X-SZL-Meter-Signature"))
    except Exception:
        # Parse errors and an unavailable signer must both block outbound requests.
        return False


def _preflight_result(configuration, dedicated, enabled, bound):
    if configuration != "CONFIGURATION_ONLY":
        return configuration
    if dedicated is not True:
        return "DEDICATED_ROOT_UNAVAILABLE"
    if enabled is not True:
        return "GOVERNANCE_DENIED"
    if bound is not True:
        return "METER_AUTH_CONFIGURATION_INVALID"
    return "PREFLIGHT_ONLY"


def check_enrollment(*, preflight=False):
    """Check local prerequisites and optionally perform the operator-only GETs."""
    snapshot = _enrollment_inputs()
    result = check(configuration=True)
    result.update(mode="preflight" if preflight else "enrollment_probe",
                  trust="NOT_CHECKED", meter="NOT_CHECKED", inventory="NOT_CHECKED",
                  governance_setting="NOT_CHECKED", meter_auth="NOT_CHECKED")

    def finish(code):
        if (code == "CONFIGURATION_CHANGED" or _enrollment_inputs() != snapshot
                or result["result"] == "CONFIGURATION_CHANGED"):
            return {**result, "result": "CONFIGURATION_CHANGED",
                    "configuration_errors": ["CONFIGURATION_CHANGED"], "model_id_status": "NOT_CHECKED",
                    "route_result": "NOT_CHECKED", "route": "NOT_CHECKED", "trust": "NOT_CHECKED",
                    "policy": "NOT_CHECKED", "meter": "NOT_CHECKED", "inventory": "NOT_CHECKED",
                    "governance_setting": "NOT_CHECKED", "meter_auth": "NOT_CHECKED",
                    "meter_and_inventory": "NOT_CHECKED"}
        return {**result, "result": code}

    try:
        from szl_compute_pool_contract import _pool_trust_roots

        roots = _pool_trust_roots()
    except Exception:  # A rejected public key or unavailable verifier cannot confer trust.
        roots = None
    dedicated = dedicated_root_configured(roots, operator._BLACKWELL)
    result["trust"] = "DEDICATED_ROOT" if dedicated else "DEDICATED_ROOT_UNAVAILABLE"
    enabled = operator._govern_enabled()
    result["governance_setting"] = "ENABLED" if enabled else "DISABLED"
    if result["result"] == "CONFIGURATION_CHANGED" or _enrollment_inputs() != snapshot:
        return finish("CONFIGURATION_CHANGED")

    # Explicit offline checks report independent blockers in one pass. The live
    # probe only exercises the local signer after prerequisites are satisfied.
    bound = False
    port_errors = {"METER_PORT_INVALID", "PORTS_NOT_DISTINCT"}
    check_local = preflight and not port_errors.intersection(result["configuration_errors"])
    if check_local or (result["result"] == "CONFIGURATION_ONLY" and dedicated and enabled):
        bound = _meter_binding(snapshot[0]["A11OY_BLACKWELL_METER_FORWARD_PORT"])
        result["meter_auth"] = "CONFIGURED_LOCALLY" if bound else "INVALID"
    status = _preflight_result(result["result"], dedicated, enabled, bound)
    if preflight or status != "PREFLIGHT_ONLY":
        return finish(status)
    node = operator._Blackwell.configured()
    if node is None or _enrollment_inputs() != snapshot:
        return finish("CONFIGURATION_CHANGED")
    if node.approved() is not True:
        result["policy"] = "DENIED"
        return finish("GOVERNANCE_DENIED")
    result["policy"] = "PASSED"
    if _enrollment_inputs() != snapshot:
        return finish("CONFIGURATION_CHANGED")
    failure = "INITIAL_INVENTORY_UNAVAILABLE"
    try:
        node.check_inventory()
        result["inventory"] = "INITIAL_MATCH"
        if _enrollment_inputs() != snapshot:
            return finish("CONFIGURATION_CHANGED")
        failure = "METER_UNAVAILABLE"
        result["meter"] = _check_meter_progress(node, snapshot)
        if result["meter"] != "ADVANCING":
            return finish(result["meter"])
        if _enrollment_inputs() != snapshot:
            return finish("CONFIGURATION_CHANGED")
        failure = "FINAL_INVENTORY_UNAVAILABLE"
        node.check_inventory()
    except MeterAuthConfigurationError:
        return finish("METER_AUTH_CONFIGURATION_INVALID")
    except Exception:
        return finish(failure)
    if operator._blackwell_route_check(node.model) != "ROUTE_MATCH_ONLY":
        result.update(route="NOT_CHECKED", route_result="ROUTE_CHANGED")
        return finish("ROUTE_CHANGED")
    result["inventory"] = "MATCHED_TWICE"
    result["meter_and_inventory"] = "OBSERVED"
    return finish("ENROLLMENT_PROBE_ONLY")


def check_inventory(stream):
    """Compare captured model names offline. Never configure a node from observed input."""
    from szl_backend_hardening import blackwell_inventory_matches, parse_pool_json

    result = {
        "schema": "szl.blackwell-inventory-check/v1", "mode": "inventory_stdin",
        "pin": "NOT_CHECKED", "observed_route": "NOT_CHECKED",
        "artifact_verified": False, "execution_authority": False, "production_ready": False,
        "inference_requested": False, "receipt_emitted": False, "billable": False,
    }
    env = operator._blackwell_config()

    def finish(code, pin="NOT_CHECKED", route="NOT_CHECKED"):
        if operator._blackwell_config() != env:
            return {**result, "result": "CONFIGURATION_CHANGED"}
        return {**result, "result": code, "pin": pin, "observed_route": route}

    try:
        raw = stream.read(65537)
        if not raw or len(raw) > 65536:
            return finish("INVENTORY_INVALID")
        doc = parse_pool_json(raw)
    except (OSError, ValueError, RecursionError):
        return finish("INVENTORY_INVALID")

    rows = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return finish("INVENTORY_INVALID")
    observed = rows[0].get("id")
    if (not operator._valid_blackwell_model(observed)
            or not blackwell_inventory_matches(doc, observed)):
        return finish("INVENTORY_INVALID")

    configured = env["A11OY_BLACKWELL_MODEL_ID"]
    if not configured:
        pin = "MISSING"
    elif not operator._valid_blackwell_model(configured):
        pin = "INVALID"
    else:
        pin = "MATCH" if configured == observed else "MISMATCH"
    route = operator._blackwell_route_check(observed)
    if route != "ROUTE_MATCH_ONLY":
        return finish(route, pin, route)
    if pin != "MATCH":
        return finish("MODEL_ID_" + pin, pin, route)
    return finish("INVENTORY_MATCH_ONLY", pin, route)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--inventory-stdin", action="store_true",
                       help="Compare a captured /v1/models response with the local pin and route offline.")
    modes.add_argument("--configuration", action="store_true",
                       help="Check local configuration and route together without contacting either forward.")
    modes.add_argument("--probe", action="store_true",
                       help="Also check policy, loopback inventory and authenticated meter GET.")
    modes.add_argument("--preflight", action="store_true",
                       help="Check enrollment settings, node trust and local meter signing offline.")
    modes.add_argument("--enrollment-probe", action="store_true",
                       help="Check node trust, restricted policy, inventory twice and meter progress.")
    modes.add_argument("--model-file", metavar="PATH",
                       help="Compare one local file with the configured SHA-256 without probing.")
    modes.add_argument("--listener-file", metavar="PATH",
                       help="Compare local GGUF bytes with two observations of the model listener.")
    args = parser.parse_args(argv)
    if args.inventory_stdin:
        result = check_inventory(sys.stdin.buffer)
    elif args.preflight or args.enrollment_probe:
        result = check_enrollment(preflight=args.preflight)
    else:
        result = check(probe=args.probe, configuration=args.configuration,
                       model_file=args.model_file, listener_file=args.listener_file)
    print(json.dumps(result, sort_keys=True))
    passed = {"ROUTE_MATCH_ONLY", "CONFIGURATION_ONLY", "PROBE_ONLY", "ENROLLMENT_PROBE_ONLY",
              "FILE_DIGEST_MATCH_ONLY", "PREFLIGHT_ONLY", "INVENTORY_MATCH_ONLY",
              "LISTENER_FILE_MATCH_ONLY"}
    return 0 if result["result"] in passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
