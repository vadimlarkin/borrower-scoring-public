"""Persistent local collection workflow. External collection is an injected boundary."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import uuid

from .catalog import checks_for
from .workbook import question_details
from .plan_context import participant_context
from .url_safety import contains_url_credentials


class WorkflowError(ValueError):
    """A requested operation cannot safely change this run."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _plan_hash(plan):
    content = deepcopy(plan)
    content.pop("confirmed", None)
    return _digest(content)


class Workflow:
    def __init__(self, run_dir, collector=None):
        self.run_dir = Path(run_dir).expanduser().resolve()
        self.state_path = self.run_dir / "state.json"
        self.collector = collector

    @contextmanager
    def _locked(self):
        if any((parent / ".git").exists() for parent in (self.run_dir, *self.run_dir.parents)):
            raise WorkflowError("Папка запуска с данными проверки должна находиться вне Git")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with (self.run_dir / ".operation.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise WorkflowError("В этой папке уже выполняется операция") from exc
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _load(self):
        if not self.state_path.exists():
            raise WorkflowError("План запуска ещё не создан")
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _save(self, state):
        state["updated_at"] = _now()
        temporary = self.run_dir / (".state-" + uuid.uuid4().hex + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                json.dump(state, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.state_path)
        finally:
            temporary.unlink(missing_ok=True)
        self._write_report(self._report(state))

    def _write_report(self, report):
        temporary = self.run_dir / (".report-" + uuid.uuid4().hex + ".tmp")
        try:
            temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.run_dir / "report.json")
        finally:
            temporary.unlink(missing_ok=True)

    def _invalidate(self, state):
        if state.get("attestation"):
            state.setdefault("attestation_history", []).append(state["attestation"])
            state["attestation"] = None

    def fetch_documents(self, source=None, client=None, *, mcp_input=None):
        """Acquire a selected shared-disk scope before drafting or resuming a plan."""
        from .documents import DocumentError, DocumentStore, McpSnapshot
        store = DocumentStore(self.run_dir)
        after = client
        if client is None:
            try:
                client, after = McpSnapshot.load_pair(mcp_input)
            except DocumentError as error:
                return {"status": "invalid_input", "complete": False, "empty": False,
                        "manifest_path": str(store.path), "errors": [{"code": error.code}]}
        with self._locked():
            try:
                return store.sync(source, client, after=after)
            finally:
                if self.state_path.exists():
                    state = self._load()
                    documents = store.summary()
                    if documents and state["plan"].get("documents_revision") != documents["revision"]:
                        self._invalidate(state)
                    self._save(state)

    def _documents(self):
        from .documents import DocumentStore
        return DocumentStore(self.run_dir).summary()

    def _require_documents(self, state=None):
        documents = self._documents()
        if documents and not documents["complete"]:
            raise WorkflowError("Исходники с Диска получены не полностью; продолжите fetch-documents")
        revision = documents["revision"] if documents else None
        if state and state["plan"].get("documents_revision") != revision:
            raise WorkflowError("Комплект исходников изменён; прочитайте материалы и подтвердите новый план")
        return documents

    def _require_confirmed(self, state):
        if state.get("report_only"):
            raise WorkflowError("Запуск предназначен для материалов отчёта; сбор требует отдельного подтверждённого плана")
        self._require_documents(state)
        if not state["plan"].get("confirmed") or state.get("confirmed_hash") != _plan_hash(state["plan"]):
            raise WorkflowError("План изменён или не подтверждён; требуется подтверждение хеша")

    def create_plan(self, plan):
        """Store a draft without accessing sources. Return the reviewable plan hash."""
        with self._locked():
            documents = self._require_documents()
            draft = deepcopy(plan)
            draft.pop("documents_revision", None)
            draft.setdefault("output_format", "json")
            if draft["output_format"] not in {"json", "xlsx"}:
                raise WorkflowError("output_format должен быть json либо xlsx для прежнего запуска")
            if documents:
                draft["documents_revision"] = documents["revision"]
            if draft.get("schema_version") != 1 or not draft.get("deal_id"):
                raise WorkflowError("Нужны schema_version=1 и deal_id")
            project = Path(draft.get("project_dir", ""))
            if not project.is_absolute():
                raise WorkflowError("project_dir должен быть абсолютным путём")
            if not self.run_dir.is_relative_to(project.resolve()):
                raise WorkflowError("Папка запуска должна находиться в папке сделки")
            if draft.get("template") is not None and not Path(draft["template"]).is_absolute():
                raise WorkflowError("template должен быть абсолютным путём")
            if not draft.get("participants"):
                raise WorkflowError("План не содержит проверяемых лиц")
            seen, identities, tasks = set(), set(), {}
            for participant in draft["participants"]:
                person_id = participant.get("id", "")
                if not re.fullmatch(r"[A-Za-z0-9_-]+", person_id) or person_id in seen:
                    raise WorkflowError("Идентификаторы лиц должны быть уникальными и безопасными для пути")
                if not participant.get("name") or not participant.get("roles"):
                    raise WorkflowError("У лица должны быть имя и роли")
                for field in ("urls", "courts", "source_refs"):
                    if any(contains_url_credentials(value) for value in participant.get(field, [])):
                        raise WorkflowError("URL в плане содержит данные доступа. Укажите публичный URL или локальный документ")
                kind = "legal" if participant.get("kind") == "legal" else "person"
                identity_keys = {(kind, field, str(participant[field]).strip())
                                 for field in ("inn", "ogrn", "ogrnip")
                                 if participant.get(field) and str(participant[field]).strip()}
                if identities & identity_keys:
                    raise WorkflowError("Одно лицо указано несколько раз; объедините его роли в плане")
                identities.update(identity_keys)
                seen.add(person_id)
                participant["roles"] = list(dict.fromkeys(participant["roles"]))
                for check in checks_for(participant):
                    status = "not_applicable" if check["applicability"] == "no" else "pending"
                    tasks[f'{person_id}:{check["step"]}'] = {**check, "status": status,
                        "result": None, "manual": None, "conflicts": [], "history": [], "issues": []}
            limits = draft.setdefault("limits", {"timeout_seconds": 45, "max_pages": 1000})
            if any(not isinstance(limits.get(key), (int, float)) or limits[key] <= 0
                   for key in ("timeout_seconds", "max_pages")):
                raise WorkflowError("Лимиты времени и страниц должны быть положительными")
            draft["confirmed"] = False
            previous = None
            if self.state_path.exists():
                previous = self._load()
                if previous.get("workbook_manifest"):
                    self._import_manual(previous)
                if previous["plan_hash"] == _plan_hash(draft):
                    return self._report(previous)
                archive = self.run_dir / "history"
                archive.mkdir(exist_ok=True)
                (archive / (uuid.uuid4().hex + ".json")).write_text(
                    json.dumps(previous, ensure_ascii=False, indent=2), encoding="utf-8")
                old_participants = {p["id"]: p for p in previous["plan"]["participants"]}
                same_context = all(previous["plan"].get(key) == draft.get(key)
                                   for key in ("deal_id", "project_dir", "limits"))
                for participant in draft["participants"]:
                    if same_context and participant_context(old_participants.get(participant["id"])) == participant_context(participant):
                        for key in tasks:
                            if tasks[key]["person_id"] == participant["id"] and key in previous["tasks"]:
                                tasks[key] = deepcopy(previous["tasks"][key])
            state = {"schema_version": 1, "run_id": self.run_dir.name, "plan": draft,
                     "plan_hash": _plan_hash(draft), "tasks": tasks, "workbook_manifest": None,
                     "attestation": None, "created_at": _now()}
            if previous:
                self._invalidate(previous)
                if all(previous["plan"].get(k) == draft.get(k) for k in ("deal_id", "project_dir")):
                    for field in ("request_reviews", "request_decisions"):
                        state[field] = deepcopy(previous.get(field, []))
                    state["tracker_follow_ups"] = deepcopy(previous.get("tracker_follow_ups", {}))
                state["attestation_history"] = deepcopy(previous.get("attestation_history", []))
                state["workbook_history"] = deepcopy(previous.get("workbook_history", []))
                if previous.get("workbook_manifest"):
                    def without_documents(value):
                        return {key: value[key] for key in value if key not in {"documents_revision", "confirmed"}}
                    if without_documents(previous["plan"]) == without_documents(draft):
                        # Reviewing a new document revision must retain the issued book contract.
                        for field in ("workbook_manifest", "workbook_accepted_sha256", "workbook_manual_baseline",
                                      "workbook_imports", "last_manual_import"):
                            if field in previous:
                                state[field] = deepcopy(previous[field])
                    else:
                        state["workbook_history"].append(deepcopy(previous["workbook_manifest"]))
            self._save(state)
            return self._report(state)

    def confirm(self, plan_hash):
        with self._locked():
            state = self._load()
            self._require_documents(state)
            if plan_hash != _plan_hash(state["plan"]):
                raise WorkflowError("Хеш подтверждения не соответствует плану")
            state["plan"]["confirmed"] = True
            state["confirmed_hash"] = plan_hash
            state["confirmed_at"] = _now()
            self._save(state)
            return self._report(state)

    def _report(self, state):
        report = deepcopy(state)
        for task in report["tasks"].values():
            self._update_task(report, task)
        report["state_path"] = str(self.state_path)
        report["report_path"] = str(self.run_dir / "report.json")
        attestation = state.get("attestation")
        manifest = state.get("workbook_manifest")
        book = Path(manifest["workbook"]) if manifest else None
        report["unimported_workbook_changes"] = bool(book and (not book.is_file() or
            hashlib.sha256(book.read_bytes()).hexdigest() != state.get("workbook_accepted_sha256", manifest["sha256"])))
        documents = self._documents()
        report["documents"] = documents
        report["documents_review_required"] = state["plan"].get("documents_revision") != (
            documents["revision"] if documents else None)
        report["ready"] = bool((not documents or documents["complete"])
                               and not report["documents_review_required"]
                               and attestation and attestation["data_hash"] == self._data_hash(state)
                               and state["plan"].get("confirmed")
                               and state.get("confirmed_hash") == _plan_hash(state["plan"])
                               and not report["unimported_workbook_changes"]
                               and all(t["status"] in {"complete", "not_applicable"}
                                       and not t["conflicts"] for t in report["tasks"].values()))
        report["manual_remainder"] = [
            {"task_id": task_id, "person_id": task["person_id"], "step": task["step"],
             "source_url": task["source_url"], "reason": task.get("issues", []),
             "parameters": next((p for p in state["plan"]["participants"] if p["id"] == task["person_id"]), {}),
             "missing_result": task["label"]}
            for task_id, task in report["tasks"].items()
            if task["status"] not in {"complete", "not_applicable"} or task["conflicts"]]
        from .request_review import summarize
        report["follow_up"] = summarize(report)
        return report

    def review_materials(self, raw):
        """Record actual reading and a consolidated remainder without changing facts."""
        from .request_review import minimum_scope, prepare_review
        with self._locked():
            if self.state_path.exists():
                state = self._load()
                if raw.get("context"):
                    raise WorkflowError("Текущий запуск уже имеет контекст; не заменяйте его через обзор")
            else:
                context = raw.get("context", {})
                if not isinstance(context, dict) or set(context) != {"deal_id", "project_dir", "mode"}:
                    raise WorkflowError("Для нового запуска отчёта нужны context.deal_id/project_dir/mode")
                if context["mode"] not in {"financial", "property", "borrower", "full"} or not isinstance(context["deal_id"],str) or not context["deal_id"].strip():
                    raise WorkflowError("Неверный контекст отчёта")
                project = Path(context["project_dir"]).expanduser()
                if not project.is_absolute() or not self.run_dir.is_relative_to(project.resolve()):
                    raise WorkflowError("Запуск должен находиться внутри абсолютной папки сделки")
                plan = {"schema_version":1, "deal_id":context["deal_id"], "project_dir":str(project.resolve()),
                        "mode":context["mode"], "participants":[], "confirmed":False, "output_format":"json"}
                state = {"schema_version":1, "run_id":self.run_dir.name, "plan":plan, "plan_hash":_plan_hash(plan),
                         "tasks":{}, "attestation":None, "workbook_manifest":None, "report_only":True, "created_at":_now()}
            project = Path(state["plan"]["project_dir"]).resolve()
            review, contents = prepare_review(raw, project, state["tasks"], state["plan"].get("mode", "borrower"),
                                              state["plan"]["participants"])
            if "minimum" in review:
                review["minimum_scope"] = minimum_scope(state["plan"])
            review["documents_revision"] = (self._documents() or {}).get("revision")
            known_people={p["id"] for p in state["plan"]["participants"]}
            if any(set(g.get("person_ids", []))-known_people for g in review["gaps"]):
                raise WorkflowError("person_ids пробела должны ссылаться на участников текущего плана")
            snapshots = self.run_dir / "reviewed-materials"
            if snapshots.is_symlink() or (snapshots.exists() and not snapshots.is_dir()):
                raise WorkflowError("Управляемая папка reviewed-materials не может быть символической ссылкой или файлом")
            if not snapshots.resolve().is_relative_to(self.run_dir) or not snapshots.resolve().is_relative_to(project):
                raise WorkflowError("Снимки материалов должны находиться внутри запуска и папки сделки")
            # Validate all targets before writing any private bytes.
            targets=[]
            for name, sha, content in contents:
                target=snapshots / (sha + "-" + name)
                if target.is_symlink() or not target.resolve().is_relative_to(snapshots.resolve()):
                    raise WorkflowError("Снимок прочитанного документа не может быть символической ссылкой или выходить из папки снимков")
                if target.exists() and (not target.is_file() or target.read_bytes()!=content):
                    raise WorkflowError("Снимок прочитанного документа повреждён")
                targets.append(target)
            snapshots.mkdir(exist_ok=True)
            for document, (_, _, content), target in zip(review["documents"], contents, targets):
                if not target.exists():
                    with target.open("xb") as stream:stream.write(content)
                document["snapshot"] = str(target)
            state.setdefault("request_reviews", []).append(review)
            self._save(state)
            return self._report(state)

    def record_decision(self, raw):
        """Bind an explicitly supplied user decision to exact unresolved bases."""
        from .request_review import prepare_decision
        with self._locked():
            state = self._load()
            summary = self._report(state)["follow_up"]
            decision = prepare_decision(raw, summary)
            if any(d["id"] == decision["id"] for d in state.get("request_decisions", [])):
                raise WorkflowError("Идентификатор решения уже сохранён; история не перезаписывается")
            state.setdefault("request_decisions", []).append(decision)
            self._save(state)
            return self._report(state)

    def status(self):
        with self._locked():
            report = self._report(self._load())
            self._write_report(report)
            return report

    def _result_issues(self, result, *, root):
        issues = list(result.get("issues", []))
        if result.get("status") not in {"ok", "no_data"}:
            issues.append(result.get("reason_code") or result.get("status") or "missing_status")
        if not str(result.get("summary", "")).strip():
            issues.append("missing_summary")
        if result.get("identity") != "confirmed":
            issues.append("identity_unconfirmed")
        if result.get("origin") == "manual":
            if question_details(result.get("question", ""))["question_status"] == "open":
                issues.append("Открыт вопрос в E: добавьте последнюю строку «Итог:» с пояснением решения")
            if not result.get("query"):
                issues.append("missing_query")
        else:
            coverage = result.get("coverage", {})
            if coverage.get("complete") is not True:
                issues.append("incomplete_coverage")
            if not coverage.get("query"):
                issues.append("missing_query")
            if not coverage.get("scope"):
                issues.append("missing_scope")
            if not isinstance(coverage.get("pages"), int) or coverage["pages"] < 1:
                issues.append("missing_pages")
        try:
            datetime.fromisoformat(result.get("observed_at") or "")
        except (ValueError, TypeError):
            issues.append("missing_or_invalid_observed_at")
        evidence = result.get("evidence", [])
        if not evidence:
            issues.append("missing_evidence")
        for item in evidence:
            path = Path(item.get("path", "")).resolve()
            if not path.is_relative_to(root.resolve()) or not path.is_file():
                issues.append("missing_or_outside_evidence: " + str(path))
            elif hashlib.sha256(path.read_bytes()).hexdigest() != item.get("sha256"):
                issues.append("evidence_hash_mismatch: " + str(path))
        if result.get("status") == "no_data" and result.get("records"):
            issues.append("negative_result_contains_records")
        return list(dict.fromkeys(issues))

    def _update_task(self, state, task):
        if task["applicability"] == "no" and task.get("applicability_reason"):
            task["status"], task["issues"] = "not_applicable", []
            return
        selected = task.get("resolution", {}).get("selection")
        value = task.get(selected) if selected else task.get("manual") or task.get("result")
        task["issues"] = self._result_issues(value, root=Path(state["plan"]["project_dir"])) if value else ["missing_result"]
        if task["applicability"] != "yes":
            task["issues"].append("unknown_applicability")
        if task["conflicts"]:
            task["issues"].append("unresolved_conflict")
        task["status"] = "blocked" if task["issues"] else "complete"
        if value is None and task["applicability"] == "yes" and not task["conflicts"]:
            task["status"] = "pending"

    def _collect(self, state, task_ids):
        collector = self.collector
        if collector is None:
            from .sources import collect
            collector = collect
        participants = {p["id"]: p for p in state["plan"]["participants"]}
        for task_id in task_ids:
            task = state["tasks"][task_id]
            if task["applicability"] != "yes":
                self._update_task(state, task)
                self._save(state)
                continue
            evidence_dir = self.run_dir / "persons" / task["person_id"] / "evidence" / uuid.uuid4().hex
            evidence_dir.mkdir(parents=True)
            try:
                value = collector(deepcopy(participants[task["person_id"]]), deepcopy(task),
                                  evidence_dir=evidence_dir, config=deepcopy(state["plan"]["limits"]))
                if not isinstance(value, dict):
                    raise ValueError("Источник вернул результат неизвестного формата")
                value = deepcopy(value)
                value["origin"] = "automatic"
                # Transport output must refer to files belonging to this run.
                extra = self._result_issues(value, root=evidence_dir)
                value["issues"] = list(dict.fromkeys(value.get("issues", []) + extra))
            except Exception as exc:
                value = {"status": "error", "reason_code": "transport_error", "summary": str(exc),
                         "observed_at": _now(), "identity": "unknown", "coverage": {},
                         "records": [], "evidence": [], "issues": [str(exc)], "proposals": []}
            if task.get("result"):
                task["history"].append({"at": _now(), "kind": "previous_result", "result": task["result"]})
            task["result"] = value
            if task.get("resolution"):
                task["history"].append({"kind": "previous_resolution", "resolution": task.pop("resolution")})
            self._check_conflict(task)
            self._invalidate(state)
            self._update_task(state, task)
            self._save(state)
        return self._report(state)

    def run(self):
        """Continue unfinished checks without repeating completed results."""
        with self._locked():
            state = self._load()
            self._require_confirmed(state)
            if state.get("workbook_manifest"):
                self._import_manual(state)
            for task in state["tasks"].values():
                self._update_task(state, task)
            self._collect(state, [key for key, task in state["tasks"].items()
                                  if task["status"] not in {"complete", "not_applicable"}
                                  and (not task.get("result") or task["result"].get("status") == "error")])
            return self._export(state)

    resume = run

    def _data_hash(self, state):
        data = {"plan": state["plan"], "tasks": {
            key: {field: task.get(field) for field in
                  ("person_id", "step", "key", "applicability", "applicability_reason",
                   "result", "manual", "conflicts", "resolution")}
            for key, task in state["tasks"].items()}}
        documents = self._documents()
        if documents:
            data["documents"] = {"revision": documents["revision"], "complete": documents["complete"]}
        return _digest(data)

    def attest(self, actor, explanation):
        """Attest freshness of this exact result set after all applicable checks close."""
        if not actor.strip() or not explanation.strip():
            raise WorkflowError("Для отметки актуальности нужны сотрудник и пояснение")
        with self._locked():
            state = self._load()
            self._require_confirmed(state)
            if state.get("workbook_manifest"):
                self._import_manual(state)
            report = self._report(state)
            if report["manual_remainder"]:
                raise WorkflowError("Нельзя подтвердить актуальность: есть незавершённые проверки")
            self._invalidate(state)
            state["attestation"] = {"actor": actor, "explanation": explanation,
                                    "at": _now(), "data_hash": self._data_hash(state)}
            self._save(state)
            return self._report(state)

    def refresh(self, task_ids):
        """Explicitly recollect selected checks; retain all previous results."""
        with self._locked():
            state = self._load()
            self._require_confirmed(state)
            if not task_ids or any(key not in state["tasks"] for key in task_ids):
                raise WorkflowError("Нужен непустой список существующих проверок")
            if state.get("workbook_manifest"):
                self._import_manual(state)
            self._collect(state, list(dict.fromkeys(task_ids)))
            return self._export(state)

    def _export(self, state, destination=None):
        if state["plan"].get("output_format") == "json":
            return self._export_json(state, destination)
        from .workbook import export_workbook
        if destination is None:
            reports = self.run_dir / "reports"
            reports.mkdir(exist_ok=True)
            version = 1
            while (reports / f"report-{version:04d}.xlsx").exists():
                version += 1
            destination = reports / f"report-{version:04d}.xlsx"
        destination = Path(destination).expanduser().resolve()
        if not destination.is_relative_to(Path(state["plan"]["project_dir"]).resolve()):
            raise WorkflowError("Книга должна находиться в папке сделки")
        if destination.exists():
            raise WorkflowError("Существующая книга не перезаписывается")
        manifest = export_workbook(state["plan"].get("template"), destination, self._report(state))
        if state.get("workbook_manifest"):
            state.setdefault("workbook_history", []).append(state["workbook_manifest"])
        state["workbook_manifest"] = manifest
        state["workbook_accepted_sha256"] = manifest["sha256"]
        state["workbook_manual_baseline"] = {key: deepcopy(task.get("manual")) for key, task in state["tasks"].items()}
        state["workbook_imports"] = {}
        self._save(state)
        return self._report(state)

    def _export_json(self, state, destination=None):
        """Version the collection data without producing a workbook."""
        if destination is None:
            reports = self.run_dir / "reports"
            reports.mkdir(exist_ok=True)
            version = 1
            while (reports / f"collection-{version:04d}.json").exists():
                version += 1
            destination = reports / f"collection-{version:04d}.json"
        destination = Path(destination).expanduser().resolve()
        if not destination.is_relative_to(Path(state["plan"]["project_dir"]).resolve()):
            raise WorkflowError("Рабочие данные должны находиться в папке сделки")
        if destination.suffix != ".json" or destination.exists():
            raise WorkflowError("Нужен новый путь JSON; существующие данные не перезаписываются")
        destination.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(self._report(state), ensure_ascii=False, indent=2).encode()
        # Exclusive creation retains the same no-overwrite invariant as legacy export.
        with destination.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        state.setdefault("collection_exports", []).append({
            "path": str(destination), "sha256": hashlib.sha256(content).hexdigest(), "at": _now()})
        self._save(state)
        return self._report(state)

    def import_results(self, updates):
        """Accept evidence-linked manual records directly, keeping question history."""
        if not isinstance(updates, list) or not updates:
            raise WorkflowError("Нужен непустой список ручных результатов")
        with self._locked():
            state = self._load()
            self._require_confirmed(state)
            if len({u.get("task_id") for u in updates if isinstance(u, dict)}) != len(updates):
                raise WorkflowError("Ручные результаты должны иметь уникальные task_id")
            prepared = []
            for update in updates:
                if not isinstance(update, dict) or update.get("task_id") not in state["tasks"]:
                    raise WorkflowError("Неизвестная проверка в ручном результате")
                if not isinstance(update.get("summary"), str) or not update["summary"].strip():
                    raise WorkflowError("Ручной результат должен содержать summary")
                if any(not isinstance(update.get(k, default), type(default)) for k, default in
                       (("question", ""), ("query", {}), ("evidence_paths", []), ("issues", []))):
                    raise WorkflowError("Неверный формат вопроса, запроса или подтверждений")
                task = state["tasks"][update["task_id"]]
                value = self._manual_result(state, task, update)
                previous = (task.get("manual") or {}).get("question", "")
                current = value.get("question", "")
                if question_details(previous)["question_status"] == "open":
                    if not current.strip():
                        value.update(question=previous, **question_details(previous))
                    elif current != previous and not current.startswith(previous):
                        history = previous + "\n" + current
                        value.update(question=history, **question_details(history))
                prepared.append((task, value))
            for task, value in prepared:
                task["history"].append({"kind": "manual_changed", "at": _now(),
                                        "manual": deepcopy(task.get("manual")),
                                        "conflicts": deepcopy(task["conflicts"]),
                                        "resolution": task.pop("resolution", None)})
                task["manual"] = value
                self._invalidate(state)
                self._check_conflict(task)
                self._update_task(state, task)
            self._save(state)
            return self._report(state)

    def export(self, destination=None):
        """Create a new workbook version; existing books are never replaced."""
        with self._locked():
            state = self._load()
            if state.get("workbook_manifest"):
                self._import_manual(state)
            return self._export(state, destination)

    def _manual_result(self, state, task, update, workbook=None):
        project = Path(state["plan"]["project_dir"]).resolve()
        person_dir = self.run_dir / "persons" / task["person_id"]
        evidence, issues = [], list(update.get("issues", []))
        for filename in update.get("evidence_paths", []):
            path = Path(filename).expanduser()
            if not path.is_absolute():
                from .documents import DocumentStore
                remote = DocumentStore(self.run_dir).resolve_reference(workbook, filename) if workbook else None
                local = (person_dir / path).resolve()
                local = local if local.is_file() else (project / path).resolve()
                if remote and local.is_file() and local != remote and hashlib.sha256(local.read_bytes()).hexdigest() != hashlib.sha256(remote.read_bytes()).hexdigest():
                    issues.append("ambiguous_document_reference_use_explicit_path: " + filename)
                    continue
                path = local if local.is_file() else remote or local
            path = path.resolve()
            persons_dir = self.run_dir / "persons"
            wrong_person = path.is_relative_to(persons_dir) and not path.is_relative_to(person_dir)
            if wrong_person or not path.is_relative_to(project) or not path.is_file():
                issues.append("missing_or_outside_person_evidence: " + str(path))
                continue
            content = path.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            snapshot_dir = person_dir / "evidence" / "manual"
            snapshot_dir.mkdir(parents=True, exist_ok=True)
            snapshot = path if path.is_relative_to(snapshot_dir) else snapshot_dir / (digest + "-" + path.name)
            if not snapshot.exists():
                with snapshot.open("xb") as stream:
                    stream.write(content)
            elif hashlib.sha256(snapshot.read_bytes()).hexdigest() != digest:
                issues.append("manual_snapshot_hash_mismatch: " + str(snapshot))
            evidence.append({"path": str(snapshot), "sha256": digest, "url": "", "source_path": str(path)})
        question = update.get("question", "")
        return {"origin": "manual", "status": "ok", "summary": update.get("summary", ""),
                "question": question, **question_details(question),
                "observed_at": update.get("observed_at"),
                "query": update.get("query", {}),
                "plan_scope": {key: deepcopy(next(p for p in state["plan"]["participants"]
                                                  if p["id"] == task["person_id"]).get(key, []))
                               for key in ("courts", "regions", "urls", "previous_names")},
                "identity": update.get("identity", "unknown"),
                "evidence": evidence, "evidence_paths": [item["path"] for item in evidence],
                "issues": issues, "records": []}

    def _import_manual(self, state, workbook=None):
        from .workbook import read_manual_updates
        manifest = state.get("workbook_manifest")
        if not manifest:
            if workbook is not None:
                raise WorkflowError("Нет выданной книги и manifest для приёма изменений")
            return
        path = Path(workbook or manifest["workbook"]).expanduser().resolve()
        if not path.is_relative_to(Path(state["plan"]["project_dir"]).resolve()):
            raise WorkflowError("Ручная книга должна находиться в папке сделки")
        updates = read_manual_updates(path, manifest)
        by_task = {update["task_id"]: update for update in updates}
        if any(key not in state["tasks"] for key in by_task):
            raise WorkflowError("В книге неизвестная проверка")
        previous = state.get("workbook_imports", {})
        for key in set(by_task) | set(previous):
            task = state["tasks"][key]
            if key in by_task:
                value = self._manual_result(state, task, by_task[key], path)
            else:
                value = deepcopy(state.get("workbook_manual_baseline", {}).get(key))
            previous_question = (task.get("manual") or {}).get("question", "")
            if (question_details(previous_question)["question_status"] == "open"
                    and not (value or {}).get("question", "").strip()):
                # Clearing E or reverting to the workbook baseline cannot close a question.
                value = deepcopy(value or task["manual"])
                value.update(question=previous_question, **question_details(previous_question))
            if task.get("manual") == value:
                continue
            task["history"].append({"kind": "manual_changed", "at": _now(), "manual": deepcopy(task.get("manual")),
                                    "conflicts": deepcopy(task["conflicts"]), "resolution": task.pop("resolution", None)})
            task["manual"] = value
            self._invalidate(state)
            self._check_conflict(task)
            self._update_task(state, task)
            self._save(state)
        state["workbook_imports"] = {key: _digest(value) for key, value in by_task.items()}
        state["last_manual_import"] = {"workbook": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "at": _now()}
        if path != Path(manifest["workbook"]).resolve():
            state.setdefault("workbook_history", []).append(deepcopy(manifest))
            state["workbook_manifest"] = {**manifest, "workbook": str(path)}
        state["workbook_accepted_sha256"] = state["last_manual_import"]["sha256"]
        self._save(state)

    def import_manual(self, workbook=None):
        """Read real Excel D/E changes and validate person, date, query and evidence."""
        with self._locked():
            state = self._load()
            self._require_confirmed(state)
            self._import_manual(state, workbook)
            return self._report(state)

    def _check_conflict(self, task):
        automatic, manual = task.get("result"), task.get("manual")
        confirmed_facts = False
        if automatic and automatic.get("status") in {"partial", "error", "blocked"} and automatic.get("identity") == "confirmed":
            evidence = automatic.get("evidence", [])
            confirmed_facts = bool(any(automatic.get("records", [])) and evidence) and all(
                Path(item.get("path", "")).resolve().is_relative_to(self.run_dir)
                and Path(item.get("path", "")).is_file()
                and hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest() == item.get("sha256")
                for item in evidence)
        if automatic and manual and (automatic.get("status") in {"ok", "no_data"} or confirmed_facts):
            if automatic.get("summary", "").strip() != manual.get("summary", "").strip() or automatic.get("identity") != manual.get("identity"):
                conflict = {"kind": "manual_source_disagreement", "at": _now(),
                            "manual": deepcopy(manual), "result": deepcopy(automatic)}
                if task["conflicts"]:
                    task["history"].append({"kind": "previous_conflicts", "conflicts": task["conflicts"]})
                task["conflicts"] = [conflict]
                return
        # Earlier contradictions stay open until an explained resolution, even
        # when a later refresh fails or happens to return agreeing wording.

    def resolve(self, task_id, explanation, selection):
        """Resolve a contradiction with reasons while retaining the complete history."""
        if not explanation.strip() or selection not in {"manual", "result"}:
            raise WorkflowError("Для разрешения нужны пояснение и выбор manual или result")
        with self._locked():
            state = self._load()
            self._require_confirmed(state)
            if state.get("workbook_manifest"):
                self._import_manual(state)
            if task_id not in state["tasks"]:
                raise WorkflowError("Неизвестная проверка")
            task = state["tasks"][task_id]
            if not task["conflicts"] or not task.get(selection):
                raise WorkflowError("Нет противоречия или выбранного результата")
            if self._result_issues(task[selection], root=Path(state["plan"]["project_dir"])):
                raise WorkflowError("Выбранный результат ещё не подтверждён полностью")
            resolution = {"selection": selection, "explanation": explanation, "at": _now()}
            task["history"].append({"kind": "resolution", **resolution, "conflicts": deepcopy(task["conflicts"])})
            task["conflicts"] = []
            task["resolution"] = resolution
            self._invalidate(state)
            self._update_task(state, task)
            self._save(state)
            return self._export(state)

    @staticmethod
    def capabilities():
        """Read implementation capabilities without starting a run or accessing a source."""
        from .sources import capabilities
        return capabilities()
