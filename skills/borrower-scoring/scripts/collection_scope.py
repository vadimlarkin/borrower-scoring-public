"""Project saved participant search scopes onto the public check table."""
from datetime import date
import json
import re


IDENTIFIERS = {10: 'ИНН', 12: 'ИНН', 13: 'ОГРН', 15: 'ОГРНИП'}
CATEGORIES = {'civil': 'Гражданские дела', 'administrative': 'Административные дела',
              'bankruptcy': 'Дела о банкротстве', 'criminal': 'Уголовные дела'}
REGION_NAME = re.compile(r'(?:Москва|Санкт-Петербург|Севастополь|Республика [А-ЯЁа-яё -]+|'
                         r'[А-ЯЁа-яё -]+ (?:область|край|республика|автономный округ))', re.IGNORECASE)


def items(value):
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def subject_basis(query, person):
    for key, label, lengths in (('inn', 'ИНН', {10, 12}), ('ogrn', 'ОГРН', {13}), ('ogrnip', 'ОГРНИП', {15})):
        value = query.get(key)
        if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) in lengths:
            return 'По ' + label
    legal = person['kind'] == 'legal'
    label = 'По наименованию' if legal else 'По ФИО'
    previous = query.get('previous_name')
    if isinstance(previous, str) and previous.strip():
        return 'По прежнему наименованию' if legal else 'По прежнему ФИО'
    value = query.get('query')
    if isinstance(value, str):
        value = value.strip()
        if value.isascii() and value.isdigit() and len(value) in IDENTIFIERS:
            return 'По ' + IDENTIFIERS[len(value)]
        if value.casefold() == person['name'].casefold():
            return label
    if any(isinstance(query.get(key), str) and query[key].strip() for key in ('name', 'full_name')):
        return label
    return None


def day(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def period_text(parameters):
    period = parameters.get('period')
    if not isinstance(period, dict):
        period = parameters
    start = day(period.get('start') or period.get('from') or period.get('date_from'))
    end = day(period.get('end') or period.get('to') or period.get('date_to'))
    if start and end:
        return f'{start:%d.%m.%Y} — {end:%d.%m.%Y}' if start <= end else None
    if start:
        return f'С {start:%d.%m.%Y}'
    if end:
        return f'По {end:%d.%m.%Y}'
    return None


def display_scope(fact, person):
    """Display semantic scope fields without exposing transport or query payloads."""
    if fact['value'] is None:
        return '—'
    try:
        saved = json.loads(fact['value'])
    except (TypeError, ValueError):
        return '—'
    if not isinstance(saved, dict) or not saved:
        return '—'

    criteria = saved.get('query')
    query = criteria if isinstance(criteria, dict) else saved
    scope = saved.get('scope')
    scope = scope if isinstance(scope, dict) else {}
    subject = subject_basis(query, person)
    if not subject and items(query.get('urls') or scope.get('urls')):
        subject = 'По сохранённым адресам'
    if not subject and items(query.get('queries')):
        subject = 'По сохранённым поисковым запросам'
    category = query.get('case_type') or scope.get('case_type')
    category = CATEGORIES.get(category) if isinstance(category, str) else None
    regions = items(query.get('regions') or scope.get('regions'))
    places = []
    if regions:
        names = list(dict.fromkeys(region for region in regions
                                   if len(region) <= 50 and REGION_NAME.fullmatch(region)))
        if len(names) == len(set(regions)) and len(names) <= 3:
            places.extend(names)
        else:
            places.append('Указанные регионы')
    if items(query.get('courts') or scope.get('courts')):
        places.append('Указанные суды')
    detail = [subject, category, period_text(query) or period_text(scope), *places]
    if fact.get('reason', '').startswith('Охват только из плана'):
        detail.append('По плану проверки')
    elif saved.get('complete') is True:
        detail.append('Полный охват запроса' if fact['status'] == 'confirmed' else 'Охват требует подтверждения')
    elif saved.get('complete') is False:
        detail.append('Неполный охват запроса')
    return '\n'.join(filter(None, detail)) or 'Сохранённый запрос'
