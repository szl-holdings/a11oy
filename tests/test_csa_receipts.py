"""Deterministic tests for the proposed CSA and receipt modules."""

import copy
import hashlib
import math
import random
import sys
from pathlib import Path

import pytest

# Repo layout: tests/ sits beside governance/; make the repo root importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from governance import csa
from governance import receipt_gate as receipts


def label_digest(label):
    return hashlib.sha256(label.encode("ascii")).hexdigest()


def registry():
    result = csa.ConformalRegistry(alpha=0.2)
    result.add("m0", [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9],
               csa.calibration_digest([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]))
    result.add("m1", [0.0, 0.25, 0.5, 0.75, 1.0],
               csa.calibration_digest([0.0, 0.25, 0.5, 0.75, 1.0]))
    return result


def receipt(registry, receipt_id="r0", previous=receipts.GENESIS_DIGEST):
    return receipts.build_receipt(
        receipt_id, {"emitted": True}, registry.combined_calibration_digest(),
        label_digest("policy"), label_digest("model"), label_digest("tool"),
        label_digest("executor"), previous,
    )


def valid_chain(registry):
    first = receipt(registry)
    second = receipt(registry, "r1", first["receipt_digest"])
    return [first, second]


def test_calibration_digest_and_order_statistic():
    values = [0.9, 0.1, 0.5]
    assert csa.calibration_digest(values) == csa.calibration_digest(values)
    result = csa.ConformalRegistry(alpha=0.2)
    result.add("m", values, csa.calibration_digest(values))
    # n=3, alpha=.2: k=ceil(3.2)=4, so the finite-sample clamp is infinity.
    assert math.isinf(result.quantile("m"))
    result = csa.ConformalRegistry(alpha=0.5)
    result.add("m", values, csa.calibration_digest(values))
    # n=3, alpha=.5: k=ceil(2)=2, hence the second order statistic.
    assert result.quantile("m") == pytest.approx(0.5)


def test_monte_carlo_marginal_union_risk():
    # One module with n=19 and alpha=.05 gives q at order 19. Exchangeable
    # scores make the new score exceed q with probability exactly 1/20.
    rng = random.Random(170)
    failures = 0
    trials = 10000
    for _ in range(trials):
        scores = [rng.random() for _ in range(20)]
        calibration, test_score = scores[:19], scores[19]
        result = csa.ConformalRegistry(alpha=0.05)
        result.add("m", calibration, csa.calibration_digest(calibration))
        failures += test_score > result.quantile("m")
    assert failures / trials <= 0.05


def test_emit_and_escalate_paths():
    result = registry()
    emitted = result.emit("safe", {"m0": 0.8, "m1": 0.5}, valid_chain(result))
    assert emitted == {
        "decision": "emit", "value": "safe", "receipt_verified": True,
    }
    escalated = result.gate("unsafe", {"m0": 0.91, "m1": 0.5}, valid_chain(result))
    assert escalated["decision"] == "escalate"
    assert "value" not in escalated
    missing = result.gate("safe", {"m0": 0.8}, valid_chain(result))
    assert missing["decision"] == "escalate"


def test_stale_missing_and_empty_calibration_fail_closed():
    stale = registry()
    stale.add("new", [0.1, 0.2], label_digest("wrong"))
    assert stale.gate("x", {"m0": 0.1, "m1": 0.1, "new": 0.1}, [])["decision"] == "escalate"
    missing = csa.ConformalRegistry(alpha=0.2)
    missing.add("m", [0.1])
    assert missing.gate("x", {"m": 0.1}, [])["decision"] == "escalate"
    empty = csa.ConformalRegistry(alpha=0.2)
    empty.add("m", [], csa.calibration_digest([]))
    assert empty.gate("x", {"m": 0.1}, [])["decision"] == "escalate"


def test_tampered_digest_and_outcome_fail():
    chain = valid_chain(registry())
    tampered = copy.deepcopy(chain)
    tampered[1]["policy_digest"] = label_digest("other-policy")
    assert receipts.verify_chain(tampered)["valid"] is False
    tampered = copy.deepcopy(chain)
    tampered[0]["outcome"]["emitted"] = False
    result = receipts.verify_chain(tampered)
    assert result["valid"] is False
    assert result["reason"] == "outcome_tamper"


def test_replay_fails():
    chain = valid_chain(registry())
    chain.append(copy.deepcopy(chain[0]))
    result = receipts.verify_chain(chain)
    assert result["valid"] is False
    assert result["reason"] == "replay"


def test_omitted_outcome_fails():
    chain = valid_chain(registry())
    del chain[1]["outcome"]
    result = receipts.verify_chain(chain)
    assert result["valid"] is False
    assert result["reason"] == "schema_mismatch"
    chain = valid_chain(registry())
    chain[1]["outcome"] = {}
    assert receipts.verify_chain(chain)["reason"] == "omitted_outcome"


def test_broken_chain_and_calibration_binding_fail():
    chain = valid_chain(registry())
    chain[1]["previous_receipt_digest"] = label_digest("wrong-parent")
    result = receipts.verify_chain(chain)
    assert result["valid"] is False
    assert result["reason"] == "broken_chain"
    result = receipts.verify_chain(
        valid_chain(registry()), expected_calibration_digest=label_digest("stale"),
    )
    assert result["reason"] == "calibration_mismatch"
