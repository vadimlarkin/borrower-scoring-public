"""Checks at the public appraisal and report boundaries with synthetic evidence."""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring'
CALCULATOR = 'modules/appraisal/scripts/calculate.py'
RENDERER = 'scripts/render_report.py'
HAS_PDF = importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf')


class VerifiedAppraisalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.model = self.house_input()
        self.input_path = self.folder / 'appraisal-input.json'
        self.result_path = self.folder / 'appraisal-result.json'
        self.report_path = self.folder / 'report-input.json'
        self.pdf_path = self.folder / 'report.pdf'

    def save(self, path, data):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def record(self, path):
        return {'path': path.relative_to(self.folder).as_posix(), 'sha256': sha256(path.read_bytes()).hexdigest()}

    def entity(self, label, **characteristics):
        path = self.folder / (label + '.txt')
        self.save(path, characteristics)
        return {
            'area': 100, 'source': label + ', страница 1', 'source_id': label, 'evidence': self.record(path),
            'utilities': {key: {'present': True, 'source': label} for key in ('water', 'sewage')},
            'characteristics': {key: {'value': value, 'source': label} for key, value in characteristics.items()},
        }

    def house_input(self):
        shared = dict(finish='shell', gas=False, electricity=True, walls='кирпич')
        subject = self.entity('EGRN', plot_area_sotka=8, **shared)
        land_evidence = self.folder / 'land-price.txt'
        self.save(land_evidence, {'bare_land_unit_price': '400000'})
        subject['supplemental_evidence'] = {'LAND-PRICE': self.record(land_evidence)}
        subject['characteristics']['bare_land_unit_price'] = {
            'value': '400000', 'source_id': 'LAND-PRICE', 'source': 'Учебная ведомость цены земли',
        }
        comparables = []
        for i, (price, land, mortgage) in enumerate(((10_000_000, 7, True), (12_000_000, 9, False)), 1):
            comparables.append({
                **self.entity(f'ANN-{i}', plot_area_sotka=land, family_mortgage=mortgage, **shared),
                'id': f'C{i}', 'url': f'https://example.org/{i}', 'price': price,
                'address': f'Учебный адрес {i}', 'observed_on': '2026-11-18',
            })
        return {'property_id': 'HOUSE', 'factor_assessment_version': 2, 'kind': 'house', 'unit': 'м²',
                'as_of': '2026-11-19', 'task': 'Учебная оценка', 'subject': subject, 'comparables': comparables}

    def run_cli(self, script, *paths, skill=SKILL, expected=None):
        process = subprocess.run([sys.executable, str(skill / script), *map(str, paths)],
                                 cwd=self.folder, capture_output=True, text=True,
                                 env={**os.environ, 'PYTHONPATH': ''})
        if expected:
            self.assertEqual(process.returncode, 2, process.stdout + process.stderr)
            self.assertIn(expected, process.stderr)
        else:
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        return process

    def calculate(self, expected=None, *, skill=SKILL):
        self.save(self.input_path, self.model)
        self.run_cli(CALCULATOR, self.input_path, '--output', self.result_path, skill=skill, expected=expected)
        if expected is None:
            return json.loads(self.result_path.read_text(encoding='utf-8'))

    def report(self, mode):
        entities = [self.model['subject'], *self.model['comparables']]
        return {
            'schema_version': 1, 'publication_version': 1, 'appraisal_calculations_version': 1, 'mode': mode,
            'report_id': 'DEMO', 'title': 'Учебный отчёт', 'subject': 'Учебный объект',
            'as_of': '2026-11-19', 'demo': True,
            'sources': [{'id': source, 'title': 'Учебное свидетельство',
                         'locator': entity['source'], 'revision': record['sha256']}
                        for entity in entities for source, record in
                        [(entity['source_id'], entity['evidence']), *entity.get('supplemental_evidence', {}).items()]],
            'properties': [{
                'id': 'HOUSE', 'name': 'Учебный дом',
                'valuation': {'verified_calculation': {
                    'input': self.record(self.input_path), 'result': self.record(self.result_path),
                }},
            }],
        }

    def pdf(self, report, *arguments, expected=None, skill=SKILL):
        self.save(self.report_path, report)
        self.run_cli(RENDERER, self.report_path, self.pdf_path, *arguments, skill=skill, expected=expected)
        if expected is None:
            from pypdf import PdfReader

            return ' '.join(' '.join(page.extract_text().split()) for page in PdfReader(self.pdf_path).pages)

    @unittest.skipUnless(HAS_PDF, 'PDF runtime unavailable')
    def test_even_median_and_mixed_adjustments_reach_both_pdf_modes_from_isolated_skill(self):
        installed = self.folder / 'installed skill'
        shutil.copytree(SKILL, installed, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        result = self.calculate(skill=installed)
        original = self.result_path.read_bytes()
        self.calculate(skill=installed)
        self.assertEqual(self.result_path.read_bytes(), original)
        # 10m * 95% + 200k = 9.7m. 12m * 85% - 200k = 10m.
        self.assertEqual([Decimal(row['adjusted_price']) for row in result['comparables']],
                         [Decimal('9700000'), Decimal('10000000')])
        self.assertEqual([Decimal(row['rub_total']) for row in result['comparables']],
                         [Decimal('200000'), Decimal('-200000')])
        self.assertEqual(Decimal(result['medians']['unit_price']), Decimal('110000'))
        self.assertEqual(Decimal(result['medians']['adjusted_unit_price']), Decimal('98500'))
        self.assertEqual({key: Decimal(value) for key, value in result['totals'].items()}, {
            'unadjusted_subject_price': Decimal('11000000'), 'realistic_price': Decimal('9850000'),
            'pessimistic_price': Decimal('9357500'), 'optimistic_price': Decimal('10342500'),
            'liquidation_price': Decimal('7880000'),
        })
        for mode in ('property', 'full'):
            with self.subTest(mode=mode):
                self.pdf_path = self.folder / (mode + '.pdf')
                report_text = self.pdf(self.report(mode), skill=installed)
                if mode == 'full':
                    self.assertIn('Рыночная стоимость', report_text)
                    self.assertIn('9 850 000', report_text)
                    self.assertNotIn('Основания оценки стоимости', report_text)
                    self.pdf_path = self.folder / 'extended.pdf'
                    report_text = self.pdf(self.report(mode), '--extended', skill=installed)
                for value in ('9 850 000', '9 357 500', '10 342 500', '7 880 000', '98 500', '97 000', '200 000'):
                    self.assertIn(value, report_text)
                self.assertIn('Обеспеченность землёй', report_text)
                self.assertIn('Сравнительный метод по сохранённым аналогам', report_text)

    def test_range_requires_separately_accepted_exact_decision(self):
        item = self.model['comparables'][0]
        item['area'] = 110
        result = self.calculate()
        self.assertIsNone(result['totals']['realistic_price'])
        self.assertIsNotNone(result['totals']['unadjusted_subject_price'])
        area = next(row for row in result['comparables'][0]['factor_assessments'] if row['factor'] == 'house_area')
        self.assertEqual(area['status'], 'missing')
        decision = {'percent': '2', 'source': 'Согласованный учебный протокол', 'reason': 'Утверждена ставка для этой пары.'}
        item['factor_decisions'] = {'house_area': decision}
        self.calculate(expected='нет отдельного принятого решения')
        agreement = self.folder / 'approved-appraisal.json'
        checks = [{'path': path, 'value': value, 'decision': 'Решение сотрудника по учебному примеру'}
                  for path, value in {
                      '/property_id': self.model['property_id'], '/as_of': self.model['as_of'],
                      '/subject/area': self.model['subject']['area'],
                      '/comparables/0/id': item['id'], '/comparables/0/area': item['area'],
                      '/comparables/0/factor_decisions/house_area': decision,
                  }.items()]
        self.save(agreement, {'schema_version': 1, 'checks': checks})
        self.model['accepted_inputs'] = self.record(agreement)
        self.assertIsNotNone(self.calculate()['totals']['realistic_price'])
        item['area'] = 111
        self.calculate(expected='Изменено согласованное значение')
        item['area'] = 110
        decision['percent'] = '-2'
        self.calculate(expected='Изменено согласованное значение')
        self.save(agreement, {'schema_version': 1, 'checks': checks})
        self.model['accepted_inputs'] = self.record(agreement)
        self.calculate(expected='с неверным знаком')

    def test_land_use_and_landscaping_are_derived_from_stored_facts(self):
        shared = dict(gas=False, wired_internet=False, unfinished_construction=False)
        subject = self.entity('LAND', land_use='izhs', residence_purpose='permanent', landscaping=True, **shared)
        analogs = []
        for i, (use, landscaping) in enumerate((('non_izhs', False), ('izhs', True)), 1):
            entity = self.entity(f'L-{i}', land_use=use, landscaping=landscaping, **shared)
            analogs.append({**entity, 'id': f'L{i}', 'url': f'https://example.org/land/{i}', 'area': 10,
                            'price': 1_000_000, 'observed_on': '2026-11-18'})
        self.model.update(kind='land', unit='сотка', subject={**subject, 'area': 8}, comparables=analogs)
        result = self.calculate()
        self.assertEqual([Decimal(row['percent_total']) for row in result['comparables']],
                         [Decimal('40'), Decimal('-10')])
        self.assertEqual(Decimal(result['totals']['realistic_price']), Decimal('920000'))
        del subject['characteristics']['residence_purpose']
        result = self.calculate()
        self.assertIsNone(result['totals']['realistic_price'])
        first = result['comparables'][0]['factor_assessments']
        self.assertTrue(any(row['factor'] == 'land_use' and row['status'] == 'missing' for row in first))

    def test_apartment_floor_is_derived_and_ambiguous_comparison_stays_missing(self):
        shared = dict(finish='shell', building_floors=10, furniture='нет', building_year=2010)
        subject = self.entity('APARTMENT', floor_number=3, **shared)
        analogs = []
        for i, floor in enumerate((1, 10), 1):
            entity = self.entity(f'APT-{i}', floor_number=floor, **shared)
            analogs.append({**entity, 'id': f'A{i}', 'url': f'https://example.org/apt/{i}',
                            'price': 10_000_000, 'observed_on': '2026-11-18'})
        self.model.update(kind='apartment', subject=subject, comparables=analogs)
        result = self.calculate()
        self.assertEqual([Decimal(row['percent_total']) for row in result['comparables']],
                         [Decimal('7.5'), Decimal('0')])
        subject['characteristics']['floor_number']['value'] = 1
        result = self.calculate()
        self.assertIsNone(result['totals']['realistic_price'])
        self.assertTrue(any(row['factor'] == 'floor' and row['status'] == 'missing'
                            for row in result['comparables'][1]['factor_assessments']))

    def test_detached_characteristic_source_and_missing_land_evidence_are_rejected(self):
        subject = self.model['subject']
        price = subject['characteristics']['bare_land_unit_price']
        price['source_id'] = 'UNSAVED'
        self.calculate(expected='источник не связан с сохранённым документом')
        price['source_id'] = subject['source_id']
        self.calculate(expected='нужен отдельный сохранённый источник')
        price['source_id'] = 'LAND-PRICE'
        (self.folder / 'land-price.txt').unlink()
        self.calculate(expected='сохранённый файл не найден в комплекте')

    def test_scenario_approval_checks_both_basis_and_rate(self):
        self.model.update(downside_pct='8', scenario_basis='Учебный принятый сценарий')
        self.calculate(expected='нет отдельного принятого решения')
        agreement = self.folder / 'approved-appraisal.json'
        fields = ('property_id', 'as_of', 'downside_pct', 'scenario_basis')
        checks = [{'path': '/' + key, 'value': self.model[key], 'decision': 'Принято отдельно'} for key in fields]
        checks[-1]['decision'] = True
        self.save(agreement, {'schema_version': 1, 'checks': checks})
        self.model['accepted_inputs'] = self.record(agreement)
        self.calculate(expected='текстовое основание')
        checks[-1]['decision'] = 'Принято отдельное обоснование'
        self.save(agreement, {'schema_version': 1, 'checks': checks})
        self.model['accepted_inputs'] = self.record(agreement)
        self.assertEqual(Decimal(self.calculate()['totals']['pessimistic_price']), Decimal('9062000'))
        self.model['scenario_basis'] = 'Подменённое основание'
        self.calculate(expected='Изменено согласованное значение')

    @unittest.skipUnless(HAS_PDF, 'PDF runtime unavailable')
    def test_agreement_pins_both_report_bindings(self):
        self.calculate()
        report = self.report('property')
        valuation = report['properties'][0]['valuation']
        agreement = {'schema_version': 1, 'checks': [
            {'path': '/appraisal_calculations_version', 'value': 1, 'decision': 'Согласована новая форма'},
            {'path': '/properties/0/valuation/verified_calculation', 'value': valuation['verified_calculation'],
             'decision': 'Согласован комплект расчёта'},
        ]}
        self.save(self.folder / 'agreed-inputs.json', agreement)
        self.pdf(report)
        original = self.pdf_path.read_bytes()
        del report['appraisal_calculations_version']
        del valuation['verified_calculation']
        self.pdf(report, expected='Пропало согласованное поле')
        self.assertEqual(self.pdf_path.read_bytes(), original)

    @unittest.skipUnless(HAS_PDF, 'PDF runtime unavailable')
    def test_unknown_and_tampered_values_preserve_pdf(self):
        self.calculate()
        report = self.report('property')
        self.pdf(report)
        pdf = self.pdf_path.read_bytes()
        wrong_method = deepcopy(report)
        wrong_method['properties'][0]['valuation']['fields'] = {
            'method': {'value': 'Доходный метод', 'status': 'confirmed', 'sources': ['EGRN']},
        }
        self.pdf(wrong_method, expected='Поле оценки method расходится')
        self.assertEqual(self.pdf_path.read_bytes(), pdf)
        original = self.result_path.read_bytes()
        original_input = self.input_path.read_bytes()
        receipt = report['properties'][0]['valuation']['verified_calculation']

        altered = json.loads(original)
        altered['totals']['realistic_price'] = '1'
        self.save(self.result_path, altered)
        receipt['result'] = self.record(self.result_path)
        self.pdf(report, expected='расходится с повторным расчётом')
        self.assertEqual(self.pdf_path.read_bytes(), pdf)
        self.result_path.write_bytes(original)
        receipt['result'] = self.record(self.result_path)

        altered = deepcopy(report)
        altered['properties'][0]['fields'] = {
            'market_value': {'value': 1, 'status': 'confirmed', 'sources': ['EGRN']},
        }
        self.pdf(altered, expected='расходится с проверенным расчётом')
        self.assertEqual(self.pdf_path.read_bytes(), pdf)
        del altered['properties'][0]['valuation']['verified_calculation']
        self.pdf(altered, expected='требуют сохранённого расчёта')
        self.assertEqual(self.pdf_path.read_bytes(), pdf)

        changed = deepcopy(self.model)
        changed['comparables'][0]['price'] = 11_000_000
        self.save(self.input_path, changed)
        receipt['input'] = self.record(self.input_path)
        self.pdf(report, expected='расходится с повторным расчётом')
        self.assertEqual(self.pdf_path.read_bytes(), pdf)
        self.input_path.write_bytes(original_input)
        receipt['input'] = self.record(self.input_path)
        evidence = self.folder / self.model['comparables'][0]['evidence']['path']
        captured = evidence.read_bytes()
        evidence.write_bytes(captured + b'\n')
        self.pdf(report, expected='изменился сохранённый файл')
        self.assertEqual(self.pdf_path.read_bytes(), pdf)
        evidence.write_bytes(captured)

        self.model['comparables'][0]['characteristics'].pop('plot_area_sotka')
        result = self.calculate()
        self.assertIsNone(result['totals']['realistic_price'])
        self.assertEqual(Decimal(result['medians']['unit_price']), Decimal('110000'))
        self.pdf_path = self.folder / 'revised.pdf'
        text = self.pdf(self.report('property'))
        self.assertIn('Не подтверждена площадь участка объекта или аналога.', text)
        self.assertNotIn('9 850 000', text)
        self.assertIn('110 000', text)
