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
  PIN_READER_DENIED         the reader was refused access
  PIN_READER_RATE_LIMITED   the read quota is exhausted
  PIN_READER_UNAVAILABLE    the variables service is temporarily unavailable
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


# Only a short backoff fits the handoff. Never retry before a provider
# deadline. The caller restarts the whole pin set so no old value survives.
MAX_BACKOFF = 120


class RetryablePinRead(PinReadFailure):
    def __init__(self, code, delay):
        super().__init__(code)
        self.delay = delay


def quota_delay(headers):
    retry = headers.get("Retry-After")
    reset = headers.get("X-RateLimit-Reset")
    exhausted = headers.get("X-RateLimit-Remaining") == "0"
    if not retry and not exhausted:
        return 60
    try:
        delays = [1]
        if retry is not None:
            if not re.fullmatch(r"[0-9]{1,10}", retry):
                return None
            delays.append(int(retry))
        if exhausted:
            if not reset or not re.fullmatch(r"[0-9]{1,12}", reset):
                return None
            delays.append(int(reset) - int(time.time()) + 1)
        return max(delays)
    except (TypeError, ValueError, OverflowError):
        return None


def read_variable(token, repository, name, timeout):
    url = "https://api.github.com/repos/" + repository + "/actions/variables/" + name
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "szl-estate-pin-read",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    request.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        headers = error.headers or {}
        error.close()
        if error.code == 404:
            raise PinReadFailure("PIN_VARIABLE_MISSING") from None
        if error.code == 429 or (error.code == 403 and (
                headers.get("X-RateLimit-Remaining") == "0"
                or headers.get("Retry-After") is not None)):
            raise RetryablePinRead("PIN_READER_RATE_LIMITED", quota_delay(headers)) from None
        if error.code in (401, 403):
            raise PinReadFailure("PIN_READER_DENIED") from None
        if error.code in (502, 503, 504):
            delay = quota_delay(headers) if headers.get("Retry-After") is not None else 3
            raise RetryablePinRead("PIN_READER_UNAVAILABLE", delay) from None
        raise PinReadFailure("PIN_VARIABLE_READ_FAILED") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise PinReadFailure("PIN_VARIABLE_READ_FAILED") from None
    if not isinstance(body, dict) or body.get("name") != name:
        raise PinReadFailure("PIN_VARIABLE_INVALID")
    value = body.get("value", "")
    if not isinstance(value, str) or not SAFE_VALUE.fullmatch(value):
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
    if not names or len(names) != len(set(names)) or any(
            not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name) for name in names):
        print("PIN_VARIABLE_INVALID")
        return 3
    try:
        for attempt in range(2):
            try:
                values = {name: read_variable(token, args.repository, name, args.request_timeout)
                          for name in names}
                break
            except RetryablePinRead as exc:
                if attempt or exc.delay is None or exc.delay > MAX_BACKOFF:
                    raise
                print(exc.code + " retry_in_seconds=" + str(exc.delay))
                time.sleep(exc.delay)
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
