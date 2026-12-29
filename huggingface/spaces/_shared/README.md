# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173

# `_shared` — the one reusable identity kit for SZL Space shells

`szl_build_info.py` implements the canonical status API path
(`GET /api/build-info`, schema `szl.build-info/v1`) described in
`docs/HF_UNIVERSAL_FRONTEND_CONTRACT.md` ("Runtime identity contract").
`static/shared/szl_identity_badge.js` is the matching frontend component.

Adopting a shell (thin stdlib adapter shown):

    import szl_build_info

    # inside the request dispatcher:
    if path == "/api/build-info":
        szl_build_info.send_build_info(self, service="<service>", space_id=os.environ.get("SPACE_ID"))
        return

    # frontend:
    <div data-szl-identity></div>
    <script src="/assets/szl-identity-badge.js" defer></script>

The flagship a11oy server exposes the same envelope from
`szl_runtime_contracts.py` and serves the badge at
`/assets/szl-identity-badge.js`.

Evidence rules, enforced by both halves of the kit:

- The revision comes from the process environment (`SZL_GIT_SHA` or
  `A11OY_GIT_SHA`) and is accepted only as an immutable 40-hex commit.
- A missing or invalid revision is reported `UNAVAILABLE` with HTTP 503
  (fail closed). It is never defaulted, inferred, or mocked.
- The badge re-reads the endpoint on every page load (no-store). It renders
  "backend identity unavailable" rather than any cached or build-time label.
- No signing, no receipts minted on read, no provider mutation, no network
  reads beyond the same-origin identity endpoint.

Note on the archived Packet 8 adapters: `huggingface/spaces/{aegis-assurance,
counsel-assurance,puriq-markets,terra-assurance}` are retired writers whose
sources are preserved verbatim under `tests/test_packet8_second_brain_contract.py`.
They intentionally keep their own `szl.space-adapter-build-info/v8` shape;
migrating them to this kit is an owner decision that reactivates a retired
writer, so it is out of scope for a repair PR.
