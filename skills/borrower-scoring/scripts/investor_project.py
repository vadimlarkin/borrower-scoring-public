"""One fixed A4 working sheet for every project. Inputs contain no layout instructions."""
from decimal import Decimal
import re

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase.pdfmetrics import stringWidth

from investor_pdf import known, show
from render_report import INK, GRAY, PANEL, ReportError

W, H = A4
L, R = 36, W - 36
ABSENT = 'Нет данных'
MUTED = '#717981'
TERMS = (
    ('purpose', 'Цель займа', 2),
    ('principal', 'Сумма займа', 2),
    ('maturity', 'Срок возврата', 1),
    ('rate', 'Ставка', 1),
    ('overdue_rate', 'Ставка при просрочке', 1),
    ('repayment', 'Порядок погашения', 2),
    ('interest', 'Уплата процентов', 2),
    ('source', 'Источник возврата займа', 2),
)
PAYMENTS = (('principal', 'Основной долг'), ('interest', 'Проценты'), ('total', 'Всего к возврату'))
FIELDS = ('title', 'borrower', 'terms', 'budget', 'budget_note', 'plan', 'payments', 'evidence')


COVER_REQUIRED = ('repayment_type', 'return_source')
COVER_OPTIONAL = ('project_summary', 'borrower_summary', 'documents', 'photo_orientation')


def keys(obj, expected, name, optional=()):
    if not isinstance(obj, dict) or not set(expected) <= set(obj) <= set(expected) | set(optional):
        raise ReportError(f'{name}. Ожидаемые поля {", ".join(expected)}')


def label(value, optional=True):
    if optional and value is None:
        return
    if not isinstance(value, str) or not value.strip() or value.strip() in ('-', '–', '—', ABSENT):
        raise ReportError('Ожидается текст, пропуск обозначается null')


def amount(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,18}(?:\.[0-9]{1,2})?', value):
        raise ReportError('Некорректная сумма в рублях. Ожидается строка с точностью до копейки')
    return Decimal(value)


def validate_start(seven):
    """Validate the approved page inputs and return the final-publication gaps."""
    gaps = []
    if not isinstance(seven, dict):
        raise ReportError('Ожидается словарь данных семистраничной формы')
    cover = seven.get('cover')
    if cover is None:
        gaps.append('Нет данных титула семистраничной формы')
    else:
        keys(cover, COVER_REQUIRED, 'Титул', COVER_OPTIONAL)
        for key in COVER_REQUIRED + ('project_summary', 'borrower_summary'):
            value = cover.get(key)
            label(value)
            if key in COVER_REQUIRED and value is None:
                gaps.append('Титул: '+('Тип погашения' if key == 'repayment_type' else 'Источник возврата займа'))
        orientation = cover.get('photo_orientation')
        if orientation is not None and orientation not in ('portrait', 'landscape'):
            raise ReportError('Титул: формат фото portrait или landscape')
        documents = cover.get('documents')
        if documents is not None:
            if not isinstance(documents, list) or len(documents) > 6:
                raise ReportError('Титул: допустимо до шести ключевых документов')
            for title in documents:
                label(title, False)
    project = seven.get('project')
    if project is None:
        return gaps + ['Нет данных второй страницы семистраничной формы']
    keys(project, FIELDS, 'Проект')
    for key in ('title', 'borrower'):
        label(project[key])
    keys(project['terms'], [key for key, *_ in TERMS], 'Условия займа')
    for key, title, _ in TERMS:
        value = project['terms'][key]
        label(value)
        if value is None:
            gaps.append('Условия займа: '+title)
    label(project['budget_note'])
    evidence = project['evidence']
    keys(evidence, (), 'Основания', ('principal_components', 'scheduled_payments', 'sources', 'input', 'layout'))
    for name, title, limit in [('budget', 'Бюджет проекта', 4), ('plan', 'План реализации проекта', 6)]:
        rows = project[name]
        if not isinstance(rows, list) or len(rows) > limit:
            raise ReportError(f'{title}. Допустимо до {limit} строк')
        if not rows:
            gaps.append(title)
    for row in project['budget']:
        keys(row, ('item', 'amount'), 'Бюджет', optional=('funding',))
        label(row['item'], False)
        if amount(row['amount']) is None:
            gaps.append('Бюджет: '+row['item'])
    for row in project['plan']:
        keys(row, ('date', 'event'), 'План')
        label(row['date'])
        label(row['event'], False)
        if row['date'] is None:
            gaps.append('Срок этапа плана')
    keys(project['payments'], [key for key, _ in PAYMENTS], 'Выплаты')
    principal, interest, total = [amount(project['payments'][key]) for key, _ in PAYMENTS]
    if None in (principal, interest, total):
        gaps.append('Нет полного графика выплат')
    elif principal + interest != total:
        raise ReportError('Сумма долга и процентов расходится с итогом выплат')
    for key, expected, title in [('principal_components', principal, 'Суммы займов'),
                                 ('scheduled_payments', total, 'График выплат')]:
        if key in evidence:
            rows = evidence[key]
            if not isinstance(rows, list) or any(amount(row) is None for row in rows):
                raise ReportError(title+': ожидается список сумм')
            if rows and expected is not None and sum(map(amount, rows)) != expected:
                raise ReportError(title+': суммы расходятся с итогом')
    return gaps


def money(value, rubles=False):
    if value is None:
        return None
    places = 0 if value == int(value) else 2
    return f'{value:,.{places}f}'.replace(',', ' ').replace('.', ',') + (' ₽' if rubles else '')


def budget_total(rows):
    amounts = [amount(row['amount']) for row in rows]
    return sum(amounts) if amounts and None not in amounts else None


def budget_review(seven, source):
    """Compare only principal and budget rows. This record never enters the PDF."""
    project = (seven or {}).get('project', {})
    budget = budget_total(project.get('budget', []))
    principal = amount(project.get('payments', {}).get('principal'))
    if principal is None:
        fact = source['sections']['cover']['fields']['amount']
        if known(fact) and fact.get('unit') == '₽' and type(fact['value']) in (int, float):
            principal = Decimal(str(fact['value']))
    record = dict(budget_rub=None if budget is None else format(budget, '.2f'),
                  principal_rub=None if principal is None else format(principal, '.2f'),
                  difference_rub=None, status='incomplete', message=None)
    if budget is None or principal is None:
        missing = [name for name, value in [('полный бюджет', budget), ('сумма займа', principal)]
                   if value is None]
        record['message'] = 'Для сверки нужны ' + ' и '.join(missing) + '.'
        return record
    delta = principal - budget
    record.update(status='different' if delta else 'equal', difference_rub=format(delta, '.2f'))
    if delta:
        direction = 'Заём больше бюджета' if delta > 0 else 'Бюджет больше займа'
        record['message'] = (f'Бюджет {money(budget, True)}, сумма займа {money(principal, True)}. '
                             f'{direction} на {money(abs(delta), True)}.')
    return record


def public_budget_note(note):
    # Older questionnaires may contain the internal comparison as free text.
    if not note:
        return None
    if re.search(r'разниц|расхожд|разрыв|отлича|превыш|больше|меньше|выше|ниже|'
                 r'недоста|излиш|профицит|дефицит|дельт|несоответ|отклонен|'
                 r'за[её]м\b|займ|\bИПР\b|комисси|[−+=<>Δ]', note, re.I):
        return None
    return note


def wrap(value, width, font, size):
    # Protect grouped digits and the currency unit, including amounts expressed in millions.
    value = ' '.join(value.split())
    value = re.sub(r'(?<=\d) (?=\d{3}\b|(?:млн|тыс\.) |₽|%)|(?<=млн) (?=₽)|(?<=тыс\.) (?=₽)|(?<=№) ', '\u00a0', value)
    lines = []
    for word in value.split(' '):
        word = word.replace('\u00a0', ' ')
        if stringWidth(word, font, size) > width:
            raise ReportError(f'Не помещается в ячейке {word!r}')
        if lines and stringWidth(lines[-1] + ' ' + word, font, size) <= width:
            lines[-1] += ' ' + word
        else:
            lines.append(word)
    return lines


class Sheet:
    def __init__(self, canvas):
        self.c = canvas

    def text(self, x, y, value, size=10, bold=False, right=False, color=INK):
        self.c.setFillColor(HexColor(color))
        self.c.setFont('BodyBold' if bold else 'Body', size)
        (self.c.drawRightString if right else self.c.drawString)(x, H - y, value)

    def line(self, y):
        self.c.setStrokeColor(HexColor('#CFE6FF'))
        self.c.setLineWidth(.65)
        self.c.line(L, H - y, R, H - y)

    def panel(self, left, top, width, height, color=PANEL):
        self.c.setFillColor(HexColor(color))
        self.c.rect(left, H - top - height, width, height, fill=1, stroke=0)

    def row(self, y, height, edges, values, *, bold=False, numeric=None):
        if bold:
            self.panel(L, y, R - L, height)
        else:
            self.line(y + height)
        for n, value in enumerate(values):
            left, right = edges[n] + 6, edges[n+1] - 6
            lines = wrap(value or ABSENT, right-left, 'BodyBold' if bold else 'Body', 10)
            if 11.5 * len(lines) > height:
                raise ReportError(f'Слишком длинная строка на высоте {y}. {value}')
            baseline = y + height / 2 + 3.4 - (len(lines)-1) * 5.75
            for line in lines:
                self.text(right if n == numeric else left, baseline, line, 10, bold, n == numeric,
                          MUTED if value is None else INK)
                baseline += 11.5
        return y + height

    def section(self, y, title):
        self.text(L, y, title, 14, True)
        return y + 7

    def loan(self, data):
        edges = (L, L+139, R)
        y = self.section(138, 'Условия займа')
        y = self.row(y, 17, edges, ('Показатель', 'Значение'), bold=True)
        for key, title, lines in TERMS:
            y = self.row(y, 17 + 11.5*(lines-1), edges, (title, data[key]))

    def budget(self, rows, note):
        edges = (L, R-147, R)
        y = self.section(376, 'Бюджет проекта')
        y = self.row(y, 17, edges, ('Статья расходов', 'Сумма, ₽'),
                     bold=True, numeric=1)
        if rows:
            for r in rows:
                y = self.row(y, 17, edges, (r['item'], money(amount(r['amount']))), numeric=1)
            total = budget_total(rows)
        else:
            self.text(L+6, y+14, 'В материалах сделки нет сметы', color=MUTED)
            total = None
        y = self.row(468, 17, edges, ('Итого', money(total)), bold=True, numeric=1)
        if note:
            if stringWidth(note, 'Body', 10) > R-L:
                raise ReportError(f'Не помещается примечание к бюджету. {note}')
            self.text(L, y+14, note, color=GRAY)

    def plan(self, rows):
        edges = (L, L+139, R)
        y = self.section(522, 'План реализации проекта')
        y = self.row(y, 17, edges, ('Срок', 'Этап'), bold=True)
        if not rows:
            self.text(L+6, y+14, ABSENT, color=MUTED)
        for row in rows:
            y = self.row(y, 26, edges, (row['date'], row['event']))

    def payments(self, values):
        y = self.section(725, 'Выплаты по графику')
        gap = 7
        width = (R-L-2*gap) / 3
        for n, (key, title) in enumerate(PAYMENTS):
            x = L + n*(width+gap)
            self.panel(x, y, width, 48, '#E9F5FF' if key == 'total' else PANEL)
            self.text(x+9, y+16, title, color=GRAY)
            value = money(amount(values[key]), rubles=True)
            if value is None:
                self.text(x+9, y+35, ABSENT, 11, color=MUTED)
            elif stringWidth(value, 'BodyBold', 14) <= width-18:
                self.text(x+9, y+36, value, 14, True)
            else:
                raise ReportError(f'Сумма не помещается в карточке. {value}')

    def draw(self, data):
        self.loan(data['terms'])
        self.budget(data['budget'], public_budget_note(data['budget_note']))
        self.plan(data['plan'])
        self.payments(data['payments'])


def field_text(fields, key):
    return show(fields.get(key, {})) or None


def fallback(p):
    """Populate the fixed questions with existing verified report facts."""
    section = p.data['sections']['project']
    cover = p.data['sections']['cover']['fields']
    fields = section['fields']
    terms = {key: None for key, *_ in TERMS}
    for key, source in [('purpose', 'purpose'), ('source', 'repayment_source')]:
        terms[key] = field_text(fields, source)
    for key, source in [('principal', 'amount'), ('maturity', 'term'), ('rate', 'rate'), ('repayment', 'repayment')]:
        terms[key] = field_text(cover, source)
    if terms['rate'] and isinstance(cover['rate']['value'], (int, float)) and not cover['rate'].get('unit'):
        terms['rate'] += ' % годовых'
    terms['overdue_rate'] = field_text(fields, 'raised_rate')
    budget = []
    for row in section.get('budget', []):
        item = field_text(row, 'item')
        fact = row['amount']
        if item:
            value = None
            if known(fact) and fact.get('unit') == '₽' and isinstance(fact['value'], (int, float)):
                value = format(Decimal(str(fact['value'])), 'f')
                amount(value)
            budget.append({'item': item, 'amount': value})
    plan = [{'date': field_text(row, 'period'), 'event': field_text(row, 'event')}
            for row in section.get('milestones', [])
            if known(row['event']) and show(row['period']).strip().casefold() != 'ближайшие платежи']
    if len(budget) > 4:
        p.gaps.append('Нужна согласованная группировка статей бюджета для второй страницы')
        budget = []
    if len(plan) > 6:
        p.gaps.append('Нужна согласованная группировка этапов плана для второй страницы')
        plan = []
    # Existing verified budget and schedule stages can be displayed, while
    # missing supplemental inputs still block final publication.
    return {'terms': terms, 'budget': budget, 'budget_note': None, 'plan': plan,
            'payments': {key: None for key, _ in PAYMENTS}}


def draw_project(p):
    data = getattr(p, 'seven', {}).get('project')
    if data is not None:
        principal = amount(data['payments']['principal'])
        fact = p.data['sections']['cover']['fields']['amount']
        if (principal is not None and known(fact) and fact.get('unit') == '₽'
                and isinstance(fact['value'], (int, float))
                and principal != Decimal(str(fact['value']))):
            raise ReportError('Основной долг по графику расходится с подтверждённой суммой займа')
    roles = [person['name'] for person in p.data['persons']
             if any(role.casefold() in ('заёмщик', 'заемщик') for role in person['roles'])]
    borrower = ' / '.join(roles) or p.data['subject']
    subtitle = p.data['title']+' / '+borrower
    # Page 2 has a fixed one-line subtitle and four fixed section positions.
    if p.stringWidth(subtitle, 'Body', 10) > R-L:
        raise ReportError('Слишком длинный подзаголовок второй страницы')
    p.new('project', 'На что привлекают деньги', subtitle)
    Sheet(p.c).draw(data if data is not None else fallback(p))
