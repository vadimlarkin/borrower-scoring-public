"""Fixed financial-page view assembled from retained public-runner results.

This maps program outputs to evidence-tagged display facts. It does not estimate
missing financial inputs or replace the source calculations with presentation math.
"""
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal
import calendar
import re

VERSION = 'financial-page-1.0'
METRICS = ('resources', 'payments', 'coverage_ratio', 'max_dated_deficit',
           'relative_deficit', 'opening_money', 'forecast_flow')
HISTORY_TOTALS = {
    'business_flow': 'business_flow_before_creditors',
    'creditor_payments': 'creditor_payments',
    'external_receipts': 'external_receipts',
    'borrowed_receipts': 'borrowed_receipts',
    'owner_contributions': 'owner_contributions',
}
HISTORY = (*HISTORY_TOTALS, 'historical_coverage', 'borrowed_share')


def _numeric(value):
    if value is None:return None
    precise=Decimal(str(value));number=float(precise)
    if Decimal(str(number))!=precise:raise ValueError('Число финансовой формы теряет точность')
    return number


def _term_key(key, fact):
    value = fact['value']
    if key == 'amount' and isinstance(value, (int, float)):
        return value, fact.get('unit', '₽')
    if key == 'rate' and isinstance(value, (int, float)):
        return value, fact.get('unit', '% годовых')
    if key == 'term' and isinstance(value, str):
        months = re.fullmatch(r'(\d+)\s+месяц(?:а|ев)?', value.strip(), re.IGNORECASE)
        if months:
            return int(months[1])
    return value, fact.get('unit')


def reconcile_terms(key, left, right):
    from report_schema import missing

    if left == right:
        return left
    if left['status'] == 'missing':
        return right
    if right['status'] == 'missing':
        return left
    if left['status'] == right['status'] == 'confirmed':
        if _term_key(key, left) != _term_key(key, right):
            label = {'amount': 'сумма', 'rate': 'ставка', 'term': 'срок'}[key]
            raise ValueError(f'Условия займа расходятся между обложкой и финансовой формой ({label})')
        if left.get('as_of') == right.get('as_of'):
            return {**left, 'sources': list(dict.fromkeys(left['sources'] + right['sources']))}
        # Keep the source and date paired with the retained observation.
        return max((left, right), key=lambda entry: entry.get('as_of', ''))
    if {left['status'], right['status']} == {'confirmed', 'unverified'}:
        return left if left['status'] == 'confirmed' else right
    return {**missing(), 'status': 'conflicting', 'reason': 'Условия займа требуют сверки',
            'sources': list(dict.fromkeys(left['sources'] + right['sources']))}


def _raw_terms(raw, keys=('rate', 'term')):
    from report_schema import fact

    sections = raw.get('sections', {})
    sources = {source['id']: source for source in raw.get('sources', [])}
    result = {}
    for key in keys:
        entries = [
            fact(sections.get(section, {}).get('fields', {}).get(key), sources, section+'.'+key)
            for section in (('financial',) if key == 'commission' else ('cover', 'financial'))
        ]
        if any(entry['status'] == 'calculated' or 'derivation' in entry for entry in entries):
            raise ValueError('Расчётные условия займа требуют сохранённый график')
        result[key] = reconcile_terms(key, *entries) if len(entries) == 2 else entries[0]
    return result


def ip_load(case, outputs, raw):
    """Reuse the existing month-based IP scenario with checked register inputs."""
    if case['mode'] != 'ip':
        return None
    from financial_debt import ip_scenario

    schedule = outputs.get('loan_schedule')
    if schedule and 'basis' not in schedule['terms']:
        terms = schedule['terms']
        return ip_scenario(outputs['debt_register'], case['assessment_date'], terms['term_months'],
                           terms['terms_sources'], terms['issue_date'])
    term = _raw_terms(raw)['term']
    if term['status'] == 'confirmed':
        months = _term_key('term', term)
        if isinstance(months, int):
            result = ip_scenario(outputs['debt_register'], case['assessment_date'], str(months), ())
            if result is not None:
                result['term_sources'] = term['sources']
                return result
    return None


def _borrower_scores(result, case, intake, source_map, stage_refs):
    from report_schema import fact, normalize_score

    credit = intake['credit']
    reports = credit.get('reports', [])
    no_history_sources = set()
    no_history_reason = 'Отсутствие кредитной истории подтверждено.'
    if credit.get('documented_no_history'):
        if credit.get('okb_report'):
            no_history_sources.update(credit['okb_report']['sources'])
            no_history_reason = 'В отчёте ОКБ подтверждено отсутствие кредитной истории.'
        else:
            # Keep the original source and wording for retained financial results.
            ccki = credit.get('ccki', {})
            no_history_sources.update(ccki['sources'] if ccki.get('no_history') else
                                      (ref for report in reports for ref in report['sources']))
    for person in result.get('persons', []):
        if person.get('name') != case['borrower']['name']:
            continue
        score = fact(person.get('score'), source_map, 'score')
        if score['status'] == 'missing' and no_history_sources:
            for source_id in no_history_sources:
                dates = {report['issued_on'] for report in reports if source_id in report['sources']}
                if len(dates) == 1:
                    source_map[stage_refs[source_id]]['document_date'] = next(iter(dates))
            person['score'] = {**score, 'status': 'not_applicable',
                               'sources': sorted(stage_refs[ref] for ref in no_history_sources),
                               'reason': no_history_reason}
            continue
        if score['status'] == 'confirmed' and not score.get('derivation'):
            accepted_sources = {}
            score_no_history_sources = set()
            for sid in score['sources']:
                matches = [
                    report for report in reports
                    if sid in {stage_refs[ref] for ref in report['sources']}
                    and score.get('as_of', report['issued_on']) == report['issued_on']
                ]
                if len(matches) != 1:
                    continue
                report = matches[0]
                source = source_map[sid]
                source['document_date'] = report['issued_on']
                if report['status'] == 'no_history':
                    score_no_history_sources.add(sid)
                    continue
                source['credit_report'] = {'bureau': report['bureau'], 'person_id': person['id']}
                accepted_sources[sid] = source
            score = normalize_score(score, accepted_sources, person['id'])
            if score['status'] == 'unverified' and no_history_sources:
                score['status'] = 'conflicting'
                score['reason'] = no_history_reason + ' Кредитный отчёт с указанным рейтингом не представлен.'
                score['sources'] = sorted(stage_refs[ref] for ref in no_history_sources)
            elif score['status'] == 'unverified' and score_no_history_sources:
                score['status'] = 'conflicting'
                score['reason'] = 'Указанное БКИ сообщило об отсутствии кредитной истории. Рейтинг по этому отчёту не подтверждён.'
                score['sources'] = sorted(score_no_history_sources)
        else:
            score = normalize_score(score, source_map, person['id'])
        person['score'] = score


def _limit_annual_history(financial, annual, report_year):
    from report_schema import STATEMENTS, missing

    received = {entry['year'] for entry in annual.get('years', [])}
    missing_years = set(annual.get('missing_years', []))
    statements = financial.get('statements', {})
    headers = {key: financial.setdefault(key, [None] * 3) for key in ('periods', 'balance_dates')}
    labels = {
        key: [str(item['value']).strip() if isinstance(item, dict) and item.get('value') is not None else ''
              for item in items]
        for key, items in headers.items()
    }
    limits = []
    # The first two periods are annual in the report contract. The optional
    # current period can carry independently sourced interim data.
    for key, measures in (('periods', STATEMENTS[:3]), ('balance_dates', STATEMENTS[3:])):
        other = 'balance_dates' if key == 'periods' else 'periods'
        for index, label in enumerate(labels[key]):
            entries = [statements[name] for name, _ in measures if name in statements and index < len(statements[name])]
            if not label and not any(isinstance(column[index], dict) and column[index].get('value') is not None
                                     for column in entries):
                continue
            years = {int(year) for year in re.findall(r'(?<!\d)\d{4}(?!\d)', label)}
            if not years and index < len(labels[other]):
                years = {int(year) for year in re.findall(r'(?<!\d)\d{4}(?!\d)', labels[other][index])}
            if index == 2 and years == {report_year}:
                balance_date = labels['balance_dates'][index] if index < len(labels['balance_dates']) else ''
                if key == 'balance_dates' and balance_date and not balance_date.endswith('-12-31'):
                    continue
                annual_label = re.fullmatch(r'(?:за\s+)?\d{4}(?:\s*(?:г\.?|год(?:а)?))?(?:\s*\([^)]*\))?',
                                            label, re.IGNORECASE)
                if key == 'periods' and label and not annual_label and not balance_date.endswith('-12-31'):
                    continue
            if years and years <= received:
                continue
            if years:
                missing_years.update(years - received)
                reason = 'За указанный период годовая отчётность получена не полностью'
            else:
                reason = 'Период не сопоставлен с проверенной годовой отчётностью'
                if not limits:
                    limits.append(reason + '.')
            headers[key][index] = missing(reason)
            for column in entries:
                column[index] = missing(reason)
    if missing_years:
        years = ', '.join(map(str, sorted(missing_years)))
        suffix = 'г.' if len(missing_years) == 1 else 'гг.'
        limits.insert(0, f'Годовая отчётность за {years} {suffix} не получена.')
    elif not annual:
        limits.insert(0, 'Годовая отчётность не получена.')
    return ' '.join(limits) or None


def _apply_contract_receipts(turnover, reviewed, calculated):
    from report_schema import missing

    matched = {row['contract_id']: row for row in reviewed.get('contracts', [])}
    for row in turnover.get('contracts', []):
        for field in ('received', 'balance'):
            supplied = row.get(field)
            if supplied is not None and (not isinstance(supplied, dict) or supplied.get('value') is not None
                                         or supplied.get('status') == 'calculated' or 'derivation' in supplied):
                raise ValueError('Поступления и остаток по договору формируются из документированной сверки')
        verified = matched.get(row.get('contract_id'))
        if verified is None:
            row['received'] = missing('Сопоставление поступлений с договором не представлено')
            row['balance'] = missing('Остаток по договору не рассчитан')
            continue
        for field in ('received', 'balance'):
            row[field] = {**calculated(verified[field]), 'as_of': verified['period']['end']}
        row['balance']['sources'] = sorted(set(row['balance']['sources']) | set(verified['balance_amount_sources']))


def prepare(case, outputs, raw):
    """Create the same review block for standalone and full reports."""
    if not {'financial_intake','historical_cashflow','obligation_calendar','coverage'} <= set(outputs):
        raise ValueError('Финансовая форма требует financial_intake, historical_cashflow, obligation_calendar и coverage')
    coverage=outputs['coverage'];history=outputs['historical_cashflow']
    if raw.get('mode') not in {'financial','full'}:raise ValueError('financial_report: режим financial или full')
    if raw.get('subject')!=case['borrower']['name'] or raw.get('as_of')!=case['assessment_date']:
        raise ValueError('financial_report: заёмщик или дата отличаются от CASE')
    if raw.get('demo',False)!=case.get('fictional',False):raise ValueError('financial_report: условность данных отличается от CASE')
    for person in raw.get('persons',[]):
        roles={r.casefold().replace('ё','е') for r in person.get('roles',[]) if isinstance(r,str)}
        if roles & {'borrower','заемщик'} or person.get('name')==case['borrower']['name']:
            if person.get('name')!=case['borrower']['name']:raise ValueError('financial_report: карточка заёмщика относится к другому лицу')
            identifier=person.get('identifier') or {}
            if identifier.get('status') in {'confirmed','calculated'} and str(identifier.get('value'))!=case['borrower']['inn']:
                raise ValueError('financial_report: подтверждённый идентификатор заёмщика расходится с CASE')
    if coverage['borrower_id']!=case['borrower']['inn'] or history['borrower_id']!=case['borrower']['inn']:
        raise ValueError('Финансовые этапы относятся к другому заёмщику')
    result=deepcopy(raw)
    if result.pop('financial_receipt', None) is not None:
        raise ValueError('Расчётная финансовая форма требует исходный вход, передайте сохранённый отчёт в renderer')
    result.pop('financial_compatibility', None)
    sources=result.setdefault('sources',[])
    for person in result.get('persons',[]):
        if person.get('name')==case['borrower']['name']:
            person['kind']='ip' if len(case['borrower']['inn'])==12 else 'legal'
    by_id={s['id']:s for s in sources};mapping={}
    # A separate namespace preserves unrelated evidence in the complete report.
    financial_sources=deepcopy(coverage['sources'])
    for source in (outputs['financial_intake']['sources'] + outputs.get('loan_schedule',{}).get('sources',[])):
        existing=next((s for s in financial_sources if s['id']==source['id']),None)
        if existing is not None and existing!=source:raise ValueError('Различающееся происхождение source ID '+source['id'])
        if existing is None:financial_sources.append(deepcopy(source))
    for source in financial_sources:
        sid='FIN-'+source['id'];mapping[source['id']]=sid
        locator=source['file']+' / '+source['locator']
        entry={'id':sid,'title':'Финансовые материалы: '+source['id'],
               'document_date':None,'obtained_at':None,'checked_at':None,
               'locator':locator}
        if sid in by_id and by_id[sid]!=entry:raise ValueError('Различающееся происхождение финансового источника '+sid)
        if sid not in by_id:sources.append(entry);by_id[sid]=entry
    def refs(ids):
        if any(s not in mapping for s in ids):raise ValueError('Не сохранён источник финансового показателя')
        return sorted({mapping[s] for s in ids})
    _borrower_scores(result, case, outputs['financial_intake'], by_id, mapping)
    def calculated(metric, unit='₽'):
        full=metric.get('value');scenario=metric.get('scenario_value')
        value=full if full is not None else scenario
        reason=metric.get('reason') or ('Полный показатель не установлен' if value is None else None)
        if value is None:
            return {'status':'not_applicable' if reason=='zero_denominator' else 'missing','value':None,'sources':refs(metric.get('sources',[])),
                    'reason':str(reason),'conservative':bool(metric.get('conservative',False))}
        return {'status':'calculated','value':_numeric(value),'sources':refs(metric.get('sources',[])),
                'unit':unit,'derivation':metric.get('formula') or 'Результат сохранённого программного этапа',
                'conservative':bool(metric.get('conservative',False)),
                **({'scenario_only': True, 'reason': str(reason or 'Полный охват не установлен')} if full is None else {})}
    metrics={key:calculated(coverage[key], '%' if key=='relative_deficit' else 'раз' if key=='coverage_ratio' else '₽')
             for key in ('resources','payments','coverage_ratio','max_dated_deficit','relative_deficit')}
    intake = outputs['financial_intake']
    credit_limitations = [
        item['message'] for item in intake['blockers']
        if item['code'].startswith(('credit_', 'changes_', 'document_review_'))
    ]
    calendar_result = outputs['obligation_calendar']
    register_review = calendar_result.get('active_obligations_review') or {}
    independently_complete = calendar_result['complete'] and register_review.get('scope_complete')
    credit_scope_missing = bool(credit_limitations) and not independently_complete
    payment_basis = None
    if not calendar_result['complete'] or credit_scope_missing:
        documented = [event for event in calendar_result['events']
                      if event['date_basis'] == 'documented_payment_date']
        known = sum((Decimal(event['amount']) for event in documented), Decimal(0))
        scenario_payments = calculated({**coverage['payments'], 'value': None})
        scenario_ratio = calculated({**coverage['coverage_ratio'], 'value': None}, 'раз')
        payment_basis = {
            'documented': calculated({
                'value': known if documented else None,
                'sources': {ref for event in documented for ref in event['sources']},
                'formula': 'Сумма платежей с подтверждённой датой в пределах горизонта',
            }),
            'contract_count': len({event['contract_id'] for event in documented}),
        }
        if any(event['date_basis'] == 'scenario_assumption' for event in calendar_result['events']):
            payment_basis['scenario'] = scenario_payments
            payment_basis['scenario_coverage'] = scenario_ratio
        for key in ('payments', 'coverage_ratio'):
            metrics[key] = calculated({**coverage[key], 'value': None, 'scenario_value': None,
                                       'reason': 'Полный охват обязательств не установлен'},
                                      'раз' if key == 'coverage_ratio' else '₽')
        if credit_scope_missing:
            for key in ('max_dated_deficit', 'relative_deficit'):
                metrics[key] = calculated({**coverage[key], 'value': None},
                                          '%' if key == 'relative_deficit' else '₽')
    metrics['opening_money']=calculated(coverage['opening']['available_for_legacy'])
    forecast_total=coverage['trend']['last_six_month_total']
    metrics['forecast_flow']=calculated(forecast_total)
    windows={}
    for label in ('6m','12m'):
        w=history['windows'][label];totals=w['totals']
        windows[label]={'period':deepcopy(w['period']),'complete':w['complete'],
            'fields': {dest: calculated(totals[src]) for dest, src in HISTORY_TOTALS.items()}}
        if case['mode'] == 'ip' and not w['complete']:
            known_subtotals = {}
            for dest, src in HISTORY_TOTALS.items():
                total = totals[src]
                if total['value'] is None and total.get('terms') and total.get('known_subtotal') is not None:
                    known_subtotals[dest] = calculated({
                        'value': total['known_subtotal'],
                        'sources': total['sources'],
                        'formula': 'Сумма по сверенным операциям при неполном охвате периода',
                    })
            if known_subtotals:
                windows[label]['known_subtotals'] = known_subtotals
        for key,src in (('historical_coverage','historical_coverage'),('borrowed_share','borrowed_share')):
            windows[label]['fields'][key]=calculated(w[src], '%' if key=='borrowed_share' else 'раз')
    financial = result.setdefault('sections', {}).setdefault('financial', {})
    if financial.get('review') is not None:
        raise ValueError('Финансовые агрегаты формируются из сохранённых расчётов')
    for column in financial.get('statements', {}).values():
        if any(isinstance(item, dict) and (item.get('status') == 'calculated' or 'derivation' in item)
               for item in column):
            raise ValueError('Готовый расчёт из ОСВ или отчётности требует первичные строки statement_facts')
    pair = financial.get('ratios', {}).get('debt_equity', {})
    before = pair.get('before')
    if ('verified_calculations' in financial or 'debt_equity' in outputs and before is not None
            and (not isinstance(before, dict) or before.get('status') != 'missing'
                 or before.get('value') is not None or 'derivation' in before)):
        raise ValueError('Коэффициент долг / капитал до займа задаётся исходными фактами для скрипта')
    # The archived figures belong to the compatibility form. The new page
    # draws amounts from its replayed history, calendar and separate receipts.
    for archived_group in ('cashflow', 'current_debt', 'ratios'):
        financial.pop(archived_group, None)
    if 'statement_facts' in outputs:
        from statement_facts import apply

        apply(financial, outputs['statement_facts'], refs, _numeric)
    annual_limitation = None
    if case['mode'] == 'corporate':
        annual_limitation = _limit_annual_history(financial, intake['annual_statements'],
                                                  date.fromisoformat(case['assessment_date']).year)
    intake_limits = [x['message'] for x in intake['blockers'] + intake['limitations']
                     if x['code'] not in {'annual_statements_missing', 'annual_statements_incomplete'}]
    limits = [x['reason'] for x in coverage['limitations']] + intake_limits
    actionable_limits = [x['reason'] for x in coverage['limitations'] if x['code'] != 'calendar_full_total_unknown']
    actionable_limits.extend(intake_limits)
    if annual_limitation:
        limits.append(annual_limitation)
    primary_refs=set()
    def collect(value):
        if isinstance(value,dict):
            if 'status' in value:primary_refs.update(value.get('sources',[]))
            for item in value.values():collect(item)
        elif isinstance(value,list):
            for item in value:collect(item)
    if case['mode'] == 'corporate':
        for key in ('periods', 'balance_dates', 'statements'):
            collect(financial.get(key))
    for person in result.get('persons',[]):collect(person.get('score',{}))
    review={'schema_version':VERSION,'borrower':deepcopy(case['borrower']),'accounting_mode':case['mode'],
            'assessment_date':case['assessment_date'],'fictional':case.get('fictional',False),'horizon':deepcopy(coverage['horizon']),
            'complete':coverage['complete'] and intake['complete'] and annual_limitation is None,'scenario_complete':coverage['scenario_complete'],
            'metrics':metrics,'history':windows,'maximum_date':coverage['max_dated_deficit']['date'],
            'maximum_month_index':coverage['max_dated_deficit']['month_index'],
            'limitations':list(dict.fromkeys(limits)),'assumptions':deepcopy(coverage['assumptions']),
            'sources':sorted(set(mapping.values())|primary_refs),'details':['stages/historical_cashflow.json','stages/debt_register.json',
                'stages/obligation_calendar.json','stages/coverage.json']}
    if payment_basis:
        review['payment_basis'] = payment_basis
    if case.get('informational_pdf'):
        review['credit_limitations'] = credit_limitations
    budget_flow = coverage.get('borrower_budget', {}).get('operating_flow')
    if budget_flow and budget_flow['period']:
        review['borrower_budget'] = {'period': deepcopy(budget_flow['period']), 'flow': calculated(budget_flow)}
    debt = outputs['debt_register']
    balance = debt['totals']['total']
    balance_sources = sorted(set(balance.get('sources', [])) | {ref for entry in balance['entries'] for ref in entry['sources']})
    review['debt_balance'] = {
        'period': deepcopy(debt['record_period']),
        'total': calculated({'value': balance['value'], 'sources': balance_sources,
                             'formula': 'Сумма последних принятых остатков действующих обязательств'}),
        'known_subtotal': calculated({'value': balance['known_subtotal'] if balance['value'] is None else None,
                                      'sources': balance_sources,
                                      'formula': 'Сумма известных остатков по принятым записям'}),
    }
    schedule = outputs.get('loan_schedule')
    if schedule:
        terms = schedule['terms']
        schedule_basis = terms.get('basis', {})
        fee_window = schedule['first_12_months']
        prefix = 'Расходы за первые 12 месяцев займа, '
        review['loan_schedule'] = {
            'issue_date': terms['issue_date'],
            'last_principal_date': next(row['date'] for row in reversed(schedule['schedule']) if Decimal(row['principal']) > 0),
            'period_end': fee_window['end'],
            'interest_accrued': calculated({'value': fee_window['interest_accrued'], 'sources': terms['terms_sources'],
                                            'formula': prefix+'проценты по дневной базе и договорному округлению'}),
            'fees': calculated({'value': fee_window['fees'], 'sources': terms['terms_sources'],
                                'formula': prefix+'комиссии по денежному окну и договорному округлению'}),
            'scenario_assumptions': deepcopy(schedule_basis.get('assumptions', [])),
        }
        review['details'].append('stages/loan_schedule.json')
    ip = outputs.get('ip_credit_load')
    if ip:
        label = 'Расчётный сценарий на срок займа по принятым записям реестра'
        metric = calculated({'value': None, 'scenario_value': ip['total_rub'], 'sources': ip['sources'],
                             'reason': 'Известная часть расчётного сценария' if ip['status'] == 'partial' else label,
                             'formula': 'Сумма расчётных платежей по месяцам срока займа'})
        metric['sources'] = sorted(set(metric['sources']) | set(ip.get('term_sources', [])))
        review['ip_load'] = {'period': deepcopy(ip['period']), 'start_basis': ip['start_basis'], 'status': ip['status'],
                             'payments': metric}
        review['details'].append('stages/ip_credit_load.json')
    if 'statement_facts' in outputs:
        review['details'].append('stages/statement_facts.json')
    if annual_limitation:
        review['annual_history_limitation'] = annual_limitation
    if actionable_limits:
        review['display_limitation'] = actionable_limits[0]
    if 'debt_equity' in outputs:
        from verified_calculation import RULE, report_fact

        receipt = outputs['debt_equity']
        financial['verified_calculations'] = {RULE: receipt}
        financial.setdefault('ratios', {}).setdefault('debt_equity', {})['before'] = report_fact(receipt)
        review['details'].append('stages/debt_equity.json')
    financial['review']=review;financial['kind']='ip' if case['mode']=='ip' else 'company'
    # The appendix uses the same complete-month operations as the historical review.
    series = history['turnover']
    turnover = result['sections'].setdefault('turnover', {})
    turnover['monthly'] = [
        {'month': {'status': 'confirmed', 'value': row['month'], 'sources': refs(row['receipts']['sources'])},
         'receipts': calculated(row['receipts']),
         'principal_paid': calculated(row['principal_paid']),
         'interest_paid': calculated(row['interest_paid'])}
        for row in series['months']
    ]
    turnover['monthly_complete'] = series['receipts_complete']
    turnover['receipts_average'] = calculated(series['average_receipts'])
    period = history['windows']['12m']['period']
    turnover.setdefault('fields', {})['period'] = {
        'status': 'confirmed', 'value': period['start'] + ' — ' + period['end'],
        'sources': refs(sorted({source for month in series['months'] for source in month['receipts']['sources']})),
    }
    contract_review = outputs.get('contract_receipts')
    _apply_contract_receipts(turnover, contract_review or {}, calculated)
    if contract_review is not None:
        review['details'].append('stages/contract_receipts.json')
    # Legacy IP rendering is a compatibility path, never the new page's payload.
    financial.pop('ip_input',None)
    loan=coverage['proposed_loan'];loan_fact={'status':'missing','value':None,'sources':[],
        'reason':'Сумма рассматриваемого займа не установлена'} if loan['amount'] is None else {
        'status':'confirmed','value':_numeric(loan['amount']),'unit':'₽','sources':refs(loan['sources'])}
    if schedule and 'basis' not in schedule['terms'] and loan['amount'] is None:
        terms = schedule['terms']
        loan_fact = {'status': 'confirmed', 'value': _numeric(terms['amount']), 'unit': '₽',
                     'sources': refs(terms['terms_sources'])}
    cover_fields = result['sections'].setdefault('cover', {}).setdefault('fields', {})
    financial_fields = financial.setdefault('fields', {})
    canonical = {}
    if 'commission' in financial_fields:
        canonical.update(_raw_terms(raw, ('commission',)))
    if case.get('informational_pdf') and loan_fact['status'] == 'missing':
        canonical.update(_raw_terms(raw, ('amount',)))
    else:
        canonical['amount'] = loan_fact
    if schedule and 'basis' not in schedule['terms']:
        terms = schedule['terms']
        termrefs = refs(terms['terms_sources'])
        canonical.update({
            'rate': {'status': 'confirmed', 'value': _numeric(terms['rate']['value']),
                     'unit': '% годовых', 'sources': termrefs},
            'term': {'status': 'confirmed', 'value': str(terms['term_months'])+' месяцев',
                     'sources': termrefs},
        })
    else:
        canonical.update(_raw_terms(raw))
    financial_fields.update(deepcopy(canonical))
    cover_fields.update(deepcopy({key: canonical[key] for key in ('amount', 'rate', 'term')}))
    review['sources'] = sorted(set(review['sources']) | {
        ref for entry in canonical.values() for ref in entry['sources']
    })
    result['generated_at']=datetime.now(timezone.utc).isoformat()
    result.setdefault('report_notes',[]).append('Подробные расчёты и ограничения сохранены в материалах проверки.')
    return result


def normalize_review(raw, sources, report, fact, error):
    allowed={'schema_version','borrower','accounting_mode','assessment_date','horizon','complete','scenario_complete',
             'metrics','history','maximum_date','fictional','limitations','assumptions','sources','details'}
    optional = {'maximum_month_index', 'annual_history_limitation', 'display_limitation', 'borrower_budget',
                'debt_balance', 'loan_schedule', 'ip_load', 'payment_basis', 'credit_limitations'}
    if not isinstance(raw,dict) or set(raw)-optional!=allowed or raw['schema_version']!=VERSION:
        raise error('financial.review: неверная схема фиксированной формы')
    out=deepcopy(raw);borrower=raw['borrower']
    if not isinstance(borrower,dict) or set(borrower)!={'name','inn'} or borrower['name']!=report['subject']:
        raise error('financial.review: другой заёмщик')
    if not isinstance(borrower['inn'],str) or not borrower['inn'].isascii() or not borrower['inn'].isdigit() or len(borrower['inn']) not in {10,12}:
        raise error('financial.review.borrower.inn: требуется ИНН')
    for person in report.get('persons',[]):
        if {r.casefold().replace('ё','е') for r in person.get('roles',[]) if isinstance(r,str)} & {'borrower','заемщик'} or person.get('name')==borrower['name']:
            identifier=person.get('identifier') or {}
            if person.get('name')!=borrower['name'] or (identifier.get('status') in {'confirmed','calculated'} and str(identifier.get('value'))!=borrower['inn']):
                raise error('financial.review: карточка относится к другому заёмщику')
    if raw['accounting_mode'] not in {'corporate','ip'} or raw['assessment_date']!=report['as_of']:
        raise error('financial.review: неверные дата или порядок учёта')
    start=date.fromisoformat(report['as_of']);index=start.year*12+start.month-1+6;y,m=divmod(index,12)
    end=date(y,m+1,min(start.day,calendar.monthrange(y,m+1)[1])).isoformat()
    if raw['horizon']!={'start':report['as_of'],'end_exclusive':end,'months':6,'boundary_rule':'monthly_anniversary_end_exclusive'}:
        raise error('financial.review: требуется шестимесячный горизонт')
    if type(raw['fictional']) is not bool or raw['fictional']!=report.get('demo',False):raise error('financial.review: другая условность данных')
    if any(type(raw[key]) is not bool for key in ('complete','scenario_complete')) or raw['complete'] and not raw['scenario_complete']:
        raise error('financial.review: неверная полнота')
    if 'annual_history_limitation' in raw and (
        raw['accounting_mode'] != 'corporate' or raw['complete']
        or not isinstance(raw['annual_history_limitation'], str) or not raw['annual_history_limitation'].strip()
    ):
        raise error('financial.review: неверное ограничение годовой отчётности')
    for key in ('limitations','assumptions','sources','details'):
        if not isinstance(raw[key],list) or any(not isinstance(x,str) or not x.strip() for x in raw[key]):raise error('financial.review.'+key+': нужны строки')
    if 'display_limitation' in raw and raw['display_limitation'] not in raw['limitations']:
        raise error('financial.review: ограничение на странице отсутствует в материалах проверки')
    if any(ref not in sources for ref in raw['sources']):raise error('financial.review: неизвестный источник')
    if raw['maximum_date'] is not None and not report['as_of']<=raw['maximum_date']<end:
        raise error('financial.review: дата максимума вне горизонта')
    at = raw['maximum_date']
    month_index = None
    if at is not None:
        stamped = date.fromisoformat(at)
        elapsed = (stamped.year-start.year)*12 + stamped.month-start.month
        boundary_day = min(start.day, calendar.monthrange(stamped.year, stamped.month)[1])
        month_index = elapsed + (stamped.day >= boundary_day)
    if 'maximum_month_index' in raw and (
        raw['maximum_month_index'] != month_index or (at is not None and type(raw['maximum_month_index']) is not int)
    ):
        raise error('financial.review: месяц максимума расходится с датой')
    out['maximum_month_index'] = month_index
    def facts(group,keys,where):
        if not isinstance(group,dict) or set(group)!=set(keys):raise error(where+': неверный состав')
        result={k:fact(v,sources,where+'.'+k) for k,v in group.items()}
        for v in result.values():
            if v['value'] is not None and (isinstance(v['value'],bool) or not isinstance(v['value'],(int,float))):raise error(where+': требуется число')
        return result
    out['metrics']=facts(raw['metrics'],METRICS,'financial.review.metrics')
    aggregates = list(out['metrics'].values())
    if not isinstance(raw['history'],dict) or set(raw['history'])!={'6m','12m'}:raise error('financial.review.history: нужны 6m/12m')
    for label,w in raw['history'].items():
        required = {'period', 'complete', 'fields'}
        if (not isinstance(w, dict) or not required <= set(w) <= required | {'known_subtotals'}
                or type(w['complete']) is not bool):
            raise error('financial.review.history: неверное окно')
        period=w['period']
        if not isinstance(period,dict) or set(period)!={'start','end'}:raise error('financial.review.history: неверный период')
        first,last=(date.fromisoformat(period[k]) for k in ('start','end'))
        if first>last or last>=start:raise error('financial.review.history: неверные даты')
        window = out['history'][label]
        where = 'financial.review.history.' + label
        window['fields'] = facts(w['fields'], HISTORY, where)
        aggregates.extend(window['fields'].values())
        if 'known_subtotals' in w:
            partial = w['known_subtotals']
            if (raw['accounting_mode'] != 'ip' or w['complete'] or not isinstance(partial, dict)
                    or not partial or not set(partial) <= HISTORY_TOTALS.keys()):
                raise error(where + ': неверный состав известных сумм')
            partial = facts(partial, partial.keys(), where + '.known_subtotals')
            if any(v['value'] is None or v.get('scenario_only') or window['fields'][k]['value'] is not None
                   for k, v in partial.items()):
                raise error(where + ': известная часть не заменяет полный показатель или сценарий')
            window['known_subtotals'] = partial
            aggregates.extend(partial.values())
    if 'payment_basis' in raw:
        block = raw['payment_basis']
        location = 'financial.review.payment_basis'
        required = {'documented', 'contract_count'}
        scenarios = {'scenario', 'scenario_coverage'}
        if not isinstance(block, dict) or set(block) not in (required, required | scenarios):
            raise error(location + ': неверный состав')
        count = block['contract_count']
        amounts = facts({key: value for key, value in block.items() if key != 'contract_count'},
                        set(block) - {'contract_count'}, location)
        documented = amounts['documented']
        if (type(count) is not int or count < 0 or bool(count) != (documented['value'] is not None)
                or documented.get('scenario_only') or any(
                    amounts[key]['value'] is not None and not amounts[key].get('scenario_only')
                    for key in amounts.keys() & scenarios)
                or any(out['metrics'][key]['value'] is not None for key in ('payments', 'coverage_ratio'))):
            raise error(location + ': раздельные итоги нужны при неизвестном полном охвате')
        out['payment_basis'].update(amounts)
        aggregates.extend(amounts.values())
    if 'credit_limitations' in raw and (
        not isinstance(raw['credit_limitations'], list)
        or any(not isinstance(item, str) or item not in raw['limitations'] for item in raw['credit_limitations'])
    ):
        raise error('financial.review.credit_limitations: нужны сохранённые ограничения')
    if 'borrower_budget' in raw:
        budget = raw['borrower_budget']
        if not isinstance(budget, dict) or set(budget) != {'period', 'flow'}:
            raise error('financial.review.borrower_budget: требуется период и денежный поток')
        period = budget['period']
        if not isinstance(period, dict) or set(period) != {'start', 'end'}:
            raise error('financial.review.borrower_budget: неверный период')
        from report_schema import stamp

        first, last = (stamp(period[key], 'financial.review.borrower_budget.'+key) for key in ('start', 'end'))
        if not raw['horizon']['start'] <= first <= last < end:
            raise error('financial.review.borrower_budget: даты вне горизонта покрытия')
        budget_flow = facts({'flow': budget['flow']}, ('flow',), 'financial.review.borrower_budget')['flow']
        out['borrower_budget']['flow'] = budget_flow
        aggregates.append(budget_flow)
    from report_schema import stamp

    if 'debt_balance' in raw:
        block = raw['debt_balance']
        if not isinstance(block, dict) or set(block) != {'period', 'total', 'known_subtotal'}:
            raise error('financial.review.debt_balance: неверный состав')
        period = block['period']
        if period is not None:
            if not isinstance(period, dict) or set(period) != {'start', 'end'}:
                raise error('financial.review.debt_balance: неверный период')
            dates = [stamp(period[k], 'financial.review.debt_balance.'+k) for k in ('start', 'end')]
            if not dates[0] <= dates[1] <= report['as_of']:
                raise error('financial.review.debt_balance: даты после проверки')
        values = facts({k: block[k] for k in ('total', 'known_subtotal')}, ('total', 'known_subtotal'),
                       'financial.review.debt_balance')
        if all(entry['value'] is not None for entry in values.values()):
            raise error('financial.review.debt_balance: укажите общий итог либо известную часть')
        out['debt_balance'].update(values)
        aggregates.extend(values.values())
    if 'loan_schedule' in raw:
        block = raw['loan_schedule']
        names = {'issue_date', 'last_principal_date', 'period_end', 'interest_accrued', 'fees', 'scenario_assumptions'}
        if not isinstance(block, dict) or set(block) != names:
            raise error('financial.review.loan_schedule: неверный состав')
        issue, maturity, anniversary = [stamp(block[k], 'financial.review.loan_schedule.'+k)
                                       for k in ('issue_date', 'last_principal_date', 'period_end')]
        if not report['as_of'] <= issue <= maturity or anniversary <= issue:
            raise error('financial.review.loan_schedule: неверные даты')
        if not isinstance(block['scenario_assumptions'], list) or any(
            not isinstance(item, str) or not item.strip() for item in block['scenario_assumptions']
        ):
            raise error('financial.review.loan_schedule: неверные допущения')
        values = facts({k: block[k] for k in ('interest_accrued', 'fees')}, ('interest_accrued', 'fees'),
                       'financial.review.loan_schedule')
        out['loan_schedule'].update(values)
        aggregates.extend(values.values())
    if 'ip_load' in raw:
        block = raw['ip_load']
        if (raw['accounting_mode'] != 'ip' or not isinstance(block, dict)
                or set(block) != {'period', 'start_basis', 'status', 'payments'}
                or block['start_basis'] not in {'planned_disbursement', 'assessment_month'}
                or block['status'] not in {'calculated', 'partial', 'missing'}):
            raise error('financial.review.ip_load: неверный состав сценария')
        period = block['period']
        if not isinstance(period, dict) or set(period) != {'start_month', 'end_month'}:
            raise error('financial.review.ip_load: неверный период')
        first, last = (stamp(str(period[k])+'-01', 'financial.review.ip_load.'+k)
                       for k in ('start_month', 'end_month'))
        if not report['as_of'][:7]+'-01' <= first <= last:
            raise error('financial.review.ip_load: неверные месяцы срока')
        value = facts({'payments': block['payments']}, ('payments',), 'financial.review.ip_load')['payments']
        if (value['value'] is None) != (block['status'] == 'missing') or value['value'] is not None and not value.get('scenario_only'):
            raise error('financial.review.ip_load: требуется отдельный расчётный сценарий')
        out['ip_load']['payments'] = value
        aggregates.append(value)
    # Calculated fields cannot be relabelled as primary facts to remove the legend.
    for v in aggregates:
        if v['value'] is not None and v['status']!='calculated':raise error('Финансовый агрегат должен сохранять расчётную отметку')
    return out
