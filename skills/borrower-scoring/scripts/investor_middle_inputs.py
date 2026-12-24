"""Input validation and normalized values for the three middle investor pages."""
from datetime import date
from decimal import Decimal
from math import isfinite

from investor_pdf import known, show
from render_report import number, ReportError

RIGHTS = {'subject': 'Предмет ипотеки', 'owner': 'Собственник',
          'encumbrances': 'Права и обременения', 'registration': 'Регистрация ипотеки',
          'guarantor': 'Поручитель'}
CHECKS = {'registration': 'Регистрация и налоги', 'bankruptcy': 'Банкротство',
          'enforcement': 'Исполнительные производства', 'arbitration': 'Арбитражные дела',
          'civil': 'Суды общей юрисдикции', 'registries': 'Реестры и справки',
          'credit': 'Кредитная история'}
PRICE_TYPES = {'market', 'target', 'borrower'}
BFO_METRICS = {'revenue': 'Выручка', 'net_profit': 'Чистая прибыль',
               'assets': 'Активы', 'equity': 'Капитал'}


def mapping(data, allowed, path):
    if not isinstance(data, dict):
        raise ReportError(f'{path}: нужен объект')
    extra = set(data) - set(allowed)
    if extra:
        raise ReportError(f'{path}: неизвестные поля {", ".join(sorted(extra))}')
    return data


def string(value, path):
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ReportError(f'{path}: нужен непустой текст или null')
    return value


def amount(value, path, *, signed=False):
    if value is not None and (type(value) not in (int, float) or not isfinite(value) or (value < 0 and not signed)
                              or Decimal(str(value)).as_tuple().exponent < -2):
        description = 'сумма' if signed else 'неотрицательная сумма'
        raise ReportError(f'{path}: нужна {description} в рублях с точностью до копеек')
    return value


def iso(value, path):
    if value is None:
        return None
    try:
        result = date.fromisoformat(value)
        if result.isoformat() != value:
            raise ValueError()
    except (ValueError, TypeError) as exc:
        raise ReportError(f'{path}: дата в формате ГГГГ-ММ-ДД') from exc
    return result


def related_bfo(parties, data=None):
    """Validate annual statement rows and return only rows with available figures."""
    records = parties.get('related_bfo', [])
    if not isinstance(records, list):
        raise ReportError('parties.related_bfo: нужен список')
    source_ids = {source['id'] for source in data['sources']} if data is not None else set()
    year = iso(data['as_of'], 'as_of').year - 1 if data is not None else None
    seen = set()
    rows = []
    for index, record in enumerate(records):
        path = f'parties.related_bfo[{index}]'
        mapping(record, ('name', 'inn', 'relation', 'year', 'source_id', *BFO_METRICS), path)
        for field in ('name', 'inn', 'relation', 'source_id'):
            if string(record.get(field), path+'.'+field) is None:
                raise ReportError(path+'.'+field+': нужен непустой текст')
        identifier = record['inn']
        if len(identifier) != 10 or not identifier.isascii() or not identifier.isdigit():
            raise ReportError(path+'.inn: нужен ИНН юридического лица из 10 цифр')
        if identifier in seen:
            raise ReportError(path+'.inn: общество указано повторно')
        seen.add(identifier)
        statement_year = record.get('year')
        if type(statement_year) is not int or not 1 <= statement_year <= 9999 or (
                year is not None and statement_year != year):
            raise ReportError(path+'.year: нужен последний завершённый год на дату отчёта')
        if data is not None and record['source_id'] not in source_ids:
            raise ReportError(path+'.source_id: источник не найден в отчёте')
        for metric in BFO_METRICS:
            amount(record.get(metric), path+'.'+metric, signed=metric in ('net_profit', 'equity'))
        if any(record.get(metric) is not None for metric in BFO_METRICS):
            rows.append(record)
    return rows


def validate_middle(seven):
    """Reject malformed fields, return incomplete sections as human-readable gaps."""
    if not isinstance(seven, dict):
        raise ReportError('Разделы формы: нужен объект')
    gaps = []

    def gap(path):
        gaps.append('Нет сведений: '+path)

    def required(obj, fields, path):
        for field in fields:
            if obj.get(field) is None:
                gap(path+'.'+field)

    collateral = mapping(seven.get('collateral', {}), ('address','price','pledge','debt','rights','comment'), 'collateral')
    required(collateral, ('address','price','pledge','debt','rights','comment'), 'collateral')
    for key in ('address','comment'):
        string(collateral.get(key), 'collateral.'+key)
    price = mapping(collateral.get('price', {}), ('kind','label','value','note','chart_label'), 'collateral.price')
    required(price, ('kind','label','value','note','chart_label'), 'collateral.price')
    if price.get('kind') is not None and price['kind'] not in PRICE_TYPES:
        raise ReportError('collateral.price.kind: market, target или borrower')
    for key in ('label','note','chart_label'):
        string(price.get(key), 'collateral.price.'+key)
    if amount(price.get('value'), 'collateral.price.value') == 0:
        raise ReportError('collateral.price.value: оценка должна быть положительной')
    pledge = mapping(collateral.get('pledge', {}), ('value','note'), 'collateral.pledge')
    required(pledge, ('value','note'), 'collateral.pledge')
    if amount(pledge.get('value'), 'collateral.pledge.value') == 0:
        raise ReportError('collateral.pledge.value: оценка должна быть положительной')
    string(pledge.get('note'), 'collateral.pledge.note')
    rights = mapping(collateral.get('rights', {}), RIGHTS, 'collateral.rights')
    required(rights, RIGHTS, 'collateral.rights')
    for key, value in rights.items():
        string(value, 'collateral.rights.'+key)
    debt = mapping(collateral.get('debt', {}), ('kind','scope','points','due_amount','late'), 'collateral.debt')
    required(debt, ('kind','scope','points'), 'collateral.debt')
    if debt.get('kind') is not None and debt['kind'] not in ('principal','interest'):
        raise ReportError('collateral.debt.kind: principal или interest')
    if debt.get('scope') is not None and debt['scope'] not in ('loan','package'):
        raise ReportError('collateral.debt.scope: loan или package')
    points = debt.get('points', [])
    if not isinstance(points, list):
        raise ReportError('collateral.debt.points: нужен список')
    if not points:
        gap('collateral.debt.points')
    due_amount = amount(debt.get('due_amount'), 'collateral.debt.due_amount')
    late = mapping(debt.get('late', {}), ('date','amount'), 'collateral.debt.late')
    late_date = iso(late.get('date'), 'collateral.debt.late.date')
    late_amount = amount(late.get('amount'), 'collateral.debt.late.amount')
    if debt.get('kind') == 'interest':
        required(debt, ('due_amount','late'), 'collateral.debt')
        required(late, ('date','amount'), 'collateral.debt.late')
    elif due_amount is not None or late_date is not None or late_amount is not None:
        raise ReportError('Сценарий просрочки требует collateral.debt.kind=interest')
    dates, balances = [], []
    for index, point in enumerate(points):
        path = f'collateral.debt.points[{index}]'
        mapping(point, ('date','principal'), path)
        required(point, ('date','principal'), path)
        dates.append(iso(point.get('date'), path+'.date'))
        balances.append(amount(point.get('principal'), path+'.principal'))
    if points and None not in dates+balances:
        if len(points)<2 or balances[0]<=0 or balances[-1]!=0 or any(v<=0 for v in balances[:-1]):
            raise ReportError('График долга: нужна выдача, положительные остатки и ноль в срок погашения')
        if any(a>=b for a,b in zip(dates, dates[1:])):
            raise ReportError('График долга: даты должны строго возрастать')
        if due_amount is not None and due_amount < balances[-2]:
            raise ReportError('Долг с процентами к погашению меньше последнего остатка')
        if late_date is not None and late_date <= dates[-1]:
            raise ReportError('Дата просрочки должна быть позже срока погашения')
    if due_amount is not None and late_amount is not None and late_amount < due_amount:
        raise ReportError('Долг при просрочке меньше суммы к погашению')

    album = mapping(seven.get('album', {}), ('address','details','groups','note_title','note'), 'album')
    required(album, ('address','details','groups','note_title','note'), 'album')
    for key in ('address','details','note_title','note'):
        string(album.get(key), 'album.'+key)
    groups = album.get('groups', [])
    if not isinstance(groups, list) or len(groups)>2:
        raise ReportError('album.groups: не более двух групп по три фотографии')
    if len(groups)<2:
        gap('album.groups')
    used = set()
    for i, group in enumerate(groups):
        path = f'album.groups[{i}]'
        mapping(group, ('title','photos'), path)
        required(group, ('title','photos'), path)
        string(group.get('title'), path+'.title')
        photos = group.get('photos', [])
        if not isinstance(photos, list) or len(photos)>3:
            raise ReportError(path+'.photos: не более трёх фотографий')
        if len(photos)<3 or None in photos:
            gap(path+'.photos')
        for j, photo in enumerate(photos):
            if photo is None:
                continue
            photo_path = f'{path}.photos[{j}]'
            mapping(photo, ('property_id','photo_index','caption'), photo_path)
            required(photo, ('property_id','photo_index','caption'), photo_path)
            string(photo.get('property_id'), photo_path+'.property_id')
            string(photo.get('caption'), photo_path+'.caption')
            index = photo.get('photo_index')
            if index is not None and (type(index) is not int or index<0):
                raise ReportError(photo_path+'.photo_index: нужен неотрицательный целый индекс')
            ref = photo.get('property_id'), index
            if None not in ref:
                if ref in used:
                    raise ReportError('album.groups: одна фотография указана повторно')
                used.add(ref)

    parties = mapping(seven.get('parties', {}), ('check_period','score_date','roles','activity','checks','related_bfo'), 'parties')
    required(parties, ('check_period','score_date','roles','activity','checks'), 'parties')
    for key in ('check_period','score_date','activity'):
        string(parties.get(key), 'parties.'+key)
    iso(parties.get('score_date'), 'parties.score_date')
    related_bfo(parties)
    roles = parties.get('roles', {})
    if not isinstance(roles, dict):
        raise ReportError('parties.roles: нужен объект с идентификаторами участников')
    if not roles:
        gap('parties.roles')
    for key, role in roles.items():
        string(key, 'parties.roles.id')
        string(role, 'parties.roles.'+key)
        if role is None:
            gap('parties.roles.'+key)
    checks = mapping(parties.get('checks', {}), CHECKS, 'parties.checks')
    required(checks, CHECKS, 'parties.checks')
    for key, item in checks.items():
        path = 'parties.checks.'+key
        mapping(item, ('result','source'), path)
        required(item, ('result','source'), path)
        for field in ('result','source'):
            string(item.get(field), path+'.'+field)
    return gaps


def fact_amount(fact):
    if known(fact) and fact.get('unit') == '₽' and type(fact['value']) in (int,float):
        return fact['value']
    return None


def value_for(data, kind):
    items = data['properties']
    package = fact_amount(data.get('project_return', {}).get('valuations', {}).get(kind, {}))
    values = [fact_amount(item['fields'].get(kind+'_value', {})) for item in items]
    if package is not None:
        return package
    if values and all(value is not None for value in values):
        # Property market estimates are not necessarily comparable in a package.
        if len(items)==1 or kind=='pledge':
            return float(sum(Decimal(str(value)) for value in values))
    return None


def same_amount(actual, expected, label):
    if actual is not None and expected is not None and Decimal(str(actual)) != Decimal(str(expected)):
        raise ReportError(f'{label}: сумма расходится с подтверждёнными сведениями отчёта')


def money(value):
    decimal = Decimal(str(value))
    if 0 < decimal < 10000:
        return number(decimal, 0 if decimal == decimal.to_integral_value() else 2)+' ₽'
    return number(decimal/Decimal('1000000'), 2)+' млн ₽'


def field_values(items, key):
    return '\n'.join(dict.fromkeys(show(item['fields'].get(key, {})) for item in items
                                    if show(item['fields'].get(key, {}))))
