#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""GET-only collection of an already completed governed-operator export.

This collector never issues a request, signs an authorization, executes a
case, or writes provider state. Missing operator credentials fail closed as
OPERATOR_REQUIRED. Live Space collection remains the existing
collect_execution_readiness.py path.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

import httpx

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import szl_governed_operator_lifecycle as lifecycle

MAX_BYTES = 2 * 1024 * 1024


class CollectionBlocked(ValueError):
    pass


def require(value, code):
    if value is not True:
        raise CollectionBlocked(code)


def fetch_json(client, url, *, operator_token, tenant):
    require(type(url) is str and url.startswith("http") and "#" not in url, "FIXED_READ_ROUTE_REQUIRED")
    require(type(operator_token) is str and bool(operator_token)
            and type(tenant) is str and bool(tenant)
            and not any(character in operator_token + tenant for character in "\r\n"),
            "OPERATOR_REQUIRED")
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Cache-Control": "no-store",
        "Authorization": "Bearer " + operator_token,
        "x-a11oy-tenant": tenant,
    }
    with client.stream("GET", url, headers=headers, follow_redirects=False) as response:
        require(str(response.url) == url, "READ_RESPONSE_UNAVAILABLE")
        require(response.status_code not in (401, 403), "EXPORT_ACCESS_DENIED")
        if response.status_code == 409:
            raw = response.read()
            try:
                conflict = lifecycle.acceptance.strict_json(raw)
            except Exception:
                conflict = None
            if type(conflict) is dict and conflict.get("error") == "OPERATOR_REQUIRED":
                raise CollectionBlocked("OPERATOR_REQUIRED")
            raise CollectionBlocked("READ_RESPONSE_UNAVAILABLE")
        require(response.status_code == 200, "READ_RESPONSE_UNAVAILABLE")
        require(response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                == "application/json", "READ_JSON_REQUIRED")
        raw = response.read()
        require(0 < len(raw) <= MAX_BYTES, "READ_SIZE_INVALID")
    result = lifecycle.acceptance.strict_json(raw)
    require(type(result) is dict, "READ_OBJECT_REQUIRED")
    return result


def _export_tenant(export):
    request = export.get("request") if type(export) is dict else None
    bundle = ((export.get("observation_export") or {}).get("bundle")
              if type(export) is dict and type(export.get("observation_export")) is dict
              else None)
    tenants = []
    if type(export) is dict and type(export.get("tenant_id")) is str:
        tenants.append(export["tenant_id"])
    if type(request) is dict and type(request.get("tenant_id")) is str:
        tenants.append(request["tenant_id"])
    if type(bundle) is dict and type(bundle.get("tenant_id")) is str:
        tenants.append(bundle["tenant_id"])
    require(len(tenants) >= 1, "TENANT_MISMATCH")
    require(all(item == tenants[0] for item in tenants), "TENANT_MISMATCH")
    return tenants[0]


def collect(client, url, *, operator_token, tenant, context, infrastructure,
            authority_public_key, authority_key_id, revocation=None, now=None):
    require(type(tenant) is str and bool(tenant), "OPERATOR_REQUIRED")
    require(type(context) is dict and context.get("tenant_id") == tenant, "TENANT_MISMATCH")

    def fetch(token, tenant_id):
        export = fetch_json(client, url, operator_token=token, tenant=tenant_id)
        require(_export_tenant(export) == tenant_id, "TENANT_MISMATCH")
        return export

    try:
        return lifecycle.collect_completed_export(
            fetch, operator_token=operator_token, tenant=tenant, context=context,
            infrastructure=infrastructure, authority_public_key=authority_public_key,
            authority_key_id=authority_key_id, revocation=revocation, now=now)
    except lifecycle.LifecycleBlocked as exc:
        raise CollectionBlocked(str(exc)) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-url", required=True)
    parser.add_argument("--context", required=True)
    parser.add_argument("--infrastructure", required=True)
    parser.add_argument("--authority-key", required=True)
    parser.add_argument("--authority-key-id", required=True)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()
    try:
        require(args.export_url.startswith("http://127.0.0.1")
                or args.export_url.startswith("http://localhost"),
                "FIXTURE_ORIGIN_REQUIRED")
        context = lifecycle.acceptance.strict_json(Path(args.context).read_bytes())
        infrastructure = lifecycle.acceptance.strict_json(Path(args.infrastructure).read_bytes())
        public_pem = Path(args.authority_key).read_bytes()
        tenant = os.environ.get("A11OY_CODE_TENANT", "")
        require(type(context) is dict and context.get("tenant_id") == tenant, "TENANT_MISMATCH")
        with httpx.Client(timeout=httpx.Timeout(20, connect=10), follow_redirects=False) as client:
            export, report = collect(
                client, args.export_url,
                operator_token=os.environ.get("A11OY_CODE_ADMIN_KEY", ""),
                tenant=tenant,
                context=context, infrastructure=infrastructure,
                authority_public_key=public_pem, authority_key_id=args.authority_key_id)
        folder = Path(args.out_dir)
        folder.mkdir(parents=True, exist_ok=False)
        for name, value in (("governed-execution-export.json", export),
                            ("governed-execution-collection.json", report)):
            with (folder / name).open("xb") as stream:
                stream.write(lifecycle.acceptance.canonical(value))
        print(json.dumps({"collected": True, "export_sha256": report["export_sha256"],
                          "execution_authorized": False, "protected_main_readmitted": False}))
        return 0
    except Exception as exc:
        code = str(exc) if str(exc).isupper() or "_" in str(exc) else "COLLECTION_UNAVAILABLE"
        if not code.replace("_", "").isalnum():
            code = "COLLECTION_UNAVAILABLE"
        print(json.dumps({"collected": False, "error": code, "execution_authorized": False}),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
