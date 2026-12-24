"""The versioned questionnaire for the current investor form."""
from hashlib import sha256
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import re

from render_report import ReportError, parse_json

VERSION = 'investor-0.8-seven-v2'
LAYOUT_VERSION = 'investor-0.8-v2'
SECTIONS = ('cover', 'project', 'exposure', 'gallery', 'parties', 'summary')


def current(review):
    return isinstance(review, dict) and review.get('_version') == VERSION


def empty():
    return {'_version': VERSION, '_sources': {key: [] for key in SECTIONS}}


def skeleton(raw):
    from investor_start24 import template as start
    from investor_exposure import template as exposure
    from investor_gallery import template as gallery
    from investor_summary import template as summary

    source = parse_json(raw)
    sections = {**start(), 'exposure': exposure(), **gallery(), 'summary': summary()}
    if tuple(sections) != SECTIONS:
        raise ReportError('Нарушена структура шаблона формы инвестора')
    return {'version': VERSION, 'report_id': source['report_id'],
            'input_sha256': sha256(raw).hexdigest(),
            'sources': {key: [] for key in SECTIONS}, 'sections': sections}


def read(raw, form):
    from investor_seven import check_values

    source = parse_json(raw)
    if (form['version'] != VERSION or form['report_id'] != source['report_id']
            or form['input_sha256'] != sha256(raw).hexdigest()):
        raise ReportError('Ответы относятся к другой сделке или редакции исходных данных')
    sections, links = form['sections'], form['sources']
    if any(not isinstance(obj, dict) or set(obj) != set(SECTIONS) for obj in (sections, links)):
        raise ReportError('Нужны шесть разделов семистраничной формы и их источники')
    known = {item['id'] for item in source['sources']}
    for key, fields in sections.items():
        ids = links[key]
        if (not isinstance(fields, dict) or not isinstance(ids, list)
                or any(not isinstance(i, str) or i not in known for i in ids)
                or len(ids) != len(set(ids)) or (fields and not ids)):
            raise ReportError('Проверьте ответы и источники раздела ' + key)
    check_values(sections)
    statements = sections['parties'].get('related_bfo', [])
    if not isinstance(statements, list) or any(
            not isinstance(row, dict) or row.get('source_id') not in links['parties'] for row in statements):
        raise ReportError('Укажите источник БФО в перечне источников раздела parties')
    return {'_version': VERSION, '_sources': links, **sections}


CENT = Decimal('0.01')
EVENTS = {
    'roof_design': 'Согласование проекта замены кровли',
    'water_application': 'Подача заявки на получение технических условий водоснабжения и водоотведения',
    'purchase': 'Регистрация перехода права собственности',
    'power_application': 'Подача заявки на получение технических условий подключения к электросетям',
    'facade': 'Согласование изменения внешнего облика здания',
    'sale': 'Плановая продажа помещений',
}
SHORTHAND = re.compile(r'ACT\s*/\s*ACT|подач[аи] на воду|документы на \d+\s*квт|документация кровли|ремонт, конструктив', re.I)


def _date(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ReportError('Нужна календарная дата в формате ГГГГ-ММ-ДД') from None


def _positive(value):
    if type(value) not in (int, float, Decimal) or not Decimal(str(value)).is_finite() or value <= 0:
        raise ReportError('Ожидается положительное число')
    return Decimal(str(value))


def infer_issue(principal, rate, due, interest):
    """Solve for the unique calendar day, accepting one cent of schedule rounding."""
    from investor_exposure import _year_fraction
    daily_base = _positive(principal) * _positive(rate) / 100
    target = _positive(interest)
    end = _date(due)

    def accrued(days):
        return (daily_base * _year_fraction(end - timedelta(days=days), end)).quantize(CENT, ROUND_HALF_UP)

    lo, hi = 1, min(366 * 100, end.toordinal()-1)
    while lo < hi:
        mid = (lo + hi) // 2
        if accrued(mid) < target - CENT:
            lo = mid + 1
        else:
            hi = mid
    if not hi or abs(accrued(lo)-target) > CENT or (
            lo + 1 < end.toordinal() and abs(accrued(lo+1)-target) <= CENT):
        raise ReportError('По первому платежу нельзя однозначно определить дату выдачи')
    return (end - timedelta(days=lo)).isoformat()


def reconcile_dates(review):
    from investor_exposure import _year_fraction
    project = review.get('project', {})
    loans = review.get('exposure', {}).get('loans', [])
    bases = project.get('issue_basis') or {}
    if not isinstance(loans, list) or not all(isinstance(row, dict) for row in loans):
        raise ReportError('Нужен список займов')
    if not isinstance(bases, dict) or set(bases) - {row.get('id') for row in loans}:
        raise ReportError('Проверьте привязку дат выдачи к займам')
    result = {}
    for loan in loans:
        key = loan.get('id')
        basis = bases.get(key)
        if basis is None and (len(loans) == 1 or not loan.get('issue_date')):
            continue
        if basis not in ('actual', 'contract', 'inferred'):
            raise ReportError('Укажите основание даты выдачи каждого займа в project.issue_basis')
        rows = loan.get('payments') or []
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            raise ReportError('Для сверки выдачи нужен первый платёж')
        first = rows[0]
        issued = loan.get('issue_date')
        if basis == 'inferred':
            expected = infer_issue(loan.get('principal'), loan.get('annual_rate_pct'),
                                   first.get('date'), first.get('interest'))
            if issued != expected:
                raise ReportError(f'{key}: по первому платежу расчётная дата выдачи {expected}')
        start, end = _date(issued), _date(first.get('date'))
        if end <= start:
            raise ReportError('Проверьте порядок дат выдачи и первого платежа')
        deviation = None
        if all(type(n) in (float, int, Decimal) for n in
               (loan.get('annual_rate_pct'), first.get('interest'), loan.get('principal'))):
            calculated = (Decimal(str(loan['principal'])) * Decimal(str(loan['annual_rate_pct']))
                          * _year_fraction(start, end) / 100).quantize(CENT, ROUND_HALF_UP)
            deviation = calculated - Decimal(str(first['interest']))
        result[key] = dict(issue_date=issued, basis=basis,
                           interest_difference_rub=None if deviation is None else format(deviation, '.2f'))
    return result


def _milestones(records):
    rows = []
    for record in records:
        if not isinstance(record, dict) or set(record)-{'due', 'code', 'kw', 'description'}:
            raise ReportError('Проверьте поля этапа проекта')
        code = record.get('code')
        label = EVENTS.get(code) if code != 'other' else record.get('description')
        if not isinstance(label, str) or not label.strip():
            raise ReportError('Укажите вид этапа проекта')
        if code == 'power_application':
            label += ' на ' + format(_positive(record.get('kw')), 'f').replace('.', ',') + ' кВт'
        rows.append((_date(record.get('due')), label))
    if len(set(rows)) != len(rows):
        raise ReportError('Этап проекта указан повторно')
    return [dict(date=d.strftime('До %d.%m.%Y'), event=label) for d, label in sorted(rows)]


def _source_id(review, ref):
    if not isinstance(ref, str) or not ref.strip() or ref not in review.get('_sources', {}).get('project', []):
        raise ReportError('Укажите документ в источниках раздела project')


def prepare(review):
    result = deepcopy(review)
    project = result.get('project', {})
    if not isinstance(project, dict):
        raise ReportError('Нужны условия проекта')
    records = project.get('milestones')
    if records is not None and not isinstance(records, list):
        raise ReportError('Укажите список этапов проекта')
    if project.get('interest_at_repayment') is not None and type(project['interest_at_repayment']) is not bool:
        raise ReportError('Проверьте порядок уплаты процентов')
    if project.get('minimum_months') is not None and project.get('minimum_pct') is None:
        raise ReportError('Укажите минимальную долю погашения')
    dates = reconcile_dates(result)
    gaps = []
    for key, row in dates.items():
        delta = row['interest_difference_rub']
        if delta is not None and abs(Decimal(delta)) > CENT:
            gaps.append(f'{key}: расхождение процентов первого платежа с датой выдачи {delta} ₽')
    if project.get('milestones'):
        project['plan'] = _milestones(project['milestones'])
        for record in project['milestones']:
            if record['code'] == 'sale' and record['due'] != project.get('realization_date'):
                raise ReportError('Дата продажи расходится с датой реализации проекта')
    if project.get('minimum_pct') is not None:
        pct = _positive(project['minimum_pct'])
        months = project.get('minimum_months')
        if pct > 100 or type(months) is not int or months < 1:
            raise ReportError('Проверьте минимальную долю и срок погашения')
        project['repayment'] = (f"Не менее {str(pct).replace('.', ',')}% основного долга за первые "
                                f"{months} мес. с даты выдачи. Остаток в конце срока.")
        result.setdefault('cover', {})['repayment_type'] = 'Частями'
    if project.get('interest_at_repayment') is True:
        project['interest'] = 'Начисляются ежедневно на остаток основного долга. Выплачиваются при каждом погашении.'
    purchase = project.get('purchase_terms')
    if purchase is not None:
        if not isinstance(purchase, dict) or set(purchase) != {'scope', 'seller_rate_pct', 'group', 'declared', 'source_id'}:
            raise ReportError('Укажите состав покупки и ставку продавца')
        _source_id(result, purchase['source_id'])
        declared = purchase['declared']
        groups = [g for g in project.get('budget') or [] if g.get('title') == purchase['group']]
        if len(groups) != 1 or not groups[0].get('items'):
            raise ReportError('В бюджете нужна отдельная группа покупки')
        if purchase['group'] == (project.get('estimate_check') or {}).get('group'):
            raise ReportError('Разделите покупку и смету работ')
        if declared is None:
            gaps.append('Нет документального итога покупки')
        elif sum(_cost(r.get('amount')) for r in groups[0]['items']) != _positive(declared):
            raise ReportError('Сверьте все договоры, в том числе ранее заключённые, с общей ценой покупки')
        scope = purchase['scope']
        if not isinstance(scope, str) or not scope.strip():
            raise ReportError('Укажите, в какую сумму входит покупка объектов залога')
        rate = purchase['seller_rate_pct']
        note = scope.strip()
        if rate is not None:
            note += ' Доплата продавцу — ' + str(_positive(rate)).replace('.', ',') + '% годовых на остаток цены.'
        from investor_project import public_budget_note
        if not public_budget_note(note):
            raise ReportError('Укажите состав покупки отдельно от сверки финансирования')
        project['budget_note'] = note
    if project.get('realization_date'):
        _date(project['realization_date'])
    for item in [project.get(k) for k in ('intro', 'repayment', 'interest', 'budget_note')] + [
            row.get('event') for row in project.get('plan') or [] if isinstance(row, dict)]:
        if isinstance(item, str) and SHORTHAND.search(item):
            raise ReportError('Раскройте порядок начисления процентов и названия этапов проекта')
    if purchase is None and any(r.get('code') == 'purchase' for r in records or []):
        gaps.append('Нет условий покупки в project.purchase_terms')
    if project.get('sale_pricing') is not None:
        pricing = project['sale_pricing']
        if not isinstance(pricing, dict) or pricing.get('basis') not in ('contract', 'borrower_plan'):
            raise ReportError('Для выручки нужна цена из договора или письменного плана заёмщика')
        _source_id(result, pricing.get('source_id'))
        price_range(project, result.setdefault('exposure', {}),
                    result.setdefault('summary', {}).setdefault('conclusion', {}))
    audit = estimate_check(project)
    if audit and audit['difference_rub'] != 0:
        gaps.append('Сумма строк сметы расходится с итогом документа')
    return result, gaps


def price_range(project, exposure, conclusion):
    pricing = project.get('sale_pricing')
    if pricing is None:
        return
    if not isinstance(pricing, dict) or set(pricing) != {'area', 'low', 'high', 'basis', 'source_id'}:
        raise ReportError('Укажите метраж и границы цены за м²')
    area, low, high = (_positive(pricing[key]) for key in ('area', 'low', 'high'))
    if high < low:
        raise ReportError('Неверные границы цен продажи')
    lower, upper = ((area * price).quantize(CENT, ROUND_HALF_UP) for price in (low, high))
    value = exposure.get('target_value')
    if value is not None and _positive(value) != upper:
        raise ReportError('Плановая выручка расходится с площадью и ценой продажи')
    exposure['target_value'] = float(upper)
    def fmt(n):
        return format(n.normalize(), 'f').replace('.', ',')
    def unit_price(n):
        whole, _, fraction = format(n, ',f').partition('.')
        fraction = fraction.rstrip('0')
        return whole.replace(',', ' ') + (',' + fraction if fraction else '')
    def millions(n):
        return fmt((n / 1000000).quantize(Decimal('.001'), ROUND_HALF_UP))
    span = millions(upper) if lower == upper else millions(lower) + '–' + millions(upper)
    conclusion['repayment'] = (f"Плановая выручка от проекта — {span} млн ₽. "
                               f"К продаже — {fmt(area)} м². "
                               f"Цена за м² — {unit_price(low)}" + (f"–{unit_price(high)}" if high != low else "") + " ₽.")


def reconciliation(review):
    from investor_exposure import calculate
    from investor_summary import debt_load
    prepared, gaps = prepare(review)
    project = prepared.get('project', {})
    if not any(project.get(k) for k in ('issue_basis','realization_date','estimate_check','purchase_terms','sale_pricing')):
        return None
    numbers = calculate(prepared)
    def report(value):
        if isinstance(value, Decimal):
            return format(value.quantize(CENT, ROUND_HALF_UP), '.2f')
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, list):
            return [report(entry) for entry in value]
        if isinstance(value, dict):
            return {k: report(v) for k, v in value.items()}
        return value
    return report(dict(dates=reconcile_dates(prepared), warnings=gaps, estimate=estimate_check(project),
                       purchase=project.get('purchase_terms'), sale=project.get('sale_pricing'),
                       payment_dates=numbers['rows'] if numbers else [],
                       debt_load=debt_load(prepared) if project.get('realization_date') else None))


def estimate_check(project):
    """Compare the printed estimate to independent, non-overlapping line items."""
    check = project.get('estimate_check')
    if check is None:
        return None
    if not isinstance(check, dict) or set(check) != {'group', 'declared', 'lines'}:
        raise ReportError('Укажите группу бюджета, итог сметы и составляющие строки')
    groups = [g for g in project.get('budget') or [] if g.get('title') == check['group']]
    if len(groups) != 1 or not isinstance(check['lines'], dict) or not check['lines']:
        raise ReportError('Для сверки сметы нужна одна группа бюджета и её детализация')
    declared = _positive(check['declared'])
    items = groups[0].get('items') or []
    if not items or sum(_cost(row.get('amount')) for row in items) != declared:
        raise ReportError('В бюджете укажите итог сметы по документу, проверьте состав группы')
    detail = sum(_cost(value) for value in check['lines'].values())
    return dict(declared_rub=declared, detail_rub=detail, difference_rub=detail-declared)


def _cost(value):
    return Decimal(0) if type(value) in (int, float, Decimal) and value == 0 else _positive(value)
