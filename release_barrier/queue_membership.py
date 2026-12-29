# SPDX-License-Identifier: Apache-2.0
"""Read-only GitHub queue membership; never infer authority from commit subjects."""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Any

SHA = re.compile(r"^[0-9a-f]{40}$")
QUERY = """query($owner:String!,$name:String!,$branch:String!,$ref:String!,$after:String){
  repository(owner:$owner,name:$name){
    ref(qualifiedName:$ref){target{oid}}
    mergeQueue(branch:$branch){
      id
      entries(first:100,after:$after){
        totalCount pageInfo{hasNextPage endCursor}
        nodes{id position baseCommit{oid} headCommit{oid}
          pullRequest{number headRefOid updatedAt}}
      }
    }
  }
}"""


def _query(api: str, token: str, variables: dict[str, Any]) -> dict[str, Any]:
    # GraphQL queries use POST transport; this payload contains no mutation.
    endpoint = "https://api.github.com/graphql" if api == "https://api.github.com" else api.rstrip("/").removesuffix("/v3") + "/graphql"
    req = urllib.request.Request(endpoint, method="POST",
        data=json.dumps({"query": QUERY, "variables": variables}).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json", "User-Agent": "szl-p1-release-train"})
    with urllib.request.urlopen(req, timeout=30) as response:
        data = json.load(response)
    if not isinstance(data, dict) or data.get("errors") or not isinstance(data.get("data"), dict):
        raise ValueError("queue query incomplete")
    return data["data"]


def _oid(obj: Any) -> str:
    value = obj.get("oid") if isinstance(obj, dict) else None
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("queue commit unavailable")
    return value


def read_membership(api: str, repo: str, branch: str, base: str, head: str, token: str) -> dict[str, Any]:
    """Require a unique provider-declared chain covering exactly base..head.

    Missing queues, partial pagination, ambiguous/grouped layouts, absent build
    commits and changing pages are UNKNOWN, never a guessed partial batch.
    """
    owner, name = repo.split("/", 1)
    variables = {"owner": owner, "name": name, "branch": branch,
                 "ref": "refs/heads/" + branch, "after": None}
    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_cursors: set[str] = set()
    identity = None
    for _ in range(10):
        repository = _query(api, token, variables).get("repository")
        if not isinstance(repository, dict):
            raise ValueError("repository unavailable")
        tip = _oid((repository.get("ref") or {}).get("target"))
        queue = repository.get("mergeQueue")
        if not isinstance(queue, dict) or not queue.get("id"):
            raise ValueError("merge queue unavailable")
        connection = queue.get("entries") or {}
        count = connection.get("totalCount")
        if type(count) is not int or count < 1 or count > 1000:
            raise ValueError("queue count unavailable or exceeds bound")
        current = (queue["id"], tip, count)
        if identity is not None and identity != current:
            raise ValueError("queue changed during pagination")
        identity = current
        nodes = connection.get("nodes")
        if not isinstance(nodes, list) or not nodes:
            raise ValueError("queue page missing")
        for row in nodes:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in seen_ids:
                raise ValueError("duplicate or invalid queue entry")
            seen_ids.add(row["id"])
            rows.append(row)
        page = connection.get("pageInfo") or {}
        if page.get("hasNextPage") is False:
            if len(rows) != count:
                raise ValueError("queue inventory incomplete")
            break
        cursor = page.get("endCursor")
        if page.get("hasNextPage") is not True or not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise ValueError("queue cursor unavailable or repeated")
        seen_cursors.add(cursor)
        variables["after"] = cursor
    else:
        raise ValueError("queue page limit exceeded")

    if not isinstance(base, str) or not SHA.fullmatch(base) or not isinstance(head, str) or not SHA.fullmatch(head) or base == head:
        raise ValueError("invalid group interval")
    cursor = head
    chain: list[dict[str, Any]] = []
    visited: set[str] = set()
    numbers: set[int] = set()
    while cursor != base:
        matching = [r for r in rows if isinstance(r.get("headCommit"), dict) and r["headCommit"].get("oid") == cursor]
        if len(matching) != 1 or cursor in visited:
            raise ValueError("group membership missing, ambiguous or cyclic")
        visited.add(cursor)
        row = matching[0]
        pr = row.get("pullRequest") or {}
        number, position, pr_head = pr.get("number"), row.get("position"), pr.get("headRefOid")
        if type(number) is not int or number < 1 or number in numbers or type(position) is not int or position < 1:
            raise ValueError("queue PR or position invalid")
        if not isinstance(pr_head, str) or not SHA.fullmatch(pr_head):
            raise ValueError("queue PR head unavailable")
        numbers.add(number)
        before = _oid(row.get("baseCommit"))
        chain.append({"entry_id": row["id"], "position": position, "number": number,
                      "head_sha": pr_head, "queue_base_sha": before, "queue_head_sha": cursor,
                      "updated_at": pr.get("updatedAt")})
        cursor = before
    chain.reverse()
    if any(a["position"] >= b["position"] for a, b in zip(chain, chain[1:])):
        raise ValueError("queue order inconsistent")
    return {"queue_id": identity[0], "target_base_sha": identity[1], "members": chain,
            "base_is_queue_commit": any((r.get("headCommit") or {}).get("oid") == base for r in rows)}
