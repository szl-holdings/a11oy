from __future__ import annotations

from dataclasses import replace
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


    def test_hypothesis_revision_requires_evidence(self) -> None:
        with self.assertRaises(ValueError):
            HypothesisRevision(
                hypothesis_id="empty",
                version=1,
                statement="No evidence is attached.",
                status="PROVISIONAL",
                supporting_experiments=(),
                revision_reason="Invalid empty revision.",
            )

    def test_higher_hypothesis_revision_is_retained(self) -> None:
        self.ledger.record_experiment(self.experiment, max_rounds=3)
        self.ledger.record_hypothesis(self.hypothesis)
        revised = HypothesisRevision(
            hypothesis_id="law",
            version=2,
            statement="The coupling changes the trajectory only under the intervention.",
            status="REVISED",
            supporting_experiments=(self.experiment.digest,),
            revision_reason="The first hypothesis was narrowed after the observation.",
        )
        self.ledger.record_hypothesis(revised)
        self.assertEqual(len(self.ledger.hypotheses), 2)
        evaluation = DiscoveryEvaluation(
            final_law_digest=digest("revised-law"),
            held_out_prediction_score=0.91,
            explanation_score=0.72,
            experiments=(self.experiment,),
            hypotheses=(self.hypothesis, revised),
            max_rounds=3,
        )
        self.assertEqual(self.ledger.close(evaluation), DiscoveryState.REVIEW)

    def test_duplicate_experiment_round_is_rejected(self) -> None:
        self.ledger.record_experiment(self.experiment, max_rounds=3)
        duplicate_round = ExperimentRecord(
            experiment_id="round-1b",
            round_index=1,
            intervention_digest=digest("intervention-2"),
            observation_digest=digest("observation-2"),
            design_rationale="A second intervention cannot reuse the same round.",
        )
        with self.assertRaises(ValueError):
            self.ledger.record_experiment(duplicate_round, max_rounds=3)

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

    def test_close_requires_each_recorded_experiment_and_revision_once(self) -> None:
        second = replace(self.experiment, experiment_id="round-2", round_index=2,
                         observation_digest=digest("contradictory observation"))
        revision = replace(self.hypothesis, version=2, status="REVISED",
                           supporting_experiments=(second.digest,))
        for item in (self.experiment, second):
            self.ledger.record_experiment(item, max_rounds=2)
        self.ledger.record_hypothesis(self.hypothesis)
        self.ledger.record_hypothesis(revision)
        complete = DiscoveryEvaluation(
            digest("law"), 0.8, 0.7, (self.experiment, second), (self.hypothesis, revision), 2
        )
        for partial in (
            replace(complete, experiments=(self.experiment,), hypotheses=(self.hypothesis,)),
            replace(complete, hypotheses=(self.hypothesis,)),
            replace(complete, hypotheses=(revision,)),
            replace(complete, hypotheses=(revision, revision)),
            replace(complete, hypotheses=(self.hypothesis, revision, revision)),
            replace(complete, max_rounds=3),
        ):
            with self.subTest(evaluation=partial.digest):
                self.assertEqual(self.ledger.close(partial), DiscoveryState.BLOCKED)
        self.assertEqual(self.ledger.close(complete), DiscoveryState.REVIEW)
        self.assertTrue(self.ledger.ledger.verify())

    def test_round_budget_cannot_change_after_first_record(self) -> None:
        self.ledger.record_experiment(self.experiment, max_rounds=2)
        later = replace(self.experiment, experiment_id="round-2", round_index=2)
        with self.assertRaises(ValueError):
            self.ledger.record_experiment(later, max_rounds=3)
        self.assertEqual(len(self.ledger.experiments), 1)
        self.ledger.record_experiment(later, max_rounds=2)
        self.assertEqual(self.ledger.ledger.entries[0].payload["max_rounds"], 2)

    def test_boolean_and_fractional_counts_are_not_evidence(self) -> None:
        for invalid in (True, 1.5, float("nan")):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                replace(self.experiment, round_index=invalid)
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                replace(self.hypothesis, version=invalid)
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.ledger.record_experiment(self.experiment, max_rounds=invalid)
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                DiscoveryEvaluation(digest("law"), 0.9, 0.7, (self.experiment,),
                                    (self.hypothesis,), invalid)
        for prediction, explanation in ((True, 0.7), (1, False)):
            with self.subTest(scores=(prediction, explanation)), self.assertRaises(ValueError):
                DiscoveryEvaluation(digest("law"), prediction, explanation, (self.experiment,),
                                    (self.hypothesis,), 2)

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
