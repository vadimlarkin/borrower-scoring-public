import contextlib
import importlib.util
import io
from pathlib import Path
import shutil
import tempfile
import unittest

try:
    from reportlab.pdfgen import canvas
    from PIL import Image
    import pypdf  # noqa: F401
except ImportError:
    canvas = None

AVAILABLE = canvas is not None and shutil.which('pdftoppm') is not None
if AVAILABLE:
    spec = importlib.util.spec_from_file_location('compare_report_pdf', Path(__file__).parents[1] / 'scripts/compare_report_pdf.py')
    compare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compare)


def pdf(path, text='secret', url='https://example.org/a', colour='red', extra=False, image=None):
    c = canvas.Canvas(str(path), pagesize=(200, 200))
    c.drawString(10, 170, text)
    c.linkURL(url, (10, 160, 100, 180))
    c.setFillColor(colour)
    c.rect(10, 20, 50, 50, fill=1)
    if image:
        c.drawImage(str(image), 80, 20, 30, 30)
    if extra:
        c.showPage()
        c.drawString(10, 170, 'extra')
    c.save()


@unittest.skipUnless(AVAILABLE, 'requires reportlab, Pillow, pypdf and pdftoppm')
class CompareReportPdfTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.a = self.directory / 'a.pdf'
        self.b = self.directory / 'b.pdf'

    def compare_output(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = compare.compare(self.a, self.b)
        return result, output.getvalue()

    def test_equal_and_private(self):
        pdf(self.a)
        self.b.write_bytes(self.a.read_bytes())
        result, out = self.compare_output()
        self.assertEqual(result, 0)
        self.assertIn('Result: SAME', out)
        self.assertNotIn('secret', out)
        self.assertNotIn('example.org', out)

    def test_changes_detected(self):
        pdf(self.a)
        pdf(self.b, text='different', url='https://example.org/b', colour='blue', extra=True)
        result, out = self.compare_output()
        self.assertEqual(result, 1)
        self.assertIn('text DIFFERENT', out)
        self.assertIn('links DIFFERENT', out)
        self.assertIn('Page 2: missing', out)
        self.assertNotIn('visual 0/', out)
        self.assertNotIn('example.org', out)
        self.assertNotIn('secret', out)

    def test_embedded_image_change(self):
        im1, im2 = self.directory / '1.png', self.directory / '2.png'
        Image.new('RGB', (10, 10), 'red').save(im1)
        Image.new('RGB', (10, 10), 'blue').save(im2)
        pdf(self.a, image=im1)
        pdf(self.b, image=im2)
        result, out = self.compare_output()
        self.assertEqual(result, 1)
        self.assertIn('images DIFFERENT', out)
