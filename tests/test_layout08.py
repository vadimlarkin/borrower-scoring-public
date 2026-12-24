"""Fixed investor layout with synthetic inputs only."""
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'))
try:
    import reportlab
    from PIL import Image
    from pypdf import PdfReader
except ImportError:
    PDF = False
else:
    PDF = True
    import investor_layout08 as layout
    from render_report import example, render
    from report_schema import normalize, ReportError


@unittest.skipUnless(PDF, 'PDF dependencies are not installed')
class LayoutTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.data = normalize(example())
        self.data['investor_view'] = {'persons': {
            person['id']: {'organizations': [], 'checks': []}
            for person in self.data['persons']}, 'hidden': []}

    def test_fixed_pages_and_links(self):
        content, gaps = layout.build(self.data, self.base)
        self.assertTrue(any(g.startswith('Нет фотографий залога') for g in gaps))
        self.assertEqual(content, layout.build(self.data, self.base)[0])
        reader = PdfReader(BytesIO(content), strict=True)
        self.assertEqual(len(reader.pages), 7)
        self.assertEqual([reader.get_destination_page_number(item) for item in reader.outline],
                         list(range(7)))
        self.assertEqual([reader.get_page_number(ref.get_object()['/Dest'][0].get_object())
                          for ref in reader.pages[0]['/Annots'] if '/Dest' in ref.get_object()], [3, 5, 6])
        for i, page in enumerate(reader.pages, 1):
            text = page.extract_text()
            self.assertNotIn('РАБОЧАЯ РЕДАКЦИЯ', text)
            self.assertIn(f'стр. {i} / 7', text)

    def test_missing_data_blocks_final(self):
        with self.assertRaisesRegex(ReportError, 'не заполнена'):
            layout.build(self.data, self.base, final=True)

    def test_reject_other_route(self):
        with self.assertRaisesRegex(ReportError, 'investor'):
            render(example(), self.base/'invalid.pdf', base_dir=self.base, layout08=True)

    def test_overflow(self):
        def draw(p):
            p.new('conclusion', 'Заключение и обязательства')
            p.lab('Выход за край листа', layout.W-1, 200)
        with patch.object(layout.investor_end, 'draw_conclusion', draw):
            with self.assertRaisesRegex(ReportError, 'за границы'):
                layout.build(self.data, self.base)

    def test_extra_page(self):
        def draw(p):
            p.new('conclusion', 'Заключение и обязательства')
            p.continuation()
        with patch.object(layout.investor_end, 'draw_conclusion', draw):
            with self.assertRaisesRegex(ReportError, 'семь страниц'):
                layout.build(self.data, self.base)
