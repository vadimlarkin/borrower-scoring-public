#!/usr/bin/env python3
"""Prepare a new PDF from locally rendered, masked page images."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def render(source, folder, dpi):
    subprocess.run(['pdftoppm', '-r', str(dpi), '-png', str(source.resolve()), str(folder / 'page')],
                   check=True, capture_output=True)
    pages = {int(path.stem.split('-')[-1]): path for path in folder.glob('page-*.png')}
    if not pages or set(pages) != set(range(1, len(pages) + 1)):
        raise ValueError('Не получены все страницы PDF')
    return pages


def resolution(value):
    if type(value) is not int or not 150 <= value <= 400:
        raise ValueError('Разрешение рендера должно составлять 150–400 dpi')
    return value


def redact(source, settings, output):
    original = digest(source)
    if settings['source_sha256'] != original:
        raise ValueError('Разметка относится к другой версии PDF')
    dpi = resolution(settings['dpi'])
    boxes = {int(page): regions for page, regions in settings['pages'].items()}
    if not any(boxes.values()):
        raise ValueError('Укажи хотя бы одну область для удаления')

    with tempfile.TemporaryDirectory(prefix='dataroom-') as raster, tempfile.TemporaryDirectory(
            prefix='.dataroom-', dir=output.parent) as stage:
        pages = render(source, Path(raster), dpi)
        if set(boxes) - set(pages):
            raise ValueError('В разметке указана отсутствующая страница')
        candidate = Path(stage) / 'copy.pdf'
        pdf = Canvas(str(candidate), pageCompression=1)
        pdf.setTitle('Копия с удалёнными реквизитами')
        for number, path in sorted(pages.items()):
            with Image.open(path) as rendered:
                pixels = rendered.convert('RGB')
                width, height = pixels.size
                for coords in boxes.get(number, []):
                    if len(coords) != 4 or any(type(value) is not int for value in coords):
                        raise ValueError(f'Страница {number}: нужны четыре целых координаты')
                    x0, y0, x1, y1 = coords
                    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
                        raise ValueError(f'Страница {number}: область выходит за границы')
                    ImageDraw.Draw(pixels).rectangle((x0, y0, x1 - 1, y1 - 1), fill='black')
                size = (width * 72 / dpi, height * 72 / dpi)
                pdf.setPageSize(size)
                pdf.drawImage(ImageReader(pixels), 0, 0, width=size[0], height=size[1])
                pdf.showPage()
        pdf.save()
        if digest(source) != original:
            raise ValueError('Исходный PDF изменился при подготовке копии')
        # No source PDF object, layer, annotation, metadata or attachment is copied.
        # Linking the completed file also refuses to overwrite an existing file.
        os.link(candidate, output)
    return {'original_sha256': original, 'sha256': digest(output)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode', required=True)
    preview = commands.add_parser('preview')
    preview.add_argument('source', type=Path)
    preview.add_argument('folder', type=Path)
    preview.add_argument('--dpi', default=200, type=int)
    copy = commands.add_parser('redact')
    copy.add_argument('source', type=Path)
    copy.add_argument('settings', type=Path)
    copy.add_argument('output', type=Path)
    args = parser.parse_args()
    try:
        if args.mode == 'preview':
            dpi = resolution(args.dpi)
            source_sha256 = digest(args.source)
            args.folder.mkdir(mode=0o700)
            pages = render(args.source, args.folder, dpi)
            if digest(args.source) != source_sha256:
                raise ValueError('Исходный PDF изменился при рендере')
            result = {'source_sha256': source_sha256, 'dpi': dpi, 'pages': sorted(pages)}
        else:
            settings = json.loads(args.settings.read_text(encoding='utf-8'))
            result = redact(args.source, settings, args.output)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    raise SystemExit(main())
