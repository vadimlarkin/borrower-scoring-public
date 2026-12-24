"""Fixed report v0.8 data contract. No report coordinates are accepted as input.

Facts keep their evidence status; absent fields are expanded to explicit missing facts.
Run ``python render_report.py --example`` for a complete synthetic input.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime
from urllib.parse import urlparse
import math
import re

VERSION = 'unified-report-1.0'
MODES = ('financial', 'property', 'borrower', 'full')
STATUSES = ('confirmed', 'calculated', 'missing', 'conflicting', 'unverified', 'not_applicable')
STATUS_LABELS = {'confirmed': 'Подтверждено', 'calculated': 'Расчёт', 'missing': 'Нет данных',
                 'conflicting': 'Противоречие', 'unverified': 'Не подтверждено', 'not_applicable': 'Не применимо'}
STATEMENTS = (
    ('revenue', 'Выручка'), ('operating_profit', 'Прибыль от продаж'), ('net_profit', 'Чистая прибыль'),
    ('total_assets', 'Активы всего'), ('fixed_assets', 'Основные средства'), ('inventory', 'Запасы'),
    ('receivables', 'Дебиторская задолженность'), ('cash', 'Деньги'),
    ('long_term_investments', 'Долгосрочные финансовые вложения'),
    ('short_term_investments', 'Краткосрочные финансовые вложения'), ('equity', 'Собственный капитал'),
    ('long_term_debt', 'Долгосрочные кредиты и займы'), ('short_term_debt', 'Краткосрочные кредиты и займы'),
    ('accounts_payable', 'Кредиторская задолженность'))
CASHFLOW = (('revenue', 'Выручка'), ('net_credit_turnover', 'Чистый кредитовый оборот'),
            ('principal_paid', 'Погашение основного долга'), ('cash_interest_paid', 'Уплаченные проценты'))
CURRENT_DEBT = (('bank_principal', 'Банковские'), ('unrelated_nonbank_principal', 'Небанковские, кроме связанных'),
                ('related_party_principal', 'Перед связанными кредиторами'))
RATIOS = (('interest_coverage', 'Прибыль от продаж / проценты'), ('debt_equity', 'Процентный долг / капитал'))
ROUTES = {
 'legal': (('focus','Отчёт Контур.Фокус'),('egrul','ЕГРЮЛ и полномочия'),('rfm','Росфинмониторинг'),
           ('fedresurs','Федресурс: банкротство и существенные факты'),('kad','КАД: арбитражные дела'),
           ('courts','Суды общей юрисдикции'),('fssp','ФССП: исполнительные производства'),
           ('suspensions','Приостановления операций по счетам'),('website','Сайт, реквизиты и проекты'),
           ('maps','Карты и объявления'),('web','Телефоны, отзывы и социальные сети')),
 'person': (('identity','Личность, паспорт и документы по роли'),('criminal_record','Справка МВД о судимости'),
            ('focus','Связи с другими лицами'),('egrip','ЕГРИП и статус предпринимателя'),
            ('disqualified','Реестр дисквалифицированных лиц'),('rfm','Росфинмониторинг'),
            ('fedresurs','Федресурс: банкротство и сообщения'),('kad','КАД: арбитражные дела'),
            ('courts','Суды общей юрисдикции'),('fssp','ФССП: исполнительные производства'),
            ('suspensions','Приостановления операций по счетам предпринимателя'),
            ('website','Сайт, реквизиты и проекты бизнеса'),
            ('web','Карты, объявления, телефоны, отзывы и социальные сети'),
            ('extra_report','Дополнительный отчёт по внутреннему порядку'))}
FIELDS = {
 'cover': ('project_summary','borrower_summary','amount','rate','term','repayment','conclusion'),
 'project': ('purpose','budget','own_funds','use_of_funds','repayment_source','dates','offer','raised_rate','sale_on_time_balance','late_sale_balance'),
 'financial': ('summary','amount','rate','term','commission','chart_period','debt_date','ratio_period','footnote'),
 'conclusion': ('summary','repayment_source','risks','limitations','requests','sale_on_time_balance','late_sale_balance'),
 'turnover': ('period','summary'),
 'property': ('type','address','cadastral','area','condition','communications','owner','encumbrances',
              'valuation_date','market_value','pledge_value'),
 'valuation': ('goal','method','original_median','adjusted_median','realistic','pessimistic',
               'optimistic','liquidation','sale_period','limitations','requests')}
TABLES = {
 'budget': ('item','amount','source'),
 'milestones': ('period','event'),
 'obligations': ('creditor','principal','due','security'),
 'monthly': ('month','receipts','principal_paid','interest_paid'),
 'contracts': ('counterparty','amount','received','balance','due'),
 'analogs': ('id','address','area','price','unit_price'),
 'adjustments': ('analog','factor','percent','amount','basis'),
 'calculations': ('analog','original_unit','percent','amount','adjusted_unit'),
 'coverage': ('month','before','plan','late'),
 'debt_chart': ('date','debt','market','pledge')}
# The output is informational. Existing deal terms and explanations of missing data are allowed.
PROHIBITED = re.compile(r'(?i)(?:рекоменду(?:ем|ю|ется)\s+(?:выдать|отказать|инвестировать|финансировать)|'
    r'следует\s+(?:выдать|отказать\s+в\s+займе|инвестировать)|'
    r'одобрить\s+(?:за[её]м|кредит|финансирование)|'
    r'инвестиционн(?:ая|ый)\s+рекомендаци|'
    r'рекомендуем(?:ая|ый)\s+(?:сумма|срок))')


class ReportError(ValueError):
    pass


def missing(reason='Сведения не представлены'):
    return {'status': 'missing', 'value': None, 'sources': [], 'reason': reason}


def obj(value, allowed, where):
    if not isinstance(value, dict):
        raise ReportError(f'{where}: требуется объект')
    unknown = set(value)-set(allowed)
    if unknown:
        raise ReportError(f'{where}: неизвестные поля {sorted(unknown)}')
    return value


def text(value, where, *, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ReportError(f'{where}: требуется текст')
    if len(value)>30000 or any(ord(c)<32 and c not in '\n\t' for c in value):
        raise ReportError(f'{where}: недопустимый текст')
    if PROHIBITED.search(value):
        raise ReportError(f'{where}: рекомендация о финансировании не входит в отчёт')
    return value


def stamp(value, where):
    try:
        if not isinstance(value,str) or date.fromisoformat(value).isoformat()!=value:
            raise ValueError()
    except ValueError:
        raise ReportError(f'{where}: требуется дата YYYY-MM-DD') from None
    return value


def sequence(value, where):
    if not isinstance(value,list) or len(value)>10000:
        raise ReportError(f'{where}: требуется массив до 10000 записей')
    return value


def fact(raw, sources, where):
    if raw is None:
        return missing()
    obj(raw, {'status','value','sources','reason','derivation','unit','as_of','conservative','scenario_only'}, where)
    status=raw.get('status')
    if status not in STATUSES:
        raise ReportError(f'{where}: неизвестный статус')
    value=raw.get('value')
    if isinstance(value, bool) or not (value is None or isinstance(value,(str,int,float))):
        raise ReportError(f'{where}: недопустимое значение')
    if isinstance(value,(int,float)) and not math.isfinite(value):
        raise ReportError(f'{where}: требуется конечное число')
    if isinstance(value,str):
        text(value, where+'.value')
    refs=sequence(raw.get('sources',[]),where+'.sources')
    if any(not isinstance(r,str) or r not in sources for r in refs) or len(set(refs))!=len(refs):
        raise ReportError(f'{where}: неизвестный или повторный источник')
    if status in {'confirmed','calculated'} and (value is None or not refs):
        raise ReportError(f'{where}: подтверждённое значение требует источники')
    if status=='calculated' and not raw.get('derivation'):
        raise ReportError(f'{where}: расчёт требует derivation')
    if status in {'missing','not_applicable'} and value is not None:
        raise ReportError(f'{where}: отсутствующее или неприменимое значение должно быть null')
    if status in {'conflicting','unverified','not_applicable'} and not raw.get('reason'):
        raise ReportError(f'{where}: требуется причина или ограничение')
    for key in ('reason','derivation','unit'):
        if key in raw:text(raw[key],where+'.'+key)
    if 'as_of' in raw:stamp(raw['as_of'],where+'.as_of')
    if 'conservative' in raw and type(raw['conservative']) is not bool:raise ReportError(where+': conservative требует boolean')
    if 'scenario_only' in raw and (type(raw['scenario_only']) is not bool or
                                   raw['scenario_only'] and status != 'calculated'):
        raise ReportError(where+': scenario_only требует расчётного значения')
    return {'status':status,'value':value,'sources':refs,**{k:v for k,v in raw.items() if k not in {'status','value','sources'}}}


def normalize_score(score, sources, person_id):
    """Publish only a bureau observation linked to this participant and its date."""
    if score['status'] in {'missing', 'not_applicable', 'unverified', 'conflicting'}:
        return {**score, 'value': None}
    if score['status'] != 'confirmed' or score.get('derivation'):
        return {'status': 'unverified', 'value': None, 'sources': score['sources'],
                'reason': 'Представлен расчёт. Исходный рейтинг БКИ не подтверждён.'}
    matches = {}
    for ref in score['sources']:
        source = sources.get(ref, {})
        credit = source.get('credit_report', {})
        date_of_report = source.get('document_date')
        if credit.get('person_id') == person_id and date_of_report and score.get('as_of', date_of_report) == date_of_report:
            matches.setdefault((credit['bureau'], date_of_report), []).append(ref)
    if len(matches) != 1:
        return {'status': 'unverified', 'value': None, 'sources': score['sources'],
                'reason': 'Нет однозначной ссылки на кредитный отчёт этого участника с датой рейтинга.'}
    (_, date_of_report), refs = next(iter(matches.items()))
    return {**score, 'as_of': date_of_report, 'sources': refs}


def fields(raw, keys, sources, where):
    obj(raw,keys,where)
    return {key:fact(raw.get(key),sources,where+'.'+key) for key in keys}


def check_fields(raw, sources, where):
    values = obj(raw, {'result', 'scope', 'question', 'answer', 'resolution', 'match_count'}, where)
    explicit = None
    if isinstance(values.get('result'), dict):
        result = dict(values['result'])
        explicit = result.pop('document_date', None)
        values = {**values, 'result': result}
    keys = ('result', 'scope', 'question', 'answer', 'resolution')
    if 'match_count' in values:
        keys += ('match_count',)
    normalized = fields(values, keys, sources, where)
    if 'match_count' in normalized:
        count = normalized['match_count']
        if count['status'] != 'calculated' or type(count['value']) is not int or count['value'] < 0:
            raise ReportError(where + ': число совпадений должно быть расчётным неотрицательным целым')
    checked = normalized['result']
    dates = {sources[ref].get('document_date') for ref in checked['sources']}
    document_date = next(iter(dates)) if checked['value'] is not None and len(dates) == 1 else None
    if explicit is not None and explicit != document_date:
        raise ReportError(where + ': дата документа расходится с источниками проверки')
    if document_date is not None:
        checked['document_date'] = document_date
    return normalized


def table(raw, key, sources, where):
    rows, contract_ids = [], set()
    for i,row in enumerate(sequence(raw,where)):
        label = f'{where}[{i}]'
        if key == 'contracts' and isinstance(row, dict) and 'contract_id' in row:
            contract_id = text(row['contract_id'], label+'.contract_id')
            if contract_id.strip() != contract_id or contract_id in contract_ids:
                raise ReportError(label+': требуется уникальный идентификатор договора')
            contract_ids.add(contract_id)
            entry = fields({k: v for k, v in row.items() if k != 'contract_id'}, TABLES[key], sources, label)
            rows.append({'contract_id': contract_id, **entry})
        else:
            rows.append(fields(row, TABLES[key], sources, label))
    return rows


def image(raw,sources,where):
    obj(raw,{'path','caption','kind','sources','album_focus','scope'},where)
    if raw.get('scope', 'property') not in ('property', 'building'):
        raise ReportError(where+': нужна привязка property или building')
    if 'album_focus' in raw:
        focus = raw['album_focus']
        if raw.get('kind') != 'photo' or type(focus) not in (int,float) or not 0 <= focus <= 1:
            raise ReportError('Кадрирование доступно для фото, положение от 0 до 1')
    text(raw.get('path'),where+'.path');text(raw.get('caption'),where+'.caption')
    if raw.get('kind') not in {'photo','render','inspection'}:raise ReportError(where+': нужен тип photo, render или inspection')
    refs=sequence(raw.get('sources',[]),where+'.sources')
    if not refs or any(not isinstance(r,str) or r not in sources for r in refs):
        raise ReportError(where+': изображение требует источники')
    return deepcopy(raw)


def presented_documents(raw, sources):
    documents = []
    seen = set()
    for index, entry in enumerate(sequence(raw, 'cover.presented_documents')):
        where = f'cover.presented_documents[{index}]'
        obj(entry, {'source', 'title', 'issuer'}, where)
        reference = text(entry.get('source'), where+'.source')
        if reference not in sources or reference in seen:
            raise ReportError(where+': неизвестный или повторный источник документа')
        seen.add(reference)
        title = text(entry.get('title'), where+'.title')
        bureau = sources[reference].get('credit_report', {}).get('bureau')
        issuer = text(entry['issuer'], where+'.issuer') if 'issuer' in entry else bureau
        if bureau and issuer != bureau:
            raise ReportError(where+': название бюро расходится с источником')
        for label in (title, issuer):
            if label is None:
                continue
            references = re.findall(r'\[([^\[\]]+)\]', label)
            if any(item in sources for item in references) or re.search(r'(?:https?|file)://', label, re.IGNORECASE):
                raise ReportError(where+': укажи название документа без технических ссылок')
        documents.append({'source': reference, 'title': title, **({'issuer': issuer} if issuer else {})})
    return documents


def working_copy(raw, sources):
    """Documentary figures for a working full report, outside the agreed loan model."""
    if raw['mode'] != 'full' or raw.get('publication_version') != 1:
        raise ReportError('Рабочая редакция требует проверяемого полного отчёта')
    data = obj(raw['working_copy'], {'request', 'register', 'accounts', 'documents', 'balances', 'allocations', 'findings', 'references', 'escrow_layout'}, 'working_copy')
    result = {}
    if 'escrow_layout' in data:
        result['escrow_layout'] = deepcopy(data['escrow_layout'])
    if 'documents' in data:
        result['documents'] = deepcopy(obj(data['documents'], {'checks','credit','ledger','statements'}, 'documents'))
    for group, keys in [('request', {'amount', 'months', 'repayment', 'rate'}),
                        ('register', {'amount', 'commission', 'basis', 'escrow_total', 'share', 'first', 'second', 'third', 'area', 'price'}),
                        ('balances', {'sales','vat','profit','loans','bank','account51','debt','detail','payment'})]:
        entries = obj(data.get(group, {}), keys, group)
        result[group] = {key: fact(item, sources, group + '.' + key) for key, item in entries.items()}
    if 'findings' in data:
        result['findings'] = []
        for row in sequence(data['findings'],'findings'):
            obj(row, {'person','topic','conclusion'}, 'findings')
            entry = {'person': text(row.get('person'), 'Участник')}
            for key in ('topic','conclusion'):
                entry[key] = fact(row.get(key),sources,key)
                text(entry[key]['value'],key)
                if entry[key]['status'] != 'confirmed':
                    raise ReportError('Нужны основания вывода по участнику')
            result['findings'].append(entry)
    if 'references' in data:
        result['references'] = [fact(entry,sources,'references')
                                for entry in sequence(data['references'],'references')]
    if 'allocations' in data:
        from decimal import Decimal
        rows = sequence(data['allocations'], 'allocations')
        if not rows or 'basis' not in result['register']:
            raise ReportError('Для распределения средств нужна база до комиссии')
        result['allocations'] = []
        total = Decimal(0)
        for row in rows:
            obj(row, {'item', 'amount'}, 'allocations')
            entry = fields(row, ('item','amount'), sources, 'allocations')
            amount = entry['amount']
            if (entry['item']['status'] != 'confirmed' or amount['status'] != 'confirmed'
                    or type(amount['value']) not in (int,float) or amount['value'] < 0
                    or amount.get('unit') != '₽' or entry['item']['sources'] != amount['sources']):
                raise ReportError('Проверьте назначение, сумму и источник каждой строки реестра')
            text(entry['item']['value'], 'Статья')
            total += Decimal(str(amount['value']))
            result['allocations'].append(entry)
        basis = result['register']['basis']['value']
        if type(basis) not in (int, float) or total != Decimal(str(basis)):
            raise ReportError('Распределение средств не сходится с базой до комиссии')
    accounts = data.get('accounts', {})
    if not isinstance(accounts, dict) or len(accounts) > 3:
        raise ReportError('Допустимо до трёх годовых периодов')
    result['accounts'] = {}
    for year, rows in sorted(accounts.items()):
        if not re.fullmatch(r'[12][0-9]{3}', year) or year > raw['as_of'][:4]:
            raise ReportError('Проверьте год бухгалтерской отчётности')
        obj(rows, dict(STATEMENTS), 'accounts')
        result['accounts'][year] = {key: fact(item, sources, key) for key, item in rows.items()}
    # Balance facts retain their observation date, independently of the PDF date.
    dates = set()
    for key, entry in result['balances'].items():
        day = stamp(entry.get('as_of'), 'Дата сверки')
        if day > raw['as_of']:
            raise ReportError('Сверка позже даты анализа')
        if key != 'payment':
            dates.add(day)
    if len(dates) > 1:
        raise ReportError('Для сверки требуются остатки на одну дату')
    for group in [result['request'], result['register'], result['balances'], *result['accounts'].values()]:
        for key, entry in group.items():
            value = entry['value']
            if entry['status'] != 'confirmed':
                raise ReportError('В рабочую сводку включайте только подтверждённые строки документов')
            if key == 'repayment':
                text(value, 'repayment')
                continue
            if type(value) not in (int, float):
                raise ReportError('Ожидалось число в рабочей сводке: ' + key)
            if key == 'months' and (type(value) is not int or value <= 0):
                raise ReportError('Срок должен быть целым числом месяцев')
            if key in {'amount', 'rate', 'commission'} and value < 0:
                raise ReportError('Отрицательное условие займа: ' + key)
            unit = {'months': 'мес.', 'rate': '%', 'commission': '%', 'share':'%', 'area':'м²'}.get(key, '₽')
            if entry.get('unit') != unit:
                raise ReportError('Проверьте единицу измерения: ' + key)
    reg = result['register']
    if 'share' in reg or 'escrow_total' in reg:
        from decimal import Decimal
        required = {'share','escrow_total','basis','commission','amount'}
        if not required <= reg.keys():
            raise ReportError('Нужны сумма эскроу, доля, база, комиссия и итог')
        values = {k: Decimal(str(reg[k]['value'])) for k in required}
        if (not 0 < values['share'] <= 100 or values['escrow_total'] < 0
                or values['escrow_total']*values['share'] != values['basis']*100
                or values['basis']*(100+values['commission']) != values['amount']*100):
            raise ReportError('Сверьте долю эскроу и сумму с комиссией')
    return result


def normalize(raw, *, default_investor=False):
    """Validate and expand every fixed field. No source observation is inferred."""
    obj(raw,{'schema_version','mode','report_id','title','subject','as_of','demo','sources',
             'escrow','working_copy','sections','properties','persons','methodology','data_status','project_return','generated_at','report_notes','requested_qualifications',
             'appraisal_calculations_version','financial_receipt','financial_compatibility','verified_project','verified_checks','publication_version',
             'composition','participant_observations'},'report')
    if 'composition' in raw and (raw['composition'] != 'investor' or raw.get('mode') != 'full'
                                  or 'escrow' in raw or 'escrow_layout' in raw.get('working_copy', {})):
        raise ReportError('Состав investor доступен для полного отчёта без специального макета эскроу')
    investor = (raw.get('composition') == 'investor' or default_investor and raw.get('mode') == 'full'
                and 'escrow_layout' not in raw.get('working_copy', {}))
    if 'participant_observations' in raw and not investor:
        raise ReportError('Структурированные наблюдения требуют состав investor')
    if 'publication_version' in raw and (type(raw['publication_version']) is not int or raw['publication_version'] != 1):
        raise ReportError('Неизвестная версия публикации отчёта')
    if raw.get('schema_version')!=1:raise ReportError('Требуется schema_version 1')
    if raw.get('mode') not in MODES:raise ReportError('Неизвестный режим отчёта')
    for k in ('report_id','title','subject'):text(raw.get(k),k)
    stamp(raw.get('as_of'),'as_of')
    if not isinstance(raw.get('demo',False),bool):raise ReportError('demo: требуется boolean')
    sources={}
    for s in sequence(raw.get('sources',[]),'sources'):
        obj(s,{'id','title','document_date','obtained_at','checked_at','locator','revision','url','credit_report','participant_scope'},'source')
        for k in ('id','title','locator'):text(s.get(k),'source.'+k)
        if s['id'] in sources:raise ReportError('Повтор идентификатора источника')
        # Legacy inputs keep their dates; an old check does not establish the
        # date of its underlying document or when that document was obtained.
        if s.get('document_date') is not None:
            stamp(s['document_date'],'source.document_date')
            if s['document_date']>raw['as_of']:raise ReportError('Источник датирован позже даты анализа')
        for key in ('obtained_at','checked_at'):
            if s.get(key) is None:continue
            try:
                observed=datetime.fromisoformat(s[key].replace('Z','+00:00'))
                if observed.utcoffset() is None:raise ValueError()
            except (AttributeError,TypeError,ValueError):raise ReportError('source.'+key+': требуется ISO timestamp с часовым поясом') from None
            if observed.date()>date.fromisoformat(raw['as_of']):raise ReportError('Источник получен или проверен позже даты анализа')
        if 'credit_report' in s:
            credit = obj(s['credit_report'], {'bureau', 'person_id'}, 'source.credit_report')
            for key in ('bureau', 'person_id'):
                text(credit.get(key), 'source.credit_report.'+key)
            stamp(s.get('document_date'), 'source.document_date')
        if 'participant_scope' in s:
            from investor_facts import source_scope
            source_scope(s, 'source')
        if 'revision' in s:text(s['revision'],'source.revision')
        if 'url' in s:
            url=text(s['url'],'source.url');parts=urlparse(url)
            if parts.scheme not in {'http','https'} or not parts.netloc or parts.username or parts.password:
                raise ReportError('source.url: требуется публичный HTTP(S) адрес без данных входа')
        sources[s['id']]=deepcopy(s)
    sections=raw.get('sections',{})
    obj(sections,{'cover','project','financial','conclusion','turnover'},'sections')
    out={k:deepcopy(raw[k]) for k in ('schema_version','mode','report_id','title','subject','as_of')}
    if investor:
        out['composition'] = 'investor'
    if 'escrow' in raw:
        out['escrow'] = deepcopy(obj(raw['escrow'], {'numbers','private_terms'},'escrow'))
    if 'working_copy' in raw:
        out['working_copy'] = working_copy(raw, sources)
    if 'financial_receipt' in raw:
        marker = obj(raw['financial_receipt'], {'schema_version', 'sha256'}, 'financial_receipt')
        if (type(marker.get('schema_version')) is not int or marker['schema_version'] != 1
                or not isinstance(marker.get('sha256'), str) or re.fullmatch(r'[0-9a-f]{64}', marker['sha256']) is None
                or raw['mode'] not in {'financial', 'full'}):
            raise ReportError('Недопустимая ссылка на сохранённый финансовый расчёт')
        out['financial_receipt'] = deepcopy(marker)
    if 'financial_compatibility' in raw:
        if raw['financial_compatibility'] != 'archived':
            raise ReportError('financial_compatibility: допустимо archived')
        out['financial_compatibility'] = 'archived'
    out['report_notes']=[text(x,'report_notes') for x in sequence(raw.get('report_notes',[]),'report_notes')]
    if 'generated_at' in raw:
        try:
            generated=datetime.fromisoformat(raw['generated_at'].replace('Z','+00:00'))
            if generated.utcoffset() is None:raise ValueError()
        except (AttributeError,TypeError,ValueError):raise ReportError('generated_at: требуется ISO timestamp с часовым поясом') from None
        out['generated_at']=raw['generated_at']
    out['requested_qualifications'] = []
    for i, qualification in enumerate(sequence(raw.get('requested_qualifications', []), 'requested_qualifications')):
        where = f'requested_qualifications[{i}]'
        paragraph = text(qualification, where)
        if len(paragraph) > 2000 or '\n' in paragraph or '\t' in paragraph:
            raise ReportError(where + ': нужен один абзац не длиннее 2000 символов')
        out['requested_qualifications'].append(paragraph)
    out.update(demo=raw.get('demo',False),sources=list(sources.values()),sections={},properties=[],persons=[])
    for key in ('cover','project','financial','conclusion','turnover'):
        s=sections.get(key,{})
        extras={'cover':{'documents','presented_documents','image'},'project':{'budget','milestones','budget_complete','coverage'},'financial':{'kind','periods','balance_dates','statements','cashflow','current_debt','ratios','ip_input','review','verified_calculations','investor_sheet','bank_flows'},'conclusion':{'obligations'},'turnover':{'monthly','contracts','monthly_complete','receipts_average'}}[key]
        obj(s,{'fields'}|extras,'sections.'+key)
        raw_fields = s.get('fields', {})
        investor_fields = {'project': ('planned_amount', 'planned_term'), 'cover': ('security_terms',)}
        optional = investor_fields.get(key, ()) if investor else ()
        field_names = FIELDS[key] + tuple(field for field in optional if field in raw_fields)
        entry = {'fields': fields(raw_fields, field_names, sources, key + '.fields')}
        if key == 'financial' and 'commission' not in raw_fields:
            entry['fields'].pop('commission')
        if key=='cover':
            security = entry['fields'].get('security_terms')
            if security and security['status'] != 'missing' and (security['status'] != 'confirmed'
                    or not isinstance(security['value'], str)):
                raise ReportError('Существенные условия обеспечения требуют подтверждённый текст договора')
            entry['documents']=[fact(x,sources,'cover.documents') for x in sequence(s.get('documents',[]),'documents')]
            if 'presented_documents' in s:
                entry['presented_documents'] = presented_documents(s['presented_documents'], sources)
            entry['image']=image(s['image'],sources,'cover.image') if s.get('image') is not None else None
        if key in {'project','conclusion','turnover'}:
            for tbl in extras-{'monthly_complete','budget_complete','receipts_average'}:entry[tbl]=table(s.get(tbl,[]),tbl,sources,key+'.'+tbl)
            if key == 'project' and 'coverage' not in s:
                entry.pop('coverage',None)
            if key == 'project' and 'budget_complete' in s:
                if type(s['budget_complete']) is not bool:
                    raise ReportError('project.budget_complete требует логическое значение')
                entry['budget_complete'] = s['budget_complete']
            if key=='turnover':
                if not isinstance(s.get('monthly_complete',False),bool):raise ReportError('monthly_complete: требуется boolean')
                entry['monthly_complete']=s.get('monthly_complete',False)
                entry['receipts_average'] = fact(s.get('receipts_average'), sources, 'turnover.receipts_average')
        if key=='financial':
            if 'bank_flows' in s:
                if not investor:
                    raise ReportError('Сверка оборотов требует состав investor')
                from investor_flows import reference
                entry['bank_flows'] = reference(s['bank_flows'], out)
            if 'investor_sheet' in s:
                if not investor:
                    raise ReportError('Готовый лист требует состав investor')
                from investor_facts import sheet
                entry['investor_sheet'] = sheet(s['investor_sheet'], out)
            entry['review']=None
            if s.get('review') is not None:
                from financial_page import normalize_review
                entry['review']=normalize_review(s['review'],sources,raw,fact,ReportError)
            entry['kind']=s.get('kind','company')
            if entry['kind'] not in {'company','ip'}:raise ReportError('financial.kind: company или ip')
            periods=s.get('periods',[None]*3)
            if not isinstance(periods,list) or len(periods)!=3:raise ReportError('financial.periods: три периода')
            entry['periods']=[fact(x,sources,'financial.periods') for x in periods]
            balance_dates=s.get('balance_dates',[None]*3)
            if not isinstance(balance_dates,list) or len(balance_dates)!=3:raise ReportError('financial.balance_dates: три даты')
            entry['balance_dates']=[fact(x,sources,'financial.balance_dates') for x in balance_dates]
            for f in entry['balance_dates']:
                if f['value'] is not None:
                    stamp(f['value'],'financial.balance_dates')
                    if f['value']>raw['as_of']:raise ReportError('Дата баланса позже даты анализа')
            obj(s.get('statements',{}),[k for k,_ in STATEMENTS],'statements')
            entry['statements']={}
            for k,_ in STATEMENTS:
                vals=s.get('statements',{}).get(k,[None]*3)
                if not isinstance(vals,list) or len(vals)!=3:raise ReportError(k+': три значения')
                entry['statements'][k]=[fact(v,sources,'statements.'+k) for v in vals]
            for k,spec in [('cashflow',CASHFLOW),('current_debt',CURRENT_DEBT)]:
                entry[k]=fields(s.get(k,{}),[x for x,_ in spec],sources,'financial.'+k)
            obj(s.get('ratios',{}),[x for x,_ in RATIOS],'ratios')
            entry['ratios']={k:fields(s.get('ratios',{}).get(k,{}),('before','after'),sources,'ratios.'+k) for k,_ in RATIOS}
            if entry['kind']=='ip':
                native=s.get('ip_input')
                if native is not None:
                    if not isinstance(native,dict):raise ReportError('financial.ip_input: требуется объект сохранённой формы ИП')
                    for source in sequence(native.get('sources',[]),'financial.ip_input.sources'):
                        if not isinstance(source,dict) or source.get('id') not in sources:
                            raise ReportError('Источник формы ИП отсутствует в общем реестре')
                entry['ip_input']=deepcopy(native)
        out['sections'][key]=entry
    for i,p in enumerate(sequence(raw.get('properties',[]),'properties')):
        obj(p,{'id','name','fields','debt_chart','photos','valuation'},'property')
        for k in ('id','name'):text(p.get(k),'property.'+k)
        v=p.get('valuation',{});obj(v,{'fields','analogs','adjustments','calculations','verified_calculation'},'valuation')
        property_fields = p.get('fields', {})
        reported = ('reported_market_value', 'reported_valuation_date')
        extra_fields = tuple(key for key in reported if key in property_fields)
        if extra_fields and not investor:
            raise ReportError('Документальная рыночная стоимость требует состав investor')
        if extra_fields and set(extra_fields) != set(reported):
            raise ReportError('Документальная рыночная стоимость требует дату отчёта оценщика')
        out['properties'].append({'id':p['id'],'name':p['name'],
            'fields':fields(property_fields,FIELDS['property'] + extra_fields,sources,'property.fields'),
            'debt_chart':table(p.get('debt_chart',[]),'debt_chart',sources,'property.debt_chart'),
            'photos':[image(x,sources,'property.photos') for x in sequence(p.get('photos',[]),'photos')],
            'valuation':{'fields':fields(v.get('fields',{}),FIELDS['valuation'],sources,'valuation.fields'),
              **{k:table(v.get(k,[]),k,sources,'valuation.'+k) for k in ('analogs','adjustments','calculations')}}})
        if 'verified_calculation' in v:
            out['properties'][-1]['valuation']['verified_calculation'] = deepcopy(v['verified_calculation'])
    if 'publication_version' in raw:
        out['publication_version'] = raw['publication_version']
    if 'appraisal_calculations_version' in raw:
        out['appraisal_calculations_version'] = raw['appraisal_calculations_version']
    for p in sequence(raw.get('persons',[]),'persons'):
        obj(p,{'id','name','kind','roles','identifier','score','score_max','checks'},'person')
        for k in ('id','name'):text(p.get(k),'person.'+k)
        if p.get('kind') not in {'legal','person','ip'}:raise ReportError('person.kind: legal, person или ip')
        roles=sequence(p.get('roles',[]),'roles')
        for role in roles:text(role,'role')
        route=ROUTES['legal' if p['kind']=='legal' else 'person']
        checks=p.get('checks',{});obj(checks,[k for k,_ in route],'checks')
        entry={k:deepcopy(p[k]) for k in ('id','name','kind')}
        entry.update(roles=roles,identifier=fact(p.get('identifier'),sources,'identifier'),score=fact(p.get('score'),sources,'score'))
        maximum=p.get('score_max',999)
        if isinstance(maximum,bool) or not isinstance(maximum,int) or maximum<=0:raise ReportError('score_max: положительное целое')
        entry['score']=normalize_score(entry['score'],sources,entry['id'])
        score=entry['score']['value']
        if score is not None and (not isinstance(score,(int,float)) or not 0<=score<=maximum):raise ReportError('Рейтинг за пределами шкалы бюро')
        entry['score_max']=maximum
        entry['checks'] = {k: check_fields(checks.get(k, {}), sources, 'checks.' + k) for k, _ in route}
        out['persons'].append(entry)
    for key in ('properties','persons'):
        ids=[x['id'] for x in out[key]]
        if len(ids)!=len(set(ids)):raise ReportError('Повтор id '+key)
    if 'participant_observations' in raw:
        from investor_facts import normalize as normalize_observations
        out['participant_observations'] = normalize_observations(raw['participant_observations'], out)
    if 'methodology' in raw:
        obj(raw['methodology'],{'legal','person'},'methodology')
        for k,v in raw['methodology'].items():
            if not isinstance(v,str) or v not in sources:raise ReportError('methodology: требуется id источника с ревизией')
            if not sources[v].get('revision'):raise ReportError('methodology: не указана ревизия')
        out['methodology']=deepcopy(raw['methodology'])
    if 'verified_checks' in raw:
        out['verified_checks'] = deepcopy(raw['verified_checks'])
    if 'verified_project' in raw and 'project_return' not in raw:
        raise ReportError('Проверяемые проектные показатели требуют условий проектного возврата')
    if 'project_return' in raw:
        from project_return import calculate, apply, ProjectReturnError
        try:
            result=calculate(raw['project_return'],sources,fact)
        except ProjectReturnError as error:
            raise ReportError(str(error)) from error
        project = deepcopy(raw['project_return'])
        project['valuations'] = {
            key: fact(entry, sources, 'valuations.'+key)
            for key, entry in project['valuations'].items()
        }
        out['project_return'] = project
        if 'verified_project' in raw:
            from verified_sections import verify_project

            try:
                verify_project(raw, out, result, sources)
            except ValueError as error:
                raise ReportError(str(error)) from error
            out['verified_project'] = deepcopy(raw['verified_project'])
        apply(out,result)
    def numeric(f,where):
        if f['value'] is not None and (isinstance(f['value'],bool) or not isinstance(f['value'],(int,float))):
            raise ReportError(where+': требуется число, неизвестное значение передайте null')
    financial=out['sections']['financial']
    calculations = sections.get('financial', {}).get('verified_calculations')
    before = financial['ratios']['debt_equity']['before']
    if calculations is not None:
        from verified_calculation import RULE, balance_equity, canonical, report_fact, verify

        obj(calculations, {RULE}, 'financial.verified_calculations')
        review = financial['review']
        if RULE not in calculations or raw['mode'] not in {'financial', 'full'} or not review or review['accounting_mode'] != 'corporate':
            raise ReportError('Процентный долг / капитал требует финансового расчёта для режима с бухгалтерским учётом')
        try:
            receipt = verify(calculations[RULE])
            snapshot = receipt['snapshot']
            if snapshot['borrower_id'] != review['borrower']['inn'] or snapshot['assessment_date'] != raw['as_of']:
                raise ReportError('Коэффициент долг / капитал рассчитан для другой даты или заёмщика')
            for sid, source in snapshot['sources'].items():
                if sources.get('FIN-' + sid, {}).get('locator') != source['locator']:
                    raise ReportError('Источник коэффициента долг / капитал не совпадает с реестром отчёта')
            current_equity = balance_equity(financial, snapshot['inputs']['as_of'])
            if any(item not in snapshot['balance_equity'] for item in current_equity):
                raise ReportError('Изменился капитал в финансовой таблице. Пересчитайте коэффициент')
            if canonical(before) != canonical(report_fact(receipt)):
                raise ReportError('Коэффициент долг / капитал не совпадает с проверенным результатом')
        except ValueError as error:
            raise ReportError(str(error)) from error
        financial['verified_calculations'] = {RULE: receipt}
    elif raw['mode'] in {'financial', 'full'} and (before['value'] is not None or 'derivation' in before):
        raise ReportError('Коэффициент долг / капитал требует сохранённого расчёта')
    if financial['review'] is not None:
        from financial_page import reconcile_terms
        for key in ('rate', 'term'):
            cover_fields = out['sections']['cover']['fields']
            try:
                entry = reconcile_terms(key, cover_fields[key], financial['fields'][key])
            except ValueError as error:
                raise ReportError(str(error)) from error
            cover_fields[key] = financial['fields'][key] = entry
    numeric(out['sections']['turnover']['receipts_average'], 'turnover.receipts_average')
    for key,values in financial['statements'].items():
        for f in values:numeric(f,'statements.'+key)
    for group in ('cashflow','current_debt'):
        for key,f in financial[group].items():numeric(f,group+'.'+key)
    for key,pair in financial['ratios'].items():
        for f in pair.values():numeric(f,'ratios.'+key)
    for p in out['properties']:
        for key in ('area','market_value','pledge_value'):numeric(p['fields'][key],'property.'+key)
        if 'reported_market_value' in p['fields']:
            market = p['fields']['reported_market_value']
            observed = p['fields']['reported_valuation_date']
            numeric(market, 'property.reported_market_value')
            if market['status'] != observed['status'] or market['status'] not in {'confirmed', 'missing'}:
                raise ReportError('Документальная рыночная стоимость и её дата должны быть подтверждены вместе')
            if market['status'] == 'confirmed':
                if market['value'] < 0 or stamp(observed['value'], 'property.reported_valuation_date') > raw['as_of']:
                    raise ReportError('Недопустимая документальная рыночная стоимость или дата')
                if not set(market['sources']) & set(observed['sources']):
                    raise ReportError('Для стоимости и даты нужен общий источник отчёта оценщика')
        for row in p['debt_chart']:
            for key in ('debt','market','pledge'):numeric(row[key],'debt_chart.'+key)
            if row['date']['value'] is not None:stamp(row['date']['value'],'debt_chart.date')
        for group,keys in (('analogs',('area','price','unit_price')),('adjustments',('percent','amount')),
                           ('calculations',('original_unit','percent','amount','adjusted_unit'))):
            for row in p['valuation'][group]:
                for key in keys:numeric(row[key],group+'.'+key)
    def audit_dates(x):
        if isinstance(x,dict):
            if 'status' in x and 'as_of' in x and x['as_of']>raw['as_of']:
                raise ReportError('Дата факта позже даты анализа')
            for v in x.values():audit_dates(v)
        elif isinstance(x,list):
            for v in x:audit_dates(v)
    audit_dates(out)
    def incomplete(x):
        if isinstance(x,dict):
            if 'status' in x and x['status'] in {'missing','unverified','conflicting'}:return True
            return any(incomplete(v) for v in x.values())
        if isinstance(x,list):return any(incomplete(v) for v in x)
        return False
    project_fields = out['sections']['project']['fields']
    if 'planned_amount' in project_fields:
        numeric(project_fields['planned_amount'], 'project.planned_amount')
    for key in ('planned_amount', 'planned_term'):
        planned = project_fields.get(key)
        if planned and planned['status'] == 'confirmed' and not planned.get('as_of'):
            raise ReportError('Плановое условие финансирования требует дату исходного плана')
    for section in ('project','conclusion'):
        for key in ('sale_on_time_balance','late_sale_balance'):numeric(out['sections'][section]['fields'][key],section+'.'+key)
    for group,keys in (('monthly',('receipts','principal_paid','interest_paid')),('contracts',('amount','received','balance'))):
        for row in out['sections']['turnover'][group]:
            for key in keys:numeric(row[key],group+'.'+key)
    monthly=out['sections']['turnover']['monthly']
    if out['sections']['turnover']['monthly_complete']:
        stamps=[]
        for row in monthly:
            m=row['month']['value']
            if not isinstance(m,str) or not re.fullmatch(r'\d{4}-\d{2}',m):raise ReportError('Полные месяцы задаются YYYY-MM')
            stamp(m+'-01','monthly.month');year,month=map(int,m.split('-'));stamps.append(year*12+month)
            if m>raw['as_of'][:7]:raise ReportError('Исторический оборот за будущий месяц')
            if m==raw['as_of'][:7]:raise ReportError('Текущий незавершённый месяц не входит в полное окно')
        if not stamps or stamps!=list(range(stamps[0],stamps[-1]+1)):raise ReportError('Полное окно требует непрерывные уникальные месяцы')
    mode=out['mode']
    financial_relevant=financial
    if financial.get('review') is not None:
        # The balance and IP term scenario have their own evidence and can be
        # partial independently from the fixed six-month report requirements.
        review = {key: item for key, item in financial['review'].items() if key not in {'debt_balance', 'ip_load'}}
        financial_relevant={'review':review,'fields':{k:financial['fields'][k] for k in ('amount','rate','term')}}
        if 'verified_calculations' in financial:
            financial_relevant['debt_equity_before'] = financial['ratios']['debt_equity']['before']
        if financial['review']['accounting_mode']=='corporate':
            # Two mandatory annual periods; an absent optional current period is not a document gap.
            count=3 if financial['periods'][2]['value'] is not None or financial['balance_dates'][2]['value'] is not None or any(v[2]['value'] is not None for v in financial['statements'].values()) else 2
            financial_relevant.update(periods=financial['periods'][:count],balance_dates=financial['balance_dates'][:count],
                statements={k:v[:count] for k,v in financial['statements'].items()})
    relevant=({'financial':financial_relevant} if mode=='financial' and financial.get('review') is not None else
              {'financial':(financial['ip_input'] if financial['ip_input'] is not None else missing()) if financial['kind']=='ip' else financial} if mode=='financial' else
              {'properties':out['properties']} if mode=='property' else
              {'persons':out['persons']} if mode=='borrower' else out)
    if mode=='full' and financial.get('review') is not None:
        relevant={**out,'sections':{**out['sections'],'financial':financial_relevant}}
    absent=(mode in {'property','full'} and not out['properties']) or (mode in {'borrower','full'} and not out['persons'])
    review_incomplete=mode in {'financial','full'} and financial.get('review') is not None and not financial['review']['complete']
    unresolved_observations = False
    if 'participant_observations' in out:
        from investor_facts import has_unresolved_observations
        unresolved_observations = has_unresolved_observations(out['participant_observations'])
    out['data_status']='insufficient' if absent or review_incomplete or unresolved_observations or incomplete(relevant) else 'documented'
    return out
