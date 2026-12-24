"""Financial report and conclusion of the seven-page investor layout."""
from copy import copy
from io import BytesIO
import re

from investor_finance import TERMS, financial_sheet, groups, other_scores, statements, summary_lines
from investor_pdf import PageFull, known, show, table
from render_report import A, GRAY, L, LIMIT, Pages, value
from report_schema import STATEMENTS
from investor_end_data import validate_end
from investor_end_pages import draw_assessment, draw_ip


def place(p, label, draw, *args, **kwargs):
    """Measure whole blocks on a scratch canvas. A partial table could hide qualifications."""
    probe = copy(p)
    probe.c = p.Canvas(BytesIO(), invariant=1)
    probe.pages = []
    probe.measuring = True
    try:
        draw(probe, *args, **kwargs)
        fits = not probe.pages and probe.t <= LIMIT
    except PageFull:
        fits = False
    if fits:
        draw(p, *args, **kwargs)
    else:
        p.pending_section = None
        p.gaps.append('Не помещается на странице «'+p.title+'» раздел «'+label+'»')


def terms(p, fields):
    pairs = []
    for key, label in TERMS:
        fact = fields.get(key, {})
        if known(fact):
            unit = {'amount': '₽', 'rate': '% годовых'}.get(key)
            if unit and not fact.get('unit') and isinstance(fact['value'], (int, float)):
                fact = {**fact, 'unit': unit}
            pairs.append((label, value(fact)))
    if not pairs:
        return
    width = A/len(pairs)
    height = max(p.para(text, 0, None, width-6, 11, True, justify=False) for _, text in pairs)
    p.ensure(height+26)
    for i, (label, text) in enumerate(pairs):
        x = L + i*width
        p.lab(label, x, p.t+9, 9.4, color=GRAY)
        p.para(text, x, p.t+14, width-6, 11, True, justify=False)
    p.t += height+26


def finance_title(data, seven=None):
    if (seven or {}).get('finance') or data['sections']['financial']['kind'] == 'ip':
        return 'Анализ финансового состояния'
    return 'Финансовый отчёт'


def validate_layout_end(data, seven):
    gaps = validate_end(seven)
    if 'finance' not in gaps or 'finance' in seven:
        return gaps
    finance = data['sections']['financial']
    if finance['kind'] != 'company':
        return gaps
    # The common financial schema requires two annual periods, plus the third
    # period only if the underlying report supplies any values for it.
    columns = [finance['periods'], finance['balance_dates'],
               *(finance['statements'][key] for key, _ in STATEMENTS)]
    count = 3 if any(column[2]['value'] is not None for column in columns) else 2
    if all(known(entry) for column in columns for entry in column[:count]):
        gaps.remove('finance')
    return gaps


def draw_finance(p, base_dir):
    seven = getattr(p, 'seven', {})
    finance = seven.get('finance')
    if not finance:
        return legacy_finance(p, base_dir)
    title = finance_title(p.data, seven)
    # The approved IP sheet has its own OKB cards. The alternate company and
    # previous-input sheets retain the existing financial rating header.
    previous_rating = p.financial_rating
    p.financial_rating = lambda: None
    try:
        p.new('financial', title, subtitle=p.data['subject']+' / '+p.data['title'])
    finally:
        p.financial_rating = previous_rating
    draw_ip(p, finance)


def legacy_finance(p, base_dir):
    p.new('financial', finance_title(p.data))
    start = p.t
    section = p.data['sections']['financial']
    place(p, 'Условия займа', terms, section['fields'])
    place(p, 'Рейтинги', other_scores)
    for paragraph in summary_lines(p.data):
        # Preserve the title and quoted finding as provided by the author.
        heading = re.fullmatch(r'([^.«]{1,54}\.) («.+»)', paragraph)
        if heading:
            p.sec(heading[1])
            paragraph = heading[2]
        place(p, 'Финансовый анализ', Pages.body, paragraph, 10.4, 10)
    place(p, 'Финансовый лист', financial_sheet, base_dir)
    place(p, 'Отчётность', statements, section)
    for title, rows in groups(p.data).items():
        dates = {row[2] for row in rows}
        common = next(iter(dates)) if len(dates) == 1 else ''
        if common and p.stringWidth(common, 'Body', 8.6)+p.stringWidth(title, 'BodyBold', 14)+14 < A:
            p.sec(title, common)
            rows = [[label, amount, ''] for label, amount, _ in rows]
        else:
            p.sec(title)
        place(p, title, table, ['Показатель', 'Значение', 'Период / дата'], rows,
              [238, 142, A-380], size=9, pad=2.4, nums=(1,), gap=9)
    if p.t == start:
        p.gaps.append('Нет показателей для финансового отчёта')


def draw_conclusion(p):
    data = getattr(p, 'seven', {}).get('conclusion')
    if not data:
        return legacy_conclusion(p)
    p.new('conclusion', 'Заключение и обязательства',
          subtitle=p.data['subject']+' / '+p.data['title'], category='Оценка сделки')
    if p.t > 159:
        p.gaps.append('Не помещается шапка страницы «Заключение и обязательства»')
        return
    draw_assessment(p, data)


def legacy_conclusion(p):
    p.new('conclusion', 'Заключение и обязательства', category='Оценка сделки')
    sections = p.data['sections']
    section = sections['conclusion']
    f = section['fields']
    cover = sections['cover']['fields']
    summary = show(f['summary']) or show(cover.get('conclusion', {}))
    if summary:
        p.sec('Источник и условия возврата')
        place(p, 'Заключение', Pages.body, summary, 10.2, 10)
    else:
        p.gaps.append('Нет заключения по сделке')
    balances = [(label, show(f[key])) for key, label in (
        ('sale_on_time_balance', 'Остаток при продаже в срок'),
        ('late_sale_balance', 'Остаток при задержке продажи')) if known(f[key])]
    if balances:
        place(p, 'Остатки', table, [row[0] for row in balances], [[row[1] for row in balances]], [A/len(balances)]*len(balances))
    source = show(f['repayment_source']) or show(sections['project']['fields']['repayment_source'])
    factors = [('Источник погашения', source), ('Риски', show(f['risks'])),
               ('Обеспечение', show(cover.get('security_terms', {})))]
    rows = [[label, text] for label, text in factors if text and text != summary]
    if rows:
        p.sec('Что влияет на возврат')
        place(p, 'Что влияет на возврат', table, ['Фактор', 'Что означает для сделки'], rows, [126, A-126], size=9.6, pad=4)
    rows = [[show(row['creditor']) or 'Нет данных', show(row['principal']) or 'Нет данных',
             'Нет данных', show(row['due']) or 'Нет данных']
            for row in section['obligations'] if known(row['creditor']) or known(row['principal'])]
    if rows:
        p.sec('Действующие обязательства')
        place(p, 'Действующие обязательства', table, ['Кредитор или договор', 'Остаток, ₽', 'Просрочка', 'Погашение'], rows,
              [178, 123, 101, A-402], size=9.1, pad=3.5, nums=(1,))
        p.gaps.append('Нет даты проверки просрочки по ОКБ')
    else:
        p.gaps.append('Нет сведений о действующих обязательствах')

