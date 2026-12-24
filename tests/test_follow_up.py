"""Public follow-up lifecycle with real retained bytes and synthetic identities."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from borrower_scoring.workflow import Workflow

ROOT=Path(__file__).resolve().parents[1]


class FollowUpTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.project=Path(self.tmp.name)
        self.run=self.project/'run';self.doc=self.project/'provided.txt';self.doc.write_text('Provided relevant facts')
        self.stamp='2026-11-01T10:00:00+03:00'
        self.review={'schema_version':1,'reviewer':'Analyst','reviewed_at':self.stamp,
            'scope':'Synthetic existing documents and independent checks','inventory_complete':True,
            'documents':[self.descriptor()], 'independent_actions':[
                {'action':'Read retained identification document','status':'done','reason':'All pages read'},
                {'action':'Public source','status':'unavailable','reason':'CAPTCHA; no negative result'}],
            'gaps':[self.gap('identity','identifier'),self.gap('return','calculation'),self.gap('bki','financial_bki')]}
    def tearDown(self):self.tmp.cleanup()
    def descriptor(self):return {'path':str(self.doc),'sha256':hashlib.sha256(self.doc.read_bytes()).hexdigest(),'summary':'Read facts; identity conflicts and project receipt not established'}
    def gap(self,id,kind):return {'id':id,'kind':kind,'problem':'Relevant fact not established',
        'location':id+' / document page 1','action':'Provide identified missing confirmation',
        'owner':'borrower','availability':'missing','basis':[self.descriptor()['sha256']]}
    def command(self,*args,input=None):
        if input is not None:
            path=self.project/'command.json';path.write_text(json.dumps(input));args=(*args,'--input',str(path))
        proc=subprocess.run([sys.executable,'-m','borrower_scoring','--run-dir',str(self.run),*args],
            env={**os.environ,'PYTHONPATH':str(ROOT/'src')},text=True,capture_output=True)
        self.assertNotIn('Traceback',proc.stderr)
        return proc.returncode,json.loads(proc.stdout)
    def initialize(self,mode='borrower'):
        if mode=='borrower':
            plan={'schema_version':1,'deal_id':'synthetic','project_dir':str(self.project),'participants':[
                {'id':'company','name':'Synthetic company','kind':'legal','roles':['borrower'],'inn':'0000000001'}]}
            code,data=self.command('plan',input=plan);self.assertEqual(code,0)
            self.assertEqual(self.command('confirm','--hash',data['plan_hash'])[0],0)
        else:self.review['context']={'deal_id':'synthetic','mode':mode,'project_dir':str(self.project)}
        self.assertEqual(self.command('review-materials',input=self.review)[0],0)
    def decision(self,ids=None):return {'id':'decision-1','at':self.stamp,'actor':'User',
        'gap_ids':ids or ['identity','return','bki'],'action':'omit_request',
        'scope':'Information PDF and stylistic rebuild without these requests',
        'limits':'No confirmation of identity, return source or financial minimum','reason':'Explicit synthetic user instruction'}
    def test_public_decision_survives_resume_and_stylistic_rebuild_without_confirming_facts(self):
        self.initialize();before=json.loads((self.run/'state.json').read_text())
        self.assertEqual(self.command('record-decision',input=self.decision())[0],0)
        self.assertEqual(self.command('resume')[0],0)
        code,summary=self.command('follow-up');self.assertEqual(code,0)
        self.assertEqual(summary['requests_to_employee'],[])
        self.assertTrue(all(i['request_suppressed'] for i in summary['items'] if not i['id'].startswith('task:')))
        state=json.loads((self.run/'state.json').read_text())
        self.assertIsNone(state['attestation']);self.assertFalse(Workflow(self.run).status()['ready'])
        self.assertEqual(len(state['tasks']),len(before['tasks']))
        # A wording-only review has the same actual basis and preserves the decision.
        self.review['gaps'][0]['problem']='Stylistically revised description of same issue'
        self.assertEqual(self.command('review-materials',input=self.review)[0],0)
        item=next(i for i in self.command('follow-up')[1]['items'] if i['id']=='identity')
        self.assertTrue(item['request_suppressed'])
    def test_changed_material_reopens_only_bound_gap_and_preserves_previous_snapshots(self):
        self.initialize();self.command('record-decision',input=self.decision(['identity']))
        first=deepcopy(Workflow(self.run).status()['follow_up']['review'])
        self.doc.write_text('New identity evidence with a different identifier')
        summary=self.command('follow-up')[1]
        self.assertFalse(summary['review_valid']);self.assertEqual(summary['requests_to_employee'],[])
        self.assertEqual(self.command('record-decision',input={**self.decision(),'id':'other'})[0],2)
        self.review['documents']=[self.descriptor()];self.review['gaps'][0]['basis']=[self.descriptor()['sha256']]
        for g in self.review['gaps'][1:]:g['basis']=[]
        self.assertEqual(self.command('review-materials',input=self.review)[0],0)
        current=self.command('follow-up')[1]
        self.assertFalse(next(i for i in current['items'] if i['id']=='identity')['request_suppressed'])
        self.assertEqual(Path(first['documents'][0]['snapshot']).read_text(),'Provided relevant facts')
        self.assertEqual(len(json.loads((self.run/'state.json').read_text())['request_reviews']),2)

    def test_corrected_check_result_reopens_the_request_with_unchanged_evidence(self):
        self.initialize()
        result = {'task_id': 'company:2', 'summary': 'Первый кандидат найден в выписке',
                  'observed_at': self.stamp, 'identity': 'candidate',
                  'query': {'inn': '0000000001'}, 'evidence_paths': [str(self.doc)]}
        self.assertEqual(self.command('import-results', input=[result])[0], 0)
        self.review['gaps'][0]['task_id'] = result['task_id']
        self.assertEqual(self.command('review-materials', input=self.review)[0], 0)
        self.assertEqual(self.command('record-decision', input=self.decision(['identity']))[0], 0)
        self.assertEqual(self.command('import-results', input=[result])[0], 0)
        before = self.command('follow-up')[1]
        self.assertNotIn('identity', {item['id'] for item in before['requests_to_employee']})

        corrected = {**result, 'summary': 'В выписке найден другой кандидат. Первая запись ошибочна.'}
        self.assertEqual(self.command('import-results', input=[corrected])[0], 0)
        after = self.command('follow-up')[1]
        request = next((item for item in after['requests_to_employee'] if item['id'] == 'identity'), None)
        self.assertIsNotNone(request, 'A materially changed check result must reopen the request')
        self.assertEqual(after['decisions'], before['decisions'])
    def test_provided_document_and_pending_independent_work_do_not_generate_repeated_request(self):
        self.initialize()
        self.review['gaps'][0]['availability']='provided'
        self.assertEqual(self.command('review-materials',input=self.review)[0],2)
        self.review['gaps'][0].update(owner='agent',action='Verify the already provided document')
        self.review['independent_actions'][0]['status']='pending'
        self.assertEqual(self.command('review-materials',input=self.review)[0],0)
        self.assertEqual(self.command('follow-up')[1]['requests_to_employee'],[])
        self.review['independent_actions'][0]['status']='done'
        self.command('review-materials',input=self.review)
        summary=self.command('follow-up')[1]
        self.assertEqual({g['id'] for g in summary['requests_to_employee']},{'return','bki'})
        self.assertIn('identity',{g['id'] for g in summary['independent_remainder']})
    def test_four_modes_use_same_review_context_and_cannot_run_or_attest_without_collection_plan(self):
        for mode in ('financial','property','full'):
            with self.subTest(mode=mode):
                self.run=self.project/mode;self.initialize(mode)
                self.command('record-decision',input=self.decision())
                self.assertEqual(self.command('resume')[0],2)
                self.assertEqual(self.command('attest','--actor','User','--explanation','Decision is not completion')[0],2)
                self.assertFalse(Workflow(self.run).status()['ready'])
                if mode != 'property':
                    self.assertIn('ОКБ', self.command('follow-up')[1]['limitation'])
    def test_replan_retains_decision_but_changed_identity_invalidates_its_basis(self):
        self.initialize();self.command('record-decision',input=self.decision())
        plan=Workflow(self.run).status()['plan'];plan.pop('confirmed',None)
        plan['participants'][0]['inn']='0000000002'
        self.command('plan',input=plan)
        summary=self.command('follow-up')[1]
        self.assertEqual(len(summary['decisions']),1)
        self.assertFalse(next(i for i in summary['items'] if i['id']=='identity')['request_suppressed'])
    def test_invalid_scope_duplicate_decision_and_tampered_snapshot_preserve_prior_state(self):
        self.initialize();self.command('record-decision',input=self.decision())
        original=(self.run/'state.json').read_bytes()
        self.assertEqual(self.command('record-decision',input=self.decision())[0],2)
        self.assertEqual((self.run/'state.json').read_bytes(),original)
        bad={**self.decision(),'id':'bad','gap_ids':['absent']}
        self.assertEqual(self.command('record-decision',input=bad)[0],2)
        self.assertEqual((self.run/'state.json').read_bytes(),original)
        snapshot=Workflow(self.run).status()['follow_up']['review']['documents'][0]['snapshot']
        Path(snapshot).write_text('tampered')
        self.assertFalse(self.command('follow-up')[1]['review_valid'])

    def test_time_limited_decision_expires_without_hiding_its_history(self):
        self.initialize()
        d={**self.decision(), 'action':'defer_request'}
        self.assertEqual(self.command('record-decision',input=d)[0],2)
        d['expires_at']='2026-11-02T10:00:00+03:00'
        self.assertEqual(self.command('record-decision',input=d)[0],0)
        summary=self.command('follow-up')[1]
        self.assertEqual(len(summary['requests_to_employee']),3)
        self.assertEqual(len(summary['decisions']),1)

    def test_omitted_okb_request_cannot_bypass_public_financial_gate(self):
        self.review['gaps'][-1]['owner'] = 'employee'
        others = ('deal','identity','credit_consents','bank_statements','bank_accounts','tax_documents',
                  'accounting_statements','ledger','credit_contracts')
        self.review['minimum'] = {'tracker_issue': None, 'checks': [
            {'requirement': key, 'subject': 'Synthetic company', 'status': 'received',
             'reason': 'Synthetic reviewed evidence', 'basis': [self.descriptor()['sha256']], 'gap_ids': []}
            for key in others
        ] + [{'requirement': 'credit_reports', 'subject': 'Synthetic company', 'status': 'missing',
              'reason': 'ОКБ отсутствует', 'basis': [], 'gap_ids': ['bki']}]}
        self.initialize('financial')
        self.assertEqual(self.command('record-decision',input=self.decision(['bki']))[0], 0)
        case={'schema_version':'local-analysis-runner-1.0','case_id':'synthetic',
            'mode':'corporate','borrower':{'name':'Synthetic company','inn':'0000000001'},
            'assessment_date':'2026-11-17','scope':'Information review, no BKI',
            'sources':[],'render_pdf':False,'steps':{}}
        path=self.project/'financial-case.json';path.write_text(json.dumps(case))
        proc=subprocess.run([sys.executable,str(ROOT/'skills/borrower-scoring/modules/financial/scripts/run_local_analysis.py'),
            str(path),str(self.run)],text=True,capture_output=True)
        result=json.loads(proc.stdout)
        self.assertEqual(proc.returncode,2);self.assertEqual(result['status'],'stopped')
        self.assertEqual(result['stage'],'financial_intake')
        self.assertFalse((self.run/'current').exists())
        self.assertTrue(next(i for i in self.command('follow-up')[1]['items'] if i['id']=='bki')['request_suppressed'])

    def test_incomplete_actual_query_is_not_relabelled_as_planned_scope(self):
        scripts=ROOT/'skills/borrower-scoring/scripts'
        sys.path.insert(0,str(scripts))
        from prepare_collection import prepare
        self.initialize()
        w=Workflow(self.run)
        w.import_results([{'task_id':'company:2','summary':'Foreign identifier remains unresolved',
            'observed_at':self.stamp,'identity':'candidate','query':{'inn':'0000000001'},
            'evidence_paths':[str(self.doc)]}])
        data=prepare(w.status(),'2026-11-17')
        scope=data['persons'][0]['checks']['egrul']['scope']
        self.assertEqual(scope['status'],'unverified')
        self.assertNotIn('только из плана',scope['reason'])
        self.assertIn('0000000001',scope['value'])

    def test_participant_order_and_unrelated_changes_preserve_relevant_decision(self):
        self.initialize()
        plan=Workflow(self.run).status()['plan'];plan.pop('confirmed',None)
        plan['participants'].append({'id':'related','name':'Related company','kind':'legal',
            'roles':['related_company'],'inn':'0000000003'})
        self.assertEqual(self.command('plan',input=plan)[0],0)
        self.assertEqual(self.command('record-decision',input=self.decision())[0],0)
        original={i['id']:i['basis_hash'] for i in self.command('follow-up')[1]['items'] if i['id']=='identity'}
        plan['participants'].reverse()
        self.assertEqual(self.command('plan',input=plan)[0],0)
        summary=self.command('follow-up')[1]
        self.assertTrue(summary['review_valid'])
        item=next(i for i in summary['items'] if i['id']=='identity')
        self.assertEqual(item['basis_hash'],original['identity']);self.assertTrue(item['request_suppressed'])
        # An unrelated person's changed identity does not create an issue for the borrower.
        plan['participants'][0]['inn']='0000000004'
        self.assertEqual(self.command('plan',input=plan)[0],0)
        item=next(i for i in self.command('follow-up')[1]['items'] if i['id']=='identity')
        self.assertTrue(item['request_suppressed']);self.assertEqual(item['basis_hash'],original['identity'])
        plan['participants'][1]['inn']='0000000005'
        self.command('plan',input=plan)
        self.assertFalse(next(i for i in self.command('follow-up')[1]['items'] if i['id']=='identity')['request_suppressed'])

    def test_explicit_gap_subject_uses_its_own_identity_and_task_gap_uses_task_person(self):
        self.initialize()
        plan=Workflow(self.run).status()['plan'];plan.pop('confirmed',None)
        plan['participants'].append({'id':'related','name':'Related company','kind':'legal',
            'roles':['related_company'],'inn':'0000000003'})
        self.command('plan',input=plan)
        self.review['gaps'][0]['person_ids']=['related']
        self.command('review-materials',input=self.review)
        d=self.decision(['identity','task:company:1'])
        self.assertEqual(self.command('record-decision',input=d)[0],0)
        plan['participants'][1]['inn']='0000000004';self.command('plan',input=plan)
        summary=self.command('follow-up')[1]
        self.assertFalse(next(i for i in summary['items'] if i['id']=='identity')['request_suppressed'])
        self.assertTrue(next(i for i in summary['items'] if i['id']=='task:company:1')['request_suppressed'])

    def test_symlink_snapshot_directory_rejected_without_state_or_external_writes(self):
        self.initialize()
        original=(self.run/'state.json').read_bytes()
        directory=self.run/'reviewed-materials';old=self.run/'retained-snapshots';directory.rename(old)
        with tempfile.TemporaryDirectory() as outside:
            external=Path(outside);sentinel=external/'sentinel.txt';sentinel.write_text('keep private boundary')
            directory.symlink_to(external,target_is_directory=True)
            before={p.name:p.read_bytes() for p in external.iterdir()}
            code,result=self.command('review-materials',input=self.review)
            self.assertEqual(code,2);self.assertIn('символической',result['error'])
            self.assertEqual((self.run/'state.json').read_bytes(),original)
            self.assertEqual({p.name:p.read_bytes() for p in external.iterdir()},before)
            self.assertFalse(self.command('follow-up')[1]['review_valid'])
            directory.unlink();old.rename(directory)

    def test_symlink_snapshot_file_rejected_even_for_identical_external_bytes(self):
        self.initialize();original=(self.run/'state.json').read_bytes()
        snapshot=Path(Workflow(self.run).status()['follow_up']['review']['documents'][0]['snapshot'])
        saved=snapshot.read_bytes();snapshot.unlink()
        with tempfile.TemporaryDirectory() as outside:
            external=Path(outside)/'retained.txt';external.write_bytes(saved)
            snapshot.symlink_to(external)
            self.assertEqual(self.command('review-materials',input=self.review)[0],2)
            self.assertEqual((self.run/'state.json').read_bytes(),original)
            self.assertEqual(external.read_bytes(),saved)
            self.assertFalse(self.command('follow-up')[1]['review_valid'])

    def test_previous_names_permutation_preserves_general_gap_decision(self):
        self.initialize()
        plan=Workflow(self.run).status()['plan'];plan.pop('confirmed',None)
        plan['participants'][0]['previous_names']=['Previous name A','Previous name B']
        self.command('plan',input=plan)
        self.command('record-decision',input=self.decision(['identity']))
        before=next(i for i in self.command('follow-up')[1]['items'] if i['id']=='identity')
        plan['participants'][0]['previous_names'].reverse()
        self.assertEqual(self.command('plan',input=plan)[0],0)
        summary=self.command('follow-up')[1]
        after=next(i for i in summary['items'] if i['id']=='identity')
        self.assertTrue(summary['review_valid']);self.assertTrue(after['request_suppressed'])
        self.assertEqual(before['basis_hash'],after['basis_hash'])
        # A genuinely new former name still changes the relevant context.
        plan['participants'][0]['previous_names'].append('Additional previous name')
        self.command('plan',input=plan)
        self.assertFalse(next(i for i in self.command('follow-up')[1]['items'] if i['id']=='identity')['request_suppressed'])

    def test_contract_collection_order_retains_manual_history_and_task_bound_decision(self):
        self.initialize()
        plan=Workflow(self.run).status()['plan'];plan.pop('confirmed',None)
        participant=plan['participants'][0]
        participant.update(roles=['borrower','pledger'],previous_names=['Name A','Name B'],
            regions=['Region A','Region B'],courts=['https://example.org/court-a','https://example.org/court-b'],
            urls=['https://example.org/a','https://example.org/b'],phones=['0001','0002'],
            source_refs=['https://example.org/source-a','https://example.org/source-b'])
        code,draft=self.command('plan',input=plan);self.assertEqual(code,0)
        self.command('confirm','--hash',draft['plan_hash'])
        update={'task_id':'company:2','summary':'Candidate identity needs clarification',
            'observed_at':self.stamp,'identity':'candidate','query':{'inn':'0000000001'},
            'evidence_paths':[str(self.doc)],'question':'Вопрос: подтвердить идентификатор'}
        self.assertEqual(self.command('import-results',input=[update])[0],0)
        self.review['gaps'][0]['task_id']='company:2'
        self.command('review-materials',input=self.review)
        self.command('record-decision',input=self.decision(['identity']))
        original=deepcopy(Workflow(self.run).status()['tasks']['company:2'])
        for field in ('roles','previous_names','regions','courts','urls','phones','source_refs'):
            with self.subTest(field=field):
                participant[field].reverse()
                code,draft=self.command('plan',input=plan);self.assertEqual(code,0)
                state=Workflow(self.run).status();retained=state['tasks']['company:2']
                self.assertEqual(retained['manual'],original['manual'])
                self.assertEqual(retained['history'],original['history'])
                self.assertTrue(state['follow_up']['review_valid'])
                item=next(i for i in state['follow_up']['items'] if i['id']=='identity')
                self.assertTrue(item['request_suppressed'])
                self.assertNotIn('identity',{i['id'] for i in state['follow_up']['requests_to_employee']})
                # Exact changed plan still needs explicit confirmation.
                self.assertFalse(state['plan']['confirmed'])
                self.assertEqual(self.command('resume')[0],2)
        participant['roles'].append('guarantor')
        self.command('plan',input=plan)
        changed=Workflow(self.run).status()
        self.assertIsNone(changed['tasks']['company:2']['manual'])
        self.assertFalse(next(i for i in changed['follow_up']['items'] if i['id']=='identity')['request_suppressed'])
