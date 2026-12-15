"""字段级 Agent 路由、坐标校验、上限、缓存和失败保留。"""
from tempfile import TemporaryDirectory
from unittest import TestCase
from pathlib import Path
from urllib.error import HTTPError

from backend.app.agents import field_review
from backend.app.agents.recognition import Candidate, Evidence
from backend.app.agents.qwen_sorting import Config, QwenVision
from backend.app.agents.recognition import Document, VisionRequest
from backend.app.services import local_recognition


def fields(status="low_confidence", keys=("officer.id_expire",)):
    return [{"key": key, "value": "", "status": status,
             "sources": [{"document_id": 1, "page": 1, "bbox": (.2, .3, .6, .4)}]}
            for key in keys]


DOCS = [{"id": 1, "role": "primary", "filename": "license.jpg", "path": "license.jpg", "digest": "a" * 64}]
TEXTS = {1: {"rows": [["4bEXP", 1, (.2, .3, .4, .35)]], "pages": ["rapidocr"]}}


class Provider:
    def __init__(self, value="2026-11-04", sleep=0):
        self.value, self.sleep, self.seen = value, sleep, []

    def __call__(self, request):
        import time
        self.seen.append(request)
        if self.sleep:
            time.sleep(self.sleep)
        return (Candidate(request.case_no, request.field_keys[0], self.value,
                          (Evidence(request.documents[0].id, 1, (.2, .3, .5, .4)),)),)


class ErrorProvider:
    def __init__(self, code):
        self.code = code

    def __call__(self, request):
        raise HTTPError("https://example", self.code, "failed", {}, None)


class FieldReviewTest(TestCase):
    def reviewer(self, provider, directory, calls=4, timeout=1):
        return field_review.FieldReviewer(provider, directory=directory, calls=calls, timeout=timeout)

    def test_single_field_crop_is_used_and_success_is_merged(self):
        with TemporaryDirectory() as directory:
            old = field_review._crop
            field_review._crop = lambda *_: b"jpeg"
            try:
                provider = Provider()
                result, stats, _ = self.reviewer(provider, directory).run(
                    "C1", Path(directory), DOCS, TEXTS, fields(), ocr_fields={1: "license"})
            finally:
                field_review._crop = old
            self.assertEqual(stats["calls"], 1)
            self.assertEqual(result[0]["value"], "2026-11-04")
            self.assertEqual(result[0]["method"], "local_agent")
            self.assertEqual(provider.seen[0].field_keys, ("officer.id_expire",))
            self.assertEqual(len(provider.seen[0].documents), 1)

    def test_cache_skips_normal_rerun_and_force_retries(self):
        with TemporaryDirectory() as directory:
            old = field_review._crop
            field_review._crop = lambda *_: b"jpeg"
            try:
                provider = Provider()
                reviewer = self.reviewer(provider, directory)
                reviewer.run("C1", Path(directory), DOCS, TEXTS, fields(), ocr_fields={1: "license"})
                _, stats, _ = reviewer.run("C1", Path(directory), DOCS, TEXTS, fields(), ocr_fields={1: "license"})
                self.assertEqual(stats["cache_hits"], 1)
                reviewer.run("C1", Path(directory), DOCS, TEXTS, fields(), force=True, ocr_fields={1: "license"})
            finally:
                field_review._crop = old
            self.assertEqual(len(provider.seen), 2)

    def test_timeout_keeps_field_and_is_counted(self):
        with TemporaryDirectory() as directory:
            old = field_review._crop
            field_review._crop = lambda *_: b"jpeg"
            try:
                result, stats, _ = self.reviewer(Provider(sleep=.2), directory, timeout=.02).run(
                    "C1", Path(directory), DOCS, TEXTS, fields(), ocr_fields={1: "license"})
            finally:
                field_review._crop = old
            self.assertEqual(stats["timeout"], 1)
            self.assertEqual(stats["calls"], 2)
            self.assertEqual(result[0]["value"], "")

    def test_invalid_value_and_outside_bbox_are_rejected(self):
        with TemporaryDirectory() as directory:
            old = field_review._crop
            field_review._crop = lambda *_: b"jpeg"
            try:
                result, _, _ = self.reviewer(Provider(value="not-a-date"), directory).run(
                    "C1", Path(directory), DOCS, TEXTS, fields(), ocr_fields={1: "license"})
            finally:
                field_review._crop = old
            self.assertEqual(result[0]["value"], "")

    def test_429_and_401_are_unavailable_and_keep_fields(self):
        for code in (429, 401):
            with self.subTest(code=code), TemporaryDirectory() as directory:
                old = field_review._crop
                field_review._crop = lambda *_: b"jpeg"
                try:
                    result, stats, _ = self.reviewer(ErrorProvider(code), directory).run(
                        "C1", Path(directory), DOCS, TEXTS, fields(), ocr_fields={1: "license"})
                finally:
                    field_review._crop = old
                self.assertEqual(stats["unavailable"], 2)
                self.assertEqual(result[0]["value"], "")

    def test_call_limit_and_two_regions_per_document(self):
        with TemporaryDirectory() as directory:
            old = field_review._crop
            field_review._crop = lambda *_: b"jpeg"
            keys = ("officer.id_expire", "officer.id_issue", "person.dob", "person.address",
                    "person.id_number", "officer.name")
            try:
                _, stats, _ = self.reviewer(Provider("2026-11-04"), directory, calls=4).run(
                    "C1", Path(directory), DOCS, TEXTS, fields(keys=keys), ocr_fields={1: "license"})
            finally:
                field_review._crop = old
            self.assertEqual(stats["calls"], 2)
            self.assertEqual(stats["eligible"], 2)

    def test_cache_hit_and_unavailable_do_not_drop_other_fields(self):
        with TemporaryDirectory() as directory:
            old = field_review._crop
            field_review._crop = lambda *_: b"jpeg"
            try:
                reviewer = self.reviewer(Provider("2026-11-04"), directory)
                reviewer.run("C1", Path(directory), DOCS, TEXTS, fields(), ocr_fields={1: "license"})
                result, stats, _ = reviewer.run("C1", Path(directory), DOCS, TEXTS,
                                                fields(keys=("officer.id_expire", "officer.name")),
                                                ocr_fields={1: "license"})
            finally:
                field_review._crop = old
            self.assertEqual(stats["cache_hits"], 1)
            self.assertTrue(all(field["key"] for field in result))

    def test_expiry_agent_does_not_replace_valid_issue(self):
        lines = ["ARKANSAS", "DRIVER LICENSE", "1HARBOR", "2MORGAN LEE", "3DOB11/04/1981",
                 "4bEXP11/04/2046 4aISS11/22/2020"]
        docs = [{"id": 1, "role": "primary", "filename": "license.jpg", "path": "license.jpg",
                 "digest": "b" * 64}]
        texts = {1: {"rows": [[text, 1, (.1, .1 + index * .05, .8, .14 + index * .05)]
                              for index, text in enumerate(lines)], "pages": ["rapidocr"]}}
        fields, _, _ = local_recognition.extract_case(docs, texts, originals=None)
        with TemporaryDirectory() as directory:
            old = field_review._crop
            field_review._crop = lambda *_: b"jpeg"
            try:
                result, _, _ = self.reviewer(Provider("2026-11-04"), directory).run(
                    "C1", Path(directory), docs, texts, fields, ocr_fields={1: "license"})
            finally:
                field_review._crop = old
        values = {field["key"]: (field.get("value"), field.get("status")) for field in result}
        self.assertEqual(values["officer.id_issue"][0], "2020-11-22")
        self.assertEqual(values["officer.id_expire"], ("2026-11-04", "extracted"))

    def test_agent_2046_is_low_against_2020_issue(self):
        lines = ["ARKANSAS", "DRIVER LICENSE", "1HARBOR", "2MORGAN LEE", "3DOB11/04/1981",
                 "4bEXP11/04/2046 4aISS11/22/2020"]
        docs = [{"id": 1, "role": "primary", "filename": "license.jpg", "path": "license.jpg",
                 "digest": "c" * 64}]
        texts = {1: {"rows": [[text, 1, (.1, .1 + index * .05, .8, .14 + index * .05)]
                              for index, text in enumerate(lines)], "pages": ["rapidocr"]}}
        fields, _, _ = local_recognition.extract_case(docs, texts, originals=None)
        with TemporaryDirectory() as directory:
            old = field_review._crop
            field_review._crop = lambda *_: b"jpeg"
            try:
                result, _, _ = self.reviewer(Provider("2046-11-04"), directory).run(
                    "C1", Path(directory), docs, texts, fields, ocr_fields={1: "license"})
            finally:
                field_review._crop = old
        expiry = next(field for field in result if field["key"] == "officer.id_expire")
        self.assertEqual(expiry["value"], "")

    def test_qwen_identity_list_without_bbox_uses_crop_and_normalizes_date(self):
        response = {"choices": [{"message": {"content": '```json\n[{"field":"id_type","text":"license"},'
                                                  '{"field":"officer.id_expire","text":"11/04/2026"}]\n```'}}]}
        vision = QwenVision(Config("https://example", "qwen-vl-ocr-2025-11-20", 1, 1, "key"),
                            transport=lambda *_: response)
        document = Document(1, Path(), 1, page_number=1, page_image=b"jpeg", page_region=(.2, .3, .6, .5))
        result = vision(VisionRequest("C1", (document,), ("officer.id_expire",)))
        self.assertEqual([(item.field_key, item.value) for item in result], [("officer.id_expire", "2026-11-04")])
        self.assertEqual(result[0].evidence[0].bbox, (.2, .3, .6, .5))

    def test_agent_multiline_address_and_nine_digit_zip_are_normalized(self):
        value = field_review._normalized(
            "person.address", "5942 TUJUNGA AVE\nAPT 16\nNORTH HOLLYWOOD, CA 916011159")
        self.assertEqual(value, "5942 TUJUNGA AVE, APT 16, NORTH HOLLYWOOD, CA 91601")
        self.assertTrue(field_review._valid_value("person.address", value))
