#!/usr/bin/env python3
"""Verify a full report by replaying the installed renderer offline."""

from __future__ import annotations

import os
import sys

# Isolate this entry point as well as the renderer from the caller's import paths.
if __name__ == '__main__' and (not sys.flags.isolated or not sys.dont_write_bytecode):
    os.execv(sys.executable, [sys.executable, '-I', '-B', __file__, *sys.argv[1:]])

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile


SKILL = Path(__file__).resolve().parents[1]
RENDERER = 'scripts/render_report.py'
IGNORED = {'__pycache__', '.DS_Store'}


def digest(content):
    return sha256(content).hexdigest()


def checked_manifest(skill, snapshot=None):
    """Validate the complete inventory and optionally materialize its exact bytes."""
    manifest_path = skill / 'MANIFEST.json'
    if manifest_path.is_symlink():
        raise ValueError('MANIFEST.json не должен быть ссылкой')
    content = manifest_path.read_bytes()
    manifest = json.loads(content)
    if (not isinstance(manifest, dict) or manifest.get('schemaVersion') != 1
            or not isinstance(manifest.get('files'), dict)):
        raise ValueError('Некорректный MANIFEST.json навыка')
    expected = manifest['files']
    actual = {}
    for path in skill.rglob('*'):
        relative = path.relative_to(skill)
        if any(part in IGNORED for part in relative.parts) or path.suffix == '.pyc':
            continue
        if path.is_symlink():
            raise ValueError('Ссылка внутри навыка: ' + relative.as_posix())
        if path.is_file() and path != manifest_path:
            actual[relative.as_posix()] = path
    if actual.keys() != expected.keys():
        different = sorted(actual.keys() ^ expected.keys())
        raise ValueError('Состав навыка расходится с MANIFEST.json: ' + ', '.join(different))
    if not {RENDERER, 'scripts/verify_full_report.py', 'VERSION'} <= expected.keys():
        raise ValueError('MANIFEST.json не включает генератор, проверку или версию навыка')
    for name, path in sorted(actual.items()):
        data = path.read_bytes()
        if digest(data) != expected[name]:
            raise ValueError('Контрольная сумма MANIFEST.json не совпадает: ' + name)
        if snapshot is not None:
            target = snapshot / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    if (skill / 'VERSION').read_text(encoding='utf-8').strip() != manifest.get('version'):
        raise ValueError('Версия навыка расходится с MANIFEST.json')
    if snapshot is not None:
        (snapshot / 'MANIFEST.json').write_bytes(content)
    return manifest, digest(content)


def replay(renderer, source, target, scratch, *, final):
    # Python's isolated mode excludes the script directory; explicitly allow only
    # the freshly verified directory that normally contains the CLI's imports.
    bootstrap = ('import runpy, sys; '
                 'sys.path.insert(0, sys.argv.pop(1)); '
                 'runpy.run_path(sys.argv.pop(1), run_name="__main__")')
    command = [sys.executable, '-I', '-B', '-c', bootstrap, str(renderer.parent),
               str(renderer), str(source), str(target)]
    if final:
        command.append('--final')
    env = {'PATH': os.defpath, 'HOME': str(scratch), 'TMPDIR': str(scratch),
           'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
    process = subprocess.run(command, cwd=scratch, env=env, text=True, encoding='utf-8',
                             capture_output=True, timeout=300)
    if process.returncode:
        raise ValueError('Повторная сборка не удалась: ' + process.stderr.strip())
    result = json.loads(process.stdout)
    if not isinstance(result, dict) or result.get('mode') != 'full':
        raise ValueError('Генератор не подтвердил режим полного отчёта')
    return result


def verify(source, pdf, *, final=False):
    source = source.resolve(strict=True)
    pdf = pdf.resolve(strict=True)
    if pdf.suffix.lower() != '.pdf' or source.samefile(pdf):
        raise ValueError('Нужны отдельные исходный JSON и PDF')
    publication = pdf.with_suffix('.publication.json')
    if not publication.is_file():
        raise ValueError('Не найден публикационный файл ' + publication.name)
    if source.samefile(publication) or pdf.samefile(publication):
        raise ValueError('Исходник, PDF и публикационный файл должны различаться')
    original_input = source.read_bytes()
    original_pdf = pdf.read_bytes()
    original_publication = publication.read_bytes()
    raw = json.loads(original_input)
    if not isinstance(raw, dict) or raw.get('mode') != 'full':
        raise ValueError('Проверка воспроизводимости доступна для полного отчёта')
    if 'publication_version' not in raw:
        raise ValueError('Нужен вход с контрактом проверяемой публикации')
    with tempfile.TemporaryDirectory(prefix='borrower-verify-') as folder:
        scratch = Path(folder)
        snapshot = scratch / 'skill'
        manifest, manifest_hash = checked_manifest(SKILL, snapshot)
        target = scratch / 'replay.pdf'
        result = replay(snapshot / RENDERER, source, target, scratch, final=final)
        if not target.is_file() or target.read_bytes() != original_pdf:
            raise ValueError('PDF расходится с повторной сборкой')
        replayed_publication = target.with_suffix('.publication.json')
        if (not replayed_publication.is_file()
                or replayed_publication.read_bytes() != original_publication):
            raise ValueError('Публикационный файл расходится с повторной сборкой')
        if result.get('sha256') != digest(original_pdf):
            raise ValueError('Генератор вернул другую контрольную сумму PDF')
        _, current_manifest_hash = checked_manifest(SKILL)
        if current_manifest_hash != manifest_hash:
            raise ValueError('MANIFEST.json изменился во время проверки')
        if (source.read_bytes() != original_input or pdf.read_bytes() != original_pdf
                or publication.read_bytes() != original_publication):
            raise ValueError('Комплект отчёта изменился во время проверки')
    return {'ok': True, 'mode': 'full', 'final': final, 'pages': result['pages'],
            'skill_version': manifest['version'], 'layout_version': result['layout_version'],
            'manifest_sha256': manifest_hash, 'generator_sha256': manifest['files'][RENDERER],
            'input_sha256': digest(original_input), 'pdf_sha256': digest(original_pdf),
            'publication_sha256': digest(original_publication)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input_json', type=Path)
    parser.add_argument('output_pdf', type=Path)
    parser.add_argument('--final', action='store_true')
    args = parser.parse_args()
    try:
        result = verify(args.input_json, args.output_pdf, final=args.final)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
