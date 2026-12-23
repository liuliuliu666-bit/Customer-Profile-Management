"""地址核验状态、人工结论、缺件联动、快照与权限。"""
from pathlib import Path
from unittest import TestCase
import json

from backend.app.storage import address_reviews
from backend.app.storage.local_case_store import ApiError, Store
from backend.tests.tempdir import temporary_directory


def payload(company="ADDRESS SAMPLE LLC", tax="100 SAMPLE STREET", filing="100 SAMPLE ST"):
    article = (f"CALIFORNIA SECRETARY OF STATE\nARTICLES OF ORGANIZATION\nENTITY NAME: {company}\n"
               f"PRINCIPAL ADDRESS: {filing}\nSAMPLE CITY, CA 90000").encode()
    ein = (f"INTERNAL REVENUE SERVICE\nEIN: 99-0012345\nTAXPAYER NAME: {company}\n"
           f"{tax}\nSAMPLE CITY, CA 90000").encode()
    return [("ein.txt", ein), ("articles.txt", article)]


class AddressReviewTest(TestCase):
    def store(self, directory):
        store = Store(Path(directory))
        store.add_account("owner", "address-owner")
        store.add_account("other", "address-owner")
        store.add_account("admin", "address-owner", "admin")
        owner, _ = store.login("owner", "address-owner")
        other, _ = store.login("other", "address-owner")
        admin, _ = store.login("admin", "address-owner")
        return store, owner, other, admin

    def make(self, store, owner, **kwargs):
        created = store.store_upload(owner, payload(**kwargs), kind="client")
        store.recognize(store.claim())
        return created["case"]["case_no"]

    def test_address_highlight_uses_both_lines_on_same_page(self):
        with temporary_directory() as directory:
            store, owner, _, _ = self.store(directory)
            number = self.make(store, owner)
            with store.db(write=True) as db:
                doc = db.execute("SELECT id FROM documents WHERE case_no=?", (number,)).fetchone()[0]
                rows = [["100 SAMPLE ST", 1, [.14, .23, .32, .25]],
                        ["SAMPLE CITY, CA 90000", 1, [.14, .26, .36, .28]]]
                db.execute("UPDATE documents SET cached=? WHERE id=?", (json.dumps({"rows": rows}), doc))
                evidence = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000", "page": 1,
                            "document_id": doc, "bbox": [.1, .1, .3, .2]}
                self.assertEqual(address_reviews._align_address(db, evidence)["bbox"], (.14, .23, .36, .28))
                evidence["page"] = 2
                self.assertEqual(address_reviews._align_address(db, evidence), evidence)

    def test_usps_abbreviation_is_same_and_unit_or_street_is_different(self):
        with temporary_directory() as directory:
            store, owner, _, _ = self.store(directory)
            same = self.make(store, owner)
            self.assertEqual(address_reviews.detail(store, same, owner)["item"]["auto_status"], "same")
            different = self.make(store, owner, filing="102 SAMPLE ST")
            self.assertEqual(address_reviews.detail(store, different, owner)["item"]["auto_status"], "different")
            unit = self.make(store, owner, filing="100 SAMPLE STREET APT 2")
            self.assertEqual(address_reviews.detail(store, unit, owner)["item"]["auto_status"], "different")

    def test_statement_information_can_be_the_authoritative_filing_address(self):
        with temporary_directory() as directory:
            store, owner, _, _ = self.store(directory)
            statement = (b"CALIFORNIA SECRETARY OF STATE\nSTATEMENT OF INFORMATION\nENTITY NAME: ADDRESS SAMPLE LLC\n"
                         b"PRINCIPAL ADDRESS: 100 SAMPLE STREET\nSAMPLE CITY, CA 90000")
            ein = (b"INTERNAL REVENUE SERVICE\nEIN: 99-0012345\nTAXPAYER NAME: ADDRESS SAMPLE LLC\n"
                   b"100 SAMPLE ST\nSAMPLE CITY, CA 90000")
            created = store.store_upload(owner, [("ein.txt", ein), ("statement.txt", statement)], kind="client")
            store.recognize(store.claim())
            detail = address_reviews.detail(store, created["case"]["case_no"], owner)
            self.assertEqual(detail["item"]["auto_status"], "same")
            self.assertIsNotNone(detail["ein"])
            self.assertIsNotNone(detail["filing"])
            self.assertEqual(detail["missing"], [])

    def test_historical_fields_without_required_still_list(self):
        with temporary_directory() as directory:
            store, owner, _, _ = self.store(directory)
            number = self.make(store, owner)
            with store.db(write=True) as db:
                result = json.loads(db.execute("SELECT result FROM cases WHERE case_no=?",
                                               (number,)).fetchone()[0])
                for field in result.get("fields", []):
                    field.pop("required", None)
                db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), number))
            listed = address_reviews.list_reviews(store, owner, {})
            self.assertEqual(listed["total"], 1)
            self.assertEqual(store.detail(number, owner)["case"]["required_total"], 0)

    def test_missing_side_and_subject_conflict_are_review_with_reasons(self):
        with temporary_directory() as directory:
            store, owner, _, _ = self.store(directory)
            number = self.make(store, owner)
            with store.db(write=True) as db:
                db.execute("DELETE FROM intake_entries WHERE document_id IN "
                           "(SELECT id FROM documents WHERE role='primary' AND filename LIKE 'ein%')")
                db.execute("DELETE FROM case_material_types WHERE document_id IN "
                           "(SELECT id FROM documents WHERE role='primary' AND filename LIKE 'ein%')")
                db.execute("DELETE FROM documents WHERE role='primary' AND filename LIKE 'ein%'")
            detail = address_reviews.detail(store, number, owner)
            self.assertEqual(detail["item"]["auto_status"], "review")
            self.assertIn("缺少 EIN 税号信", detail["missing"])

    def test_manual_different_links_statement_and_same_removes_it(self):
        with temporary_directory() as directory:
            store, owner, _, _ = self.store(directory)
            number = self.make(store, owner)
            address_reviews.save(store, number, owner, {"status": "different", "reason": "两侧门牌不同"})
            self.assertIn("信息申报表", store.detail(number, owner)["case"]["materials"]["missing"])
            address_reviews.save(store, number, owner, {"status": "same", "reason": "核对后确认同址"})
            self.assertNotIn("信息申报表", store.detail(number, owner)["case"]["materials"]["missing"])

    def test_manual_conclusion_references_latest_external_receipt(self):
        with temporary_directory() as directory:
            store, owner, _, _ = self.store(directory)
            number = self.make(store, owner)
            with store.db(write=True) as db:
                cursor = db.execute("""INSERT INTO smarty_receipts(
                    case_no,address_field,input_json,status,cache_key,rule_version,checked_at)
                    VALUES (?,'company.principal_address','{}','invalid','key','rules',?)""",
                    (number, 1.0))
                receipt_id = cursor.lastrowid
            detail = address_reviews.save(
                store, number, owner, {"status": "same", "reason": "外部无效但业务确认同址"})
            self.assertEqual(detail["item"]["manual_status"], "same")
            self.assertEqual(detail["item"]["manual_external_receipt_id"], receipt_id)

    def test_auto_change_keeps_manual_and_flags_snapshot(self):
        with temporary_directory() as directory:
            store, owner, _, _ = self.store(directory)
            number = self.make(store, owner)
            address_reviews.save(store, number, owner, {"status": "same", "reason": "人工确认同址"})
            with store.db(write=True) as db:
                db.execute("UPDATE documents SET cached=NULL WHERE case_no=?", (number,))
                db.execute("UPDATE cases SET result=? WHERE case_no=?", ('{"fields":[],"checks":[],"documents":{}}', number))
            item = address_reviews.detail(store, number, owner)["item"]
            self.assertEqual(item["manual_status"], "same")
            self.assertTrue(item["auto_changed"])

    def test_deleted_case_is_excluded_from_address_review_list(self):
        with temporary_directory() as directory:
            store, owner, _other, admin = self.store(directory)
            number = self.make(store, owner)
            deleted = store.delete_batch(owner, [number])
            self.assertEqual(deleted["deleted"], [number])
            for user in (owner, admin):
                listed = address_reviews.list_reviews(store, user, {"status": "all"})
                self.assertEqual(listed["items"], [])
                self.assertEqual(listed["total"], 0)
                self.assertEqual(listed["counts"].get("unverified", 0), 0)
            with store.db() as db:
                archived = db.execute(
                    "SELECT case_no,deleted_at FROM cases WHERE original_no=?", (number,)).fetchone()
            self.assertIsNotNone(archived)
            self.assertIsNotNone(archived["deleted_at"])

    def test_case_number_order_is_shared_by_pages_and_batch_preview(self):
        with temporary_directory() as directory:
            store, owner, _, _ = self.store(directory)
            numbers = ["2026010102", "20260101101", "202601011000", "20260102001"]
            # 建档顺序与编号不同，历史两位和四位流水号都应按数值排序。
            for number in (numbers[2], numbers[1], numbers[0], numbers[3]):
                store.store_upload(owner, payload(company=f"SAMPLE {number} LLC"), number=number, kind="client")
                store.recognize(store.claim())
            query = {"status": "all", "limit": "2"}
            first = address_reviews.list_reviews(store, owner, query)
            second = address_reviews.list_reviews(store, owner, {**query, "offset": "2"})
            full = address_reviews.list_reviews(store, owner, query, all_results=True)
            self.assertEqual([item["case_no"] for item in first["items"]], numbers[:2])
            self.assertEqual([item["case_no"] for item in second["items"]], numbers[2:])
            self.assertEqual([item["case_no"] for item in full["items"]], numbers)

    def test_other_user_404_and_filters_are_scoped(self):
        with temporary_directory() as directory:
            store, owner, other, admin = self.store(directory)
            number = self.make(store, owner)
            with self.assertRaises(ApiError) as denied:
                address_reviews.detail(store, number, other)
            self.assertEqual(denied.exception.status, 404)
            self.assertEqual(address_reviews.list_reviews(store, other, {})["items"], [])
            self.assertEqual([item["case_no"] for item in address_reviews.list_reviews(store, admin, {"status": "all"})["items"]],
                             [number])
            listed = address_reviews.list_reviews(store, owner, {"status": "same"})
            self.assertEqual([item["case_no"] for item in listed["items"]], [number])
