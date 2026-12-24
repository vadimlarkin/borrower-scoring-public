import json
from pathlib import Path
import tempfile
import unittest

from borrower_scoring.workflow import Workflow, WorkflowError
from test_workflow import plan, result


class JsonCollectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / 'deal'
        self.run = self.project / '03 Проверка' / 'run'
        self.workflow = Workflow(self.run, collector=lambda p, c, **kw: result(kw['evidence_dir']))
        draft = plan(self.project)
        draft.pop('output_format', None)
        self.workflow.confirm(self.workflow.create_plan(draft)['plan_hash'])

    def test_collection_resume_exports_json_and_never_creates_excel(self):
        first = self.workflow.run()
        second = self.workflow.resume()
        exports = second['collection_exports']
        self.assertEqual(len(exports), 2)
        self.assertNotEqual(exports[0]['path'], exports[1]['path'])
        self.assertEqual(json.loads(Path(exports[0]['path']).read_text())['tasks'], first['tasks'])
        self.assertFalse(list(self.project.rglob('*.xlsx')))
        self.assertIsNone(second['workbook_manifest'])
        self.assertEqual(first['tasks']['company:1']['result']['observed_at'],
                         second['tasks']['company:1']['result']['observed_at'])

    def update(self, question=''):
        evidence = self.project / 'manual-source.txt'
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_text('Проверенный источник')
        return {'task_id': 'company:1', 'summary': 'Проверенный ручной результат',
                'observed_at': '2026-11-17T12:00:00+03:00', 'identity': 'confirmed',
                'query': {'inn': '7701234567'}, 'evidence_paths': [str(evidence)],
                'question': question}

    def test_direct_manual_update_keeps_source_and_open_question_until_explained_resolution(self):
        self.workflow.import_results([self.update('Вопрос: уточнить прежнее название')])
        state = self.workflow.import_results([self.update()])
        manual = state['tasks']['company:1']['manual']
        self.assertEqual(manual['question_status'], 'open')
        self.assertTrue(Path(manual['evidence'][0]['path']).is_file())
        state = self.workflow.import_results([self.update('Итог: вопрос снят, выписка содержит прежнее название')])
        text = state['tasks']['company:1']['manual']['question']
        self.assertIn('Вопрос: уточнить прежнее название', text)
        self.assertIn('Итог: вопрос снят', text)
        self.assertEqual(state['tasks']['company:1']['manual']['question_status'], 'resolved')
        self.assertFalse(list(self.project.rglob('*.xlsx')))

    def test_unknown_or_duplicate_tasks_do_not_partially_commit(self):
        before = self.workflow.state_path.read_bytes()
        bad = {**self.update(), 'task_id': 'unknown:1'}
        for updates in ([self.update(), bad], [self.update(), self.update()]):
            with self.assertRaises(WorkflowError):
                self.workflow.import_results(updates)
            self.assertEqual(self.workflow.state_path.read_bytes(), before)

    def test_export_cannot_replace_existing_file(self):
        target = self.project / 'existing.json'
        target.write_text('keep')
        with self.assertRaises(WorkflowError):
            self.workflow.export(target)
        self.assertEqual(target.read_text(), 'keep')
