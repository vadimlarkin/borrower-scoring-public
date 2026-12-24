"""Saved-check publication stays offline, scoped, dated, and versioned."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from borrower_scoring.workflow import Workflow
from test_workflow import plan, result

ROOT=Path(__file__).resolve().parents[1]
SCRIPTS=ROOT/'skills/borrower-scoring/scripts'
sys.path.insert(0,str(SCRIPTS))
from prepare_collection import prepare, publish
try:
    from pypdf import PdfReader
    import reportlab
    HAS_PDF=True
except ImportError:
    HAS_PDF=False


@unittest.skipUnless(HAS_PDF,'PDF dependencies are not installed in this interpreter')
class SavedCollectionReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.project=Path(self.tmp.name)/'deal';self.run=self.project/'collection'
        self.workflow=Workflow(self.run,collector=lambda p,c,**kw:result(kw['evidence_dir']))
        raw=plan(self.project);raw['output_format']='json'
        self.workflow.confirm(self.workflow.create_plan(raw)['plan_hash'])
        self.report=self.workflow.run()
        self.workflow.attest('Test employee','Подтверждён данный обезличенный набор результатов')
        self.state=(self.run/'state.json').read_bytes()
        # Existing financial material must not select the financial report mode.
        (self.project/'financial.json').write_text('{"unrelated":"financial"}')

    def cli(self,**options):
        command=[sys.executable,str(SCRIPTS/'prepare_collection.py'),'--run-dir',str(self.run),
                 '--as-of',options.pop('as_of','2026-11-17'),'--report-dir',str(self.project/'reports')]
        for key,value in options.items():command.extend(['--'+key.replace('_','-'),str(value)])
        return subprocess.run(command,capture_output=True,text=True)

    def test_public_saved_check_has_its_own_mode_dates_and_versions_without_collection(self):
        before={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in self.run.rglob('*') if p.is_file() and p.name!='report.json'}
        evidence=self.report['tasks']['company:1']['result']['evidence'][0]
        dates=self.project/'dates.json'
        dates.write_text(json.dumps({evidence['sha256']:{'document_date':'2026-10-29','obtained_at':'2026-11-01T09:00:00+03:00'}}))
        completed=self.cli(source_dates=dates);self.assertEqual(completed.returncode,0,completed.stderr)
        published=json.loads(completed.stdout);data=json.loads(Path(published['input']).read_text())
        self.assertEqual(data['mode'],'borrower');self.assertEqual(len(data['persons']),1)
        self.assertEqual(len(data['persons'][0]['checks']),11)
        self.assertEqual(data['persons'][0]['identifier']['status'],'unverified')
        source=data['sources'][0]
        self.assertEqual(source['document_date'],'2026-10-29')
        self.assertEqual(source['obtained_at'],'2026-11-01T09:00:00+03:00')
        self.assertEqual(source['checked_at'],'2026-11-03T12:00:00+00:00')
        self.assertEqual(source['url'],'https://example.test/search')
        self.assertEqual(data['persons'][0]['checks']['focus']['result']['as_of'],'2026-11-03')
        pdf=Path(published['pdf']);old=pdf.read_bytes()
        reader=PdfReader(pdf);text='\n'.join(p.extract_text() for p in reader.pages)
        for term in ('Проверка участника','Дата проверки','2026-11-03'):
            self.assertIn(term,text)
        self.assertNotIn('Финансовое состояние',text)
        links=[annotation.get_object().get('/A',{}).get('/URI') for page in reader.pages for annotation in page.get('/Annots',[])]
        self.assertNotIn('https://example.test/search',links)
        for term in ('2026-10-29','2026-11-01','PDF сформирован','[company-1]'):
            self.assertNotIn(term,text)
        self.assertFalse(list(self.project.rglob('*.xlsx')))
        self.assertEqual((self.run/'state.json').read_bytes(),self.state)
        self.assertEqual(before,{str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in self.run.rglob('*') if p.is_file() and p.name!='report.json'})
        second=self.cli(as_of='2026-11-17');self.assertEqual(second.returncode,0,second.stderr)
        second_data=json.loads(Path(json.loads(second.stdout)['input']).read_text())
        self.assertNotEqual(json.loads(second.stdout)['pdf'],str(pdf));self.assertEqual(pdf.read_bytes(),old)
        self.assertEqual(second_data['persons'],data['persons'])
        self.assertEqual(second_data['sources'][0]['checked_at'],source['checked_at'])
        self.assertEqual(second_data['sources'],data['sources'])
        # Continue the same run. Completed checks must not be queried again.
        self.workflow.collector=lambda *a,**k:self.fail('completed check recollected')
        resumed=self.workflow.resume();self.assertEqual(resumed['tasks']['company:1']['result']['observed_at'],source['checked_at'])

    def test_snapshot_date_is_preserved_in_the_source_and_check_result(self):
        self.run = self.project/'dated-collection'
        workflow = Workflow(self.run, collector=lambda p, c, **kw: {
            **result(kw['evidence_dir']), 'observed_at': '2026-11-19T12:00:00+03:00',
        })
        raw = plan(self.project)
        raw['output_format'] = 'json'
        workflow.confirm(workflow.create_plan(raw)['plan_hash'])
        observed = workflow.run()
        evidence = observed['tasks']['company:1']['result']['evidence'][0]
        dates = self.project/'dates.json'
        dates.write_text(json.dumps({evidence['sha256']: {'document_date': '2026-11-18'}}))
        completed = self.cli(as_of='2026-11-19', source_dates=dates)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        published = json.loads(completed.stdout)
        data = json.loads(Path(published['input']).read_text())
        self.assertEqual(data['sources'][0]['document_date'], '2026-11-18')
        check = data['persons'][0]['checks']['focus']['result']
        self.assertEqual(check['document_date'], '2026-11-18')
        self.assertEqual(check['as_of'], '2026-11-19')
        self.assertIn('SHA-256', data['sources'][0]['locator'])
        reader = PdfReader(published['pdf'])
        links = [annotation.get_object().get('/A', {}).get('/URI')
                 for page in reader.pages for annotation in page.get('/Annots', [])]
        self.assertNotIn('https://example.test/search', links)

    def test_public_error_retains_previous_revision_and_unknown_dates_are_not_invented(self):
        first=self.cli();self.assertEqual(first.returncode,0,first.stderr)
        published=json.loads(first.stdout);pdf=Path(published['pdf']);old=pdf.read_bytes()
        data=json.loads(Path(published['input']).read_text())
        self.assertIsNone(data['sources'][0]['document_date']);self.assertIsNone(data['sources'][0]['obtained_at'])
        metadata=self.project/'future.json';evidence=self.report['tasks']['company:1']['result']['evidence'][0]
        metadata.write_text(json.dumps({evidence['sha256']:{'document_date':'2026-11-18'}}))
        failed=self.cli(source_dates=metadata);self.assertNotEqual(failed.returncode,0)
        self.assertEqual(pdf.read_bytes(),old)
        self.assertEqual(len(list((self.project/'reports').glob('revision-*'))),1)
        self.assertFalse(list((self.project/'reports').glob('.preparing-*')))
        saved_dates=Path(published['revision_dir'])/'source-dates.json'
        saved_dates.write_text('{}')  # Different bytes from the retained, hashed descriptor.
        tampered=self.cli();self.assertNotEqual(tampered.returncode,0)
        self.assertEqual(pdf.read_bytes(),old)

    def test_pending_partial_and_tampered_evidence_remain_limited_and_no_network_is_called(self):
        evidence=Path(self.report['tasks']['company:1']['result']['evidence'][0]['path']);evidence.write_text('changed')
        with patch.object(Workflow,'run',side_effect=AssertionError('run called')), patch.object(Workflow,'resume',side_effect=AssertionError('resume called')), patch('borrower_scoring.sources.collect',side_effect=AssertionError('network called')):
            output=publish(self.run,'2026-11-17',self.project/'reports')
        data=json.loads(Path(output['input']).read_text());fact=data['persons'][0]['checks']['focus']['result']
        self.assertEqual(fact['status'],'unverified');self.assertIn('evidence_hash_mismatch',fact['reason'])
        self.assertTrue(any('Полнота и актуальность' in note for note in data['report_notes']))
        self.assertEqual((self.run/'state.json').read_bytes(),self.state)

    def test_source_date_descriptors_cannot_attach_to_unknown_evidence_or_escape_deal(self):
        with self.assertRaisesRegex(ValueError,'неизвестное подтверждение'):
            prepare(self.report,'2026-11-17',source_dates={'wrong':{'document_date':'2026-11-01'}})
        with self.assertRaisesRegex(ValueError,'папке сделки'):
            publish(self.run,'2026-11-17',Path(self.tmp.name)/'outside')
