#!/usr/bin/env python3
"""Convert revalidated collection state to the fixed borrower-report input, offline."""
from datetime import date, datetime, timezone
import argparse
import json
import hashlib
import os
import tempfile
import shutil
import uuid
from urllib.parse import urlparse
from pathlib import Path
import sys

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / 'runtime/src'))
if not (SKILL / 'runtime/src').exists():
    sys.path.insert(0, str(SKILL.parents[1] / 'src'))
from borrower_scoring.workflow import Workflow
from report_schema import normalize, missing
from verified_sections import capture_checks, match_count, selected_result


def prepare(report, as_of, *, source_dates=None, generated_at=None, requested_qualifications=None, include_matches=False):
    date.fromisoformat(as_of)
    source_dates = {} if source_dates is None else source_dates
    if not isinstance(source_dates, dict):raise ValueError('source_dates: нужен объект по SHA-256 подтверждения')
    known = {e['sha256'] for t in report['tasks'].values() for kind in ('manual','result')
             for e in (t.get(kind) or {}).get('evidence', [])}
    if set(source_dates)-known:raise ValueError('source_dates: неизвестное подтверждение')
    for metadata in source_dates.values():
        if not isinstance(metadata,dict) or set(metadata)-{'document_date','obtained_at'}:
            raise ValueError('source_dates: допустимы document_date и obtained_at')
    sources = []
    persons = []

    def fact(value, refs, *, trusted=False, reason=''):
        if not str(value or '').strip():
            return missing()
        return {'status': 'confirmed' if trusted and refs else 'unverified',
                'value': str(value), 'sources': refs,
                **({'reason': reason or 'Подробности или принадлежность требуют уточнения'}
                   if not trusted or not refs else {})}

    def not_applicable(reason):
        return {'status': 'not_applicable', 'value': None, 'sources': [], 'reason': reason}

    for participant in report['plan']['participants']:
        person = {key: participant[key] for key in ('id', 'name', 'kind', 'roles')}
        person['identifier'] = fact(participant.get('inn') or participant.get('ogrn') or
                                    participant.get('ogrnip'), [], reason='Идентификатор из согласованного плана')
        person['checks'] = {}
        for task in report['tasks'].values():
            if task['person_id'] != person['id']:
                continue
            key = task['key']
            if task['status'] == 'not_applicable':
                reason = task.get('applicability_reason') or 'Неприменимость по подтверждённому плану'
                person['checks'][key] = {name: not_applicable(reason) for name in
                                        ('result', 'scope', 'question', 'answer', 'resolution')}
                continue
            result = selected_result(task)
            refs = []
            stamp = result.get('observed_at', '')
            try:
                observed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
                if observed.tzinfo is None or observed.date() > date.fromisoformat(as_of):
                    raise ValueError('Результат проверки датирован позже отчёта')
            except (ValueError, TypeError):
                observed = None
            if observed and result.get('evidence'):
                for n, evidence in enumerate(result['evidence']):
                    sid = f"{person['id']}-{task['step']}" + (f':evidence:{n+1}' if n else '')
                    refs.append(sid)
                    metadata = source_dates.get(evidence.get('sha256'), {})
                    sources.append({'id': sid, 'title': task['label'],
                                    'document_date': metadata.get('document_date'),
                                    'obtained_at': metadata.get('obtained_at'), 'checked_at': stamp,
                                    'locator': f"{evidence.get('path', '')} / SHA-256 {evidence.get('sha256', '')}"})
                    url = evidence.get('url') if isinstance(evidence.get('url'),str) else ''
                    parts = urlparse(url)
                    if parts.scheme in {'http','https'} and parts.netloc and not parts.username and not parts.password and not any(c.isspace() for c in url):
                        sources[-1]['url'] = url
            trusted = task['status'] == 'complete'
            reason = '; '.join(task.get('issues', [])) or 'Проверка не завершена'
            scope = result.get('coverage') or result.get('query')
            scope_trusted = trusted
            scope_reason = reason
            if not scope and result.get('plan_scope'):
                scope = result['plan_scope'];scope_trusted = False
                scope_reason = 'Охват только из плана; фактически выполненный поиск не подтверждён'
            summary_text = result.get('summary')
            if result.get('status') == 'no_data':
                trusted = bool(trusted and refs and scope and scope_trusted)
                summary_text = ('Совпадений не найдено в указанном охвате.' if trusted else
                                'Отрицательный результат поиска требует подтверждения.')
            count = match_count(task, result, refs, observed) if include_matches else None
            if include_matches and result.get('records') and result.get('origin') != 'manual':
                summary_text = ('Получены записи в указанном охвате.' if count is not None else
                                'Получены записи. Полнота или принадлежность совпадений требует проверки.')
                if count is None:
                    trusted = False
            if include_matches and result.get('status') == 'no_data' and count is None:
                summary_text = 'Отрицательный результат поиска требует подтверждения.'
                trusted = False
            if (include_matches and result.get('status') != 'no_data' and result.get('origin') != 'manual'
                    and isinstance(result.get('records'), list) and not result['records'] and result.get('coverage')):
                summary_text = 'Число совпадений не установлено.'
                trusted = False
            summary = fact(summary_text, refs, trusted=trusted, reason=reason)
            if observed:summary['as_of'] = observed.date().isoformat()
            if task.get('conflicts') and summary['status'] != 'missing':
                summary.update(status='conflicting', reason='Неразрешённое расхождение источников')
            question = result.get('question', '')
            lines = question.splitlines()
            no_question = not question.strip() and trusted
            person['checks'][key] = {
                'result': summary,
                'scope': fact(json.dumps(scope, ensure_ascii=False) if scope else '', refs,
                              trusted=scope_trusted, reason=scope_reason),
                'question': not_applicable('Вопросов не возникло') if no_question else
                            fact(question, refs, trusted=trusted, reason='Открытый вопрос или история уточнения'),
                'answer': not_applicable('Вопросов не возникло') if no_question else
                          fact('\n'.join(x for x in lines if x.strip().startswith('Ответ:')), refs,
                               trusted=trusted, reason='Ответ требует проверки подтверждений'),
                'resolution': not_applicable('Вопросов не возникло') if no_question else
                              fact('\n'.join(x for x in lines if x.strip().startswith('Итог:')), refs,
                                   trusted=trusted, reason='Итог уточнения ещё не подтверждён'),
            }
            if count is not None:
                person['checks'][key]['match_count'] = count
        persons.append(person)
    notes = ['PDF представляет сохранённую проверку. Новый сбор и расширение охвата при подготовке не выполнялись.']
    if not report.get('ready'):
        notes.append('Полнота и актуальность всех проверок сотрудником не подтверждены. Применимые шаги и ограничения сохранены; этот PDF не означает завершение проверки.')
    if report.get('documents_review_required'):notes.append('Новая версия комплекта требует чтения и подтверждения плана перед продолжением сбора.')
    if report.get('documents') and not report['documents'].get('complete'):notes.append('Получение выбранного комплекта не завершено; непроверенные файлы не подтверждают результаты.')
    if report.get('unimported_workbook_changes'):notes.append('В прежней рабочей книге есть непринятые изменения; они не включены в результаты PDF.')
    if any(s['document_date'] is None or s['obtained_at'] is None for s in sources):
        notes.append('Для части подтверждений дата документа или получения не установлена. Дата проверки не заменяет эти даты.')
    from borrower_scoring.request_review import report_notes
    notes.extend(report_notes(report.get('follow_up', {})))
    return normalize({'schema_version': 1, 'mode': 'borrower', 'report_id': report['plan']['deal_id'],
                      'title': 'Проверка заёмщика и участников сделки',
                      'subject': report['plan']['deal_id'], 'as_of': as_of,
                      'generated_at': generated_at or datetime.now(timezone.utc).isoformat(),
                      'report_notes': notes, 'demo': False, 'sources': sources, 'persons': persons,
                      'requested_qualifications': [] if requested_qualifications is None else requested_qualifications})


def publish(run_dir, as_of, report_dir, *, source_dates=None, requested_qualifications=None):
    """Revalidate local evidence and save one immutable PDF revision, without collection."""
    report = Workflow(run_dir).status()
    destination = Path(report_dir).expanduser().resolve()
    project = Path(report['plan']['project_dir']).resolve()
    if any((parent/'.git').exists() for parent in (destination,*destination.parents)):
        raise ValueError('Редакции с данными проверки должны находиться вне Git')
    if not destination.is_relative_to(project):raise ValueError('Редакции PDF должны находиться в папке сделки')
    # Never choose the collection run itself as a publication target.
    if destination == Path(run_dir).expanduser().resolve():raise ValueError('Для PDF нужна отдельная подпапка редакций')
    if source_dates is None and destination.is_dir():
        # A stylistic rebuild retains already reviewed source dates. New evidence
        # has new hashes and never inherits the dates of replaced documents.
        for previous in sorted(destination.glob('revision-*'), reverse=True):
            manifest_path=previous/'manifest.json'
            if not manifest_path.is_file():continue
            manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
            if manifest.get('kind')!='saved-collection-report-1.0' or manifest.get('collection_run')!=str(Path(run_dir).resolve()):continue
            saved=(previous/'source-dates.json').read_bytes()
            if hashlib.sha256(saved).hexdigest()!=manifest.get('artifacts',{}).get('source-dates.json'):
                raise ValueError('Сохранённые даты источников изменены; прежняя редакция требует сверки')
            known={e['sha256'] for task in report['tasks'].values() for kind in ('manual','result')
                   for e in (task.get(kind) or {}).get('evidence',[])}
            source_dates={key:value for key,value in json.loads(saved).items() if key in known}
            break
    payload = prepare(report, as_of, source_dates=source_dates,
                      requested_qualifications=requested_qualifications, include_matches=True)
    from report_bundle import retain
    from report_publication import stamp_data

    payload['publication_version'] = 1
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.preparing-', dir=destination) as temporary:
        staging = Path(temporary)/'revision';staging.mkdir()
        def save(name, value):
            (staging/name).write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
        payload['verified_checks'] = capture_checks(staging, report, source_dates or {}, payload)
        # A project's independently approved quotations and facts must survive replay.
        if (project / 'agreed-inputs.json').is_file():
            retain({}, project, staging, Path.read_bytes, json.loads,
                   reserved={'input.json', 'report.pdf', 'report.publication.json', 'manifest.json',
                             'checks-calculation.json', 'collection-snapshot.json', 'source-dates.json', 'evidence'})
        save('input.json',payload)
        from render_report import render
        result = render(payload, staging/'report.pdf', base_dir=staging)
        version = 'revision-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'-'+uuid.uuid4().hex[:8]
        manifest = {'kind':'saved-collection-report-1.0','mode':'borrower',
                    'collection_run':str(Path(run_dir).resolve()),'as_of':as_of,
                    'generated_at':payload['generated_at'],'pages':result['pages'],
                    'artifacts':{p.relative_to(staging).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                                 for p in staging.rglob('*') if p.is_file()}}
        manifest.update(stamp_data(payload, staging))
        save('manifest.json',manifest)
        final = destination/version
        os.rename(staging,final)
    return {'mode':'borrower','revision_dir':str(final),'input':str(final/'input.json'),
            'pdf':str(final/'report.pdf'),'manifest':str(final/'manifest.json'),'pages':result['pages']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', required=True, type=Path)
    parser.add_argument('--as-of', required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--output', type=Path, help='Новый вход JSON без PDF')
    target.add_argument('--report-dir', type=Path, help='Папка неизменяемых редакций JSON и PDF')
    parser.add_argument('--verified', action='store_true', help='Сохранить проверяемый комплект рядом с --output')
    parser.add_argument('--source-dates', type=Path, help='Прочитанные даты источников по SHA-256 подтверждения')
    parser.add_argument('--requested-qualifications', type=Path, help='JSON-массив конкретных оговорок из поручения')
    args = parser.parse_args()
    source_dates = json.loads(args.source_dates.read_text(encoding='utf-8')) if args.source_dates else None
    qualifications = json.loads(args.requested_qualifications.read_text(encoding='utf-8')) if args.requested_qualifications else []
    if not isinstance(qualifications, list):
        parser.error('--requested-qualifications: нужен JSON-массив')
    if args.report_dir:
        print(json.dumps(publish(args.run_dir,args.as_of,args.report_dir,source_dates=source_dates,
                                 requested_qualifications=qualifications),ensure_ascii=False))
        return
    report = Workflow(args.run_dir).status()  # Recheck saved evidence before declaring facts confirmed.
    output = args.output.expanduser().resolve()
    if not output.is_relative_to(Path(report['plan']['project_dir']).resolve()):
        parser.error('Рабочий вход отчёта должен находиться в папке сделки')
    payload = prepare(report, args.as_of, source_dates=source_dates, requested_qualifications=qualifications,
                      include_matches=args.verified)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        parser.error('Рабочий вход отчёта уже существует')
    if args.verified:
        bundle = Path(tempfile.mkdtemp(prefix='checks-', dir=output.parent))
        try:
            reference = capture_checks(bundle, report, source_dates or {}, payload)
            reference['path'] = bundle.name + '/' + reference['path']
            payload['verified_checks'] = reference
            payload['publication_version'] = 1
        except (OSError, ValueError):
            shutil.rmtree(bundle)
            raise
    with output.open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(str(output))


if __name__ == '__main__':
    main()
