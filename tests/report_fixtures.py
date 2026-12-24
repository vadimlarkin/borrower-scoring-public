"""Mark synthetic historical JSON for explicit archive-path tests."""
from hashlib import sha256
import json
from reportlab.pdfgen.canvas import Canvas


def archive_args(source):
    retained = source.parent / 'reference-archive.pdf'
    if not retained.exists():
        canvas = Canvas(str(retained), invariant=1)
        for page in range(1, 8):
            canvas.drawString(72, 720, f'Synthetic archived report, page {page}')
            canvas.showPage()
        canvas.save()
    manifest = source.with_name(source.name + '.archive.json')
    manifest.write_text(json.dumps({
        'kind': 'archived-unified-report-1.0',
        'archived_pdf': retained.name,
        'sha256': {source.name: sha256(source.read_bytes()).hexdigest(),
                   retained.name: sha256(retained.read_bytes()).hexdigest()},
    }), encoding='utf-8')
    return ['--archive', str(manifest)]
