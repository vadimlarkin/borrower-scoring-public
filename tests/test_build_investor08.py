"""Offline publication of form 0.8 from the installed full-report bundle."""

import io
import json
import sys
import unittest

from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

import test_build_full_report as full

sys.path.insert(0, str(full.SKILL / 'scripts'))
from build_investor08 import digest, inspect_form


class Investor08Tests(unittest.TestCase):
    def setUp(self):
        self.case = full.BuildFullReportTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.pdf = self.case.pdf
        self.directory = self.case.root / 'выдача'
        self.output = self.directory / 'investor.pdf'
        self.record = self.output.with_suffix('.verification.json')

    def form(self, *args, error=None):
        result = self.case.cli('build_investor08.py', self.pdf, self.directory, *args)
        if error is not None:
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_draft_replay_and_refusal_to_overwrite(self):
        source = self.case.build()
        original = self.case.snapshot()
        proof = self.form()
        self.assertEqual(proof, json.loads(self.record.read_bytes()))
        self.assertEqual(proof['layout_version'], 'investor-0.8-v2')
        self.assertEqual(proof['source_pdf_sha256'], source['pdf_sha256'])
        self.assertEqual(proof['manifest_sha256'], source['manifest_sha256'])
        self.assertEqual(proof['pdf_sha256'], full.digest(self.output))
        self.assertNotEqual(proof['pdf_sha256'], source['pdf_sha256'])
        self.assertFalse(proof['ready'])
        self.assertTrue(proof['layout_gaps'])
        pages = PdfReader(self.output).pages
        self.assertEqual(len(pages), 7)
        self.assertTrue(all('РАБОЧАЯ РЕДАКЦИЯ' not in page.extract_text() for page in pages))
        self.assertEqual(PdfReader(self.output).metadata['/ReviewStatus'], 'draft')
        self.assertFalse(proof['final'])
        self.assertEqual(proof, self.form('--check'))
        self.form('--final', error='investor-fields.json')
        self.output.write_bytes(self.pdf.read_bytes())
        self.form('--check', error='отличается')
        self.form(error='отличается')
        self.assertEqual(self.output.read_bytes(), self.pdf.read_bytes())
        self.assertEqual(self.case.snapshot(), original)

    def test_wrong_manifest_changed_answers_and_unsafe_output(self):
        source = self.case.build()
        record = self.pdf.with_suffix('.verification.json')
        saved = record.read_bytes()
        self.case.write(record, dict(source, manifest_sha256='0'*64))
        self.form(error='MANIFEST.json')
        record.write_bytes(saved)
        self.case.answers.write_bytes(self.case.answers.read_bytes() + b'\n')
        self.form(error='отличается')
        self.assertFalse(self.directory.exists())
        self.directory.mkdir()
        self.output.symlink_to(self.pdf)
        self.form(error='выходной путь')
        self.assertEqual(full.digest(self.pdf), source['pdf_sha256'])
        self.directory = self.case.base
        self.form(error='отдельная папка')

    def test_previous_is_required_for_replay(self):
        prior = self.case.base / 'prior.pdf'
        self.case.build(pdf=prior)
        self.case.build('--previous', prior)
        self.form(error='отличается')
        self.assertTrue(self.form('--previous', prior)['ok'])
        prior.write_bytes(prior.read_bytes() + b'\n')
        self.form('--check', '--previous', prior, error='предыдущ')


    def test_questions_linked_to_verified_input_and_checked_on_replay(self):
        source = self.case.build()
        questions = self.form('--questions')
        self.assertEqual(questions['input_sha256'], source['input_sha256'])
        self.assertEqual(len(questions['sections']), 6)
        self.assertFalse(self.directory.exists())
        fields = self.case.base / 'investor-fields.json'
        questions['sections'] = {k: {} for k in questions['sections']}
        questions['sections']['cover'] = {'repayment_type': 'В конце срока',
                                         'return_source': 'Поступления по договору.'}
        questions['sources']['cover'] = ['S']
        self.case.write(fields, questions)
        proof = self.form()
        self.assertEqual(proof['fields_sha256'], full.digest(fields))
        self.assertEqual(self.form('--check'), proof)
        fields.write_bytes(fields.read_bytes()+b' ')
        self.form('--check', error='отличается')
        questions['report_id'] = 'another'
        self.case.write(fields, questions)
        self.form('--check', error='другой сделке')


class FinalInspectionTests(unittest.TestCase):
    def test_final_requires_full_approval_complete_layout_and_seven_pages(self):
        buffer = io.BytesIO()
        canvas = Canvas(buffer, invariant=1)
        for i in range(7):
            canvas.drawString(40, 100, 'Training sheet ' + str(i+1))
            canvas.showPage()
        canvas.save()
        from pypdf import PdfWriter
        writer = PdfWriter(clone_from=io.BytesIO(buffer.getvalue()))
        writer.add_metadata({'/ReviewStatus': 'final'})
        marked = io.BytesIO()
        writer.write(marked)
        content = marked.getvalue()
        source = {'final': True, 'ready': True, 'pdf_sha256': '0'*64}
        result = {'mode': 'full', 'route': 'investor', 'ready': True, 'layout_version': 'investor-0.8',
                  'pages': 7, 'layout_gaps': [], 'sha256': digest(content)}
        self.assertTrue(inspect_form(content, result, source, True))
        for change in ({'ready': False}, {'final': False}, {'pdf_sha256': digest(content)}):
            with self.assertRaises(ValueError):
                inspect_form(content, result, dict(source, **change), True)
        for change in ({'layout_gaps': ['Нет графика']}, {'layout_version': 'investor-1'},
                       {'pages': 8}, {'ready': False}):
            with self.assertRaises(ValueError):
                inspect_form(content, dict(result, **change), source, True)
        with self.assertRaisesRegex(ValueError, 'маркировку'):
            inspect_form(content, result, source, False)
