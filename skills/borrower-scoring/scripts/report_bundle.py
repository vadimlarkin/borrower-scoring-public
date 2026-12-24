"""Keep only the report's referenced files alongside a staged unified input."""
from hashlib import sha256
from pathlib import Path
import os

from verified_appraisal import evidence_reference


def retain(raw, origin, stage, read, decode, *, reserved=(), images=False):
    """Mirror proof paths byte for byte, including references inside receipts."""
    copied = set()

    def capture(base, reference):
        name = Path(reference['path'])
        if name.is_absolute() or not name.parts:
            raise ValueError('Сохранённая ссылка должна указывать на файл внутри комплекта')
        path = Path(os.path.abspath(base / name))
        if not path.is_relative_to(base) or not path.resolve().is_relative_to(base.resolve()):
            raise ValueError('Подтверждающий файл находится за пределами комплекта')
        relative = path.relative_to(origin)
        if not relative.parts or relative.parts[0] in reserved:
            raise ValueError('Подтверждающий файл занимает служебный путь: ' + str(relative))
        contents = read(path)
        if 'sha256' in reference and sha256(contents).hexdigest() != reference['sha256']:
            raise ValueError('Изменилась контрольная сумма подтверждения: ' + str(relative))
        output = stage / relative
        if relative not in copied:
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open('xb') as handle:
                handle.write(contents)
            copied.add(relative)
        return path, contents

    def document(base, reference):
        path, contents = capture(base, reference)
        return path.parent, decode(contents.decode('utf-8'))

    def agreement(base, reference):
        _, saved = document(base, reference)
        for source in saved.get('calculation_files', []):
            capture(base, source)

    if (origin / 'agreed-inputs.json').is_file():
        agreement(origin, {'path': 'agreed-inputs.json'})
    if images:
        cover = raw.get('sections', {}).get('cover', {}).get('image')
        if cover:
            capture(origin, cover)
        for prop in raw.get('properties', []):
            for image in prop.get('photos', []):
                capture(origin, image)
    for prop in raw.get('properties', []):
        calculation = prop['valuation'].get('verified_calculation') if 'valuation' in prop else None
        if calculation is None:
            continue
        folder, model = document(origin, calculation['input'])
        capture(origin, calculation['result'])
        for entity in (model['subject'], *model.get('comparables', [])):
            capture(folder, evidence_reference(entity))
            for reference in entity.get('supplemental_evidence', {}).values():
                capture(folder, reference)
        if 'accepted_inputs' in model:
            agreement(folder, model['accepted_inputs'])
    if 'verified_checks' in raw:
        folder, receipt = document(origin, raw['verified_checks'])
        for reference in (*receipt['inputs'].values(), *receipt['evidence'].values()):
            capture(folder, reference)
    return copied
