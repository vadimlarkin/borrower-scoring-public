"""Exercise the offline comparable contract through the installed calculator entry point."""
import copy
import hashlib
import json
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CALCULATOR = ROOT / 'skills/borrower-scoring/modules/appraisal/scripts/calculate.py'


class AppraisalLocalRecordTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / 'Входные данные' / 'analogues.csv'
        self.source.parent.mkdir()
        self.input = self.source.parent / 'input.json'
        self.output = self.folder / 'result.json'
        rows = ['id;observed_on;area;price']
        comparables = []
        for index in range(5):
            identity = f'land-{index + 1}'
            price = 1_000_000 + 200_000 * index
            rows.append(f'{identity};2026-11-18;10;{price}')
            comparables.append({
                'id': identity,
                'observed_on': '2026-11-18',
                'source': 'Учебный CSV',
                'area': 10,
                'price': price,
                'adjustments': [
                    {'factor': 'bargaining', 'unit': 'percent', 'value': -10, 'reason': 'Торг для земли'},
                ],
            })
        self.source.write_text('\n'.join(rows) + '\n', encoding='utf-8')
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        for index, comparable in enumerate(comparables, 2):
            comparable['local_record'] = {'sha256': self.digest, 'row': index, 'path': self.source.name}
        self.data = {'kind': 'land', 'unit': 'сотка', 'as_of': '2026-11-19', 'task': 'Учебный расчёт',
                     'subject': {'area': 8, 'source': 'Учебная выписка'}, 'comparables': comparables}

    def run_calculator(self, data=None, *, output=None):
        self.input.write_text(json.dumps(self.data if data is None else data, ensure_ascii=False), encoding='utf-8')
        return subprocess.run(
            [sys.executable, str(CALCULATOR), str(self.input), '--output', str(output or self.output)],
            cwd=self.folder, capture_output=True, text=True,
        )

    def test_five_csv_rows_reproduce_exactly(self):
        first = self.run_calculator()
        self.assertEqual(first.returncode, 0, first.stderr)
        original = self.output.read_bytes()
        result = json.loads(original)
        self.assertEqual(Decimal(result['totals']['realistic_price']), Decimal('1008000'))
        self.assertEqual(Decimal(result['medians']['unit_price']), Decimal('140000'))
        self.assertEqual(len(result['comparables']), 5)
        for actual, supplied in zip(result['comparables'], self.data['comparables']):
            for key in ('id', 'local_record', 'observed_on', 'source'):
                self.assertEqual(actual[key], supplied[key])
            self.assertNotIn('url', actual)
        repeated = self.run_calculator()
        self.assertEqual(repeated.returncode, 0, repeated.stderr)
        self.assertEqual(self.output.read_bytes(), original)

    def test_duplicate_locators_and_ids_are_rejected(self):
        first, second = self.data['comparables'][:2]
        second['local_record'] = {'sha256': self.digest.upper(), 'row': 2}
        failed = self.run_calculator()
        self.assertEqual(failed.returncode, 2)
        self.assertIn('повторная строка или страница', failed.stderr)
        second['local_record']['row'] = 3
        second['id'] = first['id']
        failed = self.run_calculator()
        self.assertEqual(failed.returncode, 2)
        self.assertIn('повторный ID', failed.stderr)

    def test_rejects_malformed_provenance_and_dates(self):
        wrong_inputs = [
            ({'sha256': '12345'}, {}, 'local_record.sha256'),
            ({'row': 0}, {}, 'local_record.row'),
            ({'row': True}, {}, 'local_record.row'),
            ({'path': 'missing.csv'}, {}, 'не найден локальный файл'),
            ({'page': 2}, {}, 'ровно один локатор'),
            ({}, {'observed_on': '20261118'}, 'observed_on'),
            ({}, {'observed_on': '2026-11-31'}, 'observed_on'),
            ({}, {'observed_on': '2026-11-20'}, 'позже даты оценки'),
            ({}, {'url': 'https://example.org/listing/a'}, 'укажите url или local_record'),
        ]
        for record_changes, row_changes, expected in wrong_inputs:
            with self.subTest(record=record_changes, row=row_changes):
                invalid = copy.deepcopy(self.data)
                row = invalid['comparables'][0]
                row['local_record'].update(record_changes)
                row.update(row_changes)
                failed = self.run_calculator(invalid)
                self.assertEqual(failed.returncode, 2)
                self.assertIn(expected, failed.stderr)
                self.assertFalse(self.output.exists())

    def test_page_reference_and_web_inputs_keep_separate_provenance(self):
        web, local = self.data['comparables'][:2]
        self.data['comparables'] = [web, local]
        del web['local_record']
        web['url'] = 'https://example.org/listing/1'
        local['local_record'] = {'sha256': self.digest, 'page': 2}
        result = self.run_calculator()
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(self.output.read_bytes())['comparables']
        self.assertEqual(rows[0]['url'], web['url'])
        self.assertEqual(rows[1]['local_record'], local['local_record'])
        self.assertNotIn('url', rows[1])

        del local['local_record']
        local['url'] = 'ftp://example.org/listing/2'
        self.assertIn('неверный URL', self.run_calculator().stderr)
        local['url'] = web['url'] + '#copy'
        self.assertIn('повторный URL', self.run_calculator().stderr)
        local['url'] = 'http://example.org/listing/2'
        legacy = self.run_calculator()
        self.assertEqual(legacy.returncode, 0, legacy.stderr)

    def test_linked_file_tampering_and_overwrite_are_rejected(self):
        first = self.run_calculator()
        self.assertEqual(first.returncode, 0, first.stderr)
        original_output = self.output.read_bytes()
        original_source = self.source.read_bytes()
        conflicting = self.run_calculator(output=self.source)
        self.assertEqual(conflicting.returncode, 2)
        self.assertIn('Исходный файл аналога и результат должны различаться', conflicting.stderr)
        self.assertEqual(self.source.read_bytes(), original_source)

        self.source.write_bytes(original_source + b'\n')
        tampered = self.run_calculator()
        self.assertEqual(tampered.returncode, 2)
        self.assertIn('контрольная сумма локального файла не совпадает', tampered.stderr)
        self.assertEqual(self.output.read_bytes(), original_output)
