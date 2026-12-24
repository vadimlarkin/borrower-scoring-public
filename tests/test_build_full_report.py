"""Test the normal full-report entry point against a clean installed snapshot."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


class BuildFullReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.skill = self.root / 'installed'
        shutil.copytree(SKILL, self.skill, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        self.base = self.root / 'учебная сделка'
        self.base.mkdir()
        self.seed = self.base / 'seed.json'
        self.answers = self.base / 'answers.json'
        self.pdf = self.base / 'report.pdf'
        self.agreement = self.base / 'agreed-inputs.json'
        self.evidence = self.base / 'contract.txt'
        self.evidence.write_text('Освобождение залога после полного погашения займа', encoding='utf-8')
        security = {'status': 'confirmed', 'value': self.evidence.read_text(), 'sources': ['S']}
        self.raw = {'schema_version': 1, 'mode': 'full', 'report_id': 'TRAINING',
                    'title': 'Учебный отчёт', 'subject': 'Учебный заёмщик',
                    'as_of': '2026-01-03', 'demo': True, 'sources': [
                        {'id': 'S', 'title': 'Учебный договор', 'locator': self.evidence.name,
                         'document_date': '2026-01-01', 'revision': digest(self.evidence)}],
                    'sections': {'cover': {'fields': {'security_terms': security}}}}
        self.write(self.seed, self.raw)
        self.write(self.agreement, {'schema_version': 1, 'calculation_files': [
            {'path': self.evidence.name, 'sha256': digest(self.evidence)}],
            'checks': [{'path': '/sections/cover/fields/security_terms', 'value': security,
                        'decision': 'По учебному договору'}]})
        skeleton = self.cli('report_questionnaire.py', 'skeleton', self.seed, self.answers)
        self.assertEqual(skeleton.returncode, 0, skeleton.stdout + skeleton.stderr)
        self.responses = json.loads(self.answers.read_bytes())
        self.assertGreater(len(self.responses['answers']), 0)
        for response in self.responses['answers']:
            response.update(status='missing', reason='В учебном комплекте нет сведений')
        self.write(self.answers, self.responses)

    def cli(self, script, *args, env=None):
        return subprocess.run([sys.executable, str(self.skill / 'scripts' / script), *map(str, args)],
                              cwd=self.base, env={**os.environ, 'PYTHONPATH': '',
                                                  'PYTHONDONTWRITEBYTECODE': '1', **(env or {})},
                              capture_output=True, text=True, timeout=120)

    def write(self, path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def artifacts(self, pdf=None):
        pdf = pdf or self.pdf
        return [pdf.with_suffix('.input.json'), pdf.with_suffix('.publication.json'), pdf,
                pdf.with_suffix('.verification.json')]

    def snapshot(self):
        return {path.name: path.read_bytes() for path in self.base.iterdir()}

    def build(self, *args, pdf=None, error=None, env=None):
        result = self.cli('build_full_report.py', self.seed, self.answers, pdf or self.pdf,
                          *args, env=env)
        self.assertEqual(result.returncode, 0 if error is None else 2, result.stdout + result.stderr)
        if error is not None:
            self.assertIn(error, result.stderr)
            return
        return json.loads(result.stdout)

    def test_repeat_is_identical_and_verification_is_bound_to_inputs(self):
        before = self.snapshot()
        hostile = self.root / 'external'
        hostile.mkdir()
        (hostile / 'report_schema.py').write_text('raise RuntimeError("external import")\n')
        result = self.build(env={'PYTHONPATH': str(hostile)})
        paths = self.artifacts()
        self.assertIs(result['ok'], True)
        self.assertIs(result['ready'], False)
        self.assertEqual(result['route'], 'investor')
        self.assertEqual(result['skill_version'], (self.skill / 'VERSION').read_text().strip())
        self.assertEqual(result['seed_sha256'], digest(self.seed))
        self.assertEqual(result['answers_sha256'], digest(self.answers))
        self.assertEqual(result['input_sha256'], digest(paths[0]))
        self.assertEqual(result['publication_sha256'], digest(paths[1]))
        self.assertEqual(result['pdf_sha256'], digest(paths[2]))
        self.assertEqual(result['manifest_sha256'], digest(self.skill / 'MANIFEST.json'))
        self.assertEqual(result, json.loads(paths[3].read_bytes()))
        compiled = json.loads(paths[0].read_bytes())
        self.assertEqual(compiled['sections']['cover']['fields']['security_terms'],
                         self.raw['sections']['cover']['fields']['security_terms'])
        self.assertEqual(set(self.snapshot()), set(before) | {path.name for path in paths})
        for name, content in before.items():
            self.assertEqual((self.base / name).read_bytes(), content)
        complete = self.snapshot()
        self.assertEqual(self.build(), result)
        self.assertEqual(self.snapshot(), complete)
        second = self.base / 'replay.pdf'
        self.assertEqual(self.build(pdf=second), result)
        for first, replay in zip(paths, self.artifacts(second)):
            self.assertEqual(first.read_bytes(), replay.read_bytes())

    def test_missing_answer_and_substituted_seed_cannot_publish(self):
        skipped = self.responses['answers'].pop()
        self.write(self.answers, self.responses)
        before = self.snapshot()
        self.build(error='Пропущенные ответы')
        self.assertEqual(self.snapshot(), before)
        self.responses['answers'].append(skipped)
        self.write(self.answers, self.responses)
        self.raw['subject'] = 'Другой учебный заёмщик'
        self.write(self.seed, self.raw)
        before = self.snapshot()
        self.build(error='другой версии опросника')
        self.assertEqual(self.snapshot(), before)

    def test_final_readiness_and_existing_report_are_protected(self):
        self.build()
        original = self.snapshot()
        self.build('--final', error='Отчёт не готов')
        self.assertEqual(self.snapshot(), original)
        self.responses['answers'][0]['reason'] = 'Уточнённая причина пропуска'
        self.write(self.answers, self.responses)
        before = self.snapshot()
        self.build(error='Результат уже существует и отличается')
        self.assertEqual(self.snapshot(), before)

    def test_changed_pdf_and_tampered_skill_cannot_be_silently_replaced(self):
        self.build()
        self.pdf.write_bytes(self.pdf.read_bytes() + b'\n% replaced')
        before = self.snapshot()
        self.build(error='Результат уже существует и отличается')
        self.assertEqual(self.snapshot(), before)
        renderer = self.skill / 'scripts' / 'render_report.py'
        renderer.write_text('raise RuntimeError("unexpected execution")\n')
        before = self.snapshot()
        self.build(error='scripts/render_report.py')
        self.assertEqual(self.snapshot(), before)

    def test_check_replays_the_complete_bundle_and_never_restores_missing_files(self):
        result = self.build()
        before = self.snapshot()
        self.assertEqual(self.build('--check'), result)
        self.assertEqual(self.snapshot(), before)
        verification = self.pdf.with_suffix('.verification.json')
        original = verification.read_bytes()
        verification.write_bytes(original + b'\n')
        before = self.snapshot()
        self.build('--check', error='Результат уже существует и отличается')
        self.assertEqual(self.snapshot(), before)
        verification.write_bytes(original)
        self.pdf.with_suffix('.publication.json').unlink()
        before = self.snapshot()
        self.build('--check', error='Не найден файл проверяемого комплекта')
        self.assertEqual(self.snapshot(), before)

    def test_previous_is_bound_to_check_and_different_deal_is_rejected(self):
        previous = self.base / 'previous.pdf'
        self.build()
        for source, target in zip(self.artifacts(), self.artifacts(previous)):
            source.rename(target)
        result = self.build()
        self.assertTrue(result['retention']['ok'])
        self.assertEqual(result['retention']['pdf_sha256'], digest(previous))
        self.assertEqual(result, self.build('--check', '--previous', previous))
        previous.write_bytes(previous.read_bytes() + b'\n')
        self.build('--check', error='Хеши предыдущего выпуска')

    def test_draft_reports_missing_content_without_publishing_a_final(self):
        from reportlab.pdfgen.canvas import Canvas
        previous = self.base / 'prior.pdf'
        self.build()
        from pypdf import PdfReader, PdfWriter
        extra = self.base / 'supplement.pdf'
        canvas = Canvas(str(extra))
        canvas.drawString(10, 700, '01.02.2026  732.4 %')
        canvas.save()
        writer = PdfWriter()
        writer.append(PdfReader(self.pdf))
        writer.append(PdfReader(extra))
        writer.write(previous)
        revised = self.base / 'next.pdf'
        result = self.build('--previous', previous, pdf=revised)
        self.assertIn('retention', result['final_blockers'])
        self.assertIn('732.4 %', result['retention']['losses']['amounts'])
        self.assertIn(['date', '2026-02-01'], result['retention']['losses']['markers'])
        self.assertEqual(result, self.build('--previous', previous, '--check', pdf=revised))
        self.build('--previous', extra, pdf=revised, error='заёмщик')

    def test_output_must_be_separate_from_inputs(self):
        target = self.pdf.with_suffix('.input.json')
        os.link(self.answers, target)
        before = self.snapshot()
        self.build(error='Выход совпадает с исходным файлом')
        self.assertEqual(self.snapshot(), before)


if __name__ == '__main__':
    unittest.main()
