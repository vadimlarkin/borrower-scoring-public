"""Replay issue 22 through a standalone package using only synthetic evidence."""
import argparse
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from pypdf import PdfReader

DATE = '2026-11-17'
FIXTURES = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def command(*args, code=0):
    env = {key:value for key,value in os.environ.items() if key not in {'PYTHONPATH','PYTHONHOME'}}
    proc = subprocess.run(args, text=True, capture_output=True, env=env)
    assert proc.returncode == code, (args, proc.returncode, proc.stdout, proc.stderr)
    return proc.stdout


def python(script, *args, code=0):
    return command(sys.executable, script, *args, code=code)


def fact(value, *sources, unit=None):
    return {'status':'confirmed', 'value':value, 'sources':list(sources),
            **({'unit':unit} if unit else {})}


def missing(reason):
    return {'status':'missing', 'value':None, 'sources':[], 'reason':reason}


def calculated(number, sources, derivation, unit='₽'):
    return {'status':'calculated', 'value':float(number), 'sources':list(sources),
            'derivation':derivation, 'unit':unit}


def source(ref, title, filename, date=DATE, url=None):
    return {'id':ref, 'title':title, 'locator':filename, 'document_date':date,
            **({'url':url} if url else {})}


def appraisal(package, folder, report):
    output = folder/'appraisal-result.json'
    python(package/'modules/appraisal/scripts/calculate.py', folder/'appraisal.json', '--output', output)
    result = read(output)
    assert [Decimal(row['adjusted_price']) for row in result['comparables']] == [2150000, 2250000]
    assert [Decimal(row['adjusted_unit_price']) for row in result['comparables']] == [268750, 225000]
    assert Decimal(result['medians']['unit_price']) == 250000
    assert Decimal(result['medians']['adjusted_unit_price']) == 246875
    expected = {'unadjusted_subject_price':'2250000', 'realistic_price':'2221875',
                'pessimistic_price':'2110781.25', 'optimistic_price':'2332968.75','liquidation_price':'1777500'}
    assert {k:Decimal(v) for k,v in result['totals'].items()} == {k:Decimal(v) for k,v in expected.items()}
    calc = source('METHOD', 'Методика сравнительной оценки', 'modules/appraisal/references/calculation.md', None)
    report['sources'] += [source('LAND','Учебная выписка об участке','LAND.txt, лист 1','2026-11-16'), calc]
    common = ['LAND', 'A1', 'A2', 'METHOD']
    calculation = 'Цена единицы после поправок, медиана и площадь объекта'
    valuation = {'analogs':[], 'adjustments':[], 'calculations':[], 'fields':{
        'goal':fact('Рыночная цена участка У-09','LAND'),
        'method':fact('Сравнение двух участков ИЖС в том же посёлке','LAND','METHOD'),
        'original_median':calculated(result['medians']['unit_price'], common, 'Медиана цен предложения', '₽/сотка'),
        'adjusted_median':calculated(result['medians']['adjusted_unit_price'], common, 'Медиана после поправок', '₽/сотка'),
        'limitations':fact('В учебной выдаче два разных участка. Оба сопоставимы по назначению и площади. Данные об итоговых ценах сделок отсутствуют.','A1','A2'),
        'requests':missing('Для отдельной правовой проверки нужна полная выписка с разделом об ограничениях.'),
    }}
    for key, mapped in (('realistic','realistic_price'), ('pessimistic','pessimistic_price'),
                        ('optimistic','optimistic_price'), ('liquidation','liquidation_price')):
        valuation['fields'][key] = calculated(result['totals'][mapped], common, calculation)
    for row in result['comparables']:
        uid = row['id']
        report['sources'].append(source(uid,'Учебное объявление '+uid, row['source'],
                                        row['observed_on'], row['url']))
        valuation['analogs'].append({'id':fact(uid,uid), 'address':fact(row['address'],uid),
            'area':fact(float(row['area']),uid,unit='соток'), 'price':fact(float(row['price']),uid,unit='₽'),
            'unit_price':calculated(row['unit_price'], [uid], 'Цена / площадь', '₽/сотка')})
        for adjustment in row['adjustments']:
            key, unit = ('percent','%') if adjustment['unit']=='percent' else ('amount','₽')
            refs = ['METHOD', uid] if key=='percent' else ['METHOD',uid,'LAND']
            valuation['adjustments'].append({'analog':fact(uid,uid),
                'factor':fact({'bargaining':'Торг','communications':'Газ'}[adjustment['factor']],*refs),
                key:fact(float(adjustment['value']),*refs,unit=unit),
                'amount' if key == 'percent' else 'percent': {
                    'status':'not_applicable','value':None,'sources':[], 'reason':'Другая единица поправки'},
                'basis':fact(adjustment['reason'],*refs)})
        valuation['calculations'].append({'analog':fact(uid,uid),
            'original_unit':calculated(row['unit_price'],[uid],'Цена / площадь','₽/сотка'),
            'percent':calculated(row['percent_total'],[uid,'METHOD'],'Сумма ставок','%'),
            'amount':calculated(row['rub_total'],[uid,'METHOD'],'Сумма рублёвых поправок'),
            'adjusted_unit':calculated(row['adjusted_unit_price'], common, calculation, '₽/сотка')})
    report['properties'] = [{'id':'land','name':'Участок У-09','fields':{
        'address':fact('Ламповый ряд, У-09','LAND'), 'type':fact('Участок ИЖС','LAND'),
        'area':fact(9,'LAND',unit='соток'),'cadastral':fact('Синтетический У-09','LAND'),
        'valuation_date':fact(DATE,*common),'owner':fact(report['subject'],'LAND'),
        'communications':fact('Газ и электричество подведены к границе','LAND'),
        'encumbrances':missing('Раздел выписки об обременениях отсутствует'),
        'market_value':valuation['fields']['realistic'],
        'pledge_value':missing('Договорная стоимость залога не представлена')}, 'valuation':valuation}]


def has_text(pages, *expected):
    document = ' '.join(' '.join(pages).split())
    assert all(value in document for value in expected), [value for value in expected if value not in document]


def pdf_pages(path):
    return [p.extract_text() for p in PdfReader(path).pages]


def pdf_manifest(output, reports, poppler):
    manifest = {}
    page_root = output/'pages'
    page_root.mkdir()
    for name, path in reports.items():
        reader = PdfReader(path)
        destination = page_root/name
        destination.mkdir()
        pages = pdf_pages(path)
        (destination/'text.txt').write_text('\n'.join(f'=== {i} ===\n{s}' for i,s in enumerate(pages,1)),encoding='utf-8')
        command(poppler, '-r','130','-png', path, destination/'page')
        png = sorted(destination.glob('page-*.png'))
        assert len(png) == len(pages)
        internal = 0
        urls = set()
        for index, page in enumerate(reader.pages, 1):
            assert abs(float(page.mediabox.width)-595.276)<.1 and abs(float(page.mediabox.height)-841.89)<.1
            assert f'{index} / {len(pages)}' in pages[index-1]
            for entry in page.get('/Annots', []):
                obj = entry.get_object()
                if '/Dest' in obj:
                    dest = obj['/Dest'][0]
                    assert any(p.indirect_reference == dest for p in reader.pages)
                    internal += 1
                if obj.get('/A', {}).get('/URI'):
                    urls.add(obj['/A']['/URI'])
        assert [reader.get_destination_page_number(item) for item in reader.outline] == list(range(len(pages)))
        if name in {'full','property'}:
            assert {'https://example.test/lamps/08','https://example.test/lamps/10'} <= urls
        if name == 'full':
            assert internal == 5
        manifest[name] = {'pdf':str(path),'sha256':sha(path),'pages':[str(x) for x in png],
                          'internal_links':internal,'urls':sorted(urls)}
        python(output/'package/modules/financial/scripts/check_terminology.py', path)
    write(output/'qa-manifest.json', manifest)


def run_financial(package, folder, work, case, report=None, code=0):
    if report is not None:
        write(folder/'report.json', report)
    write(folder/'case.json', case)
    path = package/'modules/financial/scripts/run_local_analysis.py'
    return json.loads(python(path, folder/'case.json', work, code=code))


def financial_current(package, work):
    current = work/'current'
    manifest = read(current/'manifest.json')
    for rel, digest in manifest['tools']['unified_renderer'].items():
        assert sha(package/rel) == digest
    for row in manifest['inputs']:
        assert sha(current/row['snapshot']) == row['sha256']
    for rel, digest in manifest['artifacts'].items():
        assert sha(current/rel) == digest
    return read(current/'stages/coverage.json')


def revise_debt(folder, case):
    debt = read(folder/'debt.json')
    new = {'id':'SCHEDULE','file':'SCHEDULE.txt','locator':'Справка, строка 1','sha256':sha(folder/'SCHEDULE.txt')}
    case['sources'].append(new)
    debt['sources'].append(new)
    row = debt['records'][0]
    row.pop('monthly_payment')
    row.pop('payments')
    row['amounts'] = {'principal':'2200000.00','interest':'100000.00','fees':'0.00',
                      'total':'2300000.00','overdue':'0.00'}
    row['sources'] = ['SCHEDULE']
    row['payment_schedule'] = {'complete':True,'as_of':DATE,'sources':['SCHEDULE'],'payments':[
        {'id':'P1','date':'2026-11-20','amount':'2000000.00','sources':['SCHEDULE']},
        {'id':'P2','date':'2026-12-17','amount':'300000.00','sources':['SCHEDULE']}]}
    write(folder/'debt-revised.json', debt)
    case['steps']['debt_register'] = 'debt-revised.json'
    case['steps']['coverage']['review_id'] = 'reviewed-schedule-2026-11-17'
    case['steps']['coverage']['timing']['reason'] = (
        'Сверены даты платежей новой справки. Допущение о поступлении в начале интервала сохранено.')


def workshop(package, folder, output, reports):
    case, raw = read(folder/'case.json'), read(folder/'base-report.json')
    work = folder/'work'
    assert run_financial(package, folder, work, case, raw)['status']=='success'
    current = work/'current'
    first = financial_current(package, work)
    assert first['resources']['value'] == '4200000.00'
    assert first['payments']['value'] is None and first['payments']['scenario_value']=='3300000.00'
    assert first['payments']['known_subtotal']=='3300000.00'
    assert first['coverage_ratio']['scenario_value']=='1.272727'
    assert first['max_dated_deficit']['scenario_value']=='300000.00'
    assert first['relative_deficit']['scenario_value']=='10.000000'
    assert not first['complete'] and first['scenario_complete']
    pdf = current/'report.pdf'
    old_sha = sha(pdf)
    old_manifest = sha(current/'manifest.json')
    old_register = sha(current/'stages/debt_register.json')
    revise_debt(folder, case)
    assert run_financial(package, folder, work, case)['status']=='success'
    new = financial_current(package, work)
    assert new['complete'] and new['resources']['value']=='4200000.00'
    assert new['payments']['value']=='2300000.00'
    assert new['coverage_ratio']['value']=='1.826087'
    assert new['max_dated_deficit']['value']=='800000.00' and new['max_dated_deficit']['date']=='2026-11-20'
    assert new['relative_deficit']['value']=='26.666667'
    assert new['changes']['inputs_changed']
    revision = next(p for p in (work/'backups').iterdir() if sha(p/'report.pdf')==old_sha)
    assert sha(revision/'manifest.json')==old_manifest and sha(revision/'stages/debt_register.json')==old_register
    reports['financial-initial'] = revision/'report.pdf'
    refreshed_register = read(current/'stages/debt_register.json')
    assert refreshed_register['changes']['contracts'] == [{'contract_id':'D','change':'updated'}]
    assert refreshed_register['source_versions']['SCHEDULE'] == sha(folder/'SCHEDULE.txt')
    assert run_financial(package, folder, work, case)['status']=='success'
    rerun = financial_current(package, work)
    assert not rerun['changes']['inputs_changed']
    assert {k:v for k,v in rerun.items() if k!='changes'} == {k:v for k,v in new.items() if k!='changes'}
    reports['financial-revised'] = pdf
    assert len(pdf_pages(pdf)) == len(pdf_pages(revision/'report.pdf')) == 1
    has_text(pdf_pages(revision/'report.pdf'),'1,27 раз * **','742','2026-11-16 [FIN-BKI]')
    has_text(pdf_pages(pdf),'1,83 раз','0,80 млн ₽','742','2026-11-16 [FIN-BKI]')
    assert sha(pdf) != old_sha
    new_sha = sha(pdf)

    # The explicit informational output follows the halted attempt in the same case.
    missing_bki = deepcopy(case)
    missing_bki['financial_documents']['credit_reports'] = []
    stopped = run_financial(package, folder, work, missing_bki, code=2)
    write(folder/'stopped.json', stopped)
    assert stopped['status']=='stopped' and stopped['stage']=='financial_intake'
    assert any(x['code']=='credit_report_missing' for x in stopped['gaps'])
    assert not (work/stopped['attempt_dir']/'report.pdf').exists() and sha(pdf)==new_sha
    info = {k:raw[k] for k in ('schema_version','mode','report_id','subject','as_of','demo','sources')}
    info['title'] = 'Информационная форма по учебной мастерской'
    info['sections'] = {'financial':{'fields':{
        'summary':missing('Финансовый анализ остановлен. Предоставьте отчёт Учебного БКИ заёмщика.'),
        'amount':raw['sections']['financial']['fields']['amount'],
    }}}
    for group in ('periods','balance_dates','statements'):
        info['sections']['financial'][group] = raw['sections']['financial'][group]
    write(folder/'information.json', info)
    reports['financial-informational'] = output/'financial-informational.pdf'
    python(package/'scripts/render_report.py',folder/'information.json',reports['financial-informational'])
    has_text(pdf_pages(reports['financial-informational']),'Финансовый анализ остановлен','Предоставьте отчёт Учебного БКИ заёмщика.', '2025')
    assert run_financial(package, folder, work, case)['status']=='success'


def full(package, folder, reports):
    case, raw = read(folder/'case.json'), read(folder/'base-report.json')
    appraisal(package, folder, raw)
    raw['sources'].append(source('PROJECT','Учебная модель теплицы','PROJECT.txt'))
    raw['persons'][0]['checks'] = {'egrul':{
        'result':fact('Компания действует. Полномочия не проверены.','PROJECT'),
        'scope':fact('Учебная выписка, только запись о компании','PROJECT')}}
    budget = read(folder/'budget.json')
    assert sum(value for _,value in budget) == 3000000
    raw['sections']['project'] = {'fields':{'purpose':fact('Монтаж учебной теплицы','PROJECT'),
        'dates':fact('Плановый монтаж к 31.12.2026','PROJECT'),
        'budget':fact(3000000,'PROJECT',unit='₽'),
        'own_funds':fact(0,'PROJECT',unit='₽'),
        'repayment_source':fact('Сценарная продажа участка У-09','PROJECT')},
        'budget':[{'item':fact(k,'PROJECT'),'amount':fact(v,'PROJECT',unit='₽'),
                   'source':fact('Новый заём','PROJECT')} for k,v in budget]}
    raw['sections']['cover'] = {'fields':{'project_summary':fact('Учебная теплица на участке У-09','PROJECT'),
        'repayment':fact('Основной долг в конце срока','OFFER'),
        'conclusion':fact('Проектный остаток зависит от даты продажи. Прежние обязательства показаны отдельным расчётом.','PROJECT')},
        'documents':[fact('Карточка проекта, бюджет и выписка об участке','PROJECT','LAND'),
                     fact('Условия нового займа и годовые формы','OFFER','ANNUAL')]}
    raw['sections']['conclusion'] = {'fields':{'limitations':fact('Поступление от продажи зависит от даты сделки.','PROJECT'),
        'requests':missing('Нужны подтверждения покупателя и условий расчёта, полный раздел обременений.'),
        'summary':fact('Итог приведён по условиям учебной модели.','PROJECT')},
        'obligations':[{'creditor':fact('Учебный банк, договор D','TURNOVER'),
                        'principal':missing('Справка не раскрывает остаток основного долга'),
                        'due':missing('Подтверждённый срок не представлен'),
                        'security':missing('Сведения об обеспечении не представлены')}]}
    f = lambda value:fact(value,'PROJECT')
    raw['project_return'] = {'schema_version':1,'repayment_source':f('Продажа участка в сценарии'),
        'day_count':f('actual_365_fixed'),'issue_day':f('exclude'),'repayment_day':f('include'),'opening_cash':f(0),
        'tranches':[{'date':f(d),'amount':f(a)} for d,a in [('2026-11-30',1500000),('2026-12-31',1500000)]],
        'rates':[{'date':f('2026-11-30'),'annual_percent':f(24),'basis':f('Условия займа')}],
        'costs':[{'date':f('2026-12-31'),'amount':f(3000000),'basis':f('Монтаж теплицы')}],
        'repayments':[],'receipts':[],'debt_charges':[],
        'valuations':{'market':raw['properties'][0]['fields']['market_value'],
                      'pledge':missing('Договорная стоимость залога не представлена'), 'cost':f(3000000)},
        'scenarios':[{'id':sid,'label':f(label),'date':f('2028-05-31'),'sale_date':f(date),
                      'sale_amount':f(4600000),'sale_expenses':f(100000)}
                     for sid,label,date in [('on_time','Продажа в срок','2028-05-31'),('late','Поздняя продажа','2028-06-10')]]}
    raw['sections']['turnover'] = {'fields':{'period':fact('01.11.2025–31.10.2026','TURNOVER')}}
    raw['sources'].append(source('TURNOVER','Учебная выписка по расчётному счёту','BANK.txt'))
    raw['sections']['turnover']['monthly_complete'] = True
    raw['sections']['turnover']['monthly'] = [{'month':fact(row['date'][:7],'TURNOVER'),
         'receipts':fact(int(Decimal(row['credit'])),'TURNOVER',unit='₽'),
         'principal_paid':fact(0,'TURNOVER',unit='₽'),'interest_paid':fact(0,'TURNOVER',unit='₽')}
         for row in read(folder/'flow.json')['operations']]
    case['source_files'] = ['LAND.txt','A1.txt','A2.txt','appraisal.json','appraisal-result.json','PROJECT.txt','budget.json']
    work = folder/'work'
    assert run_financial(package,folder,work,case,raw)['status']=='success'
    financial_current(package,work)
    current = work/'current'
    reports['full']=current/'report.pdf'
    inputs = read(current/'unified-input.json')
    assert inputs['persons'][0]['score']['value'] is None
    assert inputs['persons'][0]['score']['status'] == 'not_applicable'
    assert inputs['persons'][0]['score']['sources']==['FIN-BKI']
    pages = pdf_pages(reports['full'])
    has_text(pages,'Медианы и итоговые сценарии','2 221 875','1 777 500','Отсутствие кредитной истории подтверждено.',
             'Сценарный расчёт','Расчёт возврата по проектной сделке')
    parties = next(p for p in pages if 'Участники сделки' in p and 'Рейтинг БКИ' in p)
    assert 'Рейтинг БКИ' in parties and '742' not in parties
    has_text(pages,'4 050 410,96 ₽','4 500 000 ₽','449 589,04 ₽','-4 050 410,96 ₽')
    budget_continuation = next(p for p in pages if 'На что привлекают деньги · продолжение' in p)
    has_text([budget_continuation], 'Статья', 'Сумма', 'Основание', 'Приёмка')
    # Reuse the actual accepted payload's modules without recalculating or recollecting.
    options = [('property', ('properties',)), ('glasshouse-borrower', ('persons',)), ('glasshouse-financial', ('sections','persons'))]
    for name, keys in options:
        mode = name.removeprefix('glasshouse-')
        smaller = {k:inputs[k] for k in ['schema_version','title','report_id','subject','as_of','demo','sources',*keys]}
        smaller['mode']=mode
        path = folder/f'{name}.json'
        write(path, smaller)
        reports[name] = folder/f'{name}.pdf'
        python(package/'scripts/render_report.py',path,reports[name])
    standalone = pdf_pages(reports['glasshouse-financial'])
    assert len(standalone)==1
    inline = next(p for p in pages if 'Покрытие обязательств' in p)
    def remove_page_number(page):
        return re.sub(r'(?m)^\d+ / \d+$', '', page)
    assert remove_page_number(standalone[0]) == remove_page_number(inline)
    has_text(pdf_pages(reports['property']),'2 221 875','1 777 500','У-08','У-10')
    has_text(pdf_pages(reports['glasshouse-borrower']),'Компания действует','Отсутствие кредитной истории подтверждено.')


def participants(package, folder, reports):
    run = folder/'collection'
    cli = package/'scripts/borrower-scoring'
    def collect(*args):
        return json.loads(command('bash', cli,'--run-dir',run,*args))
    ident='9000000017'
    name='ООО «Нарисованный флюгер»'
    plan = {'schema_version':1,'deal_id':'SYN-VANE','project_dir':str(folder),'mode':'borrower',
            'participants':[{'id':'company','kind':'legal','name':name,'inn':ident,'roles':['borrower']}],
            'limits':{'timeout_seconds':45,'max_pages':1000}}
    write(folder/'plan.json', plan)
    saved = collect('plan','--input',folder/'plan.json')
    collect('confirm','--hash',saved['plan_hash'])
    observed = '2026-11-17T11:00:00+03:00'
    write(folder/'results.json',[{'task_id':'company:2','summary':'Компания действует. Полномочия руководителя не установлены.',
        'observed_at':observed,'identity':'confirmed','query':{'inn':ident},'evidence_paths':['REGISTER.txt']}])
    collect('import-results','--input',folder/'results.json')
    write(folder/'review.json',{'schema_version':1,'reviewer':'Учебный аналитик','reviewed_at':observed,
        'scope':'Выписка, журнал источника и БКИ относятся к проверке лиц. Условия займа прочитаны для проверки границ поручения.',
        'inventory_complete':True,
        'documents':[{'path':p,'sha256':sha(folder/p),'summary':msg} for p,msg in [
            ('REGISTER.txt','Выписка по совпадающему ИНН, компания действует.'),
            ('COURT-ATTEMPT.txt','CAPTCHA; выдача недоступна.'),
            ('BKI.txt','Первичный отчёт компании от 16.11.2026, 613 из 999.'),
            ('OFFER.txt','Условия займа к поручению об оформлении не относятся.')]],
        'independent_actions':[{'action':'Проверить выдачу КАД','status':'unavailable','reason':'В сохранённом журнале CAPTCHA.'}],
        'gaps':[{'id':'kad-unavailable','task_id':'company:5','kind':'source','problem':'КАД вернул CAPTCHA. Выдача не получена.',
                 'location':'COURT-ATTEMPT.txt','action':'Проверить КАД по ИНН, когда доступ восстановится.',
                 'owner':'agent','availability':'not_document','basis':[sha(folder/'COURT-ATTEMPT.txt')]}]})
    collect('review-materials','--input',folder/'review.json')
    status = collect('status')
    assert not status['ready'] and status['counts']['complete']==1
    evidence_dates={sha(folder/'REGISTER.txt'):{'document_date':'2026-11-16','obtained_at':observed}}
    write(folder/'source-dates.json',evidence_dates)
    state_sha=sha(run/'state.json')
    prepared=folder/'prepared.json'
    python(package/'scripts/prepare_collection.py','--run-dir',run,'--as-of',DATE,
           '--source-dates',folder/'source-dates.json','--output',prepared)
    assert sha(run/'state.json')==state_sha and not list(folder.rglob('*.xlsx'))
    raw=read(prepared)
    assert raw['mode']=='borrower'
    assert raw['persons'][0]['checks']['egrul']['result']['status']=='confirmed'
    assert raw['persons'][0]['checks']['kad']['result']['status']=='missing'
    raw['demo']=True
    primary = source('PRIMARY-BKI','Исходный отчёт учебного БКИ','BKI.txt, страница 1','2026-11-16')
    primary.update(obtained_at='2026-11-16T12:00:00+03:00',credit_report={'bureau':'Учебное БКИ','person_id':'company'})
    raw['sources'].append(primary)
    raw['persons'][0]['roles']=['заёмщик']
    raw['persons'][0]['score']=fact(613,'PRIMARY-BKI')|{'as_of':'2026-11-16'}
    raw['persons'][0]['score_max']=999
    write(folder/'report.json', raw)
    reports['borrower']=folder/'borrower.pdf'
    python(package/'scripts/render_report.py',folder/'report.json',reports['borrower'])
    pages=pdf_pages(reports['borrower'])
    has_text(pages, 'CAPTCHA', 'Компания действует','613','2026-11-16 [PRIMARY-BKI]')
    assert not any('Покрытие обязательств' in p for p in pages)
    assert 'Обязательный БКИ' not in ' '.join(pages)
    assert '.. Действие:' not in ' '.join(pages)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--poppler',default='pdftoppm')
    args=parser.parse_args()
    output=args.output.resolve()
    output.mkdir()
    package=output/'package'
    poppler = Path(args.poppler).resolve() if '/' in args.poppler else args.poppler
    shutil.copytree(args.package,package,ignore=shutil.ignore_patterns('__pycache__','.DS_Store'))
    assert not any(path.is_symlink() for path in package.rglob('*'))
    inputs=output/'deals'
    inputs.mkdir()
    for name in ('workshop','participants','glasshouse'):
        shutil.copytree(FIXTURES/name, inputs/name)
    os.chdir(output)
    reports={}
    workshop(package,inputs/'workshop',output,reports)
    participants(package,inputs/'participants',reports)
    full(package,inputs/'glasshouse',reports)
    pdf_manifest(output,reports,poppler)
    print(output/'qa-manifest.json')


if __name__=='__main__':
    main()
