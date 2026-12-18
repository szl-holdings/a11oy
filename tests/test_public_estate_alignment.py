from __future__ import annotations

import copy
import hashlib
import importlib.util
from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.hf_keep_policy import load_keep_ids

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "render_public_estate_alignment.py"
SPEC = importlib.util.spec_from_file_location("public_estate_alignment", SCRIPT)
assert SPEC and SPEC.loader
alignment = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(alignment)


class BrandingText(HTMLParser):
    """Read heading/link text, never identifiers, attributes, scripts or CSS."""
    def __init__(self) -> None:
        super().__init__()
        self.stack = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in {"h1", "h2", "h3", "h4", "a", "script", "style"}:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.stack:
            del self.stack[self.stack.index(tag):]

    def handle_data(self, data):
        if self.stack and not any(tag in self.stack for tag in ("script", "style")):
            self.text.append(data.strip())


class PublicEstateAlignmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.contract = alignment.load_json(alignment.CONTRACT)
        self.manifest = alignment.load_json(alignment.HF_MANIFEST)
        self.evidence = alignment.validate(self.contract, self.manifest)

    def test_contract_has_one_fabric_five_bodies_and_six_engines(self) -> None:
        self.assertEqual(self.contract["fabric"]["id"], "a11oy")
        self.assertEqual(len(self.contract["publicDomainBodies"]), 5)
        self.assertEqual(len(self.contract["internalEngines"]), 6)
        self.assertEqual(
            [row["id"] for row in self.contract["publicDomainBodies"]],
            ["killinchu", "lyte", "terra", "counsel", "finance"],
        )

    def test_declared_hub_classifications_cover_public_inventory(self) -> None:
        topology = alignment.topology_spaces(self.contract)
        inventory_only = alignment.inventory_only_spaces(self.contract)
        observed = alignment.measured_spaces(self.manifest)
        self.assertEqual(len(topology), 17)
        self.assertIn("SZLHOLDINGS/szl-science-gate-studio", topology)
        self.assertEqual(
            self.contract["supportingSystems"][0]["huggingFaceRepositories"],
            [],
        )
        self.assertNotIn("SZLHOLDINGS/sentra", topology)
        self.assertNotIn("SZLHOLDINGS/szl-constellation", topology)
        self.assertEqual(
            inventory_only,
            [
                "SZLHOLDINGS/a11oy-factory",
                "SZLHOLDINGS/abstention-receipt-wall",
                "SZLHOLDINGS/agents-studio",
                "SZLHOLDINGS/amaru",
                "SZLHOLDINGS/ayllu",
                "SZLHOLDINGS/commander-bridge",
                "SZLHOLDINGS/counsel-assurance",
                "SZLHOLDINGS/estate-gardener",
                "SZLHOLDINGS/estate-holo",
                "SZLHOLDINGS/estate-ops-dashboard",
                "SZLHOLDINGS/estate-release-heatmap",
                "SZLHOLDINGS/eternal-auditor",
                "SZLHOLDINGS/foundation-confirmation-v2",
                "SZLHOLDINGS/frontier-console",
                "SZLHOLDINGS/frontier-showcase",
                "SZLHOLDINGS/gdw-frontier",
                "SZLHOLDINGS/governed-agent-bench",
                "SZLHOLDINGS/governed-receipt-verifier",
                "SZLHOLDINGS/holographic-unify",
                "SZLHOLDINGS/khipu-playground",
                "SZLHOLDINGS/khipu-proof-loom",
                "SZLHOLDINGS/khipu-yachay",
                "SZLHOLDINGS/leanproof-heatmap",
                "SZLHOLDINGS/living-anatomy",
                "SZLHOLDINGS/llm-router-live",
                "SZLHOLDINGS/measured-honesty-census",
                "SZLHOLDINGS/newton-trust-upgrade",
                "SZLHOLDINGS/nexus",
                "SZLHOLDINGS/oac-system-health-lab",
                "SZLHOLDINGS/prove-it",
                "SZLHOLDINGS/puriq-markets",
                "SZLHOLDINGS/README",
                "SZLHOLDINGS/rosie",
                "SZLHOLDINGS/sentra",
                "SZLHOLDINGS/szl-atelier",
                "SZLHOLDINGS/szl-bench-suite",
                "SZLHOLDINGS/szl-brand-campaign",
                "SZLHOLDINGS/szl-chief-engineer",
                "SZLHOLDINGS/szl-command-center",
                "SZLHOLDINGS/szl-constellation",
                "SZLHOLDINGS/szl-cosmos",
                "SZLHOLDINGS/szl-cosmos-holo",
                "SZLHOLDINGS/szl-cram-demo",
                "SZLHOLDINGS/szl-cyber-shield",
                "SZLHOLDINGS/szl-dream-architect",
                "SZLHOLDINGS/szl-energy-hologram",
                "SZLHOLDINGS/szl-energy-ledger",
                "SZLHOLDINGS/szl-forge-lab",
                "SZLHOLDINGS/szl-frontier-deck",
                "SZLHOLDINGS/szl-infra-warden",
                "SZLHOLDINGS/szl-khipu",
                "SZLHOLDINGS/szl-marketing",
                "SZLHOLDINGS/szl-marketing-1-1",
                "SZLHOLDINGS/szl-muhu-frontier",
                "SZLHOLDINGS/szl-provenance-pitch",
                "SZLHOLDINGS/szl-receipt-constellation",
                "SZLHOLDINGS/szl-receipts-chain",
                "SZLHOLDINGS/szl-research-council",
                "SZLHOLDINGS/szl-router-control",
                "SZLHOLDINGS/szl-second-brain",
                "SZLHOLDINGS/szl-seismic-review",
                "SZLHOLDINGS/szl-typesafe-triage",
                "SZLHOLDINGS/szlholdings-si",
                "SZLHOLDINGS/terra-assurance",
                "SZLHOLDINGS/the-grid",
                "SZLHOLDINGS/trace-receipts",
                "SZLHOLDINGS/training-ledger-explorer",
                "SZLHOLDINGS/truth-router",
                "SZLHOLDINGS/yarqa",
            ],
        )
        self.assertTrue(set(observed).issubset(set(topology + inventory_only)))
        self.assertEqual(
            self.evidence["huggingFaceUnobservedDeclared"],
            sorted(set(topology + inventory_only) - set(observed), key=str.casefold),
        )

    def test_new_public_inventory_is_not_a_keeper_or_runtime_promotion(self) -> None:
        # anatomy is a governed org keeper (owner decision 2026-11-07); the rest remain inventory-only
        for name in ('llm-router-live', 'szl-bench-suite', 'szl-constellation', 'szl-forge-lab', 'szl-marketing'):
            repo_id = 'SZLHOLDINGS/' + name
            with self.subTest(repo_id=repo_id):
                row = next(r for r in self.contract['inventoryOnlyHuggingFaceRepositories'] if r['id'] == repo_id)
                self.assertEqual(row, {
                    'id': repo_id, 'classification': 'INVENTORY_ONLY',
                    'governedKeep': False, 'disposition': 'FOLD',
                    'policySource': 'docs/series-a/hf-space-keep-list.yaml',
                })
                self.assertNotIn(repo_id, alignment.topology_spaces(self.contract))
                self.assertNotIn(repo_id, alignment.governed_keep_spaces())
                self.assertEqual(
                    repo_id in self.evidence['huggingFaceUnobservedDeclared'],
                    repo_id not in alignment.measured_spaces(self.manifest),
                )
                promoted = copy.deepcopy(self.contract)
                next(r for r in promoted['inventoryOnlyHuggingFaceRepositories'] if r['id'] == repo_id)['governedKeep'] = True
                with self.assertRaisesRegex(alignment.ContractError, 'cannot be a governed keeper'):
                    alignment.validate(promoted, self.manifest)

    def test_killinchu_is_public_body_and_governed_keeper(self) -> None:
        killinchu = next(
            row for row in self.contract["publicDomainBodies"]
            if row["id"] == "killinchu"
        )
        self.assertEqual(killinchu["githubRepository"], "szl-holdings/killinchu")
        self.assertEqual(killinchu["huggingFaceRepositories"], ["SZLHOLDINGS/killinchu"])
        self.assertEqual(killinchu["truth"], "SOURCE_OWNED_RUNTIME")
        self.assertIn("SZLHOLDINGS/killinchu", alignment.governed_keep_spaces())

    def test_atlas_is_read_only_supporting_api_and_governed_keeper(self) -> None:
        atlas = next(
            row for row in self.contract["supportingSystems"]
            if row["id"] == "curation-atlas"
        )
        self.assertEqual(atlas["githubRepository"], "szl-holdings/curation-atlas")
        self.assertEqual(
            atlas["huggingFaceRepositories"], ["SZLHOLDINGS/curation-atlas"]
        )
        self.assertEqual(
            atlas["classification"], "READ_ONLY_PUBLIC_REPOSITORY_AUDIT_API"
        )
        self.assertIn(
            "SZLHOLDINGS/curation-atlas", alignment.topology_spaces(self.contract)
        )
        self.assertIn(
            "SZLHOLDINGS/curation-atlas", alignment.governed_keep_spaces()
        )
        self.assertNotIn(
            "SZLHOLDINGS/curation-atlas", alignment.inventory_only_spaces(self.contract)
        )
        self.assertFalse(self.contract["authority"]["productionAuthorization"])

    def test_immune_spaces_are_absent_from_public_inventory_and_not_keepers(self) -> None:
        for space in ("SZLHOLDINGS/immune", "SZLHOLDINGS/immune-lattice"):
            with self.subTest(space=space):
                self.assertNotIn(space, alignment.inventory_only_spaces(self.contract))
                self.assertNotIn(space, alignment.measured_spaces(self.manifest))
                self.assertNotIn(space, alignment.topology_spaces(self.contract))
                self.assertNotIn(space, alignment.governed_keep_spaces())
        self.assertIn(
            "MIGRATION_COMPLETE_SPACE_FOLDED_PRIVATE_20261115",
            alignment.KEEP_POLICY.read_text(encoding="utf-8"),
        )
        historical = {
            row["id"]: row["state"] for row in self.contract["historicalBindings"]
        }
        self.assertEqual(historical["immune"], "FOLDING_INTO_KILLINCHU")

    def test_ayllu_is_inventory_only_fold_not_a_governed_keeper(self) -> None:
        ayllu = [row for row in self.contract["inventoryOnlyHuggingFaceRepositories"] if row["id"] == "SZLHOLDINGS/ayllu"]
        self.assertEqual(
            ayllu,
            [
                {
                    "id": "SZLHOLDINGS/ayllu",
                    "classification": "INVENTORY_ONLY",
                    "governedKeep": False,
                    "disposition": "FOLD",
                    "policySource": "docs/series-a/hf-space-keep-list.yaml",
                }
            ],
        )
        governed = alignment.governed_keep_spaces()
        organization_keepers = [
            item for item in governed if item.startswith("SZLHOLDINGS/")
        ]
        self.assertEqual(len(organization_keepers), 10)
        self.assertNotIn("SZLHOLDINGS/ayllu", governed)
        self.assertEqual(governed, load_keep_ids(alignment.KEEP_POLICY))
        self.assertEqual(
            self.evidence["governedKeepPolicySource"],
            "docs/series-a/hf-space-keep-list.yaml",
        )
        self.assertEqual(
            self.evidence["keepPolicySha256"],
            hashlib.sha256(alignment.KEEP_POLICY.read_bytes()).hexdigest(),
        )

    def test_llm_router_live_is_observed_without_promoting_keep_or_topology(self) -> None:
        rows = self.contract["inventoryOnlyHuggingFaceRepositories"]
        probe = next(row for row in rows if row["id"] == "SZLHOLDINGS/llm-router-live")
        self.assertEqual(probe, {
            "id": "SZLHOLDINGS/llm-router-live", "classification": "INVENTORY_ONLY",
            "governedKeep": False, "disposition": "FOLD",
            "policySource": "docs/series-a/hf-space-keep-list.yaml",
        })
        self.assertNotIn(probe["id"], alignment.governed_keep_spaces())
        self.assertNotIn(probe["id"], alignment.topology_spaces(self.contract))
        removed = copy.deepcopy(self.contract)
        removed["inventoryOnlyHuggingFaceRepositories"] = [
            row for row in rows if row["id"] != probe["id"]
        ]
        if probe["id"] in alignment.measured_spaces(self.manifest):
            with self.assertRaisesRegex(
                alignment.ContractError, "undeclared=.*llm-router-live"
            ):
                alignment.validate(removed, self.manifest)
        else:
            alignment.validate(removed, self.manifest)
        promoted = copy.deepcopy(self.contract)
        promoted_probe = next(
            row for row in promoted["inventoryOnlyHuggingFaceRepositories"]
            if row["id"] == "SZLHOLDINGS/llm-router-live"
        )
        promoted_probe["governedKeep"] = True
        with self.assertRaisesRegex(alignment.ContractError, "cannot be a governed keeper"):
            alignment.validate(promoted, self.manifest)


    def test_inventory_only_classification_is_strict_and_disjoint(self) -> None:
        for field, value, message in (
            ("classification", "LABORATORY", "classification drifted"),
            ("governedKeep", True, "cannot be a governed keeper"),
            ("disposition", "KEEP", "must retain its FOLD disposition"),
            ("policySource", "elsewhere.yaml", "must cite the canonical keep policy"),
        ):
            with self.subTest(field=field):
                changed = copy.deepcopy(self.contract)
                changed["inventoryOnlyHuggingFaceRepositories"][0][field] = value
                with self.assertRaisesRegex(alignment.ContractError, message):
                    alignment.validate(changed, self.manifest)

        overlap = copy.deepcopy(self.contract)
        overlap["laboratorySurfaces"].append("SZLHOLDINGS/ayllu")
        with self.assertRaisesRegex(alignment.ContractError, "cannot be topology bindings"):
            alignment.validate(overlap, self.manifest)

    def test_reserved_org_card_is_observed_inventory_only_and_not_a_keeper(self) -> None:
        import re
        observed = alignment.measured_spaces(self.manifest)
        self.assertIn('SZLHOLDINGS/README', alignment.inventory_only_spaces(self.contract))
        self.assertEqual(
            'SZLHOLDINGS/README' in observed,
            'SZLHOLDINGS/README' not in self.evidence['huggingFaceUnobservedDeclared'],
        )
        self.assertEqual(self.evidence['huggingFaceOrgCard'], 'SZLHOLDINGS/README')
        self.assertNotIn('SZLHOLDINGS/README', alignment.governed_keep_spaces())
        self.assertNotIn('SZLHOLDINGS/README', alignment.topology_spaces(self.contract))
        live = alignment.render_huggingface(self.contract, self.evidence)
        fold_text, org_text = live.split(' Reserved organization card', 1)
        self.assertNotIn('`SZLHOLDINGS/README`', fold_text)
        self.assertIn('(not a governed keeper): `SZLHOLDINGS/README`.', org_text)
        self.assertEqual(
            re.findall(r'^org_card:([^\n]*)$', alignment.KEEP_POLICY.read_text(encoding='utf-8'), re.MULTILINE),
            [' SZLHOLDINGS/README'],
        )
        policy = alignment.KEEP_POLICY.read_text(encoding='utf-8')
        for value in (policy.replace('org_card: SZLHOLDINGS/README', ''),
                      policy.replace('org_card: SZLHOLDINGS/README', 'org_card: other/README'),
                      policy + '\norg_card: SZLHOLDINGS/README\n'):
            with self.subTest(value=value), patch.object(Path, 'read_text', return_value=value):
                with self.assertRaisesRegex(alignment.ContractError, 'canonical org-card policy'):
                    alignment.validate(self.contract, self.manifest)
        with patch.object(Path, 'read_text', side_effect=OSError('missing')):
            with self.assertRaisesRegex(alignment.ContractError, 'canonical org-card policy unavailable'):
                alignment.inventory_only_spaces(self.contract)
        readme_folded = copy.deepcopy(self.contract)
        next(r for r in readme_folded['inventoryOnlyHuggingFaceRepositories'] if r['id'] == 'SZLHOLDINGS/README')['disposition'] = 'FOLD'
        with self.assertRaises(alignment.ContractError):
            alignment.validate(readme_folded, self.manifest)
        promoted = copy.deepcopy(self.contract)
        next(r for r in promoted['inventoryOnlyHuggingFaceRepositories'] if r['id'] == 'SZLHOLDINGS/ayllu')['disposition'] = 'ORG_CARD'
        with self.assertRaises(alignment.ContractError):
            alignment.validate(promoted, self.manifest)

    def test_new_observed_spaces_remain_inventory_only_and_fail_closed_if_undeclared(self) -> None:
        # An anonymous public observation may omit private declared Spaces, but
        # a newly observed public Space must be declared before rendering.
        manifest = copy.deepcopy(self.manifest)
        manifest['inventory']['spaces'].append({'id': 'SZLHOLDINGS/undeclared'})
        manifest['counts']['spaces'] += 1
        with self.assertRaisesRegex(
            alignment.ContractError, 'undeclared=.*SZLHOLDINGS/undeclared'
        ):
            alignment.validate(self.contract, manifest)

    def test_quoted_keeper_ids_are_normalized_before_overlap_checks(self) -> None:
        policy = alignment.KEEP_POLICY.read_text(encoding="utf-8").replace(
            "  - id: SZLHOLDINGS/a11oy",
            '  - id: "SZLHOLDINGS/ayllu"',
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keep.yaml"
            path.write_text(policy, encoding="utf-8")
            keepers = alignment.governed_keep_spaces(path)

        self.assertIn("SZLHOLDINGS/ayllu", keepers)
        self.assertNotIn('"SZLHOLDINGS/ayllu"', keepers)
        self.assertTrue(
            set(alignment.inventory_only_spaces(self.contract)) & set(keepers)
        )

    def test_keeper_id_parser_rejects_non_repository_scalars(self) -> None:
        policy = alignment.KEEP_POLICY.read_text(encoding="utf-8").replace(
            "  - id: SZLHOLDINGS/a11oy",
            "  - id: [SZLHOLDINGS/a11oy]",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keep.yaml"
            path.write_text(policy, encoding="utf-8")
            with self.assertRaisesRegex(alignment.ContractError, "invalid keeper id"):
                alignment.governed_keep_spaces(path)

    def test_keeper_parser_rejects_unrecognized_sequence_syntax(self) -> None:
        original = alignment.KEEP_POLICY.read_text(encoding="utf-8")
        for replacement in (
            "  - {id: SZLHOLDINGS/ayllu}",
            "  - id : SZLHOLDINGS/ayllu",
        ):
            with self.subTest(replacement=replacement):
                policy = original.replace("  - id: SZLHOLDINGS/a11oy", replacement)
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "keep.yaml"
                    path.write_text(policy, encoding="utf-8")
                    with self.assertRaisesRegex(
                        alignment.ContractError,
                        "unrecognized keeper item",
                    ):
                        alignment.governed_keep_spaces(path)

    def test_keeper_parser_ignores_top_level_comments_without_truncation(self) -> None:
        expected = alignment.governed_keep_spaces()
        policy = alignment.KEEP_POLICY.read_text(encoding="utf-8").replace(
            "  - id: SZLHOLDINGS/terra",
            "# The comment must not terminate the governed keep section.\n"
            "  - id: SZLHOLDINGS/terra",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keep.yaml"
            path.write_text(policy, encoding="utf-8")
            keepers = alignment.governed_keep_spaces(path)

        self.assertEqual(keepers, expected)

    def test_keeper_parser_rejects_unexpected_top_level_syntax(self) -> None:
        policy = alignment.KEEP_POLICY.read_text(encoding="utf-8").replace(
            "  - id: SZLHOLDINGS/terra",
            "unexpected scalar\n  - id: SZLHOLDINGS/terra",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keep.yaml"
            path.write_text(policy, encoding="utf-8")
            with self.assertRaisesRegex(
                alignment.ContractError,
                "unexpected top-level syntax",
            ):
                alignment.governed_keep_spaces(path)

    def test_operator_and_validator_share_the_bounded_keep_parser(self) -> None:
        operator = (ROOT / "scripts" / "hf_consolidate_fleet.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("governed = load_keep_ids(path)", operator)
        self.assertNotIn("re.finditer", operator)
        governed = load_keep_ids(alignment.KEEP_POLICY)
        self.assertNotIn("SZLHOLDINGS/sentra", governed)
        self.assertNotIn("SZLHOLDINGS/ayllu", governed)

    def test_unknown_inventory_space_still_fails_closed(self) -> None:
        manifest = copy.deepcopy(self.manifest)
        manifest["inventory"]["spaces"].append(
            {"id": "SZLHOLDINGS/undeclared", "repoType": "space"}
        )
        manifest["counts"]["spaces"] += 1
        with self.assertRaisesRegex(
            alignment.ContractError,
            r"undeclared=\['SZLHOLDINGS/undeclared'\]",
        ):
            alignment.validate(self.contract, manifest)

    def test_truth_and_authority_cannot_be_promoted_by_rendering(self) -> None:
        formula = next(
            row
            for row in self.contract["internalEngines"]
            if row["id"] == "formula-kernel"
        )
        self.assertEqual(formula["lockedProvenCount"], 8)
        self.assertEqual(
            formula["lambdaStatus"], "CONJECTURE_1_OPEN_ADVISORY_ONLY"
        )
        self.assertEqual(self.contract["authority"]["publicEffectors"], [])
        self.assertFalse(self.contract["authority"]["productionAuthorization"])
        self.assertTrue(self.contract["authority"]["humanApprovalRequired"])

    def test_generated_fragments_are_current_and_single_source(self) -> None:
        generated = alignment.generated()
        self.assertEqual(set(generated), set(alignment.OUTPUTS.values()))
        for path, content in generated.items():
            self.assertTrue(path.exists(), path)
            self.assertEqual(path.read_text(encoding="utf-8"), content.rstrip() + "\n")
            self.assertEqual(content.count("BEGIN SZL PUBLIC ESTATE"), 1)
            self.assertEqual(content.count("END SZL PUBLIC ESTATE"), 1)
            self.assertIn(self.evidence["alignmentSha256"], content)
            self.assertIn("inventory is observational", content)
            self.assertIn("Inventory-only / FOLD", content)
            self.assertIn("`SZLHOLDINGS/ayllu`", content)
            self.assertNotIn("`SZLHOLDINGS/immune`", content)
            self.assertIn("`SZLHOLDINGS/szl-constellation`", content)
            # anatomy is a governed org keeper (owner decision 2026-11-07), so it must
            # NOT appear in the inventory-only list; it appears as a keeper instead.
            self.assertNotIn("`SZLHOLDINGS/anatomy`", content.split("Inventory-only")[1].split("Canonical keep")[0]) if "Inventory-only" in content else None
            self.assertIn("`SZLHOLDINGS/szl-bench-suite`", content)
            self.assertNotIn("`SZLHOLDINGS/immune-lattice`", content)
            self.assertIn("Reserved organization card (not a governed keeper): `SZLHOLDINGS/README`.", content)
            self.assertNotIn("`SZLHOLDINGS/README`", content.split("Inventory-only / FOLD")[1].split(" Reserved organization card")[0])
            self.assertIn("`SZLHOLDINGS/szl-forge-lab`", content)
            self.assertIn("`SZLHOLDINGS/llm-router-live`", content)
            self.assertIn("`SZLHOLDINGS/szl-marketing`", content)
            self.assertNotIn("SZLHOLDINGS/szl-constellation-staging", content)
            self.assertIn("`SZLHOLDINGS/ayllu`", content)

    def test_product_front_door_names_canonical_origins(self) -> None:
        landing = (ROOT / "a11oy_landing.html").read_text(encoding="utf-8")
        branding = BrandingText()
        branding.feed(landing)
        words = " ".join(branding.text).casefold().split()
        for value in self.contract["canonical"].values():
            if value.startswith("https://"):
                host = value.removeprefix("https://").split("/", 1)[0]
                self.assertIn(host, landing)
        for body in self.contract["publicDomainBodies"]:
            name = body["name"].split()[0]
            self.assertIn(name.casefold(), words, f"Missing heading/link body name: {name}")

    def test_identifiers_and_source_code_are_not_visible_branding(self) -> None:
        branding = BrandingText()
        branding.feed('<style>.lyte{}</style><script>const name="Lyte"</script>'
                      '<!-- Lyte --><a href="/lyte" id="body-lyte">Open</a>')
        self.assertEqual(branding.text, ["Open"])
        branding.feed('<h3>LYTE</h3>')
        self.assertIn("LYTE", branding.text)

    def test_receipt_binds_mapping_truth_and_authority(self) -> None:
        for section, field in (("publicDomainBodies", "githubRepository"),
                               ("publicDomainBodies", "truth"),
                               ("internalEngines", "authority")):
            changed = copy.deepcopy(self.contract)
            changed[section][0][field] += "_CHANGED"
            evidence = alignment.validate(changed, self.manifest)
            self.assertNotEqual(evidence["alignmentSha256"], self.evidence["alignmentSha256"])

    def test_contract_json_is_deterministic_and_strict(self) -> None:
        source = alignment.CONTRACT.read_text(encoding="utf-8")
        decoded = json.loads(source)
        self.assertEqual(decoded, self.contract)
        self.assertTrue(source.endswith("\n"))

    def test_public_only_scope_is_required(self) -> None:
        manifest = copy.deepcopy(self.manifest)
        manifest["inventoryScope"]["authenticated"] = True
        with self.assertRaisesRegex(
            alignment.ContractError, "anonymous public-only"
        ):
            alignment.validate(self.contract, manifest)

    def test_declared_but_unobserved_space_is_retained_in_evidence(self) -> None:
        manifest = copy.deepcopy(self.manifest)
        removed = manifest["inventory"]["spaces"].pop()
        manifest["counts"]["spaces"] -= 1
        evidence = alignment.validate(self.contract, manifest)
        self.assertIn(
            removed["id"], evidence["huggingFaceUnobservedDeclared"]
        )


if __name__ == "__main__":
    unittest.main()
