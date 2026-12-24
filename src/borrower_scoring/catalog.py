"""Маршруты выбранного чек-листа. Условия неизвестной применимости явные."""

ROUTES = {'legal': [('focus', 'Контур.Фокус: общий отчёт, прежние названия и товарные знаки', 'https://focus.kontur.ru/'), ('egrul', 'ЕГРЮЛ и полномочия', 'https://egrul.nalog.ru/'), ('rfm', 'Росфинмониторинг', 'https://www.fedsfm.ru/documents/terr-list'), ('fedresurs', 'Федресурс: банкротство и существенные факты', 'https://fedresurs.ru/'), ('kad', 'КАД: арбитражные дела', 'https://kad.arbitr.ru/Kad'), ('courts', 'Суды общей юрисдикции', 'https://sudrf.ru/'), ('fssp', 'ФССП: исполнительные производства', 'https://fssp.gov.ru/iss/ip/'), ('suspensions', 'Приостановления операций по счетам', 'https://focus.kontur.ru/'), ('website', 'Сайт, реквизиты и проекты', ''), ('maps', 'Карты и объявления', 'https://yandex.ru/maps/'), ('web', 'Телефоны, отзывы и соцсети', '')], 'person': [('identity', 'Личность, паспорт и документы по роли', ''), ('criminal_record', 'Справка МВД о судимости', ''), ('focus', 'Контур.Фокус: связи с другими лицами', 'https://focus.kontur.ru/'), ('egrip', 'ЕГРИП и статус, только для ИП', 'https://egrul.nalog.ru/'), ('disqualified', 'ФНС: реестр дисквалифицированных лиц', 'https://service.nalog.ru/disqualified.do'), ('rfm', 'Росфинмониторинг', 'https://www.fedsfm.ru/documents/terr-list'), ('fedresurs', 'Федресурс: банкротство и существенные сообщения', 'https://fedresurs.ru/'), ('kad', 'КАД: арбитражные дела', 'https://kad.arbitr.ru/Kad'), ('courts', 'Суды общей юрисдикции', 'https://sudrf.ru/'), ('fssp', 'ФССП: исполнительные производства', 'https://fssp.gov.ru/iss/ip/'), ('suspensions', 'Приостановления по счетам, только для ИП', 'https://focus.kontur.ru/'), ('website', 'Сайт, реквизиты и проекты бизнеса', ''), ('web', 'Карты, объявления, телефоны, отзывы и соцсети', 'https://yandex.ru/maps/'), ('extra_report', 'Дополнительный отчёт по внутреннему порядку', '')]}

def checks_for(participant: dict) -> list[dict]:
    kind = participant["kind"]
    if kind not in {"legal", "person", "ip"}:
        raise ValueError("Неизвестный тип проверяемого лица")
    checks = []
    for step, (key, label, url) in enumerate(ROUTES["legal" if kind == "legal" else "person"], 1):
        applicable, reason = "yes", ""
        if kind == "person" and key in {"egrip", "suspensions"}:
            applicable, reason = "no", "Для человека без статуса ИП неприменимо"
        condition = key if key in {"criminal_record", "extra_report"} else ("business" if key == "website" and kind != "legal" else None)
        if condition:
            applicable = participant.get("applicability", {}).get(condition, "unknown")
            if applicable not in {"yes", "no", "unknown"}:
                raise ValueError("Неизвестное значение применимости: " + condition)
            reason = participant.get("applicability_reasons", {}).get(condition, "")
            if applicable == "no" and not reason:
                applicable, reason = "unknown", "Не указано основание неприменимости"
        checks.append({"person_id": participant["id"], "step": step, "key": key, "label": label,
                       "source_url": url, "applicability": applicable, "applicability_reason": reason})
    return checks
