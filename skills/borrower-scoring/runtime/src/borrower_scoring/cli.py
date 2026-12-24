"""Command-line boundary. Reviewable data stays in the explicit run folder."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from . import dataroom, tracker_follow_up
from .workflow import Workflow


def parser():
    root = argparse.ArgumentParser(prog="borrower-scoring")
    root.add_argument("--run-dir", help="Явная папка запуска в папке сделки")
    commands = root.add_subparsers(dest="operation", required=True)
    commands.add_parser("capabilities")
    commands.add_parser("follow-up")
    publish = commands.add_parser("tracker-follow-up", aliases=["publish-follow-up"],
                                  help="Передать дозапрос «Молнии» или сохранить подтверждение из Трекера")
    publish.add_argument("--issue", required=True, help="Ключ задачи, указанный в обзоре комплекта")
    publish.add_argument("--handoff", type=Path, help="Локальная запись о попытке или ответе «Молнии»")
    dataroom.arguments(commands.add_parser("dataroom", help="Сверить датарум инвесторов"))
    dataroom.verify_arguments(commands.add_parser("dataroom-verify", help="Подтвердить передачу комплекта сделки"))
    dataroom.upload_arguments(commands.add_parser("dataroom-upload", help="Передать проверенный файл по ссылке PUT"))
    documents = commands.add_parser("fetch-documents")
    documents.add_argument("--mcp-input", type=Path, help="Сверка папки и локальные файлы из MCP Диска")
    documents.add_argument("--source", help="Папка или файл общего диска ВБетон; без параметра продолжить прежний комплект")
    draft = commands.add_parser("plan")
    draft.add_argument("--input", required=True, type=Path)
    confirmation = commands.add_parser("confirm")
    confirmation.add_argument("--hash", required=True)
    for name in ("run", "resume", "status"):
        commands.add_parser(name)
    manual = commands.add_parser("import-manual")
    manual.add_argument("--workbook", type=Path)
    records = commands.add_parser("import-results")
    records.add_argument("--input", required=True, type=Path,
                         help="JSON со списком ручных результатов, без Excel")
    for name in ("review-materials", "record-decision"):
        command = commands.add_parser(name)
        command.add_argument("--input", required=True, type=Path)
    refresh = commands.add_parser("refresh")
    refresh.add_argument("--task", action="append", required=True, help="person_id:step; можно повторить")
    resolution = commands.add_parser("resolve")
    resolution.add_argument("--task", required=True)
    resolution.add_argument("--selection", choices=("manual", "result"), required=True)
    resolution.add_argument("--explanation", required=True)
    attestation = commands.add_parser("attest")
    attestation.add_argument("--actor", required=True)
    attestation.add_argument("--explanation", required=True)
    export = commands.add_parser("export")
    export.add_argument("--destination", type=Path)
    return root


def _short(operation, report):
    return {"operation": operation, "run_dir": str(Path(report["state_path"]).parent),
            "state_path": report["state_path"], "report_path": report["report_path"], "plan_hash": report["plan_hash"],
            "confirmed": report["plan"].get("confirmed", False), "ready": report["ready"],
            "counts": dict(Counter(task["status"] for task in report["tasks"].values())),
            "manual_remainder": len(report["manual_remainder"]),
            "workbook": (report.get("workbook_manifest") or {}).get("workbook"),
            "collection_export": (report.get("collection_exports") or [{}])[-1].get("path"),
            "follow_up": {"status": report["follow_up"]["status"],
                          "request_count": len(report["follow_up"]["requests_to_employee"]),
                          "suppressed_count": sum(i["request_suppressed"] for i in report["follow_up"]["items"])},
            "documents": report.get("documents"),
            "documents_review_required": report.get("documents_review_required", False)}


def main(argv=None):
    args = parser().parse_args(argv)
    if args.operation == "dataroom":
        return dataroom.run(args)
    if args.operation == "dataroom-verify":
        return dataroom.verify(args)
    if args.operation == "dataroom-upload":
        return dataroom.upload(args)
    if args.operation != "capabilities" and not args.run_dir:
        print(json.dumps({"operation": args.operation, "error": "Нужен --run-dir"}, ensure_ascii=False))
        return 2
    workflow = Workflow(args.run_dir) if args.run_dir else None
    try:
        operation = args.operation
        if operation == "capabilities":
            answer = {"operation": operation, "capabilities": Workflow.capabilities()}
        elif operation == "follow-up":
            print(json.dumps({"operation": operation, **workflow.status()["follow_up"]}, ensure_ascii=False))
            return 0
        elif operation in {"tracker-follow-up", "publish-follow-up"}:
            event = json.loads(args.handoff.read_text(encoding="utf-8")) if args.handoff else None
            result = tracker_follow_up.delivery(workflow, args.issue, event)
            print(json.dumps({"operation": operation, "owner": "molniya", **result}, ensure_ascii=False))
            if operation == "publish-follow-up" and result["status"] not in {
                    "already_published", "published", "nothing_to_publish"}:
                return 2
            return 2 if result["status"] in {"pending", "mentions_unconfirmed"} else 0
        elif operation == "fetch-documents":
            result = workflow.fetch_documents(args.source, mcp_input=args.mcp_input)
            answer = {"operation": operation, **result}
            print(json.dumps(answer, ensure_ascii=False))
            return 0 if result["complete"] else 2
        else:
            if operation == "plan":
                plan = json.loads(args.input.read_text(encoding="utf-8"))
                plan.setdefault("output_format", "json")
                result = workflow.create_plan(plan)
            elif operation == "confirm":
                result = workflow.confirm(args.hash)
            elif operation in {"run", "resume", "status"}:
                result = getattr(workflow, operation)()
            elif operation == "import-manual":
                result = workflow.import_manual(args.workbook)
            elif operation == "import-results":
                result = workflow.import_results(json.loads(args.input.read_text(encoding="utf-8")))
            elif operation in {"review-materials", "record-decision"}:
                result = getattr(workflow, operation.replace("-", "_"))(json.loads(args.input.read_text(encoding="utf-8")))
            elif operation == "refresh":
                result = workflow.refresh(args.task)
            elif operation == "resolve":
                result = workflow.resolve(args.task, args.explanation, args.selection)
            elif operation == "attest":
                result = workflow.attest(args.actor, args.explanation)
            else:
                result = workflow.export(args.destination)
            answer = _short(operation, result)
        print(json.dumps(answer, ensure_ascii=False))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"operation": args.operation, "error": str(exc)}, ensure_ascii=False))
        return 2
    except KeyboardInterrupt:
        print(json.dumps({"operation": args.operation, "error": "Прервано; сохранённые проверки доступны для resume"}, ensure_ascii=False))
        return 130


if __name__ == "__main__":
    sys.exit(main())
