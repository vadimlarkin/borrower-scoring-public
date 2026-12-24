"""The fixed form must stay bound to the detailed report even for draft replay."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'))
from investor_seven import read_form, legacy_skeleton as skeleton, reconcile, ReportError, SECTIONS


class Contract(unittest.TestCase):
    def setUp(self):
        self.raw = b'{"report_id":"demo","sources":[{"id":"S"}]}'
        self.form = skeleton(self.raw)
        self.assertEqual(list(self.form['sections']), list(SECTIONS))
        self.form['sections'] = {key: {} for key in SECTIONS}
        self.form['sections']['cover'] = {'return_source': 'Продажа помещений'}
        self.form['sources']['cover'] = ['S']

    def test_statement_source_belongs_to_parties(self):
        row = {'source_id': 'S'}
        self.form['sections']['parties'] = {'related_bfo': [row]}
        self.form['sources']['parties'] = ['S']
        raw = b'{"report_id":"demo","sources":[{"id":"S"},{"id":"T"}]}'
        form = skeleton(raw)
        form.update(sections=self.form['sections'], sources=self.form['sources'])
        read_form(raw, json.dumps(form))
        row['source_id'] = 'T'
        with self.assertRaises(ReportError):
            read_form(raw, json.dumps(form))

    def test_source_mismatch(self):
        self.assertEqual(list(read_form(self.raw, json.dumps(self.form))), ['cover'])
        with self.assertRaises(ReportError):
            read_form(self.raw+b' ', json.dumps(self.form))
        for bad in ([], ['unknown'], ['S','S'], [1]):
            self.form['sources']['cover'] = bad
            with self.assertRaises(ReportError):
                read_form(self.raw, json.dumps(self.form))

    def test_refuse_new_pages_and_unsafe_content(self):
        self.form['sections']['turnover'] = {}
        with self.assertRaises(ReportError):
            read_form(self.raw, json.dumps(self.form))
        del self.form['sections']['turnover']
        for value in ('См. стр. 8', '/Users/example/file', 'https://example.org'):
            self.form['sections']['cover']['return_source'] = value
            with self.assertRaises(ReportError):
                read_form(self.raw, json.dumps(self.form))

    def test_arithmetic_across_pages(self):
        data = {'sections': {'cover': {'fields': {'amount': {'value': 100}}}}}
        payments = {'principal': '100.00', 'interest': '15.10', 'total': '115.10'}
        sheets = {'project': {'payments': payments}, 'finance': {'new_loan': dict(payments)},
                  'conclusion': {'scheduled_payments': 115.10}}
        reconcile(data, sheets)
        for key in payments:
            with self.assertRaises(ReportError):
                reconcile(data, dict(sheets, project={'payments': dict(payments, **{key: '10'})}))

    def test_complete_seven_page_layout_is_reproducible(self):
        from io import BytesIO
        from pypdf import PdfReader
        import test_middle_seven
        from test_start_seven import start
        from test_end_seven import inputs
        from investor_layout08 import build

        fixture = test_middle_seven.MiddleSevenTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        data = fixture.data
        data.pop('working_copy', None)
        data['sections']['cover']['image'] = dict(fixture.property['photos'][0])
        sections = {**start(), **fixture.p.seven, **inputs()}
        sections['cover']['documents'] = ['Учебный договор']
        loan = sections['finance']['new_loan']
        loan.update(sections['project']['payments'])
        loan['plan'] = [{'date': '2026-09-01', 'amount': loan['total']}]
        sections['finance'].update(rate='24% годовых', term='До 01.09.2026')
        sections['conclusion']['scheduled_payments'] = loan['total']
        payload, gaps = build(data, fixture.case.base, final=True, seven=sections)
        self.assertEqual(gaps, [])
        self.assertEqual(payload, build(data, fixture.case.base, final=True, seven=sections)[0])
        pdf = PdfReader(BytesIO(payload))
        self.assertEqual([pdf.get_destination_page_number(x) for x in pdf.outline], list(range(7)))
        texts = [page.extract_text() for page in pdf.pages]
        self.assertEqual(len(texts), 7)
        self.assertEqual([i for i,t in enumerate(texts) if 'Чистый кредитовый оборот по месяцам' in t], [5])
        self.assertIn('Просрочка', texts[6])
        self.assertNotIn('Базовая ставка', texts[6])
        for page in texts:
            self.assertNotIn('стр. 8', page)
            self.assertNotIn('РАБОЧАЯ РЕДАКЦИЯ', page)
            self.assertNotIn('ОБРАЗЕЦ', page.splitlines())
