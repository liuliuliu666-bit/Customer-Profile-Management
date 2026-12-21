"""缺件列表与详情共用的规则测试，使用合成材料补传和类型修正。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from backend.app.services import case_requirements, demo
from backend.app.storage import case_packages
from backend.app.storage.local_case_store import Store


class CaseRequirements(TestCase):
    def test_different_authority_addresses_require_statement_until_reclassified(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            store.add_account("tester", "synth-requirements")
            user, _ = store.login("tester", "synth-requirements")
            company = b"\nENTITY NAME: SYNTHETIC TERRACE LLC\n"
            archived = store.store_upload(user, [
                ("randomA.txt", b"CALIFORNIA SECRETARY OF STATE\nARTICLES OF ORGANIZATION" + company +
                 b"PRINCIPAL ADDRESS: 100 SAMPLE STREET\nSAMPLE CITY, CA 90000"),
                ("randomB.txt", b"INTERNAL REVENUE SERVICE\nEIN: 99-0001234\n" +
                 b"TAXPAYER NAME: SYNTHETIC TERRACE LLC\n200 SAMPLE STREET\nSAMPLE CITY, CA 90000"),
            ], kind="client")
            number = archived["case"]["case_no"]
            self.assertEqual(archived["case"]["materials"]["state"], "processing")
            store.recognize(store.claim())
            profile = store.detail(number, user)["case"]["materials"]
            self.assertIn("信息申报表", profile["missing"])
            self.assertIn("申请通知书", profile["missing"])
            self.assertNotIn("EIN", profile["missing"])
            store.store_upload(user, [("unknown.txt", b"unknown appendix")], number=number)
            store.recognize(store.claim())
            result = store.detail(number, user)
            self.assertEqual(result["case"]["materials"]["unclassified"], 1)
            result = case_packages.set_type(store, number, result["documents"][-1]["id"], "statement", user)
            self.assertNotIn("信息申报表", result["case"]["materials"]["missing"])
            self.assertEqual(result["case"]["materials"]["unclassified"], 0)
            store.store_upload(user, [("notice.txt", b"CALIFORNIA SECRETARY OF STATE\nAPPLICATION NOTICE" + company)],
                               number=number)
            store.recognize(store.claim())
            listed = store.list_cases(user, {})["items"][0]["materials"]
            self.assertNotIn("申请通知书", listed["missing"])

    def test_identity_and_incomplete_address_are_separate_from_absent_files(self):
        front = {"doc_type": "license", "role": "primary"}
        back = {"doc_type": "license_back", "role": "primary"}
        witness = {"doc_type": "ssn_record", "role": "witness"}
        initial = case_requirements.summarize([front, back, witness], False, "review")
        self.assertIn("驾照背面待确认", initial["review"])
        self.assertIn("地址待核", initial["review"])
        self.assertNotIn("信息申报表", initial["missing"])
        self.assertIn("法人 SSN 材料", initial["missing"])
        back["license_pair"] = True
        self.assertNotIn("驾照背面待确认", case_requirements.summarize([front, back], False, "same")["review"])

    def test_only_truly_absent_back_lists_missing_back(self):
        front = {"doc_type": "license", "role": "primary"}
        missing = case_requirements.summarize([front], False, "same")
        self.assertIn("驾照背面", missing["missing"])
        back = {"doc_type": "license_back", "role": "primary"}
        unmatched = case_requirements.summarize([front, back], False, "same")
        self.assertNotIn("驾照背面", unmatched["missing"])
        self.assertIn("驾照背面待确认", unmatched["review"])

    def test_application_notice_accepts_state_registration_but_not_statement_or_articles(self):
        base = [{"doc_type": "license", "role": "primary"},
                {"doc_type": "license_back", "role": "primary", "license_pair": True}]
        missing = case_requirements.summarize(base, False, "same")["missing"]
        self.assertIn("申请通知书", missing)
        self.assertNotIn("信息申报表", missing)
        registration = case_requirements.summarize(
            [*base, {"doc_type": "registration", "role": "primary"}], False, "same")["missing"]
        self.assertNotIn("申请通知书", registration)
        articles = case_requirements.summarize(
            [*base, {"doc_type": "articles", "role": "primary"}], False, "same")["missing"]
        self.assertIn("申请通知书", articles)
        statement = case_requirements.summarize(
            [*base, {"doc_type": "statement", "role": "primary"}], False, "same")["missing"]
        self.assertIn("申请通知书", statement)
        notice = case_requirements.summarize(
            [*base, {"doc_type": "application_notice", "role": "primary"}], False, "same")["missing"]
        self.assertNotIn("申请通知书", notice)


class SheetImageReview(TestCase):
    def test_misleading_street_screenshot_is_reclassified_by_content(self):
        from PIL import Image

        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            store.add_account("tester", "synth-sheet-review")
            user, _ = store.login("tester", "synth-sheet-review")
            created = store.store_upload(user, [("memo.txt", b"synthetic memo")], kind="client")
            number = created["case"]["case_no"]
            path = store.sheet_image_dir(number) / "street-view.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            image = Image.new("RGB", (240, 120), "white")
            image.paste("black", (20, 20, 200, 90))
            image.save(path)
            with store.db(write=True) as db:
                db.execute("""INSERT INTO case_sheet_images(case_no,position,kind,filename,sha256)
                              VALUES (?,?,?,?,?)""", (number, 1, "street_view", path.name, "0" * 64))

            def ocr(_):
                return [([(20, 20), (200, 20), (200, 60), (20, 60)], "Found 0 companies", .99)], 1

            changes = store.review_sheet_images(number, ocr)
            self.assertEqual(changes[1][1], "duplicate_check")
            self.assertEqual(store.detail(number, user)["sheet_images"][0]["kind"], "duplicate_check")


class AutomaticArchiveRules(TestCase):
    def complete_materials(self):
        return [
            {"doc_type": "license", "role": "primary"},
            {"doc_type": "license_back", "role": "primary", "license_pair": True},
            {"doc_type": "application_notice", "role": "primary"},
            {"doc_type": "ein_notice", "role": "primary"},
            {"doc_type": "ssn_record", "role": "primary", "person_link": True,
             "person_link_basis": "exact_person_match"},
            {"doc_type": "person_photo", "role": "primary", "person_link": True},
        ]

    def test_complete_case_is_auto_archive_ready(self):
        materials = case_requirements.summarize(self.complete_materials(), False, "same")
        self.assertEqual(materials["state"], "complete")
        self.assertTrue(materials["auto_archive"]["ready"])
        self.assertEqual(materials["auto_archive"]["state"], "ready")
        # 本地文件间地址已确认时，通用的“未发起外部地址查询”提示不应阻断自动归档。
        with_address_warning = case_requirements.summarize(
            self.complete_materials(), False, "same",
            [{"code": "address_pending", "status": "warn"}])
        self.assertTrue(with_address_warning["auto_archive"]["ready"])

    def test_missing_material_or_validation_error_blocks_auto_archive(self):
        materials = case_requirements.summarize(self.complete_materials()[:-1], False, "same")
        self.assertEqual(materials["auto_archive"]["state"], "blocked")
        self.assertFalse(materials["auto_archive"]["ready"])
        materials = case_requirements.summarize(
            self.complete_materials(), False, "same",
            [{"code": "identity_conflict", "status": "error"}])
        self.assertEqual(materials["auto_archive"]["state"], "blocked")
        self.assertIn("identity_conflict", materials["auto_archive"]["reasons"])

    def test_pending_material_links_keep_case_in_review(self):
        materials = self.complete_materials()
        materials[4]["person_link"] = False
        result = case_requirements.summarize(materials, False, "same")
        self.assertEqual(result["auto_archive"]["state"], "review")
        self.assertFalse(result["auto_archive"]["ready"])

    def test_person_match_normalizes_ocr_name_but_requires_exact_dob(self):
        rows = [SimpleNamespace(text="FULL NAME: AVERY SAMQLE", page=1, location=1),
                SimpleNamespace(text="DOB 03/04/1988", page=1, location=2)]
        detail = case_requirements.person_match_detail(rows, "AVERY SAMPLE", "1988-03-04")
        self.assertTrue(detail["matched"])
        self.assertEqual(detail["reason"], "fuzzy_person_match")
        self.assertFalse(case_requirements.person_match_detail(rows, "AVERY SAMPLE", "1988-03-05")["matched"])

    def test_address_uses_principal_over_different_mailing(self):
        ein_rows = [
            demo.Region("INTERNAL REVENUE SERVICE", 1, 1),
            demo.Region("TAXPAYER NAME: EXAMPLE LLC", 1, 2),
            demo.Region("PRINCIPAL ADDRESS: 100 SAMPLE STREET", 1, 3),
            demo.Region("SAMPLE CITY, CA 90000", 1, 4),
            demo.Region("MAILING ADDRESS: 900 OTHER ROAD", 1, 5),
            demo.Region("OTHER CITY, CA 90001", 1, 6),
        ]
        article_rows = [
            demo.Region("ARTICLES OF ORGANIZATION", 1, 1),
            demo.Region("ENTITY NAME: EXAMPLE LLC", 1, 2),
            demo.Region("PRINCIPAL ADDRESS: 100 SAMPLE STREET", 1, 3),
            demo.Region("SAMPLE CITY, CA 90000", 1, 4),
        ]
        companies = [
            ({"id": 1}, "ein_notice", {"company": ("EXAMPLE LLC", []), "ein": ("12-3456789", [])},
             {"rule": "federal_ein", "reason": "federal_scope"}),
            ({"id": 2}, "articles", {"company": ("EXAMPLE LLC", [])},
             {"rule": "company_ca", "reason": "filing_header"}),
        ]
        self.assertEqual(case_requirements.compare_addresses(companies, {1: ein_rows, 2: article_rows}, False), "same")
