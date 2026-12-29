# SPDX-License-Identifier: Apache-2.0
"""Check a private operator configuration without starting a worker or sending a chat."""
from __future__ import annotations

import argparse
import json
import os
import time

import szl_energy_operator as operator
from szl_meter_access import MeterAuthConfigurationError


def check(*, probe=False, configuration=False):
    if probe and configuration:
        raise ValueError("configuration check cannot probe")
    result = {
        "schema": "szl.blackwell-operator-check/v1",
        "mode": "configuration" if configuration else "probe" if probe else "route_only",
        "route": "NOT_CHECKED", "policy": "NOT_CHECKED", "meter_and_inventory": "NOT_CHECKED",
        "artifact_verified": False, "execution_authority": False, "production_ready": False,
        "inference_requested": False, "receipt_emitted": False, "billable": False,
    }

    def finish(code):
        return {**result, "result": code}

    env = operator._blackwell_config() if configuration else None
    model = env["A11OY_BLACKWELL_MODEL_ID"] if env is not None else os.getenv("A11OY_BLACKWELL_MODEL_ID", "")
    code = operator._blackwell_route_check(model)
    if env is not None:
        if operator._blackwell_config() != env:
            result.update(configuration_errors=["CONFIGURATION_CHANGED"], route_result="NOT_CHECKED")
            return finish("CONFIGURATION_CHANGED")
        result["configuration_errors"] = list(operator._blackwell_config_errors(env))
        result["route_result"] = code
    elif os.getenv("A11OY_BLACKWELL_MODEL_ID", "") != model:
        return finish("PRIVATE_ROUTE_UNAVAILABLE")

    if code == "ROUTE_MATCH_ONLY":
        result["route"] = "MATCH"
    elif code == "ROUTE_MODEL_MISMATCH":
        result["route"] = "MISMATCH"
    if configuration and result["configuration_errors"]:
        return finish("CONFIGURATION_INVALID")
    if code != "ROUTE_MATCH_ONLY":
        return finish(code)
    if not probe:
        return finish("CONFIGURATION_ONLY" if configuration else "ROUTE_MATCH_ONLY")

    # Use the production checks for the configured node, full governance and both GETs.
    node = operator._Blackwell.configured()
    if node is None or node.model != model:
        return finish("CONFIGURATION_INVALID")
    if node.approved() is not True:
        result["policy"] = "DENIED"
        return finish("GOVERNANCE_DENIED")
    result["policy"] = "PASSED"
    try:
        node.probe()
    except MeterAuthConfigurationError:
        return finish("METER_AUTH_CONFIGURATION_INVALID")
    except Exception:
        return finish("INVENTORY_OR_METER_UNAVAILABLE")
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


def check_enrollment():
    """Operator-only GETs. Never launch a job or grant execution authority."""
    snapshot = _enrollment_inputs()
    result = check(configuration=True)
    result.update(mode="enrollment_probe", trust="NOT_CHECKED", meter="NOT_CHECKED",
                  inventory="NOT_CHECKED")

    def finish(code):
        if (code == "CONFIGURATION_CHANGED" or _enrollment_inputs() != snapshot
                or result["result"] == "CONFIGURATION_CHANGED"):
            return {**result, "result": "CONFIGURATION_CHANGED",
                    "configuration_errors": ["CONFIGURATION_CHANGED"],
                    "route_result": "NOT_CHECKED", "route": "NOT_CHECKED", "trust": "NOT_CHECKED",
                    "policy": "NOT_CHECKED", "meter": "NOT_CHECKED", "inventory": "NOT_CHECKED",
                    "meter_and_inventory": "NOT_CHECKED"}
        return {**result, "result": code}

    try:
        from szl_compute_pool_contract import _pool_trust_roots

        roots = _pool_trust_roots()
    except Exception:  # A rejected public key or unavailable verifier cannot confer trust.
        roots = None
    dedicated = dedicated_root_configured(roots, operator._BLACKWELL)
    result["trust"] = "DEDICATED_ROOT" if dedicated else "DEDICATED_ROOT_UNAVAILABLE"
    if result["result"] != "CONFIGURATION_ONLY":
        return finish(result["result"])
    if not dedicated:
        return finish("DEDICATED_ROOT_UNAVAILABLE")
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
        return finish("ROUTE_CHANGED")
    result["inventory"] = "MATCHED_TWICE"
    result["meter_and_inventory"] = "OBSERVED"
    return finish("ENROLLMENT_PROBE_ONLY")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--configuration", action="store_true",
                       help="Check local configuration and route together without contacting either forward.")
    modes.add_argument("--probe", action="store_true",
                       help="Also check policy, loopback inventory and authenticated meter GET.")
    modes.add_argument("--enrollment-probe", action="store_true",
                       help="Check node trust, restricted policy, inventory twice and meter progress.")
    args = parser.parse_args(argv)
    result = (check_enrollment() if args.enrollment_probe
              else check(probe=args.probe, configuration=args.configuration))
    print(json.dumps(result, sort_keys=True))
    passed = {"ROUTE_MATCH_ONLY", "CONFIGURATION_ONLY", "PROBE_ONLY", "ENROLLMENT_PROBE_ONLY"}
    return 0 if result["result"] in passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
