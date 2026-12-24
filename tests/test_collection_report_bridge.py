import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

from borrower_scoring.workflow import Workflow
from test_workflow import plan, result

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'skills/borrower-scoring/scripts'
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location('prepare_collection', SCRIPTS/'prepare_collection.py')
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class CollectionReportBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name)/'deal'
        self.workflow = Workflow(self.project/'run', collector=lambda p,c,**kw:result(kw['evidence_dir']))
        raw = plan(self.project);raw['output_format']='json'
        self.workflow.confirm(self.workflow.create_plan(raw)['plan_hash'])

    def test_source_evidence_is_carried_and_plan_identity_stays_unverified(self):
        report = self.workflow.run()
        data = bridge.prepare(report, '2026-11-17')
        p = data['persons'][0]
        self.assertEqual(p['identifier']['status'], 'unverified')
        self.assertEqual(len(p['checks']), 11)
        self.assertEqual(p['checks']['focus']['result']['status'], 'confirmed')
        self.assertEqual(p['checks']['focus']['result']['value'], 'Совпадений не найдено в указанном охвате.')
        self.assertIn('7701234567', p['checks']['focus']['scope']['value'])
        self.assertEqual(p['checks']['focus']['result']['sources'], ['company-1'])
        self.assertIn('SHA-256', data['sources'][0]['locator'])
        self.assertEqual(p['checks']['focus']['question']['status'], 'not_applicable')
        self.assertFalse(list(self.project.rglob('*.xlsx')))

    def test_revalidated_tampered_source_never_becomes_confirmed_pdf_fact(self):
        report = self.workflow.run()
        path = Path(report['tasks']['company:1']['result']['evidence'][0]['path'])
        path.write_text('changed')
        data = bridge.prepare(self.workflow.status(), '2026-11-17')
        self.assertEqual(data['persons'][0]['checks']['focus']['result']['status'], 'unverified')
        self.assertIn('evidence_hash_mismatch', data['persons'][0]['checks']['focus']['result']['reason'])
        self.assertEqual(data['persons'][0]['checks']['focus']['result']['value'],
                         'Отрицательный результат поиска требует подтверждения.')

    def test_incomplete_coverage_does_not_publish_a_negative_result(self):
        report = self.workflow.run()
        task = report['tasks']['company:1']
        task['status'] = 'blocked'
        task['issues'] = ['incomplete_coverage']
        task['result']['coverage']['complete'] = False
        data = bridge.prepare(report, '2026-11-17')
        check = data['persons'][0]['checks']['focus']
        self.assertEqual(check['result']['status'], 'unverified')
        self.assertNotIn('Совпадений не найдено', check['result']['value'])
        self.assertEqual(check['scope']['status'], 'unverified')

    def test_pending_tasks_keep_missing_fields_without_source_claims(self):
        data = bridge.prepare(self.workflow.status(), '2026-11-17')
        check = data['persons'][0]['checks']['focus']
        self.assertEqual(check['result']['status'], 'missing')
        self.assertEqual(check['result']['value'], None)
        self.assertEqual(data['sources'], [])

    def test_manual_query_does_not_confirm_the_planned_search_scope(self):
        evidence=self.project/'manual.txt';evidence.write_text('Результат сохранённого запроса')
        report=self.workflow.import_results([{'task_id':'company:1','summary':'Ручная проверка',
            'observed_at':'2026-11-03T12:00:00+03:00','identity':'confirmed',
            'query':{'inn':'7701234567'},'evidence_paths':[str(evidence)]}])
        data=bridge.prepare(report,'2026-11-17')
        scope=data['persons'][0]['checks']['focus']['scope']
        self.assertEqual(scope['status'],'confirmed')
        self.assertIn('7701234567',scope['value'])
        self.assertNotIn('regions',scope['value'])
        self.assertNotIn('courts',scope['value'])
        self.assertEqual(data['sources'][0]['checked_at'],'2026-11-03T12:00:00+03:00')
        self.assertIsNone(data['sources'][0]['document_date'])
