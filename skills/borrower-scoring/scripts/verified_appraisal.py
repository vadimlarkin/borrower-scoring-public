"""Verify a saved appraisal before filling the report's valuation fields."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from verified_calculation import canonical


CALCULATOR = Path(__file__).resolve().parents[1] / 'modules/appraisal/scripts/calculate.py'
VALUES = {
    'realistic': 'realistic_price', 'pessimistic': 'pessimistic_price',
    'optimistic': 'optimistic_price', 'liquidation': 'liquidation_price',
}
TABLES = ('analogs', 'adjustments', 'calculations')
DERIVED_FIELDS = ('original_median', 'adjusted_median', *VALUES)
FORMULA = 'Расчёт сравнительным методом по сохранённым аналогам'


def checked_file(base, reference):
    if not isinstance(reference, dict) or set(reference) != {'path', 'sha256'}:
        raise ValueError('Файл расчёта оценки требует путь и SHA-256')
    name = reference['path']
    if not isinstance(name, str) or not name.strip() or Path(name).is_absolute():
        raise ValueError('Файл расчёта оценки должен находиться в комплекте отчёта')
    path = (base / name).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise ValueError('Файл расчёта оценки не найден в комплекте отчёта')
    content = path.read_bytes()
    if sha256(content).hexdigest() != reference['sha256']:
        raise ValueError(f'Изменилась контрольная сумма расчёта оценки: {path.name}')
    return path, content


def verify_receipt(reference, base, decode):
    if not isinstance(reference, dict) or set(reference) != {'input', 'result'}:
        raise ValueError('Для оценки нужны сохранённые вход и результат')
    input_path, _ = checked_file(base, reference['input'])
    result_path, content = checked_file(base, reference['result'])
    if input_path == result_path:
        raise ValueError('Вход и результат оценки должны различаться')
    saved = decode(content.decode('utf-8'))
    if not isinstance(saved, dict) or not isinstance(saved.get('input'), dict):
        raise ValueError('Неверный формат результата оценки')
    if saved['input'].get('factor_assessment_version') != 2:
        raise ValueError('Для проверяемой оценки требуется методика 2')
    with tempfile.TemporaryDirectory(prefix='borrower-appraisal-') as folder:
        replay = Path(folder) / 'calculation.json'
        execution = subprocess.run(
            [sys.executable, str(CALCULATOR), str(input_path), '--output', str(replay)],
            env={**os.environ, 'PYTHONPATH': ''}, capture_output=True, text=True, timeout=60,
        )
        if execution.returncode:
            errors = execution.stderr.strip().splitlines()
            raise ValueError(errors[-1] if errors else 'Не удалось повторить расчёт оценки')
        calculated = decode(replay.read_text(encoding='utf-8'))
    if (calculated.get('input_sha256') != reference['input']['sha256']
            or canonical(calculated) != canonical(saved)):
        raise ValueError('Сохранённая оценка расходится с повторным расчётом')
    return calculated, input_path, result_path


def evidence_reference(entity):
    if 'local_record' in entity:
        record = entity['local_record']
        return {'path': record['path'], 'sha256': record['sha256'].lower()}
    return entity['evidence']


def ensure_destination(destination, files):
    if any(path == destination or destination.is_file() and path.samefile(destination) for path in files):
        raise ValueError('PDF оценки не может заменить файл расчёта или его источник')


def fact(value, sources, *, unit=None, calculated=False, precision=0, reason=None, missing=True):
    if value is None:
        return {'status': 'missing' if missing else 'not_applicable', 'value': None, 'sources': sources,
                'reason': reason or 'Значение не рассчитано'}
    if unit is not None:
        exact = Decimal(str(value))
        displayed = exact if precision is None else exact.quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP)
        value = int(displayed) if displayed == displayed.to_integral_value() else float(displayed)
        if precision is None and Decimal(str(value)) != exact:
            raise ValueError('Площадь объекта нельзя точно передать в форму отчёта')
    output = {'status': 'calculated' if calculated else 'confirmed', 'value': value, 'sources': sources}
    if calculated:
        output['derivation'] = FORMULA
    if unit is not None:
        output['unit'] = unit
    return output


def protected_fact(fields, key, expected):
    existing = fields.get(key)
    if existing is not None and (not isinstance(existing, dict)
                                 or existing.get('value') is not None and existing['value'] != expected['value']):
        raise ValueError(f'Поле оценки {key} расходится с проверенным расчётом')
    fields[key] = expected


def observation_rows(snapshot):
    unit = snapshot['input']['unit']
    price_unit = '₽/' + unit
    analogs, adjustments, calculations = [], [], []
    for row in snapshot['comparables']:
        sources = [row['source_id']]
        identity = fact(row['id'], sources)
        analogs.append({
            'id': identity, 'address': fact(row.get('address'), sources, reason='Адрес не представлен'),
            'area': fact(row['area'], sources, unit=unit, precision=2),
            'price': fact(row['price'], sources, unit='₽'),
            'unit_price': fact(row['unit_price'], sources, unit=price_unit, calculated=True),
        })
        subject = snapshot['input']['subject']
        factor_sources = list(dict.fromkeys([subject['source_id'], *subject.get('supplemental_evidence', {}),
                                             *sources, *row.get('supplemental_evidence', {})]))
        for assessment in row['factor_assessments']:
            label = assessment.get('label', 'Вода и канализация')
            reason = assessment['reason']
            unit_of_adjustment = assessment['unit']
            unknown = assessment['status'] == 'missing'
            missing_reason = reason if unknown else 'В этой единице поправка отсутствует'
            adjustments.append({
                'analog': identity, 'factor': fact(label, factor_sources),
                'percent': fact(assessment['value'] if unit_of_adjustment == 'percent' else None,
                                factor_sources, unit='%', calculated=True, precision=2, reason=missing_reason,
                                missing=unknown and unit_of_adjustment == 'percent'),
                'amount': fact(assessment['value'] if unit_of_adjustment == 'rub' else None,
                               factor_sources, unit='₽', calculated=True, reason=missing_reason,
                               missing=unknown and unit_of_adjustment == 'rub'),
                'basis': fact(reason, factor_sources),
            })
        calculations.append({
            'analog': identity,
            'original_unit': fact(row['unit_price'], sources, unit=price_unit, calculated=True),
            'percent': fact(row['percent_total'], factor_sources, unit='%', calculated=True, precision=2),
            'amount': fact(row['rub_total'], factor_sources, unit='₽', calculated=True),
            'adjusted_unit': fact(row['adjusted_unit_price'], factor_sources, unit=price_unit, calculated=True),
        })
    return dict(analogs=analogs, adjustments=adjustments, calculations=calculations)


def materialize(property_data, snapshot, report, input_path, result_path, destination):
    model = snapshot['input']
    if model['property_id'] != property_data['id'] or model['as_of'] > report['as_of']:
        raise ValueError('Оценка относится к другому объекту или более поздней дате')
    registry = {source['id']: source for source in report.get('sources', [])}
    entities = [model['subject'], *model['comparables']]
    files = [input_path, result_path]
    for entity in entities:
        bound_sources = [(entity['source_id'], evidence_reference(entity)),
                         *entity.get('supplemental_evidence', {}).items()]
        for source_id, evidence in bound_sources:
            source = registry.get(source_id)
            if source is None or source.get('revision') != evidence['sha256']:
                raise ValueError(f'Источник оценки {source_id} расходится с реестром источников')
            files.append((input_path.parent / evidence['path']).resolve())
    if 'accepted_inputs' in model:
        files.append((input_path.parent / model['accepted_inputs']['path']).resolve())
    ensure_destination(destination, files)

    refs = list(dict.fromkeys(ref for entity in entities
                              for ref in [entity['source_id'], *entity.get('supplemental_evidence', {})]))
    subject = model['subject']
    fields = property_data.setdefault('fields', {})
    protected_fact(fields, 'valuation_date', {**fact(model['as_of'], refs), 'as_of': model['as_of']})
    area = fields.get('area')
    if area and area.get('value') is not None:
        provided_area = Decimal(str(area['value']))
        if model['kind'] == 'land' and area.get('unit') in {'м²', 'кв. м'}:
            provided_area /= 100
        if subject.get('area') is None or provided_area != Decimal(str(subject['area'])):
            raise ValueError('Площадь объекта расходится со снимком оценки')
    elif subject.get('area') is not None:
        fields['area'] = fact(subject['area'], [subject['source_id']], unit=model['unit'], precision=None)

    valuation = property_data['valuation']
    valuation_fields = valuation.setdefault('fields', {})
    protected_fact(valuation_fields, 'method', fact('Сравнительный метод по сохранённым аналогам', refs))
    missing_reason = 'Нужны сведения или правила, указанные в таблице поправок'
    for field, key in VALUES.items():
        enabled = key in snapshot['totals']
        value = fact(snapshot['totals'].get(key), refs, unit='₽', calculated=True, missing=enabled,
                     reason=missing_reason if enabled else 'Сценарий не включён во вход оценки')
        protected_fact(valuation_fields, field, value)
    protected_fact(fields, 'market_value', deepcopy(valuation_fields['realistic']))
    for row in property_data.get('debt_chart', []):
        if (row.get('date') or {}).get('value') == model['as_of']:
            protected_fact(row, 'market', deepcopy(valuation_fields['realistic']))
    for field, key in (('original_median', 'unit_price'), ('adjusted_median', 'adjusted_unit_price')):
        value = fact(snapshot['medians'][key], refs, unit='₽/' + model['unit'], calculated=True, reason=missing_reason)
        protected_fact(valuation_fields, field, value)
    for group, records in observation_rows(snapshot).items():
        if valuation.get(group) and valuation[group] != records:
            raise ValueError(f'Таблица оценки {group} расходится с проверенным расчётом')
        valuation[group] = records


def prepare(raw, base, destination, decode):
    """Hydrate report data from locally verified appraisal snapshots."""
    versioned = 'appraisal_calculations_version' in raw
    if versioned and (type(raw['appraisal_calculations_version']) is not int or raw['appraisal_calculations_version'] != 1):
        raise ValueError('Неизвестная версия подтверждения оценки для отчёта')
    properties = raw.get('properties', [])
    if not any('verified_calculation' in prop.get('valuation', {}) for prop in properties) and not versioned:
        return raw
    raw = deepcopy(raw)
    for item in raw.get('properties', []):
        valuation = item.get('valuation', {})
        if 'verified_calculation' in valuation:
            snapshot, input_path, result_path = verify_receipt(valuation['verified_calculation'], base, decode)
            materialize(item, snapshot, raw, input_path, result_path, destination)
        elif versioned and (any((valuation.get('fields', {}).get(key) or {}).get('value') is not None
                                for key in DERIVED_FIELDS)
                            or any(valuation.get(table) for table in TABLES)
                            or (item.get('fields', {}).get('market_value') or {}).get('value') is not None):
            raise ValueError('Производные показатели оценки требуют сохранённого расчёта')
    return raw
