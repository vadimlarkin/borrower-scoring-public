"""Replay provenance for existing project and participant-report measures."""
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from verified_calculation import canonical


HERE = Path(__file__).resolve().parent
SCENARIO_FIELDS = {'on_time': 'sale_on_time_balance', 'late': 'late_sale_balance'}


def checksum(contents):
    return sha256(contents).hexdigest()


def version_for(module):
    return {'contract': checksum(Path(__file__).read_bytes()), 'code': checksum((HERE / module).read_bytes())}


def budget_total(section):
    if not section.get('budget_complete'):
        return None
    rows = section['budget']
    amounts = [row['amount'] for row in rows]
    refs = list(dict.fromkeys(ref for entry in amounts for ref in entry['sources']))
    if not rows or any(entry['status'] != 'confirmed' or entry['value'] is None for entry in amounts):
        return {'status': 'missing', 'value': None, 'sources': refs,
                'reason': 'Суммы всех строк бюджета не подтверждены'}
    if any(isinstance(entry['value'], bool) or not isinstance(entry['value'], (int, float))
           or entry.get('unit', '₽') != '₽' for entry in amounts):
        raise ValueError('Строки подтверждённого бюджета должны быть суммами в рублях')
    total = sum((Decimal(str(entry['value'])) for entry in amounts), Decimal(0))
    value = int(total) if total == total.to_integral_value() else float(total)
    if Decimal(str(value)) != total:
        raise ValueError('Сумму бюджета нельзя точно передать в форму')
    return {'status': 'calculated', 'value': value, 'sources': refs, 'unit': '₽',
            'derivation': 'Сумма подтверждённых строк полного бюджета'}


def graph_inputs(properties):
    observations = []
    for item in properties:
        appraisal = item['valuation'].get('verified_calculation')
        if appraisal is not None:
            fields = {'appraisal': appraisal, 'pledge_value': item['fields']['pledge_value']}
        else:
            fields = {key: item['fields'][key] for key in ('valuation_date', 'market_value', 'pledge_value')}
        rows = []
        for row in item['debt_chart']:
            captured = {key: row[key] for key in ('date', 'debt', 'pledge')}
            market = row['market']['value']
            current = (row['date']['value'] == item['fields']['valuation_date']['value']
                       and market == item['fields']['market_value']['value'])
            # The appraisal checker pins its own current value. Keep unrelated
            # historical observations in the project's verification snapshot.
            if appraisal is None or (market is not None and not current):
                captured['market'] = row['market']
            rows.append(captured)
        observations.append({'id': item['id'], 'fields': fields, 'dated_rows': rows})
    return observations


def fact_sources(data):
    if isinstance(data, dict):
        refs = set(data.get('sources', [])) if 'status' in data else set()
        for value in data.values():
            refs.update(fact_sources(value))
        return refs
    if isinstance(data, list):
        return {ref for value in data for ref in fact_sources(value)}
    return set()


def project_receipt(prepared, result, sources):
    # The term facts keep the distinctions between agreement, paid amounts,
    # forecast amounts and values of collateral. The receipt pins their sources.
    project = prepared['sections']['project']
    budget = budget_total(project)
    observations = graph_inputs(prepared['properties'])
    refs = set(result['sources']) | fact_sources(project['budget']) | fact_sources(observations)
    model = {'report_id': prepared['report_id'], 'as_of': prepared['as_of'], 'terms': prepared['project_return'],
             'budget_complete': project.get('budget_complete', False), 'budget': project['budget'],
             'collateral_observations': observations, 'sources': {ref: sources[ref] for ref in sorted(refs)}}
    return {'schema_version': 1, 'versions': version_for('project_return.py'),
            'snapshot_sha256': checksum(canonical(model).encode('utf-8')),
            'result': {'project_return': result, 'budget': budget}}


def monetary_fact_matches(supplied, expected, label):
    if supplied['value'] is None:
        return
    if (supplied['status'] not in {'calculated', 'confirmed'} or expected['value'] is None
            or type(supplied['value']) not in {float, int}
            or Decimal(str(supplied['value'])) != Decimal(str(expected['value']))):
        raise ValueError(f'{label}: значение расходится с проверенным проектным расчётом')


def verify_project(raw, prepared, result, sources):
    receipt = raw.get('verified_project')
    expected = project_receipt(prepared, result, sources)
    if canonical(expected) != canonical(receipt):
        raise ValueError('Проектный расчёт расходится с сохранёнными условиями, версиями или суммами')
    by_id = {scenario['id']: scenario for scenario in result['scenarios']}
    for section in ('project', 'conclusion'):
        for sid, field in SCENARIO_FIELDS.items():
            monetary_fact_matches(prepared['sections'][section]['fields'][field], by_id[sid]['balance'], field)
    budget = expected['result']['budget']
    if budget is not None:
        fields = prepared['sections']['project']['fields']
        monetary_fact_matches(fields['budget'], budget, 'Бюджет')
        fields['budget'] = budget
    expected_points = {point['date']: point['principal'] for point in result['principal_schedule']}
    for item in prepared['properties']:
        for row in item['debt_chart']:
            if row['debt']['value'] is not None:
                monetary_fact_matches(row['debt'], {'value': expected_points.get(row['date']['value'])},
                                      'Плановый основной долг')


def selected_result(task):
    selection = task.get('resolution', {}).get('selection')
    return (task.get(selection) if selection else task.get('manual') or task.get('result')) or {}


def match_count(task, result, refs, observed):
    if (task['status'] != 'complete' or task.get('conflicts') or not refs or not observed
            or result.get('origin') == 'manual' or result.get('identity') != 'confirmed'):
        return None
    coverage = result.get('coverage', {})
    if (coverage.get('complete') is not True or not coverage.get('query') or not coverage.get('scope')
            or type(coverage.get('pages')) is not int or coverage['pages'] < 1):
        return None
    records = result.get('records')
    if not isinstance(records, list):
        return None
    if result.get('status') == 'no_data' and not records:
        count = 0
    elif result.get('status') == 'ok' and records:
        keys = ('record_id', 'case_number', 'ogrn', 'ogrnip')
        identities = set()
        for row in records:
            if not isinstance(row, dict) or row.get('identity') != 'confirmed':
                return None
            identity = next((str(row[key]) for key in keys
                             if type(row.get(key)) in {int, str} and str(row[key]).strip()), None)
            if identity is None or identity in identities:
                return None
            identities.add(identity)
        count = len(identities)
    else:
        return None
    return {'status': 'calculated', 'value': count, 'sources': refs, 'as_of': observed.date().isoformat(),
            'derivation': 'Число однозначных записей в завершённом сохранённом поиске'}


def matched_documents(snapshot, payload):
    checks = {person['id']: person['checks'] for person in payload['persons']}
    documents = {}
    for task in snapshot['tasks'].values():
        fact = checks.get(task['person_id'], {}).get(task['key'], {}).get('match_count', {})
        if fact.get('status') == 'calculated':
            for evidence in selected_result(task)['evidence']:
                documents[evidence['sha256']] = Path(evidence['path'])
    return documents


def write_json(path, data):
    contents = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
    path.write_bytes(contents)
    return {'path': path.name, 'sha256': checksum(contents)}


def capture_checks(folder, snapshot, dates, payload):
    """The stage is private until all captured records and documents agree."""
    inputs = {'collection': write_json(folder / 'collection-snapshot.json', snapshot),
              'dates': write_json(folder / 'source-dates.json', dates)}
    documents = matched_documents(snapshot, payload)
    if documents:
        (folder / 'evidence').mkdir()
    files = {}
    root = Path(snapshot['plan']['project_dir']).resolve()
    for digest, path in documents.items():
        if not path.resolve().is_relative_to(root):
            raise ValueError('Подтверждение проверки находится вне папки сделки')
        contents = path.read_bytes()
        if checksum(contents) != digest:
            raise ValueError('Изменился файл подтверждения сохранённой проверки')
        relative = f'evidence/{digest}'
        (folder / relative).write_bytes(contents)
        files[digest] = {'path': relative, 'sha256': digest}
    receipt = {'schema_version': 1, 'versions': version_for('prepare_collection.py'),
               'as_of': payload['as_of'], 'report_id': payload['report_id'],
               'inputs': inputs, 'evidence': files,
               'matches': summaries(payload)}
    return write_json(folder / 'checks-calculation.json', receipt)


def summaries(payload):
    return {person['id']: {key: entry['match_count'] for key, entry in person['checks'].items()
                           if 'match_count' in entry}
            for person in payload['persons']}


def read_checked(base, reference):
    if not isinstance(reference, dict) or set(reference) != {'path', 'sha256'}:
        raise ValueError('Расчёт проверки требует путь и SHA-256')
    name = reference['path']
    if not isinstance(name, str) or not name.strip() or Path(name).is_absolute():
        raise ValueError('Расчётный файл проверки требует путь внутри сохранённого комплекта')
    path = (base / name).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise ValueError('Расчётный файл проверки не найден в сохранённом комплекте')
    contents = path.read_bytes()
    if checksum(contents) != reference['sha256']:
        raise ValueError('Изменилась контрольная сумма сохранённого файла проверки ' + path.name)
    return path, contents


def verify_checks(data, base, destination, decode):
    if 'verified_checks' not in data:
        if any(summaries(data).values()):
            raise ValueError('Число совпадений требует сохранённого расчёта проверки')
        return
    from prepare_collection import prepare

    receipt_file, contents = read_checked(base, data['verified_checks'])
    receipt = decode(contents.decode('utf-8'))
    if (not isinstance(receipt, dict) or type(receipt.get('schema_version')) is not int
            or receipt['schema_version'] != 1 or receipt.get('versions') != version_for('prepare_collection.py') or
            receipt.get('as_of') != data['as_of'] or receipt.get('report_id') != data['report_id']):
        raise ValueError('Версия, дата или дело расчёта проверок не совпадают с отчётом')
    folder = receipt_file.parent
    snapshot_file, contents = read_checked(folder, receipt['inputs']['collection'])
    snapshot = decode(contents.decode('utf-8'))
    dates_file, contents = read_checked(folder, receipt['inputs']['dates'])
    dates = decode(contents.decode('utf-8'))
    expected = prepare(snapshot, data['as_of'], source_dates=dates, include_matches=True)
    if expected['report_id'] != data['report_id']:
        raise ValueError('Сохранённая проверка относится к другому делу')
    expected_evidence = matched_documents(snapshot, expected)
    evidence = receipt['evidence']
    if not isinstance(evidence, dict) or evidence.keys() != expected_evidence.keys():
        raise ValueError('Комплект подтверждений не совпадает с сохранённой проверкой')
    files = [receipt_file, snapshot_file, dates_file]
    for digest, reference in evidence.items():
        file, _ = read_checked(folder, reference)
        if reference['sha256'] != digest:
            raise ValueError('Изменилась редакция подтверждения проверки')
        files.append(file)
    if any(path == destination or destination.is_file() and path.samefile(destination) for path in files):
        raise ValueError('PDF проверки не может заменить расчёт, вход или подтверждение')
    expected_people = [{key: person[key] for key in ('id', 'name', 'kind', 'roles', 'checks')}
                       for person in expected['persons']]
    actual_people = [{key: person[key] for key in ('id', 'name', 'kind', 'roles', 'checks')}
                     for person in data['persons']]
    if canonical(expected_people) != canonical(actual_people) or canonical(receipt['matches']) != canonical(summaries(expected)):
        raise ValueError('Результаты проверки или число совпадений расходятся с сохранёнными записями')
    sources = {source['id']: source for source in data['sources']}
    if any(source != sources.get(source['id']) for source in expected['sources']):
        raise ValueError('Источники сохранённой проверки расходятся с отчётом')
