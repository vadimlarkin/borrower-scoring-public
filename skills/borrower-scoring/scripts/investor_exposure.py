"""Investor page 3: scheduled debt, collateral and two no-payment scenarios.

Input review["exposure"] is shared with the financing page. Each loan has a
unique ID, issue date, original principal, annual nominal rate in percent,
optional overdue rate, and the complete sourced schedule of principal and
interest instalments. All money is in roubles, including explicit zero
instalment components. The final principal sum must match the issue amount.
Month dates are the monthly chart anchors, starting at the first issuance and
extending through the final payment. They locate dates on the chart only.
Between payments simple interest accrues ACT/ACT on outstanding principal
from the day after issuance or the preceding payment. On a scheduled payment
date the contractual interest amount takes precedence.

The no-payment scenarios use the first scheduled interest amount, then accrue
simple interest ACT/ACT on the original principal from the next calendar day,
independently for each loan. No contractual penalty, fee or capitalization
is assumed. The regular rate and increased rate are independently optional;
the respective aggregate scenario is omitted if any required rate is unknown.
Market value and planned project revenue can also be displayed simultaneously.
"""
from bisect import bisect_right
from calendar import isleap
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from math import floor, log10

from investor_middle_inputs import fact_amount, same_amount, value_for
from render_report import A, BLUE, H, L, R, ReportError

ZERO = Decimal(0)
MILLION = Decimal(1000000)
INK, GRAY, DARK = '#202932', '#526577', '#143854'
PANEL, GRID = '#EAF4FF', '#D6E2ED'
PLAN, PLEDGE, FLAT, LATE = '#345BD9', '#248462', '#EDB000', '#E05C18'
TARGET = '#8053AA'
TARGET_LABEL = 'Плановая выручка от проекта'


def template():
    return {
        'loans': [{'id': None, 'issue_date': None, 'principal': None,
                   'annual_rate_pct': None, 'overdue_rate_pct': None,
                   'payments': [{'date': None, 'principal': None, 'interest': None}]}],
        'pledge_value': None,
        'valuation': {'kind': None, 'label': None, 'chart_label': None, 'value': None},
        'target_value': None,
        'month_dates': [],
    }


def _mapping(value, fields, path):
    if not isinstance(value, dict):
        raise ReportError(path+': нужен объект')
    extra = set(value)-set(fields)
    if extra:
        raise ReportError(path+': неизвестные поля '+', '.join(sorted(extra)))
    return value


def _amount(value, path, *, positive=False, rate=False):
    if value is None:
        return None
    if type(value) not in (int, float):
        raise ReportError(path+': нужно конечное число')
    result = Decimal(str(value))
    if not result.is_finite() or result < 0 or (positive and result == 0) or (not rate and result.as_tuple().exponent < -2):
        raise ReportError(path+': недопустимое значение суммы или ставки')
    return result


def _date(value, path):
    if value is None:
        return None
    try:
        result = date.fromisoformat(value)
        if result.isoformat() != value:
            raise ValueError()
        return result
    except (ValueError, TypeError) as exc:
        raise ReportError(path+': дата в формате ГГГГ-ММ-ДД') from exc


def _text(value, path):
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ReportError(path+': нужен непустой текст')
    return value


def _read(review):
    raw = _mapping(review.get('exposure', {}), ('loans', 'pledge_value', 'valuation', 'target_value', 'month_dates'), 'exposure')
    gaps = []

    def req(obj, field, path, convert):
        result = convert(obj.get(field), path+'.'+field)
        if result is None:
            gaps.append('Нет сведений: '+path+'.'+field)
        return result

    loans = raw.get('loans', [])
    if not isinstance(loans, list):
        raise ReportError('exposure.loans: нужен список')
    if not loans:
        gaps.append('Нет сведений: exposure.loans')
    seen = set()
    normalized = []
    for i, loan in enumerate(loans):
        path = f'exposure.loans[{i}]'
        _mapping(loan, ('id', 'issue_date', 'principal', 'annual_rate_pct', 'overdue_rate_pct', 'payments'), path)
        identifier = req(loan, 'id', path, _text)
        if identifier is not None:
            if identifier in seen:
                raise ReportError(path+'.id: заём указан повторно')
            seen.add(identifier)
        issue = req(loan, 'issue_date', path, _date)
        principal = req(loan, 'principal', path, lambda v, p: _amount(v, p, positive=True))
        base = req(loan, 'annual_rate_pct', path, lambda v, p: _amount(v, p, rate=True))
        elevated = _amount(loan.get('overdue_rate_pct'), path+'.overdue_rate_pct', rate=True)
        if base is not None and elevated is not None and elevated < base:
            raise ReportError(path+'.overdue_rate_pct: ставка меньше обычной')
        installments = loan.get('payments', [])
        if not isinstance(installments, list):
            raise ReportError(path+'.payments: нужен список')
        if not installments:
            gaps.append('Нет сведений: '+path+'.payments')
        rows = []
        for j, payment in enumerate(installments):
            payment_path = f'{path}.payments[{j}]'
            _mapping(payment, ('date', 'principal', 'interest'), payment_path)
            due = req(payment, 'date', payment_path, _date)
            paid = req(payment, 'principal', payment_path, _amount)
            interest = req(payment, 'interest', payment_path, _amount)
            if paid == interest == ZERO:
                raise ReportError(payment_path+': нулевой платёж')
            if issue is not None and due is not None and due <= issue:
                raise ReportError(payment_path+'.date: дата выплаты должна быть позже выдачи')
            rows.append((due, paid, interest))
        dates = [row[0] for row in rows if row[0] is not None]
        if any(a >= b for a, b in zip(dates, dates[1:])):
            raise ReportError(path+'.payments: даты должны строго возрастать')
        known_paid = sum((p for _, p, _ in rows if p is not None), ZERO)
        if principal is not None and (
                known_paid > principal or (rows and all(p is not None for _, p, _ in rows) and known_paid != principal)):
            raise ReportError(path+'.payments: погашения основного долга расходятся с суммой займа')
        normalized.append({'id': identifier, 'issue': issue, 'principal': principal, 'base': base,
                           'elevated': elevated, 'payments': rows})
    pledge = req(raw, 'pledge_value', 'exposure', lambda v, p: _amount(v, p, positive=True))
    valuation = _mapping(raw.get('valuation', {}), ('kind', 'label', 'chart_label', 'value'), 'exposure.valuation')
    target = _amount(raw.get('target_value'), 'exposure.target_value', positive=True)
    if target is not None and not any(v is not None for v in valuation.values()):
        value = kind = label = chart_label = None
    else:
        value = req(valuation, 'value', 'exposure.valuation', lambda v, p: _amount(v, p, positive=True))
        kind = req(valuation, 'kind', 'exposure.valuation', _text)
        if kind is not None and kind not in ('market', 'target'):
            raise ReportError('exposure.valuation.kind: market или target')
        if kind == 'target':
            label = chart_label = TARGET_LABEL
            same_amount(value, target, 'Плановая выручка от проекта')
            value = value if value is not None else target
            target = None
        else:
            label = req(valuation, 'label', 'exposure.valuation', _text)
            chart_label = req(valuation, 'chart_label', 'exposure.valuation', _text)
    anchors = raw.get('month_dates', [])
    if not isinstance(anchors, list):
        raise ReportError('exposure.month_dates: нужен список дат')
    anchors = [_date(v, 'exposure.month_dates') for v in anchors]
    if any(v is None for v in anchors):
        raise ReportError('exposure.month_dates: пустая дата')
    if len(anchors) < 2:
        gaps.append('Нет сведений: exposure.month_dates')
    if any(a >= b or (b.year-a.year)*12+b.month-a.month != 1 for a, b in zip(anchors, anchors[1:])):
        raise ReportError('exposure.month_dates: нужны даты последовательных календарных месяцев')
    model = {'loans': normalized, 'pledge': pledge, 'valuation': value, 'kind': kind,
             'label': label, 'chart_label': chart_label, 'target': target, 'anchors': anchors}
    if _complete_schedule(model) and len(anchors) >= 2:
        start = min(loan['issue'] for loan in normalized)
        horizon = max(loan['payments'][-1][0] for loan in normalized)
        if anchors[0] != start or anchors[-1] < horizon or len(anchors) >= 2 and anchors[-2] >= horizon:
            raise ReportError('exposure.month_dates: нужны даты от первой выдачи до месяца последней выплаты')
    return model, gaps


def _complete_schedule(model):
    return bool(model['loans']) and all(
        loan['id'] is not None and loan['issue'] is not None and loan['principal'] is not None and
        loan['payments'] and all(None not in row for row in loan['payments']) for loan in model['loans'])


def _total_principal(model):
    values = [loan['principal'] for loan in model['loans']]
    return sum(values, ZERO) if values and None not in values else None


def _project_value(fact):
    if fact and fact.get('status') in ('confirmed', 'calculated'):
        return fact.get('value')
    return None


def _project_number(fact):
    value = _project_value(fact)
    return Decimal(str(value)) if type(value) in (int, float) else None


def _project_events(rows, fields):
    return [(_project_value(row.get('date')), *(_project_number(row.get(key)) for key in fields))
            for row in rows]


def _reconcile_events(legacy, current, fields, label, *, complete):
    """Compare exact dated values when the older calendar is complete.

    A known partial sum is a lower bound. Unknown rows cannot establish that
    an additional component or an additional date is absent from the contract.
    """
    for index, field in enumerate(fields, 1):
        previous = defaultdict(list)
        for row in legacy:
            previous[row[0]].append(row[index])
        new = defaultdict(lambda: ZERO)
        for row in current:
            new[row[0]] += row[index]
        if all(row[index] is not None for row in legacy):
            subtotal = sum((row[index] for row in legacy), ZERO)
            total = sum(new.values(), ZERO)
            if subtotal > total or complete and subtotal != total:
                raise ReportError(label+': расходятся суммы '+field)
        else:
            subtotal = sum((row[index] for row in legacy if row[index] is not None), ZERO)
            if subtotal > sum(new.values(), ZERO):
                raise ReportError(label+': расходятся известные суммы '+field)
        dates = set(previous)-{None}
        if complete and None not in previous:
            dates |= set(new)
        for stamp in dates:
            entries = previous.get(stamp, [])
            known_total = sum((item for item in entries if item is not None), ZERO)
            exact = complete and None not in previous and None not in entries
            if known_total > new[stamp] or exact and known_total != new[stamp]:
                raise ReportError(label+': расходится '+field+' на '+stamp)


def _reconcile_project(model, project):
    """Verify the same package and contractual payment facts before drawing."""
    loans = model['loans']
    same_amount(model['pledge'], _project_number(project.get('valuations', {}).get('pledge')),
                'Залоговая стоимость проектного расчёта')
    if model['kind'] == 'market':
        same_amount(model['valuation'], _project_number(project.get('valuations', {}).get('market')),
                    'Рыночная стоимость проектного расчёта')
    if not loans:
        return
    if all(loan['issue'] is not None and loan['principal'] is not None for loan in loans):
        tranches = _project_events(project.get('tranches', []), ('amount',))
        if tranches:
            new_tranches = [(loan['issue'].isoformat(), loan['principal']) for loan in loans]
            complete = all(None not in row for row in tranches)
            _reconcile_events(tranches, new_tranches, ('выдач',), 'Транши проектного расчёта', complete=complete)
    if _complete_schedule(model) and project.get('scheduled_repayments'):
        contract = _project_events(project['scheduled_repayments'], ('principal', 'interest'))
        new_payments = [(due.isoformat(), principal, interest)
                        for loan in loans for due, principal, interest in loan['payments']]
        # A partial schedule can describe the outstanding balance following an
        # executed repayment. The actual executions are not contractual rows.
        complete = (all(row[1] is not None for row in contract) and
                    sum((row[1] for row in contract), ZERO) == _total_principal(model))
        _reconcile_events(contract, new_payments, ('основного долга', 'процентов'),
                          'Договорный график проектного расчёта', complete=complete)
    rates = _project_events(project.get('rates', []), ('annual_percent',))
    if not rates or any(row[0] is None for row in rates):
        return
    first_issue = min((loan['issue'] for loan in loans if loan['issue'] is not None), default=None)
    base_rates = {loan['base'] for loan in loans}
    first_dates = {loan['payments'][0][0] for loan in loans if loan['payments']}
    first_due = min((stamp for stamp in first_dates if stamp is not None), default=None)
    dated_rates = sorted((_date(stamp, 'project_return.rates.date'), rate) for stamp, rate in rates)
    if first_issue and len(base_rates) == 1 and None not in base_rates:
        common = next(iter(base_rates))
        prior = [rate for stamp, rate in dated_rates if stamp <= first_issue]
        if prior:
            same_amount(common, prior[-1], 'Обычная ставка проектного расчёта')
        if first_due:
            for stamp, rate in dated_rates:
                if first_issue < stamp <= first_due:
                    same_amount(common, rate, 'Обычная ставка проектного расчёта')
    elevated_rates = {loan['elevated'] for loan in loans}
    if (len(first_dates) == 1 and None not in first_dates and len(elevated_rates) == 1
            and None not in elevated_rates and all(loan['payments'] for loan in loans)):
        elevated = next(iter(elevated_rates))
        trigger = first_due+timedelta(days=1)
        for stamp, rate in dated_rates:
            if stamp == trigger:
                same_amount(elevated, rate, 'Повышенная ставка проектного расчёта')


def validate(review, data=None):
    """Validate form data and reconcile available confirmed facts of the detailed report."""
    model, gaps = _read(review)
    if data is not None:
        principal = _total_principal(model)
        cover = data.get('sections', {}).get('cover', {}).get('fields', {})
        same_amount(principal, fact_amount(cover.get('amount', {})), 'Сумма займов')
        same_amount(model['pledge'], value_for(data, 'pledge'), 'Залоговая стоимость')
        if model['kind'] == 'market':
            same_amount(model['valuation'], value_for(data, 'market'), 'Рыночная стоимость')
        if data.get('project_return'):
            _reconcile_project(model, data['project_return'])
    return gaps


def payments(review):
    """Return all complete scheduled payments, combined by date, in roubles."""
    model, _ = _read(review)
    if not _complete_schedule(model):
        return []
    grouped = defaultdict(lambda: [ZERO, ZERO])
    for loan in model['loans']:
        for due, principal, interest in loan['payments']:
            grouped[due][0] += principal
            grouped[due][1] += interest
    return [{'date': due.isoformat(), 'principal': principal, 'interest': interest,
             'total': principal+interest} for due, (principal, interest) in sorted(grouped.items())]


def _position(anchors, stamp):
    index = bisect_right(anchors, stamp)-1
    if index < 0 or stamp > anchors[-1]:
        raise ReportError('Дата расчёта выходит за месячную ось')
    if index == len(anchors)-1:
        return Decimal(index)
    return Decimal(index)+Decimal((stamp-anchors[index]).days)/Decimal((anchors[index+1]-anchors[index]).days)


def _scheduled(loan, stamp, after):
    if stamp < loan['issue']:
        return ZERO, ZERO
    balance = loan['principal']
    previous = loan['issue']
    for due, principal, interest in loan['payments']:
        if stamp < due:
            accrued = balance*loan['base']/100*_year_fraction(previous, stamp)
            return balance, balance+accrued
        if stamp == due and not after:
            return balance, balance+interest
        balance -= principal
        previous = due
    return balance, balance


def _year_fraction(start, end):
    """Actual/Actual from the following day through the end date, inclusive."""
    total = ZERO
    if end <= start:
        return total
    current = start+timedelta(days=1)
    while current <= end:
        segment_end = min(end, date(current.year, 12, 31))
        total += Decimal((segment_end-current).days+1)/Decimal(366 if isleap(current.year) else 365)
        if segment_end == end:
            break
        current = segment_end+timedelta(days=1)
    return total


def _unpaid(loan, stamp, high):
    due, _, interest = loan['payments'][0]
    if stamp <= due:
        return _scheduled(loan, stamp, False)[1]
    rate = loan['elevated'] if high else loan['base']
    if rate is None:
        return None
    return loan['principal']+interest+loan['principal']*rate/100*_year_fraction(due, stamp)


def calculate(review):
    """Return the deterministic table and chart series. Amounts are Decimal roubles."""
    model, _ = _read(review)
    anchors = model['anchors']
    if not _complete_schedule(model) or len(anchors) < 2 or any(loan['base'] is None for loan in model['loans']):
        return None
    loans = model['loans']
    start = anchors[0]
    horizon = max(loan['payments'][-1][0] for loan in loans)
    due_dates = {due for loan in loans for due, _, _ in loan['payments']}
    issue_dates = {loan['issue'] for loan in loans}
    dates = sorted(due_dates|issue_dates|{a for a in anchors if a <= horizon})
    show_flat = all(loan['base'] is not None for loan in loans)
    show_late = all(loan['elevated'] is not None and loan['base'] is not None for loan in loans) and any(
        loan['elevated'] > loan['base'] for loan in loans)
    schedule, rows = [], []
    def snapshot(stamp, after, before_issue=False):
        active = [loan for loan in loans if not before_issue or loan['issue'] != stamp]
        balances = [_scheduled(loan, stamp, after) for loan in active]
        return {'date': stamp, 'month': _position(anchors, stamp), 'after': after,
                'principal': sum((principal for principal, _ in balances), ZERO),
                'debt': sum((debt for _, debt in balances), ZERO),
                'flat': sum((_unpaid(loan, stamp, False) for loan in active), ZERO)
                if show_flat else None,
                'late': sum((_unpaid(loan, stamp, True) for loan in active), ZERO)
                if show_late else None}

    for stamp in dates:
        states = {}
        # A later issuance is a vertical step in the same chart, even when
        # another contract has a payment scheduled for that calendar date.
        if stamp in issue_dates and stamp != start:
            schedule.append(snapshot(stamp, False, before_issue=True))
        for after in ([False, True] if stamp in due_dates else [True]):
            point = snapshot(stamp, after)
            states[after] = point['debt']
            schedule.append(point)
        if stamp in due_dates:
            before, after = states[False], states[True]
            payment = sum((p+i for loan in loans for due, p, i in loan['payments'] if due == stamp), ZERO)
            if abs(before-after-payment) > Decimal('.0000001'):
                raise ReportError('Расчёт долга не совпал с графиком выплат на '+stamp.isoformat())
            rows.append({'date': stamp, 'before': before, 'payment': payment, 'after': after,
                         'coverage': model['pledge']-after if model['pledge'] is not None else None})
    return {'rows': rows, 'series': schedule, 'first_miss': min(due_dates),
            'last': horizon, 'end_month': _position(anchors, horizon), 'start': start,
            'loans': loans}


def _fmt(value, decimals=2):
    if value is None:
        return ''
    scaled = value/MILLION
    rounded = scaled.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
    if value and not rounded:
        decimals = 3
        rounded = scaled.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
        if not rounded:
            return '<0,001' if value > ZERO else '>−0,001'
    return f'{rounded:,.{decimals}f}'.replace(',', ' ').replace('.', ',')


def _principal_fmt(value):
    return _fmt(value, max(2, min(3, max(0, -(value/MILLION).normalize().as_tuple().exponent)))) if value is not None else ''


def _pct(value):
    return format(value.normalize(), 'f').replace('.', ',')+'%'


def _line(p, x, y, x2, y2, color, width=1, dash=()):
    p.c.saveState()
    p.c.setStrokeColor(p.HexColor(color))
    p.c.setDash(list(dash))
    p.c.setLineWidth(width)
    p.c.line(x, H-y, x2, H-y2)
    p.c.restoreState()


def _dot(p, x, y, radius, color):
    p.c.setFillColor(p.HexColor(color))
    p.c.circle(x, H-y, radius, stroke=0, fill=1)


def _center(p, text, x, y, size, bold=False, color=INK):
    width = p.stringWidth(text, 'BodyBold' if bold else 'Body', size)
    p.lab(text, x-width/2, y, size, bold, color)


def _heading(p, label, top):
    p.lab(label, L, top, 16, True, INK)
    p.lab('млн ₽', R, top, 10, color=GRAY, right=True)


def _label(p, value, x, y, width, size, bold=False, color=INK, right=False):
    while size > 8 and p.stringWidth(value, 'BodyBold' if bold else 'Body', size) > width:
        size -= .5
    if p.stringWidth(value, 'BodyBold' if bold else 'Body', size) > width:
        raise ReportError('Подпись на странице 3 не помещается: '+value)
    p.lab(value, x, y, size, bold, color, right=right)


def _cards(p, model, top, principal=None, principal_label=None):
    total = _total_principal(model) if principal is None else principal
    items = [(principal_label or ('Сумма займа' if len(model['loans']) == 1 else 'Сумма займов'), _principal_fmt(total)),
             ('Залоговая стоимость', _principal_fmt(model['pledge'])),
             (model['label'] or ('Рыночная стоимость' if model['kind'] == 'market' else TARGET_LABEL),
              _principal_fmt(model['valuation']) if model['kind'] is not None else ''),
             (TARGET_LABEL, _principal_fmt(model['target']))]
    items = [(label, amount) for label, amount in items if amount]
    if not items:
        return top
    width = (A-8*(len(items)-1))/len(items)
    for index, (label, amount) in enumerate(items):
        x = L+index*(width+8)
        p.rect(x, top, width, 63, PANEL)
        if len(items) == 4 and p.stringWidth(label, 'BodyBold', 8) > width-20:
            size = 10
            lines = _wrap(p, label, size, True, width-20)
            if len(lines) > 2:
                size = 8
                lines = _wrap(p, label, size, True, width-20)
            if len(lines) > 2:
                raise ReportError('Подпись на странице 3 не помещается: '+label)
            for i, line in enumerate(lines):
                _label(p, line, x+10, top+16+i*10, width-20, size, True, DARK)
        else:
            _label(p, label, x+10, top+19, width-20, 10.5, True, DARK)
        _label(p, amount+' млн ₽', x+10, top+48, width-20, 17, True, DARK)
    return top+63


def _display_rows(rows):
    if len(rows) <= 6:
        return rows
    last = len(rows)-1
    indexes = {0, last, *(round(last*fraction/4) for fraction in (1, 2, 3)),
               max(range(len(rows)), key=lambda index: rows[index]['payment'])}
    return [rows[index] for index in sorted(indexes)]


def _table(p, calculation, model, top, row_height):
    _heading(p, 'Долг до и после платежей', top)
    y = top+15
    has_coverage = model['pledge'] is not None
    columns = (L+7, L+203, L+294, L+399, R-9) if has_coverage else (L+7, L+236, L+376, R-9)
    labels = ('Дата', 'До платежа', 'Платёж', 'После платежа')
    if has_coverage:
        labels += ('Залог − долг*',)
    p.rect(L, y, A, row_height, '#F0F5F9')
    for index, (x, cell) in enumerate(zip(columns, labels)):
        _label(p, cell, x, y+row_height/2+4, 102, 10, True, GRAY, right=index != 0)
    y += row_height
    all_rows = calculation['rows']
    displayed = _display_rows(all_rows)
    for row in displayed:
        coverage = row['coverage']
        cells = (row['date'].strftime('%d.%m.%Y'), _fmt(row['before']), _fmt(row['payment']),
                 _fmt(row['after']))
        if has_coverage:
            cells += (('+' if coverage > ZERO and not _fmt(coverage).startswith('<') else '')+_fmt(coverage),)
        for index, (x, cell) in enumerate(zip(columns, cells)):
            _label(p, cell, x, y+row_height/2+4, 102, 11, index == 0, right=index != 0)
        y += row_height
        p.rule(L, y, R, GRID, .75)
    if has_coverage:
        p.lab('* Разница между залоговой стоимостью и долгом после платежа по графику.', L, y+21, 10, color=GRAY)
    if len(displayed) < len(all_rows):
        p.lab(f'Показано {len(displayed)} из {len(all_rows)} дат выплат. Все выплаты учтены в графике.', L, y+34, 10, color=GRAY)
        return y+63
    return y+(50 if has_coverage else 30)


def _rates(loans, key, fallback):
    rates = {loan[key] for loan in loans}
    return _pct(next(iter(rates))) if len(rates) == 1 and None not in rates else fallback


def _notes(calculation):
    loans = calculation['loans']
    all_regular = all(loan['base'] is not None for loan in loans)
    all_late = all(loan['base'] is not None and loan['elevated'] is not None for loan in loans) and any(
        loan['elevated'] > loan['base'] for loan in loans)
    lines = []
    if all_regular and calculation['first_miss'] == calculation['last']:
        lines.append(('До конца срока все сценарии совпадают. Просрочка начинается после срока погашения.', True))
    elif all_late:
        opening_note = ('До первого пропуска все сценарии совпадают. Дальше ставка меняется по каждому займу отдельно.'
                        if len(loans)>1 else 'До первого пропуска все сценарии совпадают. Затем применяется повышенная ставка.')
        lines.append((opening_note, True))
    if all_late:
        by_rates = defaultdict(lambda: defaultdict(list))
        for loan in loans:
            trigger = loan['payments'][0][0]+timedelta(days=1)
            by_rates[(loan['base'], loan['elevated'])][trigger].append(loan['principal'])
        changes = []
        for (base, elevated), by_date in by_rates.items():
            rate = ('ставка растёт с '+_pct(base)+' до '+_pct(elevated) if elevated > base
                    else 'ставка сохраняется на уровне '+_pct(base))
            terms = []
            for trigger, amounts in sorted(by_date.items()):
                subject = ('по займу на ' if len(amounts) == 1
                           else f'по {len(amounts)} займам на общую сумму ')
                terms.append(subject+_principal_fmt(sum(amounts, ZERO))+' млн ₽ с '+trigger.strftime('%d.%m.%Y'))
            changes.append(rate+' '+', '.join(terms))
        text = '¹ Если платежей нет, '+'. '.join((changes[0], *(change.capitalize() for change in changes[1:])))+'.'
        regular = {_pct(loan['base']) for loan in loans}
        usual = 'ставки '+next(iter(regular)) if len(regular) == 1 else 'обычной ставки'
        lines.append((text+' Жёлтая линия показывает долг при сохранении '+usual+'.', False))
    elif all_regular:
        lines.append(('Жёлтая линия показывает долг при сохранении обычной ставки.', False))
    lines.append(('По графику проценты между платежами начисляются по дням на остаток основного долга. '
                  'В даты выплат учтены договорные суммы.'+
                  (' После пропуска проценты начисляются на основной долг без штрафов.' if all_regular else ''), False))
    return lines


def _wrap(p, text, size, bold, width=A):
    result, current = [], ''
    for word in text.split():
        trial = (current+' '+word).strip()
        if p.stringWidth(trial, 'BodyBold' if bold else 'Body', size) > width and current:
            result.append(current)
            current = word
        else:
            current = trial
    if current:
        result.append(current)
    return result


def _chart(p, calculation, model, top):
    _heading(p, 'Долг и стоимость залога по месяцам', top)
    series = calculation['series']
    has_flat = series[-1]['flat'] is not None
    has_late = series[-1]['late'] is not None
    value_lines = []
    if model['valuation'] is not None and model['kind'] is not None and model['chart_label'] is not None:
        value_lines.append((model['valuation'], model['chart_label'], DARK, (5, 3),
                            2 if model['target'] is not None else 1.2))
    if model['target'] is not None:
        value_lines.append((model['target'], TARGET_LABEL, TARGET, (2, 4), 1.2))
    legend = [(36,'Долг по графику',PLAN,()), (162,'Основной долг',GRAY,(3,2))]
    if model['pledge'] is not None:
        legend.append((285,'Залог',PLEDGE,()))
    for x,label,color,dash in legend:
        _line(p,x,top+21,x+17,top+21,color,2,dash)
        _label(p,label,x+22,top+25,110,10)
    if has_flat or has_late:
        scenarios = []
        if has_flat:
            scenarios.append((430, _rates(calculation['loans'],'base','Обычная'), FLAT))
        if has_late:
            scenarios.append((493, _rates(calculation['loans'],'elevated','Повышенная')+'¹', LATE))
        # Distinct rates need the full legend names. Use the spare line above the plot.
        second_line = any(p.stringWidth(label, 'BodyBold', 10) > min(41, R-x-22)
                          for x,label,_ in scenarios)
        legend_y = top+42 if second_line else top+25
        heading_x = L if second_line else 363
        p.lab('Без выплат',heading_x,legend_y,10,color=INK)
        for x,label,color in scenarios:
            if second_line:
                x = 103 if color == FLAT else 200
            _line(p,x,legend_y-4,x+17,legend_y-4,color,2)
            _label(p,label,x+22,legend_y,R-x-22,10,True)
    note_rows = []
    for text, bold in _notes(calculation):
        size = 10.3 if bold else 10.4
        note_rows.append((size,bold,_wrap(p,text,size,bold)))
    note_height = sum(len(lines)*13+4 for _,_,lines in note_rows)
    bottom = min(top+265, 789-(note_height-17)-41)
    graph_top = top+63
    if bottom-graph_top < 100:
        raise ReportError('Таблица и график выплат не помещаются на третьей странице')
    xl, xr = 68, 489
    max_value = max([v for row in series for k in ('debt','flat','late') if (v := row[k]) is not None]+
                    [v for v in (model['pledge'], *(line[0] for line in value_lines)) if v is not None])
    if max_value <= 0:
        return
    x = lambda month: xl+(xr-xl)*float(month/calculation['end_month'])
    y = lambda amount: bottom-(bottom-graph_top)*float(amount/max_value)
    shape = p.c.beginPath()
    shape.moveTo(xl,H-bottom)
    for row in series:
        shape.lineTo(x(row['month']),H-y(row['debt']))
    shape.lineTo(xr,H-bottom)
    shape.close()
    p.c.setFillColor(p.HexColor('#EDF2FF'))
    p.c.drawPath(shape,stroke=0,fill=1)
    approx = float(max_value/MILLION)/7
    scale = 10**floor(log10(approx))
    step = Decimal(str(next(k*scale for k in (1,2,2.5,5,10) if k*scale >= approx)))*MILLION
    grid_value = ZERO
    while grid_value <= max_value:
        _line(p,xl,y(grid_value),xr,y(grid_value),GRID,.55)
        p.lab(format((grid_value/MILLION).normalize(),'f').replace('.',','),xl-9,y(grid_value)+3,9,color=GRAY,right=True)
        grid_value += step
    end = calculation['end_month']
    tick_step = max(1, int(end/6+Decimal('.5')))
    ticks = {Decimal(m) for m in range(0,int(end)+1,tick_step)}|{end}
    # Include due months where readable, as in the approved reference.
    for row in _display_rows(calculation['rows']):
        at = next(s['month'] for s in series if s['date'] == row['date'])
        if all(abs(x(at)-x(other)) >= 15 for other in ticks):
            ticks.add(at)
    for month in sorted(ticks):
        _line(p,x(month),bottom,x(month),graph_top,GRID,.45)
        label = 'Старт' if not month else str(int(month)) if month==int(month) else f'{float(month):.1f}'.replace('.',',')
        _center(p,label,x(month),bottom+16,9.5,color=GRAY)
    p.lab('мес.',R-5,bottom+16,9.5,color=GRAY,right=True)
    label_positions = []
    value_label_y = []
    if model['pledge'] is not None:
        yy = y(model['pledge'])
        coincident = any(model['pledge'] == line[0] for line in value_lines)
        _line(p, xl, yy, xr, yy, PLEDGE, 2.8 if coincident else 2)
    for value, label, color, dash, width in value_lines:
        yy = y(value)
        _line(p, xl, yy, xr, yy, color, width, dash)
        baseline = yy-10
        label_x, label_width, right = xl, xr-xl, False
        if value_label_y and abs(baseline-value_label_y[0]) < 14:
            remaining = xr-xl-p.stringWidth(value_lines[0][1], 'BodyBold', 10.8)-14
            if p.stringWidth(label, 'BodyBold', 8) <= remaining:
                # Close or identical values can share the space above both lines.
                baseline = min(baseline, value_label_y[0])
                label_x, label_width, right = xr, remaining, True
            else:
                baseline = max(yy+15, value_label_y[0]+14)
                if baseline > bottom-3:
                    baseline = min(yy-10, value_label_y[0]-14)
        _label(p, label, label_x, baseline, label_width, 10.8, True, color, right=right)
        value_label_y.append(baseline)
        label_positions.append((yy, _fmt(value), color))
    if model['pledge'] is not None:
        yy=y(model['pledge'])
        text='Залоговая стоимость'
        text_width=p.stringWidth(text,'BodyBold',10)
        for label_x in (xl+13, xl+90, xl+170, xl+250):
            for label_y in (min(bottom-5,yy+15), max(graph_top+12,yy-7), min(bottom-5,yy+30)):
                near=[y(point[key]) for point in series for key in ('debt','flat','late')
                      if point[key] is not None and label_x-10 <= x(point['month']) <= label_x+text_width+10]
                if all(not label_y-13 < value < label_y+3 for value in near) and all(
                        abs(label_y-baseline) >= 13 for baseline in value_label_y):
                    p.lab(text,label_x,label_y,10,True,PLEDGE)
                    break
            else:
                continue
            break
        label_positions.append((yy,_fmt(model['pledge']),PLEDGE))
    final_pre = next(s['debt'] for s in series if s['date']==calculation['last'] and not s['after'])
    added_scenario_labels = set()
    for key,color,width,dash in [('principal',GRAY,1.25,(3,2)),('flat',FLAT,2,()),('late',LATE,2,()),('debt',PLAN,2,())]:
        if series[-1][key] is None:
            continue
        selected = [s for s in series if key not in ('flat','late') or s['date']>=calculation['first_miss']]
        for one,two in zip(selected,selected[1:]):
            _line(p,x(one['month']),y(one[key]),x(two['month']),y(two[key]),color,width,dash)
        if key in ('flat','late'):
            for row in selected[1:]:
                _dot(p,x(row['month']),y(row[key]),2.4 if row['month']==end else 1.4,color)
            endpoint = selected[-1][key]
            if endpoint != final_pre and endpoint not in added_scenario_labels:
                label_positions.append((y(endpoint),_fmt(endpoint),'#946800' if key=='flat' else '#BE4306'))
                added_scenario_labels.add(endpoint)
        elif key=='debt':
            for row in selected:
                major = row['date'] in {calculation['start'],*(r['date'] for r in calculation['rows'])}
                _dot(p,x(row['month']),y(row[key]),3.3 if major else 2,'#FFFFFF')
                _dot(p,x(row['month']),y(row[key]),2.65 if major else 1.4,color)
            label_positions.extend(((y(final_pre),_fmt(final_pre),PLAN),(y(selected[-1][key]),'0 ₽',PLAN)))
    opening = series[0]['principal']
    p.lab(_principal_fmt(opening),xl+3,max(graph_top+13,y(opening)-12),10,True,DARK)
    if has_late:
        plotted = []
        for loan in sorted(calculation['loans'], key=lambda item:item['payments'][0][0]):
            due=loan['payments'][0][0]
            if due in plotted or due == calculation['last']:
                continue
            plotted.append(due)
            row=next(s for s in series if s['date']==due)
            xx, yy=x(row['month']),y(row['late'])
            offset=44-14*((len(plotted)-1)%3)
            label=(due+timedelta(days=1)).strftime('%d.%m.%y')
            if xx>xr-22:
                xx_label=xx-18
            else:
                xx_label=xx+(-9 if len(plotted)%2 else 13)
            mark_y=max(graph_top+10,yy-offset)
            value_levels = [y(line[0]) for line in value_lines]
            for candidate in (mark_y, mark_y+13, mark_y-13, mark_y+26, mark_y-26):
                if (graph_top+10 <= candidate <= yy-10 and
                        all(not candidate-10 < level < candidate+3 for level in value_levels) and
                        all(abs(candidate-baseline) >= 13 for baseline in value_label_y)):
                    mark_y = candidate
                    break
            _line(p,xx,mark_y+4,xx,yy-4,'#C06625',.8,(2,2))
            _center(p,label,xx_label,mark_y,9,True,'#A24A13')
    positions=[]
    for exact,label,color in sorted(label_positions):
        placed=max(exact, positions[-1][1]+15 if positions else graph_top)
        positions.append((exact,placed,label,color))
    if positions[-1][1]>bottom+2:
        limit=bottom+2
        for index in reversed(range(len(positions))):
            exact,placed,label,color=positions[index]
            placed=min(placed,limit)
            positions[index]=(exact,placed,label,color)
            limit=placed-15
    for exact,placed,label,color in positions:
        if abs(exact-placed)>1:
            _line(p,xr,exact,xr+11,placed,color,1)
        _label(p,label,xr+12,placed+4,R-xr-12,11.5,True,color)
    baseline=bottom+41
    for size,bold,lines in note_rows:
        for text in lines:
            p.lab(text,L,baseline,size,bold,DARK if bold else GRAY)
            baseline+=13
        baseline+=4


def _known_values(model, data):
    """Display sourced package valuations even when the form section is incomplete."""
    model = dict(model)
    if 'properties' in data:
        if model['pledge'] is None:
            pledge = value_for(data, 'pledge')
            model['pledge'] = Decimal(str(pledge)) if pledge is not None else None
        if model['kind'] in (None, 'market') and (model['valuation'] is None or model['kind'] is None):
            market = value_for(data, 'market')
            if market is not None:
                model.update(kind='market', valuation=Decimal(str(market)),
                             label='Рыночная стоимость', chart_label='Рыночная стоимость')
    return model


def _facts(p, rows, title, top):
    if not rows:
        return top
    p.lab(title, L, top+15, 15, True, INK)
    y = top+25
    for label, value in rows:
        p.rule(L, y, R, GRID, .75)
        height = max(p.para(label, L, y+5, 147, 10.5, True, GRAY, justify=False),
                     p.para(value, L+159, y+5, A-159, 11, justify=False))
        y += height+10
    p.rule(L, y, R, GRID, .75)
    return y+17


def _partial_terms(model, principal):
    groups = defaultdict(list)
    for index, loan in enumerate(model['loans'], 1):
        terms = []
        if loan['principal'] is not None and (len(model['loans']) > 1 or loan['principal'] != principal):
            terms.append('Основной долг '+_principal_fmt(loan['principal'])+' млн ₽')
        if loan['issue'] is not None:
            terms.append('Выдача '+loan['issue'].strftime('%d.%m.%Y'))
        if loan['base'] is not None:
            terms.append('Ставка '+_pct(loan['base'])+' годовых')
        if loan['elevated'] is not None:
            terms.append('При просрочке '+_pct(loan['elevated'])+' годовых')
        dates = [due for due, _, _ in loan['payments'] if due is not None]
        if dates:
            terms.append('Указанная дата выплаты '+dates[0].strftime('%d.%m.%Y') if len(dates) == 1
                         else 'Указанные даты выплат с '+dates[0].strftime('%d.%m.%Y')+
                         ' по '+dates[-1].strftime('%d.%m.%Y'))
        if terms:
            groups[tuple(terms)].append(index)
    return [('Договор '+str(indexes[0]) if len(indexes) == 1 else 'Договоры '+', '.join(map(str, indexes)),
             '. '.join(terms)+'.') for terms, indexes in groups.items()]


def _partial_payments(model):
    rows = []
    for index, loan in enumerate(model['loans'], 1):
        for payment_index, (due, principal, interest) in enumerate(loan['payments'], 1):
            if principal is None and interest is None:
                continue
            label = (due.strftime('%d.%m.%Y') if due is not None else f'Платёж {payment_index}')
            if len(model['loans']) > 1:
                label += f', договор {index}'
            components = []
            if principal is not None:
                components.append('Основной долг '+_principal_fmt(principal)+' млн ₽')
            if interest is not None:
                components.append('Проценты '+_principal_fmt(interest)+' млн ₽')
            rows.append((label, '. '.join(components)+'.', (principal or ZERO)+(interest or ZERO)))
    if len(rows) <= 6:
        return [(label, value) for label, value, _ in rows], len(rows)
    last = len(rows)-1
    indexes = {0, last, *(round(last*fraction/4) for fraction in (1, 2, 3)),
               max(range(len(rows)), key=lambda index: rows[index][2])}
    return [(rows[index][0], rows[index][1]) for index in sorted(indexes)], len(rows)


def gallery_link_title(review):
    gallery = review.get('gallery', {})
    has_map = bool(gallery.get('map'))
    has_photos = any(group.get('photos') for group in gallery.get('groups', []))
    if has_map and has_photos:
        return 'Карта и фототаблица объекта залога'
    if has_map:
        return 'Карта объекта залога'
    if has_photos:
        return 'Фототаблица объекта залога'
    return 'Объект залога'


def _partial(p, review, model, top):
    cover = p.data.get('sections', {}).get('cover', {}).get('fields', {})
    confirmed_principal = fact_amount(cover.get('amount', {}))
    confirmed_principal = Decimal(str(confirmed_principal)) if confirmed_principal is not None else None
    total = _total_principal(model)
    principal = confirmed_principal if confirmed_principal is not None else total
    label = ('Сумма по условиям займа' if confirmed_principal is not None
             else 'Сумма по указанным договорам')
    end = _cards(p, model, top, principal, label)
    top = end+17 if end > top else top
    terms = _partial_terms(model, principal)
    top = _facts(p, terms, 'Известные условия займа', top)
    rows, count = _partial_payments(model)
    top = _facts(p, rows, 'Известные выплаты', top)
    if len(rows) < count:
        p.lab(f'Показано {len(rows)} из {count} строк с известными суммами.', L, top-6, 10, color=GRAY)
        top += 13
    summary = review.get('cover', {})
    project = p.data.get('sections', {}).get('project', {}).get('fields', {})
    purpose = summary.get('project_summary') or _project_value(project.get('purpose'))
    security = summary.get('collateral_summary') or _project_value(cover.get('security_terms'))
    context = [(label, value) for label, value in (('Обеспечение', security), ('Цель займа', purpose))
               if isinstance(value, str) and value.strip()]
    top = _facts(p, context, 'Обеспечение и проект' if security and purpose else
                 'Сведения об обеспечении' if security else 'Сведения о проекте', top)
    if top+14 > 789:
        raise ReportError('Сведения о займе и ссылка на карту не помещаются на третьей странице')
    p.link(gallery_link_title(review),'album',L,top+7,numbered=True)


def render(p, review):
    """Draw the approved third page using only available facts and calculations."""
    model, _ = _read(review)
    calculation = calculate(review)
    model = _known_values(model, p.data)
    p.new('collateral','Долг и стоимость залога',category='Обеспечение')
    top=max(p.t,118)
    if calculation is None:
        _partial(p, review, model, top)
        return
    if model['pledge'] is not None:
        for row in calculation['rows']:
            row['coverage'] = model['pledge']-row['after']
    _cards(p,model,top)
    count=len(_display_rows(calculation['rows']))
    row_height=25 if count<=3 else max(17,25-(count-3)*2)
    link_y=_table(p,calculation,model,top+97,row_height)
    p.link(gallery_link_title(review),'album',L,link_y-1,numbered=True)
    p.rule(L,link_y+13,R,GRID,.75)
    _chart(p,calculation,model,link_y+36)
