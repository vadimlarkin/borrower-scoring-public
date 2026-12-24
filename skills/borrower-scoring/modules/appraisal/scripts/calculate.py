#!/usr/bin/env python3
"""Calculate comparable-based prices. Methodology and source review stay with the agent."""
import argparse
import hashlib
import json
import re
import tempfile
from datetime import date
from decimal import Decimal, InvalidOperation, getcontext
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

getcontext().prec = 40
HUNDRED = Decimal(100)
METHOD_SOURCE = 'factors-original.txt'
ASSESSED_FACTORS = {
    'house_area', 'площадь дома', 'water_sewage', 'вода и канализация', 'вода + канализация',
}


def number(value, field, positive=False):
    if isinstance(value, bool) or value is None:
        raise ValueError(f'{field}: требуется число')
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f'{field}: неверное число') from None
    if not result.is_finite() or (positive and result <= 0):
        raise ValueError(f'{field}: недопустимое значение')
    return result


def required_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{field}: требуется непустая строка')
    return value


def iso_date(value, field):
    try:
        return date.fromisoformat(required_text(value, field))
    except (ValueError, TypeError):
        raise ValueError(f'{field}: требуется дата YYYY-MM-DD') from None


def local_record_key(record):
    if not isinstance(record, dict) or set(record) - {'sha256', 'row', 'page', 'path'}:
        raise ValueError('local_record: ожидается SHA-256 и номер строки или страницы')
    digest = record.get('sha256')
    if not isinstance(digest, str) or re.fullmatch(r'[0-9a-fA-F]{64}', digest) is None:
        raise ValueError('local_record.sha256: требуется хеш из 64 шестнадцатеричных знаков')
    locators = record.keys() & {'row', 'page'}
    if len(locators) != 1:
        raise ValueError('local_record: укажите ровно один локатор row или page')
    locator, = locators
    position = record[locator]
    if type(position) is not int or position < 1:
        raise ValueError(f'local_record.{locator}: требуется положительное целое число')
    if 'path' in record:
        required_text(record['path'], 'local_record.path')
    return digest.lower(), locator, position


def verify_local_files(comparables, base_dir, output):
    digests = {}
    for row in comparables:
        record = row.get('local_record')
        if record is None or 'path' not in record:
            continue
        path = (base_dir / record['path']).resolve()
        if not path.is_file():
            raise ValueError(f"{row['id']}: не найден локальный файл аналога")
        if path == output or output.is_file() and path.samefile(output):
            raise ValueError('Исходный файл аналога и результат должны различаться')
        if path not in digests:
            with path.open('rb') as source:
                digests[path] = hashlib.file_digest(source, 'sha256').hexdigest()
        if digests[path] != record['sha256'].lower():
            raise ValueError(f"{row['id']}: контрольная сумма локального файла не совпадает")


def adjustment_sums(adjustments):
    pct, rub = Decimal(0), Decimal(0)
    for item in adjustments:
        value = number(item.get('value'), 'adjustment.value')
        if item.get('unit') == 'percent':
            pct += value
        elif item.get('unit') == 'rub':
            rub += value
        else:
            raise ValueError('adjustment.unit: допустимы percent и rub')
    return pct, rub


def adjusted_price(price, area, adjustments):
    """Pure arithmetic, also used to reproduce historical examples."""
    price = number(price, 'price', positive=True)
    area = number(area, 'area', positive=True)
    pct, rub = adjustment_sums(adjustments)
    total = price * (1 + pct / HUNDRED) + rub
    if total <= 0:
        raise ValueError('Скорректированная цена должна быть положительной')
    return {
        'price': price, 'area': area, 'unit_price': price / area,
        'percent_total': pct, 'rub_total': rub, 'adjusted_price': total,
        'effective_percent': (total / price - 1) * HUNDRED,
        'adjusted_unit_price': total / area,
    }


def assessment(factor, subject, comparable, sheet, cells, rule, status, reason, value=None):
    return {
        'factor': factor, 'subject': subject, 'comparable': comparable,
        'rule': {'source': METHOD_SOURCE, 'sheet': sheet, 'cells': cells, 'text': rule},
        'status': status, 'unit': 'percent', 'value': value, 'reason': reason,
    }


def assess_house_area(subject, item, size, area):
    measured_subject = {'area_m2': size, 'source': subject['source']}
    measured_comparable = {'area_m2': area, 'source': item['source']}
    rule = ('Аналог меньше объекта: поправка отрицательная. Аналог больше: положительная. '
            'Диапазон от −10% до +10%, формулы выбора ставки нет.')
    values = ('house_area', measured_subject, measured_comparable, 'Дом', 'A3:D3', rule)
    if size is None or area is None:
        return assessment(*values, 'missing', 'Не подтверждена площадь объекта или аналога.')
    decisions = item.get('factor_decisions', {})
    if not isinstance(decisions, dict):
        raise ValueError('factor_decisions: требуется объект')
    decision = decisions.get('house_area')
    if decision is None:
        if area == size:
            return assessment(*values, 'equal', 'Площади дома и аналога совпадают.')
        return assessment(*values, 'missing', 'Для различающихся площадей нужна обоснованная ставка или основание её неприменения.')
    if not isinstance(decision, dict):
        raise ValueError('factor_decisions.house_area: требуется объект')
    rate = number(decision.get('percent'), 'factor_decisions.house_area.percent')
    source = required_text(decision.get('source'), 'factor_decisions.house_area.source')
    reason = required_text(decision.get('reason'), 'factor_decisions.house_area.reason')
    if abs(rate) > 10 or rate and rate * (area - size) <= 0:
        raise ValueError(f"{item['id']}: поправка на площадь дома вне диапазона или с неверным знаком")
    result = assessment(*values, 'adjusted' if rate else 'not_applied', reason, rate if rate else None)
    result['decision_source'] = source
    return result


def utility_evidence(entity, name, *, bind_sources=False):
    utilities = entity.get('utilities', {})
    if not isinstance(utilities, dict) or not isinstance(utilities.get(name, {}), dict):
        raise ValueError(f'utilities.{name}: требуется объект с характеристикой и источником')
    record = utilities.get(name, {})
    present = record.get('present')
    if present is not None and type(present) is not bool:
        raise ValueError(f'utilities.{name}.present: требуется true, false или null')
    if present is not None:
        source = required_text(record.get('source'), f'utilities.{name}.source')
    else:
        source = required_text(record.get('source', entity['source']), f'utilities.{name}.source')
    result = {'present': present, 'source': source}
    if bind_sources:
        from appraisal_rules import bound_source

        ref = bound_source(entity, record, name, present)
        if ref is not None:
            result['source_id'] = ref
    if 'description' in record:
        result['description'] = required_text(record['description'], f'utilities.{name}.description')
    return result


def assess_water_sewage(kind, subject, item, *, bind_sources=False):
    names = ('water', 'sewage')
    wanted = {key: utility_evidence(subject, key, bind_sources=bind_sources) for key in names}
    found = {key: utility_evidence(item, key, bind_sources=bind_sources) for key in names}
    subject_pair = tuple(entry['present'] for entry in wanted.values())
    comparable_pair = tuple(entry['present'] for entry in found.values())
    sheet, cells = ('Дом', 'A5:D5') if kind == 'house' else ('ЗУ', 'A3:D3')
    rule = 'Одна совместная поправка 7% за разницу в наличии воды и канализации.'
    values = ('water_sewage', wanted, found, sheet, cells, rule)
    if None in subject_pair or None in comparable_pair:
        return assessment(*values, 'missing', 'Источники не подтверждают наличие или отсутствие обеих коммуникаций.')
    if subject_pair == comparable_pair:
        return assessment(*values, 'equal', 'Наличие и отсутствие воды и канализации совпадает по обоим источникам.')
    if subject_pair[0] != subject_pair[1] or comparable_pair[0] != comparable_pair[1]:
        return assessment(*values, 'missing', 'Справочник не задаёт ставку для различия при частичном наличии коммуникаций.')
    difference = Decimal(7 if subject_pair[0] else -7)
    return assessment(*values, 'adjusted', 'Вода и канализация подтверждены только у одной стороны сравнения.', difference)


def assess_comparable_factors(kind, subject, item, size):
    area = number(item['area'], 'area', positive=True) if item.get('area') is not None else None
    factors = [assess_water_sewage(kind, subject, item)]
    if kind == 'house':
        factors.insert(0, assess_house_area(subject, item, size, area))
    return factors


def appraisal_median(rows, key):
    values = [row[key] for row in rows]
    return median(values) if all(value is not None for value in values) else None


def calculate(data, *, approvals=None):
    units = {'land': 'сотка', 'house': 'м²', 'apartment': 'м²',
             'apartments': 'м²', 'commercial': 'м²'}
    kind = data.get('kind')
    if kind not in units or data.get('unit') != units[kind]:
        raise ValueError('Несогласованные kind и unit')
    as_of = iso_date(data.get('as_of'), 'as_of')
    required_text(data.get('task'), 'task')
    subject = data['subject']
    assessed = 'factor_assessment_version' in data
    method = data.get('factor_assessment_version')
    if assessed and (type(method) is not int or method not in {1, 2} or method == 1 and kind not in {'house', 'land'}):
        raise ValueError('factor_assessment_version: неподдерживаемая версия или вид объекта')
    deterministic = method == 2
    if deterministic:
        from appraisal_rules import Comparison, require_accepted

        if as_of.isoformat() != data['as_of']:
            raise ValueError('as_of: методика 2 требует дату YYYY-MM-DD')

        approvals = approvals or {}
    size = (None if assessed and subject.get('area') is None else
            number(subject.get('area'), 'subject.area', positive=True))
    required_text(subject.get('source'), 'subject.source')
    comp = data['comparables']
    if not isinstance(comp, list) or len(comp) < 2:
        raise ValueError('Нужно не менее двух сопоставимых аналогов')
    rows, ids, urls, local_records = [], set(), set(), set()
    for index, item in enumerate(comp):
        ident = required_text(item.get('id'), 'id')
        if ident in ids:
            raise ValueError(f'{ident}: повторный ID аналога')
        ids.add(ident)
        if 'local_record' in item:
            if item.get('url') is not None:
                raise ValueError(f'{ident}: укажите url или local_record')
            record_key = local_record_key(item['local_record'])
            if record_key in local_records:
                raise ValueError(f'{ident}: повторная строка или страница локального источника')
            local_records.add(record_key)
        else:
            url = required_text(item.get('url'), 'url')
            parsed = urlsplit(url)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                raise ValueError(f'{ident}: неверный URL')
            canonical = parsed._replace(fragment='').geturl().rstrip('/')
            if canonical in urls:
                raise ValueError(f'{ident}: повторный URL аналога')
            urls.add(canonical)
        observed = iso_date(item.get('observed_on'), 'observed_on')
        if 'local_record' in item and observed.isoformat() != item['observed_on']:
            raise ValueError(f'{ident}: observed_on в локальной записи требует YYYY-MM-DD')
        if observed > as_of:
            raise ValueError(f'{ident}: просмотр позже даты оценки')
        required_text(item.get('source'), 'source')
        adjustments = item.get('adjustments', [] if deterministic else None)
        if deterministic:
            if adjustments != [] or 'bargaining_override_reason' in item or 'family_mortgage' in item:
                raise ValueError(f'{ident}: методика 2 рассчитывает поправки из характеристик')
        else:
            if not isinstance(adjustments, list):
                raise ValueError(f'{ident}: требуется список adjustments')
            factors, bargain = set(), None
            for adjustment in adjustments:
                factor = required_text(adjustment.get('factor'), 'factor')
                required_text(adjustment.get('reason'), 'reason')
                if factor in factors:
                    raise ValueError(f'{ident}: повторный фактор {factor}')
                factors.add(factor)
                if assessed and factor.strip().casefold() in ASSESSED_FACTORS:
                    raise ValueError(f'{ident}: фактор {factor} рассчитывается по характеристикам и основаниям')
                if factor == 'bargaining':
                    if adjustment.get('unit') != 'percent':
                        raise ValueError('Торг должен быть в процентах')
                    bargain = number(adjustment.get('value'), 'bargaining')
            if bargain is None or not -100 < bargain <= 0:
                raise ValueError(f'{ident}: требуется неположительная ставка торга больше -100%')
            mortgage = item.get('family_mortgage')
            if mortgage is not None and type(mortgage) is not bool:
                raise ValueError('family_mortgage: true, false или null')
            expected = {'land': Decimal('-10'), 'apartment': Decimal('-7.5'),
                        'house': Decimal('-10') if mortgage is None else Decimal('-5' if mortgage else '-15')}.get(kind)
            if expected is None or bargain != expected:
                required_text(item.get('bargaining_override_reason'), 'bargaining_override_reason')
        row = dict(item)
        if assessed:
            if deterministic:
                water = assess_water_sewage(kind, subject, item, bind_sources=True) if kind in {'land', 'house'} else None
                assessments = Comparison(subject, item, index, approvals).assess(kind, water)
            else:
                assessments = assess_comparable_factors(kind, subject, item, size)
            supplied = [dict(entry) for entry in adjustments]
            for factor in assessments:
                if factor['status'] == 'adjusted':
                    supplied.append({key: factor[key] for key in ('factor', 'value', 'unit', 'reason')})
            row.update(factor_assessments=assessments, adjustments=supplied)
            adjustments = supplied
        if assessed and (any(factor['status'] == 'missing' for factor in assessments) or item.get('area') is None):
            # Validate other supplied adjustments even when a needed factor is unresolved.
            adjustment_sums(adjustments)
            price = number(item['price'], 'price', positive=True)
            area = number(item['area'], 'area', positive=True) if item.get('area') is not None else None
            row.update(price=price, area=area, unit_price=price / area if area else None,
                       percent_total=None, rub_total=None, effective_percent=None,
                       adjusted_price=None, adjusted_unit_price=None)
        else:
            row.update(adjusted_price(item['price'], item['area'], adjustments))
        rows.append(row)
    flags = {}
    for name in ('include_scenarios', 'include_liquidation'):
        flags[name] = data.get(name, True)
        if type(flags[name]) is not bool:
            raise ValueError(f'{name}: требуется true или false')
    rates = {}
    for name, default in [('downside_pct', '5'), ('upside_pct', '5'), ('liquidation_discount_pct', '20')]:
        value = number(data.get(name, default), name)
        if value < 0 or (name != 'upside_pct' and value >= 100):
            raise ValueError(f'{name}: недопустимая ставка')
        if value != Decimal(default):
            required_text(data.get('scenario_basis'), 'scenario_basis')
            if deterministic:
                require_accepted(approvals, ('/' + name, '/scenario_basis'), name)
        rates[name] = value
    medians = {key: appraisal_median(rows, key)
               for key in ('area', 'price', 'unit_price', 'adjusted_unit_price')}

    def subject_price(median_price):
        return median_price * size if median_price is not None and size is not None else None

    realistic = subject_price(medians['adjusted_unit_price'])
    totals = {'unadjusted_subject_price': subject_price(medians['unit_price']),
              'realistic_price': realistic}
    if flags['include_scenarios']:
        totals['pessimistic_price'] = None if realistic is None else realistic * (1 - rates['downside_pct'] / HUNDRED)
        totals['optimistic_price'] = None if realistic is None else realistic * (1 + rates['upside_pct'] / HUNDRED)
    if flags['include_liquidation']:
        totals['liquidation_price'] = None if realistic is None else realistic * (1 - rates['liquidation_discount_pct'] / HUNDRED)
    return {'input': data, 'convention': 'additive_on_original_total_price',
            'comparables': rows, 'medians': medians, 'rates': rates, 'totals': totals}


def decode(content):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Повтор ключа: {key}')
            result[key] = value
        return result

    return json.loads(content, parse_float=Decimal, object_pairs_hook=unique)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    input_path = args.input.resolve()
    output_path = args.output.resolve()
    if input_path == output_path:
        parser.error('Входной файл и результат должны различаться')
    try:
        original = input_path.read_bytes()
        data = decode(original)
        if data.get('factor_assessment_version') == 2:
            from appraisal_rules import capture_context, versions

            approvals = capture_context(data, input_path.parent, output_path)
            result = calculate(data, approvals=approvals)
            result.update(input_sha256=hashlib.sha256(original).hexdigest(), versions=versions())
        else:
            result = calculate(data)
        verify_local_files(result['comparables'], input_path.parent, output_path)
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        parser.error(str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(result, ensure_ascii=False, indent=2, default=str) + '\n'
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False, mode='w', encoding='utf-8') as stream:
            temporary = Path(stream.name)
            stream.write(content)
        temporary.replace(args.output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(f'Расчёт сохранён: {args.output}')


if __name__ == '__main__':
    main()
