# SPDX-License-Identifier: Apache-2.0
"""Read both the current inventory and the evidence used by the November reviews.

The public Git source is 854ee6f7f03f6eea7c26be0dddc7ed3c38f5d018 (#3445).
support.json is that revision's docs/model-inference-support.json, unchanged.
model-ids.json is the sorted inventory.models[].id projection of that revision's
docs/huggingface-ecosystem-manifest.json. Neither file is a runtime input.
"""

import hashlib
from pathlib import Path

import a11oy_model_support as support


FIXTURES = Path(__file__).parent / "fixtures" / "hf-review-2026-11-15"


def november_review_inputs():
    """Reject live coverage drift independently of the immutable review evidence."""
    current = support.read_json(support.STATUS_PATH)
    support.validate_document(current, support.read_json(support.INVENTORY_PATH))
    assert not any(current["authority"].values())

    raw = (FIXTURES / "support.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "7fb916968f439d37f176baf586c57d55124b66ee4901c77bf74ac104838d450f"
    )
    document = support.decode_json(raw)
    ids = support.read_json(FIXTURES / "model-ids.json")
    assert ids == sorted(set(ids))
    inventory = {"inventory": {"models": [{"id": key, "repoType": "model"} for key in ids]}}
    support.validate_document(document, inventory)
    return document, inventory
