<!--
SPDX-License-Identifier: Apache-2.0
-->

# Verify an a11oy receipt

Last checked: 2026-12-14 (ET). Read-only checks only; nothing here was signed or minted by the check.

## What this page does and does not claim

- It shows how to check a DSSE receipt envelope against a **key you name explicitly**.
- It does **not** publish a verified sample receipt. See [Current status](#current-status).
- Trust is by explicit key id only. A signature under an unknown key id is **rejected**.
  There is no unknown-key fallback (decided in killinchu #685 and a11oy #4353).

## 1. Get the published key and its key id

```bash
curl -fsS https://a-11-oy.com/cosign.pub -o cosign.pub
# key id = SHA-256 of the stripped ASCII PEM text
printf '%s' "$(cat cosign.pub)" | sha256sum
```

As observed on 2026-12-14 this prints `ebba987b7b7809b73441d6a162066866fc4f83b926f01d4179ac0258c8b64e59`,
which matches `public_key_fingerprint` in `GET /api/a11oy/v1/signing-status`.

## 2. Verify an envelope offline (needs `python3` + `cryptography`)

```bash
python3 scripts/verify_dsse_receipt.py envelope.json \
  --key-id ebba987b7b7809b73441d6a162066866fc4f83b926f01d4179ac0258c8b64e59 \
  --pubkey cosign.pub
# exit 0 = VERIFIED, 1 = NOT VERIFIED, 2 = bad input
```

The script refuses a key filed under a key id it does not hash to, and rejects any
signature whose key id is not in the map you gave it. For several keys use
`--keymap keymap.json` (`{"<key id>": "path/to/public.pem"}`).

Prove the verifier itself works, with a throwaway key (not an a11oy receipt):

```bash
python3 scripts/verify_dsse_receipt.py --self-test
```

## 3. The same check with only `openssl`, `jq`, `python3`

```bash
jq -r '.signatures[0].sig' envelope.json | base64 -d > sig.bin
python3 - <<'PY'
import json, base64
e = json.load(open("envelope.json"))
body = base64.b64decode(e["payload"]); t = e["payloadType"].encode()
open("pae.bin", "wb").write(b"DSSEv1 %d %s %d %s" % (len(t), t, len(body), body))
PY
openssl dgst -sha256 -verify cosign.pub -signature sig.bin pae.bin   # prints: Verified OK
```

Confirm `jq -r '.signatures[0].keyid' envelope.json` equals the key id from step 1 before you
trust the result. `cosign verify-blob` is not used here: these are DSSE envelopes, and the
signature is over the DSSE pre-authentication encoding, not the raw payload.

## 4. The ledger's `chain_verified`

`GET /api/a11oy/v1/ledger` now returns `structure_verified` and `chain_verified` as real
booleans (never `null`), plus `chain_verification`, `chain_scope`, `chain_failures`.

`chain_verified` is `true` only if, for the returned window (at most 32 nodes):

1. the window is not empty;
2. every node digest recomputes from its own signed payload and parent link;
3. every index is a non-negative integer (booleans and other types are rejected), indexes are
   consecutive, and each parent is the previous returned node;
4. every node is signed and every signature verifies under an explicit key id in the
   deployment's trusted keyring;
5. a node that exposes a "keyid" carries the same keyid as the signature in its signed envelope.

It covers the returned window only (`chain_scope: RETURNED_WINDOW_ONLY`). It does not certify
older history. An empty window is `false` (`NO_RECEIPTS_TO_VERIFY`), not a vacuous pass.

## Current status

| Item | Observed 2026-12-14 |
|---|---|
| Published key `/cosign.pub` | key id `ebba987b7b78...` (matches `signing-status`) |
| Key id on the 32 ledger receipts | `9926bf69b799ea66...` (a different key) |
| Is `9926bf69...` trusted by the live verifier? | No: `POST /api/a11oy/v1/verify/receipt` answers `unexpected keyid` |
| Signed envelope of a ledger receipt on a public GET route | None found. The ledger lists digests only; `/khipu/{hash}` was not retrievable |
| Verified sample receipt published | **No.** None can be published as verified until a receipt signed under the published key is available |

So the ledger receipts cannot be verified against the published `cosign.pub` today, and this
page does not say they can. Publishing a sample needs an operator to export an existing signed
node envelope signed under a key id that appears in a key map published alongside it.
