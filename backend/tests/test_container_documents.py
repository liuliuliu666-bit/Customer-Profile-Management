"""Office/PDF 单文件容器的内嵌附件提取与预览回归。"""
from hashlib import sha256
import io
from pathlib import Path
import zipfile
from unittest import TestCase

import fitz

from backend.app.storage.local_case_store import ApiError, Store
from backend.app.storage.upload_batches import CHUNK_SIZE, UploadBatchStore
from backend.tests.tempdir import temporary_directory
from backend.tests.test_upload_batches import SHEET_HEADER, TINY_PNG, sheet_xlsx


def xlsx_container():
    header = dict(SHEET_HEADER, **{"D": "法人信誉报告"})
    raw = sheet_xlsx(
        ("Alpha LLC", "OFFICER ALPHA"), ("Beta LLC", "OFFICER BETA"),
        header=header, images_in=(("M", "N", "O"),) * 2,
        image_texts={"smarty": b"SMARTY address image", "street_view": b"GOOGLE street view image",
                     "duplicate_check": b"FOUND 0 COMPANIES"},
    )
    ole = (
        '<oleObjects xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing">'
        '<oleObject r:id="rId100"><objectPr><anchor><from><xdr:col>3</xdr:col><xdr:row>1</xdr:row>'
        '</from></anchor></objectPr></oleObject></oleObjects>'
    )
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId100" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/oleObject" Target="../embeddings/embedded.pdf"/></Relationships>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        target.writestr("[Content_Types].xml",
                        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b"</sheetData>", ("</sheetData>" + ole).encode("utf-8"))
            target.writestr(info, data)
        target.writestr("xl/worksheets/_rels/sheet1.xml.rels", rels)
        target.writestr("xl/embeddings/embedded.pdf", b"%PDF-1.4\nsynthetic attachment\n%%EOF\n")
    return buffer.getvalue()


def docx_container():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml",
                         '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr("word/document.xml",
                         '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         '<w:body/></w:document>')
        archive.writestr("word/media/image1.png", TINY_PNG + b"1")
        archive.writestr("word/embeddings/attachment.pdf", b"%PDF-1.4\nattachment\n%%EOF\n")
        archive.writestr("word/embeddings/oleObject1.bin",
                         b"prefix" + b"%PDF-1.4\nole package\n%%EOF\n" + b"suffix")
        archive.writestr("word/embeddings/oleObject2.bin", b"not a recoverable object")
    return buffer.getvalue()


class ContainerDocumentTest(TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cases = Store(self.root / "store")
        self.cases.add_account("owner", "synthetic-pass")
        self.user, _ = self.cases.login("owner", "synthetic-pass")
        self.store = UploadBatchStore(self.cases)

    def upload(self, data, name, **options):
        container = self.store.create_container(
            self.user, {"name": name, "size": len(data), "case_type": "own", **options})
        token = container["token"]
        for index in range(max(1, (len(data) + CHUNK_SIZE - 1) // CHUNK_SIZE)):
            part = data[index * CHUNK_SIZE:(index + 1) * CHUNK_SIZE]
            self.store.put_container_chunk(token, index, part, sha256(part).hexdigest(), self.user)
        return self.store.complete_container(token, self.user)["container"]

    def test_xlsx_container_maps_cell_images_and_embedded_files_to_company_rows(self):
        preview = self.upload(xlsx_container(), "materials.xlsx")
        shown = preview["preview"]
        self.assertEqual(shown["container_kind"], "xlsx")
        self.assertEqual([case["folder_name"] for case in shown["cases"]], ["Alpha LLC", "Beta LLC"])
        alpha = shown["cases"][0]
        names = {item["original_name"] for item in alpha["files"]}
        self.assertEqual(names, {"Alpha LLC——法人信誉报告.pdf", "Alpha LLC——地址查验.png",
                                 "Alpha LLC——街景.png", "Alpha LLC——查重.png"})
        by_name = {item["original_name"]: item for item in alpha["files"]}
        self.assertEqual(by_name["Alpha LLC——地址查验.png"]["sheet_kind"], "smarty")
        self.assertEqual(by_name["Alpha LLC——街景.png"]["sheet_kind"], "street_view")
        self.assertEqual(by_name["Alpha LLC——查重.png"]["sheet_kind"], "duplicate_check")
        self.assertIn("xlsx-Sheet1/D2/", by_name["Alpha LLC——法人信誉报告.pdf"]["relative_path"])

        batch = self.store.confirm_container(preview["token"], self.user)
        group = batch["cases"][0]
        receipt = self.store.finalize(batch["token"], group["token"], self.user)
        detail = self.cases.detail(receipt["case_no"], self.user)
        self.assertEqual(detail["case"]["doc_count"], 4)
        self.assertEqual({item["kind"] for item in detail["sheet_images"]},
                         {"smarty", "street_view", "duplicate_check"})

    def test_docx_container_extracts_media_embeddings_and_keeps_bad_objects_visible(self):
        preview = self.upload(docx_container(), "Sample Materials.docx")
        shown = preview["preview"]
        self.assertEqual(shown["container_kind"], "docx")
        self.assertEqual(len(shown["cases"]), 1)
        case = shown["cases"][0]
        self.assertEqual(case["folder_name"], "Sample Materials")
        self.assertEqual(case["file_count"], 3)
        self.assertTrue(any(item["original_name"] == "attachment.pdf" for item in case["files"]))
        self.assertTrue(any(item["original_name"].endswith("——内嵌.pdf") for item in case["files"]))
        self.assertTrue(any(item["relative_path"].startswith("word-media/") for item in case["files"]))
        self.assertTrue(any("oleObject2.bin" in item["path"] and "无法安全提取" in item["reason"]
                            for item in shown["excluded"]))

        batch = self.store.confirm_container(preview["token"], self.user)
        receipt = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        self.assertEqual(self.cases.detail(receipt["case_no"], self.user)["case"]["doc_count"], 3)

    def test_pdf_container_extracts_embedded_files_and_reuses_finalize(self):
        path = self.root / "PDF Materials.pdf"
        document = fitz.open()
        document.new_page()
        document.embfile_add("a1", b"Company legal name: PDF ATTACH LLC\n", filename="formation.txt")
        document.embfile_add("a2", TINY_PNG + b"2", filename="evidence.png")
        document.save(path)
        document.close()
        preview = self.upload(path.read_bytes(), "PDF Materials.pdf")
        shown = preview["preview"]
        self.assertEqual(shown["container_kind"], "pdf")
        case = shown["cases"][0]
        self.assertEqual(case["folder_name"], "PDF Materials")
        self.assertEqual({item["relative_path"] for item in case["files"]},
                         {"pdf-attachments/formation.txt", "pdf-attachments/evidence.png"})
        batch = self.store.confirm_container(preview["token"], self.user)
        receipt = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        self.assertEqual(self.cases.detail(receipt["case_no"], self.user)["case"]["doc_count"], 2)

    def test_pdf_auto_mode_splits_pages_when_no_embeddings(self):
        document = fitz.open()
        document.new_page()
        document.new_page()
        document.new_page()
        payload = document.tobytes()
        document.close()
        preview = self.upload(payload, "Scan Batch.pdf", pdf_mode="auto")
        shown = preview["preview"]
        self.assertEqual(shown["container_kind"], "pdf")
        self.assertEqual(len(shown["cases"]), 1)
        case = shown["cases"][0]
        self.assertEqual(case["folder_name"], "Scan Batch")
        self.assertEqual(case["file_count"], 3)
        self.assertTrue(all(item["relative_path"].startswith("pdf-pages/") for item in case["files"]))
        self.assertTrue(all(item["relative_path"].endswith(".pdf") for item in case["files"]))
        self.assertTrue(any("按页拆分" in warning for warning in shown["warnings"]))
        batch = self.store.confirm_container(preview["token"], self.user)
        receipt = self.store.finalize(batch["token"], batch["cases"][0]["token"], self.user)
        self.assertEqual(self.cases.detail(receipt["case_no"], self.user)["case"]["doc_count"], 3)

    def test_pdf_attachments_mode_rejects_pdf_without_embeddings(self):
        document = fitz.open()
        document.new_page()
        payload = document.tobytes()
        document.close()
        with self.assertRaises(ApiError) as blocked:
            self.upload(payload, "Single.pdf", pdf_mode="attachments")
        self.assertEqual(blocked.exception.status, 422)
        self.assertIn("未包含内嵌附件", str(blocked.exception))

    def test_pdf_pages_mode_splits_pages_even_when_attachments_exist(self):
        document = fitz.open()
        document.new_page()
        document.new_page()
        document.embfile_add("att1", b"attachment", filename="notes.txt")
        payload = document.tobytes()
        document.close()
        preview = self.upload(payload, "Mixed.pdf", pdf_mode="pages")
        shown = preview["preview"]
        case = shown["cases"][0]
        self.assertEqual(case["file_count"], 2)
        self.assertTrue(all(item["relative_path"].startswith("pdf-pages/") for item in case["files"]))
        self.assertFalse(any(item["original_name"] == "notes.txt" for item in case["files"]))

    def test_office_container_without_embedded_material_returns_clear_error(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml",
                             '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
            archive.writestr("word/document.xml",
                             '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                             '<w:body/></w:document>')
        with self.assertRaises(ApiError) as blocked:
            self.upload(buffer.getvalue(), "Empty.docx")
        self.assertEqual(blocked.exception.status, 422)
        self.assertIn("未找到可提取的内嵌附件或图片", str(blocked.exception))

    def test_unsupported_container_suffix_is_rejected(self):
        with self.assertRaises(ApiError) as blocked:
            self.store.create_container(self.user, {"name": "materials.rar", "size": 10, "case_type": "own"})
        self.assertEqual(blocked.exception.status, 400)
        self.assertIn("XLSX/XLSM", str(blocked.exception))
