"""ZIP 单文件容器上传：安全展开、公司分组、预览、确认和结果复用。"""
from hashlib import sha256
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
from pathlib import Path
import stat
from threading import Thread
from unittest.mock import patch
import zipfile
from unittest import TestCase

from backend.app.api.local_case_api import Handler
from backend.app.storage import container_archive
from backend.app.storage.local_case_store import ApiError, Store
from backend.app.storage.upload_batches import CHUNK_SIZE, UploadBatchStore
from backend.tests.tempdir import temporary_directory
from backend.tests.test_upload_batches import SHEET_HEADER, TINY_PNG, sheet_xlsx


def zip_bytes(entries, compression=zipfile.ZIP_DEFLATED):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, value in entries.items() if isinstance(entries, dict) else entries:
            archive.writestr(name, value.encode("utf-8") if isinstance(value, str) else value)
    return buffer.getvalue()


class UploadContainerTest(TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cases = Store(self.root / "store")
        self.cases.add_account("owner", "synthetic-pass")
        self.cases.add_account("other", "synthetic-pass")
        self.user, _ = self.cases.login("owner", "synthetic-pass")
        self.other, _ = self.cases.login("other", "synthetic-pass")
        self.store = UploadBatchStore(self.cases)

    def upload(self, data, name="11.4.zip", **overrides):
        body = {"name": name, "size": len(data), "case_type": "own", "note": "容器回归", **overrides}
        container = self.store.create_container(self.user, body)
        token = container["token"]
        chunks = max(1, (len(data) + CHUNK_SIZE - 1) // CHUNK_SIZE)
        for index in range(chunks):
            part = data[index * CHUNK_SIZE:(index + 1) * CHUNK_SIZE]
            self.store.put_container_chunk(token, index, part, sha256(part).hexdigest(), self.user)
        return self.store.complete_container(token, self.user)["container"]

    def test_zip_container_groups_companies_previews_and_reuses_batch_pipeline(self):
        first = "外包公司自有/11.4/2026110401Bushstone Meridian Advisory LLC"
        second = "外包公司自有/11.4/2026110402Vashell Crest Business Services LLC"
        source = zip_bytes({
            f"{first}/Bushstone——ein.pdf": b"Company legal name: BUSHSTONE LLC\n",
            f"{first}/Bushstone——查重.png": TINY_PNG + b"1",
            f"{first}/Bushstone——地址查验.png": TINY_PNG + b"2",
            f"{first}/Bushstone——街景.png": TINY_PNG + b"3",
            f"{first}/Bushstone——空文件.txt": b"",
            f"{first}/共享材料.txt": b"DUPLICATE ACROSS COMPANIES\n",
            f"{second}/Vashell——公司章程.pdf": b"Company legal name: VASHELL LLC\n",
            f"{second}/共享材料.txt": b"DUPLICATE ACROSS COMPANIES\n",
            "外包公司自有/11.4/__MACOSX/._ignored.png": b"ignored",
            "外包公司自有/11.4/tool.exe": b"MZ",
            "外包公司自有/11.4/nested.zip": b"nested",
            "外包公司自有/11.4/root-readme.txt": b"not assigned",
        })
        preview = self.upload(source)
        self.assertEqual(preview["status"], "parsed")
        shown = preview["preview"]
        self.assertEqual(shown["summary"]["companies"], 2)
        self.assertEqual(shown["summary"]["files"], 8)
        self.assertEqual(shown["summary"]["problem_files"], 1)
        self.assertEqual(shown["summary"]["has_company_sheet"], False)
        self.assertGreaterEqual(shown["summary"]["duplicate_files"], 1)
        self.assertEqual([case["folder_name"] for case in shown["cases"]],
                         ["2026110401Bushstone Meridian Advisory LLC",
                          "2026110402Vashell Crest Business Services LLC"])
        first_case = shown["cases"][0]
        self.assertEqual(first_case["folder_key"], first)
        self.assertEqual({item["relative_path"] for item in first_case["files"]},
                         {"Bushstone——ein.pdf", "Bushstone——地址查验.png", "Bushstone——查重.png",
                          "Bushstone——街景.png", "Bushstone——空文件.txt", "共享材料.txt"})
        by_name = {item["original_name"]: item for item in first_case["files"]}
        self.assertEqual(by_name["Bushstone——地址查验.png"]["sheet_kind"], "smarty")
        self.assertEqual(by_name["Bushstone——查重.png"]["sheet_kind"], "duplicate_check")
        self.assertEqual(by_name["Bushstone——街景.png"]["sheet_kind"], "street_view")
        self.assertEqual(by_name["Bushstone——空文件.txt"]["status"], "problem")
        excluded_paths = {item["path"] for item in shown["excluded"]}
        self.assertIn("外包公司自有/11.4/__MACOSX/._ignored.png", excluded_paths)
        self.assertIn("外包公司自有/11.4/tool.exe", excluded_paths)
        self.assertIn("外包公司自有/11.4/nested.zip", excluded_paths)
        self.assertIn("外包公司自有/11.4/root-readme.txt", excluded_paths)
        self.assertTrue(any("共享材料.txt" in path for item in shown["duplicates"] for path in item["paths"]))

        batch = self.store.confirm_container(preview["token"], self.user)
        self.assertEqual(batch["source"], "container")
        self.assertEqual(batch["source_name"], "11.4.zip")
        self.assertEqual(batch["status"], "uploading")
        self.assertEqual(batch["total_cases"], 2)
        self.assertEqual(batch["total_files"], 8)
        self.assertEqual(batch["sheet"], None)
        first_group = batch["cases"][0]
        second_group = batch["cases"][1]
        self.assertEqual([item["status"] for item in first_group["files"]].count("uploaded"), 5)
        self.assertEqual([item["status"] for item in first_group["files"]].count("problem"), 1)
        # 确认导入是幂等的，不会重复建组。
        again = self.store.confirm_container(preview["token"], self.user)
        self.assertEqual(again["token"], batch["token"])
        self.assertEqual(again["total_cases"], 2)

        receipt = self.store.finalize(batch["token"], first_group["token"], self.user)
        self.assertEqual(receipt["status"], "queued")
        detail = self.cases.detail(receipt["case_no"], self.user)
        self.assertEqual(detail["case"]["doc_count"], 5)
        kinds = {item["kind"] for item in detail["sheet_images"]}
        self.assertEqual(kinds, {"smarty", "street_view", "duplicate_check"})
        self.assertTrue((self.cases.sheet_image_dir(receipt["case_no"]) / "smarty截图.png").exists())
        second_receipt = self.store.finalize(batch["token"], second_group["token"], self.user)
        self.assertEqual(second_receipt["status"], "queued")
        self.assertNotEqual(receipt["case_no"], second_receipt["case_no"])
        self.assertEqual(self.store.get(batch["token"], self.user)["status"], "completed")

    def test_container_company_sheet_is_parsed_and_prefix_matches_sheet_row(self):
        header = dict(SHEET_HEADER, **{"B": "地址", "D": "信誉分", "E": "电话"})
        sheet = sheet_xlsx(("One LLC", "OFFICER ONE"), header=header,
                           images_in=(("M", "N", "O"),),
                           extra={("B", 2): "1 One Way", ("D", 2): "720", ("E", 2): "(555) 010-0000"})
        source = zip_bytes({
            "11.4/2026110401One LLC/formation.txt": b"Company legal name: ONE LLC\n",
            "11.4/2026110401One LLC/extra.txt": b"Additional material\n",
            "11.4/公司地址表.xlsx": sheet,
        })
        preview = self.upload(source)
        shown = preview["preview"]
        self.assertTrue(shown["summary"]["has_company_sheet"])
        self.assertEqual(shown["sheet"]["rows"], 1)
        batch = self.store.confirm_container(preview["token"], self.user)
        self.assertEqual(batch["sheet"]["status"], "parsed")
        group = batch["cases"][0]
        receipt = self.store.finalize(batch["token"], group["token"], self.user)
        detail = self.cases.detail(receipt["case_no"], self.user)
        self.assertEqual(detail["case"]["credit_score"], "720")
        self.assertEqual(detail["case"]["address"], "1 One Way")
        self.assertEqual(detail["case"]["phone"], "(555) 010-0000")
        self.assertEqual({item["kind"] for item in detail["sheet_images"]},
                         {"smarty", "street_view", "duplicate_check"})

        mismatch = zip_bytes({"11.4/Unmatched LLC/formation.txt": b"Unknown company\n",
                              "11.4/公司地址表.xlsx": sheet})
        with self.assertRaises(ApiError) as blocked:
            self.upload(mismatch, name="mismatch.zip")
        self.assertEqual(blocked.exception.status, 422)
        self.assertIn("未匹配公司地址表", str(blocked.exception))

    def test_container_rejects_unsafe_paths_encrypted_archives_and_oversized_declarations(self):
        with self.assertRaises(ApiError) as unsafe:
            self.upload(zip_bytes({"../evil.txt": b"x"}))
        self.assertEqual(unsafe.exception.status, 422)
        self.assertIn("越界", str(unsafe.exception))

        absolute = zip_bytes({"C:/evil.txt": b"x"})
        with self.assertRaises(ApiError) as absolute_error:
            self.upload(absolute, name="absolute.zip")
        self.assertIn("绝对路径", str(absolute_error.exception))

        info = zipfile.ZipInfo("link.txt")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        _, problem = container_archive._normalize_member(info)
        self.assertIn("符号链接", problem)

        encrypted = bytearray(zip_bytes({"normal.txt": b"secret"}))
        central = encrypted.find(b"PK\x01\x02")
        self.assertGreater(central, 0)
        encrypted[central + 8] = 1
        encrypted[central + 9] = 0
        with self.assertRaises(ApiError) as locked:
            self.upload(bytes(encrypted), name="locked.zip")
        self.assertIn("加密", str(locked.exception))

        with patch.object(container_archive, "MAX_EXPANDED_BYTES", 10):
            with self.assertRaises(ApiError) as huge:
                self.upload(zip_bytes({"too-big.txt": b"x" * 20}), name="huge.zip")
        self.assertIn("解压后总大小", str(huge.exception))

        with self.assertRaises(ApiError) as size_cap:
            self.store.create_container(self.user, {
                "name": "too-big.zip", "size": container_archive.MAX_ARCHIVE_BYTES + 1, "case_type": "own"})
        self.assertEqual(size_cap.exception.status, 400)

    def test_flat_container_marks_single_pending_group_and_invalid_root_sheet(self):
        source = zip_bytes({
            "11.4/Acme Holdings/a.txt": b"Acme material",
            "11.4/Beta Group/b.txt": b"Beta material",
            "11.4/不是地址表.xlsx": b"not a workbook",
        })
        preview = self.upload(source, name="flat.zip")
        shown = preview["preview"]
        self.assertEqual(shown["summary"]["companies"], 2)
        self.assertEqual([case["folder_name"] for case in shown["cases"]], ["Acme Holdings", "Beta Group"])
        self.assertFalse(shown["summary"]["has_company_sheet"])
        self.assertTrue(any("不是可解析的公司地址表" in item["reason"] for item in shown["excluded"]))
        self.assertTrue(any("xlsx/xlsm" in warning for warning in shown["warnings"]))

        flat = zip_bytes({"a.txt": b"one", "b.txt": b"two"})
        flat_shown = self.upload(flat, name="only-files.zip")["preview"]
        self.assertEqual(flat_shown["summary"]["companies"], 1)
        self.assertEqual(flat_shown["cases"][0]["folder_name"], "待确认公司")
        self.assertIn("未发现公司目录", " ".join(flat_shown["warnings"]))

        prefixed = zip_bytes({
            "Alpha LLC——ein.pdf": b"%PDF-1.4\nalpha\n%%EOF\n",
            "Alpha LLC——查重.png": TINY_PNG,
            "Beta LLC——ein.pdf": b"%PDF-1.4\nbeta\n%%EOF\n",
            "Beta LLC——查重.png": TINY_PNG,
        })
        prefixed_shown = self.upload(prefixed, name="prefixed.zip")["preview"]
        self.assertEqual([case["folder_name"] for case in prefixed_shown["cases"]], ["Alpha LLC", "Beta LLC"])
        self.assertEqual([case["file_count"] for case in prefixed_shown["cases"]], [2, 2])
        self.assertIn("按文件名公司前缀", " ".join(prefixed_shown["warnings"]))

        dated = zip_bytes({"20261104/Acme/a.txt": b"one", "20261104/Beta/b.txt": b"two"})
        dated_shown = self.upload(dated, name="dated.zip")["preview"]
        self.assertEqual([case["folder_name"] for case in dated_shown["cases"]], ["Acme", "Beta"])

    def test_nested_zip_expands_one_level_and_limits_depth(self):
        inner = zip_bytes({
            "11.4/Alpha LLC/a.txt": b"Alpha material",
            "11.4/Beta LLC/b.txt": b"Beta material",
            "deeper.zip": b"not further expanded",
        })
        outer = zip_bytes({"batch/companies.zip": inner})
        preview = self.upload(outer, name="nested.zip")
        shown = preview["preview"]
        self.assertEqual([case["folder_name"] for case in shown["cases"]], ["Alpha LLC", "Beta LLC"])
        self.assertIn("已自动展开 1 个嵌套 ZIP", " ".join(shown["warnings"]))
        deeper = [item for item in shown["excluded"] if item["path"].endswith("companies/deeper.zip")]
        self.assertTrue(deeper)
        self.assertIn("最多展开 1 层", deeper[0]["reason"])

    def test_nested_zip_rejects_unsafe_member_paths(self):
        inner = zip_bytes({"../evil.txt": b"x"})
        outer = zip_bytes({"companies.zip": inner})
        with self.assertRaises(ApiError) as blocked:
            self.upload(outer, name="unsafe-nested.zip")
        self.assertEqual(blocked.exception.status, 422)
        self.assertIn("嵌套 ZIP", str(blocked.exception))
        self.assertIn("越界", str(blocked.exception))

    def test_container_preview_groups_can_be_renamed_and_files_moved(self):
        source = zip_bytes({
            "11.4/Alpha LLC/a.txt": b"alpha one",
            "11.4/Alpha LLC/a2.txt": b"alpha two",
            "11.4/Beta LLC/b.txt": b"beta one",
            "11.4/Beta LLC/b2.txt": b"beta two",
        })
        container = self.upload(source, name="groups.zip")
        preview = container["preview"]
        by_name = {case["folder_name"]: [item["token"] for item in case["files"]] for case in preview["cases"]}
        cases = [
            {"folder_key": "11.4/Alpha LLC", "folder_name": "Alpha Holdings",
             "file_tokens": [*by_name["Alpha LLC"], by_name["Beta LLC"][0]]},
            {"folder_key": "custom-beta", "folder_name": "Beta Records",
             "file_tokens": [by_name["Beta LLC"][1]]},
        ]
        updated = self.store.update_container_preview(container["token"], {"cases": cases}, self.user)
        shown = updated["preview"]
        self.assertEqual([(case["folder_name"], case["file_count"]) for case in shown["cases"]],
                         [("Alpha Holdings", 3), ("Beta Records", 1)])
        with self.assertRaises(ApiError) as incomplete:
            self.store.update_container_preview(container["token"], {"cases": cases[:1]}, self.user)
        self.assertEqual(incomplete.exception.status, 400)
        batch = self.store.confirm_container(container["token"], self.user)
        self.assertEqual([(case["folder_name"], case["file_count"]) for case in batch["cases"]],
                         [("Alpha Holdings", 3), ("Beta Records", 1)])
        receipt = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        self.assertEqual(self.cases.detail(receipt["case_no"], self.user)["case"]["doc_count"], 3)

    def test_container_chunks_resume_validate_owner_and_are_visible_only_to_owner(self):
        data = b"x" * (CHUNK_SIZE + 9)
        container = self.store.create_container(self.user, {"name": "multi.zip", "size": len(data), "case_type": "client"})
        token = container["token"]
        with self.assertRaises(ApiError) as missing:
            self.store.get_container(token, self.other)
        self.assertEqual(missing.exception.status, 404)
        with self.assertRaises(ApiError) as no_chunks:
            self.store.complete_container(token, self.user)
        self.assertEqual(no_chunks.exception.status, 409)
        head = data[:CHUNK_SIZE]
        with self.assertRaises(ApiError) as bad_hash:
            self.store.put_container_chunk(token, 0, head, "0" * 64, self.user)
        self.assertEqual(bad_hash.exception.status, 400)
        self.store.put_container_chunk(token, 0, head, sha256(head).hexdigest(), self.user)
        state = self.store.get_container(token, self.user)
        self.assertEqual(state["missing_chunks"], [1])
        self.assertEqual(state["uploaded_chunks"], 1)
        with self.assertRaises(ApiError) as other_write:
            self.store.put_container_chunk(token, 1, data[CHUNK_SIZE:], sha256(data[CHUNK_SIZE:]).hexdigest(), self.other)
        self.assertEqual(other_write.exception.status, 404)
        tail = data[CHUNK_SIZE:]
        self.store.put_container_chunk(token, 1, tail, sha256(tail).hexdigest(), self.user)
        self.assertEqual(self.store.get_container(token, self.user)["status"], "uploaded")
        self.assertEqual(self.store.list_containers(self.user)["items"][0]["token"], token)
        self.assertEqual(self.store.list_containers(self.other)["items"], [])



class UploadContainerHTTPTest(TestCase):
    def test_http_routes_upload_preview_and_confirm(self):
        with temporary_directory() as temp:
            store = Store(Path(temp))
            store.add_account("owner", "synthetic-pass")
            _, session_token = store.login("owner", "synthetic-pass")
            archive = zip_bytes({"11.4/2026110401One LLC/formation.txt": b"Company legal name: ONE LLC\n"})
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.store = store
                server.cookie_name = "test"
                server.csrf_cookie_name = "csrf"
                server.frontend_origin = "http://127.0.0.1:5184"
                server.batches = UploadBatchStore(store)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                connection = HTTPConnection(*server.server_address, timeout=5)
                self.addCleanup(connection.close)
                base_headers = {
                    "Origin": server.frontend_origin,
                    "X-CSRF-Token": "csrf-token",
                    "Cookie": "test=" + session_token + "; csrf=csrf-token",
                }
                try:
                    connection.request("POST", "/api/upload-batches/containers", json.dumps({
                        "name": "11.4.zip", "size": len(archive), "case_type": "own"
                    }), {**base_headers, "Content-Type": "application/json"})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 201)
                    container = json.loads(response.read())["container"]
                    connection.request("PUT", "/api/upload-batches/containers/" + container["token"] + "/chunks/0", archive, {
                        **base_headers, "Content-Type": "application/octet-stream",
                        "X-Chunk-SHA256": sha256(archive).hexdigest(),
                    })
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.loads(response.read())["container"]["status"], "uploaded")
                    connection.request("POST", "/api/upload-batches/containers/" + container["token"] + "/complete",
                                       b"", base_headers)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    preview = json.loads(response.read())["container"]
                    self.assertEqual(preview["preview"]["summary"]["companies"], 1)
                    source_case = preview["preview"]["cases"][0]
                    connection.request(
                        "PUT", "/api/upload-batches/containers/" + container["token"] + "/preview",
                        json.dumps({"cases": [{"folder_key": source_case["folder_key"],
                                               "folder_name": "Renamed LLC",
                                               "file_tokens": [item["token"] for item in source_case["files"]]}]}),
                        {**base_headers, "Content-Type": "application/json"})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    renamed = json.loads(response.read())["container"]
                    self.assertEqual(renamed["preview"]["cases"][0]["folder_name"], "Renamed LLC")
                    connection.request("POST", "/api/upload-batches/containers/" + container["token"] + "/confirm",
                                       b"", base_headers)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    batch = json.loads(response.read())["batch"]
                    self.assertEqual(batch["source"], "container")
                    self.assertEqual(batch["cases"][0]["folder_name"], "Renamed LLC")
                    self.assertEqual(batch["cases"][0]["files"][0]["status"], "uploaded")
                finally:
                    server.shutdown()
                    thread.join()
