"""Data contract for the eight-section escrow working report."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
import re

from report_acceptance import _same_value
from report_schema import ReportError, obj, sequence, stamp, text


PATH = '/working_copy/escrow_layout'
PAGES = {
    'overview': ('project', 'collateral', 'parties', 'timing', 'documents'),
    'funding': ('tranches',),
    'collateral': ('rights', 'inspection'),
    'photos': (),
    'parties': ('findings',),
    'finance': (),
    'repayment': ('method', 'timing'),
    'turnover': (),
}


def editable(value, where, *, empty=False):
    value = text(value, where, empty=empty)
    if len(value) > 1600 or '{{' in value or re.search(r'(?:https?|file)://', value, re.I):
        raise ReportError(f'{where}: нужен обычный текст без ссылок или вставок')
    return value


def labels(items, where, limit):
    rows = sequence(items, where)
    if len(rows) > limit:
        raise ReportError(f'{where}: допустимо до {limit} записей')
    return [editable(item, where) for item in rows]


def rubles(value, where):
    if type(value) not in (int, float, Decimal):
        raise ReportError(f'{where}: требуется сумма в рублях')
    result = Decimal(str(value))
    if not result.is_finite() or not 0 <= result < Decimal('1e13') or result != result.quantize(Decimal('.01')):
        raise ReportError(f'{where}: недопустимая сумма в рублях')
    return result


def entries(raw, fields, where, limit):
    rows = sequence(raw, where)
    if len(rows) > limit:
        raise ReportError(f'{where}: допустимо до {limit} записей')
    for row in rows:
        obj(row, fields, where)
        if set(row) != set(fields):
            raise ReportError(f'{where}: заполните все поля')
    return rows


def regional_date(day):
    try:
        return date.fromisoformat(day)
    except (TypeError, ValueError):
        try:
            year, month, day = reversed(day.split('.'))
            return date(int(year), int(month), int(day))
        except (AttributeError, TypeError, ValueError):
            raise ReportError('Нужна дата окончания работ по договору') from None


def verify_layout(data, agreement, base):
    """Check editorial inputs against the saved revision and reconcile drawing data."""
    layout = data['working_copy']['escrow_layout']
    obj(layout, {'version', 'report_name', 'report_date', 'pages', 'funding_confirmation', 'collateral', 'checks', 'individual_findings', 'lawsuits', 'lawsuits_as_of', 'finance', 'repayment'}, PATH)
    if type(layout.get('version')) is not int or layout['version'] != 1 or 'escrow' not in data:
        raise ReportError('Макет эскроу доступен для рабочего отчёта с договорами эскроу')
    editable(layout.get('report_name'), 'report_name')
    if stamp(layout.get('report_date'), 'report_date') < data['as_of']:
        raise ReportError('Дата оформления отчёта предшествует дате среза')
    accepted = next((row for row in (agreement or {}).get('checks', []) if row['path'] == PATH), None)
    if (not accepted or not isinstance(accepted.get('decision'), str) or not accepted['decision'].strip()
            or not _same_value(layout, accepted.get('value'))):
        raise ReportError('Закрепите редакцию escrow_layout в agreed-inputs.json')
    # The input was verified byte-for-byte in decimal form by verify_saved.
    pinned = {f['path']: f['sha256'] for f in agreement.get('calculation_files', [])}
    files = set(pinned.values())
    sources = {s['id']: s for s in data['sources']}
    pages = obj(layout.get('pages'), PAGES, 'escrow_layout.pages')
    for key, fields in PAGES.items():
        page = obj(pages.get(key), {'subtitle', 'footer', 'sources', *fields}, key)
        for label in ('subtitle', 'footer'):
            editable(page.get(label), key+'.'+label)
        references = labels(page.get('sources'), key+'.sources', 30)
        if not references or any(sources.get(ref, {}).get('revision') not in files for ref in references):
            raise ReportError(f'{key}: нужны сохранённые источники раздела')
        for field in fields:
            labels(page.get(field, []), key+'.'+field, 8)

    details = data['working_copy']
    for group, keys in {
        'request': {'amount', 'months', 'repayment'},
        'register': {'amount', 'basis', 'commission', 'escrow_total', 'share', 'first', 'second', 'third'},
        'balances': {'sales', 'vat', 'debt', 'detail'},
    }.items():
        if not keys <= details[group].keys():
            raise ReportError(f'В рабочем отчёте эскроу нужны поля {group}: '+', '.join(sorted(keys-details[group].keys())))
    for key in ('allocations', 'accounts'):
        if not details.get(key):
            raise ReportError(f'Заполните {key} для рабочего отчёта эскроу')
    cover = data['sections']['cover']
    if not cover['image'] or not cover.get('presented_documents'):
        raise ReportError('Для обложки эскроу нужны фото и список представленных документов')
    if not data['persons'] or not data['properties'] or not any(p['photos'] for p in data['properties']):
        raise ReportError('Для рабочего отчёта эскроу нужны участники, объекты и фотографии')
    images = [cover['image'], *(img for item in data['properties'] for img in item['photos'])]
    for image in images:
        digest = pinned.get(image['path'])
        if not digest or digest not in {sources[ref].get('revision') for ref in image['sources']}:
            raise ReportError('Зафиксируйте файл фотографии и его источник в согласованных входах')
    for item in data['properties']:
        for key in ('cadastral', 'area', 'owner'):
            fact = item['fields'][key]
            if fact['status'] != 'confirmed' or fact['value'] is None:
                raise ReportError(f'У объекта нет подтверждённого поля ЕГРН: {key}')
        if rubles(item['fields']['area']['value'], 'Площадь по ЕГРН') <= 0:
            raise ReportError('Площадь по ЕГРН должна быть положительной')
        egrn_day(item, sources)

    collateral = obj(layout.get('collateral'), {'title', 'pledge_value'}, 'collateral')
    editable(collateral.get('title'), 'collateral.title')
    if collateral_value(collateral) <= 0:
        raise ReportError('Нужна положительная согласованная залоговая стоимость')

    checks = obj(layout.get('checks'), {'persons', 'topics'}, 'checks')
    topics = labels(checks.get('topics'), 'checks.topics', 14)
    people = {row['id'] for row in data['persons']}
    reviewers = entries(checks.get('persons'), {'person', 'date', 'results'}, 'checks.persons', 3)
    if not topics or not reviewers:
        raise ReportError('Укажите темы проверок и участников')
    if len({r['person'] for r in reviewers}) != len(reviewers):
        raise ReportError('Для таблицы проверок участники должны различаться')
    for row in reviewers:
        if row['person'] not in people or stamp(row['date'], 'checks.date') > data['as_of']:
            raise ReportError('Проверьте участника и дату проверки')
        if len(labels(row['results'], 'checks.results', len(topics))) != len(topics):
            raise ReportError('Для каждой темы нужен результат проверки')
    for row in entries(layout.get('individual_findings', []), {'person', 'date', 'paragraphs'}, 'individual_findings', 8):
        if row['person'] not in people or stamp(row['date'], 'individual_findings.date') > data['as_of']:
            raise ReportError('Проверьте участника и дату отдельных выводов')
        if not labels(row['paragraphs'], 'individual_findings.paragraphs', 8):
            raise ReportError('Добавьте результаты проверки участника')
    lawsuits = entries(layout.get('lawsuits'), {'case', 'claimant', 'amount', 'status'}, 'lawsuits', 60)
    if lawsuits and stamp(layout.get('lawsuits_as_of'), 'lawsuits_as_of') > data['as_of']:
        raise ReportError('Сведения о судебных делах датированы позже отчёта')
    case_numbers = set()
    for row in lawsuits:
        for key in ('case', 'claimant', 'status'):
            editable(row[key], f'lawsuits.{key}')
        rubles(row['amount'], 'Сумма иска')
        case_number = re.sub(r'[^\w]+', '', row['case'].casefold().replace('а', 'a').replace('ё', 'е'))
        if not case_number or case_number in case_numbers:
            raise ReportError('Повтор или пустой номер судебного дела')
        case_numbers.add(case_number)

    finance = obj(layout.get('finance'), {'incoming_from', 'incoming_through', 'own_transfers', 'credit_receipts', 'nonbank', 'bank_detail_account'}, 'finance')
    first = stamp(finance.get('incoming_from'), 'finance.incoming_from')
    last = stamp(finance.get('incoming_through'), 'finance.incoming_through')
    if first[-2:] != '01' or last[-2:] != '01' or not first <= last <= data['as_of']:
        raise ReportError('Начало и конец периода поступлений укажите первым числом месяца')
    account = finance.get('bank_detail_account')
    if account is not None and (not isinstance(account, str) or re.fullmatch(r'\d{2}(?:\.\d{1,4}){0,3}', account) is None):
        raise ReportError('Некорректный счёт в расшифровке банковского долга')
    for key in ('own_transfers', 'credit_receipts'):
        rubles(finance.get(key), f'finance.{key}')
    for row in entries(finance.get('nonbank'), {'label', 'amount'}, 'finance.nonbank', 20):
        editable(row['label'], 'finance.nonbank.label')
        rubles(row['amount'], 'Небанковский долг')

    repayment = obj(layout.get('repayment'), {'principal_tranches', 'document_request_amount', 'early_contracts'}, 'repayment')
    tranches = sequence(repayment.get('principal_tranches'), 'principal_tranches')
    if not 1 <= len(tranches) <= 12 or any(not rubles(v, 'Сумма транша') for v in tranches):
        raise ReportError('Укажите от одного до двенадцати положительных траншей без комиссии')
    if sum(rubles(v, 'Сумма транша') for v in tranches) != amount(details['register']['basis']):
        raise ReportError('Сумма траншей без комиссии расходится с базой расчёта')
    if repayment.get('document_request_amount') is not None:
        rubles(repayment['document_request_amount'], 'Сумма заявки')
    contract_ids = {row['contract_id'] for row in data['sections']['turnover']['contracts']}
    contracts = escrow_contracts(data)
    if sum(price for _, price, _ in contracts) != amount(details['register']['escrow_total']):
        raise ReportError('Цена договоров расходится с общей суммой эскроу')
    if 'funding_confirmation' in layout:
        verify_funding_confirmation(layout, sources, agreement, base, details['register'], contracts)
    early = labels(repayment.get('early_contracts', []), 'early_contracts', len(contract_ids))
    if len(early) != len(set(early)) or set(early)-contract_ids:
        raise ReportError('Проверьте перечень договоров с ожидаемым досрочным раскрытием')

    archive = data.get('archive_tables', {})
    observed = {(pid, day) for pid, day, _ in archive.get('checks', [])}
    if any((row['person'], row['date']) not in observed for row in reviewers):
        raise ReportError('Участники и даты в сводке проверок должны совпадать с сохранённой книгой')
    if not archive.get('credit') or not archive.get('months'):
        raise ReportError('Для полного рабочего отчёта нужны сохранённые данные БКИ и банковских оборотов')
    income = bank_income(data)
    if sum(rubles(finance[k], k) for k in ('own_transfers', 'credit_receipts')) > income:
        raise ReportError('Классифицированные поступления превышают оборот по выпискам')


def verify_funding_confirmation(layout, sources, agreement, base, register, contracts):
    from report_publication import quote_exists

    confirmation = obj(layout['funding_confirmation'],
                       {'source', 'date', 'amount', 'contracts', 'quote'}, 'funding_confirmation')
    source = confirmation.get('source')
    if not isinstance(source, str) or source not in layout['pages']['funding']['sources']:
        raise ReportError('Нужен сохранённый источник подтверждения пополнения эскроу')
    reference = next((f for f in agreement['calculation_files']
                      if f['sha256'] == sources[source].get('revision')), None)
    if (not reference or stamp(confirmation.get('date'), 'funding_confirmation.date') > layout['report_date']
            or type(confirmation.get('contracts')) is not int or confirmation['contracts'] != len(contracts)
            or rubles(confirmation.get('amount'), 'Подтверждённое пополнение') != amount(register['escrow_total'])):
        raise ReportError('Сверьте дату, сумму подтверждённого пополнения и число эскроу')
    quote = editable(confirmation.get('quote'), 'funding_confirmation.quote')
    if not quote_exists(reference, quote, base):
        raise ReportError('Подтверждение пополнения отсутствует в закреплённом источнике')


def amount(fact):
    return rubles(fact['value'], 'Документальная сумма')


def egrn_day(item, sources):
    fields = item['fields']
    shared = set(fields['owner']['sources']) & set(fields['cadastral']['sources']) & set(fields['area']['sources'])
    dates = {sources[ref]['document_date'] for ref in shared if sources[ref].get('document_date')}
    if len(dates) != 1:
        raise ReportError('Нужна однозначная дата выписки ЕГРН для участка '+item['id'])
    return date.fromisoformat(dates.pop())


def collateral_value(collateral):
    return rubles(collateral.get('pledge_value'), 'Согласованная залоговая стоимость')


def escrow_contracts(data):
    contracts = []
    for row in data['sections']['turnover']['contracts']:
        label = 'Эскроу '+str(data['escrow']['numbers'][row['contract_id']])
        if row['amount']['status'] != 'confirmed' or row['due']['status'] != 'confirmed':
            raise ReportError('Для каждого эскроу нужны подтверждённые цена и окончание работ')
        contracts.append((label, amount(row['amount']), regional_date(row['due']['value'])))
    if not contracts:
        raise ReportError('Нужны договоры эскроу')
    return contracts


def grouped_allocations(data):
    totals = defaultdict(Decimal)
    for row in data['working_copy']['allocations']:
        totals[row['item']['value']] += amount(row['amount'])
    return totals


def bank_income(data):
    finance = data['working_copy']['escrow_layout']['finance']
    start, end = finance['incoming_from'][:7], finance['incoming_through'][:7]
    months = {key[:7]: args for key, args in data['archive_tables']['months'] if start <= key[:7] <= end}
    expected = (int(end[:4])-int(start[:4]))*12 + int(end[5:])-int(start[5:])+1
    if len(months) != expected:
        raise ReportError('Банковские обороты не покрывают период сверки поступлений')
    return sum(Decimal(row[1])/100 for row in months.values())
