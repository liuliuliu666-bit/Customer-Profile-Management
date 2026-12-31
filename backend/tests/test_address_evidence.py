"""地址证据版本、人工补图、队列暂停和结构判定回归。"""
from contextlib import asynccontextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import json
import asyncio
import os
import threading
import time
from threading import Thread

from PIL import Image

from backend.app.services import address_control, address_evidence, browser_evidence, smarty
from backend.app.api.local_case_api import Handler
from backend.app.services.browser_session import NeedsHuman, NeedsNetwork, SESSION
from backend.app.services.provider_guard import CircuitOpen
from backend.app.storage import case_packages
from backend.app.storage.local_case_store import Store
from backend.app.services import address_scheduler
from backend.app.workers import address_evidence_worker
from backend.tests.tempdir import temporary_directory


def payload(company="EVIDENCE SAMPLE LLC", street="100 SAMPLE STREET"):
    article = (f"CALIFORNIA SECRETARY OF STATE\nARTICLES OF ORGANIZATION\nENTITY NAME: {company}\n"
               f"PRINCIPAL ADDRESS: {street}\nSAMPLE CITY, CA 90000").encode()
    ein = (f"INTERNAL REVENUE SERVICE\nEIN: 99-0012345\nTAXPAYER NAME: {company}\n"
           f"{street}\nSAMPLE CITY, CA 90000").encode()
    return [("ein.txt", ein), ("articles.txt", article)]


def png(color="white"):
    output = BytesIO()
    Image.new("RGB", (80, 50), color).save(output, "PNG")
    return output.getvalue()


class EvidenceStoreTest(TestCase):
    def make(self, directory, *, auto=False):
        store = Store(Path(directory))
        store.add_account("owner", "evidence-owner")
        owner, _ = store.login("owner", "evidence-owner")
        created = store.store_upload(owner, payload(), kind="client")
        if auto:
            with patch.object(address_evidence, "_wake"):
                store.recognize(store.claim())
        else:
            with patch.object(address_evidence, "auto_collect", return_value=None):
                store.recognize(store.claim())
        number = created["case"]["case_no"]
        with store.db(write=True) as db:
            result = json.loads(db.execute("SELECT result FROM cases WHERE case_no=?", (number,)).fetchone()[0])
            fields = {field["key"]: field for field in result["fields"]}
            fields["officer.name"].update(value="AVERY SAMPLE", status="extracted")
            db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), number))
        return store, owner, number

    def test_street_candidates_private_until_confirmed_and_manual_protected(self):
        from backend.app.storage.local_case_store import ApiError
        from backend.app.services.street_quality import RULE
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            context = address_evidence._context(store, owner, number)
            items = [dict(heading=90, number_check=check, url="") for check in ("unknown", "conflict")]
            result = browser_evidence.Capture("needs_review", None, {
                "street_rule": RULE, "candidates": items, "selected_index": 0,
            }, "", context["address_value"], "需复核", [png("blue"), png("red")])
            with patch.object(address_evidence, "_browser_capture", return_value=result), \
                    patch.object(SESSION, "run", side_effect=asyncio.run):
                status, version = address_evidence._capture_one(store, number, "street_view", context)
            self.assertEqual(status, "needs_review")
            ids = {item["document_id"] for item in items}
            def exported():
                plan, _ = case_packages.preview(store, number, owner)
                return ids.intersection(item["document_id"] for item in plan["items"])
            self.assertFalse(exported())
            with self.assertRaises(ApiError):
                address_evidence.select_street(store, owner, number, version, 1)
            address_evidence.select_street(store, owner, number, version, 0)
            with self.assertRaises(ApiError):
                address_evidence.select_street(store, owner, number, version, 0)
            with self.assertRaises(ApiError):
                address_evidence.refresh_streets(store, owner, [number])
            address_evidence._version(store, number, "street_view", "failed", "")
            self.assertEqual(exported(), {items[0]["document_id"]})

    def test_default_street_preview_and_package_follow_score_until_manual_selection(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            shots = [dict(heading=i, url=str(i), score=score, eligible=i == 0,
                          number_check="conflict" if i == 2 else "unknown")
                     for i, score in enumerate((65, 75, 99))]
            result = browser_evidence.Capture("needs_review", None, {
                "street_rule": "facade-v3", "panorama": True, "candidates": shots,
            }, "", "sample", "请确认楼栋", [png("blue"), png("red"), png("green")])
            with patch.object(address_evidence, "_browser_capture", return_value=result), \
                    patch.object(SESSION, "run", side_effect=asyncio.run):
                _, version = address_evidence._capture_one(store, number, "street_view",
                                                            address_evidence._context(store, owner, number))
            ids = [shot["document_id"] for shot in shots]
            def check(index, manual):
                groups = address_evidence.detail(store, owner, number)["groups"]
                row = next(g["latest"] for g in groups if g["kind"] == "street_view")
                self.assertEqual(row["document_id"], ids[index])
                self.assertEqual(row["metadata"]["selected_index"], index)
                self.assertEqual(row["manual"], manual)
                self.assertEqual(row["status"], "succeeded" if manual else "needs_review")
                plan, _ = case_packages.preview(store, number, owner)
                self.assertEqual(set(ids).intersection(x["document_id"] for x in plan["items"]), {ids[index]})
            check(1, False)
            # 旧版待复核记录只有候选附件，没有主图。
            with store.db(write=True) as db:
                db.execute("UPDATE address_evidence_versions SET document_id=NULL WHERE id=?", (version,))
            check(1, False)
            address_evidence.select_street(store, owner, number, version, 0)
            check(0, True)

    def test_street_refresh_only_enqueues_old_street(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            legacy, _ = address_evidence._save_document(store, number, "street_view", "TEST", png())
            address_evidence._version(store, number, "street_view", "succeeded", "", document_id=legacy)
            plan, _ = case_packages.preview(store, number, owner)
            self.assertNotIn(legacy, [item["document_id"] for item in plan["items"]])
            with patch.object(address_evidence, "_wake"):
                batch = address_evidence.refresh_streets(store, owner, [number, number])
            with store.db() as db:
                rows = db.execute("SELECT kinds_json FROM address_evidence_items WHERE batch_id=?",
                                  (batch["id"],)).fetchall()
            self.assertEqual([json.loads(r[0]) for r in rows], [["street_view"]])

    def test_failed_recollection_keeps_previous_street_document(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            document_id, _ = address_evidence._save_document(
                store, number, "street_view", "PREVIOUS", png("green"))
            address_evidence._version(store, number, "street_view", "succeeded", "old",
                                      metadata={"street_rule": "facade-v3", "score": 88},
                                      document_id=document_id, url="https://maps.test/old")
            failed = browser_evidence.Capture("failed", None,
                                              {"panorama": False, "camera_errors": ["画布超时"]},
                                              "https://maps.test/new", "sample", "街景画布未加载")
            context = address_evidence._context(store, owner, number)
            with patch.object(address_evidence, "_browser_capture", return_value=failed), \
                    patch.object(SESSION, "run", side_effect=asyncio.run):
                status, version = address_evidence._capture_one(store, number, "street_view", context)
            self.assertEqual(status, "needs_review")
            with store.db() as db:
                row = db.execute("SELECT status,document_id,metadata_json FROM address_evidence_versions WHERE id=?",
                                 (version,)).fetchone()
            self.assertEqual(row["status"], "needs_review")
            self.assertEqual(row["document_id"], document_id)
            self.assertTrue(json.loads(row["metadata_json"])["preserved_previous"])

    def test_versions_stay_historical_and_only_latest_is_exported(self):
        with temporary_directory() as directory:
            store, owner, first_number = self.make(directory)
            second_created = store.store_upload(owner, payload("SECOND EVIDENCE LLC", "102 SAMPLE STREET"),
                                                kind="client")
            with patch.object(address_evidence, "auto_collect", return_value=None):
                store.recognize(store.claim())
            second_number = second_created["case"]["case_no"]
            company = "EVIDENCE SAMPLE LLC"
            first, _ = address_evidence._save_document(
                store, first_number, "smarty_evidence", company, png("white"))
            first_version = address_evidence._version(
                store, first_number, "smarty_evidence", "succeeded", "100 SAMPLE ST", document_id=first)
            second, _ = address_evidence._save_document(
                store, first_number, "smarty_evidence", company, png("green"))
            second_version = address_evidence._version(
                store, first_number, "smarty_evidence", "succeeded", "100 SAMPLE ST", document_id=second)
            detail = address_evidence.detail(store, owner, first_number)
            group = next(item for item in detail["groups"] if item["kind"] == "smarty_evidence")
            self.assertEqual(group["latest"]["id"], second_version)
            self.assertEqual(len(group["history"]), 2)
            self.assertTrue(next(item for item in group["history"] if item["id"] == first_version)["superseded"])
            plan, originals = case_packages.preview(store, first_number, owner)
            self.assertIn(second, {item["document_id"] for item in plan["items"]})
            self.assertNotIn(first, {item["document_id"] for item in plan["items"]})
            address_evidence.invalidate(store, owner, first_number, second_version)
            plan, originals = case_packages.preview(store, first_number, owner)
            self.assertNotIn(second, {item["document_id"] for item in plan["items"]})
            self.assertIn(first, {item["document_id"] for item in plan["items"]})

    def test_recognition_terminal_enqueues_address_evidence(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            store.threads = [object()]
            store.add_account("owner", "evidence-owner")
            owner, _ = store.login("owner", "evidence-owner")
            created = store.store_upload(owner, payload(), kind="client")
            number = created["case"]["case_no"]
            address_evidence.set_auto(store, owner, True)
            with patch.object(address_evidence, "_wake"):
                store.recognize(store.claim())
            with store.db() as db:
                queued = db.execute("""SELECT COUNT(*) FROM address_evidence_items
                                       WHERE case_no=? AND status IN ('queued','running')""",
                                    (number,)).fetchone()[0]
            self.assertGreaterEqual(queued, 1)

    def test_auto_setting_controls_future_enqueue_without_stopping_existing_tasks(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            self.assertFalse(address_evidence.auto_enabled(store))
            enabled = address_evidence.set_auto(store, owner, True)
            self.assertTrue(enabled["auto_enabled"])
            with patch.object(address_evidence, "_wake"):
                auto = address_evidence.auto_collect(store, number)
            self.assertEqual(auto["origin"], "auto")
            address_evidence.set_auto(store, owner, False)
            existing = address_evidence.get_batch(store, owner, auto["id"])
            self.assertNotEqual(existing["status"], "paused")
            second = store.store_upload(owner, payload("SECOND AUTO LLC", "102 SAMPLE STREET"),
                                        kind="client")
            store.recognize(store.claim())
            with store.db() as db:
                queued = db.execute("""SELECT COUNT(*) FROM address_evidence_items
                                       WHERE case_no=? AND status IN ('queued','running')""",
                                    (second["case"]["case_no"],)).fetchone()[0]
            self.assertEqual(queued, 0)
            with patch.object(address_evidence, "_wake"):
                manual = address_evidence.collect_one(store, owner, second["case"]["case_no"])
            self.assertEqual(manual["origin"], "manual")
            self.assertNotEqual(manual["status"], "paused")

    def test_control_page_size_and_five_page_scope(self):
        with temporary_directory() as directory:
            store, owner, _ = self.make(directory)
            listed = address_control.address_reviews.list_reviews
            self.assertEqual(listed(store, owner, {"limit": "1001"})["limit"], 1000)
            with patch.object(address_control.address_reviews, "list_reviews", wraps=listed) as reviews:
                address_control.preview(store, owner, {"scope": "current_page", "page_size": 1000, "offset": 1000})
                self.assertEqual(reviews.call_args.args[2], {"limit": 1000, "offset": 1000})
                self.assertFalse(reviews.call_args.kwargs["all_results"])
            rows = [{"case_no": str(i)} for i in range(1001)]
            with patch.object(address_control.address_reviews, "list_reviews", return_value={"items": rows}), \
                    patch.object(address_control, "_check", return_value={"eligible": False}):
                result = address_control.preview(store, owner, {"scope": "first_five_pages", "page_size": 200})
                self.assertEqual(result["total"], 1000)

    def test_control_confirm_rechecks_cross_owned_case_inside_one_write_transaction(self):
        with temporary_directory() as directory:
            store, _owner, number = self.make(directory)
            store.add_account("control-super", "control-super-pass", role="superadmin")
            superadmin, _ = store.login("control-super", "control-super-pass")
            preview = address_control.preview(store, superadmin, {
                "scope": "selected",
                "filters": {
                    "company": "",
                    "state": "",
                    "status": "unverified,review,different,invalid,not_configured,queued,running",
                },
                "case_nos": [number],
                "offset": 0,
            })
            self.assertEqual(preview["cases"], 1)
            with patch.object(address_evidence, "_wake"):
                first = address_control.confirm(store, superadmin, preview["token"])
                second = address_control.confirm(store, superadmin, preview["token"])
            self.assertEqual(first, second)
            self.assertEqual(first["results"][0]["status"], "started")
            self.assertEqual(len(first["batch_ids"]), 1)
            self.assertEqual(
                address_evidence.get_batch(store, superadmin, first["batch_ids"][0])["status"],
                "queued",
            )

    def test_worker_maintenance_mode_preserves_queued_work(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                batch = db.execute(
                    "INSERT INTO address_evidence_batches(owner_id,status,total,created_at,updated_at) "
                    "VALUES (?,'queued',1,1,1)",
                    (owner["id"],),
                ).lastrowid
                db.execute(
                    "INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status) "
                    "VALUES (?,?,?,'queued')",
                    (batch, number, json.dumps(address_evidence.KINDS)),
                )
            with patch.dict(os.environ, {"BOND_ADDRESS_WORKER_MAINTENANCE": "1"}):
                with patch.object(address_evidence_worker, "_browser_version", return_value="test"):
                    worker = address_evidence_worker.EvidenceWorker(store)
            self.assertFalse(worker.has_work())
            with store.db() as db:
                self.assertEqual(
                    db.execute("SELECT status FROM address_evidence_items WHERE batch_id=?",
                               (batch,)).fetchone()[0],
                    "queued",
                )

    def test_worker_maintenance_mode_reopens_closed_browser(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            with patch.object(address_evidence_worker, "_browser_version", return_value="test"):
                worker = address_evidence_worker.EvidenceWorker(store)
            worker.browser_available = True
            with patch.object(SESSION, "_context", None):
                with patch.object(worker, "start_maintenance_browser") as reopen:
                    worker.maintain_browser()
            self.assertFalse(worker.browser_available)
            reopen.assert_called_once_with()

    def test_manual_upload_note_and_invalid_keep_history(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            detail = address_evidence.upload_manual(
                store, owner, number, "opencorporates_company", [("公司.jpg", png("blue"))])
            group = next(item for item in detail["groups"] if item["kind"] == "opencorporates_company")
            version = group["latest"]["id"]
            self.assertTrue(group["latest"]["manual"])
            detail = address_evidence.note(store, owner, number, version, "人工截取自公司页")
            group = next(item for item in detail["groups"] if item["kind"] == "opencorporates_company")
            self.assertEqual(group["latest"]["note"], "人工截取自公司页")
            address_evidence.invalidate(store, owner, number, version)
            detail = address_evidence.detail(store, owner, number)
            self.assertTrue(detail["groups"][1]["latest"]["invalid"])
            self.assertEqual(len(detail["groups"][1]["history"]), 1)

    def test_manual_upload_rejects_corrupt_image(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with self.assertRaises(address_evidence.ApiError) as error:
                address_evidence.upload_manual(
                    store, owner, number, "street_view", [("坏图.png", b"not-an-image")])
            self.assertEqual(error.exception.status, 422)

    def test_batch_worker_user_can_read_admin_owned_case(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            store.add_account("owner", "evidence-owner", role="admin")
            owner, _ = store.login("owner", "evidence-owner")
            created = store.store_upload(owner, payload(), kind="client")
            with patch.object(address_evidence, "auto_collect", return_value=None):
                store.recognize(store.claim())
            context = address_evidence._context(
                store, address_evidence_worker.BATCH_WORKER_USER, created["case"]["case_no"])
            self.assertEqual(context["company"], "EVIDENCE SAMPLE LLC")
            self.assertIn("100 SAMPLE STREET", context["address_value"])
            document_id, _ = address_evidence._save_document(
                store, created["case"]["case_no"], "smarty_evidence", context["company"], png("white"))
            self.assertGreater(document_id, 0)

    def test_detail_auto_start_only_without_valid_or_active_evidence(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            address_evidence.set_auto(store, owner, True)
            detail = address_evidence.detail(store, owner, number)
            self.assertTrue(detail["auto_start"])
            self.assertEqual(set(detail["subject_linkage"]), {
                "same_address_companies", "company_status", "address_commercial", "address_rdi"})

    def test_officer_archive_alias_manual_priority_and_conflict(self):
        fields = [{"key": "person.full_name", "value": " AVERY SAMPLE "}]
        detail = {"fields": fields, "case": {}}
        self.assertEqual(address_evidence._holder_context(detail)["holder"], "AVERY SAMPLE")
        fields.append({"key": "officer.name", "value": "Avery Q Sample", "status": "verified"})
        self.assertEqual(address_evidence._holder_context(detail)["holder"], "Avery Q Sample")
        detail["case"]["sheet_officer"] = "OTHER SAMPLE"
        context = address_evidence._holder_context(detail)
        self.assertEqual(context["holder"], "")
        with patch.object(SESSION, "page") as page:
            capture = asyncio.run(address_evidence._browser_capture("opencorporates_officer", context))
            page.assert_not_called()
        self.assertEqual(capture.status, "needs_review")
        self.assertIn("来源不一致", capture.reason)

    def test_sheet_name_only_supplies_officer_query(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                result = json.loads(db.execute("SELECT result FROM cases WHERE case_no=?", (number,)).fetchone()[0])
                for field in result["fields"]:
                    if field["key"] == "officer.name":
                        field["value"] = ""
                    if field["key"] == "person.first_name":
                        field["value"] = "AVERY"
                db.execute("UPDATE cases SET result=?,sheet_officer=? WHERE case_no=?",
                           (json.dumps(result), " AVERY SAMPLE ", number))
            context = address_evidence._context(store, owner, number)
            self.assertEqual(context["holder"], "AVERY SAMPLE")
            self.assertTrue(context["sheet_only"])
            decision = address_evidence._subject_capture(store, number, context)
            self.assertIn("证件持证人缺失", decision.reason)
            self.assertNotEqual(decision.status, "succeeded")

    def test_officer_name_falls_back_to_name_components_and_fixed_order(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            address_evidence.set_auto(store, owner, True)
            with store.db(write=True) as db:
                result = json.loads(db.execute("SELECT result FROM cases WHERE case_no=?", (number,)).fetchone()[0])
                fields = {field["key"]: field for field in result["fields"]}
                fields["officer.name"].update(value="")
                fields["person.first_name"].update(value="AVERY")
                fields["person.middle_name"].update(value="Q")
                fields["person.last_name"].update(value="SAMPLE")
                db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), number))
            context = address_evidence._context(store, owner, number)
            self.assertEqual(context["holder"], "AVERY Q SAMPLE")
            self.assertIn("100 SAMPLE STREET", context["address_value"])
            self.assertEqual(address_evidence.KINDS, (
                "smarty_evidence", "opencorporates_company", "street_view",
                "opencorporates_officer", "subject_verification"))
            document_id, _ = address_evidence._save_document(
                store, number, "smarty_evidence", "EVIDENCE SAMPLE LLC", png())
            version = address_evidence._version(
                store, number, "smarty_evidence", "succeeded", "100 SAMPLE ST", document_id=document_id)
            self.assertFalse(address_evidence.detail(store, owner, number)["auto_start"])
            address_evidence.invalidate(store, owner, number, version)
            self.assertTrue(address_evidence.detail(store, owner, number)["auto_start"])

    def test_detail_exposes_waiting_auto_item_without_creating_group_versions(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                batch = db.execute("""INSERT INTO address_evidence_batches(owner_id,status,total,created_at,updated_at)
                                      VALUES (?,'needs_login',1,1,1)""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status,reason)
                              VALUES (?,?,?,'queued','等待人工登录后继续')""",
                           (batch, number, json.dumps(address_evidence.KINDS)))
            detail = address_evidence.detail(store, owner, number)
            self.assertEqual(detail["active_status"], "needs_login")
            self.assertEqual(detail["active_batch_id"], batch)
            self.assertIn("人工", detail["active_reason"])
            self.assertFalse(detail["auto_start"])
            self.assertTrue(all(group["latest"] is None for group in detail["groups"]))
            with patch.object(address_evidence, "start_batch"):
                resumed = address_evidence.command(store, owner, batch, "resume")
            self.assertEqual(resumed["status"], "running")
            address_evidence.command(store, owner, batch, "cancel")
            with patch.object(address_evidence, "start_batch"):
                recovered = address_evidence.command(store, owner, batch, "resume")
            self.assertEqual(recovered["items"][0]["status"], "queued")

    def test_evidence_image_requires_session_and_supports_private_cache(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            document_id, _ = address_evidence._save_document(
                store, number, "street_view", "EVIDENCE SAMPLE LLC", png())
            _, token = store.login("owner", "evidence-owner")
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.store = store
                server.cookie_name = "test"
                server.csrf_cookie_name = "csrf"
                server.frontend_origin = "http://127.0.0.1:5184"
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    path = f"/api/documents/{document_id}/file"
                    connection = HTTPConnection(*server.server_address, timeout=5)
                    connection.request("GET", path)
                    denied = connection.getresponse()
                    self.assertEqual(denied.status, 401)
                    denied.read()
                    connection.close()

                    connection = HTTPConnection(*server.server_address, timeout=5)
                    connection.request("GET", path, headers={"Cookie": "test=" + token})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.getheader("Cache-Control"),
                                     "private, max-age=300, stale-while-revalidate=60")
                    etag = response.getheader("ETag")
                    self.assertTrue(etag)
                    response.read()
                    connection.close()

                    connection = HTTPConnection(*server.server_address, timeout=5)
                    connection.request("GET", path, headers={"Cookie": "test=" + token, "If-None-Match": etag})
                    cached = connection.getresponse()
                    self.assertEqual(cached.status, 304)
                    cached.read()
                    connection.close()
                finally:
                    server.shutdown()
                    thread.join()

    def test_queue_runs_two_cases_and_needs_login_resumes_same_item(self):
        SESSION.takeover.clear()
        with temporary_directory() as directory:
            store, owner, first_number = self.make(directory)
            second_created = store.store_upload(owner, payload("SECOND EVIDENCE LLC", "102 SAMPLE STREET"),
                                                kind="client")
            with patch.object(address_evidence, "auto_collect", return_value=None):
                store.recognize(store.claim())
            second_number = second_created["case"]["case_no"]
            with store.db(write=True) as db:
                result = json.loads(db.execute(
                    "SELECT result FROM cases WHERE case_no=?", (second_number,)).fetchone()[0])
                fields = {field["key"]: field for field in result["fields"]}
                fields["officer.name"].update(value="AVERY SAMPLE", status="extracted")
                db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), second_number))
            active = 0
            peak = 0
            lock = threading.Lock()
            barrier = threading.Barrier(2)

            @asynccontextmanager
            async def page(domain):
                yield object()

            async def capture(_page, address):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                barrier.wait(2)
                with lock:
                    active -= 1
                return browser_evidence.Capture("succeeded", png("green"), {"decision": "valid_commercial"},
                                                "https://example.test", address["value"])

            def run(coroutine, timeout=180):
                del timeout
                return asyncio.run(coroutine)

            async def open_corporates(page, query, company_meta=None):
                del page
                value = query["value"] if isinstance(query, dict) else query
                if isinstance(query, dict):
                    metadata = {"result_count": 1, "detail": {
                        "legal_name": "EVIDENCE SAMPLE LLC", "company_number": "123",
                        "status_raw": "Active", "status": "active", "page_text": "Synthetic detail",
                    }, "detail_url": "https://oc.test/companies/us_ca/123"}
                else:
                    metadata = {
                        "person": {"name": value, "companies": [{
                            "company_name": "EVIDENCE SAMPLE LLC", "company_number": "123",
                            "role": "Director", "start_date": "", "end_date": "",
                        }], "page_text": "Synthetic person"},
                        "officers": {"rows": [{"name": value, "role": "Director",
                                               "start_date": "", "end_date": ""}],
                                     "page_text": "Synthetic officers", "result_boundary": True},
                        "officers_url": "https://oc.test/companies/us_ca/123/officers",
                    }
                return browser_evidence.Capture("succeeded", png(), metadata, "https://oc.test", value)

            async def street(*_, **_kwargs):
                return browser_evidence.Capture("succeeded", png(), {"street_rule": "facade-v1"},
                                                "https://maps.test", "q")

            with patch.object(SESSION, "page", page), patch.object(SESSION, "run", run), \
                    patch.object(browser_evidence, "capture_smarty", new=capture), \
                    patch.object(browser_evidence, "capture_opencorporates_company",
                                 new=open_corporates), patch.object(
                    browser_evidence, "capture_opencorporates_officer",
                    new=open_corporates), patch.object(
                                     browser_evidence, "capture_street_view", new=street):
                batch = address_evidence.create(store, owner, [first_number, second_number], confirmed=True)
                with self.assertRaises(address_evidence.ApiError) as duplicate:
                    address_evidence.create(store, owner, [first_number], confirmed=True)
                self.assertEqual(duplicate.exception.status, 409)
                deadline = time.time() + 4
                while time.time() < deadline:
                    batch = address_evidence.get_batch(store, owner, batch["id"])
                    if batch["status"] == "succeeded":
                        break
                    time.sleep(.05)
            self.assertEqual(peak, 2, json.dumps(batch, ensure_ascii=False))
            self.assertEqual(batch["status"], "succeeded", json.dumps(batch, ensure_ascii=False))
            self.assertEqual(batch["needs_review"], 0)
            with store.db() as db:
                for number in (first_number, second_number):
                    kinds = [row["kind"] for row in db.execute(
                        "SELECT kind FROM address_evidence_versions WHERE case_no=? ORDER BY id",
                        (number,))]
                    self.assertEqual(tuple(kinds), address_evidence.KINDS,
                                     (number, kinds, batch["items"]))
                    versions = {row["kind"]: row for row in db.execute(
                        "SELECT kind,id,metadata_json FROM address_evidence_versions WHERE case_no=?",
                        (number,))}
                    subject_meta = json.loads(versions["subject_verification"]["metadata_json"])
                    self.assertEqual(subject_meta["person_evidence_version"],
                                     versions["opencorporates_officer"]["id"])
                    self.assertEqual(subject_meta["officers_url"],
                                     "https://oc.test/companies/us_ca/123/officers")
            plan, _ = case_packages.preview(store, first_number, owner)
            self.assertEqual(tuple(item["kind"] for item in plan["items"]
                                   if item["kind"] in address_evidence.KINDS),
                             tuple(kind for kind in address_evidence.KINDS
                                   if kind != "subject_verification"))

    def test_busy_officer_retries_without_takeover_and_keeps_name(self):
        with temporary_directory() as directory:
            store, _, number = self.make(directory)
            context = dict(holder="SAMPLE PERSON", address_value="100 SAMPLE STREET")
            with patch.object(address_evidence, "_browser_capture", side_effect=browser_evidence.SiteBusy("繁忙")), \
                    patch.object(SESSION, "run", asyncio.run), patch.object(SESSION, "require_human") as human, \
                    patch.object(address_evidence.time, "sleep") as delay:
                status, version = address_evidence._capture_one(store, number, "opencorporates_officer", context)
            self.assertEqual(status, "needs_review")
            human.assert_not_called()
            self.assertEqual(delay.call_count, 45)
            with store.db() as db:
                row = db.execute("SELECT query,attempts FROM address_evidence_versions WHERE id=?", (version,)).fetchone()
            self.assertEqual(tuple(row), ("SAMPLE PERSON", 3))

    def test_needs_login_preserves_queued_source(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)

            @asynccontextmanager
            async def page(domain):
                yield object()

            async def needs_login(*_):
                raise NeedsHuman("请登录")

            def run(coroutine, timeout=180):
                del timeout
                return asyncio.run(coroutine)

            with patch.object(SESSION, "page", page), patch.object(SESSION, "run", run), patch.object(
                    browser_evidence, "capture_smarty", new=needs_login):
                batch = address_evidence.create(store, owner, [number], kinds=("smarty_evidence",),
                                                confirmed=True)
                deadline = time.time() + 3
                while time.time() < deadline:
                    batch = address_evidence.get_batch(store, owner, batch["id"])
                    if batch["status"] == "needs_login":
                        break
                    time.sleep(.05)
            self.assertEqual(batch["status"], "needs_login")
            self.assertEqual(batch["items"][0]["status"], "queued")
            self.assertEqual(batch["items"][0]["case_no"], number)
            self.assertTrue(SESSION.takeover.is_set())
            self.assertEqual(SESSION.snapshot()["status"], "needs_login")
            SESSION.resume()

    def test_vpn_challenge_retries_once_then_stays_pending(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            calls = 0

            @asynccontextmanager
            async def page(_domain):
                yield object()

            async def needs_network(*_):
                nonlocal calls
                calls += 1
                error = NeedsNetwork("服务器出口被判定为 VPN")
                error.url = "https://www.smarty.com/"
                error.features = {"body": "VPN"}
                error.screenshot = png()
                raise error

            def run(coroutine, timeout=180):
                del timeout
                return asyncio.run(coroutine)

            with patch.dict(os.environ, {"BOND_EVIDENCE_WORKER_MODE": "inline"}):
                with patch.object(address_evidence, "NETWORK_RETRY_DELAY", 0), \
                        patch.object(SESSION, "page", page), patch.object(SESSION, "run", run), \
                        patch.object(SESSION, "resume"), \
                        patch.object(browser_evidence, "capture_smarty", new=needs_network):
                    batch = address_evidence.create(
                        store, owner, [number], kinds=("smarty_evidence",), confirmed=True)
                    deadline = time.time() + 3
                    while time.time() < deadline:
                        batch = address_evidence.get_batch(store, owner, batch["id"])
                        if batch["status"] == "needs_network":
                            break
                        time.sleep(.05)
            self.assertEqual(batch["status"], "needs_network", json.dumps(batch, ensure_ascii=False))
            self.assertEqual(batch["items"][0]["status"], "queued")
            self.assertEqual(calls, 2)
            with store.db() as db:
                challenge = db.execute(
                    "SELECT status,screenshot_path FROM address_evidence_challenges").fetchone()
            self.assertEqual(challenge["status"], "needs_network")
            self.assertTrue(Path(challenge["screenshot_path"]).is_file())
            SESSION.takeover.clear()

    def test_expired_lease_requeues_and_preserves_completed_kind(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                batch = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at)
                    VALUES (?,'running',1,1,1)""", (owner["id"],)).lastrowid
                item = db.execute("""INSERT INTO address_evidence_items
                    (batch_id,case_no,kinds_json,status,completed_kinds_json,lease_owner,lease_until,started_at)
                    VALUES (?,?,?,'running',?,?,?,?)""",
                    (batch, number, json.dumps(address_evidence.KINDS), '["smarty_evidence"]',
                     "dead-worker", 1, 1)).lastrowid
            claimed = address_evidence.claim_items(store, "new-worker", 1)
            self.assertEqual(claimed, [item])
            with store.db() as db:
                row = db.execute("SELECT * FROM address_evidence_items WHERE id=?", (item,)).fetchone()
            self.assertEqual(row["status"], "running")
            self.assertEqual(row["lease_owner"], "new-worker")
            self.assertEqual(json.loads(row["completed_kinds_json"]), ["smarty_evidence"])

    def test_stop_during_capture_keeps_previous_evidence_and_skips_retry(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with patch.object(address_evidence, "_wake"):
                batch = address_evidence.collect_one(store, owner, number)
            item = batch["items"][0]["id"]
            with store.db(write=True) as db:
                db.execute("""INSERT INTO address_evidence_versions(case_no,kind,status,captured_at)
                              VALUES (?,'street_view','succeeded',1)""", (number,))

            # 在模拟的请求边界停止，不启动共享浏览器或改变全局临时目录。
            def stop_during_request(coroutine):
                coroutine.close()
                address_evidence.command(store, owner, batch["id"], "cancel")
                raise RuntimeError("late failure")

            with patch.object(SESSION, "run", side_effect=stop_during_request) as capture:
                address_evidence._run_item(store, owner, item)
            self.assertEqual(capture.call_count, 1)
            stopped = address_evidence.command(store, owner, batch["id"], "cancel")
            self.assertEqual(stopped["items"][0]["status"], "cancelled")
            self.assertEqual(stopped["completed"], 0)
            self.assertFalse(address_evidence.activity(store, owner)["batches"])
            with store.db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM address_evidence_versions WHERE case_no=?",
                                            (number,)).fetchone()[0], 1)

    def test_cancel_releases_running_item_and_recovery_keeps_it_cancelled(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                batch = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at)
                    VALUES (?,'running',1,1,1)""", (owner["id"],)).lastrowid
                item = db.execute("""INSERT INTO address_evidence_items
                    (batch_id,case_no,kinds_json,status,lease_owner,lease_until)
                    VALUES (?,?,?,'running','worker',9999999999)""",
                    (batch, number, json.dumps(address_evidence.KINDS))).lastrowid
            address_evidence.command(store, owner, batch, "cancel")
            address_evidence.recover_expired(store)
            with store.db() as db:
                row = db.execute("SELECT * FROM address_evidence_items WHERE id=?", (item,)).fetchone()
            self.assertEqual(row["status"], "cancelled")
            self.assertIsNone(row["lease_owner"])
            self.assertIsNone(row["lease_until"])

    def test_street_view_business_misses_are_recorded_once_for_review(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            context = address_evidence._context(store, owner, number)
            for reason in address_evidence.STREET_VIEW_REVIEW_REASONS:
                with self.subTest(reason=reason):
                    result = browser_evidence.Capture(
                        "failed", None, {"panorama": False}, "https://maps.test",
                        context["address_value"], reason)
                    calls = 0

                    def run(coroutine):
                        nonlocal calls
                        calls += 1
                        coroutine.close()
                        return result

                    with patch.object(SESSION, "run", side_effect=run):
                        status, version = address_evidence._capture_one(
                            store, number, "street_view", context)
                    self.assertEqual(status, "needs_review")
                    self.assertEqual(calls, 1)
                    with store.db() as db:
                        row = db.execute(
                            "SELECT status,error FROM address_evidence_versions WHERE id=?",
                            (version,)).fetchone()
                    self.assertEqual(row["status"], "needs_review")
                    self.assertEqual(row["error"], reason)

    def test_cancel_releases_window_and_other_sites_keep_progress(self):
        with temporary_directory() as directory, patch.dict(os.environ, {"BOND_EVIDENCE_WORKER_MODE": "subprocess"}):
            store, owner, other = self.make(directory)
            number = store.store_upload(owner, payload("OTHER LLC", "102 SAMPLE STREET"), kind="client")["case"]["case_no"]
            kind = "opencorporates_company"
            with store.db(write=True) as db:
                batch = address_evidence.insert_batch(db, owner, [number], (kind,), "manual", 1, None, None)
                item = db.execute("SELECT id FROM address_evidence_items WHERE batch_id=?", (batch,)).fetchone()[0]
                db.execute("UPDATE address_evidence_batches SET status='needs_login' WHERE id=?", (batch,))
                db.execute("UPDATE address_evidence_items SET started_at=1 WHERE id=?", (item,))
                db.execute("""INSERT INTO address_evidence_versions(case_no,kind,status,captured_at)
                              VALUES (?,?,'needs_login',3)""", (number, kind))
                second = address_evidence.insert_batch(db, owner, [other], address_evidence.KINDS, "manual", 1, None, None)
                next_id = db.execute("SELECT id FROM address_evidence_items WHERE batch_id=?", (second,)).fetchone()[0]
            address_evidence.record_challenge(store, number, kind, "needs_login", "test",
                                              "https://opencorporates.com/companies?q=sample", {})
            with store.db() as db:
                cid = db.execute("SELECT id FROM address_evidence_challenges").fetchone()[0]
            self.addCleanup(SESSION.release_challenge)
            SESSION.last_domain = "opencorporates"
            SESSION.require_human("test")
            SESSION.challenge_target = (f"{item}:{cid}", "opencorporates", object())
            SESSION.view_command = 123
            blocked = address_evidence.blocked_stations(store)
            self.assertTrue(SESSION.takeover.is_set())
            self.assertEqual(address_evidence.claim_items(store, "worker", blocked_kinds=blocked), [next_id])
            with patch.object(address_evidence, "_capture_one", return_value=("succeeded", 1)) as capture:
                address_evidence._run_item(store, owner, next_id, blocked_kinds=blocked)
                self.assertEqual([call.args[2] for call in capture.call_args_list], ["smarty_evidence", "street_view"])
            self.assertEqual(address_evidence.claim_items(store, "worker", blocked_kinds=blocked), [])
            address_evidence.command(store, owner, batch, "cancel")
            self.assertFalse(address_evidence.blocked_stations(store))
            self.assertFalse(SESSION.takeover.is_set())
            self.assertIsNone(SESSION.view_command)
            self.assertIsNone(SESSION.challenge_target)
            self.assertEqual(address_evidence.claim_items(store, "worker"), [next_id])
            with store.db() as db:
                self.assertEqual(db.execute("SELECT status FROM address_evidence_challenges").fetchone()[0], "needs_login")

    def test_challenge_command_targets_waiting_item_and_resumes_after_site_check(self):
        with temporary_directory() as directory, patch.dict(os.environ, {"BOND_EVIDENCE_WORKER_MODE": "subprocess"}):
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                batch = address_evidence.insert_batch(
                    db, owner, [number], ("opencorporates_company", "street_view"), "manual", 1, None, None)
                item = db.execute("SELECT id FROM address_evidence_items WHERE batch_id=?", (batch,)).fetchone()[0]
                db.execute("UPDATE address_evidence_batches SET status='needs_login' WHERE id=?", (batch,))
                db.execute("""UPDATE address_evidence_items SET attempts=1,started_at=1,completed_kinds_json=?
                              WHERE id=?""", (json.dumps(["street_view"]), item))
                db.execute("""INSERT INTO address_evidence_versions(case_no,kind,status,captured_at)
                              VALUES (?,'opencorporates_company','needs_login',3)""", (number,))
            url = "https://opencorporates.com/companies?q=synthetic"
            address_evidence.record_challenge(store, number, "opencorporates_company", "needs_login",
                                              "test challenge", url, {})
            with store.db() as db:
                challenge = db.execute("SELECT id FROM address_evidence_challenges").fetchone()[0]
            address_evidence.heartbeat(store, "test-worker", reason="cutover maintenance; queued work unchanged")
            with self.assertRaises(address_evidence.ApiError) as maintenance:
                address_evidence.challenge_command(store, owner, item, challenge, "open")
            self.assertEqual(maintenance.exception.status, 409)
            address_evidence.heartbeat(store, "test-worker")
            stations = address_evidence.activity(store, owner)["batches"][0]["items"][0]["stations"]
            self.assertEqual(stations["opencorporates_company"]["challenge_id"], challenge)
            command = address_evidence.challenge_command(store, owner, item, challenge, "open")
            self.assertEqual(address_evidence.challenge_command(store, owner, item, challenge, "open"), command)
            with patch.object(SESSION, "open_challenge", return_value={"status": "opened"}) as opened:
                address_evidence.execute_commands(store)
            opened.assert_called_once_with("opencorporates", url, f"{item}:{challenge}")
            self.assertEqual(address_evidence.challenge_command_status(
                store, owner, item, challenge, command["id"])["result"]["status"], "opened")

            # 接管凭据只在打开响应返回，轮询命令和操作表均不暴露原令牌。
            with patch("pathlib.Path.is_socket", return_value=True):
                opened_view = address_evidence.challenge_command(store, owner, item, challenge, "open", viewer=True)
            with patch.object(SESSION, "open_challenge", return_value={"status": "opened"}), \
                    patch.object(SESSION, "view_command", None):
                address_evidence.execute_commands(store)
            view = address_evidence.challenge_view
            payload = {"token": opened_view["viewer"], "event": {"type": "frame"}}
            with patch.object(address_evidence.verification_view, "exchange", return_value={"image": "ok"}) as channel:
                self.assertEqual(view(store, owner, item, challenge, payload)["image"], "ok")
                with self.assertRaises(address_evidence.ApiError):
                    view(store, owner, item, challenge, dict(payload, token="wrong"))
                with patch.object(address_evidence, "_now", return_value=10**12), \
                        patch.object(address_evidence, "_require_command_worker"):
                    with self.assertRaises(address_evidence.ApiError):
                        view(store, owner, item, challenge, payload)
                channel.assert_called_once()
            with store.db() as db:
                row = db.execute("SELECT * FROM address_evidence_commands WHERE id=?", (opened_view["id"],)).fetchone()
                self.assertNotIn(payload["token"], str(tuple(row)))
            resume = address_evidence.challenge_command(store, owner, item, challenge, "resume")
            with patch.object(SESSION, "verify_challenge", return_value={"status": "blocked"}):
                address_evidence.execute_commands(store)
            self.assertEqual(address_evidence.challenge_command_status(
                store, owner, item, challenge, resume["id"])["result"]["status"], "blocked")
            self.assertEqual(address_evidence.get_batch(store, owner, batch)["status"], "needs_login")

            address_evidence.challenge_command(store, owner, item, challenge, "resume")
            with patch.object(SESSION, "verify_challenge", return_value={"status": "verified"}), \
                    patch.object(SESSION, "release_challenge") as released:
                address_evidence.execute_commands(store)
            released.assert_called_once()
            self.assertEqual(address_evidence.claim_items(store, "test-worker"), [item])
            resumed = address_evidence.get_batch(store, owner, batch)["items"][0]
            self.assertEqual(resumed["attempts"], 2)
            self.assertEqual(json.loads(resumed["completed_kinds_json"]), ["street_view"])

    def test_verified_search_resumes_only_target_in_multi_case_batch(self):
        with temporary_directory() as directory, patch.dict(os.environ, {"BOND_EVIDENCE_WORKER_MODE": "subprocess"}):
            store, owner, number = self.make(directory)
            other = store.store_upload(owner, payload("OTHER LLC", "102 SAMPLE STREET"), kind="client")["case"]["case_no"]
            kind = "opencorporates_company"
            with store.db(write=True) as db:
                batch = address_evidence.insert_batch(db, owner, [other, number], (kind,), "manual", 2, None, None)
                db.execute("UPDATE address_evidence_batches SET status='needs_login' WHERE id=?", (batch,))
                sibling, item = [r[0] for r in db.execute(
                    "SELECT id FROM address_evidence_items WHERE batch_id=? ORDER BY id", (batch,))]
                db.execute("UPDATE address_evidence_items SET attempts=1,started_at=1 WHERE id=?", (item,))
                db.execute("""INSERT INTO address_evidence_versions(case_no,kind,status,captured_at)
                              VALUES (?,?,'needs_login',3)""", (number, kind))
            address_evidence.record_challenge(store, number, kind, "needs_login", "test",
                                              "https://opencorporates.com/companies?q=sample", {})
            with store.db() as db:
                cid = db.execute("SELECT id FROM address_evidence_challenges").fetchone()[0]
            target = f"{item}:{cid}"
            address_scheduler.failure(store, kind, "登录或验证码需要人工接管")
            with patch.object(SESSION, "open_challenge", return_value={"status": "opened", "result_ready": True}), \
                    patch.object(SESSION, "verify_challenge", return_value={"status": "verified", "result_ready": True}), \
                    patch.object(SESSION, "release_challenge"):
                self.assertEqual(address_evidence._execute_challenge(store, "challenge_open", target)["status"], "resumed")
                with self.assertRaises(address_evidence.ApiError):
                    address_evidence._execute_challenge(store, "challenge_resume", target)
            self.assertEqual(address_scheduler.settings(store)["sites"]["opencorporates"]["cooldown_remaining"], 0)
            self.assertEqual(address_evidence.activity(store, owner)["summary"]["waiting_login"], 0)
            self.assertEqual(address_evidence.claim_items(store, "test-worker", 4), [item])
            self.assertEqual(address_evidence.claim_items(store, "test-worker", 4), [])
            with store.db(write=True) as db:
                db.execute("UPDATE address_evidence_items SET status='succeeded' WHERE id=?", (item,))
            address_evidence.finalize_completed_batches(store)
            self.assertEqual(address_evidence.get_batch(store, owner, batch)["status"], "paused")
            self.assertEqual(address_evidence.claim_items(store, "test-worker", 4), [])
            address_evidence.command(store, owner, batch, "resume")
            self.assertEqual(address_evidence.claim_items(store, "test-worker", 4), [sibling])

    def test_external_takeover_token_is_one_time(self):
        with temporary_directory() as directory:
            store, owner, _ = self.make(directory)
            with patch.dict(os.environ, {"BOND_EVIDENCE_WORKER_MODE": "subprocess"}):
                opened = address_evidence.open_login(store, owner, "smarty")
                token = opened["takeover_url"].split("token=", 1)[1]
                first = address_evidence.takeover(store, token)
                self.assertIn(first["mode"], ("server_loopback", "server_desktop"))
                with self.assertRaises(address_evidence.ApiError) as error:
                    address_evidence.takeover(store, token)
            self.assertEqual(error.exception.status, 410)

    def test_health_reports_stale_worker_and_backlog(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            address_evidence.heartbeat(
                store, "worker-health", status="running", browser_available=True,
                browser_version="Chrome test", profile_writable=True, temp_writable=True)
            with store.db(write=True) as db:
                batch = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at)
                    VALUES (?,'queued',1,1,1)""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                    VALUES (?,?,?,'queued')""", (batch, number, json.dumps(address_evidence.KINDS)))
            health = address_evidence.health(store)
            self.assertTrue(health["healthy"])
            self.assertEqual(health["queue_backlog"], 1)
            self.assertEqual(health["browser_version"], "Chrome test")
            self.assertFalse(health["maintenance"])
            address_evidence.heartbeat(
                store, "worker-health", status="idle",
                reason="cutover maintenance; queued work unchanged", browser_available=True,
                profile_writable=True, temp_writable=True)
            snapshot = address_evidence.activity(store, owner)
            self.assertTrue(snapshot["worker"]["maintenance"])
            self.assertEqual(snapshot["queue_counts"]["executable"], 1)
            with store.db(write=True) as db:
                db.execute("UPDATE address_evidence_worker_state SET updated_at=1")
            stale = address_evidence.health(store)
            self.assertFalse(stale["healthy"])
            self.assertEqual(stale["status"], "stale")
            self.assertFalse(stale["maintenance"])

    def test_cold_idle_probes_and_queue_breakdown(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            address_evidence.heartbeat(store, "worker-health", status="idle")
            self.assertEqual(address_evidence.health(store)["profile_probe"], "unprobed")
            invalid = Path(directory, "profile-file")
            invalid.touch()
            temp = Path(directory, "browser-temp")
            with patch.dict(os.environ, {"BOND_BROWSER_PROFILE": str(invalid), "BOND_BROWSER_TEMP": str(temp)}):
                profile_writable, temp_writable = address_evidence.probe_browser_directories()
                self.assertEqual(address_evidence.worker_state(store)["profile"], str(invalid))
                self.assertEqual(SESSION.snapshot()["profile"], str(invalid))
            address_evidence.heartbeat(store, "worker-health", status="idle",
                                       profile_writable=profile_writable, temp_writable=temp_writable)
            health = address_evidence.health(store)
            self.assertFalse(health["healthy"])
            self.assertEqual((health["profile_probe"], health["temp_probe"]), ("unwritable", "writable"))

            address_evidence.heartbeat(store, "worker-health", status="idle",
                                       profile_writable=True, temp_writable=True)
            with store.db(write=True) as db:
                for origin, status in (("manual", "queued"), ("auto", "paused"),
                                       ("backfill", "queued"), ("manual", "needs_login")):
                    batch = db.execute("""INSERT INTO address_evidence_batches
                        (owner_id,status,total,created_at,updated_at,origin)
                        VALUES (?,?,1,1,1,?)""", (owner["id"], status, origin)).lastrowid
                    db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                        VALUES (?,?,?,'queued')""", (batch, number, json.dumps(address_evidence.KINDS)))
            health = address_evidence.health(store)
            self.assertTrue(health["healthy"])
            self.assertEqual(health["browser_state"], "idle")
            self.assertFalse(health["browser_available"])
            self.assertEqual(health["queue_backlog"], 4)
            self.assertEqual(health["queue_counts"], {"executable": 2, "paused": 1, "waiting_takeover": 1})
            self.assertEqual(address_evidence.settings(store)["queue_counts"], health["queue_counts"])

    def test_automatic_enqueue_rechecks_switch_and_evidence_at_insert(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            self.assertIsNone(address_evidence.auto_collect(store, number))
            with self.assertRaises(address_evidence.ApiError) as error:
                address_evidence.create(store, owner, [number], origin="auto")
            self.assertEqual(error.exception.status, 409)
            address_evidence.set_auto(store, owner, True)
            with patch.object(address_evidence, "_wake"):
                batch = address_evidence.auto_collect(store, number)
                self.assertEqual(batch["origin"], "auto")
                self.assertIsNone(address_evidence.auto_collect(store, number))
            settings = address_evidence.set_auto(store, owner, False)
            self.assertEqual(settings["queue_counts"]["paused"], 0)
            self.assertIsNone(address_evidence.auto_collect(store, number))

    def test_preflight_codes_cover_each_rejection_and_ready_state(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            ready = address_evidence.preflight(store, owner, number)
            self.assertEqual(ready["code"], "ready")
            self.assertEqual(ready["selected_address"]["field"], "company.principal_address")
            self.assertTrue(ready["selected_address"]["sources"])

            def update_fields(**values):
                with store.db(write=True) as db:
                    result = json.loads(db.execute(
                        "SELECT result FROM cases WHERE case_no=?", (number,)).fetchone()[0])
                    fields = {field["key"]: field for field in result["fields"]}
                    for key, value in values.items():
                        fields[key]["value"] = value
                    db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), number))

            update_fields(**{
                "company.principal_address": "",
                "company.mailing_address": "",
                "company.address": "",
            })
            with store.db(write=True) as db:
                db.execute("UPDATE documents SET cached='{}' WHERE case_no=?", (number,))
            self.assertEqual(address_evidence.preflight(store, owner, number)["code"], "no_address")

            update_fields(**{"company.address": "100 SAMPLE STREET"})
            self.assertEqual(address_evidence.preflight(store, owner, number)["code"], "address_incomplete")

            with store.db(write=True) as db:
                for kind in address_evidence.KINDS:
                    db.execute("""INSERT INTO address_evidence_versions
                        (case_no,kind,status,captured_at,invalid,superseded)
                        VALUES (?,?,'succeeded',?,0,0)""", (number, kind, time.time()))
            self.assertEqual(address_evidence.preflight(store, owner, number)["code"], "valid_evidence")

            with store.db(write=True) as db:
                batch = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at)
                    VALUES (?,'running',1,1,1)""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                              VALUES (?,?,?,'running')""",
                           (batch, number, json.dumps(address_evidence.KINDS)))
            active = address_evidence.preflight(store, owner, number)
            self.assertEqual((active["code"], active["active_batch_id"]), ("active_task", batch))

            with store.db(write=True) as db:
                db.execute("""INSERT INTO jobs(case_no,kind,force,status,queued,started)
                              VALUES (?,'recognize',0,'running',?,?)""",
                           (number, time.time(), time.time()))
            self.assertEqual(address_evidence.preflight(store, owner, number)["code"],
                             "recognition_incomplete")

    def test_address_preflight_recovers_text_addresses_with_source_coordinates(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                result = json.loads(db.execute(
                    "SELECT result FROM cases WHERE case_no=?", (number,)).fetchone()[0])
                for field in result["fields"]:
                    if field["key"] in {
                            "company.principal_address", "company.mailing_address", "company.address"}:
                        field["value"] = ""
                db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), number))
            checked = address_evidence.preflight(store, owner, number)
            self.assertTrue(checked["eligible"])
            self.assertTrue(checked["selected_address"]["field"].startswith("source."))
            sources = checked["selected_address"]["sources"]
            self.assertTrue(sources)
            self.assertTrue(any(source.get("document_id") for source in sources))
            self.assertTrue(any(source.get("page", 0) >= 1 for source in sources))

    def test_address_fallback_rejects_agent_foreign_and_unanchored_material(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                result = json.loads(db.execute(
                    "SELECT result FROM cases WHERE case_no=?", (number,)).fetchone()[0])
                fields = {field["key"]: field for field in result["fields"]}
                for key in ("company.principal_address", "company.mailing_address", "company.address"):
                    fields[key]["value"] = ""
                documents = db.execute("SELECT id FROM documents WHERE case_no=? ORDER BY id", (number,)).fetchall()

            def check(company, first_label, first_name, second_name=None):
                fields["company.name"].update(value=company, status="extracted")
                with store.db(write=True) as db:
                    db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), number))
                    for index, (doc, name) in enumerate(zip(documents, (first_name, second_name))):
                        lines = [] if name is None else [
                            "CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                            "ENTITY NAME: " + name,
                            (first_label if index == 0 else "PRINCIPAL ADDRESS") + f": {100 + index} SAMPLE STREET",
                            "SAMPLE CITY, CA 90000"]
                        cached = {"rows": [[line, 1, offset + 1] for offset, line in enumerate(lines)]}
                        db.execute("UPDATE documents SET cached=? WHERE id=?", (json.dumps(cached), doc["id"]))
                        result["documents"][str(doc["id"])]["doc_type"] = "articles"
                    db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), number))
                return address_evidence.preflight(store, owner, number)

            for company, label, first, second, expected in [
                ("EVIDENCE SAMPLE LLC", "REGISTERED AGENT ADDRESS", "EVIDENCE SAMPLE LLC", None, "仅定位到注册代理地址"),
                ("EVIDENCE SAMPLE LLC", "PRINCIPAL ADDRESS", "FOREIGN COMPANY LLC", None, "属于另一家公司"),
                ("", "PRINCIPAL ADDRESS", "FIRST COMPANY LLC", "SECOND COMPANY LLC", "档案公司名称未确认"),
                ("EVIDENCE SAMPLE LLC", "PRINCIPAL ADDRESS", "EVIDENCE SAMPLE LLC", "EVIDENCE SAMPLE LLC", "地址冲突"),
            ]:
                with self.subTest(expected=expected):
                    result_checked = check(company, label, first, second)
                    self.assertEqual(result_checked["code"], "address_unconfirmed")
                    self.assertIn(expected, result_checked["message"])
                    self.assertTrue(all(candidate["sources"][0].get("filename")
                                        and candidate["sources"][0].get("page") == 1
                                        and candidate["sources"][0].get("line")
                                        for candidate in result_checked["address_candidates"]))

    def test_activity_and_control_stop_only_touch_matching_control_group(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                control = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at,origin,launch_group,scope)
                    VALUES (?,'running',1,1,1,'control','launch-one','current_page')""",
                    (owner["id"],)).lastrowid
                control_item = db.execute("""INSERT INTO address_evidence_items
                    (batch_id,case_no,kinds_json,status,started_at)
                    VALUES (?,?,?,'running',1)""",
                    (control, number, json.dumps(address_evidence.KINDS))).lastrowid
                manual = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at,origin)
                    VALUES (?,'queued',1,2,2,'manual')""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                              VALUES (?,?,?,'queued')""",
                           (manual, number, json.dumps(address_evidence.KINDS)))
                waiting = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at,origin)
                    VALUES (?,'needs_login',1,3,3,'auto')""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status,reason)
                              VALUES (?,?,?,'queued','等待人工登录')""",
                           (waiting, number, json.dumps(address_evidence.KINDS)))
                db.execute("""INSERT INTO address_evidence_versions(case_no,kind,status,captured_at)
                              VALUES (?,'smarty_evidence','succeeded',2)""", (number,))
            snapshot = address_evidence.activity(store, owner)
            by_batch = {batch["id"]: batch for batch in snapshot["batches"]}
            self.assertEqual(by_batch[manual]["items"][0]["stations"]["smarty_evidence"]["status"], "queued")
            self.assertEqual(snapshot["summary"]["active_batches"], 3)
            self.assertEqual(snapshot["summary"]["waiting_login"], 1)
            self.assertEqual(snapshot["summary"]["current_case_no"], number)

            stopped = address_evidence.stop_control_group(store, owner, "launch-one")
            self.assertEqual(stopped["batch_ids"], [control])
            with store.db() as db:
                states = {row["id"]: row["status"] for row in db.execute(
                    "SELECT id,status FROM address_evidence_batches WHERE id IN (?,?,?)",
                    (control, manual, waiting))}
                item_state = db.execute(
                    "SELECT status,lease_owner FROM address_evidence_items WHERE id=?",
                    (control_item,)).fetchone()
                audit_row = db.execute("""SELECT action FROM audit_logs
                                          WHERE action='address.control_stop' ORDER BY id DESC LIMIT 1""").fetchone()
            self.assertEqual(states, {control: "cancelled", manual: "queued", waiting: "needs_login"})
            self.assertEqual(tuple(item_state), ("cancelled", None))
            self.assertEqual(audit_row["action"], "address.control_stop")

    def test_one_site_waiting_login_does_not_discard_other_site_results(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            requested = ("smarty_evidence", "opencorporates_company", "street_view")
            with store.db(write=True) as db:
                batch = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at,origin)
                    VALUES (?,'running',1,1,1,'manual')""", (owner["id"],)).lastrowid
                item = db.execute("""INSERT INTO address_evidence_items
                    (batch_id,case_no,kinds_json,status,started_at)
                    VALUES (?,?,?,'running',1)""",
                    (batch, number, json.dumps(requested))).lastrowid

            def capture(_store, _number, kind, _context):
                if kind == "smarty_evidence":
                    SESSION.last_domain = "smarty"
                    raise NeedsHuman("请登录")
                return "succeeded", 1

            SESSION.takeover.clear()
            with patch.object(address_evidence, "_capture_one", side_effect=capture):
                address_evidence._run_item(store, owner, item)
            with store.db() as db:
                row = db.execute("SELECT * FROM address_evidence_items WHERE id=?", (item,)).fetchone()
                state = db.execute(
                    "SELECT status,pause_reason FROM address_evidence_batches WHERE id=?", (batch,)).fetchone()
            self.assertEqual(row["status"], "queued")
            self.assertEqual(json.loads(row["completed_kinds_json"]),
                             ["opencorporates_company", "street_view"])
            self.assertEqual(state["status"], "needs_login")
            self.assertIn("Smarty", state["pause_reason"])
            self.assertIn("其他已完成站点保留", state["pause_reason"])
            SESSION.takeover.clear()

    def test_login_and_health_api_work_without_worker(self):
        with temporary_directory() as directory:
            store, _, _ = self.make(directory)
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.store = store
                server.cookie_name = "test"
                server.frontend_origin = "http://127.0.0.1:5184"
                server.launch_id = "test"
                server.image_decoder = {}
                server.sorting = type("Sorting", (), {"capabilities": lambda _self: {}})()
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    connection = HTTPConnection(*server.server_address, timeout=5)
                    connection.request("GET", "/api/address-evidence/health")
                    health = connection.getresponse()
                    self.assertEqual(health.status, 200)
                    self.assertFalse(json.loads(health.read())["healthy"])
                    connection.close()

                    connection = HTTPConnection(*server.server_address, timeout=5)
                    connection.request("GET", "/api/auth/csrf", headers={"Origin": server.frontend_origin})
                    csrf_response = connection.getresponse()
                    csrf = json.loads(csrf_response.read())["csrf_token"]
                    csrf_cookie = csrf_response.getheader("Set-Cookie").split(";", 1)[0]
                    connection.close()

                    connection = HTTPConnection(*server.server_address, timeout=5)
                    body = json.dumps({"username": "owner", "password": "evidence-owner"})
                    connection.request(
                        "POST", "/api/auth/login", body=body,
                        headers={"Origin": server.frontend_origin, "Content-Type": "application/json",
                                 "X-CSRF-Token": csrf, "Cookie": csrf_cookie})
                    login = connection.getresponse()
                    self.assertEqual(login.status, 200)
                    login.read()
                    connection.close()
                finally:
                    server.shutdown()
                    thread.join()

    def test_address_api_permission_and_command_poll_keep_alive(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                db.execute("""INSERT INTO account_permissions(account_id,permission,granted)
                              VALUES (?,'address.collect',0)""", (owner["id"],))
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.store = store
                server.cookie_name = "test"
                server.csrf_cookie_name = "csrf"
                server.frontend_origin = "http://127.0.0.1:5184"
                server.launch_id = "test"
                server.image_decoder = {}
                server.sorting = type("Sorting", (), {"capabilities": lambda _self: {}})()
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    connection = HTTPConnection(*server.server_address, timeout=5)
                    connection.request("GET", "/api/auth/csrf", headers={"Origin": server.frontend_origin})
                    csrf_response = connection.getresponse()
                    csrf = json.loads(csrf_response.read())["csrf_token"]
                    csrf_cookie = csrf_response.getheader("Set-Cookie").split(";", 1)[0]
                    connection.close()

                    connection = HTTPConnection(*server.server_address, timeout=5)
                    connection.request(
                        "POST", "/api/auth/login",
                        body=json.dumps({"username": "owner", "password": "evidence-owner"}),
                        headers={"Origin": server.frontend_origin, "Content-Type": "application/json",
                                 "X-CSRF-Token": csrf, "Cookie": csrf_cookie})
                    login = connection.getresponse()
                    self.assertEqual(login.status, 200)
                    login.read()
                    auth_cookie = login.getheader("Set-Cookie").split(";", 1)[0]
                    connection.close()

                    connection = HTTPConnection(*server.server_address, timeout=5)
                    connection.request(
                        "GET", f"/api/address-evidence/cases/{number}/preflight",
                        headers={"Cookie": auth_cookie})
                    response = connection.getresponse()
                    body = json.loads(response.read())
                    self.assertEqual(response.status, 403)
                    self.assertEqual(body["code"], "permission_denied")
                    challenge_path = "/api/address-evidence/session/challenges/7/8"
                    with patch.object(address_evidence, "challenge_command", return_value={"id": 9}), \
                            patch.object(address_evidence, "challenge_command_status",
                                         return_value={"status": "done", "result": {"status": "opened"}}):
                        connection.request("POST", challenge_path + "/open", body="{}",
                                           headers={"Origin": server.frontend_origin,
                                                    "Content-Type": "application/json",
                                                    "X-CSRF-Token": csrf,
                                                    "Cookie": auth_cookie + "; " + csrf_cookie})
                        submitted = connection.getresponse()
                        self.assertEqual(json.loads(submitted.read()), {"id": 9})
                        self.assertEqual(submitted.status, 202)
                        connection.request("GET", challenge_path + "/9", headers={"Cookie": auth_cookie})
                        receipt = connection.getresponse()
                        self.assertEqual(receipt.status, 200)
                        self.assertEqual(json.loads(receipt.read())["result"]["status"], "opened")
                    connection.close()
                finally:
                    server.shutdown()
                    thread.join()

    def test_smarty_test_body_is_drained_before_settings_save_keep_alive(self):
        with temporary_directory() as directory:
            store, owner, _ = self.make(directory)
            store.add_account("admin", "evidence-owner", "admin")
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.store = store
                server.cookie_name = "test"
                server.csrf_cookie_name = "csrf"
                server.frontend_origin = "http://127.0.0.1:5184"
                server.launch_id = "test"
                server.image_decoder = {}
                server.sorting = type("Sorting", (), {"capabilities": lambda _self: {}})()
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    connection = HTTPConnection(*server.server_address, timeout=5)
                    connection.request("GET", "/api/auth/csrf", headers={"Origin": server.frontend_origin})
                    csrf_response = connection.getresponse()
                    csrf = json.loads(csrf_response.read())["csrf_token"]
                    csrf_cookie = csrf_response.getheader("Set-Cookie").split(";", 1)[0]
                    connection.request(
                        "POST", "/api/auth/login",
                        body=json.dumps({"username": "admin", "password": "evidence-owner"}),
                        headers={"Origin": server.frontend_origin, "Content-Type": "application/json",
                                 "X-CSRF-Token": csrf, "Cookie": csrf_cookie})
                    login = connection.getresponse()
                    self.assertEqual(login.status, 200)
                    login.read()
                    auth_cookie = login.getheader("Set-Cookie").split(";", 1)[0]
                    headers = {"Origin": server.frontend_origin, "Content-Type": "application/json",
                               "X-CSRF-Token": csrf, "Cookie": auth_cookie + "; " + csrf_cookie}
                    with patch("backend.app.storage.address_reviews.test_connection",
                               return_value={"status": "invalid", "http_status": 200}):
                        connection.request("POST", "/api/smarty/test", body="{}", headers=headers)
                        tested = connection.getresponse()
                        self.assertEqual(tested.status, 200)
                        tested.read()
                        connection.request(
                            "PUT", "/api/smarty/settings",
                            body=json.dumps({"endpoint": "https://us-street.api.smarty.com/street-address",
                                             "daily_budget": 200, "concurrency": 2, "interval": 0.5}),
                            headers=headers)
                        saved = connection.getresponse()
                        self.assertEqual(saved.status, 200)
                        saved.read()
                    connection.close()
                finally:
                    server.shutdown()
                    thread.join()

    def test_resume_repairs_succeeded_batch_with_running_item(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                batch = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,completed,created_at,updated_at)
                    VALUES (?,'succeeded',1,0,1,1)""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items
                    (batch_id,case_no,kinds_json,status,lease_owner,lease_until)
                    VALUES (?,?,?,'running','worker',9999999999)""",
                    (batch, number, json.dumps(address_evidence.KINDS)))
            with patch.object(address_evidence, "start_batch"):
                address_evidence.resume_queued(store)
            with store.db() as db:
                state = db.execute("SELECT status FROM address_evidence_batches WHERE id=?", (batch,)).fetchone()[0]
                item = db.execute("SELECT status,lease_owner FROM address_evidence_items WHERE batch_id=?",
                                  (batch,)).fetchone()
            self.assertEqual(state, "running")
            self.assertEqual(tuple(item), ("queued", None))

    def test_resume_keeps_newest_active_item_for_same_case(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                old = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,completed,created_at,updated_at)
                    VALUES (?,'succeeded',1,0,1,1)""", (owner["id"],)).lastrowid
                new = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,completed,created_at,updated_at)
                    VALUES (?,'needs_login',1,0,2,2)""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status,started_at)
                    VALUES (?,?,?,'running',1)""", (old, number, json.dumps(address_evidence.KINDS)))
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                    VALUES (?,?,?,'queued')""", (new, number, json.dumps(address_evidence.KINDS)))
            with patch.object(address_evidence, "start_batch"):
                address_evidence.resume_queued(store)
            with store.db() as db:
                old_batch = db.execute("SELECT * FROM address_evidence_batches WHERE id=?", (old,)).fetchone()
                old_item = db.execute("SELECT * FROM address_evidence_items WHERE batch_id=?", (old,)).fetchone()
                new_item = db.execute("SELECT * FROM address_evidence_items WHERE batch_id=?", (new,)).fetchone()
            self.assertEqual(old_batch["status"], "cancelled")
            self.assertEqual(old_batch["completed"], 1)
            self.assertEqual(old_item["status"], "cancelled")
            self.assertEqual(new_item["status"], "queued")

    def test_finalizer_closes_batch_without_active_items_but_keeps_cancelled(self):
        with temporary_directory() as directory:
            store, owner, number = self.make(directory)
            with store.db(write=True) as db:
                done = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,completed,created_at,updated_at)
                    VALUES (?,'running',1,1,1,1)""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                    VALUES (?,?,?,'needs_review')""", (done, number, json.dumps(address_evidence.KINDS)))
                cancelled = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,completed,created_at,updated_at)
                    VALUES (?,'cancelled',1,1,2,2)""", (owner["id"],)).lastrowid
                db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                    VALUES (?,?,?,'cancelled')""", (cancelled, number, json.dumps(address_evidence.KINDS)))
            address_evidence.finalize_completed_batches(store)
            with store.db() as db:
                states = {row["id"]: row["status"] for row in db.execute(
                    "SELECT id,status FROM address_evidence_batches WHERE id IN (?,?)", (done, cancelled))}
            self.assertEqual(states[done], "succeeded")
            self.assertEqual(states[cancelled], "cancelled")


class EvidenceContractTest(TestCase):
    def test_same_address_company_threshold_requires_review(self):
        capture = browser_evidence.Capture(
            "succeeded", None, {"result_count": 6}, "https://example.test", "100 MAIN ST")
        address_evidence._apply_company_threshold(capture)
        self.assertEqual(capture.status, "needs_review")
        self.assertEqual(capture.metadata["same_address_companies"], 6)
        self.assertIn("6 家", capture.reason)

    def test_three_street_samples_cover_pass_no_panorama_and_static_map(self):
        root = Path(__file__).resolve().parents[2] / "docs" / "address-evidence-samples"
        for name in ("street-boerum-brooklyn.png", "street-no-panorama-ventura.png",
                     "static-map-no-street.png"):
            path = root / name
            self.assertGreater(path.stat().st_size, 300_000)
            with Image.open(path) as image:
                self.assertGreaterEqual(image.width, 700)
                self.assertGreaterEqual(image.height, 300)

    def test_opencorporates_circuit_open_returns_failed_capture(self):
        class Page:
            async def wait_for_timeout(self, _value):
                pass

        async def failure(_page, reason):
            return browser_evidence.Capture("failed", None, {}, "", "", reason)
        with patch.object(browser_evidence._OC_GUARD, "before",
                          side_effect=CircuitOpen("冷却 30 秒")), \
                patch.object(browser_evidence, "_page_failure", new=failure):
            result = asyncio.run(browser_evidence.capture_opencorporates_company(
                Page(), {"value": "600 WILSHIRE BLVD"}))
        self.assertEqual(result.status, "failed")
        self.assertIn("冷却", result.reason)

    def test_worker_honours_configured_local_root(self):
        with patch.dict(os.environ, {"BOND_LOCAL_ROOT": ".local/worker-root-test"}):
            root = address_evidence_worker.root_for(True)
        self.assertEqual(root, (Path(__file__).resolve().parents[2] / ".local" / "worker-root-test").resolve())

    def test_opencorporates_zero_is_valid_and_count_is_parsed(self):
        self.assertEqual(browser_evidence.parse_result_count("No companies found"), 0)
        self.assertEqual(browser_evidence.parse_result_count("12 results"), 12)
        self.assertIsNone(browser_evidence.parse_result_count("Loading"))

    def test_smarty_payload_uses_structured_candidate_and_detects_mismatch(self):
        raw = json.dumps([{"analysis": {"dpv_match_code": "Y"}, "metadata": {"rdi": "Commercial"}}])
        candidate = browser_evidence.extract_smarty_payload("prefix " + raw)
        self.assertEqual(candidate["analysis"]["dpv_match_code"], "Y")
        self.assertFalse(browser_evidence.score_visible_text("DPV=Y RDI=Commercial", candidate))
        self.assertTrue(browser_evidence.score_visible_text("DPV=Y RDI=Residential", candidate))

    def test_map_match_accepts_google_base_street_without_suite(self):
        address = {
            "street": "600 WILSHIRE BLVD STE 100",
            "zipcode": "90017",
            "value": "600 WILSHIRE BLVD STE 100, LOS ANGELES, CA 90017",
        }
        body = "600 Wilshire Blvd\nLos Angeles, CA 90017"
        self.assertTrue(browser_evidence.map_body_matches(body, address))
        self.assertFalse(browser_evidence.map_body_matches(
            "601 Wilshire Blvd\nLos Angeles, CA 90017", address))

    def test_three_new_material_names_are_standard_and_lowercase(self):
        self.assertEqual(browser_evidence.smarty.VERSION, smarty.VERSION)
        self.assertEqual(Path("Smarty合并图.png").suffix, ".png")
        from backend.app.services import demo
        self.assertEqual(demo.attachment_name("SAMPLE LLC", "smarty_evidence", ".png"), "SAMPLE LLC——Smarty合并图.png")
        self.assertEqual(demo.attachment_name("SAMPLE LLC", "opencorporates_company", ".png"),
                         "SAMPLE LLC——OpenCorporates公司.png")
        self.assertEqual(demo.attachment_name("SAMPLE LLC", "opencorporates_officer", ".png"),
                         "SAMPLE LLC——OpenCorporates人员.png")
        self.assertEqual(demo.attachment_name("SAMPLE LLC", "subject_verification", ".png"),
                         "SAMPLE LLC——主体核验.png")

    def test_smarty_composite_has_full_checks_and_failure_reason(self):
        address = {"street": "100 SAMPLE ST", "city": "SAMPLE CITY", "state": "CA", "zipcode": "90000",
                   "value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        candidate = {
            "delivery_line_1": "100 SAMPLE ST", "last_line": "SAMPLE CITY, CA 90000",
            "components": {"city_name": "SAMPLE CITY", "state_abbreviation": "CA", "zipcode": "90000"},
            "analysis": {"dpv_match_code": "Y", "active": "Y", "dpv_vacant": "N",
                         "dpv_footnotes": "A", "dpv_cmra": "Y"},
            "metadata": {"rdi": "Residential", "record_type": "S", "precision": "ROOFTOP"},
        }
        decision = smarty.decide(candidate, address)
        output = browser_evidence.compose_smarty(
            address["value"], decision, rdi_screenshot=png("white"))
        with Image.open(BytesIO(output)) as image:
            self.assertEqual(image.width, 1440)
            self.assertGreater(image.height, 420)
            self.assertIn((197, 59, 53), set(image.getdata()))
        commercial = {**candidate, "analysis": {**candidate["analysis"], "dpv_cmra": "N"},
                      "metadata": {**candidate["metadata"], "rdi": "Commercial"}}
        green = smarty.decide(commercial, address)
        self.assertEqual(green["status"], "valid_commercial")
        green_output = browser_evidence.compose_smarty(address["value"], green)
        with Image.open(BytesIO(green_output)) as image:
            self.assertIn((33, 135, 57), set(image.getdata()))
            self.assertGreater(image.height, 420)
        noncommercial = {**commercial, "metadata": {
            **commercial["metadata"], "rdi": "Residential"}}
        self.assertEqual(smarty.decide(noncommercial, address)["status"], "valid_noncommercial")
