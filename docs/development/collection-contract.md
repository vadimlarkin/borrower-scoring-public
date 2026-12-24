> Дополнение 0.3.0 от 17.11.2026: новые CLI-планы получают `output_format: "json"`. Экспорт сохраняет collection-*.json, ручные подтверждения принимаются через import-results. Описанный ниже Excel round-trip поддерживает прежние запуски и явный output_format=xlsx. Порядок и проверки источников сохраняются. Финальный документ создаётся единым PDF-генератором по решению ADR-0003.

# Контракт модулей сборщика v1

Основание: docs/requirements/automated-collection-spec.md, подтверждённая пользователем 03.11.2026. Python 3.11+, стандартная библиотека для workflow и OOXML. Headless-транспорт использует Node/Playwright, обнаруженный локально; зависимости автоматически не устанавливаются. Имена и протокол ниже закреплены для параллельных реализаций.

## Согласованные интерфейсы проверки

Публичный workflow/CLI, Excel round-trip и интерфейс получения источника проверяют принятые пользователем сценарии Q23 и таблицу приёмки. Внешние источники можно заменять управляемым адаптером в тесте; реальную файловую систему и сохранённое состояние использовать настоящие во временной папке. Тесты пишутся небольшими вертикальными проходами.

## Структура

- src/borrower_scoring/catalog.py: маршруты всех 25 шагов, владелец интегратор.
- src/borrower_scoring/workflow.py, cli.py, __main__.py.
- src/borrower_scoring/workbook.py. Независим от workflow.
- src/borrower_scoring/sources/. Независим от workflow/workbook.
- tests/test_workflow.py, test_cli.py, test_workbook.py, test_sources.py. tests не обязан быть Python-пакетом.
- README, проектный навык, пример плана, интеграционные тесты и CI: интегратор.

## План и состояние

План это JSON-объект:

```
{schema_version: 1, deal_id: string, project_dir: absolute_path,
 mode: "financial"|"property"|"borrower"|"full",
 template: absolute_path_or_null, participants: [participant],
 limits: {timeout_seconds: 45, max_pages: 1000}, confirmed: false}
```

В [примере плана полного отчёта](../../examples/full-report-plan.json) указан `"mode": "full"`. При отсутствии `mode` проверка минимума применяет маршрут проверки лиц `borrower`. Для полного отчёта передай позиции `collateral` и `title` в обзоре `minimum.checks`. [Учебный минимум](../../examples/full-report-minimum.json) содержит все позиции полного режима и подходит для локального вызова `review-materials`.

participant:

```
{id: stable_string, kind: "legal"|"person"|"ip", name: string,
 inn: optional_string, ogrn: optional_string, ogrnip: optional_string,
 birth_date: optional_ISO_date, roles: [string], previous_names: [string],
 regions: [string], courts: [url], urls: [url], phones: [string],
 source_refs: [string], applicability: {
 criminal_record: "yes"|"no"|"unknown", business: "yes"|"no"|"unknown",
 extra_report: "yes"|"no"|"unknown"},
 applicability_reasons: {key: string}}
```

План подтверждается явным действием и сохраняется с хешем. Изменённый план требует нового подтверждения. Нельзя делать сетевые запросы для неподтверждённого плана. Новые лица/суды/регионы не добавляются адаптером самовольно. В разборе карточки помогает навык, который создаёт структурированный проект плана по предоставленным материалам и показывает его сотруднику.

catalog.checks_for(participant) -> list[dict]:

```
{person_id, step: int, key: string, label: string, source_url: string,
 applicability: "yes"|"no"|"unknown", applicability_reason: string}
```

state:

```
{schema_version: 1, run_id, plan, tasks: {task_id: task},
 workbook_manifest: manifest_or_null, ...}
```

task_id = person_id + ":" + step. task содержит все поля проверки из каталога плюс status (pending|blocked|complete|not_applicable), result (объект результата или null), manual (объект ручного результата или null), conflicts (список). Модуль workflow может добавлять поля и историю, но workbook читает именно указанные.

## Результат источника

sources.collect(participant, check, *, evidence_dir: Path, config: dict|None = None) -> dict. Может выбросить обычное исключение транспорта; workflow обязан сохранить ошибку и продолжить независимое. Никаких скрытых запросов при импорте модуля.

```
{status: "ok"|"no_data"|"partial"|"blocked"|"error"|"unimplemented"|"manual_required",
 reason_code: optional_string, summary: string,
 identity: "confirmed"|"candidate"|"unknown",
 coverage: {complete: bool, query: dict, scope: dict, pages: int},
 observed_at: ISO_datetime, document_date: optional_ISO_date,
 records: [dict], evidence: [{path: absolute_path, sha256: string, url: string}],
 issues: [string], proposals: [{kind: "person"|"court"|"region", data: dict, source: string}]}
```

Отсутствие сведений допустимо только для завершённого запроса с сохранённым подтверждением, полным coverage и без ошибок. Успешная выдача с неоднозначной принадлежностью не закрывает проверку. Ошибка и неподдерживаемый сценарий не имитируют отрицательную выдачу. evidence_dir выделяет workflow внутри папки сделки. Пароли, cookies, заголовки авторизации и сессии в evidence не попадают. Локальные файлы проверяются по SHA-256 перед приёмом.

sources.capabilities() -> list[dict]: key, implementation (automatic|manual|unimplemented), verification (live_verified|not_verified|manual), notes. Это состояние реализации, не результат конкретного запроса. Источник нельзя объявить live_verified по одним искусственным тестам. Дополнительные функции setup/status допустимы, интерфейс согласовать сообщением интегратору.

## Excel

workbook.export_workbook(template: str|Path|None, destination: str|Path, state: dict) -> manifest. При template=None создаётся чистая книга с маршрутами каталога. При переданном образце сохраняются подписи и оформление маршрута, но исключаются чужие данные, D/E и устаревший hyperlink display. Существующий destination не перезаписывается.

manifest:

```
{workbook: absolute_path, sha256: string,
 sheets: [{person_id, sheet, kind, rows: {"1": 7, ...}}],
 baseline: {task_id: {result: string, question: string}}}
```

Используется state.plan.participants и state.tasks. Новый лист заполняется по participant.id, а не только по ФИО/имени листа. Шапка содержит текущее лицо и ИНН; для человека также выбранный статус ИП. D содержит result.summary/manual.summary, ссылку/перечень подтверждений и даты. E содержит вопрос, конфликт или ручной остаток. Один лист на лицо, B/C соответствуют маршруту; без условных результатов. У неполных шагов невозможна видимость подтверждённой отрицательной проверки.

workbook.read_manual_updates(workbook: str|Path, manifest: dict) -> list[dict]. Валидирует соответствие лиц/шапки, ожидаемые листы/шаги/структуру, не принимает произвольную подмену идентичности; возвращает только изменённые D/E. Недостоверная структура даёт ValueError с конкретной причиной. Без внешней сети.

Ручное дополнение пишется в D, E сохраняет пояснение. Для понятного чтения служебных данных используются отдельные строки:

```
Результат: ...
Дата поиска: 2026-11-03
Запрос: ИНН ...; регион ...
Принадлежность: подтверждена
Файлы: относительный/путь.pdf; другой.png
```

Результат read_manual_updates:

```
[{task_id, summary, question, observed_at: string_or_null,
 query: dict, identity: "confirmed"|"unknown", evidence_paths: [string], issues: [string]}]
```

Отсутствующие дата/запрос/файл/подтверждение принадлежности не означают закрытие шага. Пути разрешаются workflow относительно папки лица или папки сделки с проверкой принадлежности, существования и хеша. Модуль workbook не копирует сторонние файлы и не закрывает шаги сам.

## Workflow и CLI

Обязательные операции CLI: capabilities, plan, confirm, run/resume, status, import-manual, refresh, resolve, attest, export. Все операции работают с явной папкой запуска; проектные данные и секреты вне Git. CLI печатает короткий JSON с путями, полные результаты в файлах. Человеческую работу с JSON и командами берёт на себя проектный навык.

run/resume сначала принимает ручные изменения текущей книги, затем выполняет незавершённые автоматические шаги. Не перетирает действующие ручные изменения. refresh явно выбранных шагов сохраняет прошлые версии и создаёт конфликт при расхождении с ручным подтверждением. attest подтверждает актуальность конкретной версии/набора результатов, любое изменение её отменяет. resolve требует пояснения и сохраняет прежнее противоречие в истории.

Для реальной завершённости нужны полный применимый план, подтверждения, разрешённая принадлежность, отсутствие открытых противоречий и действующая отметка актуальности. Положительный подтверждённый риск не блокирует готовность сам по себе. Неприменимость требует основания.

## Граф работ

При изменениях проверяются сквозные сценарии и проходят независимое ревью.
