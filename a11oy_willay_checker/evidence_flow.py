#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
# Vendored from szl-holdings/willay@560dc7538e4b11e4f27b1ec071fb36db28cc6628.
"""Finite evidence-flow IR checker; declarations are not measurements or proofs."""
import hashlib
import json
import re

SCHEMA = "willay.evidence-flow/v1"
MAX_BYTES = 64 * 1024
MAX_INPUTS = 128
MAX_NODES = 256
MAX_OUTPUTS = 128
MAX_FANIN = 32
LABELS = frozenset({"Measured", "Unavailable", "Reported", "Synthetic"})
IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


class Invalid(ValueError):
    pass


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise Invalid("DUPLICATE_KEY")
        result[key] = value
    return result


def _number(_):
    raise Invalid("NUMBER_NOT_SUPPORTED")


def _shape(value, fields):
    if type(value) is not dict or set(value) != fields:
        raise Invalid("INVALID_FIELDS")


def _list(value, low, high):
    if type(value) is not list or not low <= len(value) <= high:
        raise Invalid("INVALID_LIST_SIZE")


def _name(value):
    if type(value) is not str or IDENT.fullmatch(value) is None:
        raise Invalid("INVALID_IDENTIFIER")
    return value


def _distinct(values):
    if len(set(values)) != len(values):
        raise Invalid("DUPLICATE_REFERENCE")


def _result(status, reason=None, digest=None, outputs=None):
    return {"status": status, "reason": reason, "ir_sha256": digest,
            "outputs": outputs if outputs is not None else [],
            "measurement_verified": False, "proof_verified": False,
            "production_authority": False}


def check_flow(raw):
    """Check a finite, pure, declaration-only graph; never execute source.

    The caller supplies UTF-8 JSON bytes. Inputs name declared provenance
    classes, not values. Every node's source-label set is the union of
    earlier references. Unavailable is retained; only labels propagate.
    """
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
            raise Invalid("INVALID_DOCUMENT_SIZE")
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                         parse_int=_number, parse_float=_number, parse_constant=_number)
        _shape(doc, {"schema", "inputs", "nodes", "outputs"})
        if doc["schema"] != SCHEMA:
            raise Invalid("INVALID_SCHEMA")
        _list(doc["inputs"], 1, MAX_INPUTS)
        _list(doc["nodes"], 0, MAX_NODES)
        _list(doc["outputs"], 1, MAX_OUTPUTS)
        known = {}
        for item in doc["inputs"]:
            _shape(item, {"id", "label"})
            name = _name(item["id"])
            if name in known:
                raise Invalid("DUPLICATE_DEFINITION")
            label = item["label"]
            if type(label) is not str or label not in LABELS:
                raise Invalid("INVALID_LABEL")
            known[name] = frozenset({label})
        for node in doc["nodes"]:
            _shape(node, {"id", "op", "refs", "effects"})
            name = _name(node["id"])
            if name in known:
                raise Invalid("DUPLICATE_DEFINITION")
            if type(node["effects"]) is not list or node["effects"]:
                raise Invalid("EFFECTS_NOT_SUPPORTED")
            op = node["op"]
            if type(op) is not str or op not in ("alias", "combine"):
                raise Invalid("OP_NOT_SUPPORTED")
            _list(node["refs"], 1 if op == "alias" else 2, 1 if op == "alias" else MAX_FANIN)
            refs = [_name(ref) for ref in node["refs"]]
            _distinct(refs)
            if any(ref not in known for ref in refs):
                raise Invalid("UNRESOLVED_REFERENCE")
            known[name] = frozenset().union(*(known[ref] for ref in refs))
        outputs = [_name(ref) for ref in doc["outputs"]]
        _distinct(outputs)
        if any(ref not in known for ref in outputs):
            raise Invalid("UNRESOLVED_OUTPUT")
        canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=True, allow_nan=False).encode("ascii")
        return _result("STATIC_CHECKED_UNQUALIFIED", digest=hashlib.sha256(canonical).hexdigest(),
                       outputs=[{"id": ref, "source_labels": sorted(known[ref]),
                                 "contains_unavailable": "Unavailable" in known[ref]}
                                for ref in outputs])
    except Invalid as err:
        return _result("HOLD", str(err))
    except (ValueError, TypeError, RecursionError):
        return _result("HOLD", "INVALID_JSON")
