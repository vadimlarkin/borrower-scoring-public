"""Carry reviewed reporting lines and ledger balances into dated report columns."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import re

from report_schema import obj, sequence, stamp, missing


VERSION = 'financial-statement-facts-1.0'


def _amount(value, label):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(label + ': требуется сумма в рублях')
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number != number.quantize(Decimal('0.01')):
            raise InvalidOperation()
    except InvalidOperation:
        raise ValueError(label + ': требуется сумма с точностью до копейки') from None
    return number


def _fact(value, at, source, reason):
    if value is None:
        return {**missing(reason), 'as_of': at, 'sources': [source]}
    return {'value': format(value, '.2f'), 'status': 'confirmed', 'as_of': at,
            'sources': [source]}


def _profit_facts(row):
    at, source = row['period_end'], row['source']
    lines = {key: _amount(value, 'Строка ' + key) for key, value in row['lines'].items()}
    revenue, costs, reported = (lines.get(key) for key in ('2110', '2120', '2200'))
    profit = _fact(reported, at, source, 'Прибыль от продаж по указанной форме не установлена')
    if row.get('basis') == 'all_operating_costs_in_2120' and revenue is not None and costs is not None:
        if costs < 0:
            raise ValueError('Строка 2120 в описателе расходов требует положительный знак или ноль')
        calculated = revenue - costs
        if reported is not None and calculated != reported:
            raise ValueError('Строка 2200 расходится с указанной базой 2110 − 2120')
        if reported is None:
            profit = {**_fact(calculated, at, source, ''), 'status': 'calculated',
                      'derivation': 'Строка 2110 минус строка 2120. Форма включает все операционные расходы в строку 2120.'}
    return {
        'revenue': _fact(revenue, at, source, 'В форме отсутствует строка 2110'),
        'operating_profit': profit,
        'net_profit': _fact(lines.get('2400'), at, source, 'В форме отсутствует строка 2400'),
    }


def _ledger_facts(ledger):
    """Use a stated parent balance, or sum a documented full analytic breakdown."""
    at, source = ledger['as_of'], ledger['source']
    reason = 'Кредитовый остаток по группе счетов в полной ведомости не подтверждён'
    groups = {'66': 'short_term_debt', '67': 'long_term_debt'}
    complete = sequence(ledger.get('complete_accounts', []), 'ledger.complete_accounts')
    if any(not isinstance(account, str) or account not in groups for account in complete) or len(complete) != len(set(complete)):
        raise ValueError('ledger.complete_accounts: допустимы уникальные группы 66 и 67')
    rows = {}
    for raw in sequence(ledger.get('account_rows', []), 'ledger.account_rows'):
        obj(raw, {'account', 'closing_credit'}, 'ledger.account_row')
        account = raw.get('account')
        if not isinstance(account, str) or re.fullmatch(r'(?:66|67)(?:\.\d+)?', account) is None or account in rows:
            raise ValueError('ledger.account_rows: нужны уникальные счета 66, 67 или их субсчета')
        value = _amount(raw.get('closing_credit'), 'Кредитовый остаток счета ' + account)
        if value is not None and value < 0:
            raise ValueError('Кредитовый остаток должен быть неотрицательным')
        rows[account] = value
    if 'closing_credit_67' in ledger:
        value = _amount(ledger['closing_credit_67'], 'Кредитовый остаток счёта 67')
        if value is not None and value < 0:
            raise ValueError('Кредитовый остаток счёта 67 должен быть неотрицательным')
        if '67' in rows and rows['67'] != value:
            raise ValueError('Два описания кредитового остатка счёта 67 расходятся')
        rows['67'] = value
    selected = {'67'} | set(complete) | {account.split('.')[0] for account in rows}
    result = {}
    for account in sorted(selected):
        parent = rows.get(account)
        parts = {key: value for key, value in rows.items() if key.startswith(account + '.')}
        if ledger['scope'] != 'full_ledger':
            result[groups[account]] = _fact(None, at, source, reason)
            continue
        result[groups[account]] = _fact(parent, at, source, reason)
        if account in complete and parts and all(value is not None for value in parts.values()):
            subtotal = sum(parts.values(), Decimal(0))
            if parent is not None and subtotal != parent:
                raise ValueError('Подтверждённый остаток счёта ' + account + ' расходится с его полными субсчетами')
            if parent is None:
                result[groups[account]] = {
                    **_fact(subtotal, at, source, reason), 'status': 'calculated',
                    'derivation': 'Сумма кредитовых остатков подтверждённых субсчетов ' + ', '.join(sorted(parts)),
                }
    return result


def prepare(raw, borrower_id, assessment_date, snapshot, sources):
    obj(raw, {'schema_version', 'borrower_id', 'profit_forms', 'ledgers'}, 'statement_facts')
    if raw.get('schema_version') != VERSION or raw.get('borrower_id') != borrower_id:
        raise ValueError('statement_facts: неверная схема или заёмщик')
    proof = {}

    def source_of(row):
        ref = row.get('source')
        if not isinstance(ref, str) or ref not in sources:
            raise ValueError('statement_facts: требуется объявленный источник CASE')
        proof[ref] = sources[ref]
        return ref

    facts = {}

    def add(at, key, entry):
        column = facts.setdefault(at, {})
        if key in column:
            raise ValueError('statement_facts: повтор факта на ' + at + ' ' + key)
        column[key] = entry

    for form in sequence(raw.get('profit_forms', []), 'profit_forms'):
        obj(form, {'period_start', 'period_end', 'source', 'basis', 'lines'}, 'profit_form')
        source_of(form)
        start = stamp(form.get('period_start'), 'profit_form.period_start')
        end = stamp(form.get('period_end'), 'profit_form.period_end')
        if not start <= end <= assessment_date:
            raise ValueError('profit_form: неверные даты отчётного периода')
        if form.get('basis') not in (None, 'reported_lines', 'all_operating_costs_in_2120'):
            raise ValueError('profit_form: неизвестное основание расчёта прибыли от продаж')
        obj(form.get('lines'), {'2110', '2120', '2200', '2400'}, 'profit_form.lines')
        for key, entry in _profit_facts(form).items():
            add(end, key, entry)

    for ledger in sequence(raw.get('ledgers', []), 'ledgers'):
        obj(ledger, {'as_of', 'source', 'scope', 'closing_credit_67', 'account_rows', 'complete_accounts'}, 'ledger')
        source_of(ledger)
        at = stamp(ledger.get('as_of'), 'ledger.as_of')
        if at > assessment_date or ledger.get('scope') not in ('full_ledger', 'simplified'):
            raise ValueError('ledger: требуется проверенная дата и вид отчётности')
        for key, entry in _ledger_facts(ledger).items():
            add(at, key, entry)

    return {'schema_version': VERSION, 'inputs': deepcopy(raw), 'input_snapshot': snapshot,
            'sources': proof, 'by_date': facts}


def apply(financial, receipt, refs, numeric):
    """Match independent evidence to the exact report date and preserve fact status."""
    positions = {}
    for index, date_fact in enumerate(financial.get('balance_dates', [])):
        if isinstance(date_fact, dict) and date_fact.get('value') is not None:
            positions.setdefault(date_fact['value'], []).append(index)
    statements = financial.setdefault('statements', {})
    for at, entries in receipt['by_date'].items():
        if len(positions.get(at, [])) != 1:
            raise ValueError('statement_facts: дата не сопоставлена с одной колонкой отчёта: ' + at)
        index = positions[at][0]
        if 'operating_profit' in entries:
            periods = financial.get('periods', [])
            label = periods[index] if index < len(periods) else None
            years = set(re.findall(r'(?<!\d)\d{4}(?!\d)', str(label.get('value', '')))) if isinstance(label, dict) else set()
            if years != {at[:4]}:
                raise ValueError('statement_facts: период финансовых результатов расходится с датой ' + at)
        for key, entry in entries.items():
            column = statements.setdefault(key, [None] * 3)
            if not isinstance(column, list) or len(column) != 3:
                raise ValueError('statement_facts: финансовой таблице нужны три колонки')
            prior = column[index]
            value = entry['value']
            if (value is not None and isinstance(prior, dict) and prior.get('status') == 'confirmed'
                    and _amount(prior.get('value'), key) != Decimal(value)):
                raise ValueError('Подтверждённый факт PDF расходится с документами: ' + key + ' ' + at)
            column[index] = {**entry, 'value': numeric(value), 'sources': refs(entry['sources'])}
