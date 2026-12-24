"""Reproduction of a synthetic full report from an independently copied skill."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills/borrower-scoring'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


class VerifyFullReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.skill = self.base / 'installed skill'
        shutil.copytree(SKILL, self.skill, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        self.source = self.base / 'input.json'
        self.pdf = self.base / 'report.pdf'
        self.publication = self.pdf.with_suffix('.publication.json')
        self.raw = {'schema_version': 1, 'publication_version': 1, 'mode': 'full',
                    'report_id': 'SYNTHETIC-DEMO', 'title': 'Учебный отчёт',
                    'subject': 'Учебный заёмщик', 'as_of': '2026-01-04', 'demo': True,
                    'sources': []}
        self.source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
        rendered = self.run_cli('render_report.py', self.source, self.pdf)
        self.assertEqual(rendered.returncode, 0, rendered.stdout + rendered.stderr)
        self.assertTrue(self.publication.is_file())

    def run_cli(self, script, *args, env=None):
        return subprocess.run([sys.executable, str(self.skill / 'scripts' / script), *map(str, args)],
                              cwd=self.base, env={**os.environ, 'PYTHONPATH': '',
                                'PYTHONDONTWRITEBYTECODE': '1', **(env or {})},
                              text=True, capture_output=True, timeout=90)

    def verify(self, *args, expected_error=None, env=None):
        originals = {path: path.read_bytes() for path in (self.source, self.pdf, self.publication)}
        result = self.run_cli('verify_full_report.py', self.source, self.pdf, *args, env=env)
        self.assertEqual(result.returncode, 0 if expected_error is None else 2,
                         result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertIs(data['ok'], expected_error is None)
        if expected_error is not None:
            self.assertIn(expected_error, data['error'])
        for path, before in originals.items():
            self.assertEqual(path.read_bytes(), before, str(path))
        return data

    def test_clean_final_replay_and_external_import_paths(self):
        hostile = self.base / 'external'
        hostile.mkdir()
        for directory in (hostile, self.base):
            (directory / 'report_schema.py').write_text('raise RuntimeError("external import")\n')
        result = self.verify('--final', env={'PYTHONPATH': str(hostile)})
        self.assertTrue(result['final'])
        self.assertEqual(result['input_sha256'], digest(self.source))
        self.assertEqual(result['pdf_sha256'], digest(self.pdf))
        self.assertEqual(result['publication_sha256'], digest(self.publication))
        self.assertEqual(result['manifest_sha256'], digest(self.skill / 'MANIFEST.json'))
        self.assertEqual(result['generator_sha256'], digest(self.skill / 'scripts/render_report.py'))
        self.assertEqual(result['skill_version'], (self.skill / 'VERSION').read_text().strip())
        self.assertGreater(result['pages'], 0)

    def test_final_replay_enforces_renderers_collateral_requirements(self):
        self.raw['properties'] = [{'id': 'demo-pledge', 'name': 'Учебный залог'}]
        self.source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
        # Publish this incomplete synthetic report as a fresh working edition.
        self.pdf.unlink()
        self.publication.unlink()
        result = self.run_cli('render_report.py', self.source, self.pdf)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.verify()
        self.verify('--final', expected_error='Для графика')

    def test_pdf_replacement_is_rejected(self):
        self.pdf.write_bytes(self.pdf.read_bytes() + b'\n% replaced')
        self.verify(expected_error='PDF расходится')

    def test_input_replacement_is_rejected(self):
        self.raw['title'] = 'Другая редакция учебного отчёта'
        self.source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
        self.verify(expected_error='PDF расходится')

    def test_publication_replacement_is_rejected(self):
        self.publication.write_bytes(self.publication.read_bytes() + b'\n')
        self.verify(expected_error='Публикационный файл расходится')

    def test_renderer_replacement_is_rejected_before_execution(self):
        renderer = self.skill / 'scripts/render_report.py'
        marker = self.base / 'unexpected-execution'
        renderer.write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\n', encoding='utf-8')
        malicious = renderer.read_bytes()
        self.verify(expected_error='scripts/render_report.py')
        self.assertEqual(renderer.read_bytes(), malicious)
        self.assertFalse(marker.exists())

    def test_rejects_non_full_input(self):
        self.raw['mode'] = 'borrower'
        self.source.write_text(json.dumps(self.raw, ensure_ascii=False), encoding='utf-8')
        self.verify(expected_error='доступна для полного отчёта')


if __name__ == '__main__':
    unittest.main()
