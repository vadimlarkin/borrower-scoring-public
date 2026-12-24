"""Workbook round-trips use synthetic participants and a real temporary ZIP."""
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from borrower_scoring.catalog import checks_for
from borrower_scoring.workbook import export_workbook, read_manual_updates

NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


def state_for(*participants):
    return {'plan': {'participants': list(participants)}, 'tasks': {
        p['id'] + ':' + str(c['step']): dict(c, status='pending', result=None,
                                              manual=None, conflicts=[])
        for p in participants for c in checks_for(p)}}


def person(id='p1', kind='person', name='Тестовый Участник'):
    return {'id': id, 'kind': kind, 'name': name, 'inn': '000000000001'}


def edit(path, edits, part='xl/worksheets/sheet1.xml'):
    with ZipFile(path) as archive:
        parts = {n: archive.read(n) for n in archive.namelist()}
    root = ET.fromstring(parts[part])
    for ref, value in edits.items():
        cell = root.find(f'.//{NS}c[@r="{ref}"]')
        if cell is None:
            row_number = ''.join(c for c in ref if c.isdigit())
            row = root.find(f'.//{NS}row[@r="{row_number}"]')
            cell = ET.SubElement(row, NS + 'c', {'r': ref})
        for child in list(cell):
            cell.remove(child)
        cell.set('t', 'inlineStr')
        ET.SubElement(ET.SubElement(cell, NS + 'is'), NS + 't').text = value
    parts[part] = ET.tostring(root, encoding='utf-8', xml_declaration=True)
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)


class WorkbookTests(unittest.TestCase):
    def test_manual_result_roundtrip_is_bound_to_stable_person_id(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'result.xlsx'
            manifest = export_workbook(None, path, state_for(person()))
            self.assertEqual(read_manual_updates(path, manifest), [])
            edit(path, {'D7': 'Результат: Документы сверены\nДата поиска: 2026-11-03\nЗапрос: ИНН 000000000001\nПринадлежность: подтверждена\nФайлы: identity.pdf; other.png',
                        'E7': 'Уточнить подпись'})
            updates = read_manual_updates(path, manifest)
            self.assertEqual(len(updates), 1)
            self.assertEqual(updates[0], {
                'task_id': 'p1:1', 'summary': 'Документы сверены',
                'question': 'Уточнить подпись', 'question_status': 'open', 'question_resolution': '',
                'observed_at': '2026-11-03',
                'query': {'text': 'ИНН 000000000001'}, 'identity': 'confirmed',
                'evidence_paths': ['identity.pdf', 'other.png'], 'issues': []})

    def test_template_source_is_preserved_and_sample_content_is_purged(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'template.xlsx'
            template_state = state_for(person('old-l', 'legal', 'Юрлицо'),
                                       person('old-p', 'person', 'Физлицо и ИП'))
            export_workbook(None, source, template_state)
            edit(source, {'B2': 'FOREIGN_NAME', 'C3': 'FOREIGN_INN',
                          'C2': 'FOREIGN_EXTRA', 'D2': 'FOREIGN_HEADER',
                          'B4': 'FOREIGN_DATE', 'B5': 'CONDITIONAL_SAMPLE',
                          'C7': 'Специальная подпись маршрута',
                          'D7': 'FOREIGN_RESULT', 'E7': 'FOREIGN_QUESTION'})
            before = source.read_bytes()
            target = Path(folder) / 'participants.xlsx'
            new = state_for(person('new-l', 'legal', 'Новая Компания'),
                            person('new-p', 'person', 'Новый Человек'),
                            person('new-ip', 'ip', 'Новый Предприниматель'))
            manifest = export_workbook(source, target, new)
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(read_manual_updates(target, manifest), [])
            self.assertEqual(len(manifest['sheets']), 3)
            self.assertEqual(manifest['sheets'][0]['immutable_cells']['C7'],
                             'Специальная подпись маршрута')
            with ZipFile(target) as archive:
                content = b''.join(archive.read(n) for n in archive.namelist())
            self.assertNotIn(b'FOREIGN_', content)
            self.assertNotIn(b'CONDITIONAL_SAMPLE', content)

    def test_header_route_row_and_sheet_substitution_are_rejected(self):
        for edits in ({'B2': 'Другое лицо'}, {'C3': '123'}, {'B4': 'ИП: да'},
                      {'B7': '2'}, {'C7': 'Другой маршрут'}, {'B21': '15'}):
            with self.subTest(edits=edits), tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / 'result.xlsx'
                manifest = export_workbook(None, target, state_for(person()))
                if 'B21' in edits:
                    # Insert an unexpected row through an independent ZIP editor.
                    with ZipFile(target) as archive:
                        parts = {n: archive.read(n) for n in archive.namelist()}
                    root = ET.fromstring(parts['xl/worksheets/sheet1.xml'])
                    row = ET.SubElement(root.find(NS + 'sheetData'), NS + 'row', {'r': '21'})
                    cell = ET.SubElement(row, NS + 'c', {'r': 'B21', 't': 'inlineStr'})
                    ET.SubElement(ET.SubElement(cell, NS + 'is'), NS + 't').text = '15'
                    parts['xl/worksheets/sheet1.xml'] = ET.tostring(root)
                    with ZipFile(target, 'w') as archive:
                        for name, data in parts.items():
                            archive.writestr(name, data)
                else:
                    edit(target, edits)
                with self.assertRaises(ValueError):
                    read_manual_updates(target, manifest)

    def test_duplicate_unsafe_names_keep_identity_and_ip_route(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'result.xlsx'
            manifest = export_workbook(None, target, state_for(
                person('one', 'person', "'A/B:*?[x]" * 7),
                person('two', 'ip', "'a/b:*?[x]" * 7)))
            names = [s['sheet'] for s in manifest['sheets']]
            self.assertEqual(len(set(name.casefold() for name in names)), 2)
            self.assertTrue(all(len(name) <= 31 and not any(c in name for c in '/:*?[]') for name in names))
            self.assertIn('Статус ИП: нет', manifest['sheets'][0]['immutable_cells']['B4'])
            self.assertIn('Статус ИП: да', manifest['sheets'][1]['immutable_cells']['B4'])
            edit(target, {'D10': 'Выполнено'}, 'xl/worksheets/sheet2.xml')
            updates = read_manual_updates(target, manifest)
            self.assertEqual(updates[0]['task_id'], 'two:4')
            self.assertEqual(updates[0]['identity'], 'unknown')
            self.assertEqual(updates[0]['evidence_paths'], [])
            self.assertTrue(updates[0]['issues'])

    def test_partial_search_and_conflicting_manual_findings_remain_visible(self):
        with tempfile.TemporaryDirectory() as folder:
            state = state_for(person())
            state['tasks']['p1:8'].update(status='blocked', result={
                'status': 'partial', 'summary': 'Совпадений не найдено на странице 1',
                'identity': 'unknown', 'observed_at': '2026-11-03T10:00:00+03:00',
                'document_date': '2026-11-02', 'coverage': {'complete': False,
                    'query': {'inn': '000000000001'}, 'pages': 1, 'scope': {'regions': ['Тестовый']}},
                'evidence': [{'path': '/synthetic/page.html', 'url': 'https://example.test/', 'sha256': 'abc'}],
                'issues': ['Страница 2 недоступна']},
                manual={'summary': 'Найдена запись', 'observed_at': '2026-11-01',
                        'identity': 'confirmed', 'query': {'inn': '000000000001'},
                        'evidence_paths': ['manual.pdf'], 'question': 'Какова стадия?'},
                conflicts=['Ответы различаются'])
            manifest = export_workbook(None, Path(folder) / 'report.xlsx', state)
            result = manifest['baseline']['p1:8']['result']
            question = manifest['baseline']['p1:8']['question']
            for expected in ('Найдена запись', 'частичный результат', '2026-11-01', '2026-11-03',
                             '2026-11-02', '/synthetic/page.html', 'manual.pdf'):
                self.assertIn(expected, result)
            for unwanted in ('partial', 'blocked', '{"', 'abc'):
                self.assertNotIn(unwanted, result + question)
            for expected in ('не завершена', 'Страница 2', 'Конфликт', 'Ручной остаток'):
                self.assertIn(expected, question)

    def test_existing_workbook_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'result.xlsx'
            target.write_bytes(b'existing')
            with self.assertRaises(FileExistsError):
                export_workbook(None, target, state_for(person()))
            self.assertEqual(target.read_bytes(), b'existing')

    def test_route_links_and_format_survive_without_stale_display_or_shared_strings(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'template.xlsx'
            export_workbook(None, source, state_for(person('old', 'legal', 'Юрлицо')))
            with ZipFile(source) as archive:
                parts = {n: archive.read(n) for n in archive.namelist()}
            root = ET.fromstring(parts['xl/worksheets/sheet1.xml'])
            root.find('.//' + NS + 'hyperlink').set('display', 'FOREIGN_DISPLAY')
            root.find('.//' + NS + 'c[@r="C7"]').set('s', '1')
            row = root.find('.//' + NS + 'row[@r="7"]')
            row.set('ht', '80')
            row.set('customHeight', '1')
            parts['xl/worksheets/sheet1.xml'] = ET.tostring(root)
            parts['xl/sharedStrings.xml'] = ('<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                                           '<si><t>UNUSED_FOREIGN_PERSON</t></si></sst>').encode()
            with ZipFile(source, 'w') as archive:
                for name, data in parts.items():
                    archive.writestr(name, data)
            target = Path(folder) / 'result.xlsx'
            manifest = export_workbook(source, target, state_for(person('new', 'legal')))
            self.assertEqual(read_manual_updates(target, manifest), [])
            with ZipFile(target) as archive:
                content = archive.read('xl/worksheets/sheet1.xml')
                root = ET.fromstring(content)
                self.assertNotIn(b'FOREIGN_DISPLAY', content)
                self.assertNotIn('xl/sharedStrings.xml', archive.namelist())
                self.assertEqual(float(root.find('.//' + NS + 'row[@r="7"]').get('ht')), 80)
                styles = ET.fromstring(archive.read('xl/styles.xml'))
                cell_style = styles.find(NS + 'cellXfs')[int(root.find('.//' + NS + 'c[@r="C7"]').get('s'))]
                self.assertEqual(cell_style.get('fontId'), '0')
            self.assertEqual(manifest['sheets'][0]['links']['C7'], 'https://focus.kontur.ru/')

    def test_sheet_rename_and_removed_step_are_rejected(self):
        for mode in ('rename', 'remove-step', 'formula', 'blank-extra-row'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / 'report.xlsx'
                manifest = export_workbook(None, target, state_for(person()))
                with ZipFile(target) as archive:
                    parts = {n: archive.read(n) for n in archive.namelist()}
                part = 'xl/workbook.xml' if mode == 'rename' else 'xl/worksheets/sheet1.xml'
                root = ET.fromstring(parts[part])
                if mode == 'rename':
                    root.find('.//' + NS + 'sheet').set('name', 'Подмена')
                elif mode == 'remove-step':
                    data = root.find(NS + 'sheetData')
                    data.remove(data.find(NS + 'row[@r="7"]'))
                elif mode == 'formula':
                    ET.SubElement(root.find('.//' + NS + 'c[@r="D7"]'), NS + 'f').text = '1+1'
                else:
                    ET.SubElement(root.find(NS + 'sheetData'), NS + 'row', {'r': '99'})
                parts[part] = ET.tostring(root)
                with ZipFile(target, 'w') as archive:
                    for name, data in parts.items():
                        archive.writestr(name, data)
                with self.assertRaises(ValueError):
                    read_manual_updates(target, manifest)

    def test_headers_identifiers_and_multiline_results_are_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'report.xlsx'
            state = state_for(person())
            state['tasks']['p1:1']['manual'] = {
                'summary': '\n'.join(['Проверен отдельный документ'] * 10),
                'observed_at': '2026-11-03', 'query': {'inn': '000000000001'},
                'identity': 'confirmed', 'evidence_paths': ['documents.pdf']}
            manifest = export_workbook(None, target, state)
            self.assertEqual(read_manual_updates(target, manifest), [])
            with ZipFile(target) as archive:
                sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
                formats = ET.fromstring(archive.read('xl/styles.xml')).find(NS + 'cellXfs')
                header = sheet.find('.//' + NS + 'c[@r="B2"]')
                identifier = sheet.find('.//' + NS + 'c[@r="C3"]')
                self.assertEqual(formats[int(header.get('s'))].find(NS + 'alignment').get('wrapText'), '0')
                self.assertEqual(formats[int(identifier.get('s'))].get('numFmtId'), '49')
                self.assertGreater(float(sheet.find('.//' + NS + 'row[@r="7"]').get('ht')), 200)
                self.assertIsNone(sheet.find(NS + 'mergeCells'))


if __name__ == '__main__':
    unittest.main()
