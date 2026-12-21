"""档案批次主记录、单档归属、过滤和跨账号隔离的存储级回归。"""
from pathlib import Path
from unittest import TestCase

from backend.app.storage import case_batches
from backend.app.storage.local_case_store import ApiError, SCHEMA_VERSION, Store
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

    def upload(self, user=None, *, kind="client", **options):
        return self.store.store_upload(
            user or self.owner,
            [("formation.txt", b"Company legal name: SYNTHETIC BATCH LLC\n")],
            kind=kind, **options)

    def test_single_uploads_create_or_join_batches_without_cross_account_leaks(self):
        first = self.upload(batch_name="客户批次 A", archive_name="客户大档案 A")
        batch_id = first["case"]["batch_id"]
        self.assertTrue(batch_id)
        self.assertEqual(first["case"]["batch_name"], "客户批次 A")
        second = self.upload(batch_name="同一天第二次上传")
        self.assertEqual(second["case"]["batch_id"], batch_id)
        self.assertEqual(second["case"]["batch_name"], "客户批次 A")
        third = self.upload(batch_id=batch_id)
        self.assertEqual(third["case"]["batch_id"], batch_id)

        own_first = self.upload(kind="own", batch_name="自有批次 B")
        own_batch_id = own_first["case"]["batch_id"]
        self.assertTrue(own_batch_id)
        self.assertNotEqual(own_batch_id, batch_id)
        own_second = self.upload(kind="own", batch_name="自有同类型后续上传")
        self.assertEqual(own_second["case"]["batch_id"], own_batch_id)
        self.assertEqual(own_second["case"]["batch_name"], "自有批次 B")

        listed = case_batches.list_for_user(self.store, self.owner)
        by_type = {item["case_type"]: item for item in listed["items"]}
        self.assertEqual(set(by_type), {"client", "own"})
        self.assertEqual(by_type["client"]["name"], "客户批次 A")
        self.assertEqual(by_type["client"]["total_cases"], 3)
        self.assertEqual(by_type["own"]["name"], "自有批次 B")
        self.assertEqual(by_type["own"]["total_cases"], 2)
        self.assertEqual(len(listed["days"]), 1)
        self.assertEqual(listed["days"][0]["name"], "客户大档案 A")
        self.assertEqual(listed["days"][0]["custom_name"], "客户大档案 A")
        self.assertEqual(listed["days"][0]["batch_count"], 2)
        self.assertEqual(listed["days"][0]["total_cases"], 5)
        self.assertEqual(case_batches.list_for_user(self.store, self.other)["items"], [])
        with self.assertRaises(ApiError) as denied:
            self.upload(self.other, batch_id=batch_id)
        self.assertEqual(denied.exception.status, 404)
        with self.assertRaises(ApiError) as mismatch:
            self.upload(kind="client", batch_id=own_batch_id)
        self.assertEqual(mismatch.exception.status, 400)

    def test_auto_batch_names_distinguish_company_type_and_reject_unknown_type(self):
        self.upload(kind="own")
        self.upload(kind="client")
        listed = case_batches.list_for_user(self.store, self.owner)
        day = listed["days"][0]["day"]
        names = {item["case_type"]: item["name"] for item in listed["items"]}
        self.assertEqual(names, {"own": f"{day} 自有公司批次", "client": f"{day} 客户公司批次"})
        with self.store.db(write=True) as db:
            with self.assertRaises(ApiError) as invalid:
                case_batches.create(db, self.owner, day=day, case_type="vendor")
        self.assertEqual(invalid.exception.status, 400)

    def test_delete_batch_soft_deletes_cases_allows_same_key_rebuild_and_restore(self):
        self.store.add_account("delete-root", "synthetic-pass", "superadmin")
        root, _ = self.store.login("delete-root", "synthetic-pass")
        client = self.upload(kind="client", batch_name="保留客户")
        own = self.upload(kind="own", batch_name="待删除自有")
        own_id = own["case"]["batch_id"]
        own_case = own["case"]["case_no"]

        for item in self.store.list_cases(self.owner, {})["items"]:
            active = self.store.jobs(item["case_no"], self.owner)["active"]
            if active:
                self.store.change_job(active["id"], self.owner, "cancel")
        result = self.store.delete_case_batch(root, own_id)
        self.assertTrue(result["deleted"])
        self.assertEqual(result["deleted_cases"], [own_case])
        listed = case_batches.list_for_user(self.store, self.owner)
        self.assertEqual({item["case_type"] for item in listed["items"]}, {"client"})
        self.assertEqual(listed["days"][0]["batch_count"], 1)
        with self.assertRaises(ApiError) as hidden:
            self.store.detail(own_case, self.owner)
        self.assertEqual(hidden.exception.status, 404)
        trashed = self.store.list_cases(root, {"deleted": "1"})["items"]
        archived = next(item["case_no"] for item in trashed if item["display_no"] == own_case)

        replacement = self.upload(kind="own", batch_name="重建自有", number="20261217999")
        replacement_id = replacement["case"]["batch_id"]
        self.assertNotEqual(replacement_id, own_id)
        reopened = Store(self.store.root)
        with reopened.db() as db:
            rows = db.execute("SELECT id,deleted_at FROM case_batches WHERE id IN (?,?) ORDER BY id",
                              (own_id, replacement_id)).fetchall()
            self.assertEqual(len(rows), 2)
            self.assertIsNotNone(rows[0]["deleted_at"])
            self.assertIsNone(rows[1]["deleted_at"])
        restored = self.store.restore(root, archived)
        self.assertEqual((restored["case"]["case_no"], restored["case"]["batch_id"]),
                         (own_case, replacement_id))
        self.assertEqual(case_batches.list_for_user(self.store, self.owner)["days"][0]["batch_count"], 2)
        with self.store.db(write=True) as db:
            empty_id = case_batches.create(db, self.owner, "空子档案", day="2099-12-18", case_type="client")
        empty = self.store.delete_case_batch(root, empty_id)
        self.assertEqual(empty["deleted_cases"], [])
        self.assertEqual(case_batches.list_for_user(self.store, self.owner, "2099-12-18")["items"], [])
        with self.store.db() as db:
            actions = [row["action"] for row in db.execute(
                "SELECT action FROM audit_logs WHERE action IN ('case.batch_delete','case.restore') ORDER BY id")]
        self.assertEqual(actions, ["case.batch_delete", "case.restore", "case.batch_delete"])

    def test_rename_batch_and_day_names_with_scope_and_defaults(self):
        first = self.upload(batch_name="旧小档案", archive_name="旧大档案")
        batch_id = first["case"]["batch_id"]
        day = case_batches.list_for_user(self.store, self.owner)["days"][0]["day"]
        with self.store.db(write=True) as db:
            before, after = case_batches.rename(db, self.owner, batch_id, "客户自定义小档案")
        self.assertEqual((before, after), ("旧小档案", "客户自定义小档案"))
        self.assertEqual(self.store.detail(first["case"]["case_no"], self.owner)["case"]["batch_name"],
                         "客户自定义小档案")

        with self.store.db(write=True) as db:
            before, after = case_batches.rename_day(db, self.owner, day, "客户自定义大档案")
        self.assertEqual((before, after), ("旧大档案", "客户自定义大档案"))
        listed = case_batches.list_for_user(self.store, self.owner)
        self.assertEqual((listed["days"][0]["name"], listed["days"][0]["custom_name"]),
                         ("客户自定义大档案", "客户自定义大档案"))
        self.assertEqual(case_batches.get_day_for_user(self.store, self.owner, day)["name"], "客户自定义大档案")

        # 同一日期后续上传保留已设置的名称；空白输入恢复日期和批次自动名称。
        later = self.upload(batch_name="后续名称", archive_name="后续大档案")
        self.assertEqual(later["case"]["batch_name"], "客户自定义小档案")
        with self.store.db(write=True) as db:
            self.assertEqual(case_batches.rename(db, self.owner, batch_id, ""),
                             ("客户自定义小档案", f"{day} 客户公司批次"))
            self.assertEqual(case_batches.rename_day(db, self.owner, day, ""),
                             ("客户自定义大档案", day))
        reset = case_batches.list_for_user(self.store, self.owner)
        self.assertEqual((reset["items"][0]["name"], reset["days"][0]["name"], reset["days"][0]["custom_name"]),
                         (f"{day} 客户公司批次", day, ""))

        with self.store.db(write=True) as db:
            with self.assertRaises(ApiError) as denied_batch:
                case_batches.rename(db, self.other, batch_id, "越权名称")
            with self.assertRaises(ApiError) as denied_day:
                case_batches.rename_day(db, self.other, day, "越权大档案")
        self.assertEqual(denied_batch.exception.status, 404)
        self.assertEqual(denied_day.exception.status, 404)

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
        with self.store.db(write=True) as db:
            batch_16 = case_batches.create(db, self.owner, "16 日批次", day="2026-12-16", case_type="client")
            batch_17 = case_batches.create(db, self.owner, "17 日批次", day="2026-12-17", case_type="client")
        self.upload(batch_id=batch_16)
        self.upload(batch_id=batch_17)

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

    def test_migration_merges_same_day_duplicate_batches_and_relinks_references(self):
        from backend.app.storage.upload_batches import UploadBatchStore
        UploadBatchStore(self.store)
        with self.store.db(write=True) as db:
            db.execute("DROP INDEX IF EXISTS case_batches_owner_day")
            canonical = case_batches.create(db, self.owner, "每日批次", day="2026-12-17")
            duplicate = db.execute("""INSERT INTO case_batches(owner_id,name,note,created_at,created_by,batch_day)
                                      VALUES (?,?,?,?,?,NULL)""",
                                   (self.owner["id"], "重复批次", "", "2026-12-17T08:00:00+00:00",
                                    self.owner["id"])).lastrowid
            first = self.store.create_number(db, "", "client", "", self.owner["id"], batch_id=canonical)
            second = self.store.create_number(db, "", "client", "", self.owner["id"], batch_id=duplicate)
            db.execute("""INSERT INTO upload_batches(token,owner_id,case_type,note,status,created_at,expires_at,
                                                     number_base,archive_batch_id)
                          VALUES (?,?,?,?, 'completed', ?, ?, 0, ?)""",
                       ("a" * 32, self.owner["id"], "client", "", "2026-12-17T08:00:00+00:00", 1.0, duplicate))
            db.execute("PRAGMA user_version=2")

        reopened = Store(self.store.root)
        with reopened.db() as db:
            rows = db.execute("SELECT id,batch_day,case_type FROM case_batches WHERE owner_id=?",
                              (self.owner["id"],)).fetchall()
            self.assertEqual([(row["id"], row["batch_day"], row["case_type"]) for row in rows],
                             [(canonical, "2026-12-17", "client")])
            self.assertEqual({row["batch_id"] for row in db.execute(
                "SELECT batch_id FROM cases WHERE case_no IN (?,?)", (first, second))}, {canonical})
            self.assertEqual(db.execute("SELECT archive_batch_id FROM upload_batches WHERE token=?",
                                        ("a" * 32,)).fetchone()[0], canonical)
            self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='case_batches_owner_day_type'").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='case_batches_owner_day'").fetchone())

    def test_schema5_index_migrates_to_active_subarchive_uniqueness(self):
        with self.store.db(write=True) as db:
            db.execute("DROP INDEX IF EXISTS case_batches_owner_day_type")
            db.execute("""CREATE UNIQUE INDEX case_batches_owner_day_type
                          ON case_batches(owner_id,batch_day,case_type) WHERE batch_day IS NOT NULL""")
            db.execute("PRAGMA user_version=5")
        reopened = Store(self.store.root)
        with reopened.db() as db:
            sql = db.execute(
                """SELECT sql FROM sqlite_master
                   WHERE type='index' AND name='case_batches_owner_day_type'"""
            ).fetchone()["sql"]
            version = db.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertIn("deleted_at IS NULL", sql)

    def test_legacy_mixed_batch_stays_unclassified_while_new_types_are_separate(self):
        with self.store.db(write=True) as db:
            legacy = db.execute("""INSERT INTO case_batches(
                                     owner_id,name,note,created_at,created_by,batch_day,case_type)
                                   VALUES (?,?,?,?,?,?,'')
                                   """, (self.owner["id"], "历史混合批次", "",
                                 "2026-12-15T08:00:00+00:00", self.owner["id"], "2026-12-15")).lastrowid
            self.store.create_number(db, "", "own", "", self.owner["id"], batch_id=legacy)
            self.store.create_number(db, "", "client", "", self.owner["id"], batch_id=legacy)
            db.execute("PRAGMA user_version=4")

        reopened = Store(self.store.root)
        with reopened.db(write=True) as db:
            own_id = case_batches.create(db, self.owner, "自有新子档案", day="2026-12-15", case_type="own")
            client_id = case_batches.create(db, self.owner, "客户新子档案", day="2026-12-15", case_type="client")
        self.assertEqual(len({legacy, own_id, client_id}), 3)
        listed = case_batches.list_for_user(reopened, self.owner, "2026-12-15")
        by_id = {item["id"]: item for item in listed["items"]}
        self.assertEqual(by_id[legacy]["case_type"], "")
        self.assertEqual(by_id[own_id]["case_type"], "own")
        self.assertEqual(by_id[client_id]["case_type"], "client")
        self.assertEqual(listed["days"][0]["batch_count"], 3)
