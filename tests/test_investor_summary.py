"""Synthetic summaries of financial position and five factors."""
from decimal import Decimal
from io import BytesIO
import unittest

import test_investor_pdf as sample

if sample.HAS_PDF:
    from pypdf import PdfReader
    from investor_pdf import InvestorPages
    from investor_summary import _deadline_display_rows, _model, debt_load, render, template, validate
    from render_report import ReportError, load_assets


@unittest.skipUnless(sample.HAS_PDF,'PDF dependencies are not installed')
class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.case=sample.InvestorPdfTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.data=self.case.prepare()
        self.data['as_of']='2026-03-31'
        self.data['sections']['financial']['kind']='ip'
        self.data['sections']['financial']['current_debt']['bank_principal']=self.case.fact(2000000,'₽')
        self.data['sections']['financial']['cashflow']['net_credit_turnover']=self.case.fact(2000000,'₽')
        self.data['sources'].extend([dict(id='CONTRACT',title='Учебный договор'),dict(id='PAYMENT',title='Учебный платёж')])
        self.review={'summary':template(),'exposure':{'loans':[
            {'id':'loan-1','issue_date':'2026-04-01','principal':4000000,'annual_rate_pct':12,
             'payments':[{'date':'2026-06-01','principal':2000000,'interest':100000},
                         {'date':'2026-09-01','principal':2000000,'interest':100000}]},
            {'id':'loan-2','issue_date':'2026-04-01','principal':1000000,'annual_rate_pct':12,
             'payments':[{'date':'2026-06-01','principal':1000000,'interest':10000}]}],
            'pledge_value':6000000,'valuation':{},'month_dates':[]}}
        self.finance=self.review['summary']['finance']
        self.conclusion=self.review['summary']['conclusion']
        self.finance.update(intro='Учебные обязательства.',bank_debt=2000000,bki_date='2026-03-30',
            obligations=[dict(id='bank',label='Банковский кредит',creditor='Банк Учебный',inn='0000000000',
                              observed_on='2026-03-30',balance=2000000,overdue=False,maturity='2026-10-01',source_id='D01')],
            estimated_nonbank=[dict(contract='ИП Учебный',issued=500000,issued_on='2026-03-01',repaid=0,
                                    maturity='2026-06-15',contract_source='CONTRACT',payment_source='PAYMENT',
                                    same_borrower=True,outside_bki=True,inn='000000000000')],
            debt_notes=['Подтверждён банковский долг.'],
            flow_intro='Отражены поступления по выпискам.',
            start='2026-03-01',end='2026-03-31',accounts='1 счёт',gross_receipts=3000000,net_credit_turnover=2000000,
            monthly=[dict(month='2026-03',gross=3000000,loans=1000000,own=0,cash=0,repayment=0,refund=0,bonus=0,other=0,net=2000000)],
            outgoing=dict(total=1000000,debt_payments=100000,own_transfers=200000,taxes=100000),
            flows_note='Состав оборота проверен.')
        self.conclusion.update(repayment='Возврат по договорному графику.',completion_date='2026-08-31',
                               payment_cutoff='2026-06-30',before_completion='До окончания проекта два месяца.',
                               other_payments=[],payment_note='Платежи по плану.',own_sources='Чистый оборот отражён в отчёте.',
                               collateral='Суммы обеспечения отражены.',implementation='Сроки проекта согласованы.')

    def pages(self):
        p=InvestorPages(self.data,load_assets())
        p.report24=True
        p.gaps=[]
        render(p,self.review)
        p.end()
        self.assertEqual([entry['key'] for entry in p.pages],['financial','conclusion'])
        return [PdfReader(BytesIO(entry['data'])).pages[0] for entry in p.pages]

    def test_ip_amounts_and_cutoff(self):
        self.assertEqual(validate(self.review,self.data),[])
        model,_=_model(self.review,self.data)
        self.assertEqual([row['amount'] for row in model['rows']],[Decimal(3110000),Decimal(500000)])
        a,b=[sample.words(page.extract_text()) for page in self.pages()]
        self.assertIn('2 500 000,00',a)
        self.assertIn('Фактический остаток частного займа не подтверждён',a)
        self.assertIn('3,11 млн ₽ инвесторам',b)
        self.assertIn('3,61',b)
        self.assertNotIn('01.09.2026',b)
        self.assertIn('ИНН 000000000000',b)
        self.assertIn('05',b)

    def test_no_unknown_repayment_or_false_no_overdue(self):
        self.finance['estimated_nonbank'][0]['repaid']=None
        with self.assertRaises((ReportError,TypeError)):
            validate(self.review,self.data)
        self.finance['estimated_nonbank'][0]['repaid']=0
        self.finance['obligations'][0]['overdue']=None
        self.finance['outgoing']['own_transfers']=None
        model,_=_model(self.review,self.data)
        self.assertIsNone(model['flow']['out']['other'])
        a,_=[sample.words(page.extract_text()) for page in self.pages()]
        self.assertNotIn('Нет 01.10.2026',a)

    def test_distinct_disbursements_and_shared_payment_source(self):
        self.data['sources'].extend([
            dict(id='CONTRACT2', title='Второй учебный договор'),
            dict(id='PAYMENT2', title='Второй учебный платёж'),
        ])
        first = self.finance['estimated_nonbank'][0]
        second = dict(first, contract='Второй частный заём',
                      contract_source='CONTRACT2', payment_source='PAYMENT2')
        self.finance['estimated_nonbank'].append(second)
        self.assertEqual(validate(self.review, self.data), [])
        model, _ = _model(self.review, self.data)
        self.assertEqual([row['balance'] for row in model['private']],
                         [Decimal(500000), Decimal(500000)])
        self.assertEqual([row['amount'] for row in model['rows']],
                         [Decimal(3110000), Decimal(500000), Decimal(500000)])
        finance, conclusion = [sample.words(page.extract_text()) for page in self.pages()]
        self.assertIn('3 000 000,00', finance)
        self.assertIn('4,11', conclusion)

        second['payment_source'] = first['payment_source']
        with self.assertRaisesRegex(ReportError, 'зачисление повторяется'):
            validate(self.review, self.data)
        with self.assertRaisesRegex(ReportError, 'зачисление повторяется'):
            self.pages()

    def test_realization_load_uses_strict_sale_date_and_includes_final_payment(self):
        self.review['project']={'realization_date':'2026-06-15'}
        calendar = [('2026-06-01', 2), ('2026-06-15', 1), ('2026-09-01', 3), ('2026-10-01', 4)]
        unit = 100_000
        self.conclusion.update(completion_date='2026-06-15',payment_cutoff='2026-05-31', other_payments=[
            dict(obligation_id='bank',date=day,amount=unit * count,label='Кредит',source_id='D01')
            for day, count in calendar
        ])
        self.assertEqual(validate(self.review,self.data),[])
        load=debt_load(self.review,self.data)
        self.assertEqual(load['maturity'],'2026-09-01')
        self.assertEqual(load['before_realization'],dict(investors=Decimal(3110000),other=Decimal(200000),
                                                         total=Decimal(3310000)))
        self.assertEqual(load['full_term'],dict(investors=Decimal(5210000),other=Decimal(1100000),
                                               total=Decimal(6310000)))
        _,page=self.pages()
        text=sample.words(page.extract_text())
        for expected in ('До реализации', '15.06.2026', 'За весь срок', '01.09.2026',
                         'Новые инвесторы', 'Прочие обязательства', '3 310 000,00', '6 310 000,00'):
            self.assertIn(expected,text)
        self.assertNotIn('31.05.2026',text)

    def test_realization_calendar_rejects_duplicate_and_replaces_estimated_principal(self):
        self.review['project']={'realization_date':'2026-06-15'}
        self.conclusion.pop('completion_date')
        self.conclusion.pop('payment_cutoff')
        unit = 100_000
        bank=dict(obligation_id='bank',date='2026-06-01',amount=unit,label='Кредит',source_id='D01')
        private=dict(obligation_id='CONTRACT',date='2026-06-14',amount=unit * 11 // 2,label='Частный заём',source_id='CONTRACT')
        self.conclusion['other_payments']=[bank, private]
        self.assertEqual(validate(self.review,self.data),[])
        load=debt_load(self.review,self.data)
        self.assertEqual(load['before_realization']['other'],Decimal(650000))
        self.assertEqual(load['full_term']['other'],Decimal(650000))
        for duplicate in (dict(bank,label='Дубликат'), dict(bank,obligation_id='second'),
                          dict(bank,obligation_id='loan-1'),dict(private,obligation_id='private')):
            with self.subTest(duplicate=duplicate),self.assertRaises(ReportError):
                self.conclusion['other_payments']=[bank,private,duplicate]
                validate(self.review,self.data)
        self.conclusion['other_payments']=[bank,dict(private,amount=unit * 5 - 1)]
        with self.assertRaises(ReportError):
            validate(self.review,self.data)
        self.conclusion['other_payments']=[]
        self.conclusion['completion_date']='2026-06-14'
        with self.assertRaises(ReportError):
            validate(self.review,self.data)

    def test_realization_zero_is_known_and_incomplete_schedule_stays_unknown(self):
        self.review['project']={'realization_date':'2026-06-01'}
        self.conclusion['completion_date']=None
        self.conclusion['payment_cutoff']=None
        self.conclusion['before_completion']=None
        self.assertEqual(validate(self.review,self.data),[])
        load=debt_load(self.review,self.data)
        self.assertEqual(load['before_realization'],dict(investors=Decimal(0),other=Decimal(0),total=Decimal(0)))
        self.review['exposure']['loans'][0]['payments'][0]['interest']=None
        self.assertIn('Нет согласованного графика выплат инвесторам',validate(self.review,self.data))
        load=debt_load(self.review,self.data)
        self.assertIsNone(load['before_realization']['total'])
        self.assertIsNone(load['full_term']['total'])

    def test_realization_many_payments_fit_with_both_period_totals(self):
        from test_investor_exposure import recurring_loan
        self.review['exposure']=recurring_loan()['exposure']
        self.review['project']={'realization_date':'2027-01-15'}
        self.conclusion['completion_date']=None
        self.conclusion['payment_cutoff']=None
        self.assertEqual(validate(self.review,self.data),[])
        self.assertEqual(debt_load(self.review,self.data)['full_term']['total'],Decimal(3200000))
        _,page=self.pages()
        text=sample.words(page.extract_text())
        self.assertIn('3 200 000,00',text)
        self.assertIn('15.01.2028',text)
        self.assertIn('05',text)

    def test_twenty_four_dates_keep_exact_sum_and_private_debt_separate(self):
        from test_investor_exposure import recurring_loan
        self.review['exposure']=recurring_loan()['exposure']
        self.conclusion.update(completion_date='2028-01-31',payment_cutoff='2028-01-15')
        model,_=_model(self.review,self.data)
        self.assertEqual(len(model['rows']),25)
        grouped, enabled=_deadline_display_rows(model['rows'])
        self.assertTrue(enabled)
        self.assertEqual(len(grouped),7)
        self.assertEqual(sum(row['amount'] for row in grouped),Decimal(3200000))
        self.assertEqual(sum(row['amount'] for row in grouped if row['kind']=='interval'),Decimal(2700000))
        self.assertEqual([row['amount'] for row in grouped if row['kind']=='estimate'],[Decimal(500000)])
        _, page=self.pages()
        text=sample.words(page.extract_text())
        self.assertIn('15.02.2026',text)
        self.assertIn('15.01.2028',text)
        self.assertIn('3 200 000,00',text)
        self.assertEqual(text.count('4 даты выплат инвесторам'),6)

    def test_private_qualification_does_not_repeat_existing_prose(self):
        self.finance['debt_notes']=['ИП Учебный выдал 500 000 ₽ 1 марта 2026 года. '
                                    'Расчёт предполагает, что досрочных погашений не было. '
                                    'Фактический остаток не подтверждён.']
        self.conclusion['payment_note']='Расчёт без досрочных погашений и процентов по частному займу. Остаток не подтверждён.'
        a,b=[sample.words(page.extract_text()) for page in self.pages()]
        self.assertEqual(a.count('остаток не подтверждён'),1)
        self.assertNotIn('Выдача 01.03.2026',a)
        self.assertEqual(b.lower().count('остаток не подтверждён'),1)
        self.assertNotIn('Без процентов по частным займам',b)

    def test_company_and_missing_review(self):
        self.data['sections']['financial']['kind']='company'
        self.data['sections']['financial']['periods'][0]=self.case.fact('2025')
        self.data['sections']['financial']['balance_dates'][0]=self.case.fact('2025-12-31')
        self.data['sections']['financial']['statements']['net_profit'][0]=self.case.fact(-40000,'₽')
        self.data['sections']['financial']['statements']['revenue'][0]=self.case.fact(4000000,'₽')
        self.finance['estimated_nonbank']=[]
        self.finance['flow_intro']=None
        self.finance['monthly']=[]
        self.finance['gross_receipts']=None
        self.finance['net_credit_turnover']=None
        a,_=[sample.words(page.extract_text()) for page in self.pages()]
        self.assertIn('Бухгалтерская отчётность',a)
        self.assertIn('−0,040',a.replace('-', '−'))
        self.review={}
        self.assertTrue(validate(self.review,self.data))
        self.pages()

    def test_reject_inconsistent_totals_and_sources(self):
        self.finance['bank_debt']=1000000
        with self.assertRaises(ReportError):
            validate(self.review,self.data)
        self.finance['bank_debt']=2000000
        self.review['_sources']={'summary':['D01','CONTRACT']}
        with self.assertRaises(ReportError):
            validate(self.review,self.data)
        self.review.pop('_sources')
        self.finance['monthly'][0]['net']=1000000
        with self.assertRaises(ReportError):
            validate(self.review,self.data)
