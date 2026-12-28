"""Contracts for active scientific discovery and causal interpretability.

This module records the two missing links exposed by the 2026 papers:
experiment choice must be traceable to the evidence it produced, and
representation-level decodability must be kept separate from causal use.

It is a deterministic contract layer. It does not run a model, fetch a paper,
execute remote code, or authorize a tool.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
import re
from typing import Any, Mapping

from .kernel import HashChainLedger, canonical_json, sha256_text


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _nonempty(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _digest(name: str, value: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{name} must be lowercase SHA-256 hex")


def _unit_or_none(name: str, value: float | None) -> None:
    if value is not None and (type(value) not in (int, float) or not 0.0 <= value <= 1.0):
        raise ValueError(f"{name} must be finite and between 0 and 1")


class DiscoveryState(str, Enum):
    OPEN = "OPEN"
    REVIEW = "REVIEW"
    BLOCKED = "BLOCKED"


class CausalLabel(str, Enum):
    UNAVAILABLE = "UNAVAILABLE"
    INCONCLUSIVE = "INCONCLUSIVE"
    DECODE_ONLY = "DECODE_ONLY"
    CAUSALLY_SUPPORTED = "CAUSALLY_SUPPORTED"
    CAUSAL_WITH_WEAK_DECODABILITY = "CAUSAL_WITH_WEAK_DECODABILITY"


@dataclass(frozen=True, slots=True)
class ExperimentRecord:
    """One bounded intervention and its content-addressed observation."""

    experiment_id: str
    round_index: int
    intervention_digest: str
    observation_digest: str
    design_rationale: str
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _nonempty("experiment_id", self.experiment_id)
        _digest("intervention_digest", self.intervention_digest)
        _digest("observation_digest", self.observation_digest)
        _nonempty("design_rationale", self.design_rationale)
        if type(self.round_index) is not int or self.round_index < 1:
            raise ValueError("round_index must be positive")
        if any(not isinstance(ref, str) or not ref.strip() for ref in self.evidence_refs):
            raise ValueError("evidence_refs must contain non-empty strings")

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "round_index": self.round_index,
            "intervention_digest": self.intervention_digest,
            "observation_digest": self.observation_digest,
            "design_rationale": self.design_rationale,
            "evidence_refs": list(self.evidence_refs),
        }

    @property
    def digest(self) -> str:
        return sha256_text(canonical_json(self.canonical_dict()))


@dataclass(frozen=True, slots=True)
class HypothesisRevision:
    """A hypothesis update tied to the experiment digests that motivated it."""

    hypothesis_id: str
    version: int
    statement: str
    status: str
    supporting_experiments: tuple[str, ...]
    revision_reason: str

    def __post_init__(self) -> None:
        _nonempty("hypothesis_id", self.hypothesis_id)
        _nonempty("statement", self.statement)
        _nonempty("status", self.status)
        _nonempty("revision_reason", self.revision_reason)
        if type(self.version) is not int or self.version < 1:
            raise ValueError("version must be positive")
        if not self.supporting_experiments:
            raise ValueError("supporting_experiments must not be empty")
        if any(not _SHA256.fullmatch(ref) for ref in self.supporting_experiments):
            raise ValueError("supporting_experiments must contain SHA-256 digests")

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "version": self.version,
            "statement": self.statement,
            "status": self.status,
            "supporting_experiments": list(self.supporting_experiments),
            "revision_reason": self.revision_reason,
        }

    @property
    def digest(self) -> str:
        return sha256_text(canonical_json(self.canonical_dict()))


@dataclass(frozen=True, slots=True)
class DiscoveryEvaluation:
    """Held-out evaluation for a completed discovery session."""

    final_law_digest: str
    held_out_prediction_score: float | None
    explanation_score: float | None
    experiments: tuple[ExperimentRecord, ...]
    hypotheses: tuple[HypothesisRevision, ...]
    max_rounds: int

    def __post_init__(self) -> None:
        _digest("final_law_digest", self.final_law_digest)
        _unit_or_none("held_out_prediction_score", self.held_out_prediction_score)
        _unit_or_none("explanation_score", self.explanation_score)
        if type(self.max_rounds) is not int or self.max_rounds < 1:
            raise ValueError("max_rounds must be positive")
        if not self.experiments:
            raise ValueError("at least one experiment is required")
        if not self.hypotheses:
            raise ValueError("at least one hypothesis revision is required")
        rounds = [item.round_index for item in self.experiments]
        if len(rounds) != len(set(rounds)):
            raise ValueError("experiment round indices must be unique")
        if any(round_index > self.max_rounds for round_index in rounds):
            raise ValueError("an experiment exceeds max_rounds")
        experiment_digests = {item.digest for item in self.experiments}
        if any(
            ref not in experiment_digests
            for hypothesis in self.hypotheses
            for ref in hypothesis.supporting_experiments
        ):
            raise ValueError("hypothesis references an unknown experiment")

    @property
    def ready_for_review(self) -> bool:
        return (
            self.held_out_prediction_score is not None
            and self.explanation_score is not None
        )

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "final_law_digest": self.final_law_digest,
            "held_out_prediction_score": self.held_out_prediction_score,
            "explanation_score": self.explanation_score,
            "experiments": [item.canonical_dict() for item in self.experiments],
            "hypotheses": [item.canonical_dict() for item in self.hypotheses],
            "max_rounds": self.max_rounds,
        }

    @property
    def digest(self) -> str:
        return sha256_text(canonical_json(self.canonical_dict()))


@dataclass(frozen=True, slots=True)
class CausalPolicy:
    """Explicit thresholds for separating probing from causal evidence."""

    minimum_probe_score: float = 0.70
    minimum_causal_effect: float = 0.05
    weak_probe_score: float = 0.30

    def __post_init__(self) -> None:
        _unit_or_none("minimum_probe_score", self.minimum_probe_score)
        _unit_or_none("minimum_causal_effect", self.minimum_causal_effect)
        _unit_or_none("weak_probe_score", self.weak_probe_score)
        if self.weak_probe_score > self.minimum_probe_score:
            raise ValueError("weak_probe_score cannot exceed minimum_probe_score")


@dataclass(frozen=True, slots=True)
class CausalAssessment:
    """One decodability and intervention comparison for a component."""

    component_id: str
    probe_score: float | None
    causal_effect: float | None
    sufficiency_score: float | None
    intervention_digest: str
    held_out_digest: str
    policy: CausalPolicy = CausalPolicy()

    def __post_init__(self) -> None:
        _nonempty("component_id", self.component_id)
        _unit_or_none("probe_score", self.probe_score)
        _unit_or_none("sufficiency_score", self.sufficiency_score)
        if self.causal_effect is not None and not math.isfinite(self.causal_effect):
            raise ValueError("causal_effect must be finite")
        _digest("intervention_digest", self.intervention_digest)
        _digest("held_out_digest", self.held_out_digest)

    @property
    def label(self) -> CausalLabel:
        if self.causal_effect is None:
            return CausalLabel.UNAVAILABLE
        effect = abs(self.causal_effect)
        probe = self.probe_score
        if effect < self.policy.minimum_causal_effect:
            if probe is not None and probe >= self.policy.minimum_probe_score:
                return CausalLabel.DECODE_ONLY
            return CausalLabel.INCONCLUSIVE
        if probe is not None and probe < self.policy.weak_probe_score:
            return CausalLabel.CAUSAL_WITH_WEAK_DECODABILITY
        return CausalLabel.CAUSALLY_SUPPORTED

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "component_id": self.component_id,
            "probe_score": self.probe_score,
            "causal_effect": self.causal_effect,
            "sufficiency_score": self.sufficiency_score,
            "intervention_digest": self.intervention_digest,
            "held_out_digest": self.held_out_digest,
            "policy": {
                "minimum_probe_score": self.policy.minimum_probe_score,
                "minimum_causal_effect": self.policy.minimum_causal_effect,
                "weak_probe_score": self.policy.weak_probe_score,
            },
            "label": self.label.value,
        }

    @property
    def digest(self) -> str:
        return sha256_text(canonical_json(self.canonical_dict()))


class ScientificDiscoveryLedger:
    """Bound discovery records and causal assessments without promotion authority."""

    def __init__(self, *, ledger: HashChainLedger | None = None) -> None:
        self.ledger = ledger or HashChainLedger()
        self._max_rounds: int | None = None
        self._experiments: dict[str, ExperimentRecord] = {}
        self._hypotheses: dict[str, list[HypothesisRevision]] = {}
        self._assessments: dict[str, CausalAssessment] = {}

    @property
    def experiments(self) -> Mapping[str, ExperimentRecord]:
        return dict(self._experiments)

    @property
    def hypotheses(self) -> Mapping[str, HypothesisRevision]:
        return {
            f"{hypothesis.hypothesis_id}:v{hypothesis.version}": hypothesis
            for revisions in self._hypotheses.values()
            for hypothesis in revisions
        }

    @property
    def assessments(self) -> Mapping[str, CausalAssessment]:
        return dict(self._assessments)

    def record_experiment(self, experiment: ExperimentRecord, *, max_rounds: int) -> None:
        if self._max_rounds is not None and max_rounds != self._max_rounds:
            raise ValueError("round budget cannot change during a session")
        if type(max_rounds) is not int or max_rounds < 1 or experiment.round_index > max_rounds:
            raise ValueError("experiment exceeds the configured round budget")
        if experiment.experiment_id in self._experiments:
            raise ValueError("experiment_id already recorded")
        if any(
            existing.round_index == experiment.round_index
            for existing in self._experiments.values()
        ):
            raise ValueError("round_index already recorded")
        self.ledger.append(
            "discovery.experiment",
            {"digest": experiment.digest, "round_index": experiment.round_index, "max_rounds": max_rounds},
        )
        self._max_rounds = max_rounds
        self._experiments[experiment.experiment_id] = experiment

    def record_hypothesis(self, hypothesis: HypothesisRevision) -> None:
        revisions = self._hypotheses.setdefault(hypothesis.hypothesis_id, [])
        if any(item.version == hypothesis.version for item in revisions):
            raise ValueError("hypothesis version already recorded")
        if revisions and hypothesis.version <= max(item.version for item in revisions):
            raise ValueError("hypothesis version must increase")
        known = {item.digest for item in self._experiments.values()}
        if any(ref not in known for ref in hypothesis.supporting_experiments):
            raise ValueError("hypothesis references an unknown experiment")
        revisions.append(hypothesis)
        self.ledger.append(
            "discovery.hypothesis",
            {"digest": hypothesis.digest, "status": hypothesis.status},
        )

    def record_assessment(self, assessment: CausalAssessment) -> CausalLabel:
        if assessment.component_id in self._assessments:
            raise ValueError("component_id already assessed")
        self._assessments[assessment.component_id] = assessment
        self.ledger.append(
            "interpretability.assessment",
            {"digest": assessment.digest, "label": assessment.label.value},
        )
        return assessment.label

    def close(self, evaluation: DiscoveryEvaluation) -> DiscoveryState:
        # Membership alone permits hiding an inconvenient observation or revision.
        if evaluation.max_rounds != self._max_rounds:
            return DiscoveryState.BLOCKED
        experiment_digests = {item.digest for item in self._experiments.values()}
        if (len(evaluation.experiments) != len(experiment_digests)
                or {item.digest for item in evaluation.experiments} != experiment_digests):
            return DiscoveryState.BLOCKED
        hypothesis_digests = {
            item.digest
            for revisions in self._hypotheses.values()
            for item in revisions
        }
        if (len(evaluation.hypotheses) != len(hypothesis_digests)
                or {item.digest for item in evaluation.hypotheses} != hypothesis_digests):
            return DiscoveryState.BLOCKED
        state = DiscoveryState.REVIEW if evaluation.ready_for_review else DiscoveryState.BLOCKED
        self.ledger.append(
            "discovery.closed",
            {"evaluation_digest": evaluation.digest, "state": state.value},
        )
        return state
