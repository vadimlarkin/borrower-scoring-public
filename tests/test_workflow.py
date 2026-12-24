import copy
import hashlib
from pathlib import Path
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET

from borrower_scoring.workflow import Workflow, WorkflowError


def plan(project):
    return {"schema_version": 1, "output_format": "xlsx", "deal_id": "deal-1", "project_dir": str(project),
            "template": None, "participants": [{"id": "company", "kind": "legal",
            "name": "ООО Пример", "inn": "7701234567", "roles": ["borrower", "borrower"]}],
            "limits": {"timeout_seconds": 45, "max_pages": 1000}, "confirmed": False}


def result(evidence_dir, **changes):
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir / "search.txt"
    path.write_text("Полная выдача", encoding="utf-8")
    value = {"status": "no_data", "summary": "Сведения по запросу не найдены",
             "identity": "confirmed", "coverage": {"complete": True, "query": {"inn": "7701234567"},
             "scope": {"registry": "all"}, "pages": 1}, "observed_at": "2026-11-03T12:00:00+00:00",
             "records": [], "evidence": [{"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
             "url": "https://example.test/search"}], "issues": [], "proposals": []}
    value.update(changes)
    return value


def edit_excel(path, row, text, question=""):
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    name = "xl/worksheets/sheet1.xml"
    sheet = ET.fromstring(members[name])
    for column, value in (("D", text), ("E", question)):
        reference = column + str(row)
        cell = next(c for c in sheet.iter(ns + "c") if c.get("r") == reference)
        cell.clear()
        cell.set("r", reference)
        cell.set("t", "inlineStr")
        ET.SubElement(ET.SubElement(cell, ns + "is"), ns + "t").text = value
    members[name] = ET.tostring(sheet, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / "deal"
        self.run_dir = self.project / "03 Проверка" / "run-1"

    def test_only_confirmed_unchanged_plan_can_collect(self):
        workflow = Workflow(self.run_dir, collector=lambda *args, **kw: self.fail("unconfirmed request"))
        draft = workflow.create_plan(plan(self.project))
        with self.assertRaises(WorkflowError):
            workflow.run()
        with self.assertRaises(WorkflowError):
            workflow.confirm("wrong hash")
        confirmed = workflow.confirm(draft["plan_hash"])
        self.assertTrue(confirmed["plan"]["confirmed"])
        self.assertEqual(len(confirmed["tasks"]), 11)
        changed = plan(self.project)
        changed["participants"][0]["name"] = "Новое имя"
        self.assertFalse(workflow.create_plan(changed)["plan"]["confirmed"])

    def test_interruption_preserves_completed_checks_and_resume_continues_independent_errors(self):
        def interrupted(person, check, *, evidence_dir, config):
            if check["step"] == 2:
                raise KeyboardInterrupt()
            return result(evidence_dir)
        workflow = Workflow(self.run_dir, collector=interrupted)
        workflow.confirm(workflow.create_plan(plan(self.project))["plan_hash"])
        with self.assertRaises(KeyboardInterrupt):
            workflow.run()
        first = workflow.status()["tasks"]["company:1"]
        self.assertEqual(first["status"], "complete")
        def continued(person, check, *, evidence_dir, config):
            if check["step"] == 1:
                self.fail("completed search repeated")
            if check["step"] == 2:
                raise ConnectionError("connection interrupted")
            return result(evidence_dir)
        resumed = Workflow(self.run_dir, collector=continued).resume()
        self.assertEqual(resumed["tasks"]["company:1"]["result"]["observed_at"], first["result"]["observed_at"])
        self.assertEqual(resumed["tasks"]["company:2"]["status"], "blocked")
        self.assertEqual(resumed["tasks"]["company:3"]["status"], "complete")
        self.assertFalse(resumed["ready"])
        self.assertIn("connection interrupted", resumed["tasks"]["company:2"]["result"]["summary"])

    def test_ambiguous_partial_missing_and_tampered_evidence_never_close_check(self):
        changes = {1: {"identity": "candidate"}, 2: {"coverage": {"complete": False, "query": {"inn": "7701234567"}, "scope": {"registry": "all"}, "pages": 1}}, 3: {"evidence": []}}
        def collect(person, check, *, evidence_dir, config):
            return result(evidence_dir, **changes.get(check["step"], {}))
        workflow = Workflow(self.run_dir, collector=collect)
        workflow.confirm(workflow.create_plan(plan(self.project))["plan_hash"])
        state = workflow.run()
        self.assertEqual([state["tasks"][f"company:{step}"]["status"] for step in range(1, 5)],
                         ["blocked", "blocked", "blocked", "complete"])
        file = Path(state["tasks"]["company:4"]["result"]["evidence"][0]["path"])
        file.write_text("Подменённый файл", encoding="utf-8")
        self.assertEqual(workflow.status()["tasks"]["company:4"]["status"], "blocked")

    def test_attestation_is_bound_to_complete_data_and_refresh_invalidates_it(self):
        workflow = Workflow(self.run_dir, collector=lambda p, c, **kw: result(kw["evidence_dir"]))
        workflow.confirm(workflow.create_plan(plan(self.project))["plan_hash"])
        with self.assertRaises(WorkflowError):
            workflow.attest("Сотрудник", "Проверено")
        self.assertFalse(workflow.run()["ready"])
        attested = workflow.attest("Сотрудник", "Проверены даты и охват")
        self.assertTrue(attested["ready"])
        self.assertTrue(Workflow(self.run_dir).status()["ready"])
        refreshed = workflow.refresh(["company:1"])
        self.assertFalse(refreshed["ready"])
        self.assertIsNone(refreshed["attestation"])
        self.assertEqual(len(refreshed["tasks"]["company:1"]["history"]), 1)
        self.assertEqual(len(refreshed["attestation_history"]), 1)

    def test_simultaneous_operation_is_rejected_without_overwriting_state(self):
        def collect(person, check, *, evidence_dir, config):
            with self.assertRaisesRegex(WorkflowError, "уже выполняется"):
                Workflow(self.run_dir).create_plan(plan(self.project))
            return result(evidence_dir)
        workflow = Workflow(self.run_dir, collector=collect)
        workflow.confirm(workflow.create_plan(plan(self.project))["plan_hash"])
        self.assertEqual(workflow.run()["tasks"]["company:11"]["status"], "complete")

    def test_export_creates_new_excel_versions_without_overwriting_previous_book(self):
        workflow = Workflow(self.run_dir)
        workflow.create_plan(plan(self.project))
        first = workflow.export()
        first_path = Path(first["workbook_manifest"]["workbook"])
        original = first_path.read_bytes()
        second = workflow.export()
        self.assertTrue(first_path.is_file())
        self.assertNotEqual(first_path, Path(second["workbook_manifest"]["workbook"]))
        self.assertEqual(first_path.read_bytes(), original)
        with self.assertRaises((WorkflowError, FileExistsError)):
            workflow.export(first_path)

    def test_manual_excel_accepts_only_complete_metadata_and_preserves_duplicate_import(self):
        workflow = Workflow(self.run_dir)
        workflow.confirm(workflow.create_plan(plan(self.project))["plan_hash"])
        exported = workflow.export()
        manifest = exported["workbook_manifest"]
        book = Path(manifest["workbook"])
        row = manifest["sheets"][0]["rows"]["1"]
        edit_excel(book, row, "Выполнено")
        imported = workflow.import_manual()
        self.assertEqual(imported["tasks"]["company:1"]["status"], "blocked")
        evidence = self.project / "manual.txt"
        evidence.write_text("Справка по ИНН 7701234567", encoding="utf-8")
        text = "Результат: Подтверждённый риск\nДата поиска: 2026-11-03\nЗапрос: ИНН 7701234567\nПринадлежность: подтверждена\nФайлы: manual.txt"
        edit_excel(book, row, text)
        imported = workflow.import_manual()
        task = imported["tasks"]["company:1"]
        self.assertEqual(task["status"], "complete")
        self.assertEqual(task["manual"]["observed_at"], "2026-11-03")
        self.assertEqual(task["manual"]["evidence"][0]["sha256"], hashlib.sha256(evidence.read_bytes()).hexdigest())
        self.assertEqual(workflow.import_manual()["tasks"]["company:1"]["history"], task["history"])
        saved_evidence = Path(task["manual"]["evidence"][0]["path"])
        self.assertNotEqual(saved_evidence, evidence)
        original = saved_evidence.read_bytes()
        evidence.write_text("Новая версия исходного файла", encoding="utf-8")
        self.assertEqual(saved_evidence.read_bytes(), original)
        self.assertFalse(imported["ready"])

    def test_resume_imports_excel_before_collection_and_refresh_keeps_manual_conflict_history(self):
        def collect(person, check, *, evidence_dir, config):
            return result(evidence_dir, status="ok", summary="Другой факт", records=[{"event": "risk"}])
        workflow = Workflow(self.run_dir, collector=collect)
        workflow.confirm(workflow.create_plan(plan(self.project))["plan_hash"])
        initial = workflow.export()["workbook_manifest"]
        evidence = self.project / "manual.txt"
        evidence.write_text("Подтверждение сотрудника", encoding="utf-8")
        text = "Результат: Ручной факт\\nДата поиска: 2026-11-02\\nЗапрос: ИНН 7701234567\\nПринадлежность: подтверждена\\nФайлы: manual.txt".replace("\\n", "\n")
        edit_excel(Path(initial["workbook"]), initial["sheets"][0]["rows"]["1"], text)
        resumed = workflow.resume()
        self.assertEqual(resumed["tasks"]["company:1"]["manual"]["summary"], "Ручной факт")
        self.assertIsNone(resumed["tasks"]["company:1"]["result"])
        self.assertNotEqual(resumed["workbook_manifest"]["workbook"], initial["workbook"])
        refreshed = workflow.refresh(["company:1"])
        task = refreshed["tasks"]["company:1"]
        self.assertEqual(task["manual"]["observed_at"], "2026-11-02")
        self.assertEqual(task["status"], "blocked")
        self.assertEqual(len(task["conflicts"]), 1)
        with self.assertRaises(WorkflowError):
            workflow.resolve("company:1", "", "manual")
        with self.assertRaises(WorkflowError):
            workflow.attest("Сотрудник", "Проверено")
        def unavailable(*args, **kwargs):
            raise ConnectionError("Источник временно не отвечает")
        failed_refresh = Workflow(self.run_dir, collector=unavailable).refresh(["company:1"])
        self.assertTrue(failed_refresh["tasks"]["company:1"]["conflicts"])
        with self.assertRaises(WorkflowError):
            workflow.resolve("company:1", "Нельзя выбрать ошибочный ответ", "result")
        self.assertTrue(workflow.status()["tasks"]["company:1"]["conflicts"])
        resolved = workflow.resolve("company:1", "Сверено с оригиналом справки", "manual")
        self.assertEqual(resolved["tasks"]["company:1"]["status"], "complete")
        self.assertTrue(any(item.get("kind") == "resolution" for item in resolved["tasks"]["company:1"]["history"]))
        self.assertTrue(workflow.attest("Сотрудник", "Все даты и подтверждения проверены")["ready"])

    def test_new_manual_change_and_source_error_preserve_manual_data_and_cancel_attestation(self):
        def collect(person, check, *, evidence_dir, config):
            return result(evidence_dir)
        workflow = Workflow(self.run_dir, collector=collect)
        workflow.confirm(workflow.create_plan(plan(self.project))["plan_hash"])
        exported = workflow.run()
        self.assertTrue(workflow.attest("Сотрудник", "Сверено")["ready"])
        manifest = exported["workbook_manifest"]
        evidence = self.project / "manual.txt"
        evidence.write_text("Дополнительное подтверждение", encoding="utf-8")
        text = "Результат: Сведения по запросу не найдены\nДата поиска: 2026-11-03\nЗапрос: ИНН 7701234567\nПринадлежность: подтверждена\nФайлы: manual.txt"
        edit_excel(Path(manifest["workbook"]), manifest["sheets"][0]["rows"]["1"], text)
        self.assertFalse(workflow.status()["ready"])
        imported = workflow.import_manual()
        self.assertIsNone(imported["attestation"])
        manual = imported["tasks"]["company:1"]["manual"]
        self.assertTrue(workflow.attest("Сотрудник", "Ручной результат проверен")["ready"])
        def unavailable(*args, **kwargs):
            raise ConnectionError("Нет ответа источника")
        refreshed = Workflow(self.run_dir, collector=unavailable).refresh(["company:1"])
        self.assertEqual(refreshed["tasks"]["company:1"]["manual"], manual)
        self.assertEqual(refreshed["tasks"]["company:1"]["result"]["status"], "error")
        self.assertIsNone(refreshed["attestation"])

    def test_legal_person_and_ip_have_distinct_routes_and_proposals_never_expand_plan(self):
        draft = plan(self.project)
        draft["participants"] += [{"id": "director", "kind": "person", "name": "Иван Иванов", "roles": ["director", "guarantor"]},
                                  {"id": "ip", "kind": "ip", "name": "Пётр Петров", "roles": ["guarantor"]}]
        def collect(person, check, *, evidence_dir, config):
            self.assertEqual(config, {"timeout_seconds": 45, "max_pages": 1000})
            return result(evidence_dir, proposals=[{"kind": "person", "data": {"id": "new"}, "source": "https://example.test"}])
        workflow = Workflow(self.run_dir, collector=collect)
        workflow.confirm(workflow.create_plan(draft)["plan_hash"])
        state = workflow.run()
        self.assertEqual(len(state["tasks"]), 39)
        self.assertEqual(len(state["plan"]["participants"]), 3)
        self.assertEqual(state["plan"]["participants"][0]["roles"], ["borrower"])
        self.assertEqual(state["tasks"]["director:4"]["status"], "not_applicable")
        self.assertEqual(state["tasks"]["ip:4"]["status"], "complete")
        self.assertEqual(state["tasks"]["director:2"]["status"], "blocked")
        self.assertIsNone(state["tasks"]["director:2"]["result"])
        self.assertEqual(len(state["manual_remainder"]), 6)
