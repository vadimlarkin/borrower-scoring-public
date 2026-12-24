"""Coverage through the public runner; synthetic inputs and independent expected sums."""
from copy import deepcopy
from datetime import date
import hashlib
import json
import unittest
import test_historical_cashflow as history_tests
import test_financial_intake as intake_tests


@unittest.skipUnless(intake_tests.HAS_PDF, 'Financial runner dependencies unavailable')
class CoverageTests(unittest.TestCase):
    setUp=intake_tests.FinancialIntakeTests.setUp
    tearDown=intake_tests.FinancialIntakeTests.tearDown
    call=intake_tests.FinancialIntakeTests.call
    row=history_tests.HistoricalCashflowTests.row
    contract=history_tests.HistoricalCashflowTests.contract
    setup_history=history_tests.HistoricalCashflowTests.setup_history
    write_inputs=history_tests.HistoricalCashflowTests.write_inputs
    write=history_tests.HistoricalCashflowTests.write

    def fixture(self,flow='600000.00',opening='600000.00',loan='3000000.00',*,timing='interval_start'):
        rows=[]
        for m in ['2025-11','2025-12']+['2026-'+str(i).zfill(2) for i in range(1,11)]:
            rows.append(self.row(m,m+'-15',credit=flow if not flow.startswith('-') else '0.00',
                                 debit=flow[1:] if flow.startswith('-') else '0.00',
                                 category='revenue' if not flow.startswith('-') else 'payroll'))
        if flow in {'0.00','0'}:rows=[]
        record=self.contract('D',amounts={'principal':None,'interest':None,'fees':None,'total':None,'overdue':None},
            monthly_payment={'amount':'300000.00','frequency':'monthly','as_of':'2026-11-16','sources':['BANK']},
            payments=[{'id':'extra','date':'2026-12-17','amount':'1500000.00','treatment':'additional','sources':['REVIEW']}])
        self.setup_history(rows,records=[record]);self.case['steps']['obligation_calendar']={}
        self.case['steps']['coverage']={'review_id':'v1','reviewed_by':'Synthetic analyst',
            'opening':{'as_of':'2026-11-17','accounts':[{'account':'synthetic-account','amount':opening,'sources':['BANK']}],
                'restrictions':[],'restrictions_complete':True,'reason':'Reviewed current bank balances and availability',
                'sources':['BANK','REVIEW'],'advances_review':{'complete':True,'reason':'No unallocated advances in evidence','sources':['REVIEW']}},
            'trend_review':{'reason':'Reviewed all twelve months for seasonal and one-off movements','sources':['BANK','REVIEW'],'one_offs':[]},
            'timing':{'basis':timing,'reason':'Explicit scenario timing based on reviewed observed cycles','sources':['REVIEW']},
            'business_costs':[],'proposed_loan':{'amount':loan,'sources':['REVIEW'] if loan is not None else []},'excluded_inflows':[]}
        self.write_inputs()

    def result(self,where=None):return json.loads(((where or self.work/'current')/'stages/coverage.json').read_text())
    def revise(self):self.case['steps']['coverage']['review_id']+='x'
    def cost(self,uid,value='100.00',included=False,date='2026-11-30'):
        return {'id':uid,'amount':value,'date':date,'included_in_trend':included,'kind':'business','reason':'Reviewed necessary business cost','sources':['REVIEW']}
    def reserve(self,uid,purpose,value,**link):
        return {'id':uid,'account':'synthetic-account','purpose':purpose,'amount':value,'reason':'Confirmed use restriction','sources':['REVIEW'],**link}

    def test_independent_spec_example_for_company_ip_and_accounting_ip(self):
        for mode,inn in [('corporate','1234567890'),('ip','123456789012'),('corporate','123456789012')]:
            self.case['mode']=mode;self.case['borrower']['inn']=inn;self.work=self.base/('work-'+mode+inn)
            self.case['financial_documents']['credit_reports'][0]['subject_inn']=inn
            if mode=='ip':self.case['financial_documents'].pop('annual_statements',None)
            else:self.case['financial_documents']['annual_statements']={'last_available_year':2025,'years':[{'year':y,'sources':['ANNUAL']} for y in [2024,2025]]}
            self.fixture();self.assertEqual(self.call()['status'],'success');r=self.result()
            self.assertEqual(r['resources']['value'],'4200000.00');self.assertEqual(r['payments']['scenario_value'],'3300000.00')
            self.assertEqual(r['coverage_ratio']['scenario_value'],'1.272727');self.assertIsNone(r['coverage_ratio']['value'])
            for key in ['max_monthly_deficit','max_dated_deficit']:
                self.assertEqual(r[key]['scenario_value'],'300000.00');self.assertEqual(r[key]['month_index'],2)
            self.assertEqual(r['relative_deficit']['scenario_value'],'10.000000');self.assertFalse(r['complete']);self.assertTrue(r['scenario_complete'])
            self.assertTrue(r['coverage_ratio']['calculated']);self.assertTrue(r['coverage_ratio']['conservative'])
            self.assertIn('не доказывает',r['interpretation'])

    def test_late_receipt_does_not_cover_earlier_documented_payment(self):
        self.fixture(flow='600000.00',opening='0.00',timing='interval_end')
        self.debt['records'][0]['payment_schedule']={'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],
            'payments':[{'id':'early','date':'2026-11-20','amount':'500000.00','sources':['REVIEW']}]}
        self.write_inputs();self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertTrue(r['complete']);self.assertEqual(r['max_monthly_deficit']['value'],'0.00')
        self.assertEqual(r['max_dated_deficit']['value'],'500000.00');self.assertEqual(r['max_dated_deficit']['date'],'2026-11-20')
        self.assertEqual(r['relative_deficit']['value'],'16.666667');self.assertEqual(r['coverage_ratio']['value'],'7.200000')

    def test_negative_flow_deficit_over_loan_unknown_and_zero_denominators(self):
        self.fixture(flow='-600000.00',opening='0.00',loan='1000000.00');self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['max_dated_deficit']['scenario_value'],'6900000.00');self.assertEqual(r['relative_deficit']['scenario_value'],'690.000000')
        self.case['steps']['coverage']['proposed_loan']={'amount':None,'sources':[]};self.revise();self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['max_dated_deficit']['scenario_value'],'6900000.00');self.assertIsNone(r['relative_deficit']['scenario_value']);self.assertEqual(r['relative_deficit']['reason'],'unknown_proposed_loan')
        self.case['steps']['coverage']['proposed_loan']={'amount':'0.00','sources':['REVIEW']};self.revise();self.assertEqual(self.call()['status'],'success');self.assertEqual(self.result()['relative_deficit']['reason'],'zero_denominator')
        self.debt['records'][0]['payment_schedule']={'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],'payments':[]};self.write_inputs();self.revise()
        self.assertEqual(self.call()['status'],'success');r=self.result();self.assertEqual(r['payments']['value'],'0.00');self.assertIsNone(r['coverage_ratio']['value']);self.assertEqual(r['coverage_ratio']['reason'],'zero_denominator')

    def test_new_loan_and_unconfirmed_future_receipts_never_improve_resources(self):
        self.fixture();self.assertEqual(self.call()['status'],'success');old=self.result()
        cfg=self.case['steps']['coverage'];cfg['proposed_loan']['amount']='6000000.00'
        cfg['excluded_inflows']=[{'id':kind,'kind':kind,'date':'2026-12-01','amount':'99999999.00','reason':'Excluded from existing-obligation coverage','sources':['REVIEW']} for kind in ['proposed_loan','new_borrowing','unconfirmed_sale','unconfirmed_owner_contribution']]
        self.revise();self.assertEqual(self.call()['status'],'success');new=self.result()
        for key in ['resources','payments','coverage_ratio','max_dated_deficit']:self.assertEqual(old[key],new[key])
        self.assertEqual(new['relative_deficit']['scenario_value'],'5.000000');self.assertEqual(len(new['excluded_inflows']),4)

    def test_restrictions_advances_and_reserves_are_applied_once(self):
        self.fixture(flow='0.00',opening='1000.00',loan='1000.00')
        self.debt['records'][0]['payment_schedule']={'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],'payments':[{'id':'pay','date':'2026-12-01','amount':'200.00','sources':['REVIEW']}]}
        cfg=self.case['steps']['coverage'];cfg['business_costs']=[self.cost('work','100.00')]
        cfg['opening']['restrictions']=[self.reserve('blocked','unavailable','300.00'),self.reserve('work-r','business_cost','100.00',cost_id='work'),self.reserve('pay-r','legacy_payment','200.00',event_id='D:pay')]
        self.write_inputs();self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['opening']['unrestricted']['value'],'400.00');self.assertEqual(r['opening']['available_for_legacy']['value'],'600.00')
        self.assertEqual(r['business_cost_events'][0]['amount'],'0.00');self.assertEqual(r['resources']['value'],'600.00');self.assertEqual(r['coverage_ratio']['value'],'3.000000')
        self.assertEqual(r['dated_balances'][-1]['closing_balance'],'400.00')
        cfg['opening']['advances_review']['complete']=False;self.revise();self.assertEqual(self.call()['status'],'success');r=self.result();self.assertFalse(r['scenario_complete']);self.assertIsNone(r['resources']['value'])
        self.assertIn('advances_unreviewed',[x['code'] for x in r['limitations']])

    def test_earmarked_future_money_cannot_cover_another_earlier_payment(self):
        self.fixture(flow='0.00',opening='1000.00')
        self.debt['records'][0]['payment_schedule']={'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],'payments':[{'id':'early','date':'2026-11-20','amount':'500.00','sources':['REVIEW']},{'id':'late','date':'2026-12-01','amount':'1000.00','sources':['REVIEW']}]}
        self.case['steps']['coverage']['opening']['restrictions']=[self.reserve('earmarked','legacy_payment','1000.00',event_id='D:late')]
        self.write_inputs();self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['max_dated_deficit']['value'],'500.00');self.assertEqual(r['max_dated_deficit']['date'],'2026-11-20')
        self.assertEqual(r['opening']['available_for_legacy']['value'],'1000.00')

    def test_no_double_reserve_and_cost_already_in_trend_cannot_be_deducted_again(self):
        self.fixture(flow='100.00',opening='1000.00');self.assertEqual(self.call()['status'],'success');old=(self.work/'current/stages/coverage.json').read_bytes()
        cfg=self.case['steps']['coverage'];cfg['business_costs']=[self.cost('work','100.00')]
        cfg['opening']['restrictions']=[self.reserve('a','business_cost','80.00',cost_id='work'),self.reserve('b','business_cost','30.00',cost_id='work')]
        self.revise();self.assertEqual(self.call()['status'],'failed');self.assertEqual((self.work/'current/stages/coverage.json').read_bytes(),old)
        cfg['opening']['restrictions']=[self.reserve('a','business_cost','100.00',cost_id='work')];cfg['business_costs'][0]['included_in_trend']=True
        self.revise();self.assertEqual(self.call()['status'],'failed')
        cfg['opening']['restrictions']=[];self.revise();self.assertEqual(self.call()['status'],'success');self.assertEqual(self.result()['resources']['value'],'1600.00')

    def test_one_off_removed_from_forecast_only_and_twelve_month_check_preserved(self):
        self.fixture(flow='100.00');self.flow['operations'][-1]['credit']='700.00';self.write_inputs()
        self.case['steps']['coverage']['trend_review']['one_offs']=[{'operation_id':'2026-10','reason':'Documented non-recurring receipt','sources':['REVIEW']}]
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['trend']['last_six_month_total']['value'],'500.00');self.assertEqual(r['trend']['monthly_mean'],'83.333333')
        self.assertEqual(sum(__import__('decimal').Decimal(x['amount']) for x in r['forecast']),__import__('decimal').Decimal('500.00'))
        history=json.loads((self.work/'current/stages/historical_cashflow.json').read_text());self.assertEqual(history['windows']['6m']['totals']['business_flow_before_creditors']['value'],'1200.00')
        self.assertEqual(r['trend']['months'][-1]['original']['value'],'700.00');self.assertEqual(r['trend']['months'][-1]['value'],'0.00')

    def vb_test_01(self):
        self.fixture(flow='1600000.00', opening='1200000.00', timing='interval_end')
        today = '2026-11-19'
        self.case.update(case_id='VB-TEST-01-synthetic', assessment_date=today)
        self.case['financial_documents']['changes_review']['reviewed_on'] = today
        for report in self.case['financial_documents']['credit_reports']:
            report['issued_on'] = '2026-11-14'
        self.case['financial_documents']['bank']['accounts'][0]['periods'][0]['end'] = today
        self.debt['report_date'] = today
        for receipt in list(self.flow['operations']):
            month = receipt['date'][:7]
            self.flow['operations'].extend([
                self.row('material-'+month, month+'-17', debit='1450000.00', category='suppliers'),
                self.row('tax-'+month, month+'-22', debit='125000.00', category='taxes'),
            ])
        self.flow['operations'].append(self.row('equipment', '2026-08-26', debit='6000000.00', category='suppliers'))
        records = []
        for contract, balance, due in [('K-01', '4120000.00', '4360000.00'), ('Z-02', '2060000.00', '2180000.00')]:
            record = self.contract(contract, amounts={'total': balance})
            record['payment_schedule'] = {'complete': True, 'as_of': today, 'sources': ['REVIEW'],
                'payments': [{'id': 'term', 'date': '2027-02-25', 'amount': due, 'sources': ['REVIEW']}]}
            records.append(record)
        self.debt['records'] = records
        self.write_inputs()
        cfg = self.case['steps']['coverage']
        cfg['opening']['as_of'] = today
        cfg['trend_review']['one_offs'] = [
            {'operation_id': 'equipment', 'reason': 'Однократная оплата техники ОБ-01.', 'sources': ['REVIEW']},
        ]
        cfg['borrower_budget'] = {
            'scope_complete': True, 'reason': 'Бюджет исполнения договоров Т-11 и Т-12 на шесть месяцев.',
            'sources': ['REVIEW'],
            'events': [{'id': f'month-{i}', 'date': d, 'receipts': '400000.00',
                        'operating_expenses': '250000.00', 'sources': ['REVIEW']}
                       for i, d in enumerate(['2026-12-15'] + [f'2027-{m:02d}-15' for m in range(1, 6)], 1)],
        }
        return cfg

    def test_vb_test_01_partial_exclusion_does_not_replace_history_or_borrower_budget(self):
        cfg = self.vb_test_01()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        before = self.result()
        self.assertEqual(before['trend']['last_six_month_total']['value'], '150000.00')
        self.assertEqual(before['max_dated_deficit']['value'], '5265000.00')
        self.assertEqual(before['max_dated_deficit']['date'], '2027-02-25')
        budget = before['borrower_budget']
        self.assertEqual(budget['max_dated_deficit']['value'], '4890000.00')
        self.assertEqual(budget['max_dated_deficit']['date'], '2027-02-25')
        self.assertEqual(budget['operating_events'][0]['amount'], '150000.00')
        historical = json.loads((self.work/'current/stages/historical_cashflow.json').read_text())
        historical.pop('changes')

        cfg['trend_review']['one_offs'].append({
            'operation_id': 'material-2026-10', 'amount': '1000000.00',
            'reason': 'Акт П-01 подтверждает часть смешанного платежа за подготовку.', 'sources': ['REVIEW'],
        })
        self.revise()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        after = self.result()
        self.assertEqual(after['trend']['last_six_month_total']['value'], '1150000.00')
        self.assertEqual(after['max_dated_deficit']['value'], '4765000.00')
        self.assertEqual(after['max_dated_deficit']['date'], '2027-02-25')
        self.assertEqual(after['borrower_budget'], budget)
        recalculated = json.loads((self.work/'current/stages/historical_cashflow.json').read_text())
        recalculated.pop('changes')
        self.assertEqual(recalculated, historical)
        october = after['trend']['months'][-1]
        self.assertEqual(october['one_off_adjustments'], [{
            'operation_id': 'material-2026-10', 'side': 'debit', 'sign': -1,
            'original_amount': '1450000.00', 'excluded_amount': '1000000.00', 'remaining_amount': '450000.00',
            'sources': ['REVIEW'],
        }])

        self.flow['coverage'] = {'complete': False, 'missing_months': ['2026-09']}
        self.write_inputs()
        self.revise()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        self.assertIsNone(self.result()['max_dated_deficit']['value'])
        self.assertEqual(self.result()['borrower_budget'], budget)

    def test_partial_one_off_requires_documented_amount_without_duplicate_or_overdraw(self):
        cfg = self.vb_test_01()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        previous = (self.work/'current/stages/coverage.json').read_bytes()
        equipment = cfg['trend_review']['one_offs'][0]
        approved = {'operation_id': 'material-2026-10', 'amount': '1000000.00',
                    'reason': 'Состав платежа подтверждён актом П-01.', 'sources': ['REVIEW']}
        for entries in [
            [dict(approved, amount='1450000.01')], [dict(approved, amount='0.00')],
            [dict(approved, sources=[])],
            [approved, dict(approved, amount='10.00')], [approved, dict(approved, amount='150000.00')],
        ]:
            with self.subTest(entries=entries):
                cfg['trend_review']['one_offs'] = [equipment, *entries]
                self.revise()
                result = self.call()
                self.assertEqual(result['status'], 'failed', result)
                self.assertEqual(result['stage'], 'coverage')
                self.assertIn('one_off', result['message'])
                self.assertEqual((self.work/'current/stages/coverage.json').read_bytes(), previous)

    def test_unconfirmed_split_does_not_reduce_expense(self):
        cfg = self.vb_test_01()
        cfg['trend_review']['one_offs'].append({
            'operation_id': 'material-2026-10', 'amount': None,
            'reason': 'Часть расхода требует сверки с актом.', 'sources': ['REVIEW'],
        })
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        coverage = self.result()
        self.assertEqual(coverage['max_dated_deficit']['value'], '5265000.00')
        self.assertIsNone(coverage['trend']['one_offs'][1]['amount'])
        self.assertEqual(coverage['trend']['months'][-1]['one_off_adjustments'], [])

    def test_incomplete_borrower_budget_leaves_historical_forecast_available(self):
        cfg = self.vb_test_01()
        cfg['borrower_budget']['events'][0]['operating_expenses'] = None
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        coverage = self.result()
        self.assertEqual(coverage['max_dated_deficit']['value'], '5265000.00')
        budget = coverage['borrower_budget']
        self.assertIsNone(budget['operating_events'][0]['amount'])
        self.assertIsNone(budget['operating_flow']['value'])
        self.assertEqual(budget['operating_flow']['period'], {'start': '2026-12-15', 'end': '2027-05-15'})
        self.assertIsNone(budget['max_dated_deficit']['value'])
        self.assertIsNone(budget['max_dated_deficit']['scenario_value'])

    def test_partial_six_or_twelve_months_unknown_calendar_and_unknown_cost(self):
        self.fixture();self.flow['coverage']={'complete':False,'missing_months':['2025-12']};self.write_inputs()
        self.assertEqual(self.call()['status'],'success');r=self.result();self.assertTrue(r['scenario_complete']);self.assertFalse(r['complete']);self.assertFalse(r['trend']['seasonality_scope_complete'])
        self.flow['coverage']={'complete':False,'missing_months':['2026-10']};self.write_inputs();self.revise()
        self.assertEqual(self.call()['status'],'success');r=self.result();self.assertFalse(r['scenario_complete']);self.assertIsNone(r['max_dated_deficit']['scenario_value'])
        self.flow['coverage']={'complete':True};self.debt['records'][0].pop('monthly_payment');self.debt['records'][0]['payments']=[];self.write_inputs();self.revise()
        self.assertEqual(self.call()['status'],'success');r=self.result();self.assertIsNone(r['payments']['scenario_value']);self.assertIsNone(r['coverage_ratio']['scenario_value'])
        self.debt['records'][0]['monthly_payment']={'amount':'300000.00','frequency':'monthly','as_of':'2026-11-16','sources':['BANK']};self.write_inputs()
        self.case['steps']['coverage']['business_costs']=[self.cost('missing',None)];self.revise()
        self.assertEqual(self.call()['status'],'success');self.assertIsNone(self.result()['resources']['value'])

    def test_public_recalculation_retains_old_inputs_and_requires_review_of_changed_basis(self):
        self.fixture();first=self.call();self.assertEqual(first['status'],'success');old=(self.work/'current/stages/coverage.json').read_bytes();manifest=(self.work/'current/manifest.json').read_bytes()
        self.assertEqual(self.call()['status'],'success');self.assertEqual(self.result()['max_dated_deficit']['scenario_value'],'300000.00')
        stable_manifest=(self.work/'current/manifest.json').read_bytes()
        self.case['steps']['coverage']['opening']['accounts'][0]['amount']='900000.00'
        self.assertEqual(self.call()['status'],'failed');self.assertEqual((self.work/'current/manifest.json').read_bytes(),stable_manifest)
        self.revise();changed=self.call();self.assertEqual(changed['status'],'success');self.assertEqual(self.result()['max_dated_deficit']['scenario_value'],'0.00')
        backups=list((self.work/'backups').iterdir());self.assertTrue(any((x/'stages/coverage.json').read_bytes()==old for x in backups))
        previous=json.loads(manifest)
        self.assertTrue(all((x/'snapshots').is_dir() for x in backups));self.assertIn('calculate_coverage.py',previous['tools']['scripts'])

    def test_scope_uses_targeted_financial_evidence_and_rejects_change(self):
        for source in self.sources:
            source.pop('sha256')
        for sid in ('ACT', 'BUDGET', 'BANK_PERIOD', 'SCHEDULE'):
            path = self.base/(sid+'.txt')
            path.write_text('Synthetic evidence '+sid)
            self.sources.append({'id': sid, 'file': path.name, 'locator': 'page 1'})
        cfg = self.vb_test_01()
        cfg['trend_review']['one_offs'].append({
            'operation_id': 'material-2026-10', 'amount': '1000000.00',
            'reason': 'Документальная разбивка.', 'sources': ['ACT'],
        })
        cfg['borrower_budget']['sources'] = ['BUDGET']
        for record in self.debt['records']:
            record['payment_schedule']['sources'] = ['SCHEDULE']
        self.case['financial_documents']['bank']['accounts'][0]['periods'][0]['sources'] = ['BANK_PERIOD']
        self.write_inputs()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        before = (self.work/'current/stages/coverage.json').read_bytes()
        book = self.result()
        self.assertTrue({'BANK_PERIOD', 'ACT', 'BUDGET', 'SCHEDULE', 'BKI'} <= set(book['review_source_versions']))
        for sid in ('ACT', 'BUDGET', 'BKI', 'BANK_PERIOD', 'SCHEDULE'):
            with self.subTest(source=sid):
                path = self.base/(sid+'.txt')
                contents = path.read_bytes()
                path.write_bytes(contents + b' changed')
                result = self.call()
                self.assertEqual(result['status'], 'failed', result)
                self.assertEqual(result['stage'], 'coverage')
                self.assertIn('review_id', result['message'])
                self.assertEqual((self.work/'current/stages/coverage.json').read_bytes(), before)
                self.assertIsNotNone(self.current_run_version(sid, contents))
                path.write_bytes(contents)

        raw_flow, raw_debt, original = deepcopy(self.flow), deepcopy(self.debt), deepcopy(cfg)
        for change in ('operation', 'calendar', 'restriction'):
            with self.subTest(change=change):
                self.flow, self.debt = deepcopy(raw_flow), deepcopy(raw_debt)
                settings = deepcopy(original)
                self.case['steps']['coverage'] = settings
                if change == 'operation':
                    self.flow['operations'][0]['purpose'] = 'A newly reviewed bank purpose'
                elif change == 'calendar':
                    self.debt['records'][0]['payment_schedule']['payments'][0]['date'] = '2027-02-26'
                else:
                    settings['opening']['restrictions'] = [self.reserve('retained', 'unavailable', '50.00')]
                self.write_inputs()
                result = self.call()
                self.assertEqual(result['status'], 'failed', result)
                self.assertEqual(result['stage'], 'coverage')
                self.assertIn('review_id', result['message'])
                self.assertEqual((self.work/'current/stages/coverage.json').read_bytes(), before)

    def current_run_version(self, sid, expected):
        manifest = json.loads((self.work/'current/manifest.json').read_text())
        return next((record for record in manifest['inputs'] if
                     record['path'].endswith('/'+sid+'.txt') and
                     (self.work/'current'/record['snapshot']).read_bytes() == expected), None)

    def test_legacy_scope_is_reconstructed_before_retaining_a_review(self):
        for source in self.sources:
            source.pop('sha256')
        self.fixture()
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        current = self.work/'current'
        cal_path = current/'stages/obligation_calendar.json'
        hist_path = current/'stages/historical_cashflow.json'
        history = json.loads(hist_path.read_text())
        calendar = json.loads(cal_path.read_text())
        scenario = self.result()
        scenario.pop('review_context_version')
        scenario.pop('review_source_versions')
        old_context = {'config': self.case['steps']['coverage'],
                       'history': {k: history[k] for k in ('months', 'source_versions', 'classified_operations')},
                       'calendar': calendar}
        scenario['review_context_sha256'] = hashlib.sha256(json.dumps(
            old_context, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        stage_path = current/'stages/coverage.json'
        stage_path.write_text(json.dumps(scenario))
        previous = stage_path.read_bytes()
        manifest_path = current/'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['artifacts']['stages/coverage.json'] = hashlib.sha256(previous).hexdigest()
        manifest_path.write_text(json.dumps(manifest))

        bki = self.base/'BKI.txt'
        old_bki = bki.read_bytes()
        bki.write_bytes(old_bki+b' changed')
        result = self.call()
        self.assertEqual(result['status'], 'failed', result)
        self.assertEqual(result['stage'], 'coverage')
        self.assertIn('review_id', result['message'])
        self.assertEqual(stage_path.read_bytes(), previous)
        bki.write_bytes(old_bki)

        snapshot = current/manifest['inputs'][0]['snapshot']
        saved_case = snapshot.read_bytes()
        snapshot.write_bytes(saved_case+b' ')
        result = self.call()
        self.assertEqual(result['status'], 'failed', result)
        self.assertIn('целостность', result['message'])
        self.assertEqual(stage_path.read_bytes(), previous)
        snapshot.write_bytes(saved_case)

        unused = self.base/'appraisal-scheme.txt'
        unused.write_text('Only property analysis uses this fixture')
        self.sources.append({'id': 'PROPERTY_SCHEME', 'file': unused.name, 'locator': 'page 1'})
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        self.assertEqual(self.result()['review_context_version'], 2)
        self.assertTrue(self.result()['changes']['review_context_migrated'])
        self.assertFalse(self.result()['changes']['inputs_changed'])
        self.assertNotIn('PROPERTY_SCHEME', self.result()['review_source_versions'])
        self.assertEqual((self.work/result['backup']/'stages/coverage.json').read_bytes(), previous)

    def test_gate_sources_dates_account_scope_and_dependencies_are_preserved(self):
        self.fixture();self.case['financial_documents']['credit_reports']=[];self.assertEqual(self.call()['status'],'stopped');self.assertFalse((self.work/'current').exists())
        self.case['financial_documents']['credit_reports']=[{'bureau':'ОКБ','subject_inn':self.case['borrower']['inn'],'issued_on':'2026-11-17',
            'status':'history','sources':['BKI']}]
        self.case['steps']['coverage']['opening']['accounts'][0]['account']='unreviewed-account'
        self.assertEqual(self.call()['status'],'success');self.assertFalse(self.result()['scenario_complete'])
        self.case['steps']['coverage']['opening']['as_of']='2026-11-16';self.revise();self.assertEqual(self.call()['status'],'failed')
        self.case['steps']['coverage']['opening']['as_of']='2026-11-17';self.case['steps']['coverage']['timing']['sources']=['foreign'];self.revise();self.assertEqual(self.call()['status'],'failed')
        self.case['steps'].pop('historical_cashflow');self.assertEqual(self.call()['status'],'failed')

    def test_future_cost_already_in_calendar_is_not_debited_again(self):
        self.fixture(flow='100.00',opening='0.00')
        self.debt['records'][0]['payment_schedule']={'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],
            'payments':[{'id':'tax-arrears','date':'2026-11-30','amount':'200.00','sources':['REVIEW']}]}
        cfg=self.case['steps']['coverage'];cfg['business_costs']=[{**self.cost('tax-payment','200.00'),
            'kind':'legacy_obligation','calendar_event_id':'D:tax-arrears'}]
        self.write_inputs();self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['resources']['value'],'600.00');self.assertEqual(r['payments']['value'],'200.00')
        self.assertEqual(r['business_cost_events'],[]);self.assertEqual(r['coverage_ratio']['value'],'3.000000')
        cfg['business_costs'][0]['amount']='201.00';self.revise();self.assertEqual(self.call()['status'],'failed')
        cfg['business_costs'][0].pop('calendar_event_id');cfg['business_costs'][0]['kind']='unresolved';self.revise()
        self.assertEqual(self.call()['status'],'success');r=self.result();self.assertFalse(r['scenario_complete']);self.assertIsNone(r['coverage_ratio']['scenario_value'])

    def test_unknown_restriction_and_cost_date_remain_explicit_partial_results(self):
        self.fixture()
        cfg=self.case['steps']['coverage'];cfg['opening']['restrictions']=[self.reserve('unknown','unavailable',None)]
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertFalse(r['scenario_complete']);self.assertIsNone(r['opening']['available_for_legacy']['value'])
        self.assertIsNone(r['opening']['restrictions'][0]['amount']);self.assertTrue(all(x['closing_balance'] is None for x in r['dated_balances']))
        cfg['opening']['restrictions']=[];cfg['business_costs']=[self.cost('unknown-date','100.00',date=None)];self.revise()
        self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertFalse(r['scenario_complete']);self.assertIsNone(r['max_dated_deficit']['scenario_value'])
        self.assertIn('necessary_cost_date_unknown',[x['code'] for x in r['limitations']])
        cfg['business_costs'][0]['included_in_trend']=True;self.revise()
        self.assertEqual(self.call()['status'],'success');self.assertTrue(self.result()['scenario_complete'])
        self.assertEqual(self.result()['resources']['value'],'4200000.00')

    def test_selected_new_loan_schedule_must_agree_on_denominator_without_changing_horizon(self):
        self.fixture()
        terms={'schema_version':'local-loan-schedule-1.0','currency':'RUB','issue_date':'2026-11-17',
            'amount':'3000000.00','term_months':'3',
            'rate':{'fixed':True,'meaning':'borrower_nominal_annual_percent','value':'0'},
            'accrual':{'interest_type':'simple','day_count':'actual_365_fixed','issue_day':'exclude','repayment_day':'include'},
            'repayments':[{'date':'2027-02-17','amount':'3000000.00'}],'interest_payment_dates':[],'fees':[],
            'rounding':{'mode':'half_up','interest_stage':'payment'},
            'first_12_months':{'end':'2027-11-17','include_issue_day':False,'include_end_day':True,'cash_include_issue_day':True,'cash_include_end_day':False},
            'sources':[{'id':'TERMS','file':'REVIEW.txt','locator':'page 1'}],'terms_sources':['TERMS']}
        self.write('loan.json',terms);self.case['steps']['loan_schedule']='loan.json'
        self.assertEqual(self.call()['status'],'success');first=self.result()
        terms['term_months']='18';terms['repayments'][0]['date']='2028-05-17';self.write('loan.json',terms)
        self.assertEqual(self.call()['status'],'success');second=self.result()
        self.assertEqual(first['horizon'],second['horizon']);self.assertEqual(first['coverage_ratio'],second['coverage_ratio'])
        terms['amount']='3000001.00';self.write('loan.json',terms)
        stable=(self.work/'current/manifest.json').read_bytes()
        self.assertEqual(self.call()['status'],'failed');self.assertEqual((self.work/'current/manifest.json').read_bytes(),stable)

    def test_cumulative_kopeck_distribution_preserves_total_and_flow_sign(self):
        from decimal import Decimal
        cases=[('0.03',['0.01','0.00','0.01','0.00','0.01','0.00']),
               ('-0.03',['-0.01','0.00','-0.01','0.00','-0.01','0.00']),
               ('0.00',['0.00']*6),
               ('1.00',['0.17','0.16','0.17','0.17','0.16','0.17']),
               ('-1.00',['-0.17','-0.16','-0.17','-0.17','-0.16','-0.17'])]
        for index,(total,expected) in enumerate(cases):
            with self.subTest(total=total):
                self.work=self.base/('rounding-'+str(index))
                self.fixture(flow='0.01',opening='0.00',loan='1.00',timing='interval_end')
                self.flow['operations']=[r for r in self.flow['operations'] if r['date']<'2026-05-01']
                if total in {'0.03','-0.03'}:
                    for month in ['2026-05','2026-06','2026-07']:
                        self.flow['operations'].append(self.row(month,month+'-15',
                            credit='0.01' if total=='0.03' else '0.00',
                            debit='0.01' if total=='-0.03' else '0.00',
                            category='revenue' if total=='0.03' else 'payroll'))
                elif total!='0.00':
                    self.flow['operations'].append(self.row('fractional','2026-05-15',
                        credit='1.00' if total=='1.00' else '0.00',
                        debit='1.00' if total=='-1.00' else '0.00',
                        category='revenue' if total=='1.00' else 'payroll'))
                self.debt['records'][0]['payment_schedule']={'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],'payments':[]}
                self.write_inputs();self.assertEqual(self.call()['status'],'success');r=self.result()
                amounts=[event['amount'] for event in r['forecast']]
                self.assertEqual(amounts,expected)
                self.assertEqual(sum(map(Decimal,amounts)),Decimal(total))
                if Decimal(total)>0:self.assertTrue(all(Decimal(value)>=0 for value in amounts))
                elif Decimal(total)<0:self.assertTrue(all(Decimal(value)<=0 for value in amounts))
                self.assertNotIn('-0.00',amounts)

    def test_rounding_cannot_move_deficit_date_after_the_actual_payment(self):
        self.fixture(flow='0.01',opening='0.00',loan='1.00',timing='interval_end')
        self.flow['operations']=[r for r in self.flow['operations'] if r['id'] not in {'2026-08','2026-09','2026-10'}]
        self.debt['records'][0]['payment_schedule']={'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],
            'payments':[{'id':'tiny-pay','date':'2027-04-20','amount':'0.04','sources':['REVIEW']}]}
        self.write_inputs();self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['trend']['last_six_month_total']['value'],'0.03')
        self.assertEqual(r['max_dated_deficit']['value'],'0.01')
        self.assertEqual(r['max_dated_deficit']['date'],'2027-04-20')
        self.assertEqual(r['relative_deficit']['value'],'1.000000')
        self.assertEqual(r['dated_balances'][-1]['date'],'2027-05-16')
        self.assertEqual(r['dated_balances'][-1]['closing_balance'],'-0.01')
