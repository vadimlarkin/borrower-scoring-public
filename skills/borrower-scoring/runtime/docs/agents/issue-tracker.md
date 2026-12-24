# Задачи в GitHub

Задачи и спецификации ведутся в https://github.com/vadimlarkin/borrower-scoring-public/issues.

Перед первой записью за сессию проверь цель командой `gh repo view --json nameWithOwner`. Она должна вернуть `vadimlarkin/borrower-scoring-public`. Выполняй команды из рабочей Git-копии проекта или указывай `--repo vadimlarkin/borrower-scoring-public`.

## Операции

- Создать задачу или опубликовать спецификацию: `gh issue create --title "..." --body-file <file>`.
- Прочитать задачу: `gh issue view <number> --json number,title,body,labels,comments`.
- Перечислить открытые задачи: `gh issue list --state open --json number,title,body,labels`.
- Добавить или снять метку: `gh issue edit <number> --add-label "..."` или `--remove-label "..."`.
- Добавить комментарий: `gh issue comment <number> --body-file <file>`.
- Завершить задачу: сначала добавить комментарий с результатом и проверкой, затем выполнить `gh issue close <number>`.

Для многострочного текста используй UTF-8 файл с настоящими переводами строк и `--body-file`. Соответствие статусов меткам задано в `triage-labels.md`.

## Связи задач

Связывай родительские и дочерние задачи, а также блокирующие зависимости штатными средствами GitHub. Если нужная связь недоступна, добавь в начало дочерней задачи `Part of #<parent>` или `Blocked by: #<number>` и ссылку на неё в родительской задаче. Задача готова к выполнению, когда закрыты все блокирующие задачи.

Для `wayfinder` карта является отдельной задачей с меткой `wayfinder:map`, дочерние задачи получают метки `wayfinder:research`, `wayfinder:prototype`, `wayfinder:grilling` или `wayfinder:task`. Эти метки создаются при использовании этого процесса. Перед выполнением назначь задачу на исполнителя; при завершении добавь результат в комментарий, закрой задачу и обнови решения в карте.

## Pull requests as a triage surface

**PRs as a request surface: no.**
