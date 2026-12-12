from __future__ import annotations

import hashlib
import unittest

from a11oy_council.scientific_discovery import (
    CausalAssessment,
    CausalLabel,
    DiscoveryEvaluation,
    DiscoveryState,
    ExperimentRecord,
    HypothesisRevision,
    ScientificDiscoveryLedger,
)


def digest(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


class ScientificDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = ScientificDiscoveryLedger()
        self.experiment = ExperimentRecord(
            experiment_id="round-1",
            round_index=1,
            intervention_digest=digest("intervention"),
            observation_digest=digest("observation"),
            design_rationale="Isolate the candidate coupling at a fixed baseline.",
            evidence_refs=("evidence://trajectory/1",),
        )
        self.hypothesis = HypothesisRevision(
            hypothesis_id="law",
            version=1,
            statement="The candidate coupling changes the trajectory.",
            status="PROVISIONAL",
            supporting_experiments=(self.experiment.digest,),
            revision_reason="Initial hypothesis from the first intervention.",
        )

    def test_round_budget_and_revision_are_bound(self) -> None:
        self.ledger.record_experiment(self.experiment, max_rounds=3)
        self.ledger.record_hypothesis(self.hypothesis)
        evaluation = DiscoveryEvaluation(
            final_law_digest=digest("law"),
            held_out_prediction_score=0.91,
            explanation_score=0.72,
            experiments=(self.experiment,),
            hypotheses=(self.hypothesis,),
            max_rounds=3,
        )
        self.assertEqual(self.ledger.close(evaluation), DiscoveryState.REVIEW)
        self.assertTrue(self.ledger.ledger.verify())

    def test_missing_held_out_evidence_blocks_close(self) -> None:
        self.ledger.record_experiment(self.experiment, max_rounds=3)
        self.ledger.record_hypothesis(self.hypothesis)
        evaluation = DiscoveryEvaluation(
            final_law_digest=digest("law"),
            held_out_prediction_score=None,
            explanation_score=0.72,
            experiments=(self.experiment,),
            hypotheses=(self.hypothesis,),
            max_rounds=3,
        )
        self.assertEqual(self.ledger.close(evaluation), DiscoveryState.BLOCKED)

    def test_decodability_and_causal_use_are_separate(self) -> None:
        assessment = CausalAssessment(
            component_id="head-3",
            probe_score=0.90,
            causal_effect=0.002,
            sufficiency_score=None,
            intervention_digest=digest("head-ablation"),
            held_out_digest=digest("held-out"),
        )
        self.assertEqual(assessment.label, CausalLabel.DECODE_ONLY)

    def test_weakly_decodable_component_can_be_causal(self) -> None:
        assessment = CausalAssessment(
            component_id="head-7",
            probe_score=0.12,
            causal_effect=-0.11,
            sufficiency_score=0.88,
            intervention_digest=digest("head-ablation"),
            held_out_digest=digest("held-out"),
        )
        self.assertEqual(
            assessment.label,
            CausalLabel.CAUSAL_WITH_WEAK_DECODABILITY,
        )

    def test_unknown_causal_effect_is_unavailable(self) -> None:
        assessment = CausalAssessment(
            component_id="head-unknown",
            probe_score=None,
            causal_effect=None,
            sufficiency_score=None,
            intervention_digest=digest("missing"),
            held_out_digest=digest("held-out"),
        )
        self.assertEqual(assessment.label, CausalLabel.UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
