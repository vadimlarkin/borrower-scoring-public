"""Public replay of the project and participant sections without new data collection."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from borrower_scoring.workflow import Workflow
from test_workflow import plan, result


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'skills/borrower-scoring/scripts'
sys.path.insert(0, str(SCRIPTS))
from report_schema import normalize


HAS_PDF = importlib.util.find_spec('pypdf') and importlib.util.find_spec('reportlab')


@unittest.skipUnless(HAS_PDF, 'PDF runtime unavailable')
class VerifiedProjectAndChecksTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.deal = self.folder / 'deal'
        self.run = self.deal / 'collection'

    def call(self, name, *arguments, expected=None):
        process = subprocess.run([sys.executable, str(SCRIPTS / name), *map(str, arguments)],
                                 cwd=self.folder, text=True, capture_output=True)
        if expected is None:
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            return json.loads(process.stdout)
        self.assertEqual(process.returncode, 2, process.stdout + process.stderr)
        self.assertIn(expected, process.stdout + process.stderr)

    def save(self, path, data):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def extracted(self, path):
        from pypdf import PdfReader

        return ' '.join(' '.join(page.extract_text().split()) for page in PdfReader(path).pages)

    def publish_checks(self):
        def collector(participant, task, **options):
            if task['step'] == 1:
                return result(options['evidence_dir'], status='ok', summary='Вручную передано 99 совпадений',
                              records=[{'record_id': tag, 'identity': 'confirmed'} for tag in ('A', 'B')])
            if task['step'] == 2:
                return result(options['evidence_dir'], status='ok', summary='Ничего не найдено: 0',
                              records=[{'record_id': 'C', 'identity': 'candidate'}])
            query = {'inn': '7701234567'}
            scope = {'registry': 'all'}
            if task['key'] == 'kad':
                query |= {'date_from': '2025-01-01', 'date_to': '2025-03-31', 'regions': ['Москва'],
                          'case_type': 'bankruptcy'}
                scope['internal_scope'] = 'internal-record-999'
            return result(options['evidence_dir'], status='partial', summary='Получено записей 0 из 0.',
                          coverage={'complete': False, 'query': query, 'scope': scope, 'pages': 1})
        workflow = Workflow(self.run, collector=collector)
        proposed = plan(self.deal)
        proposed['output_format'] = 'json'
        workflow.confirm(workflow.create_plan(proposed)['plan_hash'])
        snapshot = workflow.run()
        output = self.call('prepare_collection.py', '--run-dir', self.run, '--as-of', '2026-11-17',
                           '--report-dir', self.deal/'reports')
        return output, snapshot

    def test_scoped_count_replays_from_archive_and_equal_in_borrower_and_full_pdf(self):
        publication, snapshot = self.publish_checks()
        borrower_pdf = Path(publication['pdf'])
        past = borrower_pdf.read_bytes()
        text = self.extracted(borrower_pdf)
        self.assertEqual(text.count('Подтверждённых совпадений: 2'), 1)
        self.assertNotIn('99 совпадений', text)
        self.assertNotIn('Подтверждённых совпадений: 0', text)
        self.assertIn('Число совпадений не установлено.', text)
        self.assertIn('По ИНН Полный охват запроса', text)
        self.assertIn('Дела о банкротстве 01.01.2025 — 31.03.2025 Москва Неполный охват запроса', text)
        self.assertNotIn('internal-record-999', text)
        self.assertNotIn('"query"', text)
        self.assertNotIn('"pages"', text)
        bridge = self.deal / 'full-input'
        shutil.copytree(Path(publication['revision_dir']), bridge)
        borrower = json.loads((bridge / 'input.json').read_text(encoding='utf-8'))
        facts = borrower['persons'][0]['checks']
        self.assertEqual(facts['focus']['match_count']['value'], 2)
        self.assertEqual(json.loads(facts['kad']['scope']['value'])['scope']['internal_scope'], 'internal-record-999')
        receipt = json.loads((bridge / borrower['verified_checks']['path']).read_text(encoding='utf-8'))
        proof = json.loads((bridge / receipt['inputs']['collection']['path']).read_text(encoding='utf-8'))
        stored = next(task for task in proof['tasks'].values() if task['key'] == 'kad')
        self.assertEqual(stored['result']['coverage']['scope']['internal_scope'], 'internal-record-999')
        for task in snapshot['tasks'].values():
            for evidence in (task.get('result') or {}).get('evidence', []):
                Path(evidence['path']).unlink(missing_ok=True)
        # Publication replay requires its captured evidence, not the live run.
        self.call('render_report.py', bridge/'input.json', bridge/'borrower-replay.pdf')
        self.assertEqual(self.extracted(bridge/'borrower-replay.pdf'), text)

        # Receipt files can be reused, while the borrower manifest belongs to its own revision.
        (bridge / 'manifest.json').unlink()
        full = self.full_input(borrower)
        report = bridge / 'full.json'
        self.save(report, full)
        result = self.call('prepare_project_return.py', report, '--verified', '--extended', '--run-dir', self.deal/'projects')
        checked = json.loads(Path(result['checked_input']).read_bytes())
        derived = normalize(checked)
        self.assertEqual(derived['sections']['project']['fields']['budget']['value'], 1_390_000)
        for section in ('project', 'conclusion'):
            self.assertEqual(derived['sections'][section]['fields']['sale_on_time_balance']['value'], 436_900)
        full_text = self.extracted(result['pdf'])
        self.assertIn('Подтверждённых совпадений: 2', full_text)
        self.assertIn('Дела о банкротстве 01.01.2025 — 31.03.2025 Москва Неполный охват запроса', full_text)
        self.assertNotIn('internal-record-999', full_text)
        self.assertIn('Всего: 1 390 000 ₽', full_text)
        self.assertIn('436 900', full_text)
        self.assertEqual(borrower_pdf.read_bytes(), past)
        manifest = json.loads((Path(result['revision'])/'manifest.json').read_bytes())
        self.assertEqual(manifest['sha256']['report-input.json'], hashlib.sha256(report.read_bytes()).hexdigest())

        for change in ('conditions', 'graph', 'value_date', 'counts', 'budget', 'result'):
            changed = deepcopy(checked)
            if change == 'conditions':
                changed['project_return']['tranches'][1]['date']['value'] = '2026-02-02'
            elif change == 'graph':
                changed['properties'][0]['debt_chart'] = [{'date': self.fact('2026-02-01'), 'debt': self.fact(1)}]
            elif change == 'value_date':
                changed['properties'][0]['fields'] = {
                    'valuation_date': self.fact('2026-01-10'), 'market_value': self.fact(10_000_000),
                }
            elif change == 'budget':
                changed['sections']['project']['budget'][0]['amount']['value'] += 1
            elif change == 'result':
                changed['verified_project']['result']['project_return']['scenarios'][0]['balance']['value'] = 99
            else:
                changed['persons'][0]['checks']['focus']['match_count']['value'] = 99
            self.save(bridge/'edited.json', changed)
            previous = Path(result['pdf']).read_bytes()
            self.call('render_report.py', bridge/'edited.json', result['pdf'], '--extended', expected='расход')
            self.assertEqual(Path(result['pdf']).read_bytes(), previous)

        self.save(bridge/'checked.json', checked)
        replay = self.call('prepare_project_return.py', bridge/'checked.json', '--verified', '--extended',
                           '--run-dir', self.deal/'projects')
        self.assertEqual(Path(replay['calculation']).read_bytes(), Path(result['calculation']).read_bytes())
        self.assertEqual(self.extracted(replay['pdf']), full_text)

    def fact(self, value):
        return {'value': value, 'status': 'confirmed', 'sources': ['DEAL']}

    def full_input(self, borrower):
        full = json.loads((ROOT/'examples/project-return.json').read_bytes())
        full.update(report_id=borrower['report_id'], as_of='2026-11-17',
                    persons=borrower['persons'], verified_checks=borrower['verified_checks'])
        full['sources'].extend(borrower['sources'])
        full['properties'] = [{'id': 'house', 'name': 'Учебный залог'}]
        project = full['sections']['project']
        project['budget_complete'] = True
        project['budget'] = [{'item': self.fact(name), 'amount': self.fact(amount), 'source': self.fact('Учебный бюджет')}
                             for name, amount in [('Работы', 1_000_000), ('Материалы', 390_000)]]
        return full
