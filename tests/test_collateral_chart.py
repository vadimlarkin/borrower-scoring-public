"""Plan points and links must agree in the public full report."""
from copy import deepcopy
from datetime import date
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from report_fixtures import archive_args


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'skills/borrower-scoring/scripts'
sys.path.insert(0, str(SCRIPTS))
from collateral_chart import dated_series, package_rows
from project_return import planned_principal
from render_report import project_result
from report_schema import normalize


HAS_PDF = importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf')


def fact(value):
    return {'status': 'confirmed', 'value': value, 'sources': ['DEAL']}


def missing(reason):
    return {'status': 'missing', 'value': None, 'sources': [], 'reason': reason}


class CollateralChartTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads((ROOT / 'examples/project-return.json').read_bytes())
        self.raw['properties'] = [{
            'id': 'security', 'name': 'Учебный объект',
            'fields': {'market_value': fact(12_796_885.15), 'valuation_date': fact('2026-12-01')},
        }]
        terms = self.raw['project_return']
        terms.update(
            tranches=[{'date': fact('2026-11-25'), 'amount': fact(4_000_000)},
                      {'date': fact('2027-02-10'), 'amount': fact(4_000_000)}],
            rates=[{'date': fact('2026-11-25'), 'annual_percent': fact(0), 'basis': fact('Учебные условия')}],
            costs=[], receipts=[], debt_charges=[], repayments=[],
            scheduled_repayments=[{'date': fact('2027-06-25'), 'principal': fact(8_000_000),
                                   'interest': fact(0), 'charges': fact(0)}],
        )
        for scenario in terms['scenarios']:
            scenario.update(date=fact('2027-06-25'), sale_amount=fact(8_100_000), sale_expenses=fact(0))
        terms['scenarios'][0]['sale_date'] = fact('2027-06-25')
        terms['scenarios'][1]['sale_date'] = missing('Поздняя дата не определена')
        self.raw['as_of'] = '2026-12-01'

    def plan(self):
        normalized = normalize(self.raw)
        return project_result(normalized)['principal_schedule'], normalized

    def render(self, raw):
        from pypdf import PdfReader

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        report = folder / 'report.json'
        pdf = folder / 'report.pdf'
        report.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        run = subprocess.run([sys.executable, str(SCRIPTS / 'render_report.py'), str(report), str(pdf), *archive_args(report)],
                             capture_output=True, text=True, cwd=folder)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        reader = PdfReader(pdf)
        return reader, [' '.join(page.extract_text().split()) for page in reader.pages]

    def assert_graph_link(self, reader, text, label, target):
        origin = next(i for i, page in enumerate(text) if 'Заключение и обязательства' in page)
        self.assertIn(label, text[origin])
        targets = [ref.get_object()['/Dest'][0].idnum for ref in reader.pages[origin]['/Annots']
                   if '/Dest' in ref.get_object()]
        self.assertIn(reader.pages[target].indirect_reference.idnum, targets)

    def test_complete_coverage_checks_each_month_and_maturity(self):
        from collateral_chart import coverage_inputs
        from render_report import example,report_contents
        raw=example()
        def point(month,before,plan,late):
            return {k:dict(fact(v),sources=['D01'],unit='мес.' if k=='month' else '₽')
                    for k,v in zip(('month','before','plan','late'),(month,before,plan,late))}
        self.assertFalse(report_contents(normalize(raw))['collateral_chart']['ready'])
        raw['sections']['project']['coverage']=[point(i,0 if i in (0,13) else 12240000,
            12000000 if i<12 else 0,12000000+300000*i) for i in range(14)]
        data=normalize(raw)
        scenario,missing=coverage_inputs(data)
        self.assertFalse(missing)
        self.assertEqual(scenario[1:],(12,24000000,16800000))
        if HAS_PDF:
            from render_report import render
            from pypdf import PdfReader
            with tempfile.TemporaryDirectory() as folder:
                out=Path(folder)/'chart.pdf'
                render(raw,out,legacy_financial=True,final=True)
                text=' '.join(page.extract_text() for page in PdfReader(out).pages)
                for label in ('Долг и стоимость залога','При просрочке','По графику 0 ₽','Срок погашения · 12 мес.'):
                    self.assertIn(label,text)
        with self.assertRaises(ValueError):
            data['sections']['project']['coverage'].pop(5)
            coverage_inputs(data)

    @unittest.skipUnless(HAS_PDF,'PDF runtime unavailable')
    def test_final_requires_chart_and_preserves_last_pdf(self):
        from render_report import example, render, ReportError
        with tempfile.TemporaryDirectory() as folder:
            out=Path(folder)/'last.pdf'
            out.write_bytes(b'previous')
            with self.assertRaisesRegex(ReportError,'Долг и стоимость залога'):
                render(example(),out,legacy_financial=True,final=True)
            self.assertEqual(out.read_bytes(),b'previous')

    def test_plan_and_independent_market_observation_keep_their_dates(self):
        plan, normalized = self.plan()
        self.assertEqual(plan, [
            {'date': '2026-11-25', 'principal': 4_000_000},
            {'date': '2027-02-10', 'principal': 8_000_000},
            {'date': '2027-06-25', 'principal': 0},
        ])
        rows = dated_series(package_rows(normalized, normalized['properties'], plan))
        self.assertEqual(rows, [
            (date(2026, 11, 25), {'debt': 4_000_000}),
            (date(2026, 12, 1), {'market': 12_796_885.15}),
            (date(2027, 2, 10), {'debt': 8_000_000}),
            (date(2027, 6, 25), {'debt': 0}),
        ])

    def test_multi_item_package_reuses_only_the_matching_valuation_observation(self):
        asset = self.raw['properties'][0]
        asset['debt_chart'] = [
            {'date': fact('2027-02-10'), 'market': fact(12_796_885.15), 'debt': fact(8_000_000)},
        ]
        other = {'id': 'land', 'name': 'Участок',
                 'fields': {'market_value': fact(2_000_000), 'valuation_date': fact('2026-12-01')}}
        self.raw['properties'].append(other)
        self.raw['project_return']['valuations']['market'] = fact(12_796_885.15)
        plan, normalized = self.plan()
        combined = package_rows(normalized, normalized['properties'], plan)
        self.assertEqual(combined['2026-12-01'], {'market': 12_796_885.15})
        self.assertEqual(combined['2027-02-10'], {'debt': 8_000_000})
        self.assertEqual(combined['2027-06-25'], {'debt': 0})

    def test_unknown_tranche_stops_dependent_totals_and_same_day_payments_count_once(self):
        terms = self.raw['project_return']
        terms['tranches'][1]['amount'] = missing('Неизвестен размер второго транша')
        plan, _ = self.plan()
        self.assertEqual([row['principal'] for row in plan], [4_000_000, None, None])
        # Two records for the same contractual principal payment cannot consume it twice.
        date_1, date_2 = date(2026, 1, 1), date(2026, 2, 1)
        events = {'tranches': [{'date': date_1, 'amount': 10}],
                  'repayments': [{'date': date_2, 'principal': 6}]}
        planned = planned_principal(events, [{'date': date_2, 'principal': 10}])
        self.assertEqual([row['principal'] for row in planned], [10, 0])

    @unittest.skipUnless(HAS_PDF, 'PDF runtime unavailable')
    def test_two_series_and_zero_are_visible_and_navigation_lands_on_chart(self):
        reader, pages = self.render(self.raw)
        index = next(i for i, page in enumerate(pages) if 'Плановый основной долг: 0 ₽ на 25.06.2027' in page)
        text = pages[index]
        self.assertIn('Рыночная оценка: 12 796 885,15 ₽ на 01.12.2026', text)
        self.assertNotIn('Договорная залоговая стоимость:', text)
        self.assertIn('25.11.2026', text)
        self.assertIn('10.02.2027', text)
        self.assertIn('4,00', text)
        self.assertIn('8,00', text)
        self.assert_graph_link(reader, pages, 'График долга и обеспечения', index)

    @unittest.skipUnless(HAS_PDF, 'PDF runtime unavailable')
    def test_multiple_objects_share_one_debt_series_and_keep_only_dated_values(self):
        self.raw['properties'].append({'id': 'second', 'name': 'Вторая часть обеспечения',
                                       'fields': deepcopy(self.raw['properties'][0]['fields'])})
        reader, pages = self.render(self.raw)
        matches = [i for i, page in enumerate(pages) if 'Плановый основной долг:' in page]
        self.assertEqual(len(matches), 1)
        self.assertIn('Плановый долг по пакету обеспечения', pages[matches[0]])
        self.assert_graph_link(reader, pages, 'График планового долга', matches[0])

    @unittest.skipUnless(HAS_PDF, 'PDF runtime unavailable')
    def test_legacy_partial_series_and_empty_chart_render_without_false_link(self):
        del self.raw['project_return']
        item = self.raw['properties'][0]
        item.pop('fields')
        item['debt_chart'] = [{'date': fact(day), 'debt': amount} for day, amount in (
            ('2026-11-25', fact(4_000_000)), ('2027-02-10', missing('Нет суммы')), ('2027-06-25', fact(0)),
        )]
        reader, pages = self.render(self.raw)
        index = next(i for i, page in enumerate(pages) if 'Долг: 0 ₽ на 25.06.2027' in page)
        self.assert_graph_link(reader, pages, 'График долга', index)
        item['debt_chart'] = [{'date': fact('2026-11-25'), 'debt': missing('Нет суммы')}]
        _, pages = self.render(self.raw)
        joined = '\n'.join(pages)
        self.assertNotIn('График долга', joined)
        self.assertNotIn('Недостаточно данных для графика', joined)
