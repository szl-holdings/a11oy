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
   `a28d102ea8fd712723ec0fbd1a862ddf46ac181b, all 12 inference-bearing Git
   blobs equal the qualified revision. A complete walk of both hash-bound trees
   proves that the only repository blob delta is the frozen, non-inference
   change set of 30 paths: 28 added card, banner, manifest, estate-marker, and
   receipt assets plus 2 modified metadata files (`.gitattributes`,
   `README.md`). No inference-bearing path appears in the delta.

This is the second frozen observation of the same qualified revision. The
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

## Re-verification

- 2026-11-30: re-verified offline against the protected main tree (0290630e)
  plus this reconciliation set. `reconcile_artifact_binding.py --check` returned
  0 with state `ARTIFACT_BYTES_RECONCILED_MEASURED_NOT_PROMOTED` and
  reconciliation_sha256
  `628ad51e45c0db61f167f7591438d27b7f4326e7db4af48c1c0101d2abe93da9`
  (byte-identical to the stored record), and `scripts/test_hf_revision_classes.py`
  passed 26/26 with the synthetic gated-row alignment.
