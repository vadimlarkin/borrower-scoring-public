"""Check separately approved report inputs before replacing a PDF."""
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re


def pointer(document, path):
    if not isinstance(path, str) or not path.startswith('/'):
        raise ValueError('Путь согласованного значения должен быть JSON Pointer')
    value = document
    for token in path[1:].split('/'):
        if re.search(r'~(?![01])', token):
            raise ValueError('Недопустимое экранирование JSON Pointer: ' + path)
        token = token.replace('~1', '/').replace('~0', '~')
        try:
            if isinstance(value, list):
                if not re.fullmatch(r'(?:0|[1-9][0-9]*)', token):
                    raise ValueError('Недопустимый индекс массива')
                value = value[int(token)]
            else:
                value = value[token]
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ValueError('Пропало согласованное поле: '+path) from error
    return value


def _same_value(actual, expected):
    actual_type, expected_type = type(actual), type(expected)
    numbers = (int, float, Decimal)
    if actual_type in numbers and expected_type in numbers:
        if {actual_type, expected_type} == {float, Decimal}:
            # A predecoded float can only attest to its round-trip JSON representation.
            return Decimal(str(actual)) == Decimal(str(expected))
        return actual == expected
    if actual_type is not expected_type:
        return False
    if actual_type is list:
        return len(actual) == len(expected) and all(
            _same_value(left, right) for left, right in zip(actual, expected))
    if actual_type is dict:
        return actual.keys() == expected.keys() and all(
            _same_value(value, expected[key]) for key, value in actual.items())
    return actual == expected


def verify(raw, agreement, base_dir):
    if agreement.get('schema_version') != 1:
        raise ValueError('Неизвестная версия согласованных входов')
    checks = agreement.get('checks')
    if not isinstance(checks, list) or not checks:
        raise ValueError('Нет согласованных значений для проверки')
    seen = set()
    for check in checks:
        path = check['path']
        if path in seen:
            raise ValueError('Повтор согласованного поля: '+path)
        seen.add(path)
        if not check.get('decision'):
            raise ValueError('Нет основания согласованного значения: '+path)
        actual = pointer(raw, path)
        expected = check['value']
        if not _same_value(actual, expected):
            raise ValueError('Изменено согласованное значение: '+path)
    root = Path(base_dir).resolve()
    for item in agreement.get('calculation_files', []):
        target = (root/item['path']).resolve()
        if not target.is_relative_to(root):
            raise ValueError('Расчётный файл вне папки согласования')
        if hashlib.sha256(target.read_bytes()).hexdigest() != item['sha256']:
            raise ValueError('Изменилась согласованная расчётная основа: '+item['path'])


def verify_saved(raw, base_dir, *, input_text=None):
    path = Path(base_dir)/'agreed-inputs.json'
    if not path.exists():
        return
    try:
        agreement = json.loads(path.read_text(), parse_float=Decimal)
        if input_text is not None:
            raw = json.loads(input_text, parse_float=Decimal)
    except InvalidOperation as error:
        raise ValueError('Недопустимое число JSON в проверке согласованных входов') from error
    verify(raw, agreement, base_dir)
    return agreement
