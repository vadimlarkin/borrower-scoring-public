import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from borrower_scoring.documents import (ROOT, DocumentError, DocumentStore, canonical)
from borrower_scoring.workflow import Workflow, WorkflowError


class DiskFixture:
    def __init__(self, files=None, page_size=100):
        self.files = files or {}
        self.modified = {}
        self.downloads = []
        self.pages = []
        self.page_size = page_size
        self.failures = {}
        self.bad_bytes = {}
        self.on_download = None

    def info(self, path):
        if path in self.failures:
            raise self.failures[path]
        if path in self.files:
            data = self.files[path]
            return {'name': path.rsplit('/', 1)[1], 'path': path, 'type': 'file',
                    'size': len(data), 'md5': hashlib.md5(data).hexdigest(),
                    'sha256': hashlib.sha256(data).hexdigest(), 'resource_id': 'id-' + path,
                    'modified': self.modified.get(path, '2026-11-05T00:00:00Z')}
        if any(p.startswith(path + '/') for p in self.files) or path == ROOT + 'Пусто':
            return {'name': path.rsplit('/', 1)[1], 'path': path, 'type': 'dir'}
        raise DocumentError('not_found', 404)

    def page(self, path, offset):
        self.pages.append((path, offset))
        children = {path + '/' + p[len(path) + 1:].split('/')[0]
                    for p in self.files if p.startswith(path + '/')}
        children = sorted(children)
        return {'_embedded': {'total': len(children), 'offset': offset,
                              'items': [self.info(p) for p in children[offset:offset + self.page_size]]}}

    def download(self, path, destination, expected_size):
        self.downloads.append(path)
        if self.on_download:
            self.on_download(path)
        destination.write_bytes(self.bad_bytes.get(path, self.files[path]))


def plan(project):
    return {'schema_version': 1, 'output_format': 'xlsx', 'deal_id': 'disk-test', 'project_dir': str(project),
            'participants': [{'id': 'company', 'kind': 'legal', 'name': 'Технический пример',
                              'roles': ['заёмщик']}]}


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.project = Path(self.temporary.name)
        self.workflow = Workflow(self.project / '03 Проверка' / 'run')
        self.store = DocumentStore(self.workflow.run_dir)
        self.source = ROOT + 'Займы/Тест'
        self.a = self.source + '/А/Отчёт.pdf'
        self.b = self.source + '/Б/Отчёт.pdf'

    def test_all_documented_path_forms_and_scope_guards(self):
        for path in ('Займы/Тест', self.source, 'vd:/example-shared-disk/disk/Займы/Тест',
                     'https://disk.360.yandex.ru/client/vd/example-shared-disk/disk/%D0%97%D0%B0%D0%B9%D0%BC%D1%8B/%D0%A2%D0%B5%D1%81%D1%82'):
            self.assertEqual(canonical(path), self.source)
        for path in ('disk:/Займы', 'vd:other:disk:/x', '../x', 'a//b', 'a/../x', 'a\\x',
                     'https://evil.example/client/vd/example-shared-disk/disk/x',
                     'https://disk.360.yandex.ru/client/vd/example-shared-disk/disk/%2e%2e/x'):
            with self.subTest(path=path), self.assertRaises(DocumentError):
                canonical(path)
        with self.assertRaises(DocumentError):
            self.workflow.fetch_documents(ROOT, DiskFixture())

    def test_nested_russian_names_pagination_duplicates_archives_signatures_and_resume(self):
        files = {self.a: b'pdf A', self.b: b'pdf B', self.source + '/Архив.zip': b'zip',
                 self.source + '/Архив.zip.sig': b'signature'}
        # 101 files forces more than one full API page.
        files.update({self.source + f'/Документ-{n:03}.txt': b'x' for n in range(101)})
        client = DiskFixture(files)
        result = self.workflow.fetch_documents(self.source, client)
        self.assertTrue(result['complete'])
        self.assertEqual(result['file_count'], 105)
        self.assertIn((self.source, 100), client.pages)
        manifest = self.store.load()
        self.assertEqual(manifest['org_id'], '0000000')
        self.assertEqual(manifest['vd_hash'], 'example-shared-disk')
        for path, data in files.items():
            version = manifest['files'][path]['versions'][0]
            self.assertEqual(Path(version['local_path']).read_bytes(), data)
            self.assertTrue(version['local_relative'].endswith(path[len(self.source) + 1:]))
            self.assertEqual(version['verification'], 'remote_hash')
            self.assertEqual(version['remote']['resource_id'], 'id-' + path)
        before = len(client.downloads)
        second = self.workflow.fetch_documents(client=client)
        self.assertEqual(len(client.downloads), before)
        self.assertEqual(second['revision'], result['revision'])
        self.assertNotIn('href', self.store.path.read_text())

    def test_no_remote_version_marker_is_size_only_and_always_refetched(self):
        client = DiskFixture({self.a: b'A'})
        original_info = client.info
        def without_hash_or_date(path):
            return {key: value for key, value in original_info(path).items()
                    if key not in {'md5', 'sha256', 'modified'}}
        client.info = without_hash_or_date
        self.assertTrue(self.workflow.fetch_documents(self.source, client)['complete'])
        self.assertEqual(self.store.load()['files'][self.a]['versions'][0]['verification'], 'size_only')
        client.files[self.a] = b'B'
        self.assertTrue(self.workflow.fetch_documents(client=client)['complete'])
        versions = self.store.load()['files'][self.a]['versions']
        self.assertEqual(len(versions), 2)
        self.assertEqual(Path(versions[-1]['local_path']).read_bytes(), b'B')

    def test_interrupt_resume_keeps_verified_file_and_retries_partial(self):
        client = DiskFixture({self.a: b'A', self.b: b'B'})
        def interrupt(path):
            if path == self.b:
                raise KeyboardInterrupt
        client.on_download = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.workflow.fetch_documents(self.source, client)
        self.assertEqual(self.store.load()['status'], 'interrupted')
        self.assertFalse(self.store.summary()['complete'])
        client.on_download = None
        self.assertTrue(self.workflow.fetch_documents(client=client)['complete'])
        self.assertEqual(client.downloads.count(self.a), 1)
        self.assertEqual(client.downloads.count(self.b), 2)
        self.assertFalse(list(self.store.root.rglob('.download-*')))

    def test_changed_remote_gets_new_version_and_requires_plan_review(self):
        client = DiskFixture({self.a: b'A'})
        self.workflow.fetch_documents(self.source, client)
        report = self.workflow.create_plan(plan(self.project))
        self.workflow.confirm(report['plan_hash'])
        first = self.store.load()['files'][self.a]['versions'][0]
        client.files[self.a] = b'new'
        self.workflow.fetch_documents(client=client)
        versions = self.store.load()['files'][self.a]['versions']
        self.assertEqual(len(versions), 2)
        self.assertEqual(Path(first['local_path']).read_bytes(), b'A')
        self.assertTrue(self.workflow.status()['documents_review_required'])
        with self.assertRaises(WorkflowError):
            self.workflow.resume()
        updated = self.workflow.create_plan(plan(self.project))
        self.assertNotEqual(updated['plan_hash'], report['plan_hash'])
        self.assertFalse(updated['plan']['confirmed'])
        confirmed = self.workflow.confirm(updated['plan_hash'])
        self.assertFalse(confirmed['documents_review_required'])
        self.assertFalse(confirmed['ready'])
        self.assertTrue(all(t['result'] is None for t in confirmed['tasks'].values()))

    def test_incomplete_download_and_bad_hash_are_distinct_and_block_plan(self):
        client = DiskFixture({self.a: b'1234'})
        for data, code in ((b'12', 'size_mismatch'), (b'abcd', 'hash_mismatch')):
            client.bad_bytes[self.a] = data
            result = self.workflow.fetch_documents(self.source, client)
            self.assertFalse(result['complete'])
            self.assertEqual(result['errors'][0]['code'], code)
            self.assertFalse(self.store.load()['files'][self.a]['versions'])
            with self.assertRaises(WorkflowError):
                self.workflow.create_plan(plan(self.project))
        self.assertFalse(list(self.store.root.rglob('.download-*')))
        client.bad_bytes.clear()
        self.assertTrue(self.workflow.fetch_documents(client=client)['complete'])

    def test_access_errors_not_confused_with_empty_or_missing_files(self):
        for status, code in ((401, 'unauthorized'), (403, 'access_denied'), (404, 'not_found'),
                             (423, 'locked'), (429, 'rate_limited'), (503, 'service_unavailable')):
            client = DiskFixture()
            client.failures[self.source] = DocumentError(code, status)
            result = self.workflow.fetch_documents(self.source, client)
            self.assertFalse(result['complete'])
            self.assertFalse(result['empty'])
            self.assertEqual(result['errors'][0], {'path': self.source, 'code': code, 'http_status': status})
        with tempfile.TemporaryDirectory() as folder:
            empty = Workflow(Path(folder) / 'run').fetch_documents('Пусто', DiskFixture())
            self.assertTrue(empty['empty'])
            self.assertEqual(empty['file_count'], 0)
            self.assertTrue(empty['complete'])

    def test_file_error_does_not_prevent_independent_downloads(self):
        client = DiskFixture({self.a: b'A', self.b: b'B'})
        client.bad_bytes[self.a] = b'bad'
        result = self.workflow.fetch_documents(self.source, client)
        self.assertFalse(result['complete'])
        self.assertEqual(self.store.load()['files'][self.b]['status'], 'verified')
        client.bad_bytes.clear()
        self.workflow.fetch_documents(client=client)
        self.assertEqual(client.downloads.count(self.b), 1)

    def test_file_scope_avoids_siblings_and_deleted_source_preserves_previous_version(self):
        client = DiskFixture({self.a: b'A', self.b: b'B'})
        result = self.workflow.fetch_documents(self.a, client)
        self.assertTrue(result['complete'])
        self.assertEqual(client.downloads, [self.a])
        self.assertEqual(client.pages, [])
        del client.files[self.a]
        result = self.workflow.fetch_documents(client=client)
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'][0]['code'], 'not_found')
        self.assertTrue(Path(self.store.load()['files'][self.a]['versions'][0]['local_path']).exists())

    def test_missing_previously_seen_file_blocks_complete_folder(self):
        client = DiskFixture({self.a: b'A', self.b: b'B'})
        self.workflow.fetch_documents(self.source, client)
        del client.files[self.a]
        result = self.workflow.fetch_documents(client=client)
        self.assertFalse(result['complete'])
        self.assertEqual(self.store.load()['files'][self.a]['status'], 'missing_remote')
        self.assertTrue(self.store.load()['files'][self.a]['versions'])

    def test_local_tamper_detected_and_repaired_as_new_version(self):
        client = DiskFixture({self.a: b'A'})
        self.workflow.fetch_documents(self.source, client)
        self.workflow.create_plan(plan(self.project))
        version = self.store.load()['files'][self.a]['versions'][0]
        Path(version['local_path']).write_bytes(b'tampered')
        self.assertFalse(self.workflow.status()['documents']['complete'])
        self.workflow.fetch_documents(client=client)
        self.assertEqual(len(self.store.load()['files'][self.a]['versions']), 2)
        self.assertTrue(self.workflow.status()['documents_review_required'])

    def test_changed_source_during_download_and_bad_listing_do_not_complete(self):
        client = DiskFixture({self.a: b'A'})
        client.on_download = lambda _: client.modified.update({self.a: '2026-11-06T00:00:00Z'})
        result = self.workflow.fetch_documents(self.source, client)
        self.assertFalse(result['complete'])
        self.assertIn('source_changed_during_download', str(self.store.load()))
        client.on_download = None
        with patch.object(client, 'page', return_value={'_embedded': {'items': [], 'offset': 0, 'total': 1}}):
            result = self.workflow.fetch_documents(client=client)
        self.assertEqual(result['errors'][0]['code'], 'incomplete_listing')

    def test_scope_and_symlink_escape_are_refused(self):
        client = DiskFixture({self.a: b'A'})
        self.workflow.fetch_documents(self.source, client)
        with self.assertRaises(DocumentError):
            self.workflow.fetch_documents(self.b, client)
        with patch.object(client, 'page', return_value={'_embedded': {'items': [client.info(self.a)], 'offset': 0, 'total': 1}}):
            result = self.workflow.fetch_documents(client=client)
        self.assertEqual(result['errors'][0]['code'], 'invalid_listing_scope')
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder) / 'run'
            run.mkdir()
            (run / 'documents').symlink_to(self.project, target_is_directory=True)
            with self.assertRaises(DocumentError):
                Workflow(run).fetch_documents(self.source, DiskFixture({self.a: b'A'}))
        self.assertFalse((self.project / 'manifest.json').exists())

    def test_remote_manual_book_retains_contract_and_evidence_on_resume(self):
        from test_workflow import edit_excel
        client = DiskFixture({self.a: b'initial'})
        self.workflow.fetch_documents(self.source, client)
        draft = self.workflow.create_plan(plan(self.project))
        self.workflow.confirm(draft['plan_hash'])
        manifest = self.workflow.export()['workbook_manifest']
        original_book = Path(manifest['workbook'])
        original_bytes = original_book.read_bytes()
        edited_book = self.project / 'edited.xlsx'
        edited_book.write_bytes(original_bytes)
        row = manifest['sheets'][0]['rows']['1']
        edit_excel(edited_book, row,
                   'Результат: Документы сверены\nДата поиска: 2026-11-05\nЗапрос: ИНН из плана\n'
                   'Принадлежность: подтверждена\nФайлы: А/Отчёт.pdf')
        remote_book = self.source + '/Проверка.xlsx'
        client.files[remote_book] = edited_book.read_bytes()
        client.files[self.a] = b'new signed evidence'
        self.workflow.fetch_documents(client=client)
        downloaded_book = Path(self.store.load()['files'][remote_book]['versions'][-1]['local_path'])
        draft = self.workflow.create_plan(plan(self.project))
        self.assertEqual(draft['workbook_manifest']['workbook'], str(original_book))
        self.workflow.confirm(draft['plan_hash'])
        imported = self.workflow.import_manual(downloaded_book)
        manual = imported['tasks']['company:1']['manual']
        self.assertEqual(imported['tasks']['company:1']['status'], 'complete')
        self.assertEqual(Path(manual['evidence'][0]['path']).read_bytes(), b'new signed evidence')
        self.assertEqual(imported['workbook_manifest']['workbook'], str(downloaded_book))
        self.workflow.collector = lambda *a, **kw: {'status': 'manual_required', 'summary': 'Ручной остаток'}
        resumed = self.workflow.resume()
        self.assertEqual(resumed['tasks']['company:1']['manual'], manual)
        self.assertEqual(resumed['tasks']['company:1']['status'], 'complete')
        self.assertNotEqual(resumed['workbook_manifest']['workbook'], str(downloaded_book))
        self.assertEqual(original_book.read_bytes(), original_bytes)
        self.assertFalse(resumed['ready'])

    def test_local_book_resolves_exact_source_relative_evidence_without_basename_guess(self):
        from test_workflow import edit_excel
        client = DiskFixture({self.a: b'A', self.b: b'B'})
        self.workflow.fetch_documents(self.source, client)
        draft = self.workflow.create_plan(plan(self.project))
        self.workflow.confirm(draft['plan_hash'])
        manifest = self.workflow.export()['workbook_manifest']
        book = Path(manifest['workbook'])
        row = manifest['sheets'][0]['rows']['1']
        prefix = ('Результат: Документы сверены\nДата поиска: 2026-11-05\nЗапрос: ИНН из плана\n'
                  'Принадлежность: подтверждена\nФайлы: ')
        edit_excel(book, row, prefix + 'Отчёт.pdf')
        self.assertEqual(self.workflow.import_manual()['tasks']['company:1']['status'], 'blocked')
        edit_excel(book, row, prefix + 'А/Отчёт.pdf')
        task = self.workflow.import_manual()['tasks']['company:1']
        self.assertEqual(task['status'], 'complete')
        self.assertEqual(Path(task['manual']['evidence'][0]['path']).read_bytes(), b'A')

    def test_same_reference_cannot_silently_replace_existing_person_evidence(self):
        from test_workflow import edit_excel
        draft = self.workflow.create_plan(plan(self.project))
        self.workflow.confirm(draft['plan_hash'])
        manifest = self.workflow.export()['workbook_manifest']
        original = self.workflow.run_dir / 'persons/company/manual.txt'
        original.parent.mkdir(parents=True)
        original.write_bytes(b'original person evidence')
        edit_excel(Path(manifest['workbook']), manifest['sheets'][0]['rows']['1'],
                   'Результат: Сверено\nДата поиска: 2026-11-05\nЗапрос: ИНН из плана\n'
                   'Принадлежность: подтверждена\nФайлы: manual.txt')
        first = self.workflow.import_manual()['tasks']['company:1']['manual']
        self.assertEqual(Path(first['evidence'][0]['path']).read_bytes(), b'original person evidence')
        self.workflow.fetch_documents(self.source, DiskFixture({self.source + '/manual.txt': b'different remote evidence'}))
        draft = self.workflow.create_plan(plan(self.project))
        self.workflow.confirm(draft['plan_hash'])
        task = self.workflow.import_manual()['tasks']['company:1']
        self.assertEqual(task['status'], 'blocked')
        self.assertTrue(any('ambiguous_document_reference' in issue for issue in task['issues']))
        self.assertTrue(any(h.get('manual') == first for h in task['history']))
        self.assertEqual(original.read_bytes(), b'original person evidence')

    def test_repeated_unchanged_sync_keeps_attestation_but_new_source_revokes_it(self):
        from test_workflow import result
        client = DiskFixture({self.a: b'A'})
        self.workflow.collector = lambda person, check, **kw: result(kw['evidence_dir'])
        self.workflow.fetch_documents(self.source, client)
        draft = self.workflow.create_plan(plan(self.project))
        self.workflow.confirm(draft['plan_hash'])
        self.workflow.run()
        self.assertTrue(self.workflow.attest('Сотрудник', 'Проверены даты и подтверждения')['ready'])
        self.workflow.fetch_documents(client=client)
        self.assertTrue(self.workflow.status()['ready'])
        client.files[self.a] = b'new'
        self.workflow.fetch_documents(client=client)
        self.assertFalse(self.workflow.status()['ready'])
        self.assertIsNone(self.workflow.status()['attestation'])
        with self.assertRaises(WorkflowError):
            self.workflow.attest('Сотрудник', 'Без нового плана')


class McpInputTests(unittest.TestCase):
    def test_invalid_refresh_preserves_the_manifest_and_plan(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            run = Workflow(root / 'run')
            source = ROOT + 'A'
            self.assertTrue(run.fetch_documents(source, DiskFixture({source: b'A'}))['complete'])
            run.create_plan(plan(root))
            manifest = DocumentStore(run.run_dir).path
            saved = (manifest.read_bytes(), run.state_path.read_bytes())
            invalid = root / 'invalid.json'
            invalid.write_text('{')
            for packet, code in ((None, 'disk_mcp_input_required'), (invalid, 'invalid_mcp_input'),
                                 (root / 'absent.json', 'unreadable_mcp_input')):
                with self.subTest(input=packet):
                    result = run.fetch_documents(mcp_input=packet)
                    self.assertFalse(result['complete'])
                    self.assertEqual(result['errors'][0]['code'], code)
                    self.assertEqual((manifest.read_bytes(), run.state_path.read_bytes()), saved)

    def test_snapshot_rechecks_pages_and_metadata_around_the_transfer(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            store = DocumentStore(root/'run')
            source = ROOT + 'folder'
            a = source + '/A'
            b = source + '/B'
            fixture = DiskFixture({a: b'A', b: b'B'}, page_size=1)
            first = {'info': {path: fixture.info(path) for path in (source, a, b)},
                     'pages': {source: [fixture.page(source, i)['_embedded'] for i in range(2)]}}
            last = json.loads(json.dumps(first))
            packet = root/'mcp.json'
            for name in ('A','B'):
                (root/name).write_bytes(name.encode())
            def sync():
                packet.write_text(json.dumps({'before': first, 'after': last, 'downloads': {a:'A', b:'B'}}))
                return store.sync(source, mcp_input=packet)
            self.assertTrue(sync()['complete'])
            last['info'][a]['modified'] = '2026-11-24T12:00:00Z'
            self.assertIn('source_changed_during_download', [e['code'] for e in sync()['errors']])
            last['info'][a] = first['info'][a]
            last['pages'][source].pop()
            self.assertIn('incomplete_listing', [e['code'] for e in sync()['errors']])

    def test_rounded_size_without_digest_cannot_verify_bytes(self):
        with tempfile.TemporaryDirectory() as work:
            root=Path(work).resolve()
            path=ROOT+'A'
            record={'name':'A','type':'file','path':path}
            packet=root/'packet.json'
            snapshot={'info':{path:record}}
            packet.write_text(json.dumps({'before':snapshot,'after':snapshot,'downloads':{path:'A'}}))
            (root/'A').write_bytes(b'A')
            result=DocumentStore(root/'run').sync(path,mcp_input=packet)
            self.assertFalse(result['complete'])
            self.assertEqual(result['errors'][0]['code'], 'invalid_resource_size')


if __name__ == '__main__':
    unittest.main()
