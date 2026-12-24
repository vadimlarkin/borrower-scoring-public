"""Financial section of the standard full report. Never infer turnover from sales."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
import re

from render_report import A, BLUE, GRAY, L, LIMIT, R, number, value
from report_schema import CASHFLOW, CURRENT_DEBT, RATIOS, STATEMENTS, ReportError

MONTH_NAMES = 'Янв Фев Мар Апр Май Июн Июл Авг Сен Окт Ноя Дек'.split()
BALANCES = {
    'sales': 'Продажи с НДС', 'vat': 'НДС', 'profit': 'Прибыль', 'loans': 'Кредиты и займы',
    'bank': 'Остаток по банковским выпискам', 'account51': 'Остаток по счёту 51',
    'debt': 'Задолженность', 'detail': 'Детализация задолженности', 'payment': 'Платёж',
}
HISTORY = {
    'business_flow': 'Поток бизнеса до выплат кредиторам',
    'creditor_payments': 'Выплаты по прежним обязательствам',
    'external_receipts': 'Внешние поступления',
    'borrowed_receipts': 'Кредиты и займы, включая займы собственника',
    'owner_contributions': 'Взносы собственника',
    'historical_coverage': 'Историческое покрытие',
    'borrowed_share': 'Доля заимствований во внешних поступлениях',
}
LOAD = 'Кредитная нагрузка'
COVERAGE = 'Прежние обязательства на шесть месяцев'
TERMS = (('amount', 'Сумма займа'), ('rate', 'Ставка'), ('term', 'Срок'), ('commission', 'Комиссия'))


def review_rows(review, add):
    from investor_pdf import day, known

    def period(row):
        return day(row['period']['start']) + ' – ' + day(row['period']['end'])

    for window in (('12m', '6m') if review['accounting_mode'] == 'ip' else ()):
        history = review['history'][window]
        for key, label in HISTORY.items():
            subtotal = history.get('known_subtotals', {}).get(key)
            if subtotal and known(subtotal):
                add('По сверенным операциям за часть периода', label, subtotal, period(history))
            else:
                add('Денежные потоки', label, history['fields'][key], period(history))
    if 'debt_balance' in review:
        debt = review['debt_balance']
        if known(debt['total']):
            add(LOAD, 'Остаток по последним записям', debt['total'], period(debt))
        else:
            add(LOAD, 'Остаток по последним записям, известная часть', debt['known_subtotal'], period(debt))
    horizon = review['horizon']
    last = date.fromisoformat(horizon['end_exclusive']) - timedelta(days=1)
    dates = day(horizon['start']) + ' – ' + day(last.isoformat())
    for key, label in (
            ('opening_money', 'Доступно на начало периода'), ('forecast_flow', 'Прогноз потока по выпискам'),
            ('resources', 'Ресурсы для покрытия'), ('payments', 'Платежи по прежним обязательствам'),
            ('coverage_ratio', 'Покрытие обязательств'), ('max_dated_deficit', 'Максимальный дефицит'),
            ('relative_deficit', 'Дефицит / рассматриваемый заём')):
        if key == 'max_dated_deficit' and review.get('maximum_date'):
            label += ' на ' + day(review['maximum_date'])
        if key == 'max_dated_deficit' and review['metrics'][key]['value'] == 0:
            label += '. Не возникает'
        if key == 'forecast_flow':
            base = review['history']['6m']['period']
            label = 'Прогноз по выпискам за ' + base['start'] + ' – ' + base['end']
        add(COVERAGE, label, review['metrics'][key], dates)
    basis = review.get('payment_basis', {})
    for key, label in (('documented', 'Подтверждённые платежи, договоров ' + str(basis.get('contract_count'))),
                       ('scenario', 'Сценарные платежи'), ('scenario_coverage', 'Покрытие обязательств · сценарий')):
        add(COVERAGE, label, basis.get(key, {}), dates)
    if 'ip_load' in review:
        load = review['ip_load']
        label = 'Нагрузка ИП' + (', известная часть' if load['status'] == 'partial' else '')
        add(LOAD, label, load['payments'], load['period']['start_month'] + ' – ' + load['period']['end_month'])
    if 'borrower_budget' in review:
        budget = review['borrower_budget']
        add('Прогноз заёмщика', 'Денежный поток', budget['flow'], period(budget))
    if 'loan_schedule' in review:
        schedule = review['loan_schedule']
        title = 'Отдельный сценарий нового займа' if schedule['scenario_assumptions'] else 'Новый заём'
        for key, label in (('interest_accrued', 'Проценты'), ('fees', 'Комиссии')):
            add(title, label + ' за первые 12 месяцев', schedule[key],
                'Погашение до ' + day(schedule['last_principal_date']))


def groups(data):
    from investor_pdf import day, known, show
    section = data['sections']['financial']
    fields = section['fields']
    working = data.get('working_copy', {})
    result = defaultdict(list)

    def add(group, label, fact, period='', money=False):
        if not known(fact):
            return
        if money and not fact.get('unit') and isinstance(fact['value'], (int, float)):
            fact = {**fact, 'unit': '₽'}
        if fact.get('scenario_only') and 'сценар' not in (label + group).lower():
            label += ' · сценарий'
        observed = day(fact['as_of']) if fact.get('as_of') else ''
        basis = ' · '.join(dict.fromkeys(filter(None, (period, observed))))
        display = value(fact)
        if group == COVERAGE and fact.get('unit') == '₽' and abs(fact['value']) >= 100000:
            millions = Decimal(str(fact['value'])) / 1000000
            if round(millions, 2) == millions:
                display = number(millions) + ' млн ₽'
        result[group].append([label, display, basis])

    for key, label in CASHFLOW:
        add('Денежные потоки', label, section['cashflow'][key], show(fields['chart_period']), money=True)
    for key, label in CURRENT_DEBT:
        add('Остатки основного долга', label, section['current_debt'][key], show(fields['debt_date']), money=True)
    for key, label in RATIOS:
        for when, caption in (('before', 'до займа'), ('after', 'после займа')):
            add('Финансовые соотношения', label + ' · ' + caption, section['ratios'][key][when],
                show(fields['ratio_period']))
    for year, records in working.get('accounts', {}).items():
        for key, label in STATEMENTS:
            add('Бухгалтерская отчётность', label, records.get(key, {}), year, money=True)
    for key, label in BALANCES.items():
        add('По учётным документам', label, working.get('balances', {}).get(key, {}), money=True)
    if section.get('review'):
        review_rows(section['review'], add)
    borrowers = {person['id']: person['name'] for person in data['persons'] if any(
        role.strip().casefold().replace('ё', 'е') in {'заемщик', 'borrower'} for role in person['roles'])}
    for pid, observed, entries, _ in data.get('archive_tables', {}).get('credit', []):
        if pid in borrowers and entries:
            for index, label in ((3, 'Задолженность по ОКБ'), (4, 'Просроченная задолженность по ОКБ')):
                total = sum(Decimal(str(row[index])) for row in entries)
                result[LOAD].append([label + ' · ' + borrowers[pid], number(total) + ' ₽', day(observed)])
    return result


def summary_lines(data):
    """Hide only literal, whole findings also printed in the same person's checks."""
    from investor_pdf import known
    fact = data['sections']['financial']['fields']['summary']
    if not known(fact):
        return []
    visible = data.get('investor_view', {}).get('persons', {})
    repeated = {}
    for item in data.get('working_copy', {}).get('findings', []):
        person = visible.get(item['person'], {})
        quote = item['conclusion']['value']
        if quote and any(row['display'] == quote and row['key'] != 'focus'
                         for row in person.get('checks', [])):
            repeated[quote] = item['topic']['value']
    result = []
    for line in value(fact).splitlines():
        if not line.strip():
            continue
        # Match complete suffixes, including inner quotation marks in company names.
        rest = line.strip()
        matches = []
        while rest:
            match = next((q for q in repeated if rest.endswith('«' + q + '»')), None)
            if not match:
                break
            matches.append(match)
            rest = rest[:-len(match)-2].rstrip()
        if matches:
            prefix = rest.rstrip('.')
            if not prefix or prefix in {repeated[q] for q in matches}:
                continue
            creditor = re.fullmatch(r'Взыскание в пользу (.+)', prefix)
            if creditor and any(creditor[1] in q for q in matches):
                continue
        result.append(line)
    return result


def has_finance(data):
    from investor_pdf import known
    section = data['sections']['financial']
    return bool(section.get('investor_sheet') or section.get('ip_input') or section.get('bank_flows')
                or data.get('archive_tables', {}).get('months') or summary_lines(data)
                or any(known(section['fields'].get(key, {})) for key, _ in TERMS)
                or any(known(f) for column in section['statements'].values() for f in column)
                or groups(data))


def chart(p, rows, basis):
    """Paired horizontal bars on a single scale. Exact labels remain for zeroes."""
    peak = max(max(i, o) for _, i, o in rows)
    incoming = sum(row[1] for row in rows)
    outgoing = sum(row[2] for row in rows)
    ends = (L+170, L+276, L+383)
    width = R-ends[-1]-14
    height = 15
    def line(label, i, o, total=False):
        y = p.t
        if total:
            p.rect(L, y, A, height)
        p.lab(label, L+5, y+12, 8.7, total)
        for end, n in zip(ends, (i, o, i-o)):
            text = number(n)
            size = 8.7
            while size > 7 and p.stringWidth(text, 'BodyBold', size) > 101:
                size -= .25
            if p.stringWidth(text, 'BodyBold', size) > 101:
                raise ReportError('Сумма оборотов не помещается в строку')
            p.lab(text, end, y+12, size, total, right=True)
        if peak and not total:
            for j, (n, color) in enumerate(((i, BLUE), (o, GRAY))):
                if n:
                    p.rect(R-width-4, y+3+j*6, float(n/peak)*width, 5, color)
        p.t += height
        p.rule(L, p.t, R)

    offset = 0
    while offset < len(rows):
        heading = 'Обороты по выпискам' + (' · продолжение' if offset else '')
        p.sec(heading, '₽')
        body_height = p.para(basis, L, None, A, 9)
        overhead = body_height + 6 + 20 + 10
        p.ensure(overhead + height * (min(4, len(rows)-offset)+1))
        p.body(basis, 9, 6, GRAY)
        p.rect(L, p.t, A, 20)
        p.lab('Месяц', L+5, p.t+13, 8.7, True)
        for end, name, color in zip(ends, ('Поступления', 'Списания', 'Разница'), (BLUE, GRAY, GRAY)):
            p.lab(name, end, p.t+13, 8.7, True, color, right=True)
        if peak:
            for j, (label, color) in enumerate((('Поступления', BLUE), ('Списания', GRAY))):
                x = R-width-4+j*68
                p.rect(x, p.t+8, 6, 6, color)
                p.lab(label, x+9, p.t+13, 7.6, color=color)
        p.t += 20
        count = min(len(rows)-offset, int((LIMIT-p.t-10)/height)-1)
        for month, i, o in rows[offset:offset+count]:
            year, index = month.split('-')
            line(f'{MONTH_NAMES[int(index)-1]} {year} г.', i, o)
        offset += count
        if offset == len(rows):
            line('Итого', incoming, outgoing, True)
        else:
            p.continuation()
    p.t += 10


def sheet_lines(content):
    """Read the approved one-page IP layout in drawing order, retaining the supplied precision."""
    from pypdf import PdfReader

    text = PdfReader(BytesIO(content), strict=True).pages[0].extract_text()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # Header, title and borrower are already part of the full report.
    lines = [line for line in lines if not line.startswith(('ФИНАНСОВЫЙ АНАЛИЗ /',
             'ОБРАЗЕЦ / УСЛОВНЫЕ ДАННЫЕ /')) and line != 'Анализ финансового состояния']
    if lines and 'ИНН' in lines[0]:
        lines.pop(0)
    if 'Денежные потоки' not in lines or 'Поступления' not in lines:
        return [s for s in lines if s not in ('—', 'Нет данных')]
    lines = '\n'.join(lines).replace('Выручка от основного вида\nдеятельности',
                                     'Выручка от основного вида деятельности').splitlines()
    result = []
    section = ''
    monthly = []
    calendar = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if line.startswith(('Денежные потоки', 'Остатки основного долга по кредитам',
                            'Фактические выплаты по кредитам', 'Поступления', 'Списания')):
            section = line
            continue
        if line.startswith('Выручка от основного вида деятельности по месяцам'):
            section = ''
            # Chart data are drawn as value, month, optional day interval.
            while i < len(lines) and lines[i].startswith(('Среднее за полный месяц', 'млн ₽',
                                                           'По представленным счетам')):
                if lines[i].startswith('Среднее за полный месяц') and not lines[i].endswith('—'):
                    monthly.append(lines[i])
                i += 1
            while i+1 < len(lines) and re.fullmatch(r'\d{2}\.\d{2}', lines[i+1]):
                n, month = lines[i:i+2]
                i += 2
                if i < len(lines) and re.fullmatch(r'\d{1,2}-\d{1,2}', lines[i]):
                    month += ' (' + lines[i] + ')'
                    i += 1
                if n != '—':
                    monthly.append(month+' '+n)
            if monthly:
                result.append('Выручка от основного вида деятельности по месяцам, млн ₽. ' + ' · '.join(monthly))
            continue
        if line.startswith(('Календарный план погашения', 'График платежей')):
            while i+1 < len(lines) and not lines[i].startswith('*'):
                if lines[i+1] != '—':
                    calendar.append(lines[i]+' '+lines[i+1])
                i += 2
            if calendar:
                result.append(line + '. ' + ' · '.join(calendar))
            continue
        if line.startswith(('Кредитная нагрузка', 'Платежи по действующим')):
            section = ''
            result.append(line)
            continue
        if line.endswith(' · —') or line == '—' or line.startswith('**') and '**' not in ''.join(result):
            continue
        if i < len(lines) and lines[i] == '—':
            i += 1
            continue
        if i < len(lines) and re.fullmatch(r'[-−<>\d ,]+(?:млн )?₽(?:/мес\.)?', lines[i]):
            if line == 'Итого':
                line = section + ', всего'
            elif section.startswith('Остатки основного') and line.startswith(('Банки', 'Небанковские', 'Связанные')):
                line = 'Основной долг · ' + line
            line += ' ' + lines[i]
            i += 1
        result.append(line)
    return result


def other_scores(p):
    from investor_pdf import known
    data = p.data
    section = data['sections']['financial']
    if section.get('review'):
        header = p.financial_rating()
        sources = {source['id']: source for source in data['sources']}
        for person in data['persons']:
            score = person['score']
            if person is not header and known(score):
                bureau = sources[score['sources'][0]]['credit_report']['bureau']
                p.body(f"{person['name']} · {bureau} · {score['as_of']} · {score['value']} из {person['score_max']}",
                       8.7, 4, GRAY)


def financial_sheet(p, base_dir):
    from investor_pdf import checked_financial_sheet, day
    from render_report import ip_pages
    data = p.data
    section = data['sections']['financial']
    sheet = section.get('investor_sheet')
    if sheet or section.get('ip_input'):
        if sheet:
            content = checked_financial_sheet(data, sheet, base_dir)
        else:
            content = (getattr(p, 'native_ip_pages', None) or ip_pages(section['ip_input'], data))[0]['data']
        lines = sheet_lines(content)
        if lines:
            p.sec('По финансовому листу', day(sheet['as_of'] if sheet else data['as_of']))
            for line in lines:
                if line.startswith(('Кредитная нагрузка', 'Платежи по действующим')) and line != lines[-1]:
                    p.sec(line)
                else:
                    p.body(line, 9.2, 2.5)


def draw(p, base_dir):
    from investor_pdf import day, known, table
    from investor_flows import read

    data = p.data
    section = data['sections']['financial']
    p.new('financial', 'Финансовый отчёт')
    fields = section['fields']
    terms = []
    for key, label in TERMS:
        entry = fields.get(key, {})
        if known(entry):
            unit = {'amount': '₽', 'rate': '% годовых'}.get(key)
            if unit and not entry.get('unit') and isinstance(entry['value'], (int, float)):
                entry = {**entry, 'unit': unit}
            terms.append(label + ' ' + value(entry))
    if terms:
        p.body('   /   '.join(terms), 9.6, 9)
    other_scores(p)
    for paragraph in summary_lines(data):
        p.body(paragraph, 9.1, 4)
    financial_sheet(p, base_dir)
    flows = section.get('bank_flows')
    months = data.get('archive_tables', {}).get('months')
    if flows:
        basis = day(flows['start']) + ' – ' + day(flows['end']) + '. ' + flows['basis']
        if flows.get('exclude_groups'):
            basis = basis.rstrip('.') + '. Исключены группы ' + ', '.join('«'+g+'»' for g in flows['exclude_groups']) + '.'
        chart(p, read(flows, base_dir), basis)
    elif months:
        chart(p, [(m, Decimal(i)/100, Decimal(o)/100) for m, (_, i, o) in months],
              f'Сверенные операции с {months[0][0]} по {months[-1][0]}. Включены все операции реестра за эти месяцы.')
    financial_groups = groups(data)
    if COVERAGE in financial_groups:
        financial_groups = {COVERAGE: financial_groups.pop(COVERAGE), **financial_groups}
    for title, rows in financial_groups.items():
        p.sec(title)
        table(p, ['Показатель', 'Значение', 'Период / дата'], rows,
              [238, 142, A-380], size=8.7, pad=2, nums=(1,), gap=7)
    statements(p, section)


def statements(p, section):
    from investor_pdf import known, show, table
    first = True
    for header, periods, items in (
            ('Результаты', section['periods'], STATEMENTS[:3]),
            ('Активы и обязательства', section['balance_dates'], STATEMENTS[3:])):
        rows = []
        for key, label in items:
            cells = []
            for entry in section['statements'][key]:
                if known(entry):
                    cells.append(value({**entry, 'unit': entry.get('unit', '₽')}))
                else:
                    cells.append('')
            if any(cells):
                rows.append([label, *cells])
        if rows:
            if first:
                p.sec('Краткая финансовая история')
                first = False
            table(p, [header, *(show(period) for period in periods)], rows,
                  [193, 110, 110, A-413], size=8.2, pad=1.5, nums=(1, 2, 3), gap=5)
