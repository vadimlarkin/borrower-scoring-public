"""Required document groups in an evidence-bound review."""

from datetime import date
import re

CREDIT_POLICY = "okb-1"

_REQUIREMENTS = {
    "deal": "Карточка займа, анкета, оффер или зафиксированные условия его подготовки",
    "identity": "Документы и идентификаторы проверяемых лиц",
    "role_documents": "Документы по ролям проверяемых лиц",
    "collateral": "Выписка ЕГРН и исходные материалы для оценки каждого объекта",
    "title": "Расширенная выписка ЕГРН с подписью и документ-основание права",
    "project": "Документы по назначению займа и источнику погашения",
    "credit_consents": "Согласия на получение кредитных отчётов",
    "credit_reports": "Актуальный отчёт ОКБ по заёмщику",
    "bank_statements": "Выписки по всем расчётным счетам",
    "bank_accounts": "Справка ФНС обо всех счетах",
    "tax_documents": "Последняя декларация и актуальная справка ФНС о задолженности",
    "accounting_statements": "Бухгалтерская отчётность",
    "ledger": "ОСВ и расшифровки",
    "credit_contracts": "Пояснения и документы по кредитам и займам",
}
_FINANCIAL = ("credit_consents", "credit_reports", "bank_statements", "bank_accounts", "tax_documents",
              "accounting_statements", "ledger", "credit_contracts")
_PEOPLE = ("identity", "role_documents")
_BY_MODE = {
    "financial": ("deal", "identity", *_FINANCIAL),
    "borrower": ("deal", *_PEOPLE),
    "property": ("deal", "collateral"),
    "full": ("deal", *_PEOPLE, "collateral", "title", "project", *_FINANCIAL),
}
_CONDITIONAL = {"role_documents", "project", "credit_consents", "accounting_statements", "ledger", "credit_contracts"}
_GAP_STATUSES = {"missing", "partial", "unusable", "unknown_applicability"}


def issue_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", value):
        raise ValueError("Нужен точный ключ задачи Яндекс Трекера, например DEMO-123")
    return value


def prepare_minimum(raw, mode, hashes, gaps, reviewed_at, borrower_inns):
    if not isinstance(raw, dict) or set(raw) != {"tracker_issue", "checks"}:
        raise ValueError("Минимум документов требует tracker_issue и checks")
    issue = raw["tracker_issue"]
    if issue is not None:
        issue_key(issue)
    if not isinstance(raw["checks"], list):
        raise ValueError("checks должен быть списком")
    expected = set(_BY_MODE[mode])
    known_gaps = {gap["id"]: gap for gap in gaps}
    checks = []
    seen = set()
    for item in raw["checks"]:
        fields = {"requirement", "subject", "status", "reason", "basis", "gap_ids"}
        if not isinstance(item, dict) or not fields <= set(item) <= fields | {"okb"}:
            raise ValueError("Неверные поля записи проверки минимума")
        key, subject, status, reason = (item[field] for field in ("requirement", "subject", "status", "reason"))
        if not all(isinstance(value, str) and value.strip() for value in (key, subject, status, reason)):
            raise ValueError("Требование, предмет, статус и основание должны быть заполнены")
        identity = (key, "" if key == "credit_reports" else " ".join(subject.casefold().split()))
        if key not in expected or identity in seen:
            raise ValueError(f"Лишняя или повторная позиция минимума: {key} / {subject}")
        seen.add(identity)
        basis, gap_ids = item["basis"], item["gap_ids"]
        if not _references(basis, hashes) or not _references(gap_ids, known_gaps):
            raise ValueError("Позиция минимума должна ссылаться на прочитанные SHA-256 и существующие пробелы")
        if "okb" in item and (key != "credit_reports" or status != "received"):
            raise ValueError("Сведения о принятом ОКБ указывают только для полученного отчёта")
        if status == "received":
            if not basis or gap_ids:
                raise ValueError("Полученная позиция требует подтверждений и не может ссылаться на пробел")
            if key == "credit_reports":
                check_okb(item.get("okb"), reviewed_at, borrower_inns)
        elif status == "not_applicable":
            if key not in _CONDITIONAL or gap_ids:
                raise ValueError(f"Позицию минимума нельзя исключить: {key}")
        elif status not in _GAP_STATUSES or not gap_ids:
            raise ValueError(f"Позиция с недостатком данных требует конкретного пробела: {key}")
        if status in {"partial", "unusable"} and not basis:
            raise ValueError("Для неполного или непригодного документа укажите прочитанный источник")
        for gap_id in gap_ids:
            gap = known_gaps[gap_id]
            if gap["kind"] not in {"document", "identifier", "financial_bki", "source"}:
                raise ValueError("Пробел минимума должен относиться к документу или идентификации")
            if key == "credit_reports" and (gap["owner"] not in {"agent", "employee"} or gap["kind"] != "financial_bki"):
                raise ValueError("Отчёт ОКБ получает ВБетон. Согласие учитывайте отдельно.")
        checks.append({**item, "label": _REQUIREMENTS[key], "basis": sorted(basis), "gap_ids": sorted(gap_ids)})
    omitted = expected - {key for key, _ in seen}
    if omitted:
        raise ValueError("Пропущены позиции минимума: " + ", ".join(sorted(omitted)))
    result = {"tracker_issue": issue, "checks": checks}
    if "credit_reports" in expected:
        result["credit_policy"] = CREDIT_POLICY
    return result


def check_okb(report, reviewed_at, borrower_inns):
    fields = {"bureau", "subject_inn", "issued_on", "assessed_on", "status"}
    if not isinstance(report, dict) or set(report) != fields or report["bureau"] != "ОКБ":
        raise ValueError("Для статуса received подтвердите отчёт ОКБ в поле okb")
    inn = report["subject_inn"]
    if not isinstance(inn, str) or not re.fullmatch(r"[0-9]{10}|[0-9]{12}", inn) or (
            borrower_inns and inn not in borrower_inns):
        raise ValueError("ИНН в отчёте ОКБ должен совпадать с ИНН заёмщика")
    if report["status"] not in ("history", "no_history"):
        raise ValueError("Зафиксируйте содержание отчёта ОКБ как history или no_history")
    issued = _iso_day(report["issued_on"])
    assessed = _iso_day(report["assessed_on"])
    if not 0 <= (assessed - issued).days <= 30 or assessed > date.fromisoformat(reviewed_at[:10]):
        raise ValueError("Проверьте актуальность отчёта ОКБ на дату финансового анализа")


def _iso_day(value):
    if isinstance(value, str):
        try:
            day = date.fromisoformat(value)
            if day.isoformat() == value:
                return day
        except ValueError:
            pass
    raise ValueError("Для отчёта ОКБ укажите даты в формате YYYY-MM-DD")


def _references(values, known):
    return isinstance(values, list) and all(isinstance(v, str) and v in known for v in values) and len(set(values)) == len(values)


def summarize_minimum(minimum):
    if minimum is None:
        return None
    financial_gaps = []
    other_gaps = []
    for item in minimum["checks"]:
        if item["requirement"] in _FINANCIAL:
            financial_gaps.extend(item["gap_ids"])
        else:
            other_gaps.extend(item["gap_ids"])
    return {**minimum, "financial_gap_ids": sorted(set(financial_gaps)),
            "other_gap_ids": sorted(set(other_gaps))}
