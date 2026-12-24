"""Bind the seven typed page sections to one verified detailed input."""
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import math
import re

from render_report import ReportError, parse_json
from report_schema import PROHIBITED

VERSION = 'investor-0.8-seven-v1'
SECTIONS = ('cover', 'project', 'collateral', 'album', 'parties', 'finance', 'conclusion')


def skeleton(raw):
    from investor_review24 import skeleton as current_skeleton
    return current_skeleton(raw)


def legacy_skeleton(raw):
    source = parse_json(raw)
    template = Path(__file__).with_name('investor-seven.template.json')
    sections = parse_json(template.read_bytes())
    sections['project'].update(title=source.get('title'), borrower=source.get('subject'))
    sections['parties']['roles'] = {item['id']: None for item in source.get('persons', [])}
    return {'version': VERSION, 'report_id': source['report_id'],
            'input_sha256': sha256(raw).hexdigest(),
            'sources': {key: [] for key in SECTIONS},
            'sections': sections}


def check_values(value):
    if isinstance(value, dict):
        for key, child in value.items():
            check_values(key)
            check_values(child)
    elif isinstance(value, list):
        for child in value:
            check_values(child)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ReportError('В форме есть нечисловое значение')
    elif isinstance(value, str) and (PROHIBITED.search(value) or re.search(
            r'[\x00-\x08\x0b-\x1f]|(?:file|https?)://|/Users/|стр\.\s*8\b|\bextra_report\b', value, re.I)):
        raise ReportError('В форме есть служебная ссылка, идентификатор или недопустимый символ')


def read_form(raw, payload):
    form = parse_json(payload)
    if not isinstance(form, dict) or set(form) != {'version', 'report_id', 'input_sha256', 'sources', 'sections'}:
        raise ReportError('Проверьте структуру investor-fields.json')
    from investor_review24 import VERSION as CURRENT_VERSION, read
    if form['version'] == CURRENT_VERSION:
        return read(raw, form)
    source = parse_json(raw)
    if (form['version'] != VERSION or form['report_id'] != source['report_id']
            or form['input_sha256'] != sha256(raw).hexdigest()):
        raise ReportError('Ответы относятся к другой сделке или редакции исходных данных')
    sections, links = form['sections'], form['sources']
    if any(not isinstance(obj, dict) or set(obj) != set(SECTIONS) for obj in (sections, links)):
        raise ReportError('Нужны семь разделов и их источники в investor-fields.json')
    known = {item['id'] for item in source['sources']}
    for key, fields in sections.items():
        ids = links[key]
        if (not isinstance(fields, dict) or not isinstance(ids, list)
                or any(not isinstance(i, str) or i not in known for i in ids)
                or len(ids) != len(set(ids)) or (fields and not ids)):
            raise ReportError('Проверьте ответы и источники раздела '+key)
    statements = sections['parties'].get('related_bfo', [])
    if not isinstance(statements, list) or any(
            not isinstance(row, dict) or row.get('source_id') not in links['parties']
            for row in statements):
        raise ReportError('Укажите источник БФО в перечне источников раздела parties')
    check_values(sections)
    from investor_end_data import estimates
    estimates(sections['finance'], sections['conclusion'], links, source.get('as_of'))
    return {key: obj for key, obj in sections.items() if obj}


def reconcile(data, seven):
    """Compare repeated monetary values even when each section balances separately."""
    from investor_end_data import amount
    project = seven.get('project', {}).get('payments', {})
    finance = seven.get('finance', {}).get('new_loan', {})
    conclusion = seven.get('conclusion', {})
    cover = data.get('sections', {}).get('cover', {}).get('fields', {})
    rate_values = [seven.get('project', {}).get('terms', {}).get('rate'),
                   seven.get('finance', {}).get('rate')]
    rates = {Decimal(match.group(1).replace(',', '.'))
             for term in rate_values if isinstance(term, str)
             for match in [re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*%\s*(?:годовых)?\s*', term)] if match}
    if len(rates) > 1:
        raise ReportError('Ставки на страницах 2 и 6 расходятся')
    for key in ('principal', 'interest', 'total'):
        values = [project.get(key), finance.get(key)]
        if key == 'principal':
            value = cover.get('amount', {}).get('value')
            if type(value) in (float, int):
                values.append(value)
        if key == 'total':
            values.append(conclusion.get('scheduled_payments'))
        if len({amount(v, key) for v in values if v is not None}) > 1:
            raise ReportError('Суммы на страницах отчёта расходятся: '+key)
