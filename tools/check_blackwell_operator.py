# SPDX-License-Identifier: Apache-2.0
"""Check a private operator configuration without starting a worker or sending a chat."""
from __future__ import annotations

import argparse
import json
import os
import re

import szl_energy_operator as operator
from szl_meter_access import MeterAuthConfigurationError


def check(*, probe=False):
    result = {
        "schema": "szl.blackwell-operator-check/v1",
        "mode": "probe" if probe else "route_only",
        "route": "NOT_CHECKED", "policy": "NOT_CHECKED", "meter_and_inventory": "NOT_CHECKED",
        "artifact_verified": False, "execution_authority": False, "production_ready": False,
        "inference_requested": False, "receipt_emitted": False, "billable": False,
    }

    def finish(code):
        return {**result, "result": code}

    model = os.getenv("A11OY_BLACKWELL_MODEL_ID", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", model):
        return finish("MODEL_ID_INVALID")
    try:
        # Route only the operator's fixed prompt. No caller-controlled prompt or URL.
        from szl_governance_gateway import route
        selection = route(operator._BLACKWELL_PROMPT, classification="RESTRICTED",
                          min_tier="T1", task="energy-operator")
        chosen = selection["chosen"]
        if (selection["airgap_required"] is not True or selection["sensitivity"]["class"] != "RESTRICTED"
                or not isinstance(chosen, dict) or chosen.get("zone") != "AIRGAP"):
            return finish("PRIVATE_ROUTE_UNAVAILABLE")
        if chosen.get("id") != model:
            result["route"] = "MISMATCH"
            return finish("ROUTE_MODEL_MISMATCH")
    except Exception:
        return finish("PRIVATE_ROUTE_UNAVAILABLE")
    result["route"] = "MATCH"
    if not probe:
        return finish("ROUTE_MATCH_ONLY")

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
    parser.add_argument("--probe", action="store_true",
                        help="Also check policy, loopback inventory and authenticated meter GET.")
    args = parser.parse_args(argv)
    result = check(probe=args.probe)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["result"] in {"ROUTE_MATCH_ONLY", "PROBE_ONLY"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
