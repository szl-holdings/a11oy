from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "verify_hf_repository_parity.py"
GITHUB_REPO = "szl-holdings/a11oy"
HF_REPO = "SZLHOLDINGS/a11oy"
SPEC = importlib.util.spec_from_file_location("verify_hf_repository_parity", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class QueueOpener:
    def __init__(self, payloads: list[bytes]) -> None:
        self.payloads = list(payloads)

    def __call__(self, _request, timeout: int):
        if timeout != 30 or not self.payloads:
            raise AssertionError("unexpected HTTP request")
        return io.BytesIO(self.payloads.pop(0))


class ImmutableSourceReadTests(unittest.TestCase):
    github = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{'a' * 40}/Dockerfile"
    hub = f"https://huggingface.co/spaces/{HF_REPO}/resolve/{'b' * 40}/.szl-runtime-marker.json"

    @staticmethod
    def failure(url, code=503, retry_after=None):
        headers = {} if retry_after is None else {"Retry-After": retry_after}
        return HTTPError(url, code, "Backend.max_conn reached", headers, io.BytesIO(b"error"))

    @mock.patch.object(MODULE.time, "sleep")
    def test_503_retries_the_same_pinned_get_only(self, sleep):
        for url in (self.github, self.hub):
            with self.subTest(url=url):
                sleep.reset_mock()
                error = self.failure(url, retry_after="3")
                opener = mock.Mock(side_effect=[error, io.BytesIO(b"source")])
                with mock.patch.object(MODULE.time, "monotonic", side_effect=[0, 1, 4]):
                    self.assertEqual(MODULE._read_url(url, opener=opener), b"source")
                self.assertTrue(error.closed)
                sleep.assert_called_once_with(3)
                self.assertEqual([call.kwargs["timeout"] for call in opener.call_args_list], [30, 26])
                for call in opener.call_args_list:
                    request = call.args[0]
                    self.assertEqual((request.get_method(), request.full_url), ("GET", url))
                    self.assertFalse(request.has_header("Authorization"))

    @mock.patch.object(MODULE.time, "sleep")
    def test_persistent_503_still_blocks_after_two_retries(self, sleep):
        errors = [self.failure(self.hub) for _ in range(3)]
        opener = mock.Mock(side_effect=errors)
        with self.assertRaises(HTTPError):
            MODULE._read_url(self.hub, opener=opener)
        self.assertTrue(all(error.closed for error in errors))
        self.assertEqual(opener.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertGreaterEqual(sleep.call_args_list[0].args[0], 1)
        self.assertGreaterEqual(sleep.call_args_list[1].args[0], 2)

    @mock.patch.object(MODULE.time, "sleep")
    def test_no_retry_for_other_errors_unpinned_reads_or_excessive_delays(self, sleep):
        for url, code, hint in (
            (self.github, 401, None), (self.github, 403, None), (self.hub, 404, None),
            (self.hub, 429, None), (self.hub, 503, "40"), (self.hub, 503, "invalid"),
            (self.hub.replace("b" * 40, "main"), 503, None),
            (f"https://huggingface.co/api/spaces/{HF_REPO}", 503, None),
            (self.github.replace("raw.githubusercontent.com", "example.org"), 503, None),
        ):
            with self.subTest(url=url, code=code, hint=hint):
                opener = mock.Mock(side_effect=self.failure(url, code, hint))
                with self.assertRaises(HTTPError):
                    MODULE._read_url(url, opener=opener)
                self.assertEqual(opener.call_count, 1)
        sleep.assert_not_called()

    @mock.patch.object(MODULE.time, "sleep")
    def test_delayed_wakeup_cannot_start_a_late_request(self, sleep):
        opener = mock.Mock(side_effect=self.failure(self.github))
        with mock.patch.object(MODULE.time, "monotonic", side_effect=[0, 1, 31]):
            with self.assertRaises(HTTPError):
                MODULE._read_url(self.github, opener=opener)
        self.assertEqual(opener.call_count, 1)
        sleep.assert_called_once()

    @mock.patch.object(MODULE.time, "sleep")
    def test_recovery_does_not_relax_input_limits_or_byte_parity(self, sleep):
        opener = mock.Mock(side_effect=[self.failure(self.hub), io.BytesIO(b"long")])
        with self.assertRaisesRegex(MODULE.ParityError, "byte bound"):
            MODULE._read_url(self.hub, opener=opener, max_bytes=3)
        opener = mock.Mock(side_effect=[io.BytesIO(b"expected"), self.failure(self.hub),
                                       io.BytesIO(b"different")])
        with self.assertRaisesRegex(MODULE.ParityError, "source drift"):
            MODULE.verify_leading_dot_copy(
                github_repo=GITHUB_REPO, github_ref="a" * 40,
                hf_repo=HF_REPO, hf_ref="b" * 40, opener=opener,
            )
        self.assertEqual(opener.call_count, 3)


class ImmutableRepositoryParityTests(unittest.TestCase):
    @staticmethod
    def candidate_report(
        *,
        github_ref: str,
        hf_ref: str,
        findings: list[dict[str, object]],
    ) -> dict[str, object]:
        warning = {
            "kind": "missing-both",
            "path": "well-known/security.txt",
            "severity": "warn",
        }
        return {
            "schema": 1,
            "status": "drift" if findings else "ok",
            "error_count": len(findings),
            "warn_count": 1,
            "files_compared": 1180,
            "github_ref": github_ref,
            "github_repo": GITHUB_REPO,
            "hf_ref": hf_ref,
            "hf_repo": HF_REPO,
            "findings": [*findings, warning],
        }

    def test_revision_must_be_exact_and_stable(self) -> None:
        revision = "1" * 40
        opener = QueueOpener([json.dumps({"sha": revision}).encode()] * 2)
        self.assertEqual(
            MODULE.resolve_stable_revision(
                "SZLHOLDINGS/a11oy", opener=opener, pause=lambda _: None
            ),
            revision,
        )

    def test_revision_movement_fails_closed(self) -> None:
        opener = QueueOpener(
            [
                json.dumps({"sha": "1" * 40}).encode(),
                json.dumps({"sha": "2" * 40}).encode(),
            ]
        )
        with self.assertRaisesRegex(MODULE.ParityError, "moved during admission"):
            MODULE.resolve_stable_revision(
                "SZLHOLDINGS/a11oy", opener=opener, pause=lambda _: None
            )

    def test_invalid_or_unavailable_revision_fails_closed(self) -> None:
        for payload in ({"sha": "main"}, {"sha": None}, []):
            with self.subTest(payload=payload):
                with self.assertRaises(MODULE.ParityError):
                    MODULE.resolve_stable_revision(
                        "SZLHOLDINGS/a11oy",
                        opener=QueueOpener([json.dumps(payload).encode()]),
                        pause=lambda _: None,
                    )

    def test_report_requires_exact_refs_and_only_guarded_dot_warning(self) -> None:
        github_ref = "a" * 40
        hf_ref = "b" * 40
        report = {
            "schema": 1,
            "status": "ok",
            "error_count": 0,
            "warn_count": 1,
            "files_compared": 1180,
            "github_ref": github_ref,
            "github_repo": GITHUB_REPO,
            "hf_ref": hf_ref,
            "hf_repo": HF_REPO,
            "findings": [
                {
                    "kind": "missing-both",
                    "path": "well-known/security.txt",
                    "severity": "warn",
                    "detail": "covered separately",
                }
            ],
        }
        MODULE.validate_report(
            report,
            github_repo=GITHUB_REPO,
            github_ref=github_ref,
            hf_repo=HF_REPO,
            hf_ref=hf_ref,
        )
        for key, value in (
            ("status", "inconclusive"),
            ("hf_ref", "main"),
            ("warn_count", 0),
            ("schema", True),
            ("schema", 2),
            ("github_repo", "untrusted/example"),
            ("hf_repo", "untrusted/example"),
        ):
            broken = dict(report)
            broken[key] = value
            with self.subTest(key=key), self.assertRaises(MODULE.ParityError):
                MODULE.validate_report(
                    broken,
                    github_repo=GITHUB_REPO,
                    github_ref=github_ref,
                    hf_repo=HF_REPO,
                    hf_ref=hf_ref,
                )

        for counter in ("error_count", "warn_count", "files_compared"):
            broken = dict(report)
            broken[counter] = True
            with self.subTest(counter=counter), self.assertRaisesRegex(
                MODULE.ParityError, "exact integer"
            ):
                MODULE.validate_report(
                    broken,
                    github_repo=GITHUB_REPO,
                    github_ref=github_ref,
                    hf_repo=HF_REPO,
                    hf_ref=hf_ref,
                )

        for findings in (
            [],
            [report["findings"][0], "unexpected-malformed-entry"],
            ["unexpected-malformed-entry"],
        ):
            broken = dict(report)
            broken["findings"] = findings
            with self.subTest(findings=findings), self.assertRaises(
                MODULE.ParityError
            ):
                MODULE.validate_report(
                    broken,
                    github_repo=GITHUB_REPO,
                    github_ref=github_ref,
                    hf_repo=HF_REPO,
                    hf_ref=hf_ref,
                )

    def test_leading_dot_source_is_compared_byte_for_byte(self) -> None:
        payload = b"Contact: mailto:security@example.test\n"
        digest = MODULE.verify_leading_dot_copy(
            github_repo="szl-holdings/a11oy",
            github_ref="a" * 40,
            hf_repo="SZLHOLDINGS/a11oy",
            hf_ref="c" * 40,
            opener=QueueOpener([payload, payload]),
        )
        self.assertEqual(len(digest), 64)
        with self.assertRaisesRegex(
            MODULE.ParityError, "dot-prefixed COPY source drift"
        ):
            MODULE.verify_leading_dot_copy(
                github_repo="szl-holdings/a11oy",
                github_ref="a" * 40,
                hf_repo="SZLHOLDINGS/a11oy",
                hf_ref="c" * 40,
                opener=QueueOpener([payload, b"different"]),
            )

    def test_github_tree_must_be_complete_and_contain_dot_source(self) -> None:
        complete = {
            "truncated": False,
            "tree": [
                {"path": ".well-known/security.txt", "type": "blob", "sha": "1" * 40}
            ],
        }
        MODULE.verify_github_tree_complete(
            "szl-holdings/a11oy",
            github_ref="a" * 40,
            opener=QueueOpener([json.dumps(complete).encode()]),
        )
        for broken in (
            {"truncated": True, "tree": complete["tree"]},
            {"truncated": False, "tree": []},
        ):
            with self.subTest(broken=broken), self.assertRaises(MODULE.ParityError):
                MODULE.verify_github_tree_complete(
                    "szl-holdings/a11oy",
                    github_ref="a" * 40,
                    opener=QueueOpener([json.dumps(broken).encode()]),
                )

    def test_review_bound_candidate_byte_modification_is_admitted(self) -> None:
        base_ref = "1" * 40
        github_ref = "2" * 40
        hf_ref = "3" * 40
        path = "pages/verify.html"
        finding = {
            "kind": "drift",
            "path": path,
            "severity": "error",
            "ahead": "github",
            "lineage_conflict": False,
            "github_sha": "b" * 40,
            "hf_oid": "a" * 40,
        }
        report = self.candidate_report(
            github_ref=github_ref, hf_ref=hf_ref, findings=[finding]
        )
        admitted = MODULE.validate_candidate_report(
            report,
            base_ref=base_ref,
            github_repo=GITHUB_REPO,
            github_ref=github_ref,
            hf_repo=HF_REPO,
            hf_ref=hf_ref,
            base_tree={path: "a" * 40},
            head_tree={path: "b" * 40},
            expected_files_compared=1180,
        )
        self.assertEqual(admitted, [path])

    def test_candidate_drift_on_unchanged_path_fails(self) -> None:
        base_ref = "1" * 40
        github_ref = "2" * 40
        hf_ref = "3" * 40
        path = "pages/verify.html"
        report = self.candidate_report(
            github_ref=github_ref,
            hf_ref=hf_ref,
            findings=[
                {
                    "kind": "drift",
                    "path": path,
                    "severity": "error",
                    "ahead": "github",
                    "lineage_conflict": False,
                    "github_sha": "b" * 40,
                    "hf_oid": "a" * 40,
                }
            ],
        )
        with self.assertRaisesRegex(MODULE.ParityError, "not an exact reviewed"):
            MODULE.validate_candidate_report(
                report,
                base_ref=base_ref,
                github_repo=GITHUB_REPO,
                github_ref=github_ref,
                hf_repo=HF_REPO,
                hf_ref=hf_ref,
                base_tree={path: "a" * 40},
                head_tree={path: "a" * 40},
                expected_files_compared=1180,
            )

    def test_candidate_ahead_label_is_metadata_not_content_authority(self) -> None:
        base_ref = "1" * 40
        github_ref = "2" * 40
        hf_ref = "3" * 40
        path = "pages/verify.html"
        for ahead in MODULE.CANDIDATE_AHEAD_VALUES:
            finding = {
                "kind": "drift",
                "path": path,
                "severity": "error",
                "ahead": ahead,
                "lineage_conflict": False,
                "github_sha": "b" * 40,
                "hf_oid": "a" * 40,
            }
            report = self.candidate_report(
                github_ref=github_ref,
                hf_ref=hf_ref,
                findings=[finding],
            )
            with self.subTest(ahead=ahead):
                self.assertEqual(
                    MODULE.validate_candidate_report(
                        report,
                        base_ref=base_ref,
                        github_repo=GITHUB_REPO,
                        github_ref=github_ref,
                        hf_repo=HF_REPO,
                        hf_ref=hf_ref,
                        base_tree={path: "a" * 40},
                        head_tree={path: "b" * 40},
                        expected_files_compared=1180,
                    ),
                    [path],
                )

    def test_candidate_non_drift_invalid_ahead_or_lineage_findings_fail(self) -> None:
        base_ref = "1" * 40
        github_ref = "2" * 40
        hf_ref = "3" * 40
        path = "pages/verify.html"
        variants = (
            {"kind": "missing-hf", "ahead": "github", "lineage_conflict": False},
            {"kind": "drift", "ahead": "newest", "lineage_conflict": False},
            {"kind": "drift", "ahead": None, "lineage_conflict": False},
            {"kind": "drift", "ahead": "github", "lineage_conflict": True},
        )
        for variant in variants:
            finding = {"path": path, "severity": "error", **variant}
            report = self.candidate_report(
                github_ref=github_ref, hf_ref=hf_ref, findings=[finding]
            )
            with self.subTest(variant=variant), self.assertRaisesRegex(
                MODULE.ParityError, "unexplained candidate"
            ):
                MODULE.validate_candidate_report(
                    report,
                    base_ref=base_ref,
                    github_repo=GITHUB_REPO,
                    github_ref=github_ref,
                    hf_repo=HF_REPO,
                    hf_ref=hf_ref,
                    base_tree={path: "a" * 40},
                    head_tree={path: "b" * 40},
                    expected_files_compared=1180,
                )

    def test_candidate_finding_hashes_must_match_reviewed_trees(self) -> None:
        base_ref = "1" * 40
        github_ref = "2" * 40
        hf_ref = "3" * 40
        path = "pages/verify.html"
        finding = {
            "kind": "drift",
            "path": path,
            "severity": "error",
            "ahead": "github",
            "lineage_conflict": False,
            "github_sha": "b" * 40,
            "hf_oid": "a" * 40,
        }
        for key, value in (
            ("github_sha", "c" * 40),
            ("github_sha", None),
            ("hf_oid", "c" * 40),
            ("hf_oid", None),
        ):
            broken_finding = dict(finding)
            if value is None:
                broken_finding.pop(key)
            else:
                broken_finding[key] = value
            report = self.candidate_report(
                github_ref=github_ref, hf_ref=hf_ref, findings=[broken_finding]
            )
            with self.subTest(key=key, value=value), self.assertRaisesRegex(
                MODULE.ParityError, "hashes are not bound"
            ):
                MODULE.validate_candidate_report(
                    report,
                    base_ref=base_ref,
                    github_repo=GITHUB_REPO,
                    github_ref=github_ref,
                    hf_repo=HF_REPO,
                    hf_ref=hf_ref,
                    base_tree={path: "a" * 40},
                    head_tree={path: "b" * 40},
                    expected_files_compared=1180,
                )

    def test_candidate_comparator_exit_code_is_bound_to_validated_drift(self) -> None:
        MODULE.validate_candidate_exit_code(0, [])
        MODULE.validate_candidate_exit_code(1, ["pages/verify.html"])
        for returncode, admitted in (
            (1, []),
            (0, ["pages/verify.html"]),
            (2, []),
            (2, ["pages/verify.html"]),
        ):
            with self.subTest(
                returncode=returncode, admitted=admitted
            ), self.assertRaisesRegex(MODULE.ParityError, "exit/report mismatch"):
                MODULE.validate_candidate_exit_code(returncode, admitted)

        for returncode in (False, True, None, "1"):
            with self.subTest(returncode=returncode), self.assertRaisesRegex(
                MODULE.ParityError, "exact integer"
            ):
                MODULE.validate_candidate_exit_code(returncode, [])

    def test_candidate_report_refs_and_counters_remain_exact(self) -> None:
        base_ref = "1" * 40
        github_ref = "2" * 40
        hf_ref = "3" * 40
        report = self.candidate_report(
            github_ref=github_ref, hf_ref=hf_ref, findings=[]
        )
        MODULE.validate_candidate_report(
            report,
            base_ref=base_ref,
            github_repo=GITHUB_REPO,
            github_ref=github_ref,
            hf_repo=HF_REPO,
            hf_ref=hf_ref,
            base_tree={"Dockerfile": "a" * 40},
            head_tree={"Dockerfile": "a" * 40},
            expected_files_compared=1180,
        )
        for key, value in (
            ("github_ref", base_ref),
            ("hf_ref", base_ref),
            ("error_count", True),
            ("files_compared", 0),
            ("files_compared", 1),
            ("files_compared", -1),
            ("status", "inconclusive"),
            ("schema", True),
            ("schema", 2),
            ("github_repo", "untrusted/example"),
            ("hf_repo", "untrusted/example"),
        ):
            broken = dict(report)
            broken[key] = value
            with self.subTest(key=key), self.assertRaises(MODULE.ParityError):
                MODULE.validate_candidate_report(
                    broken,
                    base_ref=base_ref,
                    github_repo=GITHUB_REPO,
                    github_ref=github_ref,
                    hf_repo=HF_REPO,
                    hf_ref=hf_ref,
                    base_tree={"Dockerfile": "a" * 40},
                    head_tree={"Dockerfile": "a" * 40},
                    expected_files_compared=1180,
                )

    def test_candidate_additions_deletions_and_duplicate_findings_fail(self) -> None:
        base_ref = "1" * 40
        github_ref = "2" * 40
        hf_ref = "3" * 40
        path = "pages/verify.html"
        finding = {
            "kind": "drift",
            "path": path,
            "severity": "error",
            "ahead": "github",
            "lineage_conflict": False,
            "github_sha": "b" * 40,
            "hf_oid": "a" * 40,
        }
        variants = (
            ({}, {path: "b" * 40}, [finding]),
            ({path: "a" * 40}, {}, [finding]),
            ({path: "a" * 40}, {path: "b" * 40}, [finding, finding]),
        )
        for base_tree, head_tree, findings in variants:
            report = self.candidate_report(
                github_ref=github_ref, hf_ref=hf_ref, findings=findings
            )
            with self.subTest(
                base_tree=base_tree, head_tree=head_tree, count=len(findings)
            ), self.assertRaises(MODULE.ParityError):
                MODULE.validate_candidate_report(
                    report,
                    base_ref=base_ref,
                    github_repo=GITHUB_REPO,
                    github_ref=github_ref,
                    hf_repo=HF_REPO,
                    hf_ref=hf_ref,
                    base_tree=base_tree,
                    head_tree=head_tree,
                    expected_files_compared=1180,
                )

    def test_candidate_cannot_change_protected_admission_inputs(self) -> None:
        base_tree = {
            path: str(index) * 40
            for index, path in enumerate(MODULE.PROTECTED_CANDIDATE_INPUTS, start=1)
        }
        MODULE.validate_protected_candidate_inputs(base_tree, dict(base_tree))
        for path in MODULE.PROTECTED_CANDIDATE_INPUTS:
            changed = dict(base_tree)
            changed[path] = "f" * 40
            with self.subTest(path=path), self.assertRaisesRegex(
                MODULE.ParityError, "protected admission input"
            ):
                MODULE.validate_protected_candidate_inputs(base_tree, changed)
            for remove_from in ("base", "head", "both"):
                missing_base = dict(base_tree)
                missing_head = dict(base_tree)
                if remove_from in ("base", "both"):
                    missing_base.pop(path)
                if remove_from in ("head", "both"):
                    missing_head.pop(path)
                with self.subTest(
                    path=path, remove_from=remove_from
                ), self.assertRaisesRegex(
                    MODULE.ParityError, "protected admission input"
                ):
                    MODULE.validate_protected_candidate_inputs(
                        missing_base, missing_head
                    )

    def test_candidate_must_be_a_strict_descendant(self) -> None:
        base_ref = "1" * 40
        github_ref = "2" * 40
        with self.assertRaisesRegex(MODULE.ParityError, "strict descendant"):
            MODULE.verify_ancestry(
                GITHUB_REPO,
                base_ref=base_ref,
                github_ref=base_ref,
                opener=QueueOpener([]),
            )
        identical_report = self.candidate_report(
            github_ref=base_ref,
            hf_ref="3" * 40,
            findings=[],
        )
        with self.assertRaisesRegex(MODULE.ParityError, "strict descendant"):
            MODULE.validate_candidate_report(
                identical_report,
                base_ref=base_ref,
                github_repo=GITHUB_REPO,
                github_ref=base_ref,
                hf_repo=HF_REPO,
                hf_ref="3" * 40,
                base_tree={"Dockerfile": "a" * 40},
                head_tree={"Dockerfile": "a" * 40},
                expected_files_compared=1180,
            )
        MODULE.verify_ancestry(
            GITHUB_REPO,
            base_ref=base_ref,
            github_ref=github_ref,
            opener=QueueOpener([json.dumps({"status": "ahead"}).encode()]),
        )
        for status in ("identical", "behind", "diverged", None):
            with self.subTest(status=status), self.assertRaisesRegex(
                MODULE.ParityError, "not a strict descendant"
            ):
                MODULE.verify_ancestry(
                    GITHUB_REPO,
                    base_ref=base_ref,
                    github_ref=github_ref,
                    opener=QueueOpener(
                        [json.dumps({"status": status}).encode()]
                    ),
                )

    def test_candidate_main_runs_base_then_head_with_one_immutable_hf_ref(self) -> None:
        base_ref = "1" * 40
        github_ref = "2" * 40
        hf_ref = "3" * 40
        changed_path = "pages/verify.html"
        protected = {
            path: str(index) * 40
            for index, path in enumerate(MODULE.PROTECTED_CANDIDATE_INPUTS, start=4)
        }
        base_tree = {**protected, changed_path: "a" * 40}
        head_tree = {**protected, changed_path: "b" * 40}
        base_report = self.candidate_report(
            github_ref=base_ref,
            hf_ref=hf_ref,
            findings=[],
        )
        candidate_report = self.candidate_report(
            github_ref=github_ref,
            hf_ref=hf_ref,
            findings=[
                {
                    "kind": "drift",
                    "path": changed_path,
                    "severity": "error",
                    "ahead": "huggingface?",
                    "lineage_conflict": False,
                    "github_sha": head_tree[changed_path],
                    "hf_oid": base_tree[changed_path],
                }
            ],
        )

        def run_comparator(**kwargs):
            is_base = kwargs["github_ref"] == base_ref
            kwargs["report_out"].write_text(
                json.dumps(base_report if is_base else candidate_report),
                encoding="utf-8",
            )
            return MODULE.subprocess.CompletedProcess(
                [], 0 if is_base else 1, stdout=""
            )

        with tempfile.TemporaryDirectory() as temporary:
            report_out = Path(temporary) / "admission.json"
            with (
                mock.patch.object(
                    MODULE,
                    "resolve_stable_revision",
                    return_value=hf_ref,
                ) as resolve,
                mock.patch.object(
                    MODULE,
                    "github_blob_tree",
                    side_effect=[head_tree, base_tree],
                ) as trees,
                mock.patch.object(MODULE, "verify_ancestry") as ancestry,
                mock.patch.object(
                    MODULE,
                    "verify_docker_dot_copies",
                    return_value={".well-known/security.txt": "d" * 64},
                ) as leading_dot,
                mock.patch.object(
                    MODULE,
                    "run_comparator",
                    side_effect=run_comparator,
                ) as comparator,
                mock.patch.object(MODULE.sys, "stdout", io.StringIO()),
            ):
                result = MODULE.main(
                    [
                        "--tools-script",
                        str(SCRIPT),
                        "--github-repo",
                        GITHUB_REPO,
                        "--base-ref",
                        base_ref,
                        "--github-ref",
                        github_ref,
                        "--hf-repo",
                        HF_REPO,
                        "--report-out",
                        str(report_out),
                    ]
                )
            output = json.loads(report_out.read_text(encoding="utf-8"))

        self.assertEqual(result, 0)
        resolve.assert_called_once_with(HF_REPO)
        self.assertEqual(
            [call.kwargs["github_ref"] for call in trees.call_args_list],
            [github_ref, base_ref],
        )
        ancestry.assert_called_once_with(
            GITHUB_REPO,
            base_ref=base_ref,
            github_ref=github_ref,
        )
        leading_dot.assert_called_once_with(
            github_repo=GITHUB_REPO,
            github_ref=base_ref,
            hf_repo=HF_REPO,
            hf_ref=hf_ref,
            tree=base_tree,
            derived_artifacts={},
        )
        self.assertEqual(
            [call.kwargs["github_ref"] for call in comparator.call_args_list],
            [base_ref, github_ref],
        )
        self.assertTrue(
            all(
                call.kwargs["hf_ref"] == hf_ref
                and call.kwargs["capture"] is True
                for call in comparator.call_args_list
            )
        )
        self.assertEqual(output["base_ref"], base_ref)
        self.assertEqual(output["github_ref"], github_ref)
        self.assertEqual(output["immutable_hf_ref"], hf_ref)
        self.assertEqual(output["review_bound_drift_paths"], [changed_path])
        self.assertEqual(output["candidate_changed_path_count"], 1)
        self.assertEqual(output["admission_status"], "ok")
        self.assertEqual(output["proof_status"], "review-bound-candidate-delta")

    def test_comparator_invocation_is_immutable_and_has_no_allowlist(self) -> None:
        github_ref = "1" * 40
        hf_ref = "2" * 40
        tools_script = ROOT / ".github" / "scripts" / "comparator.py"
        report_out = ROOT / "candidate-report.json"
        completed = MODULE.subprocess.CompletedProcess([], 0, stdout="")
        with mock.patch.object(MODULE.subprocess, "run", return_value=completed) as run:
            self.assertIs(
                MODULE.run_comparator(
                    tools_script=tools_script,
                    github_repo=GITHUB_REPO,
                    github_ref=github_ref,
                    hf_repo=HF_REPO,
                    hf_ref=hf_ref,
                    report_out=report_out,
                    capture=True,
                ),
                completed,
            )
        command = run.call_args.args[0]
        self.assertEqual(
            command,
            [
                MODULE.sys.executable,
                "-I",
                "-B",
                str(tools_script),
                "--github-remote",
                "--github-repo",
                GITHUB_REPO,
                "--hf-repo",
                HF_REPO,
                "--github-ref",
                github_ref,
                "--hf-ref",
                hf_ref,
                "--allow",
                "",
                "--report-out",
                str(report_out),
            ],
        )
        self.assertEqual(
            run.call_args.kwargs,
            {
                "check": False,
                "text": True,
                "stdout": MODULE.subprocess.PIPE,
                "stderr": MODULE.subprocess.STDOUT,
            },
        )


class FailedParityReceiptTests(unittest.TestCase):
    def exercise_failure(self, raw=None, *, resolve_error=None, returncode=1):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/'failure.json'
            output.write_text('{"proof_status":"exact","stale":true}')
            def comparator(**arguments):
                if raw is not None:
                    arguments['report_out'].write_bytes(raw)
                return MODULE.subprocess.CompletedProcess([],returncode,stdout='bounded comparator failure')
            with mock.patch.object(MODULE,'resolve_stable_revision',side_effect=resolve_error,return_value='b'*40), \
                    mock.patch.object(MODULE,'github_blob_tree',return_value={}), \
                    mock.patch.object(MODULE,'run_comparator',side_effect=comparator), \
                    mock.patch.object(MODULE.sys,'stderr',io.StringIO()):
                with self.assertRaises((MODULE.ParityError,OSError,json.JSONDecodeError,UnicodeError,RecursionError)):
                    MODULE.main(['--tools-script',str(SCRIPT),'--github-repo',GITHUB_REPO,
                                 '--github-ref','a'*40,'--hf-repo',HF_REPO,'--report-out',str(output)])
            value=json.loads(output.read_text())
        self.assertEqual(value['schema'],'szl.hf-repository-parity-failure/v1')
        self.assertEqual(value['status'],'blocked')
        self.assertEqual(value['proof_status'],'unproved')
        self.assertIs(value['complete'],False)
        self.assertEqual(value['github_ref'],'a'*40)
        self.assertEqual(value['hf_repo'],HF_REPO)
        self.assertNotIn('stale',value)
        self.assertNotIn('leading_dot_copy',value)
        self.assertIn('observed_at',value)
        return value

    def test_nonzero_comparator_retains_drift_and_digest_then_fails(self):
        raw=json.dumps({'status':'drift','error_count':1,'findings':[{'path':'routers/data/model-pretraining-snapshot.json'}]}).encode()
        value=self.exercise_failure(raw)
        self.assertEqual(value['immutable_hf_ref'],'b'*40)
        self.assertEqual(value['comparators']['strict']['report'],json.loads(raw))
        self.assertEqual(value['comparators']['strict']['sha256'],MODULE.hashlib.sha256(raw).hexdigest())
        self.assertIn('non-zero',value['reason'])

    def test_invalid_json_retains_digest_and_stays_unproved(self):
        raw=b'{"partial":'
        value=self.exercise_failure(raw)
        self.assertEqual(value['error_type'],'JSONDecodeError')
        self.assertEqual(value['comparators']['strict']['sha256'],MODULE.hashlib.sha256(raw).hexdigest())
        self.assertNotIn('report',value['comparators']['strict'])

    def test_missing_report_does_not_leave_stale_success(self):
        value=self.exercise_failure()
        self.assertEqual(value['error_type'],'FileNotFoundError')
        self.assertEqual(value['comparators'],{})

    def test_invalid_utf8_retains_digest_and_stays_unproved(self):
        value=self.exercise_failure(b'\xff')
        self.assertEqual(value['error_type'],'UnicodeDecodeError')
        self.assertNotIn('report',value['comparators']['strict'])

    def test_json_decoder_recursion_failure_retains_digest(self):
        raw=b'['*10000+b'0'+b']'*10000
        value=self.exercise_failure(raw)
        # CPython 3.12 raises RecursionError while decoding this payload;
        # newer decoders may accept it and the verifier's explicit nesting
        # bound then fails closed with ParityError. Both paths must retain the
        # raw-report digest and must not admit an unbounded parsed report.
        self.assertIn(value['error_type'], {'RecursionError', 'ParityError'})
        if value['error_type'] == 'ParityError':
            self.assertIn('nesting exceeds evidence bound', value['reason'])
        self.assertEqual(value['comparators']['strict']['sha256'],MODULE.hashlib.sha256(raw).hexdigest())
        self.assertNotIn('report',value['comparators']['strict'])

    def test_deep_valid_json_cannot_break_failure_receipt_encoding(self):
        value=self.exercise_failure(b'['*64+b'0'+b']'*64)
        self.assertEqual(value['error_type'],'ParityError')
        self.assertIn('nesting',value['reason'])
        self.assertNotIn('report',value['comparators']['strict'])

    def test_unavailable_hub_does_not_invent_revision(self):
        value=self.exercise_failure(resolve_error=MODULE.ParityError('Hub unavailable'))
        self.assertIsNone(value['immutable_hf_ref'])
        self.assertEqual(value['reason'],'Hub unavailable')

    def test_zero_exit_invalid_report_still_fails_and_retains_evidence(self):
        value=self.exercise_failure(b'{"status":"ok"}',returncode=0)
        self.assertEqual(value['error_type'],'ParityError')
        self.assertEqual(value['comparators']['strict']['report'],{'status':'ok'})


class DerivedDotCopyTests(unittest.TestCase):
    SECURITY = ".well-known/security.txt"
    PUBLISHER = ".github/scripts/publish_readiness_verdict.py"
    # Generated x402 price manifest, batched into the security.txt COPY.
    X402_MANIFEST = ".well-known/x402-pricing.json"
    # Public price card copied from szl-billing, batched into the same COPY.
    PRICE_CARD = ".well-known/szl-price-card.json"

    @staticmethod
    def oid(body):
        return MODULE.hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest()

    def fixture(self):
        dockerfile = (f"COPY {self.SECURITY} ./security.txt\n"
                      f"COPY {self.PUBLISHER} ./publisher.py\n").encode()
        files = {"Dockerfile": dockerfile, self.SECURITY: b"security", self.PUBLISHER: b"publisher"}
        return files, {path: self.oid(body) for path, body in files.items()}

    def verify(self, files, tree, replacement=None):
        urls = []
        def opener(request, timeout):
            self.assertEqual(timeout, 30)
            url = request.full_url
            urls.append(url)
            gh_prefix = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{'a' * 40}/"
            hf_prefix = f"https://huggingface.co/spaces/{HF_REPO}/resolve/{'b' * 40}/"
            if url.startswith(gh_prefix):
                body = files[url.removeprefix(gh_prefix)]
            else:
                self.assertTrue(url.startswith(hf_prefix), url)
                path = url.removeprefix(hf_prefix)
                body = replacement if path == self.PUBLISHER and replacement is not None else files[path]
            return io.BytesIO(body)
        result = MODULE.verify_docker_dot_copies(
            github_repo=GITHUB_REPO, github_ref="a" * 40, hf_repo=HF_REPO, hf_ref="b" * 40,
            tree=tree, opener=opener)
        self.assertEqual(len(urls), 5)
        return result

    def test_both_real_sources_are_bound_to_exact_tree_and_hf_bytes(self):
        files, tree = self.fixture()
        proof = self.verify(files, tree)
        self.assertEqual(set(proof), {self.SECURITY, self.PUBLISHER})
        self.assertEqual(proof[self.PUBLISHER], MODULE.hashlib.sha256(files[self.PUBLISHER]).hexdigest())

    def test_readiness_publisher_hf_drift_fails_even_when_comparator_misses_it(self):
        files, tree = self.fixture()
        with self.assertRaisesRegex(MODULE.ParityError, "dot-prefixed COPY source drift"):
            self.verify(files, tree, replacement=b"altered publisher")

    def test_dockerfile_and_hidden_bytes_must_match_exact_git_tree(self):
        files, tree = self.fixture()
        for path in ("Dockerfile", self.SECURITY, self.PUBLISHER):
            altered = dict(files, **{path: files[path] + b"\n"})
            with self.subTest(path=path), self.assertRaisesRegex(MODULE.ParityError, "do not match Git tree"):
                self.verify(altered, tree)

    def test_missing_hidden_source_and_unsupported_expansion_fail_closed(self):
        files, tree = self.fixture()
        for source in (".github/missing.py", ".github/", ".github/*.py", ".github/$FILE", "../escape", "."):
            text = f"COPY {self.SECURITY} ./\nCOPY {source} ./\n"
            with self.subTest(source=source), self.assertRaisesRegex(MODULE.ParityError, "literal tracked file"):
                MODULE.docker_dot_copy_paths(text, tree)
        with self.assertRaisesRegex(MODULE.ParityError, "required security source"):
            MODULE.docker_dot_copy_paths(f"COPY {self.PUBLISHER} ./\n", tree)

    def test_json_options_continuations_duplicates_and_stage_sources(self):
        _, tree = self.fixture()
        text = (f'COPY --chmod=444 ["{self.SECURITY}", "./"]\n'
                f'COPY \\\n  ./{self.PUBLISHER} ./publisher.py\n'
                f'ADD {self.SECURITY} ./again\n'
                'COPY --from=builder .hidden-stage-file ./\n')
        self.assertEqual(MODULE.docker_dot_copy_paths(text, tree), tuple(sorted((self.SECURITY, self.PUBLISHER))))

    def test_current_dockerfile_has_all_guarded_hidden_sources(self):
        tree = {self.SECURITY: "a" * 40, self.PUBLISHER: "b" * 40,
                ".github/workflows/hf-sync.yml": "c" * 40,
                MODULE.RUNTIME_MARKER: "d" * 40, self.X402_MANIFEST: "e" * 40,
                self.PRICE_CARD: "9" * 40,
                MODULE.RELEASE_MANIFEST: "f" * 40}
        self.assertEqual(MODULE.docker_dot_copy_paths((ROOT / "Dockerfile").read_text(), tree),
                         tuple(sorted(tree)))

    def test_extra_duplicate_or_wrong_warnings_are_never_admitted(self):
        files, tree = self.fixture()
        proof = self.verify(files, tree)
        report = ImmutableRepositoryParityTests.candidate_report(
            github_ref="a" * 40, hf_ref="b" * 40, findings=[])
        report["findings"] = MODULE.dot_copy_warnings(tuple(proof))
        report["warn_count"] = 2
        arguments = dict(github_repo=GITHUB_REPO, github_ref="a" * 40,
                         hf_repo=HF_REPO, hf_ref="b" * 40, guarded_dot_paths=tuple(proof))
        MODULE.validate_report(report, **arguments)
        for findings in (report["findings"][:1], report["findings"] * 2,
                         [*report["findings"], {"kind": "missing-both", "severity": "warn", "path": "unrelated"}],
                         [{**item, "kind": "missing-hf"} for item in report["findings"]]):
            broken = {**report, "findings": findings, "warn_count": len(findings)}
            with self.subTest(findings=findings), self.assertRaises(MODULE.ParityError):
                MODULE.validate_report(broken, **arguments)
        with self.assertRaisesRegex(MODULE.ParityError, "ambiguous"):
            MODULE.dot_copy_warnings((".hidden", "..hidden"))

    def test_candidate_cannot_hide_a_changed_publisher_behind_its_normalized_warning(self):
        tree = {path: "a" * 40 for path in MODULE.PROTECTED_CANDIDATE_INPUTS}
        tree[self.PUBLISHER] = "b" * 40
        head = {**tree, self.PUBLISHER: "c" * 40}
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(MODULE, "resolve_stable_revision", return_value="d" * 40), \
                mock.patch.object(MODULE, "github_blob_tree", side_effect=[head, tree]), \
                mock.patch.object(MODULE, "verify_ancestry"), \
                mock.patch.object(MODULE, "verify_docker_dot_copies", return_value={
                    self.SECURITY: "e" * 64, self.PUBLISHER: "f" * 64}), \
                mock.patch.object(MODULE, "run_comparator") as comparator:
            with self.assertRaisesRegex(MODULE.ParityError, "changed a guarded"):
                MODULE.main(["--tools-script", str(SCRIPT), "--github-repo", GITHUB_REPO,
                             "--base-ref", "1" * 40, "--github-ref", "2" * 40,
                             "--hf-repo", HF_REPO, "--report-out", str(Path(directory) / "report.json")])
            comparator.assert_not_called()


class AuthenticatedDerivedMarkerTests(unittest.TestCase):
    """Offline signature boundary fixtures; no live attestation is claimed."""

    def setUp(self):
        self.source, self.hf, self.publisher = "a" * 40, "b" * 40, "c" * 40
        self.files = {
            MODULE.RUNTIME_MARKER: MODULE.RUNTIME_PLACEHOLDER,
            ".github/workflows/hf-sync.yml": f"uses: {MODULE.RUNTIME_SIGNER}@{self.publisher}\n".encode(),
            "szl_readiness_artifact.py": (ROOT / "szl_readiness_artifact.py").read_bytes(),
            "szl_runtime_identity.py": (ROOT / "szl_runtime_identity.py").read_bytes(),
        }
        self.tree = {path: DerivedDotCopyTests.oid(body) for path, body in self.files.items()}
        self.marker = {"schema": "szl.runtime-source-marker/v1", "source_repository": GITHUB_REPO,
                       "source_sha": self.source, "target": HF_REPO, "run_id": 123, "run_attempt": 2,
                       "publisher_sha": self.publisher, "nonce": "d" * 64,
                       "catalog": {name: {"source_path": name, "sha256": "e" * 64, "size": 1}
                                   for name in ("observer_runtime.py", "szl_runtime_identity.py", "serve.py",
                                                "gdw_runtime.py", ".github/scripts/hf-sync.yml")}}
        self.raw = self.canonical(self.marker)
        self.expected_binding = self.canonical({"schema": "szl.runtime-source-binding/v1",
            "marker": self.marker, "hf_revision": self.hf, "scope": "FINAL_APP_SOURCE_COPY_FILES",
            "image_attestation": False, "hardware_attestation": False, "execution_authority": False})
        self.invocation = f"https://github.com/{GITHUB_REPO}/actions/runs/123/attempts/2"
        self.commands = []

    @staticmethod
    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()

    def opener(self, request, timeout):
        self.assertEqual(timeout, 30)
        prefix = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{self.source}/"
        if request.full_url.startswith(prefix):
            return io.BytesIO(self.files[request.full_url.removeprefix(prefix)])
        self.assertEqual(request.full_url,
            f"https://huggingface.co/spaces/{HF_REPO}/resolve/{self.hf}/{MODULE.RUNTIME_MARKER}")
        return io.BytesIO(self.raw)

    def verified_cli(self, command, **kwargs):
        self.commands.append(command)
        self.assertEqual(command[:3], ["gh", "attestation", "verify"])
        self.assertEqual(kwargs["env"]["GH_TOKEN"], "fixture-job-read-token")
        self.assertNotIn("GITHUB_TOKEN", kwargs["env"])
        self.assertNotIn("HF_TOKEN", kwargs["env"])
        body = Path(command[3]).read_bytes()
        accepted = 0 if body == self.expected_binding else 1
        kwargs["stdout"].write(self.canonical([{"verificationResult": {"signature": {
            "certificate": {"runInvocationURI": self.invocation}}}}]))

        class _VerifiedProcess:
            def poll(_self):
                return accepted

            def wait(_self, timeout=None):
                return accepted

            def terminate(_self):
                return None

            def kill(_self):
                return None

        return _VerifiedProcess()

    def verify(self):
        with mock.patch.dict(MODULE.os.environ, {"GITHUB_TOKEN": "fixture-job-read-token"}), \
                mock.patch.object(MODULE.subprocess, "Popen", side_effect=self.verified_cli):
            return MODULE.verify_derived_runtime_marker(github_repo=GITHUB_REPO,
                github_ref=self.source, hf_repo=HF_REPO, hf_ref=self.hf,
                tree=self.tree, opener=self.opener)

    def test_exact_binding_is_authenticated_and_never_labeled_source_equality(self):
        proof = self.verify()
        self.assertEqual(proof["status"], "authenticated-derived")
        self.assertEqual(proof["evidence_class"], "REPORTED")
        self.assertFalse(proof["source_byte_equality"])
        self.assertFalse(proof["execution_authority"])
        self.assertEqual(proof["binding_sha256"], MODULE.hashlib.sha256(self.expected_binding).hexdigest())
        command = self.commands[0]
        for flag, expected in (("--repo", GITHUB_REPO), ("--signer-workflow", MODULE.RUNTIME_SIGNER),
                               ("--signer-digest", self.publisher), ("--source-digest", self.source),
                               ("--source-ref", "refs/heads/main")):
            self.assertEqual(command[command.index(flag) + 1], expected)

    def test_changed_nonce_or_catalog_cannot_reuse_the_original_signature(self):
        for field, value in (("nonce", "f" * 64), ("catalog", {**self.marker["catalog"],
                "extra.py": {"source_path": "extra.py", "sha256": "f" * 64, "size": 1}})):
            with self.subTest(field=field):
                self.raw = self.canonical({**self.marker, field: value})
                with self.assertRaisesRegex(MODULE.ParityError, "attestation was not verified"):
                    self.verify()

    def test_wrong_source_publisher_target_attempt_or_noncanonical_bytes_fail(self):
        for field, value in (("source_sha", "f" * 40), ("publisher_sha", "f" * 40),
                             ("target", "SZLHOLDINGS/other"), ("run_attempt", 3)):
            with self.subTest(field=field):
                self.raw = self.canonical({**self.marker, field: value})
                with self.assertRaises(MODULE.ParityError):
                    self.verify()
        self.raw = self.canonical(self.marker) + b"\n"
        with self.assertRaisesRegex(MODULE.ParityError, "differs from canonical"):
            self.verify()

    def test_certificate_invocation_must_match_even_after_signature_success(self):
        self.invocation = self.invocation.replace("attempts/2", "attempts/1")
        with self.assertRaisesRegex(MODULE.ParityError, "attestation was not verified"):
            self.verify()

    def test_source_placeholder_workflow_and_loaded_contract_are_git_blob_bound(self):
        for path in self.files:
            before = self.files[path]
            self.files[path] += b"\n"
            with self.subTest(path=path), self.assertRaisesRegex(MODULE.ParityError, "do not match Git tree"):
                self.verify()
            self.files[path] = before
        self.files[MODULE.RUNTIME_MARKER] = b'{"schema":"different"}\n'
        self.tree[MODULE.RUNTIME_MARKER] = DerivedDotCopyTests.oid(self.files[MODULE.RUNTIME_MARKER])
        with self.assertRaisesRegex(MODULE.ParityError, "exact unavailable placeholder"):
            self.verify()

    def test_missing_job_credential_has_no_generic_token_fallback(self):
        with mock.patch.dict(MODULE.os.environ, {"GH_TOKEN": "must-not-be-used"}, clear=True), \
                mock.patch.object(MODULE.subprocess, "Popen") as run:
            with self.assertRaisesRegex(MODULE.ParityError, "job's GitHub read credential"):
                MODULE.verify_derived_runtime_marker(github_repo=GITHUB_REPO,
                    github_ref=self.source, hf_repo=HF_REPO, hf_ref=self.hf,
                    tree=self.tree, opener=self.opener)
            run.assert_not_called()

    def test_oversized_or_duplicate_marker_is_rejected(self):
        for raw in (b"x" * (1024 * 1024 + 1), b'{"schema":"x","schema":"y"}', MODULE.RUNTIME_PLACEHOLDER):
            self.raw = raw
            with self.subTest(size=len(raw)), self.assertRaises(MODULE.ParityError):
                self.verify()

    def test_strict_report_keeps_derived_artifact_out_of_exact_source_list(self):
        proof = self.verify()
        paths = (".well-known/security.txt", MODULE.RUNTIME_MARKER)
        report = ImmutableRepositoryParityTests.candidate_report(
            github_ref=self.source, hf_ref=self.hf, findings=[])
        report.update(findings=MODULE.dot_copy_warnings(paths), warn_count=len(paths))

        def compare(**kwargs):
            kwargs["report_out"].write_text(json.dumps(report), encoding="utf-8")
            return MODULE.subprocess.CompletedProcess([], 0, stdout="")

        def hidden(**kwargs):
            kwargs["derived_artifacts"][MODULE.RUNTIME_MARKER] = proof
            return {".well-known/security.txt": "f" * 64, MODULE.RUNTIME_MARKER: proof["sha256"]}

        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(MODULE, "resolve_stable_revision", return_value=self.hf), \
                mock.patch.object(MODULE, "github_blob_tree", return_value=self.tree), \
                mock.patch.object(MODULE, "run_comparator", side_effect=compare), \
                mock.patch.object(MODULE, "verify_docker_dot_copies", side_effect=hidden), \
                mock.patch.object(MODULE.sys, "stdout", io.StringIO()):
            output = Path(temporary) / "proof.json"
            self.assertEqual(MODULE.main(["--tools-script", str(SCRIPT), "--github-repo", GITHUB_REPO,
                "--github-ref", self.source, "--hf-repo", HF_REPO, "--report-out", str(output)]), 0)
            observed = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(observed["proof_status"], "exact-source-and-authenticated-derived")
        self.assertEqual(observed["derived_artifacts"], [proof])
        self.assertEqual([item["path"] for item in observed["leading_dot_copies"]],
                         [".well-known/security.txt"])

    def test_attestation_failure_names_the_contract_reason_code(self):
        self.raw = self.canonical({**self.marker, "nonce": "f" * 64})
        with self.assertRaisesRegex(MODULE.ParityError, "RUNTIME_ATTESTATION_REJECTED"):
            self.verify()
        self.invocation = self.invocation.replace("attempts/2", "attempts/1")
        self.raw = self.canonical(self.marker)
        with self.assertRaisesRegex(
                MODULE.ParityError, "RUNTIME_ATTESTATION_INVOCATION_MISMATCH"):
            self.verify()

    def test_foreign_failure_never_echoes_provider_text(self):
        leak = "https://user:ghp_secret@example.invalid/x"

        def explode(*_args, **_kwargs):
            raise ValueError(leak)

        with mock.patch.dict(MODULE.os.environ, {"GITHUB_TOKEN": "fixture-job-read-token"}), \
                mock.patch.object(MODULE.subprocess, "Popen", side_effect=explode):
            with self.assertRaises(MODULE.ParityError) as caught:
                MODULE.verify_derived_runtime_marker(github_repo=GITHUB_REPO,
                    github_ref=self.source, hf_repo=HF_REPO, hf_ref=self.hf,
                    tree=self.tree, opener=self.opener)
        message = str(caught.exception)
        self.assertIn("ValueError", message)
        self.assertNotIn("ghp_secret", message)
        self.assertNotIn("example.invalid", message)

class DerivedReleaseManifestTests(unittest.TestCase):
    """#3770: the publisher-generated manifest is re-derived, never trusted."""

    GH = "a" * 40
    HF = "b" * 40
    PLACEHOLDER = (ROOT / ".szl-release-manifest.json").read_bytes()
    DOCKERFILE = (b"FROM scratch\nARG A11OY_ALLOY_GGUF_REPO=SZLHOLDINGS/SZL-Khipu-1.5B-GGUF\n"
                  b"ARG A11OY_ALLOY_GGUF_REV=" + b"d" * 40 + b"\n")

    @staticmethod
    def oid(body):
        return MODULE.hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest()

    def generated(self, **runtime_overrides):
        runtime = {
            "served_frontend_sha256": MODULE.hashlib.sha256(b"<html/>").hexdigest(),
            "api_contract_sha256": MODULE.hashlib.sha256(b"# contract").hexdigest(),
            "model_identity": "SZLHOLDINGS/SZL-Khipu-1.5B-GGUF@" + "d" * 40,
            "deployment_identity": f"{HF_REPO}@{self.GH}",
        }
        runtime.update(runtime_overrides)
        doc = {"kind": "szl.release-manifest/v1", "status": "GENERATED",
               "release_id": "a11oy-" + self.GH[:12], "generated_at": "UNKNOWN",
               "source": {"git_commit": self.GH, "git_ref": "refs/heads/main"},
               "runtime": runtime, "api_contract_source": "docs/api-contract.md",
               "honesty": {"never_hardcoded": True, "missing_values_stay_unknown": True}}
        return MODULE.json.dumps(doc, indent=2, sort_keys=True).encode() + b"\n"

    def run_verify(self, published, placeholder=None):
        gh_files = {MODULE.RELEASE_MANIFEST: placeholder or self.PLACEHOLDER,
                    "Dockerfile": self.DOCKERFILE, "console/index.html": b"<html/>",
                    "docs/api-contract.md": b"# contract"}
        tree = {path: self.oid(body) for path, body in gh_files.items()}
        gh_prefix = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{self.GH}/"
        hf_prefix = f"https://huggingface.co/spaces/{HF_REPO}/resolve/{self.HF}/"

        def opener(request, timeout):
            url = request.full_url
            if url.startswith(gh_prefix):
                return io.BytesIO(gh_files[url.removeprefix(gh_prefix)])
            self.assertEqual(url, hf_prefix + MODULE.RELEASE_MANIFEST)
            return io.BytesIO(published)

        return MODULE.verify_derived_release_manifest(
            github_repo=GITHUB_REPO, github_ref=self.GH, hf_repo=HF_REPO, hf_ref=self.HF,
            tree=tree, opener=opener)

    def test_exact_regeneration_is_authenticated_as_derived(self):
        proof = self.run_verify(self.generated())
        self.assertEqual(proof["status"], "authenticated-derived")
        self.assertEqual(proof["source_sha"], self.GH)

    def test_any_value_drift_is_refused(self):
        for override in ({"served_frontend_sha256": "1" * 64},
                         {"model_identity": "SZLHOLDINGS/other@" + "d" * 40},
                         {"deployment_identity": f"{HF_REPO}@{'c' * 40}"}):
            with self.subTest(override=override), self.assertRaises(MODULE.ParityError):
                self.run_verify(self.generated(**override))

    def test_placeholder_on_space_or_non_placeholder_source_is_refused(self):
        with self.assertRaises(MODULE.ParityError):
            self.run_verify(self.PLACEHOLDER)
        with self.assertRaises(MODULE.ParityError):
            self.run_verify(self.generated(), placeholder=self.generated())

    def test_publication_lag_is_named(self):
        lagging = self.generated().replace(self.GH.encode(), b"c" * 40)
        with self.assertRaisesRegex(MODULE.ParityError, "PUBLICATION_LAG|runtime values"):
            self.run_verify(lagging)

    def test_noncanonical_serialization_is_refused(self):
        with self.assertRaisesRegex(MODULE.ParityError, "canonical serialization"):
            self.run_verify(self.generated().replace(b"\n", b"\r\n"))


class PublicationPreflightTests(unittest.TestCase):
    base, old, first, second = (c * 40 for c in "abcd")
    current = json.dumps({"ref": "refs/heads/main",
                          "object": {"type": "commit", "sha": base}}).encode()
    ahead = b'{"status":"ahead"}'

    @staticmethod
    def revision(sha):
        return json.dumps({"sha": sha}).encode()

    @staticmethod
    def manifest(sha):
        return json.dumps({"kind": MODULE.RELEASE_MANIFEST_KIND, "status": "GENERATED",
                           "source": {"git_commit": sha}}, sort_keys=True, indent=2).encode() + b"\n"

    def setUp(self):
        self.lag = [self.revision(self.first), self.manifest(self.old), self.current, self.ahead]
        self.pause = mock.Mock()

    def observe(self, items, clock=lambda: 0):
        return MODULE._await_pr_publication(
            GITHUB_REPO, self.base, HF_REPO, opener=QueueOpener(items),
            pause=self.pause, clock=clock)

    def test_current_needs_no_wait(self):
        self.assertEqual(self.observe([self.revision(self.first), self.manifest(self.base)]), self.first)
        self.pause.assert_not_called()

    def test_wait_for_exact_successor_of_confirmed_ancestor(self):
        items = self.lag + [self.revision(self.first), self.revision(self.second),
                            self.manifest(self.base), self.current]
        self.assertEqual(self.observe(items), self.second)
        self.assertEqual(self.pause.call_args_list, [mock.call(15), mock.call(15)])

    def test_malformed_unrelated_or_superseded_fails_without_sleep(self):
        for items in ([self.revision(self.first), b"{}"],
                      [self.revision(self.first), self.manifest(None)],
                      self.lag[:2] + [b"{}"], self.lag[:3] + [b'{"status":"diverged"}']):
            with self.subTest(items=items), self.assertRaises(MODULE.ParityError):
                self.observe(items)
        self.pause.assert_not_called()

    def test_never_follow_a_chain_of_other_publications(self):
        for tail in ([self.manifest(self.old)], [self.manifest(self.base), b"{}"]):
            with self.subTest(tail=tail), self.assertRaisesRegex(MODULE.ParityError, "PUBLICATION_LAG"):
                self.observe(self.lag + [self.revision(self.second)] + tail)

    def test_attempt_and_clock_bounds(self):
        unchanged = self.revision(self.first)
        items = self.lag + [unchanged] * 3 + [self.current, unchanged] * 5
        with self.assertRaisesRegex(MODULE.ParityError, "timed out"):
            self.observe(items)
        self.assertEqual(self.pause.call_count, 8)
        self.assertEqual(sum(call.args[0] for call in self.pause.call_args_list), 450)
        self.pause.reset_mock()
        with self.assertRaisesRegex(MODULE.ParityError, "timed out"):
            self.observe(self.lag, clock=mock.Mock(side_effect=[0, 478]))
        self.pause.assert_not_called()

    def test_queued_exact_publication_after_two_minutes(self):
        now = [0]
        def advance(seconds):
            now[0] += seconds

        self.pause.side_effect = advance
        unchanged = self.revision(self.first)
        items = self.lag + [unchanged] * 3 + [self.current, unchanged] * 3
        items += [self.current, self.revision(self.second), self.manifest(self.base), self.current]
        self.assertEqual(self.observe(items, clock=lambda: now[0]), self.second)
        self.assertEqual(now[0], 360)

    def test_superseded_while_waiting_stops_before_next_space_read(self):
        moved = self.current.replace(self.base.encode(), self.old.encode())
        items = self.lag + [self.revision(self.first)] * 3 + [moved]
        with self.assertRaisesRegex(MODULE.ParityError, "cannot confirm PR base"):
            self.observe(items)
        self.assertEqual(self.pause.call_count, 4)

    def test_oversleep_cannot_start_a_late_probe(self):
        with self.assertRaisesRegex(MODULE.ParityError, "timed out"):
            self.observe(self.lag, clock=mock.Mock(side_effect=[0, 0, 480]))
        self.pause.assert_called_once_with(15)

    def test_late_exact_successor_still_requires_current_main(self):
        items = self.lag + [self.revision(self.first)] * 3
        items += [self.current, self.revision(self.second), self.manifest(self.base), b"{}"]
        with self.assertRaisesRegex(MODULE.ParityError, "cannot confirm PR base"):
            self.observe(items)

    def test_only_pr_base_waits_and_stable_read_is_still_mandatory(self):
        args = MODULE.argparse.Namespace(github_repo=GITHUB_REPO, github_ref=self.base,
                                         hf_repo=HF_REPO, base_ref="")
        env = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_JOB": "hf-module-drift",
               "SOURCE_REF": self.base}
        with mock.patch.dict(MODULE.os.environ, env), \
                mock.patch.object(MODULE, "_await_pr_publication", return_value=self.first) as wait, \
                mock.patch.object(MODULE, "resolve_stable_revision", return_value=self.second) as stable:
            with self.assertRaisesRegex(MODULE.ParityError, "moved"):
                MODULE._admit_revision(args)
            stable.return_value = self.first
            self.assertEqual(MODULE._admit_revision(args), self.first)
            stable.side_effect = MODULE.ParityError("unstable")
            with self.assertRaisesRegex(MODULE.ParityError, "unstable"):
                MODULE._admit_revision(args)
            stable.side_effect = None
            wait.reset_mock()
            for key in env:
                with mock.patch.dict(MODULE.os.environ, {key: "other"}):
                    self.assertEqual(MODULE._admit_revision(args), self.first)
            args.base_ref = self.old
            self.assertEqual(MODULE._admit_revision(args), self.first)
            wait.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
