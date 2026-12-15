"""图片解码健康自检与多数图片同时不可读的聚合提示。"""
from unittest import TestCase

from backend.app.api.local_case_api import image_decoder_status
from backend.app.services import case_requirements
from backend.app.services import local_recognition


class ImageDecoderStatusTest(TestCase):
    def test_status_has_pillow_cv2_and_combined_result(self):
        status = image_decoder_status()
        self.assertIn(status["pillow"], ("ok", "failed"))
        self.assertIn(status["cv2"], ("ok", "failed"))
        self.assertIn(status["image_decoder"], ("ok", "unavailable"))
        self.assertEqual(status["image_decoder"] == "ok",
                         status["pillow"] == status["cv2"] == "ok")

    def test_most_images_unreadable_emit_one_aggregate(self):
        docs = [{"id": 1, "filename": "a.jpg", "mime": "image/jpeg", "role": "primary"},
                {"id": 2, "filename": "b.png", "mime": "image/png", "role": "primary"},
                {"id": 3, "filename": "c.jpg", "mime": "image/jpeg", "role": "primary"},
                {"id": 4, "filename": "x.txt", "mime": "text/plain", "role": "primary"}]
        texts = {4: {"rows": [["unclassified appendix", 1, 1]], "pages": ["text"]}}
        _, checks, _ = local_recognition.extract_case(
            docs, texts, read_errors={1: "unreadable", 2: "unreadable", 3: "unreadable"})
        codes = [item["code"] for item in checks]
        self.assertEqual(codes.count("image_decoder_unavailable"), 1)
        self.assertNotIn("file_unreadable", codes)

    def test_unreadable_back_stays_present_and_only_needs_review(self):
        docs = [
            {"id": 1, "filename": "驾照正面.jpg", "mime": "image/jpeg", "role": "primary"},
            {"id": 2, "filename": "驾照反面.jpg", "mime": "image/jpeg", "role": "primary"},
        ]
        texts = {1: {"rows": [
            ["CALIFORNIA DRIVER LICENSE", 1, 1], ["DL D1234567", 1, 2],
            ["DOB 03/04/1988", 1, 3], ["EXP 03/04/2027", 1, 4],
            ["FN AVERY", 1, 5], ["LN SAMPLE", 1, 6],
        ], "pages": ["image"]}}
        _, checks, documents = local_recognition.extract_case(
            docs, texts, read_errors={2: "unreadable"})
        materials = [{"doc_type": documents[doc["id"]]["doc_type"], "role": "primary"} for doc in docs]
        summary = case_requirements.summarize(materials, False, "same")
        self.assertEqual(documents[2]["doc_type"], "license_back")
        self.assertNotIn("驾照背面", summary["missing"])
        self.assertIn("驾照背面待确认", summary["review"])
        self.assertTrue(any(check["code"] == "license_back_review" for check in checks))
