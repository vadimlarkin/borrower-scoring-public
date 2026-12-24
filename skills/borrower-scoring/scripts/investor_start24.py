"""The cover and financing sheets of the current seven-page investor composition."""
from decimal import Decimal
import re

from investor_facts import participant_inn
from investor_pdf import day, known, public_name, public_role, show
from investor_project import public_budget_note
from investor_end_data import amount
from render_report import A, BLUE, GRAY, INK, L, LIMIT, R, ReportError, number

PANEL = '#F0F5F9'
PALE = '#EAF4FF'
DARK_BLUE = '#143854'
TARGETS = [('Условия и выплаты', 'project'), ('Залог', 'collateral'),
           ('Факторы возврата', 'conclusion')]


def template():
    return {
        'cover': {'project_summary': None, 'repayment_type': None, 'return_source': None,
                  'collateral_summary': None, 'photo_orientation': None},
        'project': {'intro': None, 'maturity': None, 'repayment': None, 'interest': None,
                    'plan': [{'date': None, 'event': None}],
                    'budget': [{'title': None, 'items': [{'item': None, 'amount': None}]}],
                    'budget_note': None, 'realization_date': None, 'issue_basis': {},
                    'milestones': [], 'minimum_pct': None, 'minimum_months': None,
                    'interest_at_repayment': None, 'purchase_terms': None, 'sale_pricing': None, 'estimate_check': None},
    }


def fields(obj, allowed, where):
    if not isinstance(obj, dict) or set(obj) - set(allowed):
        raise ReportError(f'{where}: неизвестные поля или неверный тип')


def text(value, where, gaps, *, required=True):
    if value is None or value == '':
        if required:
            gaps.append(where)
    elif not isinstance(value, str) or not value.strip() or value.strip() in {'-', '—', '–', 'Нет данных'}:
        raise ReportError(f'{where}: ожидается текст, пропуск обозначается null')


def _get_pledge(data):
    package = data.get('project_return', {}).get('valuations', {}).get('pledge', {})
    if known(package):
        return amount(package['value'], 'Залоговая стоимость')
    facts = [prop['fields']['pledge_value'] for prop in data['properties']]
    if facts and all(known(fact) and fact.get('unit') == '₽' for fact in facts):
        return sum((amount(fact['value'], 'Залоговая стоимость') for fact in facts), Decimal(0))
    return None


def _get_principal(data):
    fact = data['sections']['cover']['fields']['amount']
    return amount(fact['value'], 'Сумма займа') if known(fact) and fact.get('unit') == '₽' else None


def _term_months(value, unit=''):
    if value is None:
        return None
    if type(value) in (int, float):
        value = f'{int(value) if value == int(value) else value} {unit}'
    if not isinstance(value, str):
        return None
    found = re.findall(r'(?<![\d.])([1-9]\d{0,3})\s*(мес(?:яц(?:а|ев)?)?\.?|год(?:а)?|лет)\b', value, re.I)
    if len(found) != 1:
        return None
    count, name = found[0]
    return int(count) * (1 if name.casefold().startswith('мес') else 12)


def _budget_key(label):
    return ' '.join((label or '').split()).casefold()


def _crosscheck_budget(groups, data):
    # Compare uniquely identified articles shared by the two representations.
    from collections import Counter
    selected = [(_budget_key(row.get('item')), row.get('amount')) for group in groups
                for row in group.get('items', []) if row.get('item')]
    detailed = [(_budget_key(show(row['item'])), row['amount']['value'])
                for row in data['sections']['project']['budget']
                if known(row['item']) and known(row['amount']) and row['amount'].get('unit') == '₽']
    selected_counts = Counter(key for key, _ in selected)
    detailed_counts = Counter(key for key, _ in detailed)
    known_values = {key: value for key, value in detailed if detailed_counts[key] == 1}
    for key, value in selected:
        if selected_counts[key] == 1 and key in known_values and value is not None:
            if amount(value, key) != amount(known_values[key], key):
                raise ReportError('Сумма статьи расходится с подтверждённым бюджетом: ' + key)


def validate(review, data=None):
    gaps = []
    cover = review.get('cover', {})
    project = review.get('project', {})
    fields(cover, template()['cover'], 'cover')
    fields(project, template()['project'], 'project')
    for key in ('project_summary', 'repayment_type', 'return_source', 'collateral_summary'):
        text(cover.get(key), 'cover.' + key, gaps)
    orientation = cover.get('photo_orientation')
    if orientation not in (None, 'portrait', 'landscape'):
        raise ReportError('cover.photo_orientation: ожидается portrait, landscape или null')
    for key in ('intro', 'maturity', 'repayment', 'interest'):
        text(project.get(key), 'project.' + key, gaps)
    plan, budget = project.get('plan') or [], project.get('budget') or []
    if not isinstance(plan, list) or not isinstance(budget, list):
        raise ReportError('План и бюджет проекта должны быть списками')
    if not plan:
        gaps.append('project.plan')
    if not budget:
        gaps.append('project.budget')
    for i, row in enumerate(plan):
        where = f'project.plan[{i}]'
        fields(row, ('date', 'event'), where)
        for key in ('date', 'event'):
            text(row.get(key), where + '.' + key, gaps)
    for i, group in enumerate(budget):
        where = f'project.budget[{i}]'
        fields(group, ('title', 'items'), where)
        text(group.get('title'), where + '.title', gaps)
        rows = group.get('items') or []
        if not isinstance(rows, list):
            raise ReportError(where + '.items: ожидается список')
        if not rows:
            gaps.append(where + '.items')
        seen = set()
        for j, row in enumerate(rows):
            item = f'{where}.items[{j}]'
            fields(row, ('item', 'amount'), item)
            text(row.get('item'), item + '.item', gaps)
            key = _budget_key(row.get('item'))
            if key and key in seen:
                raise ReportError('Статья бюджета указана повторно: ' + key)
            seen.add(key)
            if isinstance(row.get('item'), str) and re.search(r'комисси', row['item'], re.I):
                raise ReportError('Комиссию вынесите в рабочие материалы: ' + item)
            if amount(row.get('amount'), item + '.amount') is None:
                gaps.append(item + '.amount')
    text(project.get('budget_note'), 'project.budget_note', gaps, required=False)
    if data is not None:
        term = data['sections']['cover']['fields']['term']
        known_term = _term_months(term['value'], term.get('unit', '')) if known(term) else None
        displayed_term = _term_months(project.get('maturity'))
        if known_term is not None and displayed_term is not None and known_term != displayed_term:
            raise ReportError('Срок займа расходится с подтверждёнными условиями отчёта')
        _crosscheck_budget(budget, data)
        for seller in _sellers(data):
            if not known(seller['identifier']) or not participant_inn(seller):
                gaps.append('ИНН продавца: ' + seller['name'])
        if not data['sections']['cover']['image']:
            gaps.append('Изображение на обложке')
        if _get_pledge(data) is None:
            gaps.append('Залоговая стоимость на обложке')
        if not _borrowers(data):
            gaps.append('Заёмщик на обложке')
        if _get_principal(data) is None:
            gaps.append('Сумма займа на обложке')
        rates = {Decimal(str(loan['annual_rate_pct'])) for loan in review.get('exposure', {}).get('loans', [])
                 if loan.get('annual_rate_pct') is not None}
        cover_rate = data['sections']['cover']['fields']['rate']
        if len(rates) == 1 and known(cover_rate) and type(cover_rate['value']) in (int, float):
            if Decimal(str(cover_rate['value'])) != next(iter(rates)):
                raise ReportError('Ставка расходится с подтверждёнными условиями отчёта')
    return gaps


def rub(value, *, million=False):
    value = amount(value, 'Денежная сумма')
    if value is None:
        return ''
    if million:
        if 0 < value < 500:
            return number(value, 2) + ' ₽'
        millions = number(value / Decimal(1_000_000), 3).rstrip('0').rstrip(',')
        return millions + ' млн ₽'
    return number(value, 0 if value == int(value) else 2)


def _borrowers(data):
    return [person for person in data['persons']
            if {public_role(r).casefold() for r in person['roles']} & {'заёмщик', 'созаёмщик'}]


def _sellers(data):
    return [person for person in data['persons'] if any(public_role(r).casefold().startswith('продав') for r in person['roles'])]


def _guarantors(data):
    return [person for person in data['persons'] if any(public_role(r).casefold().startswith('поручител') for r in person['roles'])]


def _person_name(person):
    inn = participant_inn(person) if known(person['identifier']) else None
    return public_name(person) + (f' (ИНН {inn})' if inn else '')


def _paragraph(p, value, x, top, width, size=12, bold=False, color=INK):
    if not value:
        return top
    return top + p.para(value, x, top, width, size, bold, color, justify=False)


def _heading(p, label, top, hint=None):
    p.ensure(18)
    p.lab(label, L, top + 14, 16, True)
    if hint:
        if p.stringWidth(label, 'BodyBold', 16) + p.stringWidth(hint, 'Body', 10) > A - 12:
            raise ReportError('Заголовок и пояснение выходят за поле: ' + label)
        p.lab(hint, R, top + 14, 10, color=GRAY, right=True)
    return top + 25


def _line_fit(p, value, width, size, *, bold=False):
    if p.stringWidth(value, 'BodyBold' if bold else 'Body', size) > width:
        raise ReportError('Текст не помещается в строке: ' + value[:50])


def _loan_title(review):
    loans = review.get('exposure', {}).get('loans', [])
    count = len(loans)
    return {0: 'Финансирование проекта', 1: 'На что нужен заём',
            2: 'На что нужны два займа', 3: 'На что нужны три займа'}.get(
        count, 'На что нужны займы')


def _rate(review, field):
    loans = review.get('exposure', {}).get('loans', [])
    if not loans or any(loan.get(field) is None for loan in loans):
        return ''
    rates = sorted(set(Decimal(str(loan[field])) for loan in loans))
    return ' / '.join(format(rate.normalize(), 'f').replace('.', ',') for rate in rates) + '% годовых'


def _terms(p, rows, x, top, width, *, label_width=110, compact=False):
    size, pad = (10, 2) if compact else (11, 4)
    rows = [(label, value) for label, value in rows if value]
    if not rows:
        return top
    for label, value in rows:
        p.rule(x, top, x + width)
        offset = label_width + 10 if label else 0
        h1 = p.para(label, 0, None, label_width, size, True, justify=False) if label else 0
        h2 = p.para(value, 0, None, width - offset, size, justify=False)
        height = max(17 if compact else 23, max(h1, h2) + 2*pad)
        _paragraph(p, label, x, top + pad, label_width, size, True, GRAY)
        _paragraph(p, value, x + offset, top + pad, width - offset, size)
        top += height
    p.rule(x, top, x + width)
    return top


def _card(p, label, body, top):
    body_height = p.para(body, 0, None, A - 28, 11.6, justify=False)
    height = max(52, body_height + 31)
    if top + height > LIMIT:
        raise ReportError('Блок «Источник возврата займа» не помещается')
    p.rect(L, top, A, height, PALE)
    p.rect(L, top, 3, height, BLUE)
    p.lab(label, L + 14, top + 19, 13, True, DARK_BLUE)
    _paragraph(p, body, L + 14, top + 27, A - 28, 11.6, color=DARK_BLUE)
    return top + height


def cover(p, review):
    data = p.data
    c = review.get('cover', {})
    project = review.get('project', {})
    p.new('cover', data['title'], category='Обзор сделки')
    f = data['sections']['cover']['fields']
    borrowers = _borrowers(data)
    borrower_label = ', '.join(map(_person_name, borrowers)) or data['subject']
    synopsis = c.get('project_summary') or show(f['project_summary'])
    if borrowers and any(person['name'].casefold() in synopsis.casefold() for person in borrowers):
        # A previous questionnaire may include the borrower prefix; remove it only when exact.
        if synopsis.casefold().startswith(borrower_label.casefold()):
            synopsis = synopsis[len(borrower_label):].lstrip(' .,:–—')
        else:
            for person in borrowers:
                if synopsis.casefold().startswith(public_name(person).casefold()):
                    synopsis = synopsis[len(public_name(person)):].lstrip(' .,:–—')
                    synopsis = re.sub(r'^\(ИНН\s+\d{10,12}\)\s*', '', synopsis, flags=re.I)
                    synopsis = synopsis.lstrip(' .,:–—')
                    break
            if any(person['name'].casefold() in synopsis.casefold() for person in borrowers):
                raise ReportError('В описании титула повторно указано имя заёмщика. Оставьте описание проекта')
    separator = ' ' if synopsis and synopsis[0].islower() else '. '
    top = _paragraph(p, borrower_label + (separator + synopsis if synopsis else ''), L, p.t, A, 13.2) + 24
    picture = data['sections']['cover']['image']
    if not picture:
        p.lab('ОБРАЗЕЦ', R, top + 12, 12, True, '#D52222', right=True)
        top += 20
    left_width = 240 if picture else A
    photo_x = L + 265
    photo_width = R - photo_x
    photo_height = (259 if c.get('photo_orientation') == 'landscape' else 344)
    amount_label = 'Сумма займов' if len(review.get('exposure', {}).get('loans', [])) > 1 else 'Сумма займа'
    y = top
    shown_principal = rub(_get_principal(data), million=True)
    if shown_principal:
        _line_fit(p, shown_principal, left_width, 26, bold=True)
        p.lab(amount_label, L, y + 13, 11, True, GRAY)
        p.lab(shown_principal, L, y + 43, 26, True, BLUE)
        y += 65
    terms = [('Ставка', _rate(review, 'annual_rate_pct') or show(f['rate'])),
             ('Срок', project.get('maturity') or show(f['term'])),
             ('Погашение', c.get('repayment_type') or show(f['repayment']))]
    if any(value for _, value in terms):
        y = _terms(p, terms, L, y, left_width, label_width=77) + 15
    summary = c.get('collateral_summary')
    pledge = _get_pledge(data)
    if summary:
        p.lab('Залог', L, y + 14, 16, True)
        y = _paragraph(p, summary, L, y + 22, left_width, 12) + 12
    if pledge is not None:
        p.lab('Залоговая стоимость', L, y + 10, 11, color=GRAY)
        pledged = rub(pledge, million=True)
        _line_fit(p, pledged, left_width, 18, bold=True)
        p.lab(pledged, L, y + 32, 18, True)
        y += 38
    if picture:
        if top + photo_height > LIMIT:
            raise ReportError('Фотография обложки не помещается')
        if y == top:
            photo_x, photo_width = L, A
        p.picture(picture, photo_x, top, photo_width, photo_height,
                  focus=picture.get('album_focus', .5))
        photo_bottom = _paragraph(p, picture['caption'], photo_x, top + photo_height + 5,
                                  photo_width, 10, color=GRAY)
        y = max(y, photo_bottom)
    guarantors = _guarantors(data)
    if guarantors:
        y += 13
        p.rule(L, y, R)
        y = _heading(p, 'Поручители', y + 13)
        span = (A - 18) / 2
        for i in range(0, len(guarantors), 2):
            bottoms = []
            for j, person in enumerate(guarantors[i:i+2]):
                x = L + j * (span + 18)
                bottom = _paragraph(p, public_name(person), x, y, span, 12, True)
                inn = participant_inn(person) if known(person['identifier']) else None
                if inn:
                    bottom = _paragraph(p, 'ИНН ' + inn, x, bottom + 2, span, 10.5, color=GRAY)
                bottoms.append(bottom)
            y = max(bottoms) + 9
    source = c.get('return_source') or show(data['sections']['project']['fields'].get('repayment_source', {}))
    if source:
        y = _card(p, 'Источник возврата займа', source, y + 6)
    for paragraph in data.get('requested_qualifications', []):
        y = _paragraph(p, paragraph, L, y + 7, A, 10.4)
    y = max(y + 24, 765)
    if y > LIMIT:
        raise ReportError('Обложка не помещается на одной странице')
    for (label, key), x in zip(TARGETS, (L, L+222, R-p.stringWidth(TARGETS[2][0], 'Body', 9.7)-49)):
        p.link(label, key, x, y, numbered=True)
    p.t = y


def project_title(review):
    return _loan_title(review)


def _budget_groups(groups):
    result = []
    for group in groups:
        items = group.get('items') or []
        rows = [row for row in items if row.get('item')]
        if rows:
            result.append({'title': group.get('title'), 'items': rows,
                           'complete': len(rows) == len(items)})
    return result


def _budget(p, groups, top):
    columns = 2 if len(groups) > 1 else 1
    width = (A - (columns - 1) * 14) / columns
    for start in range(0, len(groups), columns):
        ends = []
        for j, group in enumerate(groups[start:start+columns]):
            rows = group['items']
            values = [amount(row.get('amount'), 'Бюджет') for row in rows]
            total = sum(values, Decimal(0)) if group['complete'] and None not in values else None
            shown_total = rub(total)
            shown_values = [rub(value) for value in values]
            number_width = max((p.stringWidth(value, 'Body', 10) for value in shown_values), default=0)
            number_width = max(number_width, p.stringWidth(shown_total, 'BodyBold', 10.5))
            if number_width > width - 65:
                raise ReportError('Сумма бюджета не помещается в строке')
            x = L + j * (width + 14)
            label_width = width - number_width - (18 if number_width else 12)
            y = top
            label = group.get('title') or ('Итого' if shown_total else '')
            if label:
                block_h = max(23, p.para(label, 0, None, label_width, 10.7, True, justify=False) + 8)
                p.rect(x, y, width, block_h, PANEL)
                _paragraph(p, label, x + 6, y + 4, label_width, 10.7, True)
                if shown_total:
                    p.lab(shown_total, x + width - 6, y + 15, 10.5, True, DARK_BLUE, right=True)
                y += block_h
            for row, shown in zip(rows, shown_values):
                row_width = label_width if shown else width - 12
                block_h = max(17, p.para(row['item'], 0, None, row_width, 10, justify=False) + 5)
                _paragraph(p, row['item'], x + 6, y + 2, row_width, 10)
                if shown:
                    p.lab(shown, x + width - 6, y + 12, 10, right=True)
                y += block_h
            ends.append(y)
        top = max(ends) + 7
    return top


def _schedule_rows(rows):
    """Keep exact sums and use explicit periods when individual dates cannot fit."""
    if len(rows) <= 6:
        return [(day(row['date']), row) for row in rows], False
    span = 3 if len(rows) <= 18 else 12
    grouped = {}
    for row in rows:
        year, month = map(int, row['date'].split('-')[:2])
        period = (year, (month-1)//span+1)
        target = grouped.setdefault(period, dict.fromkeys(('principal', 'interest', 'total'), Decimal(0)))
        for key in target:
            target[key] += row[key]
    if len(grouped) > 6 and span == 3:
        groups = {}
        for (year, _), row in grouped.items():
            target = groups.setdefault((year, 1), dict.fromkeys(('principal', 'interest', 'total'), Decimal(0)))
            for key in target:
                target[key] += row[key]
        grouped, span = groups, 12
    if len(grouped) > 6:
        annual = list(grouped.items())
        size = (len(annual) + 5) // 6
        out = []
        for start in range(0, len(annual), size):
            group = annual[start:start+size]
            values = {key: sum((row[key] for _, row in group), Decimal(0)) for key in group[0][1]}
            first, last = group[0][0][0], group[-1][0][0]
            out.append((f'{first}–{last} гг.' if first != last else f'{first} год', values))
        return out, True
    return [(f'{quarter} кв. {year}' if span == 3 else f'{year} год', row)
            for (year, quarter), row in grouped.items()], True


def project(p, review):
    from investor_exposure import payments
    values = review.get('project', {})
    compact = len(values.get('milestones') or []) >= 5
    p.new('project', project_title(review), category='Финансирование')
    cover_fields = p.data['sections']['cover']['fields']
    source = p.data['sections']['project']
    source_fields = source['fields']
    intro = values.get('intro') or show(source_fields.get('purpose', {}))
    top = _paragraph(p, intro, L, p.t, A, 11 if compact else 12.5)
    sellers = _sellers(p.data)
    if sellers:
        top = _paragraph(p, 'Продавец: ' + ', '.join(map(_person_name, sellers)), L, top + 3, A, 11)
    principal = rub(_get_principal(p.data))
    maturity = values.get('maturity') or show(cover_fields['term'])
    rate = _rate(review, 'annual_rate_pct') or show(cover_fields['rate'])
    overdue = _rate(review, 'overdue_rate_pct')
    raised_rate = show(source_fields.get('raised_rate', {})) if not overdue else ''
    terms = [
        ('Сумма и срок' if principal and maturity else 'Сумма' if principal else 'Срок',
         ' · '.join(filter(None, (principal + ' ₽' if principal else '', maturity)))),
        ('Ставки' if rate and overdue else 'Ставка' if rate else 'Ставка при просрочке',
         ', '.join(filter(None, (rate, ('при просрочке ' if rate else '') + overdue if overdue else '')))),
        ('Повышенная ставка', raised_rate),
        ('Основной долг', values.get('repayment') or ''),
        ('Погашение', show(cover_fields['repayment']) if not values.get('repayment') else ''),
        ('Проценты', values.get('interest') or ''),
    ]
    if any(value for _, value in terms):
        count = len(review.get('exposure', {}).get('loans', []))
        top = _heading(p, 'Условия займов' if count > 1 else 'Условия займа', top + 12)
        top = _terms(p, terms, L, top, A, label_width=99 if compact else 132, compact=compact) + 10
    elif top > p.t:
        top += 12
    rows = payments(review)
    if rows:
        displayed, grouped = _schedule_rows(rows)
        top = _heading(p, 'График погашения', top, 'При полном сборе, ₽' if grouped else 'По графикам при полном сборе, ₽')
        totals = {field: sum((row[field] for row in rows), Decimal(0)) for field in ('principal', 'interest', 'total')}
        p.t = top
        p.tab(['Период' if grouped else 'Дата', 'Основной долг', 'Проценты', 'Платёж'],
              [[label, *(rub(row[key]) for key in totals)] for label, row in displayed] +
              [['Всего', *(rub(value) for value in totals.values())]],
              [109, (A-109)/3, (A-109)/3, (A-109)/3], nums=(1, 2, 3), size=10.4, pad=3 if compact else 5, gap=10 if compact else 16)
        top = p.t
        if grouped:
            top = _paragraph(p, 'Приведены суммы по календарным периодам. Полный график сохранён в материалах сделки.', L, top - 7, A, 9.5, color=GRAY) + 9
    plan = [(row.get('date') or '', row.get('event'))
            for row in values.get('plan') or [] if row.get('event')]
    if not plan:
        plan = [(show(row['period']), show(row['event'])) for row in source['milestones']
                if known(row['event']) and show(row['period']).strip().casefold() != 'ближайшие платежи']
    if plan:
        top = _heading(p, 'Примерный график реализации проекта', top)
        top = _terms(p, plan, L, top, A, label_width=91 if values.get('milestones') else 132, compact=compact) + 10
    groups = _budget_groups(values.get('budget') or [])
    if not groups:
        source_rows = [dict(item=show(row['item']), amount=row['amount']['value']
                            if known(row['amount']) and row['amount'].get('unit') == '₽' else None)
                       for row in source['budget']
                       if not re.search(r'комисси', show(row['item']), re.I)]
        groups = _budget_groups([{'items': source_rows}])
    if groups:
        top = _heading(p, 'Бюджет проекта', top, '₽')
        top = _budget(p, groups, top)
    note = public_budget_note(values.get('budget_note'))
    if not groups and not note:
        budget_text = []
        for key, label in [('budget', 'Всего'), ('own_funds', 'Собственные средства')]:
            fact = source_fields.get(key, {})
            if known(fact):
                budget_text.append(label + ': ' + show(fact))
        use = public_budget_note(show(source_fields.get('use_of_funds', {})))
        if use:
            budget_text.append(use)
        if budget_text:
            top = _heading(p, 'Бюджет проекта', top)
            for line in budget_text:
                top = _paragraph(p, line, L, top, A, 10.5) + 4
    elif note:
        if not groups:
            top = _heading(p, 'Бюджет проекта', top)
        top = _paragraph(p, note, L, top, A, 9.8, color=GRAY)
    if not any(value for _, value in terms) and not rows:
        repayment_source = show(source_fields.get('repayment_source', {}))
        if repayment_source and repayment_source != intro:
            top = _paragraph(p, repayment_source, L, top + 4, A, 11)
    if top > LIMIT:
        raise ReportError('Условия, график и бюджет не помещаются на второй странице')
    p.t = top


def budget_review(review, source):
    """The difference belongs in the verification record, never in the PDF."""
    groups = review.get('project', {}).get('budget') or []
    rows = [item for group in groups for item in group.get('items', [])]
    values = [amount(item.get('amount'), 'Бюджет') for item in rows]
    budget = sum(values, Decimal(0)) if rows and None not in values else None
    principal = _get_principal(source)
    difference = principal - budget if principal is not None and budget is not None else None
    record = {'budget_rub': None if budget is None else format(budget, '.2f'),
              'principal_rub': None if principal is None else format(principal, '.2f'),
              'difference_rub': None if difference is None else format(difference, '.2f'),
              'status': 'incomplete' if difference is None else 'different' if difference else 'equal',
              'message': None}
    if difference is None:
        record['message'] = 'Для сверки нужны полный бюджет и сумма займа.'
    elif difference:
        direction = 'Заём больше бюджета' if difference > 0 else 'Бюджет больше займа'
        record['message'] = f'Бюджет {rub(budget)} ₽, сумма займа {rub(principal)} ₽. {direction} на {rub(abs(difference))} ₽.'
    return record
