"""Read dated evidence for the full form without granting a current verification."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import re

from report_schema import obj, stamp, text

MONTHS = 'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()


def excluded(value):
    import unicodedata
    compact = re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC',value).casefold())
    return bool(re.search(r'глаз(?:а|ом|у|е)?бог[ауом]?|glaz(?:a)?bog', compact))


def russian_date(line):
    found = re.search(r'(\d{1,2}) (\w+) (\d{4})', line.lower())
    if not found or found[2] not in MONTHS:
        raise ValueError('Не удалось установить дату документа')
    return date(int(found[3]), MONTHS.index(found[2])+1, int(found[1])).isoformat()


def owner(data, inn):
    if not re.fullmatch(r'\d{10}|\d{12}', inn):
        raise ValueError('Неверный ИНН документа')
    matches = [p for p in data['persons'] if p['identifier']['status']=='confirmed'
               and re.search(r'(?:^|ИНН\s*)'+inn+r'\b', str(p['identifier']['value']), re.I)]
    if len(matches) != 1:
        raise ValueError('ИНН документа не соответствует одному участнику')
    return matches[0]


def check_book(path, data):
    try:
        import openpyxl
    except ImportError as error:
        raise ValueError('Для таблицы проверок требуется openpyxl') from error
    book = openpyxl.load_workbook(path, read_only=True, data_only=False, keep_links=False)
    results = []
    try:
        for sheet in book:
            if sheet.sheet_state != 'visible':
                raise ValueError('Сверьте скрытый лист проверки до публикации')
            inn = day = None
            started = False
            entries = []
            for cells in sheet.iter_rows(min_col=2, max_col=5):
                if any(c.data_type in ('f','e') for c in cells):
                    raise ValueError('Проверка содержит формулу или ошибку. Нужна сверенная таблица значений')
                step, task, result, note = (' '.join(str(c.value).replace('\u200b','').split())
                                            if c.value is not None else '' for c in cells)
                if step == 'ИНН':
                    if inn is not None:
                        raise ValueError('Несколько ИНН на листе проверки')
                    inn = task
                elif step.startswith('Дата проверки'):
                    if day is not None:
                        raise ValueError('Несколько дат проверки')
                    day = russian_date(step)
                elif step == 'Шаг' and result.startswith('Результат'):
                    started = True
                elif started and (result or note):
                    if not step.isdigit() or not task:
                        raise ValueError('Неполная строка проверки')
                    label = str(cells[1].value).splitlines()[0].strip()
                    findings = str(cells[2].value).replace('\u200b','').strip() if result else ''
                    if note:
                        findings += '\nОбсуждение. ' + note
                    if excluded(task+' '+findings) or label.casefold().startswith('дополнительный отч'):
                        continue
                    entries.append((text(step+'. '+label, 'Шаг'), text(findings.strip(), 'Результат')))
            if not started or not inn or not day or day > data['as_of'] or not entries:
                raise ValueError('Не удалось проверить лист '+sheet.title)
            results.append((owner(data, inn)['id'], day, entries))
    finally:
        book.close()
    if not results:
        raise ValueError('Нет открытых листов проверки')
    return results


def credit_sheet(path, source, data):
    from pypdf import PdfReader
    reader = PdfReader(path)
    if len(reader.pages) < 5:
        raise ValueError('Нет сводки ОКБ')
    title, summary, deals = [' '.join(reader.pages[i].extract_text().split()) for i in (0,2,4)]
    inn = re.search(r'ИНН (\d{10})\b', summary)
    meta = source.get('credit_report', {})
    if (not inn or 'ОБЪЕДИНЕННОЕ КРЕДИТНОЕ БЮРО' not in title or meta.get('bureau') != 'ОКБ'
            or owner(data, inn[1])['id'] != meta.get('person_id')
            or russian_date(title) != source.get('document_date')):
        raise ValueError('Проверьте бюро, дату и ИНН отчёта ОКБ')
    money = r'([\d ]+(?:,\d{1,2})?) ₽'
    totals = re.search(r'Худший статус платежа (\d+) \d+ \d+ '+ ' '.join([money]*3),summary)
    negative = re.search(r'Активные обязательства с негативом .*?Просроченная задолженность (\d+) ',summary)
    pattern = (r'Заемщик '+money+r' \d{2}\.\d{2}\.\d{4} (\d{2}\.\d{2}\.\d{4}) '
               r'Номер сделки Кредитор Тип Общая задолженность Просроченная задолженность (\S+) '
               r'.*?Договор займа \(кредита\) '+money+' '+money)
    def rub(s):
        return Decimal(s.replace(' ','').replace(',','.'))
    rows = [(ref, due, rub(limit), rub(balance), rub(late))
            for limit, due, ref, balance, late in re.findall(pattern, deals)]
    if (not rows or not totals or not negative or len(rows) != int(totals[1])
            or len({r[0] for r in rows}) != len(rows)
            or any(sum(r[j] for r in rows) != rub(totals[j]) for j in (2,3,4))):
        raise ValueError('Не все договоры ОКБ сверены со сводкой')
    return meta['person_id'], source['document_date'], rows, int(negative[1])


def movements(path, files, as_of):
    first = str(int(as_of[:4])-1)+as_of[4:7]
    totals = defaultdict(lambda: [0,0,0])
    seen = set()
    for doc, page, line, day, account, direction, cents in json.loads(path.read_text(encoding='utf-8')):
        key = (doc,page,line)
        if (key in seen or str(doc) not in files or stamp(day,'Дата операции') > as_of
                or direction not in ('in','out') or type(cents) is not int or cents < 0 or not account):
            raise ValueError('Повтор или ошибка в реестре банковских операций')
        seen.add(key)
        if first <= day[:7] < as_of[:7]:
            row = totals[day[:7]]
            row[0] += 1
            row[1 if direction=='in' else 2] += cents
    if len(totals) != 12:
        raise ValueError('Сверьте охват выписок за двенадцать месяцев. Отсутствие строк не подтверждает нулевой оборот')
    return sorted(totals.items())


def load_documents(data, agreement, base):
    config = data.get('working_copy',{}).get('documents')
    if not config:
        if data.get('working_copy',{}).get('findings'):
            raise ValueError('Нет книги проверки для выводов')
        return
    if not any(row.get('path') == '/working_copy/documents' and row.get('value') == config
               and row.get('decision') for row in agreement['checks']):
        raise ValueError('Закрепите состав документов в agreed-inputs.json')
    obj(config, {'checks','credit','ledger','statements'}, 'documents')
    files = {f['sha256']: f['path'] for f in agreement['calculation_files']}
    sources = {s['id']: s for s in data['sources']}

    def pinned(ref):
        digest = sources[ref].get('revision')
        if digest not in files:
            raise ValueError('Не закреплена версия документа '+ref)
        path = (base/files[digest]).resolve()
        if not path.is_relative_to(base.resolve()) or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('Изменился документ '+ref)
        return path

    archive = {'checks':[], 'credit':[], 'months':[]}
    for key in ('checks','credit'):
        refs = config.get(key, [])
        if not isinstance(refs,list) or len(set(refs)) != len(refs):
            raise ValueError('Ожидался список разных источников')
        for ref in refs:
            if key == 'checks':
                archive[key].extend(check_book(pinned(ref), data))
            else:
                archive[key].append(credit_sheet(pinned(ref), sources[ref], data))
    if 'ledger' in config or 'statements' in config:
        refs = config.get('statements')
        if not isinstance(refs,dict) or not refs:
            raise ValueError('Не заданы выписки')
        if len({sources[ref]['revision'] for ref in refs.values()}) != len(refs):
            raise ValueError('Повтор источника банковских операций')
        for ref in refs.values():
            pinned(ref)
        if 'ledger' not in config:
            raise ValueError('Нет реестра операций')
        archive['months'] = movements(pinned(config['ledger']), refs, data['as_of'])
    for kind in ('credit','checks'):
        keys = [(row[0], row[1]) for row in archive[kind]]
        if len(set(keys)) != len(keys):
            raise ValueError('Несколько версий для одного участника на ту же дату')
    reports = {pid for pid,_,_ in archive['checks']}
    findings = data['working_copy'].get('findings',[])
    if findings and {row['person'] for row in findings} != reports:
        raise ValueError('Сверьте состав участников в выводах и книге')
    for pid,day,entries in archive['checks']:
        if findings and any('фссп' in label.casefold() for label,_ in entries):
            if not any(row['person']==pid and 'фссп' in row['topic']['value'].casefold()
                       for row in findings):
                raise ValueError('Укажите результат проверки ФССП за '+day+' для соответствующего участника')
    for row in findings:
        summary = row['conclusion']['value'].strip().casefold().replace('ё','е')
        if not summary or summary.rstrip('.') in {'отчет в папке','см. отчет','файл приложен'}:
            raise ValueError('Вместо расположения файла укажите вывод')
    data['archive_tables'] = archive

