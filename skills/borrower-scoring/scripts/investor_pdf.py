"""Investor composition of a verified full report, using the common brand assets.

This module receives the prepared report and only selects what to display. The
caller owns source/receipt validation, readiness, and atomic publication.
"""
from collections import defaultdict
from copy import deepcopy
from datetime import date
from decimal import Decimal
from hashlib import sha256
import io
from os.path import commonprefix
import re
from pathlib import Path

from collateral_chart import coverage_inputs
from render_report import (
    draw_coverage, investor_turnover, turnover,
    A, BLUE, GRAY, H, L, LIMIT, R, W, LABELS, Pages, ReportError,
    loan_amount, load_assets, number, validate_images, value,
)



PROPERTY_LABELS = {
    'condition': 'Характеристики', 'owner': 'Правообладатель',
    'market_value': 'Рыночная стоимость', 'pledge_value': 'Залоговая стоимость',
    'reported_market_value': 'Рыночная стоимость по отчёту',
    'reported_valuation_date': 'Дата оценки по отчёту',
}



_ROLE_ALIASES = {
    'borrower': 'заёмщик', 'co_borrower': 'созаёмщик', 'co-borrower': 'созаёмщик',
    'guarantor': 'поручитель', 'pledger': 'залогодатель', 'seller': 'продавец',
    'buyer': 'покупатель', 'director': 'руководитель', 'founder': 'учредитель',
    'participant': 'участник', 'owner': 'владелец', 'beneficiary': 'бенефициар',
    'creditor': 'кредитор', 'counterparty': 'контрагент', 'representative': 'представитель',
    'contractor': 'подрядчик', 'заемщик': 'заёмщик', 'созаёмщик': 'созаёмщик',
    'созаемщик': 'созаёмщик',
}


def public_role(role):
    return _ROLE_ALIASES.get(role.casefold(), role)


def public_name(person):
    name = person['name']
    return 'ИП ' + name if person.get('kind') == 'ip' and not name.startswith('ИП ') else name


def known(fact):
    return (fact.get('status') in {'confirmed', 'calculated'} and fact.get('value') is not None
            and str(fact['value']).strip() not in {'', '-', '—', '–'})


def show(fact):
    return value(fact) if known(fact) else ''


def day(text):
    if not text:
        return '—'
    try:
        return date.fromisoformat(text).strftime('%d.%m.%Y')
    except ValueError:
        # Earlier report inputs sometimes contain already formatted dates.
        return text


def table(p, headers, rows, widths, **options):
    """Omit empty columns without changing the order or numeric alignment."""
    rows = [row for row in rows if any(row)]
    if not rows:
        return
    keep = [i for i in range(len(headers)) if any(row[i] for row in rows)]
    total = sum(widths[i] for i in keep)
    numeric = options.pop('nums', ())
    p.tab([headers[i] for i in keep], [[row[i] for i in keep] for row in rows],
          [widths[i]*A/total for i in keep],
          nums=tuple(j for j, i in enumerate(keep) if i in numeric), **options)


def cover_terms(p, f):
    terms = [
        ('amount', 'Сумма займа'), ('rate', 'Ставка по займу'),
        ('term', 'Срок возврата'), ('repayment', 'Основной долг'),
    ]
    terms = [(key, label) for key, label in terms if known(f[key])]
    if not terms:
        return
    p.sec('Условия займа'+financing_date(p.data, f['amount']))
    span = (A - 8*(len(terms)-1))/len(terms)
    texts = []
    for key, label in terms:
        text = loan_amount(f[key], 1) if key == 'amount' and known(f[key]) else show(f[key])
        if key == 'rate' and known(f[key]) and isinstance(f[key]['value'], (int, float)) and not f[key].get('unit'):
            text += ' % годовых'
        texts.append((label, text))
    height = max(p.para(text, 0, None, span-20, 12, True, justify=False)
                 + p.para(label, 0, None, span-20, 9.1, justify=False) + 26
                 for label, text in texts)
    p.ensure(height+12)
    for i, (label, text) in enumerate(texts):
        x = L + i*(span+8)
        p.rect(x, p.t, span, height)
        p.para(text, x+10, p.t+8, span-20, 12, True, justify=False)
        label_height = p.para(label, 0, None, span-20, 9.1, justify=False)
        p.para(label, x+10, p.t+height-8-label_height, span-20, 9.1, color=GRAY, justify=False)
    p.t += height+12


def financing_date(data, fact):
    sources = {source['id']: source for source in data['sources']}
    dates = {sources[ref].get('document_date') for ref in fact.get('sources', [])}
    if len(dates) == 1 and None not in dates:
        return ' от '+day(dates.pop())
    return ''


def cover(p):
    s = p.data['sections']['cover']
    f = s['fields']
    p.new('cover', p.data['title'])
    targets = cover_targets(p.data)
    if targets:
        p.ensure(22)
        for i, (title, key) in enumerate(targets):
            p.link(title, key, L+i*A/2, p.t+9)
        p.t += 22
    if known(f['project_summary']):
        p.sec('Описание проекта')
        p.body(show(f['project_summary']), size=10.4, gap=9)
    cover_terms(p, f)

    objects = p.data['properties']
    if objects:
        p.sec('Залоговая стоимость')
    vals = [obj['fields']['pledge_value'] for obj in objects]
    total = None
    if vals and all(known(x) and isinstance(x['value'], (int, float)) and
                    x.get('unit') == '₽' for x in vals):
        total = sum(Decimal(str(x['value'])) for x in vals)
    rows = []
    for obj in objects:
        fields = obj['fields']
        name = show(fields['address']) if known(fields['address']) else obj['name']
        description = ' · '.join(show(fields[key]) for key in ('area', 'pledge_value') if known(fields[key]))
        rows.append([name, description])
    if total is not None:
        rows.append(['Общая залоговая стоимость', number(total, 0 if total == total.to_integral_value() else 2)+' ₽'])
    picture = s['image']
    if picture:
        width = (A-14)/2 if rows else A
        panel = '\n\n'.join('\n'.join(filter(None, row)) for row in rows)
        # Share only complete comma-separated address components. Keep the
        # original rows for the full-width fallback and the individual sheets.
        if len(objects) > 1 and all(known(obj['fields']['address']) for obj in objects):
            addresses = [row[0] for row in rows[:len(objects)]]
            prefix = commonprefix(addresses).rpartition(',')[0]
            if prefix and all(address[len(prefix)+1:].strip() for address in addresses):
                lines = [' · '.join(filter(None, (name[len(prefix)+1:].strip(), description)))
                         for name, description in rows[:len(objects)]]
                panel = prefix+'\n\n'+'\n'.join(lines)
                if total is not None:
                    panel += '\n\n'+' · '.join(rows[-1])
        panel_height = p.para(panel, 0, None, width-20, 9.4, justify=False)+16
        if rows and panel_height > 190:
            table(p, ['Предмет залога','Площадь и стоимость'], rows, [A-180,180], size=9.4, pad=2.5)
            rows = []
            width, panel_height = A, 0
        height = min(125, width/photo_ratio(picture))
        caption = p.para(picture['caption'], 0, None, width, 8.3, justify=False)
        block = max(panel_height, height+5+caption)
        p.ensure(block+10)
        if rows:
            p.rect(L, p.t, width, block)
            p.para(panel, L+10, p.t+8, width-20, 9.4, justify=False)
        frame(p, picture, R-width, width, height)
        p.para(picture['caption'], R-width, p.t+height+5, width, 8.3, color=GRAY, justify=False)
        p.t += block+10
    elif rows:
        table(p, ['Предмет залога','Площадь и стоимость'], rows, [A-180,180], size=9.4, pad=2.5)

    roles = defaultdict(list)
    for person in p.data['persons']:
        for role in person['roles']:
            roles[role].append(person['name'])
    role_rows = [[role[:1].upper()+role[1:], ', '.join(names[start:start+5])]
                 for role, names in roles.items() for start in range(0,len(names),5)]
    if role_rows:
        p.sec('Участники сделки')
        p.tab(['Роль','Участники'], role_rows, [133,A-133],
          size=9.1, pad=2.6, gap=8, justify_second=False)
    if 'presented_documents' in s:
        docs = [entry['title'].removesuffix(' →') for entry in s['presented_documents']]
    else:
        docs = [show(entry) for entry in s['documents'] if known(entry)]
    if docs:
        p.sec('Документы по сделке')
        p.body('\n'.join(docs), size=9.2, gap=8)
    if known(f.get('security_terms', {})):
        p.sec('Условия залога')
        p.body(show(f['security_terms']), size=9.6, gap=8)
    if p.data.get('requested_qualifications'):
        p.sec('Оговорки по сделке')
        for paragraph in p.data['requested_qualifications']:
            p.body(paragraph, 9.6, 8)


def cover_targets(data):
    import investor_checks
    import investor_finance

    targets = []
    if investor_finance.has_finance(data):
        targets.append(('Финансовый отчёт', 'financial'))
    if any(investor_checks.has_checks(data, person) for person in data['persons']):
        targets.append(('Результаты проверки участников', 'checks'))
    return targets


def has_project(data):
    project = data['sections']['project']
    cover = data['sections']['cover']['fields']
    return (any(known(cover[key]) for key in ('amount','term')) or
            any(known(project['fields'].get(key, {})) for key in
                ('purpose','dates','repayment_source','planned_amount','planned_term',
                 'offer','budget','own_funds','use_of_funds')) or
            any(known(fact) for row in project['budget'] for fact in row.values()) or
            any(known(row['event']) and show(row['period']).strip().casefold() != 'ближайшие платежи'
                for row in project['milestones']) or
            ('escrow' in data and investor_turnover(data)))


def project(p, *, heading=True):
    s = p.data['sections']['project']
    f = s['fields']
    if heading:
        p.new('project', 'Финансирование проекта')
    rows = [[label, show(f[key])] for key,label in (
        ('purpose','Цель займа'), ('dates','Сроки проекта'), ('repayment_source','Источник погашения и план продаж'),
    ) if known(f[key])]
    if rows:
        p.sec('Цель займа и порядок погашения')
        p.tab(['Показатель', 'Значение'], rows, [148,A-148], size=9.7, pad=3.5)
    c = p.data['sections']['cover']['fields']
    rows = []
    if known(c['amount']) or known(c['term']):
        rows.append(['Условия займа'+financing_date(p.data,c['amount']),
                     loan_amount(c['amount'], 1) if known(c['amount']) else '',show(c['term'])])
    plan_amount = f.get('planned_amount', {})
    plan_term = f.get('planned_term', {})
    has_plan = known(plan_amount) and known(plan_term)
    common_basis = (has_plan and plan_amount.get('as_of') == plan_term.get('as_of') and
                    set(plan_amount['sources']) == set(plan_term['sources']))
    def plan_label(fact, separate=False):
        label = 'Финансовый план заёмщика'
        if fact.get('as_of'):
            label += ' от '+day(fact['as_of'])
        if separate:
            source_names = {source['id']: source['title'] for source in p.data['sources']}
            label += '\n'+', '.join(source_names[ref] for ref in fact['sources'])
        return label
    if common_basis:
        rows.append([plan_label(plan_amount), loan_amount(plan_amount, 1), show(plan_term)])
    else:
        if known(plan_amount):
            rows.append([plan_label(plan_amount, True), loan_amount(plan_amount, 1), ''])
        if known(plan_term):
            rows.append([plan_label(plan_term, True), '', show(plan_term)])
    if rows:
        p.sec('Условия финансирования')
        table(p, ['Основание','Сумма займа','Срок'], rows, [240,118,A-358], size=9.7, pad=3.5, nums=(1,))
    if not has_plan and known(f['offer']):
        p.body(show(f['offer']), 10.1, 8)
    budget = [[show(row[key]) for key in ('item', 'amount')] for row in s['budget']]
    amounts = [label+': '+show(f[key])+'.' for label,key in
               [('Бюджет проекта','budget'),('Собственные средства','own_funds')] if known(f[key])]
    if amounts or known(f['use_of_funds']) or any(map(any, budget)):
        p.sec('Бюджет проекта')
        if amounts:
            p.body(' '.join(amounts), 10.1, 6)
        if known(f['use_of_funds']):
            p.body(show(f['use_of_funds']), 10.1, 8)
        table(p, ['Статья расходов','Сумма'],
              budget, [A-147,147], size=9.5, pad=3.1, nums=(1,))
    # A payment reminder is not a project milestone. Legacy files use this row
    # label for near-term bank debits, which are kept in the source report.
    milestones = [row for row in s['milestones'] if known(row['event']) and show(row['period']).strip().casefold() != 'ближайшие платежи']
    if milestones:
        p.sec('График реализации проекта')
        table(p, ['Период','Этап'], [[show(row['period']), show(row['event'])] for row in milestones],
              [148,A-148], size=9.7, pad=3.5)
    if heading and 'escrow' in p.data:
        turnover(p, joined=True, investor=True)


def property_page(p, item):
    p.new('collateral-'+item['id'], 'Предмет залога', item['name'], 'Обеспечение')
    fields = item['fields']
    labels = dict(PROPERTY_LABELS)
    if known(fields.get('reported_market_value', {})) and fields['market_value']['status'] == 'calculated':
        labels['market_value'] = 'Расчётная рыночная стоимость'
        labels['valuation_date'] = 'Дата расчётной оценки'
    rows = []
    for key, fact in fields.items():
        if key == 'valuation_date' and not known(fields['market_value']):
            continue
        if key == 'reported_valuation_date' and not known(fields.get('reported_market_value', {})):
            continue
        if known(fact):
            display = day(fact['value']) if known(fact) and key in {'valuation_date','reported_valuation_date'} else show(fact)
            rows.append([labels.get(key, LABELS.get(key,key)), display])
    if rows:
        p.tab(['Показатель','Значение'], rows, [148,A-148], size=9.6, pad=2.5, gap=9)
    if item['photos']:
        photo_rows(p, item['photos'])


def photo_ratio(photo):
    width, height = photo['pixel_size']
    return 3/4 if width < height else 4/3


def frame(p, photo, x, available, height):
    """Crop with a PDF clip, retaining original pixels for identity checks."""
    ratio = photo_ratio(photo)
    width = height*ratio
    x += (available-width)/2
    iw, ih = photo['pixel_size']
    contain = photo['kind'] != 'photo'
    top = p.t
    if contain:
        top += (height-min(height, width*ih/iw))/2
    focus = photo.get('album_focus', .5)
    if iw/ih < ratio:
        # ReportLab computes the vertical offset from the bottom of the frame.
        focus = 1-focus
    p.picture(photo, x, top, width, height, contain=contain, focus=focus)


def photo_rows(p, photos):
    gap = 9
    # Balance the last rows. Four pictures need no extra page for a lone frame.
    rows = []
    per_row = 4 if len(photos) == 4 else 3
    count = (len(photos)+per_row-1)//per_row
    start = 0
    for i in range(count):
        size = len(photos)//count + int(i < len(photos)%count)
        row = photos[start:start+size]
        start += size
        ratios = [photo_ratio(photo) for photo in row]
        height = min(210, (A-gap*(size-1))/sum(ratios))
        widths = [height*r for r in ratios]
        caption = max(p.para(photo['caption'], 0, None, w, 8.8, justify=False)
                      for photo,w in zip(row,widths))
        rows.append((row, widths, height, caption+11))
    for index,(row,widths,height,extra) in enumerate(rows):
        if not index or p.t+height+extra > LIMIT:
            p.sec('Фотографии объекта' if not index else 'Фотографии объекта · продолжение')
        p.ensure(height+extra)
        x = L+(A-sum(widths)-gap*(len(row)-1))/2
        for photo,width in zip(row,widths):
            frame(p, photo, x, width, height)
            p.para(photo['caption'], x, p.t+height+3, width, 8.8, color=GRAY, justify=False)
            x += width+gap
        p.t += height+extra


def participant_table(p, *, heading=True):
    if heading:
        p.new('parties', 'Участники сделки', category='Проверка лиц')
    rows, scores = [], []
    sources = {source['id']: source for source in p.data['sources']}
    for person in p.data['persons']:
        score = person['score']
        identifier = show(person['identifier'])
        if identifier.isascii() and identifier.isdigit():
            identifier = 'ИНН '+identifier
        details = '\n'.join(filter(None, (', '.join(person['roles']), identifier)))
        if known(score):
            source = sources[score['sources'][0]]
            bureau = source.get('credit_report', {}).get('bureau')
            score_day = score.get('as_of') or source.get('document_date')
            if bureau or score_day:
                details += '\n'+ ' · '.join(filter(None, (bureau, day(score_day) if score_day else None)))
        rows.append([person['name'], details, ''])
        scores.append({**score, 'maximum':person['score_max']} if known(score) else None)
    if any(scores):
        p.tab(['ФИО / Наименование','Роль в сделке и ИНН','Рейтинг БКИ'], rows,
              [210,A-302,92], size=9.6, pad=3.4, scores=scores, compact_scores=True, justify_second=False)
    else:
        table(p, ['ФИО / Наименование','Роль в сделке и ИНН'], [row[:2] for row in rows],
              [240,A-240], size=9.6, pad=3.4, justify_second=False)


def check_pages(p):
    import investor_checks
    investor_checks.draw(p)


def confirmed_borrower_inn(data):
    borrowers = [person for person in data['persons'] if any(
        role.strip().casefold().replace('ё','е') in {'заемщик','borrower'} for role in person['roles'])]
    if len(borrowers) > 1:
        subject = data['subject'].strip().casefold()
        borrowers = [person for person in borrowers if subject in
                     {person['name'].strip().casefold(), 'ип '+person['name'].strip().casefold()}]
    if len(borrowers) != 1 or not known(borrowers[0]['identifier']):
        raise ReportError('В отчёте не подтверждён ИНН заёмщика для сверки финансового листа')
    identity = str(borrowers[0]['identifier']['value']).strip()
    if re.fullmatch(r'\d{10}|\d{12}', identity):
        return identity
    numbers = re.findall(r'(?<!\w)ИНН\s*(\d{12}|\d{10})(?!\d)', identity, re.IGNORECASE)
    if len(set(numbers)) != 1:
        raise ReportError('В отчёте не подтверждён однозначный ИНН заёмщика')
    return numbers[0]


def checked_financial_sheet(data, reference, base_dir):
    from pypdf import PdfReader

    path = Path(reference['path'])
    base_dir = Path(base_dir).resolve()
    resolved = (base_dir/path).resolve()
    if path.is_absolute() or not resolved.is_relative_to(base_dir):
        raise ReportError('Финансовый лист должен находиться в комплекте отчёта')
    content = resolved.read_bytes()
    if sha256(content).hexdigest() != reference['sha256']:
        raise ReportError('Изменилась контрольная сумма финансового листа')
    if reference['subject'] != data['subject'] or date.fromisoformat(reference['as_of']) > date.fromisoformat(data['as_of']):
        raise ReportError('Финансовый лист относится к другой дате или заёмщику')
    reader = PdfReader(io.BytesIO(content), strict=True)
    if len(reader.pages) != 1 or reader.attachments:
        raise ReportError('Финансовый лист должен состоять из одной страницы без вложений')
    page = reader.pages[0]
    text = ' '.join((page.extract_text() or '').split())
    if abs(float(page.mediabox.width)-W) > .1 or abs(float(page.mediabox.height)-H) > .1 or not text:
        raise ReportError('Финансовый лист должен быть непустым листом A4')
    subject = ' '.join(reference['subject'].split())
    sheet_date = reference['as_of']
    if subject not in text:
        raise ReportError('В финансовом листе не найден заёмщик')
    inn = confirmed_borrower_inn(data)
    subject_pattern = re.escape(subject)
    inn_pattern = r'ИНН\s*'+re.escape(inn)+r'(?!\d)'
    divider = r'[\s,;/·—():.-]*'
    credentials = re.search(subject_pattern+divider+inn_pattern+r'|'+inn_pattern+divider+subject_pattern,
                            text, re.IGNORECASE)
    if not credentials:
        raise ReportError('ИНН заёмщика в финансовом листе расходится с отчётом')
    # Distinguish the financial cutoff in the title strip from dates of credit
    # reports, account periods and payment schedules appearing in the body.
    header_date = re.search(r'(?:ФИНАНСОВЫЙ АНАЛИЗ|ОБРАЗЕЦ / УСЛОВНЫЕ ДАННЫЕ)\s*/\s*'
                            r'(\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2})', text, re.IGNORECASE)
    if not header_date or header_date.group(1) not in {sheet_date, day(sheet_date)}:
        raise ReportError('Дата среза в финансовом листе расходится с отчётом')
    if page.get('/Annots'):
        raise ReportError('Финансовый лист не должен содержать интерактивных ссылок')
    return content


def financial_page(p, base_dir):
    import investor_finance
    if investor_finance.has_finance(p.data):
        investor_finance.draw(p, base_dir)


CONTINUATION = ' · продолжение'
NATIVE_FINANCIAL_TITLES = ('Финансовый отчёт', 'Финансовый отчёт ИП', 'Анализ финансового состояния',
                           'Анализ финансового состояния ИП')


class PageFull(Exception):
    """The measured section needs a page of its own."""


class InvestorPages(Pages):
    def table_data(self, section, key, widths):
        from render_report import COL_LABELS
        from report_schema import TABLES

        columns = TABLES[key]
        numeric = {'amount','receipts','principal_paid','interest_paid','received','balance'}
        rows = [[show(row[k]) for k in columns] for row in section[key]
                if key != 'monthly' or any(known(row[k]) for k in columns if k in numeric)]
        table(self, [COL_LABELS[k] for k in columns], rows, widths,
              nums=tuple(i for i,k in enumerate(columns) if k in numeric))

    inline = False
    measuring = False

    def group(self, draw, *args):
        """Try the same drawing primitives on a scratch page before committing ink."""
        if self.c is not None and self.key not in {'cover', 'financial'}:
            probe = InvestorPages(self.data, self.logo, image_reader=self.image_reader)
            probe.new('measure', '')
            probe.t = self.t
            probe.inline = probe.measuring = True
            try:
                draw(probe, *args)
            except PageFull:
                pass
            else:
                self.inline = not probe.pages and probe.t <= LIMIT
        draw(self, *args)

    def new(self, key, title, subtitle=None, category=''):
        if getattr(self, 'report24', False):
            self.end()
            self.buffer = io.BytesIO()
            self.c = self.Canvas(self.buffer, pagesize=(W, H), invariant=1, pageCompression=1)
            self.c.setAuthor('ВБетон')
            self.c.setTitle(self.data['title'])
            self.key, self.title, self.category = key, title, category
            self.subtitle_base = subtitle
            self.joined = []
            self.logo_draw()
            if self.data['demo']:
                self.lab('ОБРАЗЕЦ / УСЛОВНЫЕ ДАННЫЕ', R, 24, 8, True, right=True)
            self.lab(category.upper(), R, 40, 10, True, BLUE, right=True)
            self.rule(L, 57, R)
            self.t = 73 + self.para(title, L, 73, A, 25, True, justify=False) + 10
            self.heading_bottom = self.t
            if subtitle:
                self.t += self.para(subtitle, L, self.t, A, 10, color=GRAY, justify=False) + 8
            if self.t > 310:
                raise ReportError('Слишком длинный заголовок страницы')
            return
        if not self.inline:
            super().new(key, title, subtitle, category)
            self.joined = []
            return
        self.inline = False
        height = self.para(title, L, None, A, 17, True, justify=False)+16
        if subtitle:
            height += self.para(subtitle, L, None, A, 10, justify=False)+5
        self.ensure(height)
        self.joined.append({'key':key, 'title':title})
        self.rule(L, self.t+1, R)
        self.t += 9+self.para(title, L, self.t+9, A, 17, True, justify=False)+7
        if subtitle:
            self.t += self.para(subtitle, L, self.t, A, 10, color=GRAY, justify=False)+5

    def continuation(self):
        if getattr(self, 'report24', False):
            raise ReportError('Раздел не помещается на одной странице: ' + self.title)
        if self.measuring:
            raise PageFull
        super().continuation()

    def end(self):
        if self.c is not None:
            super().end()
            self.pages[-1]['joined'] = self.joined
            if getattr(self, 'report24', False):
                self.pages[-1]['heading_bottom'] = self.heading_bottom


def page_sections(entry):
    return [entry, *entry.get('joined', [])]


def expected_sections(data, has_chart):
    """The only page sequence for the investor composition, including its variable sections."""
    sections = [('cover', data['title'], None)]
    if has_project(data):
        sections.append(('project', 'Финансирование проекта', None))
    sections.extend(('collateral-'+item['id'], 'Предмет залога', item['name']) for item in data['properties'])
    if has_chart:
        sections.append(('coverage', 'Обеспечение займа', None))
    import investor_checks
    import investor_finance
    if data['persons']:
        sections.append(('parties', 'Участники сделки', None))
    if investor_finance.has_finance(data):
        sections.append(('financial', 'Финансовый отчёт', None))
    sections.extend(('checks-'+person['id'], 'Результаты проверки', person['name'])
                    for person in data['persons'] if investor_checks.has_checks(data, person))
    return sections


def verify_sequence(entries, sections):
    """Check physical section order, including all continuations and their specific subject."""
    keys = [key for key, _, _ in sections]
    entries = [part for entry in entries for part in page_sections(entry)]
    actual = [entry['key'] for entry in entries]
    if list(dict.fromkeys(actual)) != keys:
        raise ReportError('Нарушена последовательность разделов полного отчёта')
    expected = {key: (title, subject) for key, title, subject in sections}
    previous = None
    seen = set()
    native_financial = False
    bookmarks = []
    for entry in entries:
        key = entry['key']
        title, subject = expected[key]
        if key in seen and key != previous:
            raise ReportError('Продолжение раздела отделено от его страниц')
        if key == previous:
            if key == 'financial' and native_financial:
                raise ReportError('Готовый финансовый лист должен занимать одну страницу')
            if not title.endswith(CONTINUATION):
                title += CONTINUATION
        native = entry.get('native_ip')
        native_financial = native_financial or bool(native)
        if (native and (key != 'financial' or key in seen or entry['title'] not in NATIVE_FINANCIAL_TITLES)
                or not native and entry['title'] != title):
            raise ReportError('Нарушен заголовок раздела полного отчёта: '+key)
        seen.add(key)
        previous = key
        bookmarks.append(entry['title'] + (' · '+subject if subject else ''))
    return bookmarks


def check_rendered_pdf(content, data, entries, sections, bookmarks, links, destinations, *, targets=None, seven=None, page_targets=None, album_photos=None, external_links=None):
    """Validate text, navigation and numbering in the serialized PDF before publication."""
    from pypdf import PdfReader

    def compact(text):
        return ''.join(text.split())

    reader = PdfReader(io.BytesIO(content), strict=True)
    if len(reader.pages) != len(entries) or len(reader.outline) != len(bookmarks) or reader.attachments:
        raise ReportError('Проверка состава PDF: число страниц, закладки или вложения')
    subjects = {key: subject for key, _, subject in sections}
    expected_targets = cover_targets(data) if targets is None else targets
    target_map = {0: expected_targets} if page_targets is None else page_targets
    expected_origins = [(origin, key) for origin, pairs in target_map.items() for _, key in pairs]
    if [(origin, target) for origin, _, target in links] != expected_origins:
        raise ReportError('Проверка состава PDF: неверное размещение переходов')
    expected_links = [(origin, destinations[target]) for origin, _, target in links]
    actual_links = []
    actual_external = []
    object_pages = defaultdict(list)
    outline = iter(zip(reader.outline, bookmarks))
    for index, (page, entry) in enumerate(zip(reader.pages, entries)):
        for part in page_sections(entry):
            bookmark, title = next(outline)
            if bookmark.title != title or reader.get_destination_page_number(bookmark) != index:
                raise ReportError('Проверка состава PDF: неверная закладка страницы '+str(index+1))
        headers, numbers, marks = [], [], []
        native = entry.get('native_ip')

        def visit(text, cm, tm, _font, size):
            x = cm[4] + tm[4]*cm[0] + tm[5]*cm[2]
            y = cm[5] + tm[4]*cm[1] + tm[5]*cm[3]
            if targets is not None and text.strip():
                from reportlab.pdfbase.pdfmetrics import stringWidth
                face = 'BodyBold' if 'Bold' in str((_font or {}).get('/BaseFont')) else 'Body'
                width = max(stringWidth(line.rstrip(), face, size) for line in text.splitlines())
                if x < 0 or y < 0 or x+width > W+.1 or y+size > H+.1:
                    raise ReportError('Текст выходит за границы страницы '+str(index+1))
            if size >= 20 and x < R-170 and y > H-entry.get('heading_bottom', 310):
                headers.append(text)
            number_top = 47 if native else 817 if 'heading_bottom' in entry else 811
            if text.strip() and x > R-80 and abs(y-(H-number_top)) < 2:
                numbers.append(text.strip())
            if y > H-56 and 'РАБОЧАЯ РЕДАКЦИЯ' in text:
                marks.append(text)

        extracted = page.extract_text(visitor_text=visit) or ''
        actual_heading = compact(' '.join(headers))
        accepted = NATIVE_FINANCIAL_TITLES if native else (entry['title'],)
        if (not extracted.strip() or not any(compact(heading) == actual_heading for heading in accepted)
                or numbers != [f'стр. {index+1} / {len(entries)}']):
            raise ReportError('Проверка состава PDF: заголовок или номер страницы '+str(index+1))
        if seven is not None and marks:
            raise ReportError('Проверка состава PDF: лишняя отметка в колонтитуле формы 0.8')
        if seven is None and 'working_copy' in data and not marks:
            raise ReportError('Проверка состава PDF: отсутствует отметка рабочей редакции')
        text = compact(extracted)
        if targets is not None and index in target_map:
            for label, key in target_map[index]:
                if compact(label) not in text or compact(' · стр. '+str(destinations[key]+1)) not in text:
                    raise ReportError('Проверка состава PDF: неверная подпись перехода '+label)
        for part in page_sections(entry):
            subject = subjects[part['key']]
            if subject and compact(subject) not in text:
                raise ReportError('Проверка состава PDF: отсутствует лицо или объект на странице '+str(index+1))
            if part is not entry and compact(part['title']) not in text:
                raise ReportError('Проверка состава PDF: отсутствует заголовок раздела '+part['key'])
            if part['key'].startswith('collateral-') or part['key'] in ('cover', 'album'):
                object_pages[part['key']].append((text, page))
        for ref in page.get('/Annots', []):
            annotation = ref.get_object()
            if targets is not None:
                x0, y0, x1, y1 = annotation['/Rect']
                if not (0 <= x0 < x1 <= W and 0 <= y0 < y1 <= H):
                    raise ReportError('Ссылка выходит за границы страницы '+str(index+1))
            if '/Dest' in annotation:
                destination = reader.get_page_number(annotation['/Dest'][0].get_object())
                actual_links.append((index, destination))
            elif annotation.get('/Subtype') == '/Link':
                action = annotation.get('/A', {})
                if action.get('/S') != '/URI':
                    raise ReportError('Проверка состава PDF: непроверенный переход со страницы '+str(index+1))
                actual_external.append((index, str(action.get('/URI', ''))))
    if external_links is not None and sorted(actual_external) != sorted(external_links):
        raise ReportError('Проверка состава PDF: неверные внешние ссылки')
    if sorted(actual_links) != sorted(expected_links):
        raise ReportError('Проверка состава PDF: неверные переходы с обложки')
    def identities(page):
        # ReportLab embeds JPEG streams verbatim and lossless rasters as raw
        # pixels. Reading pypdf's image preview would recompress JPEGs.
        resources = page['/Resources'].get('/XObject')
        if not resources:
            return set()
        objects = resources.get_object()
        images = set()
        for operands, operator in page.get_contents().operations:
            if operator != b'Do':
                continue
            obj = objects[operands[0]]
            if obj.get('/Subtype') == '/Image':
                images.add(((obj['/Width'], obj['/Height']), sha256(obj.get_data()).digest()))
        return images

    cover_image = data['sections']['cover']['image']
    groups = [('cover', [cover_image] if cover_image else [])]
    if targets is not None:
        if album_photos is None:
            from investor_middle import selected_album_photos
            album_photos = selected_album_photos(data, seven or {})
        groups.append(('album', album_photos))
    else:
        groups.extend(('collateral-'+item['id'],item['photos']) for item in data['properties'])
    for key, photos in groups:
        if not photos:
            continue
        pages = [(text, identities(page))
                 for text, page in object_pages[key]]
        for photo in photos:
            dimensions = tuple(photo['pixel_size'])
            encoded = (dimensions, sha256(Path(photo['path']).read_bytes()).digest())
            matching = [images for text,images in pages if compact(photo['caption']) in text]
            if any(encoded in images for images in matching):
                continue
            reader, _ = content_image(photo['path'], None)
            pixels = (dimensions, sha256(reader.getRGBData()).digest())
            if not any(pixels in images for images in matching):
                raise ReportError('Проверка состава PDF: отсутствует фотография объекта или её подпись')


class ContentImage:
    """Let ReportLab name the XObject by the encoded image and crop, without its path."""

    def __init__(self, reader, signature):
        self.reader = reader
        self.signature = signature

    def __str__(self):
        return self.signature

    def __getattr__(self, key):
        return getattr(self.reader, key)


def content_image(path, bounds):
    from PIL import Image
    from reportlab.lib.utils import ImageReader

    content = Path(path).read_bytes()
    signature = sha256(content).hexdigest()
    if bounds:
        with Image.open(io.BytesIO(content)) as source:
            cropped = source.crop(bounds)
        reader = ImageReader(cropped)
        signature += ':' + repr(tuple(bounds))
    else:
        reader = ImageReader(io.BytesIO(content))
    # ReportLab's own ImageReader naming hashes flat pixels without dimensions.
    # This proxy supplies a content signature while retaining the image reader API.
    return ContentImage(reader, signature), reader.getSize()


def build(data, base_dir):
    """Compose the PDF from verified facts without editing the saved report."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link
    from pypdf.generic import ArrayObject, NumberObject

    data = deepcopy(data)
    validate_images(data, Path(base_dir))
    p = InvestorPages(data, load_assets(), image_reader=content_image)
    p.native_ip_pages = data.get('native_ip_pages')
    cover(p)
    if has_project(data):
        project(p)
    for item in data['properties']:
        if item['photos']:
            property_page(p, item)
        else:
            p.group(property_page, item)
    scenario, _ = coverage_inputs(data)
    if scenario is not None:
        p.new('coverage', 'Обеспечение займа')
        draw_coverage(p, scenario)
    if data['persons']:
        p.group(participant_table)
    financial_page(p, base_dir)
    check_pages(p)
    p.end()
    sections = expected_sections(data, scenario is not None)
    bookmarks = verify_sequence(p.pages, sections)

    writer = PdfWriter()
    destinations = {}
    outline = iter(bookmarks)
    for i, entry in enumerate(p.pages):
        page = PdfReader(io.BytesIO(entry['data'])).pages[0]
        writer.add_page(page)
        for part in page_sections(entry):
            destinations.setdefault(part['key'], i)
            if part['key'].startswith('checks-'):
                destinations.setdefault('checks', i)
            writer.add_outline_item(next(outline), i)
    for i, page in enumerate(writer.pages):
        buf = io.BytesIO()
        p.c = p.Canvas(buf, pagesize=(W,H), invariant=1)
        if p.pages[i].get('native_ip'):
            if 'working_copy' in data:
                mark = 'ОБРАЗЕЦ / РАБОЧАЯ РЕДАКЦИЯ' if data['demo'] else 'РАБОЧАЯ РЕДАКЦИЯ'
                p.lab(mark, R-70, 47, 7.5, True, BLUE, right=True)
            p.lab(f'стр. {i+1} / {len(p.pages)}', R, 47, 7.5, True, right=True)
        else:
            p.rule(L,797,R)
            p.lab(day(data['as_of']), L, 811, 8, color=GRAY)
            p.lab(f'стр. {i+1} / {len(p.pages)}', R, 811, 8, True, right=True)
        p.c.save()
        buf.seek(0)
        page.merge_page(PdfReader(buf).pages[0])
    for origin, rect, target in p.links:
        if target not in destinations:
            raise ReportError('Не найдена страница для ссылки: '+target)
        index = destinations[target]
        ann = writer.add_annotation(origin, Link(rect=rect, target_page_index=index,
                                    border=ArrayObject([NumberObject(0)]*3)))
        ann['/Dest'][0] = writer.pages[index].indirect_reference
    writer.add_metadata({'/Title': data['title'], '/Author': 'ВБетон'})
    out = io.BytesIO()
    writer.write(out)
    content = out.getvalue()
    check_rendered_pdf(content, data, p.pages, sections, bookmarks, p.links, destinations)
    return content
