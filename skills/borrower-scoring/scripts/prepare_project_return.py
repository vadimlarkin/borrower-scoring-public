#!/usr/bin/env python3
"""Save an immutable project-return revision with input, calculation and full PDF."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from datetime import datetime, timezone
from render_report import parse_json, render, project_result
from report_schema import normalize, ReportError
from report_bundle import retain
from report_publication import stamp_data, verify_archive


def prepare(input_path, run_dir, *, verified=False, archive=None, extended=False):
    input_path=Path(input_path).resolve();run_dir=Path(run_dir).resolve()
    original = input_path.read_bytes()
    input_text = original.decode('utf-8')
    raw = parse_json(input_text)
    if archive is not None:
        verify_archive(archive.resolve(), input_path, run_dir/'report.pdf', raw, parse_json, original)
    if raw.get('mode')!='full' or 'project_return' not in raw:
        raise ReportError('Требуется полный отчёт с условиями project_return')
    normalized=normalize(raw, default_investor=verified and not extended)
    result=project_result(normalized)
    checked_input = input_text
    if verified:
        from verified_sections import project_receipt

        members = {}
        if 'publication_version' not in raw:
            members['publication_version'] = 1
        if 'verified_project' not in raw:
            members['verified_project'] = project_receipt(
                normalized, result, {entry['id']: entry for entry in normalized['sources']})
        if members:
            # Keep number spellings intact for independent agreed-inputs checks.
            opening = input_text.index('{')
            prefix = json.dumps(members, ensure_ascii=False, allow_nan=False)[1:-1]
            checked_input = input_text[:opening+1] + '\n' + prefix + ',' + input_text[opening+1:]
    artifacts = ['report-input.json', 'calculation.json', 'report.pdf']
    digest = hashlib.sha256(original).hexdigest()
    run_dir.mkdir(parents=True,exist_ok=True)
    staging=Path(tempfile.mkdtemp(prefix='.project-return-',dir=run_dir))
    try:
        (staging/'report-input.json').write_bytes(original)
        (staging/'calculation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
        if verified:
            (staging/'checked-report-input.json').write_text(checked_input,encoding='utf-8')
            artifacts.append('checked-report-input.json')
        proof = {}
        base = input_path.parent
        if verified:
            checked = parse_json(checked_input)
            reserved = {*artifacts, 'manifest.json', 'report.publication.json'}
            kept = retain(checked, base, staging, Path.read_bytes, parse_json, reserved=reserved, images=True)
            artifacts.extend(sorted(path.as_posix() for path in kept))
            artifacts.append('report.publication.json')
            proof = stamp_data(checked, staging)
            base = staging
        render(checked_input,staging/'report.pdf',base_dir=base,legacy_financial=archive is not None,
               full_route='archive' if archive is not None else 'extended' if extended else 'standard')
        manifest={'version':result['version'],'created_at':datetime.now(timezone.utc).isoformat(),
                  'input_path':str(input_path),'image_base_dir':'.' if verified else str(input_path.parent),**proof,'sha256':{
                      name:hashlib.sha256((staging/name).read_bytes()).hexdigest()
                      for name in artifacts}}
        (staging/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
        # A fresh revision never overwrites an earlier result, even with identical input.
        revision=run_dir/('revision-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'-'+digest[:12])
        os.rename(staging,revision)
        output = {'revision':str(revision),'input_sha256':digest,'pdf':str(revision/'report.pdf'),
                  'calculation':str(revision/'calculation.json')}
        if verified:
            output['checked_input'] = str(revision/'checked-report-input.json')
        return output
    finally:
        if staging.exists():shutil.rmtree(staging)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input',type=Path);parser.add_argument('--run-dir',type=Path,required=True)
    route = parser.add_mutually_exclusive_group()
    route.add_argument('--verified', action='store_true', help='Новый проверяемый выпуск (по умолчанию)')
    route.add_argument('--archive', type=Path, help='Манифест сохранённой архивной редакции')
    parser.add_argument('--extended', action='store_true', help='Расширенный состав полного отчёта')
    args=parser.parse_args()
    if args.archive and args.extended:
        parser.error('--extended не требуется для архива')
    try:print(json.dumps(prepare(args.input,args.run_dir,verified=args.archive is None,archive=args.archive,extended=args.extended),ensure_ascii=False));return 0
    except (ValueError,OSError) as error:
        print(json.dumps({'ok':False,'error':str(error)},ensure_ascii=False));return 2


if __name__=='__main__':raise SystemExit(main())
