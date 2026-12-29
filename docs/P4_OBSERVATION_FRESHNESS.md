# Finite lifecycle observations

P4 lifecycle reads describe an observation, not durable execution authority. Every asset now carries `observed_at` and `observation_valid_for_ms` (0–15000). The backend captures one clock sample, caps an active authorization's observation by its remaining lifetime, and refuses to report authorization when expiry is missing. List/detail responses use `Cache-Control: no-store, private`.

The page subtracts the entire request duration using a monotonic clock. Missing/invalid metadata, an exhausted budget, a token change, page visibility change, or back-forward restoration removes verification. Expiry produces UNKNOWN states and requires an explicit reload; it does not create a polling job or store credentials. Existing authorization, proof, tenant, migration and GPU gates remain independent. Old page sessions must reload to receive this renderer.

This is a bounded display of observed facts. It is not a replacement for per-operation authorization or a claim that the configured database, GPU lease, deployment baseline or scientific results are production ready.

## Research applied to SZL

- [Google SRE: Canarying Releases](https://sre.google/workbook/canarying-releases/): evaluate a candidate on a limited population and compare version-specific signals. SZL should preserve immutable source identity and a separate real execution canary; a passing source test is not deployment proof.
- [Temporal: Activity Definition](https://docs.temporal.io/activity-definition#idempotency): retries can repeat work; the receiver must enforce idempotency. SZL already has idempotency keys and a transactional outbox. Retain those contracts and test failure recovery before introducing another workflow platform.
- [NVIDIA Nemotron 0.2.0: Model Evaluation](https://docs.nvidia.com/nemotron/0.2.0/model-eval/index.html): compare baseline and candidate with the same task versions, endpoint family, tokenizer and generation parameters. Use the existing hosted model route for bounded checks, with dataset/model revisions recorded. Do not turn inference into an unsupported continual-training claim.
- [Anthropic: Building Effective Agents](https://www.anthropic.com/research/building-effective-agents): use small composable worker tasks, explicit stopping conditions and tool feedback. Here Kimi and Nemotron advise; executable regressions determine correctness.
- [Anthropic: Demystifying Evals](https://www.anthropic.com/research/demystifying-evals-for-ai-agents): inspect the actual outcome, not just the agent's completion text. The new regression tests assert DOM state after time advances and backend observation budgets, with parent negative controls.

The implementation is original adaptation to SZL's existing API. No vendor microservices, Kubernetes cluster, paid GPU job, global installation or resident agent watcher is added.
