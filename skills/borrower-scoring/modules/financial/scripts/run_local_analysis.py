#!/usr/bin/env python3
"""Run selected local analysis stages and publish a coherent reviewed-input bundle."""
from __future__ import annotations

import argparse
import copy
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import shutil
import platform
import sys
import tempfile
import uuid

from check_terminology import check_payload, check_file

VERSION='local-analysis-runner-1.0'
REQUIRED=('borrower','loan','annual_statements','trial_balance','debt','statements')


def decode_json(raw):
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ValueError('Повторяющийся ключ JSON: '+key)
            result[key]=value
        return result
    def constant(value):raise ValueError('Нечисловая константа JSON: '+value)
    return json.loads(raw,object_pairs_hook=unique,parse_constant=constant)


def encode(value):
    return json.dumps(value,ensure_ascii=False,indent=2,sort_keys=True,allow_nan=False)+'\n'


def write_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(encode(value),encoding='utf-8')


def validate_attempt_target(path):
    if path.exists():
        try:previous=decode_json(path.read_text(encoding='utf-8'))
        except (OSError,ValueError,UnicodeError) as exc:raise UnsafePath('attempt.json уже занят посторонним исходным файлом') from exc
        if not isinstance(previous,dict) or previous.get('schema_version')!=VERSION or previous.get('status') not in {'success','failed','stopped'}:
            raise UnsafePath('attempt.json уже занят посторонним исходным файлом')


def atomic_json(path,value):
    path=Path(path)
    if path.name=='attempt.json':validate_attempt_target(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile('w',encoding='utf-8',dir=path.parent,delete=False) as stream:
        stream.write(encode(value));temporary=stream.name
    os.replace(temporary,path)


class UnsafePath(ValueError):
    pass


def configured_paths(case):
    paths=[case.get('report_input')]+case.get('source_files',[])
    paths.extend(s['file'] for s in case.get('sources',[]) if isinstance(s,dict) and isinstance(s.get('file'),str))
    steps=case.get('steps',{})
    paths.extend(steps.get(key) for key in ('debt_register','loan_schedule','account_51'))
    unified=steps.get('financial_report',{})
    if isinstance(unified,dict):paths.extend(unified.get(key) for key in ('input', 'debt_equity', 'statement_facts', 'contract_receipts'))
    flow=steps.get('cashflow',{})
    if isinstance(flow,dict):
        paths.append(flow.get('input'))
        if isinstance(flow.get('imports',[]),list):
            for item in flow.get('imports',[]):
                if isinstance(item,dict):paths.extend(item.get(k) for k in ('path','profile'))
    if isinstance(steps.get('pdf_extractions',[]),list):
        paths.extend(item.get('path') for item in steps.get('pdf_extractions',[]) if isinstance(item,dict))
    return [path for path in paths if isinstance(path,str)]


def protect_paths(case_path,work,case):
    validate_attempt_target(work/'attempt.json')
    paths=[case_path]+[case_path.parent/path for path in configured_paths(case)]
    if any(path.resolve().is_relative_to(work) for path in paths):
        raise UnsafePath('Входные файлы и объявленные источники должны находиться вне WORKDIR')
    if any((work/name).is_symlink() for name in ('current','backups','attempts','attempt.json','cache')):
        raise UnsafePath('Управляемые пути WORKDIR не могут быть символическими ссылками')


def nonempty(value,label):
    if not isinstance(value,str) or not value.strip():raise ValueError(label+': требуется непустая строка')


def source_ids(sources):
    if not isinstance(sources,list):raise ValueError('sources: требуется массив')
    ids=set()
    for source in sources:
        if not isinstance(source,dict):raise ValueError('source: требуется объект')
        for key in ('id','file','locator'):nonempty(source.get(key),'source.'+key)
        if source['id'] in ids:raise ValueError('sources: повтор идентификатора '+source['id'])
        ids.add(source['id'])
    return ids


def validate_case(case):
    required={'schema_version','case_id','mode','borrower','assessment_date','scope','sources','render_pdf','steps'}
    if not isinstance(case,dict) or required-set(case) or set(case)-required-{'intake','financial_documents','report_input','source_files','fictional','conclusion_draft','informational_pdf'}:
        raise ValueError('case: отсутствующие или неподдерживаемые поля')
    if case['schema_version']!=VERSION:raise ValueError('Неподдерживаемая schema_version')
    if case['mode'] not in {'corporate','ip'}:raise ValueError('mode: нужен corporate или ip')
    nonempty(case['case_id'],'case_id');nonempty(case['scope'],'scope')
    borrower=case['borrower']
    if not isinstance(borrower,dict) or set(borrower)!={'name','inn'}:raise ValueError('borrower: нужны name и inn')
    nonempty(borrower['name'],'borrower.name')
    inn=borrower['inn']
    if not isinstance(inn,str) or not inn.isascii() or not inn.isdigit() or len(inn) not in ({12} if case['mode']=='ip' else {10,12}):
        raise ValueError('borrower.inn: нужен явный ИНН выбранного заёмщика')
    if not isinstance(case['assessment_date'],str) or date.fromisoformat(case['assessment_date']).isoformat()!=case['assessment_date']:
        raise ValueError('assessment_date: нужна дата YYYY-MM-DD')
    refs=source_ids(case['sources'])
    if type(case['render_pdf']) is not bool:raise ValueError('render_pdf: нужен логический признак')
    if case.get('report_input') is not None:nonempty(case['report_input'],'report_input')
    if type(case.get('fictional',False)) is not bool:raise ValueError('fictional: нужен логический признак')
    steps = case['steps']
    if not isinstance(steps, dict) or set(steps) - {'cashflow', 'debt_register', 'loan_schedule', 'pdf_extractions',
            'obligation_calendar', 'historical_cashflow', 'coverage', 'financial_report', 'ip_target_report', 'account_51'}:
        raise ValueError('steps: неподдерживаемые этапы')
    target = 'ip_target_report' in steps
    if case['render_pdf'] and not {'financial_report', 'ip_target_report'}.intersection(steps):
        raise ValueError('Для выпуска PDF нужен проверяемый финансовый этап financial_report или ip_target_report')
    if case.get('report_input') and {'financial_report', 'ip_target_report'}.intersection(steps):
        raise ValueError('Выберите один финансовый макет')
    if target and (case['mode'] != 'ip' or 'financial_report' in steps or 'loan_schedule' in steps
                   or not {'cashflow', 'debt_register'} <= set(steps)):
        raise ValueError('ip_target_report: нужен отдельный отчёт ИП с этапами cashflow и debt_register')
    if target and any('sha256' not in item for item in case['sources']):
        raise ValueError('ip_target_report: у каждого источника CASE нужен SHA256')
    if type(case.get('informational_pdf', False)) is not bool:
        raise ValueError('informational_pdf: нужен логический признак')
    if case.get('informational_pdf') and (not case['render_pdf'] or 'financial_report' not in steps):
        raise ValueError('informational_pdf: нужны financial_report и render_pdf')
    if type(case.get('conclusion_draft', False)) is not bool:
        raise ValueError('conclusion_draft: нужен логический признак')
    if case.get('conclusion_draft'):
        settings = case['steps'].get('financial_report')
        if (case['mode'] != 'corporate' or len(inn) != 10 or case['render_pdf'] or case.get('report_input')
                or not {'debt_register', 'account_51'} <= set(case['steps'])
                or not isinstance(settings, dict) or not settings.get('statement_facts')):
            raise ValueError('conclusion_draft: нужны ЮЛ, financial_report со statement_facts, debt_register и account_51, без выпуска PDF')
    if 'account_51' in case['steps']:
        nonempty(case['steps']['account_51'], 'account_51')
        if not case.get('conclusion_draft'):
            raise ValueError('account_51: этап доступен в conclusion_draft')
    if not isinstance(case.get('source_files',[]),list):raise ValueError('source_files: требуется массив')
    for path in case.get('source_files',[]):nonempty(path,'source_files')
    if case['mode']=='corporate' and 'intake' in case:
        intake=case['intake']
        if not isinstance(intake,dict) or set(intake)-{'reviewed_by','checks'}:raise ValueError('intake: неверные поля')
        if 'reviewed_by' in intake:nonempty(intake['reviewed_by'],'intake.reviewed_by')
        checks=intake.get('checks',[])
        if not isinstance(checks,list):raise ValueError('intake.checks: требуется массив')
        seen=set()
        for item in checks:
            if not isinstance(item,dict) or set(item)-{'id','status','sources','borrower_request','creditor_question'}:
                raise ValueError('intake.check: неверные поля')
            if item.get('id') not in REQUIRED or item['id'] in seen:raise ValueError('intake: неизвестный или повторный пункт')
            seen.add(item['id'])
            if item.get('status') not in {'confirmed','missing','conflicting'}:raise ValueError('intake: неизвестный статус')
            links=item.get('sources',[])
            if not isinstance(links,list) or any(not isinstance(s,str) or s not in refs for s in links) or len(set(links))!=len(links) or item['status']=='confirmed' and not links:
                raise ValueError('intake: нужны действующие источники подтверждённого пункта')
            for key in ('borrower_request','creditor_question'):
                if key in item:nonempty(item[key],'intake.'+key)
            if item['id']=='loan' and 'borrower_request' in item:raise ValueError('Условия нового займа относятся к вопросам кредитору')


class Inputs:
    def __init__(self,base,stage,work):
        self.base=base;self.stage=stage;self.work=work;self.records=[];self.seen={};self.source_paths={}

    def resolve(self,path):
        source=Path(path)
        return (self.base/source).resolve() if not source.is_absolute() else source.resolve()

    def capture(self,source,raw):
        source=self.resolve(source)
        if source.is_relative_to(self.work):raise UnsafePath('Входные файлы должны находиться вне рабочего каталога: '+str(source))
        if source not in self.seen:
            relative=Path('snapshots')/(str(len(self.records)).zfill(3)+'-'+source.name)
            destination=self.stage/relative;destination.parent.mkdir(parents=True,exist_ok=True);destination.write_bytes(raw)
            self.seen[source]=raw
            self.records.append({'path':str(source),'sha256':hashlib.sha256(raw).hexdigest(),'snapshot':relative.as_posix()})
        return self.seen[source]

    def read(self,path):
        source=self.resolve(path)
        return self.seen[source] if source in self.seen else self.capture(source,source.read_bytes())

    def protect_sources(self,sources,origin):
        if not isinstance(sources,list):return
        for source in sources:
            if isinstance(source,dict) and isinstance(source.get('file'),str):
                path=Path(source['file'])
                resolved=(self.resolve(origin).parent/path).resolve() if not path.is_absolute() else path.resolve()
                if resolved.is_relative_to(self.work):raise UnsafePath('Объявленный исходный документ находится внутри WORKDIR: '+str(resolved))
                if isinstance(source.get('id'),str):
                    old=self.source_paths.get(source['id'])
                    if old is not None and old!={'source':source,'path':resolved}:raise ValueError('Различающееся происхождение source ID '+source['id'])
                    self.source_paths[source['id']]={'source':copy.deepcopy(source),'path':resolved}
        verify_versions(sources,self)

    def json(self,path):
        return decode_json(self.read(path).decode('utf-8-sig'))

    def snapshot_reference(self, path):
        resolved = str(self.resolve(path))
        record = next(item for item in self.records if item['path'] == resolved)
        return {'path': record['snapshot'], 'sha256': record['sha256']}


def inline_input(value, case):
    if 'sources' in value:
        raise ValueError('Источники встроенного реестра объявляются только в CASE.sources')
    return {**copy.deepcopy(value), 'sources': copy.deepcopy(case['sources'])}


def report_context(case,report):
    if not isinstance(report,dict):raise ValueError('report_input: требуется объект')
    expected={'1.0'} if case['mode']=='corporate' else {'ip-investor-3.0','ip-investor-3.1'}
    if report.get('schema_version') not in expected:raise ValueError('report_input не соответствует выбранному порядку')
    name=report.get('company',{}).get('name') if case['mode']=='corporate' else report.get('borrower_name')
    if name!=case['borrower']['name']:raise ValueError('report_input: наименование заёмщика отличается от case')
    if case['mode']=='ip' and report.get('inn')!=case['borrower']['inn']:raise ValueError('report_input: ИНН отличается от case')
    if report.get('assessment_date')!=case['assessment_date']:raise ValueError('report_input: дата проверки отличается от case')


class StageFailure(ValueError):
    def __init__(self,result):
        self.details=result
        super().__init__('Этап вернул ошибку: '+encode(result.get('issues') or result.get('audit',{}).get('issues') or result.get('errors') or result.get('unresolved') or result.get('unresolved_matches') or 'см. детали'))


def merge_sources(left,right):
    source_ids(left);source_ids(right)
    result=copy.deepcopy(left);by_id={source['id']:source for source in result}
    for source in right:
        if source['id'] in by_id:
            if by_id[source['id']]!=source:raise ValueError('Разное происхождение source ID '+source['id'])
        else:
            result.append(copy.deepcopy(source));by_id[source['id']]=source
    return result


def merge_bank_import(flow, imported):
    if flow is None:
        return copy.deepcopy(imported)
    flow['sources'] = merge_sources(flow['sources'], imported['sources'])
    accounts = {account['account']: account for account in flow['accounts']}
    for account in imported['accounts']:
        number = account['account']
        if number not in accounts:
            flow['accounts'].append(copy.deepcopy(account))
            accounts[number] = account
        elif accounts[number] != account:
            raise ValueError('Противоречащие сведения о владельце счёта')
    flow['operations'] += copy.deepcopy(imported['operations'])
    coverages = (flow['coverage'], imported['coverage'])
    complete = all(coverage['complete'] for coverage in coverages)
    missing = sorted({month for coverage in coverages for month in coverage.get('missing_months', [])})
    flow['coverage'] = {'complete': complete}
    if missing and all(coverage['complete'] or 'missing_months' in coverage for coverage in coverages):
        flow['coverage']['missing_months'] = missing
    return flow


def add_bank_loads(loads, new_loads):
    for load in new_loads:
        previous = next((old for old in loads if old['id'] == load['id']), None)
        if previous is None:
            loads.append(copy.deepcopy(load))
        elif previous != load:
            raise ValueError('Противоречащая версия загрузки')


def patch_report(report,patch,sources):
    report['sources']=merge_sources(report.get('sources',[]),sources)
    patch=copy.deepcopy(patch)
    report['sources']=merge_sources(report['sources'],patch.pop('sources',[]))
    def update(target,values):
        for key,value in values.items():
            if isinstance(value,dict) and isinstance(target.get(key),dict):update(target[key],value)
            else:target[key]=copy.deepcopy(value)
    update(report,patch)


def save_stage(stage,name,result,stages,success=None):
    write_json(stage/'stages'/(name+'.json'),result)
    if success is False or result.get('ok') is False:raise StageFailure(result)
    stages.append({'name':name,'status':'completed'})


def observed_source(source,inputs):
    origin=inputs.source_paths.get(source['id'])
    raw=inputs.seen.get(origin['path'] if origin is not None else inputs.resolve(source['file']))
    return {'source':copy.deepcopy(source),'observed_sha256':hashlib.sha256(raw).hexdigest() if raw is not None else None}


def verify_versions(sources,inputs,loads=()):
    by_id={source['id']:source for source in sources if isinstance(source,dict) and isinstance(source.get('id'),str)}
    claims=[(source['id'],source['sha256']) for source in by_id.values() if 'sha256' in source]
    claims.extend((load.get('source'),load.get('sha256')) for load in loads if isinstance(load,dict))
    for sid,expected in claims:
        if sid not in by_id:continue
        if not isinstance(expected,str) or len(expected)!=64 or any(c not in '0123456789abcdefABCDEF' for c in expected):raise ValueError('Неверный объявленный SHA256 источника '+sid)
        actual=observed_source(by_id[sid],inputs)['observed_sha256']
        if actual is not None and expected.lower()!=actual:raise ValueError('Объявленный SHA256 источника '+sid+' расходится с реально выбранной версией; обновите подготовленные данные и решения')


def decision_contexts(flow,decisions,case,inputs):
    from check_cashflow import date_value, operation_fingerprint
    rows={row['id']:row for row in flow['operations']}
    accounts={account['account']:account for account in flow['accounts']}
    sources={source['id']:source for source in flow['sources']}
    previous=inputs.work/'current/stages/transfers.json'
    old=[]
    if previous.exists():
        manifest=json.loads((inputs.work/'current/manifest.json').read_text(encoding='utf-8'))
        if manifest.get('artifacts',{}).get('stages/transfers.json')!=hashlib.sha256(previous.read_bytes()).hexdigest():
            raise ValueError('Нарушена целостность сохранённого контекста решений, восстановите согласованный предыдущий комплект')
        old=json.loads(previous.read_text(encoding='utf-8')).get('runner_decision_contexts',[])
    old_contexts={item['signature']:item['context_sha256'] for item in old}
    contexts=[]
    for decision in decisions:
        ids=decision.get('operation_ids',[])
        if len(ids)!=2 or any(uid not in rows for uid in ids):continue
        stable={key:copy.deepcopy(decision[key]) for key in ('pair_id','reason','evidence') if key in decision}
        stable['operation_ids']=sorted(ids)
        stable['reason']=' '.join(str(stable.get('reason','')).split())
        evidence=stable.get('evidence',{})
        if isinstance(evidence,dict):
            if isinstance(evidence.get('sources'),list):evidence['sources']=sorted(evidence['sources'])
            if evidence.get('operation_date'):evidence['operation_date']=date_value(evidence['operation_date']).isoformat()
        signature=hashlib.sha256(encode(stable).encode()).hexdigest()
        relevant={rows[uid]['source'] for uid in ids}
        if isinstance(evidence,dict) and isinstance(evidence.get('sources'),list):relevant.update(evidence['sources'])
        context={'borrower_inn':case['borrower']['inn'],
                 'fingerprints':{uid:operation_fingerprint(rows[uid]) for uid in sorted(ids)},
                 'accounts':[accounts[key] for key in sorted({rows[uid]['account'] for uid in ids})],
                 'sources':[observed_source(sources[key],inputs) for key in sorted(relevant) if key in sources]}
        digest=hashlib.sha256(encode(context).encode()).hexdigest()
        if signature in old_contexts and old_contexts[signature]!=digest:
            raise ValueError('Изменён контекст прежнего решения о переводе: повторно сверьте владельцев и источники, обновите основание и снимки операций')
        contexts.append({'signature':signature,'context_sha256':digest,'operation_ids':sorted(ids)})
    return contexts


def legal_borrower_kind(case):
    """INN identifies the legal subject; mode selects the accounting workflow."""
    return 'ip' if len(case['borrower']['inn'])==12 else 'corporate'


def debt_context(raw,result,case,inputs):
    """Bind dedup decisions to retained rows and actual source versions."""
    previous=inputs.work/'current/stages/debt_register.json'
    old={};old_manifest={}
    if previous.exists():
        old_manifest=decode_json((inputs.work/'current/manifest.json').read_text(encoding='utf-8'))
        if old_manifest.get('artifacts',{}).get('stages/debt_register.json')!=hashlib.sha256(previous.read_bytes()).hexdigest():
            raise ValueError('Нарушена целостность предыдущего реестра обязательств')
        old=decode_json(previous.read_text(encoding='utf-8'))
    old_contexts={item['signature']:item['context_sha256'] for item in old.get('runner_decision_contexts',[])}
    observed={item['id']:observed_source(item,inputs) for item in raw['sources']}
    source_versions={sid:item['observed_sha256'] for sid,item in observed.items()}
    contexts=[]
    for decision in raw.get('decisions',[]):
        stable=copy.deepcopy(decision);stable['contracts']=sorted(stable['contracts'])
        stable['sources']=sorted(stable['sources']);stable['reason']=' '.join(stable['reason'].split())
        signature=hashlib.sha256(encode(stable).encode()).hexdigest()
        rows=sorted((r for r in raw['records'] if r['contract_id'] in decision['contracts']),key=lambda r:r['id'])
        relevant=set(decision['sources'])
        def collect_refs(value):
            if isinstance(value,dict):
                relevant.update(value.get('sources',[]))
                for item in value.values():collect_refs(item)
            elif isinstance(value,list):
                for item in value:collect_refs(item)
        collect_refs(rows)
        def canonical(value):
            if isinstance(value,dict):return {k:sorted(v) if k=='sources' and isinstance(v,list) else canonical(v) for k,v in value.items()}
            if isinstance(value,list):return [canonical(v) for v in value]
            return value
        rows=canonical(rows)
        context={'borrower':case['borrower'],'borrower_kind':legal_borrower_kind(case),'rows':rows,
                 'sources':[observed[sid] for sid in sorted(relevant)]}
        digest=hashlib.sha256(encode(context).encode()).hexdigest()
        if signature in old_contexts and old_contexts[signature]!=digest:
            raise ValueError('Изменён контекст решения по обязательствам: повторно сверьте совпадение, источники и обновите основание решения')
        contexts.append({'signature':signature,'context_sha256':digest,'contracts':stable['contracts']})
    old_contracts={c['id']:c for c in old.get('contracts',[])}
    new_contracts={c['id']:c for c in result['contracts']}
    keys=set(old_contracts)|set(new_contracts)
    changes=[{'contract_id':uid,'change':'added' if uid not in old_contracts else 'removed' if uid not in new_contracts else 'updated'}
             for uid in sorted(keys) if old_contracts.get(uid)!=new_contracts.get(uid)]
    previous_versions=old.get('source_versions',{})
    previous_sources={item['id']:item for item in old.get('sources',[])}
    new_sources={item['id']:item for item in result['sources']}
    result['runner_decision_contexts']=contexts
    result['source_versions']=source_versions
    result['changes']={'previous_run_id':old_manifest.get('run_id'), 'initial':not bool(old),
                       'contracts':changes,'sources':[{'source_id':sid,'previous_sha256':previous_versions.get(sid),
                       'current_sha256':source_versions.get(sid), 'previous_descriptor':previous_sources.get(sid),
                       'current_descriptor':new_sources.get(sid)} for sid in sorted(set(source_versions)|set(previous_versions))
                       if previous_versions.get(sid)!=source_versions.get(sid) or previous_sources.get(sid)!=new_sources.get(sid)],
                       'explanation':'Изменения отражают новые проверенные входы и версии источников; прежний комплект сохранён в backups.'}
    return result


def retained_coverage_fingerprint(current, manifest, previous):
    """Verify legacy retained inputs before comparing the narrower fingerprint."""
    from calculate_coverage import REVIEW_CONTEXT_VERSION, legacy_review_digest, review_fingerprint

    if previous.get('review_context_version') == REVIEW_CONTEXT_VERSION:
        return previous.get('review_context_sha256'), False
    if previous.get('review_context_version') is not None:
        raise ValueError('Неизвестная версия проверки входов покрытия')

    def retained_json(relative, sha256=None):
        path = (current / relative).resolve()
        if not path.is_relative_to(current):
            raise ValueError('Сохранённый вход покрытия находится вне предыдущего расчёта')
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != manifest.get('artifacts', {}).get(relative) or sha256 is not None and digest != sha256:
            raise ValueError('Нарушена целостность сохранённого входа покрытия: ' + relative)
        return decode_json(raw.decode('utf-8-sig'))

    # The CASE is the first captured input of a successful runner revision.
    case_input = manifest['inputs'][0]
    config = retained_json(case_input['snapshot'], case_input['sha256'])['steps']['coverage']
    history = retained_json('stages/historical_cashflow.json')
    calendar = retained_json('stages/obligation_calendar.json')
    if legacy_review_digest(config, history, calendar) != previous.get('review_context_sha256'):
        raise ValueError('Сохранённые входы покрытия расходятся с прежней контрольной суммой')
    intake = retained_json('stages/financial_intake.json')
    cashflow = retained_json('stages/cashflow.json')
    register = retained_json('stages/debt_register.json')
    return review_fingerprint(config, history, calendar, intake, cashflow, register)['review_context_sha256'], True


def execute_steps(case,inputs,stage,state,stages,report,intake):
    from calculate_cashflow import calculate
    from import_statement_csv import import_statement
    from reconcile_statement_overlaps import reconcile
    from match_own_transfers import match
    outputs={}
    if 'pdf_extractions' in case['steps']:
        from extract_pdf_cached import extract
        selections=case['steps']['pdf_extractions']
        if not isinstance(selections,list):raise ValueError('pdf_extractions: требуется массив')
        results=[]
        for index,item in enumerate(selections,1):
            state['stage']='pdf_extraction_'+str(index)
            if not isinstance(item,dict) or {'path','language','ocr'}-set(item) or set(item)-{'path','language','ocr','dpi','min_text_chars'}:raise ValueError('PDF: нужны path, language, ocr и поддерживаемые параметры')
            raw=inputs.read(item['path'])
            result=extract(inputs.resolve(item['path']),inputs.work/'cache',**{key:value for key,value in item.items() if key!='path'})
            if result['source']['sha256']!=hashlib.sha256(raw).hexdigest():raise ValueError('PDF изменился между фиксацией версии и извлечением')
            if not result['complete']:save_stage(stage,state['stage'],result,stages,success=False)
            text=Path(result['text_path']).read_text(encoding='utf-8')
            relative=Path('stages')/(state['stage']+'.txt');(stage/relative).parent.mkdir(parents=True,exist_ok=True);(stage/relative).write_text(text,encoding='utf-8')
            result['cache_text_path']=result['text_path'];result['text_path']=relative.as_posix()
            result['source']['snapshot']=next(record['snapshot'] for record in inputs.records if record['path']==str(inputs.resolve(item['path'])))
            save_stage(stage,state['stage'],result,stages);results.append(result)
        outputs['pdf_extractions']=results
    if 'cashflow' in case['steps']:
        state['stage']='cashflow'
        cfg=case['steps']['cashflow']
        if not isinstance(cfg,dict) or set(cfg)-{'input','imports','overlaps','transfers'}:raise ValueError('cashflow: неподдерживаемая настройка')
        imports=cfg.get('imports',[])
        if not isinstance(imports,list):raise ValueError('cashflow.imports: требуется массив')
        if not cfg.get('input') and len(imports)!=1:raise ValueError('Для нескольких импортов нужен input с явным общим периодом, счетами и охватом')
        flow_input = cfg.get('input')
        if 'ip_target_report' in case['steps'] and isinstance(flow_input, dict):
            flow = inline_input(flow_input, case)
        else:
            flow = inputs.json(flow_input) if flow_input else None
            if flow is not None:
                inputs.protect_sources(flow.get('sources', []), flow_input)
        loads=[]
        for index,item in enumerate(imports,1):
            state['stage']='import_'+str(index)
            if not isinstance(item,dict) or set(item)!={'path','profile'}:raise ValueError('import: нужны path и profile')
            raw=inputs.read(item['path']);profile=inputs.json(item['profile']);inputs.protect_sources(profile.get('control_sources',[]),item['profile'])
            imported=import_statement(inputs.resolve(item['path']),profile)
            if imported['source']['sha256']!=hashlib.sha256(raw).hexdigest():raise ValueError('CSV изменился между фиксацией версии и импортом')
            save_stage(stage,state['stage'],imported,stages)
            flow = merge_bank_import(flow, imported['cashflow'])
            add_bank_loads(loads, imported['loads'])
        state['stage']='cashflow'
        if date.fromisoformat(flow['period']['end'])>date.fromisoformat(case['assessment_date']):raise ValueError('Период банковских операций позже даты проверки')
        if 'overlaps' in cfg:
            state['stage']='overlaps';settings=cfg['overlaps']
            if not isinstance(settings,dict) or set(settings)-{'loads','decisions'}:raise ValueError('overlaps: нужны loads и decisions')
            add_bank_loads(loads, settings.get('loads', []))
            verify_versions(flow['sources'],inputs,loads)
            overlapping=reconcile({'schema_version':'local-statement-overlaps-1.0','cashflow':flow,'loads':loads,'decisions':settings.get('decisions',[])})
            save_stage(stage,'overlaps',overlapping,stages);flow=overlapping['registry'];outputs['overlaps']=overlapping
        if 'transfers' in cfg:
            state['stage']='transfers';settings=cfg['transfers']
            if not isinstance(settings,dict) or set(settings)-{'external_accounts','decisions'}:raise ValueError('transfers: нужны external_accounts и decisions')
            matched=match({'schema_version':'local-own-transfers-1.0','cashflow':flow,'external_accounts':settings.get('external_accounts',[]),'decisions':settings.get('decisions',[])})
            matched['runner_decision_contexts']=decision_contexts(flow,matched['confirmed_pairs'],case,inputs)
            save_stage(stage,'transfers',matched,stages);flow=matched['cashflow_input'];outputs['transfers']=matched
        from financial_intake import constrain_bank_coverage
        if 'financial_report' in case['steps']:
            outputs['reviewed_bank_ledger'] = flow
        state['stage']='cashflow_coverage'
        flow=constrain_bank_coverage(flow,intake,case['borrower']['inn'])
        state['stage']='cashflow';result=calculate(flow, signed_months='ip_target_report' in case['steps'])
        result['document_coverage']=flow['document_coverage']
        save_stage(stage,'cashflow',result,stages);outputs['cashflow']=result
        if report is not None and case['mode']=='ip':
            if not result['pdf_compatible']:raise StageFailure(result)
            patch_report(report,result['pdf_patch'],result['sources'])
    if 'account_51' in case['steps']:
        state['stage'] = 'account_51'
        path = case['steps']['account_51']
        ledger = inputs.json(path)
        declared = {source['id']: source for source in case['sources']}
        if any(declared.get(source['id']) != source for source in ledger['sources']):
            raise ValueError('account_51: источники карточки должны быть объявлены в CASE')
        inputs.protect_sources(ledger['sources'], path)
        if ledger['period']['end'] > case['assessment_date'] or any(
                account['owner_id'] != case['borrower']['inn'] for account in ledger['accounts']):
            raise ValueError('account_51: период или владелец счетов расходятся с CASE')
        result = calculate(ledger)
        if not result['complete']:
            raise ValueError('account_51: требуется сверенный регистр операций за указанный период')
        result['input_snapshot'] = inputs.snapshot_reference(path)
        save_stage(stage, 'account_51', result, stages)
        outputs['account_51'] = result
    if 'debt_register' in case['steps']:
        from summarize_debt_register import summarize
        state['stage'] = 'debt_register'
        debt_input = case['steps']['debt_register']
        if 'ip_target_report' in case['steps'] and isinstance(debt_input, dict):
            raw = inline_input(debt_input, case)
        else:
            raw = inputs.json(debt_input)
            for source in raw.get('sources', []):
                if isinstance(source, dict) and isinstance(source.get('file'), str):
                    inputs.read(inputs.resolve(debt_input).parent / Path(source['file']))
            inputs.protect_sources(raw.get('sources', []), debt_input)
        if raw.get('borrower_id')!=case['borrower']['inn']:raise ValueError('debt_register.borrower_id должен совпадать с ИНН выбранного заёмщика')
        if raw.get('report_date','')>case['assessment_date']:raise ValueError('Дата реестра обязательств позже даты проверки')
        subject_kind=legal_borrower_kind(case)
        if raw.get('borrower_kind',subject_kind)!=subject_kind:raise ValueError('debt_register.borrower_kind расходится с правовым видом заёмщика по ИНН CASE')
        raw['borrower_kind']=subject_kind
        result=debt_context(raw,summarize(raw, assessment_date=case['assessment_date']),case,inputs)
        save_stage(stage,'debt_register',result,stages);outputs['debt_register']=result
        if report is not None and case['mode']=='ip':
            report['bki']=copy.deepcopy(result['pdf_patch']['bki'])
            patch_report(report,result['pdf_patch'],[])
    if 'obligation_calendar' in case['steps']:
        state['stage']='obligation_calendar'
        if case['steps']['obligation_calendar'] != {}:raise ValueError('obligation_calendar: используется пустой объект, горизонт определяется датой отчёта')
        if 'debt_register' not in outputs:raise ValueError('obligation_calendar требует этап debt_register')
        from calculate_obligation_calendar import calculate as calculate_calendar
        result=calculate_calendar(outputs['debt_register'],case['assessment_date'])
        save_stage(stage,'obligation_calendar',result,stages);outputs['obligation_calendar']=result
    if 'historical_cashflow' in case['steps']:
        from historical_cashflow import calculate as calculate_history
        state['stage']='historical_cashflow'
        if not {'cashflow','debt_register'} <= set(outputs):
            raise ValueError('historical_cashflow требует этапы cashflow и debt_register')
        sources=merge_sources(merge_sources(case['sources'],outputs['cashflow']['sources']),outputs['debt_register']['sources'])
        for source in sources:
            origin=inputs.source_paths.get(source['id'])
            inputs.read(origin['path'] if origin is not None else source['file'])
        verify_versions(sources,inputs)
        versions={source['id']:observed_source(source,inputs)['observed_sha256'] for source in sources}
        result=calculate_history(outputs['cashflow'],outputs['debt_register'],case['steps']['historical_cashflow'],
            case['assessment_date'],sources,versions,
            outside_transfers=outputs.get('transfers',{}).get('outside_transfers',[]),
            duplicate_lineage=outputs.get('overlaps',{}).get('lineage',[]))
        previous=inputs.work/'current/stages/historical_cashflow.json'
        if previous.exists():
            old_manifest=decode_json((inputs.work/'current/manifest.json').read_text(encoding='utf-8'))
            if old_manifest.get('artifacts',{}).get('stages/historical_cashflow.json')!=hashlib.sha256(previous.read_bytes()).hexdigest():
                raise ValueError('Нарушена целостность предыдущего расчёта истории')
            old=decode_json(previous.read_text(encoding='utf-8'))
            contexts={item['signature']:item['context_sha256'] for item in old.get('runner_decision_contexts',[])}
            for decision in result['runner_decision_contexts']:
                if decision['signature'] in contexts and contexts[decision['signature']]!=decision['context_sha256']:
                    raise ValueError('Изменён контекст классификации истории: повторно сверьте операцию и обновите основание')
            result['changes']={'previous_run_id':old_manifest.get('run_id'),
                'source_versions_changed':old.get('source_versions')!=versions,
                'classifications_changed':old.get('classified_operations')!=result['classified_operations'],
                'explanation':'Новые входы и классификации пересчитаны; прежняя редакция сохранена в backups.'}
        else:
            result['changes']={'initial':True,'explanation':'Первый расчёт по сохранённым входам.'}
        save_stage(stage,'historical_cashflow',result,stages);outputs['historical_cashflow']=result
    if 'coverage' in case['steps']:
        state['stage']='coverage'
        if not {'historical_cashflow','obligation_calendar'} <= set(outputs):
            raise ValueError('coverage требует historical_cashflow и obligation_calendar')
        from calculate_coverage import calculate as calculate_coverage
        result=calculate_coverage(outputs['historical_cashflow'], outputs['obligation_calendar'],
                                  case['steps']['coverage'], intake, cashflow=outputs['cashflow'],
                                  register=outputs['debt_register'])
        previous=inputs.work/'current/stages/coverage.json'
        if previous.exists():
            old_manifest=decode_json((inputs.work/'current/manifest.json').read_text(encoding='utf-8'))
            if old_manifest.get('artifacts',{}).get('stages/coverage.json')!=hashlib.sha256(previous.read_bytes()).hexdigest():
                raise ValueError('Нарушена целостность предыдущего покрытия')
            old=decode_json(previous.read_text(encoding='utf-8'))
            same_review = old.get('review_id') == result['review_id']
            prior_fingerprint = old.get('review_context_sha256')
            migrated = False
            if same_review:
                prior_fingerprint, migrated = retained_coverage_fingerprint(previous.parent.parent, old_manifest, old)
                if prior_fingerprint != result['review_context_sha256']:
                    raise ValueError('Изменились входы покрытия; повторно прочитайте материалы и обновите review_id')
            result['changes']={'previous_run_id':old_manifest.get('run_id'),
                'inputs_changed':prior_fingerprint != result['review_context_sha256'],
                **({'review_context_migrated': True} if migrated else {}),
                'explanation':'Пересчитаны входы, ограничения денег и сценарий; прежняя редакция сохранена в backups.'}
        else:result['changes']={'initial':True,'explanation':'Первый расчёт по сохранённым входам.'}
        save_stage(stage,'coverage',result,stages);outputs['coverage']=result
    if 'loan_schedule' in case['steps']:
        from calculate_loan_schedule import calculate as calculate_loan, for_financial_review
        from decimal import Decimal
        state['stage']='loan_schedule';raw=inputs.json(case['steps']['loan_schedule']);inputs.protect_sources(raw.get('sources',[]),case['steps']['loan_schedule'])
        if report is not None or 'financial_report' in case['steps'] or 'coverage' in outputs:
            proposed = outputs.get('coverage', {}).get('proposed_loan', {'amount': None})
            result = for_financial_review(raw, case['assessment_date'], proposed)
        else:
            result = calculate_loan(raw)
        save_stage(stage, 'loan_schedule', result, stages);outputs['loan_schedule'] = result
        if report is not None and 'basis' in raw:
            raise ValueError('Отдельный сценарий нового займа требует единую финансовую форму')
        if report is not None and case['mode']=='corporate':patch_report(report,result['corporate_patch'],result['sources'])
        elif report is not None:
            for field,value in [('principal',raw['amount']),('term_months',raw['term_months'])]:
                fact=report.get('loan',{}).get(field)
                if fact and fact.get('value') is not None and Decimal(str(fact['value']))!=Decimal(value):raise ValueError('График нового займа расходится с loan.'+field+' формы ИП')
    return outputs


def tool_versions():
    from importlib.metadata import version,PackageNotFoundError
    def installed(name):
        try:return version(name)
        except PackageNotFoundError:return None
    scripts=Path(__file__).parent
    skill=Path(__file__).resolve().parents[3]
    renderer_files=[skill/'scripts'/name for name in ('financial_page.py','render_report.py','report_schema.py',
                                                      'verified_calculation.py','statement_facts.py','financial_receipt.py',
                                                      'report_publication.py','report_bundle.py','full_standard.py',
                                                      'investor_facts.py','investor_pdf.py')]
    renderer_files += [skill/'MANIFEST.json'] + sorted(p for p in (skill/'modules/financial/assets').rglob('*') if p.is_file())
    return {'python':platform.python_version(),'pypdf':installed('pypdf'),'reportlab':installed('reportlab'),
            'unified_renderer':{str(p.relative_to(skill)):hashlib.sha256(p.read_bytes()).hexdigest() for p in renderer_files},
            'scripts':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(scripts.iterdir()) if p.suffix in {'.py','.swift'}}}


def record_debt_equity(case, settings, inputs, stage, stages, report):
    from verified_calculation import create

    if case['mode'] != 'corporate':
        raise ValueError('Процентный долг / капитал рассчитывается для режима с бухгалтерским учётом')
    path = settings['debt_equity']
    facts = inputs.json(path)
    sources = {
        source['id']: {'file': inputs.snapshot_reference(source['file']),
                       'locator': source['file'] + ' / ' + source['locator']}
        for source in case['sources']
    }
    receipt = create(facts, case['borrower']['inn'], case['assessment_date'],
                     inputs.snapshot_reference(path), sources, report.get('sections', {}).get('financial', {}),
                     inputs.snapshot_reference(settings['input']))
    save_stage(stage, 'debt_equity', receipt, stages)
    previous = inputs.work / 'current/stages/debt_equity.json'
    if previous.exists():
        old_bytes = previous.read_bytes()
        manifest = decode_json((inputs.work / 'current/manifest.json').read_text(encoding='utf-8'))
        if manifest['artifacts']['stages/debt_equity.json'] != hashlib.sha256(old_bytes).hexdigest():
            raise ValueError('Нарушена целостность прежнего расчёта долг / капитал')
        old = decode_json(old_bytes.decode('utf-8'))
        old_inputs, new_inputs = old['snapshot']['inputs'], receipt['snapshot']['inputs']
        stages[-1]['changes'] = {
            'previous_run_id': manifest['run_id'],
            'facts': {key: {'before': old_inputs['facts'][key], 'after': fact}
                      for key, fact in new_inputs['facts'].items() if fact != old_inputs['facts'][key]},
            'date_changed': (old_inputs['as_of'] != new_inputs['as_of']
                             or old['snapshot']['assessment_date'] != receipt['snapshot']['assessment_date']),
            'sources_changed': old['snapshot']['sources'] != receipt['snapshot']['sources'],
            'balance_equity_changed': old['snapshot'].get('balance_equity') != receipt['snapshot']['balance_equity'],
            'versions_changed': old['snapshot']['versions'] != receipt['snapshot']['versions'],
            'before': old['result'], 'after': receipt['result'],
        }
    return receipt


def _run(case_path,work,state):
    from pypdf import PdfReader
    case_path=Path(case_path).resolve();work=Path(work).resolve()
    case_raw=case_path.read_bytes();case=decode_json(case_raw.decode('utf-8-sig'));check_payload(case);validate_case(case)
    protect_paths(case_path,work,case)
    work.mkdir(parents=True,exist_ok=True)
    if (work/'current').exists():
        previous=json.loads((work/'current/manifest.json').read_text(encoding='utf-8'))
        if previous.get('case_id')!=case['case_id'] or previous.get('borrower',{}).get('inn')!=case['borrower']['inn']:
            raise ValueError('WORKDIR относится к другой проверке или заёмщику')
    stages=[]
    with tempfile.TemporaryDirectory(prefix='.stage-',dir=work) as temporary:
        stage=Path(temporary)/'bundle';stage.mkdir();inputs=Inputs(case_path.parent,stage,work);inputs.capture(case_path,case_raw)
        try:
            for source in case.get('source_files',[]):inputs.read(source)
            # The document gate uses actual retained bytes, including a stopped attempt.
            state['stage']='financial_intake'
            for source in case['sources']:inputs.read(source['file'])
            inputs.protect_sources(case['sources'],case_path)
            from financial_intake import assess
            intake=assess(case)
            write_json(stage/'stages/financial_intake.json',intake)
            stages.append({'name':'financial_intake','status':intake['status']})
            if not intake['can_analyze'] and not (case.get('conclusion_draft') or case.get('informational_pdf')):
                relative=Path('attempts')/uuid.uuid4().hex
                manifest={'schema_version':VERSION,'status':'stopped','stage':'financial_intake',
                          'case_id':case['case_id'],'borrower':case['borrower'],'assessment_date':case['assessment_date'],
                          'inputs':inputs.records,'tools':tool_versions(),'stages':stages,'data_status':'blocked',
                          'financial_intake':intake}
                manifest['artifacts']={p.relative_to(stage).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(stage.rglob('*')) if p.is_file()}
                write_json(stage/'manifest.json',manifest)
                (work/relative).parent.mkdir(parents=True,exist_ok=True)
                stage.rename(work/relative)
                result={'schema_version':VERSION,'status':'stopped','stage':'financial_intake',
                        'gaps':intake['blockers'],'limitations':intake['limitations'],'attempt_dir':relative.as_posix()}
                atomic_json(work/'attempt.json',result)
                return result
            report=None
            if case.get('report_input'):
                state['stage']='report_context'
                report=inputs.json(case['report_input']);inputs.protect_sources(report.get('sources',[]),case['report_input']);report_context(case,report)
            outputs=execute_steps(case,inputs,stage,state,stages,report,intake)
            unified_pdf=None
            report_evidence=set()
            if 'financial_report' in case['steps']:
                state['stage']='financial_report'
                settings=case['steps']['financial_report']
                if (not isinstance(settings, dict) or 'input' not in settings
                        or set(settings) - {'input', 'debt_equity', 'statement_facts', 'contract_receipts'}
                        or any(not isinstance(path, str) or not path.strip() for path in settings.values())):
                    raise ValueError('financial_report: требуется путь input, допустимы debt_equity, statement_facts и contract_receipts')
                raw=inputs.json(settings['input'])
                skill=Path(__file__).resolve().parents[3]
                sys.path.insert(0,str(skill/'scripts'))
                from financial_page import ip_load, prepare as prepare_financial
                from render_report import render as render_unified
                from report_bundle import retain
                from report_publication import stamp_data

                origin = inputs.resolve(settings['input']).parent
                report_evidence = retain(raw, origin, stage, inputs.read, decode_json,
                                         reserved={'snapshots', 'stages', 'report.pdf', 'report.publication.json',
                                                   'unified-input.json', 'manifest.json'})
                if settings.get('statement_facts'):
                    if case['mode'] != 'corporate':
                        raise ValueError('statement_facts: требуется режим с бухгалтерским учётом')
                    from statement_facts import prepare as prepare_statements
                    path = settings['statement_facts']
                    descriptors = inputs.json(path)
                    sources = {source['id']: {'file': inputs.snapshot_reference(source['file']), 'locator': source['locator']}
                               for source in case['sources']}
                    receipt = prepare_statements(descriptors, case['borrower']['inn'], case['assessment_date'],
                                                 inputs.snapshot_reference(path), sources)
                    save_stage(stage, 'statement_facts', receipt, stages)
                    outputs['statement_facts'] = receipt
                for source in outputs.get('loan_schedule',{}).get('sources',[]):
                    origin=inputs.source_paths.get(source['id'])
                    if origin is not None:inputs.read(origin['path'])
                if 'debt_equity' in settings:
                    outputs['debt_equity'] = record_debt_equity(case, settings, inputs, stage, stages, raw)
                if 'contract_receipts' in settings:
                    from contract_receipts import calculate as contract_totals

                    matched = contract_totals(inputs.json(settings['contract_receipts']), raw, case,
                                              outputs['historical_cashflow'], outputs['cashflow'])
                    save_stage(stage, 'contract_receipts', matched, stages)
                    outputs['contract_receipts'] = matched
                load = ip_load(case, outputs, raw)
                if load is not None:
                    save_stage(stage, 'ip_credit_load', load, stages)
                    outputs['ip_credit_load'] = load
                prepared=prepare_financial(case,{**outputs,'financial_intake':intake},raw)
                if case.get('informational_pdf') and prepared['mode'] != 'financial':
                    raise ValueError('informational_pdf: требуется режим отчёта financial')
                prepared.setdefault('publication_version', 1)
                # Capture optional report imagery alongside the financial evidence.
                images=[]
                cover=prepared['sections'].get('cover',{})
                if cover.get('image'):images.append(cover['image'])
                for prop in prepared.get('properties',[]):images.extend(prop.get('photos',[]))
                for item in images:
                    image_path=Path(item['path'])
                    if not image_path.is_absolute():image_path=inputs.resolve(settings['input']).parent/image_path
                    inputs.read(image_path)
                    record=next(r for r in inputs.records if r['path']==str(image_path.resolve()))
                    item['path']=record['snapshot']
                from financial_receipt import PATH as receipt_path, VERSION as receipt_version, capture

                financial_proof = capture(inputs, case, outputs)
                write_json(stage/receipt_path, financial_proof)
                prepared['financial_receipt'] = {
                    'schema_version': receipt_version,
                    'sha256': hashlib.sha256((stage/receipt_path).read_bytes()).hexdigest(),
                }
                write_json(stage/'unified-input.json',prepared)
                save_stage(stage,'financial_report',prepared['sections']['financial']['review'],stages)
                if case['render_pdf']:
                    retained = (stage/'unified-input.json').read_text(encoding='utf-8')
                    rendered=render_unified(retained,stage/'report.pdf',base_dir=stage,_financial_staging=True,
                                            full_route='standard')
                    unified_pdf={'pages':rendered['pages'],'mode':prepared['mode'],'visual_review':'pending','visual_review_required':True}
            if 'ip_target_report' in case['steps']:
                state['stage'] = 'ip_target_report'
                from ip_target_report import prepare as prepare_ip
                from ip_investor_layout import render_prepared

                ip_report = prepare_ip(case, {**outputs, 'financial_intake': intake})
                save_stage(stage, 'ip_target_report', ip_report, stages)
                outputs['ip_target_report'] = ip_report
                if case['render_pdf']:
                    render_prepared(ip_report, stage/'report.pdf')
                    unified_pdf = {'pages': 1, 'mode': 'financial', 'layout': ip_report['layout_version'],
                                   'visual_review': 'pending', 'visual_review_required': True}
            if report is not None:
                state['stage']='report'
                write_json(stage/'input.json',report)
                from analyze import analyze
                from ip_investor_report import prepare
                analysis=analyze(report) if case['mode']=='corporate' else prepare(report)
                write_json(stage/'analysis.json',analysis);stages.append({'name':'report','status':'completed'})
            state['stage']='terminology'
            for path in stage.rglob('*'):
                relative = path.relative_to(stage)
                if path.is_file() and 'snapshots' not in relative.parts and relative not in report_evidence:
                    check_file(path)
            stages.append({'name':'terminology','status':'passed'})
            pdf=unified_pdf
            if case['render_pdf']:
                state['stage']='pdf_check'
                pages=len(PdfReader(stage/'report.pdf').pages)
                if pages!=1 and unified_pdf['mode']=='financial':raise ValueError('Финансовый PDF должен состоять из одной страницы')
                stages.append({'name':'pdf_check','status':'passed'})
            tools=tool_versions()
            if 'pdf_extractions' in outputs:tools['pdf_extractions']=[result['tools'] for result in outputs['pdf_extractions']]
            generation=hashlib.sha256(encode({'inputs':inputs.records,'tools':tools}).encode()).hexdigest()
            limited = (
                not intake['complete']
                or any(outputs.get(name, {}).get('complete') is False
                       for name in ('coverage', 'historical_cashflow', 'obligation_calendar', 'cashflow', 'ip_target_report'))
                or ('debt_register' in outputs and outputs['debt_register']['totals']['total']['value'] is None)
                or ('debt_equity' in outputs and outputs['debt_equity']['result']['status'] != 'calculated')
                or (case['mode'] == 'ip' and report is not None and
                    (report.get('bank_scope', {}).get('incomplete')
                     or (report.get('loan', {}).get('term_months') or {}).get('value') is None))
            )
            manifest={'schema_version':VERSION,'case_id':case['case_id'],'borrower':case['borrower'],
                      'assessment_date':case['assessment_date'],'mode':case['mode'],'scope':case['scope'],
                      'run_id':generation,'inputs':inputs.records,'tools':tools,'stages':stages,
                      'financial_intake':intake,
                      'data_status':'limited' if limited else 'prepared',
                      'pdf':pdf}
            if case.get('informational_pdf'):
                manifest['informational_pdf'] = True
            if case.get('conclusion_draft'):
                manifest['conclusion_draft'] = True
            if 'financial_report' in case['steps']:
                manifest['financial_input_roles'] = financial_proof['files']
                if 'publication_version' in prepared:
                    manifest.update(stamp_data(prepared, stage))
            manifest['artifacts']={path.relative_to(stage).as_posix():hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(stage.rglob('*')) if path.is_file()}
            write_json(stage/'manifest.json',manifest)
            state['stage']='publish'
            current=work/'current';backup=None
            if current.exists():
                backup=Path('backups')/uuid.uuid4().hex;(work/backup).parent.mkdir(exist_ok=True);current.rename(work/backup)
            result={'schema_version':VERSION,'status':'success','run_id':generation,'current':'current','backup':backup.as_posix() if backup else None}
            try:
                stage.rename(current)
                atomic_json(work/'attempt.json',result)
            except BaseException:
                if current.exists():current.rename(stage)
                if backup:(work/backup).rename(current)
                raise
            return result
        except Exception as exc:
            if not isinstance(exc,UnsafePath):
                relative=Path('attempts')/uuid.uuid4().hex
                try:
                    shutil.copytree(stage,work/relative)
                    write_json(work/relative/'manifest.json',{'schema_version':VERSION,'status':'failed','stage':state['stage'],
                               'case_id':case['case_id'],'inputs':inputs.records,'tools':tool_versions(),'stages':stages})
                    state['attempt_dir']=relative.as_posix()
                except OSError as retention_error:
                    state['retention_error']=str(retention_error)
            raise


def run(case_path,work):
    state={'stage':'case'}
    try:
        return _run(case_path,work,state)
    except Exception as exc:
        result={'schema_version':VERSION,'status':'failed','stage':state['stage'],'message':str(exc)}
        if isinstance(exc,StageFailure):result['details']=exc.details
        for key in ('attempt_dir','retention_error'):
            if key in state:result[key]=state[key]
        work=Path(work).resolve()
        if not isinstance(exc,UnsafePath) and work.exists() and not Path(case_path).resolve().is_relative_to(work):
            atomic_json(work/'attempt.json',result)
        return result



def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('case',type=Path);parser.add_argument('workdir',type=Path);args=parser.parse_args(argv)
    try:
        result=run(args.case,args.workdir)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        result={'schema_version':VERSION,'status':'failed','stage':'case','message':str(exc)}
    print(encode(result),end='')
    return 0 if result['status']=='success' else 2


if __name__=='__main__':raise SystemExit(main())
