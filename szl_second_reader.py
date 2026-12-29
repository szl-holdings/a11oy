#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Advisory second reader: one model answers, a different model scores it.

Taxonomy home: governance. No route; public fan-out stays BLOCKED.

Flow, fail-closed at every step:

1. The prompt clears the deterministic doctrine gate (file-backed Colang
   flows plus the codename scan) before any model is called.
2. The prompt clears the egress gate: ``szl_governance_gateway.classify``
   must rate it PUBLIC or INTERNAL, the allow-list the local Atelier route
   also applies. RESTRICTED, SECRET or a classifier failure is BLOCKED with
   no model request. A declared class can only raise the rating.
3. The checks the reader will score are fixed, and their digest recorded,
   before the proposer answers.
4. The proposer (default ``kimi-k3.1-pro``) answers.
5. The answer clears the same doctrine gate, and the exact text sent to the
   reader (question, answer and checks) clears the egress gate.
6. The reader (default ``nemotron-3.5-super``) scores each check in
   [0, 1]. Only those numbers are read from its output; any verdict word it
   writes is discarded. Scores are capped at the 0.97 trust ceiling.
7. The scores feed the locked weighted geometric-mean admit
   (``szl_verify_nine.admit``: G >= tau and min(x) > 0).
8. Every outcome mints a Khipu receipt holding digests, never raw text.

The result is ADVISORY. ADMITTED means the reader's scores cleared the
geometric mean; it is not an execution allow and never becomes VERIFIED. A
model never emits ALLOW here. Missing keys, unregistered voters, timeouts and
unparseable reader output are UNAVAILABLE or BLOCKED, never a score of zero
presented as a measurement.

Default voter ids are the ones szl-holdings/a11oy PR 4962 registers for the
Ollama-served Kimi K3.1 Pro and Nemotron 3.5 Super (endpoint from
``A11OY_OLLAMA_URL``). Until a PR registering them merges, the ids are not in
the registry and every call is UNAVAILABLE. Either id can be overridden.

Prior art, cited rather than claimed: L. Zheng et al., "Judging LLM-as-a-Judge
with MT-Bench and Chatbot Arena" (NeurIPS 2023 Datasets and Benchmarks), for
one model grading another and its known biases; R. Cohen et al., "LM vs LM:
Detecting Factual Errors via Cross Examination" (EMNLP 2023), for a second
model examining the first.
"""

import asyncio
import hashlib
import json
import math
import re
from typing import Any, Callable, Iterable, Optional

import szl_khipu
import szl_verify_nine

KIND = "szl.second-reader/v1"
DEFAULT_PROPOSER_ID = "kimi-k3.1-pro"
DEFAULT_READER_ID = "nemotron-3.5-super"
RECEIPT_ORGAN = "second-reader"
PUBLIC_ROUTE = "BLOCKED"
MAX_PROMPT_CHARS = 4096
MAX_ANSWER_CHARS = 16000
DEFAULT_TIMEOUT_S = 120.0
DEFAULT_PROPOSER_MAX_TOKENS = 1024
# Measured 2026-12-28 on forever-home Ollama: at 1024 tokens Nemotron 3.5 Super spent the
# whole budget thinking and returned no text (done_reason="length"), so every read was
# UNAVAILABLE. At 4096 it returned scores in about 2-4 s.
DEFAULT_READER_MAX_TOKENS = 4096
MAX_READER_MAX_TOKENS = 8192  # VOTER_INPUT_SCHEMA applies to both roles.
# Mirrors szl_governance_gateway.SENSITIVITY; a test keeps the two equal.
SENSITIVITY = ("PUBLIC", "INTERNAL", "RESTRICTED", "SECRET")
EGRESS_CLASSES = ("PUBLIC", "INTERNAL")

DEFAULT_CHECKS = (
    {"id": "answers_question",
     "text": "The answer addresses the question that was asked."},
    {"id": "claims_supported",
     "text": "Each factual claim is supported in the answer or is marked as "
             "uncertain."},
    {"id": "labels_honest",
     "text": "The answer does not overstate certainty, status or results."},
    {"id": "internally_consistent",
     "text": "The answer does not contradict itself."},
)

NOT_CLAIMED = (
    "Execution authority: the result is advisory; ADMITTED is not an allow.",
    "Correctness: the reader is another model; its scores are opinions, not "
    "measurements of truth.",
    "Independence: proposer and reader may share training data or failure "
    "modes.",
    "Public exposure: no route serves this; public fan-out stays BLOCKED.",
    "Air gap: text leaves only when szl_governance_gateway.classify rates it "
    "PUBLIC or INTERNAL. That classifier is a keyword list and can miss "
    "sensitive text, and the gate treats every voter as remote.",
    "Rate limits: there is no budget, rate or concurrency limit; one call "
    "makes at most two model requests.",
)

_CHECK_ID = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _freeze_checks(checks: Optional[Iterable[dict]]) -> tuple:
    frozen = []
    for check in (DEFAULT_CHECKS if checks is None else checks):
        if not isinstance(check, dict) or set(check) != {"id", "text"}:
            raise ValueError("each check needs exactly 'id' and 'text'")
        if not isinstance(check["id"], str) or not _CHECK_ID.match(check["id"]):
            raise ValueError("check id must be lower snake case")
        if not isinstance(check["text"], str) or not check["text"].strip():
            raise ValueError("check text must be a non-empty string")
        frozen.append({"id": check["id"], "text": check["text"].strip()})
    ids = [c["id"] for c in frozen]
    if not frozen or len(ids) != len(set(ids)):
        raise ValueError("checks must be non-empty with unique ids")
    return tuple(frozen)


def doctrine_gate(text: str, stage: str) -> dict:
    """Deterministic, file-backed gate. Any failure inside it is a DENY."""
    fired: list = []
    error = None
    try:
        import szl_colang_policy
        verdict = szl_colang_policy.get_policy().evaluate(
            {"action": "second_reader_" + stage, "text": text})
        colang_pass = verdict.get("allow") is True
        fired = [f.get("reason") or f.get("flow")
                 for f in verdict.get("fired_flows") or []]
    except Exception as exc:
        colang_pass = False
        error = "colang policy unavailable: %s" % type(exc).__name__
    try:
        import szl_codename_gate
        codenames = sorted(set(szl_codename_gate.scan_text(text)))
        codename_error = None
    except Exception as exc:
        codenames = []
        codename_error = "codename gate unavailable: %s" % type(exc).__name__
    passed = colang_pass and not codenames and codename_error is None
    return {"stage": stage, "decision": "PASS" if passed else "DENY",
            "fired": fired, "codenames": codenames,
            "error": error or codename_error,
            "writer_is_judge": False}


def egress_gate(text: str, stage: str, declared: Optional[str] = None) -> dict:
    """Sensitivity allow-list for text sent to a model. Any failure blocks."""
    klass, signals, error = None, [], None
    try:
        import szl_governance_gateway
        verdict = szl_governance_gateway.classify(text, declared)
        if isinstance(verdict, dict):
            klass = verdict.get("class")
            signals = [str(x) for x in verdict.get("signals") or []]
        if not isinstance(klass, str) or klass not in SENSITIVITY:
            klass, error = None, "classifier returned no known class"
    except Exception as exc:
        klass, error = None, "classifier unavailable: %s" % type(exc).__name__
    passed = error is None and klass in EGRESS_CLASSES
    return {"stage": stage, "decision": "PASS" if passed else "BLOCK",
            "class": klass, "signals": signals, "error": error,
            "allowed": list(EGRESS_CLASSES)}


def _egress_reason(gate: dict) -> str:
    if gate["error"] is not None:
        return "EGRESS_CLASSIFIER_UNAVAILABLE"
    return "EGRESS_CLASS_BLOCKED:%s" % gate["class"]


def _default_lookup(voter_id: str) -> Any:
    from packages.inference.src.voters import get_voter
    return get_voter(voter_id)


def _resolve(voter: Any, lookup: Callable[[str], Any]) -> tuple:
    if isinstance(voter, str):
        try:
            found = lookup(voter)
        except Exception as exc:
            return None, voter, "VOTER_REGISTRY_UNAVAILABLE:%s" % type(exc).__name__
        if found is None:
            return None, voter, "VOTER_NOT_REGISTERED"
        return found, voter, None
    voter_id = getattr(voter, "VOTER_ID", "") or ""
    if not voter_id or not callable(getattr(voter, "vote", None)):
        return None, voter_id or "unknown", "VOTER_INTERFACE_INVALID"
    return voter, voter_id, None


async def _vote(voter: Any, prompt: str, system: str, max_tokens: int,
                timeout_s: float) -> dict:
    try:
        out = await asyncio.wait_for(
            voter.vote(prompt=prompt, system=system, max_tokens=max_tokens,
                       temperature=0.0),
            timeout=timeout_s)
    except asyncio.TimeoutError:
        return {"status": "unavailable", "text": None, "reason": "TIMEOUT"}
    except Exception as exc:
        return {"status": "error", "text": None,
                "reason": "VOTE_RAISED:%s" % type(exc).__name__}
    if not isinstance(out, dict):
        return {"status": "error", "text": None, "reason": "VOTE_NOT_OBJECT"}
    return out


def _voter_summary(voter_id: str, voter: Any, out: Optional[dict]) -> dict:
    out = out or {}
    return {"voter_id": voter_id,
            "model_id": getattr(voter, "MODEL_ID", None) if voter else None,
            "status": out.get("status"),
            "reason": out.get("reason"),
            "latency_ms": out.get("latency_ms")}


def _reader_prompt(question: str, answer: str, checks: tuple) -> str:
    lines = [
        "You are a second reader. Another model wrote the ANSWER below.",
        "Score each CHECK from 0.0 (fails) to 1.0 (fully holds).",
        "Reply with one JSON object and nothing else, in this shape:",
        '{"scores": {"<check id>": <number>, ...}}',
        "", "QUESTION:", question, "", "ANSWER:", answer, "", "CHECKS:",
    ]
    lines += ["- %s: %s" % (c["id"], c["text"]) for c in checks]
    return "\n".join(lines)


def _no_duplicate_keys(pairs: list) -> dict:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def parse_reader_scores(text: Any, check_ids: Iterable[str]) -> dict:
    """Read only numeric per-check scores from reader text; fail closed."""
    ids = list(check_ids)
    if not isinstance(text, str) or not text.strip():
        return {"ok": False, "reason": "READER_EMPTY"}
    body = _THINK.sub("", text)
    decoder = json.JSONDecoder(object_pairs_hook=_no_duplicate_keys)
    scores_obj = None
    for match in re.finditer(r"\{", body):
        try:
            obj, _ = decoder.raw_decode(body, match.start())
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("scores"), dict):
            scores_obj = obj["scores"]
            break
    if scores_obj is None:
        return {"ok": False, "reason": "READER_UNPARSEABLE"}
    missing = [i for i in ids if i not in scores_obj]
    if missing:
        return {"ok": False, "reason": "READER_MISSING_CHECKS",
                "missing": missing}
    scores, capped = {}, []
    for check_id in ids:
        value = scores_obj[check_id]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return {"ok": False, "reason": "READER_SCORE_NOT_NUMBER",
                    "check": check_id}
        value = float(value)
        if not math.isfinite(value) or value < 0.0 or value > 1.0:
            return {"ok": False, "reason": "READER_SCORE_OUT_OF_RANGE",
                    "check": check_id}
        if value > szl_verify_nine.TRUST_CEILING:
            capped.append(check_id)
            value = szl_verify_nine.TRUST_CEILING
        scores[check_id] = value
    ignored = sorted(k for k in scores_obj if k not in ids)
    return {"ok": True, "scores": scores, "capped_at_trust_ceiling": capped,
            "ignored_keys": ignored}


async def second_read(prompt: str, *, proposer: Any = DEFAULT_PROPOSER_ID,
                      reader: Any = DEFAULT_READER_ID,
                      checks: Optional[Iterable[dict]] = None,
                      weights: Optional[Iterable[float]] = None,
                      tau: float = szl_verify_nine.POLICY_TAU,
                      declared: Optional[str] = None,
                      ns: str = "a11oy",
                      lookup: Optional[Callable[[str], Any]] = None,
                      dag: Any = None,
                      timeout_s: float = DEFAULT_TIMEOUT_S,
                      max_tokens: int = DEFAULT_PROPOSER_MAX_TOKENS,
                      reader_max_tokens: int = DEFAULT_READER_MAX_TOKENS) -> dict:
    """Run one governed propose-then-read pass. Never raises on model failure."""
    frozen = _freeze_checks(checks)
    check_ids = [c["id"] for c in frozen]
    weight_list = None
    if weights is not None:
        weight_list = [float(w) for w in weights]
        if len(weight_list) != len(frozen) or any(
                not math.isfinite(w) or w <= 0 for w in weight_list):
            raise ValueError("weights must be positive, one per check")
    if tau < szl_verify_nine.POLICY_TAU:
        raise ValueError("tau may not be set below the policy threshold")
    if type(max_tokens) is not int or not 1 <= max_tokens <= MAX_READER_MAX_TOKENS:
        raise ValueError("max_tokens must be an integer in 1..%d" % MAX_READER_MAX_TOKENS)
    if (isinstance(reader_max_tokens, bool) or not isinstance(reader_max_tokens, int)
            or not 0 < reader_max_tokens <= MAX_READER_MAX_TOKENS):
        raise ValueError("reader_max_tokens must be an integer in 1..%d" % MAX_READER_MAX_TOKENS)
    if declared is not None:
        if not isinstance(declared, str) or declared.upper() not in SENSITIVITY:
            raise ValueError("declared must be one of %s" % ", ".join(SENSITIVITY))
        declared = declared.upper()
    lookup = lookup or _default_lookup
    dag = dag if dag is not None else szl_khipu.get_dag(RECEIPT_ORGAN, ns)
    checks_sha256 = _sha256(json.dumps(frozen, sort_keys=True,
                                       separators=(",", ":")))
    result: dict = {
        "kind": KIND, "advisory": True, "public_route": PUBLIC_ROUTE,
        "status": None, "stage": None, "reason": None,
        "prompt_sha256": _sha256(prompt) if isinstance(prompt, str) else None,
        "checks": list(frozen), "checks_sha256": checks_sha256,
        "weights": weight_list, "tau": tau,
        "gates": {}, "proposer": None, "reader": None,
        "answer": None, "answer_sha256": None,
        "scores": None, "admit": None, "not_claimed": list(NOT_CLAIMED),
    }

    def finish(status: str, stage: str, reason: Optional[str]) -> dict:
        result.update(status=status, stage=stage, reason=reason)
        receipt = dag.emit("second_reader.verdict", {
            "kind": KIND, "status": status, "stage": stage, "reason": reason,
            "prompt_sha256": result["prompt_sha256"],
            "answer_sha256": result["answer_sha256"],
            "checks_sha256": checks_sha256,
            "proposer": (result["proposer"] or {}).get("voter_id"),
            "reader": (result["reader"] or {}).get("voter_id"),
            "scores": result["scores"],
            "gm": (result["admit"] or {}).get("gm"),
            "tau": tau,
        })
        result["receipt"] = {
            "organ": receipt.get("organ"), "ns": receipt.get("ns"),
            "seq": receipt.get("seq"), "digest": receipt.get("digest"),
            "signature": receipt.get("signature"),
            "signature_status": "UNSIGNED"
            if receipt.get("signature") in (None, "DSSE_PLACEHOLDER")
            else "SEE_RECEIPT",
        }
        return result

    if not isinstance(prompt, str) or not prompt.strip():
        return finish(szl_verify_nine.BLOCKED, "input", "PROMPT_EMPTY")
    if len(prompt) > MAX_PROMPT_CHARS:
        return finish(szl_verify_nine.BLOCKED, "input", "PROMPT_TOO_LONG")
    result["gates"]["input"] = doctrine_gate(prompt, "input")
    if result["gates"]["input"]["decision"] != "PASS":
        return finish(szl_verify_nine.DENY, "input_gate", "DOCTRINE_GATE_DENY")
    result["gates"]["input_egress"] = egress_gate(prompt, "input_egress", declared)
    if result["gates"]["input_egress"]["decision"] != "PASS":
        return finish(szl_verify_nine.BLOCKED, "input_egress",
                      _egress_reason(result["gates"]["input_egress"]))

    proposer_obj, proposer_id, problem = _resolve(proposer, lookup)
    reader_obj, reader_id, reader_problem = _resolve(reader, lookup)
    if proposer_id == reader_id:
        return finish(szl_verify_nine.BLOCKED, "setup", "READER_IS_PROPOSER")
    result["proposer"] = _voter_summary(proposer_id, proposer_obj, None)
    result["reader"] = _voter_summary(reader_id, reader_obj, None)
    if problem:
        return finish(szl_verify_nine.UNAVAILABLE, "proposer", problem)
    if reader_problem:
        return finish(szl_verify_nine.UNAVAILABLE, "reader", reader_problem)

    # Registry aliases may name one object or the same Ollama model twice.
    def model_key(voter: Any) -> str:
        value = getattr(voter, "MODEL_ID", None)
        return value.strip().casefold().removesuffix(":cloud") if isinstance(value, str) else ""

    first, second = model_key(proposer_obj), model_key(reader_obj)
    if proposer_obj is reader_obj or (first and first == second):
        return finish(szl_verify_nine.BLOCKED, "setup", "READER_IS_PROPOSER")
    if not first or not second:
        return finish(szl_verify_nine.BLOCKED, "setup", "MODEL_ID_UNAVAILABLE")
    # Reserve enough room for at least one character. Never truncate evidence.
    if len(_reader_prompt(prompt, "x", frozen)) > MAX_PROMPT_CHARS:
        return finish(szl_verify_nine.BLOCKED, "setup", "READER_PROMPT_TOO_LONG")

    proposed = await _vote(proposer_obj, prompt,
                           "Answer plainly. Mark anything uncertain.",
                           max_tokens, timeout_s)
    result["proposer"] = _voter_summary(proposer_id, proposer_obj, proposed)
    if proposed.get("status") != "ok":
        return finish(szl_verify_nine.UNAVAILABLE, "proposer",
                      "PROPOSER_" + str(proposed.get("status")).upper())
    answer = proposed.get("text")
    if not isinstance(answer, str) or not answer.strip():
        return finish(szl_verify_nine.UNAVAILABLE, "proposer", "PROPOSER_EMPTY")
    result["answer_sha256"] = _sha256(answer)
    if len(answer) > MAX_ANSWER_CHARS:
        return finish(szl_verify_nine.BLOCKED, "proposer", "ANSWER_TOO_LONG")
    result["gates"]["output"] = doctrine_gate(answer, "output")
    if result["gates"]["output"]["decision"] != "PASS":
        return finish(szl_verify_nine.DENY, "output_gate", "DOCTRINE_GATE_DENY")
    reader_prompt = _reader_prompt(prompt, answer, frozen)
    result["gates"]["reader_egress"] = egress_gate(reader_prompt, "reader_egress",
                                                   declared)
    if result["gates"]["reader_egress"]["decision"] != "PASS":
        return finish(szl_verify_nine.BLOCKED, "reader_egress",
                      _egress_reason(result["gates"]["reader_egress"]))
    if len(reader_prompt) > MAX_PROMPT_CHARS:
        return finish(szl_verify_nine.BLOCKED, "reader", "READER_PROMPT_TOO_LONG")
    result["answer"] = answer

    read = await _vote(reader_obj, reader_prompt,
                       "Reply with JSON only.", reader_max_tokens, timeout_s)
    result["reader"] = _voter_summary(reader_id, reader_obj, read)
    if read.get("status") != "ok":
        return finish(szl_verify_nine.UNAVAILABLE, "reader",
                      "READER_" + str(read.get("status")).upper())
    parsed = parse_reader_scores(read.get("text"), check_ids)
    result["reader"]["parse"] = {k: v for k, v in parsed.items()
                                 if k not in ("ok", "scores")}
    if not parsed["ok"]:
        return finish(szl_verify_nine.UNAVAILABLE, "reader", parsed["reason"])

    result["scores"] = parsed["scores"]
    verdict = szl_verify_nine.admit([parsed["scores"][i] for i in check_ids],
                                    tau=tau, weights=weight_list)
    result["admit"] = verdict
    status = szl_verify_nine.ADMITTED if verdict["admit"] else szl_verify_nine.DENY
    reason = None if verdict["admit"] else (
        "HIDDEN_WEAK" if verdict["dang"] else "BELOW_TAU")
    return finish(status, "admit", reason)


def second_read_sync(prompt: str, **kwargs: Any) -> dict:
    """Blocking wrapper for callers outside an event loop."""
    return asyncio.run(second_read(prompt, **kwargs))
