"""Smarty 批量预览、确认、恢复、暂停、取消、权限和上限。"""
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch
import json
import os
import sqlite3
import time

from backend.app.services import smarty
from backend.app.services import local_recognition as recognition
from backend.app.storage import address_reviews, smarty_batches
from backend.app.storage.local_case_store import ApiError, Store
from backend.tests.tempdir import temporary_directory

SMARTY_CONFIG = smarty.SmartyConfig(
    "https://us-street.api.smarty.com/street-address", "id", "token", 1, 0, 2)

ENV = {"SMARTY_AUTH_ID": "id", "SMARTY_AUTH_TOKEN": "token"}


def result(status):
    return smarty._result(status, status, candidate={
        "delivery_line_1": "100 SAMPLE ST", "last_line": "SAMPLE CITY, CA 90000",
        "components": {"city_name": "SAMPLE CITY", "state_abbreviation": "CA", "zipcode": "90000"},
        "analysis": {"dpv_match_code": "Y" if status == "valid_commercial" else "N"},
        "metadata": {"rdi": "Commercial"},
    })


class BatchTest(TestCase):
    def setUp(self):
        self.directory = temporary_directory(ignore_cleanup_errors=True)
        self.store = Store(Path(self.directory.name))
        self.store.add_account("owner", "batch-owner")
        self.owner, _ = self.store.login("owner", "batch-owner")
        self.store.add_account("other", "batch-owner")
        self.other, _ = self.store.login("other", "batch-owner")
        self.store.add_account("admin", "batch-owner", "admin")
        self.admin, _ = self.store.login("admin", "batch-owner")

    def tearDown(self):
        with sqlite3.connect(self.store.root / "cases.sqlite3") as db:
            db.execute("UPDATE smarty_batches SET status='cancelled' WHERE status IN ('queued','running','paused')")
            db.commit()
        time.sleep(0.2)
        self.directory.cleanup()

    def case(self, suffix, address="100 SAMPLE ST, SAMPLE CITY, CA 90000"):
        number = "K" + suffix
        base = next(field for field in recognition.field_rows() if field["key"] == "company.principal_address")
        fields = [{**base, "value": address}]
        with self.store.db(write=True) as db:
            db.execute("""INSERT INTO cases(case_no,owner_id,case_type,created_at,result)
                          VALUES (?,?,'client',?,?)""",
                       (number, self.owner["id"], "2026-11-28", json.dumps({"fields": fields})))
        return number

    def wait(self, batch_id, statuses, timeout=4):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            batch = smarty_batches.get(self.store, self.owner, batch_id)
            if batch["status"] in statuses:
                return batch
            time.sleep(0.02)
        self.fail("批次未到达预期状态")

    @patch.dict(os.environ, ENV)
    def test_preview_confirm_cache_and_shared_decider(self):
        first = self.case("1")
        second = self.case("2", "101 SAMPLE ST, SAMPLE CITY, CA 90000")
        with patch.object(smarty, "check", side_effect=[result("valid_commercial"), result("invalid")]) as check:
            plan = smarty_batches.preview(self.store, self.owner, [first, second])
            self.assertEqual((plan["cases"], plan["cached"], plan["calls"]), (2, 0, 2))
            with self.assertRaises(ApiError):
                smarty_batches.create(self.store, self.owner, [first, second], confirmed=False)
            batch = smarty_batches.create(self.store, self.owner, [first, second], confirmed=True)
            batch = self.wait(batch["id"], {"succeeded"}, timeout=10)
        self.assertEqual([item["status"] for item in batch["items"]], ["succeeded", "review"])
        self.assertEqual(batch["calls"], 2)
        self.assertEqual(check.call_count, 2)
        with patch.object(smarty, "check", side_effect=AssertionError("cache should be reused")):
            plan = smarty_batches.preview(self.store, self.owner, [first, second])
            self.assertEqual((plan["cached"], plan["calls"]), (2, 0))
            reused = smarty_batches.create(self.store, self.owner, [first, second], confirmed=True)
            reused = self.wait(reused["id"], {"succeeded"})
        self.assertEqual(reused["calls"], 0)
        self.assertEqual(reused["completed"], 2)

    @patch.dict(os.environ, ENV)
    def test_pause_resume_and_cancel_keep_completed_results(self):
        number = self.case("1")
        entered, release = Event(), Event()
        def blocked(_address, **_kwargs):
            entered.set()
            release.wait(3)
            return result("valid_commercial")
        with patch.object(smarty, "check", side_effect=blocked):
            batch = smarty_batches.create(self.store, self.owner, [number], confirmed=True)
            self.assertTrue(entered.wait(2))
            with self.assertRaises(ApiError) as duplicate:
                smarty_batches.create(self.store, self.owner, [number], confirmed=True)
            self.assertEqual(duplicate.exception.status, 409)
            smarty_batches.command(self.store, self.owner, batch["id"], "pause")
            release.set()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                paused = smarty_batches.get(self.store, self.owner, batch["id"])
                if paused["items"][0]["status"] != "running":
                    break
                time.sleep(0.02)
            self.assertEqual(paused["status"], "paused")
            self.assertEqual(paused["items"][0]["status"], "succeeded")
            smarty_batches.command(self.store, self.owner, batch["id"], "resume")
            finished = self.wait(batch["id"], {"succeeded"})
            self.assertEqual(finished["items"][0]["status"], "succeeded")
            self.assertEqual(smarty_batches.get(self.store, self.admin, batch["id"])["id"], batch["id"])

        one = self.case("2", "102 SAMPLE ST, SAMPLE CITY, CA 90000")
        two = self.case("3", "103 SAMPLE ST, SAMPLE CITY, CA 90000")
        entered2, release2 = Event(), Event()
        def blocked2(_address, **_kwargs):
            entered2.set()
            release2.wait(3)
            return result("valid_commercial")
        with patch.object(smarty, "check", side_effect=blocked2):
            running = smarty_batches.create(self.store, self.owner, [one, two], confirmed=True)
            self.assertTrue(entered2.wait(2))
            smarty_batches.command(self.store, self.owner, running["id"], "cancel")
            release2.set()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                cancelled = smarty_batches.get(self.store, self.owner, running["id"])
                if cancelled["items"][0]["status"] != "running":
                    break
                time.sleep(0.02)
            self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["items"][0]["status"], "succeeded")
        self.assertEqual(cancelled["items"][1]["status"], "queued")
        self.assertEqual(address_reviews.detail(self.store, two, self.owner)["item"]["status"], "unverified")

    @patch.dict(os.environ, ENV)
    def test_rate_limit_retries_then_fails_and_auth_pauses(self):
        number = self.case("RL")
        with patch.object(smarty, "check", return_value=result("rate_limited")) as check:
            batch = smarty_batches.create(self.store, self.owner, [number], confirmed=True)
            batch = self.wait(batch["id"], {"succeeded"}, timeout=10)
        self.assertEqual(batch["items"][0]["status"], "failed")
        self.assertEqual(batch["items"][0]["attempts"], 2)
        self.assertEqual(check.call_count, 2)

        other = self.case("AU", "101 SAMPLE ST, SAMPLE CITY, CA 90000")
        with patch.object(smarty, "check", return_value=result("auth_failed")):
            blocked = smarty_batches.create(self.store, self.owner, [other], confirmed=True)
            blocked = self.wait(blocked["id"], {"paused"})
        self.assertEqual(blocked["pause_reason"], "认证失败")

    @patch.dict(os.environ, ENV)
    def test_restart_recovers_running_item_and_permissions(self):
        number = self.case("1")
        now = time.time()
        with self.store.db(write=True) as db:
            batch_id = db.execute("""INSERT INTO smarty_batches(
                owner_id,status,total,created_at,updated_at) VALUES (?,'running',1,?,?)""",
                (self.owner["id"], now, now)).lastrowid
            db.execute("""INSERT INTO smarty_batch_items(
                batch_id,case_no,address_field,status,attempts)
                VALUES (?,?,'company.principal_address','running',1)""", (batch_id, number))
        with patch.object(smarty, "check", return_value=result("valid_commercial")):
            smarty_batches.resume_queued(self.store)
            finished = self.wait(batch_id, {"succeeded"})
        self.assertEqual(finished["items"][0]["status"], "succeeded")
        with self.assertRaises(ApiError) as denied:
            smarty_batches.get(self.store, self.other, batch_id)
        self.assertEqual(denied.exception.status, 404)

    def test_150_limit_and_inaccessible_cases(self):
        with self.assertRaises(ApiError) as too_many:
            smarty_batches.preview(self.store, self.owner, [f"K{index}" for index in range(151)])
        self.assertEqual(too_many.exception.status, 422)
        number = self.case("1")
        plan = smarty_batches.preview(self.store, self.other, [number])
        self.assertEqual((plan["cases"], plan["unsupported"]), (0, 1))

    @patch.dict(os.environ, ENV)
    def test_batch_preview_caps_external_calls_at_twenty(self):
        numbers = [self.case(str(index), f"{100 + index} SAMPLE ST, SAMPLE CITY, CA 90000")
                   for index in range(25)]
        plan = smarty_batches.preview(self.store, self.owner, numbers)
        self.assertEqual((plan["cases"], plan["calls"]), (25, 20))

    @patch.dict(os.environ, ENV)
    def test_superadmin_can_create_batch_for_admin_owned_case(self):
        self.store.add_account("super", "batch-owner", "superadmin")
        superadmin, _ = self.store.login("super", "batch-owner")
        base = next(field for field in recognition.field_rows()
                    if field["key"] == "company.principal_address")
        with self.store.db(write=True) as db:
            db.execute("""INSERT INTO cases(case_no,owner_id,case_type,created_at,result)
                          VALUES ('ADMIN1',?,'client','2026-11-28',?)""",
                       (self.admin["id"], json.dumps({"fields": [{
                           **base, "value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}]})))
        with patch.object(smarty_batches, "Thread"):
            batch = smarty_batches.create(self.store, superadmin, ["ADMIN1"], confirmed=True)
        self.assertEqual(batch["total"], 1)
        self.assertEqual(batch["items"][0]["case_no"], "ADMIN1")

    @patch.dict(os.environ, ENV)
    def test_single_and_batch_share_the_same_decision(self):
        first = self.case("S1", "105 SHARED ST, SAMPLE CITY, CA 90000")
        second = self.case("S2", "105 SHARED ST, SAMPLE CITY, CA 90000")
        single = address_reviews.verify_external(
            self.store, first, self.owner, {}, config=SMARTY_CONFIG,
            transport=lambda *_: (200, json.dumps([result("invalid")["candidate"]]).encode()))
        batch = smarty_batches.create(self.store, self.owner, [second], confirmed=True)
        batch = self.wait(batch["id"], {"succeeded"})
        self.assertEqual(single["external"]["status"], "invalid")
        self.assertEqual(batch["items"][0]["reason"], "invalid")
        self.assertEqual(batch["items"][0]["status"], "review")
        self.assertEqual(batch["calls"], 0)
