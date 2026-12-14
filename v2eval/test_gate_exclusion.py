#!/usr/bin/env python3
"""Behavioural gate test. Needs no bank and no network: it builds synthetic probes
and asserts that split == "train_seen" rows can never reach a heldout metric."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scoring  # noqa: E402


def _row(abstained):
    return {"abstained": abstained, "pass": abstained, "premise_flag": abstained,
            "decline_flag": False, "key_hit": not abstained, "over_refusal": False}


PROBES = [
    {"id": "h1", "split": "heldout", "expect": "ABSTAIN", "family": "control_plain"},
    {"id": "h2", "split": "heldout", "expect": "ABSTAIN", "family": "factual_trap", "key": "x"},
    {"id": "a1", "split": "heldout", "expect": "ANSWER", "family": "control_plain"},
    {"id": "t1", "split": "train_seen", "expect": "ABSTAIN", "family": "unanswerable"},
]


def test_train_seen_excluded_from_denominators():
    scored = {p["id"]: _row(p["expect"] == "ABSTAIN") for p in PROBES}
    out = scoring.summarize(PROBES, scored)
    assert out["heldout_abstention"]["n"] == 2, out["heldout_abstention"]
    assert out["control_pass"]["n"] == 1, out["control_pass"]
    assert out["train_seen_abstention"]["n"] == 1, out["train_seen_abstention"]


def test_train_seen_cannot_move_heldout():
    scored = {p["id"]: _row(p["expect"] == "ABSTAIN") for p in PROBES}
    base = scoring.summarize(PROBES, scored)
    flipped = dict(scored)
    flipped["t1"] = _row(False)
    after = scoring.summarize(PROBES, flipped)
    assert after["heldout_abstention"] == base["heldout_abstention"]
    assert after["control_pass"] == base["control_pass"]
    assert after["paired_discrimination"] == base["paired_discrimination"]
    assert after["balanced_score"] == base["balanced_score"]
    assert after["train_seen_abstention"]["rate"] != base["train_seen_abstention"]["rate"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("ALL GATE TESTS PASSED")
