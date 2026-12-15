---
title: A11oy
emoji: 🧾
thumbnail: "https://a-11-oy.com/og-card.png"
colorFrom: indigo
colorTo: gray
sdk: docker
source_repo: https://github.com/szl-holdings/a11oy
app_port: 7860
pinned: true
license: apache-2.0
short_description: Governed agent runtime: policy before action, receipts after
tags:
  - governance
  - agentic-ai
  - doctrine-v11
  - a11oy
  - slsa-l1
  - apache-2.0
ecosystem-stage: "operational"
models: [SZLHOLDINGS/SZL-Khipu-1.5B, SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent]
datasets: [SZLHOLDINGS/a11oy-verifiable-corpus, SZLHOLDINGS/szl-lake]
---
# A11oy

Governed agent runtime. A policy admits or refuses each action before it runs, and the result returns with a receipt you can check.

| | |
|---|---|
| **Artifact** | Governed workflow application and source |
| **Status** | Capability-specific checks required; see the live capability endpoint |
| **Organization** | [SZL Holdings](https://huggingface.co/SZLHOLDINGS) · [GitHub](https://github.com/szl-holdings) |

[Open the app](https://a-11-oy.com) · [Capability status](https://a-11-oy.com/api/a11oy/v1/honest) · [Proof registry](https://a11oy.net) · [Source](https://github.com/szl-holdings/a11oy)

## What it does

1. **Admit**: each requested action is checked against policy before execution.
2. **Execute**: admitted actions run; refused actions return the reason.
3. **Receipt**: the outcome is recorded as a content-addressed receipt and, where signing is enabled, signed.

## Related artifacts

- Datasets: [a11oy-verifiable-corpus](https://huggingface.co/datasets/SZLHOLDINGS/a11oy-verifiable-corpus) · [szl-lake](https://huggingface.co/datasets/SZLHOLDINGS/szl-lake)
- Models it references: Khipu 1.5B ([GGUF](https://huggingface.co/SZLHOLDINGS/SZL-Khipu-1.5B-GGUF)), research use only

## Use limits

- A running Space or successful HTTP response does not certify a capability or authorize an action.
- Check current signing, storage and capability evidence before relying on an output.
- Λ uniqueness remains Conjecture 1. The eight locked formulas do not establish general system correctness.

A signature or receipt proves integrity and origin. It does not prove accuracy, safety, performance, compliance or authorization.
