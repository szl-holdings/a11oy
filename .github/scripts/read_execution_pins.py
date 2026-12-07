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
  PIN_VARIABLE_READ_FAILED  the repository configuration could not be read
"""

import argparse
import json
import os
import re
import sys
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
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise PinReadFailure("PIN_VARIABLE_MISSING")
        raise PinReadFailure("PIN_VARIABLE_READ_FAILED")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise PinReadFailure("PIN_VARIABLE_READ_FAILED")
    value = body.get("value", "")
    if not isinstance(value, str) or not value or not SAFE_VALUE.fullmatch(value):
        raise PinReadFailure("PIN_VARIABLE_INVALID")
    return value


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
