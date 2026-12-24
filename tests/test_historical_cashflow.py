"""Public financial-runner history examples, with independent control sums."""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import unittest

import test_financial_intake as intake_tests


@unittest.skipUnless(intake_tests.HAS_PDF, 'Financial runner dependencies unavailable')
class HistoricalCashflowTests(unittest.TestCase):
    setUp = intake_tests.FinancialIntakeTests.setUp
    tearDown = intake_tests.FinancialIntakeTests.tearDown
    call = intake_tests.FinancialIntakeTests.call
    current = intake_tests.FinancialIntakeTests.current

    def write(self, name, value):
        (self.base/name).write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def row(self, uid, when, debit='0.00', credit='0.00', category='revenue', **extra):
        return {'id':uid, 'source':'BANK', 'page':uid, 'account':'synthetic-account',
                'date':when, 'debit':debit, 'credit':credit, 'category':category,
                'category_status':'confirmed', 'purpose':'Synthetic reviewed payment', **extra}

    def contract(self, uid, **extra):
        return {'id':uid+'-record', 'contract_id':uid, 'subject_id':self.case['borrower']['inn'],
                'role':'borrower', 'creditor_id':'creditor-'+uid, 'status':'active',
                'as_of':'2026-11-16', 'sources':['BKI'],
                'amounts':{'principal':'100.00','interest':'0.00','fees':'0.00','total':'100.00','overdue':'0.00'},
                **extra}

    def setup_history(self, rows, classifications=(), *, period=None, coverage=None, records=None, owner_payments=(), controls=None):
        self.flow={'schema_version':'local-cashflow-1.0',
                   'period':period or {'start':'2025-11-01','end':'2026-10-31'},
                   'accounts':[{'account':'synthetic-account','owner_id':self.case['borrower']['inn']}],
                   'coverage':coverage or {'complete':True},'sources':deepcopy(self.sources),'operations':rows}
        if controls is not None:self.flow['bank_controls']=controls
        self.debt={'schema_version':'local-debt-register-1.0',
                   'borrower_id':self.case['borrower']['inn'],'report_date':'2026-11-17',
                   'sources':deepcopy(self.sources),'records':records if records is not None else [self.contract('A')],
                   'owner_payments':list(owner_payments)}
        self.case['steps']={'cashflow':{'input':'flow.json'},'debt_register':'debt.json',
                            'historical_cashflow':{'reviewed_by':'Synthetic analyst','classifications':list(classifications)}}
        self.write_inputs()

    def write_inputs(self):
        self.write('flow.json',self.flow);self.write('debt.json',self.debt)

    def result(self, where=None):
        return json.loads(((where or self.work/'current')/'stages/historical_cashflow.json').read_text())

    def decision(self, uid, kind, **extra):
        return {'operation_id':uid,'kind':kind,'reason':'Reviewed purpose and source documents',
                'sources':['REVIEW'],**extra}

    def monthly_example(self):
        rows=[];decisions=[];settlements=[]
        for month in ['2025-11','2025-12']+['2026-'+str(m).zfill(2) for m in range(1,11)]:
            day=month+'-15'
            def add(key, debit='0.00', credit='0.00', category='revenue'):
                uid=month+'-'+key;rows.append(self.row(uid,day,debit,credit,category));return uid
            add('sales',credit='1000.00')
            add('ordinary',debit='300.00',category='payroll')
            add('tax',debit='50.00',category='taxes')
            decisions.append(self.decision(add('necessary',debit='100.00',category='suppliers'),'necessary_business_expense'))
            add('principal',debit='100.00',category='principal')
            arrears=add('arrears',debit='20.00',category='taxes')
            settlements.append({'id':arrears,'date':day,'amount':'20.00','component':'total',
                                'operation_id':arrears,'sources':['BANK','REVIEW']})
            decisions.append(self.decision(add('withdrawal',debit='40.00',category='own_out'),'owner_withdrawal'))
            add('loan',credit='200.00',category='received_loan')
            decisions.append(self.decision(add('owner-loan',credit='50.00',category='own_in'),'owner_loan'))
            decisions.append(self.decision(add('equity',credit='100.00',category='own_in'),'owner_contribution'))
            a=add('technical-out',debit='70.00',category='other_out')
            b=add('technical-in',credit='70.00',category='other_in')
            decisions += [self.decision(a,'technical_refund',related_operation_id=b),
                          self.decision(b,'technical_refund',related_operation_id=a)]
        self.setup_history(rows,decisions,records=[self.contract('arrears',settlements=settlements)])
        # Independent monthly totals: credits 1420, debits 680, difference 740.
        self.flow['bank_controls']=[{'account':'synthetic-account','source':'BANK','opening':'0.00',
            'credit':'17040.00','debit':'8160.00','closing':'8880.00'}]
        self.write_inputs()

    def test_company_and_ip_keep_separate_12_and_6_month_ratios_and_creditor_payments_once(self):
        for mode,inn in [('corporate','1234567890'),('ip','123456789012'),('corporate','123456789012')]:
            with self.subTest(mode=mode,inn=inn):
                self.case['mode']=mode;self.case['borrower']['inn']=inn
                self.case['financial_documents']['credit_reports'][0]['subject_inn']=inn
                if mode=='ip':self.case['financial_documents'].pop('annual_statements',None)
                else:self.case['financial_documents']['annual_statements']={'last_available_year':2025,
                    'years':[{'year':y,'sources':['ANNUAL']} for y in [2024,2025]]}
                self.work=self.base/('work-'+mode+'-'+inn)
                self.monthly_example();self.assertEqual(self.call()['status'],'success')
                result=self.result();self.assertTrue(result['complete'])
                for size in (12,6):
                    w=result['windows'][str(size)+'m'];t=w['totals']
                    self.assertTrue(w['complete']);self.assertEqual(t['business_flow_before_creditors']['value'],f'{510*size}.00')
                    self.assertEqual(t['creditor_payments']['value'],f'{120*size}.00')
                    self.assertEqual(t['taxes']['value'],f'{50*size}.00') # arrears not debited twice
                    self.assertEqual(t['necessary_business_expenses']['value'],f'{100*size}.00')
                    self.assertEqual(t['external_receipts']['value'],f'{1350*size}.00')
                    self.assertEqual(t['owner_loans']['value'],f'{50*size}.00')
                    self.assertEqual(t['owner_contributions']['value'],f'{100*size}.00')
                    self.assertEqual(w['historical_coverage']['value'],'4.250000')
                    self.assertEqual(w['borrowed_share']['value'],'18.518519')
                self.assertEqual(len(result['exclusions']),24)
                self.assertEqual(len(result['months']),12)
                self.assertEqual(result['months'][-1]['totals']['business_flow_before_creditors']['value'],'510.00')

    def test_six_month_coverage_survives_older_gap_but_neither_unknown_scope_nor_unknown_category_is_complete(self):
        self.setup_history([self.row('income','2026-10-15',credit='100.00')])
        self.flow['coverage']={'complete':False,'missing_months':['2025-12']};self.write_inputs()
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertFalse(r['windows']['12m']['complete']);self.assertIsNone(r['windows']['12m']['totals']['external_receipts']['value'])
        self.assertTrue(r['windows']['6m']['complete']);self.assertEqual(r['windows']['6m']['totals']['external_receipts']['value'],'100.00')
        self.flow['coverage']={'complete':False};self.write_inputs();self.assertEqual(self.call()['status'],'success')
        self.assertFalse(self.result()['windows']['6m']['complete'])
        self.flow['coverage']={'complete':True};self.flow['operations'][0]['category']='other_in';self.write_inputs()
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertFalse(r['windows']['6m']['complete']);self.assertIsNone(r['windows']['6m']['borrowed_share']['value'])
        self.assertEqual(r['unresolved_operations'][0]['operation_id'],'income')

    def test_omitted_account_and_partial_period_retain_subtotal_without_complete_ratio(self):
        self.setup_history([self.row('income','2026-10-15',credit='100.00')],period={'start':'2026-05-02','end':'2026-10-31'})
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertFalse(r['windows']['6m']['complete']);self.assertEqual(r['windows']['6m']['totals']['external_receipts']['known_subtotal'],'100.00')
        self.flow['period']['start']='2025-11-01';self.write_inputs()
        self.case['financial_documents']['bank']['accounts'].append({'account':'known-but-omitted',
             'periods':[{'start':'2025-11-01','end':'2026-11-17','sources':['BANK']}]})
        self.assertEqual(self.call()['status'],'success');self.assertFalse(self.result()['windows']['6m']['complete'])
        self.assertIsNone(self.result()['windows']['6m']['historical_coverage']['value'])
        self.assertEqual(self.current()['data_status'],'limited')

    def test_zero_unknown_denominators_and_negative_business_flow(self):
        self.setup_history([self.row('expense','2026-10-15',debit='100.00',category='payroll')])
        self.assertEqual(self.call()['status'],'success');r=self.result()['windows']['6m']
        self.assertTrue(r['complete']);self.assertEqual(r['totals']['business_flow_before_creditors']['value'],'-100.00')
        self.assertIsNone(r['historical_coverage']['value']);self.assertEqual(r['historical_coverage']['reason'],'zero_denominator')
        self.assertIsNone(r['borrowed_share']['value']);self.assertEqual(r['borrowed_share']['reason'],'zero_denominator')
        self.flow['operations'].append(self.row('debt-paid','2026-10-15',debit='50.00',category='principal'));self.write_inputs()
        self.assertEqual(self.call()['status'],'success');self.assertEqual(self.result()['windows']['6m']['historical_coverage']['value'],'-2.000000')

    def test_owner_debt_payment_is_one_cash_outflow_outside_company_creditor_denominator(self):
        rows=[self.row('sales','2026-10-15',credit='100.00'),self.row('owner-paid','2026-10-16',debit='30.00',category='other_out'),
              self.row('company-paid','2026-10-17',debit='20.00',category='principal')]
        owner={'operation_id':'owner-paid','subject_id':'999999999999','date':'2026-10-16','amount':'30.00',
               'sources':['BANK'],'reason':'Company paid for owner with confirmed evidence'}
        self.setup_history(rows,owner_payments=[owner]);self.assertEqual(self.call()['status'],'success')
        t=self.result()['windows']['6m']['totals'];self.assertEqual(t['business_flow_before_creditors']['value'],'70.00')
        self.assertEqual(t['owner_debt_payments']['value'],'30.00');self.assertEqual(t['creditor_payments']['value'],'20.00')
        before=(self.work/'current/manifest.json').read_bytes();self.debt['owner_payments'][0]['amount']='31.00';self.write_inputs()
        self.assertEqual(self.call()['status'],'failed');self.assertEqual((self.work/'current/manifest.json').read_bytes(),before)

    def test_linked_settlement_and_owner_payment_cannot_override_own_transfer_or_technical_refund(self):
        self.case['financial_documents']['bank']['accounts'].append({'account':'second',
            'periods':[{'start':'2025-11-01','end':'2026-11-17','sources':['BANK']}]})
        a=self.row('own-out','2026-10-15',debit='30.00',category='own_transfer_matched',pair_id='pair',counterparty_account='second')
        b=self.row('own-in','2026-10-15',credit='30.00',category='own_transfer_matched',pair_id='pair',counterparty_account='synthetic-account',account='second')
        owner={'operation_id':'own-out','subject_id':'999999999999','date':'2026-10-15','amount':'30.00','sources':['BANK'],'reason':'Claimed owner payment'}
        self.setup_history([a,b],owner_payments=[owner]);self.flow['accounts'].append({'account':'second','owner_id':self.case['borrower']['inn']});self.write_inputs()
        failed=self.call();self.assertEqual(failed['status'],'failed');self.assertIn('собственника',failed['message'])
        self.debt['owner_payments']=[];self.debt['records'][0]['settlements']=[{'id':'s','operation_id':'own-out','date':'2026-10-15','amount':'30.00','component':'total','sources':['BANK']}];self.write_inputs()
        self.assertEqual(self.call()['status'],'failed')
        a=self.row('tech-out','2026-10-15',debit='30.00',category='other_out');b=self.row('tech-in','2026-10-15',credit='30.00',category='other_in')
        owner['operation_id']='tech-out';self.setup_history([a,b],[self.decision('tech-out','technical_refund',related_operation_id='tech-in'),self.decision('tech-in','technical_refund',related_operation_id='tech-out')],owner_payments=[owner])
        self.flow['accounts'].append({'account':'second','owner_id':self.case['borrower']['inn']});self.write_inputs()
        self.assertEqual(self.call()['status'],'failed')

    def test_confirmed_own_pairs_are_excluded_and_unmatched_documented_payment_limits_history(self):
        self.case['financial_documents']['bank']['accounts'].append({'account':'second','periods':[{'start':'2025-11-01','end':'2026-11-17','sources':['BANK']}]})
        rows=[self.row('sales','2026-10-15',credit='100.00'),
              self.row('own-out','2026-10-15',debit='500.00',category='own_transfer_matched',pair_id='pair',counterparty_account='second'),
              self.row('own-in','2026-10-15',credit='500.00',category='own_transfer_matched',pair_id='pair',counterparty_account='synthetic-account',account='second')]
        self.setup_history(rows);self.flow['accounts'].append({'account':'second','owner_id':self.case['borrower']['inn']});self.write_inputs()
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['windows']['6m']['totals']['external_receipts']['value'],'100.00');self.assertEqual(len(r['exclusions']),2)
        self.debt['records'][0]['settlements']=[{'id':'missing','operation_id':'not-present','date':'2026-10-15','amount':'50.00','component':'total','sources':['BANK']}];self.write_inputs()
        self.assertEqual(self.call()['status'],'success');r=self.result();self.assertFalse(r['windows']['6m']['complete'])
        self.assertEqual(r['unmatched_payments'][0]['code'],'settlement_operation_missing')

    def test_classification_context_and_previous_snapshots_survive_recalculation_and_errors(self):
        rows=[self.row('owner-in','2026-10-15',credit='100.00',category='own_in')]
        self.setup_history(rows,[self.decision('owner-in','owner_loan')]);self.assertEqual(self.call()['status'],'success')
        before=(self.work/'current/manifest.json').read_bytes();old=self.result()
        # No new source version or classification: identical numeric result.
        repeated=self.call();self.assertEqual(repeated['status'],'success');self.assertEqual(self.result()['windows'],old['windows'])
        previous=(self.work/'current/manifest.json').read_bytes()
        self.flow['operations'][0]['credit']='200.00';self.write_inputs();self.assertEqual(self.call()['status'],'failed')
        self.assertEqual((self.work/'current/manifest.json').read_bytes(),previous)
        self.case['steps']['historical_cashflow']['classifications'][0]['reason']='Rechecked changed bank operation';updated=self.call()
        self.assertEqual(updated['status'],'success');r=self.result();self.assertEqual(r['windows']['6m']['totals']['owner_loans']['value'],'200.00')
        self.assertTrue(r['changes']['classifications_changed']);backup=self.work/updated['backup']
        self.assertEqual(json.loads((backup/'stages/historical_cashflow.json').read_text())['windows']['6m']['totals']['owner_loans']['value'],'100.00')
        self.assertTrue((backup/'snapshots').is_dir());self.assertNotEqual(before,(self.work/'current/manifest.json').read_bytes())

    def test_existing_overlap_stage_removes_duplicate_before_history(self):
        rows=[self.row('sale','2026-10-15',credit='100.00',load_id='L1',source_row='2')]
        duplicate=deepcopy(rows[0]);duplicate.update(id='duplicate',load_id='L2');rows.append(duplicate)
        self.setup_history(rows)
        sha=hashlib.sha256((self.base/'BANK.txt').read_bytes()).hexdigest()
        self.case['steps']['cashflow']['overlaps']={'loads':[{'id':uid,'source':'BANK','sha256':sha} for uid in ['L1','L2']], 'decisions':[]}
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['windows']['6m']['totals']['external_receipts']['value'],'100.00')
        self.assertEqual(len(r['classified_operations']),1);self.assertEqual(len(r['duplicate_lineage'][0]['appearances']),2)

    def test_known_bank_identity_repeat_requires_overlap_stage_and_preserves_previous(self):
        original=self.row('sale','2026-10-15',credit='100.00',load_id='L1',source_row='2',bank_operation_id='BANK-ID-1')
        self.setup_history([original]);self.assertEqual(self.call()['status'],'success')
        previous=(self.work/'current/manifest.json').read_bytes()
        repeated=deepcopy(original);repeated.update(id='sale-copy',load_id='L2',source_row='3')
        self.flow['operations'].append(repeated);self.write_inputs()
        rejected=self.call();self.assertEqual(rejected['status'],'failed')
        self.assertEqual(rejected['stage'],'historical_cashflow');self.assertIn('cashflow.overlaps',rejected['message'])
        self.assertEqual((self.work/'current/manifest.json').read_bytes(),previous)
        sha=hashlib.sha256((self.base/'BANK.txt').read_bytes()).hexdigest()
        self.case['steps']['cashflow']['overlaps']={'loads':[{'id':uid,'source':'BANK','sha256':sha} for uid in ['L1','L2']], 'decisions':[]}
        self.assertEqual(self.call()['status'],'success');result=self.result()
        self.assertEqual(result['windows']['6m']['totals']['external_receipts']['value'],'100.00')
        self.assertEqual(len(result['classified_operations']),1)
        self.assertEqual(len(result['duplicate_lineage'][0]['appearances']),2)

    def test_known_source_row_repeat_requires_overlap_but_distinct_bank_payments_are_not_guessed_duplicates(self):
        original=self.row('sale','2026-10-15',credit='100.00',load_id='L1',source_row='2')
        repeated=deepcopy(original);repeated.update(id='sale-copy',load_id='L2')
        self.setup_history([original,repeated]);self.assertEqual(self.call()['status'],'failed')
        # Equal commercial data can describe two real payments: identity is different.
        original['bank_operation_id']='PAYMENT-1';repeated.update(source_row='3',bank_operation_id='PAYMENT-2')
        self.flow['operations']=[original,repeated];self.write_inputs()
        self.assertEqual(self.call()['status'],'success')
        self.assertEqual(self.result()['windows']['6m']['totals']['external_receipts']['value'],'200.00')

    def split_execution(self, *, include_total=False):
        row=self.row('paid','2026-10-15',debit='100.00',category='debt_payment_unsplit')
        parts=[{'id':name,'operation_id':'paid','date':'2026-10-15','amount':value,
                'component':component,'sources':['BANK']} for name,value,component in
               [('paid-principal','80.00','principal'),('paid-interest','20.00','interest')]]
        if include_total:parts.append({'id':'paid-total','operation_id':'paid','date':'2026-10-15',
                    'amount':'100.00','component':'total','sources':['REVIEW']})
        self.setup_history([row],records=[self.contract('A',settlements=parts)])

    def test_one_bank_debit_accepts_split_principal_interest_and_repeated_evidence_once(self):
        self.split_execution();self.assertEqual(self.call()['status'],'success')
        result=self.result();self.assertEqual(result['windows']['6m']['totals']['creditor_payments']['value'],'100.00')
        registered=json.loads((self.work/'current/stages/debt_register.json').read_text())
        self.assertEqual({p['component']:p['amount'] for p in registered['contracts'][0]['settlements']},
                         {'principal':'80.00','interest':'20.00'})
        repeated=deepcopy(self.debt['records'][0]);repeated['id']='second-document-record';repeated['sources']=['REVIEW']
        for payment in repeated['settlements']:
            payment['id']+='-second';payment['sources']=['REVIEW']
        self.debt['records'].append(repeated);self.write_inputs();self.assertEqual(self.call()['status'],'success')
        payments=json.loads((self.work/'current/stages/debt_register.json').read_text())['contracts'][0]['settlements']
        self.assertEqual(len(payments),2)
        self.assertTrue(all(p['sources']==['BANK','REVIEW'] and len(p['settlement_ids'])==2 for p in payments))
        total=self.result()['windows']['6m']['totals']['creditor_payments']
        self.assertEqual(total['value'],'100.00');self.assertEqual(total['operation_ids'],['paid'])
        self.assertEqual(len(total['terms']),1)

    def test_total_and_breakdown_are_one_execution_and_conflicting_distributions_retain_current(self):
        self.split_execution(include_total=True);self.assertEqual(self.call()['status'],'success')
        payments=json.loads((self.work/'current/stages/debt_register.json').read_text())['contracts'][0]['settlements']
        self.assertEqual(len(payments),1);self.assertEqual(payments[0]['component'],'total')
        self.assertEqual(payments[0]['amount'],'100.00');self.assertTrue(payments[0]['breakdown_complete'])
        self.assertEqual({p['component']:p['amount'] for p in payments[0]['components']}, {'principal':'80.00','interest':'20.00'})
        self.assertEqual(self.result()['windows']['6m']['totals']['creditor_payments']['value'],'100.00')
        previous=(self.work/'current/manifest.json').read_bytes()
        alternative=deepcopy(self.debt['records'][0]);alternative['id']='other-allocation'
        alternative['settlements'][0]['amount']='90.00';alternative['settlements'][1]['amount']='10.00'
        self.debt['records'].append(alternative);self.write_inputs()
        rejected=self.call();self.assertEqual(rejected['status'],'failed');self.assertEqual(rejected['stage'],'debt_register')
        self.assertEqual((self.work/'current/manifest.json').read_bytes(),previous)
        attempt=json.loads((self.work/rejected['attempt_dir']/'stages/debt_register.json').read_text())
        self.assertIn('conflicting_settlement',[i['code'] for i in attempt['issues']])
        self.debt['records'].pop();self.debt['records'][0]['settlements'][0]['amount']='90.00';self.write_inputs()
        self.assertEqual(self.call()['status'],'failed');self.assertEqual((self.work/'current/manifest.json').read_bytes(),previous)
        self.debt['records'][0]['settlements'][0]['amount']='80.00'
        self.debt['records'][0]['settlements'].pop(1);self.write_inputs();self.assertEqual(self.call()['status'],'success')
        payment=json.loads((self.work/'current/stages/debt_register.json').read_text())['contracts'][0]['settlements'][0]
        self.assertFalse(payment['breakdown_complete']);self.assertEqual(payment['unallocated_amount'],'20.00')
        self.assertEqual(self.result()['windows']['6m']['totals']['creditor_payments']['value'],'100.00')
