"""Synthetic end-to-end coverage for the versioned report questionnaire."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from pypdf import PdfReader


ROOT = Path(__file__).resolve().parents[1]
DATE = '2026-11-17'


def put(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def load(path):
    return json.loads(path.read_bytes())


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def fact(value, source, unit=None):
    return {'status': 'confirmed', 'value': value, 'sources': [source],
            **({'unit': unit} if unit else {})}


def evidence(sid, excerpt):
    return {'source_id': sid, 'document_date': DATE, 'excerpt': excerpt}


class ReportQuestionnaireTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        installed = tempfile.TemporaryDirectory()
        cls.addClassCleanup(installed.cleanup)
        cls.skill = Path(installed.name) / 'borrower-scoring'
        build = subprocess.run([sys.executable, str(ROOT / 'scripts/build_skill.py'), '--output', str(cls.skill)],
                               capture_output=True, text=True, timeout=90)
        if build.returncode:
            raise AssertionError(build.stdout + build.stderr)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.seed = self.base / 'seed.json'
        self.template = self.base / 'questions.json'
        self.answers = self.base / 'answers.json'
        self.output = self.base / 'input.json'
        self.agreement = self.base / 'agreed-inputs.json'
        self.evidence_map = self.base / 'questionnaire-evidence.json'
        self.sources = []
        self.files = []
        self.source('DEAL', 'Ремонт склада.\nЗамена ворот.\n')
        self.source('P1', 'Склад\nУчебный адрес первого объекта\n0\nТребуется ремонт\nРемонт склада.\nУбыток -123\nСумма 12 345 678.\nСумма 23 456 789, далее\nСумма 34 567 890,00.\nСумма 45 678 901руб\n')
        self.source('P2', 'Гараж\nУчебный адрес второго объекта\n')
        self.source('A', 'ИНН 000000000001\n', participant_scope=[{'person_id': 'borrower', 'inn': '000000000001'}])
        self.source('B', 'ИНН 000000000002\n', participant_scope=[{'person_id': 'guarantor', 'inn': '000000000002'}])
        self.raw = {'schema_version': 1, 'publication_version': 1, 'mode': 'full',
                    'composition': 'investor', 'report_id': 'TRAINING', 'title': 'Учебный заём',
                    'subject': 'Учебный заёмщик', 'demo': True, 'as_of': DATE, 'sources': self.sources,
                    'sections': {'cover': {'fields': {'project_summary': fact('Ремонт склада.', 'DEAL')}}},
                    'properties': [
                        {'id': 'warehouse', 'name': 'Учебный склад', 'fields': {
                            'type': fact('Склад', 'P1'), 'pledge_value': fact(0, 'P1', '₽')}},
                        {'id': 'garage', 'name': 'Учебный гараж', 'fields': {'type': fact('Гараж', 'P2')}}],
                    'persons': [
                        {'id': 'borrower', 'name': 'Учебный заёмщик', 'kind': 'legal', 'roles': ['заёмщик'],
                         'identifier': fact('ИНН 000000000001', 'A'), 'checks': {
                             'fssp': {'result': {'status': 'missing', 'value': None, 'sources': [],
                                                 'reason': 'Готовая проверка отсутствует'}}}},
                        {'id': 'guarantor', 'name': 'Учебный поручитель', 'kind': 'person', 'roles': ['поручитель']}]}
        self.approved = {'schema_version': 1, 'checks': [
            {'path': '/properties/0/fields/pledge_value', 'value': self.raw['properties'][0]['fields']['pledge_value'],
             'decision': 'Учебное значение закреплено по документу'}], 'calculation_files': self.files}
        put(self.seed, self.raw)
        put(self.agreement, self.approved)
        self.map_data = {'questionnaire_version': 1, 'seed_sha256': digest(self.seed), 'fields': [
            {'id': '/sections/project/fields/purpose', 'evidence': [evidence('DEAL', 'Замена ворот.'), evidence('P1', 'Требуется ремонт')]},
            {'id': '/properties/0/fields/address', 'evidence': [evidence('P1', 'Учебный адрес первого объекта')]},
            {'id': '/properties/0/fields/area', 'evidence': [evidence('P1', '0')]},
            {'id': '/properties/1/fields/address', 'evidence': [evidence('P2', 'Учебный адрес второго объекта')]},
            {'id': '/persons/1/identifier', 'evidence': [evidence('B', 'ИНН 000000000002')]}]}
        put(self.evidence_map, self.map_data)
        self.create_questionnaire()

    def source(self, sid, content, **metadata):
        path = self.base / (sid + '.txt')
        path.write_text(content, encoding='utf-8')
        self.files.append({'path': path.name, 'sha256': digest(path)})
        self.sources.append({'id': sid, 'title': 'Учебный документ ' + sid, 'locator': path.name,
                             'revision': digest(path), 'document_date': DATE, **metadata})
        return path

    def cli(self, program, *args, error=None):
        cmd = [sys.executable, str(self.skill / 'scripts' / program), *map(str, args)]
        result = subprocess.run(cmd, cwd=self.base, capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 2 if error else 0, result.stdout + result.stderr)
        if error:
            self.assertIn(error, result.stdout + result.stderr)
        return result

    def questionnaire(self, command, *args, error=None):
        return self.cli('report_questionnaire.py', command, self.seed, *args, error=error)

    def create_questionnaire(self):
        self.questionnaire('template', self.template)
        self.questionnaire('skeleton', self.answers)
        self.question_data = load(self.template)
        self.answer_data = load(self.answers)
        self.assertTrue(all(row['status'] is None for row in self.answer_data['answers']))
        self.assertEqual(self.question_data['seed_sha256'], digest(self.seed))
        self.assertEqual(self.question_data['agreement_sha256'], digest(self.agreement))
        self.assertEqual(self.question_data['evidence_sha256'], digest(self.evidence_map))

    def row(self, path):
        return next(row for row in self.answer_data['answers'] if row['id'] == path)

    def confirmed(self, path, value, sid, excerpt=None):
        row = self.row(path)
        row.update(status='confirmed', value=value, evidence=[evidence(sid, excerpt if excerpt is not None else str(value))],
                   reason=None)
        return row

    def fill_answers(self):
        for row in self.answer_data['answers']:
            row.update(status='missing', value=None, evidence=[], reason='В готовых материалах нет сведения')
        for path, value, sid in [('/sections/project/fields/purpose', 'Замена ворот.', 'DEAL'),
                                 ('/properties/0/fields/address', 'Учебный адрес первого объекта', 'P1'),
                                 ('/properties/1/fields/address', 'Учебный адрес второго объекта', 'P2'),
                                 ('/persons/1/identifier', 'ИНН 000000000002', 'B')]:
            self.confirmed(path, value, sid)
        put(self.answers, self.answer_data)

    def compile(self, *, error=None, output=None):
        return self.questionnaire('compile', self.answers, output or self.output, error=error)

    def test_seed_to_deterministic_pdf_and_independent_replay(self):
        original_seed = self.seed.read_bytes()
        original_agreement = self.agreement.read_bytes()
        original_evidence = self.evidence_map.read_bytes()
        fixed = {row['id']: row for row in self.question_data['fixed_fields']}
        questions = {row['id']: row for row in self.question_data['questions']}
        self.assertNotIn('/properties/0/fields/pledge_value', questions)
        self.assertEqual(fixed['/properties/0/fields/pledge_value']['value']['value'], 0)
        self.assertIn('/persons/0/checks/fssp/result', fixed)
        self.assertIn('/sections/cover/fields/project_summary', fixed)
        self.assertIn('/properties/0/fields/type', fixed)
        self.assertIn('/persons/1/checks/criminal_record/result', fixed)
        self.assertIn('/sections/financial/statements/revenue/2', questions)
        self.assertEqual(questions['/sections/financial/statements/revenue/2']['kind'], 'number')
        first = questions['/properties/0/fields/address']
        second = questions['/properties/1/fields/address']
        self.assertEqual(first['field'], 'Адрес')
        self.assertEqual(questions['/sections/cover/fields/amount']['field'], 'Сумма займа')
        self.assertEqual(first['subject']['id'], 'warehouse')
        self.assertEqual(second['subject']['id'], 'garage')
        self.assertEqual({source['id'] for source in first['allowed_sources']}, {'P1'})
        self.assertEqual({source['id'] for source in second['allowed_sources']}, {'P2'})
        self.fill_answers()
        self.row('/properties/1/fields/owner').update(status='not_applicable', reason='Учебная неприменимость')
        put(self.answers, self.answer_data)
        self.compile()
        first_result = self.output.read_bytes()
        result = load(self.output)
        self.assertEqual(result['properties'][0]['fields']['pledge_value'], fact(0, 'P1', '₽'))
        self.assertEqual(result['sections']['cover']['fields']['project_summary'], fact('Ремонт склада.', 'DEAL'))
        self.assertEqual(result['properties'][1]['fields']['owner']['status'], 'not_applicable')
        self.assertEqual(result['persons'][0]['checks'], self.raw['persons'][0]['checks'])
        self.assertEqual(result['persons'][1]['identifier']['value'], 'ИНН 000000000002')
        self.assertEqual(result['sources'], self.raw['sources'])
        self.compile()
        self.assertEqual(first_result, self.output.read_bytes())
        pdf = self.base / 'report.pdf'
        rendered = self.cli('render_report.py', self.output, pdf)
        self.assertTrue(json.loads(rendered.stdout)['publication_verified'])
        pages = [' '.join(page.extract_text().split()) for page in PdfReader(pdf).pages]
        for name, address in [('Учебный склад', 'Учебный адрес первого объекта'),
                              ('Учебный гараж', 'Учебный адрес второго объекта')]:
            self.assertTrue(any(name in page and address in page for page in pages))
        self.assertTrue(any('Ремонт склада.' in page for page in pages))
        verified = json.loads(self.cli('verify_full_report.py', self.output, pdf).stdout)
        self.assertTrue(verified['ok'])
        self.assertEqual(verified['input_sha256'], digest(self.output))
        self.assertEqual(self.seed.read_bytes(), original_seed)
        self.assertEqual(self.agreement.read_bytes(), original_agreement)
        self.assertEqual(self.evidence_map.read_bytes(), original_evidence)

    def test_implicit_ip_kind_is_preserved_in_compiled_input(self):
        self.raw['persons'][0].update(kind='ip')
        put(self.seed, self.raw)
        self.template.unlink()
        self.answers.unlink()
        self.map_data['seed_sha256'] = digest(self.seed)
        put(self.evidence_map, self.map_data)
        self.create_questionnaire()
        self.fill_answers()
        seed_bytes = self.seed.read_bytes()
        self.compile()
        compiled = load(self.output)
        self.assertEqual(compiled['sections']['financial']['kind'], 'ip')
        self.assertEqual(self.seed.read_bytes(), seed_bytes)

    def test_failed_answer_cannot_replace_seed_or_previous_output(self):
        self.fill_answers()
        self.compile()
        original = self.output.read_bytes()
        seed = self.seed.read_bytes()
        good = deepcopy(self.answer_data)
        for mutation, error in [
                (lambda rows: rows.append(deepcopy(rows[0])), 'повторный'),
                (lambda rows: rows.pop(), 'Пропущенные'),
                (lambda rows: rows.append({'id': '/properties/0/fields/pledge_value'}), 'Неизвестный'),
                (lambda rows: rows.append({'id': '/sections/cover/fields/project_summary', 'status':'missing', 'value':None, 'evidence':[], 'reason':'Произвольное понижение'}), 'Неизвестный'),
                (lambda rows: rows[0].update(layout='alternate'), 'ровно набор'),
                (lambda rows: rows[0].update(status='calculated', value=7), 'недопустимый статус'),
                (lambda rows: rows[0].update(scenario_only=True), 'ровно набор')]:
            with self.subTest(error=error):
                self.answer_data = deepcopy(good)
                mutation(self.answer_data['answers'])
                put(self.answers, self.answer_data)
                self.compile(error=error)
                self.assertEqual(self.output.read_bytes(), original)
                self.assertEqual(self.seed.read_bytes(), seed)
        self.answer_data = deepcopy(good)
        self.answer_data['seed_sha256'] = '0'*64
        put(self.answers, self.answer_data)
        self.compile(error='другой версии')
        self.assertEqual(self.output.read_bytes(), original)
        put(self.answers, good)
        self.compile(error='должны различаться', output=self.seed)
        self.assertEqual(self.seed.read_bytes(), seed)

    def test_rejects_wrong_subject_source_wrong_date_and_unbacked_text(self):
        self.fill_answers()
        good = deepcopy(self.answer_data)
        cases = [('/properties/0/fields/address', 'Учебный адрес второго объекта', 'P2', 'чужой источник'),
                 ('/persons/1/identifier', 'ИНН 000000000001', 'A', 'чужой источник'),
                 ('/sections/project/fields/purpose', 'Новая непроверенная фраза', 'DEAL', 'не закреплена'),
                 ('/properties/0/fields/address', 'Ремонт склада.', 'P1', 'не закреплена'),
                 ('/sections/project/fields/purpose', 'Замена ворот. Вывод модели.', 'DEAL', 'совпасть с выдержкой')]
        for path, value, sid, error in cases:
            with self.subTest(path=path, error=error):
                self.answer_data = deepcopy(good)
                self.confirmed(path, value, sid, excerpt='Замена ворот.' if error == 'совпасть с выдержкой' else None)
                put(self.answers, self.answer_data)
                self.compile(error=error)
                self.assertFalse(self.output.exists())
        self.answer_data = deepcopy(good)
        self.row('/properties/0/fields/address')['evidence'][0]['document_date'] = '2026-11-16'
        put(self.answers, self.answer_data)
        self.compile(error='чужой источник')

    def test_model_cannot_supply_numeric_strings_or_unapproved_numbers(self):
        self.fill_answers()
        self.confirmed('/sections/cover/fields/amount', '0', 'DEAL')
        put(self.answers, self.answer_data)
        self.compile(error='конечное число JSON')
        self.confirmed('/properties/0/fields/area', 0, 'P1')
        target = self.row('/sections/cover/fields/amount')
        target.update(status='missing', value=None, evidence=[], reason='Нет подтверждения')
        put(self.answers, self.answer_data)
        self.compile(error='Число без подтверждённого происхождения')
        self.assertFalse(self.output.exists())

    def test_numeric_excerpt_cannot_match_part_of_a_different_amount(self):
        entry = next(item for item in self.map_data['fields'] if item['id'] == '/properties/0/fields/area')
        for fragment in ('123', '345', '678', '12 345', '23 456', '34 567', '45 678', '678 901'):
            with self.subTest(fragment=fragment):
                entry['evidence'] = [evidence('P1', fragment)]
                put(self.evidence_map, self.map_data)
                self.questionnaire('template', self.base/'invalid-questions.json', error='выдержка карты отсутствует')
        entry['evidence'] = [evidence('P1', '-123'), evidence('P1', '12 345 678'),
                             evidence('P1', '23 456 789'), evidence('P1', '34 567 890,00')]
        put(self.evidence_map, self.map_data)
        self.questionnaire('template', self.base/'numeric-questions.json')

    def test_explicit_conflict_requires_two_distinct_saved_excerpts(self):
        self.fill_answers()
        row = self.row('/sections/project/fields/purpose')
        row.update(status='conflicting', value=None, reason='Разные формулировки в документах',
                   evidence=[evidence('DEAL', 'Замена ворот.'), evidence('P1', 'Требуется ремонт')])
        put(self.answers, self.answer_data)
        self.compile()
        entry = load(self.output)['sections']['project']['fields']['purpose']
        self.assertEqual(entry['status'], 'conflicting')
        self.assertIsNone(entry['value'])
        self.assertEqual(entry['sources'], ['DEAL', 'P1'])
        row['evidence'].pop()
        put(self.answers, self.answer_data)
        self.compile(error='датированные основания')

    def test_changed_seed_or_agreement_blocks_compile(self):
        self.fill_answers()
        self.raw['title'] = 'Другая редакция'
        put(self.seed, self.raw)
        self.compile(error='другой версии')
        self.raw['title'] = 'Учебный заём'
        put(self.seed, self.raw)
        self.approved['checks'][0]['decision'] = 'Новая запись основания'
        put(self.agreement, self.approved)
        self.compile(error='другой версии')

    def test_existing_financial_sheet_and_its_approval_are_unchanged(self):
        # The second configuration uses a ready, separately checked financial page.
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.lib.pagesizes import A4

        path = self.base / 'financial.pdf'
        sheet = Canvas(str(path), pagesize=A4)
        # This fixture uses the report's fonts so the normal sheet check can read Cyrillic.
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        pdfmetrics.registerFont(TTFont('QuestionnaireFixtureBody', str(self.skill/'modules/financial/assets/fonts/RobotoFlex-Text.ttf')))
        sheet.setFont('QuestionnaireFixtureBody', 10)
        sheet.drawString(30, 780, 'ОБРАЗЕЦ / УСЛОВНЫЕ ДАННЫЕ / ' + DATE)
        sheet.drawString(30, 750, self.raw['subject'] + ', ИНН 000000000001')
        sheet.setFont('QuestionnaireFixtureBody', 24)
        sheet.drawString(30, 700, 'Финансовый отчёт')
        sheet.save()
        descriptor = {'path': path.name, 'sha256': digest(path), 'as_of': DATE, 'subject': self.raw['subject']}
        self.raw['sections']['financial'] = {'investor_sheet': descriptor}
        self.approved['checks'].append({'path': '/sections/financial/investor_sheet', 'value': descriptor,
                                       'decision': 'Условный проверенный лист'})
        self.files.append({'path': path.name, 'sha256': digest(path)})
        put(self.seed, self.raw)
        put(self.agreement, self.approved)
        self.map_data['seed_sha256'] = digest(self.seed)
        put(self.evidence_map, self.map_data)
        self.template = self.base/'questions-ready.json'
        self.answers = self.base/'answers-ready.json'
        self.create_questionnaire()
        self.assertNotIn('/sections/financial/statements/revenue/0', {row['id'] for row in self.answer_data['answers']})
        self.fill_answers()
        self.compile()
        self.assertEqual(load(self.output)['sections']['financial'], self.raw['sections']['financial'])
        self.assertEqual(digest(path), descriptor['sha256'])
        pdf = self.base/'report-ready.pdf'
        self.cli('render_report.py', self.output, pdf)
        self.assertTrue(json.loads(self.cli('verify_full_report.py', self.output, pdf).stdout)['ok'])


if __name__ == '__main__':
    unittest.main()
