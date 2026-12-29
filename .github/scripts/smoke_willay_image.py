#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Check the shipped editor and its static POST route with disposable inputs."""

import asyncio
import hashlib
import os
from pathlib import Path
import secrets
import signal
import sys
import uuid

ROUTE = "/api/a11oy/v1/code/willay/check"
PIN = "560dc7538e4b11e4f27b1ec071fb36db28cc6628"
SOURCE = (b"source demo is Synthetic\nsource missing is Unavailable\n"
          b"join result from demo and missing\nshow result\n")
IR = "3ffa657e52739e410cca679648416351943c1e5ce25983f6fe2250993cbfea6f"


async def exercise(client, token, tenant):
    gateway = await client.get("/willay")
    assert gateway.status_code == 200
    assert gateway.text.count('href="/code#willay" referrerpolicy="no-referrer"') == 1
    for page in ("/code", "/a11oy/code"):
        response = await client.get(page)
        assert response.status_code == 200 and response.headers["content-type"].startswith("text/html"), page
        for marker in ('id="willayCheck"', ROUTE, PIN, "X-Willay-Request-ID",
                       'href="/willay" referrerpolicy="no-referrer"'):
            assert marker in response.text, (page, marker)

    async def check(status, data=SOURCE, *, authorized=True, owner=tenant, revision=PIN):
        request_id = str(uuid.uuid4())
        # Two transport traces are independent of the single editor request ID.
        headers = [
            ("X-Request-ID", "edge"), ("X-Request-ID", "upstream"),
            ("X-Willay-Request-ID", request_id), ("X-Willay-Source-Revision", revision),
            ("X-A11oy-Tenant", owner), ("Content-Type", "text/plain"), ("Sec-Fetch-Site", "same-origin"),
        ]
        if authorized:
            headers.append(("Authorization", "Bearer " + token))
        reply = await client.post(ROUTE, headers=headers, content=data)
        assert reply.status_code == status, (status, reply.status_code)
        assert reply.headers["content-type"].startswith("application/json")
        assert "no-store" in reply.headers["cache-control"]
        body = reply.json()
        if status != 200:
            assert "outputs" not in body and "ir_sha256" not in body
            return
        assert body["schema"] == "a11oy.code.willay-static-check/v1"
        assert body["request_id"] == request_id and body["expected_checker_source_revision"] == PIN
        assert body["checker_binding"] == "PINNED_LOCAL_BYTES"
        assert body["declaration_sha256"] == hashlib.sha256(data).hexdigest()
        assert body["declaration_bytes"] == len(data)
        assert body["execution_authority"] == "NONE" and body["deployment"] == "HOLD"
        assert all(body[key] is False for key in ("production_authority", "measurement_verified",
                                                  "proof_verified", "identity_verified", "freshness_verified"))
        assert all(body[key] == "NOT_EMITTED" for key in ("signature", "archive", "projection"))
        return body

    await check(401, authorized=False)
    await check(403, owner="wrong-tenant")
    await check(409, revision="0" * 40)
    await check(413, b"x" * 65537)
    invalid = await check(200, b"bad\n")
    assert invalid["status"] == "HOLD" and invalid["reason"] == "INVALID_STATEMENT"
    assert invalid["outputs"] == [] and invalid["ir_sha256"] is None
    valid = await check(200)
    assert valid["status"] == "STATIC_CHECKED_UNQUALIFIED" and valid["ir_sha256"] == IR
    assert valid["outputs"] == [{"id": "result", "source_labels": ["Synthetic", "Unavailable"],
                                 "contains_unavailable": True}]


async def main():
    if not (__debug__ and sys.flags.isolated and Path.cwd() == Path("/app")):
        raise RuntimeError("Willay image smoke requires the isolated image interpreter in /app")
    signal.alarm(180)
    token, tenant = secrets.token_urlsafe(32), "fixture-" + secrets.token_hex(8)
    os.environ.clear()
    os.environ.update(
        PATH="/usr/local/bin:/usr/bin:/bin", HOME="/tmp", HF_HOME="/tmp/hf", HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1", A11OY_CODE_ADMIN_KEY=token, A11OY_CODE_TENANT=tenant,
        A11OY_ORG_RAG_AUTOSTART="0", A11OY_FEED_WARM_ENABLED="0", A11OY_EVAL_AUTORUN_INTERVAL_SEC="0",
        A11OY_ENERGY_AUTOSTART="0", A11OY_ENERGY_AUTOSTART_RETRY_S="0", OPENBLAS_NUM_THREADS="1",
        A11OY_CODE_DB="/tmp/code.db", A11OY_CODE_SANDBOX="/tmp/sandbox",
        A11OY_REACT_DB="/tmp/react.db", A11OY_AGENT_REFLECT_DB="/tmp/reflect.db",
    )
    sys.path.insert(0, "/app")
    import httpx
    import serve

    async with serve.app.router.lifespan_context(serve.app):
        transport = httpx.ASGITransport(app=serve.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            await exercise(client, token, tenant)
    print("SIMULATED Willay image check passed for both editors and six static requests.")


if __name__ == "__main__":
    asyncio.run(main())
