"""Saved bank reconciliations and financial projection of a full investor report."""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'))
from investor_facts import verify
from investor_flows import read, reference
from report_schema import normalize, ReportError
try:
    from pypdf import PdfReader
    from reportlab.pdfgen.canvas import Canvas
    from investor_finance import draw, has_finance, sheet_lines, summary_lines
    from render_report import Pages, W, H, load_assets
    PDF = True
except ImportError:
    PDF = False


class InvestorFinanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.raw = {'mode': 'full', 'schema_version': 1, 'publication_version': 1,
                    'composition': 'investor', 'subject': 'Учебная компания', 'as_of': '2026-03-10',
                    'report_id': 'example', 'title': 'Учебный отчёт', 'sections': {'financial': {}},
                    'sources': [{'id': 'doc', 'title': 'Выписка', 'locator': 'стр. 1'}]}

    def save(self, data, name='monthly.json', **extra):
        (self.base/name).write_bytes(data.encode())
        ref = dict(subject=self.raw['subject'], start='2026-01-03', end='2026-02-24',
                   basis='Выписка по расчётному счёту.', path=name,
                   sha256=sha256(data.encode()).hexdigest(), incoming=2.05, outgoing=3)
        ref.update(extra)
        self.raw['sections']['financial']['bank_flows'] = ref
        return ref

    def test_hash_subject_period_and_approved_totals(self):
        ref = self.save('{"2026-01":[2.05,0,2.05],"2026-02":[0,3,-3]}')
        data = normalize(self.raw)
        pin = {'path': '/sections/financial/bank_flows', 'value': ref, 'decision': 'По выписке'}
        agreement = {'checks': [pin], 'calculation_files': [dict(path=ref['path'], sha256=ref['sha256'])]}

        def check(saved):
            verify(data, self.raw, saved, self.base, self.base/'report.pdf')

        check(agreement)
        for key in ('checks', 'calculation_files'):
            with self.assertRaises(ReportError):
                check({**agreement, key: []})
        for change in (dict(subject='Другая компания'), dict(end='2026-03-11'),
                       dict(path='../monthly.json'), dict(outgoing=3.001)):
            with self.assertRaises(ReportError):
                reference({**ref, **change}, data)
        for change in (dict(incoming=2.06), dict(start='2025-12-01')):
            with self.assertRaises(ReportError):
                read({**ref, **change}, self.base)
        (self.base/ref['path']).write_bytes(b'{}')
        with self.assertRaises(ReportError):
            check(agreement)

    def test_no_duplicate_missing_or_false_month(self):
        for content in ('{"2026-01":[0,0,0],"2026-01":[2.05,3,-0.95],"2026-02":[0,0,0]}',
                        '{"2026-01":[2.05,3,-0.94],"2026-02":[0,0,0]}',
                        '{"2026-01":[true,3,-2],"2026-02":[1.05,0,1.05]}',
                        '{"2026-01":[2.05,3,-0.95],"2026-03":[0,0,0]}'):
            with self.assertRaises(ReportError):
                read(self.save(content, end='2026-03-01' if '03' in content else '2026-02-24'), self.base)

    def test_csv_checks_every_group_including_excluded_transfers(self):
        csv = ('\ufeffМесяц;Группа;Операций;Приход;Расход;Разница\n'
               '2026-01;Перевод;2;1,00;1,00;0,00\n'
               '2026-02;Расчёты;2;2,05;3,00;-0,95\n'
               'Всего;Расчёты;2;2,05;3,00;-0,95\n'
               'Всего;Перевод;2;1,00;1,00;0,00\n')
        ref = self.save(csv, 'flows.csv', exclude_groups=['Перевод'])
        self.assertEqual(read(ref, self.base), [('2026-01', 0, 0), ('2026-02', Decimal('2.05'), 3)])
        for bad in (csv.replace('Всего;Перевод;2', 'Всего;Перевод;3'), csv.replace('-0,95', '-0,96')):
            with self.assertRaises(ReportError):
                read(self.save(bad, 'flows.csv', exclude_groups=['Перевод']), self.base)

    @unittest.skipUnless(PDF, 'PDF dependencies unavailable')
    def test_chart_preserves_zero_net_and_separate_debt(self):
        self.assertFalse(has_finance(normalize(self.raw)))
        self.save('{"2026-01":[0,0,0],"2026-02":[2.05,3,-0.95]}')
        debt = {'status': 'confirmed', 'value': 0, 'unit': '₽', 'sources': ['doc']}
        self.raw['sections']['financial']['current_debt'] = {
            'bank_principal': debt, 'unrelated_nonbank_principal': dict(debt, value=65)}
        data = normalize(self.raw)
        original = deepcopy(data)
        p = Pages(data, load_assets())
        draw(p, self.base)
        p.end()
        self.assertEqual(original, data)
        self.assertEqual(len(p.pages), 1)
        page = PdfReader(BytesIO(p.pages[0]['data'])).pages[0]
        text = ' '.join(page.extract_text().split())
        for match in ('Янв 2026 г. 0,00 0,00 0,00', 'Фев 2026 г. 2,05 3,00 -0,95',
                      'Итого 2,05 3,00 -0,95',
                      'Банковские 0 ₽', 'Небанковские, кроме связанных 65 ₽'):
            self.assertIn(match, text)
        self.assertNotIn('Выручка', text)
        bars = [float(args[2]) for args, op in page.get_contents().operations
                if op == b're' and args[3] == 5]
        self.assertEqual(len(bars), 2)
        self.assertAlmostEqual(bars[0]/bars[1], 2.05/3, places=5)

    @unittest.skipUnless(PDF, 'PDF dependencies unavailable')
    def test_empty_graph_and_unavailable_debt_removed_from_saved_sheet(self):
        load_assets()
        stream = BytesIO()
        c = Canvas(stream, pagesize=(W, H))
        c.setFont('Body', 9)
        for i, line in enumerate(('Денежные потоки', 'Поступления', 'Выручка', '—', 'Итого', '—',
                                  'Списания', 'Налоги', '0 млн ₽', 'Итого', '0 млн ₽',
                                  'Выручка от основного вида деятельности по месяцам (млн ₽)',
                                  'Среднее за полный месяц: —', '—', '01.26', '1-18',
                                  'Остатки основного долга по кредитам и займам', 'Банки · 01.02.2026',
                                  '2 млн ₽', 'Связанные лица · —', 'Кредитная нагрузка',
                                  'Итого за период', '3 млн ₽')):
            c.drawString(36, H-30-i*14, line)
        c.save()
        text = ' '.join(sheet_lines(stream.getvalue()))
        for absent in ('Выручка', 'Среднее', 'Связанные лица', '—'):
            self.assertNotIn(absent, text)
        for kept in ('Налоги 0 млн ₽', 'Банки · 01.02.2026 2 млн ₽', 'Итого за период 3 млн ₽'):
            self.assertIn(kept, text)

    @unittest.skipUnless(PDF, 'PDF dependencies unavailable')
    def test_only_complete_displayed_quotes_are_removed(self):
        quote = 'Долг составил 10 ₽.'
        summary = 'ОКБ. «' + quote + '»\nСумма по справке 11 ₽.'
        data = normalize(self.raw)
        data['sections']['financial']['fields']['summary'] = dict(status='confirmed', value=summary)
        data['working_copy'] = {'findings': [dict(person='p', topic=dict(value='ОКБ'), conclusion=dict(value=quote))]}
        data['investor_view'] = {'persons': {'p': {'checks': [dict(key='credit', display=quote)]}}}
        self.assertEqual(summary_lines(data), ['Сумма по справке 11 ₽.'])
        data['investor_view']['persons']['p']['checks'].clear()
        self.assertEqual(summary_lines(data), summary.splitlines())
