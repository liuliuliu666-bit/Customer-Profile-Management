"""大图处理预算、新图片格式、PDF 裁剪旋转坐标与逐文件状态的合成回归。"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from backend.tests.tempdir import temporary_directory
from unittest import TestCase

import fitz
import numpy as np
from PIL import Image

from backend.app.api.local_case_api import bounded_page
from backend.app.services import local_recognition as recognition
from backend.app.storage.local_case_store import Store


class LargeImageOCRTest(TestCase):
    def setUp(self):
        temp = temporary_directory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_large_horizontal_vertical_and_exif_previews_share_evidence_frame(self):
        for width, height, orientation in ((4624, 3468, 1), (3468, 4624, 1), (4624, 3468, 6)):
            with self.subTest(size=(width, height), orientation=orientation):
                path = self.root / f"{width}-{orientation}.jpg"
                image = Image.new("RGB", (width, height), "white")
                image.paste("black", (width // 8, height // 8, width // 4, height // 4))
                exif = image.getexif()
                exif[274] = orientation
                image.save(path, exif=exif)
                digest = sha256(path.read_bytes()).digest()
                target = (.75, .125, .875, .25) if orientation == 6 else (.125, .125, .25, .25)

                def locate(array):
                    self.assertLessEqual(array.shape[0] * array.shape[1], recognition.MAX_PIXELS)
                    h, w = array.shape[:2]
                    x1, y1, x2, y2 = target
                    self.assertLess(array[int((y1 + y2) * h / 2), int((x1 + x2) * w / 2)].max(), 20)
                    return [([(x1*w, y1*h), (x2*w, y1*h), (x2*w, y2*h), (x1*w, y2*h)], "SYNTHETIC LLC", .99)], 1

                raw = recognition.read_original(path, locate, lambda *_: None)
                self.assertEqual(raw["rows"][0][2], target)
                with Image.open(BytesIO(bounded_page(path, 1))) as preview:
                    w, h = preview.size
                    x1, y1, x2, y2 = target
                    self.assertLess(max(preview.getpixel((int((x1+x2)*w/2), int((y1+y2)*h/2)))), 20)
                self.assertEqual(sha256(path.read_bytes()).digest(), digest)

    def test_ocr_preprocessing_upscales_and_preserves_normalized_boxes(self):
        path = self.root / "small.png"
        image = Image.new("RGB", (240, 120), "white")
        image.paste("black", (24, 24, 120, 72))
        image.save(path)
        target = (.1, .2, .5, .6)
        seen = []

        def ocr(array):
            seen.append(array.shape[:2])
            height, width = array.shape[:2]
            x1, y1, x2, y2 = target
            return [([(x1 * width, y1 * height), (x2 * width, y1 * height),
                      (x2 * width, y2 * height), (x1 * width, y2 * height)],
                     "SYNTHETIC LLC", .99)], 1

        raw = recognition.read_original(path, ocr, lambda *_: None)
        self.assertEqual(seen, [(360, 720)])
        for actual, expected in zip(raw["rows"][0][2], target):
            self.assertAlmostEqual(actual, expected, places=6)

    def test_ocr_preprocessing_enhances_low_contrast_and_skips_blank(self):
        from backend.app.services.image_reading import prepare_ocr_image
        low = Image.new("RGB", (1600, 800), (125, 125, 125))
        low.paste((145, 145, 145), (240, 160, 1360, 640))
        array = np.asarray(low)
        processed = prepare_ocr_image(array)
        self.assertIsNot(processed, array)
        self.assertEqual(processed.shape, array.shape)
        gray = processed.mean(axis=2)
        self.assertGreater(float(gray.max() - gray.min()), 30)
        blank = np.full((120, 240, 3), 255, dtype=np.uint8)
        self.assertIs(prepare_ocr_image(blank), blank)

    def test_ocr_preprocessing_falls_back_when_enhanced_image_has_no_text(self):
        path = self.root / "tiny.png"
        image = Image.new("RGB", (240, 120), "white")
        image.paste("black", (20, 20, 60, 60))
        image.save(path)
        seen = []
        target = (.1, .2, .5, .6)

        def ocr(array):
            seen.append(array.shape[:2])
            if array.shape[1] > 240:
                return [], 1
            height, width = array.shape[:2]
            x1, y1, x2, y2 = target
            return [([(x1 * width, y1 * height), (x2 * width, y1 * height),
                      (x2 * width, y2 * height), (x1 * width, y2 * height)],
                     "SYNTHETIC LLC", .99)], 1

        raw = recognition.read_original(path, ocr, lambda *_: None)
        self.assertEqual(seen, [(360, 720), (120, 240)])
        for actual, expected in zip(raw["rows"][0][2], target):
            self.assertAlmostEqual(actual, expected, places=6)

    def test_rotated_cropped_pdf_text_evidence_matches_preview(self):
        path = self.root / "layout.pdf"
        with fitz.open() as pdf:
            page = pdf.new_page(width=600, height=450)
            page.insert_text((180, 190), "SYNTHETIC EVIDENCE FIXTURE LINE", fontsize=18)
            page.set_cropbox(fitz.Rect(40, 50, 560, 410))
            page.set_rotation(90)
            pdf.save(path)
        raw = recognition.read_original(path, lambda _: self.fail("text layer expected"), lambda *_: None)
        _, _, box = raw["rows"][0]
        with Image.open(BytesIO(bounded_page(path, 1))) as frame:
            w, h = frame.size
            cropped = frame.crop(tuple(round(scale*v) for scale, v in zip((w,h,w,h), box))).convert("L")
            pixels_under_box = cropped.histogram()
            self.assertGreater(sum(pixels_under_box[:90]), 50)

    def test_files_expose_limit_damage_no_text_and_no_fields(self):
        store = Store(self.root / "data", lambda _: ([], 1))
        store.add_account("synthetic", "synthetic-pass")
        user, _ = store.login("synthetic", "synthetic-pass")
        limit = self.root / "oversized.png"
        Image.new("L", (6400, 5100), 255).save(limit)
        empty = self.root / "blank.png"
        Image.new("L", (100, 100), 255).save(empty)
        upload = store.store_upload(user, [(limit.name, limit.read_bytes()), (empty.name, empty.read_bytes()),
                                          ("broken.jpg", b"invalid fixture"), ("unmapped.txt", b"Unrelated fixture line")],
                                    kind="client")
        store.recognize(store.claim())
        detail = store.detail(upload["case"]["case_no"], user)
        self.assertEqual({doc["filename"]: doc["ocr_status"] for doc in detail["documents"]},
                         {"oversized.png": "processing_limit", "blank.png": "no_text", "broken.jpg": "unreadable",
                          "unmapped.txt": "no_fields"})

    def test_jfif_jpe_webp_bmp_tiff_decode_like_their_real_format(self):
        """JFIF/JPE 按 JPEG 解码，WebP/BMP/单页 TIFF 正常进识别与预览。"""
        from backend.app.services.image_reading import oriented_rgb
        base = Image.new("RGB", (24, 18), (10, 120, 200))
        cases = {"photo.jfif": dict(format="JPEG", quality=90), "photo.jpe": dict(format="JPEG"),
                 "photo.webp": dict(format="WEBP"), "photo.bmp": dict(format="BMP"),
                 "scan.tif": dict(format="TIFF")}
        for name, options in cases.items():
            path = self.root / name
            base.save(path, **options)
            with oriented_rgb(path) as _:
                pass
            image = oriented_rgb(path)
            self.assertEqual(image.size, (24, 18))
            self.assertLess(image.getpixel((6, 6))[0], 60)
            preview = Image.open(BytesIO(bounded_page(path, 1)))
            self.assertEqual(preview.format, "JPEG")

    def test_jfif_extension_rejected_never_matches_mpo_multiframe_guard(self):
        """JFIF 后缀的多帧 JPEG 只允许主帧（MPO），其余帧按不支持处理。"""
        from backend.app.services.image_reading import UnreadableOriginal, oriented_rgb
        path = self.root / "sequence.jfif"
        Image.new("RGB", (16, 12), "white").save(
            path, format="MPO", save_all=True, append_images=[Image.new("RGB", (16, 12), "black")])
        self.assertEqual(oriented_rgb(path).getpixel((0, 0)), (255, 255, 255))
        path = self.root / "frames.jfif"
        Image.new("RGB", (16, 12), "white").save(
            path, format="GIF", save_all=True, append_images=[Image.new("RGB", (16, 12), "black")])
        with self.assertRaises(UnreadableOriginal):
            oriented_rgb(path)

    def test_multipage_tiff_shares_gif_frame_budget_and_pages(self):
        """多页 TIFF 与 GIF 共用帧数预算；超页数按超出安全处理限制拒绝。"""
        from backend.app.services.image_reading import ProcessingLimit
        frames = [Image.new("RGB", (8, 8), "white"), Image.new("RGB", (8, 8), "black")]
        path = self.root / "stack.tif"
        frames[0].save(path, format="TIFF", save_all=True, append_images=frames[1:])

        def ocr(_):
            return [([(0, 0), (4, 0), (4, 4), (0, 4)], "SYNTHETIC LLC", .99)], 1

        raw = recognition.read_original(path, ocr, lambda *_: None)
        self.assertEqual([row[1] for row in raw["rows"]], [1, 2])
        over = self.root / "over.tif"
        pages = [Image.new("RGB", (8, 8), "white") for _ in range(recognition.MAX_PAGES + 1)]
        pages[0].save(over, format="TIFF", save_all=True, append_images=pages[1:])
        with self.assertRaises(ProcessingLimit):
            recognition.read_original(over, ocr, lambda *_: None)
        with Image.open(BytesIO(bounded_page(path, 2))) as preview:
            self.assertLessEqual(max(preview.size), 1500)

    def test_store_accepts_new_image_suffixes_and_rejects_unknown(self):
        """上传层放行 JFIF/JPE/WebP/BMP/TIFF，未知后缀沿用原拒收文案。"""
        store = Store(self.root / "data", lambda _: self.fail("no OCR expected"))
        store.add_account("synthetic", "synthetic-pass")
        user, _ = store.login("synthetic", "synthetic-pass")
        files = [(name, name.encode()) for name in
                 ("a.jfif", "b.jpe", "c.webp", "d.bmp", "e.tif", "f.tiff", "g.exe")]
        upload = store.store_upload(user, files, kind="client")
        detail = store.detail(upload["case"]["case_no"], user)
        self.assertEqual({doc["filename"] for doc in detail["documents"]},
                         {"a.jfif", "b.jpe", "c.webp", "d.bmp", "e.tif", "f.tiff"})
        with store.db() as db:
            rejected = db.execute("""SELECT reason FROM intake_entries
                                     WHERE case_no=? AND status='rejected' AND original_name='g.exe'""",
                                  (upload["case"]["case_no"],)).fetchall()
        self.assertEqual(len(rejected), 1)
        self.assertIn("格式不受支持", rejected[0]["reason"])
        for suffix in (".jfif", ".jpe", ".webp", ".bmp", ".tif", ".tiff"):
            self.assertIn(suffix, recognition.MIME)

    def test_retry_keeps_manual_field_when_all_originals_fail(self):
        store = Store(self.root / "data", lambda _: self.fail("damaged original cannot run OCR"))
        store.add_account("synthetic", "synthetic-pass")
        user, _ = store.login("synthetic", "synthetic-pass")
        case = store.store_upload(user, [("broken.jpg", b"invalid fixture")], kind="client")["case"]["case_no"]
        store.recognize(store.claim())
        job = store.jobs(case, user)["items"][0]
        self.assertEqual(job["status"], "failed")
        store.edit(case, "company.name", "SYNTHETIC REVIEW LLC", user)
        store.change_job(job["id"], user, "retry")
        store.recognize(store.claim())
        detail = store.detail(case, user)
        company = next(field for field in detail["fields"] if field["key"] == "company.name")
        self.assertEqual((company["value"], company["method"]), ("SYNTHETIC REVIEW LLC", "manual"))
        self.assertEqual(detail["documents"][0]["ocr_status"], "unreadable")
        self.assertEqual([item["id"] for item in store.jobs(case, user)["items"]], [job["id"]])
