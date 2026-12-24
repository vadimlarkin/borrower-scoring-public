import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class CLITests(unittest.TestCase):
    def command(self, run_dir, *args):
        environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        process = subprocess.run([sys.executable, "-m", "borrower_scoring", "--run-dir", str(run_dir), *args],
                                 capture_output=True, text=True, env=environment)
        self.assertNotIn("Traceback", process.stderr)
        return process.returncode, json.loads(process.stdout)

    def test_fetch_documents_cli_persists_results_and_returns_failure_for_incomplete(self):
        import hashlib
        from borrower_scoring.documents import ROOT
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder)
            run = stage / 'run'
            packet = stage / 'mcp.json'
            source = ROOT + 'Займы/CLI'
            path = source + '/Файл.txt'
            data = b'x' * 1301
            (stage / 'bytes').write_bytes(data)
            snapshot = {
                'info': {source: {'name': 'CLI', 'type': 'dir', 'path': source},
                         path: {'name': 'Файл.txt', 'path': path, 'type': 'file',
                                'md5': hashlib.md5(data).hexdigest(),
                                'sha256': hashlib.sha256(data).hexdigest(), 'resource_id': 'fixture-1'}},
                'pages': {source: [{'offset': 0, 'total': 1, 'items': [{'path': path, 'type': 'file',
                                                                          'name': 'Файл.txt'}]}]}}
            bundle = {'before': snapshot, 'after': snapshot, 'downloads': {path: 'bytes'}}
            packet.write_text(json.dumps(bundle))
            args = ('fetch-documents', '--mcp-input', str(packet))
            code, result = self.command(run, *args, '--source', source)
            self.assertEqual(code, 0, result)
            manifest = json.loads(Path(result['manifest_path']).read_text())
            v = manifest['files'][path]['versions'][0]
            self.assertEqual(v['verified']['size'], 1301)
            self.assertEqual(Path(v['local_path']).read_bytes(), data)
            bundle['downloads'] = {}
            snapshot['info'][path].pop('sha256')
            snapshot['info'][path].pop('resource_id')
            packet.write_text(json.dumps(bundle))
            self.assertTrue(self.command(run, *args)[1]['complete'])
            self.assertEqual(json.loads(Path(result['manifest_path']).read_text())['files'][path]['versions'], [v])
            snapshot['info'][path]['md5'] = hashlib.md5(b'updated').hexdigest()
            bundle['downloads'] = {path: 'bytes'}
            packet.write_text(json.dumps(bundle))
            code, result = self.command(run, *args)
            self.assertEqual(code, 2)
            self.assertEqual(result['errors'][0]['code'], 'hash_mismatch')
            self.assertEqual(Path(v['local_path']).read_bytes(), data)

    def test_previous_financial_manifest_resumes_from_disk_mcp_and_blocks_changed_listing(self):
        import hashlib
        from borrower_scoring.documents import ROOT
        source = ROOT + 'Пример'
        remote = source + '/a.txt'
        legacy = Path(__file__).resolve().parents[1]/'skills/borrower-scoring/modules/financial/scripts/fetch_yandex_disk.py'
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary)
            work = stage/'work'
            work.mkdir()
            local = 'originals/old/a.txt'
            original = work/local
            original.parent.mkdir(parents=True)
            original.write_bytes(b'abc')
            md5 = hashlib.md5(b'abc').hexdigest()
            sha = hashlib.sha256(b'abc').hexdigest()
            meta = {'name': 'a.txt', 'type': 'file', 'path': remote, 'size': 3, 'md5': md5}
            fingerprint = {k: meta.get(k) for k in ('resource_id', 'modified', 'size', 'md5', 'sha256')}
            fingerprint.update(sha256=sha, resource_id='fixture-legacy')
            (work/'source-manifest.json').write_text(json.dumps({
                'source': source, 'schema_version': 'shared-disk-sources-1.0',
                'files': {remote: {'status': 'verified', 'fingerprint': fingerprint,
                                   'local_path': local, 'size': 3, 'md5': md5, 'sha256': sha,
                                   'downloaded_at': '2026-11-05'}}}))
            snapshot = {'info': {source: {'name':'Пример','type':'dir','path':source}, remote:meta},
                        'pages': {source: [{'offset':0,'total':1,'items':[meta]}]}}
            packet = stage/'mcp.json'
            args = [sys.executable, str(legacy), source, str(work), '--mcp-input', str(packet)]
            packet.write_text(json.dumps({'before':snapshot, 'after':snapshot}))
            result = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            item = json.loads((work/'source-manifest.json').read_text())['files'][remote]
            self.assertTrue(item['reused'])
            self.assertEqual(item['local_path'], local)
            saved_manifest = (work/'source-manifest.json').read_bytes()
            saved_history = set((work/'history').iterdir())
            for invalid_args in (args[:-2], [*args[:-1], str(stage/'absent.json')]):
                result = subprocess.run(invalid_args, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual((work/'source-manifest.json').read_bytes(), saved_manifest)
                self.assertEqual(set((work/'history').iterdir()), saved_history)
            after = json.loads(json.dumps(snapshot))
            after['pages'][source] = [{'offset':0,'total':0,'items':[]}]
            packet.write_text(json.dumps({'before':snapshot, 'after':after}))
            result = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn('source_changed_during_listing', json.loads(result.stdout)['errors'][0]['code'])
            self.assertEqual(original.read_bytes(), b'abc')
            self.assertTrue(list((work/'history').glob('*.json')))

    def test_both_fetch_commands_detect_removal_of_an_empty_directory(self):
        from borrower_scoring.documents import ROOT
        source = ROOT + 'Пример'
        path = source + '/Пустая'
        script = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/modules/financial/scripts/fetch_yandex_disk.py'
        directory = {'name': 'Пример', 'type': 'dir', 'path': source}
        child = {'name': 'Пустая', 'type': 'dir', 'path': path}
        empty_page = {'offset': 0, 'total': 0, 'items': []}
        before = {'info': {source: directory, path: child},
                  'pages': {source: [{'offset': 0, 'total': 1, 'items': [child]}], path: [empty_page]}}
        after = {'info': {source: directory}, 'pages': {source: [empty_page]}}
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder)
            packet = stage / 'mcp.json'
            packet.write_text(json.dumps({'before': before, 'after': after}))
            code, result = self.command(stage/'run', 'fetch-documents', '--source', source,
                                        '--mcp-input', str(packet))
            self.assertEqual(code, 2, result)
            self.assertEqual(result['errors'][0]['code'], 'source_changed_during_listing')
            process = subprocess.run([sys.executable, str(script), source, str(stage/'legacy'),
                                      '--mcp-input', str(packet)], capture_output=True, text=True)
            self.assertEqual(process.returncode, 2, process.stdout + process.stderr)
            self.assertEqual(json.loads(process.stdout)['errors'][0]['code'], 'source_changed_during_listing')

    def test_both_fetch_commands_use_metadata_from_listing_and_info(self):
        import hashlib
        from borrower_scoring.documents import ROOT
        source = ROOT + 'Пример'
        path = source + '/a.txt'
        script = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/modules/financial/scripts/fetch_yandex_disk.py'
        identity = {'type': 'file', 'name': 'a.txt', 'path': path}
        checksum = hashlib.md5(b'abc').hexdigest()
        listed = {**identity, 'md5': checksum}
        info = {**identity, 'size': 3}
        snapshot = {'info': {source: {'name': 'Пример', 'type': 'dir', 'path': source}, path: info},
                    'pages': {source: [{'offset': 0, 'total': 1, 'items': [listed]}]}}
        for legacy in (False, True):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as folder:
                stage = Path(folder)
                packet = stage / 'packet.json'
                work = stage / 'run'
                info.pop('md5', None)
                def fetch():
                    packet.write_text(json.dumps({'before': snapshot, 'after': snapshot,
                                                  'downloads': {path: 'bytes'}}))
                    if legacy:
                        process = subprocess.run([sys.executable, str(script), source, str(work),
                                                  '--mcp-input', str(packet)], capture_output=True, text=True)
                        return process.returncode, json.loads(process.stdout)
                    return self.command(work, 'fetch-documents', '--source', source, '--mcp-input', str(packet))
                (stage/'bytes').write_bytes(b'xyz')
                code, result = fetch()
                self.assertEqual(code, 2, result)
                self.assertIn(result['errors'][0]['code'], {'hash_mismatch', 'download_checksum_mismatch'})
                (stage/'bytes').write_bytes(b'abc')
                code, result = fetch()
                self.assertEqual(code, 0, result)
                info['md5'] = hashlib.md5(b'xyz').hexdigest()
                code, result = fetch()
                self.assertEqual(code, 2, result)
                self.assertIn('source_changed_during_download', [e['code'] for e in result['errors']])

    def test_legacy_fetch_verifies_and_cleans_local_mcp_downloads(self):
        import hashlib
        from borrower_scoring.documents import ROOT
        source = ROOT + 'Пример'
        path = source + '/a.txt'
        script = Path(__file__).resolve().parents[1] / 'skills/borrower-scoring/modules/financial/scripts/fetch_yandex_disk.py'
        data = b'abc'
        identity = {'type': 'file', 'name': 'a.txt', 'path': path}
        listed = {**identity, 'md5': hashlib.md5(data).hexdigest(),
                  'sha256': hashlib.sha256(data).hexdigest()}
        snapshot = {'info': {source: {'name': 'Пример', 'type': 'dir', 'path': source},
                             path: {**identity, 'size': len(data)}},
                    'pages': {source: [{'offset': 0, 'total': 1, 'items': [listed]}]}}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            packet, work = root/'packet.json', root/'run'

            def fetch(stage, reported_size):
                staged = stage/'file'
                staged.write_bytes(data)
                packet.write_text(json.dumps({'before': snapshot, 'after': snapshot,
                                              'downloads': {path: {'local_path': str(staged),
                                                                   'size': reported_size}}}))
                process = subprocess.run([sys.executable, str(script), source, str(work),
                                          '--mcp-input', str(packet)], capture_output=True, text=True)
                return process.returncode, json.loads(process.stdout), staged

            bad_stage = Path(tempfile.mkdtemp(prefix='yandex-disk-download-bad-'))
            code, result, staged = fetch(bad_stage, 2)
            self.assertEqual(code, 2, result)
            self.assertIn('download_size_mismatch', [e['code'] for e in result['errors']])
            self.assertFalse(staged.exists())
            self.assertFalse(bad_stage.exists())

            good_stage = Path(tempfile.mkdtemp(prefix='yandex-disk-download-good-'))
            code, result, staged = fetch(good_stage, 3)
            self.assertEqual(code, 0, result)
            self.assertFalse(staged.exists())
            self.assertFalse(good_stage.exists())
            record = json.loads((work/'source-manifest.json').read_text())['files'][path]
            self.assertEqual(Path(work/record['local_path']).read_bytes(), data)

    def test_plan_confirmation_and_status_are_short_json_without_source_access(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            run_dir = project / "03 Проверка" / "run"
            plan_path = project / "plan.json"
            plan_path.write_text(json.dumps({"schema_version": 1, "deal_id": "cli-test", "project_dir": str(project),
                "participants": [{"id": "c", "kind": "legal", "name": "Компания", "roles": ["borrower"]}]}))
            code, draft = self.command(run_dir, "plan", "--input", str(plan_path))
            self.assertEqual(code, 0)
            self.assertEqual(draft["operation"], "plan")
            self.assertNotIn("tasks", draft)
            code, error = self.command(run_dir, "run")
            self.assertEqual(code, 2)
            self.assertIn("подтвержд", error["error"])
            code, confirmed = self.command(run_dir, "confirm", "--hash", draft["plan_hash"])
            self.assertEqual(code, 0)
            self.assertTrue(confirmed["confirmed"])
            code, status = self.command(run_dir, "status")
            self.assertEqual(code, 0)
            self.assertFalse(status["ready"])
            report = json.loads(Path(status["report_path"]).read_text(encoding="utf-8"))
            self.assertEqual(len(report["tasks"]), 11)
            self.assertEqual(status["counts"]["pending"], 11)
