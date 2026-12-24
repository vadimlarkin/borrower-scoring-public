"""The approved fixed positions for the IP finance and conclusion sheets."""
from calendar import monthrange
from datetime import date
from decimal import Decimal
import re

from investor_end_data import amount, complete_sum, estimates, EXCLUSIONS
from investor_pdf import day
from render_report import A, GRAY, INK, L, PANEL, R, number

BLUE, PALE, LINE = '#0074F5', '#E7F4FF', '#CFE6FF'
ABSENT = 'Нет данных'


def currency(value, suffix=True):
    n = amount(value, 'Денежная сумма')
    if n is None:
        return ABSENT
    return number(n, 0 if n == int(n) else 2) + (' ₽' if suffix else '')


def millions(value, places=3):
    n = amount(value, 'Денежная сумма')
    return ABSENT if n is None else number(n/1000000, places)


def plain(value):
    return value or ABSENT


def wrapped(p, text, width, size, bold=False):
    face = 'BodyBold' if bold else 'Body'
    text = ' '.join(text.split())
    text = re.sub(r'(?<=\d) (?=\d{3}\b|(?:млн|тыс\.) |₽|%)|(?<=млн) (?=₽)|(?<=тыс\.) (?=₽)|(?<=№) ', '\u00a0', text)
    lines = []
    for word in text.split(' '):
        word = word.replace('\u00a0', ' ')
        if p.stringWidth(word, face, size) > width:
            return None
        if lines and p.stringWidth(lines[-1]+' '+word, face, size) <= width:
            lines[-1] += ' '+word
        else:
            lines.append(word)
    return lines


def missing_block(p, label):
    p.gaps.append('Не помещается на странице «'+p.title+'» раздел «'+label+'»')


def block(p, label, x, y, text, width, size=10, count=2, *, bold=False, color=INK):
    lines = wrapped(p, plain(text), width, size, bold)
    if lines is None or len(lines) > count:
        missing_block(p, label)
        return
    for i, line in enumerate(lines):
        p.lab(line, x, y+i*(size+2), size, bold, color)


def single(p, label, x, y, text, width, size=10, *, bold=False, right=False, color=INK):
    if p.stringWidth(text, 'BodyBold' if bold else 'Body', size) > width:
        missing_block(p, label)
        return
    p.lab(text, x, y, size, bold, right=right, color=color)


def section(p, y, title, caption=''):
    p.lab(title, L, y, 14, True)
    left = L+p.stringWidth(title, 'BodyBold', 14)+12
    if caption:
        single(p, title, R, y, caption, R-left, 9, right=True, color=GRAY)


def card(p, x, y, width, label, text):
    p.rect(x, y, width, 42, PALE)
    single(p, label, x+8, y+14, label, width-14, 9, bold=True)
    single(p, label, x+8, y+33, text, width-14, 14, bold=True)


def input_cards(p, y, cards):
    width = (A-16)/3
    for i, (label, text) in enumerate(cards):
        card(p, L+i*(width+8), y, width, label, text)


def flow_rows(p, x, width, title, rows):
    p.rect(x, 303, width, 17, PALE)
    p.lab(title, x+6, 315, 10, True)
    for i, (label, number_value) in enumerate(rows):
        y = 331+13*i
        total = i == len(rows)-1
        single(p, title, x+6, y, label, width-75, 9, bold=total)
        amount_text = 'Не выделено' if number_value is None else millions(number_value)
        single(p, title, x+width-6, y, amount_text, 68, 9.5, bold=number_value is not None, right=True)
        p.rule(x, y+4, x+width, LINE)


def chart(p, data):
    title = 'Чистый кредитовый оборот по месяцам'
    section(p, 424, title, 'млн ₽')
    p.lab('Исключены кредиты, займы, собственные средства, возвраты и технические зачисления.', L, 440, 9, color=GRAY)
    rows = [(row.get('month'), amount(row.get('net'), 'Месячный оборот')) for row in data.get('monthly', [])]
    if not rows or any(None in pair for pair in rows):
        p.gaps.append('Нет полного ряда для графика чистого кредитового оборота')
        return
    width = A/len(rows)
    maximum = max(value for _, value in rows) or 1
    start, end = data.get('start'), data.get('end')
    first_partial = start and date.fromisoformat(start).day != 1
    parsed = date.fromisoformat(end) if end else None
    last_partial = parsed and parsed.day != monthrange(parsed.year, parsed.month)[1]
    month_labels = 'янв фев мар апр май июн июл авг сен окт ноя дек'.split()
    for i, (month, value) in enumerate(rows):
        x = L+i*width
        h = 50*float(value/maximum)
        if (i == 0 and first_partial) or (i == len(rows)-1 and last_partial):
            p.rect(x+1, 449, width-2, 69, PALE)
        if value:
            p.rect(x+4, 518-max(h, .7), width-8, max(h, .7), BLUE)
        label = (millions(value, 2) if value >= 5000 else '<0,01') if value else '0'
        for y, text in ((514-h, label), (531, month_labels[int(month[5:])-1]+' '+month[2:4])):
            x_text = x+(width-p.stringWidth(text, 'Body', 8.5))/2
            single(p, title, x_text, y, text, width, 8.5)
    p.rule(L, 518, R, LINE, .65)


def payment_calendar(p, loan):
    title = 'Календарь платежей'
    p.lab(title, L, 704, 10, True)
    p.rect(L, 712, A, 19, PALE)
    rows = loan.get('plan', [])
    if not rows:
        p.lab('Нет согласованного календаря платежей.', L+8, 725, 9.5)
        return
    width = A/len(rows)
    for i, row in enumerate(rows):
        x = L+8+i*width
        single(p, title, x, 725, day(row['date']) if row.get('date') else ABSENT, width-10, 9.5, bold=True)
        single(p, title, x, 745, currency(row.get('amount')), width-10, 10, bold=True)


def draw_ip(p, data):
    """The same totals feed the cards, receipts breakdown and the monthly chart."""
    loan = data.get('new_loan', {})
    top = max(110, p.t-18)
    if top > 122:
        missing_block(p, 'Шапка финансового отчёта')
        return
    p.rect(L, top, A, 33, PALE)
    p.rect(L, top, 3, 33, BLUE)
    for x, width, label, value in ((L+10, 158, 'Сумма займа', currency(loan.get('principal'))),
                                    (210, 120, 'Ставка', plain(data.get('rate'))),
                                    (336, R-344, 'Срок и погашение', plain(data.get('term')))):
        p.lab(label, x, top+10, 8.5, color=GRAY)
        single(p, label, x, top+26, value, width, 11, bold=True)
    block(p, 'Цель займа', L, top+46, data.get('purpose'), A, 9.5)
    p.rect(L, 190, A, 24, PALE)
    p.lab('Залог', L+8, 206, 10, True)
    single(p, 'Залог', L+65, 206, plain(data.get('pledge')), A-73, 10)
    period = '–'.join(day(data[key]) for key in ('start', 'end')) if data.get('start') and data.get('end') else ABSENT
    single(p, 'Период выписок', L, 229, period+'  /  '+plain(data.get('accounts')), A-142, 9.5)
    single(p, 'ОКБ', R, 229, 'ОКБ от '+(day(data['bki_date']) if data.get('bki_date') else ABSENT), 138, 9.5, right=True, color=GRAY)
    net = amount(data.get('net_credit_turnover'), 'Чистый кредитовый оборот')
    bki = amount(data.get('bki_debt'), 'Долг по ОКБ')
    input_cards(p, 237, [('Чистый кредитовый оборот', millions(net)+' млн ₽' if net is not None else ABSENT),
                         ('Долг по ОКБ', millions(bki)+' млн ₽' if bki is not None else ABSENT),
                         ('Просрочка по ОКБ', currency(data.get('bki_overdue')))])
    section(p, 295, 'Денежные потоки', 'млн ₽')
    monthly = data.get('monthly', [])
    cuts = {key: complete_sum([amount(row.get(key), 'Поступления') for row in monthly]) if monthly else None
            for key in EXCLUSIONS}
    own = complete_sum([cuts['own'], cuts['cash']])
    other = complete_sum([cuts[k] for k in ('repayment', 'refund', 'bonus', 'other')])
    width = (A-23)/2
    flow_rows(p, L, width, 'Поступления по выпискам', [
        ('Полученные кредиты и займы', cuts['loans']), ('Свои средства и взносы наличными', own),
        ('Возвраты и другие исключения', other), ('Чистый кредитовый оборот', net),
        ('Итого', amount(data.get('gross_receipts'), 'Поступления по выпискам'))])
    out = data.get('outgoing', {})
    total, debt, personal, taxes = (amount(out.get(key), 'Списания') for key in ('total', 'debt_payments', 'own_transfers', 'taxes'))
    remainder = total-debt-(personal or 0)-(taxes or 0) if total is not None and debt is not None else None
    flow_rows(p, R-width, width, 'Списания', [
        ('Выплаты по кредитам и займам', debt), ('Переводы на свои счета', personal),
        ('Налоги и сборы', taxes), ('Прочие списания', remainder), ('Итого', total)])
    block(p, 'Расшифровка денежных потоков', L, 399, data.get('flows_note'), A, 8.9)
    chart(p, data)
    extra = estimates(data, getattr(p, 'seven', {}).get('conclusion', {}))
    bank = amount(data.get('bank_debt'), 'bank_debt')
    other = sum(r['balance'] for r in extra) if extra else data.get('other_debt')
    rows = [('Банковский долг', bank), ('Небанковский долг', other)]
    note = data.get('debt_note')
    if extra:
        rows.append(('Расчётный итог', bank + other))
        note = 'Небанковский долг рассчитан по сумме выдачи за вычетом известных погашений. Остаток не подтверждён.'
        if len(extra) == 1:
            row = extra[0]
            basis = 'за вычетом известных погашений' if amount(row['repaid'], 'repaid') else 'без досрочного погашения'
            note = f"{row['contract']}. Срок возврата {day(row['maturity'])}. Расчёт {basis}. Остаток не подтверждён."
    section(p, 555, 'Основной долг' if extra else 'Остаток долга', data.get('debt_basis') or '')
    for i, (label, value) in enumerate(rows):
        y = 574+16*i if extra else 575+19*i
        p.lab(label, L, y, 10)
        single(p, label, 284, y, currency(value), 130, 10, bold=True, right=True)
    p.rect(309, 562, R-309, 49, PALE)
    p.rect(309, 562, 2, 49, BLUE)
    block(p, 'Кредитная история', 317, 574, note, R-325, 9, 4)
    section(p, 636, 'Выплаты по новому финансированию')
    input_cards(p, 644, [(label, currency(loan.get(key))) for key, label in (
        ('principal', 'Основной долг'), ('interest', 'Проценты'), ('total', 'Всего к возврату'))])
    payment_calendar(p, loan)
    block(p, 'Финансовое заключение', L, 765, data.get('summary'), A, 9.5)
    p.t = 782


def table_rows(p, label, start, edges, specs, numeric=None):
    prepared = []
    for height, values, bold in specs:
        cells = []
        for i, value in enumerate(values):
            left, right = edges[i]+6, edges[i+1]-6
            text = plain(value)
            lines = wrapped(p, text, right-left, 10, bold)
            if lines is None or 11.5*len(lines) > height:
                missing_block(p, label)
                return False
            cells.append((left, right, lines))
        prepared.append((height, cells, bold))
    y = start
    for height, cells, bold in prepared:
        if bold:
            p.rect(L, y, A, height, PANEL)
        else:
            p.rule(L, y+height, R, LINE, .65)
        for i, (left, right, lines) in enumerate(cells):
            baseline = y+height/2+3.4-(len(lines)-1)*5.75
            for line in lines:
                p.lab(line, right if i == numeric else left, baseline, 10, bold, right=i == numeric)
                baseline += 11.5
        y += height
    return True


def draw_assessment(p, data):
    section(p, 163, 'Источник возврата займа')
    block(p, 'Источник возврата займа', L, 182, data.get('intro'), A, 10.8, 3)
    width = (A-8)/2
    for i, (key, label, info) in enumerate((('planned_receipts', 'Плановые поступления', data.get('basis')),
                                             ('scheduled_payments', 'Выплаты по графику', 'Основной долг и проценты'))):
        x = L+i*(width+8)
        p.rect(x, 224, width, 56, PANEL)
        value = data.get(key)
        single(p, label, x+10, 244, currency(value), width-20, 14, bold=True, color=INK if value is not None else GRAY)
        p.lab(label, x+10, 260, 10, color=GRAY)
        single(p, label, x+10, 273, plain(info), width-20, 8.5, color=GRAY)
    # The approved caption refers to page 3 of the fixed layout.
    caption = 'График долга и обеспечения · стр. 3'
    p.lab(caption, R, 293, 10, right=True, color=BLUE)
    p.rule(R-p.stringWidth(caption, 'Body', 10), 295, R, BLUE)
    factor_labels = ('Источник возврата', 'Сроки и платежи', 'Другие обязательства', 'Обеспечение')
    factors = data.get('factors', [None]*4)
    specs = [(20, ['Фактор', 'Что означает для сделки'], True)]
    specs.extend((41, [label, value], False) for label, value in zip(factor_labels, factors))
    if table_rows(p, 'Что влияет на возврат', 324, (L, 169, R), specs):
        section(p, 317, 'Что влияет на возврат')
    extra = estimates(getattr(p, 'seven', {}).get('finance', {}), data)
    debts = data.get('debts', []) + [dict(row, contract=row['contract']+' (расчёт)', overdue=None) for row in extra]
    specs = [(22, ['Кредитор или договор', 'Остаток, ₽', 'Просрочка', 'Погашение'], True)]
    if debts:
        specs.extend((132/len(debts), [row.get('contract'), currency(row.get('balance'), False),
                         {True:'Есть', False:'Нет', None:'Неизвестно' if extra else ABSENT}[row.get('overdue')],
                         day(row['maturity']) if row.get('maturity') else ABSENT], False) for row in debts)
    else:
        text = 'Нет действующих обязательств' if data.get('total') is not None and amount(data['total'], 'Обязательства') == 0 else ABSENT
        specs.append((132, [text, ' ', ' ', ' '], False))
    total = data.get('total')
    if extra:
        total = amount(total, 'total') + sum(r['balance'] for r in extra)
    specs.append((24, ['Расчётный итог' if extra else 'Всего', currency(total, False), ' ', ' '], True))
    if table_rows(p, 'Действующие обязательства', 541, (L, 214, 337, 438, R), specs, numeric=1):
        section(p, 534, 'Действующие обязательства', data.get('asof') or '')
    notes = ['Сведения о просрочке по данным ОКБ на '+day(data['overdue_asof'])+'.'] if data.get('overdue_asof') else ['Нет даты проверки просрочки по данным ОКБ.']
    if extra:
        notes = [notes[0].replace('о просрочке по данным', 'о просрочке по банковским кредитам из'),
                 'Расчёт предполагает, что других досрочных погашений не было.']
        if not any(amount(row['repaid'], 'repaid') for row in extra):
            notes[1] = 'Небанковский долг рассчитан при условии, что досрочных погашений не было.'
    if data.get('event'):
        notes.append(data['event'])
    for i, note in enumerate(notes):
        block(p, 'Сведения об обязательствах', L, 735+13*i, note, A, 9, 1, color=GRAY)
    p.t = 770
