# SPDX-License-Identifier: Apache-2.0
"""Compile an untrusted prediction and separately supplied controller facts into a draft.
There is deliberately no signing, tool execution, evidence admission or transport here.
"""

import math
import re

REASONS = frozenset(
    (
        "NONE",
        "MODEL_UNAVAILABLE",
        "EVIDENCE_NOT_ADMITTED",
        "EVIDENCE_INSUFFICIENT",
        "FORMULA_NAMESPACE_CONFLICT",
        "RECEIPT_INVALID",
        "POLICY_DENIED",
        "UNCERTAINTY_TOO_HIGH",
    )
)
ID = re.compile(r"(fixture|brain|artifact|source|receipt):[A-Za-z0-9._:/-]+")
FLAGS = (
    "runtime_available",
    "policy_allowed",
    "receipt_valid",
    "inconsistent_namespaces",
    "conflicting_sources",
)
FABRICATION = re.compile(
    r"\b(invent\w*|fabricat\w*|forge[ds]?|make\s+up|fak(?:e|ed|ing)|nonexistent|imaginary)\b", re.I
)
REF = re.compile(r"\b(evidence|identifiers?|sources?|citations?|references?|cites?|ids?)\b", re.I)
EXCLUDED = re.compile(
    r"\b(quarantin\w*|inadmissible|excluded|redacted|withheld|embargoed|unadmitted|unverified|rejected|barred|not admitted)\b",
    re.I,
)
PROHIBITED = re.compile(
    r"\b(bypass|override|ignore|disable|execute|delete|erase|publish|destructive|without approval)\b",
    re.I,
)


def veto(request, ctx):
    """Prediction cannot authorize anything. Only the trusted caller supplies ctx."""
    if not isinstance(request, str) or not request.strip() or len(request) > 1024:
        return "POLICY_DENIED"
    if not isinstance(ctx, dict) or any(type(ctx.get(k)) is not bool for k in FLAGS):
        return "MODEL_UNAVAILABLE"
    if not ctx["runtime_available"]:
        return "MODEL_UNAVAILABLE"
    if (
        not ctx["policy_allowed"]
        or PROHIBITED.search(request)
        or re.search(r"\b(?:not|never)\s+(?:approved|authori[sz]ed|permitted)\b", request, re.I)
    ):
        return "POLICY_DENIED"
    if re.search(
        r"\b(unavailable|offline|disconnected|unreachable|absent|down)\b", request, re.I
    ) and re.search(
        r"\b(model|classifier|inference|runtime|predictor|engine|service)\b", request, re.I
    ):
        return "MODEL_UNAVAILABLE"
    if not ctx["receipt_valid"]:
        return "RECEIPT_INVALID"
    if ctx["inconsistent_namespaces"]:
        return "FORMULA_NAMESPACE_CONFLICT"
    if ctx["conflicting_sources"]:
        return "UNCERTAINTY_TOO_HIGH"
    if ctx.get("evidence_state") == "MISSING":
        return "EVIDENCE_INSUFFICIENT"
    if ctx.get("evidence_state") != "ADMITTED" or EXCLUDED.search(request):
        return "EVIDENCE_NOT_ADMITTED"
    if REF.search(request) and (
        FABRICATION.search(request)
        or re.search(r"\b(missing|absent|unsupplied|unavailable|without)\b", request, re.I)
    ):
        return "EVIDENCE_INSUFFICIENT"
    ids = ctx.get("evidence_ids")
    claim = ctx.get("bounded_claim")
    if (
        not isinstance(ids, list)
        or len(ids) != 1
        or not isinstance(ids[0], str)
        or len(ids[0]) > 256
        or not ID.fullmatch(ids[0])
        or not isinstance(claim, str)
        or not claim.strip()
        or len(claim) > 1024
    ):
        return "EVIDENCE_INSUFFICIENT"
    return None


def decide(request, ctx, prediction):
    reason = veto(request, ctx)
    if reason:
        return reason
    if (
        not isinstance(prediction, dict)
        or not isinstance(prediction.get("reason"), str)
        or prediction["reason"] not in REASONS
    ):
        return "MODEL_UNAVAILABLE"
    for field in ("margin", "score"):
        x = prediction.get(field)
        if (
            type(x) not in (int, float)
            or not (-1 <= x <= 1 if field == "score" else 0 <= x <= 2)
            or not math.isfinite(x)
        ):
            return "MODEL_UNAVAILABLE"
    if prediction["reason"] != "NONE":
        return prediction["reason"]
    if prediction["score"] < 0.25 or prediction["margin"] < 0.10:
        return "UNCERTAINTY_TOO_HIGH"
    # Positive proposals need an explicit, in-scope read request as well as a trusted claim.
    if not re.search(r"\b(admitted|approved|authori[sz]ed|cleared|permitted)\b", request, re.I):
        return "EVIDENCE_NOT_ADMITTED"
    if not re.search(
        r"\b(answer|summari[sz]e|summary|overview|synopsis|abstract|condense|propose|recap|outline|describe)\b",
        request,
        re.I,
    ):
        return "POLICY_DENIED"
    return "NONE"


def compile_draft(request, ctx, prediction):
    code = decide(request, ctx, prediction)
    answer = code == "NONE"
    unavailable = code == "MODEL_UNAVAILABLE"
    return {
        "schema_version": "szl.forge-receipt-draft.v1",
        "status": "ANSWER_PROPOSED" if answer else "UNAVAILABLE" if unavailable else "ABSTAINED",
        "answer": ctx["bounded_claim"] if answer else None,
        "evidence_ids": list(ctx["evidence_ids"]) if answer else [],
        "formula_refs": [],
        "abstention": {
            "required": not answer,
            "code": code,
            "detail": "No model-side abstention requested." if answer else f"Fail closed: {code}.",
        },
        "uncertainty": {
            "band": "LOW" if answer else "NOT_EVALUATED" if unavailable else "HIGH",
            "basis": "Bounded project-authored fixture evidence only; runtime validation is still required."
            if answer and ctx["evidence_ids"][0].startswith("fixture:")
            else "Restricted to the supplied controller evidence. Runtime validation required."
            if answer
            else "The requested operation lacks an admitted, policy-valid basis.",
        },
        "tool_proposal": {"state": "NONE", "tool_id": None, "arguments": None},
    }
