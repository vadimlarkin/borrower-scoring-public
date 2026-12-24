"""Replay the financial report's numeric fields from retained, reviewed inputs."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import os
import sys

from verified_calculation import verify_bundle as verify_debt_equity

VERSION = 1
PATH = 'stages/financial_receipt.json'
SKILL = Path(__file__).resolve().parents[1]
FINANCE = SKILL / 'modules/financial'
SCRIPTS = FINANCE / 'scripts'


def versions():
    code = [SCRIPTS / (name + '.py') for name in (
        'calculate_cashflow', 'check_cashflow', 'financial_intake', 'summarize_debt_register',
        'historical_cashflow', 'calculate_obligation_calendar', 'calculate_coverage', 'calculate_loan_schedule',
        'reconcile_statement_overlaps', 'match_own_transfers', 'import_statement_csv', 'run_local_analysis',
        'financial_debt', 'ip_credit_load', 'analyze', 'report_data', 'contract_receipts',
    )]
    code += [SKILL / 'scripts' / (name + '.py') for name in ('financial_page', 'statement_facts', 'financial_receipt', 'report_schema')]
    method = [FINANCE / 'references' / (name + '.md') for name in (
        'local-analysis-runner', 'historical-cashflow', 'coverage', 'obligation-calendar',
        'ip-credit-load', 'local-loan-schedule', 'local-debt-register',
    )]
    return {str(path.relative_to(SKILL)): sha256(path.read_bytes()).hexdigest() for path in code + method}


def _selected_files(case):
    steps = case['steps']
    settings, flow = steps['financial_report'], steps['cashflow']
    files = {'report': settings['input'], 'register': steps['debt_register']}
    for name, group, key in (
        ('cashflow', flow, 'input'), ('loan_schedule', steps, 'loan_schedule'),
        ('statement_facts', settings, 'statement_facts'), ('debt_equity', settings, 'debt_equity'),
        ('contract_receipts', settings, 'contract_receipts'),
    ):
        if key in group:
            files[name] = group[key]
    for i, item in enumerate(flow.get('imports', [])):
        files.update({f'import/{i}/csv': item['path'], f'import/{i}/profile': item['profile']})
    return files


def _selection_alias(case_origin, selection):
    return os.path.abspath(Path(case_origin).parent / selection)


def capture(inputs, case, outputs):
    """Save reviewed operation rows, original input snapshot references and their editions."""
    history = outputs['historical_cashflow']
    sources = {}
    loan = outputs.get('loan_schedule', {})
    for source in history['sources'] + loan.get('sources', []):
        sid = source['id']
        origin = inputs.source_paths.get(sid)
        sources[sid] = inputs.snapshot_reference(origin['path'] if origin else source['file'])
    case_origin = inputs.records[0]['path']
    selections = {'case': case_origin, **_selected_files(case)}
    by_origin = {row['path']: row for row in inputs.records}
    files = {}
    for role, path in selections.items():
        origin = str(inputs.resolve(path))
        alias = _selection_alias(case_origin, path)
        if alias != origin:
            aliases = by_origin[origin].setdefault('case_path_aliases', [])
            if alias not in aliases:
                aliases.append(alias)
        files[role] = {'selection': path, 'origin': origin, **inputs.snapshot_reference(path)}
    return {
        'schema_version': VERSION, 'versions': versions(), 'files': files,
        'sources': sources,
        'ledger': outputs['reviewed_bank_ledger'],
        'outside_transfers': outputs.get('transfers', {}).get('outside_transfers', []),
        'duplicate_lineage': outputs.get('overlaps', {}).get('lineage', []),
    }


def _read_snapshot(bundle, reference, artifacts=None):
    relative = Path(reference['path'])
    if relative.is_absolute() or len(relative.parts) != 2 or relative.parts[0] != 'snapshots':
        raise ValueError('Финансовый расчёт требует файл из snapshots')
    root = bundle / 'snapshots'
    path = bundle / relative
    if root.is_symlink() or path.is_symlink() or path.resolve().parent != root:
        raise ValueError('Файл финансового расчёта находится за пределами snapshots')
    data = path.read_bytes()
    if (sha256(data).hexdigest() != reference['sha256']
            or artifacts is not None and artifacts.get(relative.as_posix()) != reference['sha256']):
        raise ValueError('Изменился сохранённый файл финансового расчёта: ' + path.name)
    return data


def _rebuild_ledger(bundle, receipt, files, cfg, decode, artifacts):
    from import_statement_csv import parse_statement
    from match_own_transfers import match
    from reconcile_statement_overlaps import reconcile
    from run_local_analysis import add_bank_loads, merge_bank_import

    ledger = files.get('cashflow')
    loads, lineage, transfers = [], [], []
    for index in range(len(cfg.get('imports', []))):
        csv = receipt['files'][f'import/{index}/csv']
        profile = receipt['files'][f'import/{index}/profile']
        profile_data = decode(_read_snapshot(bundle, profile, artifacts).decode('utf-8-sig'))
        imported = parse_statement(_read_snapshot(bundle, csv, artifacts), profile_data, csv['origin'])
        if not imported['ok']:
            raise ValueError('Повторный импорт сохранённой банковской выписки не прошёл')
        ledger = merge_bank_import(ledger, imported['cashflow'])
        add_bank_loads(loads, imported['loads'])
    if 'overlaps' in cfg:
        add_bank_loads(loads, cfg['overlaps'].get('loads', []))
        reconciled = reconcile({'schema_version': 'local-statement-overlaps-1.0', 'cashflow': ledger,
                                'loads': loads, 'decisions': cfg['overlaps'].get('decisions', [])})
        if not reconciled['ok']:
            raise ValueError('Сверка сохранённых выписок не прошла')
        ledger, lineage = reconciled['registry'], reconciled['lineage']
    if 'transfers' in cfg:
        matched = match({'schema_version': 'local-own-transfers-1.0', 'cashflow': ledger,
                         'external_accounts': cfg['transfers'].get('external_accounts', []),
                         'decisions': cfg['transfers'].get('decisions', [])})
        if not matched['ok']:
            raise ValueError('Сверка сохранённых собственных переводов не прошла')
        ledger, transfers = matched['cashflow_input'], matched['outside_transfers']
    if (ledger, lineage, transfers) != (receipt['ledger'], receipt['duplicate_lineage'], receipt['outside_transfers']):
        raise ValueError('Подготовленный реестр не совпадает с сохранённым входом и решениями сверки')
    return ledger, lineage, transfers


def _verify_selections(case, files, manifest):
    selected = _selected_files(case)
    if {k: v['selection'] for k, v in files.items() if k != 'case'} != selected:
        raise ValueError('Снимки не соответствуют этапам, выбранным в CASE')
    if manifest is None:
        return
    if manifest['financial_input_roles'] != files:
        raise ValueError('Роли файлов финансового расчёта расходятся с манифестом')
    records = {row['path']: row for row in manifest['inputs']}
    case_record = manifest['inputs'][0]
    for role, ref in files.items():
        row = case_record if role == 'case' else records[ref['origin']]
        alias = _selection_alias(case_record['path'], ref['selection'])
        if ((row['path'], row['snapshot'], row['sha256']) != (ref['origin'], ref['path'], ref['sha256'])
                or alias != row['path'] and alias not in row.get('case_path_aliases', [])):
            raise ValueError('Изменилось происхождение входа ' + role)


def _verify_stage(bundle, key, expected, decode, artifacts):
    relative = f'stages/{key}.json'
    path = bundle / relative
    if path.is_symlink() or path.resolve().parent != bundle / 'stages':
        raise ValueError('Недоступна сохранённая стадия ' + key)
    raw = path.read_bytes()
    if artifacts is not None and artifacts.get(relative) != sha256(raw).hexdigest():
        raise ValueError('Изменилась сохранённая стадия ' + key)
    actual = decode(raw.decode('utf-8'))
    for field in ('changes', 'source_versions', 'runner_decision_contexts'):
        if field not in expected:
            actual.pop(field, None)
    if actual != expected:
        raise ValueError('Сохранённая стадия расходится с повторным расчётом ' + key)


def replay(bundle, receipt, decode, manifest=None, *, conclusion_draft=False):
    if receipt['schema_version'] != VERSION or receipt['versions'] != versions():
        raise ValueError('Для повторного финансового расчёта нужны сохранённые версии кода и методики')
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    from calculate_cashflow import calculate as cashflow
    from calculate_coverage import calculate as coverage
    from calculate_obligation_calendar import calculate as calendar
    from calculate_loan_schedule import for_financial_review
    from financial_intake import assess, constrain_bank_coverage
    from historical_cashflow import calculate as history
    from run_local_analysis import legal_borrower_kind, merge_sources, validate_case
    from summarize_debt_register import summarize
    from statement_facts import prepare as statements
    from financial_page import ip_load, prepare

    artifacts = None if manifest is None else manifest['artifacts']
    references = receipt['files']
    case = decode(_read_snapshot(bundle, references['case'], artifacts).decode('utf-8-sig'))
    _verify_selections(case, references, manifest)
    files = {key: decode(_read_snapshot(bundle, metadata, artifacts).decode('utf-8-sig'))
             for key, metadata in references.items() if key not in {'case', 'debt_equity'} and not key.startswith('import/')}
    raw = files['report']
    steps = case['steps']
    date, borrower = case['assessment_date'], case['borrower']['inn']
    intake = assess(case)
    if conclusion_draft:
        validate_case(case)
        if not case.get('conclusion_draft'):
            raise ValueError('Сохранённый запуск не подготовлен для заключения')
    informational = case.get('informational_pdf') is True
    if informational:
        validate_case(case)
        if raw.get('mode') != 'financial' or (manifest is not None and manifest.get('informational_pdf') is not True):
            raise ValueError('Сохранённый запуск не подтверждает информационный финансовый PDF')
    if not intake['can_analyze'] and not (conclusion_draft or informational):
        raise ValueError('Сохранённый финансовый комплект не допускает расчёт')
    ledger, lineage, transfers = _rebuild_ledger(bundle, receipt, files, steps['cashflow'], decode, artifacts)
    flow = constrain_bank_coverage(ledger, intake, borrower)
    bank = cashflow(flow)
    bank['document_coverage'] = flow['document_coverage']
    debt_input = files['register']
    if debt_input['borrower_id'] != borrower or debt_input['report_date'] > date:
        raise ValueError('Реестр обязательств относится к другой дате или заёмщику')
    kind = legal_borrower_kind(case)
    if debt_input.get('borrower_kind', kind) != kind:
        raise ValueError('Реестр обязательств относится к заёмщику другого вида')
    debt_input['borrower_kind'] = kind
    debt = summarize(debt_input, assessment_date=date)
    sources = merge_sources(merge_sources(case['sources'], bank['sources']), debt['sources'])
    versions_seen = {}
    for source in sources:
        sid = source['id']
        reference = receipt['sources'][sid]
        _read_snapshot(bundle, reference, artifacts)
        if 'sha256' in source and source['sha256'].lower() != reference['sha256']:
            raise ValueError('Версия подтверждения расходится с исходным реестром: ' + sid)
        versions_seen[sid] = reference['sha256']
    calendars = calendar(debt, date)
    historical = history(bank, debt, steps['historical_cashflow'], date, sources, versions_seen,
                         outside_transfers=transfers, duplicate_lineage=lineage)
    result = {
        'financial_intake': intake, 'cashflow': bank, 'debt_register': debt,
        'obligation_calendar': calendars, 'historical_cashflow': historical,
        'coverage': coverage(historical, calendars, steps['coverage'], intake, cashflow=bank, register=debt),
    }
    if 'loan_schedule' in files:
        result['loan_schedule'] = for_financial_review(files['loan_schedule'], date, result['coverage']['proposed_loan'])
        for source in result['loan_schedule']['sources']:
            reference = receipt['sources'][source['id']]
            _read_snapshot(bundle, reference, artifacts)
            if 'sha256' in source and source['sha256'].lower() != reference['sha256']:
                raise ValueError('Версия источника графика не совпадает с подтверждением')
    if 'statement_facts' in files:
        files_by_id = {source['id']: {'file': receipt['sources'][source['id']], 'locator': source['locator']}
                       for source in case['sources']}
        result['statement_facts'] = statements(files['statement_facts'], borrower, date,
                                               {k: references['statement_facts'][k] for k in ('path', 'sha256')},
                                               files_by_id)
    if 'debt_equity' in references:
        proof = verify_debt_equity(bundle, decode)
        _read_snapshot(bundle, references['debt_equity'], artifacts)
        snapshot = proof['snapshot']
        for role, key in (('debt_equity', 'input_file'), ('report', 'report_file')):
            ref = references[role]
            if snapshot[key] != {k: ref[k] for k in ('path', 'sha256')}:
                raise ValueError('Изменился вход коэффициента долг / капитал: ' + role)
        result['debt_equity'] = proof
    if 'contract_receipts' in files:
        from contract_receipts import calculate as contract_totals

        result['contract_receipts'] = contract_totals(files['contract_receipts'], raw, case, historical, bank)
    load = ip_load(case, result, raw)
    if load is not None:
        result['ip_credit_load'] = load
    for key in ('debt_register', 'obligation_calendar', 'coverage', 'loan_schedule', 'ip_credit_load', 'contract_receipts'):
        if key in result:
            _verify_stage(bundle, key, result[key], decode, artifacts)
    return prepare(case, result, raw)


def _owned_fields(data, *, publication=False):
    """Only section-owned facts are fixed by financial replay."""
    financial = deepcopy(data['sections']['financial'])
    financial['fields'].pop('summary', None)
    financial.pop('bank_flows', None)  # Independent saved bank reconciliation.
    financial.pop('verified_calculations', None)  # Independently checked by the existing receipt.
    turnover = data['sections']['turnover']
    projections = {
        'borrower': data['subject'], 'as_of': data['as_of'], 'financial': financial,
        'turnover': {key: turnover[key] for key in ('monthly', 'monthly_complete', 'receipts_average', 'contracts')},
        'turnover_period': turnover['fields']['period'],
        'terms': {key: data['sections']['cover']['fields'][key] for key in ('amount', 'rate', 'term')},
    }
    if publication:
        projections['documented_scores'] = {person['id']: {'rating': person['score'], 'scale': person['score_max']}
                                            for person in data['persons'] if person['score']['value'] is not None}
    refs = set()

    def referenced(value):
        if isinstance(value, dict):
            refs.update(value.get('sources', []))
            for key, item in value.items():
                if key != 'sources':
                    referenced(item)
        elif isinstance(value, list):
            for item in value:
                referenced(item)

    referenced(projections)
    projections['sources'] = {source['id']: source for source in data['sources'] if source['id'] in refs}
    return projections


def verify(bundle, marker, data, decode, *, staging=False, conclusion_draft=False):
    from report_schema import normalize

    path = bundle / PATH
    if path.is_symlink() or path.resolve().parent != bundle / 'stages':
        raise ValueError('Финансовый расчёт должен находиться в сохранённых стадиях')
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    if marker != {'schema_version': VERSION, 'sha256': digest}:
        raise ValueError('Финансовый расчёт не совпадает с указанной редакцией')
    manifest_path = bundle / 'manifest.json'
    manifest = None
    if manifest_path.exists():
        manifest = decode(manifest_path.read_text(encoding='utf-8'))
        if conclusion_draft and (manifest.get('conclusion_draft') is not True or manifest.get('pdf') is not None):
            raise ValueError('Манифест не подтверждает отдельный запуск для заключения')
        if manifest.get('conclusion_draft') is True and not conclusion_draft:
            raise ValueError('Внутренняя редакция для заключения требует отдельной проверки')
        if manifest.get('artifacts', {}).get(PATH) != digest:
            raise ValueError('Финансовый расчёт не совпадает с манифестом редакции')
    elif not staging or conclusion_draft:
        raise ValueError('Для повторного финансового отчёта нужен манифест сохранённой редакции')
    expected = normalize(replay(bundle, decode(raw.decode('utf-8')), decode, manifest,
                                conclusion_draft=conclusion_draft),
                         default_investor=data.get('composition') == 'investor')
    publication = 'publication_version' in data
    if _owned_fields(expected, publication=publication) != _owned_fields(data, publication=publication):
        raise ValueError('Финансовые поля отчёта расходятся с повторным расчётом')



def needs_replay(data):
    financial, turnover = (data['sections'][section] for section in ('financial', 'turnover'))
    return (
        financial['review'] is not None or financial.get('ip_input') is not None
        or bool(turnover['monthly']) or turnover['receipts_average']['value'] is not None
        or any(row[key]['value'] is not None for row in turnover['contracts'] for key in ('received', 'balance'))
        or any(item['value'] is not None for key in ('cashflow', 'current_debt') for item in financial[key].values())
        or any(item['value'] is not None for pair in financial['ratios'].values() for item in pair.values())
        or any(item['value'] is not None for column in financial['statements'].values() for item in column)
    )
