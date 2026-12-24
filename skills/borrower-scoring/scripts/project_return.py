"""Project deal cash and debt scenarios. Separate from existing-debt coverage.

Simple interest, explicit payment allocation, Decimal arithmetic, final rounding
half-up to kopecks. Dates and rates must come from the supplied deal terms.
"""
from __future__ import annotations
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

VERSION = 'project-return-1.2'
CENT = Decimal('0.01')
ZERO = Decimal(0)
PAYMENT_PARTS = ('principal', 'interest', 'charges')


class ProjectReturnError(ValueError):
    pass


def planned_principal(events, schedule):
    """Closing principal by contractual date, without assuming money from a sale."""
    groups = (('tranches', 'amount', events['tranches']),
              ('executed', 'principal', events['repayments']),
              ('scheduled', 'principal', schedule or []))
    grouped = {}
    opening_known = True
    for group, field, rows in groups:
        for row in rows:
            day, amount = row['date'], row[field]
            if day is None:
                opening_known = opening_known and amount == ZERO
                continue
            amount_groups = grouped.setdefault(day, {'tranches': [], 'executed': [], 'scheduled': []})
            amount_groups[group].append(amount)
    balance = ZERO if opening_known else None
    output = []
    for day, totals in sorted(grouped.items()):
        if balance is not None and all(value is not None for values in totals.values() for value in values):
            # Executed principal on the same date counts against the scheduled
            # amount. An earlier payment needs an updated schedule if they conflict.
            paid = max(sum(totals['executed'], ZERO), sum(totals['scheduled'], ZERO))
            balance += sum(totals['tranches'], ZERO) - paid
            if balance < ZERO:
                balance = None
        else:
            balance = None
        output.append({'date': day.isoformat(), 'principal': None if balance is None else float(balance)})
    return output


def calculate(raw, sources, validate_fact):
    def obj(value, keys, where, *, optional=()):
        if not isinstance(value, dict) or not set(keys) <= value.keys() <= set(keys).union(optional):
            raise ProjectReturnError(where + ': неверные поля объекта')
    def rows(value, where):
        if not isinstance(value, list) or len(value) > 1000:
            raise ProjectReturnError(where + ': нужен массив до 1000 записей')
        return value
    def field(value, kind, where):
        if not isinstance(value, dict):
            raise ProjectReturnError(where + ': требуется факт, неизвестное задайте status missing и value null')
        f = validate_fact(value, sources, where)
        if f['status'] not in {'confirmed', 'calculated'}:
            return None
        value = f['value']
        if kind == 'money' or kind == 'rate':
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ProjectReturnError(where + ': требуется число')
            number = Decimal(str(value))
            if number < 0 or (kind == 'money' and number != number.quantize(CENT)):
                raise ProjectReturnError(where + ': нужно неотрицательное число, сумма до копейки')
            return number
        if kind == 'date':
            try:
                d = date.fromisoformat(value)
                if d.isoformat() != value: raise ValueError()
                return d
            except (TypeError, ValueError):
                raise ProjectReturnError(where + ': нужна дата YYYY-MM-DD') from None
        if not isinstance(value, str) or not value.strip():
            raise ProjectReturnError(where + ': требуется текст')
        return value
    obj(raw, {'schema_version','repayment_source','day_count','issue_day','repayment_day',
              'opening_cash','tranches','repayments','rates','costs','receipts','debt_charges',
              'valuations','scenarios'}, 'project_return', optional=('scheduled_repayments','cost_basis'))
    if raw.get('schema_version') != 1:
        raise ProjectReturnError('project_return.schema_version: требуется 1')
    terms = {key: field(raw.get(key), 'money' if key == 'opening_cash' else 'text', key)
             for key in ('repayment_source','day_count','issue_day','repayment_day','opening_cash')}
    for key, allowed in [('day_count', {'actual_365_fixed','actual_366_fixed','actual_actual'}),
                         ('issue_day', {'include','exclude'}), ('repayment_day', {'include','exclude'})]:
        if terms[key] is not None and terms[key] not in allowed:
            raise ProjectReturnError(key + ': неподдерживаемое условие')
    spec = {'tranches': {'date':'date','amount':'money'},
            'repayments': {'date':'date','principal':'money','interest':'money','charges':'money'},
            'rates': {'date':'date','annual_percent':'rate','basis':'text'},
            'costs': {'date':'date','amount':'money','basis':'text'},
            'receipts': {'date':'date','amount':'money','basis':'text'},
            'debt_charges': {'date':'date','amount':'money','basis':'text'}}
    if 'scheduled_repayments' in raw:
        spec['scheduled_repayments'] = spec['repayments']
    events = {}
    for group, keys in spec.items():
        events[group] = []
        for i, row in enumerate(rows(raw.get(group), group)):
            obj(row, keys, group)
            events[group].append({key: field(row.get(key), kind, f'{group}[{i}].{key}') for key,kind in keys.items()})
    schedule = events.pop('scheduled_repayments', None)
    if not events['tranches'] or not events['rates']:
        raise ProjectReturnError('Нужны транши и условия ставки, неизвестное обозначайте missing')
    rates = events['rates']
    dates = [row['date'] for row in rates if row['date'] is not None]
    if len(dates) != len(set(dates)):
        raise ProjectReturnError('Повтор даты изменения ставки')
    obj(raw.get('valuations'), {'market','pledge','cost'}, 'valuations')
    valuations = {key:field(raw['valuations'].get(key),'money','valuations.'+key) for key in ('market','pledge','cost')}
    if 'cost_basis' in raw:
        basis = raw['cost_basis']
        obj(basis, {'kind','scope'}, 'cost_basis', optional=('included_land',))
        kind = basis['kind']
        if kind not in ('construction_estimate', 'full_project_cost'):
            raise ProjectReturnError('cost_basis.kind: неизвестное основание затрат')
        if field(basis['scope'], 'text', 'cost_basis.scope') is None:
            raise ProjectReturnError('cost_basis.scope: нужен подтверждённый состав затрат')
        if kind == 'full_project_cost':
            land = field(basis.get('included_land'), 'money', 'cost_basis.included_land')
            if land is None or valuations['cost'] is None or land > valuations['cost']:
                raise ProjectReturnError('cost_basis.included_land: укажите стоимость земли в составе полной себестоимости')
        elif 'included_land' in basis:
            raise ProjectReturnError('cost_basis.included_land: применимо к полной себестоимости проекта')
    refs = set()
    def collect(value):
        if isinstance(value, dict):
            if 'status' in value: refs.update(value.get('sources', []))
            for item in value.values(): collect(item)
        elif isinstance(value,list):
            for item in value: collect(item)
    # Scope documents describe the valuation line, not the scenario cash flows.
    for key, terms_input in raw.items():
        if key != 'cost_basis':
            collect(terms_input)
    refs = sorted(refs)
    def money(value): return None if value is None else float(value.quantize(CENT, rounding=ROUND_HALF_UP))
    def output(value, reason, derivation):
        return {'status':'missing','value':None,'sources':refs,'reason':reason} if value is None else {
            'status':'calculated','value':money(value),'sources':refs,'unit':'₽','derivation':derivation}
    scenarios = {}
    for i, scenario in enumerate(rows(raw.get('scenarios'), 'scenarios')):
        obj(scenario, {'id','label','date','sale_date','sale_amount','sale_expenses'}, 'scenario',
            optional=('settle_scheduled',))
        sid = scenario.get('id')
        if sid not in {'on_time','late'} or sid in scenarios:
            raise ProjectReturnError('Сценарии: уникальные id on_time и late')
        s = {key:field(scenario.get(key), kind, f'scenarios[{i}].{key}') for key,kind in
             [('label','text'),('date','date'),('sale_date','date'),('sale_amount','money'),('sale_expenses','money')]}
        settle = scenario.get('settle_scheduled', False)
        if not isinstance(settle, bool) or settle and schedule is None:
            raise ProjectReturnError('settle_scheduled: требуется логическое значение и график платежей')
        scenarios[sid] = {**s, 'settle_scheduled': settle}
    if set(scenarios) != {'on_time','late'}:
        raise ProjectReturnError('Нужны оба сценария on_time и late')
    if schedule is not None:
        # The contract sets the no-sale snapshot; the forecast date only adds a sale scenario.
        maturity = (max(row['date'] for row in schedule)
                    if schedule and all(row['date'] is not None for row in schedule) else None)
        late = scenarios['late']
        if maturity is not None and late['sale_date'] is not None:
            if late['sale_date'] <= maturity:
                raise ProjectReturnError('Дата поздней продажи должна быть после срока по графику')
            scenarios['late_sale'] = {**late, 'date': late['sale_date'], 'label': 'Продажа после срока платежа'}
        scenarios['late'] = {**late, 'date': maturity, 'label': 'Без продажи на дату погашения',
                             'sale_date': None, 'sale_amount': None, 'sale_expenses': None}

    def payment_parts(entries):
        return {key: sum((row[key] for row in entries), ZERO) for key in PAYMENT_PARTS}

    def net_due(due, paid):
        return {key: max(ZERO, due[key] - paid[key]) for key in PAYMENT_PARTS}

    def accrue(principal, tranche, paid_principal, rate, denominator):
        base = principal + (tranche if terms['issue_day'] == 'include' else ZERO)
        if terms['repayment_day'] == 'exclude':
            # Repayment reduces old interest-bearing principal first. A part
            # settling an excluded same-day tranche cannot make the base negative.
            base = max(ZERO, base - paid_principal)
        return base * rate / Decimal(100) / Decimal(denominator)

    results = []
    for sid, s in scenarios.items():
        at = s['date']
        without_sale = schedule is not None and sid == 'late'
        debt = available = balance = interest = principal = charges = None
        trace = []
        # A known later date makes the event irrelevant to this snapshot. An
        # unknown date can still fall inside it and must retain its limitation.
        scoped = {group:[row for row in entries if at is None or row['date'] is None or row['date']<=at]
                  for group,entries in events.items()}
        def cash_on(day):
            if day is None or terms['opening_cash'] is None:
                return None
            groups = ('tranches', 'repayments', 'costs', 'receipts')
            entries = {group: [row for row in scoped[group] if row['date'] is None or row['date'] <= day]
                       for group in groups}
            if any(value is None for group in groups for row in entries[group] for value in row.values()):
                return None
            sale = ZERO
            if not without_sale:
                if s['sale_date'] is None:
                    return None
                if s['sale_date'] <= day:
                    if s['sale_amount'] is None or s['sale_expenses'] is None:
                        return None
                    sale = s['sale_amount'] - s['sale_expenses']
            return (terms['opening_cash'] + sum((row['amount'] for row in entries['tranches'] + entries['receipts']), ZERO)
                    - sum((row['amount'] for row in entries['costs']), ZERO)
                    - sum(payment_parts(entries['repayments']).values()) + sale)

        schedule_in_scope = [row for row in schedule or ()
                             if at is None or row['date'] is None or row['date'] <= at]
        due_by_date = {}
        for row in schedule_in_scope:
            if row['date'] is not None:
                due_by_date.setdefault(row['date'], []).append(row)
        settle = s['settle_scheduled'] and bool(schedule_in_scope)
        modeled_spent = modeled_today = ZERO
        conflicting_dates = []
        model_unknown = settle and any(value is None for row in schedule_in_scope for value in row.values())
        debt_keys = ('tranches','repayments','rates','debt_charges')
        debt_known = at is not None and all(terms[k] is not None for k in ('day_count','issue_day','repayment_day')) and all(
            all(v is not None for v in row.values()) for g in debt_keys for row in scoped[g])
        model_unknown |= settle and not debt_known
        if debt_known and not model_unknown:
            if not scoped['tranches']:
                raise ProjectReturnError('Дата сценария предшествует первому траншу')
            first = min(row['date'] for row in scoped['tranches'])
            if at < first or (at-first).days > 3660:
                raise ProjectReturnError('Дата сценария должна быть от первого транша до 10 лет после него')
            if not scoped['rates'] or min(row['date'] for row in scoped['rates']) > first:
                raise ProjectReturnError('Не задана ставка с первого транша')
            if any(row['date'] < first for g in ('repayments','debt_charges') for row in scoped[g]):
                raise ProjectReturnError('Платёж или начисление раньше первого транша')
            principal = interest = charges = ZERO
            active_rates = sorted(scoped['rates'], key=lambda row:row['date'])
            day = first
            while day <= at:
                tranche = sum((r['amount'] for r in scoped['tranches'] if r['date']==day), ZERO)
                payments = [r for r in scoped['repayments'] if r['date']==day]
                paid = payment_parts(payments)
                modeled_today = ZERO
                new_charges = sum((r['amount'] for r in scoped['debt_charges'] if r['date']==day), ZERO)
                rate = [r for r in active_rates if r['date']<=day][-1]['annual_percent']
                denominator = (366 if (day.replace(month=12,day=31)-day.replace(month=1,day=1)).days==365 else 365) if terms['day_count']=='actual_actual' else (365 if terms['day_count']=='actual_365_fixed' else 366)
                due = due_by_date.get(day)
                if due and all(value is not None for row in due for value in row.values()):
                    parts = payment_parts(due)
                    pending = net_due(parts, paid)
                    requested = sum(pending.values())
                    if requested:
                        candidate = {key: paid[key] + pending[key] for key in PAYMENT_PARTS}
                        candidate_interest = interest + accrue(principal, tranche, candidate['principal'],
                                                               rate, denominator)
                        # An earlier execution can change the debt without amending
                        # the supplied schedule. Keep the nominal due visible and
                        # withhold coverage until the payment allocation is known.
                        if (candidate['principal'] > principal + tranche
                                or candidate['interest'] > candidate_interest.quantize(CENT, rounding=ROUND_HALF_UP)
                                or candidate['charges'] > charges + new_charges):
                            conflicting_dates.append(day)
                        elif settle:
                            cash = cash_on(day)
                            if cash is None:
                                model_unknown = True
                                break
                            if cash - modeled_spent >= requested:
                                paid = candidate
                                modeled_today = requested
                                modeled_spent += requested
                paid_principal, paid_interest, paid_charges = (paid[key] for key in PAYMENT_PARTS)
                if paid_principal > principal + tranche:
                    raise ProjectReturnError('Погашение превышает выданный основной долг')
                interest += accrue(principal, tranche, paid_principal, rate, denominator)
                charges += new_charges
                principal += tranche - paid_principal
                rounded_interest = interest.quantize(CENT, rounding=ROUND_HALF_UP)
                if principal < ZERO or paid_interest > rounded_interest or paid_charges > charges:
                    raise ProjectReturnError('Платёж превышает соответствующую часть долга')
                # Only a full rounded payment can settle fractional kopecks.
                interest = ZERO if paid_interest and paid_interest == rounded_interest else interest - paid_interest
                charges -= paid_charges
                if tranche or payments or modeled_today or new_charges or day==at or any(r['date']==day for r in scoped['rates']):
                    event = {'date':day.isoformat(),'tranche':money(tranche),'principal_paid':money(paid_principal),
                             'interest_paid':money(paid_interest),'charges_paid':money(paid_charges),
                             'annual_percent':float(rate),'principal':money(principal),
                             'unpaid_interest':money(interest),'charges':money(charges)}
                    if schedule is not None:
                        event['modeled_payment'] = money(modeled_today)
                    trace.append(event)
                day += timedelta(days=1)
            if not model_unknown:
                debt = principal + interest + charges

        cash = cash_on(at)
        if cash is not None and not model_unknown:
            available = cash - modeled_spent
        if debt is not None and available is not None: balance = available-debt
        labels={'actual_365_fixed':'фактические дни / 365','actual_366_fixed':'фактические дни / 366',
                'actual_actual':'фактические дни / число дней в соответствующем году','include':'включён','exclude':'исключён',None:'не подтверждено'}
        formula = ('Простые проценты по дневному остатку; '+labels[terms['day_count']]+
                   '; день выдачи '+labels[terms['issue_day']]+'; день погашения '+labels[terms['repayment_day']]+
                   '. Округление итогов до копеек, половина копейки вверх. Долг = основной долг + неуплаченные проценты + начисленные удержания. '+
                   'Деньги = начальный остаток + транши + прочие поступления + продажа до даты сценария - расходы - ранее уплаченный долг. Остаток = деньги - долг.')
        if schedule is not None:
            formula += (' Платёж уменьшает долг и денежный остаток при исполнении или включении в модель.'
                        ' Непокрытый платёж = часть платежа на эту дату, для которой не хватило доступных денег.'
                        ' При расхождении графика с остатками долга нужен уточнённый график.')
        model_reason = 'Нет данных о сумме или исполнении платежа по модели'
        result = {'id':sid,'label':s['label'],'date':at.isoformat() if at else None,
                  'sale_date':s['sale_date'].isoformat() if s['sale_date'] else None,
                  'sale_amount':money(s['sale_amount']),'sale_expenses':money(s['sale_expenses']),
                  'debt':output(debt, model_reason if model_unknown else
                                'Не подтверждены дата, транши, платежи или условия начисления', formula),
                  'available':output(available, model_reason if model_unknown else
                                     'Не подтверждены дата, поступления, расходы или остаток денег', formula),
                  'balance':output(balance,'Не определены долг либо доступные деньги',formula),
                  'trace':trace,'derivation':formula}
        if schedule is not None:
            scheduled_due = uncovered = None
            conflict_reason = 'Платёж по графику превышает остаток одной или нескольких частей долга'
            due = due_by_date.get(at)
            if due and all(row['date'] is not None for row in schedule_in_scope) and all(
                    value is not None for row in due for value in row.values()):
                parts = payment_parts(due)
                scheduled_due = sum(parts.values())
                executed = [row for row in scoped['repayments'] if row['date'] == at]
                if available is not None and at not in conflicting_dates:
                    unpaid = sum(net_due(parts, payment_parts(executed)).values()) - modeled_today
                    uncovered = max(ZERO, unpaid - max(ZERO, available))
            result.update(
                scheduled_due=output(scheduled_due,'Нет суммы платежа по графику на эту дату',
                                     'Сумма основного долга, процентов и удержаний к уплате по графику на дату расчёта.'),
                uncovered_payment=output(uncovered, conflict_reason if at in conflicting_dates else
                                         'Не определены платёж по графику либо доступные деньги',
                                         'Платёж по графику за вычетом уплаты и доступных денег на дату расчёта.'),
                modeled_payment=output(modeled_spent if at and not model_unknown and not (settle and conflicting_dates)
                                       else None, conflict_reason if settle and conflicting_dates else
                                       'Не определены дата расчёта или исполнение платежа по модели',
                                       'Сумма платежей по графику, включённых в сценарий при достаточном денежном остатке.'),
                schedule_conflicts=[day.isoformat() for day in conflicting_dates])

        results.append(result)
    return {'version':VERSION,'repayment_source':terms['repayment_source'], 'valuations':{k:money(v) for k,v in valuations.items()},
            'scenarios':results,'principal_schedule':planned_principal(events, schedule),
            'sources':refs,'forecast_note':'Продажа и будущие поступления являются сценарием, их получение не гарантировано. '+
            'Расчёт относится к проектной сделке; покрытие прежних обязательств на шесть месяцев рассчитывается отдельно.'}


def apply(report, result):
    """Replace potentially stale scenario facts with the result of supplied terms."""
    for section in ('project','conclusion'):
        report['sections'][section]['fields']['repayment_source'] = deepcopy(report['project_return']['repayment_source'])
    for s in result['scenarios']:
        if s['id'] == 'late_sale':
            continue
        key = 'sale_on_time_balance' if s['id']=='on_time' else 'late_sale_balance'
        for section in ('project','conclusion'):
            report['sections'][section]['fields'][key] = deepcopy(s['balance'])
