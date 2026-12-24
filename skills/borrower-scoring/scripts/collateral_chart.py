"""Dated collateral observations and the project's single principal series."""
from datetime import date


SERIES = ('debt', 'market', 'pledge')
KNOWN = {'confirmed', 'calculated'}


def known(fact):
    return fact['value'] if fact['status'] in KNOWN else None


def rows_from_property(item, *, include_debt=True, add_observations=True, observed_by=None):
    rows = {}
    previous = ''
    for entry in item['debt_chart']:
        day = known(entry['date'])
        if day is None or observed_by is not None and day > observed_by:
            continue
        if day <= previous:
            raise ValueError('Даты графика должны возрастать')
        previous = day
        rows[day] = {key: known(entry[key]) for key in SERIES if include_debt or key != 'debt'}
    if add_observations:
        fields = item['fields']
        for key in ('market', 'pledge'):
            fact, day = property_valuation(item, key)
            if day is not None and (observed_by is None or day <= observed_by):
                add_observation(rows, key, fact, day)
    return rows


def property_valuation(item, key):
    fields = item['fields']
    if key == 'market':
        return fields['market_value'], known(fields['valuation_date'])
    pledge = fields['pledge_value']
    return pledge, pledge.get('as_of')


def add_observation(rows, key, fact, day):
    value = known(fact)
    if day is None or value is None:
        return
    row = rows.setdefault(day, {})
    previous = row.get(key)
    if previous is not None and previous != value:
        raise ValueError('Разные значения оценки обеспечения на одну дату')
    row[key] = value


def package_rows(data, items, plan):
    current = data['as_of']
    rows = rows_from_property(items[0], include_debt=False, observed_by=current) if len(items) == 1 else {}
    for point in plan:
        rows.setdefault(point['date'], {})['debt'] = point['principal']
    # For an archived undated package valuation, reuse a single corroborated
    # date of the same observation. Never add values of different objects.
    for key in ('market', 'pledge'):
        fact = data['project_return']['valuations'][key]
        if known(fact) is None or (len(items) == 1 and any(row.get(key) is not None for row in rows.values())):
            continue
        day = fact.get('as_of')
        if day is None:
            dates = set()
            for item in items:
                observation, observed = property_valuation(item, key)
                if (observed is not None and known(observation) == known(fact)
                        and set(observation['sources']) == set(fact['sources'])):
                    dates.add(observed)
            if len(dates) == 1:
                day = dates.pop()
        if day is not None and day <= current:
            add_observation(rows, key, fact, day)
    return rows


def dated_series(rows):
    """Preserve the holes between observations and the contractual zero."""
    return [(date.fromisoformat(day), values)
            for day, values in sorted(rows.items())]


def has_points(rows):
    return any(value is not None for _, values in rows for value in values.values())


def coverage_inputs(data):
    """Use one scenario and one pair of valuations for the entire security package."""
    items = data['properties']
    points = data['sections']['project'].get('coverage', [])
    if not items:
        if points:
            raise ValueError('График обеспечения требует объект залога')
        return None, []
    if len(items) == 1:
        fields = items[0]['fields']
        values = [known(fields[key]) for key in ('market_value','pledge_value')]
    else:
        bundle = data.get('project_return', {}).get('valuations', {})
        values = [known(bundle[k]) if k in bundle else None for k in ('market','pledge')]
    missing = [label for label,v in zip(('рыночная оценка','залоговая стоимость'),values)
               if type(v) not in (int,float) or v <= 0]
    if not points:
        return None, missing + ['график выдач и погашения с процентами','расчёт при просрочке']
    rows = []
    for row in points:
        month, before, plan, late = (known(row[k]) for k in ('month','before','plan','late'))
        if (type(month) is not int or month != len(rows)
                or any(type(v) not in (float,int) or v < 0 for v in (before,plan,late))
                or any(row[k].get('unit') != '₽' for k in ('before','plan','late'))
                or late < plan):
            raise ValueError('Проверьте последовательность месяцев и суммы долга в рублях')
        rows.append((month, before, plan, late))
    if (rows[0][2] <= 0 or rows[0][3] != rows[0][2] or rows[0][1] != 0
            or not any(r[2] == 0 for r in rows)):
        raise ValueError('Проверьте сумму выдачи и полное погашение по графику')
    due = next(i for i,_,plan,_ in rows if plan == 0)
    if due == len(rows)-1 or rows[due][1] <= 0 or rows[due][3] <= 0 or any(
            before or plan for _,before,plan,_ in rows[due+1:]):
        raise ValueError('Нужны срок погашения и сценарий просрочки после срока')
    agreed = data['sections']['cover']['fields']
    term = agreed['term']
    if known(term) is not None and term.get('unit') in {'мес.','мес','месяцев'} and isinstance(known(term),(int,float)) and known(term)!=due:
        raise ValueError('Срок погашения на графике не совпадает с условиями займа')
    return (None if missing else (rows,due,*values)), missing
