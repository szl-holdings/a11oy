#!/usr/bin/env python3
"""Fresh-read the execution pin variables at job start.

The execution handoff admits the runtime against repository configuration,
so the three admission variables are read fresh via the Actions variables
REST API at job start instead of the ambiguous vars context snapshot.
Values are repository variables, never live health responses; the run nonce
is minted by the operator acceptance flow and only read here. A value that
cannot be a safe environment assignment fails closed.

Reviewed ruling: SZL-KIMI-LAP119-HFSYNC-PIN-ORDERING (ruling A),
SZL-KIMI-LAP119-RUNNONCE-DEVIATION (ruling A).

Fail-closed typed failure codes:
  PIN_CREDENTIAL_MISSING     the pin-reader identity is absent
  PIN_VARIABLE_MISSING      a required variable is not configured
  PIN_VARIABLE_INVALID      a value cannot be an environment assignment
  PIN_VARIABLE_READ_FAILED  fixed HTTP status or transport/timeout/response class
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

SAFE_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")


class PinReadFailure(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def read_variable(token, repository, name, timeout):
    url = "https://api.github.com/repos/" + repository + "/actions/variables/" + name
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "User-Agent": "szl-estate-pin-read",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    # One retry per read, sharing the original timeout budget. The operator
    # nonce must come from configuration even if the first GET is unavailable.
    deadline = time.monotonic() + timeout
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PinReadFailure("PIN_VARIABLE_READ_FAILED TIMEOUT")
        try:
            with urllib.request.urlopen(request, timeout=remaining) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if status == 404:
                raise PinReadFailure("PIN_VARIABLE_MISSING") from None
            if status not in (502, 503, 504) or attempt or (error.headers or {}).get("Retry-After"):
                code = str(status) if type(status) is int and 100 <= status <= 599 else "UNKNOWN"
                raise PinReadFailure("PIN_VARIABLE_READ_FAILED HTTP_" + code) from None
        except (urllib.error.URLError, TimeoutError) as error:
            timed_out = isinstance(error, TimeoutError) or isinstance(
                getattr(error, "reason", None), TimeoutError
            )
            if not timed_out or attempt:
                reason = "TIMEOUT" if timed_out else "TRANSPORT"
                raise PinReadFailure("PIN_VARIABLE_READ_FAILED " + reason) from None
        except OSError:
            raise PinReadFailure("PIN_VARIABLE_READ_FAILED TRANSPORT") from None
        except (ValueError, RecursionError):
            raise PinReadFailure("PIN_VARIABLE_READ_FAILED RESPONSE") from None
        else:
            if time.monotonic() > deadline:
                raise PinReadFailure("PIN_VARIABLE_READ_FAILED TIMEOUT")
            if not isinstance(body, dict) or body.get("name") != name:
                raise PinReadFailure("PIN_VARIABLE_INVALID")
            value = body.get("value")
            if not isinstance(value, str) or not SAFE_VALUE.fullmatch(value):
                raise PinReadFailure("PIN_VARIABLE_INVALID")
            return value
        if deadline - time.monotonic() <= 1.0:
            raise PinReadFailure("PIN_VARIABLE_READ_FAILED TIMEOUT")
        time.sleep(1.0)
    raise PinReadFailure("PIN_VARIABLE_READ_FAILED")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fresh-read execution pin variables.")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--names", required=True, help="comma-separated variable names")
    parser.add_argument("--github-env")
    parser.add_argument("--request-timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("PIN_CREDENTIAL_MISSING")
        return 3
    names = [item.strip() for item in args.names.split(",") if item.strip()]
    if not names or any(not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name) for name in names):
        print("PIN_VARIABLE_INVALID")
        return 3
    values = {}
    try:
        for name in names:
            values[name] = read_variable(token, args.repository, name, args.request_timeout)
    except PinReadFailure as error:
        print(error.code)
        return 3
    if args.github_env:
        with open(args.github_env, "a", encoding="utf-8") as handle:
            for name in names:
                handle.write(name + "=" + values[name] + "\n")
    print("PIN_READ_GREEN " + str(len(values)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
