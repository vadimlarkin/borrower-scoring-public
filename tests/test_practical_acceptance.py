"""Combined lifecycle acceptance with synthetic people and injected source boundary.

No live service or real client document is used by these regression checks.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from borrower_scoring.documents import ROOT, DocumentStore
from borrower_scoring.workflow import Workflow, WorkflowError
from test_documents import DiskFixture
from test_workflow import result


class PracticalAcceptanceTests(unittest.TestCase):
    def test_json_three_participant_lifecycle_keeps_manual_history_across_document_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            run = project / 'run'
            source = ROOT + 'Займы/Обезличенная приёмка'
            first = source + '/03 Проверка/Подтверждение.txt'
            signature = source + '/01 Входящие/Архив.zip.sig'
            disk = DiskFixture({first: b'initial evidence', signature: b'preserved signature'}, page_size=1)
            workflow = Workflow(run)
            initial = workflow.fetch_documents(source, disk)
            self.assertTrue(initial['complete'])
            draft = {'schema_version': 1, 'deal_id': 'synthetic-acceptance', 'output_format': 'json',
                     'project_dir': str(project), 'participants': [
                         {'id': 'ip', 'kind': 'ip', 'name': 'Обезличенный предприниматель',
                          'inn': '000000000001', 'roles': ['borrower'],
                          'applicability': {'criminal_record': 'yes', 'business': 'yes', 'extra_report': 'yes'}},
                         {'id': 'a', 'kind': 'legal', 'name': 'Обезличенная компания А',
                          'inn': '0000000002', 'roles': ['related_company']},
                         {'id': 'b', 'kind': 'legal', 'name': 'Обезличенная компания Б',
                          'inn': '0000000003', 'roles': ['related_company']} ]}
            planned = workflow.create_plan(draft)
            workflow.confirm(planned['plan_hash'])
            self.assertEqual(len(planned['tasks']), 36)
            original_file = Path(DocumentStore(run).load()['files'][first]['versions'][0]['local_path'])
            original_hash = hashlib.sha256(original_file.read_bytes()).hexdigest()
            manual = {'task_id': 'a:1', 'summary': 'Прочитано сохранённое подтверждение',
                      'observed_at': '2026-11-01T10:00:00+03:00', 'identity': 'confirmed',
                      'query': {'inn': '0000000002'}, 'evidence_paths': [str(original_file)],
                      'question': 'Вопрос: уточнить охват документа'}
            workflow.import_results([manual])

            def boundary(person, check, *, evidence_dir, config):
                if person['id'] == 'ip' and check['step'] == 4:
                    raise KeyboardInterrupt()
                return result(evidence_dir)
            with self.assertRaises(KeyboardInterrupt):
                Workflow(run, collector=boundary).run()
            interrupted = workflow.status()
            completed = deepcopy(interrupted['tasks']['ip:1']['result'])
            retained_manual = deepcopy(interrupted['tasks']['a:1']['manual'])
            self.assertEqual(interrupted['tasks']['ip:1']['status'], 'complete')

            def resumed_boundary(person, check, *, evidence_dir, config):
                if person['id'] == 'ip' and check['step'] <= 3:
                    self.fail('Completed search was repeated after interruption')
                if person['id'] == 'ip' and check['step'] == 4:
                    return result(evidence_dir, status='blocked', reason_code='CAPTCHA',
                                  coverage={'complete': False, 'query': {'inn': person['inn']}, 'pages': 0},
                                  summary='CAPTCHA: поиск не завершён')
                if person['id'] == 'ip' and check['step'] == 5:
                    return result(evidence_dir, status='partial', identity='candidate',
                                  coverage={'complete': False, 'query': {'inn': person['inn']}, 'pages': 1},
                                  summary='Одна страница, принадлежность не установлена')
                return result(evidence_dir)
            resumed = Workflow(run, collector=resumed_boundary).resume()
            self.assertEqual(resumed['tasks']['ip:1']['result'], completed)
            self.assertEqual(resumed['tasks']['a:1']['manual'], retained_manual)
            self.assertEqual(resumed['tasks']['ip:4']['status'], 'blocked')
            self.assertEqual(resumed['tasks']['ip:5']['status'], 'blocked')
            self.assertFalse(resumed['ready'])
            first_export = Path(resumed['collection_exports'][-1]['path'])
            first_export_bytes = first_export.read_bytes()
            self.assertEqual(json.loads(first_export_bytes)['tasks']['a:1']['manual'], retained_manual)

            # A new upstream version requires renewed reading and confirmation.
            disk.files[first] = b'updated evidence'
            disk.modified[first] = '2026-11-17T12:00:00Z'
            changed = workflow.fetch_documents(client=disk)
            self.assertTrue(changed['complete'])
            self.assertNotEqual(changed['revision'], initial['revision'])
            self.assertTrue(workflow.status()['documents_review_required'])
            with self.assertRaises(WorkflowError):
                workflow.resume()
            replanned = workflow.create_plan(draft)
            workflow.confirm(replanned['plan_hash'])
            after = workflow.status()
            self.assertEqual(after['tasks']['a:1']['manual'], retained_manual)
            self.assertEqual(after['tasks']['ip:1']['result'], completed)
            self.assertEqual(hashlib.sha256(original_file.read_bytes()).hexdigest(), original_hash)
            self.assertEqual(first_export.read_bytes(), first_export_bytes)
            self.assertFalse(list(run.rglob('*.xlsx')))
            self.assertEqual(len(DocumentStore(run).load()['files'][first]['versions']), 2)
            self.assertFalse(after['ready'])
