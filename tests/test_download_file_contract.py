import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from uuid import uuid4

from borrower_scoring.documents import DocumentStore, McpSnapshot, ROOT


class LegacyClient:
    def __init__(self, path, data):
        self.path, self.data = path, data

    def info(self, path):
        return metadata(path, self.data)

    def download(self, path, destination, expected_size):
        destination.write_bytes(self.data)


def metadata(path, data):
    return {"name": path.rsplit("/", 1)[-1], "path": path, "type": "file",
            "size": len(data), "md5": hashlib.md5(data).hexdigest(),
            "sha256": hashlib.sha256(data).hexdigest(), "resource_id": "synthetic-id"}


def temporary_workspace():
    cwd = Path.cwd().resolve()
    repository = next((path for path in (cwd, *cwd.parents) if (path / ".git").exists()), None)
    return tempfile.TemporaryDirectory(dir=repository.parent if repository else cwd)


class DownloadFileContractTests(unittest.TestCase):
    def test_scoped_cleanup_rejects_traversal_wrong_root_and_symlinks(self):
        temp_root = Path(tempfile.gettempdir())
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as work:
            outside = Path(work) / "keep.txt"
            outside.write_text("synthetic keep", encoding="utf-8")
            traversal = temp_root / "not-yandex-stage" / "file"
            wrong_root_dir = Path(work) / "yandex-disk-download-wrong-root"
            wrong_root_dir.mkdir()
            wrong_root = wrong_root_dir / "file"
            wrong_root.write_text("synthetic keep", encoding="utf-8")

            file_stage = Path(tempfile.mkdtemp(prefix="yandex-disk-download-file-link-"))
            file_link = file_stage / "file"
            file_link.symlink_to(outside)

            target_dir = Path(work) / "target-dir"
            target_dir.mkdir()
            (target_dir / "file").write_text("synthetic keep", encoding="utf-8")
            parent_link = temp_root / f"yandex-disk-download-parent-link-{uuid4().hex}"
            parent_link.symlink_to(target_dir, target_is_directory=True)

            unrelated_stage = Path(tempfile.mkdtemp(prefix="yandex-disk-download-unrelated-"))
            unrelated_file = unrelated_stage / "file"
            unrelated_file.write_text("other operation", encoding="utf-8")

            try:
                candidates = (traversal, wrong_root, file_link, parent_link / "file")
                for candidate in candidates:
                    with self.subTest(candidate=str(candidate)):
                        outside_path = ROOT + "outside"
                        snapshot = McpSnapshot({"info": {}}, {
                            ROOT + "x": {"local_path": str(candidate), "size": 1},
                            outside_path: {"local_path": str(unrelated_file), "size": 16},
                        }, temp_root)
                        with self.assertRaises(ValueError):
                            snapshot.staged_file(ROOT + "x")
                        self.assertTrue(snapshot.cleanup({ROOT + "x"}))
                        self.assertTrue(unrelated_file.exists())
                self.assertEqual(outside.read_text(encoding="utf-8"), "synthetic keep")
                self.assertEqual(wrong_root.read_text(encoding="utf-8"), "synthetic keep")
                self.assertEqual((target_dir / "file").read_text(encoding="utf-8"), "synthetic keep")
                self.assertTrue(file_link.is_symlink())
                self.assertTrue(parent_link.is_symlink())
            finally:
                file_link.unlink(missing_ok=True)
                file_stage.rmdir()
                parent_link.unlink(missing_ok=True)
                unrelated_file.unlink(missing_ok=True)
                unrelated_stage.rmdir()

    def test_exact_local_result_is_verified_and_legacy_manifest_is_retained(self):
        path = ROOT + "synthetic.txt"
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as work:
            root = Path(work)
            store = DocumentStore(root / "run")
            self.assertTrue(store.sync(path, LegacyClient(path, b"legacy"))["complete"])
            original = store.load()
            old_path = Path(original["files"][path]["versions"][0]["local_path"])

            stage = Path(tempfile.mkdtemp(prefix="yandex-disk-download-"))
            staged = stage / "file"
            staged.write_bytes(b"new file")
            record = {"local_path": str(staged), "size": 8}
            snapshot = {"info": {path: metadata(path, b"new file")}, "pages": {}}
            packet = root / "mcp.json"
            packet.write_text(json.dumps({"before": snapshot, "after": snapshot,
                                         "downloads": {path: record}}), encoding="utf-8")
            before, after = McpSnapshot.load_pair(packet)
            result = store.sync(path, before, after=after)

            self.assertTrue(result["complete"])
            current = store.load()
            self.assertEqual(current["schema_version"], original["schema_version"])
            versions = current["files"][path]["versions"]
            self.assertEqual(len(versions), 2)
            self.assertEqual(old_path.read_bytes(), b"legacy")
            saved = Path(versions[-1]["local_path"])
            self.assertEqual(saved.read_bytes(), b"new file")
            self.assertEqual(versions[-1]["verified"]["sha256"], hashlib.sha256(b"new file").hexdigest())
            self.assertFalse(staged.exists())
            self.assertFalse(stage.exists())
            self.assertNotIn("href", store.path.read_text(encoding="utf-8"))

    def test_size_mismatch_cleans_the_mcp_stage_and_blocks_completion(self):
        path = ROOT + "synthetic.txt"
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as work:
            root = Path(work)
            stage = Path(tempfile.mkdtemp(prefix="yandex-disk-download-"))
            staged = stage / "file"
            staged.write_bytes(b"abc")
            snapshot = {"info": {path: metadata(path, b"xyz")}, "pages": {}}
            packet = root / "mcp.json"
            packet.write_text(json.dumps({"before": snapshot, "after": snapshot,
                                         "downloads": {path: {"local_path": str(staged), "size": 2}}}),
                              encoding="utf-8")
            before, after = McpSnapshot.load_pair(packet)
            result = DocumentStore(root / "run").sync(path, before, after=after)
            self.assertFalse(result["complete"])
            self.assertEqual(result["errors"][0]["code"], "download_size_mismatch")
            self.assertFalse(staged.exists())
            self.assertFalse(stage.exists())

    def test_incomplete_folder_inventory_cleans_staged_children(self):
        selected = ROOT + "synthetic-folder"
        path, data = selected + "/child.txt", b"child"
        with temporary_workspace() as work:
            root = Path(work)
            stage = Path(tempfile.mkdtemp(prefix="yandex-disk-download-"))
            staged = stage / "file"
            staged.write_bytes(data)
            other_path = ROOT + "outside.txt"
            other_stage = Path(tempfile.mkdtemp(prefix="yandex-disk-download-outside-"))
            other_staged = other_stage / "file"
            other_staged.write_bytes(b"outside")
            snapshot = {
                "info": {
                    selected: {"name": "synthetic-folder", "path": selected, "type": "dir"},
                    path: metadata(path, data),
                },
                "pages": {selected: [
                    {"offset": 0, "total": 2, "items": [metadata(path, data)]},
                    {"offset": 1, "error": 503},
                ]},
            }
            packet = root / "mcp.json"
            packet.write_text(json.dumps({"before": snapshot, "after": snapshot,
                                         "downloads": {
                                             path: {"local_path": str(staged), "size": len(data)},
                                             other_path: {"local_path": str(other_staged), "size": 7},
                                         }}),
                              encoding="utf-8")
            try:
                before, after = McpSnapshot.load_pair(packet)
                result = DocumentStore(root / "run").sync(selected, before, after=after)
                self.assertFalse(result["complete"])
                self.assertEqual(result["errors"][0]["code"], "service_unavailable")
                self.assertEqual(result["errors"][0]["http_status"], 503)
                self.assertFalse(staged.exists())
                self.assertFalse(stage.exists())
                self.assertTrue(other_staged.exists())
            finally:
                staged.unlink(missing_ok=True)
                try:
                    stage.rmdir()
                except OSError:
                    pass
                other_staged.unlink(missing_ok=True)
                try:
                    other_stage.rmdir()
                except OSError:
                    pass

    def test_mcp_error_codes_are_preserved_without_echoing_url(self):
        sentinel = "https://download.example.invalid/?secret=SYNTHETIC_KEY"
        for response, code, status in (
            ({"code": "download_http_error", "http_status": 503, "detail": sentinel},
             "download_http_error", 503),
            ({"code": "download_tool_unavailable"}, "download_tool_unavailable", None),
        ):
            with self.subTest(response=response):
                try:
                    McpSnapshot._check_error(response)
                except ValueError as error:
                    self.assertEqual(error.code, code)
                    self.assertEqual(error.http_status, status)
                    self.assertNotIn(sentinel, str(error))
                else:
                    self.fail("MCP error did not stop the transfer")

    def test_missing_tool_result_never_falls_back_to_url_or_search(self):
        path = ROOT + "synthetic.txt"
        snapshot = McpSnapshot({"info": {path: metadata(path, b"x")}}, {}, Path.cwd())
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaisesRegex(ValueError, "missing_mcp_download"):
                snapshot.download(path, Path(work) / "out", 1)

    def test_cli_entrypoint_consumes_synthetic_download_file_result(self):
        from borrower_scoring.cli import main

        path, data = ROOT + "synthetic.txt", b"verified synthetic bytes"
        with temporary_workspace() as work:
            root = Path(work)
            stage = Path(tempfile.mkdtemp(prefix="yandex-disk-download-"))
            staged = stage / "file"
            staged.write_bytes(data)
            snapshot = {"info": {path: metadata(path, data)}, "pages": {}}
            packet = root / "mcp.json"
            packet.write_text(json.dumps({"before": snapshot, "after": snapshot,
                                         "downloads": {path: {"local_path": str(staged), "size": len(data)}}}),
                              encoding="utf-8")
            stdout = StringIO()
            with redirect_stdout(stdout):
                status = main(["--run-dir", str(root / "run"), "fetch-documents", "--source", path,
                               "--mcp-input", str(packet)])
            self.assertEqual(status, 0)
            self.assertTrue(json.loads(stdout.getvalue())["complete"])
            self.assertFalse(staged.exists())
            self.assertFalse(stage.exists())

    def test_cli_entrypoint_reports_tool_and_transfer_errors_without_payload(self):
        from borrower_scoring.cli import main

        path, data = ROOT + "synthetic.txt", b"x"
        sentinel = "https://download.example.invalid/?secret=SYNTHETIC_KEY"
        for download, expected, status_value in (
            ({"code": "download_tool_unavailable"}, "download_tool_unavailable", None),
            ({"code": "download_http_error", "http_status": 503, "detail": sentinel},
             "download_http_error", 503),
        ):
            with self.subTest(download=download), temporary_workspace() as work:
                root = Path(work)
                snapshot = {"info": {path: metadata(path, data)}, "pages": {}}
                packet = root / "mcp.json"
                packet.write_text(json.dumps({"before": snapshot, "after": snapshot,
                                             "downloads": {path: download}}), encoding="utf-8")
                stdout = StringIO()
                with redirect_stdout(stdout):
                    status = main(["--run-dir", str(root / "run"), "fetch-documents", "--source", path,
                                   "--mcp-input", str(packet)])
                self.assertEqual(status, 2)
                output = stdout.getvalue()
                manifest = (root / "run" / "documents" / "manifest.json").read_text(encoding="utf-8")
                self.assertIn(expected, output)
                self.assertNotIn(sentinel, output + manifest)
                self.assertNotIn("href", output + manifest)
                self.assertEqual(json.loads(manifest)["errors"][0].get("http_status"), status_value)


if __name__ == "__main__":
    unittest.main()
