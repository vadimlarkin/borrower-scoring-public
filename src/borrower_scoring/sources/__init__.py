"""Публичные источники; импорт и capabilities не обращаются к сети.

config.transport(request) заменяет внешний транспорт при проверке. По умолчанию
работает отдельный headless-контекст Node/Playwright без профиля пользователя.
Транспорт не получает пароли и не сохраняет cookies в подтверждениях.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit

from ..url_safety import SENSITIVE_KEY, sanitize_urls

_SOURCE_URLS = {
    "egrul": "https://egrul.nalog.ru/index.html", "egrip": "https://egrul.nalog.ru/index.html",
    "disqualified": "https://service.nalog.ru/disqualified.do",
    "rfm": "https://www.fedsfm.ru/documents/terr-list", "fedresurs": "https://fedresurs.ru/",
    "kad": "https://kad.arbitr.ru/Kad", "fssp": "https://fssp.gov.ru/iss/ip/",
}
_MANUAL = {
    "focus": "Общий отчёт и связи Контур.Фокус: предоставьте отчёт; сценарий авторизации не реализован.",
    "suspensions": "Предоставьте справку о приостановлениях и исходный ZIP/PDF/.sig; получение через Контур.Фокус не реализовано.",
    "identity": "Предоставьте документы личности и по роли; автоматическая проверка паспорта не реализована.",
    "criminal_record": "Предоставьте справку МВД с исходной электронной подписью; чтение и проверка подписи выполняются отдельно.",
    "extra_report": "Предоставьте дополнительный отчёт по внутреннему порядку и подтвердите его принадлежность.",
    "courts": "Поиск по каждому подтверждённому суду и региону пока не реализован; сохраните запросы, карточки и акты вручную.",
}
_NOTES = {
    "maps": "Сбор текста и скриншота только известных URL карт из плана. Поиск новых карточек и сопоставление вручную. Техпроба страницы карты вернула HTTP 429; пригодная карточка не получена.",
    "web": "Первая страница Яндекса по подтверждённым именам, ИНН и телефонам. Сохранение выдачи и кандидатов; релевантность и полнота интернета не подтверждаются. Техпроба Яндекса вернула CAPTCHA.",
    "egrul": "Проверены поиск по точному ИНН и PDF ФНС 03.11.2026. Документы полномочий и чтение выписки остаются сотруднику.",
    "egrip": "Общий протокол ФНС реализован; запрос реального ИП не выполнялся. Требуется ИНН или ОГРНИП.",
    "disqualified": "Транспорт и пустая выдача проверены по допустимому ИНН организации ФНС 03.11.2026. Проверка физлица по ФИО не выполнялась; совпадения и пагинация проверены на управляемом транспорте.",
    "website": "Получение только подтверждённых participant.urls, без переходов по найденным ссылкам; смысловая оценка вручную.",
    "rfm": "Проверено препятствие TLS CERT_AUTHORITY_INVALID. Разбор перечня не реализован; сертификаты не отключаются.",
    "fedresurs": "Подтверждена CAPTCHA Qrator на входной странице. Поиск и полные сообщения пока не реализованы.",
    "kad": "Реальный запрос SearchInstances вернул HTTP 451. Разбор дел, карточек и получение актов пока не реализованы.",
    "fssp": "Реальный запрос по ИНН вызвал CAPTCHA. Разбор успешной выдачи пока не реализован.",
}


def capabilities():
    """Готовность сценария, отдельно от результата текущего поиска."""
    return [{"key": key, "implementation": "automatic" if key in {"egrul", "egrip", "disqualified", "website", "maps", "web"} else "unimplemented", "verification":
             "live_verified" if key in {"egrul", "website"} else "not_verified", "notes": note}
            for key, note in _NOTES.items()] + [
        {"key": key, "implementation": "manual", "verification": "manual", "notes": note}
        for key, note in _MANUAL.items()]


def _result(status, summary, query, **values):
    return _redact({"status": status, "summary": summary, "identity": "unknown",
            "coverage": {"complete": False, "query": query, "scope": {}, "pages": 0},
            "observed_at": datetime.now(timezone.utc).isoformat(), "records": [],
            "evidence": [], "issues": [], "proposals": [], **values})


def _redact(value):
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()
                if not SENSITIVE_KEY.search(key)}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return sanitize_urls(value)
    return value


def _save(evidence_dir, data, url, suffix=".json"):
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir.resolve() / (uuid4().hex + suffix)
    encoded = data if isinstance(data, bytes) else json.dumps(_redact(data), ensure_ascii=False, indent=2).encode()
    with path.open("xb") as stream:
        stream.write(encoded)
    path.chmod(0o600)
    return {"path": str(path), "sha256": hashlib.sha256(encoded).hexdigest(), "url": _redact(url)}


def _transport(request, config):
    custom = config.get("transport")
    if custom:
        return custom(request)
    bundled = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node"
    node = config.get("node_path") or (str(bundled) if bundled.is_file() else shutil.which("node"))
    if not node:
        return {"error": {"code": "DEPENDENCY_MISSING"}, "pages": []}
    env = {key: value for key, value in os.environ.items() if key not in {"DEBUG", "PWDEBUG", "NODE_OPTIONS"}}
    if config.get("playwright_path"):
        request["playwright_path"] = str(config["playwright_path"])
    try:
        done = subprocess.run([str(node), str(Path(__file__).with_name("headless.mjs"))],
            input=json.dumps(request), text=True, capture_output=True, env=env,
            timeout=request["limits"]["timeout_seconds"] + 15, check=False)
    except subprocess.TimeoutExpired:
        return {"error": {"code": "TIMEOUT"}, "pages": []}
    except FileNotFoundError:
        return {"error": {"code": "DEPENDENCY_MISSING"}, "pages": []}
    except OSError:
        return {"error": {"code": "LOCAL_ACCESS_REQUIRED"}, "pages": []}
    if done.returncode:
        return {"error": {"code": "TRANSPORT_FAILED"}, "pages": []}
    try:
        report = json.loads(done.stdout)
        if not isinstance(report, dict) or not isinstance(report.get("pages"), list):
            raise ValueError()
        return report
    except (ValueError, TypeError):
        return {"error": {"code": "TRANSPORT_PROTOCOL"}, "pages": []}


def _positive_identity(record, participant):
    expected = {"inn": participant.get("inn"), "ogrn": participant.get("ogrn") or participant.get("ogrnip")}
    compared = [(record.get(key), value) for key, value in expected.items() if value and record.get(key)]
    return "confirmed" if compared and all(str(left) == str(right) for left, right in compared) else "candidate"


def _registry(pages, participant, query, evidence):
    records, total, complete, page_count = [], None, bool(pages), None
    schema_error = False
    if not pages:
        return _result("error", "Не получен ответ РДЛ.", query, evidence=evidence, reason_code="RESPONSE_SCHEMA")
    for number, page in enumerate(pages, 1):
        data = page.get("data", {})
        if page.get("status") != 200 or not isinstance(data, dict) or not isinstance(data.get("data"), list) or any(
                type(data.get(key)) is not int for key in ("page", "pageCount", "rowCount", "pageSize")):
            schema_error, complete = True, False
            continue
        if data["pageCount"] < 1 or data["rowCount"] < 0 or data["pageSize"] < 1:
            schema_error, complete = True, False
            continue
        if data["page"] != number or (total is not None and total != data["rowCount"]) or (page_count is not None and page_count != data["pageCount"]):
            complete = False
        total, page_count = data["rowCount"], data["pageCount"]
        for row in data["data"]:
            if (not isinstance(row, dict) or not row.get("НомЗап")
                    or not isinstance(row["НомЗап"], (str, int)) or not isinstance(row.get("ФИО"), str)):
                schema_error, complete = True, False
                continue
            date = str(row.get("ДатаРожд", ""))[:10]
            birth = participant.get("birth_date")
            full_match = row.get("ФИО", "").casefold().split() == participant["name"].casefold().split()
            if birth and re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", date):
                date = "-".join(reversed(date.split(".")))
            records.append({"record_id": row["НомЗап"], "name": row.get("ФИО"), "birth_date": date,
                "organization_inn": row.get("ИННОрг"), "organization": row.get("НаимОрг"),
                "start_date": row.get("ДатаНачДискв"), "end_date": row.get("ДатаКонДискв"),
                "identity": "confirmed" if full_match and birth and birth == date else "candidate", "source": _redact(row)})
    complete = complete and len(pages) == page_count and len(records) == total
    complete = complete and len({r["record_id"] for r in records}) == len(records)
    if participant.get("previous_names"):
        complete = False
    identity = "confirmed" if not records or all(r["identity"] == "confirmed" for r in records) else "candidate"
    summary = f"РДЛ: получено записей {len(records)} из {total}; " + ("выдача просмотрена полностью." if complete else "поиск не завершён.")
    if records:
        summary += " " + "; ".join(f'{r["name"]}, запись {r["record_id"]}, период {r["start_date"]} — {r["end_date"]}' for r in records[:5])
    return _result(("ok" if records else "no_data") if complete else ("error" if schema_error and not records else "partial"), summary, query,
        identity=identity, records=records, evidence=evidence,
        **({"reason_code": "RESPONSE_SCHEMA"} if schema_error else {}),
        issues=(["Изменился формат ответа РДЛ; полученная часть сохранена."] if schema_error else []) +
            (["Принадлежность записей требует подтверждения."] if identity != "confirmed" else []) +
            (["Прежние ФИО пока не проверены в РДЛ: " + "; ".join(participant["previous_names"])] if participant.get("previous_names") else []),
        coverage={"complete": complete, "query": query, "scope": {"source": "РДЛ", "all_pages": complete}, "pages": len(pages)})


def _egrul(pages, files, participant, key, query, evidence, evidence_dir):
    # Documents are independent of parsing the search response.
    pdf_count = 0
    for file in files:
        try:
            data = base64.b64decode(file["base64"], validate=True)
        except (ValueError, TypeError, KeyError):
            continue
        if len(data) >= 50 and data.startswith(b"%PDF-") and b"%%EOF" in data[-4096:]:
            evidence.append(_save(evidence_dir, data, file["url"], ".pdf"))
            pdf_count += 1
    records, complete, expected, total = [], bool(pages), None, None
    schema_error = False
    for number, page in enumerate(pages, 1):
        data = page.get("data", {})
        rows = data.get("rows") if isinstance(data, dict) else None
        if page.get("status") != 200 or not isinstance(rows, list) or not rows:
            schema_error, complete = True, False
            continue
        try:
            first = rows[0]
            count, available, page_number = int(first["cnt"]), int(first["tot"]), int(first["pg"])
        except (ValueError, TypeError, KeyError):
            schema_error, complete = True, False
            continue
        if expected is not None and (expected != count or total != available):
            complete = False
        expected, total = count, available
        complete = complete and page_number == number and count == available
        for row in rows:
            try:
                if not isinstance(row, dict):
                    raise ValueError()
                if str(row.get("cnt")) == "0":
                    continue
                if row.get("k") not in {"ul", "fl"} or not row.get("n"):
                    raise ValueError()
                item = {"name": row["n"], "inn": row.get("i"), "ogrn": row.get("o"), "kind": row["k"],
                        "registration_date": row.get("r"), "termination_date": row.get("e"), "head": row.get("g"),
                        "address": row.get("a"), "region": row.get("rn")}
                item["identity"] = _positive_identity(item, participant)
                if (key == "egrul" and row["k"] != "ul") or (key == "egrip" and row["k"] != "fl"):
                    item["identity"] = "candidate"
                records.append(item)
            except (ValueError, TypeError, KeyError):
                schema_error, complete = True, False
    complete = complete and expected == len(records)
    issues = ["Изменился формат ответа ЕГРЮЛ/ЕГРИП; полученная часть сохранена."] if schema_error else []
    if pdf_count < max(1, len(records)):
        issues.append("Не получена обязательная выписка/справка PDF для каждого результата.")
        complete = False
    if key == "egrul":
        issues.append("Сотруднику: прочитать выписку, проверить участников и сопоставить документы полномочий и одобрений.")
    identity = "confirmed" if not records or all(r["identity"] == "confirmed" for r in records) else "candidate"
    if identity != "confirmed":
        issues.append("Идентификаторы не подтверждают принадлежность всех записей.")
    summary = "; ".join(f'{r["name"]}, ИНН {r["inn"]}, ОГРН {r["ogrn"]}, регистрация {r["registration_date"]}' +
        (f', {r["head"]}' if r["head"] else "") + (f', прекращение {r["termination_date"]}' if r["termination_date"] else "") for r in records[:5])
    if not summary:
        if schema_error:
            summary = "Ответ ЕГРЮЛ/ЕГРИП не распознан."
        elif issues or not complete:
            summary = "Проверка ЕГРЮЛ/ЕГРИП не завершена."
        else:
            summary = "Совпадений не найдено в указанном охвате."
    summary += f" Получено PDF: {pdf_count}."
    return _result("partial" if issues or not complete else ("ok" if records else "no_data"), summary, query,
        identity=identity, evidence=evidence, records=records, issues=issues,
        **({"reason_code": "RESPONSE_SCHEMA"} if schema_error else {}),
        proposals=[{"kind": "person", "data": {"name": r["head"].split(":", 1)[-1].strip(),
                    "roles": ["руководитель"], "identity": "candidate"}, "source": _SOURCE_URLS[key]}
                   for r in records if r.get("head") and ":" in r["head"]],
        coverage={"complete": complete, "query": query, "scope": {"source": key, "all_pages": complete,
                  "powers_reviewed": False} if key == "egrul" else {"source": key, "all_pages": complete}, "pages": len(pages)})


def _website(pages, files, participant, query, evidence, evidence_dir):
    records = []
    for page in pages:
        data = page.get("data", {})
        if page.get("status") != 200 or not isinstance(data.get("text"), str) or not data["text"].strip():
            return _result("error", "Страница сайта не получена или не содержит пригодного текста.", query,
                           evidence=evidence, reason_code="RESPONSE_SCHEMA")
        text = data["text"]
        inns = sorted(set(re.findall(r"(?<!\d)\d{10}(?:\d{2})?(?!\d)", text)))
        records.append({"url": page["url"], "title": data.get("title", ""), "text": text,
            "inns": inns, "links": data.get("links", []), "identity":
            "confirmed" if participant.get("inn") in inns else "candidate"})
    for file in files:
        if file.get("kind") == "screenshot":
            try:
                encoded = base64.b64decode(file["base64"], validate=True)
                if encoded.startswith(b"\x89PNG\r\n\x1a\n"):
                    evidence.append(_save(evidence_dir, encoded, file["url"], ".png"))
            except (ValueError, KeyError):
                pass
    if not records:
        return _result("error", "Подтверждённые страницы сайта не получены.", query, evidence=evidence, reason_code="RESPONSE_SCHEMA")
    summaries = [f'{r["title"] or r["url"]}: ИНН {", ".join(r["inns"]) or "не выделен"}. ' +
        re.sub(r"\s+", " ", r["text"])[:500] for r in records[:5]]
    return _result("partial", "\n".join(summaries), query, evidence=evidence, records=records,
        identity="confirmed" if all(r["identity"] == "confirmed" for r in records) else "candidate",
        coverage={"complete": False, "query": query, "pages": len(pages), "scope": {
            "urls": query["urls"], "followed_links": False, "requested_pages_received": len(pages) == len(query["urls"])}},
        issues=["Получены только подтверждённые страницы. Сотруднику: оценить реквизиты, контакты, проекты и сопоставить с документами."])


def _is_map_url(value):
    try:
        url = urlsplit(value)
        return url.scheme == "https" and (
            url.hostname in {"yandex.ru", "yandex.com"} and url.path.startswith("/maps") or
            url.hostname in {"maps.google.com", "www.google.com"} and (url.hostname.startswith("maps.") or url.path.startswith("/maps")) or
            url.hostname in {"2gis.ru", "www.2gis.ru"})
    except (TypeError, ValueError):
        return False


def _web(pages, files, participant, query, evidence, evidence_dir):
    records = []
    for page in pages:
        data = page.get("data", {})
        if page.get("status") != 200 or not isinstance(data.get("text"), str) or not data["text"].strip():
            return _result("error", "Страница веб-поиска не получена или не распознана.", query,
                           evidence=evidence, reason_code="RESPONSE_SCHEMA")
        records.append({"url": page["url"], "query": data.get("query"), "title": data.get("title"),
            "text": data["text"], "links": data.get("links", []), "candidates": data.get("candidates", []), "identity": "candidate"})
    if not records:
        return _result("error", "Выдача веб-поиска не получена.", query, evidence=evidence, reason_code="RESPONSE_SCHEMA")
    for file in files:
        if file.get("kind") == "screenshot":
            try:
                image = base64.b64decode(file["base64"], validate=True)
                if image.startswith(b"\x89PNG\r\n\x1a\n"):
                    evidence.append(_save(evidence_dir, image, file["url"], ".png"))
            except (ValueError, KeyError):
                pass
    return _result("partial", "\n".join(f'Запрос {r["query"]}: ' + re.sub(r"\s+", " ", r["text"])[:500] for r in records[:5]),
        query, records=records, evidence=evidence, identity="candidate",
        coverage={"complete": False, "query": query, "pages": len(pages), "scope": {
            "search_pages_per_query": 1, "followed_links": False, "queries_received": [r["query"] for r in records]}},
        issues=["Получена первая страница каждого выполненного запроса. Ссылки и публикации остаются кандидатами; сотруднику проверить контекст, относимость и открыть нужные публикации."])


def collect(participant, check, *, evidence_dir: Path, config=None):
    """Выполнить один согласованный запрос; неподдержанное возвращает явный остаток.

    limits: timeout_seconds 1..300, max_pages 1..1000; повторов сети нет.
    Подтверждение плана и применимость проверяет вызывающий workflow.
    """
    config = config or {}
    key = check["key"]
    query = {"query": participant.get("name", "")}
    if key in {"egrul", "egrip"}:
        query = {"query": participant.get("inn") or participant.get("ogrn") or participant.get("ogrnip")}
        if not query["query"]:
            return _result("manual_required", "Для точного запроса ЕГРЮЛ/ЕГРИП нужен ИНН или ОГРН/ОГРНИП.", query, reason_code="IDENTIFIER_REQUIRED")
    elif key in {"website", "maps"}:
        urls = participant.get("urls", [])
        if key == "maps":
            urls = [url for url in urls if _is_map_url(url)]
        query = {"urls": urls}
        if not query["urls"]:
            return _result("manual_required", "Подтвердите адреса сайтов в плане проверки.", query, reason_code="URL_REQUIRED")
    elif key == "kad":
        query = {"query": participant.get("inn") or participant.get("name", ""), "exact_match": True,
                 "case_type": "", "date_from": None, "date_to": None}
    elif key == "fssp":
        query = {"query": participant.get("inn") or participant.get("name", ""),
                 "inn": participant.get("inn"), "regions": participant.get("regions", []), "variant": "inn_legal"}
    elif key == "web":
        queries = [participant.get("name", ""), *participant.get("previous_names", []),
                   participant.get("inn", ""), *participant.get("phones", [])]
        query = {"queries": list(dict.fromkeys(str(q).strip() for q in queries if str(q).strip()))}
        if not query["queries"]:
            return _result("manual_required", "Нет подтверждённых запросов веб-поиска.", query, reason_code="QUERY_REQUIRED")
    elif key == "disqualified":
        # ИНН организации из плана допустим для технического сценария РДЛ, но не
        # заменяет ФИО проверяемого человека его ИНН или ИНН работодателя.
        query = {"query": participant.get("inn") if participant.get("kind") == "legal" else participant.get("name", "")}
    if key in _MANUAL:
        return _result("manual_required", _MANUAL[key], query, reason_code="MANUAL_ROUTE")
    if key not in _NOTES:
        return _result("unimplemented", "Сценарий источника не реализован.", query, reason_code="UNIMPLEMENTED")
    if not query.get("query") and key not in {"website", "maps", "web"}:
        return _result("manual_required", "Нет подтверждённых параметров запроса.", query, reason_code="QUERY_REQUIRED")
    limits = {"timeout_seconds": config.get("timeout_seconds", 45), "max_pages": config.get("max_pages", 1000)}
    if not isinstance(limits["timeout_seconds"], (int, float)) or not 1 <= limits["timeout_seconds"] <= 300 or type(limits["max_pages"]) is not int or not 1 <= limits["max_pages"] <= 1000:
        raise ValueError("Недопустимые лимиты источника")
    report = _transport({"key": key, "participant": participant, "query": query, "limits": limits}, config)
    # Keep transport credentials in memory only; every parser sees a safe copy.
    report = _redact(report)
    query = _redact(query)
    pages = report.get("pages", [])
    evidence_dir = Path(evidence_dir)
    evidence = [_save(evidence_dir, {"query": query, "http_status": page.get("status"), "response": page.get("data", {})},
                      page["url"]) for page in pages]
    error = report.get("error")
    if error:
        code = error.get("code", "TRANSPORT_FAILED")
        if code not in {"CAPTCHA", "ACCESS_DENIED", "HTTP_451", "HTTP_403", "HTTP_429", "TLS_ERROR", "TIMEOUT", "NETWORK_ERROR", "DEPENDENCY_MISSING", "LOCAL_ACCESS_REQUIRED", "RESPONSE_SCHEMA", "LIMIT_REACHED", "UNIMPLEMENTED", "TRANSPORT_FAILED", "TRANSPORT_PROTOCOL"}:
            code = "TRANSPORT_FAILED"
        blocked = code in {"CAPTCHA", "ACCESS_DENIED", "HTTP_451", "HTTP_403", "HTTP_429"}
        result = _result("blocked" if blocked else ("unimplemented" if code == "UNIMPLEMENTED" else "error"),
            "Запрос не завершён: " + code + ". Выполните оставшуюся проверку вручную.", query,
            evidence=evidence, reason_code=code, issues=[_NOTES[key]])
        result["coverage"]["pages"] = len(pages)
        result["coverage"]["scope"] = {"source": key, "attempted_queries": report.get("attempted_queries", [])}
        result["evidence"].append(_save(evidence_dir, {"query": query, "source_url": _SOURCE_URLS.get(key),
            "observed_at": result["observed_at"], "error": {"code": code}}, _SOURCE_URLS.get(key, "")))
        if pages and key in {"egrul", "egrip", "disqualified", "website", "maps", "web"}:
            if key == "disqualified":
                received = _registry(pages, participant, query, evidence)
            elif key in {"website", "maps"}:
                received = _website(pages, report.get("files", []), participant, query, evidence, evidence_dir)
            elif key == "web":
                received = _web(pages, report.get("files", []), participant, query, evidence, evidence_dir)
            else:
                received = _egrul(pages, report.get("files", []), participant, key, query, evidence, evidence_dir)
            result["records"] = received["records"]
            result["identity"] = received["identity"]
            result["evidence"] = received["evidence"]
            if received["records"]:
                result["summary"] += " Полученная часть: " + received["summary"]
        return result
    if key == "disqualified":
        return _registry(pages, participant, query, evidence)
    if key in {"egrul", "egrip"}:
        return _egrul(pages, report.get("files", []), participant, key, query, evidence, evidence_dir)
    if key in {"website", "maps"}:
        result = _website(pages, report.get("files", []), participant, query, evidence, evidence_dir)
        if key == "maps":
            result["identity"] = "candidate"
            result["issues"] = ["Получены только подтверждённые страницы карт. Сотруднику: сопоставить организацию, адрес, отзывы и фотографии."]
        return result
    if key == "web":
        return _web(pages, report.get("files", []), participant, query, evidence, evidence_dir)
    return _result("unimplemented", "Разбор ответа источника пока не реализован.", query,
                   evidence=evidence, reason_code="UNIMPLEMENTED")
