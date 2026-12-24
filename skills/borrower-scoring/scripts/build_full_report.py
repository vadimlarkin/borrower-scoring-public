#!/usr/bin/env python3
"""Build a new standard full report from a seed and complete questionnaire answers."""

from __future__ import annotations

import os
import sys

# Use the installed scripts and dependencies even if the caller set PYTHONPATH.
if __name__ == '__main__' and (not sys.flags.isolated or not sys.dont_write_bytecode):
    os.execv(sys.executable, [sys.executable, '-I', '-B', __file__, *sys.argv[1:]])

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from verify_full_report import SKILL, checked_manifest, digest


def run_stage(snapshot, scratch, name, *args):
    script = snapshot / 'scripts' / name
    # In isolated mode Python excludes the normal script directory.
    bootstrap = ('import runpy, sys; '
                 'sys.path.insert(0, sys.argv.pop(1)); '
                 'runpy.run_path(sys.argv.pop(1), run_name="__main__")')
    command = [sys.executable, '-I', '-B', '-c', bootstrap, str(script.parent),
               str(script), *map(str, args)]
    env = {'PATH': os.defpath, 'HOME': str(scratch), 'TMPDIR': str(scratch),
           'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
    result = subprocess.run(command, cwd=scratch, env=env, text=True, encoding='utf-8',
                            capture_output=True, timeout=300)
    if result.returncode:
        raise ValueError(f'{name}: {result.stderr.strip() or result.stdout.strip()}')
    if result.stderr:
        print(result.stderr, end='', file=sys.stderr)
    return json.loads(result.stdout) if result.stdout.strip() else None


def output_paths(pdf):
    return [pdf.with_suffix('.input.json'), pdf.with_suffix('.publication.json'),
            pdf, pdf.with_suffix('.verification.json')]


def check_destinations(paths, inputs):
    for path in paths:
        if path.is_symlink() or path.exists() and not path.is_file():
            raise ValueError('Недопустимый выходной путь: ' + path.name)
        if path in inputs or path.exists() and any(path.samefile(source) for source in inputs):
            raise ValueError('Выход совпадает с исходным файлом: ' + path.name)


def compare_outputs(staged, targets, *, require_all):
    for source, target in zip(staged, targets):
        if target.is_symlink() or target.exists() and not target.is_file():
            raise ValueError('Недопустимый выходной путь: ' + target.name)
        if not target.is_file():
            if require_all:
                raise ValueError('Не найден файл проверяемого комплекта: ' + target.name)
        elif source.read_bytes() != target.read_bytes():
            raise ValueError('Результат уже существует и отличается. Укажите новую редакцию: ' + target.name)


def publish(staged, targets):
    """Publish without replacing any pre-existing file, rolling back our own links."""
    compare_outputs(staged, targets, require_all=False)
    created = []
    try:
        # The verification record is the last file of a completed publication.
        for source, target in zip(staged, targets):
            with source.open('rb') as stream:
                os.fsync(stream.fileno())
            try:
                os.link(source, target)
            except FileExistsError:
                if target.is_symlink() or source.read_bytes() != target.read_bytes():
                    raise ValueError('Результат изменился во время публикации: ' + target.name)
            else:
                created.append((source, target))
    except BaseException:
        for source, target in reversed(created):
            if target.exists() and target.samefile(source):
                target.unlink()
        raise


def build(seed, answers, pdf, *, final=False, check=False, previous=None):
    seed = seed.resolve(strict=True)
    answers = answers.resolve(strict=True)
    base = seed.parent
    pdf = pdf.parent.resolve(strict=True) / pdf.name
    if pdf.parent != base or pdf.suffix.lower() != '.pdf':
        raise ValueError('PDF должен находиться рядом с seed и иметь расширение .pdf')
    if not seed.is_file() or not answers.is_file() or seed.samefile(answers):
        raise ValueError('Нужны отдельные исходные файлы seed и answers')
    targets = output_paths(pdf)
    default = base / 'previous.pdf'
    if previous is None and (default.exists() or default.is_symlink()):
        previous = default
    if pdf == default:
        raise ValueError('Имя previous.pdf зарезервировано для предыдущего выпуска')
    inputs = (seed, answers)
    if previous is not None:
        inputs += (previous.resolve(strict=True),)
    check_destinations(targets, inputs)
    seed_bytes = seed.read_bytes()
    answers_bytes = answers.read_bytes()

    # Validate the installed inventory before executing the saved scripts. Recheck
    # it before publication to detect a skill update during the build.
    manifest, manifest_hash = checked_manifest(SKILL)
    from report_publication import output_lock
    from report_retention import baseline, compare, require_previous

    with output_lock(base), tempfile.TemporaryDirectory(prefix='.build-full-', dir=base) as folder:
        prior = baseline(previous) if previous else None
        scratch = Path(folder)
        snapshot = scratch / 'skill'
        _, snapshot_hash = checked_manifest(SKILL, snapshot)
        if snapshot_hash != manifest_hash:
            raise ValueError('MANIFEST.json изменился во время сборки')

        # The compiler and renderer both resolve evidence relative to the input.
        # Keep the temporary seed and compiled JSON beside the original seed.
        staged_seed = base / (scratch.name + '.seed.json')
        staged_input = base / (scratch.name + '.input.json')
        staged_answers = scratch / 'answers.json'
        staged_pdf = scratch / pdf.name
        staged_verification = staged_pdf.with_suffix('.verification.json')
        if staged_input.exists() or staged_input.is_symlink():
            raise ValueError('Не удалось выделить временный путь для входа отчёта')
        descriptor = os.open(staged_seed, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(seed_bytes)
            staged_answers.write_bytes(answers_bytes)
            run_stage(snapshot, scratch, 'report_questionnaire.py', 'compile',
                      staged_seed, staged_answers, staged_input)
            compiled_hash = digest(staged_input.read_bytes())
            readiness = run_stage(snapshot, scratch, 'render_report.py', staged_input,
                                  staged_pdf, '--preflight')
            if readiness.get('route') != 'investor':
                raise ValueError('Для нового полного отчёта требуется штатный состав investor')
            if final and readiness.get('ready') is not True:
                raise ValueError('Отчёт не готов к финальной публикации: ' +
                                 json.dumps(readiness, ensure_ascii=False))
            mode = ['--final'] if final else []
            rendered = run_stage(snapshot, scratch, 'render_report.py', staged_input, staged_pdf, *mode)
            verified = run_stage(snapshot, scratch, 'verify_full_report.py', staged_input, staged_pdf, *mode)
            staged_publication = staged_pdf.with_suffix('.publication.json')
            proofs = {
                'input_sha256': compiled_hash,
                'pdf_sha256': digest(staged_pdf.read_bytes()),
                'publication_sha256': digest(staged_publication.read_bytes()),
                'manifest_sha256': manifest_hash,
                'skill_version': manifest['version'],
                'generator_sha256': manifest['files']['scripts/render_report.py'],
            }
            if (not verified or verified.get('ok') is not True or verified.get('mode') != 'full'
                    or verified.get('final') is not final or rendered.get('sha256') != proofs['pdf_sha256']
                    or any(verified.get(key) != value for key, value in proofs.items())):
                raise ValueError('Проверка воспроизводимости не подтвердила подготовленный комплект')
            verification = {
                **verified,
                'seed_sha256': digest(seed_bytes),
                'answers_sha256': digest(answers_bytes),
                **{key: readiness[key] for key in ('ready', 'data_status', 'route', 'final_blockers')},
            }
            if not prior and not check and not pdf.exists():
                require_previous(pdf, json.loads(staged_input.read_bytes()), proofs['pdf_sha256'])
            if prior:
                retention = compare(prior, staged_pdf, staged_input)
                verification['retention'] = retention
                if not retention['ok']:
                    if final:
                        raise ValueError('Утрачены сведения предыдущей редакции. Проверьте рабочую сборку.')
                    verification['ready'] = False
                    verification['final_blockers'].append('retention')
                if baseline(previous) != prior:
                    raise ValueError('Предыдущая редакция изменилась во время сборки')
            staged_verification.write_text(
                json.dumps(verification, ensure_ascii=False, sort_keys=True, indent=2) + '\n',
                encoding='utf-8')
            if digest(staged_input.read_bytes()) != compiled_hash:
                raise ValueError('Вход изменился после заполнения опросника')
            agreement = base / 'agreed-inputs.json'
            agreement_hash = digest(agreement.read_bytes()) if agreement.is_file() else None
            if (json.loads(answers_bytes)['agreement_sha256'] != agreement_hash
                    or json.loads(staged_publication.read_bytes())['publication_agreement'] != agreement_hash):
                raise ValueError('Согласованные входы изменились после заполнения опросника')
            if seed.read_bytes() != seed_bytes or answers.read_bytes() != answers_bytes:
                raise ValueError('Исходные файлы изменились во время сборки')
            _, current_hash = checked_manifest(SKILL)
            if current_hash != manifest_hash:
                raise ValueError('MANIFEST.json изменился во время сборки')

            check_destinations(targets, inputs)
            staged = [staged_input, staged_publication, staged_pdf, staged_verification]
            if check:
                compare_outputs(staged, targets, require_all=True)
            else:
                publish(staged, targets)
            return verification
        finally:
            staged_seed.unlink(missing_ok=True)
            staged_input.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('seed', type=Path)
    parser.add_argument('answers', type=Path)
    parser.add_argument('pdf', type=Path)
    parser.add_argument('--previous', type=Path, help='PDF предыдущего выпуска')
    parser.add_argument('--final', action='store_true')
    parser.add_argument('--check', action='store_true', help='Повторно проверить четыре файла без публикации')
    args = parser.parse_args()
    try:
        result = build(args.seed, args.answers, args.pdf, final=args.final, check=args.check, previous=args.previous)
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as error:
        print('Ошибка: ' + str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
