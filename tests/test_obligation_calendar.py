"""Public six-month calendar scenarios; synthetic reviewed sources only."""
from copy import deepcopy
import json
import unittest

import test_obligation_register as register_tests
import test_financial_intake as intake_tests


@unittest.skipUnless(intake_tests.HAS_PDF, 'Financial runner dependencies unavailable')
class ObligationCalendarTests(unittest.TestCase):
    setUp = intake_tests.FinancialIntakeTests.setUp
    tearDown = intake_tests.FinancialIntakeTests.tearDown
    call = intake_tests.FinancialIntakeTests.call
    current = intake_tests.FinancialIntakeTests.current
    row = register_tests.ObligationRegisterTests.row
    write_register = register_tests.ObligationRegisterTests.write_register

    def register(self, rows, **extra):
        value=register_tests.ObligationRegisterTests.register(self,rows,**extra)
        self.case['steps']['obligation_calendar']={}
        return value

    def result(self, where=None):
        return json.loads(((where or self.work/'current')/'stages/obligation_calendar.json').read_text())

    def monthly(self, value='300000.00'):
        return {'amount':value,'frequency':'monthly','as_of':'2026-11-16','sources':['BANK']}

    def payment(self, uid, day, amount, treatment='additional'):
        return {'id':uid,'date':day,'amount':amount,'treatment':treatment,'sources':['REVIEW']}

    def schedule(self, payments):
        return {'complete':True,'as_of':'2026-11-17','sources':['REVIEW'],
                'payments':[{k:v for k,v in p.items() if k!='treatment'} for p in payments]}

    def test_known_balance_without_schedule_first_month_no_regular_or_dated_double_count(self):
        row=self.row('known','1000.00',monthly_payment=self.monthly('100.00'),
                     payments=[self.payment('part','2026-12-01','500.00')])
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertIsNone(r['totals']['value'])
        self.assertEqual(r['totals']['scenario_value'], '1000.00')
        self.assertFalse(r['complete'])
        self.assertEqual([m['scenario_value'] for m in r['months']],['1000.00']+['0.00']*5)
        self.assertEqual(len(r['events']),1);e=r['events'][0]
        self.assertEqual(e['date'],'2026-11-17');self.assertTrue(e['calculated']);self.assertTrue(e['conservative'])
        self.assertEqual(e['date_basis'],'scenario_assumption')
        self.assertIn('не юридический срок',r['assumptions'][0]['reason'])
        self.assertEqual(r['horizon']['end_exclusive'],'2027-05-17')
        self.assertFalse(r['confirmed_schedule_complete'])

    def test_unknown_balance_regular_base_plus_additional_and_replace(self):
        row=self.row('regular',None,monthly_payment=self.monthly(),payments=[
            self.payment('large','2026-12-02','1500000.00'),
            self.payment('replace','2027-01-20','400000.00','replace')])
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        # 6 * 300k + 1.5m + replacement delta100k = 3.4m, no fabricated final amount.
        self.assertEqual(r['totals']['known_subtotal'],'3400000.00');self.assertIsNone(r['totals']['value'])
        self.assertFalse(r['complete']);self.assertTrue(r['unestimated'])
        self.assertEqual(r['totals']['scenario_value'],'3400000.00');self.assertTrue(r['scenario_complete'])
        e=next(e for e in r['events'] if e['id']=='regular:large')
        self.assertEqual(e['date'],'2026-12-02');self.assertEqual(e['month_index'],1)
        self.assertFalse(e['calculated']);self.assertFalse(e['conservative'])
        january=[e for e in r['events'] if e['month_index']==3]
        self.assertEqual([e['id'] for e in january],['regular:replace'])
        self.assertTrue(all(m['calculated'] for m in r['months']))
        self.assertEqual(self.current()['data_status'],'limited')

    def test_unknown_amount_and_regularity_preserve_known_components_without_overdue_double_count(self):
        partial=self.row('partial',None);partial['amounts'].update(principal='100.00',interest=None,fees='5.00',overdue='20.00')
        unknown=self.row('unknown',None);unknown['amounts']={k:None for k in unknown['amounts']}
        raw=self.register([partial,unknown]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['known_subtotal'],'105.00');self.assertIsNone(r['totals']['value'])
        self.assertEqual({x['contract_id'] for x in r['unestimated']},{'partial','unknown'})
        self.assertEqual(raw['records'][0]['amounts']['interest'],None)
        self.assertEqual(len(r['events']),1)

    def test_complete_schedule_exact_dates_excludes_horizon_end_and_replaces_fallback(self):
        row=self.row('scheduled','1000.00',monthly_payment=self.monthly('100.00'),
            payment_schedule=self.schedule([self.payment('early','2026-11-18','100.00'),
                self.payment('late','2026-11-30','200.00'),self.payment('sixth','2027-05-16','300.00'),
                self.payment('outside','2027-05-17','400.00')]))
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['value'],'600.00');self.assertTrue(r['confirmed_schedule_complete'])
        self.assertEqual([e['date'] for e in r['events']],['2026-11-18','2026-11-30','2027-05-16'])
        self.assertFalse(any(e['conservative'] for e in r['events']))
        self.assertTrue(r['totals']['calculated']);self.assertFalse(r['totals']['conservative'])
        self.assertEqual(r['months'][0]['value'],'300.00')

    def test_empty_confirmed_schedule_is_known_zero_but_empty_register_is_unknown(self):
        self.register([self.row('scheduled','1000.00',payment_schedule=self.schedule([]))])
        self.assertEqual(self.call()['status'],'success');self.assertEqual(self.result()['totals']['value'],'0.00')
        self.assertTrue(self.result()['confirmed_schedule_complete'])
        self.register([]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertIsNone(r['totals']['value']);self.assertTrue(r['unestimated'])

    def test_absence_review_has_to_be_current_and_cover_all_obligations(self):
        review = {
            'as_of': '2026-11-16', 'scope_complete': True, 'no_active_obligations': True,
            'sources': ['REVIEW'], 'reason': 'Сверены регистры и письменные подтверждения на указанную дату.',
        }
        raw = self.register([], report_date='2026-11-16', active_obligations_review=review)
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        self.assertEqual(self.current()['data_status'], 'limited')
        self.assertEqual(self.result()['active_obligations_review']['status'], 'stale')
        debt = json.loads((self.work/'current/stages/debt_register.json').read_text())
        self.assertIsNone(debt['totals']['total']['value'])
        before = (self.work/'current/stages/obligation_calendar.json').read_bytes()

        raw['report_date'] = review['as_of'] = '2026-11-17'
        self.write_register(raw)
        result = self.call()
        self.assertEqual(result['status'], 'success', result)
        self.assertEqual((self.work/result['backup']/'stages/obligation_calendar.json').read_bytes(), before)
        self.assertEqual(self.current()['data_status'], 'prepared')
        calendar = self.result()
        self.assertEqual(calendar['active_obligations_review']['status'], 'confirmed_absence')
        self.assertTrue(calendar['complete'])
        self.assertEqual(calendar['totals']['value'], '0.00')
        self.assertEqual(calendar['totals']['sources'], ['REVIEW'])
        self.assertEqual(calendar['events'], [])
        self.assertTrue(all(m['value'] == '0.00' and m['sources'] == ['REVIEW'] for m in calendar['months']))
        debt = json.loads((self.work/'current/stages/debt_register.json').read_text())
        self.assertEqual(debt['common_balance_date'], '2026-11-17')
        self.assertEqual(debt['totals']['total']['value'], '0.00')
        self.assertIsNone(debt['totals']['limit']['value'])

        for flags in [{'scope_complete': False}, {'no_active_obligations': None}]:
            with self.subTest(flags=flags):
                partial = deepcopy(raw)
                partial['active_obligations_review'].update(flags)
                self.write_register(partial)
                result = self.call()
                self.assertEqual(result['status'], 'success', result)
                self.assertIsNone(self.result()['totals']['value'])
                self.assertEqual(self.result()['unestimated'][0]['contract_id'], 'register_scope')

    def test_retained_closed_record_needs_scope_review_for_zero(self):
        closed = self.row('closed', '0.00', status='closed')
        raw = self.register([closed])
        self.assertEqual(self.call()['status'], 'success')
        self.assertIsNone(self.result()['totals']['value'])
        self.assertEqual(self.result()['excluded'][0]['contract_id'], 'closed')

        raw['active_obligations_review'] = {
            'as_of': '2026-11-17', 'scope_complete': True, 'no_active_obligations': True,
            'sources': ['REVIEW'], 'reason': 'Замкнутый перечень договоров. Оставшиеся платежи отсутствуют.',
        }
        self.write_register(raw)
        self.assertEqual(self.call()['status'], 'success')
        self.assertEqual(self.result()['totals']['value'], '0.00')
        self.assertEqual(self.result()['excluded'][0]['contract_id'], 'closed')

        # The latest closed row cannot establish absence if it also carries an unpaid schedule.
        closed['payment_schedule'] = self.schedule([self.payment('still-due', '2026-12-01', '500.00')])
        self.write_register(raw)
        self.assertEqual(self.call()['status'], 'success')
        self.assertIsNone(self.result()['totals']['value'])
        self.assertEqual(self.result()['active_obligations_review']['conflicting_contract_ids'], ['closed'])

    def test_absence_review_does_not_override_an_active_record(self):
        for value in [None, '500.00']:
            with self.subTest(value=value):
                active = self.row('active', value)
                self.register([active], active_obligations_review={
                    'as_of': '2026-11-17', 'scope_complete': True, 'no_active_obligations': True,
                    'sources': ['REVIEW'], 'reason': 'Сверка сообщает об отсутствии долгов.',
                })
                result = self.call()
                self.assertEqual(result['status'], 'success', result)
                calendar = self.result()
                self.assertEqual(self.current()['data_status'], 'limited')
                self.assertIsNone(calendar['totals']['value'])
                self.assertIsNone(calendar['totals']['scenario_value'])
                self.assertEqual(calendar['totals']['known_subtotal'], value or '0.00')
                self.assertEqual(calendar['active_obligations_review']['status'], 'conflicting')
                self.assertEqual(calendar['active_obligations_review']['conflicting_contract_ids'], ['active'])
                self.assertTrue(any(x['contract_id'] == 'register_scope' for x in calendar['unestimated']))

    def test_disclosed_schedule_recalculates_and_retains_previous_and_source_union(self):
        row=self.row('A','1000.00');raw=self.register([row])
        first=self.call();self.assertEqual(first['status'],'success');old=(self.work/'current/stages/obligation_calendar.json').read_bytes()
        row['payment_schedule']=self.schedule([self.payment('later','2027-06-01','1000.00')])
        alias=deepcopy(row);alias.update(id='alias',contract_id='A-alias');alias['sources']=['REVIEW']
        alias['payment_schedule']['sources']=['BKI'];alias['payment_schedule']['payments'][0]['sources']=['BKI']
        raw=self.register([row,alias],decisions=[{'contracts':['A','A-alias'],'action':'merge','sources':['REVIEW'],'reason':'Same confirmed identifier after schedule reading'}])
        updated=self.call();self.assertEqual(updated['status'],'success');r=self.result()
        self.assertEqual(r['totals']['value'],'0.00');self.assertTrue(r['confirmed_schedule_complete'])
        self.assertEqual((self.work/updated['backup']/'stages/obligation_calendar.json').read_bytes(),old)
        debt=json.loads((self.work/'current/stages/debt_register.json').read_text())
        accepted=debt['contracts'][0]['accepted']['payment_schedule']
        self.assertEqual(accepted['sources'],['BKI','REVIEW']);self.assertEqual(accepted['payments'][0]['sources'],['BKI','REVIEW'])
        raw['records'][0]['payment_schedule']['complete']=False;self.write_register(raw)
        before=(self.work/'current/manifest.json').read_bytes();self.assertEqual(self.call()['status'],'failed')
        self.assertEqual((self.work/'current/manifest.json').read_bytes(),before)

    def test_ip_personal_and_business_and_undemanded_guarantee_excluded(self):
        self.case['borrower']['inn']='123456789012' # accounting branch stays corporate
        self.case['financial_documents']['credit_reports'][0]['subject_inn']='123456789012'
        personal=self.row('personal','100.00',debt_scope='personal')
        business=self.row('business','200.00',debt_scope='business')
        guarantee=self.row('guarantee','900.00',role='guarantor')
        self.register([personal,business,guarantee]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['scenario_value'],'300.00');self.assertEqual(r['excluded'][0]['contract_id'],'guarantee')
        self.assertEqual({e['contract_id'] for e in r['events']},{'personal','business'})

    def test_month_anniversaries_leap_day_and_unknown_dated_payment(self):
        # Date arithmetic independently checks leap year and original anchor restoration.
        from pathlib import Path
        import sys
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'skills/borrower-scoring/modules/financial/scripts'))
        from calculate_obligation_calendar import add_months
        from datetime import date
        self.assertEqual(add_months(date(2028,1,31),1),date(2028,2,29))
        self.assertEqual(add_months(date(2028,1,31),2),date(2028,3,31))
        row=self.row('A',None,monthly_payment=self.monthly('100.00'),payments=[self.payment('unclear','2026-12-01','50.00','unknown')])
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['known_subtotal'],'550.00');self.assertIsNone(r['totals']['scenario_value'])
        self.assertTrue(any(x.get('payment_id')=='unclear' for x in r['unestimated']))
        self.assertEqual([e['id'] for e in r['events'] if e['month_index']==1],['A:unclear'])

    def test_missing_register_rejected_and_proposed_loan_setting_cannot_change_horizon(self):
        self.case['steps']={'obligation_calendar':{}}
        self.assertEqual(self.call()['status'],'failed')
        self.register([self.row('A')]);self.case['steps']['obligation_calendar']={'term_months':18}
        self.assertEqual(self.call()['status'],'failed')
        self.case['steps']['obligation_calendar']={};self.assertEqual(self.call()['status'],'success')
        first=self.result();self.assertEqual(first['horizon']['months'],6)
        self.assertEqual(first['totals']['scenario_value'],'100.00')

    def test_new_loan_three_or_eighteen_months_does_not_change_existing_calendar(self):
        self.register([self.row('existing','700.00')])
        terms={'schema_version':'local-loan-schedule-1.0','currency':'RUB','issue_date':'2026-11-17',
               'amount':'100000.00','term_months':'3',
               'rate':{'fixed':True,'meaning':'borrower_nominal_annual_percent','value':'0'},
               'accrual':{'interest_type':'simple','day_count':'actual_365_fixed','issue_day':'exclude','repayment_day':'include'},
               'repayments':[{'date':'2027-02-17','amount':'100000.00'}], 'interest_payment_dates':[], 'fees':[],
               'rounding':{'mode':'half_up','interest_stage':'payment'},
               'first_12_months':{'end':'2027-11-17','include_issue_day':False,'include_end_day':True,
                                  'cash_include_issue_day':True,'cash_include_end_day':False},
               'sources':[{'id':'TERMS','file':'REVIEW.txt','locator':'page 1'}], 'terms_sources':['TERMS']}
        path=self.base/'loan.json';self.case['steps']['loan_schedule']=path.name
        path.write_text(json.dumps(terms));self.assertEqual(self.call()['status'],'success');first=self.result()
        terms['term_months']='18';terms['repayments'][0]['date']='2028-05-17';path.write_text(json.dumps(terms))
        self.assertEqual(self.call()['status'],'success');self.assertEqual(self.result(),first)

    def test_unknown_scheduled_amount_and_known_balance_uncertainty_are_not_zero(self):
        row=self.row('A','1000.00',payment_schedule=self.schedule([self.payment('unknown','2026-12-01',None)]))
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertIsNone(r['totals']['value']);self.assertIsNone(r['totals']['scenario_value'])
        self.assertEqual(r['totals']['known_subtotal'],'0.00');self.assertEqual(r['events'],[])
        self.assertEqual(r['unestimated'][0]['sources'],['REVIEW'])
        row.pop('payment_schedule');row['payments']=[self.payment('unknown','2026-12-01',None)]
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['known_subtotal'],'1000.00')
        self.assertIsNone(r['totals']['scenario_value']);self.assertTrue(r['unestimated'])

    def test_unpaid_overdue_schedule_is_due_now_with_original_date_preserved(self):
        row=self.row('overdue','500.00',payment_schedule=self.schedule([self.payment('overdue','2026-11-01','500.00')]))
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['value'],'500.00')
        e=r['events'][0];self.assertEqual(e['date'],'2026-11-17');self.assertEqual(e['documented_due_date'],'2026-11-01')
        self.assertEqual(e['date_basis'],'scenario_assumption');self.assertTrue(e['conservative'])

    def test_schedule_payment_ids_do_not_reset_or_collide_with_register_record_ids(self):
        first=self.row('A','100.00',payment_schedule=self.schedule([self.payment('B-record','2026-12-01','100.00')]))
        second=self.row('B','200.00')
        raw=self.register([first,second]);self.assertEqual(self.call()['status'],'success')
        self.assertEqual(self.result()['totals']['scenario_value'],'300.00')
        before=(self.work/'current/manifest.json').read_bytes()
        raw['records'][1]['id']='A-record';self.write_register(raw)
        self.assertEqual(self.call()['status'],'failed');self.assertEqual((self.work/'current/manifest.json').read_bytes(),before)

    def test_partial_dated_payments_survive_unknown_total_without_regular_base(self):
        row=self.row('partial',None,payments=[self.payment('known','2026-12-01','250.00')])
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['known_subtotal'],'250.00');self.assertIsNone(r['totals']['value'])
        self.assertEqual([e['id'] for e in r['events']],['partial:known'])
        self.assertIsNone(r['totals']['scenario_value'])

    def test_overdue_partial_additional_payment_is_not_dropped_or_added_to_known_balance_twice(self):
        due=self.payment('past','2026-11-01','500.00','additional')
        row=self.row('A',None,monthly_payment=self.monthly('100.00'),payments=[due],settlements=[])
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['known_subtotal'],'1100.00')
        self.assertEqual(r['totals']['scenario_value'],'1100.00')
        event=next(e for e in r['events'] if e['id']=='A:past')
        self.assertEqual(event['date'],'2026-11-17');self.assertEqual(event['documented_due_date'],'2026-11-01')
        self.assertEqual(event['source_basis'],'documented_additional');self.assertEqual(event['date_basis'],'scenario_assumption')
        self.assertEqual(r['months'][0]['known_subtotal'],'600.00')
        # Historical settlements alone do not become new future debt.
        row['payments']=[];row['settlements']=[{'id':'paid','operation_id':'bank-paid','date':'2026-11-01',
             'amount':'500.00','component':'principal','sources':['BANK']}]
        self.register([row]);self.assertEqual(self.call()['status'],'success')
        self.assertEqual(self.result()['totals']['known_subtotal'],'600.00')
        row['payments']=[due];row['amounts'].update(principal='1000.00',total='1000.00')
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['scenario_value'],'1000.00');self.assertEqual(len(r['events']),1)

    def test_overdue_replace_or_unknown_keeps_prior_period_and_does_not_replace_future_base(self):
        for treatment in ['replace','unknown']:
            with self.subTest(treatment=treatment):
                row=self.row('A',None,monthly_payment=self.monthly('100.00'),
                    payments=[self.payment('past','2026-11-01','500.00',treatment)])
                self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
                self.assertEqual(r['totals']['known_subtotal'],'1100.00')
                self.assertIsNone(r['totals']['value']);self.assertIsNone(r['totals']['scenario_value'])
                self.assertEqual(len([e for e in r['events'] if e['basis']=='observed_regular_continuation']),6)
                event=next(e for e in r['events'] if e['id']=='A:past')
                self.assertEqual(event['documented_due_date'],'2026-11-01')
                self.assertTrue(any('прежнему периоду' in item['reason'] for item in r['unestimated']))

    def test_known_unknown_relation_payment_without_base_keeps_amount_without_component_double_count(self):
        for principal in [None,'100.00']:
            with self.subTest(principal=principal):
                row=self.row('A',None,payments=[self.payment('known','2026-12-01','500.00','unknown')])
                row['amounts'].update(principal=principal,interest=None,fees=None)
                self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
                self.assertEqual(r['totals']['known_subtotal'],'500.00')
                self.assertIsNone(r['totals']['value']);self.assertIsNone(r['totals']['scenario_value'])
                self.assertEqual([e['id'] for e in r['events']],['A:known'])
                self.assertEqual(r['events'][0]['date'],'2026-12-01')
                self.assertTrue(any('заменяет ли' in item['reason'] for item in r['unestimated']))
        # With a base in that interval, the unknown-relation payment is counted once,
        # while the overlapping base is withheld rather than added again.
        row['monthly_payment']=self.monthly('100.00')
        self.register([row]);self.assertEqual(self.call()['status'],'success');r=self.result()
        self.assertEqual(r['totals']['known_subtotal'],'1000.00')
        self.assertEqual(r['months'][0]['known_subtotal'],'500.00')
