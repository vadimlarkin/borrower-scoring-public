"""Prepare Tracker requests locally and reconcile deliveries observed through the MCP."""

import re
from uuid import uuid4

from .document_minimum import issue_key
from .request_review import digest

_OWNERS = {"employee": "ВБетон", "borrower": "Заёмщик", "creditor": "Кредитор"}


def _identifier(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        value = str(value)
        if re.fullmatch(r"[A-Za-z0-9_.@-]+", value):
            return value
    return None


def _user_identifier(item, *, logins):
    if isinstance(item, dict):
        value = item.get("login") if logins else (item.get("id") or item.get("login"))
    else:
        value = item
    if logins and (not isinstance(value, str) or value.isdecimal()):
        return None
    return _identifier(value)


def _users(items, *, logins=False):
    if not isinstance(items, list):
        raise ValueError("Трекер не вернул список призванных пользователей")
    ids = {_user_identifier(item, logins=logins) for item in items}
    if None in ids:
        raise ValueError("Трекер не подтвердил идентификатор одного из участников")
    return sorted(ids)


def _plain(value):
    # Render source text as plain text inside the comment's Markdown template.
    value = " ".join(value.split())
    return re.sub(r"([\\`*_\[\]()<>@~!#|])", r"\\\1", value)


def prepare_comment(summary, issue, covered=()):
    if summary["status"] != "reviewed" or not summary["minimum"]:
        raise ValueError("Сначала завершите сверку текущего комплекта по минимуму документов")
    minimum = summary["minimum"]
    if issue_key(issue) != minimum["tracker_issue"]:
        raise ValueError("Ключ задачи отличается от подтверждённого в обзоре комплекта")
    financial = set(minimum["financial_gap_ids"])
    gap_ids = financial | set(minimum["other_gap_ids"])
    items = [item for item in summary["requests_to_employee"]
             if item["id"] in gap_ids and digest((item["id"], item["basis_hash"])) not in covered]
    if not items:
        return None
    # Fingerprint the evidence, not the wording. A rewrite alone must not send the request again.
    evidence = sorted((item["id"], item["basis_hash"]) for item in items)
    fingerprint = digest(evidence)
    financial.intersection_update(item["id"] for item in items)
    marker = "<!-- borrower-scoring:" + fingerprint + " -->"
    lines = ["**Дозапрос по комплекту документов**", ""]
    if financial:
        lines.extend(["Финансовый комплект требует уточнения до итогового заключения.", ""])
    for index, item in enumerate(sorted(items, key=lambda item: (item["id"] not in financial, item["id"])), 1):
        label = "Финансовый анализ. " if item["id"] in financial else ""
        location, problem, action = (_plain(item[field]) for field in ("location", "problem", "action"))
        sentences = " ".join(value if value.endswith((".", "?", "!", "…")) else value + "."
                             for value in (problem, action))
        lines.append(f"{index}. {label}{location}. {sentences} "
                     f"Ответственный за действие — {_OWNERS[item['owner']]}.")
    body = "\n".join([*lines, "", marker])
    return fingerprint, marker, body, [digest(binding) for binding in evidence]


def _recipients(card, issue):
    if not isinstance(card, dict) or card.get("key") != issue:
        raise ValueError("Нужна карточка той же задачи из MCP Трекера")
    followers = card.get("followers")
    if not isinstance(followers, list):
        raise ValueError("Сначала подтвердите полный список наблюдателей в Трекере")
    return _users([card.get("createdBy"), *followers], logins=True)


def _observed_recipients(summonees, logins):
    if not isinstance(summonees, list):
        return set(), True
    # Tracker may return the same person twice, once as an ID and once with a login.
    known = {}
    if logins:
        for item in summonees:
            if isinstance(item, dict):
                ident, login = _identifier(item.get("id")), _user_identifier(item, logins=True)
                if ident and login:
                    known.setdefault(ident, set()).add(login)
    actual = set()
    for item in summonees:
        user = _user_identifier(item, logins=logins)
        if user is None and logins:
            ident = _identifier(item.get("id")) if isinstance(item, dict) else _identifier(item)
            aliases = known.get(ident, set())
            if len(aliases) == 1:
                user = next(iter(aliases))
        actual.add(user)
    unidentified = None in actual or any(len(aliases) != 1 for aliases in known.values())
    actual.discard(None)
    return actual, unidentified


def _verify(previous, event, issue, marker):
    comment = event.get("comment")
    comment_id = _identifier(comment.get("id")) if isinstance(comment, dict) else None
    if not comment_id or not isinstance(comment.get("text"), str) or marker not in comment["text"].splitlines():
        raise ValueError("Нужен прочитанный в этой задаче комментарий с ID и точной меткой дозапроса")
    if previous.get("comment_id", comment_id) != comment_id:
        raise ValueError("Для этой публикации уже сохранён другой ID комментария")
    if "text" in previous and comment["text"] != previous["text"]:
        raise ValueError("Прочитанный текст отличается от сохранённого дозапроса")
    recipients = previous.get("recipients") or _recipients(event.get("card"), issue)
    logins = previous.get("recipient_kind") == "login" or not previous.get("recipients")
    actual, unidentified = _observed_recipients(comment.get("summonees"), logins)
    missing = sorted(set(recipients) - actual)
    unexpected = sorted(actual - set(recipients))
    result = {**previous, "status": "published", "comment_id": comment_id, "recipients": recipients,
              "url": f"https://tracker.yandex.ru/{issue}#comment-{comment_id}"}
    if logins:
        result["recipient_kind"] = "login"
    differences = ("unconfirmed_recipients", "unexpected_recipients", "unidentified_recipients")
    for key in (*differences, "mismatch_acknowledged"):
        result.pop(key, None)
    if missing or unexpected or unidentified:
        result["status"] = "mentions_unconfirmed"
    if missing:
        result["unconfirmed_recipients"] = missing
    if unexpected:
        result["unexpected_recipients"] = unexpected
    if unidentified:
        result["unidentified_recipients"] = True
    same_mismatch = (previous.get("status") == result["status"] == "mentions_unconfirmed"
                     and previous.get("comment_id") == comment_id
                     and all(previous.get(key) == result.get(key) for key in differences))
    acknowledge = event.get("mismatch_acknowledged") is True
    if acknowledge and not same_mismatch:
        raise ValueError("Подтвердите расхождение по уже сохранённой квитанции")
    if same_mismatch and (acknowledge or previous.get("mismatch_acknowledged") is True):
        result["mismatch_acknowledged"] = True
    return result


def delivery(workflow, issue, event=None):
    issue = issue_key(issue)
    action = None
    if event is not None:
        if not isinstance(event, dict) or event.get("issue") != issue:
            raise ValueError("Передайте запись MCP именно по указанной задаче")
        action = event.get("action")
        if action not in ("reserve", "verify", "rejected") or not re.fullmatch(
                r"[0-9a-f]{64}", str(event.get("fingerprint", ""))):
            raise ValueError("Нужны действие и точный отпечаток дозапроса")
    with workflow._locked():
        state = workflow._load()
        deliveries = state.setdefault("tracker_follow_ups", {})
        if action in ("verify", "rejected"):
            fingerprint = event["fingerprint"]
            key = issue + ":" + fingerprint
            previous = deliveries.get(key)
            if not previous:
                raise ValueError("Не найден сохранённый дозапрос этой задачи")
            if action == "verify":
                record = _verify(previous, event, issue, "<!-- borrower-scoring:" + fingerprint + " -->")
            else:
                attempt = previous.get("attempt")
                matches = (event.get("attempt") == attempt and
                           (attempt is not None or event.get("absence_confirmed") is True))
                if previous["status"] != "pending" or not matches:
                    raise ValueError("Отказ должен относиться к текущей попытке")
                record = {"status": "draft", "issue": issue, "fingerprint": fingerprint,
                          "marker": "<!-- borrower-scoring:" + fingerprint + " -->"}
                if "text" in previous:
                    record["text"] = previous["text"]
        else:
            prefix = issue + ":"
            deliveries_for_issue = {k[len(prefix):]: v for k, v in deliveries.items() if k.startswith(prefix)}
            for fingerprint, pending in deliveries_for_issue.items():
                if (pending["status"] == "pending" or
                        pending["status"] == "mentions_unconfirmed" and not pending.get("mismatch_acknowledged")):
                    return {**pending, "issue": issue, "fingerprint": fingerprint,
                            "marker": "<!-- borrower-scoring:" + fingerprint + " -->"}
            summary = workflow._report(state)["follow_up"]
            prepared = prepare_comment(summary, issue)
            exact = deliveries_for_issue.get(prepared[0], {}) if prepared else {}
            if prepared and exact.get("status", "draft") == "draft":
                covered = {binding for row in deliveries_for_issue.values() if row.get("comment_id")
                           for binding in row.get("evidence", ())}
                if covered:
                    prepared = prepare_comment(summary, issue, covered)
            if prepared is None:
                if action == "reserve":
                    raise ValueError("Согласованный дозапрос уже не актуален")
                return {"status": "nothing_to_publish", "issue": issue}
            fingerprint, marker, body, evidence = prepared
            key = issue + ":" + fingerprint
            if action and event["fingerprint"] != fingerprint:
                raise ValueError("Состав дозапроса изменился после согласования")
            previous = deliveries.get(key)
            if previous and previous["status"] != "draft":
                status = "already_published" if previous["status"] == "published" else previous["status"]
                return {**previous, "status": status, "fingerprint": fingerprint, "marker": marker}
            record = {"status": "draft", "issue": issue, "text": body, "marker": marker,
                      "fingerprint": fingerprint, "evidence": evidence}
            legacy = {key: row["url"] for key, row in deliveries_for_issue.items()
                      if row.get("url") and not row.get("evidence")}
            if legacy:
                record["legacy_receipts"] = legacy
            if action == "reserve":
                if legacy and event.get("legacy_reconciled") != sorted(legacy):
                    raise ValueError("Сначала сверьте дозапрос с прежними квитанциями без состава позиций")
                recipients = _recipients(event.get("card"), issue)
                if event.get("text") != body or _users(event.get("recipients"), logins=True) != recipients:
                    raise ValueError("Текст и получатели должны совпадать с согласованным дозапросом")
                record.update(status="pending", recipients=recipients, recipient_kind="login", attempt=uuid4().hex)
        if record != deliveries.get(key):
            deliveries[key] = record
            workflow._save(state)
        return {**record, "status": "reserved"} if action == "reserve" else record
