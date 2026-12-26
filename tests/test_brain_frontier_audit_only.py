#!/usr/bin/env python3
"""Offline audit-only rollover integration tests with a fake gh/git runner."""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from scripts import brain_frontier_v7_refresh as refresh
from scripts import observe_ouroboros_frontier as observer
from tests.test_ouroboros_frontier_observation import NOW, archive_for, metadata, packet, seal

SOURCE = "c" * 40
OLD_HEAD = "a" * 40
MOVED_HEAD = "f" * 40


def _snapshot(expected, run):
    projected, observed = observer._run_identity(run, NOW)
    data = {
        "schema": "szl.a11oy.brain-frontier-holographic-v7/v1",
        "authority": {key: "NONE" for key in ("execution", "merge", "promotion", "provider_mutation", "training")},
        "sources": {"second_brain": {
            "candidate_set_sha256": expected["candidate_set_sha256"],
            "revision": expected["second_brain_revision"],
            "state_sha256": expected["state_file_sha256"],
            "candidate_file_sha256": expected["candidate_file_sha256"],
            "candidate_count": expected["candidate_count"],
        }},
        "handles": [{"x": 1}],
        "ouroboros_observation": observer._summary(
            expected, "REJECTED", "REVIEW_RECEIPT_REJECTED", run=projected, observed=observed
        ),
    }
    data["snapshot_sha256"] = hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    return data


class FakeRunner:
    def __init__(self, state):
        self.state = state
        self.calls = []

    def run(self, args, **kwargs):
        argv = tuple(str(value) for value in args)
        self.calls.append(argv)
        code, payload = self.state(argv, len(self.calls))
        if not isinstance(payload, str):
            payload = json.dumps(payload)
        if code and kwargs.get("check", True):
            raise refresh.RefreshError("simulated command failure")
        return refresh.Completed(argv, code, payload, "failed" if code else "")


def _world(*, drift=False, old_base=SOURCE, missing_artifact=False, expired=False):
    expected, run, files = packet(local=True)
    files[observer.EXECUTION_PATH]["provider"]["model_repository"] = "SZLHOLDINGS/other"
    seal(files[observer.EXECUTION_PATH])
    archive = archive_for(files)
    run["run_attempt"] = 1
    second = copy.deepcopy(run)
    second.update(id=run["id"] + 1, updated_at="2026-10-08T21:30:00Z")
    old = _snapshot(expected, run)
    new = _snapshot(expected, second)
    old_branch = refresh.expected_branch(old["snapshot_sha256"])
    reads = {"main": 0, "head": 0}

    def state(argv, _n):
        if argv[:3] == ("git", "ls-remote", "--exit-code") and argv[-1] == "refs/heads/main":
            reads["main"] += 1
            sha = "d" * 40 if drift and reads["main"] > 1 else SOURCE
            return 0, f"{sha}\trefs/heads/main\n"
        if argv[:2] == ("gh", "pr") and argv[2] == "list":
            return 0, [{
                "number": 4777, "state": "OPEN", "isCrossRepository": False,
                "url": "https://github.com/szl-holdings/a11oy/pull/4777",
                "headRefName": old_branch, "baseRefName": "main", "headRefOid": OLD_HEAD,
            }]
        if argv[:3] == ("git", "fetch", "--no-tags"):
            reads["head"] += 1
            return 0, ""
        if argv[:2] == ("git", "rev-parse") and argv[-1].startswith("refs/remotes/origin/"):
            head = MOVED_HEAD if drift and reads["head"] > 1 else OLD_HEAD
            return 0, head + "\n"
        if argv[:3] == ("git", "show", "-s"):
            body = refresh.commit_message(
                old_base, old["snapshot_sha256"], expected["candidate_set_sha256"],
                "https://github.com/szl-holdings/a11oy/actions/runs/100",
            )
            subject = body.splitlines()[0]
            return 0, f"41898282+github-actions[bot]@users.noreply.github.com\x00{subject}\x00{body}"
        if argv[:2] == ("git", "merge-base") and "--is-ancestor" not in argv:
            return 0, old_base + "\n"
        if argv[:3] == ("git", "diff", "--name-only"):
            return 0, refresh.SNAPSHOT_PATH + "\n"
        if argv[:2] == ("git", "show") and argv[-1].endswith(":" + refresh.SNAPSHOT_PATH):
            return 0, json.dumps(old)
        if argv[:2] == ("gh", "api") and "/artifacts?" in argv[-1]:
            if missing_artifact:
                return 0, {"total_count": 0, "artifacts": []}
            run_id = int(argv[-1].split("/runs/")[1].split("/")[0])
            artifact = metadata(archive, run if run_id == run["id"] else second)
            artifact["id"] = 1000 + run_id
            if expired:
                artifact["expired"] = True
            return 0, {"total_count": 1, "artifacts": [artifact]}
        if argv[:2] == ("gh", "api") and "/actions/runs/" in argv[-1]:
            run_id = int(argv[-1].rsplit("/", 1)[1])
            return 0, run if run_id == run["id"] else second
        if argv[:3] == ("gh", "pr", "view"):
            head = MOVED_HEAD if drift and reads["head"] > 1 else OLD_HEAD
            return 0, {
                "number": 4777, "state": "OPEN", "isCrossRepository": False,
                "url": "https://github.com/szl-holdings/a11oy/pull/4777",
                "headRefName": old_branch, "baseRefName": "main", "headRefOid": head,
            }
        if argv[:2] == ("git", "push") or argv[:3] == ("gh", "pr", "create") or argv[:3] == ("gh", "pr", "close"):
            raise AssertionError(f"unexpected write: {argv}")
        raise AssertionError(f"unexpected command: {argv}")

    return {
        "expected": expected,
        "archive": archive,
        "old": old,
        "new": new,
        "runner": FakeRunner(state),
        "files": files,
        "run": run,
        "second": second,
    }


def _evaluate(world, tmp_path, archive=None, monkeypatch=None):
    private = tmp_path / "private"
    private.mkdir()
    payload = archive if archive is not None else world["archive"]
    (private / "ouroboros-archive.zip").write_bytes(payload)
    (private / "diagnostics.json").write_text(json.dumps({
        "schema": "szl.a11oy.brain-frontier-private-rejection/v1",
        "snapshot_sha256": world["new"]["snapshot_sha256"],
        "archive_sha256": hashlib.sha256(payload).hexdigest(),
        "expected": world["expected"],
        "internal_reason": "EXECUTION_PROVIDER_BINDING_INVALID",
    }))
    monkeypatch.setenv("GH_READ_TOKEN", "test-read-token")

    def expected_loader(snapshot, retained):
        return copy.deepcopy(world["expected"])

    def archive_loader(runner, snapshot, *, retained_diagnostics, retained_archive):
        return refresh._authenticated_archive(
            runner, snapshot,
            retained_diagnostics=retained_diagnostics,
            retained_archive=retained_archive,
        )

    # Downloads are replaced so the fake runner never needs binary transport.
    monkeypatch.setattr(refresh, "_download_archive", lambda artifact_id, token: world["download"])
    return refresh.evaluate_audit_only(
        world["runner"],
        source_sha=SOURCE,
        snapshot=world["new"],
        snapshot_digest=world["new"]["snapshot_sha256"],
        private_dir=private,
        now=NOW,
        expected_loader=expected_loader,
        archive_loader=archive_loader,
    )


def _writes(runner):
    return [
        call for call in runner.calls
        if call[:2] == ("git", "push") or call[:3] in {("gh", "pr", "create"), ("gh", "pr", "close"), ("gh", "pr", "reopen")}
    ]


def test_qualified_audit_only_does_not_write_and_preserves_open_pr(tmp_path, monkeypatch):
    world = _world()
    world["download"] = world["archive"]
    evidence = _evaluate(world, tmp_path, monkeypatch=monkeypatch)
    assert evidence is not None
    assert evidence["state"] == "AUDIT_ONLY"
    assert evidence["classification"] == "AUDIT_ONLY_CANDIDATE"
    assert evidence["preserved_open_pr"] is True
    assert evidence["writes"] == []
    assert evidence["url"] == "https://github.com/szl-holdings/a11oy/pull/4777"
    assert evidence["old_archive_sha256"] == evidence["new_archive_sha256"]
    assert evidence["input_snapshot_sha256"] == world["new"]["snapshot_sha256"]
    assert evidence["ci_approval"] is False and evidence["no_change"] is False
    assert _writes(world["runner"]) == []


def test_differing_archive_digest_stays_review(tmp_path, monkeypatch):
    world = _world()
    files = copy.deepcopy(world["files"])
    files[observer.EXECUTION_PATH]["provider"]["model_repository"] = "SZLHOLDINGS/another"
    seal(files[observer.EXECUTION_PATH])
    changed = archive_for(files)
    world["download"] = world["archive"]

    def archive_loader(runner, snapshot, *, retained_diagnostics, retained_archive):
        evidence = refresh._authenticated_archive(
            runner, snapshot,
            retained_diagnostics=retained_diagnostics,
            retained_archive=retained_archive,
        )
        if evidence is None:
            return None
        archive, run, artifact = evidence
        if snapshot["snapshot_sha256"] == world["new"]["snapshot_sha256"]:
            artifact = dict(metadata(changed, run), id=1000 + run["id"])
            return changed, run, artifact
        return evidence

    private = tmp_path / "private"
    private.mkdir()
    (private / "ouroboros-archive.zip").write_bytes(changed)
    (private / "diagnostics.json").write_text(json.dumps({
        "snapshot_sha256": world["new"]["snapshot_sha256"],
        "archive_sha256": hashlib.sha256(changed).hexdigest(),
        "expected": world["expected"],
    }))
    monkeypatch.setenv("GH_READ_TOKEN", "test-read-token")
    monkeypatch.setattr(refresh, "_download_archive", lambda artifact_id, token: world["archive"])
    evidence = refresh.evaluate_audit_only(
        world["runner"],
        source_sha=SOURCE,
        snapshot=world["new"],
        snapshot_digest=world["new"]["snapshot_sha256"],
        private_dir=private,
        now=NOW,
        expected_loader=lambda snapshot, retained: copy.deepcopy(world["expected"]),
        archive_loader=archive_loader,
    )
    assert evidence is None
    assert _writes(world["runner"]) == []


def test_race_on_reread_stays_review(tmp_path, monkeypatch):
    world = _world(drift=True)
    world["download"] = world["archive"]
    assert _evaluate(world, tmp_path, monkeypatch=monkeypatch) is None
    assert _writes(world["runner"]) == []


@pytest.mark.parametrize("kind", ["missing", "expired"])
def test_missing_or_expired_private_artifact_stays_review(tmp_path, monkeypatch, kind):
    world = _world(missing_artifact=kind == "missing", expired=kind == "expired")
    world["download"] = None
    assert _evaluate(world, tmp_path, monkeypatch=monkeypatch) is None


def test_accepted_observation_uses_normal_review_path(tmp_path, monkeypatch):
    world = _world()
    world["download"] = world["archive"]
    accepted = copy.deepcopy(world["new"])
    accepted["ouroboros_observation"]["state"] = "ACCEPTED"
    accepted["ouroboros_observation"]["reason"] = "REVIEW_ACCEPTED"
    body = {key: value for key, value in accepted.items() if key != "snapshot_sha256"}
    accepted["snapshot_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    monkeypatch.setenv("GH_READ_TOKEN", "test-read-token")
    assert refresh.evaluate_audit_only(
        world["runner"],
        source_sha=SOURCE,
        snapshot=accepted,
        snapshot_digest=accepted["snapshot_sha256"],
        private_dir=tmp_path,
        now=NOW,
    ) is None
    assert world["runner"].calls == []


def _audit_receipt_args(tmp_path):
    proposal = {
        "state": "AUDIT_ONLY", "terminal": True, "old_pr_number": 4777,
        "url": "https://github.com/szl-holdings/a11oy/pull/4777",
        "branch": refresh.expected_branch("e" * 64),
        "head_sha": OLD_HEAD,
        "source_sha": SOURCE,
        "snapshot_sha256": "b" * 64,
        "candidate_set_sha256": "c" * 64,
        "preserved_open_pr": True,
        "writes": [],
        "classification": "AUDIT_ONLY_CANDIDATE",
        "input_snapshot_sha256": "b" * 64,
        "old_snapshot_sha256": "e" * 64,
        "old_archive_sha256": "1" * 64,
        "new_archive_sha256": "1" * 64,
        "ci_approval": False,
        "no_change": False,
    }
    refresh.write_json(tmp_path / "proposal.json", proposal)
    args = __import__("argparse").Namespace(
        proposal=str(tmp_path / "proposal.json"), repository=refresh.REPOSITORY,
        ref="refs/heads/main", event_name="schedule", run_id="100", run_attempt="1",
        run_url="https://github.com/szl-holdings/a11oy/actions/runs/100",
        materialize_result="success", proposal_result="success", changed="true",
        source_sha=SOURCE, snapshot_digest="b" * 64, candidate_set="c" * 64,
    )
    return args


def test_audit_only_receipt_is_explicit_and_not_no_change(tmp_path):
    args = _audit_receipt_args(tmp_path)
    receipt = refresh.build_receipt(args)
    assert receipt["outcome"] == "AUDIT_ONLY"
    assert receipt["outcome"] != "NO_CHANGE"
    assert receipt["proposal"]["old_archive_sha256"] == receipt["proposal"]["new_archive_sha256"]
    path = tmp_path / "receipt.json"
    refresh.write_json(path, receipt)
    assert refresh.verify_receipt(path)["outcome"] == "AUDIT_ONLY"


def test_materializer_keeps_public_rejection_and_records_internal_reason(monkeypatch, tmp_path):
    from scripts import materialize_brain_frontier_v7 as materializer
    expected, run, files = packet(local=True)
    files[observer.EXECUTION_PATH]["provider"]["model_repository"] = "SZLHOLDINGS/other"
    seal(files[observer.EXECUTION_PATH])
    run["run_attempt"] = 1
    archive = archive_for(files)
    artifact = metadata(archive, run)

    def fake_json(url, token):
        if "workflows/" in url:
            return {"total_count": 1, "workflow_runs": [run]}
        return {"total_count": 1, "artifacts": [artifact]}

    monkeypatch.setattr(materializer, "github_json", fake_json)
    monkeypatch.setattr(materializer, "download_ouroboros_artifact", lambda artifact_id, token: archive)
    private = {}
    public = materializer.fetch_ouroboros_observation(expected, "token", now=NOW, private_diagnostics=private)
    assert public["state"] == "REJECTED"
    assert public["reason"] == "REVIEW_RECEIPT_REJECTED"
    assert private["internal_reason"] == "EXECUTION_PROVIDER_BINDING_INVALID"
    assert private["archive_sha256"] == hashlib.sha256(archive).hexdigest()
    assert "prompt" not in json.dumps({k: v for k, v in private.items() if k != "archive"})
    snapshot = {"snapshot_sha256": "a" * 64, "ouroboros_observation": public}
    materializer.write_private_diagnostics(tmp_path, snapshot, private)
    saved = json.loads((tmp_path / "diagnostics.json").read_text())
    assert saved["internal_reason"] == "EXECUTION_PROVIDER_BINDING_INVALID"
    assert saved["public_reason"] == "REVIEW_RECEIPT_REJECTED"
    assert (tmp_path / "ouroboros-archive.zip").read_bytes() == archive


def test_changed_base_stays_normal_review(tmp_path, monkeypatch):
    world = _world(old_base="e" * 40)
    world["download"] = world["archive"]
    assert _evaluate(world, tmp_path, monkeypatch=monkeypatch) is None
    assert _writes(world["runner"]) == []


@pytest.mark.parametrize("field,value", [
    ("old_pr_number", None), ("old_pr_number", 4778), ("old_pr_number", "4777"),
    ("url", "https://github.com/szl-holdings/a11oy/pull/4778"),
    ("branch", refresh.expected_branch("f" * 64)),
    ("old_snapshot_sha256", "d" * 64),
    ("head_sha", "0" * 40), ("head_sha", int("1" * 40)),
])
def test_audit_receipt_binds_exact_preserved_review(tmp_path, field, value):
    args = _audit_receipt_args(tmp_path)
    receipt = refresh.build_receipt(args)
    proposal = json.loads(Path(args.proposal).read_text())
    proposal[field] = value
    refresh.write_json(Path(args.proposal), proposal)
    assert refresh.build_receipt(args)["outcome"] == "FAILED_CLOSED"

    receipt["proposal"][field] = value
    del receipt["receipt_sha256"]
    receipt["receipt_sha256"] = refresh.sha256(refresh.canonical_bytes(receipt))
    path = tmp_path / "receipt.json"
    refresh.write_json(path, receipt)
    with pytest.raises(refresh.RefreshError, match="audit-only"):
        refresh.verify_receipt(path)


@pytest.mark.parametrize("change", [
    "different-branch", "cross-repo", "other-number", "reread-number",
    "reread-fork", "truncated", "ambiguous-source", "snapshot-trailer",
])
def test_unbound_review_stays_review(tmp_path, monkeypatch, change):
    world = _world()
    world["download"] = world["archive"]
    original = world["runner"].state

    def state(argv, n):
        code, payload = original(argv, n)
        if argv[:3] == ("gh", "pr", "list"):
            if change == "cross-repo":
                payload[0]["isCrossRepository"] = True
            if change == "other-number":
                payload[0]["number"] = 4778
            if change == "truncated":
                payload.extend({"state": "OPEN", "headRefName": "unrelated"} for _ in range(199))
        if argv[:3] == ("gh", "pr", "view"):
            if change == "reread-number":
                payload["number"] = 4778
            if change == "reread-fork":
                payload["isCrossRepository"] = True
        if argv[:2] == ("gh", "pr") and change == "different-branch":
            (payload[0] if isinstance(payload, list) else payload)["headRefName"] = refresh.expected_branch("d" * 64)
        if argv[:3] == ("git", "show", "-s"):
            if change == "ambiguous-source":
                payload += f"Brain-Frontier-Source-SHA: {SOURCE}\n"
            if change == "snapshot-trailer":
                payload = payload.replace(world["old"]["snapshot_sha256"], "a" * 64)
        return code, payload

    world["runner"].state = state
    assert _evaluate(world, tmp_path, monkeypatch=monkeypatch) is None
    assert _writes(world["runner"]) == []


def test_workflow_never_publishes_private_rejection_inputs():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/brain-frontier-v7-refresh.yml"
    jobs = yaml.safe_load(path.read_text())["jobs"]
    for job in jobs.values():
        for step in job["steps"]:
            if step.get("uses", "").startswith("actions/upload-artifact@"):
                paths = set(step["with"]["path"].splitlines())
                assert paths <= {
                    "console/assets/brain-frontier-v7.json",
                    "reports/brain-frontier-v7-materialization.json",
                    "${{ env.RECEIPT }}",
                    "${{ env.PROPOSAL }}",
                }


def test_readback_replays_both_inputs_without_private_artifact_transfer(monkeypatch):
    world = _world()
    runner = world["runner"]
    run_command = runner.run
    monkeypatch.setenv("GH_READ_TOKEN", "read-fixture")
    monkeypatch.setenv("GH_TOKEN", "proposal-fixture")
    downloaded = []

    def scoped_run(argv, **kwargs):
        if tuple(argv[:2]) == ("gh", "api"):
            assert kwargs["env"]["GH_TOKEN"] == "read-fixture"
        return run_command(argv, **kwargs)

    def download(artifact_id, token):
        assert token == "read-fixture"
        downloaded.append(artifact_id)
        return world["archive"]

    def expected(snapshot, retained):
        assert retained is None
        return copy.deepcopy(world["expected"])

    monkeypatch.setattr(runner, "run", scoped_run)
    monkeypatch.setattr(refresh, "_download_archive", download)
    evidence = refresh.evaluate_audit_only(
        runner, source_sha=SOURCE, snapshot=world["new"],
        snapshot_digest=world["new"]["snapshot_sha256"],
        private_dir=None, now=NOW, expected_loader=expected,
    )
    assert evidence["state"] == "AUDIT_ONLY"
    assert downloaded == [1000 + world["run"]["id"], 1000 + world["second"]["id"]]
    assert _writes(runner) == []


@pytest.mark.parametrize("digest", ["0" * 64, int("1" * 64), None])
def test_audit_only_requires_typed_nonzero_archive_identity(tmp_path, digest):
    args = _audit_receipt_args(tmp_path)
    receipt = refresh.build_receipt(args)
    update = dict(old_archive_sha256=digest, new_archive_sha256=digest)
    proposal = json.loads(Path(args.proposal).read_text())
    refresh.write_json(Path(args.proposal), proposal | update)
    assert refresh.build_receipt(args)["outcome"] == "FAILED_CLOSED"
    receipt["proposal"].update(update)
    del receipt["receipt_sha256"]
    receipt["receipt_sha256"] = refresh.sha256(refresh.canonical_bytes(receipt))
    path = tmp_path / "receipt.json"
    refresh.write_json(path, receipt)
    with pytest.raises(refresh.RefreshError, match="audit-only"):
        refresh.verify_receipt(path)


def test_audit_only_rejects_reused_artifact_identity(tmp_path, monkeypatch):
    world = _world()
    world["download"] = world["archive"]
    original = world["runner"].state

    def reused(argv, n):
        code, payload = original(argv, n)
        if argv[:2] == ("gh", "api") and "/artifacts?" in argv[-1]:
            payload["artifacts"][0]["id"] = 999
        return code, payload

    world["runner"].state = reused
    assert _evaluate(world, tmp_path, monkeypatch=monkeypatch) is None
    assert _writes(world["runner"]) == []
