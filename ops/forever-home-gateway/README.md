<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# forever-home loopback model gateway (PROPOSAL)

**Status: PROPOSAL. The deployment is MODELED (design only).** This directory is
source only. This repository does not install, enable, start or deploy any of it,
and none of it has run on forever-home. It serves no Space route and is not copied
into the HF image, so it has no Dockerfile `COPY` line. Layers: `services` (the
gateway) and `provenance` (its signed receipt chain).

It generalizes [`ops/vm-model-gateway`](../vm-model-gateway/README.md) from one VM
alias behind an SSH tunnel to two pinned GGUF aliases, each served by its own
loopback `llama-server` on forever-home. The strict JSON parsing, request and
response limits, upstream watchdog, response cap, HTTP handler and DSSE
intent/outcome chain are reused from that gateway. Copied blocks are marked in
the source, and `test_forever_home_startup.py` fails if any of them drifts from
`ops/vm-model-gateway/gateway.py`.

It is not an A11oy execution authority, a held-out evaluation, a claim of model
quality, or production acceptance.

## Contract

- `GET /health` is a minimal, unauthenticated, **unsigned** local readback:
  `status`, `evidence_class: DECLARED`, a random per-process `instance_id` and the
  ingress label of the listener that answered. It never probes an upstream or
  writes a receipt.
- `GET /v1/models` requires `Authorization: Bearer <gateway bearer>`. For each
  alias it reads that alias's upstream `/v1/models` and lists the alias only when
  the upstream reports exactly one model whose `id` is the alias, and the pinned
  file is unchanged since the start-time rehash. With no alias confirmed it
  returns 503. It never signs.
- `POST /v1/chat/completions` requires the same bearer. It accepts only the two
  aliases, text `system`/`user`/`assistant` messages (1-16, each 1-16000
  characters), `stream: false`, `max_tokens` 1-2048, `temperature` 0-2, an
  optional integer `seed` and optional `response_format: {"type": "json_object"}`.
  Duplicate JSON keys, nonfinite numbers, unknown fields, tools, duplicate
  `Content-Length`, chunked bodies and bodies over 64 KiB are refused before any
  upstream contact. Client headers are never forwarded.
- No other route exists: no `/api/*`, no `/slots`, no legacy completions.
- One request at a time across both listeners and both aliases. Immediately
  before dispatch the alias's `/slots` must report every slot idle. There is no
  retry and no fallback: a failing alias never reaches the other upstream.
- Upstream HTTP is plain text to `127.0.0.1` only; no host is configurable.
  Redirects are not followed. Each POST has a 30-second total watchdog and every
  response a 2 MiB cap, as in vm-model-gateway (5 seconds for each GET).
- A response is returned only for one assistant choice whose `model` is the exact
  alias, with `finish_reason: "stop"`, non-blank content and 1..`max_tokens`
  completion tokens. These are the checks
  `a11oy_code_orchestrator._checked_forge_text` applies, so a
  `VALIDATED_RESPONSE` receipt here means that client can accept the answer too.
  The vm gateway's 1024-token limit is raised to 2048 for the same reason.

## Model pins

| Alias | Hugging Face source (repo@revision/file) | Bytes | SHA-256 |
|---|---|---|---|
| `khipu:latest` | `SZLHOLDINGS/SZL-Khipu-1.5B-GGUF@67d60ec577730747055491640cfb91fc4a4b5d25/SZL-Khipu-1.5B-Q4_K_M.gguf` | 986047904 | `13c1a1993063e1dff92f7413ccf48eaca6d48efc8801ae9af35961ae3396623a` |
| `receiptagent:latest` | `SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent-GGUF@5f6a439a67c3eac250b90a21238892405f47c94c/SZL-Forge-1.5B-ReceiptAgent-Q4_K_M.gguf` | 986048416 | `5b890429a4059e78fc52831a2cdedb52667f27f9c2d433804050c9ff7b8da252` |

On 2026-12-28 both rows matched the Hugging Face `paths-info` LFS metadata
(`size` and `lfs.oid`) at those exact revisions. That is Hub-reported metadata;
the files were not downloaded or hashed for this change. **Enforcement is the
start-time rehash:** before listening, the gateway reads each configured file
(final path component not a symlink), and refuses to start on any size or
SHA-256 mismatch or if the file changes while it is read. While serving, a cheap
`stat` comparison (device, inode, size, mtime) removes an alias whose file was
replaced or rewritten; it cannot detect a same-inode rewrite with a reset mtime.

The gateway does **not** attest which file a `llama-server` process loaded.
Responses carry `served_weights_binding: NOT_ATTESTED` and
`evidence_class: DECLARED` for the alias-to-weights binding.

## Upstreams

Run one `llama-server` per alias, bound to `127.0.0.1` on that alias's configured
port, started with `--alias <alias>` so its `/v1/models` reports exactly that
alias, with the slots monitoring endpoint enabled, and with a context window that
holds the prompt plus up to 2048 completion tokens. The flag and endpoint names
come from the llama.cpp server documentation, and the `/slots`, `/v1/models` and
completion shapes are the ones ops/vm-model-gateway expects from `llama-server`;
none of this is **verified against the build on forever-home**. This gateway does
not start, stop or supervise `llama-server`.

Ollama in local-only mode is **not implemented** here: it has no `/slots`
idleness readback, and its catalog lists every local model, so the single-model
identity check does not apply.

## Ingress listeners

The gateway binds one loopback listener per ingress, both inside one process so
they share the single inference lock and one receipt chain:

- `cloudflare_access` is the origin for `cloudflared`, behind the Cloudflare Access
  application that the Space reaches. It refuses (400) any request carrying a
  header whose name starts with `Tailscale-`.
- `tailscale` is the origin for `tailscale serve`. It refuses (400) any request
  carrying a header whose name starts with `Cf-`.

Ingress labels are recorded in receipts but are **not authentication**: any
local process can connect to either loopback port. The bearer is the
authentication. The gateway does not verify the Access JWT
(`Cf-Access-Jwt-Assertion`); `cloudflared` can be configured to validate it
before forwarding, which this proposal neither configures nor verifies. Whether
`cloudflared` forwards the client's `Content-Length` unchanged (rather than a
chunked body, which the gateway refuses) is UNKNOWN until an operator smoke test.

## Configuration

One non-secret JSON file, passed with `--config`. Exactly these fields are
accepted: both listener ports, one `port` and absolute `gguf_path` per alias
(the file name must equal the pinned file name), and an absolute `receipts_dir`.
Ports are integers 1024-65535 and all four must differ. Duplicate or unknown keys,
hosts, relative or non-normalized paths and files over 4 KiB refuse startup. The
values below are an **EXAMPLE**, not measured-free ports on forever-home:

<!-- example-config -->
```json
{
  "schema": "szl.forever-home-gateway-config/v1",
  "listeners": {"cloudflare_access": 18400, "tailscale": 18401},
  "upstreams": {
    "khipu:latest": {"port": 18410, "gguf_path": "/srv/szl-models/SZL-Khipu-1.5B-Q4_K_M.gguf"},
    "receiptagent:latest": {"port": 18411, "gguf_path": "/srv/szl-models/SZL-Forge-1.5B-ReceiptAgent-Q4_K_M.gguf"}
  },
  "receipts_dir": "/var/lib/szl-forever-home-gateway"
}
```

## Credentials and receipts

Secrets arrive only through systemd `LoadCredential=` (systemd 247 or newer):
`gateway-bearer` and `gateway-signing-key.pem`, sourced from root-owned `0600`
files under `/etc/szl/forever-home-gateway/credentials/`. The gateway reads them
from `$CREDENTIALS_DIRECTORY` (no symlinks, bounded size). The bearer must be
32-4096 characters from the same set the A11oy client accepts for
`A11OY_MODEL_API_KEY`. The signer must be a P-256 PKCS#8 PEM.

Startup refuses if any signer variable (`SZL_COSIGN_PRIVATE_PEM` and the other
names `szl_dsse` or `a11oy_signing_key` read) is already in the environment, so
there is no `Environment=` path for a secret. The canonical `szl_dsse` signer
reads its key from the process environment, so the gateway copies the credential
PEM there in-process and then checks that the active signer is that key. The
gateway starts no child process. No secret belongs on a command line, in an env
file, in this repository or in a log; the gateway logs nothing.

Use a dedicated key for this gateway, not the Space signer. Each inference writes
a DSSE P-256 **intent** receipt (fsync of the file and its directory) before
dispatch and an **outcome** receipt after, hash-chained in `receipts_dir`
(`szl.forever-home-gateway-receipt/v1`). A failed intent or outcome write latches
inference off until restart. GETs never sign. At start the gateway verifies every
envelope, one linear chain, intent/outcome pairing per `request_id`, and that each
envelope verifies under this gateway's own key, so rotating the key means
starting a new receipts directory and archiving the old one. An incomplete tail
refuses startup. So does a receipt written without its chain-head update (an
interrupted write): the directory then needs an operator's inspection, and
nothing repairs it automatically. On `SIGTERM` the listeners close first and the
process waits up to 40 seconds for an admitted request to seal its outcome.
Receipts carry `key_trust: REPO_DECLARED`: a local audit signature with no
out-of-band pin and no independent witness.

Startup order: refuse secret environment, strict config, credentials, signer
identity, rehash both GGUF files, receipts directory and chain, then bind both
listeners. An occupied port refuses startup; no existing listener is adopted.

## systemd unit

`forever-home-gateway.service` runs `python3 -I -B` on a source copy under
`/opt/szl/forever-home-gateway/source/` (`forever_home_gateway.py`,
`forever_home_config.py`, `szl_dsse.py` and `szl_content_address.py` at their
repository paths) as a
dedicated `szl-fh-gateway` user, with `Restart=no`, `StateDirectory=` mode `0700`,
`NoNewPrivileges`, an empty capability set, `ProtectSystem=strict`, a system-call
filter, `MemoryDenyWriteExecute=yes`, and `IPAddressDeny=any` plus
`IPAddressAllow=localhost`. It needs the `python3-cryptography` package.
**The unit is untested on forever-home.** The offline suite was run locally under
the kernel's `prctl(PR_SET_MDWE)` write-or-execute restriction (Python 3.13,
`cryptography` 50); the host's Python and `cryptography` versions are unknown.

## Host preflight (read-only)

```bash
sudo python3 -I -B ops/forever-home-gateway/forever_home_preflight.py \
  --config /etc/szl/forever-home-gateway/config.json \
  --output /root/forever-home-gateway-preflight-UNIQUE-UTC.json
```

Run it from a reviewed checkout: it compares the installed unit and source copy
with the files of the checkout it runs from. It parses the config, rehashes both
GGUF files (`--skip-rehash` leaves a HOLD), checks model, receipts and credential
**metadata only** (it never opens a credential file), reads `/proc/net/tcp` and
`/proc/net/tcp6` to require every gateway and upstream port to listen on loopback
only, and reads four `systemctl show` properties. It never starts, stops or
enables a unit, binds a port or calls a model. Exit 0 is `STRUCTURAL_ONLY` (never
execution or production authority), 2 is `HOLD` with fixed reason codes, 3 is
`UNAVAILABLE`. `--output` must be a new file outside the checkout.

## A11oy client contract

The Space would point `A11OY_BRAIN_URL` at `https://<Access-protected host>/v1`,
with `A11OY_MODEL_CF_ACCESS_ORIGIN`, `A11OY_MODEL_CF_ACCESS_CLIENT_ID`,
`A11OY_MODEL_CF_ACCESS_CLIENT_SECRET` and `A11OY_MODEL_API_KEY` (this gateway's
bearer). `szl_model_access.model_access_catalog_request` then reads
`/v1/models` with the Access pair and the bearer, and
`a11oy_code_orchestrator._protected_forge_complete` posts `/v1/chat/completions`
with `model`, `messages`, `stream: false`, `max_tokens` and `temperature`,
following no redirect. Only `ReceiptAgent-v1` (`receiptagent:latest`) and
`BrainNavigator-v1` (`khipu:latest`) are served. Profiles that default to
`szl1:latest` stay refused with `MODEL_TAG_MISSING`; they are never relabelled.

The client reads the catalog with a 2-second timeout and the completion with 30
seconds; the gateway allows the upstream 5 and 30 seconds. A completion near 30
seconds can be sealed `VALIDATED_RESPONSE` here after the client stopped waiting.

## Tests

```bash
python -B -m unittest discover -s ops/forever-home-gateway -p 'test_*.py' -v
```

The suites use two loopback fake upstreams and a P-256 key generated inside the
test. They contact no model, GPU, tunnel or host outside `127.0.0.1`.

## Honest status

- **MODELED:** the deployment as a whole: directory layout, ports, unit
  hardening, `cloudflared` and `tailscale serve` wiring. Nothing was installed
  or run on forever-home.
- **Checked for this change (local, not on forever-home):** the offline suites
  above, and the Hugging Face LFS metadata match of both pins on 2026-12-28.
- **Not claimed:** that any `llama-server` serves the pinned bytes; forever-home
  host identity; Cloudflare Access or Tailscale configuration; Access JWT
  validation; upstream access control between local processes; model quality or
  held-out evaluation; energy or joule figures; restart or availability
  behavior; execution authority; production acceptance.
- **ROADMAP (not implemented):** an Ollama local-only upstream, Access JWT
  verification at the origin, served-weights attestation, an installation
  receipt binding the copied source to a reviewed revision, and readiness
  notification to systemd.

## Prior art

DSSE envelopes and PAE follow the Secure Systems Lab
[DSSE protocol](https://github.com/secure-systems-lab/dsse), through the repo's
`szl_dsse`. Secret delivery uses systemd
[credentials](https://systemd.io/CREDENTIALS/). The upstream is the llama.cpp
[`llama-server`](https://github.com/ggml-org/llama.cpp/tree/master/tools/server).
Ingress identity headers are Cloudflare Access's and Tailscale Serve's. None of
these are SZL work.
