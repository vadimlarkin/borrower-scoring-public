import argparse
from contextlib import redirect_stderr
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from borrower_scoring.dataroom import (
    ALWAYS, FINANCE_FOLDER, FOLDER, MANIFEST, RULES, reconcile, render_manifest, upload, verify_handoff,
)
from borrower_scoring.documents import ROOT, hashes

REPO = Path(__file__).resolve().parents[1]
LOAN = ROOT + 'Займы/Учебная сделка'
CADASTRE = '12:34:5678:90'
NOW = datetime(2026, 11, 19, 8, tzinfo=timezone.utc)
LATER = datetime(2026, 11, 19, 9, tzinfo=timezone.utc)


class DataroomTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.data = {
            'deal_id': 'LOAN-TEST', 'loan_folder': LOAN,
            'applicability': {kind: [] for kind in RULES if kind not in (*ALWAYS, 'financial_report')},
            'financial_in_report': True,
            'documents': [],
            'remote': {'path': LOAN + '/' + FOLDER, 'complete': True, 'files': {}},
        }

    def document(self, kind, name, subject='', *, cadastral_number=None, **details):
        path = self.root / name
        path.write_bytes(name.encode())
        file = {'path': name, 'sha256': hashes(path)['sha256'], 'disclosure': 'checked', **details}
        row = {'kind': kind, 'subject': subject, 'files': [file]}
        if cadastral_number is not None:
            row['cadastral_number'] = cadastral_number
        self.data['documents'].append(row)
        return file

    def approved_report(self, name='report-v1.pdf', version='v1'):
        conclusion = self.root / f'conclusion-{version}.json'
        conclusion.write_text(version)
        digest = hashes(conclusion)['sha256']
        self.data['approval'] = {'deal_id': self.data['deal_id'], 'mode': 'full', 'version': version,
                                 'approved_by': 'Ответственный сотрудник', 'approved_on': '2026-11-19',
                                 'reference': 'Приёмка учебного заключения',
                                 'path': conclusion.name, 'sha256': digest}
        self.data['documents'] = [row for row in self.data['documents'] if row['kind'] != 'investment_report']
        return self.document('investment_report', name, conclusion_sha256=digest, version=version)

    def add_collateral_extract(self):
        self.data['applicability']['extract'] = [CADASTRE]
        self.document('extract', 'extract.pdf', CADASTRE)
        self.data['applicability']['photo'] = [CADASTRE]
        self.document('photo', 'collateral.jpg', CADASTRE)

    def run_sync(self, prior=None, now=NOW):
        return reconcile(self.root, self.data, prior, now)

    def put(self, entries):
        for entry in entries:
            self.data['remote']['files'][entry['name']] = entry['sha256']

    def test_partial_run_stages_signed_document_and_lists_missing_vs_unknown(self):
        self.data['applicability'].update(pledge=['Объект 1'], surety=['Поручитель 1'], appraisal=None)
        self.document('pledge', 'signed.pdf', 'Объект 1')
        first = self.run_sync()
        self.assertEqual([file['kind'] for file in first['uploads']], ['pledge'])
        self.assertIsNone(first['receipt']['checked_at'])
        self.put(first['uploads'])
        result = self.run_sync()
        self.assertFalse(result['ready'])
        rows = {row['kind']: row for row in result['rows']}
        self.assertEqual(rows['pledge']['state'], 'ready')
        self.assertEqual(rows['surety']['state'], 'missing')
        self.assertEqual(rows['appraisal']['state'], 'unknown')
        self.assertEqual(rows['refinancing']['state'], 'not_applicable')
        self.assertIn('Документы → Основные', render_manifest(result))

    def test_ready_requires_full_approval_and_verified_required_files_only(self):
        self.data['applicability'].update(insurance=['Дом'], extract=[CADASTRE], registered_extract=[CADASTRE],
                                          photo=['Дом'])
        self.data['documents'].append({'kind': 'insurance', 'subject': 'Дом', 'not_due': True})
        self.document('ipr', 'ipr.pdf')
        self.document('extract', 'extract.pdf', CADASTRE, document_date='2026-11-17')
        self.document('photo', 'house.jpg', 'Дом')
        self.approved_report()
        prepared = self.run_sync()
        self.assertFalse(prepared['ready'])
        self.put(prepared['uploads'])
        verified = self.run_sync()
        self.assertTrue(verified['ready'])
        self.assertIn('12-34-5678-90', [file['name'] for file in verified['loadable']
                                      if file['kind'] == 'extract'][0])
        self.assertIn('До выдачи денег', render_manifest(verified))
        self.assertEqual(next(row for row in verified['rows'] if row['kind'] == 'insurance')['state'], 'deferred')
        self.assertNotIn('financial_report', [file['kind'] for file in verified['loadable']])
        unchanged = self.run_sync(verified['receipt'], LATER)
        self.assertEqual(unchanged['uploads'], [])
        self.assertEqual(unchanged['receipt']['changed_at'], verified['receipt']['changed_at'])
        self.assertEqual(unchanged['receipt']['checked_at'], LATER.isoformat(timespec='seconds'))
        self.data['approval']['mode'] = 'financial'
        self.assertFalse(self.run_sync(verified['receipt'])['ready'])

    def test_empty_unknown_or_omitted_collateral_keeps_other_files_available(self):
        self.document('ipr', 'ipr.pdf')
        self.approved_report()
        self.data['applicability'].update(photo=['Дом'], registered_extract=[CADASTRE])
        self.document('photo', 'house.jpg', 'Дом', cadastral_number=CADASTRE)
        self.document('registered_extract', 'registered.pdf', CADASTRE)
        prepared = self.run_sync()
        self.assertCountEqual([entry['kind'] for entry in prepared['uploads']], ['ipr', 'investment_report'])
        self.put(prepared['uploads'])
        for supplied in ([], None, 'omitted'):
            with self.subTest(supplied=supplied):
                if supplied == 'omitted':
                    self.data['applicability'].pop('extract')
                else:
                    self.data['applicability']['extract'] = supplied
                result = self.run_sync()
                self.assertFalse(result['ready'])
                row = next(row for row in result['rows'] if row['kind'] == 'extract')
                self.assertEqual(row['state'], 'missing')
                self.assertIn('кадастров', row['problem'])
                self.assertIn(row['problem'], render_manifest(result))
                self.assertCountEqual([entry['kind'] for entry in result['loadable']],
                                      ['ipr', 'investment_report'])

    def test_opening_requires_a_verified_extract_for_every_collateral_property(self):
        other = '12:34:5678:91'
        self.data['applicability'].update(extract=[CADASTRE, other],
                                          pledge=['Дом и участок'], photo=['Дом', 'Участок'])
        self.document('ipr', 'ipr.pdf')
        self.approved_report()
        self.document('pledge', 'contract.pdf', 'Дом и участок')
        self.document('photo', 'house.jpg', 'Дом', cadastral_number=CADASTRE)
        self.document('photo', 'land.jpg', 'Участок', cadastral_number=other)
        self.document('extract', 'house.pdf', CADASTRE)
        self.put(self.run_sync()['uploads'])
        partial = self.run_sync()
        self.assertFalse(partial['ready'])
        self.assertEqual({row['subject']: row['state'] for row in partial['rows']
                          if row['kind'] == 'extract'}, {CADASTRE: 'ready', other: 'missing'})
        self.document('extract', 'land.pdf', other)
        staged = self.run_sync(partial['receipt'])
        self.assertFalse(staged['ready'])
        self.assertEqual([entry['subject'] for entry in staged['uploads']], [other])
        self.put(staged['uploads'])
        self.assertTrue(self.run_sync(staged['receipt'])['ready'])

    def test_photos_cover_all_collateral_even_if_a_photo_position_is_omitted(self):
        other = '12:34:5678:91'
        self.data['applicability'].update(extract=[CADASTRE, other], photo=[CADASTRE])
        self.document('ipr', 'ipr.pdf')
        self.approved_report()
        self.document('extract', 'house.pdf', CADASTRE)
        self.document('extract', 'land.pdf', other)
        self.document('photo', 'house.jpg', CADASTRE)
        self.put(self.run_sync()['uploads'])
        partial = self.run_sync()
        self.assertFalse(partial['ready'])
        self.assertTrue(any(row['kind'] == 'photo' and row['state'] == 'missing'
                            for row in partial['rows']))
        self.assertEqual(len(partial['loadable']), 5)

        wrong = '12:34:5678:92'
        self.data['applicability']['photo'].append(wrong)
        self.document('photo', 'other-property.jpg', wrong)
        candidate = self.run_sync()
        self.assertFalse(candidate['ready'])
        self.assertEqual(candidate['uploads'], [])
        self.assertTrue(all(item['subject'] != wrong for item in candidate['loadable']))
        self.data['documents'].pop()

        self.data['applicability']['photo'][-1] = 'Вид того же дома'
        self.document('photo', 'house-front.jpg', 'Вид того же дома', cadastral_number=CADASTRE)
        same_property = self.run_sync()
        self.assertFalse(same_property['ready'])
        self.assertTrue(any(row.get('subject') == other and row['state'] == 'missing'
                            for row in same_property['rows']))
        self.data['documents'][-1].pop('cadastral_number')
        self.assertEqual(self.run_sync()['uploads'], [])
        self.data['documents'].pop()

        self.data['applicability']['photo'][-1] = other
        self.assertFalse(self.run_sync()['ready'])
        self.document('photo', 'land.jpg', other)
        self.put(self.run_sync()['uploads'])
        self.assertTrue(self.run_sync()['ready'])

    def test_separate_finance_and_previous_tranche_get_opening_deadlines(self):
        self.add_collateral_extract()
        self.data['financial_in_report'] = False
        self.data['applicability']['tranche_report'] = ['Транш 1']
        self.approved_report()
        self.document('ipr', 'ipr.pdf')
        self.put(self.run_sync()['uploads'])
        self.assertFalse(self.run_sync()['ready'])
        self.document('financial_report', 'finance.pdf')
        self.document('tranche_report', 'tranche.pdf', 'Транш 1', period='2026-09 — 2026-10')
        self.put(self.run_sync()['uploads'])
        result = self.run_sync()
        self.assertTrue(result['ready'])
        self.assertIn('Отчёты по траншам', render_manifest(result))

    def test_replace_after_verification_and_resume_after_partial_update(self):
        self.add_collateral_extract()
        self.document('ipr', 'ipr.pdf')
        self.approved_report()
        self.put(self.run_sync()['uploads'])
        previous = self.run_sync()['receipt']
        self.approved_report('report-v2.pdf', 'v2')
        first = self.run_sync(previous, LATER)
        self.assertEqual(len(first['uploads']), 1)
        self.assertEqual(first['archives'], [])
        self.assertFalse(first['ready'])
        self.data['operation_failures'] = ['Сбой передачи']
        stalled = self.run_sync(previous, LATER)
        self.assertEqual(stalled['receipt']['checked_at'], previous['checked_at'])
        self.data.pop('operation_failures')
        self.put(first['uploads'])
        resumed = self.run_sync(stalled['receipt'], LATER)
        self.assertEqual(resumed['uploads'], [])
        self.assertEqual(len(resumed['archives']), 1)
        self.assertIn('v1', resumed['archives'][0]['name'])
        self.data['remote']['files'].pop(resumed['archives'][0]['name'])
        self.assertTrue(self.run_sync(previous, LATER)['ready'])

    def test_conflict_keeps_current_report_off_upload_list_and_continues_independent_work(self):
        self.document('ipr', 'ipr.pdf')
        self.approved_report()
        self.put(self.run_sync()['uploads'])
        previous = self.run_sync()['receipt']
        self.data['conflicts'] = ['Документ о залоге расходится с выводом о составе обеспечения']
        self.data['applicability'].update(extract=[CADASTRE], photo=['Дом'])
        self.document('photo', 'photo.jpg', 'Дом')
        result = self.run_sync(previous, LATER)
        self.assertEqual([entry['kind'] for entry in result['uploads']], ['photo'])
        self.assertEqual([entry['kind'] for entry in result['loadable']], ['ipr'])
        self.assertIn('На уточнении', render_manifest(result))
        self.assertFalse(result['ready'])

    def test_remote_scope_and_collisions_are_checked(self):
        self.document('ipr', 'ipr.pdf')
        name = self.run_sync()['uploads'][0]['name']
        self.data['remote']['other_entries'] = [name]
        self.assertFalse(self.run_sync()['uploads'])
        self.data['remote']['files'] = {name: '0' * 64, MANIFEST: '1' * 64}
        self.data['remote'].pop('other_entries')
        self.assertFalse(self.run_sync()['uploads'])
        self.assertIn('Сверить файл с таким же именем', render_manifest(self.run_sync()))
        self.data['remote']['complete'] = False
        with self.assertRaisesRegex(ValueError, 'полный список'):
            self.run_sync()

    def test_no_unverified_bytes_or_duplicate_finance_are_selected(self):
        self.document('ipr', 'prepared.pdf')
        self.data['documents'][0]['files'][0]['sha256'] = '0' * 64
        self.assertFalse(self.run_sync()['uploads'])
        self.document('financial_report', 'finance.pdf')
        with self.assertRaisesRegex(ValueError, 'применимости'):
            self.run_sync()

    def test_source_archive_keeps_signed_contract_with_amendment(self):
        self.data['applicability']['surety'] = ['Поручитель']
        signed = self.document('surety', 'contract.pdf', 'Поручитель')
        self.put(self.run_sync()['uploads'])
        previous = self.run_sync()['receipt']
        amendment = self.document('surety', 'amendment.pdf', 'Поручитель', label='Допсоглашение 1')
        self.data['documents'].pop()
        self.data['documents'][0]['files'] = [signed, amendment]
        self.put(self.run_sync(previous)['uploads'])
        result = self.run_sync(previous)
        self.assertEqual(len(result['loadable']), 2)
        self.assertEqual(result['archives'], [])

    def test_conflicting_local_versions_do_not_block_independent_documents(self):
        self.data['applicability']['pledge'] = ['Дом']
        first = self.document('pledge', 'pledge-one.pdf', 'Дом')
        second = self.document('pledge', 'pledge-two.pdf', 'Дом')
        self.data['documents'].pop()
        self.data['documents'][0]['files'] = [first, second]
        self.document('ipr', 'ipr.pdf')
        result = self.run_sync()
        self.assertEqual([entry['kind'] for entry in result['uploads']], ['ipr'])
        self.assertIn('Сверить версии файлов с одинаковым именем', render_manifest(result))

    def test_internal_escrow_evidence_gates_opening_and_cannot_be_listed(self):
        self.add_collateral_extract()
        self.data['applicability']['construction'] = ['Дом']
        self.document('ipr', 'ipr.pdf')
        self.approved_report()
        self.document('construction', 'escrow.pdf', 'Дом')
        self.put(self.run_sync()['uploads'])
        self.assertFalse(self.run_sync()['ready'])
        self.data['internal_confirmations'] = {'construction': 'Условия наполнения и срок зафиксированы'}
        result = self.run_sync()
        self.assertTrue(result['ready'])
        self.assertNotIn('Условия наполнения и срок', render_manifest(result))

    def test_redacted_file_is_named_as_copy_and_cannot_match_original(self):
        self.data['applicability']['construction'] = ['Дом']
        scoped = self.document('construction', 'copy.pdf', 'Дом', disclosure='redacted')
        scoped['original_sha256'] = scoped['sha256']
        self.assertFalse(self.run_sync()['uploads'])
        scoped['original_sha256'] = '1' * 64
        self.assertTrue(self.run_sync()['uploads'][0]['name'].endswith(' - копия.pdf'))

    def test_signed_put_transmits_exact_bytes_without_oauth(self):
        file = self.document('ipr', 'ipr.pdf')
        args = argparse.Namespace(sha256=file['sha256'], file=self.root / file['path'])
        endpoint = MagicMock()
        endpoint.__enter__.return_value.status = 201

        def check_request(request, timeout):
            self.assertEqual(request.get_method(), 'PUT')
            self.assertEqual(request.data.read(), b'ipr.pdf')
            self.assertEqual(request.get_header('Content-length'), '7')
            self.assertIsNone(request.get_header('Authorization'))
            return endpoint

        with patch('sys.stdin', io.StringIO('https://upload.yandex.net/signed')), \
             patch('borrower_scoring.dataroom.build_opener') as opener:
            opener.return_value.open.side_effect = check_request
            self.assertEqual(upload(args), 0)
        opener.return_value.open.assert_called_once()

    def test_digest_change_between_plan_and_upload_blocks_transport(self):
        self.document('ipr', 'ipr.pdf')
        args = argparse.Namespace(sha256='0' * 64, file=self.root / 'ipr.pdf')
        stderr = io.StringIO()
        with patch('sys.stdin', io.StringIO('https://upload.yandex.net/signed')), \
             patch('borrower_scoring.dataroom.build_opener') as opener, redirect_stderr(stderr):
            self.assertEqual(upload(args), 2)
        opener.assert_not_called()
        self.assertNotIn('upload.yandex.net', stderr.getvalue())

    def prepare_handoff(self, *, complete=False):
        self.document('ipr', 'ipr.pdf')
        report = self.approved_report()
        if complete:
            self.add_collateral_extract()
        approved_sha = report['sha256']
        self.data['approval']['pdf_sha256'] = approved_sha
        self.data['handoff'] = {
            'finance': {'path': LOAN + '/' + FINANCE_FOLDER, 'complete': True,
                        'name': 'Инвестиционный отчёт.pdf', 'files': {'Инвестиционный отчёт.pdf': approved_sha}},
        }
        self.put(self.run_sync()['uploads'])
        result = self.run_sync()
        manifest = render_manifest(result).encode('utf-8')
        self.data['remote']['files'][MANIFEST] = hashlib.sha256(manifest).hexdigest()
        return result['receipt'], manifest, approved_sha

    def test_handoff_separates_delivered_partial_package_and_tracker_closure(self):
        evidence = self.prepare_handoff()
        result = verify_handoff(self.root, self.data, *evidence)
        self.assertEqual(result['package_status'], 'incomplete')
        self.assertEqual(result['handoff_status'], 'verified')
        self.assertEqual(result['closure_status'], 'not_requested')
        self.assertTrue(all(result['checks'].values()))

        identity = {'deal_id': self.data['deal_id'], 'issue': 'FIN-TEST', 'assignee_id': 'synthetic-assignee'}
        comment = 'Заключение передано.'
        observed = {**identity, 'status': 'closed', 'comments_complete': True,
                    'comments': [{'id': 'comment-1', 'text': comment}]}
        self.data['handoff']['closure'] = {'request': {**identity, 'comment': comment}, 'observed': observed}
        self.assertEqual(verify_handoff(self.root, self.data, *evidence)['closure_status'], 'verified')
        for field, value in (('issue', 'FIN-OTHER'), ('assignee_id', 'other'), ('deal_id', 'OTHER-DEAL'),
                             ('status', 'open'), ('comments_complete', False),
                             ('comments', [{'id': 'comment-2', 'text': 'Другой комментарий.'}]),
                             ('comments', [*observed['comments'], {'id': 'comment-2', 'text': comment}])):
            with self.subTest(field=field, value=value):
                self.data['handoff']['closure']['observed'] = {**observed, field: value}
                failed = verify_handoff(self.root, self.data, *evidence)
                self.assertEqual(failed['closure_status'], 'unverified')
                self.assertEqual(failed['handoff_status'], 'verified')

    def test_changed_pdf_is_rejected_even_with_unchanged_approved_conclusion(self):
        receipt, manifest, approved_sha = self.prepare_handoff(complete=True)
        self.assertEqual(verify_handoff(self.root, self.data, receipt, manifest, approved_sha)['package_status'],
                         'ready')
        report = next(row for row in self.data['documents'] if row['kind'] == 'investment_report')['files'][0]
        report_path = self.root / report['path']
        report_path.write_bytes(b'Different PDF bytes')
        report['sha256'] = hashes(report_path)['sha256']
        name = next(name for name, file in receipt['files'].items() if file['kind'] == 'investment_report')
        self.data['remote']['files'][name] = report['sha256']
        result = verify_handoff(self.root, self.data, receipt, manifest, approved_sha)
        self.assertFalse(result['checks']['approved_pdf'])
        self.assertEqual(result['handoff_status'], 'unverified')
        self.data['approval']['pdf_sha256'] = report['sha256']
        self.assertFalse(verify_handoff(self.root, self.data, receipt, manifest, approved_sha)['checks']['approved_pdf'])

    def test_handoff_accepts_prior_approval_of_pdf_with_its_version(self):
        receipt, manifest, approved_sha = self.prepare_handoff()
        report = next(row for row in self.data['documents'] if row['kind'] == 'investment_report')['files'][0]
        self.data['approval'].pop('pdf_sha256')
        self.data['approval'].update(path=report['path'], sha256=approved_sha)
        report['conclusion_sha256'] = approved_sha
        self.assertEqual(verify_handoff(self.root, self.data, receipt, manifest, approved_sha)['handoff_status'],
                         'verified')
        self.data['approval']['version'] = 'v2'
        self.assertFalse(verify_handoff(self.root, self.data, receipt, manifest, approved_sha)['checks']['approved_pdf'])

    def test_handoff_rejects_mismatched_copies_and_duplicate_files(self):
        receipt, manifest, approved_sha = self.prepare_handoff()
        finance = self.data['handoff']['finance']
        finance['files'][finance['name']] = '0' * 64
        self.assertFalse(verify_handoff(self.root, self.data, receipt, manifest, approved_sha)['checks']['finance_copy'])
        finance['files'][finance['name']] = approved_sha
        finance['files']['Дублирующий отчёт.pdf'] = approved_sha
        self.assertFalse(verify_handoff(self.root, self.data, receipt, manifest, approved_sha)['checks']['finance_copy'])
        del finance['files']['Дублирующий отчёт.pdf']
        self.data['remote']['files']['Дублирующий отчёт.pdf'] = approved_sha
        check = verify_handoff(self.root, self.data, receipt, manifest, approved_sha)
        self.assertFalse(check['checks']['dataroom_files'])
        del self.data['remote']['files']['Дублирующий отчёт.pdf']
        ipr = next(row for row in self.data['documents'] if row['kind'] == 'ipr')
        ipr['files'].append(dict(ipr['files'][0]))
        self.assertFalse(verify_handoff(self.root, self.data, receipt, manifest, approved_sha)['checks']['unique_files'])

    def test_handoff_warns_on_shared_photo_for_two_collateral_objects(self):
        other = '12:34:5678:91'
        self.add_collateral_extract()
        self.data['applicability']['extract'].append(other)
        self.document('extract', 'extract-other.pdf', other)
        self.data['applicability']['photo'].append('Второй объект')
        photo = self.document('photo', 'collateral-other.jpg', 'Второй объект', cadastral_number=other)
        (self.root / photo['path']).write_bytes((self.root / 'collateral.jpg').read_bytes())
        photo['sha256'] = hashes(self.root / photo['path'])['sha256']
        evidence = self.prepare_handoff()
        self.assertTrue(self.run_sync()['ready'])
        result = verify_handoff(self.root, self.data, *evidence)
        self.assertEqual(result['package_status'], 'incomplete')
        self.assertEqual(result['handoff_status'], 'verified')
        self.assertEqual(result['duplicate_files'], [])
        self.assertCountEqual(result['warnings'][0]['files'], [
            'Фото залога - 12-34-5678-90.jpg', 'Фото залога - Второй объект.jpg',
        ])

    def test_handoff_rejects_two_identical_photos_of_the_same_object(self):
        self.add_collateral_extract()
        self.data['applicability']['photo'].append('Тот же объект')
        photo = self.document('photo', 'collateral-duplicate.jpg', 'Тот же объект', cadastral_number=CADASTRE)
        (self.root / photo['path']).write_bytes((self.root / 'collateral.jpg').read_bytes())
        photo['sha256'] = hashes(self.root / photo['path'])['sha256']
        evidence = self.prepare_handoff()
        result = verify_handoff(self.root, self.data, *evidence)
        self.assertTrue(result['checks']['dataroom_files'])
        self.assertFalse(result['checks']['unique_files'])
        self.assertEqual(result['handoff_status'], 'unverified')
        self.assertEqual(result['warnings'], [])
        self.assertEqual(len(result['duplicate_files']), 2)

    def test_handoff_rejects_duplicate_pdf_even_in_two_different_document_positions(self):
        self.add_collateral_extract()
        self.data['applicability']['pledge'] = ['Объект']
        pledge = self.document('pledge', 'pledge.pdf', 'Объект')
        (self.root / pledge['path']).write_bytes((self.root / 'extract.pdf').read_bytes())
        pledge['sha256'] = hashes(self.root / pledge['path'])['sha256']
        evidence = self.prepare_handoff()
        result = verify_handoff(self.root, self.data, *evidence)
        self.assertTrue(result['checks']['dataroom_files'])
        self.assertFalse(result['checks']['unique_files'])
        self.assertEqual(result['handoff_status'], 'unverified')
        self.assertEqual(result['warnings'], [])
        self.assertCountEqual(result['duplicate_files'], [
            'Договор залога - Объект.pdf', 'Выписка ЕГРН - 12-34-5678-90.pdf',
        ])

    def test_handoff_checks_exact_manifest_and_inventory(self):
        receipt, manifest, approved_sha = self.prepare_handoff()
        tampered = manifest + b'\n'
        self.data['remote']['files'][MANIFEST] = hashlib.sha256(tampered).hexdigest()
        check = verify_handoff(self.root, self.data, receipt, tampered, approved_sha)
        self.assertFalse(check['checks']['manifest'])
        self.assertFalse(verify_handoff(self.root, self.data, receipt, manifest, approved_sha)['checks']['manifest'])
        self.data['remote']['files'][MANIFEST] = hashlib.sha256(manifest).hexdigest()
        check = verify_handoff(self.root, self.data, {**receipt, 'files': {}}, manifest, approved_sha)
        self.assertFalse(check['checks']['receipt'])
        ipr_name = next(name for name, entry in receipt['files'].items() if entry['kind'] == 'ipr')
        self.data['remote']['files'][ipr_name] = '0' * 64
        self.assertFalse(verify_handoff(self.root, self.data, receipt, manifest, approved_sha)['checks']['dataroom_files'])

    def test_source_verify_cli_validates_record_and_rejects_duplicate_json_keys(self):
        receipt, manifest, approved_sha = self.prepare_handoff()
        input_path = self.root / 'verify.json'
        receipt_path = self.root / 'receipt.json'
        manifest_path = self.root / MANIFEST
        input_path.write_text(json.dumps(self.data), encoding='utf-8')
        receipt_path.write_text(json.dumps(receipt), encoding='utf-8')
        manifest_path.write_bytes(manifest)
        argv = ['bash', str(REPO / 'scripts' / 'borrower-scoring'), 'dataroom-verify',
                '--deal-work-dir', str(self.root), '--input', str(input_path), '--receipt', str(receipt_path),
                '--manifest', str(manifest_path), '--approved-pdf-sha256', approved_sha]
        accepted = subprocess.run(argv, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(accepted.stdout)['handoff_status'], 'verified')
        input_path.write_text('{"deal_id": "OTHER", ' + json.dumps(self.data)[1:], encoding='utf-8')
        rejected = subprocess.run(argv, capture_output=True, text=True)
        self.assertEqual(rejected.returncode, 2)
        self.assertIn('Повторяется ключ', rejected.stderr)

    def test_installed_cli_renders_manifest_for_incomplete_deal(self):
        input_path = self.root / 'input.json'
        manifest_path = self.root / MANIFEST
        input_path.write_text(json.dumps(self.data))
        script = REPO / 'skills' / 'borrower-scoring' / 'scripts' / 'borrower-scoring'
        result = subprocess.run(['bash', str(script), 'dataroom', '--deal-work-dir', str(self.root),
                                 '--input', str(input_path), '--manifest', str(manifest_path)],
                                capture_output=True, text=True, check=True)
        self.assertFalse(json.loads(result.stdout)['ready'])
        self.assertIn('Недостаёт', manifest_path.read_text())
        self.assertNotIn(MANIFEST, [file['name'] for file in json.loads(result.stdout)['loadable']])


if __name__ == '__main__':
    unittest.main()
