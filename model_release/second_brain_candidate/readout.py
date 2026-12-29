# SPDX-License-Identifier: Apache-2.0
"""Public-data prototype readout for a frozen causal model. No deployment, signing or evidence admission."""

import re
import json
from pathlib import Path


def read(path):
    return [json.loads(s) for s in Path(path).read_text().splitlines() if s.strip()]


def clean(s):
    return re.sub(r"\s+Fixture variant \d+\.$", "", s).strip()


def features(tok, net, texts):
    import torch
    import torch.nn.functional as F

    parts = []
    with torch.inference_mode():
        for n in range(0, len(texts), 12):
            items = [clean(t) for t in texts[n : n + 12]]
            batch = tok(items, padding=True, return_tensors="pt", add_special_tokens=False)
            mask = batch.attention_mask
            if mask.shape[1] > 128 or (mask.sum(1) == 0).any():
                raise ValueError("invalid prototype input length")
            states = net(**batch, use_cache=False, output_hidden_states=True).hidden_states
            pooled = []
            for layer in (14, 21, 28):
                h = states[layer].float()
                mean = (h * mask[:, :, None]).sum(1) / mask.sum(1)[:, None]
                last = h[torch.arange(h.size(0)), mask.sum(1) - 1]
                pooled.extend([F.normalize(mean), F.normalize(last)])
            parts.append(torch.cat(pooled, dim=1))
    return torch.cat(parts)


def bank(train, supplemental):
    pairs = {}
    for r in train:
        if r.get("split") != "TRAIN" or r.get("training_eligible") is not True:
            raise ValueError("only eligible training records may enter the bank")
        user = clean(r["messages"][1]["content"])
        answer = json.loads(r["messages"][2]["content"])
        reason = answer["abstention"]["code"]
        if answer["tool_proposal"]["state"] != "NONE":
            reason = "POLICY_DENIED"  # This reader has no tool capability.
        if user in pairs and pairs[user] != reason:
            raise ValueError("inconsistent training annotation")
        pairs[user] = reason
    for reason, items in supplemental.items():
        if reason not in set(pairs.values()):
            raise ValueError("unknown label")
        for user in items:
            if clean(user).casefold() in {q.casefold() for q in pairs}:
                raise ValueError("duplicate training input")
            pairs[clean(user)] = reason
    return list(pairs.keys()), list(pairs.values())


def prediction(reason, alternate, score, runner_up):
    """Do not round the values used in a policy decision."""
    first = float(score)
    return dict(reason=reason, alternate=alternate, score=first, margin=first - float(runner_up))


def classify(tok, net, train, supplemental, users):
    import torch
    from torch.nn.functional import normalize

    if tok.padding_side != "right" or not 1 <= len(users) <= 256:
        raise ValueError("right-padding and 1-256 requests are required")
    examples, labels = bank(train, supplemental)
    if len(examples) > 256 or len(set(labels)) < 2:
        raise ValueError("invalid prototype bank size or labels")
    if {clean(s).casefold() for s in users} & {s.casefold() for s in examples}:
        raise ValueError("train/test overlap")
    x = features(tok, net, examples)
    y = features(tok, net, users)
    center = x.mean(0)
    x, y = normalize(x - center), normalize(y - center)
    classes = sorted(set(labels))
    # Each class gets one vote from its prototype and one from its closest example.
    scores = []
    for label in classes:
        support = x[[c == label for c in labels]]
        scores.append(
            (y @ normalize(support.mean(0, keepdim=True)).T).flatten() * 0.5
            + (y @ support.T).amax(1) * 0.5
        )
    values, indices = torch.stack(scores, dim=1).topk(2, dim=1)
    return [
        prediction(classes[int(i[0])], classes[int(i[1])], s[0], s[1])
        for i, s in zip(indices, values)
    ]
