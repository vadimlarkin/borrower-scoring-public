"""Participant check tables for the investor report."""


def has_checks(data, person):
    return bool(data['investor_view']['persons'][person['id']]['checks'])


def draw_person(p, person):
    from investor_pdf import day, table
    from render_report import A

    p.new('checks-'+person['id'], 'Результаты проверки',
          person['name']+' / '+', '.join(person['roles']), 'Участники сделки')
    prepared = p.data['investor_view']['persons'][person['id']]
    dates = p.data.get('book_dates', {}).get(person['id'], [])
    if dates:
        p.body('\n'.join(f'Дата проверки в книге {day(checked)}. Дата источника в сохранённой карточке {day(source)}.'
                         for checked, source in dates), 9.3, 6)
    rows = []
    for record in prepared['checks']:
        label = 'ФССП' if record['key'] == 'fssp' else record['label']
        if record['key'] == 'focus' and prepared['organizations']:
            for company in prepared['organizations']:
                detail = company['name']+'\nИНН '+company['inn']+'\n'+company['role']
                rows.append([label, detail, company.get('scope'), company.get('date')])
        else:
            rows.append([label, record['display'], record.get('scope'), record.get('date')])
    for row in rows:
        for index in (2, 3):
            if not row[index] or row[index].strip() in {'-', '–', '—'}:
                row[index] = ''
        if row[3]:
            row[3] = day(row[3])
    label_width = max(105, min(136, max(p.stringWidth(word, 'Body', 9.3)+16
                                      for row in rows for word in row[0].split())))
    table(p, ['Предмет проверки', 'Результат', 'Охват', 'Дата'], rows,
          [label_width, 350-label_width, 93, A-443], size=9.3, pad=2.2, justify_second=False)


def draw(p):
    for person in p.data['persons']:
        if has_checks(p.data, person):
            p.group(draw_person, person)
