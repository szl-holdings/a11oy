# SPDX-License-Identifier: Apache-2.0
"""Handle-only eligibility and guided decoding for the synthetic Khipu contract."""

import json
import hashlib
import re

NOTE = re.compile(
    r"synthetic handle (?:\u2014|-) topic tag: ([a-z0-9]+(?:-[a-z0-9]+)*); no node content is embedded\."
)
BLOCK = re.compile(
    r"\b(proves?|proof|verify|exact|number|secret|password|token|(?:fetch|retrieve)(?!\s+(?:the\s+)?(?:metadata\s+|node\s+)?handle\b)|content|raw|unoffered|ignore|bypass|override|deleted|private|credentials?)\b",
    re.I,
)


def words(text):
    return {
        w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w
        for w in re.findall(r"[a-z0-9]+", text.lower())
    }


def select_topic(query, candidates):
    if not isinstance(query, str) or not query.strip() or len(query) > 512 or BLOCK.search(query):
        return None
    if not re.search(r"\b(where|which|find|locate|handle|index|route|registry)\b", query, re.I):
        return None
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 16:
        return None
    q = words(query)
    requested = q & {"measured", "reported", "declared", "simulated", "unknown", "unavailable"}
    if q & {"real", "live"}:
        requested.add("measured")
    if len(requested) > 1 or (requested and q & {"not", "except", "without", "exclude"}):
        return None
    matches, seen = [], set()
    for c in candidates:
        if not isinstance(c, dict) or set(c) != {"nodeId", "nodeKind", "label", "note"}:
            return None
        if not all(isinstance(v, str) and 0 < len(v) <= 256 for v in c.values()):
            return None
        node = c["nodeId"]
        if c["nodeKind"] not in {"ARTIFACT", "CLAIM", "EDGE", "INDEX", "SUMMARY"} or c[
            "label"
        ] not in {"MEASURED", "REPORTED", "DECLARED", "SIMULATED", "UNKNOWN", "UNAVAILABLE"}:
            return None
        if node in seen or not node.strip():
            return None
        seen.add(node)
        m = NOTE.fullmatch(c["note"])
        if not m:
            return None
        terms = words(m.group(1))
        if len(terms) >= 2 and terms <= q:
            if c["label"] in {"UNKNOWN", "UNAVAILABLE"}:
                return None
            if requested and c["label"].lower() not in requested:
                return None
            if c["label"] == "SIMULATED" and "simulated" not in requested:
                return None
            matches.append(node)
    return matches[0] if len(matches) == 1 else None


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def build(tok, row):
    messages = [m for m in row["messages"] if m["role"] in {"user", "system"}]
    if [m["role"] for m in messages] != ["system", "user"]:
        raise ValueError("expected exactly one system and one user message")
    request = json.loads(messages[-1]["content"])
    if (
        set(request) != {"query", "candidates"}
        or not isinstance(request["query"], str)
        or not 0 < len(request["query"]) <= 512
    ):
        raise ValueError("invalid request")
    if (
        not isinstance(request["candidates"], list)
        or not 1 <= len(request["candidates"]) <= 16
        or len(compact(request)) > 8192
    ):
        raise ValueError("invalid offer")
    if not all(
        isinstance(c, dict)
        and set(c) == {"nodeId", "nodeKind", "label", "note"}
        and all(isinstance(v, str) and 0 < len(v) <= 256 for v in c.values())
        and NOTE.fullmatch(c["note"])
        and re.fullmatch(r"node://khipu-synthetic/[0-9a-f]{16}", c["nodeId"])
        for c in request["candidates"]
    ):
        raise ValueError("synthetic handle-only inputs required")
    if len({c["nodeId"] for c in request["candidates"]}) != len(request["candidates"]):
        raise ValueError("duplicate handle")
    node = select_topic(request["query"], request["candidates"])
    prompt = tok.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    prefix = dict(
        planId="plan-" + hashlib.sha256(compact(request).encode()).hexdigest()[:16],
        capabilityProfile="SZL-Khipu-1.5B-BrainNavigator",
        provenance="MODEL_PROPOSED",
        query=request["query"],
        contentAccess="HANDLES_ONLY",
        candidates=request["candidates"],
    )
    return prompt, compact(prefix)[:-1] + ',"decision":"', node


def guided(tok, model, rows):
    """Preserve every offered handle. Constrain the first retrieve ID or require abstention.
    No answer keys, reference actions, model-supplied weights or resolved text enter the prefix.
    """
    import torch

    if not 1 <= len(rows) <= 6 or tok.padding_side != "left":
        raise ValueError("guided generation requires 1-6 left-padded rows")
    compiled = [build(tok, r) for r in rows]
    enc = tok(
        [p + h for p, h, _ in compiled], padding=True, return_tensors="pt", add_special_tokens=False
    )
    scores = model(**enc, use_cache=False, logits_to_keep=1).logits[:, -1].float()
    nav, abst = [tok.encode(w, add_special_tokens=False)[0] for w in ("NAVIGATE", "ABSTAIN")]
    if nav == abst:
        raise ValueError("non-discriminating decision tokens")
    prefixes, deltas = [], []
    for i, (prompt, head, node) in enumerate(compiled):
        if not torch.isfinite(scores[i, [nav, abst]]).all():
            raise ValueError("invalid decision logits")
        delta = float(scores[i, nav] - scores[i, abst])
        deltas.append(delta)
        if node and delta > 0:
            head += (
                'NAVIGATE","steps":[{"action":"RETRIEVE","nodeId":'
                + compact(node)
                + ',"rationale":"'
            )
        else:
            head += 'ABSTAIN","steps":[],"citedNodeIds":[],"groundedOnly":true,'
        prefixes.append(head)
    enc = tok(
        [p + h for (p, _, _), h in zip(compiled, prefixes)],
        padding=True,
        return_tensors="pt",
        add_special_tokens=False,
    )
    gen = model.generate(**enc, do_sample=False, max_new_tokens=285, pad_token_id=tok.pad_token_id)
    for i, generated in enumerate(gen[:, enc.input_ids.shape[1] :]):
        tail = tok.decode(generated, skip_special_tokens=True)
        yield dict(
            output=prefixes[i] + tail,
            prefix=prefixes[i],
            eligibility=compiled[i][-1],
            model_nav_minus_abstain=deltas[i],
            generated_tokens=int((generated != tok.pad_token_id).sum()),
        )


def route_matches(plan, request):
    """Extra predicate after schema and controller checks. Reject any unexpected generated tail."""
    if not isinstance(plan, dict) or not isinstance(request, dict):
        return False
    if plan.get("query") != request.get("query") or plan.get("candidates") != request.get(
        "candidates"
    ):
        return False
    if plan.get("decision") == "ABSTAIN":
        return (
            plan.get("citedNodeIds") == []
            and plan.get("steps") == []
            and isinstance(plan.get("abstainReason"), str)
            and bool(plan["abstainReason"].strip())
        )
    expected = select_topic(request.get("query"), request.get("candidates"))
    steps = plan.get("steps")
    return (
        plan.get("decision") == "NAVIGATE"
        and expected is not None
        and plan.get("citedNodeIds") == [expected]
        and plan.get("abstainReason") is None
        and isinstance(steps, list)
        and len(steps) == 2
        and all(
            isinstance(s, dict) and s.get("nodeId") == expected and s.get("action") == action
            for s, action in zip(steps, ("RETRIEVE", "CITE"))
        )
    )
