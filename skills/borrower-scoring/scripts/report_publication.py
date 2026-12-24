"""Numeric output boundary for a new publication of the unified report."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
import fcntl
from pathlib import Path
import json
import os
import re
import tempfile

from report_acceptance import pointer


TOKEN = re.compile(r'\{\{(num|date|id|quote|escrow):(/[^{}\n]+)\}\}')
FULL_DATE = re.compile(r'(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})(?!\d)')
MONTHS = ('января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября',
          'октября', 'ноября', 'декабря')
NAMED_DATE = re.compile(r'(?<![\w.,])([1-9]|[12]\d|3[01])\s+(' + '|'.join(MONTHS) +
                        r')(?:\s+(\d{4})(?:\s*г\.)?)?\b', re.IGNORECASE)
DIGIT = re.compile(r'\d')
IDENTIFIER = re.compile(r'(?:№\s*)?[\w./:-]{1,140}')
CADASTRAL = re.compile(r'\d{2}:\d{2}:\d{6,7}:\d+')
PERSON_IDENTIFIER = re.compile(r'(?:(?:ИНН|ОГРН|ОГРНИП|паспорт)\s+)?'
                               r'(?:\d{10}|\d{12}|\d{13}|\d{15}|\d{4}\s+\d{6})', re.IGNORECASE)
NUMBERED_NAME = re.compile(r'№\s*(?:[A-Za-zА-Яа-яЁё]+[-/])?\d+(?:[./:-]\d+)*(?!\w)')
QUANTITATIVE_LABEL = re.compile(
    r'\d\s*(?:[%‰₽€$£¥×]|x\b|млн\b|млрд\b|тыс\b|руб(?:лей|ля)?\b|раз\b|м[²³]|соток\b'
    r'|million(?:s)?\b|billion(?:s)?\b|thousand(?:s)?\b|percent\b|times\b|ruble(?:s)?\b)'
    r'|(?:[₽€$£¥]|\b(?:RUB|USD|EUR|GBP)\b)\s*[+−-]?\d'
    r'|(?<![\w:])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?![\d:])'
    r'|(?<!\w)\d+[.,]\d+(?!\w)|\d\s*[+*×⋅÷=]\s*[+−-]?\d'
    r'|\b(?:покрыти\w*|доходност\w*|выручк\w*|прибыл\w*|ставк\w*|дефицит\w*|'
    r'итог\w*|оценк\w*|стоимост\w*|долг\w*|сумм\w*|плат[её]ж\w*|остат\w*|коэффициент\w*|процент\w*)'
    r'\s*[:=]?\s*[+−-]?\d+', re.IGNORECASE)
DURATION = re.compile(r'[1-9]\d{0,3}\s+(?:месяц(?:а|ев)?|мес\.?|день|дня|дней|год(?:а)?|лет)', re.IGNORECASE)
YEAR = r'(?:19|20)\d{2}'
MONTH_NAMES = r'январь|февраль|март|апрель|май|июнь|июль|август|сентябрь|октябрь|ноябрь|декабрь'
FISCAL_PERIOD = re.compile(
    r'(?:(?:' + MONTH_NAMES + r')\s*[-–—]\s*(?:' + MONTH_NAMES + r')\s+'
    r'|(?:[1-9]|1[0-2])\s+(?:мес\.?|месяц(?:а|ев)?)\s+'
    r'|(?:[1-4]|IV|III|II|I)\s+(?:квартал|кв\.?)\s+'
    r'|(?:I{1,2}|[12])\s+полугодие\s+)?'
    + YEAR + r'(?:\s+г(?:од(?:а)?)?\.?)?(?:\s*\((?:РСБУ|МСФО)\))?', re.IGNORECASE)


def publication_file(destination):
    return Path(destination).with_suffix('.publication.json')


def verify_archive(path, src, destination, raw, decode, contents):
    if 'publication_version' in raw or publication_file(destination).exists():
        raise ValueError('Архивный режим не применим к проверяемой редакции')
    manifest = decode(path.read_text(encoding='utf-8'))
    if not isinstance(manifest, dict) or 'publication_version' in manifest:
        raise ValueError('Манифест не подтверждает архивный вход')
    if not (manifest.get('kind') in {'archived-unified-report-1.0', 'saved-collection-report-1.0'}
            or str(manifest.get('version', '')).startswith('project-return-')
            or 'tools' in manifest and 'run_id' in manifest):
        raise ValueError('Неизвестный формат манифеста архивного отчёта')
    root = path.parent.resolve()
    if not src.is_relative_to(root):
        raise ValueError('Архивный вход должен находиться в сохранённой редакции')
    files = manifest.get('artifacts', manifest.get('sha256', {}))
    name = src.relative_to(root).as_posix()
    if not isinstance(files, dict) or files.get(name) != sha256(contents).hexdigest():
        raise ValueError('Архивный вход не совпадает с контрольной суммой манифеста')
    retained_name = manifest.get('archived_pdf', 'report.pdf')
    if not isinstance(retained_name, str) or Path(retained_name).is_absolute():
        raise ValueError('Нужен относительный путь к ранее сохранённому PDF')
    retained = (root / retained_name).resolve()
    if not retained.is_relative_to(root) or not retained.is_file() or retained.suffix.lower() != '.pdf':
        raise ValueError('Нужен ранее сохранённый PDF из архивного комплекта')
    retained_bytes = retained.read_bytes()
    if not retained_bytes.startswith(b'%PDF-') or files.get(retained_name) != sha256(retained_bytes).hexdigest():
        raise ValueError('Ранее сохранённый PDF не совпадает с контрольной суммой манифеста')
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        if not PdfReader(BytesIO(retained_bytes)).pages:
            raise ValueError('Нужен сохранённый PDF со страницами')
    except PdfReadError as error:
        raise ValueError('Сохранённый архивный PDF повреждён') from error
    if retained == destination.resolve() or destination.is_file() and retained.samefile(destination):
        raise ValueError('Повтор не может заменить ранее сохранённый архивный PDF')


def agreement_digest(base):
    path = base / 'agreed-inputs.json'
    return sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def stamp_data(raw, base, *, investor_view=None):
    result = {'publication_version': 1, 'publication_proofs': proof_markers(raw),
              'publication_agreement': agreement_digest(base)}
    if investor_view is not None:
        result.update(composition='investor', layout_version='investor-1', investor_hidden=investor_view['hidden'])
    return result


def write_stamp(raw, destination, base, *, investor_view=None):
    path = publication_file(destination)
    payload = json.dumps(stamp_data(raw, base, investor_view=investor_view), ensure_ascii=False, sort_keys=True).encode('utf-8')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.' + path.name + '-', delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
            return True
        except FileExistsError:
            if path.read_bytes() != payload:
                raise ValueError('Для изменившегося комплекта нужна новая редакция')
            return False
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def output_lock(directory):
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def require_current(raw, base, destination, decode, *, investor=None):
    for path in (publication_file(destination), base / 'manifest.json'):
        if not path.is_file():
            continue
        record = decode(path.read_text(encoding='utf-8'))
        if not isinstance(record, dict):
            raise ValueError('Некорректный манифест редакции')
        if 'publication_version' in record and (
                raw.get('publication_version') != record['publication_version']
                or proof_markers(raw) != record.get('publication_proofs')
                or agreement_digest(base) != record.get('publication_agreement')):
            raise ValueError('Из сохранённой редакции удалён или изменён контракт публикации')
        if path == publication_file(destination) and 'publication_version' in record and investor is not None:
            if investor != (record.get('composition') == 'investor'):
                raise ValueError('Для другого состава отчёта нужна новая редакция PDF')


def proof_markers(raw):
    markers = {key: raw[key] for key in ('verified_checks', 'verified_project', 'financial_receipt',
                                        'appraisal_calculations_version') if key in raw}
    if 'composition' in raw:
        markers['composition'] = raw['composition']
    if 'participant_observations' in raw:
        markers['participant_observations'] = raw['participant_observations']
        markers['participant_sources'] = {source['id']: source for source in raw.get('sources', [])
                                          if 'participant_scope' in source}
    investor_sheet = raw.get('sections', {}).get('financial', {}).get('investor_sheet')
    flows = raw.get('sections', {}).get('financial', {}).get('bank_flows')
    if flows is not None:
        markers['bank_flows'] = flows
    if investor_sheet is not None:
        markers['investor_sheet'] = investor_sheet
    if 'escrow' in raw:
        markers['escrow'] = raw['escrow']
    if 'working_copy' in raw:
        markers['working_copy'] = raw['working_copy']
    coverage = raw.get('sections',{}).get('project',{}).get('coverage')
    if coverage:
        markers['coverage'] = coverage
    markers['property_appraisals'] = {prop['id']: prop['valuation']['verified_calculation']
                                     for prop in raw.get('properties', [])
                                     if 'verified_calculation' in prop.get('valuation', {})}
    # Archive pinning is independent of the floating-point JSON parser used in the renderer.
    encoded = json.dumps(markers, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return sha256(encoded).hexdigest()


def known(fact):
    return isinstance(fact, dict) and fact.get('status') in {'confirmed', 'calculated'} and fact.get('value') is not None


def quote_exists(reference, value, base):
    path = (base / reference['path']).resolve()
    if not path.is_relative_to(base):
        return False
    content = path.read_bytes()
    if sha256(content).hexdigest() != reference['sha256']:
        raise ValueError('Изменилась редакция цитируемого документа')
    if path.suffix.casefold() == '.pdf':
        from io import BytesIO
        from pypdf import PdfReader

        text = '\n'.join(page.extract_text() or '' for page in PdfReader(BytesIO(content)).pages)
    else:
        try:
            text = content.decode('utf-8-sig')
        except UnicodeDecodeError:
            return False
    return ' '.join(value.split()) in ' '.join(text.split())


def explicit_facts(agreement, data, base):
    if not agreement:
        return set(), set(), set(), set()
    files = {record['sha256']: record for record in agreement.get('calculation_files', [])}
    sources = {record['id']: record for record in data['sources']}
    allowed, quotes, identifiers, labels = set(), set(), set(), set()
    for row in agreement['checks']:
        if not isinstance(row.get('decision'), str) or not row['decision'].strip():
            continue
        path = row['path']
        try:
            original = pointer(data, path)
        except ValueError:
            continue
        if row.get('kind') == 'label':
            source = sources.get(row.get('source'))
            document = files.get(source.get('revision')) if source else None
            if (not isinstance(original, str) or not document or TOKEN.search(original)
                    or not quote_exists(document, original, base)):
                raise ValueError('Название или подпись отсутствует в сохранённом источнике: ' + path)
            labels.add(path)
            continue
        if (known(original) and original['status'] == 'confirmed' and original['sources']
                and all(sources[ref].get('revision') in files for ref in original['sources'])):
            allowed.add(path)
            kind = row.get('kind')
            if kind not in {'quote', 'id'}:
                continue
            source = row.get('source')
            value = original['value']
            if (source not in original['sources'] or not isinstance(value, str)
                    or not quote_exists(files[sources[source]['revision']], value, base)):
                raise ValueError('Цитата или реквизит отсутствует в сохранённом источнике: ' + path)
            if kind == 'id':
                if not identifier_at(path, value):
                    raise ValueError('Неверный формат реквизита: ' + path)
                identifiers.add(path)
            else:
                quotes.add(path)
    return allowed, quotes, identifiers, labels


def appraisals(data):
    return {str(i) for i, prop in enumerate(data['properties']) if 'verified_calculation' in prop['valuation']}


def contract_aggregate(path):
    return re.fullmatch(r'/sections/turnover/contracts/[0-9]+/(?:received|balance)', path) is not None


LOAN_TERMS = {'/sections/financial/fields/commission',
              *(f'/sections/{section}/fields/{key}' for section in ('financial', 'cover')
                for key in ('amount', 'rate', 'term'))}


def path_owned(path, data, allowed, valued_properties):
    if path in allowed:
        return True
    if 'financial_receipt' in data:
        if contract_aggregate(path):
            return True
        if path.startswith(('/sections/financial/review/', '/sections/financial/statements/',
                            '/sections/financial/cashflow/', '/sections/financial/current_debt/',
                            '/sections/financial/ratios/', '/sections/financial/periods/',
                            '/sections/financial/balance_dates/', '/sections/turnover/monthly/')):
            return True
        if path.startswith('/persons/') and path.endswith('/score'):
            return True
        if path in LOAN_TERMS | {'/sections/turnover/receipts_average', '/sections/turnover/fields/period'}:
            return True
    if 'verified_project' in data:
        if (path.startswith('/project_return/') or
                path in {'/sections/project/fields/sale_on_time_balance', '/sections/project/fields/late_sale_balance',
                         '/sections/conclusion/fields/sale_on_time_balance', '/sections/conclusion/fields/late_sale_balance'}):
            return True
        budget = data['sections']['project']
        if path == '/sections/project/fields/budget' and budget.get('budget_complete'):
            return True
        if path.startswith('/sections/project/budget/') and path.endswith('/amount'):
            return True
    if path.startswith('/properties/'):
        parts = path.split('/')
        if len(parts) > 3:
            if parts[2] in valued_properties and (parts[3] == 'valuation'
                                                  or path.endswith(('/fields/area', '/fields/market_value', '/fields/valuation_date'))):
                # Text authored independently of the verified value stays subject to prose checks.
                return not path.endswith(('/fields/goal', '/fields/method', '/fields/sale_period',
                                          '/fields/limitations', '/fields/requests'))
            if parts[3] == 'debt_chart' and len(parts) == 6:
                if parts[-1] == 'debt' and 'verified_project' in data:
                    return True
                if parts[-1] == 'market' and parts[2] in valued_properties:
                    prop = data['properties'][int(parts[2])]
                    return (prop['debt_chart'][int(parts[4])]['date']['value']
                            == prop['fields']['valuation_date']['value'])
    if path.startswith('/persons/') and '/checks/' in path and 'verified_checks' in data:
        return True
    return False


def encode_part(key):
    return str(key).replace('~', '~0').replace('/', '~1')


def facts(tree, path=''):
    if isinstance(tree, dict):
        if 'status' in tree and 'value' in tree:
            yield path, tree
            return
        for key, value in tree.items():
            if key not in {'verified_project', 'verified_checks', 'verified_calculations', 'verified_calculation'}:
                yield from facts(value, path + '/' + encode_part(key))
    elif isinstance(tree, list):
        for index, value in enumerate(tree):
            yield from facts(value, path + '/' + str(index))


def check_totals(data):
    if data['mode'] in {'financial', 'full'}:
        from financial_receipt import needs_replay

        if needs_replay(data) and 'financial_receipt' not in data:
            raise ValueError('Для новой публикации с финансовыми показателями нужен проверенный расчёт')
    if 'project_return' in data and 'verified_project' not in data:
        raise ValueError('Для проектных показателей нужен сохранённый проверенный расчёт')
    if 'financial_receipt' not in data and any(person['score_max'] != 999 and known(person['score'])
                                               for person in data['persons']):
        raise ValueError('Нестандартная шкала БКИ требует сохранённого финансового комплекта')
    if data['persons'] and data['mode'] in {'full', 'borrower'} and 'verified_checks' not in data:
        if any(known(check['result']) or known(check['scope'])
               for person in data['persons'] for check in person['checks'].values()):
            raise ValueError('Для опубликованных результатов проверки участников нужен сохранённый комплект')


def retained_working_term(path, fact, data):
    return (path in LOAN_TERMS and 'financial_receipt' in data
            and 'credit_limitations' in (data['sections']['financial']['review'] or {})
            and fact['status'] == 'unverified' and bool(fact['sources']))


def validate_numeric(data, allowed, valued_properties):
    check_totals(data)
    for path, fact in facts(data):
        value = fact['value']
        if type(value) not in {int, float}:
            continue
        owned = path_owned(path, data, allowed, valued_properties)
        documentary_statement = (path.startswith('/sections/financial/statements/') and
                                 'financial_receipt' in data and fact['status'] in {'unverified', 'conflicting'})
        if not owned or not (known(fact) or documentary_statement or retained_working_term(path, fact, data)):
            raise ValueError('Число без подтверждённого происхождения: ' + path)
        if path in allowed:
            # A document cannot be used instead of a required calculation.
            parts = path.split('/')
            if path.endswith(('/sale_on_time_balance', '/late_sale_balance', '/match_count',
                              '/receipts_average', '/relative_deficit', '/coverage_ratio', '/fields/market_value')) or contract_aggregate(path):
                if not path_owned(path, data, set(), valued_properties):
                    raise ValueError('Производный показатель требует расчёта: ' + path)
            if (len(parts) > 4 and parts[1] == 'properties' and parts[3] == 'valuation'
                    and not path_owned(path, data, set(), valued_properties)):
                if parts[4] in {'calculations', 'adjustments'} or path.endswith(('/original_median',
                        '/adjusted_median', '/realistic', '/pessimistic', '/optimistic', '/liquidation', '/unit_price')):
                    raise ValueError('Производный показатель оценки требует расчёта: ' + path)
            if path.startswith('/sections/project/fields/budget') and data['sections']['project'].get('budget_complete'):
                if 'verified_project' not in data:
                    raise ValueError('Сумма полного бюджета требует проектного расчёта')


def as_date(value):
    if not isinstance(value, str) or not FULL_DATE.fullmatch(value):
        raise ValueError('Требуется календарная дата')
    return date.fromisoformat(value) if '-' in value else datetime.strptime(value, '%d.%m.%Y').date()


def valid_term(value):
    if not isinstance(value, str):
        return False
    if DURATION.fullmatch(value):
        return True
    try:
        if value.casefold().startswith('до '):
            as_date(value[3:])
            return True
        edges = re.split(r'\s+(?:—|–|по)\s+', re.sub(r'^с\s+', '', value, flags=re.IGNORECASE),
                         maxsplit=1, flags=re.IGNORECASE)
        return len(edges) == 2 and as_date(edges[0]) <= as_date(edges[1])
    except ValueError:
        return False


def validate_financial_text(data, quotes):
    commission = data['sections']['financial']['fields'].get('commission', {})
    if commission.get('value') is not None and (type(commission['value']) not in {int, float} or not commission.get('unit')):
        raise ValueError('Комиссию нужно передать числом с единицей измерения')
    for section in ('cover', 'financial'):
        fields = data['sections'][section]['fields']
        rate = fields['rate']['value']
        if rate is not None and type(rate) not in {float, int}:
            raise ValueError('Ставку нужно передать числом: /sections/' + section + '/fields/rate')
        term = fields['term']['value']
        path = '/sections/' + section + '/fields/term'
        if term is not None and path not in quotes and not valid_term(term):
            raise ValueError('Требуется срок или период в установленном формате: ' + path)
    planned = data['sections']['project']['fields'].get('planned_term')
    if planned and planned['value'] is not None and '/sections/project/fields/planned_term' not in quotes and not valid_term(planned['value']):
        raise ValueError('Укажите плановый срок в установленном формате')
    for index, entry in enumerate(data['sections']['financial']['periods']):
        path = f'/sections/financial/periods/{index}'
        value = entry['value']
        if value is not None and path not in quotes and not FISCAL_PERIOD.fullmatch(str(value)):
            raise ValueError('Требуется отчётный период в установленном формате: ' + path)


def display_fields(data):
    """Structural text printed outside the fact tables."""
    for key in ('title', 'subject', 'report_id'):
        yield data, key, '/' + key
    cover = data['sections']['cover']
    if cover.get('image'):
        yield cover['image'], 'caption', '/sections/cover/image/caption'
    for index, item in enumerate(cover.get('presented_documents', [])):
        for key in ('title', 'issuer'):
            if item.get(key):
                yield item, key, f'/sections/cover/presented_documents/{index}/{key}'
    for index, prop in enumerate(data['properties']):
        for key in ('id', 'name'):
            yield prop, key, f'/properties/{index}/{key}'
        for position, photo in enumerate(prop['photos']):
            yield photo, 'caption', f'/properties/{index}/photos/{position}/caption'
    for index, person in enumerate(data['persons']):
        for key in ('id', 'name'):
            yield person, key, f'/persons/{index}/{key}'
        for position in range(len(person['roles'])):
            yield person['roles'], position, f'/persons/{index}/roles/{position}'
    for index, source in enumerate(data['sources']):
        if source.get('credit_report'):
            yield source['credit_report'], 'bureau', f'/sources/{index}/credit_report/bureau'


def safe_label(text, path):
    remaining = NUMBERED_NAME.sub('', remove_dates(text))
    if QUANTITATIVE_LABEL.search(remaining):
        raise ValueError('Число в заголовке или подписи требует проверяемой вставки: ' + path)
    return text


def remove_dates(text):
    def replace(match):
        value = match[0]
        try:
            as_date(value)
        except ValueError:
            return value
        return ''

    def replace_named(match):
        day, month, year = match.groups()
        try:
            date(int(year or 2000), MONTHS.index(month.casefold()) + 1, int(day))
        except ValueError:
            return match[0]
        return ''

    return NAMED_DATE.sub(replace_named, FULL_DATE.sub(replace, text))


def identity_field(path):
    return (path.endswith(('/identifier', '/cadastral', '/fields/inn', '/analog')) or
            '/analogs/' in path and path.endswith('/id'))


def identifier_at(path, value):
    if path.endswith('/cadastral'):
        return all(CADASTRAL.fullmatch(part) for part in re.split(r'[\s;,]+', value.strip()))
    if path.endswith(('/identifier', '/fields/inn')):
        return all(PERSON_IDENTIFIER.fullmatch(part.strip()) for part in re.split(r'[;,]', value))
    return IDENTIFIER.fullmatch(value) and not QUANTITATIVE_LABEL.search(value)


def published_prose(path):
    return path.startswith(('/sections/', '/properties/', '/persons/', '/project_return/', '/working_copy/'))


def render_text(text, path, data, owned, quotes, identifiers, format_value, *, label=False):
    def insert(match):
        kind, target = match.group(1), match.group(2)
        if kind == 'escrow':
            number = data.get('escrow',{}).get('numbers',{}).get(target[1:])
            if not number:
                raise ValueError('Неизвестный договор эскроу')
            return f'Эскроу {number}'
        entry = pointer(data, target)
        if not isinstance(entry, dict) or 'value' not in entry or 'status' not in entry:
            raise ValueError('Вставка должна ссылаться на факт: ' + target)
        value = entry['value']
        if value is None:
            return '—'
        if not known(entry) or not owned(target):
            raise ValueError('Вставка ссылается на непроверенный факт: ' + target)
        if kind == 'num' and type(value) in {int, float}:
            return format_value(entry)
        if kind == 'date' and isinstance(value, str) and FULL_DATE.fullmatch(value) and not remove_dates(value):
            return value
        if (kind == 'id' and isinstance(value, str) and (identity_field(target) or target in identifiers)
                and identifier_at(target, value)):
            return value
        if kind == 'quote' and isinstance(value, str) and target in quotes and not TOKEN.search(value):
            return '«' + value + '»'
        raise ValueError('Тип вставки не совпадает с подтверждённым фактом: ' + target)

    residue = TOKEN.sub('', text)
    if '{{' in residue or '}}' in residue:
        raise ValueError('Неверная ссылка в тексте: ' + path)
    if label:
        safe_label(residue, path)
    elif DIGIT.search(remove_dates(residue)):
        raise ValueError('Число в тексте требует проверяемой вставки: ' + path)
    return TOKEN.sub(insert, text)


def check_escrow(data, agreement):
    contracts = data['sections']['turnover']['contracts']
    if 'escrow' not in data:
        if contracts and 'эскроу' in json.dumps([data['title'],data['sections']],ensure_ascii=False).casefold():
            raise ValueError('Для эскроу задайте обезличенные номера договоров')
        return
    config = data['escrow']
    numbers, terms = config.get('numbers'), config.get('private_terms')
    if (not isinstance(numbers,dict) or not numbers or not isinstance(terms,list) or not terms
            or any(not isinstance(word,str) or not word.strip() for word in terms)
            or any(type(n) is not int or n < 1 for n in numbers.values())
            or len(set(numbers.values())) != len(numbers)
            or set(numbers) != {row.get('contract_id') for row in contracts}):
        raise ValueError('Проверьте номера договоров и список персональных данных')
    if not agreement or not any(row.get('path')=='/escrow' and row.get('value')==config and row.get('decision')
                                for row in agreement['checks']):
        raise ValueError('Закрепите номера эскроу в согласованных входах')
    for row in contracts:
        if row['counterparty']['value'] != '{{escrow:/'+row['contract_id']+'}}':
            raise ValueError('Вместо имени заказчика укажите ссылку на его договор эскроу')


def check_private_pdf(reader, config):
    from urllib.parse import unquote
    import unicodedata
    from pypdf.generic import IndirectObject

    def compact(value):
        s = unicodedata.normalize('NFKC',unquote(str(value))).casefold().replace('ё','е')
        return re.sub(r'[\W_]+','',s)

    def pdf_text(value, active):
        if not isinstance(value, (IndirectObject, dict, list, tuple)):
            return str(value)
        identity = id(value)
        if identity in active:
            return ''
        active.add(identity)
        try:
            if isinstance(value, IndirectObject):
                target = value.get_object()
                if isinstance(target, dict) and target.get('/Type') in ('/Page', '/Pages'):
                    # Page destinations are references. Page text and annotations are checked below.
                    return ''
                return pdf_text(target, active)
            if isinstance(value, dict):
                return ' '.join(pdf_text(part, active) for item in value.items() for part in item)
            return ' '.join(pdf_text(item, active) for item in value)
        finally:
            active.remove(identity)

    terms = [compact(v) for v in config['private_terms']]
    def verify(value):
        normalized = compact(pdf_text(value, set()))
        if any(term in normalized for term in terms):
            raise ValueError('В PDF остались данные заказчика. Проверьте текст, подписи и ссылки')
    verify(reader.metadata)
    verify(reader.outline)
    if reader.attachments:
        raise ValueError('В отчёте эскроу недопустимы вложенные документы')
    for page in reader.pages:
        verify(page.extract_text())
        for ref in page.get('/Annots',[]):
            annotation = ref.get_object()
            # A link rectangle is geometry. Compacting its coordinates can mimic a contract ID.
            rect = annotation.get('/Rect')
            if (annotation.get('/Subtype') == '/Link' and isinstance(rect, list) and len(rect) == 4
                    and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in rect)):
                verify({key: value for key, value in annotation.items() if key != '/Rect'})
            else:
                verify(annotation)
            if '/A' in annotation:
                verify(annotation['/A'])


def prepare(data, agreement, format_value, base, *, draft=False):
    check_escrow(data, agreement)
    allowed, quotes, identifiers, labels = explicit_facts(agreement, data, base)
    security = data['sections']['cover']['fields'].get('security_terms')
    if security and known(security) and '/sections/cover/fields/security_terms' not in allowed:
        raise ValueError('Закрепите существенные условия обеспечения и версии документов в согласованных входах')
    validate_financial_text(data, quotes)
    valued_properties = appraisals(data)
    for path, entry in facts({key: value for key, value in data.get('working_copy', {}).items()
                               if key != 'escrow_layout'}, '/working_copy'):
        if path not in allowed:
            raise ValueError('Строка рабочего отчёта требует привязки к документу: ' + path)
    validate_numeric(data, allowed, valued_properties)
    owned = lambda path: path_owned(path, data, allowed, valued_properties)
    result = deepcopy(data)
    for path, entry in facts(result):
        value = entry['value']
        if not published_prose(path):
            continue
        if isinstance(value, str) and entry['status'] in {'unverified', 'conflicting'}:
            # A replayed search can document its scope or an unknown count without establishing a result.
            saved_check = 'verified_checks' in data and path.startswith('/persons/') and '/checks/' in path
            if not (retained_working_term(path, entry, data) or saved_check and (path.endswith('/scope') or
                    path.endswith('/result') and value == 'Число совпадений не установлено.')):
                entry['value'] = None
                continue
        if identity_field(path) and value is not None and (
                not isinstance(value, str) or not identifier_at(path, value)):
            raise ValueError('Неверный формат идентификатора: ' + path)
        structured = (path in {'/sections/cover/fields/term', '/sections/financial/fields/term',
                               '/sections/project/fields/planned_term'}
                      or path.startswith('/sections/financial/periods/'))
        protected = structured or owned(path) and path not in allowed
        project_text = path.startswith('/project_return/') and path != '/project_return/day_count'
        if isinstance(value, str) and (not protected or project_text):
            if (not identity_field(path) and not (draft and path == '/sections/financial/fields/summary')
                    and not (path in quotes | identifiers and not TOKEN.search(value))):
                entry['value'] = render_text(value, path, data, owned, quotes, identifiers, format_value)
        if entry.get('unit') is not None and (DIGIT.search(entry['unit']) or '{{' in entry['unit']):
            raise ValueError('Недопустимая числовая запись в единице измерения: ' + path)
    for container, key, path in display_fields(result):
        if path not in labels:
            container[key] = render_text(container[key], path, data, owned, quotes, identifiers, format_value, label=True)
    for index, text in enumerate(result.get('requested_qualifications', [])):
        result['requested_qualifications'][index] = render_text(
            text, f'/requested_qualifications/{index}', data, owned, quotes, identifiers, format_value)
    if 'working_copy' in result:
        from report_documents import load_documents
        load_documents(result, agreement, base)
        if 'escrow_layout' in result['working_copy']:
            from escrow_layout import verify_layout

            verify_layout(result, agreement, base)
    if result.get('composition') == 'investor':
        from investor_facts import saved_checks
        saved_checks(result, agreement, base, allowed)
    return result
