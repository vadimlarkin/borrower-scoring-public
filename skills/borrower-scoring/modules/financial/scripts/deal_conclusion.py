#!/usr/bin/env python3
"""Prepare and check local drafts from a saved corporate deal conclusion."""
from argparse import ArgumentParser
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from run_local_analysis import decode_json, encode, write_json
from check_terminology import check_file

SKILL = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(SKILL / 'scripts'))
sys.path.insert(0, str(SKILL / 'runtime/src'))

from borrower_scoring.request_review import digest, text, timestamp
from borrower_scoring.workflow import Workflow
from render_report import render

VERSION = 'deal-conclusion-1.0'
MATERIALS = ('report.pdf', 'borrower-request.md', 'tracker-resolution.md')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return decode_json(path.read_text(encoding='utf-8-sig'))


def sha(raw):
    return sha256(raw).hexdigest()


def version_id(value):
    require(isinstance(value, str) and re.fullmatch(r'v[1-9][0-9]{0,5}', value),
            'Версия заключения: нужен идентификатор v1, v2 и далее')
    return value


def checked(root, relative, expected):
    path = root / relative
    require(Path(relative).as_posix() == relative and '..' not in Path(relative).parts
            and not Path(relative).is_absolute() and path.resolve() == path,
            'Некорректный путь сохранённого материала: ' + relative)
    raw = path.read_bytes()
    require(sha(raw) == expected, 'Нарушен SHA-256 сохранённого материала: ' + relative)
    return raw


def format_period(period):
    return '–'.join(date.fromisoformat(period[key]).strftime('%d.%m.%Y') for key in ('start', 'end'))


def millions(value):
    amount = Decimal(value) / 1_000_000
    scale = max(1, -amount.normalize().as_tuple().exponent)
    return format(amount, f'.{scale}f').replace('.', ',') + ' млн ₽'


def stage(finance, name):
    return read_json(finance / 'stages' / (name + '.json'))


def stage_bundle(source, destination, expected):
    raw = checked(source, 'manifest.json', expected)
    manifest = decode_json(raw.decode())
    require(manifest.get('conclusion_draft') is True and manifest.get('mode') == 'corporate'
            and manifest.get('pdf') is None,
            'Для заключения нужен отдельный финансовый запуск conclusion_draft')
    for name, checksum in manifest['artifacts'].items():
        data = checked(source, name, checksum)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (destination / 'manifest.json').write_bytes(raw)
    return manifest


def follow_up(work, manifest, folder):
    workflow = Workflow(work)
    with workflow._locked():
        result = workflow._report(workflow._load())
        plan, summary = result['plan'], result['follow_up']
        borrower = manifest['borrower']
        parties = [p for p in plan['participants'] if any(
            role.casefold().replace('ё', 'е') in {'borrower', 'заемщик'} for role in p['roles'])]
        require(plan['deal_id'] == manifest['case_id'] and plan['mode'] in {'financial', 'full'}
                and len(parties) == 1 and parties[0]['kind'] == 'legal'
                and parties[0]['inn'] == borrower['inn'] and parties[0]['name'] == borrower['name'],
                'Дозапрос относится к другой сделке, режиму или заёмщику')
        require(summary['status'] == 'reviewed' and summary['minimum'],
                'Нужна действующая сверка общего дозапроса и минимума документов')
        targets = {}
        for document in summary['review']['documents']:
            snapshot = Path(document['snapshot'])
            raw = checked(snapshot.parent.resolve(), snapshot.name, document['sha256'])
            relative = 'reviewed-materials/' + snapshot.name
            target = folder / relative
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(raw)
            targets[document['sha256']] = relative
        by_kind = {}
        for row in summary['minimum']['checks']:
            by_kind.setdefault(row['requirement'], []).append(row)
        return {'plan': plan, 'review': summary['review'], 'items': summary['items'],
                'decisions': summary['decisions'], 'minimum': by_kind, 'snapshots': targets,
                'tracker_issue': summary['minimum']['tracker_issue']}


def component(flow, key, span):
    bounds = flow['period']
    require(bounds['start'] <= span['start'] <= span['end'] <= bounds['end'],
            'Период сверки платежей выходит за пределы регистра')
    ids = set(flow['components'][key]['operation_ids'])
    rows = [row for row in flow['operations']
            if row['id'] in ids and span['start'] <= row['date'] <= span['end']]
    return {'value': str(sum((Decimal(row['debit']) for row in rows), Decimal('0.00'))),
            'sources': sorted({row['source'] for row in rows} or {s['id'] for s in flow['sources']}),
            'operation_ids': sorted(row['id'] for row in rows)}


def payments(finance, intake, config, reviewed, versions):
    from calculate_cashflow import calculate

    ledger = stage(finance, 'account_51')
    reference = ledger['input_snapshot']
    raw = checked(finance, reference['path'], reference['sha256'])
    require(ledger == {**calculate(decode_json(raw.decode('utf-8-sig'))), 'input_snapshot': reference},
            'Суммы по счёту 51 расходятся с повторным расчётом')
    span = ledger['period']
    keys = ('principal_paid', 'interest_paid')
    accounting = {key: component(ledger, key, span) for key in keys}
    target = intake.get('bank_target', {})
    bank_docs = (target.get('all_accounts_confirmed') is True and bool(intake['bank_accounts'])
                 and not any(row['missing_periods'] for row in intake['bank_accounts']))
    checks = reviewed['minimum']['bank_statements'] + reviewed['minimum']['bank_accounts']
    if not bank_docs:
        require(not config, 'Сверку перевода можно принять после проверки банковского охвата')
        require(any(row['status'] != 'received' for row in checks),
                'Общий дозапрос подтверждает комплект, но банковский охват не проверен')
        return {'basis': 'account_51', 'period': span, 'facts': accounting,
                'bank_status': 'open', 'document_coverage': target}

    require(all(row['status'] == 'received' for row in checks),
            'Сначала обновите общий дозапрос по полученным выпискам и перечню счетов')
    account_proof = {versions[ref] for ref in target['sources']}
    statement_proof = {versions[ref] for row in intake['bank_accounts']
                       for period in row['periods'] for ref in period['sources']}
    for kind, required in (('bank_accounts', account_proof), ('bank_statements', statement_proof)):
        reviewed_hashes = {ref for row in reviewed['minimum'][kind] for ref in row['basis']}
        require(required <= reviewed_hashes, 'Банковский комплект и общий дозапрос ссылаются на разные документы')
    flow = stage(finance, 'cashflow')
    require(flow['complete'] is True, 'Нужен полный сверенный банковский регистр для смены основания сумм')
    by_account = {row['account']: row['periods'] for row in intake['bank_accounts']}
    for row in flow['operations']:
        require(any(row['source'] in period['sources'] and period['start'] <= row['date'] <= period['end']
                    for period in by_account[row['account']]),
                'Операция банковского регистра не связана с выпиской этого счёта и периода')
    pairs = {}
    if config:
        pairs = {item['pair_id']: item for item in stage(finance, 'transfers')['confirmed_pairs']}
    accounting_rows = {row['id']: row for row in ledger['operations']}
    banking_rows = {row['id']: row for row in flow['operations']}
    matches = []
    used_pairs = set()
    used_accounting = set()
    for item in config:
        require(isinstance(item, dict) and set(item) == {'account_51_id', 'pair_id', 'reason'},
                'Сверка счёта 51: нужны account_51_id, pair_id и reason')
        uid, pair_id = item['account_51_id'], item['pair_id']
        require(uid in accounting['principal_paid']['operation_ids'] and uid not in used_accounting
                and pair_id in pairs and pair_id not in used_pairs,
                'Нужны отдельное погашение по счёту 51 и принятая пара своих переводов')
        row, pair = accounting_rows[uid], pairs[pair_id]
        bank = next(bank_row for bank_row in (banking_rows[k] for k in pair['operation_ids'])
                    if Decimal(bank_row['debit']) > 0)
        require(bank['date'] == row['date'] and Decimal(bank['debit']) == Decimal(row['debit']),
                'Сумма или дата перевода расходится со списанием по счёту 51')
        require(bank['account'] == row['account'],
                'Счёт списания банковского перевода расходится со счётом строки 51')
        used_accounting.add(uid)
        used_pairs.add(pair_id)
        matches.append({**item, 'reason': text(item['reason'], 'Основание сверки'),
                        'amount': row['debit'], 'account_51_source': row['source'], 'pair': pair})
    bank_facts = {key: component(flow, key, span) for key in keys}
    differences = {key: str(Decimal(accounting[key]['value']) - Decimal(bank_facts[key]['value']))
                   for key in keys}
    explained = sum((Decimal(item['amount']) for item in matches), Decimal('0.00'))
    require(not matches or Decimal(differences['principal_paid']) == explained,
            'Связанные переводы не объясняют разницу в погашениях; сохраните отдельную сверку расхождений')
    return {'basis': 'bank', 'period': span, 'facts': bank_facts, 'accounting': accounting,
            'differences': differences, 'reconciled_transfers': matches,
            'bank_status': 'received', 'document_coverage': target}


def debt_risk(register, selected, approval, sources):
    require(isinstance(selected, dict) and set(selected) == {'creditor', 'contracts', 'competition'},
            'Риск: нужны кредитор, договоры и основание риска конкурирующих выплат')
    creditor = selected['creditor']
    require(isinstance(creditor, dict) and set(creditor) == {'id', 'name', 'related', 'controller', 'reason', 'sources'},
            'Кредитор: нужны идентификатор, имя, связанность, контроль, основание и источники')
    competition = selected['competition']
    require(isinstance(competition, dict) and set(competition) == {'status', 'reason', 'sources'}
            and competition['status'] in {'confirmed', 'unknown'},
            'Укажите подтверждённый или открытый риск конкурирующих выплат')
    for item in (creditor, competition):
        text(item['reason'], 'Основание')
        refs = item['sources']
        require(isinstance(refs, list) and bool(refs) and len(set(refs)) == len(refs)
                and set(refs) <= set(sources), 'Нужны сохранённые источники основания')
    text(creditor['id'], 'ID кредитора')
    text(creditor['name'], 'Имя кредитора')
    require(creditor['related'] in ('confirmed', 'unknown') and creditor['controller'] in ('confirmed', 'unknown')
            and (creditor['controller'] != 'confirmed' or creditor['related'] == 'confirmed'),
            'Проверьте связанность и роль контролирующего кредитора')
    contracts = {item['id']: item for item in register['contracts']}
    selected_ids = selected['contracts']
    require(isinstance(selected_ids, list) and bool(selected_ids) and len(set(selected_ids)) == len(selected_ids)
            and set(selected_ids) <= set(contracts), 'Выберите уникальные договоры из реестра')
    rows = [contracts[key]['accepted'] for key in selected_ids]
    require(all(row and row['creditor_id'] == creditor['id'] and row['subject_id'] == register['borrower_id']
                and row['role'] == 'borrower' and row['status'] == 'active'
                and row['amounts'].get('principal') is not None
                and not contracts[row['contract_id']]['issues'] for row in rows),
            'Выбранные договоры требуют подтверждённых остатков выбранного кредитора')
    balances = {row['as_of'] for row in rows}
    require(len(balances) == 1, 'Сумма основного долга требует одного среза по выбранным договорам')
    total = str(sum((Decimal(row['amounts']['principal']) for row in rows), Decimal('0.00')))
    refs = set(creditor['sources']) | set(competition['sources']) | {ref for row in rows for ref in row['sources']}
    context = {'risk': selected, 'rows': rows, 'source_versions': {ref: sources[ref] for ref in sorted(refs)}}
    context_hash = digest(context)
    eligible = creditor['related'] == 'confirmed' and competition['status'] == 'confirmed'
    result = {'context': context, 'context_sha256': context_hash, 'principal': total,
              'balance_date': balances.pop(), 'proposed_priority': eligible,
              'proposed_guaranty': eligible and creditor['controller'] == 'confirmed',
              'approval': None, 'signing_status': 'pending', 'condition': None}
    if approval is not None:
        require(isinstance(approval, dict) and set(approval) == {'id', 'actor', 'at', 'reason', 'guaranty'}
                and eligible and type(approval['guaranty']) is bool
                and (not approval['guaranty'] or result['proposed_guaranty']),
                'Согласованное условие требует подтверждённой связанности, риска и роли поручителя')
        for key in ('id', 'actor', 'reason'):
            text(approval[key], key)
        timestamp(approval['at'])
        name = creditor['name']
        instrument = (f'один договор личного поручительства ({name}) с условием об очередности платежей'
                      if approval['guaranty'] else 'соглашение об очередности платежей')
        result['condition'] = (
            f'До выдачи требуется {instrument}. Выплаты связанному кредитору ({name}) '
            f'по указанным договорам, включая {millions(total)} основного долга и проценты, '
            'производятся только после полного расчёта по новому займу.'
        )
        result['approval'] = approval
        result['priority_parties'] = ['заёмщик', name, 'кредиторы по новому займу']
    return result


def credit_status(intake, reviewed, versions):
    credit = intake['credit']
    require('okb_report' in credit, 'Повторите финансовый запуск со сверкой отчёта ОКБ')
    issues = [item for item in intake['blockers'] if item['code'] != 'bank_missing']
    checks = reviewed['minimum']['credit_reports']
    open_ = bool(issues)
    require(open_ == any(check['status'] != 'received' for check in checks),
            'Статус отчёта ОКБ в общем дозапросе расходится с финансовым комплектом')
    ids = {uid for check in checks for uid in check['gap_ids']}
    actions = [item for item in reviewed['items'] if item['id'] in ids]
    require((not open_ or actions) and all(
        item['owner'] in {'employee', 'agent'} and item['kind'] == 'financial_bki' for item in actions),
            'ВБетон проверяет отчёт ОКБ')
    if not open_:
        okb = credit['okb_report']
        accepted = {versions[source] for source in okb['sources']}
        metadata = {key: okb[key] for key in ('subject_inn', 'issued_on', 'status')}
        metadata.update(bureau='ОКБ', assessed_on=intake['assessment_date'])
        require(any(accepted <= set(check['basis']) and check['okb'] == metadata for check in checks),
                'Финансовый запуск и общий дозапрос ссылаются на разные отчёты ОКБ')
    return {'status': 'open' if open_ else 'documented', 'issues': issues,
            'credit_review': credit, 'actions': actions}


def revenue(finance, period):
    receipt = stage(finance, 'statement_facts')
    form = next((row for row in receipt['inputs']['profit_forms']
                 if (row['period_start'], row['period_end']) == (period['start'], period['end'])), None)
    require(form is not None, 'Для периода счёта 51 нужен сопоставимый ОФР')
    value = receipt['by_date'][period['end']]['revenue']
    require(value['value'] is not None, 'Нужна строка 2110 ОФР за сопоставимый период')
    return {'fact': value, 'period': period, 'provenance': receipt['sources'][form['source']]}


def source_versions(manifest, register):
    case_root = Path(manifest['inputs'][0]['path']).parent
    hashes = {row['path']: row['sha256'] for row in manifest['inputs']}
    case_versions = {source['id']: hashes[str((case_root / source['file']).resolve())]
                     for source in manifest['financial_intake']['sources']}
    versions = dict(register['source_versions'])
    for ref, checksum in case_versions.items():
        require(ref not in versions or versions[ref] == checksum, 'У сохранённого источника разные версии')
        versions[ref] = checksum
    return versions


def lines(data):
    period = format_period(data['payments']['period'])
    amount = data['payments']['facts']
    bank = data['payments']['basis'] == 'bank'
    origin = 'По банковским выпискам' if bank else 'По карточке счёта 51'
    results = (f'За {period} выручка по ОФР (строка 2110) составила {millions(data["revenue"]["fact"]["value"])}. '
               f'{origin} на погашение основного долга списано {millions(amount["principal_paid"]["value"])}, '
               f'на проценты — {millions(amount["interest_paid"]["value"])}.')
    qualifications = {}
    reconciled = None
    if bank:
        matches = data['payments']['reconciled_transfers']
        if matches:
            excluded = sum((Decimal(row['amount']) for row in matches), Decimal('0.00'))
            transfers = 'исключён перевод' if len(matches) == 1 else 'исключены переводы'
            reconciled = f'При сверке {transfers} между своими счетами на {millions(excluded)}.'
    else:
        qualifications['bank_coverage'] = 'Банковские выписки по всем счетам за запрошенный период не получены полностью.'
    if data['bki']['status'] == 'open':
        qualifications['bki'] = ('Проверка актуального отчёта ОКБ не завершена.'
                                 if 'okb_report' in data['bki']['credit_review']
                                 else 'Результат и охват проверки БКИ документально не подтверждены.')
    return results, reconciled, qualifications


def report_and_drafts(data, finance, output):
    raw = read_json(finance / 'unified-input.json')
    require(raw['mode'] == 'financial' and raw['subject'] == data['borrower']['name']
            and raw['as_of'] == data['assessment_date'], 'Нужна финансовая форма выбранного заёмщика на дату анализа')
    results, reconciled, qualifications = lines(data)
    risk = data['risk']
    condition = risk['condition']
    header = f'Заключение {data["case_id"]}, {data["assessment_date"]}, {data["version"]}'
    raw['report_id'] = data['report_id']
    raw['generated_at'] = data['generated_at']
    summary = [results]
    if condition:
        summary.insert(0, condition)
    if reconciled:
        summary.append(reconciled)
    summary.extend(message for code, message in qualifications.items() if code in data['show_in_pdf'])
    require(not raw.get('requested_qualifications'),
            'Для одного листа А4 укажите конкретные оговорки в show_in_pdf')
    field = raw['sections']['financial']['fields']
    refs = {source['id'] for source in raw['sources']}
    linked = {'FIN-' + source for source in data['revenue']['fact']['sources']}
    linked.update('FIN-' + source for fact in data['payments']['facts'].values() for source in fact['sources'])
    if condition:
        linked.update('FIN-' + key for key in risk['context']['source_versions'])
    require(linked <= refs, 'Происхождение вывода не связано с сохранённой финансовой формой')
    field['summary'] = {'value': ' '.join(summary), 'sources': sorted(linked), 'status': 'calculated',
                        'derivation': 'Заключение ' + data['version'] + ' по сохранённым этапам и решению сотрудника'}
    write_json(output / 'report-input.json', raw)
    rendered = render(raw, output / 'report.pdf', base_dir=finance, _conclusion_draft=True)
    require(rendered['pages'] == 1, 'Заключение требует один финансовый лист А4')

    draft = ['# Дозапрос заёмщику', '', header, '']
    requests = [item['action'] for item in data['follow_up']['items']
                if item['owner'] == 'borrower' and item['kind'] != 'financial_bki'
                and not item['request_suppressed']]
    draft += [f'- {request}' for request in requests] or ['Открытых запросов заёмщику нет.']
    (output / 'borrower-request.md').write_text('\n'.join(draft) + '\n', encoding='utf-8')

    tracker = ['# Проект резолюции для Трекера', '', header, '']
    issue = data['follow_up']['tracker_issue']
    if issue:
        tracker += [f'Рабочая задача {issue}', '']
    tracker += ['Финансовый отчёт подготовлен по сохранённым документам. ' + results, '']
    if reconciled:
        tracker += [reconciled]
    tracker += list(qualifications.values()) + ['']
    if condition:
        borrower, creditor, lenders = risk['priority_parties']
        tracker += [condition, f'В условии об очередности участвуют {borrower}, {creditor} и {lenders}.',
                    'Подписание, срок действия и охват условия предстоит подтвердить. Остатки и фактический календарь сохранены.', '']
        if risk['approval']['guaranty']:
            tracker += ['Поручительство даёт кредиторам дополнительное требование при неисполнении обязательств заёмщиком.', '']
    else:
        evidence = risk['context']['risk']
        if risk['proposed_priority']:
            tracker += [f'Предлагается согласовать приоритет нового займа перед выплатами кредитору ({evidence["creditor"]["name"]}) '
                        f'по выбранным договорам с основным долгом {millions(risk["principal"])} и процентами.', '']
        if evidence['creditor']['related'] == 'unknown':
            tracker += ['Требуется подтвердить связанность кредитора.', '']
        if evidence['competition']['status'] == 'unknown':
            tracker += ['Требуется проверить, могут ли выплаты кредитору совпасть с платежами по новому займу.', '']
    if risk['proposed_guaranty'] and not (risk['approval'] or {}).get('guaranty'):
        tracker += ['Предлагается рассмотреть личное поручительство контролирующего кредитора.', '']
    credit_label = 'Проверка ОКБ. ' if 'okb_report' in data['bki']['credit_review'] else 'Внутренняя проверка БКИ. '
    for item in data['bki']['actions']:
        tracker += [credit_label + item['action']]
    tracker += ['', f'PDF выбранной версии — [финансовый отчёт {data["version"]}](report.pdf).',
                'Полнота финансовых данных — ' + ('ограничена.' if data['data_status'] == 'limited' else 'подтверждена в выбранном объёме.'),
                'Статус передачи — черновик.']
    (output / 'tracker-resolution.md').write_text('\n'.join(tracker) + '\n', encoding='utf-8')
    for name in (*MATERIALS, 'report-input.json'):
        check_file(output / name)


def package_hashes(folder):
    return {path.relative_to(folder).as_posix(): sha(path.read_bytes())
            for path in sorted(folder.rglob('*')) if path.is_file() and path != folder / 'conclusion.json'}


def load_version(folder, expected):
    manifest = decode_json(checked(folder, 'conclusion.json', expected).decode())
    data = manifest['conclusion']
    require(manifest['schema_version'] == VERSION and data['version'] == folder.name,
            'Идентификатор или формат сохранённого заключения расходится')
    for name, checksum in manifest['artifacts'].items():
        checked(folder, name, checksum)
    required = set(MATERIALS) | {'financial/manifest.json', 'report-input.json'}
    require(required <= set(manifest['artifacts'])
            and manifest['artifacts']['financial/manifest.json'] == data['financial_manifest_sha256'],
            'Отсутствуют обязательные материалы или расходится финансовое основание версии')
    return data


def verify(work, revision, expected, reproduce=False):
    folder = work / 'conclusions' / version_id(revision)
    data = load_version(folder, expected)
    if reproduce:
        with TemporaryDirectory(prefix='.reproduce-', dir=folder.parent) as temporary:
            output = Path(temporary)
            report_and_drafts(data, folder / 'financial', output)
            for name in MATERIALS:
                require((folder / name).read_bytes() == (output / name).read_bytes(),
                        'Повторная сборка расходится с сохранённым материалом: ' + name)
    return {'version': revision, 'sha256': expected, 'materials': list(MATERIALS),
            'reproduced': reproduce, 'data_status': data['data_status'], 'delivery_status': data['delivery_status']}


def save(work, request):
    required = {'schema_version', 'version', 'previous', 'financial_manifest_sha256', 'risk', 'approval',
                'reconciled_transfers', 'show_in_pdf'}
    require(isinstance(request, dict) and set(request) == required and request['schema_version'] == VERSION,
            'Неверный состав полей новой версии заключения')
    revision = version_id(request['version'])
    index = int(revision[1:])
    parent = work / 'conclusions'
    require(parent.resolve() == parent and not any((folder / '.git').exists() for folder in (work, *work.parents)),
            'Папка заключений должна находиться вне Git и символических ссылок')
    folder = parent / revision
    require(not folder.exists() and not folder.is_symlink(), 'Эта версия заключения уже сохранена')
    previous = request['previous']
    if index == 1:
        require(previous is None, 'Первой версии не нужен предыдущий номер')
        old = None
    else:
        require(isinstance(previous, dict) and set(previous) == {'version', 'sha256'}
                and previous['version'] == f'v{index - 1}', 'Нужны номер и SHA-256 предыдущей версии')
        old = load_version(parent / previous['version'], previous['sha256'])
    selected = request['show_in_pdf']
    require(isinstance(selected, list) and len(set(selected)) == len(selected)
            and set(selected) <= {'bank_coverage', 'bki'}, 'Укажите конкретные оговорки для PDF')
    require(isinstance(request['reconciled_transfers'], list), 'Сверка переводов требует массив')
    parent.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='.prepare-', dir=parent) as temporary:
        packet = Path(temporary) / 'packet'
        packet.mkdir()
        finance = packet / 'financial'
        manifest = stage_bundle(work / 'current', finance, request['financial_manifest_sha256'])
        intake = manifest['financial_intake']
        reviewed = follow_up(work, manifest, packet)
        assessment_date = manifest['assessment_date']
        identity = {key: manifest[key] for key in ('case_id', 'borrower', 'assessment_date', 'scope')}
        if old:
            require(all(identity[key] == old[key] for key in ('case_id', 'borrower', 'scope')),
                    'Предыдущая версия относится к другой сделке или объёму')
            require(old['assessment_date'] <= assessment_date, 'Дата анализа версии раньше предыдущей версии')
        register = stage(finance, 'debt_register')
        require(register['borrower_id'] == manifest['borrower']['inn'], 'Реестр относится к другому заёмщику')
        versions = source_versions(manifest, register)
        paid = payments(finance, intake, request['reconciled_transfers'], reviewed, versions)
        risk = debt_risk(register, request['risk'], request['approval'], versions)
        if old and risk['approval'] and old['risk']['approval'] and risk['approval']['id'] == old['risk']['approval']['id']:
            require(risk['approval'] == old['risk']['approval'] and risk['context_sha256'] == old['risk']['context_sha256'],
                    'Изменилось основание или содержание согласованного условия; нужно новое решение сотрудника')
        bki = credit_status(intake, reviewed, versions)
        data = {**identity, 'version': revision, 'previous': previous,
                'generated_at': datetime.now(timezone.utc).isoformat(),
                'report_id': manifest['case_id'] + ' / ' + revision,
                'financial_mode': 'corporate', 'financial_run_id': manifest['run_id'],
                'financial_manifest_sha256': request['financial_manifest_sha256'], 'show_in_pdf': selected,
                'follow_up': reviewed, 'data_status': manifest['data_status'], 'delivery_status': 'draft',
                'bki': bki, 'payments': paid, 'revenue': revenue(finance, paid['period']), 'risk': risk}
        report_and_drafts(data, finance, packet)
        write_json(packet / 'conclusion.json', {'schema_version': VERSION, 'conclusion': data,
                                                'artifacts': package_hashes(packet)})
        checksum = sha((packet / 'conclusion.json').read_bytes())
        packet.rename(folder)
    return verify(work, revision, checksum)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('workdir', type=Path)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('save').add_argument('--input', type=Path, required=True)
    for name in ('verify', 'reproduce'):
        command = actions.add_parser(name)
        command.add_argument('--version', required=True)
        command.add_argument('--sha256', required=True)
    args = parser.parse_args(argv)
    try:
        work = args.workdir.resolve()
        result = (save(work, read_json(args.input)) if args.action == 'save'
                  else verify(work, args.version, args.sha256, args.action == 'reproduce'))
    except (ValueError, KeyError, OSError, TypeError, ArithmeticError) as error:
        print(encode({'error': str(error)}), end='')
        return 2
    print(encode(result), end='')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
