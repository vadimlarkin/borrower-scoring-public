"""Evidence-bound follow-up review. Decisions suppress requests, never facts or gates."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

from .document_minimum import CREDIT_POLICY, prepare_minimum, summarize_minimum
from .plan_context import participant_context


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode()).hexdigest()


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Нужна дата и время решения с часовым поясом')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.utcoffset() is None:raise ValueError()
    except ValueError:
        raise ValueError('Нужна дата и время с часовым поясом') from None
    if parsed > datetime.now(parsed.tzinfo):raise ValueError('Дата не может быть в будущем')
    return value


def text(value, label):
    if not isinstance(value, str) or not value.strip():raise ValueError(label+': нужен непустой текст')
    return value


def task_basis(task):
    values = []
    for key in ('result', 'manual'):
        result = task.get(key) or {}
        evidence = {k: deepcopy(result.get(k)) for k in
                    ('status', 'identity', 'observed_at', 'query', 'coverage', 'issues', 'evidence')}
        for field in ('summary', 'records', 'question'):
            if result.get(field):
                evidence[field] = deepcopy(result[field])
        values.append(evidence)
    return {'person_id':task['person_id'], 'step':task['step'], 'values':values,
            'status':task['status'], 'issues':task.get('issues', []), 'conflicts':task.get('conflicts', [])}


def prepare_review(raw, project, tasks, mode, participants):
    if not isinstance(raw, dict) or set(raw)-{'schema_version','reviewer','reviewed_at','scope',
            'inventory_complete','documents','gaps','independent_actions','context','minimum'}:
        raise ValueError('Неверные поля обзора материалов')
    if raw.get('schema_version') != 1 or raw.get('inventory_complete') is not True:
        raise ValueError('Нужны schema_version=1 и явная сверка inventory_complete=true')
    result = {key: text(raw.get(key), key) for key in ('reviewer', 'scope')}
    result.update(schema_version=1, reviewed_at=timestamp(raw.get('reviewed_at')), inventory_complete=True)
    if not isinstance(raw.get('documents'), list) or not isinstance(raw.get('gaps'), list) or not isinstance(raw.get('independent_actions'), list):
        raise ValueError('documents, gaps и independent_actions должны быть списками')
    documents=[];contents=[];paths=set()
    for item in raw['documents']:
        if not isinstance(item,dict) or set(item)!={'path','sha256','summary'}:raise ValueError('Документ: нужны path, sha256, summary чтения')
        source=(project/Path(item['path'])).resolve()
        if not source.is_relative_to(project) or not source.is_file():raise ValueError('Документ должен находиться в папке сделки')
        if source in paths:raise ValueError('Документ указан повторно')
        paths.add(source);content=source.read_bytes();sha=hashlib.sha256(content).hexdigest()
        if sha != item['sha256']:raise ValueError('Исходник изменился; прочитайте фактическую версию: '+source.name)
        documents.append({'path':str(source),'sha256':sha,'summary':text(item['summary'],'summary')})
        contents.append((source.name,sha,content))
    result['documents']=documents
    hashes={d['sha256'] for d in documents};gaps=[];ids=set()
    for item in raw['gaps']:
        keys={'id','kind','problem','location','action','owner','availability','basis','task_id','person_ids'}
        if not isinstance(item,dict) or set(item)-keys:raise ValueError('Неверные поля пробела')
        row={key:text(item.get(key),key) for key in ('id','kind','problem','location','action','owner','availability')}
        if not re.fullmatch(r'[A-Za-z0-9_:-]+',row['id']) or row['id'] in ids or row['id'].startswith('task:'):
            raise ValueError('Нужен уникальный безопасный id пробела без префикса task:')
        ids.add(row['id'])
        if row['kind'] not in {'document','identifier','calculation','financial_bki','source','other'}:raise ValueError('Неизвестный kind пробела')
        if row['owner'] not in {'agent','employee','borrower','creditor'}:raise ValueError('Неизвестный исполнитель')
        if row['availability'] not in {'provided','missing','not_document'}:raise ValueError('Неверная доступность материала')
        if row['availability']=='provided' and row['owner'] in {'borrower','creditor'}:
            raise ValueError('Полученный документ нельзя запрашивать повторно; назначьте чтение или сверку агенту/сотруднику')
        basis=item.get('basis',[])
        if not isinstance(basis,list) or any(h not in hashes for h in basis) or len(set(basis))!=len(basis):raise ValueError('basis ссылается только на прочитанные SHA-256')
        row['basis']=sorted(basis)
        if row['availability']=='provided' and not basis:raise ValueError('Предоставленный документ требует ссылки basis')
        if item.get('task_id'):
            if item['task_id'] not in tasks:raise ValueError('Неизвестный task_id пробела')
            row['task_id']=item['task_id']
        if 'person_ids' in item:
            ids_for_gap=item['person_ids']
            if not isinstance(ids_for_gap,list) or not ids_for_gap or any(not isinstance(i,str) or not i for i in ids_for_gap) or len(set(ids_for_gap))!=len(ids_for_gap):
                raise ValueError('person_ids: нужен непустой список уникальных идентификаторов')
            row['person_ids']=sorted(ids_for_gap)
        gaps.append(row)
    result['gaps']=gaps;actions=[]
    for item in raw['independent_actions']:
        if not isinstance(item,dict) or set(item)!={'action','status','reason'}:raise ValueError('Действие: нужны action/status/reason')
        if item['status'] not in {'done','unavailable','outside_scope','pending'}:raise ValueError('Неизвестный статус самостоятельного действия')
        actions.append({k:text(item[k],k) for k in item})
    result['independent_actions']=actions
    if 'minimum' in raw:
        borrower_inns = {person['inn'] for person in participants if person.get('inn') and any(
            role.casefold().replace('ё', 'е') in {'borrower', 'заемщик'} for role in person['roles']
        )}
        result['minimum'] = prepare_minimum(raw['minimum'], mode, hashes, gaps, result['reviewed_at'], borrower_inns)
    return result,contents


def gap_context(plan, item, task):
    """Bind a gap to relevant people; display ordering is not new evidence."""
    participants=plan.get('participants', [])
    if task:
        relevant={task['person_id']}
    elif item.get('person_ids'):
        relevant=set(item['person_ids'])
    else:
        relevant={p['id'] for p in participants if any(str(r).lower() in
            {'borrower','заёмщик','заемщик'} for r in p.get('roles', []))}
        if not relevant:relevant={p['id'] for p in participants}
    people=[participant_context(p) for p in participants if p['id'] in relevant]
    return {'deal_id':plan.get('deal_id'),'mode':plan.get('mode'),
            'participants':sorted(people,key=lambda p:p['id']),
            'missing_person_ids':sorted(relevant-{p['id'] for p in people})}


def minimum_scope(plan):
    return digest({"mode": plan.get("mode", "borrower"), "participants": sorted(
        (participant_context(person) for person in plan["participants"]), key=lambda person: person["id"])})


def summarize(state):
    review=state.get('request_reviews',[])[-1] if state.get('request_reviews') else None
    valid=bool(review);errors=[]
    if review:
        managed=Path(state['state_path']).parent/'reviewed-materials'
        if managed.is_symlink() or not managed.resolve().is_relative_to(Path(state['plan']['project_dir']).resolve()):
            valid=False;errors.append('Управляемая папка снимков изменена или находится вне папки сделки')
        for document in review['documents']:
            snapshot=Path(document['snapshot'])
            if snapshot.is_symlink() or not snapshot.resolve().is_relative_to(managed.resolve()):
                valid=False;errors.append('Снимок документа находится вне управляемой папки')
            for field in ('path','snapshot'):
                path=Path(document[field])
                if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=document['sha256']:
                    valid=False;errors.append('Изменён или недоступен прочитанный документ: '+Path(document['path']).name)
    if review and review.get('documents_revision') != (state.get('documents') or {}).get('revision'):
        valid=False;errors.append('Комплект документов изменён; прочитайте новую редакцию до дозапроса')
    if review and review.get('minimum') and review.get('minimum_scope') != minimum_scope(state['plan']):
        valid = False
        errors.append('Режим или состав участников изменился. Повторите сверку минимума')
    financial_mode = state['plan'].get('mode') in {'financial', 'full'}
    minimum = (review or {}).get('minimum')
    if financial_mode and minimum and minimum.get('credit_policy') != CREDIT_POLICY:
        valid = False
        errors.append('Повторите сверку финансового минимума по актуальному отчёту ОКБ.')
        minimum = None
    okb_gaps = {gap_id: check for check in (minimum or {}).get('checks', [])
                if check['requirement'] == 'credit_reports' for gap_id in check['gap_ids']}
    if state.get('documents') and not state['documents']['complete']:
        valid=False;errors.append('Получение комплекта не завершено; независимое чтение не подтверждает его полноту')
    tasks=state['tasks'];items=[]
    people={p['id']:p['name'] for p in state['plan']['participants']}
    issue_labels={'missing_result':'Нет подтверждённого результата',
        'identity_unconfirmed':'Принадлежность сведений не установлена',
        'incomplete_coverage':'Поиск не завершён в требуемом охвате',
        'missing_summary':'Нет содержательного результата',
        'missing_query':'Не сохранены параметры фактического запроса',
        'missing_scope':'Не сохранён охват поиска', 'missing_pages':'Не подтверждён просмотр выдачи',
        'missing_status':'Не установлен результат источника'}
    review_gaps = [gap for gap in (review or {}).get('gaps', [])
                   if not financial_mode or gap['kind'] != 'financial_bki' or gap['id'] in okb_gaps]
    reviewed_tasks = {gap['task_id'] for gap in review_gaps if gap.get('task_id')}
    for task_id,task in tasks.items():
        if task['status'] in {'complete','not_applicable'} and not task.get('conflicts'):continue
        if task_id in reviewed_tasks:continue
        items.append({'id':'task:'+task_id,'kind':'source','problem':'; '.join(issue_labels.get(i,i) for i in task.get('issues',[])) or 'Нет подтверждённого результата',
            'location':people.get(task['person_id'],task['person_id'])+' / '+task['label'],'action':'Выполнить или завершить проверку: '+task['label'],
            'owner':'agent','availability':'not_document','basis':[], 'task_id':task_id})
    for gap in review_gaps:
        item = deepcopy(gap)
        if gap['id'] in okb_gaps:
            item['location'] = okb_gaps[gap['id']]['subject']
            if item['availability'] == 'provided':
                item['problem'] = 'Подтверждение по отчёту ОКБ требует сверки'
                item['action'] = 'Проверить содержание, принадлежность и актуальность отчёта ОКБ'
            elif okb_gaps[gap['id']]['status'] in {'partial', 'unusable'}:
                item['problem'] = 'Полученный отчёт ОКБ требует обновления или замены'
                item['action'] = 'Получить пригодный актуальный отчёт ОКБ по заёмщику'
            else:
                item['problem'] = 'Нет пригодного актуального отчёта ОКБ по заёмщику'
                item['action'] = 'Получить актуальный отчёт ОКБ по заёмщику'
        items.append(item)
    for item in items:
        task=tasks.get(item.get('task_id'))
        basis={'id':item['id'],'kind':item['kind'],'basis':item['basis'],'availability':item['availability'],
            'task':task_basis(task) if task else None,
            'context':gap_context(state['plan'],item,task)}
        if item['id'] in okb_gaps:
            basis['credit_policy'] = CREDIT_POLICY
        item['basis_hash']=digest(basis);item['request_suppressed']=False
        for decision in reversed(state.get('request_decisions',[])):
            expires=decision.get('expires_at')
            if expires and datetime.now().astimezone() >= datetime.fromisoformat(expires.replace('Z','+00:00')):
                continue
            if decision['gap_bases'].get(item['id'])==item['basis_hash']:
                item['decision']=deepcopy(decision);item['request_suppressed']=True;break
    pending=any(a['status']=='pending' for a in (review or {}).get('independent_actions',[]))
    ready=valid and not pending
    limitation = 'Решение о дозапросе не подтверждает факты и не закрывает проверки.'
    if financial_mode or any(g['kind'] == 'financial_bki' for g in items):
        limitation += ' Для завершения финансового анализа нужен актуальный отчёт ОКБ.'
    return {'schema_version':1,'status':'reviewed' if ready else 'needs_material_review',
        'review_valid':valid,'review_errors':list(dict.fromkeys(errors)),
        'review':deepcopy(review),'items':items,
        'minimum':summarize_minimum(deepcopy(minimum)),
        'requests_to_employee':[g for g in items if ready and not g['request_suppressed'] and g['owner'] in {'employee','borrower','creditor'}],
        'independent_remainder':[g for g in items if g['owner']=='agent'],
        'decisions':deepcopy(state.get('request_decisions',[])),
        'limitation':limitation+' Публикация дозапроса в Трекере требует поручения.'}


def prepare_decision(raw, summary):
    required={'id','at','actor','gap_ids','action','scope','limits','reason'}
    if not isinstance(raw,dict) or required-set(raw) or set(raw)-required-{'expires_at'}:
        raise ValueError('Решение: нужны id/at/actor/gap_ids/action/scope/limits/reason')
    if not summary['review_valid']:raise ValueError('Сначала прочитайте и подтвердите текущий комплект')
    decision={k:text(raw[k],k) for k in ('id','actor','scope','limits','reason')}
    decision['at']=timestamp(raw['at'])
    if raw['action'] not in {'omit_request','defer_request','stylistic_rebuild'}:raise ValueError('Решение управляет только дозапросом или стилистической пересборкой')
    if raw.get('expires_at'):
        try:
            expires=datetime.fromisoformat(raw['expires_at'].replace('Z','+00:00'))
            if expires.utcoffset() is None or expires <= datetime.fromisoformat(decision['at'].replace('Z','+00:00')):raise ValueError()
        except (ValueError,TypeError,AttributeError):raise ValueError('expires_at: нужен срок позже даты решения с часовым поясом') from None
        decision['expires_at']=raw['expires_at']
    if raw['action']=='defer_request' and not raw.get('expires_at'):
        raise ValueError('Временное решение требует expires_at')
    ids=raw['gap_ids'];known={i['id']:i for i in summary['items']}
    if not isinstance(ids,list) or not ids or len(set(ids))!=len(ids) or any(i not in known for i in ids):raise ValueError('Нужны конкретные текущие gap_ids')
    decision.update(action=raw['action'],gap_ids=ids,gap_bases={i:known[i]['basis_hash'] for i in ids})
    return decision


def report_notes(summary):
    """Disclose every gap and decision, including deliberately unrequested gaps."""
    if not summary.get('review'):
        return []
    notes=[summary['limitation']]
    owners={'agent':'агент','employee':'сотрудник','borrower':'заёмщик','creditor':'кредитор'}
    notes.extend(summary['review_errors'])
    for item in summary['items']:
        problem, action = (t if t.endswith(('.', '!', '?', '…')) else t+'.'
                           for t in (item['problem'].rstrip(), item['action'].rstrip()))
        note=item['location']+': '+problem+' Действие: '+action+' Исполнитель: '+owners[item['owner']]+'.'
        if item['request_suppressed']:
            d=item['decision']
            note+=' Решение '+d['at']+' ('+d['actor']+'): повторный запрос снят в пределах «'+d['scope']+'». Пределы: '+d['limits']+('. Срок: '+d['expires_at'] if d.get('expires_at') else '')+'. Факт и проверка остаются неподтверждёнными.'
        notes.append(note)
    return notes
