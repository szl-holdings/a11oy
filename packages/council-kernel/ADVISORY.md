<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Advisory seats

`AdvisoryCouncil` lets a Council roster include model-backed seats. Their assessments can tighten a decision but never authorize one. It wraps the unmodified `CouncilKernel` and does not change it.

## Why the layer exists

The kernel compiles whatever members it is given. It cannot tell a model-backed member from a deterministic one. On synthetic rosters, the unmodified kernel returns `ACT` in each case below, while the deterministic seats alone compile `ESCALATE`:

- a model-backed member holds the `AUTHORITY` seat;
- a model's evidence string is the only reference that satisfies a proposal evidence requirement;
- independent model seats lift the effective Council size past the independence threshold that correlated deterministic seats miss;
- confident model votes lift the Council score past the action threshold.

These are local unit-test results (`UnmodifiedKernelPremiseTests` in `tests/test_advisory.py`), not observations of a deployed Council. Each one conflicts with two repository rules. Models do not ALLOW (`docs/model_admit_contract.v1.json`, `.claude/rules/admit-contract.md`). An advisory signal may only tighten and never overrides a hard deny (`.claude/rules/security.md` states this for the Λ restraint ladder; this layer applies the same principle to model-backed seats).

## Contract

A roster is a fixed tuple of `CouncilSeat(member, backing)` values. `backing` is `SeatBacking.DETERMINISTIC` or `SeatBacking.MODEL`. It must be declared and is never inferred from identity axes such as `model_lineage`. The roster must be non-empty, and member identifiers must be unique.

`AdvisoryCouncil.evaluate` takes the same arguments as `CouncilKernel.evaluate` and returns an `AdvisoryRecord`:

1. Reveals from deterministic seats go to the unmodified kernel. Its result is `authority_record`.
2. Reveals from model-backed seats never reach the kernel. They stay out of its evidence pool, score, effective size, and required-role coverage. Each one can only set a ceiling.
3. The final decision is `min(authority_record.decision, ceiling)` on the order `BLOCK < ESCALATE < ACT`.

| Input | Ceiling |
| --- | --- |
| Model-backed reveal recommending `ACT` | none |
| Model-backed reveal recommending `ESCALATE` | `ESCALATE` |
| Model-backed reveal recommending `BLOCK` without a veto | `ESCALATE` |
| Model-backed veto from a `SENTINEL` or `VERIFIER` seat | `BLOCK` |
| Model-backed reveal whose commitment does not verify, including a veto from another role | `BLOCK` |
| Two reveals for one model-backed seat | `BLOCK` |
| A declared model-backed `AUTHORITY` seat, with or without a reveal | `BLOCK` |
| A reveal from a member outside the roster | `BLOCK` |
| A reveal whose role or identity axes differ from its declared seat | `BLOCK` |
| A declared model-backed seat without a reveal | none |

Consequences, all deliberate:

- A model-backed seat never fills a required role. A roster that relies on a model for one escalates.
- Confidence does not scale a ceiling. A model can always force an escalation and can never lift a decision.
- A categorical `BLOCK` from a model needs a veto from a role the kernel lets veto. Any other non-`ACT` model recommendation caps the decision at `ESCALATE`.
- A silent model-backed seat does not change the decision; the record names it. If an action must wait for a model's review, that requirement belongs in deterministic policy.
- Handing the same reveals straight to the kernel can be stricter where the kernel treats a model as a voting member. For example, it holds a model seat to the per-member evidence minimum. Here a model reaches the outcome only through the ceiling.

## Records and receipts

`record` is an ordinary kernel `DecisionRecord`, so `seal_action_receipt` and `verify_action_receipt` work on it unchanged, and `APPLIED` still requires a final `ACT`.

- When the roster has no model-backed seats and every reveal matches its seat, `record` is the kernel's record, decision digest included.
- Otherwise `record` keeps the kernel's score, grant, and diversity report, all computed from deterministic seats only. It appends the advisory reasons, adds the verified model assessments to `member_results`, recomputes minority reports against the final decision, and recomputes the decision digest. A receipt sealed on it does not verify against `authority_record`.

`roster_digest` is a SHA-256 digest of the canonical roster, sorted by member identifier, with each seat's backing included. Callers can log it. The layer itself writes no ledger entry.

## Truth boundary

- Backing is a declaration. The layer cannot detect a model presented as a deterministic seat, so the roster must come from a governed source.
- The layer makes no model calls. It adds no route, CLI command, workflow, or runtime integration. `CouncilSession` and the CLI still call the kernel directly.
- No claim here goes beyond the package's unit tests on synthetic rosters.

## Prior art

These are established ideas, cited as references and not as SZL work.

- A most-restrictive combination of decisions: the deny-overrides combining algorithm in OASIS XACML 3.0 (2013), <https://docs.oasis-open.org/xacml/3.0/xacml-3.0-core-spec-os-en.html>.
- A simple trusted core that bounds a complex untrusted component: L. Sha, "Using Simplicity to Control Complexity," *IEEE Software* 18(4), 2001, <https://doi.org/10.1109/MS.2001.936213>.
- Model output treated as data that carries no privilege: S. Willison, "The Dual LLM pattern for building AI assistants that can resist prompt injection," 2023, <https://simonwillison.net/2023/Apr/25/dual-llm-pattern/>.
- Untrusted data kept out of control flow and capabilities: E. Debenedetti et al., "Defeating Prompt Injections by Design" (CaMeL), arXiv:2503.18813, 2025, <https://arxiv.org/abs/2503.18813>.
- Authorization enforced outside the model: OWASP Top 10 for LLM Applications, LLM06:2025 Excessive Agency, <https://genai.owasp.org/llmrisk/llm062025-excessive-agency/>.

What this package adds is the mapping above onto the kernel's existing roles, vetoes, and receipts.
