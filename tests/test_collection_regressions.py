import base64
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from borrower_scoring import sources
from borrower_scoring.workflow import Workflow, WorkflowError
from borrower_scoring.workbook import read_manual_updates

NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'

def edit_cells(path, edits):
    with ZipFile(path) as archive:
        parts = {name:archive.read(name) for name in archive.namelist()}
    sheet = ET.fromstring(parts['xl/worksheets/sheet1.xml'])
    for address, value in edits.items():
        cell = sheet.find(f'.//{NS}c[@r="{address}"]')
        for child in list(cell):
            cell.remove(child)
        cell.set('t','inlineStr')
        ET.SubElement(ET.SubElement(cell,NS+'is'),NS+'t').text=value
    parts['xl/worksheets/sheet1.xml'] = ET.tostring(sheet)
    with ZipFile(path,'w',ZIP_DEFLATED) as archive:
        for name,content in parts.items():
            archive.writestr(name,content)

def participant(id='company'):
    return {'id':id,'kind':'legal','name':'Искусственный пример '+id,'inn':'0000000000','roles':['заёмщик']}

def plan(project):
    return {'schema_version':1,'output_format':'xlsx','deal_id':'regression','project_dir':str(project),
            'participants':[participant()],'limits':{'timeout_seconds':1,'max_pages':2},'template':None}

def complete_result(evidence_dir, summary='Руководитель Иванов'):
    evidence_dir.mkdir(parents=True,exist_ok=True)
    file=evidence_dir/'source.txt'
    file.write_text(summary)
    return {'status':'ok','summary':summary,'identity':'confirmed',
            'observed_at':'2026-11-03T10:00:00+03:00',
            'coverage':{'complete':True,'query':{'inn':'0000000000'},'scope':{'source':'test'},'pages':1},
            'records':[{'director':summary}],
            'evidence':[{'path':str(file),'sha256':sha256(file.read_bytes()).hexdigest(),'url':'https://example.test/'}],
            'issues':[],'proposals':[]}

class CollectionRegressions(unittest.TestCase):
    def test_handoffs_need_refresh_but_transport_errors_can_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            calls = []
            handoffs = {1: 'blocked', 2: 'manual_required', 3: 'unimplemented', 4: 'error'}
            def collect(person, check, *, evidence_dir, config):
                calls.append(check['step'])
                value = complete_result(evidence_dir)
                if check['step'] in handoffs:
                    value.update(status=handoffs[check['step']], reason_code='manual_or_transport')
                    value['coverage']['complete'] = False
                return value
            wf = Workflow(project/'run', collector=collect)
            wf.confirm(wf.create_plan(plan(project))['plan_hash'])
            wf.run()
            wf.run()
            wf.resume()
            self.assertEqual([calls.count(step) for step in range(1, 6)], [1, 1, 1, 3, 1])
            refreshed = wf.refresh(['company:1', 'company:2', 'company:3'])
            self.assertEqual([calls.count(step) for step in range(1, 6)], [2, 2, 2, 3, 1])
            self.assertEqual(len(refreshed['tasks']['company:2']['history']), 1)

    def test_resume_preserves_captcha_handoff_without_new_automatic_attempt(self):
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder)
            calls=[]
            def collect(person,check,*,evidence_dir,config):
                calls.append(check['step'])
                value=complete_result(evidence_dir)
                if check['step']==1:
                    value.update(status='blocked',reason_code='CAPTCHA',summary='Нужна ручная проверка')
                    value['coverage']['complete']=False
                return value
            wf=Workflow(project/'run',collector=collect)
            wf.confirm(wf.create_plan(plan(project))['plan_hash'])
            first=wf.run()
            self.assertEqual(first['tasks']['company:1']['status'],'blocked')
            second=wf.resume()
            self.assertEqual(calls.count(1),1,'Шаг передан человеку, новый запрос требует явного refresh')
            self.assertEqual(second['tasks']['company:1']['result'],first['tasks']['company:1']['result'])

    def test_new_partial_source_facts_do_not_silently_override_manual_conflict(self):
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder)
            mode={'partial':False}
            def collect(person,check,*,evidence_dir,config):
                value=complete_result(evidence_dir,'Руководитель Петров' if mode['partial'] else 'Руководитель Иванов')
                if mode['partial']:
                    value.update(status='partial',reason_code='POWERS_DOCUMENTS_REQUIRED')
                    value['coverage']['complete']=False
                return value
            wf=Workflow(project/'run',collector=collect)
            wf.confirm(wf.create_plan(plan(project))['plan_hash'])
            state=wf.run()
            (project/'manual.txt').write_text('Искусственный пример, руководитель Иванов')
            edit_cells(Path(state['workbook_manifest']['workbook']),{
                'D8':'Результат: Руководитель Иванов\nДата поиска: 2026-11-03\nЗапрос: ИНН 0000000000\nПринадлежность: подтверждена\nФайлы: manual.txt',
                'E8':''})
            self.assertEqual(wf.import_manual()['tasks']['company:2']['status'],'complete')
            mode['partial']=True
            updated=wf.refresh(['company:2'])
            self.assertTrue(updated['tasks']['company:2']['conflicts'],'Новые сведения противоречат сохранённому ручному результату')
            self.assertNotEqual(updated['tasks']['company:2']['status'],'complete')

    def test_retained_source_facts_conflict_with_manual_even_after_transport_error(self):
        for error, expected in [('TIMEOUT', 'error'), ('CAPTCHA', 'blocked')]:
            with self.subTest(error=error), tempfile.TemporaryDirectory() as folder:
                project = Path(folder)
                interrupted = False
                def collect(person, check, *, evidence_dir, config):
                    if not interrupted:
                        return complete_result(evidence_dir)
                    pdf = b'%PDF-1.4\n' + b'x' * 60 + b'\n%%EOF'
                    report = {'pages': [{'url': 'https://egrul.nalog.ru/search-result/[request]',
                        'status': 200, 'data': {'rows': [{'k': 'ul', 'n': 'Искусственный пример',
                        'i': '0000000000', 'g': 'ДИРЕКТОР: Петров', 'cnt': '1', 'tot': '1', 'pg': '1'}]}}],
                        'files': [{'url': 'https://egrul.nalog.ru/vyp-download/[request]',
                                   'base64': base64.b64encode(pdf).decode()}], 'error': {'code': error}}
                    return sources.collect(person, check, evidence_dir=evidence_dir,
                                           config={'transport': lambda request: report})
                wf = Workflow(project/'run', collector=collect)
                wf.confirm(wf.create_plan(plan(project))['plan_hash'])
                state = wf.run()
                (project/'manual.txt').write_text('Руководитель Иванов')
                edit_cells(Path(state['workbook_manifest']['workbook']), {
                    'D8': 'Результат: Руководитель Иванов\nДата поиска: 2026-11-03\nЗапрос: ИНН 0000000000\nПринадлежность: подтверждена\nФайлы: manual.txt', 'E8': ''})
                self.assertEqual(wf.import_manual()['tasks']['company:2']['status'], 'complete')
                interrupted = True
                task = wf.refresh(['company:2'])['tasks']['company:2']
                self.assertEqual(task['result']['status'], expected)
                self.assertEqual(task['result']['identity'], 'confirmed')
                self.assertTrue(task['result']['records'])
                self.assertTrue(task['conflicts'], 'Полученные факты не должны исчезать за статусом ошибки')
                self.assertEqual(task['status'], 'blocked')

    def test_open_excel_question_blocks_attestation_until_explained_outcome(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            wf = Workflow(project/'run', collector=lambda person, check, *, evidence_dir, config: complete_result(evidence_dir))
            wf.confirm(wf.create_plan(plan(project))['plan_hash'])
            state = wf.run()
            book = Path(state['workbook_manifest']['workbook'])
            (project/'manual.txt').write_text('Подтверждение руководителя')
            edit_cells(book, {'D8': 'Результат: Руководитель Иванов\nДата поиска: 2026-11-03\nЗапрос: ИНН 0000000000\nПринадлежность: подтверждена\nФайлы: manual.txt',
                              'E8': 'Не разрешено противоречие в документах'})
            self.assertEqual(wf.import_manual()['tasks']['company:2']['status'], 'blocked')
            with self.assertRaises(WorkflowError):
                wf.attest('Сотрудник', 'Проверены материалы')
            edit_cells(book, {'E8': ''})
            erased = wf.import_manual()['tasks']['company:2']
            self.assertEqual(erased['status'], 'blocked', 'Удаление E не разрешает ранее открытый вопрос')
            self.assertEqual(erased['manual']['question'], 'Не разрешено противоречие в документах')
            with self.assertRaises(WorkflowError):
                wf.attest('Сотрудник', 'Проверены материалы')
            for unresolved in ['выполнено', 'Итог:', 'Итог: выполнено']:
                edit_cells(book, {'E8': unresolved})
                self.assertEqual(wf.import_manual()['tasks']['company:2']['status'], 'blocked')
            outcome = 'Вопрос: руководитель различается\nОтвет: получен новый приказ\nИтог: приказ от 03.11.2026 подтверждает полномочия Иванова'
            edit_cells(book, {'E8': outcome})
            parsed = read_manual_updates(book, state['workbook_manifest'])[0]
            self.assertEqual(parsed['question_status'], 'resolved')
            self.assertEqual(parsed['question_resolution'], 'приказ от 03.11.2026 подтверждает полномочия Иванова')
            closed = wf.import_manual()
            self.assertEqual(closed['tasks']['company:2']['status'], 'complete')
            self.assertEqual(closed['tasks']['company:2']['manual']['question'], outcome)
            self.assertTrue(wf.attest('Сотрудник', 'Проверены материалы')['ready'])
            exported = wf.export()
            self.assertEqual(exported['workbook_manifest']['baseline']['company:2']['question'], outcome)
            self.assertTrue(wf.import_manual()['ready'])

    def test_manual_outcome_can_replace_generated_remainder_without_reopening(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            def collect(person, check, *, evidence_dir, config):
                result = complete_result(evidence_dir)
                if check['step'] == 1:
                    result.update(status='blocked', issues=['Выполните поиск вручную'])
                    result['coverage']['complete'] = False
                return result
            wf = Workflow(project/'run', collector=collect)
            wf.confirm(wf.create_plan(plan(project))['plan_hash'])
            state = wf.run()
            (project/'manual.txt').write_text('Поиск выполнен, подтверждение')
            outcome = 'Итог: ручной поиск по ИНН выполнен, подтверждение приложено'
            edit_cells(Path(state['workbook_manifest']['workbook']), {
                'D7': 'Результат: Руководитель Иванов\nДата поиска: 2026-11-03\nЗапрос: ИНН 0000000000\nПринадлежность: подтверждена\nФайлы: manual.txt', 'E7': outcome})
            self.assertEqual(wf.import_manual()['tasks']['company:1']['status'], 'complete')
            exported = wf.export()
            self.assertEqual(exported['workbook_manifest']['baseline']['company:1']['question'], outcome)
            self.assertEqual(wf.import_manual()['tasks']['company:1']['status'], 'complete')

    def test_resolved_source_result_is_primary_and_rejected_manual_is_history(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            wf = Workflow(project/'run', collector=lambda person, check, *, evidence_dir, config: complete_result(evidence_dir))
            wf.confirm(wf.create_plan(plan(project))['plan_hash'])
            state = wf.run()
            (project/'manual.txt').write_text('Старая версия документа')
            edit_cells(Path(state['workbook_manifest']['workbook']), {
                'D8': 'Результат: Руководитель Петров\nДата поиска: 2026-11-01\nЗапрос: старый документ\nПринадлежность: подтверждена\nФайлы: manual.txt', 'E8': ''})
            self.assertTrue(wf.import_manual()['tasks']['company:2']['conflicts'])
            resolved = wf.resolve('company:2', 'Новая выписка подтверждает Иванова; старый приказ утратил силу', 'result')
            cells = resolved['workbook_manifest']['baseline']['company:2']
            self.assertTrue(cells['result'].startswith('Результат: Руководитель Иванов\n'))
            self.assertIn('Итог разрешения: Новая выписка подтверждает Иванова', cells['result'])
            self.assertIn('История:', cells['result'])
            self.assertLess(cells['result'].index('История:'), cells['result'].index('Руководитель Петров'))
            self.assertEqual(cells['question'], '')
            self.assertEqual(wf.import_manual()['tasks']['company:2']['status'], 'complete')
            # Editing E must parse the accepted block, not the rejected historical metadata.
            edit_cells(Path(resolved['workbook_manifest']['workbook']), {'E8': 'Нужно уточнить дату приказа'})
            changed = wf.import_manual()['tasks']['company:2']
            self.assertEqual(changed['manual']['summary'], 'Руководитель Иванов')
            self.assertEqual(changed['manual']['query'], {'text': 'ИНН: 0000000000'})
            self.assertEqual(changed['status'], 'blocked')

    def test_source_url_credentials_do_not_survive_saved_workflow(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            raw_url = 'https://user:PRIVATE_PASSWORD@example.test/?q=test&token=PRIVATE_TOKEN&page=3'
            def collect(person, check, *, evidence_dir, config):
                if check['key'] != 'website':
                    return complete_result(evidence_dir)
                report = {'pages': [{'url': raw_url, 'status': 200, 'data': {
                    'text': 'Сведения ' + raw_url, 'links': [{'url': raw_url}]}}]}
                return sources.collect(person, check, evidence_dir=evidence_dir,
                                       config={'transport': lambda request: report})
            wf = Workflow(project/'run', collector=collect)
            draft = plan(project)
            draft['participants'][0]['urls'] = ['https://example.test/']
            wf.confirm(wf.create_plan(draft)['plan_hash'])
            wf.run()
            saved = Workflow(project/'run').status()['tasks']['company:9']['result']
            self.assertEqual(saved['status'], 'partial')
            self.assertEqual(saved['records'][0]['links'][0]['url'], 'https://example.test/?q=test&page=3')
            self.assertNotIn('PRIVATE_', str(saved))

    def test_plan_rejects_url_credentials_before_persisting_without_echoing_secrets(self):
        urls = ['https://user:PRIVATE_PASSWORD@example.test/public',
                'https://example.test/?token=PRIVATE_TOKEN&region=77',
                'https://example.test/#session=PRIVATE_SESSION',
                'https://example.test/app;JSESSIONID=PRIVATE_SESSION?region=77',
                'https://example.test/app%3B%73ession%3DPRIVATE_SESSION?region=77',
                'https://example.test/?next=https%3A%2F%2Fexample.test%2F%3Ftoken%3DPRIVATE_TOKEN']
        for field in ['urls', 'courts', 'source_refs']:
            for url in urls:
                with self.subTest(field=field, url=url), tempfile.TemporaryDirectory() as folder:
                    project = Path(folder)
                    draft = plan(project)
                    draft['participants'][0][field] = [url]
                    wf = Workflow(project/'run')
                    with self.assertRaises(WorkflowError) as raised:
                        wf.create_plan(draft)
                    self.assertNotIn('PRIVATE_', str(raised.exception))
                    self.assertIn('публичный URL', str(raised.exception))
                    self.assertFalse((project/'run'/'state.json').exists())
                    self.assertFalse((project/'run'/'report.json').exists())
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            draft = plan(project)
            safe = 'https://example.test/app;language=ru?region=77&q=Иванов'
            draft['participants'][0].update(urls=[safe], courts=[safe], source_refs=['local-document.pdf', safe])
            wf = Workflow(project/'run')
            stored = wf.create_plan(draft)
            self.assertEqual(stored['plan']['participants'][0]['urls'], [safe])
            self.assertTrue(wf.confirm(stored['plan_hash'])['plan']['confirmed'])

    def test_retained_disqualification_survives_schema_change_and_conflicts_with_manual(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            interrupted = False
            def collect(person, check, *, evidence_dir, config):
                if not interrupted:
                    return complete_result(evidence_dir, 'Дисквалификации нет')
                pages = [{'url': 'https://service.nalog.ru/disqualified-proc.json', 'status': 200,
                    'data': {'page': 1, 'pageCount': 2, 'pageSize': 1, 'rowCount': 2,
                    'data': [{'НомЗап': '1', 'ФИО': person['name'], 'ДатаРожд': '01.01.1980'}]}},
                    {'url': 'https://service.nalog.ru/disqualified-proc.json', 'status': 200, 'data': {'changed': []}}]
                return sources.collect(person, check, evidence_dir=evidence_dir,
                                       config={'transport': lambda request: {'pages': pages}})
            draft = plan(project)
            draft['participants'] = [{'id': 'person', 'kind': 'person', 'name': 'Тестов Тест Тестович',
                                      'birth_date': '1980-01-01', 'roles': ['поручитель']}]
            wf = Workflow(project/'run', collector=collect)
            wf.confirm(wf.create_plan(draft)['plan_hash'])
            state = wf.run()
            (project/'manual.txt').write_text('Ранее полученное подтверждение')
            edit_cells(Path(state['workbook_manifest']['workbook']), {
                'D11': 'Результат: Дисквалификации нет\nДата поиска: 2026-11-03\nЗапрос: ФИО и дата рождения\nПринадлежность: подтверждена\nФайлы: manual.txt', 'E11': ''})
            self.assertEqual(wf.import_manual()['tasks']['person:5']['status'], 'complete')
            interrupted = True
            task = wf.refresh(['person:5'])['tasks']['person:5']
            self.assertEqual(task['result']['records'][0]['record_id'], '1')
            self.assertEqual(task['result']['identity'], 'confirmed')
            self.assertTrue(task['conflicts'])
            self.assertEqual(task['status'], 'blocked')
            self.assertEqual(len(task['result']['evidence']), 2)

    def test_plan_extension_keeps_results_for_unchanged_participant(self):
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder)
            wf=Workflow(project/'run',collector=lambda person,check,*,evidence_dir,config:complete_result(evidence_dir))
            original=plan(project)
            wf.confirm(wf.create_plan(original)['plan_hash'])
            first=wf.run()
            extended=deepcopy(original)
            new_person=participant('new-company')
            new_person['inn']='0000000001'
            extended['participants'].append(new_person)
            draft=wf.create_plan(extended)
            self.assertFalse(draft['plan']['confirmed'])
            self.assertEqual(draft['tasks']['company:2']['result'],first['tasks']['company:2']['result'])
            self.assertIsNone(draft['tasks']['new-company:2']['result'])

    def test_plan_extension_accepts_old_excel_and_keeps_versions_and_attestation_history(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            calls = []
            def collect(person, check, *, evidence_dir, config):
                calls.append(person['id'])
                return complete_result(evidence_dir)
            wf = Workflow(project/'run', collector=collect)
            original = plan(project)
            wf.confirm(wf.create_plan(original)['plan_hash'])
            first = wf.run()
            wf.attest('Сотрудник', 'Проверены файлы и охват')
            book = Path(first['workbook_manifest']['workbook'])
            (project/'manual.txt').write_text('Искусственный пример, руководитель Иванов')
            edit_cells(book, {'D8': 'Результат: Руководитель Иванов\nДата поиска: 2026-11-03\nЗапрос: ИНН 0000000000\nПринадлежность: подтверждена\nФайлы: manual.txt', 'E8': ''})
            old_book = book.read_bytes()
            extended = deepcopy(original)
            new_person = participant('new-company')
            new_person['inn'] = '0000000001'
            extended['participants'].append(new_person)
            draft = wf.create_plan(extended)
            self.assertEqual(draft['tasks']['company:2']['manual']['summary'], 'Руководитель Иванов')
            self.assertEqual(draft['tasks']['company:2']['status'], 'complete')
            self.assertIsNone(draft['attestation'])
            self.assertEqual(len(draft['attestation_history']), 1)
            self.assertFalse(draft['plan']['confirmed'])
            self.assertEqual(book.read_bytes(), old_book)
            self.assertIn(first['workbook_manifest'], draft['workbook_history'])
            archived = list((project/'run'/'history').glob('*.json'))
            self.assertEqual(len(archived), 1)
            self.assertIn('Руководитель Иванов', archived[0].read_text())
            calls.clear()
            wf.confirm(draft['plan_hash'])
            resumed = wf.resume()
            self.assertEqual(set(calls), {'new-company'})
            self.assertEqual(resumed['tasks']['company:2']['manual'], draft['tasks']['company:2']['manual'])

    def test_changed_participant_scope_requires_new_checks_without_losing_old_version(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            wf = Workflow(project/'run', collector=lambda person, check, *, evidence_dir, config: complete_result(evidence_dir))
            original = plan(project)
            wf.confirm(wf.create_plan(original)['plan_hash'])
            first = wf.run()
            changed = deepcopy(original)
            changed['participants'][0]['regions'] = ['Москва']
            draft = wf.create_plan(changed)
            self.assertIsNone(draft['tasks']['company:2']['result'])
            self.assertFalse(draft['plan']['confirmed'])
            self.assertTrue(Path(first['tasks']['company:2']['result']['evidence'][0]['path']).is_file())
            self.assertEqual(len(list((project/'run'/'history').glob('*.json'))), 1)

    def test_same_identified_person_cannot_be_planned_twice_under_different_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder)
            duplicate_plan=plan(project)
            duplicate_plan['participants'].append(participant('duplicate'))
            with self.assertRaises(ValueError):
                Workflow(project/'run').create_plan(duplicate_plan)

    def test_person_and_ip_share_identity_but_names_alone_allow_distinct_people(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            duplicate_plan = plan(project)
            duplicate_plan['participants'] = [
                {'id': 'human', 'kind': 'person', 'name': 'Иван Иванов', 'inn': '000000000000', 'roles': ['руководитель']},
                {'id': 'entrepreneur', 'kind': 'ip', 'name': 'Иван Иванов', 'inn': '000000000000', 'roles': ['поручитель']}]
            with self.assertRaises(ValueError):
                Workflow(project/'run').create_plan(duplicate_plan)
            for person in duplicate_plan['participants']:
                person.pop('inn')
            state = Workflow(project/'run').create_plan(duplicate_plan)
            self.assertEqual(len(state['plan']['participants']), 2)

    def test_private_run_data_is_rejected_inside_a_git_checkout(self):
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder)
            (project/'.git').mkdir()
            with self.assertRaises(ValueError):
                Workflow(project/'run').create_plan(plan(project))
            self.assertFalse((project/'run').exists())

    def test_private_run_data_is_rejected_inside_a_git_worktree(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project/'.git').write_text('gitdir: /elsewhere/worktrees/example\n')
            with self.assertRaises(ValueError):
                Workflow(project/'nested'/'run').create_plan(plan(project))
            self.assertFalse((project/'nested').exists())

if __name__=='__main__':
    unittest.main()
