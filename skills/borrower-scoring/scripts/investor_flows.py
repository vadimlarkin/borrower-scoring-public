"""Reconcile saved monthly bank movements in rubles, without classifying revenue."""
from collections import defaultdict
import csv
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re

from report_schema import ReportError, obj, sequence, stamp, text


def amount(value, *, signed=False):
    if not isinstance(value, (int, float, Decimal)) or isinstance(value, bool):
        raise ReportError('Обороты требуют числовые суммы в рублях')
    result = Decimal(str(value))
    if (not result.is_finite() or abs(result) >= 10**16 or
            not signed and result < 0 or result != result.quantize(Decimal('.01'))):
        raise ReportError('Проверьте знак и точность суммы оборотов')
    return result


def reference(raw, report):
    obj(raw, {'path', 'sha256', 'subject', 'start', 'end', 'basis', 'incoming', 'outgoing',
              'exclude_groups'}, 'financial.bank_flows')
    path = Path(text(raw.get('path'), 'bank_flows.path'))
    if (path.is_absolute() or '..' in path.parts or path.suffix not in {'.csv', '.json'}
            or not re.fullmatch('[a-f0-9]{64}', text(raw.get('sha256'), 'bank_flows.sha256'))):
        raise ReportError('Требуется файл сверки внутри комплекта и SHA-256')
    if (raw.get('subject') != report['subject'] or not
            stamp(raw.get('start'), 'bank_flows.start') <= stamp(raw.get('end'), 'bank_flows.end') <= report['as_of']):
        raise ReportError('Проверьте заёмщика и период оборотов')
    text(raw.get('basis'), 'bank_flows.basis')
    for key in ('incoming', 'outgoing'):
        amount(raw.get(key))
    groups = sequence(raw.get('exclude_groups', []), 'bank_flows.exclude_groups')
    for group in groups:
        text(group, 'bank_flows.exclude_groups')
    if len(set(groups)) != len(groups) or groups and path.suffix != '.csv':
        raise ReportError('Исключения допустимы только для разных групп CSV')
    return dict(raw)


def checked_pair(row):
    if not isinstance(row, list) or len(row) != 3:
        raise ReportError('Нужны поступления, списания и разница')
    incoming, outgoing = map(amount, row[:2])
    if incoming - outgoing != amount(row[2], signed=True):
        raise ReportError('Не сходится разница оборотов')
    return incoming, outgoing


def grouped_csv(content, exclusions):
    reader = csv.reader(StringIO(content), delimiter=';', strict=True)
    if next(reader, []) != ['Месяц', 'Группа', 'Операций', 'Приход', 'Расход', 'Разница']:
        raise ReportError('Неизвестный формат сверки оборотов')
    seen = set()
    totals = {}
    groups = defaultdict(lambda: [0, Decimal(0), Decimal(0)])
    months = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for month, group, count, *row in reader:
        if (month, group) in seen or not group.strip() or not count.isdecimal():
            raise ReportError('Проверьте группы и число операций в сверке оборотов')
        seen.add((month, group))
        if not all(re.fullmatch(r'-?[0-9]+(?:,[0-9]{1,2})?', n) for n in row):
            raise ReportError('Неверные суммы в сверке оборотов')
        pair = checked_pair([Decimal(n.replace(',', '.')) for n in row])
        values = [int(count), *pair]
        if month == 'Всего':
            totals[group] = values
            continue
        for index, value in enumerate(values):
            groups[group][index] += value
        month_pair = months[month]
        if group not in exclusions:
            for index, value in enumerate(pair):
                month_pair[index] += value
    if groups != totals or not set(exclusions) <= groups.keys():
        raise ReportError('Не сходятся итоги групп в сверке оборотов')
    return months


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ReportError('Повтор месяца в сверке оборотов')
    return dict(pairs)


def read(ref, base):
    base = Path(base).resolve()
    path = (base / ref['path']).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise ReportError('Файл сверки должен находиться в комплекте')
    content = path.read_bytes()
    if sha256(content).hexdigest() != ref['sha256']:
        raise ReportError('Изменилась контрольная сумма сверки оборотов')
    try:
        source = content.decode('utf-8-sig')
        if path.suffix == '.csv':
            months = grouped_csv(source, ref.get('exclude_groups', []))
        else:
            raw = json.loads(source, parse_float=Decimal, object_pairs_hook=unique)
            if not isinstance(raw, dict):
                raise ReportError('Нужна сверка по месяцам')
            months = {key: checked_pair(row) for key, row in raw.items()}
    except ReportError:
        raise
    except (ValueError, csv.Error, ArithmeticError) as exc:
        raise ReportError('Не удалось прочитать сверку оборотов') from exc
    rows = [(month, *pair) for month, pair in sorted(months.items())]
    start, end = ref['start'][:7], ref['end'][:7]
    if not rows or rows[0][0] != start or rows[-1][0] != end:
        raise ReportError('Обороты не соответствуют периоду')
    previous = None
    for month, _, _ in rows:
        stamp(month + '-01', 'bank_flows.month')
        current = int(month[:4])*12 + int(month[5:])
        if previous is not None and current != previous + 1:
            raise ReportError('Пропущен месяц в сверке оборотов')
        previous = current
    for index, key in enumerate(('incoming', 'outgoing'), 1):
        if sum(row[index] for row in rows) != amount(ref[key]):
            raise ReportError('Не сходится итог сверки оборотов: ' + key)
    return rows
