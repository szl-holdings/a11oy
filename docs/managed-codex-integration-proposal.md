<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Managed Codex integration: blocked design

Status: **MODELED / UNAVAILABLE**. This document creates no route, provider call,
credential, receipt, deployment, or execution authority. Source reviewed at
`93be8b23374b85057f6138c20cf4e4b2b91ae46b`; recheck main before implementation.
Independent review and real endpoint evidence are outstanding.

The branch also contains an isolated, internal transport adapter in the services
layer, `szl_managed_agents_transport.py`. Its admission verifier always denies,
so it cannot call the provider unless that code is explicitly replaced in a
future integration. Tests substitute a verifier and an HTTPS connection only.
No route imports the adapter, and it is not added to the runtime image. It
returns no provider session ID; recovery and ownership binding remain unbuilt.
Socket timeout bounds individual blocking operations, not the remote turn or a
hard overall deadline. Provider spend control is best effort. The caller supplies
a fresh, non-sensitive canonical UUIDv4 request ID; the adapter sends it as
`metadata.request_id` and binds it into the admission digest. Format validation
does not establish uniqueness, randomness or owner authorization.

## Goal and boundary

Give an authenticated operator a bounded, text-only managed Codex session.
The intended provider is OpenAI's [Agents API create-session endpoint](https://developers.openai.com/api/reference/resources/beta/subresources/agents/subresources/sessions/methods/create),
`POST https://api.openai.com/v1/agents/sessions` with
`OpenAI-Beta: agents=v1`. The provider credential stays server-side.
Start with an inline, operator-approved model and instructions, initial input,
`environment: {"type":"none"}`, an explicitly empty tool list, disabled
multi-agent delegation, and a positive `spend_control.limit`. No stored agent,
MCP, function tools, virtual shell, plugin, attachments, hosted or self-hosted
environment, arbitrary URL, provider key supplied by a client, or extra turns.
The [architecture](https://developers.openai.com/api/docs/guides/agents-api/architecture)
says that without an environment the built-in shell, patch tool, workspace
and executor MCPs are unavailable. Confirm the exact supported schema and
no-tool behavior with the actual project before any enablement.

A no-tool answer can propose text or code; it cannot apply it. Treat all
provider output as untrusted. The endpoint creates remote state and starts work:
a disconnected client or timeout does not establish that work stopped. A
transport timeout is not a remote execution deadline.

## Why a live route is blocked

- `szl_operator_auth.exec_permitted` resolves an operator from headers;
  `a11oy_code_runloop._tenant_refusal` enforces its configured tenant. A new
  route must explicitly use both appropriate admission mechanisms before
  reading the body, and must be added to the operator middleware's protected
  route inventory. A shared operator bearer alone is not a per-user identity.
- `szl_second_reader.doctrine_gate` is a file-backed deny-on-error example,
  and its egress gate checks `szl_governance_gateway.classify`. The latter is
  keyword-based and can miss sensitive material. A provider-bound request needs
  the constitution and hard doctrine checks required by repository rules,
  explicit data-release authority and a policy for false negatives; a caller
  asserting PUBLIC is not sufficient evidence of release rights.
- `szl_governance_gateway.route` selects a catalog placement, not permission
  to execute a managed agent. Its `_emit_receipt` catches errors and may return
  `receipt-unavailable`. Treating its result as execution authority or ignoring
  that receipt failure would violate the intended boundary.
- The code-runloop's documented witness can be unsigned; its chain check alone
  does not verify a host signature. The proposed route needs a durable,
  namespace-bound, DSSE-enveloped, hash-chained write receipt with an actual
  verifier and trusted signing identity before provider effects. If the approved
  signer, chain, storage lease or verification is unavailable, return
  UNAVAILABLE and make zero provider calls. Do not equate an unsigned witness
  or demo-key receipt with a verified signature.
- OpenAI describes session spend control as best effort: charges can exceed
  the limit and work can continue if spend cannot be checked. See
  [session budgets](https://developers.openai.com/api/docs/guides/agents-api/sessions/manage#set-a-session-budget).
  A hard money cap cannot be claimed from that field. No verified hard
  per-turn cost or execution-time bound has been established here.

## Proposed admission and lifecycle

1. Authenticate operator and tenant before parsing; reject missing config,
   missing/invalid credentials, namespace mismatch and oversized or malformed
   input. Restrict route ownership to the configured `a11oy` namespace.
2. Require an operator-authorized data classification and release decision,
   validate the exact text sent, and run constitution, doctrine and egress
   checks. Denial, ambiguity, exception or unavailable policy means no call.
3. Atomically reserve a configured conservative maximum exposure, per-tenant
   concurrency slot, request ID and deadline in an approved durable store.
   Establish how provider limits and maximum possible token spend are actually
   bounded before claiming a hard cap. If this cannot be established, keep
   this feature unavailable. Do not accept a client-selected price or model.
4. Persist and verify a signed intent receipt binding namespace, opaque tenant
   digest, request ID, input digest, policy versions and verdicts, configured
   model, reserved budget, deadline and tool/environment profile. Never record
   operator or provider keys. A failed write or verification stops before POST.
5. Send exactly one create request with SDK retries disabled. Pin the target
   origin and use a bounded transport; do not follow redirects with credentials.
   Save the provider session ID as soon as it is known using the same durable
   ownership binding. A lost response may still have created a billable session:
   mark UNKNOWN, retain the reservation, and reconcile by a documented,
   metadata correlation before any retry. The provider documents listing sessions
   with a metadata filter, but newly created sessions can take time to appear;
   an absent match does not prove creation failed. Inspect all matches and saved
   work. The current adapter implements no listing, persistence or reconciliation.
   If uniqueness cannot be proven, require operator reconciliation.
6. On terminal completion, failure, budget event, timeout or disconnect,
   record the observed provider state and an independently verifiable signed
   outcome receipt. A local deadline triggers a documented cancellation request
   if supported; it is not evidence of cancellation. Keep UNKNOWN and reserve
   exposure until a terminal provider state is verified. If the final receipt
   fails, withhold success, retain reconciliation state, and block further work.
7. Only disclose an admitted, bounded final text and honest status to the
   authorized owner. No raw provider errors, API key, hidden reasoning,
   credentials, unrelated tenant IDs or unverified receipt claims. Reads do not
   mint signatures. Retention and deletion need an explicit policy.

The provider API and lifecycle are documented in
[Run and continue sessions](https://developers.openai.com/api/docs/guides/agents-api/sessions)
and [Manage sessions](https://developers.openai.com/api/docs/guides/agents-api/sessions/manage).
Provider request IDs, deduplication, cancellation guarantees, cost bounds,
retention and signing/storage integrations remain to be verified against the
specific project and current API. Do not silently fall back to another provider.

## Acceptance tests before wiring

Run on cloud CPU, using a fake provider for deterministic failure cases and a
separate authorized live project for end-to-end confirmation:

- Invalid/missing operator, tenant, configuration, namespace, input, release
  authorization, doctrine/constitution or sensitivity result: no POST.
- Missing, unsigned, invalid or unavailable signer, receipt chain, durable
  append, lease or verifier: no POST; never label UNSIGNED as signed.
- Tool injection, stored-agent selection, external endpoint and client-supplied
  keys rejected; recorded create body uses none environment, no tools and no
  delegation. A model request to use a tool produces no tool execution.
- Concurrent admission cannot oversubscribe the reserved budget or tenant
  limit. Invalid limits and missing pricing or remote spend state fail closed.
- Timeout before/after provider acceptance, duplicate request IDs, ambiguous
  POST, crash at every persistence boundary, invalid response and final-receipt
  failure leave reconcilable UNKNOWN states without an automatic duplicate POST.
- Cross-tenant session access is denied; credentials and private text do not
  appear in logs, receipts, errors or unauthorized responses.
- Verify signed receipt chain against an external trust root and detect
  tampering; GET paths cause no signing or mutation. Reboot and corrupt-store
  tests fail closed. Test the route and existing demo-critical surfaces.
- A separately authorized real endpoint test demonstrates the documented API,
  actual accepted no-tool configuration, output, usage, receipt verification,
  timeout/cancellation behavior and reconciliation. Passing fake tests does not
  establish provider behavior, spend enforcement, production readiness or
  deployment.

## Design review performed

Source-level self-review identified the following unresolved blockers: hard
cost and remote runtime bounds; atomic pre-call signed receipt and durable
reconciliation; trusted namespace/tenant ownership; and explicit cloud egress
authority. Each is a release gate above. This is not independent review. No
signer, provider, cloud test runner, endpoint test or production configuration
was exercised by this proposal.
