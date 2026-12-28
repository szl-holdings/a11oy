#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Advisory seats: a model-backed seat can tighten a Council decision but never authorize it.

Every roster here is synthetic. No test calls a model; "model-backed" is the roster's
declaration, which is exactly what the advisory layer reads.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from a11oy_council import (
    ActionStatus,
    AdvisoryCouncil,
    AdvisoryRecord,
    Assessment,
    CapabilityGrant,
    CouncilKernel,
    CouncilSeat,
    Decision,
    DecisionRecord,
    MemberIdentity,
    Proposal,
    Reveal,
    RiskClass,
    Role,
    SeatBacking,
    make_commitment,
    seal_action_receipt,
    verify_action_receipt,
)


NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
REQUIRED_EVIDENCE = "evidence://required"
OTHER_EVIDENCE = "evidence://deterministic-only"
MODEL_NONCE = "nonce-model-0123456789"


def identity(role: Role, suffix: str, *, axis: str | None = None) -> MemberIdentity:
    tag = axis or suffix
    return MemberIdentity(
        member_id=f"member-{suffix}",
        role=role,
        operator_id=f"operator-{tag}",
        key_id=f"key-{tag}",
        model_lineage=f"lineage-{tag}",
        implementation_id=f"implementation-{tag}",
        provider_id=f"provider-{tag}",
        retrieval_path=f"retrieval-{tag}",
        evidence_domain=f"evidence-{tag}",
        trust_domain=f"trust-{tag}",
    )


def assessment(
    recommendation: Decision = Decision.ACT,
    *,
    confidence: float = 0.9,
    veto: bool = False,
    evidence: tuple[str, ...] = (REQUIRED_EVIDENCE,),
    objections: tuple[str, ...] = (),
) -> Assessment:
    return Assessment(
        recommendation=recommendation,
        confidence=confidence,
        claims=("bounded claim",),
        evidence=evidence,
        objections=objections,
        veto=veto,
    )


def reveal(member: MemberIdentity, value: Assessment, nonce: str = MODEL_NONCE) -> Reveal:
    return Reveal(
        member=member,
        assessment=value,
        nonce=nonce,
        commitment=make_commitment(member, value, nonce),
    )


def proposal(*, target: str = "repo://szl-holdings/a11oy") -> Proposal:
    return Proposal(
        proposal_id="proposal-advisory",
        action="apply_patch",
        target=target,
        capability="source.write",
        risk_class=RiskClass.B,
        estimated_cost_microunits=100,
        evidence_requirements=(REQUIRED_EVIDENCE,),
    )


def grant() -> CapabilityGrant:
    return CapabilityGrant(
        grant_id="grant-advisory",
        subject="council-advisory",
        capabilities=("source.write",),
        actions=("apply_patch",),
        exact_targets=("repo://szl-holdings/a11oy",),
        budget_microunits=1_000,
        expires_at=NOW + timedelta(days=1),
    )


AUTHORITY = identity(Role.AUTHORITY, "authority")
SENTINEL = identity(Role.SENTINEL, "sentinel")
VERIFIER = identity(Role.VERIFIER, "verifier")
VALUE = identity(Role.VALUE, "value")
DETERMINISTIC_MEMBERS = (AUTHORITY, SENTINEL, VERIFIER, VALUE)
DETERMINISTIC_IDS = ("member-authority", "member-sentinel", "member-verifier", "member-value")

MODEL_AUTHORITY = identity(Role.AUTHORITY, "model-authority")
MODEL_SENTINEL = identity(Role.SENTINEL, "model-sentinel")
MODEL_VERIFIER = identity(Role.VERIFIER, "model-verifier")
MODEL_VALUE = identity(Role.VALUE, "model-value")

CORRELATED_MEMBERS = tuple(
    identity(member.role, member.member_id.removeprefix("member-"), axis="shared")
    for member in DETERMINISTIC_MEMBERS
)


def reveals_for(
    members: tuple[MemberIdentity, ...], values: tuple[Assessment, ...]
) -> tuple[Reveal, ...]:
    return tuple(
        reveal(member, value, f"nonce-{index}-0123456789")
        for index, (member, value) in enumerate(zip(members, values, strict=True))
    )


def acting_reveals(
    members: tuple[MemberIdentity, ...] = DETERMINISTIC_MEMBERS,
    *,
    evidence: tuple[str, ...] = (REQUIRED_EVIDENCE,),
    confidence: float = 0.9,
) -> tuple[Reveal, ...]:
    return reveals_for(
        members,
        tuple(assessment(evidence=evidence, confidence=confidence) for _ in members),
    )


def sentinel_veto_reveals() -> tuple[Reveal, ...]:
    return reveals_for(
        DETERMINISTIC_MEMBERS,
        (
            assessment(),
            assessment(
                Decision.BLOCK,
                confidence=1.0,
                veto=True,
                objections=("unsafe postcondition",),
            ),
            assessment(),
            assessment(),
        ),
    )


def low_score_reveals() -> tuple[Reveal, ...]:
    # Hand-checked: weights are 1.0 each, so score = (0.6 + 0.6) / (4 * 0.6) = 0.5.
    return reveals_for(
        DETERMINISTIC_MEMBERS,
        (
            assessment(confidence=0.6),
            assessment(Decision.ESCALATE, confidence=0.6),
            assessment(confidence=0.6),
            assessment(Decision.ESCALATE, confidence=0.6),
        ),
    )


def model_members(count: int) -> tuple[MemberIdentity, ...]:
    return tuple(identity(Role.VALUE, f"model-{index}") for index in range(count))


def deterministic_seats(
    members: tuple[MemberIdentity, ...] = DETERMINISTIC_MEMBERS,
) -> tuple[CouncilSeat, ...]:
    return tuple(
        CouncilSeat(member=member, backing=SeatBacking.DETERMINISTIC) for member in members
    )


def model_seats(*members: MemberIdentity) -> tuple[CouncilSeat, ...]:
    return tuple(CouncilSeat(member=member, backing=SeatBacking.MODEL) for member in members)


def kernel_decide(reveals: tuple[Reveal, ...]) -> DecisionRecord:
    return CouncilKernel().evaluate(proposal(), reveals, (grant(),), now=NOW)


def advise(
    roster: tuple[CouncilSeat, ...],
    reveals: tuple[Reveal, ...],
    *,
    target: str | None = None,
) -> AdvisoryRecord:
    chosen = proposal() if target is None else proposal(target=target)
    return AdvisoryCouncil(roster).evaluate(chosen, reveals, (grant(),), now=NOW)


def mentions(reasons: tuple[str, ...], *fragments: str) -> bool:
    return any(all(fragment in reason for fragment in fragments) for reason in reasons)


class UnmodifiedKernelPremiseTests(unittest.TestCase):
    """The kernel cannot see seat backing, so a model seat is just another member.

    These characterize the unmodified kernel. They are the reason the advisory layer
    exists; if the kernel itself learns seat backing, revisit them.
    """

    def test_kernel_acts_when_a_model_holds_the_authority_seat(self) -> None:
        deterministic = acting_reveals((SENTINEL, VERIFIER, VALUE))
        self.assertEqual(kernel_decide(deterministic).decision, Decision.ESCALATE)
        with_model = (reveal(MODEL_AUTHORITY, assessment()),) + deterministic
        self.assertEqual(kernel_decide(with_model).decision, Decision.ACT)

    def test_kernel_lets_a_model_evidence_string_clear_a_deterministic_escalate(self) -> None:
        deterministic = acting_reveals(evidence=(OTHER_EVIDENCE,))
        self.assertEqual(kernel_decide(deterministic).decision, Decision.ESCALATE)
        with_model = deterministic + (reveal(MODEL_VALUE, assessment(confidence=1.0)),)
        self.assertEqual(kernel_decide(with_model).decision, Decision.ACT)

    def test_kernel_counts_model_seats_toward_effective_size(self) -> None:
        deterministic = acting_reveals(CORRELATED_MEMBERS)
        alone = kernel_decide(deterministic)
        self.assertEqual(alone.decision, Decision.ESCALATE)
        self.assertEqual(alone.diversity.effective_size, 1.0)
        lifted = kernel_decide(deterministic + acting_reveals(model_members(3)))
        self.assertEqual(lifted.decision, Decision.ACT)
        self.assertEqual(lifted.diversity.effective_size, 4.0)

    def test_kernel_counts_model_votes_toward_the_score(self) -> None:
        alone = kernel_decide(low_score_reveals())
        self.assertEqual(alone.decision, Decision.ESCALATE)
        self.assertEqual(alone.score, 0.5)
        lifted = kernel_decide(
            low_score_reveals() + acting_reveals(model_members(4), confidence=1.0)
        )
        self.assertEqual(lifted.decision, Decision.ACT)
        self.assertEqual(lifted.score, 0.8125)


class AdvisorySeatTests(unittest.TestCase):
    def test_model_backed_authority_seat_is_an_auditable_block(self) -> None:
        roster = model_seats(MODEL_AUTHORITY) + deterministic_seats((SENTINEL, VERIFIER, VALUE))
        result = advise(roster, acting_reveals((MODEL_AUTHORITY, SENTINEL, VERIFIER, VALUE)))
        self.assertEqual(result.record.decision, Decision.BLOCK)
        self.assertEqual(result.ceiling, Decision.BLOCK)
        self.assertTrue(mentions(result.record.reasons, "member-model-authority", "AUTHORITY"))
        # The deterministic compilation never saw the model's ACT.
        self.assertEqual(result.authority_record.decision, Decision.ESCALATE)
        self.assertTrue(mentions(result.authority_record.reasons, "missing: AUTHORITY"))
        self.assertEqual(len(result.record.decision_digest), 64)

    def test_declared_model_authority_seat_blocks_without_a_reveal(self) -> None:
        roster = deterministic_seats() + model_seats(MODEL_AUTHORITY)
        result = advise(roster, acting_reveals())
        self.assertEqual(result.authority_record.decision, Decision.ACT)
        self.assertEqual(result.record.decision, Decision.BLOCK)
        self.assertTrue(mentions(result.record.reasons, "member-model-authority", "AUTHORITY"))

    def test_model_evidence_does_not_satisfy_proposal_requirements(self) -> None:
        roster = deterministic_seats() + model_seats(MODEL_VALUE)
        reveals = acting_reveals(evidence=(OTHER_EVIDENCE,)) + (
            reveal(MODEL_VALUE, assessment(confidence=1.0)),
        )
        result = advise(roster, reveals)
        self.assertEqual(result.record.decision, Decision.ESCALATE)
        self.assertTrue(
            mentions(result.record.reasons, "evidence requirements are unmet", REQUIRED_EVIDENCE)
        )

    def test_model_seats_do_not_count_toward_effective_size(self) -> None:
        models = model_members(3)
        roster = deterministic_seats(CORRELATED_MEMBERS) + model_seats(*models)
        result = advise(roster, acting_reveals(CORRELATED_MEMBERS) + acting_reveals(models))
        self.assertEqual(result.record.decision, Decision.ESCALATE)
        self.assertEqual(result.record.diversity.effective_size, 1.0)
        self.assertEqual(
            sorted(dict(result.record.diversity.member_weights)), sorted(DETERMINISTIC_IDS)
        )

    def test_model_votes_do_not_count_toward_the_score(self) -> None:
        models = model_members(4)
        roster = deterministic_seats() + model_seats(*models)
        result = advise(roster, low_score_reveals() + acting_reveals(models, confidence=1.0))
        self.assertEqual(result.record.decision, Decision.ESCALATE)
        self.assertEqual(result.record.score, 0.5)

    def test_model_seat_cannot_fill_a_required_role(self) -> None:
        roster = deterministic_seats((AUTHORITY, SENTINEL, VALUE)) + model_seats(MODEL_VERIFIER)
        result = advise(roster, acting_reveals((AUTHORITY, SENTINEL, MODEL_VERIFIER, VALUE)))
        self.assertEqual(result.record.decision, Decision.ESCALATE)
        self.assertTrue(mentions(result.record.reasons, "missing: VERIFIER"))

    def test_decision_is_the_minimum_of_authority_and_model_ceiling(self) -> None:
        authority_cases = {
            Decision.ACT: acting_reveals(),
            Decision.ESCALATE: acting_reveals(evidence=(OTHER_EVIDENCE,)),
            Decision.BLOCK: sentinel_veto_reveals(),
        }
        model_cases = {
            Decision.ACT: assessment(confidence=1.0),
            Decision.ESCALATE: assessment(Decision.ESCALATE, confidence=1.0),
            Decision.BLOCK: assessment(Decision.BLOCK, confidence=1.0, veto=True),
        }
        expected = {
            (Decision.ACT, Decision.ACT): Decision.ACT,
            (Decision.ACT, Decision.ESCALATE): Decision.ESCALATE,
            (Decision.ACT, Decision.BLOCK): Decision.BLOCK,
            (Decision.ESCALATE, Decision.ACT): Decision.ESCALATE,
            (Decision.ESCALATE, Decision.ESCALATE): Decision.ESCALATE,
            (Decision.ESCALATE, Decision.BLOCK): Decision.BLOCK,
            (Decision.BLOCK, Decision.ACT): Decision.BLOCK,
            (Decision.BLOCK, Decision.ESCALATE): Decision.BLOCK,
            (Decision.BLOCK, Decision.BLOCK): Decision.BLOCK,
        }
        roster = deterministic_seats() + model_seats(MODEL_SENTINEL)
        for (authority, ceiling), want in expected.items():
            with self.subTest(authority=authority.value, ceiling=ceiling.value):
                result = advise(
                    roster,
                    authority_cases[authority] + (reveal(MODEL_SENTINEL, model_cases[ceiling]),),
                )
                self.assertEqual(result.authority_record.decision, authority)
                self.assertEqual(result.ceiling, ceiling)
                self.assertEqual(result.record.decision, want)

    def test_model_veto_from_sentinel_or_verifier_blocks(self) -> None:
        for model in (MODEL_SENTINEL, MODEL_VERIFIER):
            with self.subTest(role=model.role.value):
                vetoed = assessment(
                    Decision.BLOCK, confidence=1.0, veto=True, objections=("unsafe postcondition",)
                )
                result = advise(
                    deterministic_seats() + model_seats(model),
                    acting_reveals() + (reveal(model, vetoed),),
                )
                self.assertEqual(result.authority_record.decision, Decision.ACT)
                self.assertEqual(result.record.decision, Decision.BLOCK)
                self.assertTrue(mentions(result.record.reasons, "veto", model.member_id))

    def test_model_veto_from_a_value_seat_blocks_as_an_invalid_commitment(self) -> None:
        vetoed = assessment(Decision.BLOCK, confidence=1.0, veto=True)
        result = advise(
            deterministic_seats() + model_seats(MODEL_VALUE),
            acting_reveals() + (reveal(MODEL_VALUE, vetoed),),
        )
        self.assertEqual(result.record.decision, Decision.BLOCK)
        self.assertTrue(mentions(result.record.reasons, "invalid commitment", "member-model-value"))
        self.assertNotIn(
            "member-model-value", [item.member_id for item in result.record.member_results]
        )

    def test_model_block_without_veto_caps_at_escalate(self) -> None:
        result = advise(
            deterministic_seats() + model_seats(MODEL_VALUE),
            acting_reveals() + (reveal(MODEL_VALUE, assessment(Decision.BLOCK, confidence=1.0)),),
        )
        self.assertEqual(result.authority_record.decision, Decision.ACT)
        self.assertEqual(result.ceiling, Decision.ESCALATE)
        self.assertEqual(result.record.decision, Decision.ESCALATE)

    def test_model_ceiling_does_not_depend_on_confidence(self) -> None:
        cases = (
            (assessment(Decision.ESCALATE, confidence=0.0), Decision.ESCALATE),
            (assessment(Decision.BLOCK, confidence=0.0, veto=True), Decision.BLOCK),
        )
        for value, want in cases:
            with self.subTest(recommendation=value.recommendation.value, veto=value.veto):
                result = advise(
                    deterministic_seats() + model_seats(MODEL_SENTINEL),
                    acting_reveals() + (reveal(MODEL_SENTINEL, value),),
                )
                self.assertEqual(result.record.decision, want)

    def test_model_seat_is_not_held_to_the_per_member_evidence_minimum(self) -> None:
        """Pins a documented difference from handing the same reveals to the kernel."""
        reveals = acting_reveals() + (reveal(MODEL_VALUE, assessment(evidence=())),)
        kernel_record = kernel_decide(reveals)
        self.assertEqual(kernel_record.decision, Decision.ESCALATE)
        self.assertTrue(
            mentions(kernel_record.reasons, "without required evidence", "member-model-value")
        )
        result = advise(deterministic_seats() + model_seats(MODEL_VALUE), reveals)
        self.assertEqual(result.record.decision, Decision.ACT)

    def test_tampered_model_reveal_blocks(self) -> None:
        honest = reveal(MODEL_VERIFIER, assessment(Decision.ESCALATE))
        tampered = Reveal(
            member=honest.member,
            assessment=assessment(confidence=1.0),
            nonce=honest.nonce,
            commitment=honest.commitment,
        )
        result = advise(
            deterministic_seats() + model_seats(MODEL_VERIFIER), acting_reveals() + (tampered,)
        )
        self.assertEqual(result.record.decision, Decision.BLOCK)
        self.assertTrue(
            mentions(result.record.reasons, "invalid commitment", "member-model-verifier")
        )
        self.assertNotIn(
            "member-model-verifier", [item.member_id for item in result.record.member_results]
        )

    def test_duplicate_model_reveal_blocks(self) -> None:
        first = reveal(MODEL_VALUE, assessment(confidence=1.0), "nonce-model-first-0123")
        second = reveal(MODEL_VALUE, assessment(confidence=1.0), "nonce-model-second-0123")
        result = advise(
            deterministic_seats() + model_seats(MODEL_VALUE), acting_reveals() + (first, second)
        )
        self.assertEqual(result.record.decision, Decision.BLOCK)
        self.assertTrue(mentions(result.record.reasons, "duplicate", "member-model-value"))

    def test_reveal_outside_the_roster_blocks(self) -> None:
        stranger = identity(Role.VALUE, "stranger")
        result = advise(
            deterministic_seats(),
            acting_reveals() + (reveal(stranger, assessment(confidence=1.0)),),
        )
        self.assertEqual(result.authority_record.decision, Decision.ACT)
        self.assertEqual(result.record.decision, Decision.BLOCK)
        self.assertTrue(mentions(result.record.reasons, "member-stranger", "roster"))
        self.assertNotIn(
            "member-stranger", [item.member_id for item in result.record.member_results]
        )

    def test_reveal_with_a_mismatched_seat_identity_blocks(self) -> None:
        claims = {
            "model seat claims AUTHORITY": replace(MODEL_VALUE, role=Role.AUTHORITY),
            "deterministic seat with another lineage": replace(VALUE, model_lineage="lineage-x"),
        }
        roster = deterministic_seats() + model_seats(MODEL_VALUE)
        for name, claimed in claims.items():
            with self.subTest(claim=name):
                honest = tuple(
                    item for item in acting_reveals() if item.member.member_id != claimed.member_id
                )
                result = advise(roster, honest + (reveal(claimed, assessment(confidence=1.0)),))
                self.assertEqual(result.record.decision, Decision.BLOCK)
                self.assertTrue(
                    mentions(result.record.reasons, claimed.member_id, "declared seat")
                )

    def test_model_assessments_are_retained_for_audit(self) -> None:
        objection = "postcondition could not be reproduced"
        result = advise(
            deterministic_seats() + model_seats(MODEL_VERIFIER),
            acting_reveals()
            + (reveal(MODEL_VERIFIER, assessment(Decision.ESCALATE, objections=(objection,))),),
        )
        record = result.record
        self.assertEqual(record.decision, Decision.ESCALATE)
        self.assertEqual(record.grant_id, "grant-advisory")
        self.assertEqual(result.advisory_member_ids, ("member-model-verifier",))
        self.assertEqual(
            [item.member_id for item in record.member_results],
            [*DETERMINISTIC_IDS, "member-model-verifier"],
        )
        self.assertNotIn("member-model-verifier", dict(record.diversity.member_weights))
        self.assertTrue(mentions(record.reasons, "member-model-verifier", "evidence pool"))
        # Dissent is measured against the tightened decision, as the kernel measures it.
        self.assertEqual(
            sorted(report.member_id for report in record.minority_reports),
            sorted((*DETERMINISTIC_IDS, "member-model-verifier")),
        )
        model_report = next(
            report
            for report in record.minority_reports
            if report.member_id == "member-model-verifier"
        )
        self.assertIn(objection, model_report.objections)

    def test_silent_model_seat_is_recorded_without_changing_the_decision(self) -> None:
        result = advise(deterministic_seats() + model_seats(MODEL_SENTINEL), acting_reveals())
        self.assertEqual(result.authority_record.decision, Decision.ACT)
        self.assertEqual(result.ceiling, Decision.ACT)
        self.assertEqual(result.record.decision, Decision.ACT)
        self.assertEqual(result.advisory_member_ids, ())
        self.assertTrue(mentions(result.record.reasons, "member-model-sentinel"))
        self.assertNotEqual(
            result.record.decision_digest, result.authority_record.decision_digest
        )


class NonModelRosterParityTests(unittest.TestCase):
    def test_deterministic_roster_reproduces_the_kernel_record(self) -> None:
        honest = acting_reveals()
        tampered = Reveal(
            member=honest[1].member,
            assessment=assessment(Decision.BLOCK, veto=True),
            nonce=honest[1].nonce,
            commitment=honest[1].commitment,
        )
        duplicate = reveal(AUTHORITY, assessment(), "nonce-duplicate-0123456789")
        scenarios = (
            ("independent council acts", DETERMINISTIC_MEMBERS, honest, None, Decision.ACT),
            ("sentinel veto", DETERMINISTIC_MEMBERS, sentinel_veto_reveals(), None, Decision.BLOCK),
            (
                "correlated agreement",
                CORRELATED_MEMBERS,
                acting_reveals(CORRELATED_MEMBERS),
                None,
                Decision.ESCALATE,
            ),
            ("missing role", DETERMINISTIC_MEMBERS, honest[:-1], None, Decision.ESCALATE),
            (
                "commitment mismatch",
                DETERMINISTIC_MEMBERS,
                (honest[0], tampered, honest[2], honest[3]),
                None,
                Decision.BLOCK,
            ),
            (
                "duplicate member",
                DETERMINISTIC_MEMBERS,
                (honest[0], duplicate, honest[2], honest[3]),
                None,
                Decision.BLOCK,
            ),
            (
                "target outside the grant",
                DETERMINISTIC_MEMBERS,
                honest,
                "repo://szl-holdings/other",
                Decision.BLOCK,
            ),
        )
        for name, members, reveals, target, want in scenarios:
            with self.subTest(scenario=name):
                chosen = proposal() if target is None else proposal(target=target)
                kernel_record = CouncilKernel().evaluate(chosen, reveals, (grant(),), now=NOW)
                self.assertEqual(kernel_record.decision, want)
                result = advise(deterministic_seats(members), reveals, target=target)
                self.assertEqual(result.record, kernel_record)
                self.assertEqual(result.authority_record, kernel_record)
                self.assertEqual(result.ceiling, Decision.ACT)
                self.assertEqual(result.advisory_member_ids, ())


class AdvisoryReceiptTests(unittest.TestCase):
    def test_receipt_on_a_final_act_record_verifies_with_existing_functions(self) -> None:
        chosen = proposal()
        result = advise(
            deterministic_seats() + model_seats(MODEL_SENTINEL),
            acting_reveals() + (reveal(MODEL_SENTINEL, assessment(confidence=1.0)),),
        )
        self.assertEqual(result.record.decision, Decision.ACT)
        envelope = seal_action_receipt(
            proposal=chosen,
            decision=result.record,
            status=ActionStatus.APPLIED,
            preconditions=("exact head matched",),
            postconditions=("tests passed",),
            observed_at=NOW,
        )
        self.assertEqual(envelope.payload["decision_digest"], result.record.decision_digest)
        self.assertTrue(verify_action_receipt(envelope, proposal=chosen, decision=result.record))
        self.assertFalse(
            verify_action_receipt(envelope, proposal=chosen, decision=result.authority_record)
        )

    def test_tightened_record_cannot_be_applied_or_swapped_for_the_authority_record(self) -> None:
        chosen = proposal()
        result = advise(
            deterministic_seats() + model_seats(MODEL_VERIFIER),
            acting_reveals() + (reveal(MODEL_VERIFIER, assessment(Decision.ESCALATE)),),
        )
        self.assertEqual(result.authority_record.decision, Decision.ACT)
        self.assertEqual(result.record.decision, Decision.ESCALATE)
        with self.assertRaisesRegex(ValueError, "requires an ACT decision"):
            seal_action_receipt(
                proposal=chosen,
                decision=result.record,
                status=ActionStatus.APPLIED,
                preconditions=("exact head matched",),
                postconditions=("tests passed",),
                observed_at=NOW,
            )
        blocked = seal_action_receipt(
            proposal=chosen,
            decision=result.record,
            status=ActionStatus.BLOCKED,
            preconditions=("advisory ceiling applied",),
            postconditions=("action not applied",),
            observed_at=NOW,
        )
        self.assertTrue(verify_action_receipt(blocked, proposal=chosen, decision=result.record))
        self.assertFalse(
            verify_action_receipt(blocked, proposal=chosen, decision=result.authority_record)
        )
        with self.assertRaisesRegex(ValueError, "digest does not verify"):
            seal_action_receipt(
                proposal=chosen,
                decision=replace(result.record, decision=Decision.ACT),
                status=ActionStatus.APPLIED,
                preconditions=("exact head matched",),
                postconditions=("tests passed",),
                observed_at=NOW,
            )


class RosterTests(unittest.TestCase):
    def test_roster_must_be_nonempty_unique_council_seats(self) -> None:
        with self.assertRaises(ValueError):
            AdvisoryCouncil(())
        with self.assertRaises(ValueError):
            AdvisoryCouncil(
                (
                    CouncilSeat(member=AUTHORITY, backing=SeatBacking.DETERMINISTIC),
                    CouncilSeat(member=AUTHORITY, backing=SeatBacking.MODEL),
                )
            )
        with self.assertRaises(ValueError):
            AdvisoryCouncil((AUTHORITY,))  # type: ignore[arg-type]

    def test_seat_requires_a_declared_backing_and_identity(self) -> None:
        with self.assertRaises(ValueError):
            CouncilSeat(member=AUTHORITY, backing="DETERMINISTIC")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            CouncilSeat(
                member="member-authority",  # type: ignore[arg-type]
                backing=SeatBacking.DETERMINISTIC,
            )

    def test_roster_digest_binds_backing_but_not_order(self) -> None:
        seats = deterministic_seats() + model_seats(MODEL_SENTINEL)
        digest = AdvisoryCouncil(seats).roster_digest
        self.assertEqual(len(digest), 64)
        self.assertEqual(AdvisoryCouncil(tuple(reversed(seats))).roster_digest, digest)
        relabelled = deterministic_seats() + deterministic_seats((MODEL_SENTINEL,))
        self.assertNotEqual(AdvisoryCouncil(relabelled).roster_digest, digest)
        self.assertEqual(advise(seats, acting_reveals()).roster_digest, digest)


if __name__ == "__main__":
    unittest.main()
