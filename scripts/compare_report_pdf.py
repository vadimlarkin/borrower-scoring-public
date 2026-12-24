#!/usr/bin/env python3
"""Compare two locally generated reports without printing their contents.

Requires pypdf, Pillow and Poppler's pdftoppm. Exit 0 for equal reports,
1 for differences, 2 for an error. Raster comparison uses 100 dpi RGB pixels.
"""
import argparse
from collections import Counter
import hashlib
import io
import subprocess
import sys

from PIL import Image, ImageChops
from pypdf import PdfReader
from pypdf.generic import IndirectObject


def digest(value):
    return hashlib.sha256(value).hexdigest()


def canonical(value, pages, depth=0):
    """Represent destinations without unstable object numbers or exposed values."""
    if depth > 12:
        raise ValueError('PDF object nesting is too deep')
    if isinstance(value, IndirectObject):
        key = (value.idnum, value.generation)
        if key in pages:
            return ('page', pages[key])
        return canonical(value.get_object(), pages, depth + 1)
    if isinstance(value, dict):
        return tuple(sorted((str(k), canonical(v, pages, depth + 1)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(canonical(v, pages, depth + 1) for v in value)
    return str(value)


def links(page, reader):
    pages = {(p.indirect_reference.idnum, p.indirect_reference.generation): i
             for i, p in enumerate(reader.pages) if p.indirect_reference}
    found = []
    for ref in page.get('/Annots', []):
        annot = ref.get_object()
        if annot.get('/Subtype') != '/Link':
            continue
        # Include geometry and the complete action/destination, including external URLs.
        found.append(repr(canonical({k: annot[k] for k in ('/Rect', '/Dest', '/A') if k in annot}, pages)))
    return Counter(found)


def images(page):
    # Compare decoded image pixels rather than compression or PDF object numbers.
    result = Counter()
    for image in page.images:
        im = image.image.convert('RGBA')
        result[(im.size, digest(im.tobytes()))] += 1
    return result


def render(path, number):
    result = subprocess.run(['pdftoppm', '-f', str(number), '-l', str(number),
                             '-r', '100', '-singlefile', '-png', str(path)],
                            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with Image.open(io.BytesIO(result.stdout)) as im:
        return im.convert('RGB')


def compare(left_path, right_path):
    left, right = PdfReader(left_path), PdfReader(right_path)
    print(f'Pages: {len(left.pages)} / {len(right.pages)}')
    def destinations(reader):
        pages = {(p.indirect_reference.idnum, p.indirect_reference.generation): i
                 for i, p in enumerate(reader.pages) if p.indirect_reference}
        return canonical(reader.named_destinations, pages)

    destinations_equal = destinations(left) == destinations(right)
    print('Named destinations: ' + ('same' if destinations_equal else 'DIFFERENT'))
    different = len(left.pages) != len(right.pages) or not destinations_equal
    for i in range(max(len(left.pages), len(right.pages))):
        if i >= min(len(left.pages), len(right.pages)):
            print(f'Page {i + 1}: missing on one side')
            continue
        a, b = left.pages[i], right.pages[i]
        text_equal = (a.extract_text() or '') == (b.extract_text() or '')
        links_equal = links(a, left) == links(b, right)
        images_equal = images(a) == images(b)
        boxes_equal = all(tuple(getattr(a, name)) == tuple(getattr(b, name))
                          for name in ('mediabox', 'cropbox')) and a.rotation == b.rotation
        x, y = render(left_path, i + 1), render(right_path, i + 1)
        if x.size == y.size:
            diff = ImageChops.difference(x, y).convert('RGB')
            # Count pixels with at least one differing channel.
            # L conversion can round tiny channel differences to zero; use channel maxima.
            channels = diff.split()
            mask = ImageChops.lighter(ImageChops.lighter(*channels[:2]), channels[2])
            count = sum(mask.histogram()[1:])
            visual = f'{count}/{x.width * x.height} pixels ({100 * count / (x.width * x.height):.4f}%)'
            visual_equal = count == 0
        else:
            visual = f'different dimensions {x.size} / {y.size}'
            visual_equal = False
        checks = (text_equal, links_equal, images_equal, boxes_equal, visual_equal)
        different |= not all(checks)
        status = lambda ok: 'same' if ok else 'DIFFERENT'
        print(f'Page {i + 1}: text {status(text_equal)}; links {status(links_equal)}; '
              f'images {status(images_equal)}; geometry {status(boxes_equal)}; visual {visual}')
    print('Result: DIFFERENT' if different else 'Result: SAME')
    return int(different)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference')
    parser.add_argument('candidate')
    args = parser.parse_args()
    try:
        return compare(args.reference, args.candidate)
    except Exception as exc:
        # Do not expose paths, PDF contents or command output in shared logs.
        print(f'Comparison failed ({type(exc).__name__}). Check inputs and dependencies locally.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
