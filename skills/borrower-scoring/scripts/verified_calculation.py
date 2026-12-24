"""Reproduce report calculations from versioned, byte-checked local snapshots."""

import argparse
from datetime import date
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re


RULE = 'financial.debt_equity.before'
METHOD = 'debt-equity-before-1'
FORMULA = 'Процентный долг / собственный капитал на одну дату'
FACTS = {'interest_bearing_debt': 'Процентный долг', 'equity': 'Собственный капитал'}
INPUT_FIELDS = {'schema_version', 'borrower_id', 'as_of', 'facts', 'source_versions'}
CONTRACT = Path(__file__).resolve().parents[1] / 'modules/financial/references/input-contract.md'


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def checksum(data):
    return sha256(data).hexdigest()


def _object(value, keys, label, optional=()):
    if not isinstance(value, dict) or set(keys) - value.keys() or value.keys() - (set(keys) | set(optional)):
        raise ValueError(f'{label}: неверные поля')


def _date(value, label):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError(f'{label}: нужна дата YYYY-MM-DD')
    return value


def _snapshot_file(reference):
    _object(reference, {'path', 'sha256'}, 'Файл снимка')
    if not isinstance(reference['path'], str):
        raise ValueError('Для файла снимка нужен относительный путь')
    parts = Path(reference['path']).parts
    if len(parts) != 2 or parts[0] != 'snapshots' or parts[1] == '..':
        raise ValueError('Файл должен находиться в папке снимков')
    digest = reference['sha256']
    if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('Файлу снимка нужна контрольная сумма SHA-256')


def _input_values(snapshot):
    inputs = snapshot['inputs']
    _object(inputs, INPUT_FIELDS, 'Вход расчёта')
    if type(inputs['schema_version']) is not int or inputs['schema_version'] != 1:
        raise ValueError('Неизвестная версия входа расчёта')
    if inputs['borrower_id'] != snapshot['borrower_id']:
        raise ValueError('Исходные факты расчёта относятся к другому заёмщику')
    as_of = _date(inputs['as_of'], 'Дата остатков')
    if as_of > _date(snapshot['assessment_date'], 'Дата анализа'):
        raise ValueError('Дата остатков позже даты анализа')
    facts = inputs['facts']
    _object(facts, FACTS, 'Исходные факты расчёта')
    sources = snapshot['sources']
    if not isinstance(sources, dict):
        raise ValueError('Нужен реестр источников расчёта')
    for source in sources.values():
        _object(source, {'locator', 'file'}, 'Источник расчёта')
        if not isinstance(source['locator'], str) or not source['locator'].strip():
            raise ValueError('Источник расчёта требует указателя на документ и его место')
        _snapshot_file(source['file'])

    values, issues, used = {}, [], set()
    for key, label in FACTS.items():
        fact = facts[key]
        _object(fact, {'status', 'value', 'as_of', 'unit', 'sources'}, label, {'reason'})
        fact_date = _date(fact['as_of'], label)
        if fact['unit'] != 'RUB' or fact_date > snapshot['assessment_date']:
            raise ValueError(f'{label}: остаток должен быть в рублях и на дату не позже анализа')
        refs = fact['sources']
        if (not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in sources for ref in refs)
                or len(set(refs)) != len(refs)):
            raise ValueError(f'{label}: источники должны быть в сохранённом реестре')
        used.update(refs)
        status = fact['status']
        if status == 'confirmed':
            amount = fact['value']
            if (not refs or not isinstance(amount, str)
                    or not re.fullmatch(r'-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,2})?', amount)):
                raise ValueError(f'{label}: нужны источник и десятичная сумма в рублях до копейки')
            values[key] = Decimal(amount)
            if fact_date != as_of:
                issues.append({'field': key, 'status': 'conflicting',
                               'reason': f'{label}: остаток за {fact_date}, нужен остаток на {as_of}'})
        elif status in {'missing', 'conflicting', 'unverified'}:
            reason = fact.get('reason')
            if fact['value'] is not None or not isinstance(reason, str) or not reason.strip():
                raise ValueError(f'{label}: при неполном подтверждении нужны пустое значение и причина')
            issues.append({'field': key, 'status': 'conflicting' if status == 'conflicting' else 'missing',
                           'reason': f'{label}. {reason}'})
        else:
            raise ValueError(f'{label}: вход принимает исходный факт, расчётное значение недопустимо')
    if used != sources.keys():
        raise ValueError('Реестр расчёта должен содержать только источники исходных фактов')
    if inputs['source_versions'] != {sid: source['file']['sha256'] for sid, source in sources.items()}:
        raise ValueError('Источники исходных фактов изменились. Сверьте факты по новой редакции документов')
    return values, issues


def balance_equity(financial, as_of):
    """Identify capital already stated in the financial table on this date."""
    result = []
    for day, fact in zip(financial.get('balance_dates', []), financial.get('statements', {}).get('equity', [])):
        if not isinstance(day, dict) or not isinstance(fact, dict):
            continue
        if day.get('value') != as_of or day.get('status') not in {'confirmed', 'calculated'}:
            continue
        status = fact.get('status')
        if status == 'conflicting' or (status in {'confirmed', 'calculated'} and fact.get('as_of', as_of) != as_of):
            result.append({'value': None, 'sources': fact.get('sources', [])})
        elif status in {'confirmed', 'calculated'} and fact.get('value') is not None:
            result.append({'value': str(fact['value']), 'sources': fact.get('sources', [])})
    return result


def _debt_equity(snapshot):
    values, issues = _input_values(snapshot)
    observations = snapshot['balance_equity']
    if not isinstance(observations, list) or len(observations) > 3:
        raise ValueError('Неверные сведения о капитале в финансовой таблице')
    for observation in observations:
        _object(observation, {'value', 'sources'}, 'Капитал в финансовой таблице')
        value = observation['value']
        if (not isinstance(observation['sources'], list)
                or any(not isinstance(ref, str) for ref in observation['sources'])):
            raise ValueError('Неверные источники капитала в финансовой таблице')
        if value is not None and (not isinstance(value, str) or not observation['sources']
                                  or not re.fullmatch(r'-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', value)):
            raise ValueError('Подтверждённый капитал в финансовой таблице требует числового значения и источников')
    if 'equity' in values and any(item['value'] is None or Decimal(item['value']) != values['equity']
                                  for item in observations):
        as_of = snapshot['inputs']['as_of']
        issues.append({'field': 'equity', 'status': 'conflicting',
                       'reason': f'Собственный капитал на {as_of} расходится с финансовой таблицей'})
    if 'interest_bearing_debt' in values and values['interest_bearing_debt'] < 0:
        issues.append({'field': 'interest_bearing_debt', 'status': 'not_applicable',
                       'reason': 'Процентный долг должен быть неотрицательным'})
    if 'equity' in values and values['equity'] <= 0:
        issues.append({'field': 'equity', 'status': 'not_applicable',
                       'reason': 'Собственный капитал равен нулю или отрицателен'})
    if issues:
        status = 'conflicting' if any(item['status'] == 'conflicting' for item in issues) else issues[0]['status']
        return {'status': status, 'exact': None, 'rounded': None, 'issues': issues}

    value = Fraction(values['interest_bearing_debt']) / Fraction(values['equity'])
    # The existing financial form shows two decimals using half-even rounding.
    cents = round(value * 100)
    rounded = f'{cents // 100}.{cents % 100:02d}'
    return {'status': 'calculated', 'exact': {'numerator': str(value.numerator), 'denominator': str(value.denominator)},
            'rounded': rounded, 'issues': []}


def _versions():
    return {'method': METHOD, 'method_sha256': checksum(CONTRACT.read_bytes()),
            'code_sha256': checksum(Path(__file__).read_bytes())}


def create(inputs, borrower_id, assessment_date, input_file, sources, financial, report_file):
    _object(inputs, INPUT_FIELDS, 'Вход расчёта')
    _object(inputs['facts'], FACTS, 'Исходные факты расчёта')
    refs = set()
    for fact in inputs['facts'].values():
        if not isinstance(fact, dict) or not isinstance(fact.get('sources'), list):
            raise ValueError('Исходный факт требует списка источников')
        if any(not isinstance(ref, str) for ref in fact['sources']):
            raise ValueError('Идентификаторы источников исходного факта должны быть строками')
        refs.update(fact['sources'])
    selected = {key: source for key, source in sources.items() if key in refs}
    snapshot = {'rule': RULE, 'versions': _versions(), 'borrower_id': borrower_id,
                'assessment_date': assessment_date, 'inputs': inputs, 'input_file': input_file, 'sources': selected,
                'report_file': report_file, 'balance_equity': balance_equity(financial, inputs['as_of'])}
    return _receipt(snapshot)


def _receipt(snapshot):
    _object(snapshot, {'rule', 'versions', 'borrower_id', 'assessment_date', 'inputs', 'input_file', 'sources',
                       'report_file', 'balance_equity'},
            'Снимок расчёта')
    if snapshot['rule'] != RULE or snapshot['versions'] != _versions():
        raise ValueError('Версия правила, методики или кода расчёта не совпадает')
    if not isinstance(snapshot['borrower_id'], str) or not re.fullmatch(r'[0-9]{10}|[0-9]{12}', snapshot['borrower_id']):
        raise ValueError('Снимок расчёта требует ИНН заёмщика')
    _snapshot_file(snapshot['input_file'])
    _snapshot_file(snapshot['report_file'])
    return {'schema_version': 1, 'snapshot': snapshot,
            'snapshot_sha256': checksum(canonical(snapshot).encode('utf-8')), 'result': _debt_equity(snapshot)}


def verify(receipt):
    """Recompute the result from the recorded inputs and pinned versions."""
    _object(receipt, {'schema_version', 'snapshot', 'snapshot_sha256', 'result'}, 'Сохранённый расчёт')
    expected = _receipt(receipt['snapshot'])
    if canonical(expected) != canonical(receipt):
        raise ValueError('Сохранённый результат не совпадает с расчётом по снимку')
    return expected


def _read_checked(bundle, reference):
    root = bundle / 'snapshots'
    path = bundle / reference['path']
    if root.is_symlink() or path.is_symlink() or path.resolve().parent != root:
        raise ValueError('Сохранённый файл расчёта должен находиться внутри снимка запуска')
    data = path.read_bytes()
    if checksum(data) != reference['sha256']:
        raise ValueError(f'Изменилась контрольная сумма сохранённого файла расчёта {path.name}')
    return data


def verify_files(receipt, bundle, decode):
    snapshot = receipt['snapshot']
    bundle = Path(bundle).resolve()
    captured = decode(_read_checked(bundle, snapshot['input_file']).decode('utf-8-sig'))
    if canonical(captured) != canonical(snapshot['inputs']):
        raise ValueError('Исходные факты расчёта расходятся с сохранённым входным файлом')
    report = decode(_read_checked(bundle, snapshot['report_file']).decode('utf-8-sig'))
    observations = balance_equity(report.get('sections', {}).get('financial', {}), snapshot['inputs']['as_of'])
    if canonical(observations) != canonical(snapshot['balance_equity']):
        raise ValueError('Сведения о капитале расходятся с сохранённым входом финансовой формы')
    for source in snapshot['sources'].values():
        _read_checked(bundle, source['file'])


def verify_bundle(bundle, decode, expected=None):
    bundle = Path(bundle).resolve()
    relative = 'stages/debt_equity.json'
    content = (bundle / relative).read_bytes()
    manifest_path = bundle / 'manifest.json'
    if manifest_path.exists():
        manifest = decode(manifest_path.read_text(encoding='utf-8'))
        if manifest.get('artifacts', {}).get(relative) != checksum(content):
            raise ValueError('Контрольная сумма расчёта долг / капитал расходится с реестром редакции')
    receipt = verify(decode(content.decode('utf-8')))
    if expected is not None and canonical(expected) != canonical(receipt):
        raise ValueError('Финансовая форма ссылается на другую редакцию расчёта долг / капитал')
    verify_files(receipt, bundle, decode)
    return receipt


def report_fact(receipt):
    result, snapshot = receipt['result'], receipt['snapshot']
    refs = ['FIN-' + ref for ref in sorted(snapshot['sources'])]
    fact = {'status': result['status'], 'value': None, 'sources': refs, 'as_of': snapshot['inputs']['as_of']}
    if result['rounded'] is not None:
        value = float(result['rounded'])
        if Decimal(str(value)) != Decimal(result['rounded']):
            raise ValueError('Коэффициент нельзя точно передать в финансовую форму')
        return {**fact, 'value': value, 'unit': 'раз', 'derivation': FORMULA}
    return {**fact, 'reason': '. '.join(item['reason'].rstrip('.') for item in result['issues'])}


def main():
    from render_report import parse_json

    parser = argparse.ArgumentParser(description='Перепроверить коэффициент из сохранённого запуска')
    parser.add_argument('bundle', type=Path, help='Каталог current или сохранённая редакция из backups')
    args = parser.parse_args()
    try:
        receipt = verify_bundle(args.bundle, parse_json)
    except (KeyError, OSError, ValueError) as error:
        parser.exit(2, f'{error}\n')
    print(canonical(receipt['result']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
