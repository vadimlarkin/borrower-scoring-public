#!/usr/bin/env python3
"""Собрать форму 0.8 из проверенного комплекта полного отчёта."""

from __future__ import annotations

import os
import sys

if __name__ == '__main__' and (not sys.flags.isolated or not sys.dont_write_bytecode):
    os.execv(sys.executable, [sys.executable, '-I', '-B', __file__, *sys.argv[1:]])

import argparse
import io
import json
from pathlib import Path
import subprocess
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_full_report as full
from investor_seven import read_form, skeleton
from investor_review24 import LAYOUT_VERSION, current, empty
from verify_full_report import SKILL, checked_manifest, digest


def inspect_form(content, result, source, final, *, layout_version='investor-0.8'):
    from pypdf import PdfReader

    if (result.get('layout_version') != layout_version or result.get('pages') != 7
            or result.get('route') != 'investor' or result.get('mode') != 'full'
            or not isinstance(result.get('layout_gaps'), list)
            or result.get('sha256') != digest(content) or result['sha256'] == source['pdf_sha256']):
        raise ValueError('Генератор не подтвердил семистраничную форму 0.8')
    ready = source['ready'] is True and result.get('ready') is True and not result['layout_gaps']
    if final and (not ready or source['final'] is not True):
        raise ValueError('Форма 0.8 не готова к выдаче')
    reader = PdfReader(io.BytesIO(content), strict=True)
    if (reader.metadata or {}).get('/ReviewStatus') != ('final' if final else 'draft'):
        raise ValueError('Проверьте маркировку статуса в метаданных формы 0.8')
    if layout_version == LAYOUT_VERSION and (reader.metadata or {}).get('/LayoutVersion') != LAYOUT_VERSION:
        raise ValueError('Неверная версия макета PDF')
    pages = reader.pages
    if len(pages) != 7:
        raise ValueError('В PDF формы 0.8 должно быть семь страниц')
    for index, page in enumerate(pages, 1):
        text = page.extract_text() or ''
        if not text.strip() or 'РАБОЧАЯ РЕДАКЦИЯ' in text:
            raise ValueError(f'Проверьте маркировку формы 0.8 на странице {index}')
    return ready


def build(pdf, directory, *, seed=None, answers=None, previous=None, final=False, check=False):
    pdf = pdf.parent.resolve(strict=True) / pdf.name
    base = pdf.parent
    seed = seed or base / 'seed.json'
    answers = answers or base / 'answers.json'
    if previous is None and (base / 'previous.pdf').exists():
        previous = base / 'previous.pdf'
    compiled, publication, _, record = full.output_paths(pdf)
    inputs = [seed, answers, compiled, publication, pdf, record]
    fields = base / 'investor-fields.json'
    if fields.exists() or fields.is_symlink():
        inputs.append(fields)
    elif final:
        raise ValueError('Для выдачи нужен investor-fields.json')
    if previous is not None:
        if previous.samefile(pdf):
            raise ValueError('Укажите отдельную предыдущую редакцию')
        inputs.append(previous)
    for path in inputs:
        if path.is_symlink() or not path.is_file():
            raise ValueError('Нужен обычный файл комплекта: ' + path.name)
    if directory.is_symlink() or directory.resolve() == base:
        raise ValueError('Для формы 0.8 нужна отдельная папка')
    directory = directory.resolve()
    targets = [directory / 'investor.pdf', directory / 'investor.verification.json']
    full.check_destinations(targets, inputs)
    before = {path: digest(path.read_bytes()) for path in inputs}
    saved = json.loads(record.read_bytes())
    _, manifest_hash = checked_manifest(SKILL)
    if not isinstance(saved, dict) or saved.get('manifest_sha256') != manifest_hash:
        raise ValueError('Соберите подробный отчёт с текущим MANIFEST.json')
    if not isinstance(saved.get('final'), bool) or final and not saved['final']:
        raise ValueError('Для выдачи сначала соберите подробный отчёт с --final')

    # Recompile the questionnaire, check retention and run verify_full_report.verify
    # on the replay. The full builder compares all four artifacts byte for byte.
    source = full.build(seed, answers, pdf, previous=previous, final=saved['final'], check=True)
    if source.get('retention', {}).get('ok') is not True and 'retention' in source:
        raise ValueError('Подробный отчёт не сохранил сведения предыдущей редакции')
    if final and source['ready'] is not True:
        raise ValueError('Подробный отчёт не готов к выдаче')

    from render_report import render
    from report_publication import output_lock

    raw = compiled.read_bytes()
    if digest(raw) != source['input_sha256']:
        raise ValueError('Изменился проверенный вход отчёта')
    payload = fields.read_bytes() if fields in inputs else None
    if payload is not None and digest(payload) != before[fields]:
        raise ValueError('Изменились ответы формы')
    seven = read_form(raw, payload) if payload is not None else empty()
    legacy = not current(seven)
    if check and payload is None and targets[1].is_file() and not targets[1].is_symlink():
        existing = json.loads(targets[1].read_bytes())
        if existing.get('layout_version') == 'investor-0.8' and existing.get('fields_sha256') is None:
            seven, legacy = None, True
    if legacy and not check:
        raise ValueError('Прежняя форма 0.8 доступна только при проверке сохранённой редакции. Создайте новый опросник --questions')
    layout_version = 'investor-0.8' if legacy else LAYOUT_VERSION
    if not check:
        directory.mkdir(parents=True, exist_ok=True)
    with output_lock(directory), tempfile.TemporaryDirectory(prefix='.form08-', dir=directory) as folder:
        staged = [Path(folder) / target.name for target in targets]
        result = render(raw.decode('utf-8'), staged[0], base_dir=base,
                        full_route='standard', layout08=True, final=final, investor_fields=seven,
                        legacy_investor_replay=legacy)
        ready = inspect_form(staged[0].read_bytes(), result, source, final, layout_version=layout_version)
        if legacy:
            from investor_project import budget_review
        else:
            from investor_start24 import budget_review
        proof = {
            'budget_review': budget_review(seven, json.loads(raw)),
            'ok': True, 'ready': ready, 'final': final,
            'fields_sha256': before.get(fields),
            'layout_version': result['layout_version'], 'layout_gaps': result['layout_gaps'],
            'pages': result['pages'], 'pdf_sha256': result['sha256'],
            'source_pdf_sha256': source['pdf_sha256'], 'source_verification_sha256': before[record],
            **{name: source[name] for name in ('manifest_sha256', 'skill_version', 'seed_sha256',
                                               'answers_sha256', 'input_sha256', 'publication_sha256')},
            'final_blockers': result['final_blockers'],
        }
        if not legacy:
            from investor_review24 import reconciliation
            audit = reconciliation(seven)
            if audit is not None:
                proof['reconciliation'] = audit
        staged[1].write_text(json.dumps(proof, ensure_ascii=False, sort_keys=True, indent=2) + '\n',
                             encoding='utf-8')
        if (fields.is_symlink() or fields.exists() != (fields in inputs)
                or checked_manifest(SKILL)[1] != manifest_hash or source['manifest_sha256'] != manifest_hash
                or any(path.is_symlink() or digest(path.read_bytes()) != sha for path, sha in before.items())):
            raise ValueError('Во время сборки изменился навык или комплект отчёта')
        full.check_destinations(targets, inputs)
        if check:
            full.compare_outputs(staged, targets, require_all=True)
        else:
            full.publish(staged, targets)
        return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf', type=Path, help='Подробный PDF от build_full_report.py')
    parser.add_argument('directory', type=Path, help='Отдельная папка для формы и протокола')
    parser.add_argument('--seed', type=Path, help='По умолчанию seed.json рядом с PDF')
    parser.add_argument('--answers', type=Path, help='По умолчанию answers.json рядом с PDF')
    parser.add_argument('--previous', type=Path, help='Предыдущая редакция подробного отчёта')
    parser.add_argument('--final', action='store_true', help='Выпустить проверенную форму без рабочей отметки')
    parser.add_argument('--questions', action='store_true', help='Вывести опросник по семи страницам в stdout')
    parser.add_argument('--check', action='store_true', help='Сверить PDF и протокол без замены файлов')
    try:
        args = vars(parser.parse_args())
        if args.pop('questions'):
            if args['check'] or args['final']:
                raise ValueError('Сначала заполните опросник, затем собирайте отчёт')
            compiled = full.output_paths(args['pdf'])[0]
            print(json.dumps(skeleton(compiled.read_bytes()), ensure_ascii=False, indent=2))
            return 0
        result = build(**args)
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as error:
        print('Ошибка: ' + str(error), file=sys.stderr)
        return 2
    if result['budget_review']['message']:
        print('Сверка для владельца. ' + result['budget_review']['message'], file=sys.stderr)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
