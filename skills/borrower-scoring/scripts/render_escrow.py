"""Draw the escrow working report with the unified v0.8 page primitives."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from itertools import accumulate

from escrow_layout import amount, bank_income, collateral_value, egrn_day, escrow_contracts, grouped_allocations
from report_schema import STATEMENTS, ReportError
from render_report import A, BLUE, GRAY, H, L, PAGE_LINK_RESERVE, PALE, R, bank_chart, number, parties


MONTHS = 'Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь'.split()
MONTH_SHORT = 'янв фев мар апр май июн июл авг сен окт ноя дек'.split()
DATE_MONTHS = 'янв фев мар апр мая июн июл авг сен окт ноя дек'.split()


def rub(amount, cents=False):
    return number(amount, 2 if cents or amount != int(amount) else 0)


def money(amount, cents=False):
    return rub(amount, cents)+' ₽'


def mn(amount):
    return number(amount/Decimal(1000000))


def table(p, headers, rows, columns, nums=(), *, size=9.8, pad=3.5, gap=9):
    p.tab(headers, rows, [*columns, A-sum(columns)], nums=nums,
          size=size, pad=pad, gap=gap, justify_second=False)


def text_group(p, paragraphs, *, size=10.6, gap=10):
    for text in paragraphs:
        p.body(text, size, gap)


def start(p, layout, key, title, category=''):
    page = layout['pages'][key]
    p.new(key, title, page['subtitle'], category)
    return page


def link_row(p, links):
    p.ensure(18)
    x = L
    for label, destination in links:
        width = p.stringWidth(label, 'Body', 9.7)+PAGE_LINK_RESERVE
        if x+width > R:
            p.t += 18
            p.ensure(18)
            x = L
        p.link(label, destination, x, p.t+10, numbered=True)
        x += width+22
    p.t += 18


def banner(p, amount_label, caption):
    if not caption:
        return
    width = max(158, p.stringWidth(amount_label, 'BodyBold', 15)+24)
    if width > A/2:
        raise ReportError('Сумма не помещается в выноску')
    h = max(47, p.para(caption, L+width, None, A-width-12, 10.2, justify=False)+20)
    p.ensure(h+13)
    y = p.t
    p.rect(L, y, A, h)
    p.rect(L, y, 3, h, BLUE)
    p.lab(amount_label, L+12, y+29, 15, True)
    p.para(caption, L+width, y+10, A-width-12, 10.2, justify=False)
    p.t += h+13


def panel_height(p, title, paragraphs, width):
    return p.para(title, 0, None, width-20, 12, True, justify=False) + 10 + sum(
        p.para(t, 0, None, width-20, 10.2, justify=False)+5 for t in paragraphs)


def panel_text(p, title, paragraphs, x, y, width):
    top = y+9
    top += p.para(title, x+10, top, width-20, 12, True, justify=False)+5
    for line in paragraphs:
        top += p.para(line, x+10, top, width-20, 10.2, justify=False)+5


def overview(p, layout, land_area, pledge):
    page = start(p, layout, 'overview', p.data['title'])
    working = p.data['working_copy']
    request = working['request']
    p.sec('Суть проекта')
    text_group(p, page.get('project', []))
    p.ensure(0)
    p.sec('Условия займа', 'по анкете заёмщика')
    options = [
        (money(amount(request['amount'])), 'Сумма займа'),
        (number(request['months']['value'], 0)+' мес.', 'Срок'),
    ]
    if 'rate' in request:
        options.append((number(request['rate']['value'])+' %', 'Ставка'))
    repayment = request['repayment']['value']
    if (len(options) == 2 and p.stringWidth(repayment, 'BodyBold', 14.2) <= (A-16)/3-20):
        options.append((repayment, 'Основной долг и проценты'))
    p.metrics(options)
    if len(options) == 2 or 'rate' in request:
        p.body(repayment, 9.5, 6)

    width = (A-14)/2
    right = R-width
    cover = p.data['sections']['cover']
    image = cover['image']
    collateral = layout['collateral']['title']
    summary = page.get('collateral', [])
    photo_label_width = width-124
    photo_label_height = p.para(image['caption'], 0, None, photo_label_width, 8.6, justify=False)
    height = max(145, 130+photo_label_height, panel_height(p, collateral, summary, width)+66)
    p.sec('Залог')
    p.ensure(max(height, 145)+15)
    y = p.t
    p.rect(L, y, width, height)
    panel_text(p, collateral, summary, L, y, width)
    p.rule(L+10, y+height-62, right-24)
    for x, label, v in [
        (L+10, 'Площадь по ЕГРН', rub(land_area)+' м²'),
        (L+125, 'Залоговая стоимость', money(pledge)),
    ]:
        p.lab(label, x, y+height-45, 9, color=GRAY)
        p.para(v, x, y+height-38, 113, 12.5, True, justify=False)
    p.link('Состав залога', 'collateral', L+10, y+height-8, numbered=True)
    p.picture(image, right, y, width, 125, focus=.24)
    p.para(image['caption'], right, y+128, photo_label_width, 8.6, color=GRAY, justify=False)
    p.link('Фототаблица', 'photos', R-109, y+140, numbered=True)
    p.t += height+15

    p.sec('Заёмщик и поручители')
    names = [row['name'] for row in p.data['persons']
             if any('поручител' in role.casefold() for role in row['roles'])]
    left_text = ['Заёмщик: '+p.data['subject'], *(['Поручители: '+', '.join(names)] if names else [])]
    right_text = page.get('parties', [])
    height = max(panel_height(p, 'Участники сделки', left_text, width),
                 panel_height(p, 'Сведения о заёмщике', right_text, width))+20
    p.ensure(height+8)
    y = p.t
    p.rect(L, y, width, height)
    panel_text(p, 'Участники сделки', left_text, L, y, width)
    panel_text(p, 'Сведения о заёмщике', right_text, right, y, width)
    p.link('Проверка сторон', 'parties', right+10, y+height-6, numbered=True)
    p.t += height+8

    doc_labels = page.get('documents') or [doc['title'] for doc in cover['presented_documents']]
    timing = page.get('timing', [])
    height = max(panel_height(p, 'Основные документы', doc_labels, width),
                 panel_height(p, 'Сроки поступлений', timing, width))+20
    p.ensure(height)
    y = p.t
    panel_text(p, 'Основные документы', doc_labels, L, y, width)
    p.rect(right, y, width, height)
    panel_text(p, 'Сроки поступлений', timing, right, y, width)
    p.link('Финансовый отчёт', 'finance', L+10, y+height-6, numbered=True)
    p.link('Условия погашения', 'repayment', right+10, y+height-6, numbered=True)
    p.t += height


def funding(p, layout, alerts):
    page = start(p, layout, 'funding', 'На что привлекают деньги')
    details = p.data['working_copy']
    reg, req = details['register'], details['request']
    base, total = amount(reg['basis']), amount(reg['amount'])
    contracts = p.data['sections']['turnover']['contracts']
    if all(row['received']['status'] == 'confirmed' and amount(row['received']) == amount(row['amount'])
           for row in contracts):
        escrow_status = 'Пополнение подтверждено документами'
    elif 'funding_confirmation' in layout:
        escrow_status = 'Пополнение подтверждено по внутренней сверке'
    else:
        escrow_status = 'По расчёту заёмщика'
    p.sec('Расчёт финансирования')
    table(p, ['Показатель', 'Основание', 'Сумма, ₽'], [
        ('Средства на эскроу', escrow_status, rub(amount(reg['escrow_total']))),
        ('Расходы на проект', rub(amount(reg['share']))+' % от суммы на эскроу', rub(base)),
        ('Комиссия', rub(amount(reg['commission']))+' % от расходов на проект', rub(total-base)),
        ('Итого с комиссией', 'Расходы и комиссия', rub(total)),
    ], (161, 227), (2,))
    p.sec('План расходов', 'без комиссии')
    rows = [(label, rub(v, True)) for label, v in grouped_allocations(p.data).items()]
    table(p, ['Статья расходов', 'Сумма, ₽'], [*rows, ('Всего', rub(base, True))], (380,), (1,))
    p.sec('Транши', 'с комиссией')
    text_group(p, page.get('tranches', []), gap=7)
    tranches = [amount(reg[key]) for key in ('first', 'second', 'third')]
    table(p, ['Транш', 'Сумма, ₽'],
          [(label, rub(v, True)) for label, v in zip(('Первый', 'Второй', 'Третий'), tranches)]+
          [('Всего', rub(sum(tranches), True))], (355,), (1,))
    for warning in alerts:
        if warning['code'] == 'tranche_total_mismatch':
            p.body(warning['message'], 10, 8)
    requested = amount(req['amount'])
    p.sec('Сумма по анкете и по расчёту')
    p.metrics([(money(requested), 'Заёмщик указал в анкете'),
               (money(total), 'По расчёту с комиссией'), (money(abs(total-requested)), 'Разница')])
    link_row(p, [('Сроки работ и возврат займа', 'repayment')])


def owner_chart(p, assets):
    groups = sorted(assets.items(), key=lambda row: -row[1][1])
    colors = ('#0072EF', '#77BFE8', '#227695', '#86A9CF', '#355483', '#4E969C', '#739162', '#8A734A')
    total = sum(v for _, (_, v) in groups)
    if len(groups) > len(colors):
        raise ReportError('На диаграмме площади допустимо до восьми собственников')
    legend = []
    for label, (count, area) in groups:
        h = p.para(label, 0, None, A-240, 10.8, True, justify=False)+29
        legend.append((label, count, area, h))
    height = max(136, sum(item[-1] for item in legend)+12)
    p.ensure(height)
    angle = 90
    y = p.t+7
    cx, cy = L+67, H-(p.t+61)
    for color, (label, count, area, h) in zip(colors, legend):
        share = area/total
        p.c.setFillColor(p.HexColor(color))
        p.c.setStrokeColor(p.HexColor('#FFFFFF'))
        p.c.setLineWidth(1.6)
        p.c.wedge(cx-58, cy-58, cx+58, cy+58, angle, float(share*360), stroke=1, fill=1)
        angle += float(share*360)
        p.rect(L+161, y+2, 10, 10, color)
        top = p.para(label, L+180, y, A-240, 10.8, True, justify=False)
        p.lab(f'Участков: {count} · '+rub(area)+' м²', L+180, y+top+12, 9.8, color=GRAY)
        p.lab(number(share*100, 1)+' %', R-6, y+14, 14, True, right=True)
        p.rule(L+161, y+h-5, R-6)
        y += h
    p.t += height


def collateral_pages(p, layout, land_area, pledge):
    page = start(p, layout, 'collateral', 'Участки, предложенные в залог', 'Обеспечение')
    props = p.data['properties']
    p.metrics([(number(len(props), 0), 'Участков предложено в залог'),
               (rub(land_area)+' м²', 'Площадь по ЕГРН'), (money(pledge), 'Залоговая стоимость')])
    p.sec('Состав и собственники')
    sources = {source['id']: source for source in p.data['sources']}
    assets = defaultdict(lambda: (0, Decimal(0)))
    rows = []
    for i, item in enumerate(props, 1):
        f = item['fields']
        area, owner = amount(f['area']), f['owner']['value']
        n, subtotal = assets[owner]
        assets[owner] = (n+1, subtotal+area)
        rows.append((f'{i:02}', f['cadastral']['value'], rub(area)+' м²', owner, egrn_day(item, sources).strftime('%d.%m.%Y')))
    table(p, ['№', 'Кадастровый номер', 'Площадь', 'Собственник', 'Выписка ЕГРН'],
          rows, (32, 127, 66, 202), (2, 4), size=9.7)
    if page.get('rights'):
        p.sec('Права и ограничения')
        text_group(p, page['rights'])
    p.sec('Площадь по собственникам', 'ЕГРН / м²')
    owner_chart(p, assets)
    if page.get('inspection'):
        p.sec('Осмотр участков')
        text_group(p, page['inspection'])
    link_row(p, [('Фототаблица объекта залога', 'photos'), ('Долг и стоимость залога', 'repayment')])

    start(p, layout, 'photos', 'Фототаблица объекта залога', 'Обеспечение')
    photos = [(i, item['fields']['cadastral']['value'], image)
              for i, item in enumerate(props, 1) for image in item['photos']]
    for i in range(0, len(photos), 3):
        row = photos[i:i+3]
        ratios = [4/3 if img['pixel_size'][0] >= img['pixel_size'][1] else 3/4 for _, _, img in row]
        h = min(148, (A-8*(len(row)-1))/sum(ratios))
        p.ensure(h+21)
        x = L
        for (index, cadastral, image), ratio in zip(row, ratios):
            w = h*ratio
            p.picture(image, x, p.t, w, h, focus=image.get('album_focus', .5))
            p.lab(f'{index:02}', x, p.t+h+11, 9.1, True, BLUE)
            if p.stringWidth(cadastral, 'BodyBold', 8.35)+16 > w:
                raise ReportError('Кадастровый номер не помещается под фотографией')
            p.lab(cadastral, x+16, p.t+h+11, 8.35, True)
            x += w+8
        p.t += h+21


def checks_page(p, layout):
    page = start(p, layout, 'parties', 'Стороны сделки', 'Заёмщик и проверки')
    p.sec('Участники')
    parties(p, inline=True, compact=True)
    names = {row['id']: row['name'] for row in p.data['persons']}
    checks = layout['checks']
    p.sec('Результаты проверок')
    headers = ['Что проверили'] + [names[r['person']]+' · '+date.fromisoformat(r['date']).strftime('%d.%m.%Y') for r in checks['persons']]
    label_width = 137
    width = (A-label_width)/len(checks['persons'])
    table(p, headers, list(zip(checks['topics'], *(r['results'] for r in checks['persons']))),
          [label_width, *[width]*(len(checks['persons'])-1)], size=9.15, pad=1.8, gap=5)
    if page.get('findings'):
        p.sec('Сведения о проверенных лицах')
        text_group(p, page['findings'], size=9.35, gap=4)
    if layout['lawsuits']:
        observed = date.fromisoformat(layout['lawsuits_as_of']).strftime('%d.%m.%Y')
        rows = [(r['case'], r['claimant'], rub(Decimal(str(r['amount'])), True), r['status']) for r in layout['lawsuits']]
        total = sum(Decimal(str(row['amount'])) for row in layout['lawsuits'])
        p.body(f'Судебные дела заёмщика на {observed}: {len(rows)} / {money(total, True)}.', 9.8, 3)
        table(p, ['Дело', 'Истец', 'Заявлено изначально, ₽', 'Статус'], rows,
              (105, 145, 132), (2,), size=9.1, pad=1.7, gap=4)
    for entry in layout.get('individual_findings', []):
        observed = date.fromisoformat(entry['date']).strftime('%d.%m.%Y')
        p.sec(names[entry['person']], observed)
        text_group(p, entry['paragraphs'], size=9.35, gap=3)


def comparison(p, left, right):
    width, split = 252, L+275
    height = max(len(left[2]), len(right[2]))*18+44
    p.ensure(height)
    y = p.t
    for x, w, (title, subtitle, items) in [(L,width,left), (split,R-split,right)]:
        p.lab(title, x, y+14, 13.4, True)
        p.lab(subtitle, x, y+30, 9.3, color=GRAY)
        for i, (label, v, bar) in enumerate(items):
            yy = y+46+i*18
            total = i==len(items)-1
            right_edge = x+w
            label_width = p.stringWidth(label, 'BodyBold' if total else 'Body', 9.15)
            if label_width > w-(82 if bar is not None else 44):
                raise ReportError('Слишком длинная подпись показателя финансовой сверки')
            p.lab(label, x, yy, 9.15, total)
            if bar is not None:
                bar_start = max(x+111, x+label_width+7)
                bar_width = right_edge-42-bar_start
                p.rect(bar_start, yy-7, bar_width, 8, PALE)
                p.rect(bar_start, yy-7, bar_width*float(bar), 8, BLUE)
            if not total:
                p.rule(x, yy+5, right_edge)
            p.lab(mn(v), right_edge, yy, 10, True, right=True)
    p.t += height


def finance_page(p, layout):
    start(p, layout, 'finance', 'Финансовый отчёт')
    working = p.data['working_copy']
    accounts, balances = working['accounts'], working['balances']
    latest_year = max(accounts)
    latest_profit = accounts[latest_year].get('net_profit')
    profit = Decimal(str(latest_profit['value'])) if latest_profit else None
    if profit is not None:
        previous = sorted(accounts)[-2:-1]
        previous_profit = accounts[previous[0]].get('net_profit') if previous else None
        caption = f'Чистая прибыль за {latest_year} год.' if profit >= 0 else f'Чистый убыток за {latest_year} год.'
        if previous_profit:
            prior = Decimal(str(previous_profit['value']))
            caption += ' За '+previous[0]+' год: '+mn(prior)+' млн ₽.'
        banner(p, mn(abs(profit))+' млн ₽', caption)
    active_metrics = [(key, label) for key, label in STATEMENTS if any(key in rows for rows in accounts.values())]
    p.sec('Финансовое состояние', 'тыс. ₽')
    rows = [(label, *(number(Decimal(str(period[key]['value']))/1000, 0) if key in period else 'Не выделено'
                      for period in accounts.values())) for key, label in active_metrics]
    first = A*.54
    table(p, ['Показатель', *(year+' год' for year in accounts)], rows,
          [first, *[(A-first)/len(accounts)]*(len(accounts)-1)], tuple(range(1, len(accounts)+1)),
          size=9.65, pad=2.7, gap=6)
    p.body('Выполнена сверка с предоставленными банковскими выписками.', 9.8, 9)
    finance = layout['finance']
    income = bank_income(p.data)
    own, loans = (Decimal(str(finance[k])) for k in ('own_transfers', 'credit_receipts'))
    rest = income-own-loans
    bank = amount(balances['debt'])
    nonbank = [(r['label'], Decimal(str(r['amount'])), None) for r in finance['nonbank']]
    nonbank_total = sum(v for _, v, _ in nonbank)
    start_day, last_day = (date.fromisoformat(finance[k]) for k in ('incoming_from', 'incoming_through'))
    period = start_day.strftime('%m.%Y')+' – '+last_day.strftime('%m.%Y')
    comparison(p, ('Поступления по выпискам', period+' / млн ₽', [
        (label, v, v/income if income else Decimal(0)) for label, v in [
            ('Между своими счетами', own), ('Полученные кредиты', loans), ('Прочие поступления', rest)]]+
        [('Всего', income, None)]),
        ('Кредитная нагрузка', 'Основной долг на '+date.fromisoformat(balances['debt']['as_of']).strftime('%d.%m.%Y')+' / млн ₽',
         [('Банковский долг', bank, None), ('Небанковский долг', nonbank_total, None), *nonbank,
          ('Всего', bank+nonbank_total, None)]))
    revenue = amount(balances['sales'])-amount(balances['vat'])
    p.body('За '+period+' выручка по бухучёту без НДС составила '+mn(revenue)+' млн ₽. '
           'Обороты по выпискам включают переводы между своими счетами и банковские кредиты.', 9.2, 5)
    ledger = amount(balances['detail'])
    delta = bank-ledger
    if delta:
        account = finance.get('bank_detail_account')
        detail = 'По расшифровке счёта '+account if account else 'По детальной расшифровке'
        p.body(detail+' банковский долг составляет '+mn(ledger)+' млн ₽. '
               'В общей ведомости он на '+mn(abs(delta))+' млн ₽ '+('больше.' if delta > 0 else 'меньше.'), 9.2, 9)
    names = {row['id']: row['name'] for row in p.data['persons']}
    credits = p.data['archive_tables']['credit']
    for pid, day, entries, negative in credits:
        p.sec('Кредитная история', 'ОКБ от '+date.fromisoformat(day).strftime('%d.%m.%Y')+' / ₽')
        if len(credits) > 1:
            p.body(names[pid], 9.6, 5)
        rows = [[ref.replace('_', '_\n', 1), due, *[number(n) for n in values]]
                for ref, due, *values in entries]
        rows.append(['Всего', '', *[number(sum(row[j] for row in entries)) for j in (2, 3, 4)]])
        table(p, ['Договор','Окончание','Сумма','Задолженность','Просрочено'], rows,
              (132, 76, 108, 116), (2, 3, 4), size=9.05, pad=2.8, gap=5)
        p.body(f'Действующих договоров с негативной кредитной историей по сводке ОКБ: {negative}.', 9.5, 6)


def stroke(p, x1, y1, x2, y2, color, width=1, dash=False):
    p.c.saveState()
    p.c.setStrokeColor(p.HexColor(color))
    p.c.setLineWidth(width)
    if dash:
        p.c.setDash(4, 3)
    p.c.line(x1, H-y1, x2, H-y2)
    p.c.restoreState()


def debt_chart(p, tranches, pledge):
    p.ensure(165)
    t = p.t
    left, right = L+31, R-9
    step = (right-left)/(len(tranches)+1)
    peak = max(sum(tranches), pledge)
    target_step = peak/4
    power = Decimal(10)**target_step.adjusted()
    interval = max(i*power for i in map(Decimal, ('1','2','2.5','5','10')) if i*power <= target_step)
    ceiling = peak*Decimal('1.10')
    low, high = t+134, t+17

    def ordinate(amount):
        return low-float(amount/ceiling)*(low-high)

    for i in range(int(peak//interval)+1):
        tick = i*interval
        yy = ordinate(tick)
        p.rule(left, yy, right)
        p.lab(rub(tick/1000000), left-5, yy+3, 8.6, color=GRAY, right=True)
    teal = '#227695'
    py = ordinate(pledge)
    stroke(p, left, py, right, py, teal, 1.4, True)
    p.lab('Залоговая стоимость  '+money(pledge), left+5, py-7, 10, True, teal)
    prior = Decimal(0)
    for i, current in enumerate([*accumulate(tranches), Decimal(0)]):
        x = left+i*step
        y = ordinate(current)
        stroke(p, x, ordinate(prior), x, y, BLUE, 2)
        stroke(p, x, y, x+step, y, BLUE, 2)
        xlabel = 'Погашение' if i == len(tranches) else f'Транш {i+1}'
        p.lab(xlabel, x+step/2+p.stringWidth(xlabel,'BodyBold',8.2)/2, t+151, 8.2, True, right=True)
        amount_label = mn(current) if current else '0 ₽'
        p.lab(amount_label, x+step/2+p.stringWidth(amount_label,'BodyBold',9.5)/2,
              y+(15 if current else -9), 9.5, True, BLUE, right=True)
        prior = current
    p.t += 165


def deadlines(p, contracts):
    dates = [end for _, _, end in contracts]
    first = min(dates).replace(day=1)
    last = max(dates)
    span = (last-first).days or 1
    months = (last.year-first.year)*12+last.month-first.month+1
    left, right = L+125, R-20

    def abscissa(day):
        return left+(day-first).days*(right-left)/span

    bin_size = 12 if months <= 18 else 7
    for start_index in range(0, len(contracts), bin_size):
        rows = contracts[start_index:start_index+bin_size]
        p.ensure(40+32*len(rows))
        y = p.t
        step = max(1, (months+5)//6)
        for month in range(0, months, step):
            year, index = divmod(first.month-1+month, 12)
            day = date(first.year+year, index+1, 1)
            label = MONTHS[index] if months <= 6 else MONTH_SHORT[index]+f' {str(day.year)[2:]}'
            w = p.stringWidth(label, 'BodyBold', 9)
            p.lab(label, min(abscissa(day)+5,R-w), y+12, 9, True, GRAY)
        for i, (name, price, end) in enumerate(rows):
            yy = y+36+i*32
            p.lab(name, L, yy, 10.6, True)
            thousands = price/1000000
            p.lab(number(thousands, 2 if thousands*100 == int(thousands*100) else 3)+' млн ₽',
                  L, yy+12, 9.2, color=GRAY)
            p.rule(left, yy, right)
            x = abscissa(end)
            p.c.setFillColor(p.HexColor(BLUE))
            p.c.circle(x, H-yy, 3.8, stroke=0, fill=1)
            label = str(end.day)+' '+DATE_MONTHS[end.month-1]
            if first.year != last.year:
                label += ' '+str(end.year)
            p.lab(label, min(x-13, R-p.stringWidth(label, 'BodyBold', 9.4)), yy-9, 9.4, True, BLUE)
        p.t += 40+32*len(rows)


def repayment_page(p, layout, contracts, pledge):
    page = start(p, layout, 'repayment', 'Возврат займа за счёт эскроу', 'Погашение займа')
    if page.get('method'):
        p.sec('Порядок расчётов')
        text_group(p, page['method'])
    p.sec('Долг и стоимость залога', 'расчёт по траншам без процентов / млн ₽')
    terms = layout['repayment']
    principals = [Decimal(str(v)) for v in terms['principal_tranches']]
    debt_chart(p, principals, pledge)
    requested = terms.get('document_request_amount')
    if requested is not None:
        p.body('Сумма по заявке на подготовку документов: '+money(Decimal(str(requested)))+'.', 10, 5)
    register = p.data['working_copy']['register']
    total = amount(register['amount'])
    principal = sum(principals)
    p.body('В расчёте заёмщика сумма траншей без комиссии составляет '+money(principal)+
           '. С комиссией '+rub(amount(register['commission']))+' % она составляет '+money(total)+
           '. Разница между залоговой стоимостью и суммой займа: '+money(pledge-principal)+
           ' без комиссии и '+money(pledge-total)+' с комиссией.', 10, 9)
    p.sec('Сроки окончания работ', str(contracts[0][2].year) if len({r[2].year for r in contracts}) == 1 else '')
    deadlines(p, contracts)
    early_ids = set(terms.get('early_contracts', []))
    if early_ids:
        indexes = sorted(p.data['escrow']['numbers'][ref] for ref in early_ids)
        early = {'Эскроу '+str(i) for i in indexes}
        total = sum(v for name, v, _ in contracts if name in early)
        if len(indexes) > 2 and indexes[-1]-indexes[0]+1 == len(indexes):
            names = f'Эскроу {indexes[0]}–{indexes[-1]}'
        else:
            names = ', '.join('Эскроу '+str(i) for i in indexes)
        captions = page.get('timing', [])
        banner(p, money(total), 'Цена по договорам '+names+'. '+' '.join(captions))
    else:
        text_group(p, page.get('timing', []))
    link_row(p, [('Обороты и контракты', 'turnover')])


def turnover_page(p, layout, contracts):
    start(p, layout, 'turnover', 'Движение денег и контракты', 'Обороты и расчёты')
    months = p.data['archive_tables']['months']
    for i in range(0, len(months), 12):
        if i:
            p.continuation()
        bank_chart(p, months[i:i+12], compact=True)
    p.sec('Контракты с заказчиками', 'по договорам подряда')
    rows = [(label, rub(price), end.strftime('%d.%m.%Y')) for label, price, end in contracts]
    rows.append(('Всего', rub(sum(price for _, price, _ in contracts)), ''))
    table(p, ['Договор','Цена договора, ₽','Окончание работ'], rows,
          (172, 177), (1, 2), size=9.5, pad=2.4, gap=1)


def draw_escrow(p, layout):
    pledge = collateral_value(layout['collateral'])
    land_area = sum(amount(item['fields']['area']) for item in p.data['properties'])
    contracts = escrow_contracts(p.data)
    overview(p, layout, land_area, pledge)
    funding(p, layout, p.contents.get('warnings', []))
    collateral_pages(p, layout, land_area, pledge)
    checks_page(p, layout)
    finance_page(p, layout)
    repayment_page(p, layout, contracts, pledge)
    turnover_page(p, layout, contracts)
