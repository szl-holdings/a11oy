# Public Hub inventory review, November 29

The anonymous collector observed 77 model repositories, 173 datasets, 76 Spaces and 14 native kernels at 22:44:51 UTC. The four new model entries include one gated repository with governed release bindings. The routine refresh stopped before advancing its branch. A separate anonymous check found its 340-entry candidate current. [Collector attempt 4](https://github.com/szl-holdings/a11oy/actions/runs/46311961798/attempts/4)

| Added public metadata row | Pinned revision | Five anonymous pinned README reads | Provider mapping |
| --- | --- | --- | --- |
| SZL-Forge-1.5B-ReceiptAgent | 805d6c0eeee09a0bd92062a4f8621a9a2f933de7 | HTTP 401 | Empty |
| SZL-Khipu-1.5B | 2fd160d1a0d9b66d1bacb9baeb1c0dd21f9dea81 | HTTP 200 | Empty |
| anatomy-tutor-r1 | ca946c05b13424f0e1cac398a8997fe6c3e9d76a | HTTP 200 | Empty |
| brain-navigator-r2 | 6eac44567bfa13bd646c55a3255ac4ebdea2c9cf | HTTP 200 | Empty |

The existing ReceiptAgent qualification evaluates fa73dc1b. The artifact reconciliation validates byte equivalence to 2e62cb5f. Its explicit promotion and deployment authorizations are false. The newly listed SHA is a third revision. Approving its governed inventory binding requires a source owner to reconcile its inference-bearing artifacts to the qualified revision or record a new disposition. Public metadata and the restricted README supply no such byte comparison. The restored Qwen 0.8B ReceiptAgent belongs to a different repository and this decision concerns the Forge 1.5B repository. [Existing reconciliation](../../model_release/receipt-agent/reconciliation/receipt-agent-artifact-reconciliation.v1.json)

The attached evidence includes four proposed observational support rows. Each records the exact Hub revision, advertised artifact paths and an independently queried, empty provider mapping. Three previously unmatched discussion records can be associated with their original repository IDs. The unchanged source validator accepted an in-memory 77-row catalog and its exact membership against the collector candidate. All 73 existing rows retained their original bytes in the canonical JSON representation. The tested candidate carries the original authorization flags.

The rolling refresh PR remains bound to an earlier 336-entry inventory. The owner can use the proposed rows and exact-release decision together in a separately reviewed source update. This review records observations and preserves all current canonical source, release, and inference policy files. [Rolling inventory PR](https://github.com/szl-holdings/a11oy/pull/4014)
