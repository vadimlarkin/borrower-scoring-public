"""Financial position and five transaction factors for investor pages 6–7."""
from datetime import date
from decimal import Decimal
import re

from investor_end_data import (EXCLUSIONS, amount, complete_sum, datum, equals, estimates,
                               iso, month_range, shape, words)
from investor_exposure import payments
from investor_gallery import GRID, HEADER, _bound, _height, _paragraph as draw_paragraph
from investor_pdf import InvestorPages, day, known, show
from render_report import A, BLUE, GRAY, INK, L, LIMIT, R, ReportError, number
from report_schema import STATEMENTS

FINANCE_TITLE = 'Какие долги есть у заёмщика'
CONCLUSION_TITLE = 'Особенности сделки'
FACTORS = (
    ('repayment', 'Источник возврата займа', 'стр. 1–3'),
    ('before_completion', 'Долговая нагрузка до завершения проекта', 'стр. 2, 6'),
    ('own_sources', 'Собственные источники погашения', 'стр. 6'),
    ('collateral', 'Покрытие задолженности залогом', 'стр. 3'),
    ('implementation', 'Условия реализации проекта', 'стр. 2, 4'),
)
DARK, PALE = '#143854', '#E8F2FD'


def _paragraph(p, text, x, top, width, size=11, bold=False, color=INK, right=False):
    # Keep a rate and its percentage sign on the same line.
    text = re.sub(r'(?<=\d) +(?=%)', '\u00a0', text)
    return draw_paragraph(p, text, x, top, width, size, bold, color, right)


def template():
    return {
        'finance': {'intro': None, 'obligations': [], 'bank_debt': None, 'bki_date': None,
                    'estimated_nonbank': [], 'debt_notes': [], 'flow_intro': None,
                    'start': None, 'end': None, 'accounts': None, 'gross_receipts': None,
                    'net_credit_turnover': None, 'monthly': [], 'outgoing': {}, 'flows_note': None},
        'conclusion': {'repayment': None, 'completion_date': None, 'payment_cutoff': None,
                       'before_completion': None, 'other_payments': [], 'payment_note': None,
                       'own_sources': None, 'collateral': None, 'implementation': None},
    }


def _sections(review):
    raw = review.get('summary', {})
    if not isinstance(raw, dict):
        raise ReportError('summary: нужен объект')
    extra = set(raw)-set(template())
    if extra:
        raise ReportError('summary: неизвестные поля '+', '.join(sorted(extra)))
    return raw.get('finance', {}), raw.get('conclusion', {})


def _records(data, key):
    rows = data.get(key, [])
    if not isinstance(rows, list):
        raise ReportError(key+': требуется массив')
    return rows


def _fact(fact):
    if known(fact) and type(fact['value']) in (int, float):
        return amount(fact['value'], 'Сумма из подробного отчёта')
    return None


def _identifier(value, where):
    if value is not None and (not isinstance(value, str) or not re.fullmatch(r'\d{10}|\d{12}', value, re.ASCII)):
        raise ReportError(where+': нужен ИНН из 10 или 12 цифр')


def _source(ref, available, where):
    if ref is None:
        return
    if not isinstance(ref, str) or available is not None and ref not in available:
        raise ReportError(where+': источник отсутствует среди источников раздела summary')


def _dates(row, fields, where, gaps):
    return [iso(row.get(key), where+'.'+key, gaps) for key in fields]


def _obligations(finance, available, asof, gaps):
    seen = set()
    rows = []
    for row in _records(finance, 'obligations'):
        path = 'summary.finance.obligations[]'
        shape(row, ('id','label','creditor','inn','observed_on','balance','overdue','maturity','source_id'),
              path, gaps, optional=('kind',))
        for field in ('id', 'label', 'creditor', 'source_id'):
            words(row.get(field), path+'.'+field, gaps)
        identifier = row.get('id')
        if identifier in seen:
            raise ReportError(path+': обязательство указано повторно')
        seen.add(identifier)
        _identifier(row.get('inn'), path+'.inn')
        observed, maturity = _dates(row, ('observed_on','maturity'), path, gaps)
        if observed and asof and observed > asof:
            raise ReportError(path+': дата остатка позже даты отчёта')
        status = row.get('overdue')
        if status is not None and type(status) is not bool:
            raise ReportError(path+'.overdue: нужен true, false или null')
        kind = row.get('kind', 'bank')
        if kind not in ('bank','private','other'):
            raise ReportError(path+'.kind: bank, private или other')
        balance = datum(row, 'balance', path, gaps)
        _source(row.get('source_id'), available, path+'.source_id')
        rows.append({**row, 'kind':kind, 'balance':balance})
    bank = amount(finance.get('bank_debt'), 'summary.finance.bank_debt')
    bank_rows = [r for r in rows if r['kind']=='bank']
    if bank_rows:
        equals(bank, complete_sum([r['balance'] for r in bank_rows]), 'Банковский основной долг')
    if bank is None:
        gaps.append('Нет сведений: банковский основной долг')
    elif bank > 0 and not bank_rows:
        gaps.append('Нет расшифровки банковского основного долга')
    return rows, bank


def _estimates(finance, obligations, bank, available, asof, gaps):
    private = _records(finance, 'estimated_nonbank')
    if not private:
        return []
    sanitized = []
    names = {row.get('label','').casefold() for row in obligations}
    confirmed_sources = {row.get('source_id') for row in obligations}
    for row in private:
        path = 'summary.finance.estimated_nonbank[]'
        if not isinstance(row, dict):
            raise ReportError(path+': нужен объект')
        _identifier(row.get('inn'), path+'.inn')
        if row.get('inn') is None:
            gaps.append(path+'.inn')
        if (row.get('contract_source') in confirmed_sources or
                isinstance(row.get('contract'), str) and row['contract'].casefold() in names):
            raise ReportError(path+': договор уже учтён в подтверждённом долге')
        for field in ('contract_source','payment_source'):
            _source(row.get(field), available, path+'.'+field)
        sanitized.append({key: value for key,value in row.items() if key != 'inn'})
    bank_rows = [dict(contract=row.get('label'), balance=row['balance'])
                 for row in obligations if row['kind']=='bank']
    # Preserve the existing PR110 safeguards, including documented issuance,
    # deduction of known repayments, and exclusion of overlapping BKI debts.
    links = {'finance':available, 'conclusion':available} if available is not None and asof else None
    prepared = estimates({'estimated_nonbank':sanitized,'bank_debt':bank},
                         {'debts':bank_rows,'total':bank}, links, asof.isoformat() if asof else None)
    if bank is None or any(row['balance'] is None for row in bank_rows):
        raise ReportError('Для частного расчёта нужен сверенный банковский основной долг')
    return [{**row,'inn':private[i].get('inn')} for i,row in enumerate(prepared)]


def _flow(finance, gaps):
    dates = _dates(finance, ('start','end'), 'summary.finance', gaps)
    start, end = dates
    if start and end and start > end:
        raise ReportError('summary.finance: неверный период выписок')
    gross = amount(finance.get('gross_receipts'), 'summary.finance.gross_receipts')
    net = amount(finance.get('net_credit_turnover'), 'summary.finance.net_credit_turnover')
    if gross is not None and net is not None and net > gross:
        raise ReportError('Чистый оборот превышает поступления')
    rows = _records(finance, 'monthly')
    if len(rows)>14:
        raise ReportError('summary.finance.monthly: не более 14 месяцев')
    values = []
    for row in rows:
        path = 'summary.finance.monthly[]'
        shape(row, ('month','gross',*EXCLUSIONS,'net'), path, gaps)
        month = row.get('month')
        if not isinstance(month,str) or not re.fullmatch(r'[1-9]\d{3}-(?:0[1-9]|1[0-2])',month):
            raise ReportError(path+'.month: нужен ГГГГ-ММ')
        values.append({'month':month, **{key:datum(row,key,path,gaps) for key in ('gross',*EXCLUSIONS,'net')}})
        last = values[-1]
        cuts = complete_sum([last[key] for key in EXCLUSIONS])
        equals(last['gross'], complete_sum([last['net'],cuts]), 'Состав поступлений '+month)
    months = [row['month'] for row in values]
    if months and (months != sorted(set(months)) or start and end and months != month_range(start,end)):
        raise ReportError('summary.finance.monthly: неполный или нарушенный ряд месяцев')
    if values:
        equals(gross,complete_sum([row['gross'] for row in values]),'Поступления по выпискам')
        equals(net,complete_sum([row['net'] for row in values]),'Чистый кредитовый оборот')
    out = finance.get('outgoing',{})
    shape(out, ('total','debt_payments','own_transfers','taxes'), 'summary.finance.outgoing', gaps)
    outgoing = {key:datum(out,key,'summary.finance.outgoing',gaps,allow_none=key in ('own_transfers','taxes'))
                for key in ('total','debt_payments','own_transfers','taxes')}
    total = outgoing['total']
    assigned = [outgoing[key] for key in ('debt_payments','own_transfers','taxes')]
    if total is not None and total < sum(x or Decimal(0) for x in assigned):
        raise ReportError('Выделенные списания превышают итог')
    outgoing['other'] = total-sum(assigned) if total is not None and None not in assigned else None
    for field in ('gross_receipts','net_credit_turnover'):
        if finance.get(field) is None:
            gaps.append('summary.finance.'+field)
    if not rows:
        gaps.append('summary.finance.monthly')
    return {'gross':gross,'net':net,'rows':values,'out':outgoing,'start':start,'end':end}


def _deadline_rows(review, conclusion, private, available, gaps):
    completion, cutoff = _dates(conclusion,('completion_date','payment_cutoff'), 'summary.conclusion', gaps)
    if completion and cutoff and cutoff > completion:
        raise ReportError('Дата среза платежей позже завершения проекта')
    schedule = payments(review)
    if not schedule:
        gaps.append('Нет согласованного графика выплат инвесторам')
    rows = []
    if cutoff and schedule:
        rows.extend({'date':row['date'],'label':'Платежи инвесторам','amount':row['total'],'kind':'investor'}
                    for row in schedule if date.fromisoformat(row['date'])<=cutoff)
    for row in private:
        if cutoff and date.fromisoformat(row['maturity'])<=cutoff:
            rows.append({'date':row['maturity'],'label':'Возврат займа '+row['contract']+'*'+
                         (' (ИНН '+row['inn']+')' if row.get('inn') else ''),
                         'amount':row['balance'],'kind':'estimate','source_id':row['contract_source']})
    seen = set()
    for row in _records(conclusion,'other_payments'):
        path = 'summary.conclusion.other_payments[]'
        shape(row,('date','label','amount','source_id'),path,gaps,optional=('obligation_id',))
        stamp = iso(row.get('date'),path+'.date',gaps)
        value = datum(row,'amount',path,gaps)
        words(row.get('label'),path+'.label',gaps)
        words(row.get('source_id'),path+'.source_id',gaps)
        _source(row.get('source_id'),available,path+'.source_id')
        identity = (row.get('date'),row.get('label'),row.get('amount'),row.get('source_id'))
        if identity in seen:
            raise ReportError(path+': повтор платежа')
        seen.add(identity)
        if cutoff and stamp and stamp > cutoff:
            raise ReportError(path+': платёж позже даты среза')
        if any(knownrow['kind']=='estimate' and knownrow['source_id']==row.get('source_id')
               for knownrow in rows):
            raise ReportError(path+': повтор расчётного частного обязательства')
        if stamp and value is not None and row.get('label'):
            rows.append({**row,'amount':value,'kind':'other'})
    return sorted(rows,key=lambda row:row['date']), cutoff, bool(schedule)


def _realization_date(review, conclusion, gaps):
    project = review.get('project', {})
    if not isinstance(project, dict):
        raise ReportError('project: нужен объект')
    raw = project.get('realization_date')
    if raw is None:
        return None
    realization = iso(raw, 'project.realization_date', gaps)
    if conclusion.get('completion_date') is not None:
        completion = iso(conclusion['completion_date'], 'summary.conclusion.completion_date', gaps)
        if completion != realization:
            raise ReportError('Даты реализации проекта на страницах 2 и 7 расходятся')
    if conclusion.get('payment_cutoff') is not None:
        iso(conclusion['payment_cutoff'], 'summary.conclusion.payment_cutoff', gaps)
    return realization


def _realization_calendar(review, conclusion, private, available, gaps, realization):
    schedule = payments(review)
    maturity = date.fromisoformat(schedule[-1]['date']) if schedule else None
    if maturity is None:
        gaps.append('Нет согласованного графика выплат инвесторам')
    rows = [{'date': row['date'], 'label': 'Платежи инвесторам', 'amount': row['total'], 'kind': 'investor'}
            for row in schedule]
    investor_ids = {loan.get('id') for loan in review.get('exposure', {}).get('loans', [])}
    private_sources = {row['contract_source'] for row in private}
    other_complete = 'other_payments' in conclusion
    explicit = {}
    seen = set()
    evidence = set()
    for row in _records(conclusion, 'other_payments'):
        path = 'summary.conclusion.other_payments[]'
        count = len(gaps)
        shape(row, ('date', 'label', 'amount', 'source_id', 'obligation_id'), path, gaps)
        stamp = iso(row.get('date'), path+'.date', gaps)
        value = datum(row, 'amount', path, gaps)
        for key in ('label', 'source_id', 'obligation_id'):
            words(row.get(key), path+'.'+key, gaps)
        source = row.get('source_id')
        identifier = row.get('obligation_id')
        _source(source, available, path+'.source_id')
        if len(gaps) != count:
            other_complete = False
            continue
        if identifier in investor_ids:
            raise ReportError(path+': платёж по новому займу уже учтён в договорном графике')
        if source in private_sources and identifier != source:
            raise ReportError(path+': повтор расчётного частного обязательства')
        identity = (identifier, stamp)
        if identity in seen:
            raise ReportError(path+': объедините платежи одного обязательства на одну дату')
        seen.add(identity)
        duplicate = (source, stamp, value, ' '.join(row['label'].casefold().split()))
        if duplicate in evidence:
            raise ReportError(path+': повтор платежа')
        evidence.add(duplicate)
        rows.append({**row, 'amount': value, 'kind': 'other'})
        explicit[identifier] = explicit.get(identifier, Decimal(0))+value

    for row in private:
        identifier = row['contract_source']
        if identifier in explicit:
            if explicit[identifier] < row['balance']:
                raise ReportError('График расчётного частного займа не покрывает остаток основного долга')
        else:
            rows.append({'date': row['maturity'], 'label': 'Возврат займа '+row['contract'],
                         'amount': row['balance'], 'kind': 'estimate', 'obligation_id': identifier})

    def totals(selected, *, bounded):
        if not bounded:
            return dict(investors=None, other=None, total=None)
        investors = sum((row['amount'] for row in selected if row['kind']=='investor'), Decimal(0)) if schedule else None
        other = sum((row['amount'] for row in selected if row['kind']!='investor'), Decimal(0)) if other_complete else None
        return dict(investors=investors, other=other, total=complete_sum([investors, other]))

    before = [row for row in rows if date.fromisoformat(row['date']) < realization]
    full = [row for row in rows if maturity is not None and date.fromisoformat(row['date']) <= maturity]
    load = {'realization_date': realization.isoformat(), 'maturity': maturity.isoformat() if maturity else None,
            'before_realization': totals(before, bounded=True), 'full_term': totals(full, bounded=maturity is not None)}
    return load, sorted(rows,key=lambda row:row['date']), any(row['kind']=='estimate' for row in before+full)


def _model(review,data=None):
    finance, conclusion = _sections(review)
    gaps = []
    shape(finance,template()['finance'],'summary.finance',gaps)
    if not isinstance(conclusion, dict):
        raise ReportError('summary.conclusion: ожидается объект')
    realization = _realization_date(review, conclusion, gaps)
    legacy_dates = ('completion_date', 'payment_cutoff', 'before_completion')
    required = tuple(key for key in template()['conclusion'] if not realization or key not in legacy_dates)
    shape(conclusion,required,'summary.conclusion',gaps,optional=legacy_dates if realization else ())
    for key in ('intro','flow_intro','accounts','flows_note'):
        words(finance.get(key),'summary.finance.'+key,gaps)
    for key, _, _ in FACTORS:
        words(conclusion.get(key),'summary.conclusion.'+key,gaps,allow_none=bool(realization and key=='before_completion'))
    words(conclusion.get('payment_note'),'summary.conclusion.payment_note',gaps,allow_none=True)
    for text in _records(finance,'debt_notes'):
        words(text,'summary.finance.debt_notes[]',gaps)
    available = None
    asof = None
    if data is not None:
        ids = {source['id'] for source in data['sources']}
        available = set(review.get('_sources',{}).get('summary',ids))
        if not available <= ids:
            raise ReportError('Неизвестный источник раздела summary')
        asof = date.fromisoformat(data['as_of'])
    bki = iso(finance.get('bki_date'),'summary.finance.bki_date',gaps)
    if bki and asof and bki > asof:
        raise ReportError('Дата БКИ позже даты отчёта')
    obligations,bank = _obligations(finance,available,asof,gaps)
    private = _estimates(finance,obligations,bank,available,asof,gaps)
    flow = _flow(finance,gaps)
    load, has_estimate = None, False
    if realization:
        load, rows, has_estimate = _realization_calendar(review,conclusion,private,available,gaps,realization)
        cutoff,complete_schedule = None,load['maturity'] is not None
    else:
        rows,cutoff,complete_schedule = _deadline_rows(review,conclusion,private,available,gaps)
    if data is not None:
        detailed = data['sections']['financial']
        equals(bank,_fact(detailed['current_debt']['bank_principal']),'Банковский основной долг')
        equals(flow['net'],_fact(detailed['cashflow']['net_credit_turnover']),'Чистый кредитовый оборот')
        if detailed['kind']=='company' and not any(known(fact) for key, _ in STATEMENTS
                                                    for fact in detailed['statements'][key]):
            gaps.append('Нет БФО организации')
    return {'finance':finance,'conclusion':conclusion,'obligations':obligations,'bank':bank,
            'private':private,'flow':flow,'rows':rows,'cutoff':cutoff, 'complete_schedule':complete_schedule,
            'debt_load':load, 'has_estimate':has_estimate},list(dict.fromkeys(gaps))


def validate(review,data=None):
    return _model(review,data)[1]


def debt_load(review, data=None):
    """Return exact dated-load totals for the realization-date form, or None for legacy forms."""
    return _model(review,data)[0]['debt_load']


def titles(data,review):
    return FINANCE_TITLE, CONCLUSION_TITLE


def _section(p, title, top, hint=''):
    p.lab(title,L,top+15,16,True)
    if hint:
        if p.stringWidth(hint,'Body',9.5)+p.stringWidth(title,'BodyBold',16)+12>A:
            raise ReportError('Не помещается подпись раздела')
        p.lab(hint,R,top+15,9.5,color=GRAY,right=True)
    return top+27


def _value(value,places=2):
    return number(value,places) if value is not None else ''


def _million(value,places=3):
    return _value(value/1000000,places) if value is not None else ''


def _rows(p,top,headers,rows,widths,size,*,minimum=24,numeric=(),x=L,total_bold=False,header_background=True):
    full_width=sum(widths)
    for i, row in enumerate([headers,*rows]):
        heights=[_height(p, text, w-12,size if i else size-.6,bold=(i==0 or j==0))
                 for j,(text,w) in enumerate(zip(row,widths))]
        height=max(minimum if i else 24,max(heights)+6)
        _bound(top+height,'Таблица')
        if i==0 and header_background:
            p.rect(x,top,full_width,height,HEADER)
        left=x
        for j,(text,w,h) in enumerate(zip(row,widths,heights)):
            bold=i==0 or j==0 or total_bold and i==len(rows)
            _paragraph(p,text,left+6,top+(height-h)/2,w-12,size if i else size-.6,bold,
                       GRAY if i==0 else INK,right=j in numeric)
            left+=w
        top+=height
        if i:
            p.rule(x,top,x+full_width,GRID,.65)
    return top


def _obligation_rows(p,model,top,size):
    finance=model['finance']
    obligations=model['obligations']
    private=model['private']
    rows=[]
    for row in obligations:
        label=row.get('label') or ''
        creditor=row.get('creditor')
        inn=row.get('inn')
        identity=' · '.join(filter(None,[creditor if creditor and creditor not in label else '', 'ИНН '+inn if inn else '']))
        details=' на '+day(row['observed_on']) if row.get('observed_on') else ''
        if identity:
            label+='\n'+identity
        label += details
        status=row.get('overdue')
        rows.append([label,_value(row['balance']),'Да' if status is True else 'Нет' if status is False else '',
                     day(row['maturity']) if row.get('maturity') else ''])
    for row in private:
        label=row['contract']+' · расчёт'+('\nИНН '+row['inn'] if row.get('inn') else '')
        rows.append([label,_value(row['balance']),'',day(row['maturity'])])
    if not rows:
        return top
    hint='Банковский долг по БКИ на '+day(finance['bki_date']) if finance.get('bki_date') else ''
    top=_section(p,'Действующие обязательства',top,hint)
    balances=[row['balance'] for row in obligations]+[row['balance'] for row in private]
    total=complete_sum(balances)
    if total is not None:
        rows.append(['Расчётный итог' if private else 'Итого',_value(total),'',''])
    top=_rows(p,top,('Обязательство','Остаток основного долга, ₽','Просрочка','Срок возврата'),rows,
              [158,170,75,A-403],size,minimum=27,numeric=(1,))
    return top+7


def _statement_rows(p,top,size):
    finance=p.data['sections']['financial']
    if finance['kind']!='company':
        return top
    preferred=('revenue','net_profit','total_assets','equity','long_term_debt','short_term_debt')
    labels=dict(STATEMENTS)
    periods=finance['periods']
    balances=finance['balance_dates']
    active=[i for i in range(len(periods)) if any(known(finance['statements'][key][i]) for key in preferred)]
    if not active:
        return top
    rows=[]
    for key in preferred:
        values=[_million(Decimal(str(finance['statements'][key][i]['value']))) if known(finance['statements'][key][i]) else ''
                for i in active]
        if any(values):
            dates=[periods[i] if key in ('revenue','net_profit') else balances[i] for i in active]
            label=labels[key]
            if key not in ('revenue','net_profit') and any(show(a)!=show(b) for a,b in zip(dates,[periods[i] for i in active])):
                label+=' · на '+', '.join(show(d) for d in dates if known(d))
            rows.append([label,*values])
    if rows:
        top=_section(p,'Бухгалтерская отчётность',top,'млн ₽')
        widths=[A/2,*[A/(2*len(active))]*len(active)]
        top=_rows(p,top,('Показатель',*[show(periods[i]) or show(balances[i]) for i in active]),rows,
                  widths,size-1,minimum=17,numeric=tuple(range(1,len(active)+1)))+5
    return top


def _flow_chart(p,flow,top):
    rows=flow['rows']
    if not rows or any(row['net'] is None for row in rows):
        return top
    p.lab('Чистый кредитовый оборот по месяцам',L,top+11,11.5,True)
    p.lab('млн ₽',R,top+11,9.5,color=GRAY,right=True)
    top+=20
    height=48
    baseline=top+height
    width=A/len(rows)
    maximum=max(row['net'] for row in rows) or Decimal(1)
    names='янв фев мар апр май июн июл авг сен окт ноя дек'.split()
    for index,row in enumerate(rows):
        value=row['net']
        bar=height*.8*float(value/maximum)
        x=L+index*width
        if value:
            p.rect(x+width*.23,baseline-max(1,bar),width*.54,max(1,bar),BLUE)
            label=_million(value,2) if value>=5000 else '<0,01'
            p.lab(label,x+(width-p.stringWidth(label,'BodyBold',8.8))/2,baseline-bar-4,8.8,True,BLUE)
        month=row['month']
        label=names[int(month[5:])-1]+('’'+month[2:4] if index in (0,len(rows)-1) else '')
        p.lab(label,x+(width-p.stringWidth(label,'Body',8.8))/2,baseline+14,8.8,color=GRAY)
    p.rule(L,baseline,R,GRID,.65)
    return baseline+23


def _flow_totals(p,flow,top,size):
    cuts={key:complete_sum([row[key] for row in flow['rows']]) if flow['rows'] else None for key in EXCLUSIONS}
    other=complete_sum([cuts[key] for key in ('repayment','refund','bonus','other')])
    own=complete_sum([cuts[key] for key in ('own','cash')])
    outgoing=flow['out']
    pairs=(
        ('Поступления',flow['gross'], [('Кредиты и займы',cuts['loans']),('Собственные средства',own),
                                      ('Возвраты и прочие исключения',other),('Чистый оборот',flow['net'])]),
        ('Списания',outgoing['total'], [('Платежи по кредитам и займам',outgoing['debt_payments']),
                                      ('Переводы на свои счета',outgoing['own_transfers']),('Налоги и сборы',outgoing['taxes']),
                                      ('Прочие списания',outgoing['other'])]),
    )
    columns = [(label, total, [(name, value) for name, value in items if value is not None])
               for label, total, items in pairs]
    columns = [(label, total, items) for label, total, items in columns if total is not None or items]
    if not columns:
        return top
    width = A if len(columns) == 1 else (A-27)/2
    p.lab('млн ₽',R,top+9,9,color=GRAY,right=True)
    top+=16
    end = top
    for i,(label,total,items) in enumerate(columns):
        x=L+i*(width+27)
        cursor = top
        if total is not None:
            p.lab(label,x,top+12,12,True)
            p.lab(_million(total),x+width,top+12,12,True,right=True)
            p.rule(x,top+19,x+width,GRID,.65)
            cursor+=24
        for name,value in items:
            h=max(_height(p,name,width-75,size-1),_height(p,_million(value),69,size-1,True))
            _paragraph(p,name,x,cursor,width-75,size-1)
            _paragraph(p,_million(value),x+width-69,cursor,69,size-1,True,right=True)
            cursor+=h+4
        end=max(end,cursor)
    return end


def _normalized_prose(text):
    return ' '.join(text.lower().replace('ё','е').replace(' ',' ').split())


def _private_caveat_present(text):
    return bool(re.search(r'остаток[^.!?]{0,80}не подтвержден', _normalized_prose(text)))


def _private_assumption_present(text):
    return bool(re.search(r'(?:без|отсутствие|отсутствии)[^.!?]{0,50}погаш|'
                          r'погашени[^.!?]{0,35}не было|вычет[^.!?]{0,55}погаш',
                          _normalized_prose(text)))


def _issue_present(text, row):
    prose=_normalized_prose(text)
    stamp=date.fromisoformat(row['issued_on'])
    months=('января','февраля','марта','апреля','мая','июня','июля','августа','сентября','октября','ноября','декабря')
    date_forms=(row['issued_on'],day(row['issued_on']),f'{stamp.day} {months[stamp.month-1]} {stamp.year}')
    issued=amount(row['issued'],'Сумма выдачи')
    amount_forms=(_value(issued),number(issued,0) if issued==int(issued) else _value(issued),
                  _million(issued,3).rstrip('0').rstrip(',')+' млн')
    return any(s in prose for s in date_forms) and any(s in prose for s in amount_forms)


def _private_note(row, prose):
    issued=amount(row['issued'],'Сумма выдачи')
    repaid=amount(row['repaid'],'Известные погашения')
    parts=[]
    if not _issue_present(prose,row):
        parts.append('Выдача '+day(row['issued_on'])+' на '+_value(issued)+' ₽.')
    if not _private_assumption_present(prose):
        basis=('за вычетом известных погашений '+_value(repaid)+' ₽' if repaid
               else 'при допущении об отсутствии погашений')
        parts.append('Расчёт '+basis+'.')
    if not _private_caveat_present(prose):
        parts.append('Фактический остаток частного займа не подтверждён.')
    return row['contract'] + '. ' + ' '.join(parts) if parts else ''


def _finance_content(p,model,size):
    finance=model['finance']
    top=p.t
    if finance.get('intro'):
        top+=_paragraph(p,finance['intro'],L,top,A,size+2)+17
    top=_obligation_rows(p,model,top,size)
    for i,text in enumerate(finance.get('debt_notes',[])):
        top+=_paragraph(p,text,L,top,A,size+.2,i==0,DARK if i==0 else INK)+4
    if model['private']:
        notes=finance.get('debt_notes',[])
        for row in model['private']:
            # Reuse an existing qualification only where it explicitly refers
            # to this loan, or there is just one private calculation.
            prose=' '.join(note for note in notes if row['contract'].lower() in note.lower() or (
                len(model['private'])==1 and re.search(r'частн|небанковск',note,re.I)))
            text=_private_note(row,prose)
            if text:
                top+=_paragraph(p,text,L,top,A,size,False,GRAY)+4
    top=_statement_rows(p,top+3,size)
    flow=model['flow']
    if (finance.get('flow_intro') or flow['rows'] or flow['gross'] is not None
            or flow['net'] is not None or any(value is not None for value in flow['out'].values())):
        hint=' / '.join(filter(None,(finance.get('accounts'), '–'.join(day(d.isoformat()) for d in (flow['start'],flow['end']))
                                     if flow['start'] and flow['end'] else None)))
        top=_section(p,'Откуда поступали деньги',top+10,hint)
        if finance.get('flow_intro'):
            top+=_paragraph(p,finance['flow_intro'],L,top,A,size+1)+12
        top=_flow_chart(p,flow,top+2)
        top=_flow_totals(p,flow,top,size)
        if finance.get('flows_note'):
            top+=_paragraph(p,finance['flows_note'],L,top+4,A,size-1,False,GRAY)+4
    _bound(top,'Финансовый отчёт')
    return top


def _factor_header(p,numbering,title,ref,top,size):
    p.lab(f'{numbering:02}',L,top+13,13,True,BLUE)
    p.lab(title,L+32,top+13,size+4,True)
    p.lab(ref,R,top+13,9.5,color=GRAY,right=True)
    return top+24


def _schedule_label(review,row):
    if row['kind']!='investor':
        return row['label']
    loans=[loan for loan in review.get('exposure',{}).get('loans',[]) if
           any(payment['date']==row['date'] for payment in loan.get('payments',[]))]
    if len(loans)==1:
        loan=loans[0]
        if loan.get('principal') is not None:
            return 'Платёж по займу на '+_million(Decimal(str(loan['principal']))).rstrip('0').rstrip(',')+' млн ₽'
    return 'Платежи инвесторам'


def _deadline_display_rows(rows):
    investor = [row for row in rows if row['kind']=='investor']
    other = [row for row in rows if row['kind']!='investor']
    if len(investor)<=6:
        return rows, False
    # Keep every payment in disjoint chronological intervals. Other debts
    # remain individual entries regardless of their dates.
    group_count = 6
    intervals = []
    first = 0
    for index in range(group_count):
        count = len(investor)//group_count + int(index < len(investor)%group_count)
        group = investor[first:first+count]
        first += count
        suffix = 'дат'
        if count%100 not in (11,12,13,14):
            if count%10==1:
                suffix='дата'
            elif count%10 in (2,3,4):
                suffix='даты'
        intervals.append({'date':group[0]['date'], 'end':group[-1]['date'],
                          'label':f'{count} {suffix} выплат инвесторам', 'kind':'interval',
                          'amount':sum(row['amount'] for row in group)})
    return sorted(intervals+other,key=lambda row:row['date']), True


def _realization_deadline(p, model, top, size):
    load = model['debt_load']
    conclusion = model['conclusion']
    x, width = L+32, A-32
    before, full = load['before_realization'], load['full_term']
    headers = ('Датированные выплаты, ₽', 'До реализации\n'+day(load['realization_date'])+' (не включая)',
               'За весь срок\n'+('по '+day(load['maturity'])+' включительно' if load['maturity'] else ''))
    categories = (('investors', 'Новые инвесторы'), ('other', 'Прочие обязательства'), ('total', 'Итого'))
    values = [[label+('*' if model['has_estimate'] and key!='investors' else ''),
               _value(before[key]), _value(full[key])] for key, label in categories]
    top = _rows(p, top, headers, values, [width*.36, width*.32, width*.32], size,
                minimum=23, numeric=(1, 2), x=x, total_bold=True)+7
    if conclusion.get('before_completion'):
        top+=_paragraph(p,conclusion['before_completion'],x,top,width,size)+4
    payment_note = conclusion.get('payment_note') or ''
    if model['has_estimate']:
        parts = []
        if not _private_assumption_present(payment_note):
            parts.append('Расчёт по известной выдаче и погашениям.')
        if not re.search(r'без[^.!?]{0,80}процент',_normalized_prose(payment_note)):
            parts.append('Без процентов по частным займам.')
        if not _private_caveat_present(payment_note):
            parts.append('Остаток не подтверждён.')
        if parts:
            top+=_paragraph(p,'* '+' '.join(parts),x,top,width,size-1,False,GRAY)+4
    if payment_note:
        top+=_paragraph(p,payment_note,x,top,width,size,True,DARK)+4
    return top


def _deadline(p,review,model,top,size):
    if model['debt_load'] is not None:
        return _realization_deadline(p,model,top,size)
    conclusion=model['conclusion']
    rows=model['rows']
    cutoff=model['cutoff']
    x=L+32
    width=A-32
    if cutoff and rows:
        investors=sum((row['amount'] for row in rows if row['kind']=='investor'),Decimal(0))
        total=sum(row['amount'] for row in rows)
        heading=(_million(investors,2)+' млн ₽ инвесторам до '+day(cutoff.isoformat())
                 if model['complete_schedule'] else 'Известные платежи до '+day(cutoff.isoformat()))
        note=conclusion.get('before_completion')
        h1=_height(p,heading,width-26,size+2,True)
        h2=_height(p,note,width-26,size) if note else 0
        height=h1+h2+24
        _bound(top+height,'Долговая нагрузка')
        p.rect(x,top,width,height,PALE)
        p.rect(x,top,3,height,BLUE)
        _paragraph(p,heading,x+13,top+9,width-26,size+2,True,DARK)
        if note:
            _paragraph(p,note,x+13,top+12+h1,width-26,size,False,DARK)
        top+=height+8
        displayed, grouped = _deadline_display_rows(rows)
        format_amount = _value if grouped else lambda value: _million(value,2)
        values=[]
        for row in displayed:
            period=day(row['date'])
            if row.get('end') and row['end']!=row['date']:
                period+='–'+day(row['end'])
            values.append([period,_schedule_label(review,row),format_amount(row['amount'])])
        label='Итого по известным платежам' if not model['complete_schedule'] else 'Итого по платежам'
        if any(row['kind']=='estimate' for row in rows):
            label+='*'
        values.append(['',label,format_amount(total)])
        amount_width=116 if grouped else 73
        top=_rows(p,top,('Период' if grouped else 'Дата','Обязательство','₽' if grouped else 'млн ₽'),
                  values,[95,width-95-amount_width,amount_width],size,
                  minimum=21,numeric=(2,),x=x,total_bold=True,header_background=False)+5
        payment_note=conclusion.get('payment_note') or ''
        if any(row['kind']=='estimate' for row in rows):
            parts=[]
            basis=_private_assumption_present(payment_note)
            excludes_interest=bool(re.search(r'без[^.!?]{0,80}процент',_normalized_prose(payment_note)))
            caveat=_private_caveat_present(payment_note)
            if not basis:
                parts.append('Расчёт по известной выдаче и погашениям.')
            if not excludes_interest:
                parts.append('Без процентов по частным займам.')
            if not caveat:
                parts.append('Остаток не подтверждён.')
            if payment_note and (basis or excludes_interest or caveat):
                # If existing text already gives the basis, keep it as the
                # footnote and add only any missing qualification.
                note='* '+payment_note.lstrip('* ').strip()+' '+ ' '.join(parts)
                payment_note=''
            else:
                note='* '+ ' '.join(parts)
            top+=_paragraph(p,note.strip(),x,top,width,size-1,False,GRAY)+5
        if payment_note:
            top+=_paragraph(p,payment_note,x,top,width,size,True,DARK)+4
    elif conclusion.get('before_completion'):
        top+=_paragraph(p,conclusion['before_completion'],x,top,width,size)+5
    return top


def _conclusion_content(p,review,model,size):
    conclusion=model['conclusion']
    top=p.t
    for index,(key,title,ref) in enumerate(FACTORS,1):
        if index>1:
            p.rule(L,top+4,R,GRID,.65)
            top+=12
        if key=='before_completion' and model['debt_load'] is not None:
            title = 'Долговая нагрузка'
        top=_factor_header(p,index,title,ref,top,size)
        if key=='before_completion':
            top=_deadline(p,review,model,top,size)
        elif conclusion.get(key):
            top+=_paragraph(p,conclusion[key],L+32,top,A-32,size)+7
        top+=4
    _bound(top,'Факторы возврата')
    return top


def _fit(p,draw,*args):
    for size in (11.4,11,10.5,10,9.5,9):
        probe=InvestorPages(p.data,p.logo,image_reader=p.image_reader)
        probe.new('measure','')
        probe.t=p.t
        try:
            draw(probe,*args,size)
        except ReportError:
            continue
        p.t=draw(p,*args,size)
        return
    raise ReportError(p.title+': сведения не помещаются на одной странице')


def render(p,review):
    model,gaps=_model(review,p.data)
    if hasattr(p,'gaps'):
        p.gaps.extend(gaps)
    finance=p.data['sections']['financial']
    category='Финансы ИП' if finance['kind']=='ip' else 'Финансы заёмщика'
    p.new('financial',FINANCE_TITLE,subtitle='',category=category)
    _fit(p,_finance_content,model)
    p.new('conclusion',CONCLUSION_TITLE,subtitle='',category='Факторы возврата')
    _fit(p,_conclusion_content,review,model)
