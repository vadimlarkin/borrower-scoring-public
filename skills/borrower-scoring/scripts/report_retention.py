"""Local comparison with the previous edition of a full report."""
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import re

from pypdf import PdfReader


def normalized(text):
    return ' '.join(text.lower().replace('ё', 'е').replace('−', '-').split())


def pdf_contents(data):
    pages, pictures = [], Counter()
    try:
        for page in PdfReader(BytesIO(data)).pages:
            text = page.extract_text()
            if not text.strip():
                raise ValueError('Нет текстового слоя')
            pages.append(text)
            for image in page.images:
                pictures[sha256(image.data).hexdigest()] += 1
    except Exception as error:
        raise ValueError('Не удалось прочитать все страницы и изображения PDF') from error
    if not pages:
        raise ValueError('Пустой PDF')
    return '\f'.join(pages), pictures


NUMBER = r'[-+]?\d+(?:[ \xa0\u202f]\d{3})*(?:[.,]\d+)?'
MONEY = re.compile(r'(?<![\d.,:])(' + NUMBER + r')\s*(млрд|млн|тыс\.?)?\s*(₽|руб\w*\.?|р\.|%)', re.I)
SCALES = {'млрд': 10**9, 'млн': 10**6, 'тыс': 1000, '': 1}


def amounts(text):
    # A single currency legend can govern an entire turnover table.
    for block in re.split(r'\f', text):
        legend = None
        for line in block.splitlines():
            line = normalized(line)
            if re.fullmatch(r'(?:(?:тыс\.?|млн|млрд) )?₽', line):
                legend = line
            elif legend and re.fullmatch(NUMBER, line) and (',' in line or ' ' in line):
                yield from explicit_amounts(line + ' ' + legend)
    yield from explicit_amounts(text)


def explicit_amounts(text):
    for match in MONEY.finditer(text.replace('−', '-')):
        number, scale, unit = match.groups()
        value = Decimal(''.join(number.split()).replace(',', '.'))
        factor = SCALES[(scale or '').lower().rstrip('.')]
        step = Decimal(1).scaleb(value.as_tuple().exponent) * factor
        yield ('%' if unit == '%' else '₽', value * factor, step)


def equivalent(old, new):
    # A change in units or precision may hide less than half a displayed unit.
    kind, value, step = old
    return any(kind == unit and (value == amount or
               (step != precision and abs(value - amount) <= max(step, precision) / 2
                and value * amount > 0)) for unit, amount, precision in new)


ISO_DATE = r'\b\d{4}-\d{2}-\d{2}\b'
HISTORY_HEADER = re.compile(r'(?m)^Показатель\s+Последние \d+ месяцев\s+Последние \d+ месяцев[ \t]*$')


def markers(text):
    for year, month, day in re.findall(r'\b(\d{4})-(\d\d)-(\d\d)\b', text):
        yield 'date', f'{year}-{month}-{day}'
    for day, month, year in re.findall(r'\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b', text):
        yield 'date', f'{year}-{month:0>2}-{day:0>2}'
    # Adjacent reporting periods can otherwise look like a numeric score.
    text = re.sub(ISO_DATE, ' DATE ', HISTORY_HEADER.sub('', text))
    for kind, pattern in (
            ('identifier', r'\b(?:\d{10,13}|\d{2}:\d{2}:\d+:\d+)\b'),
            ('rating', r'\b(\d{1,4})\s*(?:из|/)\s*(\d{3,4})\b'),
            ('term', r'\b(\d+)\s*(?:мес\w*)\b'),
            ('area', r'\b(\d+(?:[.,]\d+)?)\s*(?:м²|кв\.\s*м\b)')):
        for value in re.findall(pattern, normalized(text)):
            yield kind, '/'.join(value) if isinstance(value, tuple) else value.replace(',', '.')


def stems(text):
    return {word[:5] for word in re.findall('[а-яa-z]{5,}', normalized(text))}


EMPTY_COVERAGE = re.compile(
    r'(?m)^Прежние обязательства на шесть месяцев\s+Покрытие обязательств\s+—\s+'
    r'Платежи за полгода\s+(?:Полный объём неизвестен|—)\s+Максимальный дефицит\s+—\s+'
    r'Дефицит / рассматриваемый заём\s+—\s+Дата максимального разрыва: —\s+'
    r'Доступно для прежних обязательств на начало: —\.'
    rf'(?=\s+База покрытия по выпискам {ISO_DATE} — {ISO_DATE}\.\s+'
    r'Продолжение потока на горизонте покрытия: —\.)')
COVERAGE_HORIZON = re.compile(
    rf'(?m)^Прежние обязательства / {ISO_DATE} — {ISO_DATE}[ \t]*$')


def applicable_text(text):
    for page in text.split('\f'):
        if re.search(r'(?m)^Выплаты по кредитам и займам\*\*\n—$', page):
            page = page.replace(
                '** В выплатах учтены основной долг и проценты. '
                'В выписках они могут идти одной суммой.', '')
        # Only the blank cards make their projection horizon inapplicable.
        if EMPTY_COVERAGE.search(page):
            page = COVERAGE_HORIZON.sub('', EMPTY_COVERAGE.sub('', page))
        yield page


def missing_text(text, vocabulary):
    # Ignore line wrapping and order. Flag clusters of vanished content words.
    for sentence in re.split(r'[.!?;]\s+|\n\s*\n', text):
        if re.search(r'—\s*—\s*—\s*\d*\s*$', sentence):
            continue
        if re.fullmatch(r'[А-Яа-яЁёA-Za-z \t-]+:\s*—\.?', sentence.strip()):
            continue
        words = stems(sentence)
        absent = words - vocabulary
        if len(absent) >= 3 and len(absent) >= len(words) * .45:
            yield ' '.join(sentence.split())[:180]


def fields(data):
    for section, block in data.get('sections', {}).items():
        for key, field in block.get('fields', {}).items():
            yield f'sections/{section}/{key}', field
    for group in ('persons', 'properties'):
        for item in data.get(group, []):
            path = group + '/' + item['id']
            yield path, {'value': item['name']}
            for key in ('identifier', 'score', 'score_max'):
                if key in item:
                    yield path + '/' + key, item[key]
            for key in ('checks', 'fields'):
                for name, field in item.get(key, {}).items():
                    if key == 'checks':
                        for part in ('result', 'answer', 'resolution', 'scope'):
                            if part in field:
                                yield f'{path}/{key}/{name}/{part}', field[part]
                    else:
                        yield f'{path}/{key}/{name}', field


def photo_metadata(item):
    # Snapshot names change on import. PDF image digests are checked separately.
    return Counter(json.dumps({k: v for k, v in photo.items() if k != 'path'}, sort_keys=True)
                   for photo in item.get('photos', []))


def lost_inputs(old, new):
    current = dict(fields(new))
    for path, field in fields(old):
        if not isinstance(field, dict) or field.get('value') in (None, '', [], {}):
            continue
        replacement = current.get(path) or {}
        value = replacement.get('value')
        if (value in (None, '', [], {}) or
                any(field.get(k) and field[k] != replacement.get(k) for k in ('as_of', 'document_date')) or
                (isinstance(field['value'], (int, float)) or
                 path.endswith(('/identifier', '/cadastral', '/score', '/score_max')))
                and value != field['value']):
            yield path
        elif isinstance(field['value'], str):
            if (any(missing_text(field['value'], stems(str(value))))
                    or set(markers(field['value'])) - set(markers(str(value)))
                    or any(not equivalent(amount, list(amounts(str(value))))
                           for amount in amounts(field['value']))):
                yield path
    for group, keys in [('participant_observations', ('id', 'person_id', 'person_inn', 'kind', 'key', 'outcome', 'as_of', 'amount', 'status')),
                        ('properties', ('id',))]:
        for item in old.get(group, []):
            match = next((entry for entry in new.get(group, [])
                          if all(item.get(k) == entry.get(k) for k in keys)), None)
            if match is None:
                yield group + '/' + item['id']
            elif group == 'properties' and photo_metadata(item) - photo_metadata(match):
                yield group + '/' + item['id']
            elif group == 'participant_observations':
                before = str(item.get('detail', ''))
                after = str(match.get('detail', ''))
                if (before and not after or any(missing_text(before, stems(after)))
                        or any(not equivalent(amount, list(amounts(after))) for amount in amounts(before))):
                    yield group + '/' + item['id']


def require_previous(pdf, compiled, pdf_hash):
    """An identical replay is not a new edition. Never guess which sibling was approved."""
    for record in pdf.parent.glob('*.verification.json'):
        sibling = record.with_name(record.name.removesuffix('.verification.json') + '.pdf')
        source = sibling.with_suffix('.input.json')
        if sibling == pdf or not sibling.is_file() or not source.is_file():
            continue
        prior = json.loads(source.read_bytes())
        if (prior.get('report_id') == compiled['report_id']
                and sha256(sibling.read_bytes()).hexdigest() != pdf_hash):
            raise ValueError('Найдена другая редакция отчёта. Укажите предыдущую через --previous')


def baseline(previous):
    files = {'pdf': previous.read_bytes()}
    for key in ('input', 'verification'):
        path = previous.with_suffix('.' + key + '.json')
        if path.exists():
            files[key] = path.read_bytes()
    return files


def compare(previous, current_pdf, current_input):
    hashes = {key + '_sha256': sha256(data).hexdigest() for key, data in previous.items()}
    if 'verification' in previous:
        proof = json.loads(previous['verification'])
        if (proof.get('ok') is not True or hashes['pdf_sha256'] != proof.get('pdf_sha256')
                or 'input' in previous and hashes['input_sha256'] != proof.get('input_sha256')):
            raise ValueError('Хеши предыдущего выпуска не совпадают с протоколом')
    old, images = pdf_contents(previous['pdf'])
    new, current_images = pdf_contents(current_pdf.read_bytes())
    data = json.loads(current_input.read_bytes())
    subject = normalized(data['subject'])
    if not subject or subject not in normalized(old):
        raise ValueError('В предыдущем PDF не подтверждён заёмщик')
    losses = {}
    if 'input' in previous:
        source = json.loads(previous['input'])
        if (normalized(source['subject']) != subject or source['report_id'] != data['report_id']):
            raise ValueError('Предыдущий комплект относится к другой сделке')
        losses['fields'] = sorted(set(lost_inputs(source, data)))
    amounts_now = set(amounts(new))
    losses['amounts'] = sorted({f'{value:f} {unit}' for unit, value, step in amounts(old)
                                if not equivalent((unit, value, step), amounts_now)})
    old = '\f'.join(applicable_text(old))
    losses['markers'] = [list(pair) for pair in sorted(set(markers(old)) - set(markers(new)))]
    losses['images'] = sorted((images - current_images).elements())
    losses['text'] = sorted(set(missing_text(old, stems(new))))
    losses = {key: value for key, value in losses.items() if value}
    return {**hashes, 'ok': not losses, 'losses': losses}
