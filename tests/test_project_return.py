"""Independent arithmetic and public boundary checks for issue #14."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from report_fixtures import archive_args
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
SCRIPTS=ROOT/'skills/borrower-scoring/scripts'
sys.path.insert(0,str(SCRIPTS))
from report_schema import normalize, fact, ReportError
from project_return import calculate


class ProjectReturnTests(unittest.TestCase):
    def setUp(self):
        self.raw=json.loads((ROOT/'examples/project-return.json').read_text())
    def result(self):
        return calculate(self.raw['project_return'],{'DEAL':self.raw['sources'][0]},fact)
    def test_independent_event_interval_arithmetic_and_costs(self):
        # Jan 2–Feb 1: 31*1000. Feb 2–10: 9*1500.
        # Feb 11–Mar 1: 19*1400. Interest paid 10000.
        on,late=self.result()['scenarios']
        self.assertEqual(on['debt']['value'],1400000+31000+13500+26600-10000+2000)
        self.assertEqual(on['available']['value'],1500000-1390000-110000+2000000-100000)
        self.assertEqual(on['balance']['value'],436900)
        # Mar 2–Apr 1 is 31 days at increased 73%, 2800 per day.
        self.assertEqual(late['debt']['value'],1463100+31*2800)
        self.assertEqual(late['available']['value'],0)
        self.assertEqual(late['balance']['value'],-1549900)
        normalized=normalize(self.raw)
        self.assertEqual(normalized['sections']['project']['fields']['sale_on_time_balance']['value'],436900)
        self.assertEqual(normalize(normalized),normalized)
    def test_dates_recompute_debt_and_sale_cash(self):
        before=self.result()
        self.raw['project_return']['tranches'][1]['date']['value']='2026-02-02'
        after=self.result();self.assertEqual(after['scenarios'][0]['debt']['value'],before['scenarios'][0]['debt']['value']-500)
        self.raw['project_return']['scenarios'][1]['sale_date']['value']='2026-04-01'
        late=self.result()['scenarios'][1]
        self.assertEqual(late['available']['value'],1800000)
    def set_maturity_fixture(self):
        terms = self.raw['project_return']
        issue, maturity = '2026-11-25', '2027-06-25'

        def f(value):
            return {'status': 'confirmed', 'value': value, 'sources': ['DEAL']}

        terms.update(
            issue_day=f('include'),
            repayment_day=f('exclude'),
            tranches=[{'date': f(issue), 'amount': f(4_000_000)}],
            rates=[{'date': f(issue), 'annual_percent': f(24), 'basis': f('Учебный оффер')}],
            costs=[{'date': f('2027-03-01'), 'amount': f(4_000_000), 'basis': f('Строительство')}],
            receipts=[],
            debt_charges=[],
            repayments=[],
            scheduled_repayments=[{
                'date': f(maturity), 'principal': f(4_000_000),
                'interest': f(557_589.04), 'charges': f(0),
            }],
        )
        on_time, late = terms['scenarios']
        for scenario in (on_time, late):
            scenario.update(date=f(maturity), sale_amount=f(6_000_000), sale_expenses=f(350_000))
        on_time.update(sale_date=f(maturity), settle_scheduled=True)
        late.update(
            label=f('Поздняя продажа: до погашения'),
            settle_scheduled=True,
            date=f('2027-06-24'),
            sale_date=f('2027-06-26'),
        )
        return terms

    def test_maturity_without_sale_and_separate_late_sale(self):
        self.set_maturity_fixture()
        on_time, late, late_sale = self.result()['scenarios']
        self.assertEqual(on_time['date'], on_time['sale_date'])
        self.assertEqual(on_time['balance']['value'], 1_092_410.96)
        self.assertEqual(on_time['debt']['value'], 0)
        self.assertEqual(on_time['uncovered_payment']['value'], 0)
        self.assertEqual(on_time['modeled_payment']['value'], 4_557_589.04)
        self.assertEqual(on_time['trace'][-1]['principal_paid'], 4_000_000)
        self.assertEqual(late['date'], '2027-06-25')
        for key in ('sale_date', 'sale_amount', 'sale_expenses'):
            self.assertIsNone(late[key])
        self.assertEqual(late['available']['value'], 0)
        # With no payment, 213 interest days accrue through maturity.
        self.assertEqual(late['debt']['value'], 4_560_219.18)
        self.assertEqual(late['scheduled_due']['value'], 4_557_589.04)
        self.assertEqual(late['uncovered_payment']['value'], 4_557_589.04)
        self.assertEqual(late['trace'][-1]['principal_paid'], 0)
        self.assertEqual(late['modeled_payment']['value'], 0)
        self.assertEqual(late_sale['date'], '2027-06-26')
        self.assertEqual(late_sale['sale_date'], '2027-06-26')
        self.assertEqual(late_sale['available']['value'], 5_650_000)
        self.assertEqual(late_sale['modeled_payment']['value'], 0)
        self.assertEqual(late_sale['balance']['value'], 1_087_150.68)
        self.assertIsNone(late_sale['scheduled_due']['value'])
        normalized = normalize(self.raw)
        for section in ('project', 'conclusion'):
            self.assertEqual(normalized['sections'][section]['fields']['late_sale_balance'], late['balance'])

    def test_unknown_late_sale_date_and_unfunded_modeled_payment(self):
        terms = self.set_maturity_fixture()
        _, late_input = terms['scenarios']
        late_input['sale_date'] = {
            'status': 'missing', 'value': None, 'sources': [], 'reason': 'Поздняя дата не задана',
        }
        late_input['settle_scheduled'] = True
        _, late = self.result()['scenarios']
        self.assertEqual(late['date'], '2027-06-25')
        self.assertIsNone(late['sale_date'])
        self.assertEqual(late['uncovered_payment']['value'], 4_557_589.04)
        self.assertEqual(late['trace'][-1]['principal_paid'], 0)

        terms['scenarios'][0]['sale_amount'] = {
            'status': 'missing', 'value': None, 'sources': [], 'reason': 'Цена продажи не задана',
        }
        on_time, late = self.result()['scenarios']
        self.assertEqual(on_time['scheduled_due']['value'], 4_557_589.04)
        for key in ('debt', 'available', 'balance', 'uncovered_payment', 'modeled_payment'):
            self.assertIsNone(on_time[key]['value'])

    def test_insufficient_cash_reduces_uncovered_amount_without_modeling_partial_payment(self):
        terms = self.set_maturity_fixture()
        terms['opening_cash']['value'] = 1_000_000
        _, late, _ = self.result()['scenarios']
        self.assertEqual(late['available']['value'], 1_000_000)
        self.assertEqual(late['debt']['value'], 4_560_219.18)
        self.assertEqual(late['uncovered_payment']['value'], 3_557_589.04)
        self.assertEqual(late['balance']['value'], -3_560_219.18)
        self.assertEqual(late['trace'][-1]['principal_paid'], 0)

    def test_executed_payment_reduces_uncovered_amount_once(self):
        terms = self.set_maturity_fixture()
        payment = copy.deepcopy(terms['scheduled_repayments'][0])
        payment['principal']['value'] = 1_000_000
        payment['interest']['value'] = 0
        terms['repayments'] = [payment]
        terms['opening_cash']['value'] = 1_000_000
        on_time, late, _ = self.result()['scenarios']
        self.assertEqual(on_time['modeled_payment']['value'], 3_557_589.04)
        self.assertEqual(on_time['debt']['value'], 0)
        self.assertEqual(late['scheduled_due']['value'], 4_557_589.04)
        self.assertEqual(late['uncovered_payment']['value'], 3_557_589.04)
        self.assertEqual(late['trace'][-1]['principal_paid'], 1_000_000)

    def add_early_payment(self, terms):
        payment = copy.deepcopy(terms['scheduled_repayments'][0])
        payment['date']['value'] = '2027-06-24'
        payment['principal']['value'] = 1_000_000
        payment['interest']['value'] = 0
        terms['repayments'] = [payment]
        terms['opening_cash']['value'] = 1_000_000

    def test_early_payment_keeps_nominal_schedule_and_withholds_inconsistent_coverage(self):
        terms = self.set_maturity_fixture()
        self.add_early_payment(terms)
        # 211 days at 4m, then two days at 3m, gives interest 558 904.11.
        for settle in (True, False):
            with self.subTest(settle=settle):
                for scenario in terms['scenarios']:
                    scenario['settle_scheduled'] = settle
                on_time, late, late_sale = self.result()['scenarios']
                self.assertEqual(on_time['available']['value'], 5_650_000)
                self.assertEqual(late['available']['value'], 0)
                self.assertEqual(late_sale['debt']['value'], 3_560_876.71)
                for snapshot in (on_time, late):
                    self.assertEqual(snapshot['debt']['value'], 3_558_904.11)
                    self.assertEqual(snapshot['scheduled_due']['value'], 4_557_589.04)
                    self.assertIsNone(snapshot['uncovered_payment']['value'])
                    self.assertEqual(snapshot['modeled_payment']['value'], None if settle else 0)
                    self.assertEqual(snapshot['schedule_conflicts'], ['2027-06-25'])
                    self.assertEqual(sum(row['principal_paid'] for row in snapshot['trace']), 1_000_000)
                    self.assertEqual(snapshot['trace'][-1]['principal_paid'], 0)

        # A revised contractual amount can be modeled without charging the earlier principal again.
        revised = terms['scheduled_repayments'][0]
        revised['principal']['value'] = 3_000_000
        revised['interest']['value'] = 556_931.51
        terms['scenarios'][0]['settle_scheduled'] = True
        on_time, late, _ = self.result()['scenarios']
        self.assertEqual(on_time['debt']['value'], 0)
        self.assertEqual(on_time['modeled_payment']['value'], 3_556_931.51)
        self.assertEqual(on_time['available']['value'], 2_093_068.49)
        self.assertEqual(late['uncovered_payment']['value'], 3_556_931.51)

    @unittest.skipUnless(importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf'), 'PDF runtime unavailable')
    def test_project_appendix_hides_unverified_event_terms_and_preserves_its_inputs(self):
        from pypdf import PdfReader

        terms = self.set_maturity_fixture()
        for entry, status, value in [
                (terms['issue_day'], 'unverified', 'include'),
                (terms['rates'][0]['basis'], 'unverified', 'Непроверенные условия ставки'),
                (terms['costs'][0]['basis'], 'conflicting', 'Спорные условия расходов'),
                (terms['costs'][0]['date'], 'unverified', '2027-03-12')]:
            entry.update(status=status, value=value, reason='Требуется сверка документов')
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / 'input.json'
            source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
            process = subprocess.run([sys.executable, str(SCRIPTS / 'prepare_project_return.py'),
                                      str(source), '--run-dir', str(folder / 'revisions'), '--verified', '--extended'],
                                     text=True, capture_output=True)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            revision = json.loads(process.stdout)
            checked = json.loads(Path(revision['checked_input']).read_bytes())
            self.assertEqual(checked['project_return'], terms)
            calculated = json.loads(Path(revision['calculation']).read_bytes())
            self.assertEqual(checked['verified_project']['result']['project_return'], calculated)
            self.assertIsNone(calculated['scenarios'][0]['available']['value'])
            self.assertIsNone(calculated['scenarios'][0]['debt']['value'])
            text = ' '.join(' '.join(page.extract_text().split()) for page in PdfReader(revision['pdf']).pages)
            self.assertIn('день выдачи —', text)
            self.assertIn('Годовая ставка, %: 24', text)
            self.assertIn('Дата: —; Сумма, ₽: 4 000 000; Основание: —', text)
            for unknown in ('Непроверенные условия ставки', 'Спорные условия расходов', '2027-03-12'):
                self.assertNotIn(unknown, text)

    @unittest.skipUnless(importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf'), 'PDF runtime unavailable')
    def test_schedule_conflict_retains_calculations_and_only_requested_qualification(self):
        from pypdf import PdfReader

        terms = self.set_maturity_fixture()
        self.add_early_payment(terms)
        qualification = 'Нужен уточнённый график.'
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / 'input.json'
            for requested in ([], [qualification]):
                with self.subTest(requested=requested):
                    self.raw['requested_qualifications'] = requested
                    source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
                    process = subprocess.run([sys.executable, str(SCRIPTS / 'prepare_project_return.py'),
                                              str(source), '--run-dir', str(folder / 'revisions'), '--verified', '--extended'],
                                             text=True, capture_output=True)
                    self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
                    revision = json.loads(process.stdout)
                    calculation = json.loads(Path(revision['calculation']).read_bytes())
                    scenario = calculation['scenarios'][0]
                    self.assertEqual(scenario['schedule_conflicts'], ['2027-06-25'])
                    self.assertEqual(scenario['scheduled_due']['value'], 4_557_589.04)
                    self.assertIsNone(scenario['uncovered_payment']['value'])
                    pages = [' '.join(page.extract_text().split()) for page in PdfReader(revision['pdf']).pages]
                    text = ' '.join(pages)
                    self.assertIn('4 557 589,04', text)
                    self.assertIn('Долг = основной долг', text)
                    self.assertIn('Непокрытый платёж = часть платежа на эту дату, для которой не хватило доступных денег.', text)
                    self.assertNotIn('График расходится с остатком долга.', text)
                    self.assertEqual(text.casefold().count(qualification.casefold()), len(requested))
                    if requested:
                        self.assertIn(qualification, pages[-1])

    @unittest.skipUnless(importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf'), 'PDF runtime unavailable')
    def test_public_pdf_agrees_with_maturity_calculation_and_keeps_sale_date_unknown(self):
        from pypdf import PdfReader

        terms = self.set_maturity_fixture()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / 'report-input.json'
            for late_date in ('2027-06-26', None):
                with self.subTest(late_date=late_date):
                    if late_date is None:
                        terms['scenarios'][1]['sale_date'] = {
                            'status': 'missing', 'value': None, 'sources': [],
                            'reason': 'Поздняя дата не задана',
                        }
                    source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
                    process = subprocess.run(
                        [sys.executable, str(SCRIPTS / 'prepare_project_return.py'), str(source),
                         '--run-dir', str(folder / 'revisions'), '--extended'], capture_output=True, text=True,
                    )
                    self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
                    revision = Path(json.loads(process.stdout)['revision'])
                    results = json.loads((revision / 'calculation.json').read_bytes())['scenarios']
                    late = results[1]
                    self.assertIsNone(late['sale_date'])
                    self.assertEqual(len(results), 3 if late_date else 2)
                    if late_date:
                        self.assertEqual(results[2]['sale_date'], late_date)
                    self.assertEqual(late['scheduled_due']['value'], 4_557_589.04)
                    self.assertEqual(late['uncovered_payment']['value'], 4_557_589.04)

                    pages = [' '.join(page.extract_text().split()) for page in PdfReader(revision / 'report.pdf').pages]
                    summaries = [page for page in pages if 'К уплате по графику' in page]
                    self.assertEqual(len(summaries), 1)
                    self.assertIn('Расчёт возврата по проектной сделке', summaries[0])
                    self.assertIn('Расчёт возврата по сценариям', pages[1])
                    self.assertTrue(any('Условия и арифметика проектного возврата' in page for page in pages))
                    for page in summaries:
                        self.assertIn('Без продажи на дату погашения 2027-06-25', page)
                        self.assertIn('Непокрытый платёж', page)
                        self.assertIn('1 092 410,96', page)
                        self.assertGreaterEqual(page.count('4 557 589,04'), 2)
                        if late_date:
                            self.assertIn('Продажа после срока платежа 2027-06-26', page)
                            self.assertIn('1 087 150,68', page)
                        else:
                            self.assertNotIn('Продажа после срока платежа', page)
                    text = ' '.join(pages)
                    self.assertNotIn('2027-06-24', text)
                    self.assertIn(
                        'Без продажи на дату погашения Дата расчёта: 2027-06-25 Погашение в сценарии: 0 ₽',
                        text,
                    )
                    if late_date is None:
                        self.assertNotIn('2027-06-26', text)

    @unittest.skipUnless(importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf'), 'PDF runtime unavailable')
    def test_public_payment_labels_follow_evidence_before_and_after_maturity(self):
        from pypdf import PdfReader

        terms = self.set_maturity_fixture()
        terms['scenarios'][1]['sale_date'] = {'status': 'missing', 'value': None, 'sources': []}
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder/'input.json'
            output = folder/'report.pdf'
            command = [sys.executable, str(SCRIPTS/'render_report.py'), str(source), str(output)]
            plan = ('План погашения по договору Дата: 2027-06-25; '
                    'Основной долг, ₽: 4 000 000; Проценты, ₽: 557 589,04')
            for as_of, executed in (('2026-11-19', False), ('2027-06-26', False), ('2027-06-26', True)):
                with self.subTest(as_of=as_of, executed=executed):
                    self.raw['as_of'] = as_of
                    if executed:
                        payment = copy.deepcopy(terms['scheduled_repayments'][0])
                        payment['principal']['value'] = 1_000_000
                        payment['interest']['value'] = 0
                        self.raw['sources'].append({'id': 'PAYMENT', 'title': 'Учебное подтверждение платежа',
                                                    'locator': 'Учебная выписка, строка 1', 'document_date': '2027-06-25'})
                        for field in payment.values():
                            field['sources'] = ['PAYMENT']
                        terms['repayments'] = [payment]
                        terms['opening_cash']['value'] = 1_000_000
                    source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
                    built = subprocess.run([*command, *archive_args(source)], capture_output=True, text=True)
                    self.assertEqual(built.returncode, 0, built.stderr)
                    text = ' '.join(' '.join(page.extract_text().split()) for page in PdfReader(output).pages)
                    self.assertIn(plan, text)
                    self.assertNotIn('Предыдущие погашения', text)
                    self.assertNotIn('Продажа после срока платежа', text)
                    self.assertIn('Без продажи на дату погашения Дата расчёта: 2027-06-25 Погашение в сценарии: 0 ₽', text)
                    if executed:
                        self.assertIn('Подтверждённые погашения Дата: 2027-06-25; Основной долг, ₽: 1 000 000', text)
                        self.assertIn('Погашение в сценарии: 3 557 589,04 ₽', text)
                    else:
                        self.assertNotIn('Подтверждённые погашения', text)
                        self.assertIn('Погашение в сценарии: 4 557 589,04 ₽', text)

    def test_unknown_does_not_become_zero_and_valuations_stay_separate(self):
        p=self.raw['project_return'];p['scenarios'][0]['sale_amount']={'status':'missing','value':None,'sources':[],'reason':'Нет цены продажи'}
        result=self.result();s=result['scenarios'][0]
        self.assertEqual(s['debt']['value'],1463100)
        self.assertIsNone(s['available']['value']);self.assertIsNone(s['balance']['value'])
        self.assertEqual(result['valuations'],{'market':2000000,'pledge':1400000,'cost':1390000})
        p['rates'][0]['annual_percent']={'status':'unverified','value':36.5,'sources':['DEAL'],'reason':'Условие не проверено'}
        self.assertIsNone(self.result()['scenarios'][0]['debt']['value'])
    def test_project_cost_basis_validates_scope_and_keeps_cash_results(self):
        raw = self.raw['project_return']
        baseline = self.result()
        scope = {'status': 'confirmed', 'value': 'Работы и материалы включены в строительную смету.',
                 'sources': ['DEAL']}
        land = {'status': 'confirmed', 'value': 500000, 'sources': ['DEAL']}
        raw['cost_basis'] = {'kind': 'construction_estimate', 'scope': scope}
        self.assertEqual(self.result(), baseline)
        raw['cost_basis'] = {'kind': 'full_project_cost',
                             'scope': dict(scope, value='Работы, материалы и покупка участка.'),
                             'included_land': land}
        self.assertEqual(self.result(), baseline)

        for invalid in (
                {'kind': 'unknown', 'scope': scope},
                {'kind': 'construction_estimate', 'scope': dict(scope, sources=[])},
                {'kind': 'construction_estimate', 'scope': scope, 'included_land': land},
                {'kind': 'full_project_cost', 'scope': scope},
                {'kind': 'full_project_cost', 'scope': scope, 'included_land': dict(land, sources=[])},
                {'kind': 'full_project_cost', 'scope': scope, 'included_land': dict(land, value=2000000)}):
            with self.subTest(invalid=invalid):
                raw['cost_basis'] = invalid
                with self.assertRaisesRegex(ValueError, 'cost_basis'):
                    self.result()

    @unittest.skipUnless(importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf'), 'PDF runtime unavailable')
    def test_project_cost_label_and_scope_follow_the_documents_in_the_public_pdf(self):
        from pypdf import PdfReader

        terms = self.raw['project_return']
        terms['valuations']['cost']['value'] = 4500000
        scope = {'status': 'confirmed', 'value': 'Работы и материалы.', 'sources': ['DEAL']}
        land = {'status': 'confirmed', 'value': 1650000, 'sources': ['DEAL']}
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder/'input.json'
            output = folder/'report.pdf'
            command = [sys.executable, str(SCRIPTS/'render_report.py'), str(source), str(output)]

            for kind, label, extra in (
                    ('construction_estimate', 'Строительная смета', {}),
                    ('full_project_cost', 'Полная себестоимость проекта', {'included_land': land})):
                with self.subTest(kind=kind):
                    scope_text = 'Работы, материалы и покупка участка.' if extra else 'Работы и материалы.'
                    terms['cost_basis'] = {'kind': kind, 'scope': dict(scope, value=scope_text), **extra}
                    source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
                    built = subprocess.run([*command, *archive_args(source)], capture_output=True, text=True)
                    self.assertEqual(built.returncode, 0, built.stderr)
                    pages = [' '.join(page.extract_text().split()) for page in PdfReader(output).pages]
                    appendix = next(page for page in pages if 'Стоимость по разным основаниям' in page)
                    self.assertIn(f'{label} 4 500 000 Состав затрат {scope_text}', appendix)
                    self.assertEqual('В том числе земля 1 650 000' in appendix, bool(extra))
                    self.assertIn('Продажа в срок / 2026-03-01 1 463 100 ₽ 1 900 000 ₽ 436 900 ₽', appendix)

    def test_project_valuation_uses_the_normalized_fact_without_changing_input(self):
        valuations = self.raw['project_return']['valuations']
        valuations['pledge'] = {'status': 'missing', 'value': None}
        normalized = normalize(self.raw)
        self.assertEqual(normalized['project_return']['valuations']['pledge'],
                         {'status': 'missing', 'value': None, 'sources': []})
        self.assertNotIn('sources', valuations['pledge'])
        self.assertEqual(normalize(normalized), normalized)

    @unittest.skipUnless(importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf'), 'PDF runtime unavailable')
    def test_full_pdf_keeps_project_terms_with_empty_valuation(self):
        from pypdf import PdfReader

        valuations = self.raw['project_return']['valuations']
        valuations['cost']['value'] = 0
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder/'input.json'
            output = folder/'report.pdf'
            command = [sys.executable, str(SCRIPTS/'render_report.py'), str(source), str(output)]

            def public():
                source.write_text(json.dumps(self.raw, ensure_ascii=False))
                return subprocess.run([*command, *archive_args(source)], capture_output=True, text=True)

            previous = None
            for source_fields in ({}, {'sources': []}):
                with self.subTest(source_fields=source_fields):
                    valuations['pledge'] = {'status': 'missing', 'value': None, **source_fields}
                    built = public()
                    self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
                    pdf = output.read_bytes()
                    if previous is not None:
                        self.assertEqual(pdf, previous)
                    previous = pdf

                    pages = [' '.join(page.extract_text().split()) for page in PdfReader(output).pages]
                    self.assertIn('Учебный расчёт проектного возврата', pages[0])
                    appendix = next(page for page in pages if 'Стоимость по разным основаниям' in page)
                    for line in ('Продажа в срок / 2026-03-01 1 463 100 ₽ 1 900 000 ₽ 436 900 ₽',
                                 'Поздняя продажа / 2026-04-01 1 549 900 ₽ 0 ₽ -1 549 900 ₽',
                                 'Рыночная стоимость 2 000 000 Договорная залоговая стоимость — Затраты по данным источника 0',
                                 'База дней Фактические дни / 365 День выдачи Исключён День погашения Включён',
                                 'Дата: 2026-02-01; Сумма, ₽: 500 000',
                                 'Дата: 2026-03-02; Годовая ставка, %: 73'):
                        self.assertIn(line, appendix)
                    self.assertNotIn('[DEAL]', ' '.join(pages))
                    self.assertNotIn('examples/project-return.json', ' '.join(pages))

            for source_fields in ({}, {'sources': []}):
                with self.subTest(source_fields=source_fields):
                    valuations['pledge'] = {'status': 'confirmed', 'value': 1400000, **source_fields}
                    rejected = public()
                    self.assertEqual(rejected.returncode, 2, rejected.stdout + rejected.stderr)
                    self.assertIn('valuations.pledge: подтверждённое значение требует источники',
                                  rejected.stderr)
                    self.assertEqual(output.read_bytes(), previous)

    def test_payment_allocation_and_contract_conventions(self):
        p=self.raw['project_return'];p['repayments'][0]['principal']['value']=2000000
        with self.assertRaises(ValueError):self.result()
        p['repayments']=[];p['tranches']=p['tranches'][:1];p['rates']=p['rates'][:1]
        p['scenarios'][0]['date']['value']='2026-01-01'
        self.assertEqual(self.result()['scenarios'][0]['debt']['value'],1000000)
        p['issue_day']['value']='include'
        self.assertEqual(self.result()['scenarios'][0]['debt']['value'],1001000)
    def test_leap_year_and_fractional_kopecks_accumulate(self):
        p=self.raw['project_return'];p['repayments']=[];p['debt_charges']=[]
        p['tranches']=p['tranches'][:1];p['rates']=p['rates'][:1]
        p['tranches'][0]['date']['value']='2024-02-28'
        p['rates'][0]['date']['value']='2024-02-28';p['rates'][0]['annual_percent']['value']=36.6
        p['day_count']['value']='actual_actual'
        for s in p['scenarios']:s['date']['value']='2024-03-01'
        self.assertEqual(self.result()['scenarios'][0]['debt']['value'],1002000)
        p['tranches'][0]['date']['value']='2026-01-01';p['tranches'][0]['amount']['value']=1
        p['rates'][0]['date']['value']='2026-01-01';p['rates'][0]['annual_percent']['value']=36.5
        p['day_count']['value']='actual_365_fixed'
        for s in p['scenarios']:s['date']['value']='2026-01-11'
        self.assertEqual(self.result()['scenarios'][0]['debt']['value'],1.01)

    def test_half_kopeck_after_partial_interest_payment_is_still_due(self):
        terms = self.raw['project_return']
        day = '2026-01-01'
        terms['day_count']['value'] = 'actual_365_fixed'
        terms['issue_day']['value'] = 'include'
        terms['debt_charges'] = []
        for group in ('tranches', 'rates', 'repayments'):
            terms[group] = terms[group][:1]
            terms[group][0]['date']['value'] = day
        terms['tranches'][0]['amount']['value'] = 109.50
        terms['rates'][0]['annual_percent']['value'] = 5
        for field in ('principal', 'charges'):
            terms['repayments'][0][field]['value'] = 0
        for scenario in terms['scenarios']:
            scenario['date']['value'] = day

        # One day accrues exactly 0.015 RUB. A 0.01 payment leaves 0.005
        # to round up. Paying the full rounded amount of 0.02 settles it.
        for paid, unpaid, debt in ((0.01, 0.01, 109.51), (0.02, 0, 109.50)):
            with self.subTest(paid=paid):
                terms['repayments'][0]['interest']['value'] = paid
                on_time = self.result()['scenarios'][0]
                self.assertEqual(on_time['trace'][0]['unpaid_interest'], unpaid)
                self.assertEqual(on_time['debt']['value'], debt)

    def test_same_day_issue_and_repayment_exclusions(self):
        p=self.raw['project_return']
        p['repayment_day']['value']='exclude';p['tranches']=p['tranches'][:1]
        p['repayments'][0]['date']['value']='2026-01-01'
        p['repayments'][0]['principal']['value']=1000000;p['repayments'][0]['interest']['value']=0
        for s in p['scenarios']:s['date']['value']='2026-01-01'
        result=self.result()['scenarios'][0]
        self.assertEqual(result['debt']['value'],0)
        self.assertEqual(result['trace'][0]['unpaid_interest'],0)
        p['repayments'][0]['principal']['value']=1000001
        with self.assertRaises(ValueError):self.result()

    def test_old_and_same_day_principal_have_correct_interest_base(self):
        p=self.raw['project_return'];p['repayment_day']['value']='exclude'
        p['tranches'][1]['date']['value']='2026-01-02'
        p['repayments'][0]['date']['value']='2026-01-02';p['repayments'][0]['interest']['value']=0
        for s in p['scenarios']:s['date']['value']='2026-01-02'
        # The first day was excluded. On day two, repayment settles old principal
        # first, and the excluded fresh tranche contributes no interest that day.
        for paid,expected in [(600000,900400),(1200000,300000),(1500000,0)]:
            with self.subTest(paid=paid):
                p['repayments'][0]['principal']['value']=paid
                self.assertEqual(self.result()['scenarios'][0]['debt']['value'],expected)
        p['repayments'][0]['principal']['value']=600000;p['issue_day']['value']='include'
        # Included first issue day adds 1000; second day base is 900000, adding900.
        self.assertEqual(self.result()['scenarios'][0]['debt']['value'],901900)
        p['issue_day']['value']='exclude';p['repayment_day']['value']='include'
        self.assertEqual(self.result()['scenarios'][0]['debt']['value'],901000)

    def test_future_incomplete_events_only_limit_dependent_dates(self):
        original=copy.deepcopy(self.raw);baseline=self.result()['scenarios'][0]
        for group in ('tranches','repayments','rates','debt_charges','costs','receipts'):
            with self.subTest(group=group):
                self.raw=copy.deepcopy(original);p=self.raw['project_return']
                row=copy.deepcopy((p[group] or p['costs'])[0])
                row['date']['value']='2026-05-01'
                for key in row:
                    if key!='date':row[key]={'status':'missing','value':None,'sources':[],'reason':'Условие будущего события не установлено'}
                p[group].append(row)
                earlier=self.result()['scenarios'][0]
                for key in ('debt','available','balance'):
                    self.assertEqual(earlier[key]['value'],baseline[key]['value'])
                affects_debt=group in {'tranches','repayments','rates','debt_charges'}
                affects_cash=group in {'tranches','repayments','costs','receipts'}
                # An event exactly on the calculation day is included.
                row['date']['value']='2026-03-01'
                current=self.result()['scenarios'][0]
                self.assertEqual(current['debt']['value'],None if affects_debt else baseline['debt']['value'])
                self.assertEqual(current['available']['value'],None if affects_cash else baseline['available']['value'])
                self.assertIsNone(current['balance']['value'])
                # Without a date the event may fall inside the window.
                row['date']={'status':'missing','value':None,'sources':[],'reason':'Дата события не установлена'}
                unknown=self.result()['scenarios'][0]
                self.assertEqual(unknown['debt']['value'],None if affects_debt else baseline['debt']['value'])
                self.assertEqual(unknown['available']['value'],None if affects_cash else baseline['available']['value'])

    @unittest.skipUnless(importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf'), 'PDF runtime unavailable')
    def test_project_revision_archives_the_input_used_for_calculation_and_pdf(self):
        from pypdf import PdfReader
        import prepare_project_return as publisher

        self.raw['title'] = 'Initial report'
        original = json.dumps(self.raw, ensure_ascii=False).encode('utf-8')
        changed = copy.deepcopy(self.raw)
        changed['title'] = 'Revised report'
        changed['project_return']['tranches'][1]['date']['value'] = '2026-02-02'
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / 'input.json'
            source.write_bytes(original)
            calculate = publisher.project_result

            def replace_source_after_read(normalized):
                source.write_text(json.dumps(changed, ensure_ascii=False), encoding='utf-8')
                return calculate(normalized)

            with patch.object(publisher, 'project_result', side_effect=replace_source_after_read):
                result = publisher.prepare(source, folder / 'revisions')
            revision = Path(result['revision'])
            archived = revision / 'report-input.json'
            self.assertEqual(json.loads(source.read_bytes())['title'], 'Revised report')
            self.assertEqual(archived.read_bytes(), original)
            calculation = json.loads((revision / 'calculation.json').read_bytes())
            self.assertEqual(calculation['scenarios'][0]['debt']['value'], 1463100)
            cover = PdfReader(revision / 'report.pdf').pages[0].extract_text()
            self.assertIn('Initial report', cover)
            self.assertNotIn('Revised report', cover)
            manifest = json.loads((revision / 'manifest.json').read_bytes())
            self.assertEqual(manifest['sha256']['report-input.json'], hashlib.sha256(original).hexdigest())

    @unittest.skipUnless(importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf'), 'PDF runtime unavailable')
    def test_public_revision_pdf_and_error_preserve_previous(self):
        from pypdf import PdfReader
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);src=base/'input.json';run=base/'run'
            def public():
                src.write_text(json.dumps(self.raw,ensure_ascii=False))
                return subprocess.run([sys.executable,str(SCRIPTS/'prepare_project_return.py'),str(src),'--run-dir',str(run),'--extended'],capture_output=True,text=True)
            first=public();self.assertEqual(first.returncode,0,first.stdout+first.stderr)
            revision=Path(json.loads(first.stdout)['revision']);pdf=revision/'report.pdf';original=pdf.read_bytes()
            text='\n'.join(p.extract_text() for p in PdfReader(pdf).pages)
            normalized_text = ' '.join(text.split())
            for expected in ('Расчёт возврата по проектной сделке','1 463 100','1 900 000','436 900','1 549 900','Рыночная стоимость','Затраты по данным источника'):
                self.assertIn(expected, normalized_text)
            self.assertNotIn('не гарантировано',text)
            manifest=json.loads((revision/'manifest.json').read_text())
            self.assertEqual(manifest['sha256']['report-input.json'],hashlib.sha256(src.read_bytes()).hexdigest())
            self.raw['project_return']['tranches'][1]['date']['value']='2026-02-02'
            second=public();self.assertEqual(second.returncode,0,second.stdout+second.stderr)
            self.assertEqual(len(list(run.glob('revision-*'))),2);self.assertEqual(pdf.read_bytes(),original)
            self.raw['project_return']['rates'][0]['annual_percent']['value']=-1
            failed=public();self.assertEqual(failed.returncode,2,failed.stdout+failed.stderr)
            self.assertEqual(len(list(run.glob('revision-*'))),2);self.assertEqual(pdf.read_bytes(),original)
            self.assertEqual(list(run.glob('.project-return-*')),[])

if __name__=='__main__':unittest.main()
