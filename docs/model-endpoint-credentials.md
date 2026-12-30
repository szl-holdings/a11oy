<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Model endpoint credentials

The code engine selects one configured OpenAI-compatible endpoint from
`A11OY_BRAIN_URL`, `A11OY_MODEL_BASE_URL`, or `HF_ROUTER_BASE`, in that order.
Its default is `https://router.huggingface.co/v1`.

| Destination | Authorization |
| --- | --- |
| Exact `https://router.huggingface.co` origin, absent port or port 443 | Existing detected Hugging Face token |
| A custom HTTPS endpoint | Only `A11OY_MODEL_API_KEY`, when explicitly configured |
| A custom endpoint with `A11OY_MODEL_API_KEY` absent | No Authorization header |

Custom endpoints never receive an inherited Hugging Face token. A lookalike
hostname is a custom endpoint. Blank or malformed configured credentials refuse
dispatch instead of silently becoming anonymous. Credentials must be at most
4096 ASCII bearer-token characters: letters, digits, `-`, `.`, `_`, `~`, `+`,
`/`, with optional trailing `=` padding. Do not put credentials in endpoint URLs.

Both HTTP clients reject redirects, including same-origin redirects. Resolve a
provider's final endpoint explicitly. A rejected credential or redirect is a
terminal result in the legacy client; it is not retried against the roster.
Error results do not include transport exception text or credential values.

The strict bounded transport retains its HTTPS port 443, fixed model, usage
accounting, resource budget, and no-retry requirements. Legacy anonymous HTTP
services remain supported. Sending a bearer credential over HTTP is refused.
This document does not authorize a network request or configure a provider.

For a custom authenticated provider, set its final HTTPS base URL and a separate
`A11OY_MODEL_API_KEY` through the runtime's secret manager. An existing custom
endpoint that previously relied on the inherited HF token must receive its own
dedicated credential before activation. Do not commit secret values or include
them in receipts. No runtime secrets are changed by this source patch.

Endpoint configuration and a declared GPU label do not establish runtime
availability, local execution, hardware identity, or model qualification.
Downstream engine copies must include their reviewed runtime dependency closure.
Historical shared payloads do not establish current source or deployed parity.

## Optional Cloudflare Access for the bounded model client

The services-layer `szl_model_access.py` helper supports a separately provisioned
model Access application using these server-side names:

| Setting | Kind | Contract |
| --- | --- | --- |
| `A11OY_MODEL_CF_ACCESS_ORIGIN` | Variable | One exact HTTPS origin on port 443; no user information, query, fragment or non-root path |
| `A11OY_MODEL_CF_ACCESS_CLIENT_ID` | Secret | Dedicated model service-token Client ID |
| `A11OY_MODEL_CF_ACCESS_CLIENT_SECRET` | Secret | Its paired Client Secret |

The client sends `CF-Access-Client-Id` and `CF-Access-Client-Secret` alongside the
existing `Authorization` bearer when `A11OY_MODEL_API_KEY` is configured. It never
uses meter credentials, a browser cookie, an inherited HF token, or the legacy
sovereign gateway keys for this protected code-endpoint contract. Both legacy
hexadecimal and newer `cfast_` Access secrets fit the accepted header alphabet;
local format validation does not establish that Cloudflare accepts a credential.

All three Access settings absent preserves the existing clients. Any one present
requires complete valid configuration and an exact destination-origin match.
An invalid or mismatched setting refuses dispatch before networking. This also
prevents stale Access configuration from falling back to the official HF origin.
With Access enabled, ordinary code-engine calls use the existing strict transport:
one selected model, one request, a 30-second bound, the requested output budget,
response identity validation, and no redirects. A caller must select a model or
configure a valid `A11OY_MODEL_ID`; the legacy retry roster is not used.

The shared engine delegates this optional contract to the canonical application's
existing `szl_router_client.py` companion. When every Access setting is absent,
that delegation is not imported or called. A shared engine copy without the
companion or its Access entry point returns `MODEL_ACCESS_CLIENT_UNAVAILABLE`
before dispatch if any Access setting is present, including an empty value.
The canonical helper, strict companion and their runtime dependencies are not
added to sibling applications by the shared-source update.
Protected failures deny governed turns without a local answer, code substitute
or sandbox dispatch. The chat route retains the fixed refusal code; its public
backend and model descriptions omit unvalidated protected endpoint URLs.

The registry observes one authenticated `/v1/models` GET for the explicitly
selected `A11OY_BRAIN_URL` or `A11OY_MODEL_BASE_URL`. It uses the same dedicated
model bearer, rejects redirects, and performs no generation or signing. Other
explicit registry targets are refused while this contract is enabled. Catalog
reachability does not establish inference, ownership, or production acceptance.
The registry's legacy generation method refuses this protected contract.

## Protected Forge profiles and Second Brain

With any model Access setting present, Forge profile status reads the same
protected catalog. Set `A11OY_BRAIN_URL` to the HTTPS origin or its `/v1`
base. The `A11OY_MODEL_BASE_URL` alias is used when the primary name is absent.
The configured Access origin must remain a bare origin. Missing or malformed
configuration stops the request before any network call.

A profile turn binds one catalog GET and at most one non-streaming
`/v1/chat/completions` POST to the same validated URL origin and credentials.
The catalog must contain the exact configured tag. The completion must identify
that same tag and supply one complete assistant message with valid output usage
within the requested budget. A denial, redirect, timeout, malformed response or
identity mismatch ends the turn without a retry or provider substitution.

Access credentials never go to native Ollama metadata routes. The artifact
therefore stays unbound. A successful catalog read does not enable legacy GPU
routing or streaming. Non-profile requests follow their separate router
configuration. Energy, hardware, retrieval, citation, signing and promotion
checks remain independent. The VM Bonsai gateway has no native embedding
interface and does not accept streaming requests.

Deployment and configuration remain separate work. Before activation, the
configuration owner must verify the Access application's hostname/path and
Service Auth policy, the designated token's authority and validity, and secure
provisioning. Preserve the gateway's separate bearer authentication. The
qualification owner must retain an authorized bounded inference outcome and the
existing independently admitted execution evidence for the final source and boot.
This source change provisions no credentials and claims no live qualification.

Cloudflare's [service-token contract](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/)
documents the two headers and Service Auth policy. The two-header mode preserves
the model gateway's independent `Authorization` header.

## Separate energy operator anchor

The energy operator may use a second Cloudflare Access application for the
always-on node. Leave all three settings absent to keep the existing behavior.
This does not change the code engine's single-origin credential contract.

| Setting | Kind | Meaning |
| --- | --- | --- |
| `A11OY_OMEN_CF_ACCESS_ORIGIN` | Variable | Bare HTTPS origin for the anchor, port 443 |
| `A11OY_OMEN_CF_ACCESS_CLIENT_ID` | Secret | Dedicated anchor service token ID |
| `A11OY_OMEN_CF_ACCESS_CLIENT_SECRET` | Secret | Matching dedicated secret |

Use an explicit `A11OY_OMEN_BASE_URL` or its existing energy alias. It must
match the anchor origin and may end in `/v1`. Confirm the anchor's Service Auth
policy and the allowed paths before provisioning. The operator uses the pair
only for the configured catalog probe, chat completion and native embedding
routes. The GPU bearer remains separate. Keep the gateway and anchor origins
distinct and use different credentials. A partial pair or mismatched origin
blocks the anchor request. Remove the three optional settings together during
a coordinated handover to roll back. Do not copy the gateway pair to the anchor.

The operator status field `dispatch_failures` lists the most recent unresolved
failure per public node and operation in the current process. Each row contains
a fixed reason, job kind and UTC observation time. A successful response clears
only the matching operation. A failure can predate a subsequent probe, so
compare timestamps and check the measurement window separately. A 404 can
mean a missing route or model. Verify the provider's catalog and API support
before changing routing. No model, URL, prompt, exception body or credential
is included in these rows.

## Catalog checks for energy sweeps

When the primary node uses the shared `A11OY_MODEL_BASE_URL` or the OMEN
anchor uses its dedicated Cloudflare Access settings, each sweep reads the
gateway's `/models` response once. Only exact configured IDs can
proceed to chat or native embedding. The same check covers additional
corpus embedding batches. A missing model never selects a replacement.
The standalone native node defaults and the private Blackwell worker
keep their existing transport contracts.

When readiness probes a catalog-gated node, its `lung_probe` row reports
`configured_generate_advertised` and `configured_embed_advertised` from that
single GET. Both fields are omitted if the catalog could not be parsed or
the probe failed. Check the row's `observed_at` because readiness stops at
the first reachable node. These booleans compare the node's configured model
IDs without disclosing them or starting a job.

Inspect `catalog_blocks` on the energy operator status for skipped work.
`model_not_advertised` means an exact ID was absent from a valid listing.
`catalog_unavailable` means the transport answered without a usable inventory.
A failed transport appears in `lung_probe`. A sweep with a missing capability
keeps that node degraded. A later valid listing can clear a catalog block,
but only a successful job can clear a matching `dispatch_failures` row.

The list is scoped to one sweep and limited to 64 KiB. Check the serving
contract separately. An advertised model does not guarantee a native
embedding route, an authorized inference result, or a measured GPU window.

The unattended worker excludes the public metered inference gateway before
opening a connection. This also clears any model inventory supplied by an
earlier probe. In a blocked sweep with no computing GPU, the Frontier
manifest and page show this exclusion separately from network errors.
They report skipped generation and embedding by operation and reason only.
The last observations cannot establish freshness or override verified work
on another node. Inspect operator status for timestamps and previous requests.
