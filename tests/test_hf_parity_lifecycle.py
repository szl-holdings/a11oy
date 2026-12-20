from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR_PATH = ROOT / "scripts" / "validate_hf_parity_lifecycle.py"
SPEC = importlib.util.spec_from_file_location("validate_hf_parity_lifecycle", VALIDATOR_PATH)
assert SPEC and SPEC.loader
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)

WORKFLOW = (ROOT / ".github" / "workflows" / "hf-module-drift.yml").read_text(
    encoding="utf-8"
)
SYNC = (ROOT / ".github" / "workflows" / "hf-sync.yml").read_text(
    encoding="utf-8"
)


def errors_for(workflow: str = WORKFLOW, sync: str = SYNC) -> list[str]:
    return validator.validate_text(workflow, sync)


class HFParityLifecycleTests(unittest.TestCase):
    def test_committed_lifecycle_contract_passes(self) -> None:
        self.assertEqual(validator.validate(), [])

    def test_reintroducing_pr_candidate_byte_parity_fails_closed(self) -> None:
        mutated = WORKFLOW.replace(
            "  hf-repository-parity:\n"
            "    name: Immutable HF repository byte parity\n"
            "    if: github.event_name != 'pull_request'",
            "  hf-repository-parity:\n"
            "    name: Immutable HF repository byte parity\n"
            "    if: github.event_name == 'pull_request'",
            1,
        )
        errors = errors_for(mutated)
        self.assertTrue(
            any("must not run against an unmerged PR head" in error for error in errors)
        )

    def test_post_deploy_job_cannot_consume_pr_head_sha(self) -> None:
        mutated = WORKFLOW.replace(
            "SOURCE_REF: ${{ github.sha }}",
            "SOURCE_REF: ${{ github.event.pull_request.head.sha }}",
            1,
        )
        errors = errors_for(mutated)
        self.assertTrue(any("exact protected main" in error for error in errors))
        self.assertTrue(
            any("must not consume pull-request event fields" in error for error in errors)
        )

    def test_historical_candidate_selector_cannot_become_executable(self) -> None:
        mutated = WORKFLOW.replace(
            "source/.github/scripts/verify_hf_repository_parity.py",
            "source/.github/scripts/select_hf_candidate_admission.py",
            1,
        )
        errors = errors_for(mutated)
        self.assertTrue(any("candidate selector must not execute" in error for error in errors))
        self.assertTrue(any("verifier must execute exactly twice" in error for error in errors))

    def test_direct_push_trigger_is_rejected_as_a_publication_race(self) -> None:
        mutated = WORKFLOW.replace(
            "on:\n  pull_request:",
            "on:\n  push:\n    branches: [main]\n  pull_request:",
            1,
        )
        errors = errors_for(mutated)
        self.assertTrue(any("must not run directly on push" in error for error in errors))

    def test_missing_hf_sync_post_deploy_call_fails_closed(self) -> None:
        mutated = SYNC.replace(validator.POST_DEPLOY_CALL, "uses: ./missing.yml", 1)
        errors = errors_for(sync=mutated)
        self.assertTrue(any("must await the local parity workflow" in error for error in errors))
        self.assertTrue(
            any("must appear after the governed publication job" in error for error in errors)
        )

    def test_awaited_call_before_deployment_is_rejected(self) -> None:
        call = validator.POST_DEPLOY_CALL
        mutated = SYNC.replace(call, "uses: ./missing.yml", 1)
        mutated = call + "\n" + mutated
        errors = errors_for(sync=mutated)
        self.assertTrue(
            any("must appear after the governed publication job" in error for error in errors)
        )

    def test_fire_and_forget_dispatch_is_rejected(self) -> None:
        mutated = SYNC + "\n# active mutation fixture\n" + (
            'gh workflow run hf-module-drift.yml --repo "$GITHUB_REPOSITORY" --ref main\n'
        )
        self.assertTrue(
            any(
                "must not fire-and-forget" in error
                for error in errors_for(sync=mutated)
            )
        )

    def test_terminal_exact_main_authorization_is_required_after_parity(self) -> None:
        missing = SYNC.replace(
            "  terminal-source-authorization:\n",
            "  removed-terminal-source-authorization:\n",
            1,
        )
        self.assertTrue(
            any("terminal exact-main authorization job is missing" in error for error in errors_for(sync=missing))
        )

        terminal = SYNC[SYNC.index("  terminal-source-authorization:\n") :]
        reordered = SYNC[: SYNC.index("  post-deployment-parity:\n")]
        reordered += terminal + "\n" + SYNC[
            SYNC.index("  post-deployment-parity:\n") : SYNC.index("  terminal-source-authorization:\n")
        ]
        self.assertTrue(
            any("must appear after awaited parity" in error for error in errors_for(sync=reordered))
        )

        final_read = (
            "          python3 -I -B scripts/hf_exact_main_ownership.py \\\n"
            '            --repository "$GITHUB_REPOSITORY" '
            '--expected-sha "$GITHUB_SHA" \\\n'
            '            --receipt "$RUNNER_TEMP/'
            'terminal-source-authorization-final.json" \\\n'
            '            --github-output "$RUNNER_TEMP/'
            'terminal-source-authorization-final.out"\n'
        )
        self.assertIn(final_read, SYNC)
        cached_only = SYNC.replace(final_read, "", 1)
        self.assertTrue(
            any(
                "must perform two live readbacks" in error
                for error in errors_for(sync=cached_only)
            )
        )

    def test_lifecycle_marker_is_mandatory_and_unique(self) -> None:
        missing = WORKFLOW.replace(
            "# lifecycle: post-deployment-repository-parity/v1\n", "", 1
        )
        duplicate = WORKFLOW.replace(
            "# lifecycle: post-deployment-repository-parity/v1",
            "# lifecycle: post-deployment-repository-parity/v1\n"
            "# lifecycle: post-deployment-repository-parity/v1",
            1,
        )
        self.assertTrue(
            any("marker must appear exactly once" in error for error in errors_for(missing))
        )
        self.assertTrue(
            any("marker must appear exactly once" in error for error in errors_for(duplicate))
        )

    def test_read_only_provider_credential_is_admitted_but_write_tokens_are_not(self) -> None:
        expected = "HF_TOKEN: ${{ secrets.HF_INVENTORY_READ_TOKEN || secrets.HF_READ_TOKEN }}"
        executable = validator.active_source(WORKFLOW)
        self.assertIn(expected, executable)
        self.assertNotIn("HF_ORG_TOKEN", executable)
        self.assertNotIn("HF_WRITE_TOKEN", executable)
        self.assertIn(
            "HF_INVENTORY_READ_TOKEN: ${{ secrets.HF_INVENTORY_READ_TOKEN }}",
            SYNC,
        )
        terminal = validator.job_block(SYNC, "terminal-source-authorization")
        self.assertNotIn("HF_TOKEN", validator.active_source(terminal))
        self.assertEqual(errors_for(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
