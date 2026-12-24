#!/usr/bin/env python3
"""Compile a versioned questionnaire over a saved full-report input."""
from __future__ import annotations

import argparse
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
import math
import os
import re
import sys
import tempfile

from report_acceptance import pointer, verify_saved
from report_schema import (CASHFLOW, CURRENT_DEBT, RATIOS, ROUTES, STATEMENTS, TABLES,
                           ReportError, missing, normalize, stamp)
from render_report import COL_LABELS, LABELS as REPORT_LABELS, parse_json, render


VERSION = 1
STATUSES = ['confirmed', 'missing', 'not_applicable', 'conflicting', 'unverified']
# The type is selected by the report slot, never inferred from the model's answer.
MONEY = {'amount', 'budget', 'own_funds', 'planned_amount', 'market_value', 'pledge_value',
         'reported_market_value', 'principal', 'receipts', 'principal_paid', 'interest_paid',
         'received', 'balance', 'price', 'debt', 'market', 'pledge', 'sale_on_time_balance',
         'late_sale_balance', 'receipts_average', *(key for key, _ in STATEMENTS+CASHFLOW+CURRENT_DEBT)}
PERCENT = {'rate', 'raised_rate', 'percent'}
DATES = {'valuation_date', 'reported_valuation_date', 'date', 'balance_dates'}
CALCULATED = {'sale_on_time_balance', 'late_sale_balance', 'receipts_average', 'original_median',
              'adjusted_median', 'realistic', 'pessimistic', 'optimistic', 'liquidation',
              'unit_price', 'original_unit', 'adjusted_unit', 'market_value'}
EXTRA_LABELS = {'security_terms': 'Существенные условия обеспечения', 'planned_amount': 'Плановая сумма',
                'planned_term': 'Плановый срок', 'reported_market_value': 'Рыночная стоимость по отчёту оценщика',
                'reported_valuation_date': 'Дата отчёта оценщика', 'limitations': 'Ограничение из источника',
                'requests': 'Зафиксированный запрос', 'repayment_source': 'Источник погашения',
                'identifier': 'Реквизиты участника', 'score': 'Рейтинг БКИ', 'commission': 'Комиссия',
                'chart_period': 'Период для графика', 'debt_date': 'Дата среза долга',
                'ratio_period': 'Период коэффициентов', 'footnote': 'Примечание из источника',
                'periods': 'Отчётный период', 'balance_dates': 'Дата баланса', 'receipts_average': 'Средние поступления',
                'documents': 'Представленный документ', 'result': 'Результат проверки', 'scope': 'Охват проверки',
                'question': 'Вопрос проверки', 'answer': 'Ответ проверки', 'resolution': 'Разрешение проверки',
                'match_count': 'Количество совпадений', 'debt': 'Основной долг', 'market': 'Рыночная стоимость',
                'pledge': 'Залоговая стоимость', 'date': 'Дата', 'plan': 'План', 'before': 'До', 'late': 'При задержке'}
FIELD_LABELS = {**COL_LABELS, **REPORT_LABELS, **dict(STATEMENTS+CASHFLOW+CURRENT_DEBT+RATIOS), **EXTRA_LABELS}
TABLE_LABELS = {**FIELD_LABELS, **COL_LABELS}
TABLE_PLACEMENTS = {'budget': 'Бюджет', 'milestones': 'Этапы проекта', 'obligations': 'Действующие обязательства',
                    'monthly': 'Обороты по месяцам', 'contracts': 'Договоры', 'analogs': 'Аналоги',
                    'adjustments': 'Поправки', 'calculations': 'Расчёты оценки', 'coverage': 'Покрытие',
                    'debt_chart': 'Долг и стоимость залога'}
EVIDENCE_FILE = 'questionnaire-evidence.json'
NUMERIC_LITERAL = re.compile(
    r'(?<![\w.,+−-])(?<![0-9+−-] )(?:[+−-] ?)?'
    r'(?:[0-9]{1,3}(?: [0-9]{3})+|[0-9]+)(?:[.,][0-9]+)?'
    r'(?!\w|[.,][0-9]| [0-9]{3})')
SECTIONS = {'cover': 'Обложка', 'project': 'Финансирование проекта', 'financial': 'Финансовый лист',
            'conclusion': 'Обязательства и возврат', 'turnover': 'Обороты и договоры'}


def fail(message):
    raise ReportError(message)


def digest(content):
    return sha256(content).hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode('utf-8')


def exact_keys(value, keys, where):
    if not isinstance(value, dict) or set(value) != set(keys):
        fail(f'{where}: требуется ровно набор полей {sorted(keys)}')


def slot(document, path):
    try:
        return pointer(document, path)
    except ValueError:
        return None


def set_slot(document, path, value):
    parts = path.split('/')[1:]
    current = document
    for index, key in enumerate(parts[:-1]):
        child = [] if parts[index+1].isdigit() else {}
        if isinstance(current, list):
            position = int(key)
            while len(current) <= position:
                current.append(None)
            if current[position] is None:
                current[position] = child
            current = current[position]
        else:
            if current.get(key) is None:
                current[key] = child
            current = current[key]
    last = parts[-1]
    if isinstance(current, list):
        while len(current) <= int(last):
            current.append(None)
        current[int(last)] = value
    else:
        current[last] = value


def overlap(first, second):
    return first == second or first.startswith(second + '/') or second.startswith(first + '/')


def referenced(value):
    if isinstance(value, dict):
        refs = set(value.get('sources', [])) if 'status' in value else set()
        for item in value.values():
            refs.update(referenced(item))
        return refs
    if isinstance(value, list):
        return {source for item in value for source in referenced(item)}
    return set()


def plain(value, where, *, maximum=500):
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or len(value) > maximum or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or '{{' in value or '}}' in value or re.search(r'<\s*/?\w|```', value)):
        fail(f'{where}: требуется одна короткая строка без команд разметки')
    return value


def slot_type(path, key, original):
    if key in DATES:
        return 'date', None
    if '/monthly/' in path and key == 'month':
        return 'month', None
    if '/statements/' in path or '/cashflow/' in path or '/current_debt/' in path:
        return 'number', '₽'
    if key == 'score':
        return 'number', 'балл'
    if key == 'area':
        return 'number', 'м²'
    if key in PERCENT:
        return 'number', original.get('unit') or ('% годовых' if key in {'rate', 'raised_rate'} else '%')
    if key == 'commission':
        return 'number', original.get('unit') or '%'
    if key in MONEY:
        return 'number', '₽'
    if key in CALCULATED or '/ratios/' in path or '/coverage/' in path and key != 'month':
        return 'number', original.get('unit')
    if key == 'identifier' or key in {'cadastral', 'id'}:
        return 'identifier', None
    return 'excerpt', None


def _scoped_sources(raw, path, original, subject, mapped):
    sources = raw.get('sources', [])
    props = raw.get('properties', [])
    persons = raw.get('persons', [])
    result = []
    for source in sources:
        if not source.get('document_date'):
            continue
        sid = source['id']
        credit = source.get('credit_report', {})
        scope = source.get('participant_scope', [])
        role = subject['kind']
        if role == 'participant':
            if credit and credit.get('person_id') != subject['id']:
                continue
            if scope and subject['id'] not in {record['person_id'] for record in scope}:
                continue
            if path.endswith('/score') and credit.get('person_id') != subject['id']:
                continue
            if path.endswith('/identifier') and not any(record['person_id'] == subject['id'] for record in scope):
                continue
            if len(persons) > 1 and not (scope or credit or sid in original.get('sources', [])):
                continue
        elif credit or scope:
            continue
        if role == 'property' and len(props) > 1:
            own = next(item for item in props if item['id'] == subject['id'])
            if sid not in referenced(own) and sid not in mapped:
                continue
        result.append({'id': sid, 'document_date': source['document_date'],
                       'title': source['title'], 'locator': source['locator']})
    return result


def lock_reason(raw, path, original, approved):
    if any(overlap(path, check) for check in approved):
        return 'Согласованное значение'
    if original.get('status') == 'calculated' or any(key in original for key in ('derivation', 'scenario_only', 'conservative')):
        return 'Сохранённый расчёт или сценарий'
    if original.get('status') == 'confirmed':
        return 'Сохранённое подтверждённое значение'
    key = path.rsplit('/', 1)[-1]
    if key in CALCULATED or any(group in path for group in ('/ratios/', '/coverage/', '/calculations/', '/adjustments/', '/debt_chart/')):
        return 'Производное поле расчёта или графика'
    if path.startswith('/working_copy/') or path.startswith('/project_return/'):
        return 'Сохранённая рабочая или расчётная основа'
    if '/checks/' in path:
        return 'Готовая проверка участника'
    if 'financial_receipt' in raw and (path.startswith('/sections/financial/') and path != '/sections/financial/fields/summary'
            or path.startswith(('/sections/turnover/monthly/', '/sections/turnover/contracts/'))
            or path in {'/sections/turnover/fields/period', '/sections/cover/fields/amount',
                        '/sections/cover/fields/rate', '/sections/cover/fields/term'} or path.endswith('/score')):
        return 'Сохранённый финансовый расчёт'
    if 'project_return' in raw and (path.startswith('/sections/project/budget/') or key == 'budget'
                                    or path.startswith('/properties/') and key in {'pledge_value','valuation_date'}):
        return 'Вход проверенного проектного расчёта'
    if path.startswith('/properties/'):
        prop = raw['properties'][int(path.split('/')[2])]
        if 'verified_calculation' in prop.get('valuation', {}) and ('/valuation/' in path or key in {'area', 'valuation_date'}):
            return 'Сохранённый расчёт оценки'
    if path.startswith('/sections/financial/') and raw.get('sections', {}).get('financial', {}).get('investor_sheet') is not None:
        return 'Сохранённый финансовый лист'
    return None


def facts(tree, path):
    if isinstance(tree, dict):
        if 'status' in tree and 'value' in tree:
            yield path, tree
        else:
            for key, value in tree.items():
                yield from facts(value, f'{path}/{key}')
    elif isinstance(tree, list):
        for index, item in enumerate(tree):
            yield from facts(item, f'{path}/{index}')


def read_evidence_map(base, seed_hash):
    path = base / EVIDENCE_FILE
    if not path.exists():
        return {}, None
    content = path.read_bytes()
    raw = parse_json(content.decode('utf-8'))
    exact_keys(raw, {'questionnaire_version', 'seed_sha256', 'fields'}, EVIDENCE_FILE)
    if type(raw['questionnaire_version']) is not int or raw['questionnaire_version'] != VERSION or raw['seed_sha256'] != seed_hash:
        fail('Карта выдержек относится к другой версии seed или опросника')
    if not isinstance(raw['fields'], list):
        fail('Карта выдержек требует список полей')
    fields = {}
    for entry in raw['fields']:
        exact_keys(entry, {'id', 'evidence'}, 'Карта выдержек')
        key = entry['id']
        if not isinstance(key, str) or not key.startswith('/') or key in fields:
            fail('Неизвестный или повторный путь карты выдержек')
        if not isinstance(entry['evidence'], list) or not entry['evidence']:
            fail(key + ': требуется непустой список выдержек')
        entries = []
        for item in entry['evidence']:
            exact_keys(item, {'source_id', 'document_date', 'excerpt'}, key)
            if not isinstance(item['source_id'], str) or item in entries:
                fail(key + ': недопустимая или повторная выдержка')
            stamp(item['document_date'], key)
            plain(item['excerpt'], key + '.excerpt', maximum=1000)
            entries.append(item)
        fields[key] = entries
    return fields, digest(content)


def prepare_seed(raw):
    candidate = deepcopy(raw)
    candidate['publication_version'] = 1
    # A saved financial calculation owns its classification.
    if 'financial_receipt' in raw:
        return candidate
    sections = candidate.get('sections', {})
    persons = candidate.get('persons', [])
    if not isinstance(sections, dict) or not isinstance(persons, list):
        return candidate  # The report schema validates malformed input.
    financial = sections.get('financial', {})
    if not isinstance(financial, dict) or 'kind' in financial:
        return candidate
    borrower_roles = {'borrower', 'заёмщик', 'заемщик'}
    related_roles = borrower_roles | {'co_borrower', 'co-borrower', 'созаёмщик', 'созаемщик'}
    borrowers = []
    for person in persons:
        if not isinstance(person, dict) or not isinstance(person.get('roles', []), list):
            return candidate
        roles = person.get('roles', [])
        if not all(isinstance(role, str) for role in roles):
            return candidate
        roles = {role.casefold() for role in roles}
        if roles & related_roles:
            borrowers.append((person, roles))
    if len(borrowers) == 1:
        person, roles = borrowers[0]
        if person.get('kind') == 'ip' and roles & borrower_roles:
            candidate.setdefault('sections', {}).setdefault('financial', {})['kind'] = 'ip'
    return candidate


def questionnaire(raw, seed_hash, base, agreement, evidence_map, evidence_hash):
    data = normalize(prepare_seed(raw), default_investor=True)
    approved = [check['path'] for check in (agreement or {}).get('checks', [])]
    result = {'questionnaire_version': VERSION, 'seed_sha256': seed_hash,
              'agreement_sha256': agreement_hash(base), 'evidence_sha256': evidence_hash, 'report_id': raw['report_id'],
              'questions': [], 'fixed_fields': []}

    source_records = {source['id']: source for source in raw.get('sources', [])}
    seen_paths = set()

    def add(path, entry, placement, subject, label=None, forced=None):
        parts = path.split('/')
        labels = TABLE_LABELS if any(group in parts for group in TABLES) else FIELD_LABELS
        key = parts[-1]
        if key.isdigit():
            key = path.split('/')[-2]
            label = (label or labels.get(key, key)) + f' ({int(path.rsplit("/", 1)[-1])+1})'
        label = label or labels.get(key, key)
        original = slot(raw, path) or {}
        reason = forced or lock_reason(raw, path, original, approved)
        for index in range(3 if parts[1] == 'sections' else 4, len(parts)-1):
            if parts[index].isdigit():
                placement += f' · {TABLE_PLACEMENTS.get(parts[index-1], parts[index-1])} · строка {int(parts[index])+1}'
        record = {'id': path, 'placement': placement, 'field': label, 'subject': subject}
        if reason:
            result['fixed_fields'].append({**record, 'reason': reason, 'value': original or entry})
            return
        kind, unit = slot_type(path, key, original)
        statuses = ['confirmed', 'missing'] if key in {'security_terms', 'reported_market_value', 'reported_valuation_date'} else STATUSES
        mapped = evidence_map.get(path, [])
        seen_paths.add(path)
        sources = _scoped_sources(raw, path, original, subject, {item['source_id'] for item in mapped})
        allowed_dates = {source['id']: source['document_date'] for source in sources}
        candidates = []
        for item in mapped:
            sid = item['source_id']
            if item['document_date'] != allowed_dates.get(sid):
                fail(path + ': чужой источник или неверная дата карты выдержек')
            if kind == 'number' and numeric_literal(item['excerpt']) is None:
                fail(path + ': карта требует точную числовую лексему')
            document = evidence_text(source_records[sid], base, agreement)
            if document is None or not excerpt_exists(document, item['excerpt'], kind):
                fail(path + ': выдержка карты отсутствует в сохранённом источнике')
            candidates.append(item)
        question = f'Что подтверждено готовыми материалами по полю «{label}» ({placement}, {subject["name"]})?'
        record.update(question=question, kind=kind, unit=unit, allowed_statuses=statuses,
                      allowed_sources=sources, allowed_evidence=candidates, saved_fact=original or None)
        result['questions'].append(record)

    deal = {'kind': 'deal', 'id': raw['report_id'], 'name': raw['subject']}
    for key, label in SECTIONS.items():
        section = data['sections'][key]
        for optional in ({'cover': ('security_terms',), 'project': ('planned_amount', 'planned_term'),
                          'financial': ('commission',)}.get(key, ())):
            if optional == 'commission' or data.get('composition') == 'investor':
                section['fields'].setdefault(optional, missing())
        for path, entry in facts(section, f'/sections/{key}'):
            # Native financial input, review, verified calculations and sheet are opaque receipts.
            if any(path.startswith(f'/sections/financial/{block}/') for block in
                   ('review', 'ip_input', 'verified_calculations', 'investor_sheet', 'bank_flows')):
                continue
            add(path, entry, label, deal)
        for excluded in ('review', 'ip_input', 'verified_calculations', 'investor_sheet', 'bank_flows', 'image', 'presented_documents'):
            if section.get(excluded) is not None:
                result['fixed_fields'].append({'id': f'/sections/{key}/{excluded}', 'placement': label,
                    'subject': deal, 'field': excluded, 'reason': 'Готовый лист, документ или вложение'})
    for index, prop in enumerate(data['properties']):
        subject = {'kind': 'property', 'id': prop['id'], 'name': prop['name']}
        if data.get('composition') == 'investor':
            for optional in ('reported_market_value', 'reported_valuation_date'):
                prop['fields'].setdefault(optional, missing())
        for path, entry in facts(prop, f'/properties/{index}'):
            if '/verified_calculation/' in path:
                continue
            add(path, entry, 'Залог и оценка объекта', subject)
        for key in ('id', 'name', 'photos'):
            result['fixed_fields'].append({'id': f'/properties/{index}/{key}', 'placement': 'Залог и оценка объекта',
                'subject': subject, 'field': key, 'reason': 'Состав объекта или готовое вложение'})
    for index, person in enumerate(data['persons']):
        subject = {'kind': 'participant', 'id': person['id'], 'name': person['name']}
        route = dict(ROUTES['legal' if person['kind'] == 'legal' else 'person'])
        for path, entry in facts(person, f'/persons/{index}'):
            label = None
            if '/checks/' in path:
                label = route[path.split('/')[4]] + ' · ' + FIELD_LABELS[path.split('/')[-1]]
            add(path, entry, 'Участники и результаты проверок', subject, label)
        for key in ('id', 'name', 'kind', 'roles', 'score_max'):
            result['fixed_fields'].append({'id': f'/persons/{index}/{key}', 'placement': 'Участники и результаты проверок',
                'subject': subject, 'field': key, 'reason': 'Состав участников'})
    for key in ('report_id', 'title', 'subject', 'as_of', 'sources', 'methodology', 'participant_observations',
                'project_return', 'verified_project', 'verified_checks', 'financial_receipt', 'working_copy'):
        if key in raw:
            result['fixed_fields'].append({'id': '/' + key, 'placement': 'Рабочий комплект', 'subject': deal,
                                           'field': key, 'reason': 'Исходный реестр или готовая проверка/расчёт'})
    if set(evidence_map) - seen_paths:
        fail('Карта выдержек содержит неизвестные или закреплённые поля: ' + ', '.join(sorted(set(evidence_map) - seen_paths)))
    return result


def agreement_hash(base):
    path = base / 'agreed-inputs.json'
    return digest(path.read_bytes()) if path.is_file() else None


def evidence_text(source, base, agreement):
    """Use only explicitly saved, hash-identified documents under the seed directory."""
    revision = source.get('revision')
    if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{64}', revision):
        return None
    names = [entry['path'] for entry in (agreement or {}).get('calculation_files', []) if entry['sha256'] == revision]
    names.append(source['locator'])
    for name in names:
        path = (base / name).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            continue
        content = path.read_bytes()
        if digest(content) != revision:
            fail(f'Контрольная сумма сохранённого источника изменилась: {source["id"]}')
        if path.suffix.casefold() == '.pdf':
            from io import BytesIO
            from pypdf import PdfReader
            return ' '.join(' '.join(page.extract_text() or '' for page in PdfReader(BytesIO(content)).pages).split())
        try:
            return ' '.join(content.decode('utf-8-sig').split())
        except UnicodeDecodeError:
            return None
    return None


def numeric_literal(excerpt):
    normalized = ' '.join(excerpt.split())
    if not NUMERIC_LITERAL.fullmatch(normalized):
        return None
    try:
        return Decimal(normalized.replace(' ', '').replace(',', '.').replace('−', '-'))
    except InvalidOperation:
        return None


def same_excerpt(value, excerpt, kind):
    if kind == 'number':
        number = numeric_literal(excerpt)
        return type(value) in (int, float) and number is not None and number == Decimal(str(value))
    return value == excerpt


def excerpt_exists(document, excerpt, kind):
    normalized = ' '.join(excerpt.split())
    if kind == 'number':
        return any(match.group() == normalized for match in NUMERIC_LITERAL.finditer(document))
    left = r'(?<!\w)' if normalized[0].isalnum() else ''
    right = r'(?!\w)' if normalized[-1].isalnum() else ''
    return re.search(left + re.escape(normalized) + right, document) is not None


def answer_fact(row, question, raw, base, agreement):
    where = question['id']
    status = row.get('status')
    keys = {'id', 'status', 'value', 'evidence'}
    if status != 'confirmed' or 'reason' in row:
        keys.add('reason')
    exact_keys(row, keys, where)
    if status == 'confirmed' and row.get('reason') is not None:
        fail(where + ': подтверждённый ответ не содержит причины пропуска')
    if status not in question['allowed_statuses']:
        fail(where + ': недопустимый статус')
    value = row['value']
    kind = question['kind']
    if status == 'confirmed':
        if kind == 'number':
            if type(value) not in (int, float) or not math.isfinite(value):
                fail(where + ': ожидается конечное число JSON')
        else:
            plain(value, where, maximum=1000 if where.endswith('/security_terms') else 500)
            if kind == 'date':
                stamp(value, where)
            if kind == 'month':
                stamp(value + '-01', where)
    elif value is not None:
        fail(where + ': неподтверждённое значение должно быть null')
    else:
        plain(row['reason'], where + '.reason', maximum=240)
    allowed = {item['id']: item['document_date'] for item in question['allowed_sources']}
    sources = {item['id']: item for item in raw.get('sources', [])}
    evidence = row['evidence']
    if not isinstance(evidence, list) or len(evidence) > len(allowed):
        fail(where + ': неверный массив оснований')
    if status == 'confirmed' and not evidence or status == 'conflicting' and len(evidence) < 2:
        fail(where + ': нужны датированные основания')
    if status in {'missing', 'not_applicable'} and evidence:
        fail(where + ': для пропуска или неприменимости укажите только причину')
    refs = []
    dates = []
    excerpts = []
    subject = question['subject']
    for item in evidence:
        exact_keys(item, {'source_id', 'document_date', 'excerpt'}, where + '.evidence')
        sid = item['source_id']
        if not isinstance(sid, str) or sid not in allowed or sid in refs or item['document_date'] != allowed[sid]:
            fail(where + ': неверный, повторный, недатированный или чужой источник')
        excerpt = plain(item['excerpt'], where + '.excerpt', maximum=1000)
        if item not in question['allowed_evidence']:
            fail(where + ': выдержка не закреплена за этим полем в сохранённом комплекте')
        document = evidence_text(sources[sid], base, agreement)
        if document is None or not excerpt_exists(document, excerpt, kind):
            fail(where + ': выдержка не найдена в привязанном сохранённом источнике')
        if status == 'confirmed' and not same_excerpt(value, excerpt, kind):
            fail(where + ': значение должно совпасть с выдержкой источника')
        if status == 'confirmed' and subject['kind'] == 'participant' and where.endswith('/identifier'):
            scopes = [entry['inn'] for entry in sources[sid].get('participant_scope', []) if entry['person_id'] == subject['id']]
            if value not in {*scopes, *('ИНН ' + inn for inn in scopes)}:
                fail(where + ': реквизиты относятся к другому участнику')
        refs.append(sid)
        dates.append(item['document_date'])
        excerpts.append(excerpt)
    if status == 'conflicting' and len(set(excerpts)) < 2:
        fail(where + ': для противоречия нужны разные выдержки')
    fact = {'status': status, 'value': value, 'sources': sorted(refs)}
    if question['unit'] is not None:
        fact['unit'] = question['unit']
    if status != 'confirmed':
        fact['reason'] = row['reason']
    if dates:
        fact['as_of'] = max(dates)
    return fact


def answer_skeleton(template):
    return {key: template[key] for key in ('questionnaire_version', 'seed_sha256', 'agreement_sha256', 'evidence_sha256')} | {
        'answers': [{'id': question['id'], 'status': None, 'value': None, 'evidence': [], 'reason': None}
                    for question in template['questions']]}


def compile_report(raw, template, answers, base, agreement):
    exact_keys(answers, {'questionnaire_version', 'seed_sha256', 'agreement_sha256', 'evidence_sha256', 'answers'}, 'Ответы')
    for key in ('questionnaire_version', 'seed_sha256', 'agreement_sha256', 'evidence_sha256'):
        if type(answers[key]) is not type(template[key]) or answers[key] != template[key]:
            fail('Ответы относятся к другой версии опросника или комплекта: ' + key)
    questions = {question['id']: question for question in template['questions']}
    supplied = {}
    if not isinstance(answers['answers'], list):
        fail('Ответы должны быть массивом')
    for row in answers['answers']:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str) or row['id'] not in questions or row['id'] in supplied:
            fail('Неизвестный или повторный идентификатор ответа')
        supplied[row['id']] = row
    if supplied.keys() != questions.keys():
        fail('Пропущенные ответы: ' + ', '.join(sorted(questions.keys() - supplied.keys())))
    result = prepare_seed(raw)
    for path, question in questions.items():
        fact = answer_fact(supplied[path], question, raw, base, agreement)
        set_slot(result, path, fact)
    # Run the same prepublication pipeline as the normal renderer, including agreed-inputs,
    # receipts, hashes, numeric provenance, source scopes and image/document validation.
    with tempfile.TemporaryDirectory(prefix='questionnaire-preflight-') as tmp:
        render(json_bytes(result).decode('utf-8'), Path(tmp) / 'preflight.pdf', base_dir=base,
               preflight=True, full_route='standard')
    return result


def write_once(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.' + path.name + '-', delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.read_bytes() != content:
                    fail('Результат уже существует и отличается. Укажите новую редакцию: ' + path.name)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('template', 'skeleton', 'compile'):
        command = commands.add_parser(name)
        command.add_argument('seed', type=Path)
        if name == 'compile':
            command.add_argument('answers', type=Path)
        command.add_argument('output', type=Path)
    args = parser.parse_args()
    try:
        seed = args.seed.resolve(strict=True)
        output = args.output.resolve()
        inputs = [seed] + ([args.answers.resolve(strict=True)] if args.command == 'compile' else [])
        base = seed.parent
        if output in inputs or output.exists() and any(output.samefile(path) for path in inputs):
            fail('Исходные файлы и выход должны различаться')
        if args.command == 'compile' and output.parent != base:
            fail('Вход отчёта должен находиться рядом с seed и сохранёнными основаниями')
        contents = seed.read_bytes()
        raw = parse_json(contents.decode('utf-8'))
        if not isinstance(raw, dict) or raw.get('mode') != 'full' or type(raw.get('schema_version')) is not int or raw['schema_version'] != 1:
            fail('Требуется seed полного отчёта schema_version 1')
        if 'publication_version' in raw and (type(raw['publication_version']) is not int or raw['publication_version'] != 1):
            fail('Неизвестная версия публикации seed')
        agreement = verify_saved(raw, base, input_text=contents.decode('utf-8'))
        evidence_map, evidence_hash = read_evidence_map(base, digest(contents))
        template = questionnaire(raw, digest(contents), base, agreement, evidence_map, evidence_hash)
        if args.command == 'skeleton':
            output_data = answer_skeleton(template)
        elif args.command == 'compile':
            answers = parse_json(inputs[1].read_text(encoding='utf-8'))
            output_data = compile_report(raw, template, answers, base, agreement)
        else:
            output_data = template
        if (seed.read_bytes() != contents or agreement_hash(base) != template['agreement_sha256']
                or read_evidence_map(base, digest(contents))[1] != evidence_hash):
            fail('Сохранённый комплект изменился во время работы')
        write_once(output, json_bytes(output_data))
    except (OSError, ValueError, TypeError, KeyError) as error:
        print('Ошибка: ' + str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
