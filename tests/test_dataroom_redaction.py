import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = (Path(__file__).resolve().parents[1] / 'skills' / 'borrower-scoring'
          / 'scripts' / 'redact_dataroom_pdf.py')
PDF_TOOLS = shutil.which('pdftoppm') and all(find_spec(lib) for lib in ('PIL', 'pypdf', 'reportlab'))


@unittest.skipUnless(PDF_TOOLS, 'PDF environment requires Poppler, ReportLab, Pillow and pypdf')
class DataroomRedactionTests(unittest.TestCase):
    def test_raster_copy_removes_third_party_text_and_hidden_data_but_preserves_page(self):
        from PIL import Image, ImageChops
        from pypdf import PdfReader, PdfWriter
        from reportlab.pdfgen.canvas import Canvas

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            visible = root / 'visible.pdf'
            original = root / 'original.pdf'
            copy = root / 'copy.pdf'
            private = 'THIRD-PARTY-SELLER-0000'
            maker = Canvas(str(visible), pagesize=(360, 240))
            maker.drawString(32, 180, 'BORROWER: TEST BORROWER')
            maker.drawString(32, 140, private)
            maker.drawString(32, 100, 'Subject: construction of house')
            maker.drawString(32, 70, 'Price: RUB 200,000')
            maker.showPage()
            maker.save()
            writer = PdfWriter(clone_from=visible)
            writer.add_metadata({'/Subject': private})
            writer.add_attachment('private.txt', private.encode())
            with original.open('wb') as stream:
                writer.write(stream)
            sha = hashlib.sha256(original.read_bytes()).hexdigest()

            def run(*args, check=True):
                return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                                      capture_output=True, text=True, check=check)

            preview = json.loads(run('preview', original, root / 'before', '--dpi', 200).stdout)
            self.assertEqual(preview['source_sha256'], sha)
            wrong = {'source_sha256': '0' * 64, 'dpi': 200, 'pages': {'1': [[70, 234, 620, 296]]}}
            boxes = root / 'boxes.json'
            boxes.write_text(json.dumps(wrong))
            self.assertNotEqual(run('redact', original, boxes, copy, check=False).returncode, 0)
            self.assertFalse(copy.exists())
            boxes.write_text(json.dumps({**wrong, 'source_sha256': sha}))
            result = json.loads(run('redact', original, boxes, copy).stdout)
            self.assertEqual(result['original_sha256'], sha)
            self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), sha)

            reader = PdfReader(copy)
            self.assertEqual(len(reader.pages), 1)
            self.assertEqual(reader.pages[0].extract_text(), '')
            self.assertNotIn('/Annots', reader.pages[0])
            self.assertNotIn('/AcroForm', reader.root_object)
            self.assertEqual(dict(reader.attachments), {})
            self.assertNotIn(private, str(reader.metadata))
            self.assertNotIn(private.encode(), copy.read_bytes())

            run('preview', copy, root / 'after', '--dpi', 200)
            with Image.open(root / 'before/page-1.png') as before, Image.open(root / 'after/page-1.png') as after:
                self.assertEqual(after.size, before.size)
                self.assertEqual(after.getpixel((320, 252)), (0, 0, 0))
                kept = (70, 130, 650, 182)
                embedded = reader.pages[0].images[0].image
                self.assertIsNone(ImageChops.difference(before.crop(kept), embedded.crop(kept)).getbbox())
                self.assertEqual(embedded.crop((70, 234, 620, 296)).getextrema(), ((0, 0),) * 3)


if __name__ == '__main__':
    unittest.main()
