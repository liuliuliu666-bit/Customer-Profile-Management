from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import json

from backend.app import accounts
from backend.app.services import address_evidence, address_scheduler
from backend.app.storage.local_case_store import ApiError, Store
from backend.tests.tempdir import temporary_directory


class AddressSchedulerTest(TestCase):
    def owner(self, store):
        account_id = accounts.add_account(store, "scheduler-boss", "Scheduler-pass-123", "superadmin")
        with store.db() as db:
            return dict(db.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone())

    def case(self, store, owner, number, address="600 WILSHIRE BLVD SUITE 100, LOS ANGELES, CA 90017"):
        result = {"fields": [
            {"key": "company.name", "value": "SCHEDULER LLC", "required": False},
            {"key": "company.principal_address", "value": address, "required": False,
             "method": "manual", "status": "verified"},
        ], "checks": [], "documents": {}}
        with store.db(write=True) as db:
            db.execute("""INSERT INTO cases(case_no,owner_id,created_at,result)
                          VALUES (?,?,?,?)""",
                       (number, owner["id"], "2026-12-02T00:00:00+00:00", json.dumps(result)))

    def test_defer_same_site_during_takeover(self):
        with temporary_directory() as directory, patch.object(
                address_scheduler, "takeover_domain", return_value="opencorporates"):
            store = Store(Path(directory))
            with self.assertRaises(address_scheduler.SiteOccupied):
                with address_scheduler.site_permit(store, "opencorporates_officer", defer_takeover=True):
                    self.fail("不能占用人工验证中的站点")
            with address_scheduler.site_permit(store, "street_view", defer_takeover=True):
                self.assertEqual(address_scheduler.settings(store)["sites"]["maps"]["active"], 1)

    def test_defaults_ranges_failure_cooldown_and_success_recovery(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            owner = self.owner(store)
            settings = address_scheduler.settings(store)
            self.assertEqual((settings["max_workers"], settings["smarty_limit"],
                              settings["opencorporates_limit"], settings["maps_limit"]), (4, 2, 1, 2))
            self.assertFalse(settings["auto_enabled"])
            with address_scheduler.site_permit(store, "opencorporates_company"):
                self.assertEqual(
                    address_scheduler.settings(store)["sites"]["opencorporates"]["active"], 1)
            self.assertEqual(
                address_scheduler.settings(store)["sites"]["opencorporates"]["active"], 0)
            address_scheduler.save(store, owner, {"max_workers": 6, "smarty_limit": 3})
            with self.assertRaises(ApiError):
                address_scheduler.save(store, owner, {"max_workers": 9})
            address_scheduler.failure(store, "smarty_evidence", "429")
            site = address_scheduler.settings(store)["sites"]["smarty"]
            self.assertEqual(site["current_limit"], 1)
            self.assertGreater(site["cooldown_remaining"], 0)
            for _ in range(5):
                address_scheduler.success(store, "smarty_evidence")
            self.assertEqual(address_scheduler.settings(store)["sites"]["smarty"]["current_limit"], 2)
            address_scheduler.set_auto(store, owner, True)
            address_scheduler.save(store, owner, {"auto_daily_limit": 1})
            address_scheduler.count_auto(store)
            self.assertEqual(address_scheduler.auto_pause_reason(store), "自动采集已达每日预算")
            self.case(store, owner, "BUDGET")
            with patch.object(address_evidence, "_wake", return_value=None):
                self.assertIsNone(address_evidence.auto_collect(store, "BUDGET"))

    def test_claim_prefers_manual_and_keeps_existing_auto_work_when_switch_is_off(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            owner = self.owner(store)
            with store.db(write=True) as db:
                manual = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,origin,worker_limit,created_at,updated_at)
                    VALUES (?,'queued',1,'manual',4,1,1)""", (owner["id"],)).lastrowid
                auto = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,origin,worker_limit,created_at,updated_at)
                    VALUES (?,'queued',1,'auto',4,1,1)""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                              VALUES (?,?,?,'queued')""", (manual, "MANUAL", '["smarty_evidence"]'))
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                              VALUES (?,?,?,'queued')""", (auto, "AUTO", '["smarty_evidence"]'))
            claimed = address_evidence.claim_items(store, "worker", 4)
            self.assertEqual(len(claimed), 2)
            with store.db(write=True) as db:
                order = [row["id"] for row in db.execute(
                    "SELECT id FROM address_evidence_items WHERE id IN (?,?) ORDER BY id", tuple(claimed))]
                self.assertEqual(order, [claim for claim in sorted(claimed)])
                manual_first = db.execute(
                    "SELECT batch_id FROM address_evidence_items WHERE id=?", (claimed[0],)).fetchone()[0]
                self.assertEqual(manual_first, manual)
                db.execute("UPDATE address_evidence_items SET status='queued',lease_owner=NULL,lease_until=NULL")
            address_scheduler.set_auto(store, owner, True)
            claimed = address_evidence.claim_items(store, "worker", 4)
            self.assertEqual(len(claimed), 2)

    def test_resume_continues_existing_auto_and_manual_batches_when_switch_is_off(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            owner = self.owner(store)
            with store.db(write=True) as db:
                manual = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,origin,worker_limit,created_at,updated_at)
                    VALUES (?,'running',1,'manual',4,1,1)""", (owner["id"],)).lastrowid
                auto = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,origin,worker_limit,created_at,updated_at)
                    VALUES (?,'running',1,'auto',4,1,1)""", (owner["id"],)).lastrowid
                for batch, case_no in ((manual, "MANUAL-CASE"), (auto, "AUTO-CASE")):
                    db.execute("""INSERT INTO address_evidence_items
                                  (batch_id,case_no,kinds_json,status)
                                  VALUES (?,?,?,'running')""",
                               (batch, case_no, '["smarty_evidence"]'))
            with patch.object(address_evidence, "start_batch"):
                address_evidence.resume_queued(store)
            with store.db() as db:
                statuses = {row["id"]: row["status"] for row in db.execute(
                    "SELECT id,status FROM address_evidence_batches WHERE id IN (?,?)",
                    (manual, auto))}
            self.assertEqual(statuses[manual], "running")
            self.assertEqual(statuses[auto], "running")

    def test_claim_uses_four_worker_slots(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            owner = self.owner(store)
            with store.db(write=True) as db:
                for index in range(5):
                    batch = db.execute("""INSERT INTO address_evidence_batches
                        (owner_id,status,total,origin,worker_limit,created_at,updated_at)
                        VALUES (?,'queued',1,'manual',4,1,1)""", (owner["id"],)).lastrowid
                    db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                                  VALUES (?,?,?,'queued')""",
                               (batch, f"W{index}", '["smarty_evidence"]'))
            self.assertEqual(len(address_evidence.claim_items(store, "worker", 8)), 4)

    def test_backfill_preview_filters_and_persists_cursor(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            owner = self.owner(store)
            address_scheduler.set_auto(store, owner, True)
            self.case(store, owner, "ELIGIBLE")
            self.case(store, owner, "INCOMPLETE", "100 SAMPLE ST")
            self.case(store, owner, "VALID")
            with store.db(write=True) as db:
                db.execute("""INSERT INTO documents(id,case_no,filename,path,mime,size,role,digest)
                              VALUES (1,'VALID','evidence.png','evidence.png','image/png',1,'evidence','x')""")
                db.execute("""INSERT INTO address_evidence_versions
                    (case_no,kind,status,metadata_json,invalid,document_id,captured_at)
                    VALUES ('VALID','smarty_evidence','succeeded','{}',0,1,1)""")
            preview = address_evidence.backfill_preview(store)
            self.assertEqual([item["case_no"] for item in preview["eligible"]], ["ELIGIBLE"])
            self.assertEqual(preview["excluded"]["地址不完整"], 1)
            self.assertEqual(preview["excluded"]["已有有效证据"], 1)
            with patch.object(address_evidence, "_wake", return_value=None):
                batch = address_evidence.create_backfill(store, owner, ["ELIGIBLE"], confirmed=True)
            self.assertEqual(batch["origin"], "backfill")
            self.assertIsNotNone(batch["cursor_item_id"])
            paused = address_evidence.backfill_command(store, owner, batch["id"], "pause")
            self.assertEqual(paused["status"], "paused")
            resumed = address_evidence.backfill_command(store, owner, batch["id"], "resume")
            self.assertEqual(resumed["status"], "running")

    def test_backfill_resumes_earlier_item_after_later_item_finishes(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            owner = self.owner(store)
            address_scheduler.set_auto(store, owner, True)
            for number in ("EARLIER", "LATER"):
                self.case(store, owner, number)
            with patch.object(address_evidence, "_wake"):
                batch = address_evidence.create_backfill(store, owner, confirmed=True)
            earlier, later = address_evidence.claim_items(store, "original", 2)

            def capture(store, number, kind, context):
                version = address_evidence._version(store, number, kind, "succeeded", "synthetic")
                return "succeeded", version

            with patch.object(address_evidence, "_capture_one", side_effect=capture) as collect:
                address_evidence._run_item(store, owner, later)
                progress = address_evidence.get_backfill(store, owner, batch["id"])
                self.assertEqual(progress["cursor_item_id"], earlier)
                with store.db(write=True) as db:
                    db.execute("UPDATE address_evidence_items SET lease_until=0 WHERE id=?", (earlier,))
                    # Simulate a cursor persisted by the old worker before deployment.
                    db.execute("UPDATE address_evidence_batches SET cursor_item_id=? WHERE id=?",
                               (later + 1, batch["id"]))
                restarted = Store(Path(directory))
                self.assertEqual(address_evidence.claim_items(restarted, "restarted", 2), [earlier])
                address_evidence._run_item(restarted, owner, earlier)
                self.assertEqual([call.args[1] for call in collect.call_args_list],
                                 ["LATER"] * len(address_evidence.KINDS)
                                 + ["EARLIER"] * len(address_evidence.KINDS))
            address_evidence.finalize_completed_batches(restarted)
            progress = address_evidence.get_backfill(restarted, owner, batch["id"])
            self.assertEqual((progress["status"], progress["succeeded"], progress["estimated_remaining"]),
                             ("succeeded", 2, 0))

    def test_backfill_is_capped_at_500(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            owner = self.owner(store)
            address_scheduler.set_auto(store, owner, True)
            for index in range(501):
                self.case(store, owner, f"B{index:03d}")
            preview = address_evidence.backfill_preview(store)
            self.assertEqual(preview["total"], 500)
            self.assertTrue(preview["truncated"])
