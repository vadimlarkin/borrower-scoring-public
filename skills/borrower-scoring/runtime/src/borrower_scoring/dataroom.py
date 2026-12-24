"""Rules and reconciliation for the investor dataroom, standard 0.7."""

from datetime import date, datetime
from html import escape
import hashlib
from http.client import HTTPException
import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, build_opener
from unicodedata import normalize
from zoneinfo import ZoneInfo

from .documents import ROOT, _Redirect, _download_url, canonical, hashes

STANDARD = '0.7 от 17.11.2026'
FOLDER = '10 Датарум для инвесторов'
FINANCE_FOLDER = '04 Финансы и расчеты'
MANIFEST = 'Манифест.md'
OPENING = 'До открытия сбора'
MAIN = 'Документы → Основные'
OTHER = 'Документы → Прочие'
ALWAYS = ('ipr', 'investment_report')
REPORTS = {'investment_report', 'financial_report', 'tranche_report'}
CONTRACTS = {'pledge', 'pledge_management', 'surety', 'construction', 'refinancing'}
RULES = {
    'ipr': ('ИПР', MAIN, OPENING),
    'pledge': ('Договор залога', MAIN, OPENING),
    'pledge_management': ('Договор управления залогом', MAIN, OPENING),
    'surety': ('Договор поручительства', MAIN, OPENING),
    'investment_report': ('Инвестиционный отчёт', OTHER, OPENING),
    'financial_report': ('Отчёт о финансовой проверке', OTHER, OPENING),
    'extract': ('Выписка ЕГРН', 'Документы объекта залога', OPENING),
    'registered_extract': ('Выписка ЕГРН с залогом', 'Документы объекта залога', 'После регистрации залога'),
    'photo': ('Фото залога', 'Карточка объекта залога', OPENING),
    'appraisal': ('Оценка обеспечения', OTHER, OPENING),
    'estimate': ('Смета', OTHER, OPENING),
    'construction': ('Договор строительного подряда', OTHER, OPENING),
    'refinancing': ('Рефинансируемый договор', OTHER, OPENING),
    'bank_balance': ('Справка об остатке долга', OTHER, OPENING),
    'tranche_report': ('Отчёт об использовании транша', 'Отчёты по траншам', 'До открытия следующего сбора'),
    'land_opinion': ('Заключение земельного юриста', OTHER, OPENING),
    'insurance': ('Страховой полис', OTHER, 'До выдачи денег'),
}
OPENING_DUE = {OPENING, RULES['tranche_report'][2]}
HASH = re.compile(r'[0-9a-f]{64}')
CADASTRE = re.compile(r'[0-9]+:[0-9]+:[0-9]+:[0-9]+')


def _name(value):
    if not isinstance(value, str) or value in ('', '.', '..') or value.strip() != value:
        raise ValueError('Нужно имя файла или папки без внешних пробелов')
    if any(c in '/\\' or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError('Недопустимое имя файла или папки')
    return value


def _local(root, relative):
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError('Укажи относительный путь к локальному файлу')
    path = Path(relative)
    if path.is_absolute() or '..' in path.parts:
        raise ValueError('Файл должен находиться внутри рабочей папки сделки')
    path = root.joinpath(path).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError('Файл должен находиться внутри рабочей папки сделки')
    return path


def _digest(value):
    if not isinstance(value, str) or not HASH.fullmatch(value):
        raise ValueError('Ожидается SHA-256 файла')
    return value


def _approval(root, deal_id, approval):
    if not approval:
        return None, 'Нет согласованного заключения по сделке целиком'
    fields = ('version', 'approved_by', 'approved_on', 'reference')
    if (approval.get('deal_id') != deal_id or approval.get('mode') != 'full'
            or any(not str(approval.get(key) or '').strip() for key in fields)):
        return None, 'Требуется согласование версии заключения по этой сделке целиком'
    try:
        date.fromisoformat(approval['approved_on'])
        if hashes(_local(root, approval['path']))['sha256'] != _digest(approval['sha256']):
            raise ValueError('Изменились байты согласованного заключения')
    except (OSError, KeyError, TypeError, ValueError):
        return None, 'Не удалось подтвердить сохранённую версию согласованного заключения'
    return approval['sha256'], None


def _expectations(applicability, financial_in_report):
    unknown = set(applicability) - (RULES.keys() - set(ALWAYS) - {'financial_report'})
    if unknown:
        raise ValueError('Неизвестный тип документа: ' + ', '.join(sorted(unknown)))
    expected = {}
    for kind in RULES:
        if kind in ALWAYS:
            expected[kind] = ['']
            continue
        if kind == 'financial_report':
            expected[kind] = {True: [], False: [''], None: None}[financial_in_report]
            continue
        subjects = applicability.get(kind)
        if subjects is not None:
            if not isinstance(subjects, list) or any(not isinstance(s, str) or not s.strip() for s in subjects):
                raise ValueError('Для применимого документа перечисли участников, объекты или транши: ' + kind)
            if len(set(subjects)) != len(subjects):
                raise ValueError('Повторяется участник, объект или транш: ' + kind)
        if kind in ('extract', 'registered_extract') and any(not CADASTRE.fullmatch(s) for s in subjects or []):
            raise ValueError('Для ЕГРН нужен кадастровый номер каждого объекта')
        expected[kind] = subjects
    if expected['registered_extract'] and expected['extract']:
        if not set(expected['registered_extract']).issubset(expected['extract']):
            raise ValueError('Выписка с залогом относится к одному из предметов залога')
    return expected


def _read_file(root, kind, subject, file, conclusion_sha, approval):
    source = _local(root, file['path'])
    digest = _digest(file['sha256'])
    if hashes(source)['sha256'] != digest:
        raise ValueError('После проверки изменились байты файла')
    if file['disclosure'] not in ('checked', 'redacted'):
        raise ValueError('Требуется проверка раскрываемой версии')
    if file['disclosure'] == 'redacted':
        if source.suffix.lower() != '.pdf' or digest == _digest(file['original_sha256']):
            raise ValueError('Требуется обработанная PDF-копия')
    if kind == 'investment_report' and (
            not conclusion_sha or file.get('conclusion_sha256') != conclusion_sha):
        raise ValueError('Инвестиционный отчёт должен отражать согласованное заключение')
    if kind == 'investment_report' and 'pdf_sha256' in approval and (
            digest != _digest(approval['pdf_sha256']) or file.get('version') != approval['version']):
        raise ValueError('Байты и версия инвестиционного отчёта должны совпадать с согласованием PDF')
    if kind in ('investment_report', 'financial_report') and source.suffix.lower() != '.pdf':
        raise ValueError('Отчёт должен быть в PDF')
    title, destination, due = RULES[kind]
    supersedes = [_name(name) for name in file.get('supersedes', [])]
    if supersedes and kind in CONTRACTS:
        raise ValueError('К подписанному договору добавляй изменения отдельным файлом')
    day = date.fromisoformat(file['document_date']).isoformat() if file.get('document_date') else None
    if kind == 'tranche_report' and not file.get('period'):
        raise ValueError('Для отчёта по траншу нужен период')
    label = file.get('label')
    # Colons in a cadastral number are replaced only in the filesystem name.
    copy_label = 'копия' if file['disclosure'] == 'redacted' else None
    parts = (title, subject, label, day, file.get('period'), file.get('version'), copy_label)
    name = _name(' - '.join(part.replace(':', '-') for part in parts if part) + source.suffix.lower())
    if name == MANIFEST:
        raise ValueError('Служебное имя файла')
    return {'name': name, 'path': file['path'], 'sha256': digest,
            'kind': kind, 'subject': subject, 'destination': destination, 'due': due,
            'title': title, 'type_1c': file.get('type_1c'), 'version': file.get('version'),
            'supersedes': supersedes}


def _photo_cadastre(subject, declared, collateral):
    if CADASTRE.fullmatch(subject):
        return subject if declared is None or declared == subject else None
    if declared is None and len(collateral) == 1:
        return next(iter(collateral))
    return declared


def _photo_subjects(subjects, collateral, provided):
    """Resolve existing display names without assuming one label equals one property."""
    coverage, invalid = set(), set()
    for subject in subjects:
        declared = provided.get(('photo', subject), {}).get('cadastral_number')
        linked = _photo_cadastre(subject, declared, collateral)
        if isinstance(linked, str) and linked in collateral:
            coverage.add(linked)
        else:
            invalid.add(subject)
    return collateral - coverage, invalid


def _documents(root, data, expected, conclusion_sha):
    provided = {}
    for item in data.get('documents', []):
        kind, subject = item['kind'], item.get('subject', '')
        if kind not in expected or subject not in (expected[kind] or []):
            raise ValueError('Файл указан без подтверждённой применимости: ' + str(kind))
        if (kind, subject) in provided:
            raise ValueError('Позиция указана дважды: ' + kind)
        provided[kind, subject] = item
    rows, files, collisions = [], {}, set()
    for kind, subjects in expected.items():
        title, destination, due = RULES[kind]
        base = {'kind': kind, 'title': title, 'destination': destination, 'due': due}
        if kind == 'extract' and not subjects:
            rows.append({**base, 'state': 'missing',
                         'problem': 'Уточнить состав недвижимости в залоге и кадастровый номер каждого объекта'})
            continue
        if subjects is None:
            rows.append({**base, 'state': 'unknown', 'problem': 'Уточнить применимость'})
            continue
        if kind == 'registered_extract' and subjects and not expected['extract']:
            rows.append({**base, 'state': 'unknown', 'problem': 'Подтвердить кадастровые номера объектов залога'})
            continue
        if kind == 'photo':
            missing, unlinked = _photo_subjects(subjects, set(expected['extract'] or ()), provided)
            for cadastral in sorted(missing):
                rows.append({**base, 'subject': cadastral, 'state': 'missing',
                             'problem': 'Добавить фото этого объекта залога'})
            for subject in sorted(unlinked):
                rows.append({**base, 'subject': subject, 'state': 'missing',
                             'problem': 'Подтвердить, к какому объекту залога относятся фото'})
            subjects = [subject for subject in subjects if subject not in unlinked]
            if not subjects and not missing and not unlinked:
                rows.append({**base, 'state': 'not_applicable'})
        elif not subjects:
            rows.append({**base, 'state': 'not_applicable'})
            continue
        for subject in subjects:
            item = provided.get((kind, subject), {})
            deferred = due not in OPENING_DUE and item.get('not_due') is True
            row = {**base, 'subject': subject, 'names': [], 'problem': item.get('problem', ''),
                   'not_due': deferred}
            candidates = item.get('files', [])
            if kind in REPORTS and len(candidates) > 1:
                row['problem'] = 'Определить текущую версию отчёта'
                candidates = []
            for file in candidates:
                try:
                    entry = _read_file(root, kind, subject, file, conclusion_sha, data.get('approval') or {})
                except (OSError, KeyError, TypeError, ValueError) as error:
                    message = str(error) if type(error) is ValueError else 'Проверить локальный файл и запись о нём'
                    row['problem'] = '. '.join(filter(None, (row['problem'], message)))
                    continue
                name = entry['name']
                prior = files.setdefault(name, entry)
                if entry != {**prior, 'path': entry['path']}:
                    collisions.add(name)
                if name not in row['names']:
                    row['names'].append(name)
            if not row['names'] and not row['problem']:
                row['problem'] = 'Получить готовый документ'
            rows.append(row)
    for name in collisions:
        files.pop(name)
    for row in rows:
        duplicated = collisions.intersection(row.get('names', []))
        if duplicated:
            action = 'Сверить версии файлов с одинаковым именем: ' + ', '.join(sorted(duplicated))
            row['problem'] = '. '.join(filter(None, (row['problem'], action)))
    return rows, files


def _remote(data):
    path = canonical(data['loan_folder'])
    relative = path.removeprefix(ROOT).split('/')
    if len(relative) != 2 or relative[0] != 'Займы':
        raise ValueError('Нужна конкретная папка в разделе «Займы» общего Диска')
    remote = data['remote']
    if remote.get('complete') is not True or canonical(remote['path']) != path + '/' + FOLDER:
        raise ValueError('Нужен полный список фактических файлов папки датарума данной сделки')
    files = {_name(name): _digest(sha) for name, sha in remote['files'].items() if name != MANIFEST}
    return files, [_name(name) for name in remote.get('other_entries', [])]


def reconcile(root, data, previous=None, now=None):
    """Plan changes and render a manifest from a complete, verified Drive snapshot."""
    root = root.resolve()
    deal_id = _name(data['deal_id'])
    prior = previous or {}
    if prior and (prior['deal_id'] != deal_id or canonical(prior['loan_folder']) != canonical(data['loan_folder'])):
        raise ValueError('Предыдущая сверка относится к другой сделке или папке')
    remote, unknown_entries = _remote(data)
    conclusion_sha, approval_problem = _approval(root, deal_id, data.get('approval'))
    in_report = data.get('financial_in_report')
    if in_report is not None and type(in_report) is not bool:
        raise ValueError('Укажи, вошёл ли финансовый анализ в инвестиционный отчёт')
    expected = _expectations(data.get('applicability', {}), in_report)
    rows, files = _documents(root, data, expected, conclusion_sha)
    old_files = prior.get('files', {})
    uploads, present, problems, archives = [], {}, [], []
    if approval_problem:
        problems.append(approval_problem)
    conflicts = data.get('conflicts', [])
    problems.extend(conflicts)
    problems.extend(data.get('operation_failures', []))
    problems.extend(data.get('opening_gaps', []))
    for kind, description in (
        ('construction', 'Подтвердить состояние эскроу или документированный порядок его наполнения'),
        ('refinancing', 'Подтвердить сумму погашения и состояние либо порядок освобождения залога'),
    ):
        if expected[kind] and not str(data.get('internal_confirmations', {}).get(kind) or '').strip():
            problems.append(description)

    for name, entry in files.items():
        if name in unknown_entries:
            continue
        if name not in remote:
            uploads.append(entry)
        elif remote[name] == entry['sha256']:
            present[name] = entry
        else:
            problems.append('Сверить файл с таким же именем на Диске: ' + name)
    replacements = {(entry['kind'], entry['subject']) for entry in present.values()
                    if entry['kind'] in REPORTS}
    if in_report is True and ('investment_report', '') in replacements:
        replacements.add(('financial_report', ''))
    superseded = {name: (entry['kind'], entry['subject']) for entry in present.values()
                  for name in entry['supersedes']}
    # A new report is uploaded and verified before its managed predecessor is archived.
    for name, sha in remote.items():
        if name in files:
            continue
        old = old_files.get(name, {})
        kind, subject = old.get('kind'), old.get('subject')
        if (old.get('sha256') == sha
                and ((kind, subject) in replacements or superseded.get(name) == (kind, subject))):
            archives.append({'name': name, 'sha256': sha})
        else:
            problems.append('Сверить лишний или ранее изменённый файл: ' + name)
    problems.extend('Проверить посторонний элемент: ' + name for name in unknown_entries)

    for row in rows:
        if 'state' not in row:
            row['state'] = 'missing'
            if row['names'] and all(name in present for name in row['names']) and not row['problem']:
                row['state'] = 'ready'
            elif row['names'] and not row['problem']:
                row['problem'] = 'Сверить наличие и контрольную сумму на Диске'
            elif not row['names'] and row['not_due']:
                row['state'] = 'deferred'
    if conflicts:
        # Preserve the agreed report while the person responsible resolves the conflict.
        withheld = {'investment_report', 'financial_report'}
        uploads = [entry for entry in uploads if entry['kind'] not in withheld]
        archives = [entry for entry in archives if old_files[entry['name']]['kind'] not in withheld]
        for row in rows:
            if row['kind'] in withheld and row['state'] in ('ready', 'missing'):
                row['state'] = 'held'
                row['problem'] = 'Разрешить расхождение с согласованным заключением'
    else:
        withheld = set()
    opening_incomplete = any(row['due'] in OPENING_DUE and row['state'] in ('unknown', 'missing') for row in rows)
    ready = not problems and not opening_incomplete and not uploads and not archives
    inventory = {name: {key: entry[key] for key in ('sha256', 'kind', 'subject')}
                 for name, entry in present.items()}
    inventory.update({name: old for name, old in old_files.items()
                      if name not in files and remote.get(name) == old['sha256']})
    stamp = (now or datetime.now(ZoneInfo('Europe/Moscow'))).isoformat(timespec='seconds')
    pending = bool(uploads or archives or data.get('operation_failures'))
    changed = ({name: entry['sha256'] for name, entry in inventory.items()}
               != {name: entry['sha256'] for name, entry in old_files.items()})
    receipt = {'deal_id': deal_id, 'loan_folder': canonical(data['loan_folder']),
               'checked_at': prior.get('checked_at') if pending else stamp,
               'changed_at': stamp if changed else prior.get('changed_at'), 'files': inventory}
    loadable = [entry for entry in present.values() if entry['kind'] not in withheld]
    return {'ready': ready, 'uploads': uploads, 'archives': archives, 'receipt': receipt,
            'rows': rows, 'loadable': loadable, 'problems': problems}


def render_manifest(result):
    def cell(value):
        return escape(str(value or '—').replace('\n', ' '), quote=False).replace('|', '&#124;').replace(
            '[', '&#91;').replace(']', '&#93;').replace('`', '&#96;').replace('*', '&#42;').replace('_', '&#95;')

    receipt = result['receipt']
    status = 'Готов к загрузке' if result['ready'] else 'Комплект пополняется'
    lines = ['# Датарум для инвесторов', '', f'Сделка {cell(receipt["deal_id"])}',
             f'Стандарт {STANDARD}', f'Статус **{status}**',
             f'Последняя успешная сверка {cell(receipt["checked_at"])}',
             f'Последнее изменение комплекта {cell(receipt["changed_at"])}', '',
             'Служебный манифест для сборщика. Для загрузки используй файлы из таблицы.',
             'Загрузку через 1С и доступ инвестора проверяет сборщик.', '',
             '## Файлы для загрузки через 1С', '',
             '| Файл | Куда разместить | Участник, объект или транш | Вид документа | Тип в 1С | Срок | Версия |',
             '| --- | --- | --- | --- | --- | --- | --- |']
    for entry in result['loadable']:
        fields = ('name', 'destination', 'subject', 'title', 'type_1c', 'due', 'version')
        values = {**entry, 'type_1c': entry['type_1c'] or 'Выбрать из справочника'}
        lines.append('| ' + ' | '.join(cell(values[field]) for field in fields) + ' |')
    if not result['loadable']:
        lines.extend(('', 'Пока нет сверенных файлов для загрузки.'))
    lines.extend(('', '## Комплектность', '', '| Документ | Участник, объект или транш | Срок | Статус | Действие |',
                  '| --- | --- | --- | --- | --- |'))
    statuses = {'unknown': 'Уточнить', 'not_applicable': 'Не применяется',
                'ready': 'Готов', 'missing': 'Недостаёт', 'held': 'На уточнении',
                'deferred': 'Срок ещё не наступил'}
    for row in result['rows']:
        fields = (row['title'], row.get('subject'), row['due'], statuses[row['state']], row.get('problem'))
        lines.append('| ' + ' | '.join(cell(field) for field in fields) + ' |')
    if result['problems']:
        lines.extend(('', '## Вопросы и расхождения', ''))
        lines.extend('- ' + cell(problem) for problem in result['problems'])
    return '\n'.join(lines) + '\n'


def _snapshot_files(files):
    verified = {_name(name): _digest(digest) for name, digest in files.items()}
    if len({normalize('NFC', name.casefold()) for name in verified}) != len(verified):
        raise ValueError('В перечислении папки повторяются имена файлов')
    return verified


def _handoff_duplicates(loadable, data):
    by_sha = {}
    for entry in loadable:
        by_sha.setdefault(entry['sha256'], []).append(entry)
    declared = {row.get('subject', ''): row.get('cadastral_number')
                for row in data.get('documents', []) if row['kind'] == 'photo'}
    collateral = set(data.get('applicability', {}).get('extract') or ())
    duplicates, warnings = [], []
    for entries in by_sha.values():
        if len(entries) < 2:
            continue
        names = [entry['name'] for entry in entries]
        cadastres = {_photo_cadastre(entry['subject'], declared.get(entry['subject']), collateral)
                     for entry in entries if entry['kind'] == 'photo'}
        if len(cadastres & collateral) == len(entries):
            warnings.append({'message': 'Сверь одинаковое фото в карточках разных объектов', 'files': names})
        else:
            duplicates.extend(names)
    return duplicates, warnings


def _closure_status(deal_id, closure):
    if closure is None:
        return 'not_requested'
    request = closure.get('request') or {}
    identity = ('deal_id', 'issue', 'assignee_id')
    if (any(not isinstance(request.get(key), str) or not request[key].strip()
            for key in (*identity, 'comment'))
            or request['deal_id'] != deal_id or request['issue'] == deal_id):
        return 'unverified'
    observed = closure.get('observed')
    if (not observed or any(observed.get(key) != request[key] for key in identity)
            or observed.get('status') != 'closed' or observed.get('comments_complete') is not True):
        return 'unverified'
    comments = observed['comments']
    ids = {_name(comment['id']) for comment in comments}
    matches = [comment for comment in comments if comment['text'] == request['comment']]
    if len(ids) != len(comments) or len(matches) != 1:
        return 'unverified'
    return 'verified'


def verify_handoff(root, data, receipt, manifest, approved_pdf_sha256):
    """Verify local artifacts against independently read approval and service snapshots."""
    stamp = datetime.fromisoformat(receipt['checked_at'])
    if stamp.utcoffset() is None:
        raise ValueError('Дата успешной сверки должна содержать часовой пояс')
    result = reconcile(root, data, receipt, stamp)
    deal_id = result['receipt']['deal_id']
    approved_pdf_sha256 = _digest(approved_pdf_sha256)
    handoff = data['handoff']
    remote = _snapshot_files(data['remote']['files'])
    files = {entry['name']: entry['sha256'] for entry in result['loadable']}
    reports = [entry for entry in result['loadable'] if entry['kind'] == 'investment_report']
    candidates = [_digest(file['sha256']) for row in data.get('documents', [])
                  for file in row.get('files', [])]
    duplicates, warnings = _handoff_duplicates(result['loadable'], data)
    manifest_digest = hashlib.sha256(manifest).hexdigest()

    finance = handoff['finance']
    finance_files = _snapshot_files(finance['files'])
    finance_name = _name(finance['name'])
    approval = data.get('approval') or {}
    recorded_pdf = approval.get('pdf_sha256')
    if 'pdf_sha256' not in approval and Path(approval.get('path') or '').suffix.lower() == '.pdf':
        recorded_pdf = approval.get('sha256')
    checks = {
        'approved_pdf': (recorded_pdf == approved_pdf_sha256
                         and len(reports) == 1 and reports[0]['sha256'] == approved_pdf_sha256
                         and reports[0]['version'] == approval.get('version')),
        'finance_copy': (finance.get('complete') is True
                         and canonical(finance['path']) == result['receipt']['loan_folder'] + '/' + FINANCE_FOLDER
                         and finance_name.lower().endswith('.pdf')
                         and finance_files.get(finance_name) == approved_pdf_sha256
                         and list(finance_files.values()).count(approved_pdf_sha256) == 1),
        'dataroom_files': ({name: digest for name, digest in remote.items() if name != MANIFEST} == files
                           and set(candidates) == set(files.values())
                           and not data['remote'].get('other_entries')
                           and not data.get('operation_failures')
                           and not result['uploads'] and not result['archives']),
        'unique_files': (len(candidates) == len(files) and not duplicates),
        'receipt': (receipt == result['receipt']),
        'manifest': (manifest == render_manifest(result).encode('utf-8')
                     and remote.get(MANIFEST) == manifest_digest),
    }
    return {
        'deal_id': deal_id,
        'package_status': 'ready' if result['ready'] and checks['unique_files'] and not warnings else 'incomplete',
        'handoff_status': 'verified' if all(checks.values()) else 'unverified',
        'closure_status': _closure_status(deal_id, handoff.get('closure')),
        'checks': checks,
        'duplicate_files': duplicates,
        'warnings': warnings,
    }


def verify_arguments(parser):
    parser.add_argument('--deal-work-dir', required=True, type=Path)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--receipt', required=True, type=Path)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--approved-pdf-sha256', required=True)
    return parser


def _json_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Повторяется ключ в записи сверки')
        result[key] = value
    return result


def verify(args):
    try:
        data, receipt = (json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_json_without_duplicates)
                         for path in (args.input, args.receipt))
        result = verify_handoff(args.deal_work_dir, data, receipt, args.manifest.read_bytes(),
                                args.approved_pdf_sha256)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['handoff_status'] == 'verified' and result['closure_status'] != 'unverified' else 2
    except (AttributeError, OSError, KeyError, TypeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2


def arguments(parser):
    parser.add_argument('--deal-work-dir', required=True, type=Path)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--previous', type=Path)
    parser.add_argument('--manifest', type=Path, help='Локальный манифест по результату сверки')
    return parser


def run(args):
    try:
        with args.input.open(encoding='utf-8') as stream:
            data = json.load(stream)
        previous = None
        if args.previous:
            with args.previous.open(encoding='utf-8') as stream:
                previous = json.load(stream)
        result = reconcile(args.deal_work_dir, data, previous)
        if args.manifest:
            args.manifest.write_text(render_manifest(result), encoding='utf-8')
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2


def upload_arguments(parser):
    parser.add_argument('--file', required=True, type=Path)
    parser.add_argument('--sha256', required=True)
    return parser


def upload(args):
    # The short-lived, pre-authorized PUT URL is supplied on stdin.
    # Never include the URL or the transfer error body in output.
    try:
        target = sys.stdin.readline().strip()
        _download_url(target)
        digest = _digest(args.sha256)
        with args.file.open('rb') as source, tempfile.TemporaryFile() as body:
            content = hashlib.sha256()
            size = 0
            for block in iter(lambda: source.read(1024 * 1024), b''):
                body.write(block)
                content.update(block)
                size += len(block)
            if content.hexdigest() != digest:
                raise ValueError('Файл изменился после сверки')
            body.seek(0)
            request = Request(target, data=body, method='PUT', headers={'Content-Length': str(size), 'Content-Type': 'application/octet-stream'})
            with build_opener(_Redirect()).open(request, timeout=60) as response:
                if response.status not in (200, 201, 202, 204):
                    raise ValueError('Не подтверждена загрузка')
    except HTTPError as error:
        error.close()
        print(f'Диск вернул HTTP {error.code}. Сверь удалённый файл перед повтором.', file=sys.stderr)
        return 2
    except (HTTPException, OSError, ValueError):
        print('Передача не подтверждена. Сверь локальный файл, ссылку PUT и состояние Диска.', file=sys.stderr)
        return 2
    return 0
