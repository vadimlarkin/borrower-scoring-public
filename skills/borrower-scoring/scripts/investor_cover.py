"""One-page investor cover for form 0.8. Show only prepared report facts."""
from decimal import Decimal
from os.path import commonprefix

from investor_pdf import day, known, show
from render_report import A, BLUE, GRAY, L, PAGE_LINK_RESERVE, R, ReportError, number

LEFT = 273
RIGHT = L+LEFT+14
COLUMN = R-RIGHT
TARGETS = [('Фототаблица', 'album'), ('Финансовый отчёт', 'financial'),
           ('Полное заключение', 'conclusion')]


def cover(p):
    section = p.data['sections']['cover']
    fields = section['fields']
    review = getattr(p, 'seven', {}).get('cover') or {}
    borrowers = [person['name'] for person in p.data['persons']
                 if any(role.casefold() in ('заёмщик', 'заемщик') for role in person['roles'])]
    subject = ' / '.join(borrowers) or p.data['subject']
    p.new('cover', p.data['title'], subject+' / '+day(p.data['as_of']))
    summary = review.get('project_summary') or show(fields['project_summary'])
    p.sec('Суть проекта')
    if not summary:
        p.gaps.append('Суть проекта')
    p.body(summary or 'Нет данных', size=10.6, gap=9)
    terms(p, fields, review.get('repayment_type'))
    p.sec('Залог')
    p.ensure(18)
    start = p.t
    collateral(p, show(fields.get('security_terms', {})))
    participants(p, review.get('borrower_summary', show(fields['borrower_summary'])))
    left_end = p.t
    p.t = start
    photo(p, section['image'], review.get('photo_orientation'))
    p.t = max(p.t, left_end)+8
    source = review.get('return_source')
    if not source:
        source = show(p.data['sections']['project']['fields'].get('repayment_source', {}))
        p.gaps.append('Источник возврата займа: нет согласованного текста титула')
    documents(p, section, source, review.get('documents'))
    if p.data.get('requested_qualifications'):
        p.sec('Оговорки по сделке')
        for paragraph in p.data['requested_qualifications']:
            p.body(paragraph, 9.6, 8)
    if p.pages:
        raise ReportError('Обложка формы 0.8 не помещается на одной странице')


def terms(p, fields, repayment):
    items = []
    for key, label in [('amount', 'Сумма займа'), ('rate', 'Ставка'),
                       ('term', 'Срок'), ('repayment', 'Погашение')]:
        fact = fields[key]
        text = repayment if key == 'repayment' and repayment else show(fact)
        if not text:
            p.gaps.append(label)
        if key == 'rate' and known(fact) and isinstance(fact['value'], (int, float)) and not fact.get('unit'):
            text += ' % годовых'
        items.append((text, label))
    p.sec('Условия займа')
    if not any(text for text, _ in items):
        p.ensure(72)
        p.rect(L, p.t, A, 60)
        p.para('Сумма, ставка, срок займа и порядок погашения в материалах сделки не подтверждены.',
               L+10, p.t+9, A-20, 10.4, justify=False)
        p.t += 72
        return
    width = (A-24)/4
    sizes = [14 if p.stringWidth(text, 'BodyBold', 14) <= width-20 else 12 for text, _ in items]
    height = max(60, 30+max(p.para(text or 'Нет данных', 0, None, width-20, size, True, justify=False)
                            for (text, _), size in zip(items, sizes)))
    p.ensure(height+12)
    for i, ((text, label), size) in enumerate(zip(items, sizes)):
        x = L+i*(width+8)
        p.rect(x, p.t, width, height)
        p.para(text or 'Нет данных', x+10, p.t+6, width-20, size, True, justify=False)
        p.lab(label, x+10, p.t+height-10, 9.1, color=GRAY)
    p.t += height+12


def property_rows(objects):
    if len(objects) == 1:
        obj = objects[0]
        fields = obj['fields']
        rows = [(show(fields['type']) or obj['name'], show(fields['area'])),
                (show(fields['address']), show(fields['cadastral']))]
        for key, label in [('owner', 'Правообладатель'), ('market_value', 'Рыночная стоимость'),
                           ('pledge_value', 'Залоговая стоимость')]:
            if known(fields.get(key, {})):
                rows.append((label, show(fields[key])))
        return [row for row in rows if any(row)]
    addresses = [show(obj['fields']['address']) for obj in objects]
    shared = commonprefix(addresses) if all(addresses) else ''
    prefix = shared.rstrip(' ,·') if shared.endswith((', ', ' · ')) else shared.rpartition(',')[0]
    if addresses and len(set(addresses)) == 1:
        prefix = addresses[0]
    rows = [(prefix, '')] if prefix else []
    for obj, address in zip(objects, addresses):
        fields = obj['fields']
        detail = ' · '.join(filter(None, (show(fields['area']), show(fields['pledge_value']))))
        name = obj['name']
        remainder = address[len(prefix):].lstrip(' ,·') if prefix else address
        if remainder and remainder.casefold() in name.casefold():
            name = remainder
        elif remainder:
            name += '\n'+remainder
        rows.append((name, detail))
    amounts = [obj['fields']['pledge_value'] for obj in objects]
    if amounts and all(known(a) and isinstance(a['value'], (int, float)) and a.get('unit') == '₽'
                       for a in amounts):
        total = sum(Decimal(str(a['value'])) for a in amounts)
        rows.append(('Общая залоговая стоимость', number(total, 0 if total == total.to_integral_value() else 2)+' ₽'))
    return rows


def collateral(p, security):
    rows = property_rows(p.data['properties'])
    if not rows:
        p.gaps.append('Предмет залога')
        rows = [(security or 'Нет подтверждённых сведений о предмете залога', '')]
    lines = [' · '.join(filter(None, row)) for row in rows]
    heights = [p.para(line, 0, None, LEFT-20, 9.6, i == 0, justify=False)
               for i, line in enumerate(lines)]
    height = max(145, sum(heights)+6*len(lines)+16)
    p.ensure(height+9)
    p.rect(L, p.t, LEFT, height)
    top = p.t+9
    for i, line in enumerate(lines):
        total = rows[i][0] == 'Общая залоговая стоимость'
        if total:
            top = max(top, p.t+height-heights[i]-9)
            p.rule(L+10, top-4, L+LEFT-10)
        top += p.para(line, L+10, top, LEFT-20, 9.6, i == 0 or total, justify=False)+6
    p.t += height+9


def participants(p, summary):
    people = []
    for person in p.data['persons']:
        roles = {role.casefold() for role in person['roles']}
        if roles & {'заёмщик', 'заемщик'}:
            people.append(('Заёмщик', person['name']))
        elif any(role.startswith('поручител') for role in roles):
            people.append(('Поручитель', person['name']))
    if not people:
        p.gaps.append('Участники сделки')
    p.ensure(25)
    heading = 'Заёмщик и поручители' if any(role == 'Поручитель' for role, _ in people) else 'Заёмщик'
    p.lab(heading, L, p.t+14, 14, True)
    p.t += 23
    for role, name in people:
        name_h = p.para(name, 0, None, LEFT-20, 10.6, True, justify=False)
        card = max(43, name_h+28)
        p.ensure(card+5)
        p.rect(L, p.t, LEFT, card)
        p.lab(role, L+10, p.t+16, 8.8, True, BLUE)
        p.para(name, L+10, p.t+20, LEFT-20, 10.6, True, justify=False)
        p.t += card+5
    if summary:
        block = p.para(summary, 0, None, LEFT-20, 9.6, justify=False)+16
        p.ensure(block+5)
        p.rect(L, p.t, LEFT, block)
        p.para(summary, L+10, p.t+8, LEFT-20, 9.6, justify=False)
        p.t += block+5


def photo(p, picture, orientation):
    title, target = TARGETS[0]
    x = R-p.stringWidth(title, 'Body', 9.7)-PAGE_LINK_RESERVE
    ratio = 4/3 if orientation == 'landscape' else 3/4
    height = COLUMN/ratio
    if picture:
        focus = picture.get('album_focus', .5)
        iw, ih = picture['pixel_size']
        if iw/ih < ratio:
            focus = 1-focus
        p.picture(picture, RIGHT, p.t, COLUMN, height, focus=focus)
        caption = p.para(picture['caption'], RIGHT, p.t+height+3, x-RIGHT-5, 8.3, color=GRAY, justify=False)
    else:
        p.gaps.append('Изображение на обложке')
        p.rect(RIGHT, p.t, COLUMN, height)
        text = 'ОБРАЗЕЦ'
        p.lab(text, RIGHT+(COLUMN-p.stringWidth(text,'BodyBold',20))/2, p.t+height/2+7,
              20, True, '#D52222')
        caption = 0
    p.link(title, target, x, p.t+height+13, numbered=True)
    p.t += height+max(caption+5, 17)


def documents(p, section, summary, short_docs):
    if short_docs is not None:
        docs = short_docs
    elif 'presented_documents' in section:
        docs = []
        for entry in section['presented_documents']:
            title = entry['title'].removesuffix(' →')
            issuer = entry.get('issuer')
            if issuer and issuer.casefold() not in title.casefold():
                title += ' · '+issuer
            docs.append(title)
    else:
        docs = [show(entry) for entry in section['documents'] if known(entry)]
    if not docs:
        p.gaps.append("Документы")
    if not summary:
        p.gaps.append("Источник возврата займа")
    summary = summary or "Нет данных"
    heights = [p.para(title, 0, None, LEFT-10, 9.6, justify=False) for title in docs]
    summary_h = p.para(summary, 0, None, COLUMN-20, 9.4)
    heading = 26
    block = max(sum(heights), summary_h)+heading+25
    p.ensure(block)
    p.rect(RIGHT, p.t, COLUMN, block)
    p.lab('Источник возврата займа', RIGHT+10, p.t+17, 14, True)
    p.para(summary, RIGHT+10, p.t+heading, COLUMN-20, 9.4)
    p.lab('Документы', L, p.t+17, 14, True)
    top = p.t+heading
    for title, height in zip(docs, heights):
        p.rect(L, top+4, 3, 3, BLUE)
        p.para(title, L+10, top, LEFT-10, 9.6, justify=False)
        top += height
    for title, key in TARGETS[1:]:
        p.link(title, key, L if key == 'financial' else RIGHT+10, p.t+block-10, numbered=True)
    p.t += block+8
