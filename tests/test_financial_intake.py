"""Public-runner contract for reviewed BKI/bank coverage; all data synthetic."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
RUNNER=ROOT/'skills/borrower-scoring/modules/financial/scripts/run_local_analysis.py'
try:
    import pypdf, reportlab
    HAS_PDF=True
except ImportError:
    HAS_PDF=False


@unittest.skipUnless(HAS_PDF, 'Financial runner rendering dependencies unavailable')
class FinancialIntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.base=Path(self.temp.name)
        self.work=self.base/'work';self.path=self.base/'case.json'
        # Different immutable files demonstrate which actual bytes support each claim.
        self.sources=[]
        for sid in ['BKI','BANK','ANNUAL','REVIEW']:
            file=self.base/(sid+'.txt');file.write_text('Synthetic evidence '+sid,encoding='utf-8')
            self.sources.append({'id':sid,'file':file.name,'locator':'page 1','sha256':hashlib.sha256(file.read_bytes()).hexdigest()})
        self.case={'schema_version':'local-analysis-runner-1.0','case_id':'synthetic-intake',
            'mode':'corporate','borrower':{'name':'Учебная компания','inn':'1234567890'},
            'assessment_date':'2026-11-17','scope':'Synthetic document-coverage acceptance',
            'sources':self.sources,'render_pdf':False,'steps':{},
            'financial_documents':{'schema_version':'financial-intake-1.0','reviewed_by':'Synthetic analyst',
                'credit_reports':[{'bureau':'ОКБ','subject_inn':'1234567890','issued_on':'2026-10-18',
                                   'status':'history','sources':['BKI']}],
                'changes_review':{'reviewed_on':'2026-11-17','sources':['REVIEW'],'changes':[]},
                'bank':{'all_accounts_confirmed':True,'sources':['BANK'],'accounts':[{'account':'synthetic-account',
                    'periods':[{'start':'2025-11-01','end':'2026-11-17','sources':['BANK']}]}]},
                'annual_statements':{'last_available_year':2025,'years':[{'year':y,'sources':['ANNUAL']} for y in [2024,2025]]}}}
    def tearDown(self):self.temp.cleanup()
    def call(self,case=None):
        self.path.write_text(json.dumps(case or self.case,ensure_ascii=False),encoding='utf-8')
        proc=subprocess.run([sys.executable,str(RUNNER),str(self.path),str(self.work)],capture_output=True,text=True)
        self.assertIn(proc.returncode,(0,2),proc.stderr+proc.stdout)
        result=json.loads(proc.stdout);self.assertEqual(proc.returncode,0 if result['status']=='success' else 2)
        return result
    def current(self):return json.loads((self.work/'current/manifest.json').read_text())
    def attempt(self,result):return json.loads((self.work/result['attempt_dir']/'stages/financial_intake.json').read_text())
    def test_corporate_and_ip_accept_only_okb_and_bank_without_ccki(self):
        result=self.call();self.assertEqual(result['status'],'success');m=self.current()
        self.assertEqual(m['data_status'],'prepared');self.assertEqual(m['financial_intake']['status'],'complete')
        self.assertNotIn('intake',self.case) # No loan terms, OSV or debt register required.
        self.case['mode']='ip';self.case['borrower']['inn']='123456789012'
        self.case['financial_documents']['credit_reports'][0]['subject_inn']='123456789012'
        self.case['financial_documents'].pop('annual_statements');self.work=self.base/'ip-work'
        self.assertEqual(self.call()['status'],'success');self.assertEqual(self.current()['financial_intake']['status'],'complete')
        self.case['financial_documents']['credit_reports']=[]
        self.assertEqual(self.call()['status'],'stopped')
    def test_stale_missing_and_material_changes_stop_analysis(self):
        for change,code in [('stale','credit_report_stale'),('missing','credit_report_missing'),
                            ('other_bureau','credit_report_missing'),('wrong_subject','credit_report_subject'),
                            ('unknown_subject','credit_report_subject'),('new_loan','credit_update_required')]:
            with self.subTest(change=change):
                case=deepcopy(self.case);raw=case['financial_documents']
                if change=='stale':raw['credit_reports'][0]['issued_on']='2026-10-17'
                elif change=='missing':raw['credit_reports'].pop()
                elif change=='other_bureau':raw['credit_reports'][0]['bureau']='Другое бюро (указало ОКБ)'
                elif change=='wrong_subject':raw['credit_reports'][0]['subject_inn']='1234567891'
                elif change=='unknown_subject':raw['credit_reports'][0].pop('subject_inn')
                else:raw['changes_review']['changes']=[{'date':'2026-11-01','description':'Known new loan','sources':['REVIEW']}]
                result=self.call(case);self.assertEqual(result['status'],'stopped')
                self.assertIn(code,[r['code'] for r in result['gaps']]);self.assertFalse(self.attempt(result)['complete'])
                self.assertFalse((self.work/result['attempt_dir']/'report.pdf').exists())
    def test_only_the_okb_report_documents_no_history(self):
        raw = self.case['financial_documents']
        okb = raw['credit_reports'].pop()
        raw['ccki'] = {'checked_on':'2026-11-17','bureaus':[],'no_history':True,'sources':['REVIEW']}
        result = self.call()
        self.assertEqual(result['status'], 'stopped')
        self.assertFalse(self.attempt(result)['credit']['documented_no_history'])
        raw['credit_reports'] = [{**okb, 'status':'no_history'}]
        self.assertEqual(self.call()['status'], 'success')
        self.assertTrue(self.current()['financial_intake']['credit']['documented_no_history'])

    def test_legacy_ccki_and_optional_reports_do_not_gate_okb(self):
        raw = self.case['financial_documents']
        okb = raw['credit_reports'][0]
        okb.update(bureau='АО «Объединённое кредитное бюро»', issued_on='2026-11-13')
        raw['ccki'] = {'checked_on':'2026-11-17','bureaus':['Не получено','Старое бюро'],
                       'no_history':False,'sources':['REVIEW']}
        unknown_subject = {key: value for key, value in okb.items() if key != 'subject_inn'}
        raw['credit_reports'] += [
            {**okb, 'bureau':'Старое бюро', 'issued_on':'2026-10-01'},
            {'bureau':'Непроверенное бюро'},
            {**unknown_subject, 'bureau':'Бюро без сверенного ИНН'},
            {**okb, 'bureau':'Бюро с отчётом о другом лице', 'subject_inn':'1234567891'},
        ]
        raw['changes_review']['changes'] = [
            {'date':'2026-11-13','description':'Сверено новое обязательство','sources':['REVIEW']}
        ]
        self.assertEqual(self.call()['status'], 'success')
        credit = self.current()['financial_intake']['credit']
        self.assertEqual(credit['okb_report'], okb)
        self.assertEqual(credit['reports'], [okb])

    def test_bank_gap_and_latest_operations_preserve_actual_coverage(self):
        periods=self.case['financial_documents']['bank']['accounts'][0]['periods']
        periods[:]=[{'start':'2025-11-01','end':'2026-08-31','sources':['BANK']},{'start':'2026-10-01','end':'2026-10-31','sources':['BANK']}]
        result=self.call();self.assertEqual(result['status'],'success');m=self.current()
        self.assertEqual(m['data_status'],'limited');account=m['financial_intake']['bank_accounts'][0]
        self.assertEqual(account['periods'],periods)
        self.assertEqual(account['missing_periods'],[{'start':'2026-09-01','end':'2026-09-30'},{'start':'2026-11-01','end':'2026-11-17'}])
        self.assertFalse(account['twelve_full_months_complete']);self.assertFalse(account['latest_operations_complete'])
        self.assertIn('run_id',result)
    def test_partial_bank_period_constrains_selected_cashflow_in_public_run(self):
        self.case['financial_documents']['bank']['accounts'][0]['periods']=[{'start':'2026-09-10','end':'2026-09-30','sources':['BANK']}]
        flow={'schema_version':'local-cashflow-1.0','period':{'start':'2026-09-01','end':'2026-09-30'},
              'accounts':[{'account':'synthetic-account','owner_id':self.case['borrower']['inn']}],
              'coverage':{'complete':True},'sources':self.sources,
              'operations':[{'id':'r1','source':'BANK','page':'1','account':'synthetic-account','date':'2026-09-12',
                'debit':'0.00','credit':'100.00','category':'revenue','category_status':'confirmed','purpose':'Customer payment'}]}
        (self.base/'flow.json').write_text(json.dumps(flow),encoding='utf-8')
        self.case['steps']={'cashflow':{'input':'flow.json'}}
        result=self.call();self.assertEqual(result['status'],'success',result)
        calculated=json.loads((self.work/'current/stages/cashflow.json').read_text())
        self.assertFalse(calculated['complete']);self.assertEqual(calculated['totals']['credit']['value'],'100.00')
        self.assertTrue(calculated['pdf_patch']['bank_scope']['incomplete'])
        self.assertEqual(self.current()['data_status'],'limited')

    def write_flow(self, owner=None):
        flow={'schema_version':'local-cashflow-1.0','period':{'start':'2026-09-01','end':'2026-09-30'},
              'accounts':[{'account':'synthetic-account','owner_id':owner or self.case['borrower']['inn']}],
              'coverage':{'complete':True},'sources':self.sources,
              'operations':[{'id':'r1','source':'BANK','page':'1','account':'synthetic-account','date':'2026-09-12',
                'debit':'0.00','credit':'100.00','category':'revenue','category_status':'confirmed','purpose':'Customer payment'}]}
        (self.base/'flow.json').write_text(json.dumps(flow),encoding='utf-8')
        return flow

    def test_omitted_known_account_limits_flow_and_preserves_previous_full_revision(self):
        self.write_flow();self.case['steps']={'cashflow':{'input':'flow.json'}}
        self.assertEqual(self.call()['status'],'success');previous=(self.work/'current/manifest.json').read_bytes()
        self.case['financial_documents']['bank']['accounts'].append({'account':'omitted-B',
            'periods':[{'start':'2025-11-01','end':'2026-11-17','sources':['BANK']}]})
        repeated=self.call();self.assertEqual(repeated['status'],'success',repeated)
        self.assertEqual((self.work/repeated['backup']/'manifest.json').read_bytes(),previous)
        calculated=json.loads((self.work/'current/stages/cashflow.json').read_text())
        self.assertFalse(calculated['complete']);self.assertEqual(self.current()['data_status'],'limited')
        self.assertEqual(calculated['document_coverage']['omitted_accounts'],['omitted-B'])
        self.assertEqual(calculated['document_coverage']['limitations'][0]['code'],'cashflow_accounts_omitted')
        self.assertEqual(calculated['pdf_patch']['bank_scope']['accounts'],['synthetic-account'])
        self.assertTrue(calculated['pdf_patch']['bank_scope']['incomplete'])
        # The omitted account creates unknown coverage for every month; it never adds a zero account.
        self.assertEqual(calculated['totals']['credit']['value'],'100.00')
        self.assertIsNone(calculated['pdf_patch']['monthly_revenue'][0]['fact']['value'])

    def test_closed_account_outside_cashflow_period_can_be_omitted(self):
        self.write_flow()
        self.case['steps'] = {'cashflow': {'input': 'flow.json'}}
        self.case['financial_documents']['bank']['accounts'].append({
            'account': 'closed-account',
            'opened_on': {'date': '2026-02-11', 'sources': ['REVIEW']},
            'closed_on': {'date': '2026-08-31', 'sources': ['REVIEW']},
            'periods': [{'start': '2026-02-11', 'end': '2026-08-31', 'sources': ['BANK']}],
        })
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        self.assertEqual(self.current()['data_status'], 'prepared')
        calculated = json.loads((self.work/'current/stages/cashflow.json').read_text())
        document = calculated['document_coverage']
        self.assertTrue(calculated['complete'])
        self.assertIn('closed-account', document['declared_accounts'])
        self.assertNotIn('closed-account', document['presented_accounts'])
        self.assertEqual(document['omitted_accounts'], [])
        closed = next(a for a in document['accounts'] if a['account'] == 'closed-account')
        self.assertIsNone(closed['required_period'])
        self.assertEqual(closed['missing_periods'], [])

    def test_unknown_account_dates_do_not_shrink_the_required_period(self):
        flow = self.write_flow()
        flow.update(period={'start': '2025-11-01', 'end': '2026-11-17'},
                    coverage={'complete': False, 'missing_months': ['2026-09']})
        (self.base/'flow.json').write_text(json.dumps(flow))
        self.case['steps'] = {'cashflow': {'input': 'flow.json'}}
        account = self.case['financial_documents']['bank']['accounts'][0]
        opened = {'date': '2026-02-11', 'sources': ['REVIEW']}
        closed = {'date': '2026-10-31', 'sources': ['REVIEW']}
        account['periods'] = [{'start': opened['date'], 'end': closed['date'], 'sources': ['BANK']}]
        for start, end, expected in [
            (None, closed, [{'start': '2025-11-01', 'end': '2026-02-10'}]),
            (opened, None, [{'start': '2026-11-01', 'end': '2026-11-17'}]),
        ]:
            with self.subTest(opened=start, closed=end):
                account.update(opened_on=start, closed_on=end)
                result = self.call()
                self.assertEqual(result['status'], 'success', result)
                reviewed = self.current()['financial_intake']['bank_accounts'][0]
                calculated = json.loads((self.work/'current/stages/cashflow.json').read_text())
                self.assertEqual(reviewed['missing_periods'], expected)
                self.assertEqual(calculated['document_coverage']['accounts'][0]['missing_periods'], expected)
                self.assertEqual(reviewed['opened_on'], start)
                self.assertEqual(reviewed['closed_on'], end)
                self.assertIn('2026-09', calculated['coverage']['missing_months'])
                self.assertFalse(calculated['complete'])

    def test_invalid_account_lifetime_preserves_previous_result(self):
        flow = self.write_flow()
        flow['operations'][0]['date'] = '12.09.2026'
        (self.base/'flow.json').write_text(json.dumps(flow))
        self.case['steps'] = {'cashflow': {'input': 'flow.json'}}
        account = self.case['financial_documents']['bank']['accounts'][0]
        account['opened_on'] = {'date': '2026-09-12', 'sources': ['REVIEW']}
        account['closed_on'] = {'date': '2026-09-12', 'sources': ['REVIEW']}
        self.assertEqual(self.call()['status'], 'success')
        before = (self.work/'current/manifest.json').read_bytes()
        for changes, stage, message in [
            ({'opened_on': {'date': '2026-09-12', 'sources': ['UNDECLARED']}},
             'financial_intake', 'account.opened_on.sources'),
            ({'closed_on': {'date': '2026-11-18', 'sources': ['REVIEW']}},
             'financial_intake', 'account.closed_on.date'),
            ({'closed_on': {'date': '2026-09-11', 'sources': ['REVIEW']}},
             'financial_intake', 'дата закрытия раньше даты открытия'),
            ({'periods': [{'start': '2026-09-01', 'end': '2026-09-11', 'sources': ['BANK']}]},
             'financial_intake', 'выписка целиком за пределами срока существования'),
            ({'closed_on': {'date': '2026-09-11', 'sources': ['REVIEW']},
              'opened_on': {'date': '2026-09-01', 'sources': ['REVIEW']}},
             'cashflow_coverage', 'операция за пределами срока существования'),
        ]:
            with self.subTest(changes=changes):
                case = deepcopy(self.case)
                case['financial_documents']['bank']['accounts'][0].update(changes)
                result = self.call(case)
                self.assertEqual(result['status'], 'failed', result)
                self.assertEqual(result['stage'], stage)
                self.assertIn(message, result['message'])
                self.assertEqual((self.work/'current/manifest.json').read_bytes(), before)

    def test_foreign_owner_fails_after_transfer_pipeline_and_preserves_previous(self):
        self.write_flow();self.case['steps']={'cashflow':{'input':'flow.json','transfers':{'external_accounts':[], 'decisions':[]}}}
        self.assertEqual(self.call()['status'],'success');previous=(self.work/'current/manifest.json').read_bytes()
        self.write_flow(owner='9999999999')
        rejected=self.call();self.assertEqual(rejected['status'],'failed',rejected)
        self.assertEqual(rejected['stage'],'cashflow_coverage');self.assertIn('owner_id',rejected['message'])
        self.assertEqual((self.work/'current/manifest.json').read_bytes(),previous)
        self.assertFalse((self.work/rejected['attempt_dir']/'stages/cashflow.json').exists())
        self.assertTrue((self.work/rejected['attempt_dir']/'stages/transfers.json').exists())

    def test_csv_import_owner_is_checked_in_final_flow_before_calculation(self):
        csv=self.base/'bank.csv';csv.write_text('Date;Purpose;Debit;Credit;Category\n2026-09-12;Customer payment;0;100;Customer\n',encoding='utf-8')
        profile={'schema_version':'local-statement-csv-1.0','encoding':'utf-8','delimiter':';','date_format':'%Y-%m-%d',
                 'amount_format':{'decimal_separator':'.','group_separator':' ','blank_is_zero':True},
                 'direction':{'mode':'separate','debit_column':'Debit','credit_column':'Credit'},
                 'columns':{'date':'Date','purpose':'Purpose','category':'Category'},
                 'category_map':{'Customer':{'category':'revenue','status':'confirmed'}},'currency':'RUB',
                 'account':{'account':'synthetic-account','owner_id':self.case['borrower']['inn']},
                 'period':{'start':'2026-09-01','end':'2026-09-30'},'coverage':{'complete':True},
                 'source_id':'CSV','service_rows':[]}
        profile_path=self.base/'profile.json';profile_path.write_text(json.dumps(profile))
        self.case['steps']={'cashflow':{'imports':[{'path':'bank.csv','profile':'profile.json'}],
            'transfers':{'external_accounts':[],'decisions':[]}}}
        self.assertEqual(self.call()['status'],'success');previous=(self.work/'current/manifest.json').read_bytes()
        profile['account']['owner_id']='9999999999';profile_path.write_text(json.dumps(profile))
        rejected=self.call();self.assertEqual(rejected['status'],'failed',rejected)
        self.assertEqual(rejected['stage'],'cashflow_coverage');self.assertIn('owner_id',rejected['message'])
        self.assertEqual((self.work/'current/manifest.json').read_bytes(),previous)
        self.assertFalse((self.work/rejected['attempt_dir']/'stages/cashflow.json').exists())

    def test_unknown_account_scope_and_missing_annual_year_are_limited(self):
        raw=self.case['financial_documents'];raw['bank']['all_accounts_confirmed']=False;raw['annual_statements']['years'].pop()
        self.assertEqual(self.call()['status'],'success');m=self.current()
        codes={v['code'] for v in m['financial_intake']['limitations']}
        self.assertEqual(codes,{'account_scope_incomplete','annual_statements_incomplete'})
        self.assertEqual(m['financial_intake']['annual_statements']['missing_years'],[2025])
    def test_missing_bank_is_blocking_even_for_ip(self):
        self.case['mode']='ip';self.case['borrower']['inn']='123456789012'
        self.case['financial_documents']['credit_reports'][0]['subject_inn']='123456789012'
        raw=self.case['financial_documents'];raw.pop('annual_statements');raw['bank']['accounts']=[]
        self.assertIn('bank_missing',[r['code'] for r in self.call()['gaps']])
    def test_absent_review_and_legacy_checks_cannot_bypass_bki(self):
        self.case.pop('financial_documents')
        self.case['intake']={'reviewed_by':'Legacy analyst','checks':[{'id':key,'status':'confirmed','sources':['BANK']} for key in ['borrower','loan','annual_statements','trial_balance','debt','statements']]}
        self.assertEqual(self.call()['status'],'stopped')
    def test_source_bytes_and_previous_results_survive_stops_and_errors(self):
        self.assertEqual(self.call()['status'],'success');original=(self.work/'current/manifest.json').read_bytes()
        self.case['financial_documents']['credit_reports'].pop();stopped=self.call()
        self.assertEqual(stopped['status'],'stopped');self.assertEqual(original,(self.work/'current/manifest.json').read_bytes())
        manifest=json.loads((self.work/stopped['attempt_dir']/'manifest.json').read_text())
        self.assertEqual(len(manifest['inputs']),5)
        for entry in manifest['inputs']:
            raw=(self.work/stopped['attempt_dir']/entry['snapshot']).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(),entry['sha256'])
        (self.base/'BKI.txt').write_text('Changed evidence')
        result=self.call();self.assertEqual(result['status'],'failed');self.assertIn('SHA256',result['message'])
        self.assertEqual(original,(self.work/'current/manifest.json').read_bytes())
        self.assertEqual((self.base/'BKI.txt').read_text(),'Changed evidence')
    def test_successful_repeat_keeps_prior_revision_and_changes_intake(self):
        self.assertEqual(self.call()['status'],'success')
        self.case['financial_documents']['credit_reports'][0]['issued_on']='2026-11-17'
        repeated=self.call();self.assertEqual(repeated['status'],'success');self.assertTrue(repeated['backup'])
        old=json.loads((self.work/repeated['backup']/'stages/financial_intake.json').read_text())
        self.assertEqual(old['credit']['reports'][0]['issued_on'],'2026-10-18')
        self.assertEqual(self.current()['financial_intake']['credit']['reports'][0]['issued_on'],'2026-11-17')

if __name__=='__main__':unittest.main()
