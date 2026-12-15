
"""Synthetic regression coverage for Office text evidence and attachment typing."""
from pathlib import Path
from unittest import TestCase
from zipfile import ZipFile
from PIL import Image
from backend.app.services import demo, local_recognition, sorting_attachments
from backend.app.services.image_reading import ProcessingLimit, UnreadableOriginal
from backend.app.storage.local_case_store import MAX_FILE, MAX_TOTAL, upload_file_limit
from backend.tests.tempdir import temporary_directory


class OfficeIntakeTest(TestCase):
    def read(self, path, ocr=None):
        return local_recognition.read_original(path, ocr, lambda *_: None)

    def test_word_paragraph_and_spreadsheet_row_locations(self):
        with temporary_directory() as directory:
            word = Path(directory, "fixture.docx")
            with ZipFile(word, "w") as package:
                package.writestr("word/document.xml", f'<w:document xmlns:w="{WORD}"><w:body>'
                                 '<w:p/><w:p><w:r><w:t>Operating Agreement</w:t></w:r></w:p>'
                                 '</w:body></w:document>')
            self.assertEqual(self.read(word)["locations"], {1: "正文段落 2"})
            book = Path(directory, "fixture.xlsx")
            with ZipFile(book, "w") as package:
                package.writestr("xl/workbook.xml", f'<workbook xmlns="{SHEET}" xmlns:r="{REL}">'
                                 '<sheets><sheet name="Contacts" r:id="rId1"/></sheets></workbook>')
                package.writestr("xl/_rels/workbook.xml.rels",
                                 f'<Relationships><Relationship Id="rId1" Type="{REL}/worksheet" '
                                 'Target="worksheets/sheet1.xml"/></Relationships>')
                package.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{SHEET}"><sheetData>'
                                 '<row r="8"><c t="inlineStr"><is><t>Email: example@example.invalid</t>'
                                 '</is></c></row></sheetData></worksheet>')
                package.writestr("xl/media/image.bin", b"irrelevant")
            data = self.read(book)
            self.assertEqual(data["locations"], {1: "Contacts · 第 8 行"})
            self.assertEqual(data["rows"], [["Email: example@example.invalid", 1, 1]])
            self.assertEqual(upload_file_limit(".xlsx"), MAX_TOTAL)
            self.assertEqual(upload_file_limit(".docx"), MAX_FILE)

    def test_plain_text_and_rtf_are_data_and_binary_is_rejected(self):
        with temporary_directory() as directory:
            text = Path(directory, "contact")
            text.write_bytes(b"\nPhone: 555-0100")
            self.assertEqual(self.read(text)["locations"], {1: "原文行 2"})
            text.write_bytes(b"\0not text")
            with self.assertRaises(UnreadableOriginal):
                self.read(text)
            rtf = Path(directory, "fixture.rtf")
            rtf.write_bytes(b"{\\rtf1\\ansi Sample\\par Next line}")
            self.assertEqual([record[0] for record in self.read(rtf)["rows"]], ["Sample", "Next line"])

    def test_long_pdf_preserves_original_page_and_remains_bounded(self):
        import fitz
        from backend.app.api.local_case_api import bounded_page

        with temporary_directory() as directory:
            path = Path(directory, "long.pdf")
            with fitz.open() as document:
                for _ in range(local_recognition.MAX_PDF_PAGES):
                    page = document.new_page()
                    page.insert_text((30, 30), "Synthetic readable page for local intake")
                document.save(path)
            self.assertEqual(self.read(path)["rows"][-1][1], local_recognition.MAX_PDF_PAGES)
            self.assertTrue(bounded_page(path, local_recognition.MAX_PDF_PAGES))
            with fitz.open(path) as document:
                document.new_page()
                document.saveIncr()
            with self.assertRaises(ProcessingLimit):
                self.read(path)

    def test_jpeg_uses_decoder_scaling_before_pixel_budget(self):
        from unittest.mock import patch
        from backend.app.services import image_reading

        with temporary_directory() as directory:
            jpg = Path(directory, "large.jpg")
            png = Path(directory, "large.png")
            image = Image.new("RGB", (16, 16))
            image.save(jpg)
            image.save(png)
            with patch.object(image_reading, "MAX_DECODE_PIXELS", 64):
                self.assertEqual(image_reading.oriented_rgb(jpg).size, (8, 8))
                with self.assertRaises(ProcessingLimit):
                    image_reading.oriented_rgb(png)
                with patch.object(image_reading, "MAX_JPEG_SOURCE_PIXELS", 255):
                    with self.assertRaises(ProcessingLimit):
                        image_reading.oriented_rgb(jpg)

    def test_mpo_reads_primary_jpeg_frame(self):
        from backend.app.services.image_reading import oriented_rgb

        with temporary_directory() as directory:
            path = Path(directory, "portrait.jpg")
            primary = Image.new("RGB", (16, 16), "white")
            alternate = Image.new("RGB", (16, 16), "black")
            primary.save(path, format="MPO", save_all=True, append_images=[alternate])
            self.assertEqual(oriented_rgb(path).getpixel((0, 0)), (255, 255, 255))

    def test_heic_photos_decode_via_pillow_heif(self):
        """HEIC/HEIF 证件照可解码识别；缺 pillow-heif 时按不可读走人工复核。"""
        from backend.app.services.image_reading import oriented_rgb

        try:
            import pillow_heif  # noqa: F401
        except ImportError:
            self.skipTest("pillow-heif 未安装")
        with temporary_directory() as directory:
            path = Path(directory, "portrait.heic")
            Image.new("RGB", (16, 12), (40, 120, 200)).save(path, format="HEIF")
            image = oriented_rgb(path)
            self.assertEqual(image.size, (16, 12))

    def test_animated_gif_keeps_frame_numbers(self):
        with temporary_directory() as directory:
            path = Path(directory, "fixture.gif")
            Image.new("RGB", (8, 8), "white").save(
                path, save_all=True, append_images=[Image.new("RGB", (8, 8), "black")])

            def ocr(_):
                return [([(0, 0), (4, 0), (4, 4), (0, 4)], "Synthetic", .99)], None

            self.assertEqual([row[1] for row in self.read(path, ocr)["rows"]], [1, 2])

    def test_document_references_do_not_override_titles(self):
        for primary, expected, text in (
                ("license", "license", "DRIVER LICENSE\nRestrictions imposed by law"),
                ("ein_notice", "ein_notice", "Notice CP 575\nWe assigned you an employer identification "
                 "number\nFile Form 1120 by the due date for your tax return"),
                ("articles", "articles", "ARTICLES OF INCORPORATION\nBYLAWS\n"
                 "The directors may amend the bylaws"),
                ("articles", "bylaws", "BYLAWS OF EXAMPLE INC\n"
                 "Operates pursuant to its Articles of Incorporation"),
                ("articles", "operating_agreement", "OPERATING AGREEMENT OF EXAMPLE LLC\n"
                 "The company was formed by filing its Articles of Organization"),
                ("articles", "articles", "ARTICLES OF ORGANIZATION\n"
                 "An operating agreement may be adopted by the members"),
                ("other", "tax_return", "Form 1120\nU.S. Corporation Income Tax Return\n"
                 "Name\nGross receipts or sales"),
                ("other", "other", "Please send your Form 1120 or similar tax return")):
            with self.subTest(expected=expected):
                rows = [demo.Region(line, 1, index) for index, line in enumerate(text.splitlines(), 1)]
                self.assertEqual(sorting_attachments.classify(rows, primary), expected)

    def test_distinct_headings_do_not_fabricate_company_fields(self):
        for text, kind in (
                ("Operating Agreement", "operating_agreement"),
                ("Certificate of Good Standing\nSecretary of State", "entity_status_certificate"),
                ("Bank Statement\nStatement Period\nBeginning Balance", "bank_statement"),
                ("SmartyStreets\nDelivery Point", "address_check"),
                ("U.S. Customs and Border Protection\nContinuous Bond\nPrincipal\nSurety", "customs_bond"),
                ("Continuous Bond\nPrincipal\nSurety", "other"),
                ("OpenCorporates\nCompanies\nJurisdiction\nCompany Number", "search_capture"),
                ("OpenCorporates\nAbout us", "other"),
                ("BY-LAWS\nARTICLE I\nMEETINGS OF STOCKHOLDERS", "bylaws"),
                ("INITIAL MINUTES OF MEETING\nMEMBERS", "meeting_minutes"),
                ("REGISTER OF DIRECTORS\nFULL NAME\nSERVICE ADDRESS", "register_of_directors"),
                ("REGISTER OF SHAREHOLDERS\nFULL NAME\nSHARES HELD", "register_of_shareholders"),
                ("CERTIFICATE OF INCUMBENCY\nSECRETARY", "certificate_of_incumbency"),
                ("POWER OF ATTORNEY\nCBP FORM 5291", "power_of_attorney"),
                ("CUSTOMS BOND | CLIENT APPLICATION\nCLIENT INTAKE", "customs_bond_application"),
                ("UNITED STATES OF AMERICA\nPERMANENT RESIDENT\nResident Since", "residence_card"),
                ("Credit notice only", "other")):
            with self.subTest(kind=kind):
                rows = [demo.Region(line, 1, index) for index, line in enumerate(text.splitlines(), 1)]
                self.assertEqual(sorting_attachments.classify(rows, "other"), kind)
        for text, filename, kind in (
                ("COMPANY NAME\nENTITY NUMBER\nREGISTRATION DATE", "公司秘书卡.pdf",
                 "company_secretary_card"),
                ("MEETING OF THE MEMBERS\nRESOLUTION\nSHARES", "会议记录.pdf",
                 "meeting_minutes"),
                ("COMMON\nPAR VALUE\nSHARES", "股票证书.pdf", "stock_certificate"),
                ("FULL NAME\nADDRESS\nSHARES HELD", "成员登记册.pdf",
                 "register_of_shareholders"),
                ("ARTICLESOFORGANIZATION\nENTITYNAME\nFILINGNUMBER", "scan.pdf",
                 "articles")):
            with self.subTest(filename=filename):
                rows = [demo.Region(line, 1, index) for index, line in enumerate(text.splitlines(), 1)]
                self.assertEqual(sorting_attachments.classify(rows, "other", filename), kind)
        for text, kind in (
                ("EXAMPLE LLC\nB20261234567\n08/18/2026\n42-1234567\nCalifornia\n"
                 "100 Main Street Suite 300, Los Angeles, CA 90001\n03/01/2027\n04/15/2027",
                 "company_secretary_card"),
                ("EXAMPLE LLC\n10:30 AM\n18 AUG 2026\nThe first meeting was called to order. "
                 "It was determined that a quorum was present.", "meeting_minutes"),
                ("INCORPORATED UNDER THE LAWS OF THE STATE OF CALIFORNIA\n"
                 "COMMON\n1,000\nPAR VALUE\n$0.01", "stock_certificate"),
                ("Filed with the NYS Department of State on 08/18/2026\n"
                 "Filing Number: 260818000083 DOS ID: 7998475", "registration"),
                ("NEW JERSEY DEPARTMENT OF THE TREASURY\n"
                 "Following are the articles that constitute its original certificate.\n"
                 "1. Name:\nEXAMPLE LLC\n2. Registered Agent:\nAGENT NAME\n"
                 "3. Registered Office:\n100 MAIN STREET", "articles")):
            with self.subTest(structured=kind):
                rows = [demo.Region(line, 1, index) for index, line in enumerate(text.splitlines(), 1)]
                self.assertEqual(sorting_attachments.classify(rows, "other", "scan.pdf"), kind)


WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
