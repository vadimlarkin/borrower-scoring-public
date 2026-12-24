"""One-sheet cover and numbered internal links for the seven-page form."""
from io import BytesIO
import unittest

import test_investor_pdf as sample

if sample.HAS_PDF:
    from investor_cover import cover
    from investor_pdf import InvestorPages
    from report_schema import ReportError


@unittest.skipUnless(sample.HAS_PDF, 'PDF dependencies are not installed')
class CoverTests(unittest.TestCase):
    def setUp(self):
        data = sample.normalize(sample.example())
        self.page = InvestorPages(data, sample.load_assets())
        self.page.gaps = []
        self.section = data['sections']['cover']

    def render(self):
        cover(self.page)
        self.page.end()
        entry, = self.page.pages
        pdf = sample.PdfReader(BytesIO(entry['data']))
        return sample.words(pdf.pages[0].extract_text())

    def test_sections_and_links(self):
        self.page.data['persons'][1]['roles'] = ['поручитель', 'залогодатель']
        text = self.render()
        for label in ('Суть проекта', 'Условия займа', 'Погашение', 'Залоговая стоимость',
                      'Заёмщик и поручители', 'Поручитель', 'Документы', 'Источник возврата займа'):
            self.assertIn(label, text)
        self.assertIn(self.section['fields']['borrower_summary']['value'], text)
        self.assertNotIn(self.section['fields']['conclusion']['value'], text)
        self.assertNotIn('Поручитель, залогодатель', text)
        self.assertIn('ОБРАЗЕЦ', text)
        self.assertEqual([key for key, _, _ in self.page.numbered_links[0]],
                         ['album', 'financial', 'conclusion'])

    def test_gaps_stay_out_of_print(self):
        self.section['fields']['conclusion'].update(status='unverified', value='Не печатать')
        self.section['presented_documents'] = []
        text = self.render()
        self.assertNotIn('Не печатать', text)
        self.assertIn('Документы', text)
        self.assertIn('Источник возврата займа: нет согласованного текста титула', self.page.gaps)
        self.assertIn('Документы', self.page.gaps)

    def test_oversized_inventory_cannot_be_truncated(self):
        self.section['documents'] *= 80
        with self.assertRaises(ReportError):
            self.render()
