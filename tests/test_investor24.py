"""Synthetic seven-page v2 publication and reconciliation across pages."""
from copy import deepcopy
from io import BytesIO
from decimal import Decimal
from PIL import Image
from pypdf import PdfReader
import unittest

import test_investor_gallery as gallery
from investor_end_data import EXCLUSIONS
from investor_exposure import payments
from investor_layout08 import build_current
from investor_review24 import LAYOUT_VERSION, SECTIONS, empty, skeleton
from investor_start24 import _schedule_rows, budget_review
from investor_summary import template
from render_report import ReportError


class InvestorCurrentTests(unittest.TestCase):
    def setUp(self):
        fixture = gallery.GalleryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.data = fixture.data
        self.base = fixture.case.base
        self.fact = fixture.case.fact
        self.review = {**empty(), **fixture.review}
        self.review['_sources'] = {key: ['D01'] for key in SECTIONS}
        prop = self.data['properties'][0]
        prop['fields']['pledge_value'] = self.fact(16800000, '₽')
        Image.new('RGB', (800, 480), (180, 80, 40)).save(self.base/'cover.png')
        self.data['sections']['cover']['image'] = dict(path='cover.png', kind='render',
            caption='Учебный проект фасада', sources=['D01'])
        self.review['cover'] = dict(project_summary='Заёмщик ремонтирует помещение и готовит его к продаже.',
            repayment_type='В конце срока', return_source='Выручка от продажи помещения после ремонта.',
            collateral_summary='Нежилое помещение на учебной улице.', photo_orientation='portrait')
        self.review['project'] = dict(intro='Финансирование ремонта помещения.', maturity='12 месяцев',
            repayment='В конце срока по графику.', interest='При погашении основного долга.',
            plan=[dict(date='Январь', event='Ремонт.'), dict(date='Ноябрь', event='Продажа помещения.')],
            budget=[dict(title='Ремонт', items=[dict(item='Работы', amount=14000000),
                                               dict(item='Материалы', amount=1000000)])],
            budget_note='Смета включает работы и материалы.')
        self.review['exposure'] = dict(loans=[dict(id='L1', issue_date='2026-11-30',
            principal=12000000, annual_rate_pct=24, overdue_rate_pct=36,
            payments=[dict(date='2027-11-30', principal=12000000, interest=2880000)])],
            pledge_value=16800000, valuation=dict(kind='market', label='Рыночная стоимость',
                chart_label='Рыночная стоимость', value=24000000),
            month_dates=['2026-11-30','2026-12-30','2027-01-30','2027-02-28','2027-03-30','2027-04-30',
                         '2027-05-30','2027-06-30','2027-07-30','2027-08-30','2027-09-30','2027-10-30','2027-11-30'])
        finance = self.data['sections']['financial']
        bank = finance['current_debt']['bank_principal']['value']
        net = finance['cashflow']['net_credit_turnover']['value']
        self.review['summary'] = template()
        self.review['summary']['finance'].update(intro='Действующие обязательства по выписке.',
            obligations=[dict(id='D1', label='Банковский кредит', creditor='Учебный банк', inn='0000000000',
                              observed_on='2026-11-10', balance=bank, overdue=False, maturity='2028-01-01',
                              source_id='D01', kind='bank')], bank_debt=bank, bki_date='2026-11-10',
            flow_intro='Поступления от покупателей.', start='2026-11-01', end='2026-11-10', accounts='Один счёт',
            gross_receipts=net, net_credit_turnover=net,
            monthly=[dict(month='2026-11', gross=net, net=net, **dict.fromkeys(EXCLUSIONS, 0))],
            outgoing=dict(total=500000, debt_payments=300000, own_transfers=100000, taxes=50000),
            flows_note='Собственные переводы исключены.')
        self.review['summary']['conclusion'].update(repayment='Продажа помещения после ремонта.',
            completion_date='2027-11-30', payment_cutoff='2027-11-30', before_completion='Оплата по графику.',
            other_payments=[], payment_note='Платежи по договорам.', own_sources='Поступления от покупателей.',
            collateral='Нежилое помещение.', implementation='Ремонт и продажа после завершения работ.')

    def render(self):
        content, gaps = build_current(self.data, self.base, final=True, review=self.review)
        self.assertEqual(gaps, [])
        self.assertEqual(content, build_current(self.data, self.base, final=True, review=self.review)[0])
        pdf = PdfReader(BytesIO(content))
        self.assertEqual(len(pdf.pages), 7)
        self.assertEqual(pdf.metadata['/LayoutVersion'], LAYOUT_VERSION)
        self.assertEqual(pdf.metadata['/ReviewStatus'], 'final')
        self.assertEqual([pdf.get_destination_page_number(item) for item in pdf.outline], list(range(7)))
        return pdf

    def test_company_layout_and_budget_stays_in_proof(self):
        self.data['persons'][0]['roles'] = ['borrower']
        seller = deepcopy(self.data['persons'][0])
        seller.update(id='seller', name='Учебный продавец', roles=['seller'],
                      identifier=self.fact('0000000000'))
        self.data['persons'].append(seller)
        guarantor = deepcopy(self.data['persons'][1])
        guarantor.update(id='guarantor', name='Учебный поручитель', roles=['guarantor'],
                         identifier=self.fact('000000000001'))
        self.data['persons'].append(guarantor)
        pdf = self.render()
        pages = [' '.join(page.extract_text().split()) for page in pdf.pages]
        self.assertIn('Учебный продавец (ИНН 0000000000)', pages[1])
        self.assertIn('Учебный поручитель', pages[0])
        self.assertIn('заёмщик', pages[4])
        self.assertIn('продавец', pages[4])
        self.assertIn('поручитель', pages[4])
        for role in ('borrower','seller','guarantor'):
            self.assertNotIn(role, pages[4])
        self.assertIn('14 880 000', pages[1])
        self.assertIn('Бухгалтерская отчётность', pages[5])
        self.assertIn('Особенности сделки', pages[6])
        self.assertNotIn('Бюджет больше займа', ' '.join(pages))
        self.assertEqual(budget_review(self.review, self.data)['difference_rub'], '-3000000.00')
        annotations = [[pdf.get_page_number(a.get_object()['/Dest'][0].get_object())
                        for a in page.get('/Annots', []) if '/Dest' in a.get_object()] for page in pdf.pages]
        self.assertEqual(annotations, [[1,2,6], [], [3], [], [], [], []])

    def test_second_configuration_monthly_payments_and_no_map(self):
        self.review['gallery']['map'] = None
        self.review['gallery']['groups'] = self.review['gallery']['groups'][:1]
        first = self.review['exposure']['loans'][0]
        first.update(principal=2400000, issue_date='2026-11-01', payments=[
            dict(date=f'{(2026*12+10+i)//12:04d}-{(2026*12+10+i)%12+1:02d}-01', principal=100000, interest=10000)
            for i in range(1,25)])
        self.review['exposure']['month_dates'] = ['2026-11-01', *(row['date'] for row in first['payments'])]
        self.data['sections']['cover']['fields']['amount'] = self.fact(2400000,'₽')
        self.review['project']['maturity'] = '24 месяца'
        self.data['sections']['cover']['fields']['term'] = self.fact('24 месяца')
        self.review['summary']['conclusion'].update(completion_date='2028-11-01', payment_cutoff='2026-12-01')
        grouped, aggregated = _schedule_rows(payments(self.review))
        self.assertTrue(aggregated)
        self.assertEqual(sum(row['total'] for _, row in grouped), Decimal(2640000))
        pdf = self.render()
        page2 = ' '.join(pdf.pages[1].extract_text().split())
        self.assertIn('2 640 000', page2)
        self.assertIn('суммы по календарным периодам', page2)
        self.assertFalse(pdf.pages[3].get('/Annots'))
        self.assertIn('Учебный адрес', pdf.pages[3].extract_text())

    def test_questionnaire_rejects_bad_current_version_and_layout_conflict(self):
        from investor_seven import read_form
        from render_report import parse_json
        import json
        raw = b'{"report_id":"synthetic","sources":[{"id":"D01"}]}'
        questions = skeleton(raw)
        self.assertEqual(tuple(questions['sections']), SECTIONS)
        questions['sections'] = {key: {} for key in SECTIONS}
        questions['sections']['cover'] = {'return_source': 'Продажа помещения'}
        questions['sources']['cover'] = ['D01']
        review = read_form(raw, json.dumps(questions))
        self.assertEqual(review['cover']['return_source'], 'Продажа помещения')
        with self.assertRaises(ReportError):
            read_form(raw+b' ', json.dumps(questions))
        questions['sources']['cover'] = ['incorrect']
        with self.assertRaises(ReportError):
            read_form(raw, json.dumps(questions))
        self.review['exposure']['loans'][0]['principal'] = 1
        with self.assertRaises(ReportError):
            build_current(self.data, self.base, final=True, review=self.review)

    def test_conflicting_terms_and_budget_duplicates_are_rejected(self):
        from investor_start24 import validate
        self.review['project']['maturity'] = '24 месяца'
        with self.assertRaisesRegex(ReportError, 'Срок займа'):
            validate(self.review, self.data)
        self.review['project']['maturity'] = '12 месяцев'
        rows = self.review['project']['budget'][0]['items']
        rows.append(deepcopy(rows[0]))
        with self.assertRaisesRegex(ReportError, 'повторно'):
            validate(self.review, self.data)
        rows.pop()
        rows[0]['item'] = 'Покупка помещения'
        with self.assertRaisesRegex(ReportError, 'подтверждённым бюджетом'):
            validate(self.review, self.data)
        rows[0]['item'] = 'Иная смета'
        self.assertEqual(validate(self.review, self.data), [])
