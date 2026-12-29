# SPDX-License-Identifier: Apache-2.0
"""Check a private operator configuration without starting a worker or sending a chat."""
from __future__ import annotations

import argparse
import json
import os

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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--configuration", action="store_true",
                       help="Check local configuration and route together without contacting either forward.")
    modes.add_argument("--probe", action="store_true",
                       help="Also check policy, loopback inventory and authenticated meter GET.")
    args = parser.parse_args(argv)
    result = check(probe=args.probe, configuration=args.configuration)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["result"] in {"ROUTE_MATCH_ONLY", "CONFIGURATION_ONLY", "PROBE_ONLY"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
