"""Sum only explicitly matched, reviewed customer operations by contract."""

from datetime import date
from decimal import Decimal

from check_cashflow import amount, money


VERSION = 'contract-receipts-1.0'
RECEIPTS_FORMULA = 'Поступления покупателей за вычетом возвратов по сопоставленным операциям'
BALANCE_FORMULA = 'Согласованная сумма договора за вычетом поступлений с учётом возвратов'


def _record(value, required, optional, label):
    if not isinstance(value, dict) or not required <= value.keys() <= required | optional:
        raise ValueError(label + ': неверный состав полей')
    return value


def _refs(value, known):
    if (not isinstance(value, list) or not value or any(not isinstance(ref, str) or ref not in known for ref in value)
            or len(set(value)) != len(value)):
        raise ValueError('Нужны уникальные источники сверки договора из CASE')
    return sorted(value)


def _period(value, assessment):
    period = _record(value, {'start', 'end'}, set(), 'Период сверки договора')
    try:
        start, end = (date.fromisoformat(period[key]) for key in ('start', 'end'))
    except (TypeError, ValueError) as error:
        raise ValueError('Период сверки договора задаётся датами YYYY-MM-DD') from error
    if [start.isoformat(), end.isoformat()] != [period['start'], period['end']] or not start <= end <= assessment:
        raise ValueError('Период сверки договора вне даты анализа')
    return period


def _coverage_reason(config, period, history, cashflow):
    start, end = period['start'], period['end']
    recorded = cashflow['period']
    coverage = cashflow['coverage']
    if not config['scope_complete']:
        return 'Полнота сопоставления платежей с договором не подтверждена'
    if (start < recorded['start'] or end > recorded['end'] or not coverage['complete']
            and (not coverage.get('missing_months')
                 or any(start[:7] <= month <= end[:7] for month in coverage['missing_months']))):
        return 'Банковские выписки не покрывают весь период сверки договора'
    if any(start <= row['date'] <= end for row in history['unresolved_operations']):
        return 'В периоде есть операции с неустановленным назначением'
    # The history uses the same outside-account limitation for its windows.
    if any(limit['code'] == 'own_account_outside_statements'
           for limit in history['windows']['12m']['limitations']):
        return 'Охват собственных счетов требует сверки'
    return None


def _metric(value, sources, formula, reason=None):
    return {'value': money(value) if value is not None else None, 'sources': sorted(set(sources)),
            'formula': formula, **({'reason': reason} if reason else {})}


def calculate(raw, report, case, history, cashflow):
    terms = _record(raw, {'schema_version', 'contracts'}, set(), 'contract_receipts')
    if terms['schema_version'] != VERSION or not isinstance(terms['contracts'], list):
        raise ValueError('contract_receipts: неверная версия или список договоров')
    report_rows = report.get('sections', {}).get('turnover', {}).get('contracts', [])
    declared = {row['contract_id']: row for row in report_rows if isinstance(row, dict) and 'contract_id' in row}
    documented = {source['id'] for source in case['sources']}
    operations = {row['operation_id']: row for row in history['classified_operations']}
    assessment = date.fromisoformat(case['assessment_date'])
    seen_contracts, assigned = set(), set()
    results = []
    for entry in terms['contracts']:
        fields = {'contract_id', 'period', 'scope_complete', 'reason', 'sources', 'operation_ids'}
        _record(entry, fields, {'balance_basis'}, 'Сверка договора')
        uid = entry['contract_id']
        if not isinstance(uid, str) or uid not in declared or uid in seen_contracts:
            raise ValueError('Сверка требует уникальный идентификатор строки договора')
        seen_contracts.add(uid)
        period = _period(entry['period'], assessment)
        if type(entry['scope_complete']) is not bool or not isinstance(entry['reason'], str) or not entry['reason'].strip():
            raise ValueError('Нужны признак полноты и основание сопоставления договора')
        review_sources = _refs(entry['sources'], documented)
        basis = entry.get('balance_basis')
        if basis is not None and basis != 'contract_amount_less_receipts':
            raise ValueError('Неподдерживаемое основание расчёта остатка договора')
        if not isinstance(entry['operation_ids'], list):
            raise ValueError('Нужен список идентификаторов банковских операций')
        matched = []
        for operation_id in entry['operation_ids']:
            if not isinstance(operation_id, str) or operation_id not in operations:
                raise ValueError('Операция договора отсутствует в сверенном банковском реестре')
            if operation_id in assigned:
                raise ValueError('Одна операция может учитываться только один раз по договорам: ' + operation_id)
            assigned.add(operation_id)
            row = operations[operation_id]
            if not period['start'] <= row['date'] <= period['end']:
                raise ValueError('Операция вне периода сверки договора: ' + operation_id)
            if row['kind'] not in {'business_receipt', 'customer_refund'}:
                raise ValueError('Операция договора не подтверждена как поступление клиента или возврат: ' + operation_id)
            value = amount(row['credit']) if row['kind'] == 'business_receipt' else -amount(row['debit'])
            matched.append({'operation_id': operation_id, 'date': row['date'], 'kind': row['kind'],
                            'amount': money(value), 'sources': row['sources']})
        subtotal = sum((Decimal(row['amount']) for row in matched), Decimal(0))
        refs = {*review_sources, *(ref for row in matched for ref in row['sources'])}
        limited = _coverage_reason(entry, period, history, cashflow)
        receipts = _metric(None if limited else subtotal, refs, RECEIPTS_FORMULA, limited)
        balance, balance_refs = _balance(declared[uid], basis, period, assessment, receipts, refs)
        results.append({'contract_id': uid, 'period': period, 'review_sources': review_sources,
                        'reason': entry['reason'], 'complete': not limited, 'operations': matched,
                        'known_subtotal': money(subtotal) if matched or not limited else None,
                        'received': receipts, 'balance': balance, 'balance_amount_sources': balance_refs})
    return {'schema_version': VERSION, 'contracts': results}


def _balance(row, basis, period, assessment, receipts, sources):
    if basis is None:
        return _metric(None, [], BALANCE_FORMULA, 'Основание расчёта остатка договора не представлено'), []
    price = row.get('amount') or {}
    value = price.get('value')
    if receipts['value'] is None or period['end'] != assessment.isoformat():
        return _metric(None, sources, BALANCE_FORMULA, 'Поступления на дату проверки не установлены'), []
    if (price.get('status') != 'confirmed' or 'derivation' in price or type(value) not in {int, float}
            or value < 0 or price.get('unit', '₽') != '₽'):
        return _metric(None, sources, BALANCE_FORMULA, 'Сумма договора в рублях не подтверждена'), []
    receipts_amount = Decimal(receipts['value'])
    remainder = Decimal(str(value)) - receipts_amount
    if receipts_amount < 0 or remainder < 0:
        return _metric(None, sources, BALANCE_FORMULA, 'Сумма возвратов или поступлений требует сверки с договором'), []
    return _metric(remainder, sources, BALANCE_FORMULA), price['sources']
