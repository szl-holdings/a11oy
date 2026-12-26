# MCP and Connector Governance Map

Scope: Pre-exposure doctrine for `szl-holdings/a11oy`, the planned read-only `khipu-MCP` surface, and every estate connector/tooling boundary.

## Scope and status

**STUDY/DOCTRINE ONLY — implements nothing.** This document creates no MCP gateway, endpoint, registry, authorization mechanism, code change, configuration change, or deployed control. It maps existing estate controls to five threats and records where those controls do not provide coverage.

The planned `khipu-MCP` surface is read-only: it may query receipts by repository and head (`repo/head`). It is not a promotion, publication, administration, or verdict-mutation surface. **Agents never mint PASS verdicts.** Returning a receipt, quoting a receipt, or reasoning about evidence does not create a PASS verdict.

This doctrine also applies to every connector and tooling boundary, including tool metadata, schemas, returned content, source retrieval, publication, registration, and credential handling. Read-only access reduces mutation exposure; it does not address token forwarding, malicious content, SSRF, or registration trust by itself.

OAuth 2.1/PKCE and published MCP threat guidance are reference models for this map, not evidence of local implementation. Any future exposure or implementation requires separate owner-reviewed work; this document authorizes none.

## Evidence register

- **E1 — Deny-by-default operator gate:** `szl_operator_auth.py` (`OPERATOR_KEY_ENV` `A11OY_CODE_ADMIN_KEY`); anonymous callers are denied. The second-approver secret is separate: `A11OY_CODE_SECOND_APPROVER_KEY`.
- **E2 — Signed receipts:** DSSE envelopes with `payloadType` `application/vnd.szl.khipu+json`, Ed25519 `keyid` `8c8ebdd35be1a571`; hourly readiness receipts on HF dataset `SZLHOLDINGS/readiness-runs`; fail-closed receipt gates.
- **E3 — Full-SHA pins:** GitHub Actions are pinned by commit SHA in `.github/workflows`, for example `actions/checkout` at `3d3c42e5` in `doctrine-grep.yml`; dependency and lock pins provide the corresponding dependency evidence.
- **E4 — Single-writer:** one canonical publisher per asset and one source of truth per field, from workspace `README` rule 3.
- **E5 — Shared-source checks:** `verify-source` and `source-parity` checks; the required check `Protected base matches immutable HF repository`; the banned-token scan (Doctrine v7 section 1); and the new attestation/receipt payload-injection scan (PR #4793, branch `evolve/a1-attestation-payload-injection-scan`).
- **E6 — Offline promotion key:** owner-held ECDSA-P256/SHA-256; the public half is pinned in `A11OY_EXECUTION_AUTHORITY_PINS_JSON`; every consuming system verifies DSSE envelopes.

E2 and E6 are artifact trust controls, not caller-delegation controls. A valid signature establishes integrity and origin within its trust domain; it does not establish that tool text is benign, that a URL is safe to fetch, or that a caller is authorized.

## Five-vector control matrix

| Vector | Threat (one line) | Estate control(s) today | Evidence (repo paths, receipts, PRs) | Residual gap |
|---|---|---|---|---|
| Confused deputy | A connector is induced to use its own authority for a caller's unintended action. | E1 denies anonymous administrative callers and keeps second approval separate. E2 supplies signed receipt evidence with fail-closed gates; E4 limits canonical publication. E6 separates offline promotion authority from consuming systems. These controls constrain existing boundaries but do not create per-user delegation. | E1: `szl_operator_auth.py`, `A11OY_CODE_ADMIN_KEY`, `A11OY_CODE_SECOND_APPROVER_KEY`. E2: DSSE receipts and `SZLHOLDINGS/readiness-runs`. E4: workspace `README` rule 3. E6: `A11OY_EXECUTION_AUTHORITY_PINS_JSON`. | No OAuth 2.1/PKCE flow is implemented anywhere yet; current auth is operator keys plus org-scoped tokens. No MCP gateway or endpoint exists to demonstrate caller, audience, resource, and delegation binding. Token scope audits are manual. |
| Token passthrough | A caller token is forwarded downstream, losing audience and delegation boundaries. | At the current operator boundary, E1 authenticates administrative callers and separates second approval. For their artifact domains, E2 and E6 require DSSE verification rather than treating a bearer token as receipt or promotion proof. No MCP token flow exists today. | E1: `szl_operator_auth.py`. E2: DSSE `payloadType` `application/vnd.szl.khipu+json` and fail-closed receipt gates. E6: offline ECDSA-P256/SHA-256 promotion key and `A11OY_EXECUTION_AUTHORITY_PINS_JSON`. | No OAuth 2.1/PKCE flow exists. This map evidences no MCP-specific token exchange, forwarding rejection, or audience/issuer enforcement because there is no MCP gateway. Org-scoped token scope audits are manual; signatures do not constrain token reuse. |
| Tool poisoning | Malicious tool metadata, schemas, or returned content steer an agent or conceal unsafe instructions. | E3 pins workflow actions and dependencies. E4 and E5 constrain publisher/source drift. E5 supplies banned-token and attestation/receipt payload-injection scanning where those gates run. E2 protects receipt integrity and fail-closed verification; it does not certify semantic safety. | E3: `.github/workflows`, `doctrine-grep.yml`, `actions/checkout` at `3d3c42e5`, and dependency/lock pins. E4: workspace `README` rule 3. E5: `verify-source`, `source-parity`, `Protected base matches immutable HF repository`, Doctrine v7 section 1, PR #4793 and `evolve/a1-attestation-payload-injection-scan`. E2: signed receipts. | Payload/tool-schema injection review is enforced only where the banned-token and payload gates run. PR #4793 is not evidence of estate-wide coverage. Pins and signatures do not establish that instructions or schemas are benign; no MCP tool-ingestion path exists to assess. |
| Connector SSRF | A connector is induced to fetch an attacker-selected or internal URL, including metadata or control-plane addresses. | E1 blocks anonymous administrative invocation. E3 reduces unreviewed workflow substitution, while E4/E5 constrain declared publishers and canonical sources. These are change- and source-integrity controls only; none is represented as connector fetch-target validation. | E1: `szl_operator_auth.py`. E3: `.github/workflows` and `doctrine-grep.yml`. E4: workspace `README` rule 3. E5: `verify-source`, `source-parity`, and `Protected base matches immutable HF repository`. | No MCP gateway or connector egress enforcement exists. This map provides no evidence of estate-wide URL, IP, DNS, redirect, or metadata-service protections. Source parity is not SSRF protection, and signed output does not make its retrieval safe. |
| Rogue registration | An attacker registers or substitutes a server, connector, tool, publisher, or source that consumers then trust. | E1 gates operator changes and separates second approval. E4 establishes one canonical publisher per asset and one source of truth per field. E5 checks source consistency. E3 pins automation. E6 keeps promotion signing offline, with pinned public verification material and consumer-side DSSE verification. | E1: `szl_operator_auth.py`. E3: `.github/workflows`. E4: workspace `README` rule 3. E5: required source check and PR #4793. E6: owner-held ECDSA-P256/SHA-256 key and `A11OY_EXECUTION_AUTHORITY_PINS_JSON`. | No MCP registration or discovery flow exists yet. Registry identity, ownership, substitution resistance, lifecycle handling, and client registration therefore remain unproven. Offline promotion verification does not by itself authenticate a future MCP tool publisher. |

## Residual gaps and interpretation limits

- **Delegated authorization:** No OAuth 2.1/PKCE flow is implemented anywhere yet. Current authentication is operator keys plus org-scoped tokens. The matrix must not be read as evidence of per-user consent, delegated scopes, token exchange, or MCP audience binding.
- **Pre-exposure status:** No MCP gateway exists yet, and no live MCP endpoint exists. This map is pre-exposure doctrine; existing receipt and promotion controls do not constitute an MCP runtime control plane.
- **MCP lifecycle mechanics:** Date versioning, Draft/Current/Final revision states, deprecation floors, and per-request `protocolVersion` negotiation are future work for `khipu-MCP`. None is implemented by this document.
- **Injection-review coverage:** Payload and tool-schema review is enforced only where the banned-token and payload gates run. Coverage for other repositories, remote tool descriptions, returned tool content, and future MCP registry metadata is not established.
- **Token governance:** Token scope audits are manual today. No continuous automated scope inventory or audit result is claimed.
- **Control boundaries:** Deny-by-default operator authentication is not connector egress control. Source parity is not semantic content review. Receipt and promotion signatures are not caller authorization. Full-SHA pins reduce supply-chain drift but do not make pinned behavior safe for every connector context.

## NOT_RUN

- **NOT_RUN — execution and change:** Nothing was executed, probed, deployed, or changed in any running estate system for this document. The governance-doc PR adds no code, workflow, gateway, credential, or authorization behavior.
- **NOT_RUN — MCP testing:** No live MCP endpoint was tested; none exists. No token-forwarding, SSRF, registration, tool-poisoning, or protocol-negotiation probe was run.
- **NOT_RUN — credentials:** No credential values were read. Environment-variable names, key identifiers, and public verification material named here are references, not disclosures of secret values.
- **NOT_RUN — evidence refresh:** No receipts, CI checks, pins, gates, or PR #4793 were rerun or independently revalidated. The evidence register records estate references, not new test results.

## Provenance

Source: EVOLVE US master plan `workorders/evolve-us-master-plan-20261226.md` (sha256 `a7269401...`), deduped domain-map row 17, adoption #10.

Drafted by `kimi-k3.1-pro` via the local Ollama rail under the owner's full-production directive dated 2026-12-26; reviewed and shipped by the executive-dashboard lane (Mistral Vibe). Change vehicle: one review-gated governance-doc PR containing this documentation only.
