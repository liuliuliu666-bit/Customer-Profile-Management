"""本地混合合集：文件夹、Excel、压缩包统一解析、预览和确认建档回归。"""
from hashlib import sha256
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
import tarfile
from pathlib import Path
from threading import Thread
from unittest import TestCase
import zipfile

from backend.app.api.local_case_api import Handler
from backend.app.storage.local_case_store import ApiError, Store
from backend.app.storage.upload_batches import CHUNK_SIZE, UploadBatchStore
from backend.tests.tempdir import temporary_directory
from backend.tests.test_container_documents import xlsx_container
from backend.tests.test_upload_batches import TINY_PNG, sheet_xlsx


def zip_bytes(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, value in entries.items():
            archive.writestr(name, value.encode("utf-8") if isinstance(value, str) else value)
    return buffer.getvalue()


class UploadMixedTest(TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cases = Store(self.root / "store")
        self.cases.add_account("owner", "synthetic-pass")
        self.cases.add_account("other", "synthetic-pass")
        self.user, self.session_token = self.cases.login("owner", "synthetic-pass")
        self.other, _ = self.cases.login("other", "synthetic-pass")
        self.batches = UploadBatchStore(self.cases)

    def create_and_upload(self, payloads, *, root_name="11.4", overrides=None):
        entries = [{"relative_path": path, "size": len(data)} for path, data in payloads.items()]
        body = {"case_type": "own", "root_name": root_name, "note": "混合回归", "entries": entries,
                **(overrides or {})}
        mixed = self.batches.create_mixed(self.user, body)
        by_path = {entry["relative_path"]: entry for entry in mixed["entries"]}
        for path, data in payloads.items():
            entry = by_path[path]
            for offset in range(0, len(data), CHUNK_SIZE):
                block = data[offset:offset + CHUNK_SIZE]
                self.batches.put_mixed_chunk(
                    mixed["token"], entry["token"], offset // CHUNK_SIZE,
                    block, sha256(block).hexdigest(), self.user)
        return mixed

    def test_http_routes_create_upload_preview_and_confirm(self):
        payload = b"Company legal name: ONE LLC\n"
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.store = self.cases
            server.cookie_name = "test"
            server.csrf_cookie_name = "csrf"
            server.frontend_origin = "http://127.0.0.1:5184"
            server.batches = self.batches
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = HTTPConnection(*server.server_address, timeout=5)
            self.addCleanup(connection.close)
            headers = {"Origin": server.frontend_origin, "X-CSRF-Token": "csrf-token",
                       "Cookie": "test=" + self.session_token + "; csrf=csrf-token"}
            try:
                connection.request("POST", "/api/upload-batches/mixed", json.dumps({
                    "case_type": "own", "root_name": "11.4", "note": "路由回归",
                    "entries": [{"relative_path": "11.4/2026110401One LLC/formation.pdf",
                                 "size": len(payload)}],
                }), {**headers, "Content-Type": "application/json"})
                response = connection.getresponse()
                self.assertEqual(response.status, 201)
                mixed = json.loads(response.read())["mixed"]
                entry = mixed["entries"][0]
                connection.request("PUT", "/api/upload-batches/mixed/" + mixed["token"] +
                                   "/entries/" + entry["token"] + "/chunks/0", payload, {
                    **headers, "Content-Type": "application/octet-stream",
                    "X-Chunk-SHA256": sha256(payload).hexdigest(),
                })
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())["entry"]["status"], "uploaded")
                connection.request("POST", "/api/upload-batches/mixed/" + mixed["token"] + "/complete",
                                   b"", headers)
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                preview = json.loads(response.read())["mixed"]
                self.assertEqual(preview["preview"]["summary"]["companies"], 1)
                group = preview["preview"]["cases"][0]
                connection.request("PUT", "/api/upload-batches/mixed/" + mixed["token"] + "/preview",
                                   json.dumps({"cases": [{"folder_key": group["folder_key"],
                                                          "folder_name": "Renamed LLC",
                                                          "file_tokens": [group["files"][0]["token"]]}]}),
                                   {**headers, "Content-Type": "application/json"})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())["mixed"]["preview"]["cases"][0]["folder_name"], "Renamed LLC")
                connection.request("POST", "/api/upload-batches/mixed/" + mixed["token"] + "/confirm",
                                   b"", headers)
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                batch = json.loads(response.read())["batch"]
                self.assertEqual(batch["source"], "mixed")
                self.assertEqual(batch["cases"][0]["folder_name"], "Renamed LLC")
            finally:
                server.shutdown()
                thread.join()

    def test_folder_zip_excel_parse_preview_confirm_and_finalize(self):
        archive = zip_bytes({
            "2026110402Two LLC/formation.pdf": b"Company legal name: TWO LLC\n",
            "2026110402Two LLC/Two LLC——查重.png": TINY_PNG,
        })
        sheet = sheet_xlsx(
            ("One LLC", "OFFICER ONE"),
            header={"A": "公司名", "C": "法人", "M": "Smarty地址查验"},
            images_in=("M",),
        )
        payloads = {
            "11.4/2026110401One LLC/ein.pdf": b"Company legal name: ONE LLC\n",
            "11.4/补充材料.zip": archive,
            "11.4/公司地址表.xlsx": sheet,
        }
        mixed = self.create_and_upload(payloads)
        parsed = self.batches.complete_mixed(mixed["token"], self.user)["mixed"]
        preview = parsed["preview"]
        self.assertEqual(parsed["status"], "parsed")
        self.assertEqual([case["folder_name"] for case in preview["cases"]],
                         ["2026110401One LLC", "2026110402Two LLC"])
        self.assertEqual(preview["sheet"]["rows"], 1)
        self.assertEqual(preview["summary"]["files"], 3)
        origins = [file["origin_path"] for case in preview["cases"] for file in case["files"]]
        self.assertTrue(any("补充材料.zip" in value for value in origins))
        self.assertFalse(any("公司地址表.xlsx" in value for value in origins))

        batch = self.batches.confirm_mixed(mixed["token"], self.user)
        self.assertEqual((batch["source"], batch["source_name"]), ("mixed", "11.4"))
        self.assertEqual(batch["sheet"]["status"], "parsed")
        self.assertEqual(batch["total_cases"], 2)
        first = self.batches.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        second = self.batches.finalize(batch["token"], batch["cases"][1]["token"], self.user)
        self.assertNotEqual(first["case_no"], second["case_no"])
        detail = self.cases.detail(first["case_no"], self.user)
        self.assertEqual([item["kind"] for item in detail["sheet_images"]], ["smarty"])
        self.assertIn("来源混合合集：11.4", detail["case"]["note"])
        completed = self.batches.get(batch["token"], self.user)
        self.assertEqual(completed["status"], "completed")

    def test_pending_company_duplicate_merge_and_preview_adjustment(self):
        duplicate_zip = zip_bytes({"2026110401One LLC/zip.pdf": b"zip material\n"})
        payloads = {
            "11.4/2026110401One LLC/folder.pdf": b"folder material\n",
            "11.4/补充.zip": duplicate_zip,
            "11.4/散落说明.txt": b"loose material\n",
        }
        mixed = self.create_and_upload(payloads)
        preview = self.batches.complete_mixed(mixed["token"], self.user)["mixed"]["preview"]
        self.assertEqual([case["folder_name"] for case in preview["cases"]],
                         ["2026110401One LLC", "2026110401One LLC", "待确认公司"])
        self.assertTrue(any("同名公司分组" in item for item in preview["warnings"]))

        with self.assertRaises(ApiError) as blocked:
            self.batches.confirm_mixed(mixed["token"], self.user)
        self.assertIn("同名公司分组", str(blocked.exception))

        duplicates = [case for case in preview["cases"] if case["folder_name"] == "2026110401One LLC"]
        pending = next(case for case in preview["cases"] if case["folder_name"] == "待确认公司")
        merged = [{
            "folder_key": "merged-one", "folder_name": "2026110401One LLC",
            "file_tokens": [file["token"] for case in duplicates for file in case["files"]],
        }, {
            "folder_key": pending["folder_key"], "folder_name": "待确认公司",
            "file_tokens": [file["token"] for file in pending["files"]],
        }]
        adjusted = self.batches.update_mixed_preview(mixed["token"], {"cases": merged}, self.user)["mixed"]
        self.assertEqual([case["folder_name"] for case in adjusted["preview"]["cases"]],
                         ["2026110401One LLC", "待确认公司"])
        batch = self.batches.confirm_mixed(mixed["token"], self.user)
        self.assertEqual(batch["total_cases"], 2)
        numbers = []
        for group in batch["cases"]:
            numbers.append(self.batches.finalize(batch["token"], group["token"], self.user)["case_no"])
        self.assertEqual(len(set(numbers)), 2)
        self.assertEqual(self.batches.get(batch["token"], self.user)["status"], "completed")

    def test_archive_formats_and_unsafe_archive_exclusion_do_not_block_other_material(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            data = b"Company legal name: TAR LLC\n"
            info = tarfile.TarInfo("2026110403Tar LLC/tar.pdf")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        bad_zip = io.BytesIO()
        with zipfile.ZipFile(bad_zip, "w") as archive:
            archive.writestr("../escape.pdf", b"bad")
        payloads = {
            "11.4/2026110401Folder LLC/folder.pdf": b"folder material\n",
            "11.4/补充.tar.gz": buffer.getvalue(),
            "11.4/坏包.zip": bad_zip.getvalue(),
            "11.4/旧格式.rar": b"not a rar",
        }
        mixed = self.create_and_upload(payloads)
        preview = self.batches.complete_mixed(mixed["token"], self.user)["mixed"]["preview"]
        names = [case["folder_name"] for case in preview["cases"]]
        self.assertIn("2026110403Tar LLC", names)
        self.assertTrue(any("坏包.zip" in item["path"] for item in preview["excluded"]))
        self.assertTrue(any("旧格式.rar" in item["path"] for item in preview["excluded"]))
        self.assertIn("2026110401Folder LLC", names)

    def test_excel_inside_company_folder_extracts_embedded_media(self):
        workbook = xlsx_container()
        payloads = {"11.4/2026110401One LLC/公司表.xlsx": workbook}
        mixed = self.create_and_upload(payloads)
        preview = self.batches.complete_mixed(mixed["token"], self.user)["mixed"]["preview"]
        self.assertEqual(len(preview["cases"]), 1)
        case = preview["cases"][0]
        self.assertEqual(case["folder_name"], "2026110401One LLC")
        # 原工作簿保留为证据，同时提取内嵌截图；不能把公司目录内的表格误当成全局地址表。
        self.assertIsNone(preview["sheet"])
        self.assertGreaterEqual(case["file_count"], 2)
        self.assertTrue(any(file["original_name"].endswith(".xlsx") for file in case["files"]))
        self.assertTrue(any(file["original_name"].endswith(".png") for file in case["files"]))
