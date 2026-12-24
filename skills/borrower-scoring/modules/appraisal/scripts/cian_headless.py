#!/usr/bin/env python3
"""Collect public Cian evidence without a browser; never qualify comparables automatically."""
import argparse
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

MAX_BYTES = 8_000_000


def cian_url(value):
    parsed = urlsplit(value)
    host = parsed.hostname or ''
    if (parsed.scheme != 'https' or parsed.username or parsed.password
            or parsed.port not in (None, 443)
            or not (host == 'cian.ru' or host.endswith('.cian.ru'))):
        raise ValueError('Требуется публичный HTTPS URL cian.ru без учётных данных')
    return value


def safe_url(value):
    """Drop tracking and challenge tokens from the evidence journal."""
    parsed = urlsplit(value)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', ''))


class CianRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        cian_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PageText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.text = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        if tag == 'a':
            href = dict(attrs).get('href')
            if href:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.text.append(data.strip())


def inspect(body, url, status=200, source_kind='http', index_age=None):
    decoded = body.decode('utf-8', errors='replace')
    parser = PageText()
    parser.feed(decoded)
    text = '\n'.join(parser.text) if source_kind == 'http' else decoded
    challenge = ('showcaptcha' in url.lower()
                 or 'вы не робот?' in text.lower()
                 or 'подтвердите, что запросы отправляли вы' in text.lower())
    removed = any(marker in text.lower() for marker in
                  ('объявление снято с публикации', 'объявление находится в архиве', 'объявление в архиве'))
    if challenge:
        state = 'captcha'
    elif status in (401, 403, 429):
        state = 'access_denied'
    elif status in (404, 410):
        state = 'not_found'
    elif status >= 400:
        state = 'http_error'
    elif removed and source_kind == 'http':
        state = 'archived'
    elif source_kind == 'web_index':
        state = 'indexed_evidence'
    elif source_kind == 'search_snippet':
        state = 'search_hint'
    else:
        state = 'page_received'
    links = []
    candidates = parser.links if source_kind == 'http' else re.findall(r'https://[^\s<>"\)]+', decoded)
    for candidate in candidates:
        absolute = urljoin(url, candidate)
        try:
            cian_url(absolute)
        except ValueError:
            continue
        canonical = safe_url(absolute)
        if re.search(r'/sale/(?:suburban|flat|commercial)/\d+/?$', urlsplit(canonical).path) and canonical not in links:
            links.append(canonical)
    structured = []
    if source_kind == 'http' and not challenge:
        for attrs, value in re.findall(r'<script([^>]*)>(.*?)</script>', decoded, re.S | re.I):
            if 'ld+json' not in attrs.lower():
                continue
            try:
                obj = json.loads(value)
            except (ValueError, TypeError):
                continue
            for product in obj if isinstance(obj, list) else [obj]:
                if not isinstance(product, dict) or product.get('@type') != 'Product':
                    continue
                offer = product.get('offers')
                if not isinstance(offer, dict) or safe_url(offer.get('url', '')) != safe_url(url):
                    continue
                structured.append({
                    'sku': product.get('sku'), 'name': product.get('name'),
                    'price': offer.get('price'), 'currency': offer.get('priceCurrency'),
                    'schema_availability': offer.get('availability'),
                    'note': 'JSON-LD не доказывает активность. Видимая отметка снятия с публикации имеет приоритет.'
                })
    return {
        'status': state, 'http_status': status if source_kind == 'http' else None,
        'source_kind': source_kind, 'index_age': index_age,
        'sha256': hashlib.sha256(body).hexdigest(), 'bytes': len(body),
        'text': text, 'discovered_listing_urls': links,
        'archive_notice_in_source': removed, 'structured_card_fields': structured,
        'live_listing_verified': False, 'eligible_for_calculation': False,
        'qualification': 'Требуется проверка актуальности, принадлежности посёлку и существенных характеристик'
    }


def save_record(directory, number, record, body=None):
    stem = f'{number:03d}'
    if body is not None:
        raw = directory / f'{stem}.raw'
        raw.write_bytes(body)
        record['raw_file'] = raw.name
    text = record.pop('text', '')
    (directory / f'{stem}.txt').write_text(text, encoding='utf-8')
    record['text_file'] = f'{stem}.txt'
    (directory / f'{stem}.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return record


def fetch(url, timeout):
    started = datetime.now(timezone.utc).isoformat()
    req = Request(cian_url(url), headers={'User-Agent': 'express-appraisal/0.1 browserless-evidence',
                                         'Accept': 'text/html', 'Accept-Language': 'ru-RU,ru;q=0.9'})
    body = None
    try:
        with build_opener(CianRedirect()).open(req, timeout=timeout) as response:
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                return {'requested_url': safe_url(url), 'fetched_at': started,
                        'status': 'too_large', 'live_listing_verified': False,
                        'eligible_for_calculation': False}, None
            record = inspect(body, response.url, response.status)
            record['final_url'] = safe_url(response.url)
    except HTTPError as error:
        body = error.read(MAX_BYTES)
        record = inspect(body, error.url, error.code)
        record['final_url'] = safe_url(error.url)
    except (URLError, TimeoutError, OSError, ValueError) as error:
        record = {'status': 'fetch_error', 'error': str(error),
                  'live_listing_verified': False, 'eligible_for_calculation': False}
    record.update(requested_url=safe_url(url), fetched_at=started)
    return record, body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    network = sub.add_parser('fetch', help='Один HTTP-запрос на URL; остановка после двух блокировок')
    network.add_argument('urls', nargs='+', type=cian_url)
    network.add_argument('--timeout', type=float, default=25)
    network.add_argument('--output', type=Path, required=True)
    imported = sub.add_parser('import', help='Сохранить текстовый результат веб-инструмента как индексное свидетельство')
    imported.add_argument('file', type=Path)
    imported.add_argument('--url', type=cian_url, required=True)
    imported.add_argument('--kind', choices=['web_index', 'search_snippet'], required=True)
    imported.add_argument('--index-age', required=True)
    imported.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('Используй новую пустую папку, прежние свидетельства сохраняются')
    if args.command == 'fetch' and (len(args.urls) > 8 or not 0 < args.timeout <= 60):
        parser.error('Не более восьми URL, timeout от 0 до 60 секунд')
    args.output.mkdir(parents=True, exist_ok=True)
    records = []
    if args.command == 'import':
        body = args.file.read_bytes()
        record = inspect(body, args.url, source_kind=args.kind, index_age=args.index_age)
        record.update(requested_url=safe_url(args.url), imported_at=datetime.now(timezone.utc).isoformat())
        records.append(save_record(args.output, 1, record, body))
    else:
        blocked = 0
        for number, url in enumerate(args.urls, 1):
            record, body = fetch(url, args.timeout)
            records.append(save_record(args.output, number, record, body))
            blocked = blocked + 1 if record['status'] in ('captcha', 'access_denied') else 0
            if blocked >= 2:
                break
            if number < len(args.urls):
                time.sleep(1)
    manifest = {'records': records, 'attempted_count': len(records),
                'requested_count': len(args.urls) if args.command == 'fetch' else 1,
                'live_verified_count': 0, 'eligible_count': 0,
                'note': 'Нулевой eligible_count описывает проверку данных, а не число объектов на рынке'}
    (args.output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'evidence_dir': str(args.output), 'statuses': [r['status'] for r in records],
                      'eligible_count': 0}, ensure_ascii=False))


if __name__ == '__main__':
    main()
