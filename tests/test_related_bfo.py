"""Related-company statements on fixed page five, using synthetic inputs."""
from copy import deepcopy
from io import BytesIO
import unittest

import test_investor_pdf as sample
import test_middle_seven as middle

if sample.HAS_PDF:
    from pypdf import PdfReader
    from investor_middle import CHECKS, draw_parties, validate_middle
    from investor_middle_inputs import related_bfo
    from investor_pdf import InvestorPages, content_image, load_assets
    from render_report import LIMIT, ReportError


@unittest.skipUnless(sample.HAS_PDF, 'PDF dependencies are not installed')
class RelatedBfoTests(unittest.TestCase):
    def setUp(self):
        fixture = middle.MiddleSevenTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.data = fixture.data
        self.seven = fixture.p.seven
        self.parties = self.seven['parties']
        self.row = dict(name='ООО Учебное', inn='1234567890', relation='Участие в капитале',
                        year=2025, revenue=12345000, net_profit=-2550000,
                        assets=1000000, equity=None, source_id='D01')

    def render(self):
        page = InvestorPages(self.data, load_assets(), image_reader=content_image)
        page.seven = self.seven
        page.gaps = []
        draw_parties(page)
        page.end()
        self.assertEqual(len(page.pages), 1)
        self.assertLessEqual(page.t, LIMIT)
        content = page.pages[0]['data']
        text = sample.words(PdfReader(BytesIO(content)).pages[0].extract_text())
        return content, text, page.gaps

    def test_partial_and_negative_figures_with_checks(self):
        second = dict(self.row, name='АО Учебное', inn='0987654321', revenue=0,
                      net_profit=None, assets=None, equity=-120000)
        self.parties['related_bfo'] = [self.row, second]
        self.assertFalse(validate_middle(self.seven))
        _, text, gaps = self.render()
        self.assertFalse(gaps)
        title = 'Связанные общества · БФО за 2025 год'
        self.assertLess(text.index('Чем занимается заёмщик'), text.index(title))
        self.assertLess(text.index(title), text.index('Результаты проверок'))
        for value in ('ООО Учебное', 'АО Учебное', 'Участие в капитале', 'млн ₽',
                      '12,345', '-2,55', '-0,12', '0', *CHECKS.values()):
            self.assertIn(value, text)
        self.assertNotIn('—', text.split(title)[1])

    def test_hide_missing_columns_and_preserve_small_loss(self):
        self.parties['related_bfo'] = [dict(self.row, net_profit=-100)]
        _, text, gaps = self.render()
        block = text.split('БФО за 2025 год')[1].split('Результаты проверок')[0]
        self.assertNotIn('Капитал', block)
        self.assertIn('-0,0001', block)
        self.assertFalse(gaps)

    def test_empty_and_all_unknown_do_not_change_layout(self):
        original, _, _ = self.render()
        self.parties['related_bfo'] = []
        self.assertEqual(self.render()[0], original)
        self.parties['related_bfo'] = [dict(self.row, revenue=None, net_profit=None,
                                           assets=None, equity=None)]
        self.assertEqual(self.render()[0], original)

    def test_rejects_malformed_rows_and_missing_sources(self):
        for key, value in (('name', ''), ('inn', '123456789012'), ('relation', None),
                           ('year', 2024), ('year', '2025'), ('source_id', 'absent'),
                           ('revenue', -1), ('assets', -1), ('net_profit', 1.001),
                           ('equity', float('nan'))):
            with self.subTest(key=key, value=value):
                self.parties['related_bfo'] = [dict(self.row, **{key: value})]
                with self.assertRaises(ReportError):
                    related_bfo(self.parties, self.data)
        self.parties['related_bfo'] = [self.row, deepcopy(self.row)]
        with self.assertRaises(ReportError):
            validate_middle(self.seven)

    def test_overflow_fails_final_layout_and_preserves_checks(self):
        self.parties['related_bfo'] = [dict(self.row, inn=f'{i:010}') for i in range(30)]
        _, text, gaps = self.render()
        self.assertTrue(gaps)
        self.assertNotIn('Связанные общества', text)
        for label in CHECKS.values():
            self.assertIn(label, text)
