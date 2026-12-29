#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Observe one local Linux meter. No activation, credentials or inference."""
from datetime import datetime, timezone
import http.client
import json
import os
import re
import subprocess
import sys

UNIT = "szl-blackwell-meter.service"
PROPS = ("LoadState", "ActiveState", "SubState", "UnitFileState",
         "MainPID", "InvocationID", "NRestarts")


def choose_scope(system, user):
    good = ('loaded', 'active', 'running', 'enabled')
    absent = ('not-found', 'inactive', 'dead', '')
    for unit in (system, user):
        if type(unit) is not tuple or len(unit) != 4 or not all(type(x) is str for x in unit):
            return 'UNKNOWN'
    if system == absent and user == absent:
        return 'ABSENT'
    if system[0] == 'loaded' and user[0] == 'loaded':
        return 'AMBIGUOUS'
    if system == good and user == absent:
        return 'SYSTEM'
    if user == good and system == absent:
        return 'USER'
    return 'INACTIVE'


def _run(argv):
    # Fixed programs, unit and port. No inherited systemd host or proxy selection.
    env = {k: os.environ[k] for k in ("XDG_RUNTIME_DIR",) if k in os.environ}
    env.update(LC_ALL="C", SYSTEMD_COLORS="0", SYSTEMD_PAGER="")
    proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=3, check=True, env=env)
    if len(proc.stdout) > 8192:
        raise ValueError("oversized observation")
    return proc.stdout.decode("ascii")


def _unit(scope):
    try:
        lines = _run(["/usr/bin/systemctl", scope, "show", "--no-pager", "--all",
                      "--property=" + ",".join(PROPS), UNIT]).splitlines()
        fields = dict(line.split("=", 1) for line in lines)
        if len(lines) != len(PROPS) or set(fields) != set(PROPS):
            return None
        return tuple(fields[k] for k in PROPS)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _snapshot():
    return (_unit("--system"), _unit("--user"))


def _owns_only_loopback(pid):
    lines = _run(["/usr/bin/ss", "-Hntlp", "( sport = :9471 )"]).splitlines()
    if len(lines) != 1:
        return False
    parts = lines[0].split(None, 5)
    return (len(parts) == 6 and parts[0] == "LISTEN" and parts[3] == "127.0.0.1:9471"
            and re.findall(r"\bpid=(\d+),", parts[5]) == [pid])


def _denies_anonymous():
    conn = http.client.HTTPConnection("127.0.0.1", 9471, timeout=2)
    try:
        conn.request("GET", "/", headers={"Connection": "close"})
        with conn.getresponse() as response:
            return response.status == 403
    finally:
        conn.close()


def inspect():
    """A stable loopback listener is a host observation only."""
    before = _snapshot()
    scope = choose_scope(*(v[:4] if v is not None else None for v in before))
    if scope not in ("USER", "SYSTEM"):
        return scope, "UNIT_UNCONFIRMED"
    pid, invocation, restarts = before[int(scope == "USER")][4:]
    if not (re.fullmatch(r"[1-9][0-9]*", pid)
            and re.fullmatch(r"[a-f0-9]{32}", invocation) and invocation != "0" * 32
            and re.fullmatch(r"[0-9]+", restarts)):
        return scope, "IDENTITY_UNAVAILABLE"
    try:
        if not _owns_only_loopback(pid):
            return scope, "LISTENER_UNCONFIRMED"
        if not _denies_anonymous():
            return scope, "DENIAL_UNCONFIRMED"
        if not _owns_only_loopback(pid) or before != _snapshot():
            return "UNKNOWN", "OBSERVATION_CHANGED"
    except (OSError, http.client.HTTPException, subprocess.SubprocessError, ValueError):
        return "UNKNOWN", "OBSERVATION_UNAVAILABLE"
    return scope, "HOST_LISTENER_ONLY"


def main():
    if len(sys.argv) != 1:
        return 2
    scope, result = inspect()
    print(json.dumps({
        "schema": "szl.blackwell-meter-listener/v1",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "scope": scope, "result": result,
        "authenticated_read": False, "counter_verified": False,
        "inference_requested": False, "execution_authority": False,
        "production_ready": False, "billable": False,
    }, sort_keys=True))
    return 0 if result == "HOST_LISTENER_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
