# SPDX-License-Identifier: Apache-2.0
"""Read-only timestamp diagnostic for the canonical execution collector.

Only list metadata via the operator's existing CLIs. Never read a credential,
request an export, modify a provider, or infer that two values match.
"""
import json
import re
import shutil
import subprocess
from datetime import datetime, timezone

FIELDS = {"operator": "A11OY_CODE_ADMIN_KEY", "tenant": "A11OY_CODE_TENANT"}
GITHUB = ("gh", "api", "--paginate", "--slurp", "repos/szl-holdings/a11oy/actions/secrets")
SPACE = ("hf", "spaces", "secrets", "list", "SZLHOLDINGS/a11oy", "--json")
STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _read(command):
    try:
        executable = shutil.which(command[0])
        if not executable:
            return None
        result = subprocess.run((executable, *command[1:]), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True, timeout=30)
        if len(result.stdout) <= 1024 * 1024:
            return json.loads(result.stdout.decode("utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        pass
    return None


def _timestamp(value):
    if not isinstance(value, str) or not STAMP.fullmatch(value) or value.endswith("-00:00"):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _rows(rows, key):
    if not isinstance(rows, list):
        return None
    out = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        name = row.get(key)
        if not isinstance(name, str) or not name.strip() or name in out:
            return None
        out[name] = row.get("updated_at")
    return out


def _github_pages(pages):
    if not isinstance(pages, list) or not pages:
        return None
    rows = []
    total = None
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("secrets"), list):
            return None
        count = page.get("total_count")
        if type(count) is not int or count < 0 or (total is not None and count != total):
            return None
        total = count
        rows.extend(page["secrets"])
    return _rows(rows, "name") if len(rows) == total else None


def _compare(github, space, name):
    if github is None or space is None:
        return "INVENTORY_UNAVAILABLE"
    if name not in github:
        return "NOT_LISTED_IN_GITHUB" if name in space else "NOT_LISTED_IN_EITHER"
    if name not in space:
        return "NOT_LISTED_IN_SPACE"
    left, right = _timestamp(github[name]), _timestamp(space[name])
    if left is None or right is None:
        return "TIMESTAMP_UNAVAILABLE"
    if left == right:
        return "SAME_TIMESTAMP"
    return "GITHUB_NEWER" if left > right else "SPACE_NEWER"


def diagnose(pages, rows):
    github, space = _github_pages(pages), _rows(rows, "key")
    return {
        "schema": "szl.execution-binding-times/v1",
        "github_inventory": "READ" if github is not None else "UNAVAILABLE",
        "space_inventory": "READ" if space is not None else "UNAVAILABLE",
        "order": {role: _compare(github, space, name) for role, name in FIELDS.items()},
        "binding_verified": False,
        "export_lookup": "NOT_REQUESTED",
        "execution_authorized": False,
    }


def main():
    result = diagnose(_read(GITHUB), _read(SPACE))
    print(json.dumps(result, sort_keys=True))
    comparable = {"GITHUB_NEWER", "SPACE_NEWER", "SAME_TIMESTAMP"}
    return 0 if all(code in comparable for code in result["order"].values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
