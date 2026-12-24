"""The public intake and publication commands with local snapshots from the Tracker MCP."""

from contextlib import redirect_stdout
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from borrower_scoring.cli import main

ISSUE = "DEMO-812"


class DocumentMinimumTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.project = Path(root.name)
        self.run = self.project / "run"
        self.source = self.project / "card.txt"
        self.source.write_text("Учебная анкета и карточка сделки", encoding="utf-8")
        self.sha = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.card = {"key": ISSUE, "createdBy": {"id": 300, "login": "author"},
                     "followers": [{"id": 100, "login": "anna"}, {"id": 300, "login": "author"},
                                   {"id": 200, "login": "boris"}]}
        self.review = {"schema_version": 1, "reviewer": "Проверяющий", "scope": "Учебный комплект",
                       "reviewed_at": datetime.now(timezone.utc).isoformat(), "inventory_complete": True,
                       "context": {"mode": "financial", "deal_id": "demo-deal", "project_dir": str(self.project)},
                       "documents": [{"path": "card.txt", "sha256": self.sha, "summary": "Карточка и анкета"}],
                       "independent_actions": [], "gaps": [], "minimum": {"tracker_issue": ISSUE, "checks": []}}
        for key in ("deal", "identity", "bank_accounts", "tax_documents", "credit_consents", "accounting_statements"):
            self.add_check(key, "received", basis=[self.sha])
        self.add_check("ledger", "not_applicable")
        self.add_check("credit_contracts", "not_applicable")
        self.add_gap("bank", "borrower", "document", "Предоставить выписки за январь и февраль")
        self.add_check("bank_statements", "partial", basis=[self.sha], gap_ids=["bank"])
        self.add_gap("bki", "employee", "financial_bki", "Получить актуальные кредитные отчёты по перечню ЦККИ")
        self.add_check("credit_reports", "missing", gap_ids=["bki"])

    def add_check(self, key, status, *, basis=(), gap_ids=()):
        self.review["minimum"]["checks"].append({"requirement": key, "subject": "Учебный заёмщик",
                                                "status": status, "reason": "Результат сверки",
                                                "basis": list(basis), "gap_ids": list(gap_ids)})

    def add_gap(self, key, owner, kind, action):
        self.review["gaps"].append({"id": key, "owner": owner, "kind": kind,
                                    "problem": "Комплект неполный", "location": "Учебный заёмщик",
                                    "action": action, "availability": "missing", "basis": []})

    def command(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--run-dir", str(self.run), *args])
        return code, json.loads(output.getvalue())

    def save_review(self):
        data = deepcopy(self.review)
        if (self.run / "state.json").exists():
            del data["context"]
        path = self.project / "review.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return self.command("review-materials", "--input", str(path))

    def publish(self):
        return self.command("tracker-follow-up", "--issue", ISSUE)

    def test_review_requires_financial_group_coverage(self):
        self.review["minimum"]["checks"].pop()
        code, response = self.save_review()
        self.assertEqual(code, 2)
        self.assertIn("credit_reports", response["error"])

    def test_credit_report_gap_stays_with_vbeton(self):
        self.review["gaps"][-1]["owner"] = "borrower"
        code, response = self.save_review()
        self.assertEqual(code, 2)
        self.assertIn("получает ВБетон", response["error"])

    def handoff(self, draft, action, **fields):
        path = self.project / "handoff.json"
        data = {"issue": ISSUE, "fingerprint": draft["fingerprint"], "action": action, **fields}
        path.write_text(json.dumps(data), encoding="utf-8")
        return self.command("tracker-follow-up", "--issue", ISSUE, "--handoff", str(path))

    def test_draft_uses_current_minimum_and_never_opens_a_service(self):
        self.add_gap("later", "borrower", "document", "Добавить проект второй очереди")
        self.assertEqual(self.save_review()[0], 0)
        with patch("socket.socket.connect", side_effect=AssertionError("network")), \
             patch("subprocess.run", side_effect=AssertionError("keychain")):
            code, draft = self.publish()
            self.assertEqual(self.command("publish-follow-up", "--issue", ISSUE)[0], 2)
        self.assertEqual((code, draft["status"], draft["owner"]), (0, "draft", "molniya"))
        self.assertIn("январь и февраль", draft["text"])
        self.assertIn("Получить актуальный отчёт ОКБ", draft["text"])
        self.assertNotIn("ЦККИ", draft["text"])
        self.assertNotIn("второй очереди", draft["text"])
        state = json.loads((self.run / "state.json").read_text())
        self.assertEqual(state["tracker_follow_ups"][ISSUE + ":" + draft["fingerprint"]]["text"], draft["text"])

    def receive_okb(self):
        assessed = date.fromisoformat(self.review["reviewed_at"][:10])
        okb = self.project / "okb.txt"
        okb.write_text(f"Учебный отчёт ОКБ от {assessed}. ИНН 1234567890. Кредитная история есть.", encoding="utf-8")
        checksum = hashlib.sha256(okb.read_bytes()).hexdigest()
        self.review["documents"].append({"path": okb.name, "sha256": checksum, "summary": "Отчёт ОКБ заёмщика"})
        check = self.review["minimum"]["checks"][-1]
        check.update(status="received", basis=[checksum], gap_ids=[], okb={
            "bureau": "ОКБ", "subject_inn": "1234567890", "issued_on": assessed.isoformat(),
            "assessed_on": assessed.isoformat(), "status": "history",
        })
        return check

    def test_okb_alone_closes_credit_requirement_without_auto_request(self):
        self.receive_okb()
        self.assertEqual(self.save_review()[0], 0)
        summary = self.command("follow-up")[1]
        self.assertEqual(summary["minimum"]["financial_gap_ids"], ["bank"])
        self.assertEqual([item["id"] for item in summary["requests_to_employee"]], ["bank"])
        self.assertIn("ЦККИ", summary["review"]["gaps"][-1]["action"])
        draft = self.publish()[1]
        self.assertNotIn("ЦККИ", draft["text"])
        self.assertNotIn("ОКБ", draft["text"])

    def test_received_credit_requires_issuer_identity_contents_and_current_date(self):
        check = self.receive_okb()
        valid = deepcopy(check["okb"])
        stale = (date.fromisoformat(valid["assessed_on"]) - timedelta(days=31)).isoformat()
        for change in (None, {"bureau": "Другое бюро"}, {"issued_on": stale},
                       {"subject_inn": ""}, {"status": "unknown"}):
            with self.subTest(change=change):
                if change is None:
                    check.pop("okb")
                else:
                    check["okb"] = {**valid, **change}
                self.assertEqual(self.save_review()[0], 2)

    def test_legacy_credit_request_is_archived_and_not_projected(self):
        self.assertEqual(self.save_review()[0], 0)
        path = self.run / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["request_reviews"][-1]["minimum"].pop("credit_policy")
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        before = path.read_bytes()

        summary = self.command("follow-up")[1]
        self.assertEqual(summary["status"], "needs_material_review")
        self.assertTrue(any("отчёту ОКБ" in error for error in summary["review_errors"]))
        self.assertEqual(summary["requests_to_employee"], [])
        self.assertEqual([item["id"] for item in summary["items"]], ["bank"])
        self.assertEqual(self.publish()[0], 2)
        self.assertEqual(path.read_bytes(), before)

        self.receive_okb()
        self.assertEqual(self.save_review()[0], 0)
        self.assertEqual(self.command("follow-up")[1]["minimum"]["financial_gap_ids"], ["bank"])
        current = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(current["request_reviews"][0], state["request_reviews"][0])

    def test_wrong_issue_or_changed_file_never_opens_tracker(self):
        self.assertEqual(self.save_review()[0], 0)
        self.assertEqual(self.command("publish-follow-up", "--issue", "DEMO-813")[0], 2)
        self.source.write_text("Новая версия", encoding="utf-8")
        self.assertEqual(self.publish()[0], 2)

    def test_reservation_verified_readback_and_duplicate_protection(self):
        self.assertEqual(self.save_review()[0], 0)
        draft = self.publish()[1]
        def reserve(**overrides):
            fields = {"card": self.card, "text": draft["text"], "recipients": ["anna", "author", "boris"]}
            return self.handoff(draft, "reserve", **{**fields, **overrides})
        self.assertEqual(reserve(card={**self.card, "createdBy": {"id": 300}})[0], 2)
        self.assertEqual(reserve(card={"key": ISSUE, "createdBy": 300, "followers": [100]},
                                 recipients=["100", "300"])[0], 2)
        self.assertEqual(reserve(text="Другой текст")[0], 2)
        self.assertEqual(reserve(recipients=["100"])[0], 2)
        self.assertEqual(reserve(card={**self.card, "key":"DEMO-777"})[0], 2)
        code, attempt = reserve()
        self.assertEqual((code, attempt["status"], attempt["owner"]), (0, "reserved", "molniya"))
        self.assertEqual(reserve()[1]["status"], "pending")
        comment = {"id": "56", "text":draft["text"], "summonees":[{"id": 100, "login": "anna"}, {"id": 200, "login": "boris"}]}
        self.assertEqual(self.handoff(draft, "verify", comment={**comment, "text":"Иной текст"})[0], 2)
        comment["summonees"].append({"id": 300})
        code, partial = self.handoff(draft, "verify", comment=comment)
        self.assertEqual((code, partial["unconfirmed_recipients"]), (2, ["author"]))
        self.assertEqual(partial["url"], "https://tracker.yandex.ru/DEMO-812#comment-56")
        self.assertEqual(reserve()[1]["status"], "mentions_unconfirmed")
        self.assertEqual(self.handoff(draft, "verify", comment={**comment, "id":"57"})[0], 2)
        comment["summonees"].append({"id": 300, "login": "author"})
        extra = {**comment, "summonees": [*comment["summonees"], {"login": "extra"}]}
        code, mismatch = self.handoff(draft, "verify", comment=extra)
        self.assertEqual((code, mismatch["status"]), (2, "mentions_unconfirmed"))
        self.assertEqual(mismatch["unexpected_recipients"], ["extra"])
        unknown = {**comment, "summonees": [*comment["summonees"], {"id": 999}]}
        code, mismatch = self.handoff(draft, "verify", comment=unknown)
        self.assertEqual((code, mismatch["status"]), (2, "mentions_unconfirmed"))
        self.assertTrue(mismatch["unidentified_recipients"])
        result = self.handoff(draft, "verify", comment=comment)[1]
        self.assertEqual(result["url"], "https://tracker.yandex.ru/DEMO-812#comment-56")
        self.assertNotIn("unexpected_recipients", result)
        self.assertNotIn("unidentified_recipients", result)
        self.assertEqual(self.publish()[1]["status"], "already_published")

    def test_explicit_rejection_can_only_release_the_matching_attempt(self):
        self.assertEqual(self.save_review()[0], 0)
        draft = self.publish()[1]
        fields = dict(card=self.card, text=draft["text"], recipients=["anna", "author", "boris"])
        attempt = self.handoff(draft, "reserve", **fields)[1]["attempt"]
        self.assertEqual(self.handoff(draft, "rejected", attempt=attempt+"x")[0], 2)
        self.assertEqual(self.handoff(draft, "rejected", attempt=attempt)[1]["status"], "draft")
        attempt2 = self.handoff(draft, "reserve", **fields)[1]["attempt"]
        self.assertNotEqual(attempt, attempt2)
        self.assertEqual(self.handoff(draft, "rejected", attempt=attempt)[0], 2)

    def test_old_pending_receipt_is_reconciled_after_review_changed(self):
        self.assertEqual(self.save_review()[0], 0)
        draft = self.publish()[1]
        path = self.run / "state.json"
        state = json.loads(path.read_text())
        state["tracker_follow_ups"][ISSUE + ":" + draft["fingerprint"]] = {
            "issue":ISSUE, "status":"pending", "recipients":["300"]}
        path.write_text(json.dumps(state))
        self.receive_okb()
        self.assertEqual(self.save_review()[0], 0)
        self.assertEqual(self.publish()[1]["fingerprint"], draft["fingerprint"])
        comment={"id":"2","text":draft["text"],"summonees":["300"]}
        self.assertEqual(self.handoff(draft, "verify", comment=comment)[1]["status"], "published")
        current = self.publish()[1]
        self.assertNotEqual(current["fingerprint"], draft["fingerprint"])
        self.assertEqual(current["legacy_receipts"],
                         {draft["fingerprint"]: "https://tracker.yandex.ru/DEMO-812#comment-2"})
        fields = dict(card=self.card, text=current["text"], recipients=["anna", "author", "boris"])
        self.assertEqual(self.handoff(current, "reserve", **fields)[0], 2)
        admitted = self.handoff(current, "reserve", legacy_reconciled=[draft["fingerprint"]], **fields)
        self.assertEqual(admitted[1]["status"], "reserved")

    def test_legacy_pending_releases_only_after_explicit_confirmation_of_no_comment(self):
        self.assertEqual(self.save_review()[0], 0)
        draft = self.publish()[1]
        path = self.run / "state.json"
        state = json.loads(path.read_text())
        state["tracker_follow_ups"][ISSUE + ":" + draft["fingerprint"]] = {"status": "pending"}
        path.write_text(json.dumps(state))
        self.assertEqual(self.handoff(draft, "rejected")[0], 2)
        self.assertEqual(self.publish()[1]["status"], "pending")
        self.assertEqual(self.handoff(draft, "rejected", absence_confirmed=True)[1]["status"],
                         "draft")
        self.assertEqual(self.publish()[1]["status"], "draft")

    def test_pending_attempt_blocks_changed_request_and_verified_gaps_are_not_sent_again(self):
        self.assertEqual(self.save_review()[0], 0)
        draft = self.publish()[1]
        fields = dict(card=self.card, recipients=["anna", "author", "boris"])
        original = self.handoff(draft, "reserve", text=draft["text"], **fields)[1]
        self.assertEqual(original["status"], "reserved")
        self.receive_okb()
        self.assertEqual(self.save_review()[0], 0)
        code, pending = self.publish()
        self.assertEqual((code, pending["status"]), (2, "pending"))
        self.assertEqual(pending["attempt"], original["attempt"])
        changed = {**draft, "fingerprint": "0" * 64}
        code, blocked = self.handoff(changed, "reserve", text=draft["text"], **fields)
        self.assertEqual((code, blocked["fingerprint"], blocked["attempt"]),
                         (2, draft["fingerprint"], original["attempt"]))
        comment = {"id": "2", "text": draft["text"], "summonees": fields["recipients"]}
        incomplete = dict(comment, summonees=["anna", "boris"])
        self.assertEqual(self.handoff(pending, "verify", comment=incomplete)[1]["status"],
                         "mentions_unconfirmed")
        code, unresolved = self.publish()
        self.assertEqual((code, unresolved["status"]), (2, "mentions_unconfirmed"))
        self.assertEqual(unresolved["url"], "https://tracker.yandex.ru/DEMO-812#comment-2")
        self.assertEqual(self.handoff(changed, "reserve", text=draft["text"], **fields)[1]["fingerprint"],
                         draft["fingerprint"])
        self.assertEqual(self.handoff(pending, "verify", comment=comment,
                                      mismatch_acknowledged=True)[0], 2)
        acknowledged = self.handoff(pending, "verify", comment=incomplete,
                                    mismatch_acknowledged=True)[1]
        self.assertTrue(acknowledged["mismatch_acknowledged"])
        self.assertEqual(acknowledged["url"], unresolved["url"])
        self.assertEqual(self.publish()[1]["status"], "nothing_to_publish")
        self.assertEqual(self.handoff(pending, "verify", comment=comment)[1]["status"], "published")
        self.assertEqual(self.publish()[1]["status"], "nothing_to_publish")

    def test_no_items_after_decision_never_opens_tracker(self):
        self.assertEqual(self.save_review()[0], 0)
        decision = self.project / "decision.json"
        decision.write_text(json.dumps({
            "id": "example", "at": datetime.now(timezone.utc).isoformat(), "actor": "Сотрудник",
            "gap_ids": ["bank", "bki"], "action": "omit_request", "scope": "Текущий запрос",
            "limits": "Входные требования сохраняются", "reason": "Пример для проверки",
        }), encoding="utf-8")
        self.assertEqual(self.command("record-decision", "--input", str(decision))[0], 0)
        self.assertEqual(self.publish()[1]["status"], "nothing_to_publish")
