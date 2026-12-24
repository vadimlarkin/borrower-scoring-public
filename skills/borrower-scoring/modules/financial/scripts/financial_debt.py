"""Adapt the accepted debt register to the existing IP monthly scenario."""
from copy import deepcopy
from decimal import Decimal

from ip_credit_load import prepare_credit_load
from summarize_debt_register import pdf_number


def _payment(contract_id, raw, treatment):
    value = pdf_number(raw['amount'])
    return {'id': contract_id+':'+raw['id'], 'date': raw['date'], 'treatment': treatment,
            'amount': {'value': value, 'status': 'confirmed' if value is not None else 'missing',
                       'sources': raw['sources']}}


def ip_scenario(register, assessment_date, term, terms_sources, issue_date=None, *, future_only=False):
    if term is None:
        return None
    count = Decimal(term)
    if count != count.to_integral_value() or not 1 <= count <= 1200:
        return None
    ref_ids = {s['id'] for s in register['sources']} | set(terms_sources)
    monthly = {row['id']: deepcopy(row) for row in register['pdf_patch']['credit_load']['contracts']}
    contracts, refs = [], set(terms_sources)
    for contract in register['contracts']:
        row = contract['accepted']
        if contract['id'] not in monthly or row['role'] != 'borrower':
            continue
        item = monthly[contract['id']]
        schedule = row.get('payment_schedule')
        if contract['eligible_for_calendar'] and schedule:
            # An explicit complete schedule supersedes the regular payment guide.
            item['monthly_payment'] = {'value': 0, 'status': 'confirmed', 'sources': schedule['sources']}
            item['payments'] = [_payment(contract['id'], payment, 'additional') for payment in schedule['payments']]
        elif contract['eligible_for_calendar']:
            events = row.get('payments', [])
            if all(payment['treatment'] != 'unknown' for payment in events):
                # The scenario can show an additional amount while its unknown base
                # keeps the month partial. The old PDF patch suppresses that amount.
                item['payments'] = [_payment(contract['id'], payment, payment['treatment']) for payment in events]
        if future_only:
            item['payments'] = [payment for payment in item['payments'] if payment['date'] >= assessment_date]
            if contract['confirmed_maturity'] and not schedule:
                item['monthly_until'] = contract['confirmed_maturity'][:7]
        refs.update(row['sources'])
        if item['monthly_payment']:
            refs.update(item['monthly_payment']['sources'])
        for payment in item['payments']:
            refs.update(payment['amount']['sources'])
        contracts.append(item)
    scenario_input = {'contracts': contracts}
    if issue_date is not None:
        scenario_input.update(start_month=issue_date[:7], start_basis='planned_disbursement',
                              start_sources=list(terms_sources))
    result = prepare_credit_load(scenario_input, int(count), assessment_date, ref_ids)
    scope = (register.get('active_obligations_review') or {}).get('status')
    if scope == 'confirmed_absence':
        refs.update(register['active_obligations_review']['sources'])
        for month in result['months']:
            month['included_rub'] = '0.00'
        for bucket in result['calendar']:
            bucket['included_rub'] = '0.00'
        result.update(status='calculated', total_rub='0.00', regular_monthly_rub='0.00')
    elif result['status'] == 'calculated' and scope in {'stale', 'incomplete', 'conflicting'}:
        result['status'] = 'partial'
    result['sources'] = sorted(refs)
    return result
