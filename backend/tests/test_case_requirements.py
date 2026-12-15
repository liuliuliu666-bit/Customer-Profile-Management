"""缺件列表与详情共用的规则测试，使用合成材料补传和类型修正。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from backend.app.services import case_requirements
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

    def test_application_notice_is_required_but_statement_is_not(self):
        base = [{"doc_type": "license", "role": "primary"},
                {"doc_type": "license_back", "role": "primary", "license_pair": True}]
        missing = case_requirements.summarize(base, False, "same")["missing"]
        self.assertIn("申请通知书", missing)
        self.assertNotIn("信息申报表", missing)
        statement = case_requirements.summarize(
            [*base, {"doc_type": "statement", "role": "primary"}], False, "same")["missing"]
        self.assertIn("申请通知书", statement)
        notice = case_requirements.summarize(
            [*base, {"doc_type": "application_notice", "role": "primary"}], False, "same")["missing"]
        self.assertNotIn("申请通知书", notice)
