"""Public financial-runner examples for cross-document obligation accounting."""
from copy import deepcopy
import json
import unittest

import test_financial_intake as intake_tests


@unittest.skipUnless(intake_tests.HAS_PDF, 'Financial runner dependencies unavailable')
class ObligationRegisterTests(unittest.TestCase):
    setUp = intake_tests.FinancialIntakeTests.setUp
    tearDown = intake_tests.FinancialIntakeTests.tearDown
    call = intake_tests.FinancialIntakeTests.call
    current = intake_tests.FinancialIntakeTests.current

    def register(self, rows, **extra):
        payload={'schema_version':'local-debt-register-1.0','borrower_id':self.case['borrower']['inn'],
                 'report_date':'2026-11-17','kind':'verified_register','sources':deepcopy(self.sources),
                 'records':rows,**extra}
        path=self.base/'debt.json';path.write_text(json.dumps(payload),encoding='utf-8')
        self.case['steps']={'debt_register':path.name}
        return payload

    def write_register(self, payload):
        (self.base/'debt.json').write_text(json.dumps(payload),encoding='utf-8')

    def row(self, uid, value='100.00', **extra):
        return {'id':uid+'-record','contract_id':uid,'subject_id':self.case['borrower']['inn'],
                'role':'borrower','creditor_id':'creditor-'+uid,'status':'active','as_of':'2026-11-16',
                'sources':['BKI'],'amounts':{'principal':value,'interest':'0.00','fees':'0.00',
                'total':value,'overdue':'0.00'},'obligation_type':'bank_credit','debt_scope':'corporate',
                'confirmation':{'status':'confirmed','sources':['BKI']},'assumptions':[],**extra}

    def result(self, where=None):
        return json.loads(((where or self.work/'current')/'stages/debt_register.json').read_text())

    def test_corporate_all_obligation_types_and_fees_keep_evidence(self):
        kinds=['bank_credit','nonbank_loan','owner_loan','lease','supplier_arrears',
               'tax_arrears','payroll_arrears','advance_refund','other']
        rows=[self.row(str(i),obligation_type=kind) for i,kind in enumerate(kinds)]
        rows[0]['amounts'].update(interest='2.00',fees='3.00',total='105.00')
        rows[0]['assumptions']=[{'reason':'Unknown schedule retained for later scenario','sources':['REVIEW']}]
        raw=self.register(rows);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['total']['value'],'905.00')
        self.assertEqual(r['totals']['fees']['value'],'3.00')
        self.assertEqual({c['obligation_type'] for c in r['contracts']},set(kinds))
        self.assertTrue(all(c['eligible_for_calendar'] for c in r['contracts']))
        self.assertEqual(r['contracts'][0]['assumptions'],raw['records'][0]['assumptions'])
        self.assertEqual(r['borrower_kind'],'corporate')

    def test_ip_personal_and_business_debt_but_company_owner_debt_stays_separate(self):
        self.case['mode']='ip';self.case['borrower']['inn']='123456789012'
        self.case['financial_documents']['credit_reports'][0]['subject_inn']='123456789012'
        self.case['financial_documents'].pop('annual_statements')
        self.register([self.row('personal',debt_scope='personal'),self.row('business',debt_scope='business')])
        self.assertEqual(self.call()['status'],'success');self.assertEqual(self.result()['totals']['principal']['value'],'200.00')
        self.case['mode']='corporate';self.case['borrower']['inn']='1234567890';self.work=self.base/'corporate'
        self.case['financial_documents']['credit_reports'][0]['subject_inn']='1234567890'
        owner=self.row('owner','900.00',subject_id='999999999999',debt_scope='personal')
        payment={'operation_id':'bank-transaction-owner','subject_id':owner['subject_id'],'date':'2026-11-01',
                 'amount':'30.00','sources':['BANK'],'reason':'Confirmed company payment for owner debt'}
        self.register([self.row('company'),owner],owner_payments=[payment])
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['total']['value'],'100.00');self.assertEqual(r['other_roles'],[owner])
        self.assertEqual(r['owner_payments'],[payment])

    def test_guarantees_require_actual_demand_and_latest_revocation_is_respected(self):
        uncalled=self.row('uncalled','500.00',role='guarantor')
        called=self.row('called','200.00',role='guarantor',guarantee_demand={'confirmed':True,
                 'as_of':'2026-11-15','sources':['REVIEW'],'reason':'Demand made against the borrower'})
        raw=self.register([self.row('direct'),uncalled,called])
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['total']['value'],'300.00');self.assertEqual(len(r['guarantees']),2)
        uncalled_result=next(c for c in r['contracts'] if c['id']=='uncalled')
        self.assertFalse(uncalled_result['eligible_for_calendar']);self.assertEqual(uncalled_result['inclusion_basis'],'guarantee_without_confirmed_demand')
        later=deepcopy(called);later.update(id='revoked',as_of='2026-11-17')
        later['guarantee_demand'].update(confirmed=False,as_of='2026-11-17',reason='Demand withdrawn with evidence')
        raw['records'].append(later);self.write_register(raw)
        self.assertEqual(self.call()['status'],'success');self.assertEqual(self.result()['totals']['total']['value'],'100.00')

    def test_duplicate_alias_latest_balance_and_actual_payment_not_added_twice(self):
        first=self.row('A','200.00');first['as_of']='2026-11-01'
        latest=self.row('A','100.00');latest['id']='latest'
        latest['settlements']=[{'id':'paid-1','operation_id':'bank-line-1','date':'2026-11-10',
                               'amount':'100.00','component':'principal','sources':['BANK']}]
        alias=deepcopy(latest);alias.update(id='alias',contract_id='A-alias');alias['sources']=['REVIEW'];alias['confirmation']['sources']=['REVIEW']
        raw=self.register([first,latest,alias],decisions=[{'contracts':['A','A-alias'],'action':'merge',
                          'reason':'Same verified contract identifier','sources':['BKI']}])
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(len(r['contracts']),1);self.assertEqual(r['totals']['principal']['value'],'100.00')
        c=r['contracts'][0];self.assertEqual(len(c['settlements']),1)
        self.assertEqual(c['record_ids'],['A-record','alias','latest'])
        self.assertEqual(c['settlements'][0]['operation_id'],'bank-line-1');self.assertEqual(c['accepted']['sources'],['BKI','REVIEW'])
        self.assertEqual(raw['records'][0]['amounts']['principal'],'200.00')

    def test_ambiguous_match_and_unconfirmed_record_retain_question_and_previous(self):
        self.register([self.row('A')]);self.assertEqual(self.call()['status'],'success')
        before=(self.work/'current/manifest.json').read_bytes()
        a=self.row('A');b=self.row('B',creditor_id=a['creditor_id'])
        self.register([a,b]);failed=self.call();self.assertEqual(failed['status'],'failed')
        r=self.result(self.work/failed['attempt_dir']);self.assertTrue(r['unresolved_matches'])
        self.assertIsNone(r['totals']['total']['value']);self.assertEqual((self.work/'current/manifest.json').read_bytes(),before)
        a['confirmation']={'status':'unverified','sources':['BKI'],'reason':'Identifier mismatch under review'}
        self.register([a]);failed=self.call();r=self.result(self.work/failed['attempt_dir'])
        self.assertIn('unconfirmed_record',[i['code'] for i in r['issues']])

    def test_unknown_amounts_are_not_zero_and_foreign_borrower_rejected(self):
        raw=self.register([self.row('A',None)])
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertIsNone(r['totals']['principal']['value']);self.assertIsNone(r['totals']['total']['value'])
        self.assertEqual(self.current()['data_status'],'limited')
        raw['borrower_id']='9999999999';self.write_register(raw)
        self.assertEqual(self.call()['status'],'failed')

    def test_source_update_requires_dedup_revalidation_and_retains_revisions(self):
        a=self.row('A');alias=deepcopy(a);alias.update(id='alias',contract_id='A-alias')
        raw=self.register([a,alias],decisions=[{'contracts':['A','A-alias'],'action':'merge',
                         'reason':'Verified identifier before update','sources':['BKI']}])
        self.assertEqual(self.call()['status'],'success');before=(self.work/'current/manifest.json').read_bytes()
        # A source outside CASE is still read and retained by the register stage.
        extra=self.base/'extra.txt';extra.write_text('Version 1')
        raw['sources'].append({'id':'CONTRACT','file':extra.name,'locator':'page 2'})
        raw['records'][0]['sources'].append('CONTRACT');raw['records'][1]['sources'].append('CONTRACT')
        raw['decisions'][0]['reason']='Rechecked added contract evidence';self.write_register(raw)
        success=self.call();self.assertEqual(success['status'],'success')
        old_current=(self.work/'current/manifest.json').read_bytes()
        raw['sources'][-1]['locator']='page 3';self.write_register(raw)
        self.assertEqual(self.call()['status'],'failed')
        raw['sources'][-1]['locator']='page 2';self.write_register(raw)
        extra.write_text('Version 2');failed=self.call();self.assertEqual(failed['status'],'failed')
        self.assertIn('контекст решения',failed['message']);self.assertEqual((self.work/'current/manifest.json').read_bytes(),old_current)
        raw['decisions'][0]['reason']='Rechecked changed contract version';raw['records'][0]['amounts'].update(principal='80.00',total='80.00')
        raw['records'][1]['amounts'].update(principal='80.00',total='80.00');self.write_register(raw)
        updated=self.call();self.assertEqual(updated['status'],'success');r=self.result()
        self.assertEqual(r['totals']['total']['value'],'80.00');self.assertEqual(r['changes']['contracts'][0]['change'],'updated')
        self.assertIn('CONTRACT',[s['source_id'] for s in r['changes']['sources']])
        backup=self.work/updated['backup'];self.assertEqual(json.loads((backup/'stages/debt_register.json').read_text())['totals']['total']['value'],'100.00')
        snap=[x for x in self.current()['inputs'] if x['path']==str(extra.resolve())]
        self.assertEqual(len(snap),1);self.assertEqual((self.work/'current'/snap[0]['snapshot']).read_text(),'Version 2')
        self.assertNotEqual(before,old_current)

    def test_conflicting_latest_guarantee_cannot_hide_potential_demand_by_record_id(self):
        self.register([self.row('direct')]);self.assertEqual(self.call()['status'],'success')
        previous=(self.work/'current/manifest.json').read_bytes()
        for true_id,false_id in [('A-demand','Z-denial'),('Z-demand','A-denial')]:
            with self.subTest(true_id=true_id):
                called=self.row('G','500.00',role='guarantor',guarantee_demand={'confirmed':True,
                    'as_of':'2026-11-15','sources':['BKI'],'reason':'Demand made'})
                denied=deepcopy(called);called['id']=true_id;denied['id']=false_id
                denied['guarantee_demand'].update(confirmed=False,sources=['REVIEW'],reason='Demand denied')
                self.register([self.row('direct'),called,denied]);failed=self.call()
                self.assertEqual(failed['status'],'failed');r=self.result(self.work/failed['attempt_dir'])
                self.assertIn('conflicting_latest',[item['code'] for item in r['issues']])
                self.assertIsNone(r['totals']['total']['value']);self.assertEqual(r['totals']['total']['known_subtotal'],'100.00')
                self.assertFalse(next(c for c in r['contracts'] if c['id']=='G')['eligible_for_calendar'])
                self.assertEqual((self.work/'current/manifest.json').read_bytes(),previous)

    def test_ip_with_accounting_retains_annual_branch_and_personal_obligations(self):
        self.case['mode']='corporate';self.case['borrower']['inn']='123456789012'
        self.case['financial_documents']['credit_reports'][0]['subject_inn']='123456789012'
        raw=self.register([self.row('personal','100.00',debt_scope='personal'),
                           self.row('business','200.00',debt_scope='business')])
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['borrower_kind'],'ip');self.assertEqual(r['totals']['total']['value'],'300.00')
        self.assertEqual(self.current()['mode'],'corporate')
        self.assertEqual(self.current()['financial_intake']['annual_statements']['missing_years'],[])
        self.assertEqual(len(self.current()['financial_intake']['annual_statements']['years']),2)
        raw['borrower_kind']='ip';self.write_register(raw);self.assertEqual(self.call()['status'],'success')
        previous=(self.work/'current/manifest.json').read_bytes()
        raw['borrower_kind']='corporate';self.write_register(raw);self.assertEqual(self.call()['status'],'failed')
        self.assertEqual((self.work/'current/manifest.json').read_bytes(),previous)

    def test_equivalent_latest_assumptions_preserve_all_nested_sources(self):
        a=self.row('A',assumptions=[{'reason':'Schedule needs later scenario','sources':['BKI']}])
        b=deepcopy(a);b.update(id='Z-alias',contract_id='A-alias')
        b['sources']=['REVIEW'];b['confirmation']['sources']=['REVIEW'];b['assumptions'][0]['sources']=['REVIEW']
        self.register([a,b],decisions=[{'contracts':['A','A-alias'],'action':'merge',
                        'reason':'Same independently verified identifier','sources':['BKI','REVIEW']}])
        self.assertEqual(self.call()['status'],'success');c=self.result()['contracts'][0]
        self.assertEqual(c['accepted']['assumptions'][0]['sources'],['BKI','REVIEW'])
        self.assertEqual(c['assumptions'][0]['sources'],['BKI','REVIEW'])
        self.assertEqual(c['confirmation']['sources'],['BKI','REVIEW'])
        self.assertEqual(c['accepted']['sources'],['BKI','REVIEW'])
