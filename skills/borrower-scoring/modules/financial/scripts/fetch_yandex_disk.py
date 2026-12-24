#!/usr/bin/env python3
"""Read a selected shared-disk source into a versioned local work directory."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import unquote, urlsplit
import uuid

class FetchError(ValueError):
    def __init__(self, code, http_status=None):
        super().__init__(code)
        self.code = code
        self.http_status = http_status


# The installed skill contains the same client as the development checkout.
skill_root = Path(__file__).resolve().parents[3]
checkout = skill_root.parent.parent
source_root = skill_root / 'runtime/src'
if (skill_root.parent.name == 'skills' and (checkout / '.git').exists()
        and (checkout / 'scripts/build_skill.py').is_file()
        and (checkout / 'src/borrower_scoring/documents.py').is_file()):
    source_root = checkout / 'src'
sys.path.insert(0, str(source_root))
from borrower_scoring.documents import (DISK as VD_HASH, ORG as ORG_ID, ROOT,
                                        DocumentError, DocumentStore, McpSnapshot, matches_local_version)


def normalize_source(value):
    """Accept an explicit path or folder URL; never fall back to personal disk."""
    value = str(value).strip()
    if value.startswith('https://'):
        url = urlsplit(value)
        prefix = '/client/vd/' + VD_HASH + '/disk/'
        if url.hostname != 'disk.360.yandex.ru' or url.username or url.password or not url.path.startswith(prefix):
            raise FetchError('invalid_source_url')
        value = '/'.join(unquote(p) for p in url.path[len(prefix):].split('/'))
    elif value.startswith('vd:/'+VD_HASH+'/disk/'):
        value = value[len('vd:/'+VD_HASH+'/disk/'):]
    elif value.startswith(ROOT):
        value = value[len(ROOT):]
    elif ':' in value or value.startswith('/'):
        raise FetchError('wrong_disk_or_path')
    value = value.rstrip('/')
    parts = value.split('/')
    if not value or any(p in ('', '.', '..') or '\\' in p or any(ord(c) < 32 or ord(c) == 127 for c in p) for p in parts):
        raise FetchError('unsafe_source_path')
    return ROOT + value


def _now():
    return datetime.now(timezone.utc).isoformat()


def _local(root, relative):
    parts = Path(relative).parts
    if not parts or Path(relative).is_absolute() or any(p in ('.', '..') for p in parts):
        raise FetchError('unsafe_local_path')
    target = root
    for part in parts:
        target = target / part
        if target.is_symlink():
            raise FetchError('local_symlink')
    return target


def _write_manifest(root, manifest):
    target = _local(root, 'source-manifest.json')
    temp = _local(root, '.manifest-'+uuid.uuid4().hex+'.tmp')
    try:
        with temp.open('x', encoding='utf-8') as stream:
            json.dump(manifest, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def _hashes(path):
    md5, sha = hashlib.md5(), hashlib.sha256()
    size = 0
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            size += len(chunk)
            md5.update(chunk)
            sha.update(chunk)
    return size, md5.hexdigest(), sha.hexdigest()


def sync_source(source, workdir, *, client=None, mcp_input=None, page_size=100, max_files=10000,
                max_bytes=2*1024**3):
    """Return and persist complete/empty/incomplete provenance, never remote text errors.

    The injected client is a read-only disk adapter: resource, download_link,
    open_download. Only verified entries from THIS manifest are analysis inputs.
    """
    source = normalize_source(source)
    if not 1 <= page_size <= 100 or max_files < 1 or max_bytes < 0:
        raise FetchError('invalid_limits')
    before, after = McpSnapshot.load_pair(mcp_input) if client is None else (None, None)
    root = Path(workdir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    # flock releases on process death; a killed run does not leave a stale lock.
    import fcntl
    lockpath = _local(root, '.source-fetch.lock')
    with lockpath.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise FetchError('run_in_progress') from None
        return _sync(source, root, client, before, after, page_size, max_files, max_bytes)


def _sync(source, root, client, before, after, page_size, max_files, max_bytes):
    manifest_path = _local(root, 'source-manifest.json')
    old = json.loads(manifest_path.read_text(encoding='utf-8')) if manifest_path.exists() else {}
    if old and (old.get('source') != source or old.get('schema_version') != 'shared-disk-sources-1.0'):
        raise FetchError('workdir_source_mismatch')
    run = uuid.uuid4().hex
    if old:
        history = _local(root, 'history/'+run+'.json')
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding='utf-8')
    result = {'schema_version': 'shared-disk-sources-1.0', 'org_id': ORG_ID,
              'vd_hash': VD_HASH, 'source': source, 'run_id': run,
              'started_at': _now(), 'status': 'incomplete', 'listing_complete': False,
              'files': {}, 'errors': []}
    for path, entry in old.get('files', {}).items():
        result['files'][path] = dict(entry, status='not_seen')
    _write_manifest(root, result)

    def error(path, exc):
        result['errors'].append({'path': path,
                                 'code': exc.code if isinstance(exc, (FetchError, DocumentError)) else 'local_or_input_error',
                                 'http_status': getattr(exc, 'http_status', None)})

    discovered = {}
    used_names = {}

    def canonical(raw):
        path = raw.get('path')
        if not isinstance(path, str):
            raise FetchError('invalid_remote_metadata')
        path = normalize_source(path)
        if path != source and not path.startswith(source+'/'):
            raise FetchError('outside_selected_source')
        return path

    def visit(raw, depth=0):
        path = canonical(raw)
        if depth > 64:
            raise FetchError('folder_depth_limit')
        relative = path[len(source)+1:] if path != source else path.rsplit('/', 1)[1]
        parts = relative.split('/')
        for index in range(1, len(parts)+1):
            prefix = '/'.join(parts[:index])
            collision = unicodedata.normalize('NFC', prefix).casefold()
            if collision in used_names and used_names[collision] != prefix:
                raise FetchError('local_name_collision')
            used_names[collision] = prefix
        if raw.get('type') == 'file':
            if path in discovered:
                raise FetchError('listing_changed_or_repeated')
            if len(discovered) >= max_files:
                raise FetchError('file_count_limit')
            discovered[path] = relative
            return
        if raw.get('type') != 'dir':
            raise FetchError('invalid_remote_type')
        offset, total = 0, None
        while True:
            page = before.page(path, offset) if before is not None else client.resource(path, limit=page_size, offset=offset)
            embedded = page.get('_embedded', {})
            items, count = embedded.get('items'), embedded.get('total')
            if (before is None and canonical(page) != path) or not isinstance(items, list) or type(count) is not int or count < 0:
                raise FetchError('invalid_listing')
            if embedded.get('offset') != offset or total is not None and total != count:
                raise FetchError('listing_changed_or_repeated')
            total = count
            if len(items) > page_size or offset+len(items) > total or not items and offset < total:
                raise FetchError('incomplete_listing')
            for item in items:
                child = canonical(item)
                if child.rsplit('/', 1)[0] != path:
                    raise FetchError('outside_selected_folder')
                visit(item, depth+1)
            offset += len(items)
            if offset == total:
                break

    try:
        visit(before.info(source) if before is not None else client.resource(source))
        result['listing_complete'] = True
    except (FetchError, OSError, ValueError, TypeError, KeyError) as exc:
        error(source, exc)

    spent = 0
    for path, relative in discovered.items():
        prior = old.get('files', {}).get(path, {})
        entry = {'remote_path': path, 'original_name': path.rsplit('/', 1)[1],
                 'relative_path': relative, 'status': 'failed'}
        try:
            meta = (DocumentStore._metadata(before.info(path)) if before is not None else client.resource(path))
            if canonical(meta) != path or meta.get('type') != 'file':
                raise FetchError('invalid_remote_metadata')
            exact_size = meta.get('size')
            if exact_size is None and not (meta.get('md5') or meta.get('sha256')):
                raise FetchError('invalid_remote_metadata')
            if exact_size is not None and (type(exact_size) is not int or exact_size < 0):
                raise FetchError('invalid_remote_metadata')
            for name in ('md5', 'sha256'):
                value = meta.get(name)
                if value is not None and not re.fullmatch('[0-9a-fA-F]{'+str(32 if name == 'md5' else 64)+'}', value):
                    raise FetchError('invalid_remote_checksum')
            fingerprint = {k: meta.get(k) for k in ('resource_id', 'modified', 'size', 'md5', 'sha256')}
            entry.update({'resource_id': meta.get('resource_id'), 'modified': meta.get('modified'),
                          'size': meta['size'], 'remote_md5': meta.get('md5'),
                          'remote_sha256': meta.get('sha256'), 'fingerprint': fingerprint})
            if prior.get('fingerprint') and prior.get('local_path'):
                previous_file = _local(root, prior['local_path'])
                verified = {k: prior.get(k) for k in ('size', 'md5', 'sha256')}
                if (matches_local_version(prior['fingerprint'], fingerprint, verified)
                        and previous_file.is_file() and _hashes(previous_file) == tuple(verified.values())):
                    if after is not None and DocumentStore._metadata(after.info(path)) != meta:
                        raise FetchError('source_changed_during_download')
                    entry.update({k: prior[k] for k in ('size', 'local_path', 'md5', 'sha256', 'downloaded_at')})
                    entry.update(status='verified', checked_at=_now(), reused=True)
                    result['files'][path] = entry
                    _write_manifest(root, result)
                    continue
            if exact_size is not None and spent + exact_size > max_bytes:
                raise FetchError('download_size_limit')
            local = _local(root, 'originals/'+run+'/'+relative)
            local.parent.mkdir(parents=True, exist_ok=True)
            part = _local(root, str(local.relative_to(root))+'.'+uuid.uuid4().hex+'.part')
            try:
                if before is not None:
                    before.download(path, part, exact_size)
                    size = part.stat().st_size
                    if spent + size > max_bytes:
                        raise FetchError('download_size_limit')
                else:
                    response = client.open_download(client.download_link(path))
                    with response, part.open('xb') as stream:
                        count = 0
                        while True:
                            chunk = response.read(1024*1024)
                            if not chunk:
                                break
                            count += len(chunk)
                            if spent + count > max_bytes:
                                raise FetchError('download_size_limit')
                            if exact_size is not None and count > exact_size:
                                raise FetchError('download_size_mismatch')
                            stream.write(chunk)
                size, md5, sha = _hashes(part)
                if exact_size is not None and size != exact_size:
                    raise FetchError('download_size_mismatch')
                if meta.get('md5') and md5 != meta['md5'].lower() or meta.get('sha256') and sha != meta['sha256'].lower():
                    raise FetchError('download_checksum_mismatch')
                refreshed = DocumentStore._metadata(after.info(path)) if after is not None else client.resource(path)
                if canonical(refreshed) != path or refreshed.get('type') != 'file' or any(refreshed.get(k) != v for k, v in fingerprint.items()):
                    raise FetchError('source_changed_during_download')
                os.replace(part, local)
                spent += size
                entry.update(local_path=str(local.relative_to(root)), size=size, md5=md5, sha256=sha,
                             downloaded_at=_now(), checked_at=_now(), status='verified', reused=False)
            finally:
                part.unlink(missing_ok=True)
        except (FetchError, OSError, HTTPException, ValueError, TypeError, KeyError) as exc:
            error(path, exc)
            entry['error'] = result['errors'][-1]['code']
        result['files'][path] = entry
        _write_manifest(root, result)
    if before is not None and after is not None and result['listing_complete']:
        try:
            store = DocumentStore(root)
            if store._inventory(before, source) != store._inventory(after, source):
                raise FetchError('source_changed_during_listing')
            for path in old.get('files', {}).keys() - discovered.keys():
                error(path, FetchError('previous_source_missing'))
        except (DocumentError, FetchError, ValueError, TypeError, KeyError, OSError) as exc:
            error(source, exc)
            result['listing_complete'] = False
    if before is not None and not before.cleanup(before.cleanup_scope(source)):
        error(source, DocumentError('staging_cleanup_failed'))
    result['finished_at'] = _now()
    result['status'] = ('empty' if not discovered else 'complete') if not result['errors'] else 'incomplete'
    _write_manifest(root, result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', help='Папка или файл общего диска ВБетон, полный путь или ссылка')
    parser.add_argument('workdir', help='Отдельная локальная рабочая папка получения исходников')
    parser.add_argument('--mcp-input', type=Path, help='Локальный комплект результатов MCP Диска')
    parser.add_argument('--page-size', type=int, default=100)
    parser.add_argument('--max-files', type=int, default=10000)
    parser.add_argument('--max-bytes', type=int, default=2*1024**3)
    args = parser.parse_args(argv)
    try:
        result = sync_source(args.source, args.workdir, mcp_input=args.mcp_input,
                             page_size=args.page_size, max_files=args.max_files, max_bytes=args.max_bytes)
        summary = {key: result[key] for key in ('status', 'source', 'listing_complete', 'errors')}
        summary['verified_files'] = sum(e['status'] == 'verified' for e in result['files'].values())
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if result['status'] in ('complete', 'empty') else 2
    except (FetchError, OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({'status': 'incomplete', 'code': exc.code if isinstance(exc, (FetchError, DocumentError))
                          else 'local_or_input_error', 'http_status': getattr(exc, 'http_status', None)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
