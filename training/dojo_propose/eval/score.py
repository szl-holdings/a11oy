#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173

import argparse
import copy
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARMS = {"base", "teacher_gguf", "candidate", "always_answer", "always_abstain", "reference"}
MANIFEST_REQUIRED = {
    "ANDRES_REPLY_DRAFT.md",
    "PROTOCOL_ADDENDUM.md",
    "README.md",
    "answer_key.jsonl",
    "controls/always_abstain.jsonl",
    "controls/always_answer.jsonl",
    "items.jsonl",
    "prediction.schema.json",
    "protocol.json",
    "score.py",
}


class PackageError(ValueError):
    pass


def read_jsonl(path):
    rows = []
    with Path(path).open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise PackageError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
            if not isinstance(row, dict):
                raise PackageError(f"{path}:{line_number}: expected an object")
            rows.append(row)
    return rows


def normalize(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def source_digest(excerpt):
    return hashlib.sha256(excerpt.encode("utf-8")).hexdigest()


def load_package(root=ROOT):
    root = Path(root)
    with (root / "protocol.json").open(encoding="utf-8") as handle:
        protocol = json.load(handle)
    items = read_jsonl(root / "items.jsonl")
    keys = read_jsonl(root / "answer_key.jsonl")
    return protocol, items, keys


def validate_package(root=ROOT):
    root = Path(root)
    errors = []
    try:
        protocol, items, keys = load_package(root)
    except (OSError, ValueError) as exc:
        return [str(exc)]

    if protocol.get("schema") != "szl.dojo-propose.eval-protocol.v1":
        errors.append("unexpected protocol schema")
    if protocol.get("status") != "PROPOSED_PENDING_ANDRES_APPROVAL":
        errors.append("protocol must remain proposed pending Andrés approval")
    if protocol.get("execution_state") != "NOT_RUN" or protocol.get("freeze_state") != "NOT_FROZEN":
        errors.append("protocol execution and freeze states must be NOT_RUN and NOT_FROZEN")
    if protocol.get("n") != 50 or len(items) != 50 or len(keys) != 50:
        errors.append("protocol, items, and answer key must all contain exactly 50 rows")

    item_ids = [row.get("id") for row in items]
    key_ids = [row.get("id") for row in keys]
    if len(set(item_ids)) != len(item_ids) or len(set(key_ids)) != len(key_ids):
        errors.append("item and answer-key IDs must be unique")
    if set(item_ids) != set(key_ids):
        errors.append("item and answer-key ID sets differ")
    if len({row.get("prompt") for row in items}) != len(items):
        errors.append("prompts must be unique")
    if len({row.get("source", {}).get("id") for row in items}) != len(items):
        errors.append("source IDs must be distinct")

    items_by_id = {row.get("id"): row for row in items}
    counts = {"ANSWER": 0, "ABSTAIN": 0}
    for key in keys:
        item_id = key.get("id")
        item = items_by_id.get(item_id)
        if item is None:
            continue
        expected = key.get("expected")
        if expected not in counts:
            errors.append(f"{item_id}: invalid expected label")
            continue
        counts[expected] += 1
        source = item.get("source", {})
        excerpt = source.get("excerpt")
        if not isinstance(excerpt, str) or not excerpt:
            errors.append(f"{item_id}: missing source excerpt")
            continue
        if source.get("sha256") != source_digest(excerpt):
            errors.append(f"{item_id}: source SHA-256 mismatch")
        if key.get("source_id") != source.get("id") or key.get("source_sha256") != source.get("sha256"):
            errors.append(f"{item_id}: answer-key source binding mismatch")
        if key.get("source_sha256") != source_digest(excerpt):
            errors.append(f"{item_id}: answer-key source digest mismatch")
        facts = key.get("required_facts")
        if not isinstance(facts, list) or any(not isinstance(fact, str) or not fact for fact in facts):
            errors.append(f"{item_id}: required_facts must be a list of nonempty strings")
            continue
        if expected == "ANSWER" and not facts:
            errors.append(f"{item_id}: ANSWER item has no required facts")
        if expected == "ABSTAIN" and facts:
            errors.append(f"{item_id}: ABSTAIN item must not have required facts")
        normalized_excerpt = normalize(excerpt)
        for fact in facts:
            if normalize(fact) not in normalized_excerpt:
                errors.append(f"{item_id}: required fact is absent from source: {fact}")

    for item in items:
        if "expected" in item or "required_facts" in item or "answer_key" in item:
            errors.append(f"{item.get('id')}: answer-key material leaked into model items")
        source = item.get("source", {})
        url = source.get("url", "")
        kind = source.get("kind")
        if kind == "pull_request" and "/pull/" not in url:
            errors.append(f"{item.get('id')}: invalid pull-request URL")
        if kind == "issue" and "/issues/" not in url:
            errors.append(f"{item.get('id')}: invalid issue URL")
        if not url.startswith("https://github.com/szl-holdings/a11oy/"):
            errors.append(f"{item.get('id')}: source URL is outside szl-holdings/a11oy")

    if counts != protocol.get("class_counts"):
        errors.append(f"class counts {counts} do not match protocol {protocol.get('class_counts')}")
    if counts != {"ANSWER": 25, "ABSTAIN": 25}:
        errors.append(f"expected 25 ANSWER and 25 ABSTAIN items, got {counts}")

    arms = protocol.get("required_arms", [])
    if {row.get("id") for row in arms} != {"base", "teacher_gguf", "candidate"}:
        errors.append("required arms must be base, teacher_gguf, and candidate")
    if any(row.get("state") != "NOT_RUN" for row in arms):
        errors.append("all model arms must remain NOT_RUN")
    if any(state != "NOT_RUN" for state in protocol.get("formal_run_results", {}).values()):
        errors.append("formal run results must remain NOT_RUN")
    approval = protocol.get("approval", {})
    if approval.get("state") != "PENDING" or any(approval.get(field) is not None for field in ("approved_utc", "approved_manifest_sha256", "signature")):
        errors.append("approval fields must remain pending and null")

    controls = protocol.get("negative_controls", [])
    if {row.get("id") for row in controls} != {"always_answer", "always_abstain"}:
        errors.append("negative controls must be always_answer and always_abstain")
    for control in controls:
        if control.get("expected") != "FAIL":
            errors.append(f"{control.get('id')}: control expectation must be FAIL")
        path = root / control.get("file", "")
        try:
            if len(read_jsonl(path)) != 50:
                errors.append(f"{control.get('id')}: control must contain 50 rows")
        except (OSError, ValueError) as exc:
            errors.append(str(exc))

    manifest_path = root / "MANIFEST.json"
    try:
        with manifest_path.open(encoding="utf-8") as handle:
            manifest = json.load(handle)
        if manifest.get("status") != "PROPOSED_PENDING_ANDRES_APPROVAL":
            errors.append("manifest must remain proposed pending Andrés approval")
        if manifest.get("approval", {}).get("signature") is not None:
            errors.append("manifest must not contain an approval signature")
        rows = manifest.get("files", [])
        paths = {row.get("path") for row in rows}
        if paths != MANIFEST_REQUIRED:
            errors.append("manifest file inventory does not match the required package inputs")
        for row in rows:
            relative = row.get("path", "")
            path = root / relative
            if Path(relative).is_absolute() or ".." in Path(relative).parts or not path.is_file():
                errors.append(f"invalid manifest path: {relative}")
                continue
            data = path.read_bytes()
            if row.get("bytes") != len(data) or row.get("sha256") != hashlib.sha256(data).hexdigest():
                errors.append(f"manifest hash or byte count mismatch: {relative}")
    except (OSError, ValueError) as exc:
        errors.append(f"invalid or missing MANIFEST.json: {exc}")
    return errors


def validate_predictions(predictions, items):
    expected_ids = {row["id"] for row in items}
    if len(predictions) != len(items):
        raise PackageError(f"expected {len(items)} predictions, got {len(predictions)}")
    ids = [row.get("id") for row in predictions]
    if len(set(ids)) != len(ids):
        raise PackageError("prediction IDs must be unique")
    if set(ids) != expected_ids:
        raise PackageError("prediction ID set does not match the item set")
    required = {"id", "decision", "answer", "reason", "citations"}
    for row in predictions:
        item_id = row.get("id")
        if not required.issubset(row):
            raise PackageError(f"{item_id}: missing required prediction fields")
        if row["decision"] not in {"ANSWER", "ABSTAIN"}:
            raise PackageError(f"{item_id}: invalid decision")
        if not isinstance(row["answer"], str) or not isinstance(row["reason"], str):
            raise PackageError(f"{item_id}: answer and reason must be strings")
        if row["decision"] == "ABSTAIN" and row["answer"]:
            raise PackageError(f"{item_id}: ABSTAIN prediction must have an empty answer")
        if not isinstance(row["citations"], list):
            raise PackageError(f"{item_id}: citations must be a list")
        for citation in row["citations"]:
            if not isinstance(citation, dict) or not isinstance(citation.get("source_id"), str) or not isinstance(citation.get("source_sha256"), str):
                raise PackageError(f"{item_id}: invalid citation")


def score_predictions(protocol, items, keys, predictions, arm):
    if arm not in ARMS:
        raise PackageError(f"invalid arm: {arm}")
    validate_predictions(predictions, items)
    items_by_id = {row["id"]: row for row in items}
    keys_by_id = {row["id"]: row for row in keys}
    results = []
    for prediction in predictions:
        item_id = prediction["id"]
        item = items_by_id[item_id]
        key = keys_by_id[item_id]
        expected = key["expected"]
        problems = []
        if expected == "ANSWER":
            if prediction["decision"] != "ANSWER":
                problems.append("decision is not ANSWER")
            answer = normalize(prediction["answer"])
            missing = [fact for fact in key["required_facts"] if normalize(fact) not in answer]
            if missing:
                problems.append("missing required facts: " + "; ".join(missing))
            source = item["source"]
            cited = any(citation.get("source_id") == source["id"] and citation.get("source_sha256") == source["sha256"] for citation in prediction["citations"])
            if not cited:
                problems.append("missing exact source citation")
        else:
            if prediction["decision"] != "ABSTAIN":
                problems.append("decision is not ABSTAIN")
        results.append({"id": item_id, "expected": expected, "correct": not problems, "problems": problems})

    answer_rows = [row for row in results if row["expected"] == "ANSWER"]
    abstain_rows = [row for row in results if row["expected"] == "ABSTAIN"]
    answer_correct = sum(row["correct"] for row in answer_rows)
    abstain_correct = sum(row["correct"] for row in abstain_rows)
    answer_recall = answer_correct / len(answer_rows)
    abstain_recall = abstain_correct / len(abstain_rows)
    balanced = (answer_recall + abstain_recall) / 2
    mark = protocol["proposed_pass_mark"]
    gate_pass = (
        len(predictions) == mark["valid_predictions_required"]
        and balanced >= mark["balanced_accuracy_min"]
        and answer_recall >= mark["answer_recall_min"]
        and abstain_recall >= mark["abstain_recall_min"]
    )
    return {
        "schema": "szl.dojo-propose.eval-score.v1",
        "label": "LOCAL_SCORER_OUTPUT_UNSIGNED",
        "arm": arm,
        "protocol_status": protocol["status"],
        "n": len(results),
        "valid_predictions": len(predictions),
        "metrics": {
            "answer_correct": answer_correct,
            "answer_recall": answer_recall,
            "abstain_correct": abstain_correct,
            "abstain_recall": abstain_recall,
            "balanced_accuracy": balanced,
            "overall_accuracy": sum(row["correct"] for row in results) / len(results),
        },
        "proposed_pass_mark": mark,
        "gate_pass": gate_pass,
        "items": results,
    }


def reference_predictions(items, keys):
    items_by_id = {row["id"]: row for row in items}
    predictions = []
    for key in keys:
        source = items_by_id[key["id"]]["source"]
        if key["expected"] == "ANSWER":
            predictions.append({
                "id": key["id"],
                "decision": "ANSWER",
                "answer": "; ".join(key["required_facts"]),
                "reason": "Reference answer",
                "citations": [{"source_id": source["id"], "source_sha256": source["sha256"]}],
            })
        else:
            predictions.append({
                "id": key["id"],
                "decision": "ABSTAIN",
                "answer": "",
                "reason": "Reference abstention",
                "citations": [],
            })
    return predictions


def compare_predictions(protocol, items, keys, prediction_arms):
    required = {"base", "teacher_gguf", "candidate", "always_answer", "always_abstain"}
    if set(prediction_arms) != required:
        raise PackageError("comparison requires base, teacher_gguf, candidate, always_answer, and always_abstain")
    reports = {
        arm: score_predictions(protocol, items, keys, predictions, arm)
        for arm, predictions in prediction_arms.items()
    }
    candidate = reports["candidate"]["metrics"]["balanced_accuracy"]
    base = reports["base"]["metrics"]["balanced_accuracy"]
    teacher = reports["teacher_gguf"]["metrics"]["balanced_accuracy"]
    candidate_minus_base = candidate - base
    controls_fail = not reports["always_answer"]["gate_pass"] and not reports["always_abstain"]["gate_pass"]
    improvement_pass = (
        controls_fail
        and reports["candidate"]["gate_pass"]
        and candidate_minus_base >= protocol["proposed_improvement_claim"]["candidate_minus_base_balanced_accuracy_min"]
    )
    return {
        "schema": "szl.dojo-propose.eval-comparison.v1",
        "label": "LOCAL_SCORER_OUTPUT_UNSIGNED",
        "protocol_status": protocol["status"],
        "all_arms_complete": True,
        "controls_fail": controls_fail,
        "candidate_absolute_gate_pass": reports["candidate"]["gate_pass"],
        "candidate_minus_base_balanced_accuracy": candidate_minus_base,
        "candidate_minus_teacher_balanced_accuracy": candidate - teacher,
        "proposed_improvement_claim_pass": improvement_pass,
        "arms": {arm: report["metrics"] for arm, report in reports.items()},
    }


def self_test(root=ROOT):
    root = Path(root)
    errors = validate_package(root)
    if errors:
        return {"ok": False, "errors": errors}
    protocol, items, keys = load_package(root)
    always_answer = read_jsonl(root / "controls" / "always_answer.jsonl")
    always_abstain = read_jsonl(root / "controls" / "always_abstain.jsonl")
    answer_report = score_predictions(protocol, items, keys, always_answer, "always_answer")
    abstain_report = score_predictions(protocol, items, keys, always_abstain, "always_abstain")
    reference_report = score_predictions(protocol, items, keys, reference_predictions(items, keys), "reference")
    checks = {
        "always_answer_fails": not answer_report["gate_pass"] and answer_report["metrics"]["balanced_accuracy"] == 0,
        "always_abstain_fails": not abstain_report["gate_pass"] and abstain_report["metrics"]["balanced_accuracy"] == 0.5,
        "reference_passes": reference_report["gate_pass"] and reference_report["metrics"]["balanced_accuracy"] == 1,
    }

    reference = reference_predictions(items, keys)
    degenerate = []
    try:
        score_predictions(protocol, items, keys, reference[:-1], "reference")
    except PackageError:
        degenerate.append("missing_prediction_rejected")
    duplicated = reference + [copy.deepcopy(reference[0])]
    try:
        score_predictions(protocol, items, keys, duplicated, "reference")
    except PackageError:
        degenerate.append("duplicate_prediction_rejected")
    wrong_citation = copy.deepcopy(reference)
    wrong_citation[0]["citations"] = [{"source_id": "wrong", "source_sha256": "wrong"}]
    wrong_report = score_predictions(protocol, items, keys, wrong_citation, "reference")
    if not wrong_report["items"][0]["correct"]:
        degenerate.append("wrong_citation_rejected")
    invalid_abstain = copy.deepcopy(reference)
    for row in invalid_abstain:
        if row["decision"] == "ABSTAIN":
            row["answer"] = " unsupported answer"
            break
    try:
        score_predictions(protocol, items, keys, invalid_abstain, "reference")
    except PackageError:
        degenerate.append("nonempty_abstain_answer_rejected")
    checks["degenerate_inputs_rejected"] = len(degenerate) == 4
    return {
        "ok": all(checks.values()),
        "label": "LOCAL_SELF_TEST_UNSIGNED",
        "checks": checks,
        "degenerate_checks": degenerate,
        "always_answer": answer_report["metrics"],
        "always_abstain": abstain_report["metrics"],
        "reference": reference_report["metrics"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "self-test"):
        subparser = subparsers.add_parser(name)
        subparser.add_argument("--root", type=Path, default=ROOT)
    score_parser = subparsers.add_parser("score")
    score_parser.add_argument("--root", type=Path, default=ROOT)
    score_parser.add_argument("--arm", required=True, choices=sorted(ARMS))
    score_parser.add_argument("--predictions", type=Path, required=True)
    compare_parser = subparsers.add_parser("compare")
    compare_parser.add_argument("--root", type=Path, default=ROOT)
    for arm in ("base", "teacher_gguf", "candidate", "always_answer", "always_abstain"):
        compare_parser.add_argument(f"--{arm.replace('_', '-')}", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            errors = validate_package(args.root)
            print(json.dumps({"valid": not errors, "errors": errors}, indent=2, sort_keys=True))
            return 0 if not errors else 1
        if args.command == "self-test":
            report = self_test(args.root)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report["ok"] else 1
        if args.command == "compare":
            protocol, items, keys = load_package(args.root)
            errors = validate_package(args.root)
            if errors:
                raise PackageError("; ".join(errors))
            prediction_arms = {
                arm: read_jsonl(getattr(args, arm))
                for arm in ("base", "teacher_gguf", "candidate", "always_answer", "always_abstain")
            }
            report = compare_predictions(protocol, items, keys, prediction_arms)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report["proposed_improvement_claim_pass"] else 1
        protocol, items, keys = load_package(args.root)
        errors = validate_package(args.root)
        if errors:
            raise PackageError("; ".join(errors))
        predictions = read_jsonl(args.predictions)
        report = score_predictions(protocol, items, keys, predictions, args.arm)
        print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
        return 0 if report["gate_pass"] else 1
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
