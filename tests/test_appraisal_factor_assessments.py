"""Check documented factor comparisons through the appraisal command."""
import json
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CALCULATOR = ROOT / 'skills/borrower-scoring/modules/appraisal/scripts/calculate.py'


def utilities(water, sewage, source):
    return {kind: {'present': value, 'source': source}
            for kind, value in (('water', water), ('sewage', sewage))}


class AppraisalFactorAssessmentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def sample(self, kind):
        house = kind == 'house'
        size = 118 if house else 8
        comp_sizes = (118, 120) if house else (10, 10)
        return {
            'factor_assessment_version': 1, 'kind': kind, 'unit': 'м²' if house else 'сотка',
            'as_of': '2026-11-19', 'task': 'Учебная оценка',
            'subject': {'area': size, 'source': 'Учебный ЕГРН',
                        'utilities': utilities(True, True, 'Учебный осмотр')},
            'comparables': [{
                'id': f'analog-{i}', 'url': f'https://example.org/{i}', 'observed_on': '2026-11-18',
                'source': f'Учебный аналог {i}', 'area': size,
                'price': size * (100_000 if house else 1_000_000),
                'utilities': utilities(True, True, f'Учебная карточка {i}'),
                'adjustments': [{'factor': 'bargaining', 'unit': 'percent', 'value': -10,
                                 'reason': 'Торг по справочнику'}],
            } for i, size in enumerate(comp_sizes, 1)],
        }

    def cli(self, data, *, error=None):
        source, destination = self.folder / 'input.json', self.folder / 'result.json'
        source.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        process = subprocess.run(
            [sys.executable, str(CALCULATOR), str(source), '--output', str(destination)],
            capture_output=True, text=True, cwd=self.folder,
        )
        if error:
            self.assertEqual(process.returncode, 2, process.stderr)
            self.assertIn(error, process.stderr)
            return
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(destination.read_bytes())

    def test_house_area_requires_a_supported_decision_for_different_sizes(self):
        data = self.sample('house')
        result = self.cli(data)
        same, larger = [row['factor_assessments'][0] for row in result['comparables']]
        self.assertEqual(same['status'], 'equal')
        self.assertEqual(larger['status'], 'missing')
        self.assertEqual(larger['rule']['cells'], 'A3:D3')
        self.assertEqual(larger['subject'], {'area_m2': '118', 'source': 'Учебный ЕГРН'})
        self.assertEqual(larger['comparable'], {'area_m2': '120', 'source': 'Учебный аналог 2'})
        self.assertEqual(Decimal(result['totals']['unadjusted_subject_price']), Decimal('11800000'))
        self.assertIsNone(result['medians']['adjusted_unit_price'])
        for key in ('realistic_price', 'pessimistic_price', 'optimistic_price', 'liquidation_price'):
            self.assertIsNone(result['totals'][key])

        decision = {'percent': 2, 'source': 'Учебное согласование ставки',
                    'reason': 'В учебном примере согласован типовой шаг для большей площади.'}
        data['comparables'][1]['factor_decisions'] = {'house_area': decision}
        result = self.cli(data)
        self.assertEqual(Decimal(result['totals']['realistic_price']), Decimal('10738000'))
        applied = result['comparables'][1]['factor_assessments'][0]
        self.assertEqual(applied['status'], 'adjusted')
        self.assertEqual(applied['decision_source'], decision['source'])
        decision['percent'] = -2
        self.cli(data, error='с неверным знаком')
        decision.update(percent=0, reason='Учебное сравнение подтверждает равную цену за м².')
        result = self.cli(data)
        self.assertEqual(result['comparables'][1]['factor_assessments'][0]['status'], 'not_applied')
        self.assertEqual(Decimal(result['totals']['realistic_price']), Decimal('10620000'))

    def test_land_utilities_unknown_and_partial_keep_dependent_prices_missing(self):
        data = self.sample('land')
        analog = data['comparables'][0]
        analog['utilities'] = utilities(None, None, 'CSV. Указаны электричество и дорога.')
        data['subject']['utilities']['water']['description'] = 'Действующая скважина'
        data['subject']['utilities']['sewage']['description'] = 'Септик'
        result = self.cli(data)
        trace = result['comparables'][0]['factor_assessments'][0]
        self.assertEqual(trace['status'], 'missing')
        self.assertEqual(trace['rule']['sheet'], 'ЗУ')
        self.assertEqual(trace['subject']['water']['description'], 'Действующая скважина')
        self.assertIsNone(trace['comparable']['water']['present'])
        self.assertEqual(trace['comparable']['water']['source'], 'CSV. Указаны электричество и дорога.')
        self.assertEqual(Decimal(result['totals']['unadjusted_subject_price']), Decimal('8000000'))
        self.assertIsNone(result['totals']['realistic_price'])

        analog['utilities'] = utilities(True, False, 'Осмотр аналога')
        result = self.cli(data)
        trace = result['comparables'][0]['factor_assessments'][0]
        self.assertIn('частичном наличии', trace['reason'])
        self.assertIsNone(result['totals']['realistic_price'])

    def test_land_utilities_apply_seven_percent_once_with_supported_sign(self):
        data = self.sample('land')
        analog = data['comparables'][0]
        analog['utilities'] = utilities(False, False, 'Осмотр аналога')
        result = self.cli(data)
        self.assertEqual(Decimal(result['totals']['realistic_price']), Decimal('7480000'))
        trace = result['comparables'][0]['factor_assessments'][0]
        self.assertEqual(trace['value'], '7')
        self.assertEqual([entry['factor'] for entry in result['comparables'][0]['adjustments']],
                         ['bargaining', 'water_sewage'])
        data['subject']['utilities'] = utilities(False, False, 'Осмотр объекта')
        result = self.cli(data)
        self.assertEqual(result['comparables'][1]['factor_assessments'][0]['value'], '-7')
        analog['adjustments'].append({'factor': 'Вода и канализация', 'unit': 'percent',
                                      'value': 5, 'reason': 'Повтор защищённой поправки'})
        self.cli(data, error='рассчитывается по характеристикам')
