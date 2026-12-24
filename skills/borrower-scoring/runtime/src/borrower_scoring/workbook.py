"""Participant workbook export and manual import, without network or Excel dependencies.

Only the selected simple B:E checklist layout is supported. Template worksheets
supply route labels, links, widths and cell styles. Unrelated package parts
(shared strings, tables, comments and document metadata) are never copied.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from .catalog import checks_for

MAIN = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PACKAGE = 'http://schemas.openxmlformats.org/package/2006/relationships'
CONTENT = 'http://schemas.openxmlformats.org/package/2006/content-types'
NS = '{' + MAIN + '}'
RID = '{' + REL + '}id'
ET.register_namespace('', MAIN)
ET.register_namespace('r', REL)
HEADERS = {'B6': 'Шаг', 'C6': 'Что проверить, ссылка на источник',
           'D6': 'Результат, факты, вывод', 'E6': 'Вопрос, ответ и итог'}


def _xml(root):
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def _value(cell, strings):
    if cell.find(NS + 'f') is not None:
        raise ValueError('Формулы в чек-листе не поддерживаются: ' + cell.get('r', '?'))
    if cell.get('t') == 'inlineStr':
        return ''.join(t.text or '' for t in cell.findall('.//' + NS + 't'))
    raw = cell.findtext(NS + 'v', '')
    if cell.get('t') == 's':
        try:
            return strings[int(raw)]
        except (ValueError, IndexError) as exc:
            raise ValueError('Некорректная таблица строк Excel') from exc
    return raw


def _cells(root, strings):
    values = {}
    for cell in root.findall('.//' + NS + 'sheetData/' + NS + 'row/' + NS + 'c'):
        ref = cell.get('r', '')
        if not re.fullmatch(r'[A-Z]+[1-9][0-9]*', ref) or ref in values:
            raise ValueError('Некорректная или повторная ячейка: ' + ref)
        values[ref] = _value(cell, strings)
    return values


def _part(base, target):
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), target)) if not target.startswith('/') else target[1:]
    if path.startswith('../') or path.startswith('/'):
        raise ValueError('Некорректная ссылка на часть Excel')
    return path


def _load(path):
    try:
        with ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise ValueError('Повторные части Excel')
            parts = {n: archive.read(n) for n in names}
        if any('vbaProject' in n or n.startswith('xl/externalLinks/') for n in parts):
            raise ValueError('Макросы и внешние связи Excel не поддерживаются')
        workbook = ET.fromstring(parts['xl/workbook.xml'])
        rels = {r.get('Id'): r for r in ET.fromstring(parts['xl/_rels/workbook.xml.rels'])}
        strings = []
        if 'xl/sharedStrings.xml' in parts:
            strings = [''.join(t.text or '' for t in si.findall('.//' + NS + 't'))
                       for si in ET.fromstring(parts['xl/sharedStrings.xml'])]
        sheets = []
        for sheet in workbook.findall(NS + 'sheets/' + NS + 'sheet'):
            relationship = rels[sheet.get(RID)]
            if relationship.get('TargetMode') == 'External':
                raise ValueError('Внешний лист Excel не поддерживается')
            name = _part('xl/workbook.xml', relationship.get('Target', ''))
            root = ET.fromstring(parts[name])
            rel_name = posixpath.join(posixpath.dirname(name), '_rels', posixpath.basename(name) + '.rels')
            links = {}
            sheet_rels = {r.get('Id'): r for r in ET.fromstring(parts[rel_name])} if rel_name in parts else {}
            for link in root.findall(NS + 'hyperlinks/' + NS + 'hyperlink'):
                r = sheet_rels.get(link.get(RID))
                links[link.get('ref')] = r.get('Target', '') if r is not None else link.get('location', '')
            sheets.append({'name': sheet.get('name'), 'state': sheet.get('state', 'visible'),
                           'root': root, 'values': _cells(root, strings), 'links': links})
        if len({s['name'] for s in sheets}) != len(sheets):
            raise ValueError('Повторные имена листов')
        return parts, sheets
    except (BadZipFile, ET.ParseError, KeyError, OSError) as exc:
        raise ValueError('Невозможно прочитать структуру Excel: ' + str(exc)) from exc


def _set_cell(root, ref, value):
    data = root.find(NS + 'sheetData')
    row_number = re.search(r'\d+$', ref).group()
    row = data.find(NS + f'row[@r="{row_number}"]')
    if row is None:
        row = ET.SubElement(data, NS + 'row', {'r': row_number})
    cell = row.find(NS + f'c[@r="{ref}"]')
    if cell is None:
        cell = ET.SubElement(row, NS + 'c', {'r': ref})
    for child in list(cell):
        cell.remove(child)
    cell.set('t', 'inlineStr')
    text = ET.SubElement(ET.SubElement(cell, NS + 'is'), NS + 't')
    text.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
    text.text = '' if value is None else str(value)


def _default_styles():
    return _xml(ET.fromstring(f'''<styleSheet xmlns="{MAIN}">
      <fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>
      <fills count="2"><fill><patternFill patternType="none"/></fill>
      <fill><patternFill patternType="gray125"/></fill></fills>
      <borders count="1"><border/></borders>
      <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
      <cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
      <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">
      <alignment wrapText="1" vertical="top"/></xf></cellXfs>
      <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
    </styleSheet>'''))


def _canonical(checks):
    root = ET.Element(NS + 'worksheet')
    ET.SubElement(root, NS + 'dimension', {'ref': 'B1:E' + str(len(checks) + 6)})
    columns = ET.SubElement(root, NS + 'cols')
    for number, width in [(2, 9), (3, 62), (4, 95), (5, 55)]:
        ET.SubElement(columns, NS + 'col', {'min': str(number), 'max': str(number),
                                         'width': str(width), 'customWidth': '1'})
    ET.SubElement(root, NS + 'sheetData')
    for ref, text in HEADERS.items():
        _set_cell(root, ref, text)
    for check in checks:
        row = str(check['step'] + 6)
        _set_cell(root, 'B' + row, check['step'])
        _set_cell(root, 'C' + row, check['label'])
    return root


def _template_sheet(sheet, count):
    root = deepcopy(sheet['root'])
    if sheet['state'] != 'visible' or root.find(NS + 'mergeCells') is not None:
        raise ValueError('Скрытые листы и объединённые ячейки шаблона не поддерживаются')
    values = sheet['values']
    for step in range(1, count + 1):
        if values.get('B' + str(step + 6)) != str(step) or not values.get('C' + str(step + 6)):
            raise ValueError(f'Шаблон {sheet["name"]}: неверный шаг {step}')
    for row in root.findall(NS + 'sheetData/' + NS + 'row'):
        if row.get('hidden') == '1':
            raise ValueError('Скрытые строки шаблона не поддерживаются')
    # Keep only the simple checklist's presentation, never attached objects/data.
    allowed = {'sheetPr', 'dimension', 'sheetViews', 'sheetFormatPr', 'cols',
               'sheetData', 'pageMargins', 'pageSetup'}
    for child in list(root):
        if child.tag.removeprefix(NS) not in allowed:
            root.remove(child)
    for node in root.iter():
        for attr in list(node.attrib):
            if attr.startswith('{'):
                del node.attrib[attr]
    for row in root.findall(NS + 'sheetData/' + NS + 'row'):
        number = int(row.get('r', '0'))
        if number < 1 or number > count + 6:
            root.find(NS + 'sheetData').remove(row)
            continue
        for cell in list(row):
            ref = cell.get('r', '')
            if not re.fullmatch(r'[B-E][1-9][0-9]*', ref):
                row.remove(cell)
                continue
            # Expand shared strings before rebuilding a package without their table.
            _set_cell(root, ref, values[ref])
    return root


def _safe_name(name, used):
    name = re.sub(r'[\x00-\x1f\\/*?:\[\]]', '_', name).strip().strip("'") or 'Лицо'
    name = name[:31].rstrip("'") or 'Лицо'
    base, number = name, 1
    while name.casefold() in used:
        number += 1
        suffix = ' (' + str(number) + ')'
        name = base[:31-len(suffix)] + suffix
    used.add(name.casefold())
    return name


STATUS_LABELS = {
    'ok': 'сведения получены', 'no_data': 'сведения не найдены в проверенном охвате',
    'partial': 'частичный результат', 'blocked': 'нужно ручное продолжение',
    'error': 'ошибка получения сведений', 'unimplemented': 'автоматический сбор пока не реализован',
    'manual_required': 'требуется ручная проверка', 'pending': 'проверка ещё не выполнена',
    'complete': 'проверка завершена', 'not_applicable': 'неприменимо',
}
FIELD_LABELS = {
    'inn': 'ИНН', 'ogrn': 'ОГРН', 'ogrnip': 'ОГРНИП', 'name': 'Имя',
    'full_name': 'ФИО', 'birth_date': 'Дата рождения', 'previous_names': 'Прежние имена',
    'regions': 'Регионы', 'region': 'Регион', 'courts': 'Суды', 'court': 'Суд',
    'period': 'Период', 'from': 'С', 'to': 'По', 'date_from': 'С', 'date_to': 'По',
    'phones': 'Телефоны', 'phone': 'Телефон', 'urls': 'Адреса', 'url': 'Адрес',
    'source': 'Источник', 'pages': 'Просмотрено страниц', 'page': 'Страница',
    'text': '', 'query': 'Запрос', 'scope': 'Область поиска',
}


def _readable(value):
    if isinstance(value, dict):
        fields = []
        for key, item in value.items():
            label = FIELD_LABELS.get(key, 'Условие')
            text = _readable(item)
            if text:
                fields.append((label + ': ' if label else '') + text)
        return '; '.join(fields)
    if isinstance(value, (list, tuple)):
        return ', '.join(_readable(item) for item in value)
    if isinstance(value, bool):
        return 'да' if value else 'нет'
    return '' if value is None else str(value)


def _coverage(coverage):
    parts = ['выдача просмотрена полностью' if coverage.get('complete') is True
             else 'выдача просмотрена не полностью']
    if 'pages' in coverage:
        parts.append('просмотрено страниц: ' + str(coverage['pages']))
    if coverage.get('scope'):
        parts.append(_readable(coverage['scope']))
    return '; '.join(parts)


def _style(styles, original, *, wrap=None, text=False, top=False):
    formats = styles.find(NS + 'cellXfs')
    candidate = deepcopy(formats[int(original)])
    if text:
        candidate.set('numFmtId', '49')  # Excel's built-in text format @.
        candidate.set('applyNumberFormat', '1')
    alignment = candidate.find(NS + 'alignment')
    if alignment is None:
        alignment = ET.SubElement(candidate, NS + 'alignment')
    if wrap is not None:
        alignment.set('wrapText', '1' if wrap else '0')
    if top:
        alignment.set('vertical', 'top')
    if text or wrap is False:
        alignment.set('horizontal', 'left')
    candidate.set('applyAlignment', '1')
    encoded = ET.tostring(candidate)
    for number, existing in enumerate(formats):
        if ET.tostring(existing) == encoded:
            return str(number)
    formats.append(candidate)
    formats.set('count', str(len(formats)))
    return str(len(formats) - 1)


def _fit_layout(root, styles):
    values = _cells(root, [])
    for ref in ('B1', 'B2', 'B4'):
        cell = root.find('.//' + NS + f'c[@r="{ref}"]')
        cell.set('s', _style(styles, cell.get('s', '0'), wrap=False, top=True))
    cell = root.find('.//' + NS + 'c[@r="C3"]')
    cell.set('s', _style(styles, cell.get('s', '0'), text=True, wrap=False, top=True))
    widths = {}
    for column in root.findall(NS + 'cols/' + NS + 'col'):
        for number in range(int(column.get('min')), int(column.get('max')) + 1):
            widths[number] = float(column.get('width', '10'))
    formats = styles.find(NS + 'cellXfs')
    fonts = styles.find(NS + 'fonts')
    for row in root.findall(NS + 'sheetData/' + NS + 'row'):
        if int(row.get('r')) < 6:
            continue
        required = 15.0
        for cell in row:
            ref = cell.get('r')
            column = ref.rstrip('0123456789')
            if column not in ('C', 'D', 'E'):
                continue
            cell.set('s', _style(styles, cell.get('s', '0'), wrap=True, top=True))
            style = formats[int(cell.get('s'))]
            font = fonts[int(style.get('fontId', '0'))]
            size = font.find(NS + 'sz')
            font_size = float(size.get('val')) if size is not None else 11.0
            chars = max(4, widths.get(ord(column) - 64, 10) * 0.85 * 11 / font_size)
            lines = sum(max(1, math.ceil(len(line) / chars)) for line in values.get(ref, '').split('\n'))
            required = max(required, lines * font_size * 1.45 + 6)
        if required > 409:
            ref = 'E' + row.get('r')
            warning = 'Полный текст не помещается по высоте. Раскройте ячейку в строке формул.\n'
            _set_cell(root, ref, warning + values.get(ref, ''))
        height = min(409, max(float(row.get('ht', '15')), required))
        row.set('ht', str(round(height, 1)))
        row.set('customHeight', '1')


def _describe(task, check):
    resolution = task.get('resolution', {})
    selected = resolution.get('selection')
    if selected in {'manual', 'result'} and task.get(selected):
        other = 'result' if selected == 'manual' else 'manual'
        primary = {**task, other: None}
        primary.pop('resolution', None)
        result_text, question = _describe(primary, check)
        result_text += '\nИтог разрешения: ' + resolution.get('explanation', '')
        if task.get(other):
            previous = {**task, selected: None, 'conflicts': []}
            previous.pop('resolution', None)
            history, history_question = _describe(previous, check)
            result_text += '\nИстория: прежний ' + ('результат источника' if other == 'result' else 'ручной результат')
            result_text += '\n' + history
            if history_question:
                result_text += '\nПрежние вопросы и ограничения: ' + history_question
        return result_text, question
    lines, questions = [], []
    manual = task.get('manual')
    result = task.get('result')
    if manual:
        lines.append('Результат: ' + str(manual.get('summary', '')))
        if manual.get('observed_at'):
            lines.append('Дата поиска: ' + str(manual['observed_at']))
        if manual.get('query'):
            lines.append('Запрос: ' + _readable(manual['query']))
        lines.append('Принадлежность: ' + ('подтверждена' if manual.get('identity') == 'confirmed' else 'не установлена'))
        paths = manual.get('evidence_paths', [])
        if paths:
            lines.append('Файлы: ' + '; '.join(map(str, paths)))
        if manual.get('question'):
            questions.append(str(manual['question']))
        questions.extend(map(str, manual.get('issues', [])))
    if result:
        if manual:
            lines.append('Результат источника: ' + str(result.get('summary', '')))
        else:
            lines.append('Результат: ' + str(result.get('summary', '')))
        status = result.get('status', 'unknown')
        lines.append('Статус источника: ' + STATUS_LABELS.get(status, 'состояние требует уточнения'))
        if result.get('observed_at'):
            lines.append(('Получено: ' if manual else 'Дата поиска: ') + str(result['observed_at']))
        if result.get('document_date'):
            lines.append('Дата документа: ' + str(result['document_date']))
        coverage = result.get('coverage', {})
        if not manual:
            if coverage.get('query'):
                lines.append('Запрос: ' + _readable(coverage['query']))
            lines.append('Принадлежность: ' + ('подтверждена' if result.get('identity') == 'confirmed' else 'не установлена'))
            paths = [str(e['path']) for e in result.get('evidence', []) if e.get('path')]
            if paths:
                lines.append('Файлы: ' + '; '.join(paths))
        lines.append('Охват: ' + _coverage(coverage))
        for evidence in result.get('evidence', []):
            lines.append('Подтверждение: ' + '; '.join(str(evidence[k]) for k in ('path', 'url') if evidence.get(k)))
        if not manual or task.get('status') != 'complete':
            questions.extend(map(str, result.get('issues', [])))
        complete_negative = (status == 'no_data' and coverage.get('complete') is True
                             and result.get('evidence') and not result.get('issues'))
        if (not manual or task.get('status') != 'complete') and (status not in {'ok', 'no_data'} or not coverage.get('complete')):
            questions.append('Проверка не завершена: ' + STATUS_LABELS.get(status, 'нужно уточнить результат'))
        elif (not manual or task.get('status') != 'complete') and status == 'no_data' and not complete_negative:
            questions.append('Отрицательный результат не подтверждён полным поиском и файлом')
        if (not manual or task.get('status') != 'complete') and result.get('identity') != 'confirmed':
            questions.append('Принадлежность сведений не подтверждена')
    if check['applicability'] == 'no':
        lines.append('Неприменимо: ' + check.get('applicability_reason', ''))
    elif check['applicability'] == 'unknown':
        questions.append('Уточнить применимость: ' + check.get('applicability_reason', ''))
    if check['applicability'] != 'no' and task.get('status') != 'complete':
        questions.append('Ручной остаток: ' + STATUS_LABELS.get(task.get('status', 'pending'), 'требуется уточнение'))
    for conflict in task.get('conflicts', []):
        questions.append('Конфликт: ' + (conflict if isinstance(conflict, str) else _readable(conflict)))
    return '\n'.join(lines), '\n'.join(dict.fromkeys(questions))


def export_workbook(template: str | Path | None, destination: str | Path, state: dict) -> dict:
    """Write a new participant workbook; preserve the source and refuse replacement."""
    destination = Path(destination).expanduser().resolve()
    if destination.exists():
        raise FileExistsError('Книга уже существует: ' + str(destination))
    participants = state['plan']['participants']
    if not participants or len({p['id'] for p in participants}) != len(participants):
        raise ValueError('Нужен непустой план с уникальными идентификаторами лиц')
    source_parts, source_sheets = _load(template) if template is not None else ({}, [])
    routes = {s['name']: s for s in source_sheets}
    parts = {}
    for name in ('xl/styles.xml', 'xl/theme/theme1.xml'):
        if name in source_parts:
            parts[name] = source_parts[name]
    if 'xl/styles.xml' not in parts:
        parts['xl/styles.xml'] = _default_styles()
    styles = ET.fromstring(parts['xl/styles.xml'])
    book = ET.Element(NS + 'workbook')
    book_sheets = ET.SubElement(book, NS + 'sheets')
    book_rels = ET.Element('Relationships', xmlns=PACKAGE)
    manifest = {'workbook': str(destination), 'sha256': '', 'sheets': [], 'baseline': {}}
    used = set()
    for number, participant in enumerate(participants, 1):
        checks = checks_for(participant)
        route_name = 'Юрлицо' if participant['kind'] == 'legal' else 'Физлицо и ИП'
        source = routes.get(route_name)
        if template is not None and source is None:
            raise ValueError('В шаблоне отсутствует маршрут: ' + route_name)
        root = _template_sheet(source, len(checks)) if source else _canonical(checks)
        name = _safe_name(participant['name'], used)
        _set_cell(root, 'B1', 'Проверка юрлица' if participant['kind'] == 'legal' else 'Проверка физлица и ИП')
        _set_cell(root, 'B2', participant['name'])
        _set_cell(root, 'B3', 'ИНН')
        _set_cell(root, 'C3', participant.get('inn', ''))
        header = 'Книга сформирована: ' + date.today().isoformat()
        if participant['kind'] != 'legal':
            header += '. Статус ИП: ' + ('да' if participant['kind'] == 'ip' else 'нет')
        _set_cell(root, 'B4', header)
        _set_cell(root, 'B5', '')
        for row in (1, 2, 4, 5):
            _set_cell(root, 'C' + str(row), '')
        # D/E outside the result rows can contain sample facts as well.
        for row in range(1, len(checks) + 7):
            if row != 6:
                for column in ('D', 'E'):
                    _set_cell(root, column + str(row), '')
        rows = {}
        links = {ref: target for ref, target in (source['links'] if source else {}).items()
                 if ref == 'B1' or re.fullmatch(r'C(?:[7-9]|1[0-9]|20)', ref)}
        for check in checks:
            row = check['step'] + 6
            rows[str(check['step'])] = row
            task_id = participant['id'] + ':' + str(check['step'])
            task = state['tasks'].get(task_id, {})
            if task and (task.get('person_id', participant['id']) != participant['id'] or task.get('step', check['step']) != check['step']):
                raise ValueError('Задача не соответствует лицу и шагу: ' + task_id)
            result, question = _describe(task, check)
            _set_cell(root, 'D' + str(row), result)
            _set_cell(root, 'E' + str(row), question)
            manifest['baseline'][task_id] = {'result': result, 'question': question}
            if not source and check['source_url']:
                links['C' + str(row)] = check['source_url']
        sheet_rels = ET.Element('Relationships', xmlns=PACKAGE)
        if links:
            hyperlinks = ET.Element(NS + 'hyperlinks')
            data_index = list(root).index(root.find(NS + 'sheetData'))
            root.insert(data_index + 1, hyperlinks)
            for link_number, (ref, target) in enumerate(links.items(), 1):
                id = 'rId' + str(link_number)
                ET.SubElement(hyperlinks, NS + 'hyperlink', {'ref': ref, RID: id})
                ET.SubElement(sheet_rels, 'Relationship', {'Id': id, 'Type': REL + '/hyperlink',
                              'Target': target, 'TargetMode': 'External'})
        if not source:
            for cell in root.findall('.//' + NS + 'c'):
                cell.set('s', '1')
        _fit_layout(root, styles)
        data = root.find(NS + 'sheetData')
        data[:] = sorted(data, key=lambda row: int(row.get('r')))
        for row in data:
            row[:] = sorted(row, key=lambda cell: cell.get('r').rstrip('0123456789'))
        sheet_path = f'xl/worksheets/sheet{number}.xml'
        parts[sheet_path] = _xml(root)
        if links:
            parts[f'xl/worksheets/_rels/sheet{number}.xml.rels'] = _xml(sheet_rels)
        ET.SubElement(book_sheets, NS + 'sheet', {'name': name, 'sheetId': str(number), RID: 'rId' + str(number)})
        ET.SubElement(book_rels, 'Relationship', {'Id': 'rId' + str(number),
                      'Type': REL + '/worksheet', 'Target': f'worksheets/sheet{number}.xml'})
        values = _cells(root, [])
        for step, row in rows.items():
            manifest['baseline'][participant['id'] + ':' + step] = {
                'result': values['D' + str(row)], 'question': values['E' + str(row)]}
        mutable = {column + str(row) for row in rows.values() for column in ('D', 'E')}
        manifest['sheets'].append({'person_id': participant['id'], 'sheet': name,
            'kind': participant['kind'], 'rows': rows,
            'immutable_cells': {ref: value for ref, value in values.items() if ref not in mutable},
            'links': links})
    for suffix, name, target in [('styles', 'xl/styles.xml', 'styles.xml'), ('theme', 'xl/theme/theme1.xml', 'theme/theme1.xml')]:
        if name in parts:
            ET.SubElement(book_rels, 'Relationship', {'Id': 'rId_' + suffix, 'Type': REL + '/' + suffix, 'Target': target})
    parts['xl/styles.xml'] = _xml(styles)
    parts['xl/workbook.xml'] = _xml(book)
    parts['xl/_rels/workbook.xml.rels'] = _xml(book_rels)
    package_rels = ET.Element('Relationships', xmlns=PACKAGE)
    ET.SubElement(package_rels, 'Relationship', {'Id': 'rId1', 'Type': REL + '/officeDocument', 'Target': 'xl/workbook.xml'})
    parts['_rels/.rels'] = _xml(package_rels)
    types = ET.Element('Types', xmlns=CONTENT)
    for extension, mime in [('rels', 'application/vnd.openxmlformats-package.relationships+xml'), ('xml', 'application/xml')]:
        ET.SubElement(types, 'Default', {'Extension': extension, 'ContentType': mime})
    for name in parts:
        kind = ('sheet' if name.startswith('xl/worksheets/sheet') and name.endswith('.xml') else
                'main' if name == 'xl/workbook.xml' else 'styles' if name == 'xl/styles.xml' else None)
        if kind:
            mime = ('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml' if kind == 'main' else
                    'application/vnd.openxmlformats-officedocument.spreadsheetml.' + ('worksheet' if kind == 'sheet' else kind) + '+xml')
            ET.SubElement(types, 'Override', {'PartName': '/' + name, 'ContentType': mime})
    if 'xl/theme/theme1.xml' in parts:
        ET.SubElement(types, 'Override', {'PartName': '/xl/theme/theme1.xml', 'ContentType': 'application/vnd.openxmlformats-officedocument.theme+xml'})
    parts['[Content_Types].xml'] = _xml(types)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('xb') as stream:
        with ZipFile(stream, 'w', ZIP_DEFLATED) as archive:
            for name, data in parts.items():
                archive.writestr(name, data)
    manifest['sha256'] = sha256(destination.read_bytes()).hexdigest()
    return manifest


def question_details(question):
    """Keep E as history; only a final explained outcome closes a nonempty E."""
    lines = [line.strip() for line in question.splitlines() if line.strip()]
    status, explanation = 'none', ''
    if lines:
        status = 'open'
        label, separator, value = lines[-1].partition(':')
        value = value.strip()
        unexplained = {'выполнено', 'решено', 'закрыто', 'готово', 'да', 'ок', 'ok', 'done', 'resolved'}
        if separator and label.casefold() == 'итог' and value and value.casefold().rstrip('.!') not in unexplained:
            status, explanation = 'resolved', value
    return {'question_status': status, 'question_resolution': explanation}


def _manual(text, question, task_id):
    fields, summary = {}, []
    labels = {'Результат', 'Дата поиска', 'Запрос', 'Принадлежность', 'Файлы'}
    for line in text.splitlines():
        if line.startswith('История:'):
            break
        label, separator, value = line.partition(':')
        if separator and label.strip() in labels:
            label = label.strip()
            if label in fields:
                raise ValueError(f'{task_id}: повторное поле {label}')
            fields[label] = value.strip()
            if label == 'Результат':
                summary.append(value.strip())
        elif not separator or label.strip() not in {'Статус источника', 'Получено', 'Дата документа', 'Охват', 'Подтверждение', 'Результат источника', 'Итог разрешения'}:
            summary.append(line)
    issues = []
    observed = fields.get('Дата поиска') or None
    if observed:
        try:
            if len(observed) == 10:
                date.fromisoformat(observed)
            else:
                datetime.fromisoformat(observed.replace('Z', '+00:00'))
        except ValueError:
            issues.append('Некорректная дата поиска')
            observed = None
    if not observed:
        issues.append('Не указана дата поиска')
    query = {}
    if fields.get('Запрос'):
        raw = fields['Запрос']
        try:
            query = json.loads(raw)
            if not isinstance(query, dict):
                query = {'text': raw}
        except json.JSONDecodeError:
            query = {'text': raw}
    if not query:
        issues.append('Не указан запрос')
    identity = 'confirmed' if fields.get('Принадлежность', '').casefold() in {'подтверждена', 'confirmed'} else 'unknown'
    if identity != 'confirmed':
        issues.append('Принадлежность сведений не подтверждена')
    paths = [path.strip() for path in fields.get('Файлы', '').split(';') if path.strip()]
    if not paths:
        issues.append('Не указаны файлы подтверждений')
    if not '\n'.join(summary).strip():
        issues.append('Не указан результат')
    return {'task_id': task_id, 'summary': '\n'.join(summary).strip(), 'question': question,
            'observed_at': observed, 'query': query, 'identity': identity,
            'evidence_paths': paths, 'issues': issues, **question_details(question)}


def read_manual_updates(workbook: str | Path, manifest: dict) -> list[dict]:
    """Return changed D/E rows only; reject altered identities, routes and sheets."""
    _, sheets = _load(workbook)
    expected = manifest['sheets']
    if {s['name'] for s in sheets} != {s['sheet'] for s in expected} or len(sheets) != len(expected):
        raise ValueError('Изменён состав или имена листов книги')
    actual = {s['name']: s for s in sheets}
    updates = []
    for entry in expected:
        sheet = actual[entry['sheet']]
        values = sheet['values']
        rows = entry['rows']
        mutable = {column + str(row) for row in rows.values() for column in ('D', 'E')}
        immutable = entry.get('immutable_cells')
        if immutable is None:
            raise ValueError('Manifest не содержит снимка шапки и маршрута')
        if sheet['state'] != 'visible' or sheet['root'].find(NS + 'mergeCells') is not None:
            raise ValueError('Изменена структура листа: ' + entry['sheet'])
        seen_rows = set()
        for row in sheet['root'].findall(NS + 'sheetData/' + NS + 'row'):
            row_number = row.get('r', '')
            if not row_number.isdigit() or not 1 <= int(row_number) <= max(rows.values()) or row_number in seen_rows:
                raise ValueError('Изменены строки листа: ' + entry['sheet'])
            seen_rows.add(row_number)
            if row.get('hidden') == '1':
                raise ValueError('Скрыта строка листа: ' + entry['sheet'])
        for ref in values.keys() | immutable.keys():
            if ref not in mutable and values.get(ref, '') != immutable.get(ref, ''):
                raise ValueError(f'Изменена шапка, шаг или структура {entry["sheet"]}!{ref}')
        # Empty D/E cells still mark the expected row structure after ordinary saves.
        for step, row in rows.items():
            if values.get('B' + str(row)) != step or not values.get('C' + str(row)):
                raise ValueError(f'Изменён шаг {step} листа {entry["sheet"]}')
        if sheet['links'] != entry.get('links', {}):
            raise ValueError('Изменены ссылки маршрута: ' + entry['sheet'])
        for step, row in rows.items():
            task_id = entry['person_id'] + ':' + step
            result, question = values.get('D' + str(row), ''), values.get('E' + str(row), '')
            baseline = manifest['baseline'][task_id]
            if result != baseline['result'] or question != baseline['question']:
                updates.append(_manual(result, question, task_id))
    return updates
