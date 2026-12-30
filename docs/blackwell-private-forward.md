<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Private Blackwell inventory and inference evidence

The logical node ID is `blackwell-primary`. Registration is off by default.
Use it only in a process with a dedicated, authenticated private forward to
the approved chat server. The forward must exist in that process's network
namespace. A forward on a separate control host is insufficient.

## Enrollment

1. Verify the SSH peer against the operator's host key and confirm which
   model service owns the GPU process. Keep listeners on loopback. Leave the
   node disabled on a deployment that cannot reach that forward.
2. Set all three process inputs through the deployment's reviewed configuration.
   `A11OY_BLACKWELL_FORWARD_PORT` is the unprivileged loopback port.
   `A11OY_BLACKWELL_MODEL_ID` is the exact single model ID from
   `GET /v1/models`. `A11OY_BLACKWELL_MODEL_SHA256` is the approved lowercase
   SHA-256 digest used by the attester. The inventory checks the model ID.
   It cannot verify the weights, ownership or execution.
3. For a split GGUF, verify all shards on the serving host before admitting
   the model. With Python 3.11 or newer, run
   `python3 tools/mint_pool_receipt.py verify-split-model --first "$FIRST_SHARD" --expected "$APPROVED_MANIFEST_SHA256"`.
   The manifest digest is SHA-256 of ordered ASCII lines, each containing
   the lowercase shard SHA-256, two spaces, the basename and LF. Source the
   expected digest independently from an approved artifact manifest.
   The file check is unsigned and makes no inference claim.
4. Configure an independent P-256 attester through the existing
   `A11OY_POOL_RECEIPT_TRUST_ROOTS` contract. Restrict its node list to
   `["blackwell-primary"]`. Keep the private key with the attester.
   The generic legacy key and shared node keys cannot qualify this node.
   Review the public pin and the model digest through the existing trust process.
5. Verify the bounded probe over the actual authenticated serving route.
   The built-in Ollama minter requires `/api/tags` with the exact served
   digest. A llama.cpp-only endpoint needs a serving-path attester with
   verified model evidence. An operator pin alone cannot substitute for
   reading the served artifact. Never send a gateway bearer to a bare model
   listener. Only set `serving` for a probe through the deployed serving path.

## Check an occupied host without generating tokens

Use the same independent pin and exact first-shard path as in enrollment.
Run the following command on the listener host during an acceptable I/O window.

```sh
python3 tools/mint_pool_receipt.py check-split-inventory \
  --first "$FIRST_SHARD" --expected "$APPROVED_MANIFEST_SHA256" \
  --port "$LOCAL_LLAMA_PORT" --model "$EXACT_MODEL_ID"
```

It reads the model inventory and listener properties before and after hashing
the complete shard set once. A conflicting shard count or extra numbered part
for that prefix fails verification. Keep separate releases in separate directories.
It performs no chat, signing or upload. Success means the files matched the
supplied pin and the listener reported the expected path and ID at both checks.
This cannot prove the source of the pin, GPU residency or serving authorization.

The private pool, energy operator and standalone split-file check require
one exact ID. Aliases must be absent, empty or contain only that same ID.
When [llama.cpp](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server-context.cpp)
returns both `data` and `models`, the companion list must contain one entry
whose `name` and `model` agree with `data[0].id`. The check rejects null
model metadata and any explicit router status other than a loaded model
without failure or eviction. A minimal single-ID response remains supported.
This check never requests a load or treats an advertised ID as proof of inference. The energy operator checks inventory
again after the closing counter sample. A model change or a reply containing
a refusal or a tool or function call prevents recording a successful job.

## Check the split GGUF on the serving host

Run this one-shot diagnostic on the host that owns the dedicated llama.cpp
listener. Supply the absolute first-shard path reported by the listener and
the independently reviewed manifest digest described above. It reads every
shard twice, so allow for disk traffic and use a quiet interval.

```sh
python3 tools/mint_pool_receipt.py probe-split-model \
  --first "$FIRST_SHARD" --expected "$APPROVED_MANIFEST_SHA256" \
  --port "$LOCAL_LLAMA_PORT" --model "$EXACT_MODEL_ID"
```

The probe checks the single advertised model and the local path and alias
from `/props` around each hash pass and the bounded chat request. It uses
loopback only. It never reads a key, forwards a bearer, signs or uploads.
Exit zero records a local completion and two matching file observations.
This cannot prove which bytes were resident in GPU memory or qualify the
deployed route. Keep the independent serving attester and trust requirements
above. If the server lacks these metadata routes, leave this check unverified.

## Verification and rollback

Inspect `/api/a11oy/v1/compute-pool/v1` after the cache refresh.
A reachable model inventory without an accepted receipt must remain
`REACHABLE` with `ready=false`. A mismatched inventory must be unreachable.
A valid receipt must match the model ID, digest, node and execution bounds
within the freshness window. Verify the sovereign inference join in #4738
before relying on the aggregate tile. Check the separate energy, storage,
source and release gates before promotion.

The generic minter now requires a single complete assistant answer of
`READY`, reported prompt and completion token counts inside the configured
bounds, the exact requested model and a positive latency within the timeout.
The inventory and receipt parsers reject duplicate JSON names, non-standard
constants and non-UTF-8 wire data.
Treat an incompatible gateway as a failed check. No receipt is sent on failure.

To withdraw this inventory entry, remove the three process inputs through
the deployment's configuration workflow and verify its absence after refresh.
Do not delete old receipts or stop existing model owners.
