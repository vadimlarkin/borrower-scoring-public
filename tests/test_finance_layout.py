"""Closing pages of the seven-page investor layout, using synthetic data only."""
from io import BytesIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'))
from report_schema import normalize
try:
    from pypdf import PdfReader
    from investor_end import draw_conclusion, draw_finance
    from investor_pdf import InvestorPages
    from render_report import LIMIT, load_assets
    PDF = True
except ImportError:
    PDF = False


def fact(v):
    return {'status': 'confirmed', 'value': v, 'sources': ['doc']}


@unittest.skipUnless(PDF, 'PDF dependencies unavailable')
class FinanceLayoutTests(unittest.TestCase):
    def setUp(self):
        data = normalize({'mode': 'full', 'schema_version': 1, 'publication_version': 1,
                          'composition': 'investor', 'subject': 'Демо', 'as_of': '2026-03-10',
                          'report_id': 'example', 'title': 'Учебный отчёт', 'sections': {},
                          'sources': [{'id': 'doc', 'title': 'Выписка', 'locator': 'стр. 1'}]})
        self.p = InvestorPages(data, load_assets())
        self.p.gaps = []
        self.sections = data['sections']

    def pages(self):
        self.p.end()
        return [' '.join(PdfReader(BytesIO(pg['data'])).pages[0].extract_text().split())
                for pg in self.p.pages]

    def test_legacy_bank_totals_not_relabelled_in_ip_sheet(self):
        self.p.data['archive_tables'] = {'months': [('2026-01', (0, 0, 110)), ('2026-02', (0, 205, 200))]}
        self.sections['financial']['fields']['summary'] = fact('Счета. «Сверены две выписки.»')
        draw_finance(self.p, Path('.'))
        draw_conclusion(self.p)
        finance, conclusion = self.pages()
        self.assertIn('Счета. «Сверены две выписки.»', finance)
        self.assertNotIn('Обороты по выпискам', finance)
        self.assertIn('Заключение и обязательства', conclusion)
        self.assertNotIn('Чистый кредитовый оборот по месяцам', finance)
        self.assertNotIn('Выручка', finance)
        self.assertIn('Нет сведений о действующих обязательствах', self.p.gaps)

    def test_long_table_does_not_add_pages_or_leave_orphan_heading(self):
        row = dict(creditor=fact('Демо'), principal=fact(20), due={}, security={})
        self.sections['conclusion']['obligations'] = [row]*100
        draw_conclusion(self.p)
        self.assertLessEqual(self.p.t, LIMIT)
        page, = self.pages()
        self.assertNotIn('Действующие обязательства', page)
        self.assertTrue(any('Действующие обязательства' in gap for gap in self.p.gaps))

    def test_no_sales_or_recommendation_from_empty_records(self):
        draw_finance(self.p, Path('.'))
        draw_conclusion(self.p)
        self.assertEqual(len(self.pages()), 2)
        self.assertIn('Нет заключения по сделке', self.p.gaps)
        self.assertIn('Нет показателей для финансового отчёта', self.p.gaps)
