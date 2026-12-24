"""批量入档协议的存储级回归：分片校验、续传、逐案终结、幂等与配额。"""
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
import base64
import io
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import zipfile
from backend.tests.tempdir import temporary_directory
from unittest import TestCase

from backend.app.storage.local_case_store import ApiError, Store
from backend.app import storage_guard
from backend.app.storage.upload_batches import CHUNK_SIZE, UploadBatchStore

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def sheet_xlsx(*rows, header=None, images_in=None, image_texts=None, extra=None):
    """最小 WPS 地址表：A 列公司名、C 列法人、M 列一张 DISPIMG 内嵌图。

    header: 表头行文字（按列位，如 {"M": "地址查验", ...}）；None 表示无表头。
    images_in: 每行图片所在列的覆写（如 (("L", "M", "N"),)），模拟列漂移；
    每个元组是该行全部截图列，不传则每行只有 M 列一张图。
    image_texts: {kind: 文本}——把该行图片字节写成文本（供 FakeOCR 读取），
    未提供的 kind 仍写 TINY_PNG。
    extra: {(列, 行序号): 文字}——补充数据单元格（地址/信誉分/联系信息等）。
    """
    buffer = io.BytesIO()
    shared = ["公司名", "法人"] + [value for row in rows for value in row[:2]]
    if extra:
        shared.extend(sorted({text for text in extra.values() if text not in shared}))
    body = []
    image_ids = []
    if header:
        for text in header.values():
            if text not in shared:
                shared.append(text)
        cells = "".join(f'<c r="{column}1" t="s"><v>{shared.index(text)}</v></c>'
                        for column, text in header.items())
        body.append(f'<row r="1">{cells}</row>')
    for position, row in enumerate(rows, 2):
        name_index = 2 + (position - 2) * 2
        image_cells = []
        columns = (images_in[position - 2] if images_in else ("M",))
        if isinstance(columns, str):
            columns = (columns,)
        kinds = ("smarty", "street_view", "duplicate_check")
        for offset, column in enumerate(columns):
            image_id = f"ID_{position:030d}{offset:02d}"
            image_cells.append(
                f'<c r="{column}{position}" t="str">'
                f'<f>_xlfn.DISPIMG(&quot;{image_id}&quot;,1)</f>'
                f'<v>=DISPIMG(&quot;{image_id}&quot;,1)</v></c>')
            kind = kinds[offset % len(kinds)] if image_texts else None
            if kind and kind not in image_texts:
                kind = None
            image_ids.append((image_id, kind))
        extra_cells = "".join(
            f'<c r="{column}{position}" t="s"><v>{shared.index(text)}</v></c>'
            for (column, row_no), text in sorted((extra or {}).items()) if row_no == position)
        body.append(f'<row r="{position}">'
                    f'<c r="A{position}" t="s"><v>{name_index}</v></c>'
                    f'<c r="C{position}" t="s"><v>{name_index + 1}</v></c>'
                    + extra_cells + "".join(image_cells) + '</row>')
    cellimages = "".join(
        f'<etc:cellImage><xdr:pic><xdr:nvPicPr><xdr:cNvPr id="{position}" name="{image_id}"/>'
        f'</xdr:nvPicPr><xdr:blipFill><a:blip r:embed="rId{position}"/></xdr:blipFill></xdr:pic></etc:cellImage>'
        for position, (image_id, _) in enumerate(image_ids, 2))
    image_rels = "".join(f'<Relationship Id="rId{position}" Target="media/image{position}.png"/>'
                         for position in range(2, 2 + len(image_ids)))
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/sharedStrings.xml",
                         '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                         + "".join(f"<si><t>{value}</t></si>" for value in shared) + "</sst>")
        archive.writestr("xl/workbook.xml",
                         '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
                         ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                         '<sheets><sheet name="Sheet1" r:id="rId1"/></sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels",
                         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        archive.writestr("xl/worksheets/sheet1.xml",
                         '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                         "<sheetData>" + "".join(body) + "</sheetData></worksheet>")
        archive.writestr("xl/cellimages.xml",
                         '<etc:cellImages xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"'
                         ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
                         ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
                         ' xmlns:etc="http://www.wps.cn/officeDocument/2017/etCustomData">'
                         + cellimages + "</etc:cellImages>")
        archive.writestr("xl/_rels/cellimages.xml.rels",
                         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         + image_rels + "</Relationships>")
        for position, (image_id, kind) in enumerate(image_ids, 2):
            content = (image_texts.get(kind, TINY_PNG) if kind and image_texts else TINY_PNG)
            archive.writestr(f"xl/media/image{position}.png", content)
    return buffer.getvalue()


# 目录名 One/Two 按公司名与表格行对齐；行序决定档案编号。
# 表头 + 三列截图齐全：模拟真实地址表（列自适应解析零告警的常态）。
SHEET_HEADER = {"A": "公司名", "C": "法人", "M": "Smarty地址查验", "N": "街景截图", "O": "公司查重"}
SHEET = sheet_xlsx(("One", "OFFICER ONE"), ("Two", "OFFICER TWO"),
                   header=SHEET_HEADER, images_in=(("M", "N", "O"),) * 2)
SHEET_ENTRY = {"name": "99公司地址.xlsx", "size": len(SHEET)}


def manifest(*folders):
    return {"note": "回归", "case_type": "client", "company_sheet": dict(SHEET_ENTRY), "cases": [
        {"folder_key": key, "folder_name": name, "files": [
            {"name": "formation.txt", "relative_path": f"{key}/formation.txt", "size": len(CONTENTS[key]),
             "mime": "text/plain"}]}
        for key, name in folders]}


def with_sheet(body):
    body.setdefault("company_sheet", dict(SHEET_ENTRY))
    return body


CONTENTS = {f"Batch/{name}": f"Company legal name: {name.upper()} LLC\n".encode() for name in ("One", "Two")}


class UploadBatchTest(TestCase):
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

    def create(self, body=None):
        return self.create_batch(body or manifest(("Batch/One", "One"), ("Batch/Two", "Two")))

    def create_batch(self, body):
        batch = self.store.create(self.user, with_sheet(body))
        self.push_sheet(batch["token"])
        return self.store.get(batch["token"], self.user)

    def push_sheet(self, batch_token):
        self.store.put_sheet_chunk(batch_token, 0, SHEET, sha256(SHEET).hexdigest(), self.user)
        self.store.complete_sheet(batch_token, self.user)

    def upload(self, batch, group):
        file = next(file for file in group["files"] if file["size"])
        data = CONTENTS[group["folder_key"]]
        self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        return self.store.complete(batch["token"], file["token"], self.user)["file"]

    def test_finalize_requires_parsed_company_sheet(self):
        batch = self.store.create(self.user, manifest(("Batch/One", "One")))
        self.upload(batch, batch["cases"][0])
        with self.assertRaises(ApiError) as blocked:
            self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        self.assertIn("公司地址表", str(blocked.exception))

    def test_folder_collection_without_sheet_orders_cases_and_archives_folder_screenshots(self):
        first_key = "11.4/2026110401Bushstone Meridian Advisory LLC"
        second_key = "11.4/2026110402Vashell Crest Business Services LLC"
        first_images = {
            "Bushstone Meridian Advisory LLC——查重.png": TINY_PNG + b"1",
            "Bushstone Meridian Advisory LLC——地址查验.png": TINY_PNG + b"2",
            "Bushstone Meridian Advisory LLC——街景.png": TINY_PNG + b"3",
        }
        first_pdf = b"Company legal name: BUSHSTONE LLC\n"
        second_pdf = b"Company legal name: VASHELL LLC\n"
        body = {
            "note": "合集回归", "case_type": "client", "source": "collection",
            "cases": [
                {"folder_key": first_key, "folder_name": first_key.split("/", 1)[1], "files": [
                    *[{"name": name, "relative_path": name, "size": len(data), "mime": "image/png"}
                      for name, data in first_images.items()],
                    {"name": "Bushstone——ein.pdf", "relative_path": "Bushstone——ein.pdf",
                     "size": len(first_pdf), "mime": "application/pdf"},
                ]},
                {"folder_key": second_key, "folder_name": second_key.split("/", 1)[1], "files": [
                    {"name": "Vashell——ein.pdf", "relative_path": "Vashell——ein.pdf",
                     "size": len(second_pdf), "mime": "application/pdf"},
                ]},
            ],
        }
        batch = self.store.create(self.user, body)
        self.assertEqual(batch["source"], "collection")
        self.assertEqual(batch["source_name"], "11.4")
        self.assertIsNone(batch["sheet"])
        self.assertEqual(batch["total_cases"], 2)

        first_group, second_group = batch["cases"]
        payloads = {**first_images, "Bushstone——ein.pdf": first_pdf,
                    "Vashell——ein.pdf": second_pdf}
        for group in (first_group, second_group):
            for file in group["files"]:
                data = payloads[file["original_name"]]
                self.store.put_chunk(batch["token"], file["token"], 0, data,
                                     sha256(data).hexdigest(), self.user)
                self.store.complete(batch["token"], file["token"], self.user)
        first = self.store.finalize(batch["token"], first_group["token"], self.user)
        second = self.store.finalize(batch["token"], second_group["token"], self.user)
        self.assertNotEqual(first["case_no"], second["case_no"])
        self.assertEqual(self.store.get(batch["token"], self.user)["status"], "completed")
        detail = self.cases.detail(first["case_no"], self.user)
        self.assertEqual(detail["case"]["doc_count"], 4)
        self.assertEqual({item["kind"] for item in detail["sheet_images"]},
                         {"duplicate_check", "smarty", "street_view"})
        self.assertIn("来源文件夹合集：11.4", detail["case"]["note"])

        with self.assertRaises(ApiError) as blocked:
            self.store.create(self.user, {**body, "source": "folder"})
        self.assertIn("公司地址表", str(blocked.exception))

    def test_delete_batch_rejects_active_upload_task(self):
        batch = self.create()
        archive_batch_id = batch["archive_batch_id"]
        with self.assertRaises(ApiError) as blocked:
            self.cases.delete_case_batch(self.user, archive_batch_id)
        self.assertEqual(blocked.exception.status, 409)
        self.assertIn("上传任务", str(blocked.exception))
        self.store.delete(batch["token"], self.user)
        result = self.cases.delete_case_batch(self.user, archive_batch_id)
        self.assertTrue(result["deleted"])
        self.assertEqual(result["deleted_cases"], [])

    def test_batch_upload_sets_custom_daily_archive_and_batch_names(self):
        from backend.app.storage import case_batches
        body = manifest(("Batch/One", "One"))
        body.update(batch_name="合同客户小档案", archive_name="合同客户大档案")
        batch = self.create(body)
        own_body = manifest(("Batch/Two", "Two"))
        own_body.update(case_type="own", batch_name="合同自有小档案", archive_name="后到不回写")
        own_batch = self.create(own_body)
        self.assertNotEqual(own_batch["archive_batch_id"], batch["archive_batch_id"])
        listed = case_batches.list_for_user(self.cases, self.user)
        items = {row["id"]: row for row in listed["items"]}
        self.assertEqual(items[batch["archive_batch_id"]]["name"], "合同客户小档案")
        self.assertEqual(items[batch["archive_batch_id"]]["case_type"], "client")
        self.assertEqual(items[own_batch["archive_batch_id"]]["name"], "合同自有小档案")
        self.assertEqual(items[own_batch["archive_batch_id"]]["case_type"], "own")
        self.assertEqual(len(listed["days"]), 1)
        self.assertEqual(listed["days"][0]["name"], "合同客户大档案")
        self.assertEqual(listed["days"][0]["custom_name"], "合同客户大档案")
        self.assertEqual(listed["days"][0]["batch_count"], 2)

    def test_company_sheet_rows_match_by_name_and_carry_contact(self):
        """档案与地址表行按法人/公司名精确对齐（与终结顺序无关）：
        目录名大小写、空白与标点差异不影响命中；信誉分与地址/电话/邮箱/
        密码/州密码随匹配行入档。"""
        from backend.app.services import company_sheet

        def values_for(folder_name):
            key = company_sheet.normalize_name(folder_name)
            table = {"maryannjones": ("Beta LLC", "664", "10 Beta Rd", "(555) 020-0000",
                                      "beta@example.com", "pw-beta", "state-beta"),
                     "johnsmith": ("Alpha LLC", "645", "1 Alpha Way", "(555) 010-0000",
                                   "alpha@example.com", "pw-alpha", "state-alpha"),
                     "betallc": ("Beta LLC", "664", "10 Beta Rd", "(555) 020-0000",
                                 "beta@example.com", "pw-beta", "state-beta")}
            return table[key]

        rows = (("Alpha LLC", "JOHN Smith"), ("Beta LLC", "mary-ann jones"))
        header = dict(SHEET_HEADER, **{"B": "地址", "D": "信誉分", "E": "电话",
                                       "G": "邮箱", "H": "密码", "I": "州密码"})
        extra = {("B", 2): "1 Alpha Way", ("B", 3): "10 Beta Rd",
                 ("D", 2): "645", ("D", 3): "664",
                 ("E", 2): "(555) 010-0000", ("E", 3): "(555) 020-0000",
                 ("G", 2): "alpha@example.com", ("G", 3): "beta@example.com",
                 ("H", 2): "pw-alpha", ("H", 3): "pw-beta",
                 ("I", 2): "state-alpha", ("I", 3): "state-beta"}
        sheet = sheet_xlsx(*rows, header=header, images_in=(("M", "N", "O"),) * 2, extra=extra)
        body = {"note": "回归", "case_type": "client", "cases": [
            {"folder_key": f"Batch/{name}", "folder_name": name, "files": [
                {"name": "formation.txt", "relative_path": f"Batch/{name}/formation.txt",
                 "size": len(CONTENTS["Batch/One"]), "mime": "text/plain"}]}
            # 目录名带大小写/空白/符号差异：两个按法人名命中、一个按公司名命中。
            for name in ("  mary-ann  jones ", "JOHN--SMITH", "beta llc.")]}
        batch = self.store.create(self.user, {**body, "company_sheet":
                                              {"name": "地址表.xlsx", "size": len(sheet)}})
        self.store.put_sheet_chunk(batch["token"], 0, sheet, sha256(sheet).hexdigest(), self.user)
        self.store.complete_sheet(batch["token"], self.user)
        batch = self.store.get(batch["token"], self.user)
        self.assertTrue(batch["archive_batch_id"])
        for group in batch["cases"]:
            expected = values_for(group["folder_name"])
            credit, address, phone, email, password, state = expected[1:]
            file = group["files"][0]
            data = CONTENTS["Batch/One"]
            self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
            receipt = self.store.finalize(batch["token"], group["token"], self.user)
            detail = self.cases.detail(receipt["case_no"], self.user)["case"]
            self.assertEqual(detail["batch_id"], batch["archive_batch_id"])
            self.assertEqual(detail["credit_score"], credit)
            self.assertEqual(detail["address"], address)
            self.assertEqual(detail["phone"], phone)
            self.assertEqual(detail["email"], email)
            self.assertEqual(detail["password"], password)
            self.assertEqual(detail["state_password"], state)
            # 表行法人名留档：识别未出法人时进度表法人列用它兜底。
            self.assertEqual(detail["sheet_officer"], {"maryannjones": "mary-ann jones",
                                                       "johnsmith": "JOHN Smith",
                                                       "betallc": "mary-ann jones"}[company_sheet.normalize_name(group["folder_name"])])
            # 截图随匹配行入档：三张地址表截图不串行（Beta 行不给 Alpha 档案）。
            images = self.cases.company_sheet_images(receipt["case_no"])
            self.assertEqual([item["kind"] for item in images],
                             ["smarty", "street_view", "duplicate_check"])

    def test_finalize_rejects_folder_without_matching_sheet_row(self):
        """目录名在地址表里找不到任何法人/公司行：409 拒绝建档，档案数不变。"""
        rows = (("One", "OFFICER ONE"), ("Two", "OFFICER TWO"))
        sheet = sheet_xlsx(*rows, header=SHEET_HEADER, images_in=(("M", "N", "O"),) * 2)
        CONTENTS["Batch/Other"] = b"Company legal name: OTHER LLC\n"
        body = {"note": "回归", "case_type": "client", "cases": [
            {"folder_key": "Batch/Other", "folder_name": "Other Company", "files": [
                {"name": "formation.txt", "relative_path": "Batch/Other/formation.txt",
                 "size": len(CONTENTS["Batch/Other"]), "mime": "text/plain"}]}]}
        batch = self.store.create(self.user, {**body, "company_sheet":
                                              {"name": "地址表.xlsx", "size": len(sheet)}})
        self.store.put_sheet_chunk(batch["token"], 0, sheet, sha256(sheet).hexdigest(), self.user)
        self.store.complete_sheet(batch["token"], self.user)
        group = self.store.get(batch["token"], self.user)["cases"][0]
        self.upload(self.store.get(batch["token"], self.user), group)
        with self.assertRaises(ApiError) as blocked:
            self.store.finalize(batch["token"], group["token"], self.user)
        self.assertEqual(blocked.exception.status, 409)
        self.assertIn("没有匹配", str(blocked.exception))
        with self.cases.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 0)

    def test_company_sheet_orders_case_numbers_and_carries_images(self):
        # 目录按 Two→One 顺序终结，但表格里 One 行序在前：编号 One < Two。
        batch = self.create(manifest(("Batch/Two", "Two"), ("Batch/One", "One")))
        self.assertEqual(batch["sheet"]["status"], "parsed")
        self.upload(batch, batch["cases"][0])
        result_two = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        self.upload(batch, batch["cases"][1])
        result_one = self.store.finalize(batch["token"], batch["cases"][1]["token"], self.user)
        self.assertLess(result_one["case_no"], result_two["case_no"])
        images = self.cases.company_sheet_images(result_one["case_no"])
        self.assertEqual([item["kind"] for item in images],
                         ["smarty", "street_view", "duplicate_check"])
        self.assertTrue((self.cases.sheet_image_dir(result_one["case_no"]) / "smarty截图.png").exists())
        self.assertTrue((self.cases.sheet_image_dir(result_one["case_no"]) / "街景截图.png").exists())

    def test_second_sheet_numbers_continue_after_first(self):
        """同一天上传多张原始表：第二张表从第一张末尾接着排，表内行序不变。

        第一张表（Two、One 两行）按行序拿 001/002（乱序终结仍按行序）；
        第二张表（One、Two）创建于同一天，编号必须接着 003/004，
        即使第二张表第 2 行的文件夹先终结，也不能按完成顺序抢号。
        """
        first = self.create(manifest(("Batch/Two", "Two"), ("Batch/One", "One")))
        self.upload(first, first["cases"][0])
        result_two = self.store.finalize(first["token"], first["cases"][0]["token"], self.user)
        self.upload(first, first["cases"][1])
        result_one = self.store.finalize(first["token"], first["cases"][1]["token"], self.user)
        self.assertLess(result_one["case_no"], result_two["case_no"])  # 表行序 One<Two

        CONTENTS["Batch/Third"] = b"Company legal name: THIRD LLC\n"
        second = self.create_batch(manifest(("Batch/One", "One"), ("Batch/Two", "Two")))
        # 第二张表第 2 行（Two）先终结：编号也必须落在第 1 行（One）之后。
        self.upload(second, second["cases"][1])
        result_s2 = self.store.finalize(second["token"], second["cases"][1]["token"], self.user)
        self.upload(second, second["cases"][0])
        result_s1 = self.store.finalize(second["token"], second["cases"][0]["token"], self.user)
        self.assertLess(result_s1["case_no"], result_s2["case_no"])  # 表行序 One<Two
        # 接排：第二张表的最小编号 = 第一张表最大编号 + 1（当日同一序列）。
        def seq(number):
            return int(number[8:])
        self.assertEqual(seq(result_s1["case_no"]), max(seq(result_one["case_no"]), seq(result_two["case_no"])) + 1)

    def test_company_sheet_rental_columns_phone_price_agent(self):
        # 截图里的租房信息三列：电话/价格/中介姓名。电话随既有关键词解析，
        # 价格与中介是新加的租房信息列（导出档案时打包成「租房信息」文件）。
        from backend.app.services import company_sheet
        header = dict(SHEET_HEADER, **{"P": "电话", "Q": "价格", "R": "中介姓名"})
        extra = {("P", 2): "(908) 465-8080", ("Q", 2): "$2,888 /MO", ("R", 2): "Josh O'Toole",
                 ("P", 3): "(559) 447-6230", ("Q", 3): "$2,986 /MO", ("R", 3): "Scott Carlson"}
        data = sheet_xlsx(("One", "OFFICER ONE"), ("Two", "OFFICER TWO"),
                          header=header, images_in=(("M", "N", "O"),) * 2, extra=extra)
        rows = company_sheet.parse(data)
        self.assertEqual([row.phone for row in rows], ["(908) 465-8080", "(559) 447-6230"])
        self.assertEqual([row.price for row in rows], ["$2,888 /MO", "$2,986 /MO"])
        self.assertEqual([row.agent for row in rows], ["Josh O'Toole", "Scott Carlson"])

    def test_company_sheet_note_column_fills_state_password(self):
        # 部分批次（1129/1201 护照表）没有「州密码」列头，州密码写在「备注」列：
        # 无独立州密码列时备注列整列作为州密码来源；有州密码列时备注不顶替。
        from backend.app.services import company_sheet
        header = dict(SHEET_HEADER, **{"G": "备注", "H": "密码", "N": "邮箱"})
        extra = {("G", 2): "Bf520pq@.9bQ2", ("G", 3): "second-state",
                 ("H", 2): "pw-one", ("H", 3): "pw-two",
                 ("N", 2): "one@example.com", ("N", 3): "two@example.com"}
        data = sheet_xlsx(("One", "OFFICER ONE"), ("Two", "OFFICER TWO"),
                          header=header, images_in=(("M", "N", "O"),) * 2, extra=extra)
        rows = company_sheet.parse(data)
        self.assertEqual([row.state_password for row in rows], ["Bf520pq@.9bQ2", "second-state"])
        self.assertEqual([row.password for row in rows], ["pw-one", "pw-two"])
        # 有独立「州密码」列时：州密码取该列，备注列不参与（避免双来源打架）。
        header = dict(SHEET_HEADER, **{"G": "州密码", "H": "密码"})
        data = sheet_xlsx(("One", "OFFICER ONE"), header=header, images_in=(("M", "N", "O"),),
                          extra={("G", 2): "real-state", ("H", 2): "pw-one"})
        rows = company_sheet.parse(data)
        self.assertEqual(rows[0].state_password, "real-state")

    def test_company_sheet_header_drift_and_default_fallback(self):
        # 列漂移：三张截图的表头分别标在 L/M/N，图片也放对应列 → 按表头解析成功。
        from backend.app.services import company_sheet
        header = {"A": "公司名", "C": "法人", "L": "地址查验(Smarty)",
                  "M": "Google街景", "N": "公司查重"}
        data = sheet_xlsx(("One", "OFFICER ONE"), header=header, images_in=(("L", "M", "N"),))
        rows = company_sheet.parse(data)
        self.assertEqual(list(rows[0].images), ["smarty", "street_view", "duplicate_check"])
        self.assertEqual(rows[0].warnings, [])
        # 无表头：回退默认列位 M/N/O，仅首行提示一次（旧版表格的常态不算异常）。
        data = sheet_xlsx(("One", "OFFICER ONE"), ("Two", "OFFICER TWO"))
        rows = company_sheet.parse(data)
        self.assertEqual(list(rows[0].images), ["smarty"])
        self.assertEqual([w for w in rows[0].warnings if "M/N/O" in w],
                         ["地址表未识别出截图列头，按历史默认列位 M/N/O 解析"])
        self.assertEqual([w for w in rows[1].warnings if "M/N/O" in w], [])
        # 表头存在但关键词不认识：同样回退默认列位，仅首行提示一次。
        data = sheet_xlsx(("One", "OFFICER ONE"), header={"N": "神秘列", "O": "备注"})
        rows = company_sheet.parse(data)
        self.assertEqual([w for w in rows[0].warnings if "M/N/O" in w],
                         ["地址表未识别出截图列头，按历史默认列位 M/N/O 解析"])

    def test_property_photos_survive_upload_and_export_with_gaps(self):
        from unittest.mock import patch
        from backend.app.storage import case_packages
        header = {"A": "公司名", "L": "smarty截图1", "M": "房源照片1", "N": "房源照片2",
                  "O": "房源照片3", "P": "房源照片4", "Q": "查重截图1", "T": "法人公司查重"}
        data = sheet_xlsx(("One", "OFFICER ONE"), header=header, images_in=(tuple("LMOPQT"),))
        with patch.dict(globals(), SHEET=data, SHEET_ENTRY={**SHEET_ENTRY, "size": len(data)}):
            batch = self.create(manifest(("Batch/One", "One")))
        group = batch["cases"][0]
        self.upload(batch, group)
        number = self.store.finalize(batch["token"], group["token"], self.user)["case_no"]
        plan, _ = case_packages.preview(self.cases, number, self.user)
        images = plan["sheet_images"]
        self.assertEqual([item["kind"] for item in images],
                         ["smarty", "street_view", "street_view", "street_view", "duplicate_check"])
        self.assertEqual(len({item["export_name"] for item in images}), 5)
        for item in images:
            self.assertTrue((self.cases.sheet_image_dir(number) / item["filename"]).is_file())

    def test_partial_headers_never_replace_known_columns(self):
        from backend.app.services import company_sheet
        header = {"A": "公司名", "L": "smarty截图1", "M": "其他照片", "Q": "查重截图1"}
        data = sheet_xlsx(("One", "OFFICER ONE"), header=header, images_in=(tuple("LMQ"),))
        row, = company_sheet.parse(data)
        self.assertEqual(list(row.images), ["smarty", "duplicate_check"])
        self.assertIn("缺少截图：街景截图", row.warnings)

    def test_company_sheet_multi_worksheet_picks_data_sheet(self):
        # 真实 1129 表格形态：第一个工作表是「费用确认单」，地址表在第二个。
        # 解析器应跳过无截图公式的表，命中地址表并按表头定位三列截图。
        from backend.app.services import company_sheet
        address = sheet_xlsx(("One", "OFFICER ONE"), ("Two", "OFFICER TWO"),
                             header=SHEET_HEADER, images_in=(("M", "N", "O"),) * 2)
        source = zipfile.ZipFile(io.BytesIO(address))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            # 第一个表：费用确认单（无公司行、无 DISPIMG 公式）。
            archive.writestr("xl/worksheets/sheet1.xml",
                             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                             "<sheetData><row r=\"1\"><c r=\"B1\" t=\"inlineStr\"><is><t>费用确认单</t></is></c></row>"
                             "<row r=\"2\"><c r=\"C2\" t=\"inlineStr\"><is><t>专人接听一个月</t></is></c></row>"
                             "</sheetData></worksheet>")
            # 地址表放第二个：原地址表成员复制为 sheet2.xml，其余成员照搬。
            archive.writestr("xl/worksheets/sheet2.xml", source.read("xl/worksheets/sheet1.xml"))
            for name in source.namelist():
                if name == "xl/worksheets/sheet1.xml":
                    continue
                archive.writestr(name, source.read(name))
            # workbook 引用两个表：rId0=费用确认单、rId1=地址表。
            archive.writestr("xl/workbook.xml",
                             '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
                             ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                             '<sheets><sheet name="费用确认单" sheetId="1" r:id="rId0"/>'
                             '<sheet name="Sheet1 (2)" sheetId="2" r:id="rId1"/></sheets></workbook>')
            archive.writestr("xl/_rels/workbook.xml.rels",
                             '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                             '<Relationship Id="rId0" Target="worksheets/sheet1.xml"/>'
                             '<Relationship Id="rId1" Target="worksheets/sheet2.xml"/></Relationships>')
        source.close()
        rows = company_sheet.parse(buffer.getvalue())
        self.assertEqual([row.company for row in rows], ["One", "Two"])
        self.assertEqual(list(rows[0].images), ["smarty", "street_view", "duplicate_check"])
        self.assertEqual(rows[0].warnings, [])

    def test_sheet_image_classifier_flags_misplaced_screenshots(self):
        # OCR 交叉验证：列头说「街景」，内容是 Smarty 结果页 → 行告警「疑似为 smarty」。
        from backend.app.services import company_sheet, sheet_image_classifier

        class FakeOCR:
            def __call__(self, blob):
                text = blob.decode("utf-8", "ignore") if isinstance(blob, bytes) else str(blob)
                if "SMARTY" in text:
                    return [[None, "SMARTY"], [None, "Found 1 valid addresses"], [None, "rnet: Commercial"]], None
                if "GOOGLE" in text:
                    return [[None, "Google"], [None, "Street View"], [None, "Image capture: 2025"]], None
                return [], None

        header = {"A": "公司名", "C": "法人", "M": "Smarty地址查验", "N": "街景截图"}
        # street_view 列里放 Smarty 内容（模拟 2026121001 的错位）。
        data = sheet_xlsx(("One", "OFFICER ONE"), header=header, images_in=(("M", "N"),),
                          image_texts={"smarty": "SMARTY USPS", "street_view": "SMARTY USPS"})
        rows = company_sheet.parse(data)
        cache = {}
        sheet_image_classifier.verify_rows(FakeOCR(), rows, cache)
        self.assertTrue(any("疑似为 smarty" in warning for warning in rows[0].warnings),
                        rows[0].warnings)
        # 一致内容不告警。
        data = sheet_xlsx(("One", "OFFICER ONE"), header=header, images_in=(("M", "N"),),
                          image_texts={"smarty": "SMARTY USPS", "street_view": "GOOGLE Street View"})
        rows = company_sheet.parse(data)
        sheet_image_classifier.verify_rows(FakeOCR(), rows, cache)
        self.assertEqual([w for w in rows[0].warnings if "疑似" in w], [])
        # OCR 不可用（None）：静默跳过，不告警不报错。
        rows = company_sheet.parse(data)
        sheet_image_classifier.verify_rows(None, rows, cache)
        self.assertEqual([w for w in rows[0].warnings if "疑似" in w], [])

    def test_protocol_validates_chunks_and_finalizes_each_company(self):
        batch = self.create()
        self.assertEqual(batch["status"], "uploading")
        self.assertEqual([group["status"] for group in batch["cases"]], ["uploading", "uploading"])
        self.assertEqual(batch["total_files"], 2)
        file = batch["cases"][0]["files"][0]
        data = CONTENTS["Batch/One"]
        with self.assertRaises(ApiError) as bad_hash:
            self.store.put_chunk(batch["token"], file["token"], 0, data, "0" * 64, self.user)
        self.assertEqual(bad_hash.exception.status, 400)
        with self.assertRaises(ApiError) as bad_size:
            self.store.put_chunk(batch["token"], file["token"], 0, data + b"x", sha256(data + b"x").hexdigest(), self.user)
        self.assertEqual(bad_size.exception.status, 400)
        state = self.store.file_state(batch["token"], file["token"], self.user)["file"]
        self.assertEqual(state["missing_chunks"], [0])
        # 重复提交同一分片幂等，不重复计数。
        self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        merged = self.store.complete(batch["token"], file["token"], self.user)["file"]
        self.assertEqual((merged["status"], merged["sha256"]), ("uploaded", sha256(data).hexdigest()))
        empty = batch["cases"][0]["files"]  # 无空文件，直接终结。
        result = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        self.assertEqual(result["status"], "queued")
        self.assertTrue(result["case_no"])
        self.assertEqual(self.cases.detail(result["case_no"], self.user)["case"]["doc_count"], 1)
        # 重复终结返回同一档案。
        self.assertEqual(self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)["case_no"],
                        result["case_no"])
        second = self.upload(batch, batch["cases"][1])
        self.assertEqual(second["status"], "uploaded")
        final = self.store.finalize(batch["token"], batch["cases"][1]["token"], self.user)
        self.assertEqual(self.store.get(batch["token"], self.user)["status"], "completed")
        with self.assertRaises(ApiError) as denied:
            self.store.get(batch["token"], self.other)
        self.assertEqual(denied.exception.status, 404)
        self.assertEqual(self.store.list(self.other)["items"], [])

    def test_multi_chunk_file_resumes_from_missing_chunks(self):
        body = {"note": "", "case_type": "own", "cases": [{"folder_key": "Batch/One", "folder_name": "One", "files": [
            {"name": "big.txt", "relative_path": "Batch/One/big.txt", "size": CHUNK_SIZE + 5, "mime": "text/plain"}]}]}
        batch = self.create_batch(body)
        file = batch["cases"][0]["files"][0]
        self.assertEqual(file["chunk_count"], 2)
        head = b"a" * CHUNK_SIZE
        self.store.put_chunk(batch["token"], file["token"], 0, head, sha256(head).hexdigest(), self.user)
        state = self.store.file_state(batch["token"], file["token"], self.user)["file"]
        self.assertEqual((state["completed_chunks"], state["missing_chunks"]), ([0], [1]))
        with self.assertRaises(ApiError) as incomplete:
            self.store.complete(batch["token"], file["token"], self.user)
        self.assertEqual(incomplete.exception.status, 409)
        tail = b"bcdef"
        self.store.put_chunk(batch["token"], file["token"], 1, tail, sha256(tail).hexdigest(), self.user)
        merged = self.store.complete(batch["token"], file["token"], self.user)["file"]
        self.assertEqual(merged["sha256"], sha256(head + tail).hexdigest())
        result = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        document = self.cases.detail(result["case_no"], self.user)["documents"][0]
        self.assertEqual((document["filename"], document["size"]), ("big.txt", CHUNK_SIZE + 5))

    def test_batch_accounting_explains_duplicate_files(self):
        data = CONTENTS["Batch/One"]
        body = {"note": "", "case_type": "client", "cases": [{"folder_key": "Batch/One", "folder_name": "One", "files": [
            {"name": "a.txt", "relative_path": "Batch/One/a.txt", "size": len(data), "mime": "text/plain"},
            {"name": "b.txt", "relative_path": "Batch/One/b.txt", "size": len(data), "mime": "text/plain"},
            {"name": "c.txt", "relative_path": "Batch/One/c.txt", "size": 0, "mime": "text/plain"}]}]}
        batch = self.create_batch(body)
        files = batch["cases"][0]["files"]
        self.assertEqual(files[2]["status"], "problem")
        for file in files[:2]:
            self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
            self.store.complete(batch["token"], file["token"], self.user)
        # 上传完成前：清单 3 份，实际只接收 2 份，1 份待补充不计入接收。
        partial = self.store.get(batch["token"], self.user)
        self.assertEqual(partial["accounting"], {
            "manifest_files": 3, "received_files": 2, "deduped_files": 0, "mounted_files": 0,
            "cases": 1, "built_cases": 0, "recognized_cases": 0, "recognized_clean": 0,
            "needs_review": 0, "recognition_failed": 0, "recognition_pending": 0,
            "core_present": 0, "core_total": 0, "incomplete_cases": 0, "quality_reasons": {},
            "source_insufficient_cases": 0, "low_confidence_fields": 0,
            "subject_conflicts": 0, "value_conflicts": 0,
            "agent_calls": 0, "agent_success": 0, "agent_timeout": 0, "agent_ms": 0})
        result = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        self.assertEqual(len(result["file_issues"]), 1)
        detail = self.store.get(batch["token"], self.user)
        accounting = dict(detail["accounting"], quality_reasons=None)
        self.assertEqual(accounting, {
            "manifest_files": 3, "received_files": 2, "deduped_files": 1, "mounted_files": 1,
            "cases": 1, "built_cases": 1, "recognized_cases": 0, "recognized_clean": 0,
            "needs_review": 0, "recognition_failed": 0, "recognition_pending": 1,
            "core_present": 0, "core_total": 12, "incomplete_cases": 1, "quality_reasons": None,
            "source_insufficient_cases": 1, "low_confidence_fields": 0,
            "subject_conflicts": 0, "value_conflicts": 0,
            "agent_calls": 0, "agent_success": 0, "agent_timeout": 0, "agent_ms": 0})
        self.assertEqual(len(detail["accounting"]["quality_reasons"]), 6)
        self.assertEqual((detail["cases"][0]["mounted_count"], detail["cases"][0]["dedupe_count"]), (1, 1))

    def test_batch_accounting_counts_skipped_file_as_not_received(self):
        data = CONTENTS["Batch/One"]
        body = {"note": "", "case_type": "client", "cases": [{"folder_key": "Batch/One", "folder_name": "One", "files": [
            {"name": "a.txt", "relative_path": "Batch/One/a.txt", "size": len(data), "mime": "text/plain"},
            {"name": "b.txt", "relative_path": "Batch/One/b.txt", "size": len(data), "mime": "text/plain"}]}]}
        batch = self.create_batch(body)
        files = batch["cases"][0]["files"]
        self.store.put_chunk(batch["token"], files[0]["token"], 0, data, sha256(data).hexdigest(), self.user)
        self.store.complete(batch["token"], files[0]["token"], self.user)
        self.store.skip(batch["token"], files[1]["token"], "内容不可用", self.user)
        result = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        self.assertEqual(result["skipped_files"], ["b.txt"])
        detail = self.store.get(batch["token"], self.user)
        accounting = detail["accounting"]
        self.assertEqual((accounting["manifest_files"], accounting["received_files"]), (2, 1))
        self.assertEqual((accounting["deduped_files"], accounting["mounted_files"]), (0, 1))
        self.assertEqual(detail["cases"][0]["received_count"], 1)

    def test_cancel_preserves_created_archives_and_clears_chunks(self):
        batch = self.create()
        self.upload(batch, batch["cases"][0])
        result = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        file = batch["cases"][1]["files"][0]
        data = CONTENTS["Batch/Two"]
        self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        cancelled = self.store.cancel(batch["token"], self.user)
        self.assertEqual([group["status"] for group in cancelled["cases"]], ["queued", "cancelled"])
        self.assertTrue(self.cases.detail(result["case_no"], self.user)["case"]["case_no"])
        self.assertFalse((self.store.root / batch["token"]).exists())
        with self.assertRaises(ApiError) as blocked:
            self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        self.assertEqual(blocked.exception.status, 409)

    def test_delete_removes_batch_rows_and_chunks_but_keeps_created_archives(self):
        batch = self.create()
        self.upload(batch, batch["cases"][0])
        result = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        file = batch["cases"][1]["files"][0]
        data = CONTENTS["Batch/Two"]
        self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        # 其他账号无权删除：404 与读取一致。
        with self.assertRaises(ApiError) as denied:
            self.store.delete(batch["token"], self.other)
        self.assertEqual(denied.exception.status, 404)
        self.assertEqual(self.store.list(self.other)["items"], [])
        deleted = self.store.delete(batch["token"], self.user)
        self.assertEqual(deleted, {"deleted": True})
        # 登记行级联清空，分片目录删除，已创建的档案保留。
        self.assertFalse((self.store.root / batch["token"]).exists())
        with self.cases.db() as db:
            for table in ("upload_batches", "upload_groups", "upload_files", "upload_sheets"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
        self.assertTrue(self.cases.detail(result["case_no"], self.user)["case"]["case_no"])
        # 删除后的批次无法再读取或续传。
        with self.assertRaises(ApiError) as gone:
            self.store.get(batch["token"], self.user)
        self.assertEqual(gone.exception.status, 404)
        with self.assertRaises(ApiError) as blocked:
            self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        self.assertEqual(blocked.exception.status, 404)

    def test_delete_many_removes_owned_and_reports_missing(self):
        first, second = self.create(), self.create()
        # 其他账号的批次对当前用户不可见：批量删除时跳过并逐条说明原因。
        result = self.store.delete_many([first["token"], second["token"], "f" * 32], self.user)
        self.assertEqual(result["deleted"], [first["token"], second["token"]])
        self.assertEqual(result["missing"], [{"token": "f" * 32, "reason": "批量上传任务不存在"}])
        with self.cases.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM upload_batches").fetchone()[0], 0)
        for token in (first["token"], second["token"]):
            self.assertFalse((self.store.root / token).exists())
        # 空列表直接拒绝；重复 token 去重后只删一次。
        with self.assertRaises(ApiError) as empty:
            self.store.delete_many([], self.user)
        self.assertEqual(empty.exception.status, 400)

    def test_xlsm_company_sheet_parses_like_xlsx(self):
        """启用宏的 .xlsm 与 .xlsx 同为 OOXML：两种格式任选其一都能建档，截图解析行为一致。"""
        global SHEET_ENTRY
        original = dict(SHEET_ENTRY)
        for name in ("99公司地址.xlsm", "99公司地址.xlsx"):
            SHEET_ENTRY.clear()
            SHEET_ENTRY.update({"name": name, "size": len(SHEET)})
            with self.subTest(sheet=name):
                batch = self.create()
                self.assertEqual(batch["sheet"]["status"], "parsed")
                self.assertEqual(len(batch["cases"]), 2)
                # 两家公司各自 finalize，行内三张截图随档移交。
                numbers = []
                for group in batch["cases"]:
                    self.upload(batch, group)
                    numbers.append(self.store.finalize(batch["token"], group["token"], self.user)["case_no"])
                images = self.cases.company_sheet_images(numbers[0])
                self.assertEqual([item["kind"] for item in images],
                                 ["smarty", "street_view", "duplicate_check"])
        SHEET_ENTRY.clear()
        SHEET_ENTRY.update(original)

    def test_process_exit_after_case_write_before_batch_receipt(self):
        batch = self.create()
        group = batch["cases"][0]
        self.upload(batch, group)
        script = """
import os, sys
from pathlib import Path
from backend.app.storage.local_case_store import Store
from backend.app.storage.upload_batches import UploadBatchStore
store = Store(Path(sys.argv[1]))
user, _ = store.login("owner", "synthetic-pass")
batch = UploadBatchStore(store)
def interrupt(db, token, group, case):
    assert db.execute("SELECT count(*) FROM documents WHERE case_no=?", (case,)).fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM jobs WHERE case_no=?", (case,)).fetchone()[0] == 1
    os._exit(77)
batch._link = interrupt
batch.finalize(sys.argv[2], sys.argv[3], user)
"""
        process = subprocess.run([sys.executable, "-B", "-c", script, str(self.cases.root), batch["token"], group["token"]],
                                 check=False, timeout=20)
        self.assertEqual(process.returncode, 77)
        with self.cases.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 0)
        reopened = UploadBatchStore(Store(self.cases.root))
        self.assertEqual(reopened.get(batch["token"], self.user)["cases"][0]["files"][0]["status"], "uploaded")
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(lambda _: reopened.finalize(batch["token"], group["token"], self.user), range(4)))
        self.assertEqual(len({item["case_no"] for item in outcomes}), 1)
        with self.cases.db() as db:
            for table in ("cases", "documents", "jobs"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 1)
        self.assertEqual(len(list(self.cases.originals.iterdir())), 1)

    def test_finalize_and_cancel_race_keeps_any_committed_case(self):
        batch = self.create()
        group = batch["cases"][0]
        self.upload(batch, group)
        with ThreadPoolExecutor(max_workers=2) as pool:
            final = pool.submit(self.store.finalize, batch["token"], group["token"], self.user)
            cancel = pool.submit(self.store.cancel, batch["token"], self.user)
            self.assertEqual(cancel.result()["status"], "cancelled")
            try:
                case = final.result()["case_no"]
            except ApiError as stopped:
                self.assertEqual(stopped.status, 409)
                self.assertEqual(self.cases.list_cases(self.user, {})["total"], 0)
            else:
                self.assertEqual(self.store.finalize(batch["token"], group["token"], self.user)["case_no"], case)
                self.assertEqual(self.cases.detail(case, self.user)["case"]["doc_count"], 1)

    def test_manifest_rejects_oversize_batches_and_flags_bad_files(self):
        groups = [{"folder_key": f"Batch/{index}", "folder_name": f"Company {index}", "files": [
            {"name": "formation.txt", "relative_path": f"Batch/{index}/formation.txt", "size": 10, "mime": "text/plain"}]}
            for index in range(501)]
        with self.assertRaises(ApiError) as rejected:
            self.store.create(self.user, {"note": "", "case_type": "client", "cases": groups})
        self.assertIn("每批最多 500 个公司目录", str(rejected.exception))
        for count in (499, 500):
            accepted = self.store.create(
                self.user, with_sheet({"note": "", "case_type": "client", "cases": groups[:count]}))
            self.assertEqual(accepted["total_cases"], count)
        with self.assertRaises(ApiError) as duplicate:
            self.store.create(self.user, manifest(("Batch/One", "One"), ("Batch/One", "Again")))
        self.assertEqual(duplicate.exception.status, 400)
        with self.assertRaises(ApiError) as unsupported:
            self.store.create(self.user, {"note": "", "case_type": "client", "cases": [
                {"folder_key": "Batch/Exe", "folder_name": "Exe", "files": [
                    {"name": "tool.exe", "relative_path": "tool.exe", "size": 10, "mime": ""}]}]})
        self.assertIn("文件路径、类型或大小无效", str(unsupported.exception))
        flagged = self.store.create(self.user, with_sheet({"note": "", "case_type": "client", "cases": [
            {"folder_key": "Batch/Mixed", "folder_name": "Mixed", "files": [
                {"name": "empty.txt", "relative_path": "empty.txt", "size": 0, "mime": "text/plain"},
                {"name": "huge.txt", "relative_path": "huge.txt", "size": 41 * 1024**2, "mime": "text/plain"}]}]}))
        self.assertEqual([file["status"] for file in flagged["cases"][0]["files"]], ["problem", "problem"])
        with self.assertRaises(ApiError) as no_files:
            self.store.finalize(flagged["token"], flagged["cases"][0]["token"], self.user)
        self.assertIn("没有可入库的材料", str(no_files.exception))
        too_many = {"folder_key": "Batch/Many", "folder_name": "Many", "files": [
            {"name": f"f{index}.txt", "relative_path": f"f{index}.txt", "size": 1, "mime": "text/plain"}
            for index in range(201)]}
        with self.assertRaises(ApiError) as rejected:
            self.store.create(self.user, {"note": "", "case_type": "client", "cases": [too_many]})
        self.assertIn("200 份材料", str(rejected.exception))

    def test_expired_batches_report_and_discard_chunks(self):
        batch = self.create()
        file = batch["cases"][0]["files"][0]
        data = CONTENTS["Batch/One"]
        self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_batches SET expires_at=? WHERE token=?", (0.0, batch["token"]))
        expired = self.store.get(batch["token"], self.user)
        self.assertEqual(expired["status"], "expired")
        self.assertFalse((self.store.root / batch["token"]).exists())
        with self.assertRaises(ApiError) as blocked:
            self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        self.assertEqual(blocked.exception.status, 409)
        self.assertEqual(self.store.list(self.user)["items"], [])

    def test_capacity_error_reports_current_usage_and_configured_limit(self):
        used = storage_guard.usage_bytes(self.cases.root)
        with patch.dict(os.environ, {"BOND_STORAGE_LIMIT_BYTES": str(used + 1)}, clear=False):
            storage_guard._cache.clear()
            with self.assertRaises(ApiError) as hit:
                storage_guard.ensure_capacity(self.cases.root, 2)
        self.assertEqual(hit.exception.status, 507)
        self.assertIn(storage_guard.format_bytes(used), str(hit.exception))
        self.assertIn(storage_guard.format_bytes(used + 1), str(hit.exception))

        with patch.dict(os.environ, {"BOND_STORAGE_LIMIT_BYTES": str(100 * 1024 ** 3)}, clear=False):
            storage_guard._cache.clear()
            with self.assertRaises(ApiError) as production:
                storage_guard.ensure_capacity(self.cases.root, 101 * 1024 ** 3)
        self.assertIn("100.0 GB", str(production.exception))

    def test_cross_account_access_is_rejected_on_every_return_path(self):
        # 审阅回归：complete 与 put_chunk 的快速返回路径也必须先做归属校验。
        batch = self.create()
        file = batch["cases"][0]["files"][0]
        data = CONTENTS[batch["cases"][0]["folder_key"]]
        self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.user)
        with self.assertRaises(ApiError) as blocked_complete:
            self.store.complete(batch["token"], file["token"], self.other)
        self.assertEqual(blocked_complete.exception.status, 404)
        with self.assertRaises(ApiError) as blocked_put:
            self.store.put_chunk(batch["token"], file["token"], 0, data, sha256(data).hexdigest(), self.other)
        self.assertEqual(blocked_put.exception.status, 404)

    def test_crash_between_single_chunk_merge_and_database_commit_recovers(self):
        # 审阅回归：单分片改名与数据库提交之间中断时，重传同一分片可恢复；
        # 恢复后终结只挂载一次、只建一档，摘要与原件一致。
        batch = self.create()
        group = batch["cases"][0]
        file = next(f for f in group["files"] if f["size"])
        data = CONTENTS[group["folder_key"]]
        digest = sha256(data).hexdigest()
        self.store.put_chunk(batch["token"], file["token"], 0, data, digest, self.user)
        # 模拟中断窗口：磁盘已合并（complete.data 存在、分片已清理），
        # 但数据库仍显示未上传。
        with self.cases.db(write=True) as db:
            db.execute("""UPDATE upload_files SET status='uploading', sha256=NULL,
                          uploaded_bytes=0, uploaded_chunks=0 WHERE token=?""", (file["token"],))
        state = self.store.file_state(batch["token"], file["token"], self.user)["file"]
        self.assertEqual(state["missing_chunks"], [0])
        # 客户端按缺口重传同一分片：合并重做，状态恢复，摘要与原件一致。
        recovered = self.store.put_chunk(batch["token"], file["token"], 0, data, digest, self.user)["file"]
        self.assertEqual((recovered["status"], recovered["sha256"]), ("uploaded", digest))
        receipt = self.store.finalize(batch["token"], group["token"], self.user)
        number = receipt["case_no"]
        again = self.store.finalize(batch["token"], group["token"], self.user)
        self.assertEqual(again["case_no"], number)
        detail = self.cases.detail(number, self.user)
        self.assertEqual(detail["case"]["doc_count"], 1)
        with self.cases.db() as db:
            mounted, digest_stored = db.execute(
                "SELECT COUNT(*), MAX(digest) FROM documents WHERE case_no=?", (number,)).fetchone()
        self.assertEqual(mounted, 1)
        self.assertEqual(digest_stored, digest)

    def test_uploaded_file_idempotent_retry_validates_index_length_and_hash(self):
        # 已上传文件的幂等快速返回也先验证序号、完整长度与 SHA256，再比对内容；
        # 序号越界、长度不符、哈希不符与内容不符的请求不因已上传而绕过校验。
        batch = self.create()
        group = batch["cases"][0]
        file = next(f for f in group["files"] if f["size"])
        data = CONTENTS[group["folder_key"]]
        digest = sha256(data).hexdigest()
        self.store.put_chunk(batch["token"], file["token"], 0, data, digest, self.user)
        # 相同合法分片：幂等成功。
        state = self.store.put_chunk(batch["token"], file["token"], 0, data, digest, self.user)["file"]
        self.assertEqual(state["status"], "uploaded")
        # 序号越界：404。
        with self.assertRaises(ApiError) as bad_index:
            self.store.put_chunk(batch["token"], file["token"], 5, data, digest, self.user)
        self.assertEqual(bad_index.exception.status, 404)
        # 长度不符：400。
        with self.assertRaises(ApiError) as bad_size:
            self.store.put_chunk(batch["token"], file["token"], 0, data + b"x", sha256(data + b"x").hexdigest(), self.user)
        self.assertEqual(bad_size.exception.status, 400)
        # 哈希不符：400。
        with self.assertRaises(ApiError) as bad_hash:
            self.store.put_chunk(batch["token"], file["token"], 0, data, "0" * 64, self.user)
        self.assertEqual(bad_hash.exception.status, 400)
        # 哈希与内容都对不上：400（哈希先拦截）。
        with self.assertRaises(ApiError) as mismatch:
            self.store.put_chunk(batch["token"], file["token"], 0, data[::-1], "0" * 64, self.user)
        self.assertEqual(mismatch.exception.status, 400)
