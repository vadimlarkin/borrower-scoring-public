"""Prevent the observed loss of approved loan terms during report revisions."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from report_fixtures import archive_args

SCRIPTS = Path(__file__).resolve().parents[1]/'skills/borrower-scoring/scripts'
sys.path.insert(0, str(SCRIPTS))
from report_acceptance import verify
from report_schema import ReportError
from render_report import example, render


class AgreedInputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.raw = {'loan': {'amount': 16019602.60, 'rate': 27, 'term': 300},
                    'scenario': 'without_owner_withdrawals'}
        self.agreement = {'schema_version': 1, 'checks': [
            {'path': '/loan/'+key, 'value': value, 'decision': 'Approved borrower terms'}
            for key, value in self.raw['loan'].items()] + [
            {'path': '/scenario', 'value': self.raw['scenario'], 'decision': 'Chosen final scenario'}]}

    def test_presentation_change_keeps_model(self):
        updated = deepcopy(self.raw)
        updated['requested_qualifications'] = ['Указана дата выписки.']
        verify(updated, self.agreement, self.root)

    def test_equal_numbers_keep_distinct_json_types(self):
        pairs = (
            (8000000.0, 8000000, True),
            (8000000, 8000000.0, True),
            (8000000.01, 8000000, False),
            (9007199254740992.0, 9007199254740993, False),
            (True, 1, False),
            (1.0, True, False),
            ('8000000', 8000000, False),
            ({'values': [8000000.0, True]}, {'values': [8000000, True]}, True),
            ({'values': [8000000.0, 1]}, {'values': [8000000, True]}, False),
        )
        for actual, expected, equal in pairs:
            with self.subTest(actual=actual, expected=expected):
                raw = {'value': actual}
                agreement = {'schema_version': 1, 'checks': [
                    {'path': '/value', 'value': expected, 'decision': 'Approved value'}]}
                if equal:
                    verify(raw, agreement, self.root)
                else:
                    with self.assertRaisesRegex(ValueError, 'Изменено согласованное значение: /value'):
                        verify(raw, agreement, self.root)

    def test_public_rerender_keeps_approved_loan_amount_on_both_pages(self):
        try:
            import pypdf
            import reportlab
        except ImportError:
            self.skipTest('PDF dependencies unavailable')

        raw = example()
        checks = []
        for section in ('cover', 'financial'):
            raw['sections'][section]['fields']['amount']['value'] = 8000000.0
            checks.append({'path': f'/sections/{section}/fields/amount/value',
                           'value': 8000000, 'decision': 'Approved synthetic loan amount'})
        (self.root/'agreed-inputs.json').write_text(json.dumps({'schema_version': 1, 'checks': checks}))
        src = self.root/'report.json'
        original = json.dumps(raw)
        src.write_text(original)
        output = self.root/'report.pdf'
        command = [sys.executable, str(SCRIPTS/'render_report.py'), str(src), str(output)]
        result = subprocess.run([*command, *archive_args(src)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

        approved_pdf = output.read_bytes()
        pages = pypdf.PdfReader(output).pages
        cover = ' '.join(pages[0].extract_text().split())
        financial = next(' '.join(page.extract_text().split()) for page in pages[1:]
                         if 'Финансовое состояние' in page.extract_text())
        self.assertIn('8 млн ₽ Сумма займа', cover)
        self.assertIn('Сумма займа 8 000 000 ₽', financial)

        for amount in ('8000000.01', '8000000.00000000001'):
            with self.subTest(amount=amount):
                src.write_text(original.replace('"value": 8000000.0', f'"value": {amount}'))
                rejected = subprocess.run([*command, *archive_args(src)], capture_output=True, text=True, check=False)
                self.assertEqual(rejected.returncode, 2, rejected.stderr)
                self.assertIn('Изменено согласованное значение: /sections/cover/fields/amount/value',
                              rejected.stderr)
                self.assertEqual(output.read_bytes(), approved_pdf)

    def test_lost_or_changed_term_fails(self):
        for key in ('amount', 'rate', 'term'):
            for operation in ('remove', 'change'):
                with self.subTest(key=key, operation=operation):
                    updated = deepcopy(self.raw)
                    if operation == 'remove': del updated['loan'][key]
                    else: updated['loan'][key] = 0
                    with self.assertRaises(ValueError): verify(updated, self.agreement, self.root)

    def test_switching_scenario_fails(self):
        self.raw['scenario'] = 'with_owner_withdrawals'
        with self.assertRaises(ValueError): verify(self.raw, self.agreement, self.root)

    def test_changed_calculation_fails(self):
        calc = self.root/'calculation.json'
        calc.write_text('{"withdrawals":0}')
        self.agreement['calculation_files'] = [{'path': calc.name,
            'sha256': hashlib.sha256(calc.read_bytes()).hexdigest()}]
        verify(self.raw, self.agreement, self.root)
        calc.write_text('{"withdrawals":343122.20}')
        with self.assertRaises(ValueError): verify(self.raw, self.agreement, self.root)

    def test_renderer_preserves_previous_pdf_on_lost_terms(self):
        try: import pypdf
        except ImportError: self.skipTest('pypdf unavailable')
        (self.root/'agreed-inputs.json').write_text(json.dumps(self.agreement))
        output = self.root/'report.pdf'
        output.write_bytes(b'previous reviewed PDF')
        del self.raw['loan']['amount']
        with self.assertRaises(ReportError): render(self.raw, output, base_dir=self.root)
        self.assertEqual(output.read_bytes(), b'previous reviewed PDF')

    def test_decision_required(self):
        del self.agreement['checks'][0]['decision']
        with self.assertRaises(ValueError): verify(self.raw, self.agreement, self.root)
