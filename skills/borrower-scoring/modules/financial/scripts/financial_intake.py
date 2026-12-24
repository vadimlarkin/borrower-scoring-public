"""Assess analyst-reviewed document coverage without inventing missing facts.

This consumes reviewed descriptors, not raw bureau/statement contents. Source bytes
are captured and version-checked by the public runner before this function runs.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import re

from check_cashflow import date_value

VERSION = 'financial-intake-1.0'
ONE_DAY = timedelta(days=1)
OKB = 'ОКБ'


def bureau_key(name):
    name = ' '.join(re.findall(r'\w+', name.casefold().replace('ё', 'е')))
    if name in {'окб', 'о к б', 'ао окб', 'ао о к б', 'объединенное кредитное бюро',
                'ао объединенное кредитное бюро'}:
        return OKB
    return name


def _account_bounds(account):
    return tuple(
        date.fromisoformat(account[key]['date']) if account.get(key) is not None else None
        for key in ('opened_on', 'closed_on')
    )


def _required_period(start, end, opened, closed):
    first = max(start, opened) if opened is not None else start
    last = min(end, closed) if closed is not None else end
    return (first, last) if first <= last else None


def _describe_period(start, end):
    return {'start': start.isoformat(), 'end': end.isoformat()}


def _statement_gaps(required, periods):
    if required is None:
        return []
    cursor, end = required
    intervals = sorted(
        (date.fromisoformat(p['start']), date.fromisoformat(p['end'])) for p in periods
    )
    gaps = []
    for first, last in intervals:
        if last < cursor:
            continue
        if first > end:
            break
        if first > cursor:
            gaps.append(_describe_period(cursor, first - ONE_DAY))
        if last >= end:
            return gaps
        cursor = last + ONE_DAY
    gaps.append(_describe_period(cursor, end))
    return gaps


def assess(case):
    today = date.fromisoformat(case['assessment_date'])
    refs = {s['id'] for s in case['sources']}
    raw = case.get('financial_documents')
    result = {'schema_version': VERSION, 'assessment_date': today.isoformat(),
              'reviewed_by': None, 'credit': {'okb_report': None, 'reports': [], 'changes_review': {},
                                             'documented_no_history': False},
              'bank_accounts': [], 'annual_statements': {},
              'blockers': [], 'limitations': [], 'sources': case['sources'],
              'input_kind': 'analyst_reviewed_document_descriptors'}

    def issue(bucket, code, message, **context):
        result[bucket].append({'code': code, 'message': message, **context})

    def obj(value, fields, label):
        if not isinstance(value, dict) or set(value) - set(fields):
            raise ValueError(label + ': неподдерживаемые поля или тип')
        return value

    def seq(value, label):
        if not isinstance(value, list):
            raise ValueError(label + ': требуется массив')
        return value

    def links(value, label):
        if not isinstance(value, list) or not value or any(not isinstance(s, str) or s not in refs for s in value) or len(set(value)) != len(value):
            raise ValueError(label + ': нужны непустые ссылки на источники CASE')
        return value

    def day(value, label):
        if not isinstance(value, str):
            raise ValueError(label + ': нужна дата YYYY-MM-DD')
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value or parsed > today:
            raise ValueError(label + ': неверная дата или дата позже проверки')
        return parsed

    if raw is None:
        issue('blockers', 'document_review_missing', 'Не передан проверенный комплект отчёта ОКБ и банковских выписок для выбранного заёмщика.')
    else:
        obj(raw, {'schema_version', 'reviewed_by', 'ccki', 'credit_reports', 'changes_review', 'bank', 'annual_statements'}, 'financial_documents')
        if raw.get('schema_version') != VERSION:
            raise ValueError('financial_documents: неподдерживаемая schema_version')
        if not isinstance(raw.get('reviewed_by'), str) or not raw['reviewed_by'].strip():
            raise ValueError('financial_documents.reviewed_by: укажите аналитика')
        result['reviewed_by'] = raw['reviewed_by']
        # Legacy CKKI descriptors remain admissible inputs but supply no credit-report proof.
        reports = {}
        seen_bureaus = set()
        okb = None
        okb_issued = None
        wrong_okb_subject = False
        borrower_inn = case['borrower']['inn']
        for report in seq(raw.get('credit_reports', []), 'credit_reports'):
            bureau = report.get('bureau') if isinstance(report, dict) else None
            if not isinstance(bureau, str) or not bureau_key(bureau):
                continue
            key = bureau_key(bureau)
            inn = report.get('subject_inn')
            if inn != borrower_inn:
                if key == OKB:
                    wrong_okb_subject = True
                continue
            try:
                obj(report, {'bureau', 'subject_inn', 'issued_on', 'status', 'sources'}, 'credit_report')
                issued = day(report.get('issued_on'), 'credit_report.issued_on')
                links(report.get('sources'), 'credit_report.sources')
                if report.get('status') not in ('history', 'no_history'):
                    raise ValueError('credit_report.status: нужен history или подтверждённый no_history')
            except ValueError:
                if key == OKB:
                    raise
                continue
            if key in seen_bureaus:
                if key == OKB:
                    raise ValueError('credit_report.bureau: укажите один актуальный отчёт ОКБ по заёмщику')
                reports.pop(key, None)
                continue
            seen_bureaus.add(key)
            age = (today - issued).days
            if key == OKB:
                okb = report
                okb_issued = issued
                if age > 30:
                    issue('blockers', 'credit_report_stale', 'Обновите отчёт ОКБ. Ему больше 30 календарных дней.',
                          bureau=OKB, age_days=age)
            if age <= 30:
                reports[key] = report
        if okb is None:
            if wrong_okb_subject:
                issue('blockers', 'credit_report_subject', 'Сверьте ИНН заёмщика с актуальным отчётом ОКБ.', bureau=OKB)
            else:
                issue('blockers', 'credit_report_missing', 'Получите актуальный отчёт ОКБ по заёмщику.', bureau=OKB)
        changes = obj(raw.get('changes_review', {}), {'reviewed_on', 'sources', 'changes'}, 'changes_review')
        if not changes:
            issue('blockers', 'changes_unreviewed', 'Проверьте существенные изменения после даты отчёта ОКБ.')
        else:
            reviewed = day(changes.get('reviewed_on'), 'changes_review.reviewed_on')
            links(changes.get('sources'), 'changes_review.sources')
            if reviewed != today:
                issue('blockers', 'changes_review_outdated', 'Проверка последующих изменений не доведена до даты анализа.')
            for change in seq(changes.get('changes'), 'changes_review.changes'):
                obj(change, {'date', 'description', 'sources'}, 'material_change')
                changed = day(change.get('date'), 'material_change.date')
                links(change.get('sources'), 'material_change.sources')
                if not isinstance(change.get('description'), str) or not change['description'].strip():
                    raise ValueError('material_change.description: опишите изменение')
                if okb_issued is not None and okb_issued < changed:
                    issue('blockers', 'credit_update_required', 'Обновите отчёт ОКБ с учётом существенного изменения.',
                          change=change)
        result['credit'] = {'okb_report': okb, 'reports': list(reports.values()), 'changes_review': changes,
                            'documented_no_history': bool(okb and not result['blockers'] and okb['status'] == 'no_history')}

        bank = obj(raw.get('bank', {}), {'all_accounts_confirmed', 'sources', 'accounts'}, 'bank')
        if not bank:
            issue('blockers', 'bank_missing', 'Не получены обязательные банковские выписки.')
        else:
            links(bank.get('sources'), 'bank.sources')
            if type(bank.get('all_accounts_confirmed')) is not bool:
                raise ValueError('bank.all_accounts_confirmed: нужен логический признак')
            if not bank['all_accounts_confirmed']:
                issue('limitations', 'account_scope_incomplete', 'Полнота состава счетов не подтверждена.')
            first = today.replace(day=1)
            target_start = first.replace(year=first.year-1)
            target_end = first-timedelta(days=1)
            result['bank_target'] = {'start': target_start.isoformat(), 'end': target_end.isoformat(), 'latest_operations_to': today.isoformat(), 'all_accounts_confirmed': bank['all_accounts_confirmed'], 'sources': bank['sources']}
            accounts = seq(bank.get('accounts'), 'bank.accounts'); seen=set(); any_period=False
            for account in accounts:
                obj(account, {'account', 'opened_on', 'closed_on', 'periods'}, 'bank.account')
                number=account.get('account')
                if not isinstance(number, str) or not number.strip() or number in seen:
                    raise ValueError('bank.account: нужен уникальный идентификатор счёта')
                seen.add(number)
                for bound in ('opened_on', 'closed_on'):
                    if account.get(bound) is not None:
                        label = 'account.' + bound
                        descriptor = obj(account[bound], {'date', 'sources'}, label)
                        day(descriptor.get('date'), label + '.date')
                        links(descriptor.get('sources'), label + '.sources')
                opened, closed = _account_bounds(account)
                if opened is not None and closed is not None and opened > closed:
                    raise ValueError('bank.account: дата закрытия раньше даты открытия')
                periods = seq(account.get('periods'), 'account.periods')
                for period in periods:
                    obj(period, {'start', 'end', 'sources'}, 'account.period')
                    start = day(period.get('start'), 'period.start')
                    end = day(period.get('end'), 'period.end')
                    links(period.get('sources'), 'period.sources')
                    if start > end:
                        raise ValueError('period: начало позже конца')
                    if _required_period(start, end, opened, closed) is None:
                        raise ValueError('account.period: выписка целиком за пределами срока существования счёта')
                    any_period = True
                required = _required_period(target_start, today, opened, closed)
                missing = _statement_gaps(required, periods)
                if missing:
                    issue('limitations', 'bank_period_incomplete', 'Банковский период неполон; расчёты ограничены фактическим охватом.', account=number, missing_periods=missing)
                result['bank_accounts'].append({
                    'account': number, 'periods': periods, 'missing_periods': missing,
                    'opened_on': account.get('opened_on'), 'closed_on': account.get('closed_on'),
                    'required_period': _describe_period(*required) if required else None,
                    'twelve_full_months_complete': not any(date.fromisoformat(p['start']) <= target_end for p in missing),
                    'latest_operations_complete': not any(date.fromisoformat(p['end']) >= first for p in missing),
                })
            if not accounts or not any_period:issue('blockers', 'bank_missing', 'Не получены обязательные банковские выписки ни по одному счёту.')

        annual = raw.get('annual_statements', {})
        if case['mode']=='corporate':
            obj(annual, {'last_available_year', 'years'}, 'annual_statements')
            if not annual:
                issue('limitations', 'annual_statements_missing', 'Не передана отчётность за два последних доступных года; зависимые исторические выводы ограничены.')
            else:
                last=annual.get('last_available_year')
                if type(last) is not int or not 1900<=last<today.year:raise ValueError('annual_statements.last_available_year: нужен доступный завершённый год')
                years=seq(annual.get('years'), 'annual_statements.years'); seen=set()
                for row in years:
                    obj(row, {'year', 'sources'}, 'annual_statement')
                    year=row.get('year')
                    if type(year) is not int or not 1900<=year<=last or year in seen:raise ValueError('annual_statement.year: неверный или повторный год')
                    seen.add(year); links(row.get('sources'), 'annual_statement.sources')
                missing=sorted({last,last-1}-seen)
                result['annual_statements']={'last_available_year':last,'years':years,'missing_years':missing}
                if missing:issue('limitations','annual_statements_incomplete','Не получены оба последних доступных года отчётности.',missing_years=missing)
        elif annual:
            raise ValueError('annual_statements: для ip без бухучёта поле не применяется; выберите corporate для ИП с бухучётом')
    result['can_analyze'] = not result['blockers']
    result['complete'] = not result['blockers'] and not result['limitations']
    result['status'] = 'blocked' if result['blockers'] else 'complete' if result['complete'] else 'limited'
    return result


def constrain_bank_coverage(flow, intake, borrower_inn):
    """Keep an input registry's completeness claim within retained document coverage."""
    result = deepcopy(flow)
    start, end = (date.fromisoformat(flow['period'][key]) for key in ('start', 'end'))
    known = {item['account']: item for item in intake['bank_accounts']}
    for account in flow['accounts']:
        if account.get('owner_id') != borrower_inn:
            raise ValueError('cashflow.accounts.owner_id должен совпадать с ИНН выбранного заёмщика: '+str(account.get('account')))
    presented = {item['account'] for item in flow['accounts']}
    undeclared = sorted(presented - set(known))
    bounds = {number: _account_bounds(account) for number, account in known.items()}
    for operation in flow['operations']:
        opened, closed = bounds.get(operation.get('account'), (None, None))
        if opened is not None or closed is not None:
            day = date_value(operation['date'])
            if _required_period(day, day, opened, closed) is None:
                raise ValueError('cashflow: операция за пределами срока существования счёта: ' + operation['id'])

    omitted = []
    accounts = []
    missing_months = set()
    for number, account in sorted(known.items()):
        required = _required_period(start, end, *bounds[number])
        if required is not None and number not in presented:
            omitted.append(number)
        gaps = _statement_gaps(required, account['periods'] if number in presented else [])
        accounts.append({
            'account': number, 'opened_on': deepcopy(account.get('opened_on')),
            'closed_on': deepcopy(account.get('closed_on')),
            'required_period': _describe_period(*required) if required else None,
            'missing_periods': gaps,
        })
        for gap in gaps:
            first, last = (date.fromisoformat(gap[key]) for key in ('start', 'end'))
            for index in range(first.year * 12 + first.month - 1, last.year * 12 + last.month):
                year, month = divmod(index, 12)
                missing_months.add(f'{year:04d}-{month + 1:02d}')

    limitations = []
    if omitted:
        limitations.append({'code': 'cashflow_accounts_omitted', 'accounts': omitted,
                            'message': 'Из расчётного реестра пропущены известные счета; их операции не считаются нулевыми.'})
    if undeclared:
        limitations.append({'code': 'cashflow_accounts_undeclared', 'accounts': undeclared,
                            'message': 'Счета расчётного реестра не сверены с комплектом документов.'})
    result['document_coverage'] = {
        'period': deepcopy(flow['period']),
        'declared_accounts': sorted(known), 'presented_accounts': sorted(presented),
        'omitted_accounts': omitted, 'undeclared_accounts': undeclared,
        'accounts': accounts, 'limitations': limitations,
    }
    scope_known = intake.get('bank_target', {}).get('all_accounts_confirmed', False)
    if missing_months or undeclared or not scope_known:
        old = result['coverage']
        full_unknown = bool(undeclared) or not scope_known or not old['complete'] and 'missing_months' not in old
        result['coverage'] = {'complete': False}
        if not full_unknown:
            result['coverage']['missing_months'] = sorted(missing_months | set(old.get('missing_months', [])))
    return result
