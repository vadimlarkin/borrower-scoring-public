#!/usr/bin/env python3
"""Собрать или проверить самодостаточный установочный снимок навыка."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills/borrower-scoring'
IGNORED = {'__pycache__', '.DS_Store'}
EXCLUDED_SAMPLE_FORMATS = {'.pdf', '.png', '.xlsx', '.docx'}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def files_under(folder):
    if not folder.exists():
        return {}
    result = {}
    for path in folder.rglob('*'):
        relative = path.relative_to(folder)
        if any(part in IGNORED for part in relative.parts) or path.suffix == '.pyc':
            continue
        if path.is_symlink():
            raise ValueError('Ссылка внутри снимка: ' + str(relative))
        if path.is_file():
            result[relative.as_posix()] = path
    return result


def runtime_doc(path, relative):
    """Keep repo documentation links to skill assets valid inside the installed snapshot."""
    content = path.read_text(encoding='utf-8')
    destination = Path('runtime/docs') / relative

    def rewrite(match):
        link, anchor, fragment = match[1].partition('#')
        if '://' in link or not link:
            return match[0]
        target = (path.parent / link).resolve()
        if not target.is_relative_to(SKILL):
            return match[0]
        resolved = os.path.relpath(target.relative_to(SKILL), destination.parent)
        return '](' + resolved + anchor + fragment + ')'

    return re.sub(r'\]\(([^)]+)\)', rewrite, content).encode('utf-8')


def payload():
    result = {}
    for name, path in files_under(SKILL).items():
        if name == 'MANIFEST.json' or name.startswith('runtime/'):
            continue
        if path.suffix.lower() in EXCLUDED_SAMPLE_FORMATS:
            raise ValueError('Документ или превью из закрытого архива в публичном пакете: ' + name)
        result[name] = (path.read_bytes(), path.stat().st_mode & 0o777)
    for relative, path in files_under(ROOT / 'src').items():
        if path.suffix in {'.py', '.mjs', '.json'}:
            result['runtime/src/' + relative] = (path.read_bytes(), path.stat().st_mode & 0o777)
    for relative, path in files_under(ROOT / 'docs').items():
        if path.suffix in {'.md', '.json'}:
            data = runtime_doc(path, relative) if path.suffix == '.md' else path.read_bytes()
            result['runtime/docs/' + relative] = (data, 0o644)
    for name in ('GLOSSARY.md', 'scripts/borrower-scoring', 'examples/plan.json', 'examples/project-return.json',
                 'examples/full-report-plan.json', 'examples/full-report-minimum.json'):
        path = ROOT / name
        result['runtime/' + name] = (path.read_bytes(), path.stat().st_mode & 0o777)
    return result


def atomic(path, content, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.skill-build-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=SKILL)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    output = args.output.expanduser()
    if output.is_symlink():
        raise ValueError('Назначение снимка является ссылкой')
    output = output.resolve()
    expected = payload()
    manifest = {'schemaVersion': 1, 'version': (SKILL/'VERSION').read_text().strip(),
                'files': {name: digest(value[0]) for name, value in sorted(expected.items())}}
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode()
    actual = files_under(output)
    changed = sorted(name for name, (data, mode) in expected.items()
                     if name not in actual or actual[name].read_bytes() != data
                     or actual[name].stat().st_mode & 0o777 != mode)
    extra = sorted(set(actual) - set(expected) - {'MANIFEST.json'})
    manifest_matches = 'MANIFEST.json' in actual and actual['MANIFEST.json'].read_bytes() == manifest_bytes
    if args.check:
        print(json.dumps({'ok': not changed and not extra and manifest_matches,
                          'changed': changed, 'extra': extra, 'manifestMatches': manifest_matches}, ensure_ascii=False))
        return 0 if not changed and not extra and manifest_matches else 1
    old_files = {}
    if 'MANIFEST.json' in actual:
        old_files = json.loads(actual['MANIFEST.json'].read_text()).get('files', {})
    unknown = sorted(set(extra) - set(old_files))
    if unknown:
        raise ValueError('Посторонние файлы в снимке, сохранены без изменения: ' + ', '.join(unknown))
    for name in extra:
        # Only obsolete generated runtime files can be removed by the builder.
        if not name.startswith('runtime/'):
            raise ValueError('Посторонний файл вне runtime: ' + name)
    for name, (data, mode) in sorted(expected.items()):
        atomic(output/name, data, mode)
    for name in extra:
        actual[name].unlink()
    atomic(output/'MANIFEST.json', manifest_bytes, 0o644)
    print(json.dumps({'ok': True, 'version': manifest['version'], 'files': len(expected),
                      'output': str(output)}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
        raise SystemExit(1)
