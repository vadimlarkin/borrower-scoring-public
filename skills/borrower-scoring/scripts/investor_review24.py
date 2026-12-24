"""The versioned questionnaire for the current investor form."""
from hashlib import sha256

from render_report import ReportError, parse_json

VERSION = 'investor-0.8-seven-v2'
LAYOUT_VERSION = 'investor-0.8-v2'
SECTIONS = ('cover', 'project', 'exposure', 'gallery', 'parties', 'summary')


def current(review):
    return isinstance(review, dict) and review.get('_version') == VERSION


def empty():
    return {'_version': VERSION, '_sources': {key: [] for key in SECTIONS}}


def skeleton(raw):
    from investor_start24 import template as start
    from investor_exposure import template as exposure
    from investor_gallery import template as gallery
    from investor_summary import template as summary

    source = parse_json(raw)
    sections = {**start(), 'exposure': exposure(), **gallery(), 'summary': summary()}
    if tuple(sections) != SECTIONS:
        raise ReportError('Нарушена структура шаблона формы инвестора')
    return {'version': VERSION, 'report_id': source['report_id'],
            'input_sha256': sha256(raw).hexdigest(),
            'sources': {key: [] for key in SECTIONS}, 'sections': sections}


def read(raw, form):
    from investor_seven import check_values

    source = parse_json(raw)
    if (form['version'] != VERSION or form['report_id'] != source['report_id']
            or form['input_sha256'] != sha256(raw).hexdigest()):
        raise ReportError('Ответы относятся к другой сделке или редакции исходных данных')
    sections, links = form['sections'], form['sources']
    if any(not isinstance(obj, dict) or set(obj) != set(SECTIONS) for obj in (sections, links)):
        raise ReportError('Нужны шесть разделов семистраничной формы и их источники')
    known = {item['id'] for item in source['sources']}
    for key, fields in sections.items():
        ids = links[key]
        if (not isinstance(fields, dict) or not isinstance(ids, list)
                or any(not isinstance(i, str) or i not in known for i in ids)
                or len(ids) != len(set(ids)) or (fields and not ids)):
            raise ReportError('Проверьте ответы и источники раздела ' + key)
    check_values(sections)
    statements = sections['parties'].get('related_bfo', [])
    if not isinstance(statements, list) or any(
            not isinstance(row, dict) or row.get('source_id') not in links['parties'] for row in statements):
        raise ReportError('Укажите источник БФО в перечне источников раздела parties')
    return {'_version': VERSION, '_sources': links, **sections}
