# SPDX-License-Identifier: Apache-2.0
"""Offline artifact/scope validation; no GitHub or Hugging Face mutations."""
from datetime import datetime, timezone
import ast
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('inventory_refresh',ROOT/'scripts/prepare_hf_inventory_refresh.py')
M=importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(M)
SHA='a'*40
NOW=datetime(2026,9,13,13,tzinfo=timezone.utc)


def fixture():
    value={'schemaVersion':2,'org':'SZLHOLDINGS','generatedBy':'scripts/audit_huggingface_ecosystem.py',
           'observedAt':'2026-09-13T12:00:00Z','inventoryScope':{'visibility':'public-only','authenticated':False,'privateAssetsIncluded':False},
           'inventory':{},'counts':{}}
    for kind in ('model','dataset','space','kernel'):
        value['inventory'][kind+'s']=[{'id':'SZLHOLDINGS/item','repoType':kind,'private':False,'sha':'b'*40}]
        value['counts'][kind+'s']=1
    return value


def raw(value): return (json.dumps(value,indent=2)+'\n').encode()


def artifact(name='huggingface-ecosystem-manifest.candidate.json'):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w') as z: z.writestr(name,raw(fixture()))
    data=stream.getvalue()
    meta={'expired':False,'name':'huggingface-ecosystem-manifest-candidate-123','digest':'sha256:'+M.digest(data),
          'workflow_run':{'id':123,'head_sha':SHA,'head_branch':'main'},'size_in_bytes':len(data)}
    return meta,data


class CandidateTests(unittest.TestCase):
    def test_valid_all_four_namespaces(self): self.assertEqual(M.validate_candidate(raw(fixture()),now=NOW)['counts']['models'],1)
    def test_missing_scope(self):
        v=fixture(); del v['inventory']['spaces']
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_private_inventory(self):
        v=fixture(); v['inventoryScope']['privateAssetsIncluded']=True
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_scope_boolean_not_numeric(self):
        v=fixture(); v['inventoryScope']['authenticated']=0
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_duplicate_id(self):
        v=fixture(); v['inventory']['models']*=2; v['counts']['models']=2
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_foreign_id(self):
        v=fixture(); v['inventory']['models'][0]['id']='other/item'
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_wrong_type(self):
        v=fixture(); v['inventory']['models'][0]['repoType']='kernel'
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_private_row(self):
        v=fixture(); v['inventory']['models'][0]['private']=True
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_missing_revision(self):
        v=fixture(); v['inventory']['models'][0]['sha']='main'
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_count_mismatch(self):
        v=fixture(); v['counts']['models']=5
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_boolean_count(self):
        v=fixture(); v['counts']['models']=True
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_future_time(self):
        v=fixture(); v['observedAt']='2026-09-14T12:00:00Z'
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_old_candidate(self):
        v=fixture(); v['observedAt']='2026-09-10T12:00:00Z'
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_naive_time(self):
        v=fixture(); v['observedAt']='2026-09-13T12:00:00'
        with self.assertRaises(M.PreparationError): M.validate_candidate(raw(v),now=NOW)
    def test_rendering_not_silently_changed(self):
        with self.assertRaises(M.PreparationError): M.validate_candidate(json.dumps(fixture()).encode(),now=NOW)
    def test_strict_json(self):
        for value in (b'{"x":1,"x":2}',b'{"x":NaN}',b'{"x":1e999}',b'\xff',b''):
            with self.subTest(value=value),self.assertRaises(M.PreparationError): M.strict(value)


class ArtifactTests(unittest.TestCase):
    def test_exact_archive(self):
        m,b=artifact(); self.assertEqual(M.validate_artifact(m,b,source=SHA,run_id=123,expected_digest=M.digest(b)),raw(fixture()))
    def test_wrong_digest(self):
        m,b=artifact()
        with self.assertRaises(M.PreparationError): M.validate_artifact(m,b,source=SHA,run_id=123,expected_digest='b'*64)
    def test_expired(self):
        m,b=artifact(); m['expired']=True
        with self.assertRaises(M.PreparationError): M.validate_artifact(m,b,source=SHA,run_id=123,expected_digest=M.digest(b))
    def test_wrong_source(self):
        m,b=artifact(); m['workflow_run']['head_sha']='b'*40
        with self.assertRaises(M.PreparationError): M.validate_artifact(m,b,source=SHA,run_id=123,expected_digest=M.digest(b))
    def test_pr_artifact(self):
        m,b=artifact(); m['workflow_run']['head_branch']='feature'
        with self.assertRaises(M.PreparationError): M.validate_artifact(m,b,source=SHA,run_id=123,expected_digest=M.digest(b))
    def test_wrong_run(self):
        m,b=artifact()
        with self.assertRaises(M.PreparationError): M.validate_artifact(m,b,source=SHA,run_id=124,expected_digest=M.digest(b))
    def test_wrong_size(self):
        m,b=artifact(); m['size_in_bytes']+=1
        with self.assertRaises(M.PreparationError): M.validate_artifact(m,b,source=SHA,run_id=123,expected_digest=M.digest(b))
    def test_zip_traversal_member(self):
        m,b=artifact('../../source.py')
        with self.assertRaises(M.PreparationError): M.validate_artifact(m,b,source=SHA,run_id=123,expected_digest=M.digest(b))
    def test_fixed_rolling_branch_not_main(self):
        self.assertEqual(M.ROLLING,'szl/hf-inventory-refresh')
        self.assertNotIn(M.ROLLING,('main','refs/heads/main'))
        self.assertFalse(hasattr(M,'branch_name'))
    def test_controller_message_satisfies_its_own_commit_template(self):
        message=M.refresh_message(123,SHA,'b'*64)
        self.assertEqual(M.REFRESH_MESSAGE.match(message).group(1),SHA)
        for value in (M.refresh_message(0,SHA,'b'*64),M.refresh_message(123,'main','b'*64),
                      'Merge main into public inventory reconciliation',' '+message):
            with self.subTest(value=value[:40]): self.assertIsNone(M.REFRESH_MESSAGE.match(value))
    def test_paths_exclude_policy_and_runtime_code(self):
        self.assertEqual(len(M.ALLOWED),6)
        self.assertNotIn('.github/workflows/hf-sync.yml',M.ALLOWED)
        self.assertNotIn('docs/series-a/hf-space-keep-list.yaml',M.ALLOWED)


class PublicRowLossTests(unittest.TestCase):
    """An anonymous observation cannot prove a tracked row was deleted."""

    def setUp(self):
        self.manifest=json.loads((ROOT/M.CANONICAL).read_bytes())

    def test_current_tracked_manifest_loses_nothing(self):
        M.require_no_public_row_loss(self.manifest,copy.deepcopy(self.manifest))

    def test_any_namespace_losing_a_tracked_row_stops_before_any_write(self):
        for plural,count in (('models',len(self.manifest['inventory']['models'])),
                             ('datasets',1),('spaces',1),
                             ('kernels',len(self.manifest['inventory']['kernels']))):
            with self.subTest(plural=plural):
                candidate=copy.deepcopy(self.manifest)
                keep=len(candidate['inventory'][plural])-count
                candidate['inventory'][plural]=candidate['inventory'][plural][:keep]
                with self.assertRaisesRegex(M.PreparationError,
                                            f'{count} tracked {plural} left the anonymous public observation'):
                    M.require_no_public_row_loss(self.manifest,candidate)

    def test_the_refusal_discloses_counts_not_private_repository_names(self):
        candidate=copy.deepcopy(self.manifest)
        candidate['inventory']['datasets']=candidate['inventory']['datasets'][:1]
        with self.assertRaises(M.PreparationError) as raised:
            M.require_no_public_row_loss(self.manifest,candidate)
        self.assertNotIn('SZLHOLDINGS/',str(raised.exception))
        self.assertIn('explicit inventory review required',str(raised.exception))

    def test_a_purely_additive_observation_is_not_stopped_here(self):
        candidate=copy.deepcopy(self.manifest)
        for plural in candidate['inventory']:
            row={**candidate['inventory'][plural][0],'id':'SZLHOLDINGS/newly-public-row'}
            candidate['inventory'][plural]=candidate['inventory'][plural]+[row]
        M.require_no_public_row_loss(self.manifest,candidate)

    def test_reviewed_public_to_private_space_is_allowed(self):
        candidate=copy.deepcopy(self.manifest)
        removed=candidate['inventory']['spaces'].pop()
        M.require_no_public_row_loss(
            self.manifest,
            candidate,
            reviewed_public_to_private={removed['id']},
        )

    def test_review_only_exempts_spaces(self):
        candidate=copy.deepcopy(self.manifest)
        candidate['inventory']['models']=candidate['inventory']['models'][:-1]
        with self.assertRaisesRegex(
            M.PreparationError,
            '1 tracked models left the anonymous public observation',
        ):
            M.require_no_public_row_loss(
                self.manifest,
                candidate,
                reviewed_public_to_private={'SZLHOLDINGS/item'},
            )


class PublicEstatePreflightTests(unittest.TestCase):
    def setUp(self):
        from scripts import render_public_estate_alignment as alignment
        self.alignment=alignment
        self.manifest=json.loads((ROOT/M.CANONICAL).read_bytes())
        self.report={}
        self.imports=patch.dict(sys.modules,{'render_public_estate_alignment':alignment})
        self.imports.start()
        self.addCleanup(self.imports.stop)

    def test_current_source_contract_validates_without_writes(self):
        before=(ROOT/M.CANONICAL).read_bytes()
        M.validate_public_estate_candidate(self.manifest,self.report)
        self.assertEqual(self.report['publicSpaceClassification'],
                         {'state':'VALIDATED','unclassified':[],'unobserved':[]})
        self.assertEqual((ROOT/M.CANONICAL).read_bytes(),before)

    def test_new_space_reports_source_review_without_auto_classification(self):
        self.manifest['inventory']['spaces'].append({'id':'SZLHOLDINGS/undeclared','repoType':'space'})
        self.manifest['counts']['spaces']+=1
        with self.assertRaisesRegex(M.PreparationError,'requires source review'):
            M.validate_public_estate_candidate(self.manifest,self.report)
        self.assertEqual(self.report['publicSpaceClassification'],
                         {'state':'SOURCE_REVIEW_REQUIRED','unclassified':['SZLHOLDINGS/undeclared'],'unobserved':[]})

    def test_disappeared_public_space_is_not_silently_removed_from_contract(self):
        removed=self.manifest['inventory']['spaces'].pop()
        self.manifest['counts']['spaces']-=1
        with self.assertRaises(M.PreparationError):
            M.validate_public_estate_candidate(self.manifest,self.report)
        self.assertEqual(self.report['publicSpaceClassification']['unobserved'],[removed['id']])
        self.assertEqual(self.report['publicSpaceClassification']['state'],'SOURCE_REVIEW_REQUIRED')

    def test_policy_mismatch_never_becomes_validated_or_discloses_raw_exception(self):
        with patch.object(self.alignment,'validate',side_effect=self.alignment.ContractError('private diagnostic value')):
            with self.assertRaises(M.PreparationError) as raised:
                M.validate_public_estate_candidate(self.manifest,self.report)
        self.assertNotIn('private diagnostic value',str(raised.exception))
        self.assertEqual(self.report['publicSpaceClassification']['state'],'SOURCE_REVIEW_REQUIRED')

    def test_malformed_topology_is_a_sanitized_source_review_failure(self):
        for contract in ({},{'fabric':None},{'fabric':[]},None):
            with self.subTest(contract=contract), patch.object(self.alignment,'load_json',return_value=contract):
                report={}
                with self.assertRaisesRegex(M.PreparationError,'policy contract requires source review'):
                    M.validate_public_estate_candidate(self.manifest,report)
                self.assertEqual(report['publicSpaceClassification'],{'state':'SOURCE_REVIEW_REQUIRED'})
        with patch.object(self.alignment,'load_json',side_effect=UnicodeError('private diagnostic value')):
            with self.assertRaises(M.PreparationError) as raised:
                M.validate_public_estate_candidate(self.manifest,{})
        self.assertNotIn('private diagnostic value',str(raised.exception))

    def test_subprocess_stdout_and_stderr_remain_out_of_failure_receipt(self):
        result=subprocess.CompletedProcess([],1,stdout=b'private stdout',stderr=b'private stderr')
        with patch.object(M.subprocess,'run',return_value=result):
            with self.assertRaises(M.PreparationError) as raised:
                M.command([sys.executable,'-B','scripts/render_public_estate_alignment.py'])
        self.assertNotIn('private',str(raised.exception))
        self.assertIn('failed with exit 1',str(raised.exception))


class ModelSupportPreflightTests(unittest.TestCase):
    def setUp(self):
        import a11oy_model_support as support
        self.support=support
        self.manifest=json.loads((ROOT/M.CANONICAL).read_bytes())
        self.report={}

    def test_current_reviewed_source_validates_without_changes(self):
        before=(ROOT/'docs/model-inference-support.json').read_bytes()
        M.validate_model_support_candidate(self.manifest,self.report)
        self.assertEqual(self.report['modelInferenceSupport'],{'state':'VALIDATED'})
        self.assertEqual((ROOT/'docs/model-inference-support.json').read_bytes(),before)

    def test_model_additions_removals_and_replacements_require_source_review(self):
        for change in ('addition','removal','replacement'):
            with self.subTest(change=change):
                candidate=copy.deepcopy(self.manifest)
                rows=candidate['inventory']['models']
                if change=='removal': rows.pop()
                elif change=='replacement': rows[0]['id']='SZLHOLDINGS/unreviewed-model'
                else: rows.append({**rows[0],'id':'SZLHOLDINGS/unreviewed-model'})
                candidate['counts']['models']=len(rows)
                with self.assertRaisesRegex(M.PreparationError,'requires source review'):
                    M.validate_model_support_candidate(candidate,self.report)
                self.assertEqual(self.report['preparationStep'],'INFERENCE_SUPPORT_PREFLIGHT')
                self.assertEqual(self.report['modelInferenceSupport'],{'state':'SOURCE_REVIEW_REQUIRED'})

    def test_invalid_source_has_fixed_diagnostics_without_raw_exception(self):
        with patch.object(self.support,'validate_document',side_effect=self.support.SupportDataError('private diagnostic value')):
            with self.assertRaises(M.PreparationError) as raised:
                M.validate_model_support_candidate(self.manifest,self.report)
        self.assertEqual(str(raised.exception),'model inference support source or inventory coverage requires source review')
        self.assertEqual(self.report,{'preparationStep':'INFERENCE_SUPPORT_PREFLIGHT',
                                     'modelInferenceSupport':{'state':'SOURCE_REVIEW_REQUIRED'}})


class GovernedRevisionPreflightTests(unittest.TestCase):
    def setUp(self):
        from scripts import hf_revision_classes as classes
        self.classes=classes
        self.manifest=json.loads((ROOT/M.CANONICAL).read_bytes())
        self.report={}
        self.imports=patch.dict(sys.modules,{'hf_revision_classes':classes})
        self.imports.start()
        self.addCleanup(self.imports.stop)

    def row(self,manifest,plural,item_id):
        return next(row for row in manifest['inventory'][plural] if row['id']==item_id)

    def tracked(self,*,governed,gated=False):
        """Pick a tracked row by class so later inventory refreshes keep this test meaningful."""
        classes=self.classes.load_revision_classes()
        for plural,repo_type in self.classes.PLURALS.items():
            for row in self.manifest['inventory'][plural]:
                if (classes.governed(repo_type,row['id'])==governed and bool(row.get('gated'))==gated):
                    return plural,row['id']
        self.skipTest('tracked manifest has no row of this class')

    def test_current_tracked_manifest_validates_without_governed_changes(self):
        M.validate_governed_revision_candidate(self.manifest,copy.deepcopy(self.manifest),self.report)
        self.assertEqual(self.report['preparationStep'],'GOVERNED_REVISION_PREFLIGHT')
        self.assertEqual(self.report['governedRevisions']['state'],'VALIDATED')
        self.assertEqual(self.report['governedRevisions']['changed'],[])
        self.assertNotIn('state',self.report)

    def test_governed_or_gated_revision_change_requires_source_review(self):
        governed=self.tracked(governed=True); gated=self.tracked(governed=True,gated=True)
        for (plural,item_id),field,value in (
            (governed,'sha','f'*40),
            (governed,'lastModified','2026-11-03T18:00:00.000Z'),
            (gated,'sha','f'*40),
        ):
            with self.subTest(item_id=item_id,field=field):
                candidate=copy.deepcopy(self.manifest); report={}
                self.row(candidate,plural,item_id)[field]=value
                with self.assertRaisesRegex(M.PreparationError,'governed Hugging Face revision changed'):
                    M.validate_governed_revision_candidate(self.manifest,candidate,report)
                self.assertEqual(report['state'],'SOURCE_REVIEW_REQUIRED')
                self.assertEqual(report['governedRevisions']['state'],'SOURCE_REVIEW_REQUIRED')
                [change]=report['governedRevisions']['changed']
                self.assertEqual((change['repoType'],change['id'],change['class'],change['change'],change['fields']),
                                 (self.classes.PLURALS[plural],item_id,'GOVERNED_EXACT','REVISION_CHANGED',[field]))

    def test_governed_repository_appearing_or_vanishing_requires_source_review(self):
        plural,item_id=self.tracked(governed=True)
        added=copy.deepcopy(self.manifest)
        # A bound target absent from the tracked inventory (forge-family profile).
        self.assertNotIn('SZLHOLDINGS/SZL-Sentinel-1.5B',{r['id'] for r in added['inventory']['models']})
        added['inventory']['models'].append({**added['inventory']['models'][0],'id':'SZLHOLDINGS/SZL-Sentinel-1.5B','gated':False})
        removed=copy.deepcopy(self.manifest)
        removed['inventory'][plural]=[r for r in removed['inventory'][plural] if r['id']!=item_id]
        for candidate,change in ((added,'ADDED'),(removed,'REMOVED')):
            with self.subTest(change=change):
                report={}
                with self.assertRaises(M.PreparationError):
                    M.validate_governed_revision_candidate(self.manifest,candidate,report)
                self.assertEqual([c['change'] for c in report['governedRevisions']['changed']],[change])

    def test_source_tracked_revision_advance_is_not_stopped_here(self):
        candidate=copy.deepcopy(self.manifest)
        plural,item_id=self.tracked(governed=False)
        self.row(candidate,plural,item_id)['sha']='f'*40
        self.row(candidate,plural,item_id)['lastModified']='2026-11-03T18:00:00.000Z'
        M.validate_governed_revision_candidate(self.manifest,candidate,self.report)
        self.assertEqual(self.report['governedRevisions']['state'],'VALIDATED')

    def test_unclassified_gated_candidate_row_requires_source_review(self):
        candidate=copy.deepcopy(self.manifest)
        plural,item_id=self.tracked(governed=False)
        self.row(candidate,plural,item_id)['gated']=True
        with self.assertRaisesRegex(M.PreparationError,'revision classes are invalid or incomplete'):
            M.validate_governed_revision_candidate(self.manifest,candidate,self.report)
        self.assertEqual(self.report['state'],'SOURCE_REVIEW_REQUIRED')

    def test_missing_class_module_or_policy_in_checkout_fails_closed(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder, patch.object(M,'ROOT',Path(folder)):
            for modules in ({'hf_revision_classes':self.classes},{'hf_revision_classes':None}):
                report={}
                with self.subTest(module_present=modules['hf_revision_classes'] is not None), patch.dict(sys.modules,modules):
                    with self.assertRaisesRegex(M.PreparationError,'revision classes are invalid or incomplete'):
                        M.validate_governed_revision_candidate(self.manifest,copy.deepcopy(self.manifest),report)
                    self.assertEqual(report['state'],'SOURCE_REVIEW_REQUIRED')

    def test_unreadable_or_invalid_classes_fail_closed_with_fixed_diagnostics(self):
        for error in (self.classes.RevisionClassError('private diagnostic value'),OSError('private')):
            with self.subTest(error=type(error).__name__):
                report={}
                with patch.object(self.classes,'load_revision_classes',side_effect=error):
                    with self.assertRaises(M.PreparationError) as raised:
                        M.validate_governed_revision_candidate(self.manifest,copy.deepcopy(self.manifest),report)
                self.assertNotIn('private',str(raised.exception))
                self.assertEqual(report['state'],'SOURCE_REVIEW_REQUIRED')
                self.assertEqual(report['governedRevisions'],{'state':'SOURCE_REVIEW_REQUIRED'})


class MaintenanceProjectionClosureTests(unittest.TestCase):
    def test_native_refresh_retains_and_commits_the_complete_existing_projection_set(self):
        workflow=(ROOT/'.github/workflows/public-inventory-refresh.yml').read_text()
        outputs=re.search(r'(?m)^          outputs = (\[\n(?:.*\n)*?          \])',workflow)
        self.assertIsNotNone(outputs)
        self.assertEqual(set(ast.literal_eval(outputs.group(1))),M.ALLOWED)
        add_line=next(line.strip() for line in workflow.splitlines() if line.strip().startswith('git add -- '))
        self.assertEqual(set(shlex.split(add_line)[3:]),M.ALLOWED)
        self.assertIn('python scripts/build_model_pretraining_projection.py --write',workflow)
        self.assertIn('python scripts/build_model_pretraining_projection.py --check',workflow)
        self.assertIn('sha256sum --check /tmp/public-inventory-refresh/policy.sha256',workflow)

    def test_candidate_support_coverage_is_checked_before_generated_output_commit(self):
        workflow=(ROOT/'.github/workflows/public-inventory-refresh.yml').read_text()
        check='python -B scripts/collect_model_inference_support.py --check'
        self.assertEqual(workflow.count(check),1)
        self.assertLess(workflow.index('python scripts/audit_huggingface_ecosystem.py'),workflow.index(check))
        self.assertLess(workflow.index(check),workflow.index('git add -- '))
        self.assertNotIn('collect_model_inference_support.py --refresh',workflow)


if __name__=='__main__': unittest.main()
