"""Synthetic seven-page v2 publication and reconciliation across pages."""
from copy import deepcopy
from io import BytesIO
from decimal import Decimal
from PIL import Image
from pypdf import PdfReader
import unittest

import test_investor_gallery as gallery
from test_investor_exposure import MILLION_RUB_UNIT, RUBLE_UNIT
from investor_end_data import EXCLUSIONS
from investor_exposure import payments
from investor_layout08 import build_current
from investor_review24 import LAYOUT_VERSION, SECTIONS, empty, skeleton, infer_issue, prepare, reconcile_dates
from investor_start24 import _schedule_rows, budget_review, rub, template as start_template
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

    def test_flow_totals_skip_unknown_labels_and_keep_zero_values(self):
        from investor_pdf import InvestorPages
        from investor_summary import _flow_totals
        from render_report import load_assets

        empty = dict(gross=None, net=None, rows=[], out=dict.fromkeys(
            ('total', 'debt_payments', 'own_transfers', 'taxes', 'other')))
        zero = Decimal(0)
        for name, flow, present, absent in (
                ('empty', empty, (), (MILLION_RUB_UNIT, 'Поступления', 'Списания')),
                ('incoming', {**empty, 'net': zero, 'rows': [{**dict.fromkeys(EXCLUSIONS), 'loans': zero}]},
                 ('Чистый оборот', 'Кредиты и займы', '0,000', MILLION_RUB_UNIT),
                 ('Поступления', 'Списания', 'Собственные средства', 'Возвраты и прочие исключения')),
                ('outgoing', {**empty, 'out': {**empty['out'], 'debt_payments': zero}},
                 ('Платежи по кредитам и займам', '0,000', MILLION_RUB_UNIT),
                 ('Списания', 'Поступления', 'Налоги и сборы', 'Переводы на свои счета', 'Прочие списания')),
                ('both', {**empty, 'gross': zero, 'net': zero,
                          'out': {**empty['out'], 'total': zero, 'debt_payments': zero}},
                 ('Поступления', 'Списания', 'Чистый оборот', 'Платежи по кредитам и займам', MILLION_RUB_UNIT),
                 ('Кредиты и займы', 'Переводы на свои счета', 'Налоги и сборы', 'Прочие списания'))):
            with self.subTest(name=name):
                p = InvestorPages({'title':'Учебный проект','subject':'Условный заёмщик',
                                   'as_of':self.data['as_of'], 'demo':True}, load_assets())
                p.report24 = True
                p.new('financial', 'Учебные обороты')
                top = p.t
                end = _flow_totals(p, flow, top, 11)
                self.assertEqual(end == top, name == 'empty')
                p.end()
                pdf = PdfReader(BytesIO(p.pages[0]['data']))
                text = ' '.join(pdf.pages[0].extract_text().split())
                for label in present:
                    self.assertIn(label, text)
                for label in absent:
                    self.assertNotIn(label, text)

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


class InvestorStartTests(unittest.TestCase):
    def setUp(self):
        fixture = InvestorCurrentTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.data, self.review, self.base, self.fact = (
            fixture.data, fixture.review, fixture.base, fixture.fact)

    def render(self):
        content, gaps = build_current(self.data, self.base, review=self.review)
        pdf = PdfReader(BytesIO(content))
        self.assertEqual(len(pdf.pages), 7)
        self.assertEqual(pdf.metadata['/ReviewStatus'], 'draft')
        self.assertEqual([pdf.get_destination_page_number(item) for item in pdf.outline], list(range(7)))
        annotations = [a.get_object() for a in pdf.pages[0].get('/Annots', [])]
        self.assertEqual([pdf.get_page_number(a['/Dest'][0].get_object()) for a in annotations], [1, 2, 6])
        return [' '.join(page.extract_text().split()) for page in pdf.pages[:2]], gaps

    def test_title_rounding_and_exact_budget(self):
        for value, expected, unit in (
                (Decimal('1234567.89'), '1,235', MILLION_RUB_UNIT),
                (Decimal('1200500'), '1,201', MILLION_RUB_UNIT),
                (Decimal('10000000'), '10', MILLION_RUB_UNIT),
                (Decimal(0), '0', MILLION_RUB_UNIT),
                (Decimal('500'), '0,001', MILLION_RUB_UNIT),
                (Decimal('499.99'), '499,99', RUBLE_UNIT),
                (Decimal(1), '1,00', RUBLE_UNIT)):
            with self.subTest(value=value):
                self.assertEqual(rub(value, million=True).split(' ', 1), [expected, unit])
        self.assertEqual(rub(Decimal('1234567.89')), '1 234 567,89')
        rows = self.review['project']['budget'][0]['items']
        rows[0]['amount'], rows[1]['amount'] = 1234567.89, 500.01
        self.data['properties'][0]['fields']['pledge_value'] = self.fact(16800000, '₽')
        pages, _ = self.render()
        page2 = pages[1]
        for expected in ('1 234 567,89', '500,01', '1 235 067,90', f'12 000 000 {RUBLE_UNIT}'):
            self.assertIn(expected, page2)
        self.assertNotIn(MILLION_RUB_UNIT, page2)

    def test_missing_ip_does_not_render_empty_blocks(self):
        absent = {'status': 'unknown', 'value': None, 'sources': []}
        self.data['persons'][0].update(kind='ip', name='Учебный предприниматель')
        cover = self.data['sections']['cover']
        for key in ('amount', 'rate', 'term', 'repayment'):
            cover['fields'][key] = absent.copy()
        cover['image'] = None
        self.review['cover'] = start_template()['cover']
        self.review['project'] = start_template()['project']
        self.review['exposure'] = {}
        self.data['properties'][0]['fields']['pledge_value'] = absent.copy()
        self.data['project_return'] = {'valuations': {'pledge': absent.copy()}}
        source = self.data['sections']['project']
        for key in source['fields']:
            source['fields'][key] = absent.copy()
        source.update(budget=[], milestones=[])
        source['fields']['purpose'] = self.fact('Пополнение оборотных средств.')
        source['fields']['repayment_source'] = self.fact('Выручка от продажи товаров.')
        # Avoid conflicting calculations on other pages of this incomplete fixture.
        self.review['summary'] = {}
        pages, gaps = self.render()
        for label in ('Сумма займа', 'Ставка', 'Срок', 'Погашение', 'Залоговая стоимость'):
            self.assertNotIn(label, pages[0])
        for label in ('На что нужны займы', 'Условия займов', 'Условия займа', 'График погашения',
                      'Примерный график реализации проекта', 'Бюджет проекта'):
            self.assertNotIn(label, pages[1])
        self.assertIn('ОБРАЗЕЦ', pages[0])
        self.assertIn('Финансирование проекта', pages[1])
        self.assertIn('Пополнение оборотных средств.', pages[1])
        self.assertIn('Выручка от продажи товаров.', pages[1])
        self.assertIn('Сумма займа на обложке', gaps)
        self.assertIn('Изображение на обложке', gaps)

    def test_partial_plan_and_budget_preserve_known_entries(self):
        self.review['project']['plan'] = [dict(date=None, event='Подготовка помещения.'),
                                          dict(date=None, event=None)]
        self.review['project']['budget'] = [dict(title='Известные статьи', items=[
            dict(item='Материалы', amount=None), dict(item='Доставка', amount=Decimal(0)),
            dict(item=None, amount=None)]), dict(title='Пустая группа', items=[dict(item=None, amount=None)])]
        pages, gaps = self.render()
        page2 = pages[1]
        self.assertIn('Подготовка помещения.', page2)
        self.assertIn('Известные статьи', page2)
        self.assertIn('Материалы', page2)
        self.assertIn('Доставка 0', page2)
        self.assertNotIn('Пустая группа', page2)
        self.assertNotIn('Известные статьи 0', page2)
        self.assertIn('project.budget[0].items[0].amount', gaps)



class InvestorTermsTests(unittest.TestCase):
    def test_leap_year_and_no_ambiguous_day(self):
        self.assertEqual(infer_issue(366000, 10, '2028-03-01', 200), '2028-02-28')
        with self.assertRaises(ReportError):
            infer_issue(366000, 10, '2028-03-01', 150)
        with self.assertRaises(ReportError):
            infer_issue(1, 1, '2028-03-01', .01)

    def test_check_first_instalment_and_preserve_document_date(self):
        per_day = 100
        loan = dict(id='L', principal=per_day * 365 * 10, annual_rate_pct=10, issue_date='2027-01-03',
                    payments=[dict(date='2027-01-05', interest=per_day * 3)])
        form = dict(project={'issue_basis': {'L': 'inferred'}}, exposure={'loans': [loan]})
        with self.assertRaisesRegex(ReportError, '2027-01-02'):
            reconcile_dates(form)
        form['project']['issue_basis']['L'] = 'actual'
        result, gaps = prepare(form)
        self.assertEqual(result, form)
        self.assertIn('-100.00', gaps[0])
        form['exposure']['loans'].append(dict(loan, id='M'))
        with self.assertRaisesRegex(ReportError, 'issue_basis'):
            prepare(form)

    def test_terms_and_prices(self):
        project = dict(minimum_pct=40, minimum_months=6, interest_at_repayment=True,
                       budget=[dict(title='Purchase',items=[dict(amount=n) for n in (50, 150)])],
                       purchase_terms=dict(group='Purchase', declared=200, source_id='S', scope='Два офиса входят в стоимость этажа.', seller_rate_pct=12),
                       sale_pricing=dict(basis='borrower_plan', source_id='S', area=200, low=100000, high=130000),
                       realization_date='2029-01-01',
                       milestones=[dict(due='2029-01-01', code='sale'),
                                   dict(due='2027-01-10', code='power_application',kw=50),
                                   dict(due='2027-01-09', code='water_application')])
        links = {'project':['S']}
        form, gaps = prepare(dict(project=project, _sources=links))
        self.assertFalse(gaps)
        self.assertEqual(form['exposure']['target_value'],26000000)
        self.assertIn('20–26',form['summary']['conclusion']['repayment'])
        for low, high, expected in [(100000, 130000, '100 000–130 000'),
                                    (100000.0, 130000.0, '100 000–130 000'),
                                    (100000.5, 130000.25, '100 000,5–130 000,25')]:
            variant = deepcopy(project)
            variant['sale_pricing'].update(low=low, high=high)
            checked, _ = prepare(dict(project=variant, _sources=links))
            self.assertIn('Цена за м² — ' + expected + ' ₽', checked['summary']['conclusion']['repayment'])
        self.assertIn('Не менее 40%',form['project']['repayment'])
        self.assertIn('12% годовых',form['project']['budget_note'])
        self.assertIn('водоотведения',form['project']['plan'][0]['event'])
        self.assertIn('50 кВт',form['project']['plan'][1]['event'])
        self.assertNotIn('plan',project)
        for key, change in [('purchase_terms',dict(declared=250)), ('purchase_terms',dict(group='Other')),
                            ('sale_pricing',dict(basis='opinion')), ('sale_pricing',dict(source_id='missing'))]:
            variant = deepcopy(project)
            variant[key].update(change)
            with self.assertRaises(ReportError):
                prepare(dict(project=variant, _sources=links))
        with self.assertRaises(ReportError):
            prepare(dict(project=project,_sources=links,exposure={'target_value': 1}))
        with self.assertRaises(ReportError):
            prepare(dict(project=dict(project, realization_date='2028-01-01')))

    def test_reject_shorthand(self):
        for label in ('Подача на воду', 'Документы на 45 кВт', 'ACT/ACT'):
            with self.assertRaises(ReportError):
                prepare(dict(project=dict(plan=[dict(event=label)])))

    def test_isolate_cost_discrepancy(self):
        from investor_review24 import estimate_check
        project = dict(budget=[dict(title='Works', items=[dict(amount=n) for n in (800, 200)])],
                       estimate_check=dict(group='Works', declared=1000, lines={'A':800,'B':200,'C':70}))
        self.assertEqual(estimate_check(project)['difference_rub'],70)
        self.assertTrue(prepare({'project': project})[1])
        project['estimate_check']['declared'] = 1070
        with self.assertRaises(ReportError):
            estimate_check(project)
