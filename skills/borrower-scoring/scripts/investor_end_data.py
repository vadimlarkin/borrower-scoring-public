"""Typed monetary inputs for the last two sheets of the fixed investor report."""
from datetime import date
from decimal import Decimal, InvalidOperation
import re

from report_schema import PROHIBITED, ReportError

EXCLUSIONS = ('loans', 'own', 'cash', 'repayment', 'refund', 'bonus', 'other')
FINANCE = ('start', 'end', 'accounts', 'bki_date', 'bki_debt', 'bki_overdue',
           'rate', 'term', 'purpose', 'pledge', 'gross_receipts', 'net_credit_turnover',
           'monthly', 'outgoing', 'flows_note', 'bank_debt', 'other_debt', 'debt_basis',
           'debt_note', 'new_loan', 'summary')
CONCLUSION = ('intro', 'basis', 'planned_receipts', 'scheduled_payments', 'factors',
              'asof', 'debts', 'total', 'overdue_asof')


def amount(value, where):
    if value is None:
        return None
    if type(value) not in (int, float, str, Decimal):
        raise ReportError(where + ': ожидается денежная сумма')
    try:
        n = Decimal(str(value))
        valid = n.is_finite() and n >= 0 and n == n.quantize(Decimal('.01'))
    except InvalidOperation:
        valid = False
    if not valid:
        raise ReportError(where + ': ожидается неотрицательная сумма в рублях с точностью до копейки')
    return n if n else Decimal(0)


def shape(obj, required, where, gaps, optional=()):
    if not isinstance(obj, dict):
        raise ReportError(where + ': ожидается объект')
    extra = set(obj) - set(required) - set(optional)
    if extra:
        raise ReportError(where + ': неизвестные поля ' + ', '.join(sorted(extra)))
    gaps.extend(where + '.' + key for key in required if key not in obj)


def datum(obj, key, where, gaps, *, allow_none=False):
    v = amount(obj.get(key), where + '.' + key)
    if v is None and not allow_none and key in obj:
        gaps.append(where + '.' + key)
    return v


def words(value, where, gaps, *, allow_none=False):
    if value is None and allow_none:
        return
    if value is None or isinstance(value, str) and value.strip() in {'', '-', '—', '–', 'Нет данных'}:
        gaps.append(where)
    elif not isinstance(value, str) or PROHIBITED.search(value):
        raise ReportError(where + ': ожидался допустимый текст')


def iso(value, where, gaps):
    if value is None:
        gaps.append(where)
        return None
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
    except (ValueError, TypeError):
        raise ReportError(where + ': ожидается дата ГГГГ-ММ-ДД') from None
    return parsed


def equals(actual, expected, where):
    if actual is not None and expected is not None and actual != expected:
        raise ReportError(where + ': суммы не сходятся до копейки')


def complete_sum(values):
    return sum(values, Decimal(0)) if None not in values else None


def month_range(start, end):
    first = start.year*12 + start.month - 1
    last = end.year*12 + end.month - 1
    return [f'{m//12:04}-{m%12+1:02}' for m in range(first, last+1)]


def validate_finance(data, gaps):
    where = 'finance'
    shape(data, FINANCE, where, gaps, optional=('estimated_nonbank',))
    for key in ('accounts', 'rate', 'term', 'purpose', 'pledge', 'flows_note', 'debt_basis', 'debt_note', 'summary'):
        if key in data:
            words(data[key], where+'.'+key, gaps)
    dates = {key: iso(data[key], where+'.'+key, gaps) for key in ('start', 'end', 'bki_date') if key in data}
    for key in ('bki_debt', 'bki_overdue', 'bank_debt', 'other_debt'):
        datum(data, key, where, gaps)
    expected_gross = datum(data, 'gross_receipts', where, gaps)
    expected_net = datum(data, 'net_credit_turnover', where, gaps)
    if expected_gross is not None and expected_net is not None and expected_net > expected_gross:
        raise ReportError('finance.net_credit_turnover: чистый оборот превышает поступления')
    if 'monthly' in data:
        rows = data['monthly']
        if not isinstance(rows, list) or len(rows) > 14:
            raise ReportError('finance.monthly: ожидается до четырнадцати последовательных месяцев')
        if not rows:
            gaps.append('finance.monthly')
        months, gross, net = [], [], []
        for row in rows:
            path = 'finance.monthly[]'
            shape(row, ('month', 'gross', *EXCLUSIONS, 'net'), path, gaps)
            month = row.get('month')
            if month is None:
                gaps.append(path+'.month')
            elif not isinstance(month, str) or not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', month) or month.startswith('0000-'):
                raise ReportError(path+'.month: ожидается ГГГГ-ММ')
            months.append(month)
            inc = datum(row, 'gross', path, gaps)
            clean = datum(row, 'net', path, gaps)
            cuts = complete_sum([datum(row, key, path, gaps) for key in EXCLUSIONS])
            equals(inc, clean+cuts if clean is not None and cuts is not None else None, path)
            gross.append(inc)
            net.append(clean)
        if months and None not in months:
            if months != sorted(set(months)):
                raise ReportError('finance.monthly: повтор или нарушение порядка месяцев')
            start, end = dates.get('start'), dates.get('end')
            if start and end and (start > end or months != month_range(start, end)):
                raise ReportError('finance.monthly: ряд не совпадает с периодом выписок')
            equals(expected_gross, complete_sum(gross), 'finance.gross_receipts')
            equals(expected_net, complete_sum(net), 'finance.net_credit_turnover')
    if dates.get('start') and dates.get('end') and dates['start'] > dates['end']:
        raise ReportError('finance: неверный период выписок')
    if 'outgoing' in data:
        out = data['outgoing']
        shape(out, ('total', 'debt_payments', 'own_transfers', 'taxes'), 'finance.outgoing', gaps)
        total = datum(out, 'total', 'finance.outgoing', gaps)
        classified = [datum(out, key, 'finance.outgoing', gaps, allow_none=key != 'debt_payments')
                      for key in ('debt_payments', 'own_transfers', 'taxes')]
        if total is not None and total < sum(x or Decimal(0) for x in classified):
            raise ReportError('finance.outgoing: выделенные списания превышают итог')
    if 'new_loan' in data:
        loan = data['new_loan']
        shape(loan, ('principal', 'interest', 'total', 'plan'), 'finance.new_loan', gaps)
        principal, interest, total = [datum(loan, key, 'finance.new_loan', gaps) for key in ('principal', 'interest', 'total')]
        equals(total, complete_sum([principal, interest]), 'finance.new_loan.total')
        if 'plan' in loan:
            plan = loan['plan']
            if not isinstance(plan, list):
                raise ReportError('finance.new_loan.plan: ожидается массив платежей')
            if not plan:
                gaps.append('finance.new_loan.plan')
            dates, payments = [], []
            for row in plan:
                shape(row, ('date', 'amount'), 'finance.new_loan.plan[]', gaps)
                dates.append(iso(row.get('date'), 'finance.new_loan.plan[].date', gaps))
                payments.append(datum(row, 'amount', 'finance.new_loan.plan[]', gaps))
            if dates and None not in dates and dates != sorted(set(dates)):
                raise ReportError('finance.new_loan.plan: повтор или нарушение порядка дат')
            if plan:
                equals(total, complete_sum(payments), 'finance.new_loan.plan')


def validate_conclusion(data, gaps):
    where = 'conclusion'
    shape(data, CONCLUSION, where, gaps, optional=('event',))
    for key in ('intro', 'basis', 'asof', 'event'):
        if key in data:
            words(data[key], where+'.'+key, gaps)
    for key in ('planned_receipts', 'scheduled_payments'):
        datum(data, key, where, gaps)
    if 'factors' in data:
        factors = data['factors']
        if not isinstance(factors, list) or len(factors) != 4:
            raise ReportError('conclusion.factors: ожидаются четыре фактора в порядке макета')
        for i, factor in enumerate(factors):
            words(factor, 'conclusion.factors['+str(i)+']', gaps)
    total = datum(data, 'total', where, gaps)
    if 'debts' in data:
        debts = data['debts']
        if not isinstance(debts, list):
            raise ReportError('conclusion.debts: ожидается массив обязательств')
        balances = []
        for row in debts:
            path = 'conclusion.debts[]'
            shape(row, ('contract', 'balance', 'overdue', 'maturity'), path, gaps)
            words(row.get('contract'), path+'.contract', gaps)
            balances.append(datum(row, 'balance', path, gaps))
            status = row.get('overdue')
            if status is None:
                gaps.append(path+'.overdue')
            elif type(status) is not bool:
                raise ReportError(path+'.overdue: ожидается true, false или null')
            iso(row.get('maturity'), path+'.maturity', gaps)
        equals(total, complete_sum(balances), 'conclusion.total')
    if 'overdue_asof' in data:
        iso(data['overdue_asof'], 'conclusion.overdue_asof', gaps)


def estimates(finance, conclusion, links=None, as_of=None):
    """Keep the conditional principal separate from verified balances."""
    rows = finance.get('estimated_nonbank', [])
    if not isinstance(rows, list):
        raise ReportError('finance.estimated_nonbank: ожидается массив')
    if not rows:
        return []
    bank = amount(finance.get('bank_debt'), 'bank_debt')
    debts = conclusion.get('debts')
    if (finance.get('other_debt') is not None or bank is None or not isinstance(debts, list)
            or bank != amount(conclusion.get('total'), 'total')
            or any(not isinstance(d, dict) for d in debts)
            or bank != complete_sum([amount(d.get('balance'), 'balance') for d in debts])):
        raise ReportError('Для расчёта отдельно сверьте банковский долг и исключите двойной счёт')
    seen = {str(d.get('contract')).strip().casefold() for d in debts}
    result = []
    for row in rows:
        key = 'finance.estimated_nonbank'
        missing = []
        shape(row, ('contract', 'issued', 'issued_on', 'repaid', 'maturity', 'contract_source',
                    'payment_source', 'same_borrower', 'outside_bki'), key, missing)
        for field in ('contract', 'contract_source', 'payment_source'):
            words(row.get(field), key+'.'+field, missing)
        issued, repaid = [datum(row, k, key, missing) for k in ('issued', 'repaid')]
        start, end = [iso(row.get(k), key+'.'+k, missing) for k in ('issued_on', 'maturity')]
        if (missing or issued <= repaid or start >= end or row['same_borrower'] is not True
                or row['outside_bki'] is not True or row['contract_source'] == row['payment_source']):
            raise ReportError(key + ': проверьте договор, зачисление, возвраты, заёмщика и состав ОКБ')
        if links is not None:
            common = set(links['finance']) & set(links['conclusion'])
            if not {row['contract_source'], row['payment_source']} <= common or not as_of or row['issued_on'] > as_of:
                raise ReportError(key + ': проверьте дату и источники на обоих листах')
        name = row['contract'].strip().casefold()
        if name in seen or any(x['contract_source'] == row['contract_source'] for x in result):
            raise ReportError(key + ': договор повторяется')
        if any(x['payment_source'] == row['payment_source'] for x in result):
            raise ReportError(key + ': зачисление повторяется, проверьте основание каждого договора')
        seen.add(name)
        result.append(dict(row, balance=issued-repaid))
    return result


def validate_end(seven):
    """Return missing fields. Invalid types, unfamiliar keys and mismatched sums are errors."""
    if not isinstance(seven, dict):
        raise ReportError('Форма 0.8: ожидается объект')
    gaps = []
    for key, validate in (('finance', validate_finance), ('conclusion', validate_conclusion)):
        if key in seven:
            validate(seven[key], gaps)
        else:
            gaps.append(key)
    estimates(seven.get('finance', {}), seven.get('conclusion', {}))
    loan = seven.get('finance', {}).get('new_loan', {})
    payments = seven.get('conclusion', {}).get('scheduled_payments')
    equals(amount(loan.get('total'), 'finance.new_loan.total'),
           amount(payments, 'conclusion.scheduled_payments'), 'Выплаты по новому финансированию')
    return list(dict.fromkeys(gaps))
