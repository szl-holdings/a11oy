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
import http.client
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request

SAFE_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")


class PinReadFailure(Exception):
    def __init__(self, code, transient=False):
        super().__init__(code)
        self.code = code
        self.transient = transient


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
        # Never echo response bodies, URLs, headers, variable values or credentials.
        status = error.code
        retry_after = (error.headers or {}).get("Retry-After")
        error.close()
        if status == 404:
            raise PinReadFailure("PIN_VARIABLE_MISSING") from None
        transient = status in (408, 500, 502, 503, 504) and retry_after is None
        raise PinReadFailure(f"PIN_VARIABLE_READ_FAILED HTTP_{status}", transient) from None
    except (TimeoutError, ConnectionError, http.client.IncompleteRead):
        raise PinReadFailure("PIN_VARIABLE_READ_FAILED TRANSPORT", True) from None
    except urllib.error.URLError as error:
        transient = isinstance(error.reason, (TimeoutError, ConnectionError))
        raise PinReadFailure("PIN_VARIABLE_READ_FAILED URL", transient) from None
    except (OSError, ValueError, http.client.HTTPException):
        raise PinReadFailure("PIN_VARIABLE_READ_FAILED RESPONSE") from None
    if not isinstance(body, dict) or body.get("name") != name:
        raise PinReadFailure("PIN_VARIABLE_INVALID")
    value = body.get("value", "")
    if not isinstance(value, str) or not SAFE_VALUE.fullmatch(value):
        raise PinReadFailure("PIN_VARIABLE_INVALID")
    return value


def read_batch(token, repository, names, timeout):
    # A retry starts again at the first pin. Never splice a previous attempt's
    # revision into a later boot/nonce. Bound waits by the original batch budget.
    if not math.isfinite(timeout) or timeout <= 0 or not names:
        raise PinReadFailure("PIN_VARIABLE_INVALID")
    deadline = time.monotonic() + len(names) * timeout
    for attempt in range(3):
        values = {}
        try:
            for name in names:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PinReadFailure("PIN_VARIABLE_READ_FAILED DEADLINE")
                values[name] = read_variable(token, repository, name, min(timeout, remaining))
            if time.monotonic() >= deadline:
                raise PinReadFailure("PIN_VARIABLE_READ_FAILED DEADLINE")
            return values
        except PinReadFailure as error:
            delay = 0.5 * (attempt + 1)
            if not error.transient or attempt == 2 or time.monotonic() + delay >= deadline:
                raise
            print(f"{error.code} RETRY_BATCH {attempt + 1}", file=sys.stderr)
            time.sleep(delay)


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
    try:
        values = read_batch(token, args.repository, names, args.request_timeout)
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
