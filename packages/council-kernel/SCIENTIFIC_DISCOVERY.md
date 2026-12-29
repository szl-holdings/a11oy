# Scientific discovery contract

This package adds a small, deterministic boundary for two research patterns that
were missing from the existing governance surface.

- Active discovery records each bounded intervention, its observation digest,
  the experiment round, and the rationale for selecting the intervention.
- The first accepted experiment fixes the positive integer round budget for the session.
  A final evaluation must account for every experiment and every hypothesis revision
  exactly once, even if later observations contradict the proposed law.
- Hypothesis revisions reference the exact experiment digests that motivated
  them.
- Final discovery records require held-out prediction and explanation scores
  before they can leave BLOCKED.
- Causal interpretability records keep probe scores separate from intervention
  effects. A highly decodable feature with a negligible intervention effect is
  DECODE_ONLY. A component with weak decodability and a material intervention
  effect is CAUSAL_WITH_WEAK_DECODABILITY.
- Every record enters the local hash-chain ledger. The ledger records evidence
  lineage only. It does not authorize a tool, promote a model, or certify a
  scientific claim.

The contract is informed by:

- Zhang et al., A Mechanistic Interpretability Study of an Astronomy Foundation
  Model, https://arxiv.org/abs/2611.15653, arXiv v1.
- Wiemann et al., DiscoverPhysics: Benchmarking LLMs for Out-of-the-Box
  Scientific Thinking, https://arxiv.org/abs/2605.26087, arXiv v3.
- The public PolymathicAI/AION implementation at
  https://github.com/PolymathicAI/AION and the public DiscoverPhysics benchmark
  code at https://github.com/SampsonML/DiscoverPhysics.

This document records design provenance. It does not claim that SZL has
reproduced either paper or measured a model with this contract.
