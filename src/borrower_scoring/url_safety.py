"""Pure handling of credentials embedded in public source URLs."""

import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

SENSITIVE_KEY = re.compile(
    r"token|password|cookie|authorization|secret|^t$|session|signature|^sig$|credential|api[_-]?key|^key$|^auth$", re.I)
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"']+", re.I)


def _path_without_credentials(path):
    parts = re.split(r'(;|%3b)', path, flags=re.I)
    cleaned, found = parts[0], False
    for separator, part in zip(parts[1::2], parts[2::2]):
        parameter, slash, rest = part.partition('/')
        key = re.split(r'=|%3d', parameter, maxsplit=1, flags=re.I)[0]
        if SENSITIVE_KEY.search(unquote(key)):
            found = True
            cleaned += slash + rest
        else:
            cleaned += separator + part
    return cleaned, found


def _safe_url(match):
    raw = match.group()
    value = raw.rstrip('.,;)}')
    trailing = raw[len(value):]
    try:
        url = urlsplit(value)
        def parameters(text):
            return urlencode([(key, sanitize_urls(item)) for key, item in parse_qsl(text, keep_blank_values=True)
                              if not SENSITIVE_KEY.search(key)])
        fragment = parameters(url.fragment) if '=' in url.fragment else url.fragment
        path, _ = _path_without_credentials(url.path)
        # FNS puts temporary download/search credentials in the path.
        if url.hostname == 'egrul.nalog.ru':
            path = re.sub(r'/(search-result|vyp-request|vyp-status|vyp-download)/[^/?#]+',
                          r'/\1/[request]', path)
        return urlunsplit((url.scheme, url.netloc.rsplit('@', 1)[-1], path,
                           parameters(url.query), fragment)) + trailing
    except ValueError:
        return '[некорректный URL удалён]' + trailing


def sanitize_urls(text):
    """Remove URL access data while retaining safe search parameters."""
    return _URL_IN_TEXT.sub(_safe_url, text)


def contains_url_credentials(text):
    """Detect access data without rewriting the address a person must confirm."""
    if not isinstance(text, str):
        return False
    for match in _URL_IN_TEXT.finditer(text):
        try:
            url = urlsplit(match.group().rstrip('.,;)}'))
            if '@' in url.netloc or _path_without_credentials(url.path)[1]:
                return True
            for parameters in (url.query, url.fragment):
                for key, value in parse_qsl(parameters, keep_blank_values=True):
                    if SENSITIVE_KEY.search(key) or contains_url_credentials(value):
                        return True
        except ValueError:
            return True
    return False
