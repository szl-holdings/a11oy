#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Advisory seats: a model-backed Council seat may tighten a decision, never authorize one.

The kernel cannot tell a model-backed member from a deterministic one. A model holding the
Authority seat, or a model's evidence string, vote, or independence weight, can therefore
move a kernel decision toward ACT. This layer reads an explicit roster declaration instead.
The unmodified kernel compiles the deterministic seats alone. Model-backed seats never reach
it: they can only lower the result through a ceiling on the order BLOCK < ESCALATE < ACT.
"""

from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Any, Mapping, Sequence

from .kernel import (
    CapabilityGrant,
    CommitmentError,
    CouncilKernel,
    CouncilPolicy,
    Decision,
    DecisionRecord,
    MemberIdentity,
    MemberResult,
    MinorityReport,
    Proposal,
    Reveal,
    Role,
    canonical_json,
    sha256_text,
)


class SeatBacking(str, Enum):
    DETERMINISTIC = "DETERMINISTIC"
    MODEL = "MODEL"


_DECISION_ORDER: Mapping[Decision, int] = {
    Decision.BLOCK: 0,
    Decision.ESCALATE: 1,
    Decision.ACT: 2,
}


def _tighter(left: Decision, right: Decision) -> Decision:
    return left if _DECISION_ORDER[left] <= _DECISION_ORDER[right] else right


@dataclass(frozen=True, slots=True)
class CouncilSeat:
    """A declared roster seat. Backing is declared by the roster, never inferred."""

    member: MemberIdentity
    backing: SeatBacking

    def __post_init__(self) -> None:
        if not isinstance(self.member, MemberIdentity):
            raise ValueError("seat member must be a MemberIdentity")
        # A bare string would compare equal to the enum and could pass as DETERMINISTIC.
        if not isinstance(self.backing, SeatBacking):
            raise ValueError("seat backing must be a SeatBacking value")

    def canonical_dict(self) -> dict[str, Any]:
        return {"member": self.member.canonical_dict(), "backing": self.backing.value}


@dataclass(frozen=True, slots=True)
class AdvisoryRecord:
    """The decision to seal receipts on, and the deterministic compilation behind it.

    ``ceiling`` is the tightest decision the advisory seats and roster checks permit;
    ``ACT`` means they imposed no limit.
    """

    record: DecisionRecord
    authority_record: DecisionRecord
    ceiling: Decision
    advisory_member_ids: tuple[str, ...]
    roster_digest: str


class AdvisoryCouncil:
    """Compile a fixed roster in which model-backed seats are advisory only."""

    def __init__(
        self,
        roster: Sequence[CouncilSeat],
        *,
        policy: CouncilPolicy | None = None,
    ) -> None:
        seats = tuple(roster)
        if not seats:
            raise ValueError("advisory roster cannot be empty")
        if any(not isinstance(seat, CouncilSeat) for seat in seats):
            raise ValueError("advisory roster entries must be CouncilSeat values")
        member_ids = [seat.member.member_id for seat in seats]
        if len(member_ids) != len(set(member_ids)):
            raise ValueError("advisory roster member identities must be unique")

        self.policy = policy or CouncilPolicy()
        self._kernel = CouncilKernel(self.policy)
        self._seats = {seat.member.member_id: seat for seat in seats}
        self._roster_digest = sha256_text(
            canonical_json(
                [self._seats[member_id].canonical_dict() for member_id in sorted(self._seats)]
            )
        )

    @property
    def roster_digest(self) -> str:
        return self._roster_digest

    def evaluate(
        self,
        proposal: Proposal,
        reveals: Sequence[Reveal],
        grants: Sequence[CapabilityGrant],
        *,
        now: datetime | None = None,
        spent_by_grant: Mapping[str, int] | None = None,
    ) -> AdvisoryRecord:
        reasons: list[str] = []
        ceiling = Decision.ACT
        model_seat_ids = sorted(
            member_id
            for member_id, seat in self._seats.items()
            if seat.backing is not SeatBacking.DETERMINISTIC
        )

        for member_id in model_seat_ids:
            if self._seats[member_id].member.role is Role.AUTHORITY:
                reasons.append(
                    f"model-backed seat {member_id} holds AUTHORITY; "
                    "a model cannot authorize action"
                )
                ceiling = Decision.BLOCK

        deterministic: list[Reveal] = []
        advisory: list[Reveal] = []
        for reveal in reveals:
            member_id = reveal.member.member_id
            seat = self._seats.get(member_id)
            if seat is None:
                reasons.append(f"reveal from {member_id} is outside the declared roster")
                ceiling = Decision.BLOCK
            elif reveal.member != seat.member:
                reasons.append(f"reveal identity for {member_id} does not match its declared seat")
                ceiling = Decision.BLOCK
            elif seat.backing is SeatBacking.DETERMINISTIC:
                deterministic.append(reveal)
            else:
                advisory.append(reveal)

        authority = self._kernel.evaluate(
            proposal,
            tuple(deterministic),
            grants,
            now=now,
            spent_by_grant=spent_by_grant,
        )

        reveal_counts = Counter(reveal.member.member_id for reveal in advisory)
        duplicated = sorted(member_id for member_id, count in reveal_counts.items() if count > 1)
        for member_id in duplicated:
            reasons.append(f"duplicate reveal for advisory seat {member_id}")
            ceiling = Decision.BLOCK

        accepted: list[Reveal] = []
        for reveal in advisory:
            member = reveal.member
            try:
                reveal.verify()
            except CommitmentError as exc:
                reasons.append(f"invalid commitment for advisory seat {member.member_id}: {exc}")
                ceiling = Decision.BLOCK
                continue
            accepted.append(reveal)
            if reveal.assessment.veto:
                reasons.append(
                    f"advisory {member.role.value} veto by {member.member_id} "
                    "caps the decision at BLOCK"
                )
                ceiling = Decision.BLOCK
            elif reveal.assessment.recommendation is not Decision.ACT:
                # Categorical BLOCK stays with the roles the kernel grants it to.
                reasons.append(
                    f"advisory {member.role.value} seat {member.member_id} recommends "
                    f"{reveal.assessment.recommendation.value}; the decision is capped at ESCALATE"
                )
                ceiling = _tighter(ceiling, Decision.ESCALATE)

        accepted_ids = tuple(sorted({reveal.member.member_id for reveal in accepted}))
        if accepted_ids:
            reasons.append(
                "advisory seats held out of the evidence pool, score, and effective size: "
                + ", ".join(accepted_ids)
            )
        silent_ids = sorted(set(model_seat_ids) - set(reveal_counts))
        if silent_ids:
            reasons.append("advisory seats without a reveal: " + ", ".join(silent_ids))

        decision = _tighter(authority.decision, ceiling)
        if decision is not authority.decision:
            reasons.append(
                f"advisory ceiling {ceiling.value} tightens the authority decision "
                f"{authority.decision.value} to {decision.value}"
            )

        # With nothing advisory to record, the kernel record is returned untouched, so a
        # deterministic roster keeps the kernel's exact decision digest.
        record = (
            _advised_record(authority, decision, tuple(reasons), tuple(accepted))
            if reasons
            else authority
        )
        return AdvisoryRecord(
            record=record,
            authority_record=authority,
            ceiling=ceiling,
            advisory_member_ids=accepted_ids,
            roster_digest=self._roster_digest,
        )


def _advised_record(
    authority: DecisionRecord,
    decision: Decision,
    reasons: tuple[str, ...],
    accepted: tuple[Reveal, ...],
) -> DecisionRecord:
    member_results = authority.member_results + tuple(
        MemberResult(
            member_id=reveal.member.member_id,
            role=reveal.member.role,
            recommendation=reveal.assessment.recommendation,
            confidence=reveal.assessment.confidence,
            veto=reveal.assessment.veto,
            evidence=reveal.assessment.evidence,
            objections=reveal.assessment.objections,
        )
        for reveal in accepted
    )
    minority_reports = tuple(
        MinorityReport(
            member_id=result.member_id,
            role=result.role,
            recommendation=result.recommendation,
            objections=result.objections,
            evidence=result.evidence,
        )
        for result in member_results
        if result.recommendation is not decision or bool(result.objections)
    )
    draft = replace(
        authority,
        decision=decision,
        reasons=authority.reasons + reasons,
        member_results=member_results,
        minority_reports=minority_reports,
        decision_digest="",
    )
    return replace(
        draft,
        decision_digest=sha256_text(canonical_json(draft.canonical_dict(include_digest=False))),
    )
