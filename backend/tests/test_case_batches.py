"""档案批次主记录、单档归属、过滤和跨账号隔离的存储级回归。"""
from pathlib import Path
from unittest import TestCase

from backend.app.storage import case_batches
from backend.app.storage.local_case_store import ApiError, Store
from backend.tests.tempdir import temporary_directory


class CaseBatchTest(TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))
        self.store.add_account("owner", "synthetic-pass")
        self.store.add_account("other", "synthetic-pass")
        self.owner, _ = self.store.login("owner", "synthetic-pass")
        self.other, _ = self.store.login("other", "synthetic-pass")

    def upload(self, user=None, **options):
        return self.store.store_upload(
            user or self.owner,
            [("formation.txt", b"Company legal name: SYNTHETIC BATCH LLC\n")],
            kind="client", **options)

    def test_single_uploads_create_or_join_batches_without_cross_account_leaks(self):
        first = self.upload(batch_name="客户批次 A")
        batch_id = first["case"]["batch_id"]
        self.assertTrue(batch_id)
        self.assertEqual(first["case"]["batch_name"], "客户批次 A")
        second = self.upload(batch_id=batch_id)
        self.assertEqual(second["case"]["batch_id"], batch_id)

        listed = case_batches.list_for_user(self.store, self.owner)
        self.assertEqual(len(listed["items"]), 1)
        self.assertEqual(listed["items"][0]["name"], "客户批次 A")
        self.assertEqual(listed["items"][0]["total_cases"], 2)
        self.assertEqual(listed["days"][0]["batch_count"], 1)
        self.assertEqual(listed["days"][0]["total_cases"], 2)
        self.assertEqual(case_batches.list_for_user(self.store, self.other)["items"], [])
        with self.assertRaises(ApiError) as denied:
            self.upload(self.other, batch_id=batch_id)
        self.assertEqual(denied.exception.status, 404)

    def test_batch_filter_and_ungrouped_view_scope_case_stats(self):
        first = self.upload(batch_name="过滤批次")
        second = self.upload(batch_name="另一批次")
        with self.store.db(write=True) as db:
            db.execute("UPDATE cases SET batch_id=NULL WHERE case_no=?", (second["case"]["case_no"],))

        batch_page = self.store.list_cases(self.owner, {"batch_id": str(first["case"]["batch_id"])})
        self.assertEqual([item["case_no"] for item in batch_page["items"]], [first["case"]["case_no"]])
        self.assertEqual(batch_page["stats"]["total"], 1)
        ungrouped = self.store.list_cases(self.owner, {"batch_id": "ungrouped"})
        self.assertEqual([item["case_no"] for item in ungrouped["items"]], [second["case"]["case_no"]])
        self.assertEqual(ungrouped["stats"]["total"], 1)

    def test_days_use_beijing_date_and_filter_child_batches(self):
        first = self.upload(batch_name="16 日批次")
        second = self.upload(batch_name="17 日批次")
        with self.store.db(write=True) as db:
            db.execute("UPDATE case_batches SET created_at=? WHERE id=?",
                       ("2026-12-16T15:30:00+00:00", first["case"]["batch_id"]))
            db.execute("UPDATE case_batches SET created_at=? WHERE id=?",
                       ("2026-12-16T16:30:00+00:00", second["case"]["batch_id"]))

        listed = case_batches.list_for_user(self.store, self.owner)
        self.assertEqual([item["day"] for item in listed["days"]], ["2026-12-17", "2026-12-16"])
        self.assertEqual([item["batch_count"] for item in listed["days"]], [1, 1])
        filtered = case_batches.list_for_user(self.store, self.owner, "2026-12-16")
        self.assertEqual([item["name"] for item in filtered["items"]], ["16 日批次"])
        self.assertEqual(filtered["day"], "2026-12-16")
        self.assertEqual(len(filtered["days"]), 2)
        with self.assertRaises(ApiError) as invalid:
            case_batches.list_for_user(self.store, self.owner, "../bad")
        self.assertEqual(invalid.exception.status, 400)
