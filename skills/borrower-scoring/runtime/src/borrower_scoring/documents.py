"""Read-only, versioned acquisition of a selected VBeton shared-disk scope."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import tempfile
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler
import uuid

DISK = os.environ.get('BORROWER_SCORING_DISK_ID', 'example-shared-disk')
ORG = os.environ.get('BORROWER_SCORING_ORG_ID', '0000000')
ROOT = f'vd:{DISK}:disk:/'


class DocumentError(ValueError):
    def __init__(self, code, http_status=None):
        self.code, self.http_status = code, http_status
        super().__init__(code)


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    """Accept the configured shared disk only. Never infer a personal-disk path."""
    value = value.strip()
    if value.startswith('https://'):
        url = urlsplit(value)
        if url.netloc != 'disk.360.yandex.ru' or url.fragment:
            raise DocumentError('invalid_source_url')
        prefix = f'/client/vd/{DISK}/disk'
        if url.path != prefix and not url.path.startswith(prefix + '/'):
            raise DocumentError('wrong_shared_disk')
        value = ROOT + unquote(url.path[len(prefix):]).lstrip('/')
    elif value.startswith(f'vd:/{DISK}/disk/'):
        value = ROOT + value[len(f'vd:/{DISK}/disk/'):]
    elif value == f'vd:/{DISK}/disk':
        value = ROOT
    elif not value.startswith('vd:'):
        if re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', value) or value.startswith('/'):
            raise DocumentError('invalid_source_path')
        value = ROOT + value
    if not value.startswith(ROOT):
        raise DocumentError('wrong_shared_disk')
    relative = value[len(ROOT):].rstrip('/')
    if any(p in {'', '.', '..'} for p in relative.split('/')) and relative:
        raise DocumentError('unsafe_source_path')
    if any(c in relative for c in ('\\', '\0', '\r', '\n')):
        raise DocumentError('unsafe_source_path')
    return ROOT + relative


def hashes(path):
    sha, md5 = hashlib.sha256(), hashlib.md5()
    size = 0
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            size += len(block)
            sha.update(block)
            md5.update(block)
    return {'size': size, 'sha256': sha.hexdigest(), 'md5': md5.hexdigest()}


def matches_local_version(previous, current, verified):
    """Compare available remote metadata against an already verified local version."""
    if current.get('size') is not None and current['size'] != verified['size']:
        return False
    for key in ('resource_id', 'modified'):
        if previous.get(key) is not None and current.get(key) not in (None, previous[key]):
            return False
    supplied = [key for key in ('md5', 'sha256') if current.get(key)]
    if supplied:
        return all(current[key].lower() == verified[key] for key in supplied)
    return bool(current.get('modified') and previous == current)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class _Redirect(HTTPRedirectHandler):
    def __init__(self, downloads=False):
        self.downloads = downloads

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.downloads:
            raise DocumentError('api_redirect_refused')
        _download_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download_url(value):
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ''
        valid = (parsed.scheme == 'https' and not parsed.username and not parsed.password
                 and parsed.port in (None, 443) and any(host == domain or host.endswith('.' + domain)
                     for domain in ('yandex.ru', 'yandex.net', 'yandex.com', 'yandexcloud.net')))
    except ValueError:
        valid = False
    if not valid:
        raise DocumentError('unsafe_download_url')


class McpSnapshot:
    """Local metadata and staged bytes supplied by the configured Disk MCP."""

    def __init__(self, snapshot, downloads, directory):
        if not isinstance(snapshot, dict) or not isinstance(downloads, dict):
            raise DocumentError('invalid_mcp_input')
        self.metadata = snapshot.get('info')
        self.pages = snapshot.get('pages', {})
        if not isinstance(self.metadata, dict) or not isinstance(self.pages, dict):
            raise DocumentError('invalid_mcp_input')
        self.downloads = downloads
        self.directory = directory
        self.listed_folders = {}

    @classmethod
    def load_pair(cls, path):
        if path is None:
            raise DocumentError('disk_mcp_input_required')
        path = Path(path)
        try:
            packet = json.loads(path.read_text(encoding='utf-8'))
        except OSError:
            raise DocumentError('unreadable_mcp_input') from None
        except (UnicodeError, ValueError):
            raise DocumentError('invalid_mcp_input') from None
        if not isinstance(packet, dict):
            raise DocumentError('invalid_mcp_input')
        return tuple(cls(packet.get(phase), packet.get('downloads', {}), path.resolve().parent)
                     for phase in ('before', 'after'))

    @staticmethod
    def _check_error(record):
        if isinstance(record, dict) and ('error' in record or 'code' in record):
            code = record.get('code')
            status = record.get('http_status')
            if type(status) is not int or not 100 <= status <= 599:
                status = None
            download_codes = {
                'disk_api_error', 'download_http_error', 'invalid_file_path',
                'invalid_file_metadata', 'invalid_download_link',
                'download_size_mismatch', 'download_failed',
                'download_tool_unavailable', 'download_local_path_unavailable',
            }
            if isinstance(code, str) and code in download_codes:
                raise DocumentError(code, status)
            status = record.get('error', status)
            codes = {401: 'unauthorized', 403: 'access_denied', 404: 'not_found',
                     423: 'locked', 429: 'rate_limited', 503: 'service_unavailable'}
            if type(status) is int and status in codes:
                raise DocumentError(codes[status], status)
            raise DocumentError('mcp_read_failed')

    def _listed_items(self, folder):
        if folder in self.listed_folders:
            return self.listed_folders[folder]
        entries = {}
        pages = self.pages[folder]
        if not isinstance(pages, list):
            raise DocumentError('incomplete_listing')
        for page in pages:
            if not isinstance(page, dict):
                raise DocumentError('incomplete_listing')
            self._check_error(page)
            items = page.get('items')
            if not isinstance(items, list):
                raise DocumentError('incomplete_listing')
            for item in items:
                listed = DocumentStore._metadata(item, listing=True)
                if listed['path'] in entries:
                    raise DocumentError('invalid_listing_scope')
                entries[listed['path']] = listed
        self.listed_folders[folder] = entries
        return entries

    def info(self, path):
        record = self.metadata.get(path)
        if not isinstance(record, dict):
            raise DocumentError('missing_mcp_metadata')
        self._check_error(record)
        folder = path.rsplit('/', 1)[0]
        if record.get('type') != 'file' or folder not in self.pages:
            return record
        listed = self._listed_items(folder).get(path)
        if listed is None:
            raise DocumentError('source_changed_during_listing')
        details = DocumentStore._metadata(record, listing=True)
        for key, value in listed.items():
            if value is None:
                continue
            if details[key] is not None and details[key] != value:
                raise DocumentError('source_changed_during_download')
            details[key] = value
        return details

    def page(self, path, offset):
        pages = self.pages.get(path)
        if not isinstance(pages, list):
            raise DocumentError('incomplete_listing')
        matches = [p for p in pages if isinstance(p, dict) and p.get('offset') == offset]
        if len(matches) != 1:
            raise DocumentError('incomplete_listing')
        self._check_error(matches[0])
        return {'_embedded': matches[0]}

    def staged_file(self, path):
        """Return the staged path, preserving the legacy client contract."""
        return self._staged_file_details(path)[0]

    def _staged_file_details(self, path):
        record = self.downloads.get(path)
        self._check_error(record)
        if isinstance(record, dict):
            local_path, reported_size = record.get('local_path'), record.get('size')
            if (not isinstance(local_path, str) or not local_path
                    or type(reported_size) is not int or reported_size < 0):
                raise DocumentError('invalid_mcp_download')
            local = self._staging_path(local_path)
            if local is None:
                raise DocumentError('invalid_mcp_download')
            if not local.is_file():
                raise DocumentError('download_local_path_unavailable')
            return local, reported_size
        if not isinstance(record, str) or not record:
            raise DocumentError('missing_mcp_download')
        relative = Path(record)
        if relative.is_absolute() or '..' in relative.parts:
            raise DocumentError('unsafe_staged_file')
        local = self.directory / relative
        if not local.resolve().is_relative_to(self.directory) or not local.is_file():
            raise DocumentError('invalid_staged_file')
        return local, None

    @staticmethod
    def _staging_path(local_path):
        local = Path(local_path)
        temp_root = Path(tempfile.gettempdir()).resolve()
        try:
            safe = (local.is_absolute() and local.name == 'file'
                    and local.parent.parent.resolve() == temp_root
                    and local.parent.name.startswith('yandex-disk-download-')
                    and not local.is_symlink() and not local.parent.is_symlink())
        except OSError:
            safe = False
        return local if safe else None

    def cleanup(self, paths):
        """Remove staging paths returned for this operation's selected files."""
        success = True
        for path in paths:
            record = self.downloads.get(path)
            if not isinstance(record, dict) or not isinstance(record.get('local_path'), str):
                continue
            local = self._staging_path(record['local_path'])
            if local is None:
                continue
            try:
                local.unlink(missing_ok=True)
                local.parent.rmdir()
            except OSError:
                success = False
        return success

    def cleanup_scope(self, selected):
        """Select only exact-path downloads belonging to the requested Disk scope."""
        selected = canonical(selected)
        prefix = selected.rstrip('/') + '/'
        paths = {selected}
        for path in self.downloads:
            if not isinstance(path, str) or (path != selected and not path.startswith(prefix)):
                continue
            try:
                if canonical(path) == path:
                    paths.add(path)
            except DocumentError:
                continue
        return paths

    def download(self, path, destination, expected_size):
        local, reported_size = self._staged_file_details(path)
        try:
            actual_size = local.stat().st_size
        except OSError:
            raise DocumentError('download_local_path_unavailable') from None
        if reported_size is not None and actual_size != reported_size:
            raise DocumentError('download_size_mismatch')
        if expected_size is not None and actual_size != expected_size:
            raise DocumentError('size_mismatch')
        try:
            source = local.open('rb')
        except OSError:
            raise DocumentError('download_local_path_unavailable') from None
        with source, destination.open('xb') as output:
            shutil.copyfileobj(source, output)


class DocumentStore:
    def __init__(self, run_dir):
        self.root = Path(run_dir) / 'documents'
        self.path = self.root / 'manifest.json'

    def _safe(self, relative):
        path = self.root / relative
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise DocumentError('unsafe_local_path')
        for parent in (path, *path.parents):
            if parent.is_symlink():
                raise DocumentError('local_symlink_refused')
        return path

    def load(self):
        self._safe('manifest.json')
        if not self.path.exists():
            return None
        manifest = json.loads(self.path.read_text(encoding='utf-8'))
        if manifest.get('schema_version') != 1 or not isinstance(manifest.get('files'), dict):
            raise DocumentError('invalid_document_manifest')
        return manifest

    def _save(self, manifest):
        self._safe('manifest.json')
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.root / ('.manifest-' + uuid.uuid4().hex)
        try:
            with temporary.open('x', encoding='utf-8') as stream:
                json.dump(manifest, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _metadata(info, *, listing=False):
        if not isinstance(info, dict) or not isinstance(info.get('path'), str):
            raise DocumentError('invalid_resource_metadata')
        path = canonical(info['path'])
        name = path.rsplit('/', 1)[-1]
        if info.get('name') != name or info.get('type') not in {'file', 'dir'}:
            raise DocumentError('invalid_resource_metadata')
        data = {key: info.get(key) for key in ('resource_id', 'modified', 'size', 'md5', 'sha256')}
        data.update(path=path, name=name, type=info['type'])
        if data['type'] == 'file':
            if data['size'] is None:
                if not (listing or data['md5'] or data['sha256']):
                    raise DocumentError('invalid_resource_size')
            elif type(data['size']) is not int or data['size'] < 0:
                raise DocumentError('invalid_resource_size')
            for key, length in (('md5', 32), ('sha256', 64)):
                if data[key] is not None:
                    if not isinstance(data[key], str) or not re.fullmatch('[0-9a-fA-F]{' + str(length) + '}', data[key]):
                        raise DocumentError('invalid_resource_hash')
                    data[key] = data[key].lower()
        return data

    def _inventory(self, client, selected):
        root = self._metadata(client.info(selected))
        if root['path'] != selected:
            raise DocumentError('source_path_mismatch')
        if root['type'] == 'file':
            return {selected: root}, selected.rsplit('/', 1)[0] + '/', set()
        found, directories, seen = {}, [selected], {selected}
        while directories:
            folder = directories.pop()
            offset, total = 0, None
            while True:
                response = client.page(folder, offset)
                page = response.get('_embedded', {}) if isinstance(response, dict) else {}
                if not isinstance(page, dict):
                    raise DocumentError('incomplete_listing')
                items, count = page.get('items'), page.get('total')
                if (not isinstance(items, list) or type(count) is not int or count < 0
                        or (total is not None and total != count) or page.get('offset') != offset
                        or not items and offset < count or len(items) > 100 or offset + len(items) > count):
                    raise DocumentError('incomplete_listing')
                total = count
                for item in items:
                    meta = self._metadata(item, listing=True)
                    path = meta['path']
                    if path.rsplit('/', 1)[0] != folder or path in seen:
                        raise DocumentError('invalid_listing_scope')
                    seen.add(path)
                    if meta['type'] == 'dir':
                        if len(path[len(ROOT):].split('/')) > 64:
                            raise DocumentError('directory_depth_limit')
                        directories.append(path)
                    else:
                        found[path] = meta
                offset += len(items)
                if offset == total:
                    break
        return found, selected + '/', seen - found.keys()

    def _valid_local(self, version):
        path = self._safe(version['local_relative'])
        return path.is_file() and hashes(path) == version['verified']

    def summary(self):
        manifest = self.load()
        if manifest is None:
            return None
        files = manifest['files']
        complete = manifest['status'] in {'complete', 'empty'}
        for record in files.values():
            if record.get('status') != 'verified' or not record.get('versions'):
                complete = False
            elif not self._valid_local(record['versions'][-1]):
                complete = False
        revision = fingerprint({'source': manifest['source'], 'status': manifest['status'],
                                'files': {path: {'status': record['status'],
                                                'version': record['versions'][-1] if record.get('versions') else None}
                                          for path, record in sorted(files.items())}})
        return {'manifest_path': str(self.path), 'source': manifest['source'],
                'status': manifest['status'] if complete else 'incomplete', 'complete': complete,
                'empty': manifest['status'] == 'empty' and complete,
                'file_count': len(files), 'revision': revision, 'errors': manifest.get('errors', [])}

    def resolve_reference(self, workbook, reference):
        """Resolve an exact original relative path; never guess by filename alone."""
        manifest = self.load()
        if not manifest or Path(reference).is_absolute():
            return None
        origin = next((remote for remote, record in manifest["files"].items()
                       if any(Path(v["local_path"]).resolve() == Path(workbook).resolve()
                              for v in record["versions"])), None)
        if origin is None:
            # A locally issued book uses exact paths relative to the selected source root.
            origin = manifest["source"] + "/.local-book"
            if manifest["source"] in manifest["files"]:
                origin = manifest["source"]
        remote = posixpath.normpath(origin.rsplit("/", 1)[0] + "/" + reference)
        record = manifest["files"].get(remote)
        if not record or record["status"] != "verified" or not record["versions"]:
            return None
        version = record["versions"][-1]
        return self._safe(version["local_relative"]) if self._valid_local(version) else None

    def sync(self, source=None, client=None, *, after=None, mcp_input=None):
        if client is None:
            client, after = McpSnapshot.load_pair(mcp_input)
        elif after is None:
            after = client
        manifest = self.load()
        selected = canonical(source) if source is not None else (manifest or {}).get('source')
        if not selected or selected == ROOT:
            raise DocumentError('select_folder_or_file_below_shared_root')
        if manifest and manifest['source'] != selected:
            raise DocumentError('source_scope_changed_use_new_run')
        manifest = manifest or {'schema_version': 1, 'source': selected, 'org_id': ORG,
                                'vd_hash': DISK, 'files': {}, 'attempts': []}
        attempt = {'started_at': now(), 'errors': []}
        manifest['attempts'].append(attempt)
        manifest.update(status='in_progress', errors=[])
        scope_paths = getattr(client, 'cleanup_scope', lambda path: {path})(selected)
        try:
            self._save(manifest)
            source_inventory = self._inventory(client, selected)
            inventory, prefix, _ = source_inventory
            scope_paths.update(inventory)
            for path in sorted(inventory):
                record = manifest['files'].setdefault(path, {'versions': [], 'status': 'pending'})
                try:
                    current = self._metadata(client.info(path))
                    if current['path'] != path or current['type'] != 'file':
                        raise DocumentError('source_path_mismatch')
                    previous = record['versions'][-1] if record['versions'] else None
                    if (previous and matches_local_version(previous['remote'], current, previous['verified'])
                            and self._valid_local(previous)):
                        if self._metadata(after.info(path)) != current:
                            raise DocumentError('source_changed_during_download')
                        record.update(status='verified', checked_at=now())
                        self._save(manifest)
                        continue
                    record['status'] = 'pending'
                    self._save(manifest)
                    relative = 'versions/' + uuid.uuid4().hex + '/' + path[len(prefix):]
                    local = self._safe(relative)
                    local.parent.mkdir(parents=True, exist_ok=True)
                    temporary = local.with_name('.download-' + uuid.uuid4().hex)
                    try:
                        client.download(path, temporary, current['size'])
                        verified = hashes(temporary)
                        if current['size'] is not None and verified['size'] != current['size']:
                            raise DocumentError('size_mismatch')
                        for key in ('md5', 'sha256'):
                            if current.get(key) and verified[key] != current[key]:
                                raise DocumentError('hash_mismatch')
                        if self._metadata(after.info(path)) != current:
                            raise DocumentError('source_changed_during_download')
                        temporary.replace(local)
                    finally:
                        temporary.unlink(missing_ok=True)
                    record['versions'].append({'remote': current, 'local_relative': relative,
                                               'local_path': str(local), 'downloaded_at': now(),
                                               'verified': verified,
                                               'verification': 'remote_hash' if current.get('md5') or current.get('sha256') else 'size_only'})
                    record.update(status='verified', checked_at=now())
                except (DocumentError, OSError) as error:
                    code = error.code if isinstance(error, DocumentError) else 'local_io_error'
                    record['status'] = 'error'
                    manifest['errors'].append({'path': path, 'code': code,
                                               'http_status': getattr(error, 'http_status', None)})
                self._save(manifest)
            if self._inventory(after, selected) != source_inventory:
                raise DocumentError('source_changed_during_listing')
            for path, record in manifest['files'].items():
                if path not in inventory:
                    record['status'] = 'missing_remote'
                    manifest['errors'].append({'path': path, 'code': 'previous_source_missing'})
            manifest['status'] = 'incomplete' if manifest['errors'] else ('complete' if inventory else 'empty')
        except (DocumentError, OSError) as error:
            manifest['status'] = 'incomplete'
            manifest['errors'].append({'path': selected,
                                       'code': error.code if isinstance(error, DocumentError) else 'local_io_error',
                                       'http_status': getattr(error, 'http_status', None)})
        except (ValueError, TypeError):
            manifest['status'] = 'incomplete'
            manifest['errors'].append({'path': selected, 'code': 'invalid_mcp_input'})
        except KeyboardInterrupt:
            manifest.update(status='interrupted', errors=[{'path': selected, 'code': 'interrupted'}])
            attempt.update(finished_at=now(), status=manifest['status'], errors=manifest['errors'])
            self._save(manifest)
            raise
        finally:
            cleanup = getattr(client, 'cleanup', None)
            if callable(cleanup) and not cleanup(scope_paths):
                manifest['status'] = 'incomplete'
                manifest['errors'].append({'path': selected, 'code': 'staging_cleanup_failed'})
        attempt.update(finished_at=now(), status=manifest['status'], errors=manifest['errors'])
        self._save(manifest)
        return self.summary()
