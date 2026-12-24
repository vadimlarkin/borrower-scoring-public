"""Build the approved standalone IP sheet from extracted facts and calculated stages."""
import calendar
from copy import deepcopy
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from calculate_cashflow import ALIASES
from calculate_obligation_calendar import calculate as obligation_calendar
from financial_debt import ip_scenario
from summarize_debt_register import money

VERSION = 'ip-target-1.0'
ZERO = Decimal(0)
CENT = Decimal('.01')
DEBT_OUT = {'principal', 'interest', 'debt_payment_unsplit'}
LOAN_NUMBERS = {'principal', 'net_proceeds', 'commission', 'borrower_rate_pct', 'investor_rate_pct',
                'term_months', 'requested_term_months', 'investor_disbursement', 'planned_days_to_repayment', 'display_rate_pct'}
REPAYMENT_FIELDS = {'interest_repayment', 'principal_repayment', 'early_repayment'}
BALANCE_GROUPS = ('bank', 'nonbank', 'related', 'platform')
LOAN_DATES = {'issue_date', 'maturity_date', 'planned_first_disbursement_date', 'planned_repayment_date'}
PROJECT_FIELDS = {'description', 'escrow', 'escrow_bank', 'security'}


def object_keys(value, allowed, label):
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError(f'{label}: неожиданные поля или формат')


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Нужна непустая строка')
    return value.strip()


def date_text(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError('Нужна дата YYYY-MM-DD')
    return value


def decimal_text(value):
    if not isinstance(value, str):
        raise ValueError('Число передаётся десятичной строкой')
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError('Неверная десятичная строка') from exc
    if not number.is_finite() or 'e' in value.lower() or '_' in value:
        raise ValueError('Неверная десятичная строка')
    return number


def positive_money(value):
    return money(decimal_text(value))


def references(value, available, label, *, required=True):
    if (not isinstance(value, list) or (required and not value) or
            any(not isinstance(item, str) or item not in available for item in value) or
            len(value) != len(set(value))):
        raise ValueError(f'{label}: нужны уникальные ссылки на источники CASE')
    return value


def missing(reason, refs=(), status='missing'):
    return {'value': None, 'status': status, 'sources': list(refs), 'reason': reason}


def found(value, refs, formula=None):
    fact = {'value': value, 'sources': sorted(set(refs)), 'status': 'calculated' if formula else 'confirmed'}
    if formula:
        fact['formula'] = formula
    return fact


def read_fact(raw, refs, key, convert):
    if raw is None:
        return missing('В предоставленных документах значение не установлено.')
    object_keys(raw, {'status', 'value', 'sources', 'reason'}, key)
    if raw.get('status') == 'confirmed':
        links = references(raw.get('sources'), refs, key)
        return found(convert(raw.get('value')), links)
    if raw.get('status') not in {'missing', 'conflicting', 'unverified'} or raw.get('value') is not None:
        raise ValueError(f'{key}: введите первичный факт или null с причиной')
    links = references(raw.get('sources', []), refs, key, required=False)
    return missing(text(raw.get('reason')), links, raw['status'])


def loan_terms(raw, refs):
    object_keys(raw, LOAN_NUMBERS | LOAN_DATES | REPAYMENT_FIELDS | {'repayment', 'investor_day_count', 'investor_cashflows',
                'investor_cashflows_complete', 'reported_effective_rate_pct', 'commission_basis', 'rate_terms'}, 'loan')
    metrics = {key: read_fact(raw.get(key), refs, 'loan.'+key, positive_money) for key in sorted(LOAN_NUMBERS)}
    metrics.update({key: read_fact(raw.get(key), refs, 'loan.'+key, date_text) for key in sorted(LOAN_DATES)})
    metrics.update({key: read_fact(raw.get(key), refs, 'loan.'+key, text) for key in sorted(REPAYMENT_FIELDS)})
    metrics['repayment'] = read_fact(raw.get('repayment'), refs, 'loan.repayment', text)
    metrics['investor_day_count'] = read_fact(raw.get('investor_day_count'), refs, 'loan.investor_day_count', text)
    metrics['commission_basis'] = read_fact(raw.get('commission_basis'), refs, 'loan.commission_basis', text)

    def value(key):
        return metrics[key]['value']

    rate_terms = raw.get('rate_terms', [])
    if not isinstance(rate_terms, list):
        raise ValueError('loan.rate_terms: нужен массив договорных ставок')
    metrics['rate_terms'] = []
    for item in rate_terms:
        object_keys(item, {'label', 'rate'}, 'loan.rate_terms')
        metrics['rate_terms'].append({'label': text(item.get('label')),
                                      'rate': read_fact(item.get('rate'), refs, 'loan.rate_terms.rate', positive_money)})
    if 'display_rate_pct' not in raw:
        metrics['display_rate_pct'] = deepcopy(metrics['borrower_rate_pct'] if value('borrower_rate_pct') is not None
                                               else metrics['investor_rate_pct'])

    if value('commission_basis') not in {None, 'withheld_only'}:
        raise ValueError('loan.commission_basis: нужна единственная удержанная комиссия')
    if value('repayment') not in {None, 'end', 'schedule'}:
        raise ValueError('loan.repayment: нужен end или schedule')
    if value('investor_day_count') not in {None, 'actual_365_fixed', 'actual_366_fixed'}:
        raise ValueError('loan.investor_day_count: нужна поддерживаемая договорная база')
    for key in ('term_months', 'requested_term_months'):
        duration = value(key)
        if duration is not None and not 1 <= Decimal(duration) == int(Decimal(duration)) <= 1200:
            raise ValueError(f'loan.{key}: нужен целый срок в месяцах')
    if value('issue_date') and value('maturity_date'):
        start, end = (date.fromisoformat(value(key)) for key in ('issue_date', 'maturity_date'))
        if start >= end:
            raise ValueError('loan: дата выдачи должна предшествовать погашению')
        months = (end.year-start.year)*12 + end.month-start.month
        maturity_day = min(start.day, calendar.monthrange(end.year, end.month)[1])
        if months and end.day == maturity_day:
            if value('term_months') and Decimal(value('term_months')) != months:
                raise ValueError('loan: срок в месяцах расходится с датами выдачи и погашения')
            if metrics['term_months']['status'] == 'missing':
                links = metrics['issue_date']['sources'] + metrics['maturity_date']['sources']
                metrics['term_months'] = found(str(months), links, 'Целые календарные месяцы от выдачи до погашения')

    days = value('planned_days_to_repayment')
    if days is not None and not 1 <= Decimal(days) == int(Decimal(days)):
        raise ValueError('loan.planned_days_to_repayment: нужно целое положительное число дней')
    planning_start = value('planned_first_disbursement_date')
    if planning_start and days is not None:
        try:
            date_by_model = (date.fromisoformat(planning_start) + timedelta(days=int(Decimal(days)))).isoformat()
        except OverflowError as exc:
            raise ValueError('loan.planned_days_to_repayment: дата погашения за пределами календаря') from exc
        planned = metrics['planned_repayment_date']
        if planned['value'] is not None and planned['value'] != date_by_model:
            raise ValueError('Плановая дата погашения расходится с датой первого транша и числом дней')
        if planned['status'] == 'missing':
            links = metrics['planned_first_disbursement_date']['sources'] + metrics['planned_days_to_repayment']['sources']
            metrics['planned_repayment_date'] = found(date_by_model, links,
                                                       'Дата первого транша плюс плановое количество календарных дней')

    keys = ('principal', 'net_proceeds', 'commission')
    provided = [key for key in keys if value(key) is not None]
    if len(provided) >= 2 and (value('commission_basis') == 'withheld_only' or len(provided) == 3):
        # The block refers to one transaction: principal includes this withheld fee.
        p, n, c = (Decimal(value(key) or '0') for key in keys)
        derived = {'principal': n+c, 'net_proceeds': p-c, 'commission': p-n}
        absent = [key for key in keys if value(key) is None]
        if not absent and p != n+c:
            raise ValueError('loan: сумма займа расходится с выдачей и удержанной комиссией')
        if absent:
            key = absent[0]
            if derived[key] < 0:
                raise ValueError('loan: сумма выдачи или комиссии отрицательна')
            if metrics[key]['status'] == 'missing':
                links = [link for name in [*provided, 'commission_basis'] for link in metrics[name]['sources']]
                metrics[key] = found(money(derived[key]), links, 'Сумма займа = выдача + удержанная комиссия')

    flows = raw.get('investor_cashflows', [])
    if not isinstance(flows, list):
        raise ValueError('loan.investor_cashflows: нужен массив')
    complete = raw.get('investor_cashflows_complete', False)
    if type(complete) is not bool or complete and not flows:
        raise ValueError('loan.investor_cashflows_complete: нужен признак полноты непустого графика')
    schedule = []
    for item in flows:
        object_keys(item, {'date', 'amount', 'sources'}, 'investor_cashflow')
        amount = decimal_text(item.get('amount'))
        if amount != amount.quantize(CENT):
            raise ValueError('loan.investor_cashflows: сумма должна быть указана до копейки')
        schedule.append((date_text(item.get('date')), amount,
                         references(item.get('sources'), refs, 'investor_cashflow')))
    if complete:
        if value('issue_date') and any(stamp < value('issue_date') for stamp, _, _ in schedule):
            raise ValueError('loan.investor_cashflows: платёж до даты выдачи')
        if value('maturity_date') and any(stamp > value('maturity_date') for stamp, _, _ in schedule):
            raise ValueError('loan.investor_cashflows: платёж после даты погашения')
    if not schedule and value('repayment') == 'end' and all(value(key) is not None for key in (
            'issue_date', 'maturity_date', 'investor_disbursement', 'investor_rate_pct', 'investor_day_count')):
        start, end = (date.fromisoformat(value(key)) for key in ('issue_date', 'maturity_date'))
        basis = 365 if value('investor_day_count') == 'actual_365_fixed' else 366
        amount = Decimal(value('investor_disbursement'))
        interest = (amount * Decimal(value('investor_rate_pct')) / 100 * (end-start).days / basis).quantize(
            CENT, rounding=ROUND_HALF_UP)
        links = sorted({ref for key in ('repayment', 'issue_date', 'maturity_date', 'investor_disbursement',
                                       'investor_rate_pct', 'investor_day_count') for ref in metrics[key]['sources']})
        schedule = [(start.isoformat(), -amount, links), (end.isoformat(), amount+interest, links)]
        complete = True
    reported = read_fact(raw.get('reported_effective_rate_pct'), refs, 'loan.reported_effective_rate_pct', positive_money)
    calculated = effective_rate(schedule) if complete else missing('Полный датированный поток инвестора не установлен.')
    if reported['value'] is not None and calculated['value'] is not None and (
            Decimal(reported['value']) != Decimal(calculated['value'])):
        calculated = missing('Документальная ставка расходится с XIRR по доступному графику.',
                             sorted(set(calculated['sources']+reported['sources'])), 'conflicting')
    metrics['effective_investor_rate_pct'] = reported if calculated['status'] == 'missing' and reported['status'] != 'missing' else calculated
    return metrics, [
        {'date': stamp, 'amount': str(amount), 'sources': links}
        for stamp, amount, links in sorted(schedule)
    ]


def effective_rate(schedule):
    links = [ref for _, _, refs in schedule for ref in refs]
    net = {}
    for stamp, amount, _ in schedule:
        net[stamp] = net.get(stamp, ZERO) + amount
    dated = [(date.fromisoformat(stamp), amount) for stamp, amount in sorted(net.items()) if amount]
    if len(dated) < 2 or dated[0][1] >= 0 or dated[-1][1] <= 0:
        return missing('Нет исходящего и последующего входящего потока инвестора.', links)
    if any(left > 0 > right for (_, left), (_, right) in zip(dated, dated[1:])):
        return missing('Потоки инвестора меняют знак более одного раза.', links)
    periods = [((stamp-dated[0][0]).days / Decimal(365), amount) for stamp, amount in dated]

    def npv(rate):
        return sum(amount / (1+rate)**years for years, amount in periods)

    low, high = Decimal('-.999999'), Decimal('1000')
    if npv(low) < 0 or npv(high) > 0:
        return missing('Годовая ставка вне диапазона расчёта.', links)
    for _ in range(64):
        mid = (low+high)/2
        if npv(mid) > 0:
            low = mid
        else:
            high = mid
    rate = ((low+high)/2*100).quantize(CENT, rounding=ROUND_HALF_UP)
    return found(str(rate), links, 'XIRR, фактические даты, год 365 дней')


def credit_history(raw, intake, register):
    object_keys(raw, {'bureau', 'total', 'overdue', 'register_complete', 'rating', 'rating_max'}, 'credit_history')
    from financial_intake import bureau_key

    credit = intake['credit']
    reports = credit['reports']
    if 'bureau' in raw:
        key = bureau_key(text(raw['bureau']))
        report = next((item for item in reports if bureau_key(item['bureau']) == key), None)
        if report is None:
            raise ValueError('credit_history.bureau: нет принятого отчёта выбранного БКИ')
    elif 'okb_report' in credit:
        primary = credit['okb_report']
        report = primary if primary in reports else None
    else:
        history = [item for item in reports if item['status'] == 'history']
        report = history[0] if len(history) == 1 else None
    if report and report['status'] == 'no_history':
        report = None
    if 'register_complete' in raw and type(raw['register_complete']) is not bool:
        raise ValueError('credit_history.register_complete: нужен логический признак')
    result = {'report_date': report['issued_on'] if report else None, 'bureau': report['bureau'] if report else None}
    for key in ('rating', 'rating_max'):
        result[key] = read_fact(raw.get(key), set(report['sources']) if report else set(), 'credit_history.'+key, positive_money)
        rating = result[key]['value']
        if rating is not None and Decimal(rating) != int(Decimal(rating)):
            raise ValueError('credit_history: баллы рейтинга должны быть целыми')
    if result['rating']['value'] is not None and result['rating_max']['value'] is not None:
        if Decimal(result['rating']['value']) > Decimal(result['rating_max']['value']):
            raise ValueError('credit_history: рейтинг превышает верхнюю границу шкалы')
    for key in ('total', 'overdue'):
        fact = read_fact(raw.get(key), set(report['sources']) if report else set(), 'credit_history.'+key, positive_money)
        patch = register['pdf_patch']['bki']
        derived = patch.get(key, {})
        if raw.get('register_complete'):
            if not report or patch.get('report_date') != report['issued_on'] or any(
                    not set(contract['accepted']['sources']) <= set(report['sources'])
                    for contract in register['contracts'] if contract['accepted']):
                raise ValueError('credit_history: реестр должен полностью относиться к принятому отчёту выбранного БКИ')
            amount = register['totals'][key]['value']
            if amount is not None and derived.get('sources'):
                if fact['value'] is not None and Decimal(fact['value']) != Decimal(amount):
                    raise ValueError('credit_history: итог отчёта БКИ расходится с суммой договоров')
                if fact['status'] == 'missing':
                    fact = found(amount, derived['sources'], 'Сумма принятых записей договоров выбранного БКИ')
        result[key] = fact
    if all(result[key]['value'] is not None for key in ('total', 'overdue')) and (
            Decimal(result['overdue']['value']) > Decimal(result['total']['value'])):
        raise ValueError('credit_history: просрочка превышает общий долг')
    return result


def platform_totals(entries, cashflow, register, refs):
    if not isinstance(entries, list):
        raise ValueError('platform_payments: нужен массив связей договора и операции')
    operations = {row['id']: row for row in cashflow['operations']}
    contracts = {contract['id']: contract for contract in register['contracts']}
    linked, ids, sources = {}, set(), set()
    for item in entries:
        object_keys(item, {'operation_id', 'contract_id', 'contract_ids', 'sources'}, 'platform_payment')
        operation_id = text(item.get('operation_id'))
        links = references(item.get('sources'), refs, 'platform_payment')
        row = operations.get(operation_id, {})
        if (operation_id in linked or row.get('category_status') != 'confirmed' or
                ALIASES.get(row.get('category'), row.get('category')) not in DEBT_OUT or
                row.get('creditor_kind') != 'nonbank' or Decimal(row.get('debit', '0')) <= 0):
            raise ValueError('platform_payments: требуется уникальное подтверждённое списание по небанковскому договору')
        if 'contract_ids' in item:
            numbers = item['contract_ids']
            if not isinstance(numbers, list) or not numbers or 'contract_id' in item:
                raise ValueError('platform_payments.contract_ids: нужен список номеров из назначения')
            normalized = {text(number).casefold() for number in numbers}
            purpose = row.get('purpose', '').casefold()
            counterparty = row.get('counterparty', '').casefold()
            if (len(normalized) != len(numbers) or row['source'] not in links or
                    not re.search(r'\bвбетон\b', counterparty) or any(
                        not re.search(r'(?<![\w-])'+re.escape(number)+r'(?![\w-])', purpose)
                        for number in normalized)):
                raise ValueError('platform_payments: нужны получатель ВБетон и номера договоров из банковской строки')
            ids.update(normalized)
        else:
            contract_id = text(item.get('contract_id'))
            contract = contracts.get(contract_id, {})
            accepted = contract.get('accepted') or {}
            if (accepted.get('subject_id') != register['borrower_id'] or accepted.get('role') != 'borrower' or
                    accepted.get('obligation_type') != 'nonbank_loan' or contract.get('issues')):
                raise ValueError('platform_payments: не подтверждён небанковский договор заёмщика')
            ids.add(contract_id.casefold())
            sources.update(accepted['sources'])
        linked[operation_id] = Decimal(row['debit'])
        sources.update([row['source'], *links])
    if not linked:
        return missing('Нет подтверждённых связей договоров и операций ВБетон.'), missing('Договоры не установлены.')
    return (found(money(sum(linked.values())), sources, 'Сумма привязанных списаний'),
            found(len(ids), sources, 'Число уникальных договоров по привязанным списаниям'))


def cashflow_display(cashflow):
    if not cashflow['ok']:
        raise ValueError('Выписки не прошли арифметическую сверку. Проверьте стадию cashflow.')
    patch = deepcopy(cashflow['pdf_patch'])
    if len(patch['monthly_revenue']) > 13:
        raise ValueError('Макет ИП вмещает до 13 месяцев выписок. Укажите период отчёта в CASE.')
    balanced_data = cashflow['complete'] and bool(cashflow['operations'] or cashflow['bank_controls'])
    patch['bank_scope']['incomplete'] = not balanced_data
    for group in ('flows', 'misc_breakdown', 'debt_payments'):
        for fact in patch[group].values():
            if fact['value'] == 0 and not balanced_data:
                fact.update(value=None, status='missing')

    def totals(side, categories):
        clean = cashflow['after_matched_transfers'][side]['value']
        refunds = patch['customer_refunds']
        if refunds['value'] is None or cashflow['unresolved']['debit']['operation_ids']:
            return None
        total = Decimal(clean)-Decimal(str(refunds['value']))
        amounts = [patch['flows'][name]['value'] for name in categories]
        if all(value is not None for value in amounts) and total != sum(Decimal(str(value)) for value in amounts):
            raise ValueError('Категории не сходятся с очищенным банковским оборотом')
        # An unverified empty register supplies no evidence of zero turnover.
        return str(total) if total != 0 or balanced_data else None

    months = []
    source_by_operation = {row['id']: row['source'] for row in cashflow['operations']}
    for month, item in zip(cashflow['months'], patch['monthly_revenue']):
        fact = item['fact']
        revenue = month['revenue']
        operation_ids = revenue['operation_ids']
        if not cashflow['operations'] and not cashflow['bank_controls']:
            fact.update(value=None, status='missing')
        elif fact['value'] is not None:
            fact['value'] = revenue['value']
        elif operation_ids:
            fact.update(value=revenue['value'], known_subtotal=revenue['value'], status='calculated',
                        sources=sorted({source_by_operation[uid] for uid in operation_ids}),
                        derivation=revenue['derivation'])
        months.append({'month': month['month'], 'partial': month['partial'], 'fact': fact})
    total_revenue = patch['flows']['revenue']['value']
    if total_revenue is not None and all(item['fact']['value'] is not None for item in months):
        if sum(Decimal(item['fact']['value']) for item in months) != Decimal(str(total_revenue)):
            raise ValueError('Месячные поступления расходятся с выручкой по тем же выпискам')
    full = [item for item in months if not item['partial']]
    average = None
    if full and all(item['fact']['value'] is not None for item in full):
        average = str(sum(Decimal(item['fact']['value']) for item in full)/len(full))
    inflows = totals('credit', ('revenue', 'received_loans', 'own_in', 'other_in'))
    outflows = totals('debit', ('debt_payments', 'payroll', 'suppliers', 'taxes', 'own_out', 'other_out'))
    return patch, months, {'inflows_total': inflows, 'outflows_total': outflows,
                           'monthly_client_average': {'value': average, 'months': [item['month'] for item in full]}}


def known_load(register, assessment_date, planned_repayment=None):
    through = planned_repayment['value'] if planned_repayment else None
    projection = obligation_calendar(register, assessment_date, known_payments_only=True,
                                     full_calendar_months=True, through_date=through)
    guide = register['payment_guide']['regular_monthly']
    scheduled = {c['id'] for c in register['contracts'] if c['accepted'] and c['accepted'].get('payment_schedule')}
    regular_entries = [entry for entry in guide['entries'] if entry['contract_id'] not in scheduled]
    regular = money(sum((Decimal(entry['amount']) for entry in regular_entries), ZERO)) if regular_entries else None
    if (register.get('active_obligations_review') or {}).get('status') == 'confirmed_absence':
        regular = '0.00'
    starts = date.fromisoformat(projection['horizon']['start'])
    ends = date.fromisoformat(projection['horizon']['end_exclusive']) - timedelta(days=1)
    months = projection['months']
    stride = (len(months)+11)//12
    calendar = []
    for index in range(0, len(months), stride):
        block = months[index:index+stride]
        known = [Decimal(item['known_subtotal']) for item in block if item['event_ids'] or projection['complete']]
        calendar.append({'start_month': block[0]['start'][:7], 'end_month': block[-1]['start'][:7],
                         'included_rub': money(sum(known)) if known else None})
    total = projection['totals']['value']
    if total is None and projection['events']:
        total = projection['totals']['known_subtotal']
    continuing = any(event['source_basis'] == 'observed_regular_continuation' for event in projection['events'])
    caption = f'{starts:%d.%m.%Y}–{ends:%d.%m.%Y}'
    if through:
        caption += ', до планового погашения'
    caption += '. Известные платежи'
    caption += ' и среднемесячные ориентиры.' if through and continuing else (
        ' и продолжение среднемесячных ориентиров.' if continuing else '.')
    return {'heading': 'Кредитная нагрузка по прежним обязательствам', 'caption': caption,
            'regular_monthly_rub': regular, 'regular_contracts': len(regular_entries),
            'period_months': len(months), 'total_rub': total, 'calendar': calendar, 'calendar_bucket_months': stride,
            'status': 'calculated' if projection['complete'] else 'partial' if total is not None else 'missing',
            'extrapolated': continuing, 'basis': 'known_to_planned_repayment' if through else 'known_six_months',
            'planned_repayment': planned_repayment, 'projection': projection}


def debt_balances(register, classifications, refs):
    """Use accepted principal observations only, grouped by date and exclusive creditor class."""
    if not isinstance(classifications, list):
        raise ValueError('balance_classifications: нужен массив')
    contracts = {contract['id']: contract for contract in register['contracts']}
    mapped = {}
    for item in classifications:
        object_keys(item, {'contract_id', 'group', 'label', 'sources'}, 'balance_classifications')
        uid = text(item.get('contract_id'))
        if uid not in contracts or uid in mapped or item.get('group') not in BALANCE_GROUPS:
            raise ValueError('balance_classifications: нужен уникальный договор и вид кредитора')
        references(item.get('sources'), refs, 'balance_classifications')
        if item.get('label') is not None:
            text(item['label'])
        mapped[uid] = item
    default_groups = {'bank_credit': 'bank', 'nonbank_loan': 'nonbank', 'owner_loan': 'related'}
    balances = {}
    for uid, contract in contracts.items():
        row = contract['accepted']
        if not row or row['role'] != 'borrower' or row['status'] != 'active' or contract['issues']:
            continue
        classification = mapped.get(uid, {})
        group = classification.get('group', default_groups.get(contract['obligation_type']))
        if group is None:
            continue
        label = classification.get('label')
        key = (group, row['as_of'], label)
        entry = balances.setdefault(key, {'group': group, 'as_of': row['as_of'], 'label': label,
                                          'entries': [], 'sources': set()})
        entry['entries'].append({'contract_id': uid, 'principal': row['amounts'].get('principal')})
        entry['sources'].update([*row['sources'], *classification.get('sources', [])])
    rows = []
    for entry in balances.values():
        known = [Decimal(r['principal']) for r in entry['entries'] if r['principal'] is not None]
        if len(known) == len(entry['entries']):
            value = money(sum(known, ZERO))
        else:
            value = None
        rows.append({**entry, 'value': value, 'sources': sorted(entry['sources']),
                     'known_subtotal': money(sum(known, ZERO)) if known else None})
    return sorted(rows, key=lambda row: (BALANCE_GROUPS.index(row['group']), row['as_of'], row['label'] or ''))


def monthly_reference(raw, refs=None):
    """Compute one precisely labelled monthly sum; retain the raw components and formula."""
    from fractions import Fraction
    from ip_credit_load import month_index

    if raw is None:
        return None
    object_keys(raw, {'label', 'components', 'value', 'formula'}, 'monthly_reference')
    label = text(raw.get('label'))
    components = raw.get('components')
    if not isinstance(components, list) or not components:
        raise ValueError('monthly_reference: нужен непустой набор составляющих')
    seen_names = set()
    seen_rows = set()
    result = []
    sum_means = Fraction(0)
    complete = True
    for item in components:
        object_keys(item, {'label', 'rows', 'average'}, 'monthly_reference.component')
        name = text(item.get('label'))
        if name in seen_names:
            raise ValueError('monthly_reference: повтор составляющей')
        seen_names.add(name)
        rows = item.get('rows')
        if not isinstance(rows, list) or not rows:
            raise ValueError('monthly_reference: нужны строки платежей с указанием месяцев')
        amounts_by_month = {}
        normalized = []
        for row in rows:
            object_keys(row, {'id', 'month', 'amount', 'sources'}, 'monthly_reference.row')
            row_id = text(row.get('id'))
            if row_id.casefold() in seen_rows:
                raise ValueError('monthly_reference: повтор исходной строки платежа')
            seen_rows.add(row_id.casefold())
            month = row.get('month')
            month_index(month)
            sources = references(row.get('sources'), refs if refs is not None else set(row.get('sources', [])),
                                 'monthly_reference.row')
            amount = None if row.get('amount') is None else positive_money(row['amount'])
            amounts_by_month.setdefault(month, []).append(Decimal(amount) if amount is not None else None)
            normalized.append({'id': row_id, 'month': month, 'amount': amount, 'sources': sources})
        totals = [None if any(amount is None for amount in amounts) else sum(amounts, ZERO)
                  for amounts in amounts_by_month.values()]
        average = None if any(amount is None for amount in totals) else Fraction(sum(totals, ZERO))/len(totals)
        if average is None:
            complete = False
        else:
            sum_means += average
        # Store the decimal representation for inspection, but use the exact rational
        # average in the final, single rounding operation.
        display_average = None if average is None else str(Decimal(average.numerator)/Decimal(average.denominator))
        if 'average' in item and item['average'] != display_average:
            raise ValueError('monthly_reference: среднее расходится с исходными строками')
        result.append({'label': name, 'rows': normalized, 'average': display_average})
    value = str(int(sum_means+Fraction(1, 2))) if complete else None
    if 'value' in raw and raw['value'] != value:
        raise ValueError('monthly_reference: итог расходится с составляющими')
    return {'label': label, 'components': result, 'value': value,
            'formula': 'Сумма средних арифметических месячных итогов компонентов, округление итоговой суммы до рубля'}


def scheduled_load(register, scenario, assessment_date):
    """Make the documented complete-schedule subtotal independent of extrapolated payments."""
    if scenario.get('projection'):
        horizon = scenario['projection']['horizon']
        start, end = horizon['start'], horizon['end_exclusive']
    else:
        start = scenario['period']['start_month']+'-01'
        if not scenario['period']['end_month']:
            return None
        from ip_credit_load import month_index, month_name
        end = month_name(month_index(scenario['period']['end_month'])+1)+'-01'
        start = max(start, assessment_date)
    contracts = [c for c in register['contracts'] if c['eligible_for_calendar'] and c['accepted'].get('payment_schedule')]
    if not contracts:
        return None
    events = [{'contract_id': c['id'], **p} for c in contracts for p in c['accepted']['payment_schedule']['payments']
              if start <= p['date'] < end]
    if any(p['amount'] is None for p in events):
        return None
    calendar = []
    for bucket in scenario['calendar']:
        values = [Decimal(p['amount']) for p in events if bucket['start_month'] <= p['date'][:7] <= bucket['end_month']]
        calendar.append({**bucket, 'included_rub': money(sum(values, ZERO))})
    return {'contract_count': len(contracts), 'events': events, 'start': start, 'end_exclusive': end,
            'total_rub': money(sum((Decimal(p['amount']) for p in events), ZERO)), 'calendar': calendar}


def prepare(case, outputs):
    raw = case['steps']['ip_target_report']
    object_keys(raw, {'model', 'borrower_sources', 'loan', 'project', 'credit_history',
                      'platform_payments', 'balance_classifications', 'monthly_reference', 'conclusions'}, 'ip_target_report')
    model = text(raw.get('model'))
    refs = {source['id'] for source in case['sources']}
    references(raw.get('borrower_sources'), refs, 'borrower_sources')
    cashflow, register = (outputs[name] for name in ('cashflow', 'debt_register'))
    if not register['ok']:
        raise ValueError('Реестр обязательств требует сверки. Проверьте стадию debt_register.')
    patch, months, calculations = cashflow_display(cashflow)
    terms, investor_cashflows = loan_terms(raw.get('loan', {}), refs)
    project_raw = raw.get('project', {})
    object_keys(project_raw, PROJECT_FIELDS, 'project')
    project = {key: read_fact(project_raw.get(key), refs, 'project.'+key, positive_money if key == 'escrow' else text)
               for key in sorted(PROJECT_FIELDS)}
    bki = credit_history(raw.get('credit_history', {}), outputs['financial_intake'], register)
    pay = patch['debt_payments']
    pay['own_platform'], pay['platform_contracts'] = platform_totals(raw.get('platform_payments', []), cashflow, register, refs)
    if pay['nonbank']['value'] is not None and pay['own_platform']['value'] is not None and (
            Decimal(pay['own_platform']['value']) > Decimal(str(pay['nonbank']['value']))):
        raise ValueError('Выплаты ВБетон превышают небанковские выплаты за тот же период')
    pay['platform_name'] = 'ВБетон'

    term, start = (terms[key] for key in ('term_months', 'issue_date'))
    issue = start['value'] if start['value'] and start['value'] >= case['assessment_date'] else None
    planned_repayment = terms['planned_repayment_date']
    scenario = None
    if planned_repayment['value'] is None:
        scenario = ip_scenario(register, case['assessment_date'], term['value'],
                               sorted(set(term['sources']+start['sources'])), issue, future_only=True)
    if scenario is None:
        scenario = known_load(register, case['assessment_date'], planned_repayment)
    else:
        included = {item['id']: item for item in scenario['contracts']}
        month = scenario['period']['start_month']
        guide = register['payment_guide']['regular_monthly']['entries']
        scheduled = {c['id'] for c in register['contracts'] if c['accepted'] and c['accepted'].get('payment_schedule')}
        regular = [
            entry for entry in guide if entry['contract_id'] in included and entry['contract_id'] not in scheduled and Decimal(entry['amount']) > 0
            and (included[entry['contract_id']]['monthly_until'] or month) >= month
        ]
        scenario['regular_contracts'] = len(regular)
        no_obligations = (register.get('active_obligations_review') or {}).get('status') == 'confirmed_absence'
        scenario['regular_monthly_rub'] = (
            money(sum(Decimal(entry['amount']) for entry in regular)) if regular or no_obligations else None
        )
        # Unknown active contracts and payable guarantees can limit the displayed scenario.
        if scenario['status'] == 'calculated' and any(
                c['id'] not in included and c['accepted'] and
                (c['eligible_for_calendar'] or c['accepted']['status'] == 'unknown')
                for c in register['contracts']):
            scenario['status'] = 'partial'
        scenario['extrapolated'] = any(
            contract['id'] in included and contract['accepted'] and not contract['accepted'].get('payment_schedule')
            for contract in register['contracts'])

    balances = debt_balances(register, raw.get('balance_classifications', []), refs)
    monthly = monthly_reference(raw.get('monthly_reference'), refs)
    scenario['documented_schedules'] = scheduled_load(register, scenario, case['assessment_date'])
    conclusions = raw.get('conclusions', [])
    if not isinstance(conclusions, list) or len(conclusions) > 2:
        raise ValueError('conclusions: нужно до двух выводов по имеющимся данным')
    notes = [read_fact(note, refs, 'conclusion', text) for note in conclusions]
    if any(note['value'] is None or re.search(r'\d', note['value']) for note in notes):
        raise ValueError('conclusions: нужен текст без числовых вставок со ссылкой на источник')
    return {'layout_version': VERSION, 'model': model, 'borrower_name': case['borrower']['name'],
            'inn': case['borrower']['inn'], 'assessment_date': case['assessment_date'],
            'fictional': case.get('fictional', False), 'loan': terms, 'investor_cashflows': investor_cashflows,
            'project': project, 'bki': bki, 'bank_scope': patch['bank_scope'], 'period': patch['period'],
            'flows': patch['flows'], 'misc_breakdown': patch['misc_breakdown'], 'monthly_client_receipts': months,
            'calculations': calculations, 'debt_payments': pay, 'credit_load': scenario, 'conclusions': notes,
            'debt_balances': balances, 'monthly_reference': monthly,
            'complete': (not patch['bank_scope']['incomplete'] and scenario['status'] == 'calculated' and not scenario.get('extrapolated')
                         and all(bki[key]['value'] is not None for key in ('total', 'overdue'))
                         and all(terms[key]['value'] is not None for key in ('principal', 'term_months'))
                         and any(terms[key]['value'] is not None for key in ('borrower_rate_pct', 'investor_rate_pct')))}


def render_saved(prepared, destination):
    """Render a retained IP calculation without network or recalculation from new sources."""
    from ip_investor_layout import render_prepared
    from check_terminology import check_payload

    data = deepcopy(prepared)
    if data.get('layout_version') != VERSION:
        raise ValueError('Нужен сохранённый результат стадии ip_target_report')
    date_text(data['assessment_date'])
    text(data['borrower_name'])
    if not isinstance(data['inn'], str) or not re.fullmatch(r'[0-9]{12}', data['inn']):
        raise ValueError('ИНН ИП должен содержать 12 цифр')
    check_payload(data)
    for side, keys in (('inflows', ('revenue', 'received_loans', 'own_in', 'other_in')),
                       ('outflows', ('debt_payments', 'payroll', 'suppliers', 'taxes', 'own_out', 'other_out'))):
        values = [data['flows'][key]['value'] for key in keys]
        total = data['calculations'][side+'_total']
        if total is not None and all(value is not None for value in values):
            if sum((Decimal(str(value)) for value in values), ZERO) != Decimal(total):
                raise ValueError('Группы денежного потока расходятся с итогом')
    monthly = [entry['fact']['value'] for entry in data['monthly_client_receipts']]
    revenue = data['flows']['revenue']['value']
    if monthly and revenue is not None and all(value is not None for value in monthly):
        if sum((Decimal(str(value)) for value in monthly), ZERO) != Decimal(str(revenue)):
            raise ValueError('Выручка по месяцам расходится с итогом')
    if 'debt_balances' in data:
        seen_contracts = set()
        for row in data['debt_balances']:
            if row['group'] not in BALANCE_GROUPS or date_text(row['as_of']) > data['assessment_date']:
                raise ValueError('debt_balances: неверная группа или дата')
            if not row['sources']:
                raise ValueError('debt_balances: нужен источник')
            if row['value'] is not None:
                positive_money(row['value'])
            entries = row.get('entries', [])
            for entry in entries:
                if entry['contract_id'] in seen_contracts:
                    raise ValueError('debt_balances: договор учтён повторно')
                seen_contracts.add(entry['contract_id'])
            if entries and all(entry['principal'] is not None for entry in entries):
                expected = money(sum((Decimal(entry['principal']) for entry in entries), ZERO))
                if expected != row['value']:
                    raise ValueError('debt_balances: остаток расходится с договорами')
    if data.get('monthly_reference') is not None:
        data['monthly_reference'] = monthly_reference(data['monthly_reference'])
    load = data['credit_load']
    if load.get('projection'):
        projection = load['projection']
        events = [Decimal(event['amount']) for event in projection['events'] if event['amount'] is not None]
        known = projection['totals']['known_subtotal']
        if known is not None and sum(events, ZERO) != Decimal(known):
            raise ValueError('Проекция не сходится с суммой событий')
        for bucket in load['calendar']:
            entries = [Decimal(event['amount']) for event in projection['events'] if event['amount'] is not None
                       and bucket['start_month'] <= event['date'][:7] <= bucket['end_month']]
            if bucket['included_rub'] is not None and sum(entries, ZERO) != Decimal(bucket['included_rub']):
                raise ValueError('Проекция не сходится с календарём')
    for summary in [load, load.get('documented_schedules')]:
        if summary is None:
            continue
        amounts = [Decimal(row['included_rub']) for row in summary['calendar'] if row['included_rub'] is not None]
        expected = sum(amounts, ZERO) if amounts else None
        if (expected is None) != (summary['total_rub'] is None) or expected is not None and expected != Decimal(summary['total_rub']):
            raise ValueError('Календарь не сходится с итоговой суммой')
        if 'events' in summary:
            event_ids = [(event['contract_id'], event['id']) for event in summary['events']]
            if len(set(event_ids)) != len(event_ids):
                raise ValueError('Графики содержат повтор платежа')
            for bucket in summary['calendar']:
                event_sum = sum((Decimal(event['amount']) for event in summary['events']
                                 if bucket['start_month'] <= event['date'][:7] <= bucket['end_month']), ZERO)
                if event_sum != Decimal(bucket['included_rub']):
                    raise ValueError('Графики не сходятся с календарём')
            if sum((Decimal(p['amount']) for p in summary['events']), ZERO) != expected:
                raise ValueError('Графики не сходятся с итоговой суммой')
    return render_prepared(data, destination)


def main(argv=None):
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepared', required=True, type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args(argv)
    if args.prepared.resolve() == args.output.resolve():
        parser.error('Результат не может заменять исходник')
    try:
        render_saved(json.loads(args.prepared.read_text(encoding='utf-8-sig')), args.output)
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
