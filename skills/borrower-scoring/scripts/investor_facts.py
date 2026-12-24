"""Validated saved participant observations and the investor display projection."""
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
import hashlib
import math
import re

from collection_scope import display_scope
from report_schema import ReportError, ROUTES, obj, sequence, stamp, text


INN = re.compile(r'(?:[0-9]{10}|[0-9]{12})\Z')
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
STATUSES = {'confirmed', 'missing', 'unverified', 'conflicting', 'not_applicable'}
EVENTS = {'fssp', 'bankruptcy', 'subsidiary'}
EVENT_OUTCOMES = {'active', 'closed', 'unknown'}
EVENT_LABELS = {'fssp': 'ФССП: исполнительные производства', 'bankruptcy': 'Банкротство',
                'subsidiary': 'Субсидиарная ответственность', 'bki_overdue': 'Просроченная задолженность по БКИ'}
STAGES = {'application': 'Подано заявление о субсидиарной ответственности',
          'judgment': 'Судебный акт о привлечении к субсидиарной ответственности',
          'collection': 'Подтверждено фактическое взыскание'}


def inn(value, where, *, organization=False):
    if not isinstance(value, str) or not INN.fullmatch(value) or organization and len(value) != 10:
        raise ReportError(where + ': требуется ИНН')
    return value


def participant_inn(person):
    value = person['identifier']['value']
    if not isinstance(value, str):
        return None
    matches = {match[1] for part in re.split(r'[;,]', value)
               if (match := re.fullmatch(r'(?:ИНН\s+)?([0-9]{10}|[0-9]{12})', part.strip(), re.I))}
    return next(iter(matches)) if len(matches) == 1 else None


def source_scope(source, where):
    if 'participant_scope' not in source:
        return
    seen = set()
    for row in sequence(source['participant_scope'], where + '.participant_scope'):
        obj(row, {'person_id', 'inn'}, where)
        identity = (text(row.get('person_id'), where), inn(row.get('inn'), where))
        if identity in seen:
            raise ReportError(where + ': повтор лица в привязке источника')
        seen.add(identity)


def normalize(raw, report):
    """Keep every observation in the working input, including unknown and historical events."""
    people = {person['id']: person for person in report['persons']}
    sources = {source['id']: source for source in report['sources']}
    identifiers = set()
    observations = []
    for index, row in enumerate(sequence(raw, 'participant_observations')):
        where = f'participant_observations[{index}]'
        obj(row, {'id', 'person_id', 'person_inn', 'kind', 'status', 'outcome', 'as_of', 'scope',
                  'sources', 'reason', 'organization', 'key', 'event_id', 'organization_inn',
                  'stage', 'detail'}, where)
        oid = text(row.get('id'), where + '.id')
        if oid in identifiers:
            raise ReportError(where + ': повтор идентификатора наблюдения')
        identifiers.add(oid)
        person_id = text(row.get('person_id'), where + '.person_id')
        person_inn = inn(row.get('person_inn'), where + '.person_inn')
        person = people.get(person_id)
        if (person is None or participant_inn(person) != person_inn or
                person['identifier']['status'] in {'conflicting', 'missing', 'not_applicable'} or
                any(other['id'] != person_id and participant_inn(other) == person_inn
                    for other in people.values())):
            raise ReportError(where + ': принадлежность проверяемому лицу по ИНН не установлена')
        status, outcome = row.get('status'), row.get('outcome')
        if status not in STATUSES or outcome not in {None, 'value', 'no_matches', *EVENT_OUTCOMES}:
            raise ReportError(where + ': неизвестный статус или результат наблюдения')
        refs = sequence(row.get('sources', []), where + '.sources')
        if any(not isinstance(ref, str) or ref not in sources for ref in refs) or len(refs) != len(set(refs)):
            raise ReportError(where + ': неизвестный или повторный источник')
        for ref in refs:
            source = sources[ref]
            if {'person_id': person_id, 'inn': person_inn} not in source.get('participant_scope', []):
                raise ReportError(where + ': источник закреплён за другим лицом')
        if row.get('as_of') is not None:
            stamp(row['as_of'], where + '.as_of')
            if row['as_of'] > report['as_of']:
                raise ReportError(where + ': наблюдение датировано позже отчёта')
        for key in ('scope', 'reason'):
            if row.get(key) is not None:
                text(row[key], where + '.' + key)
        if status == 'confirmed':
            if (not refs or not outcome or not row.get('scope') or not row.get('as_of') or
                    any(not (sources[ref].get('document_date') or sources[ref].get('checked_at'))
                        or not SHA256.fullmatch(sources[ref].get('revision', ''))
                        for ref in refs)):
                raise ReportError(where + ': подтверждённое наблюдение требует дату, охват и версию источника')
        elif not row.get('reason'):
            raise ReportError(where + ': требуется причина или открытый вопрос')
        if status in {'missing', 'not_applicable'} and (outcome is not None or row.get('detail') is not None):
            raise ReportError(where + ': отсутствие данных не подтверждает результат')
        kind = row.get('kind')
        if kind == 'organization':
            if set(row) & {'key', 'event_id', 'organization_inn', 'stage', 'detail'} or outcome not in {None, 'value', 'no_matches'}:
                raise ReportError(where + ': недопустимое наблюдение связи')
            company = row.get('organization')
            if outcome == 'value' and company is None:
                raise ReportError(where + ': для связи нужна организация')
            if company is not None:
                if outcome == 'no_matches':
                    raise ReportError(where + ': отрицательный результат не содержит связи')
                obj(company, {'inn', 'name', 'roles'}, where + '.organization')
                inn(company.get('inn'), where + '.organization.inn', organization=True)
                text(company.get('name'), where + '.organization.name')
                roles = sequence(company.get('roles'), where + '.organization.roles')
                if not roles:
                    raise ReportError(where + ': нужна должность или участие')
                for role in roles:
                    text(role, where + '.organization.roles')
        elif kind == 'check':
            if 'organization' in row:
                raise ReportError(where + ': организация оформляется отдельным наблюдением связи')
            key = row.get('key')
            allowed = {name for name, _ in ROUTES['legal' if person['kind'] == 'legal' else 'person']}
            if key not in allowed | set(EVENT_LABELS) or key == 'focus':
                raise ReportError(where + ': неизвестный вид проверки')
            company_inn = row.get('organization_inn')
            if company_inn is not None:
                if key not in {'bankruptcy', 'subsidiary'}:
                    raise ReportError(where + ': связанная организация отдельно проверяется на банкротство и субсидиарную ответственность')
                inn(company_inn, where + '.organization_inn', organization=True)
            if key in EVENTS and outcome in EVENT_OUTCOMES:
                text(row.get('event_id'), where + '.event_id')
            elif 'event_id' in row:
                raise ReportError(where + ': идентификатор события требует установленную запись')
            if key in EVENTS and outcome == 'value' or key not in EVENTS and outcome in EVENT_OUTCOMES:
                raise ReportError(where + ': требуется явный статус события')
            stage = row.get('stage')
            if stage is not None and (key != 'subsidiary' or stage not in STAGES or outcome not in EVENT_OUTCOMES):
                raise ReportError(where + ': неизвестная стадия субсидиарной ответственности')
            if key == 'subsidiary' and status == 'confirmed' and outcome in EVENT_OUTCOMES and stage is None:
                raise ReportError(where + ': требуется стадия субсидиарной ответственности')
            detail = row.get('detail')
            if isinstance(detail, str):
                text(detail, where + '.detail')
            elif detail is not None and (type(detail) not in {int, float} or not math.isfinite(detail)):
                raise ReportError(where + ': недопустимое значение наблюдения')
            if outcome == 'value' and detail is None:
                raise ReportError(where + ': требуется значение наблюдения')
            if outcome == 'no_matches' and detail is not None:
                raise ReportError(where + ': отрицательный результат не содержит значения')
            if key == 'bki_overdue' and detail is not None and (type(detail) not in {int, float} or detail < 0):
                raise ReportError(where + ': просроченная задолженность должна быть неотрицательной суммой')
        else:
            raise ReportError(where + ': неизвестный вид наблюдения')
        observations.append(deepcopy(row))
    return observations


def _observation_scope(row):
    if row['kind'] == 'organization':
        return row['person_id'], 'organization', row.get('scope')
    return row['person_id'], row['key'], row.get('organization_inn'), row.get('scope')


def _observation_identity(row):
    if row['kind'] == 'organization':
        return (row.get('organization') or {}).get('inn')
    return row.get('event_id')


def _observation_signature(row):
    if row['kind'] == 'organization':
        return row['outcome'], (row.get('organization') or {}).get('name', '').casefold()
    return row['outcome'], row.get('stage'), row.get('detail')


def _positive_observation(row):
    return (row['outcome'] in {'value', 'active', 'unknown'} or
            row.get('key') == 'subsidiary' and row['outcome'] == 'closed')


def resolve_observations(observations):
    """Resolve dated records within their explicit scope and keep a reason for each hidden record."""
    groups = defaultdict(list)
    hidden = {}
    unresolved = False
    for row in observations:
        if row['status'] != 'confirmed':
            hidden[row['id']] = row['reason']
        if row.get('as_of') and row.get('scope'):
            groups[(_observation_scope(row), _observation_identity(row))].append(row)

    current_by_scope = defaultdict(list)
    for (scope, _), rows in groups.items():
        latest = max(row['as_of'] for row in rows)
        current = [row for row in rows if row['as_of'] == latest]
        confirmed = [row for row in current if row['status'] == 'confirmed']
        for row in rows:
            if row['as_of'] < latest and row['status'] == 'confirmed':
                hidden[row['id']] = 'Есть более поздний результат в том же охвате'
        if not confirmed:
            continue
        signatures = {_observation_signature(row) for row in confirmed}
        if len(signatures) > 1 or len(confirmed) != len(current):
            unresolved = True
            for row in confirmed:
                hidden[row['id']] = 'Расхождение результатов на одну дату или неподтверждённая редакция'
        current_by_scope[scope].extend(confirmed)

    # The same case may be found in more than one search scope. Its own
    # latest status still belongs to the case, while negatives remain scoped.
    cases = defaultdict(list)
    superseded_cases = set()
    for rows in current_by_scope.values():
        for row in rows:
            if row.get('event_id'):
                case = (row['person_id'], row['key'], row.get('organization_inn'), row['event_id'])
                cases[case].append(row)
    for rows in cases.values():
        latest = max(row['as_of'] for row in rows)
        current = [row for row in rows if row['as_of'] == latest]
        for row in rows:
            if row['as_of'] < latest:
                superseded_cases.add(row['id'])
                hidden[row['id']] = 'Есть более поздний статус того же события'
        if len({_observation_signature(row) for row in current}) > 1:
            unresolved = True
            for row in current:
                hidden[row['id']] = 'Расхождение статуса того же события на одну дату'

    # A negative search observation concerns the scope, not one event or company.
    # Compare with each current positive in that scope in both directions.
    for rows in current_by_scope.values():
        negatives = [row for row in rows if row['outcome'] == 'no_matches']
        positives = [row for row in rows if _positive_observation(row) and row['id'] not in superseded_cases]
        if not negatives:
            continue
        negative_date = max(row['as_of'] for row in negatives)
        for row in positives:
            if row['as_of'] < negative_date:
                hidden[row['id']] = 'Есть более поздний отрицательный результат в том же охвате'
            elif row['as_of'] == negative_date:
                unresolved = True
                hidden[row['id']] = 'Положительный и отрицательный результаты расходятся на одну дату'
                for negative in negatives:
                    hidden[negative['id']] = 'Положительный и отрицательный результаты расходятся на одну дату'
            else:
                for negative in negatives:
                    hidden.setdefault(negative['id'], 'Есть более поздний положительный результат в том же охвате')

    # Different scopes can establish different current roles in the same organization,
    # while inconsistent names for one INN on the same latest date remain a conflict.
    names = defaultdict(list)
    for row in observations:
        if row['id'] not in hidden and row['kind'] == 'organization' and row.get('organization'):
            names[(row['person_id'], row['organization']['inn'])].append(row)
    for rows in names.values():
        latest = max(row['as_of'] for row in rows)
        if len({row['organization']['name'].casefold() for row in rows if row['as_of'] == latest}) > 1:
            unresolved = True
            for row in rows:
                hidden[row['id']] = 'Расхождение наименований организации с одним ИНН'

    current = [row for row in observations if row['id'] not in hidden]
    if any(row['outcome'] == 'unknown' for row in current):
        unresolved = True
    return current, hidden, unresolved


def has_unresolved_observations(observations):
    """Detect inconsistent current records independently of the display projection."""
    _, _, unresolved = resolve_observations(observations)
    return unresolved


def sheet(raw, report):
    """A ready financial sheet is an independent, pinned source artifact."""
    obj(raw, {'path', 'sha256', 'as_of', 'subject'}, 'financial.investor_sheet')
    path = Path(text(raw.get('path'), 'financial.investor_sheet.path'))
    if path.is_absolute() or '..' in path.parts or path.suffix.casefold() != '.pdf':
        raise ReportError('Финансовый лист должен находиться в сохранённом комплекте')
    if not isinstance(raw.get('sha256'), str) or not SHA256.fullmatch(raw['sha256']):
        raise ReportError('Финансовый лист требует SHA-256')
    if stamp(raw.get('as_of'), 'financial.investor_sheet.as_of') > report['as_of'] or raw.get('subject') != report['subject']:
        raise ReportError('Финансовый лист относится к другой дате или заёмщику')
    return deepcopy(raw)


def verify(data, raw, agreement, base_dir, destination):
    """All documentary observations are pinned to saved agreement and exact local versions."""
    rows = data.get('participant_observations', [])
    native_sheet = data['sections']['financial'].get('investor_sheet')
    flows = data['sections']['financial'].get('bank_flows')
    if not rows and native_sheet is None and flows is None:
        return
    if not agreement:
        raise ReportError('Наблюдения участников и готовый финансовый лист требуют согласованного комплекта')
    checks = {row['path']: row for row in agreement['checks']}
    files = {item['sha256']: item for item in agreement.get('calculation_files', [])}
    def pinned(path):
        return path in checks
    def file_for(item):
        path = (base_dir / item['path']).resolve()
        if (not path.is_relative_to(base_dir) or not path.is_file() or
                hashlib.sha256(path.read_bytes()).hexdigest() != item['sha256']):
            raise ReportError('Изменился исходный файл наблюдения или финансового листа')
        if path == destination or destination.exists() and path.samefile(destination):
            raise ReportError('PDF отчёта не может заменить сохранённое подтверждение')
    if rows:
        if not pinned('/participant_observations') and not all(pinned(f'/participant_observations/{i}') for i in range(len(rows))):
            raise ReportError('Закрепите наблюдения участников в согласованных входах')
        person_ids = {row['person_id'] for row in rows}
        if 'verified_checks' not in data:
            for i, person in enumerate(raw['persons']):
                if person['id'] not in person_ids:
                    continue
                path = f'/persons/{i}'
                if not (pinned('/persons') or pinned(path) or all(
                        pinned(path + '/' + key) for key in ('id', 'name', 'kind', 'roles', 'identifier'))):
                    raise ReportError('Закрепите личность и роли участника в согласованных входах')
        refs = {sid for row in rows for sid in row.get('sources', [])}
        for i, source in enumerate(raw['sources']):
            if source['id'] not in refs:
                continue
            if not (pinned('/sources') or pinned(f'/sources/{i}')):
                raise ReportError('Закрепите принадлежность и версию источника участника в согласованных входах')
            revision = source.get('revision')
            if revision not in files:
                raise ReportError('Не закреплён сохранённый файл источника участника')
            file_for(files[revision])
    if flows is not None:
        from investor_flows import read
        if not pinned('/sections/financial/bank_flows') or not any(
                item['path'] == flows['path'] and item['sha256'] == flows['sha256']
                for item in agreement.get('calculation_files', [])):
            raise ReportError('Закрепите сверку оборотов и исходный файл в согласованных входах')
        file_for(flows)
        read(flows, base_dir)
    if native_sheet is not None:
        if not pinned('/sections/financial/investor_sheet'):
            raise ReportError('Закрепите готовый финансовый лист в согласованных входах')
        file_for(native_sheet)


def _hidden(rows, row, reason):
    rows.append({'observation': row['id'], 'person_id': row['person_id'], 'reason': reason})


def saved_checks(data, agreement, base, allowed):
    """Recover dated extracts after receipt replay and documentary quote validation.

    Legacy receipts pin people and summaries, but only match-count evidence is
    necessarily embedded in a receipt. Resolve other files by their original
    digest in the local agreement, never by opening an old absolute locator.
    """
    import json
    from report_documents import check_book
    from verified_sections import read_checked

    files = {f['sha256']: f for f in (agreement or {}).get('calculation_files', [])}
    sources = {s['id']: s for s in data['sources']}
    books = defaultdict(list)
    for pid, day, entries in data.get('archive_tables', {}).get('checks', []):
        books[pid].append((day, entries))
    saved = defaultdict(list)
    participants = {}
    if 'verified_checks' in data:
        path, receipt = read_checked(base, data['verified_checks'])
        _, snapshot = read_checked(path.parent, json.loads(receipt)['inputs']['collection'])
        participants = {p['id']: p.get('inn') for p in json.loads(snapshot)['plan']['participants']}

    checked = {}
    book_dates = defaultdict(set)

    def sheets_for(digest, *, optional=False):
        if digest not in checked:
            path, _ = read_checked(base, files[digest])
            from zipfile import BadZipFile
            try:
                checked[digest] = check_book(path, data) if path.suffix.lower() == '.xlsx' else None
            except (ValueError, BadZipFile, KeyError):
                if not optional:
                    raise
                # Not all pinned Excel evidence uses the participant checklist layout.
                checked[digest] = []
        return checked[digest]

    for person in data['persons']:
        pid = person['id']
        identity = participant_inn(person)
        if not identity or person['identifier']['status'] != 'confirmed':
            continue
        if pid in participants and participants[pid] and participants[pid] != identity:
            raise ReportError('ИНН участника расходится с сохранённой проверкой')
        if participants.get(pid) != identity:
            continue
        for key, fields in person['checks'].items():
            fact = fields['result']
            day = fact.get('as_of')
            if (key == 'extra_report' or fact['status'] != 'confirmed' or not day or day > data['as_of']
                    or fact['value'] is None or len(fact['sources']) != 1):
                continue
            source = sources[fact['sources'][0]]
            matched = re.search(r' / SHA-256 ([0-9a-f]{64})$', source.get('locator', ''))
            digest = matched[1] if matched else source.get('revision')
            if digest not in files or source.get('document_date') != day:
                continue
            sheets = sheets_for(digest)
            scope = display_scope(fields['scope'], person) if fields['scope']['status'] == 'confirmed' else '—'
            if sheets is not None:
                rows = [(date, entries) for owner, date, entries in sheets if owner == pid]
                if len(rows) != 1:
                    continue
                day, entries = rows[0]
                if day != source['document_date']:
                    book_dates[pid].add((day, source['document_date']))
                if rows[0] not in books[pid]:
                    books[pid].append(rows[0])
                if scope == '—':
                    scope = 'Лист участника в чек-листе'
            if scope == '—':
                continue
            saved[pid].append((key, None, str(fact['value']), scope, day))

    for i, finding in enumerate(data.get('working_copy', {}).get('findings', [])):
        pid = finding['person']
        topic, fact = finding['topic'], finding['conclusion']
        prefix = f'/working_copy/findings/{i}/'
        if (not all(prefix+k in allowed for k in ('topic', 'conclusion')) or
                len(fact['sources']) != 1 or len(books[pid]) != 1):
            continue
        source = sources[fact['sources'][0]]
        person = next(p for p in data['persons'] if p['id'] == pid)
        identity = participant_inn(person)
        if not identity or person['identifier']['status'] != 'confirmed':
            continue
        if participants.get(pid) != identity and not any(
                r['path'] in ('/persons', f"/persons/{data['persons'].index(person)}",
                              f"/persons/{data['persons'].index(person)}/identifier")
                for r in agreement['checks']):
            continue
        owner = {'person_id': pid, 'inn': identity}
        if 'participant_scope' in source and owner not in source['participant_scope']:
            continue
        if len(data['persons']) > 1 and source.get('participant_scope') != [owner]:
            # Older agreements pinned the text but not the owner of a finding
            # from a multi-person workbook. Use the per-person receipt instead.
            if not any(r['path'] in ('/working_copy/findings', prefix.rstrip('/'), prefix+'person')
                       for r in agreement['checks']):
                continue
        day = source.get('document_date')
        if not day or day > data['as_of']:
            continue
        source_index = data['sources'].index(source)
        pinned = {r['path']: r for r in agreement['checks']}
        if '/sources' not in pinned and f'/sources/{source_index}' not in pinned:
            # For an old unscoped summary require literal quotes and a
            # matching dated decision instead of accepting a free-form date.
            date_label = '.'.join(reversed(day.split('-')))
            if not all(pinned[prefix+k].get('kind') == 'quote' and
                       pinned[prefix+k].get('source') == source['id'] and
                       date_label in pinned[prefix+k]['decision'] for k in ('topic', 'conclusion')):
                continue
        read_checked(base, files[source['revision']])
        label = topic['value']
        key = next((key for start, key in (
            ('фссп', 'fssp'), ('арбитраж', 'kad'), ('суды', 'courts'), ('общая юрисдикция', 'courts'),
            ('регистрация', 'egrip'), ('справка мвд', 'criminal_record'), ('проверка личности', 'identity'),
            ('окб', 'credit'), ('налоги', 'suspensions')) if label.casefold().startswith(start)), None)
        if key:
            saved[pid].append((key, label, fact['value'], 'Сводка проверок', day))
    # A newer bundle can pin the same checklist directly in observations,
    # without any legacy receipt. Keep the agreed observation dates intact.
    current, _, _ = resolve_observations(data.get('participant_observations', []))
    for row in current:
        if row.get('key') == 'extra_report':
            continue
        for ref in row['sources']:
            source = sources[ref]
            digest, day = source.get('revision'), source.get('document_date')
            if not day or day > data['as_of'] or digest not in files:
                continue
            if Path(files[digest]['path']).suffix.lower() != '.xlsx':
                continue
            pid = row['person_id']
            sheets = sheets_for(digest, optional=True)
            dates = [date for owner, date, _ in sheets if owner == pid]
            if len(dates) == 1 and dates[0] != day:
                book_dates[pid].add((dates[0], day))
    data['book_dates'] = {pid: sorted(pairs) for pid, pairs in book_dates.items()}
    data['saved_checks'] = dict(saved)
    data['saved_books'] = dict(books)


def book_details(entries, key):
    """Parse bounded, dated fields. Do not copy comments, attachments or raw queries."""
    for title, cell in entries:
        label = title.casefold()
        value = cell.partition('\nОбсуждение.')[0].strip()
        if key == 'focus' and 'фокус' in label:
            shares = re.findall(r'((?:ООО|АО|ПАО) ["«][^"»\n]+["»]),?\s+ИНН\s*(\d{10}),?\s+доля (\d+(?:,\d+)?%)', value)
            if shares and value.startswith('Участник '):
                yield '\n'.join(f'{name}, ИНН {inn}, доля {share}' for name, inn, share in shares)
            mark = re.search(r'зарегистрирован товарный знак (["«][^\n]{1,120}["»])\.?$', value, re.I)
            if mark:
                yield f'Зарегистрирован товарный знак {mark[1]}.'
            if value.startswith(('Не найден среди участников', 'Существенные связи не выявлены')):
                yield value.split(';')[0].rstrip('.')+'.'
        if key == 'kad' and 'кад ' in label:
            if value.rstrip('.').casefold() == 'совпадений не найдено':
                yield 'В чек-листе по КАД отмечено отсутствие совпадений.'
            for part in re.split(r'(?m)^\d+\)\s*', value):
                cases = set(re.findall(r'[АA]\d+-\d+/\d{4}', part))
                if len(cases) != 1:
                    continue
                case = cases.pop()
                amount = re.search(r'Начальная сумма\s+([\d ]+(?:,\d+)? ₽)', part)
                if amount:
                    yield f'{case}. Начальная сумма иска {amount[1]}.'
                elif 'Суд удовлетворил иск' in part:
                    labels = {'задолженности': 'долг', 'долга': 'долг', 'неустойки': 'неустойка',
                              'госпошлину': 'госпошлина', 'Итоговая сумма иска': 'итоговая сумма иска'}
                    amounts = re.findall(r'('+'|'.join(labels)+r') ([\d ]+(?:,\d+)? ₽)', part)
                    if amounts:
                        yield case+'. '+', '.join(labels[k]+' '+v for k, v in amounts)+'.'
                else:
                    amount = re.search(r'Решение от (\d{2}\.\d{2}\.\d{4}) года взыскать .*? в размере ([\d ]+(?:,\d+)?) руб', part)
                    if amount:
                        yield f'{case}. По решению от {amount[1]} взысканию подлежит {amount[2]} ₽.'
        if key == 'fssp' and 'фссп' in label:
            for part in re.split(r'(?m)^\d+\)\s*', value):
                events = re.findall(r'\d+/\d+/\d+-ИП', part)
                if len(events) != 1:
                    continue
                reason = re.search(r'^Задолженность по ([а-яё ,()]+)\n', part, re.I)
                if reason:
                    amount = re.search(r'^([\d ]+,\d{2} ₽)$', part, re.M)
                    yield events[0]+'. По '+reason[1]+(' · '+amount[1] if amount else '')
                # A single record can name two grounds. Quote each with its
                # own attribution, without deciding which one is correct.
                category = re.search(r'ИП от \d{2}\.\d{2}\.\d{4}: ([а-яё ]{2,48}),', part, re.I)
                case = re.search(r'([АA]\d+-\d+/\d{4})\s+[–—-]\s+([а-яё ,]{5,160})$', part, re.I)
                if category and case:
                    yield f'В чек-листе указано «{category[1]}». Предмет дела {case[1]} в той же записи «{case[2]}».'


def prepare(data):
    """Project selected display rows without mutating evidence, gaps or readiness."""
    from report_documents import excluded

    result = deepcopy(data)
    hidden = []
    people = {}
    grouped = defaultdict(list)
    for row in data.get('participant_observations', []):
        grouped[row['person_id']].append(row)
    for person in data['persons']:
        pid = person['id']
        route = dict(ROUTES['legal' if person['kind'] == 'legal' else 'person'])
        organizations = {}
        organization_evidence = []
        checks = []
        explicit = grouped[pid]
        current, suppressed, _ = resolve_observations(explicit)
        for row in explicit:
            if row['id'] in suppressed:
                _hidden(hidden, row, suppressed[row['id']])
        company_groups = defaultdict(list)
        organization_negatives = []
        check_groups = defaultdict(list)
        aliases = {'bankruptcy': 'fedresurs', 'focus_no_matches': 'focus'}
        observed_keys = {aliases.get(row['key'], row['key']) if row['kind'] == 'check' else 'focus'
                         for row in explicit if not row.get('organization_inn')}
        for row in current:
            if row['kind'] == 'organization':
                company = row.get('organization')
                if company:
                    company_groups[company['inn']].append(row)
                else:
                    organization_negatives.append(row)
            else:
                check_groups[(_observation_scope(row), _observation_identity(row))].append(row)
        for company_inn, rows in company_groups.items():
            latest = max(row['as_of'] for row in rows)
            name = next(row['organization']['name'] for row in rows if row['as_of'] == latest)
            roles = {}
            for row in rows:
                for role in row['organization']['roles']:
                    roles.setdefault(role.casefold(), role)
            organization = {'name': name, 'inn': company_inn,
                            'role': ', '.join(roles.values()), 'date': latest,
                            'scope': '\n'.join(dict.fromkeys(row['scope'] for row in rows))}
            if any(excluded(value) or re.search(r'extra_report|дополнительный отч[её]т', value, re.I)
                   for value in (organization['name'], organization['role'], organization['scope'])):
                for row in rows:
                    _hidden(hidden, row, 'Для публикации требуется нейтральное описание связи и критерия')
                continue
            organizations[company_inn] = organization
            organization_evidence.extend(rows)
        if organizations:
            dates = {row['as_of'] for row in organization_evidence}
            scopes = list(dict.fromkeys(row['scope'] for row in organization_evidence))
            checks.append({'key': 'focus', 'label': route['focus'], 'display': 'Участие в организациях',
                           'date': next(iter(dates)) if len(dates) == 1 else None, 'scope': '\n'.join(scopes)})
        for row in organization_negatives:
            checks.append({'key': 'focus_no_matches' if organizations else 'focus',
                           'label': route['focus'], 'display': 'Не выявлено',
                           'date': row['as_of'], 'scope': row['scope']})
        for rows in check_groups.values():
            row = rows[0]
            key, outcome = row['key'], row['outcome']
            company_inn = row.get('organization_inn')
            if company_inn and company_inn not in organizations:
                for item in rows:
                    _hidden(hidden, item, 'Связь участника с организацией не подтверждена')
                continue
            if outcome == 'unknown' or outcome == 'closed' and key != 'subsidiary':
                reason = 'Статус события неизвестен' if outcome == 'unknown' else 'Завершённое событие'
                for item in rows:
                    _hidden(hidden, item, reason)
                continue
            if outcome == 'no_matches':
                display = 'Не выявлено'
            elif key == 'subsidiary':
                display = STAGES[row['stage']]
                if outcome == 'closed':
                    display += ' (событие завершено)'
            elif outcome == 'active':
                display = 'Действующее исполнительное производство' if key == 'fssp' else 'Действующая процедура банкротства'
            else:
                detail = row['detail']
                display = (str(detail) + ' ₽' if key == 'bki_overdue' else str(detail))
            if outcome in EVENT_OUTCOMES:
                display += ' · ' + row['event_id']
                if row.get('detail') is not None:
                    display += ' · ' + str(row['detail'])
            if company_inn:
                display = organizations[company_inn]['name'] + ' (' + company_inn + ') · ' + display
            checks.append({'key': key, 'label': EVENT_LABELS.get(key, route.get(key)), 'display': display,
                           'date': row['as_of'], 'scope': row['scope']})
        legacy_keys = set()
        for key, label, value, scope, day in data.get('saved_checks', {}).get(pid, []):
            if key in observed_keys or key in legacy_keys:
                continue
            legacy_keys.add(key)
            checks.append({'key': key, 'label': label or route[key], 'display': value, 'scope': scope, 'date': day})
        for day, entries in data.get('saved_books', {}).get(pid, []):
            for key in ('focus', 'kad', 'fssp'):
                if any(row.get('key') == key and (
                        row['status'] != 'confirmed' or row['id'] in suppressed or
                        row['outcome'] in {'closed', 'no_matches'}) for row in explicit):
                    continue
                if key not in legacy_keys and key not in observed_keys and key != 'focus':
                    continue
                if key == 'focus' and key in observed_keys:
                    continue
                for detail in book_details(entries, key):
                    if detail.startswith('В чек-листе по КАД') and not any(
                            r['key'] == key and re.search(r'[АA]\d+-\d+/\d{4}', r['display']) for r in checks):
                        continue
                    if key == 'focus' and 'доля ' in detail:
                        checks = [r for r in checks if r['key'] != key or r['date'] != day or
                                  not r['display'].startswith('Единственный участник')]
                    if any(r['key'] == key and detail in r['display'] for r in checks):
                        continue
                    checks.append({'key': key, 'label': route[key], 'display': detail,
                                   'scope': 'По листу участника', 'date': day})
        for key, fields in person['checks'].items():
            result_fact, scope = fields['result'], fields['scope']
            date_of_check = result_fact.get('as_of')
            label = route[key]
            path = f'/persons/{pid}/checks/{key}'
            reason = None
            if key in legacy_keys:
                continue
            if key in {'fssp', 'fedresurs', 'focus', 'extra_report'} or key in observed_keys:
                reason = 'Для инвесторского показа требуется структурированный подтверждённый результат'
            elif (result_fact['status'] != 'confirmed' or result_fact['value'] is None or
                  scope['status'] != 'confirmed' or not date_of_check or not scope['value']):
                reason = 'Результат, дата или охват проверки не подтверждены'
            if reason:
                hidden.append({'person_id': pid, 'path': path, 'reason': reason})
                continue
            count = fields.get('match_count')
            criterion = display_scope(scope, person)
            if criterion == '—':
                hidden.append({'person_id': pid, 'path': path, 'reason': 'Критерий выполненной проверки не установлен'})
                continue
            if ((count and count['status'] in {'confirmed', 'calculated'} and count['value'] == 0) or ('verified_checks' in data and
                    result_fact['value'] == 'Совпадений не найдено в указанном охвате.')):
                display = 'Не выявлено'
            elif any(part in str(result_fact['value']).casefold() for part in ('не выявлено', 'не найдено', 'совпадений нет')):
                hidden.append({'person_id': pid, 'path': path, 'reason': 'Отрицательный результат требует подтверждённого охвата и числа совпадений'})
                continue
            else:
                display = str(result_fact['value'])
            checks.append({'key': key, 'label': label, 'display': display, 'date': date_of_check, 'scope': criterion})
        printable = []
        for row in checks:
            if (row['key'] == 'extra_report' or
                    any(excluded(value) or value.strip() in {'', '-', '—', '–'} or
                        re.search(r'extra_report|дополнительный отч[её]т', value, re.I)
                        for value in (row['label'], row['display'], row['scope']) if value is not None)):
                hidden.append({'person_id': pid, 'path': '/persons/' + pid + '/checks/' + row['key'],
                               'reason': 'Для публикации требуется нейтральное описание результата и критерия'})
                continue
            printable.append(row)
        checks = printable
        positions = {key: index for index, key in enumerate(route)}
        # Related organization events follow bankruptcy and court checks;
        # additional observed measures follow the agreed route.
        positions['subsidiary'] = positions.get('kad', len(positions)) + .5
        checks.sort(key=lambda row: positions.get(aliases.get(row['key'], row['key']), len(positions)))
        people[pid] = {'organizations': list(organizations.values()), 'checks': checks}
    result['investor_view'] = {'persons': people, 'hidden': hidden}
    return result
