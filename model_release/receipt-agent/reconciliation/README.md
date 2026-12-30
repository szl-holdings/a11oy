# ReceiptAgent artifact-binding reconciliation

This directory preserves one narrow, offline reconciliation of the public
`SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent` candidate. It does not rerun model
inference and does not train, upload, promote, or deploy anything.

The evidence deliberately separates three claims:

1. **Receipt signature validity.** The qualification run verified both
   repository-declared Ed25519 wrappers and their training-to-evaluation chain.
   The key remains repository-declared rather than independently pinned.
2. **Exact qualified artifact binding.** The measured qualification loaded
   revision `fa73dc1bd8eeece727d0b5c1db52448ec0703e8b`, checked raw SHA-256 for
   `model.safetensors` and `adapter/adapter_model.safetensors`, and separately
   checked the original signer's
   `SHA256(UTF8(basename) || raw file bytes)` digest. Those digest domains are
   different by design. The reconciler reconstructs each canonical Git LFS
   pointer from the measured raw SHA-256 and byte count, then verifies its Git
   blob SHA-1 against the frozen qualified/public trees. The frozen raw commit
   objects are hashed back to both declared revisions, and every serialized
   root/subtree is hashed back to the tree identity named by its commit.
3. **Current public-head equivalence.** At observed public head
   `24508316f5884307a8061302fc03f1c6445ea6ea`, all 12 inference-bearing Git
   blobs equal the qualified revision. A complete walk of both hash-bound trees
   proves that the only repository blob delta is the frozen, non-inference
   change set of 31 paths. The 29 added files include cards, banners,
   manifests, a source binding, estate markers and receipt assets.
   Only `.gitattributes` and `README.md` changed among existing files.

The [30 December 2026 observation](https://huggingface.co/SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent/commit/24508316f5884307a8061302fc03f1c6445ea6ea)
adds one file relative to `271875c2751425ed91a1169cf92dadcd079ef9c1`.
The new publication record under `bindings/` identifies a source revision.
It is unsigned and carries no runtime qualification. All 44 previous Git
blobs are unchanged. The original CPU qualification remains pinned.

This is a new frozen observation of the same qualified revision. The
first (2026-07-28) pinned public head
`2e62cb5f8e6a17052da532305a467861094a2109`. The head then accumulated card and
manifest assets and, on 2026-11-26, an unqualified w33d-r16 experimental root
adapter pair (documented by the repository's own `model_receipt.json`: 200
steps, loss 13.9 -> 13.2, never converged) that shadowed PEFT root loading. A
reviewed one-shot custody change (`szl-holdings/szl-forge`
`forge-root-adapter-custody.yml`, run 46324974557) removed exactly those two
root files in a single compare-and-swap commit before this observation, so
the public root again contains no unqualified inference artifact.

The resulting state is
`ARTIFACT_BYTES_RECONCILED_MEASURED_NOT_PROMOTED`. It does not establish hosted
serving, general quality, autonomous safety, independent owner identity, or
promotion readiness. A later public-head revision is not automatically trusted;
the runtime fails closed until a new frozen reconciliation is reviewed.

## Runtime compatibility

The frozen CPU receipt tests the public proposal format. Each of its three
successful proposals uses `decision`, `claim` and endpoint labels. The A11oy
runtime expects `szl.forge-receipt-draft.v1` with admitted evidence IDs and
explicit uncertainty, abstention and tool fields. The regression test passes
those three proposals to the runtime validator and confirms it rejects them.
Keep the original proposals intact. A controller must establish evidence
identity independently before it can accept a draft.

## Offline check

```powershell
python model_release/receipt-agent/reconciliation/reconcile_artifact_binding.py `
  --fixture model_release/receipt-agent/reconciliation/observed-hf-tree-fixture.v1.json `
  --qualification-receipt model_release/receipt-agent/qualification/fa73dc1-cpu-qualification-receipt.json `
  --check model_release/receipt-agent/reconciliation/receipt-agent-artifact-reconciliation.v1.json
```

The check performs no network access. Negative tests mutate the qualification
self-digest, digest-domain vectors, raw artifact identity, signature evidence,
revision commit objects, serialized trees, and inference-bearing Git blobs;
every mutation must refuse.

## Re-verification on December 29, 2026

The Hub and the Git commit both identify `271875c2751425ed91a1169cf92dadcd079ef9c1`.
Only `README.md` changed since `ef4846e52ee8b9a9e4d2014a1339fb14781e54c8`.
The root tree binds that change to blob `acf62b5a2c3ed2a7a185f32153532bf0aeb3e279`.
The six child tree identities are unchanged. This comparison covers all
44 paths. The comparison to the original qualified revision still covers
12 identical inference files and a 30-path metadata delta.

The new reconciliation SHA-256 is
`cca3ab8cfd30eeb3c12067b8f71acbec3a2bbc0341f50bc6423ee7f40cd437dc`.
Keep the original qualification receipt and the separate runtime draft
compatibility requirement in force.

## Re-verification on December 28, 2026

The public repository still contains 44 files. Compared with the previous
reviewed revision `9dbf6240d26b025805c5619bd01e555d94ce4344`, only
`README.md` and `publication.json` changed. The verifier reconstructed the
commit and all seven trees and checked all 12 inference blobs against the
original qualified revision. The new reconciliation SHA-256 is
`a3024102810f6283087ed2adf497450ebead54267314b33c7e26dc5324d8de67`.

The frozen CPU qualification receipt remains unchanged. A later revision
requires another complete comparison. Runtime identity and promotion remain
separate checks.

## November 30 observation

The November 30 public revision differs from the earlier observation at
`a28d102ea8fd712723ec0fbd1a862ddf46ac181b` in one of 44 tracked paths.
Only `publication.json` changed. All 12 inference-bearing blob IDs match the
qualified revision. The stored record has reconciliation SHA-256
`3f8574f3177c6032ef9672ace5362afbcac30ce794726bc048c595ad8d0c0656`.
