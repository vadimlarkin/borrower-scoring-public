"""Exercise the full layout through its ordinary offline entry point."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from report_fixtures import archive_args
from test_investor_pdf import HAS_PDF

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/scripts'


@unittest.skipUnless(HAS_PDF, 'PDF runtime unavailable')
class FullStandardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.input = self.root / 'input.json'
        self.output = self.root / 'report.pdf'
        self.raw = {'schema_version': 1, 'publication_version': 1, 'mode': 'full',
                    'report_id': 'FULL-DEMO', 'title': 'Учебный отчёт',
                    'subject': 'Учебный заёмщик', 'as_of': '2026-01-02', 'demo': True}

    def write(self):
        self.input.write_text(json.dumps(self.raw, ensure_ascii=False, indent=2), encoding='utf-8')
        return self.input.read_bytes()

    def cli(self, *arguments, output=None, failure=None):
        output = output or self.output
        result = subprocess.run([sys.executable, str(SCRIPTS/'render_report.py'),
                                 str(self.input), str(output), *map(str, arguments)],
                                cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0 if failure is None else 2, result.stdout + result.stderr)
        if failure is None:
            return json.loads(result.stdout)
        self.assertIn(failure, result.stderr)

    def pdf_text(self):
        from pypdf import PdfReader

        return ' '.join(' '.join(page.extract_text().split()) for page in PdfReader(self.output).pages)

    def standard(self, result):
        self.assertEqual(result['route'], 'investor')
        self.assertEqual(result['data_status'], 'insufficient')
        self.assertFalse(result['ready'])
        self.assertIn('final_checks_pass', result)

    def test_default_preflight_and_replay_keep_input_and_proofs(self):
        before = self.write()
        preview = self.cli('--preflight')
        self.standard(preview)
        self.assertEqual(preview['layout'], 'investor-1')
        self.assertFalse(self.output.exists())
        publication = self.output.with_suffix('.publication.json')
        self.assertFalse(publication.exists())
        first = self.cli()
        self.standard(first)
        self.assertEqual(first['composition'], 'investor')
        self.assertEqual(first['layout_version'], 'investor-1')
        pdf = self.output.read_bytes()
        stamp = publication.read_bytes()
        self.assertEqual(json.loads(stamp)['composition'], 'investor')
        self.assertEqual({row['path'] for row in json.loads(stamp)['investor_hidden']},
                         {'/sections/project', '/sections/financial', '/persons'})
        self.assertIn('Учебный отчёт', self.pdf_text())
        self.assertIn('1 / 1', self.pdf_text())
        for title in ('Финансирование проекта', 'Финансовый отчёт', 'Результаты проверки', 'Участники сделки'):
            self.assertNotIn(title, self.pdf_text())
        self.assertNotIn('Основания оценки стоимости', self.pdf_text())
        self.assertEqual(self.cli()['sha256'], sha256(pdf).hexdigest())
        fresh = self.root / 'replay.pdf'
        self.assertEqual(self.cli(output=fresh)['sha256'], first['sha256'])
        self.assertEqual(fresh.read_bytes(), pdf)
        self.assertEqual(fresh.with_suffix('.publication.json').read_bytes(), stamp)
        self.assertEqual(self.input.read_bytes(), before)

    def test_automatic_contract_accepts_investor_fields_and_keeps_source_pins(self):
        file = self.root / 'security.txt'
        file.write_text('Освобождение залога после полного погашения займа', encoding='utf-8')
        reference = {'path': file.name, 'sha256': sha256(file.read_bytes()).hexdigest()}
        self.raw['sources'] = [{'id': 'S', 'title': 'Учебный договор', 'locator': 'Страница А',
                                'revision': reference['sha256']}]
        security = {'status': 'confirmed', 'value': file.read_text(), 'sources': ['S']}
        self.raw['sections'] = {'cover': {'fields': {'security_terms': security}}}
        self.write()
        self.cli('--preflight', failure='Закрепите существенные условия обеспечения')
        agreement = {'schema_version': 1, 'calculation_files': [reference], 'checks': [
            {'path': '/sections/cover/fields/security_terms', 'value': security, 'decision': 'По договору'}]}
        (self.root/'agreed-inputs.json').write_text(json.dumps(agreement, ensure_ascii=False))
        before = self.input.read_bytes()
        self.standard(self.cli())
        self.assertIn(security['value'], self.pdf_text())
        pdf = self.output.read_bytes()
        file.write_text('Учебный изменённый текст')
        self.cli('--preflight', failure='Изменилась согласованная расчётная основа')
        self.assertEqual(self.output.read_bytes(), pdf)
        self.assertEqual(self.input.read_bytes(), before)

    def test_final_retains_chart_gate_and_extended_requires_new_destination(self):
        self.raw['properties'] = [{'id': 'asset', 'name': 'Учебный объект'}]
        self.write()
        preview = self.cli('--preflight')
        self.standard(preview)
        self.assertFalse(preview['final_checks_pass'])
        self.assertIn('collateral_chart_missing', preview['final_blockers'])
        self.cli('--final', failure='Для графика')
        self.cli('--preflight', '--final', failure='Для графика')
        self.assertFalse(self.output.exists())
        self.cli()
        previous = self.output.read_bytes()
        self.cli('--extended', failure='другого состава')
        self.assertEqual(self.output.read_bytes(), previous)
        extended = self.root / 'extended.pdf'
        result = self.cli('--extended', output=extended)
        self.assertEqual(result['route'], 'extended')
        self.assertNotIn('composition', result)
        self.assertEqual(self.cli('--extended', output=extended)['sha256'], result['sha256'])
        self.raw['composition'] = 'investor'
        self.write()
        self.cli('--extended', output=self.root/'conflict.pdf', failure='несовместим')

    def test_archive_uses_original_layout(self):
        del self.raw['publication_version']
        self.write()
        self.cli(failure='контракт проверяемой публикации')
        result = self.cli(*archive_args(self.input))
        self.assertEqual(result['route'], 'archive')
        self.assertNotIn('composition', result)
        self.assertFalse(self.output.with_suffix('.publication.json').exists())

    def test_ordinary_escrow_renders_alias_and_rejects_private_data(self):
        file = self.root/'contract.txt'
        file.write_text('Учебный договор', encoding='utf-8')
        reference = {'path':file.name, 'sha256':sha256(file.read_bytes()).hexdigest()}
        self.raw['sources'] = [{'id':'C', 'title':'Учебный договор', 'locator':file.name,
                               'revision':reference['sha256']}]
        config = {'numbers': {'contract-a': 1}, 'private_terms': ['Учебный заказчик']}
        self.raw['escrow'] = config
        fact = lambda value: {'status':'confirmed','value':value,'sources':['C']}
        contract = {'contract_id':'contract-a', 'counterparty':fact('{{escrow:/contract-a}}'),
                    'amount':{**fact(1234000),'unit':'₽'}, 'due':fact('2026-12-01')}
        self.raw['sections'] = {'turnover':{'contracts':[contract]}}
        self.write()
        self.cli('--preflight', failure='Закрепите номера эскроу')
        agreement = {'schema_version':1, 'calculation_files':[reference], 'checks':[
            {'path':'/escrow', 'value':config, 'decision':'По договору'},
            {'path':'/sections/turnover/contracts/0/amount', 'value':contract['amount'], 'decision':'По договору'}]}
        (self.root/'agreed-inputs.json').write_text(json.dumps(agreement, ensure_ascii=False))
        result = self.cli()
        self.standard(result)
        text = self.pdf_text()
        self.assertIn('Эскроу 1', text)
        self.assertIn('1 234 000', text)
        self.assertNotIn('Учебный заказчик', text)
        previous = self.output.read_bytes()
        self.raw['title'] = 'Учебный заказчик'
        self.write()
        self.cli(failure='данные заказчика')
        self.assertEqual(previous, self.output.read_bytes())
        self.raw['title'] = 'Учебный отчёт'
        contract['counterparty']['value'] = 'Учебный заказчик'
        self.write()
        self.cli('--preflight', failure='укажите ссылку')
        self.assertEqual(previous, self.output.read_bytes())


if __name__ == '__main__':
    unittest.main()
