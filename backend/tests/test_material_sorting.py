"""复用既有独立受理样例，验证新分拣的归属、版本、证据和实际输出。"""
from pathlib import Path
from backend.tests.tempdir import temporary_directory
from unittest import TestCase
import json

from backend.app.storage.local_case_store import ApiError, Store
from backend.app.storage.sorting_store import SortingStore, export_day
from backend.app.workbench import MIXED


class MaterialSortingTest(TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cases = Store(self.root / "store")
        self.cases.add_account("owner", "synthetic-pass")
        self.cases.add_account("other", "synthetic-pass", "admin")
        self.user, _ = self.cases.login("owner", "synthetic-pass")
        self.other, _ = self.cases.login("other", "synthetic-pass")
        self.store = SortingStore(self.cases, lambda: self.fail("TXT should use its text directly"))
        self.addCleanup(self.store.worker.shutdown)

    def batch(self, files):
        batch = self.store.create([{"path": path, "size": len(data)} for path, data in files.items()], self.user)
        for item in batch["documents"]:
            if item["status"] == "waiting":
                self.store.accept(batch["id"], item["id"], self.user, files[item["path"]])
        self.store.start(batch["id"], self.user)
        self.store.worker.submit(lambda: None).result(timeout=15)
        return self.store.read(batch["id"], self.user["id"])

    def mixed(self):
        return self.batch({path: "\n".join(rows).encode() for path, rows in MIXED.items()} | {
            "hidden/.DS_Store": b"hidden", "junk.bin": b"binary",
            "second-copy.txt": "\n".join(MIXED["EIN-notice.txt"]).encode(),
            "unreadable.pdf": b"%PDF-synthetic-invalid",
        })

    def test_batch_reconciles_conflict_identity_duplicates_and_failures(self):
        record = self.mixed()
        result = self.store.public(record)
        counts = result["counts"]
        self.assertEqual(result["status"], "ready")
        self.assertEqual(counts["total"], sum(value for key, value in counts.items() if key != "total"))
        self.assertEqual((counts["suggested"], counts["excluded"], counts["failed"]), (5, 3, 1))
        self.assertEqual(result["scanned"], counts["total"] - counts["excluded"])
        by_name = {doc["path"]: doc for doc in result["documents"]}
        self.assertEqual(by_name["Current-driver-license.txt"]["association"]["basis"], "located_person_relationship")
        self.assertEqual(by_name["Conflicting-articles.txt"]["reason"], "company_identifier_conflict")
        self.assertIsNone(by_name["Conflicting-EIN-first.txt"]["group"])
        self.assertEqual(by_name["unreadable.pdf"]["status"], "failed")
        self.assertEqual(by_name["second-copy.txt"]["reason"], "duplicate_material")
        ledger = self.store.reconciliation(record)
        self.assertEqual(len(ledger["documents"]), counts["total"])
        self.assertNotIn("value", ledger["documents"][0]["evidence"]["company"][0])
        self.assertEqual(len(self.store.list(self.other)), 1)
        with self.assertRaises(ApiError) as denied:
            self.store.read(record["id"], self.other["id"])
        self.assertEqual(denied.exception.status, 404)

    def test_review_and_export_enforce_version_evidence_and_unique_destination(self):
        record = self.mixed()
        batch_id = record["id"]
        items = {doc["path"]: doc for doc in record["documents"]}
        groups = {group["name"]: group["id"] for group in self.store.public(record)["groups"]}
        group = groups["EXAMPLE COAST LLC"]
        doc, proof = items["Current-driver-license.txt"], items["Articles-of-organization.txt"]
        request = {"group": group, "version": 1}
        old = self.store.plan(record, request)
        decision = {"version": 1, "group": group, "document": doc["id"], "decision": "assign", "position": 3,
                    "proof_document": proof["id"], "proof_position": 6, "reason": "已核对证件和章程的组织人"}
        wrong = {**decision, "proof_position": 99}
        with self.assertRaises(ApiError):
            self.store.review(batch_id, self.user, wrong)
        reviewed = self.store.review(batch_id, self.user, decision)
        self.assertEqual(reviewed["counts"]["confirmed"], 1)
        with self.assertRaises(ApiError) as stale:
            self.store.export(batch_id, self.user, {**request, "revision": old["revision"], "confirmed": True})
        self.assertEqual(stale.exception.status, 409)
        request["version"] = reviewed["version"]
        record = self.store.read(batch_id)
        plan = self.store.plan(record, request)
        self.assertEqual(len(plan["included"]), 3)
        self.assertEqual(plan["folder"].split("EXAMPLE COAST LLC")[0], export_day() + "01")
        self.assertTrue(all(item["file"].startswith("EXAMPLE COAST LLC——") for item in plan["included"]))
        self.assertTrue(any(item["path"] == "Expired-passport.txt" for item in plan["pending"]))
        export = {**request, "revision": plan["revision"], "confirmed": True}
        done = self.store.export(batch_id, self.user, export)
        self.assertEqual(self.store.export(batch_id, self.user, export), done)
        destination = self.store.root / "exports" / batch_id / plan["folder"]
        manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual({item["id"] for item in manifest["documents"]}, {item["id"] for item in plan["included"]})
        self.assertEqual(len([item for item in destination.iterdir() if item.is_file()]), 4)
        self.assertFalse((destination / "documents").exists())
        self.assertTrue(all("path" not in item for item in manifest["pending"] + manifest["excluded"]))
        self.assertTrue(self.store.source(batch_id, doc).exists())
        self.assertEqual(manifest["documents"][-1]["review"]["proof_document"], proof["id"])
        self.assertEqual(len(self.store.read(batch_id)["review_history"]), 1)
        with self.assertRaises(ApiError):
            self.store.review(batch_id, self.user, {**decision, "version": done["version"], "group": groups["NORTH RIDGE LLC"]})
        with self.assertRaises(ApiError) as duplicate:
            self.store.plan(self.store.read(batch_id), {**request, "version": done["version"], "group": group})
        self.assertEqual(duplicate.exception.status, 409)

    def test_located_registration_requires_ein_name_and_blocks_modified_original(self):
        lines = ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                 "ENTITY NAME: EXAMPLE COAST LLC", "ENTITY NUMBER: C1234567"]
        record = self.batch({"registration.txt": "\n".join(lines).encode()})
        group = self.store.public(record)["groups"][0]
        self.assertEqual(group["basis"], "located_registration")
        self.assertEqual(group["ein_name_status"], "missing")
        with self.assertRaises(ApiError) as missing:
            self.store.plan(record, {"group": group["id"], "version": 1})
        self.assertEqual(missing.exception.status, 409)
        self.assertIn("EIN", str(missing.exception))

        lines = list(MIXED["EIN-notice.txt"])
        record = self.batch({"EIN-notice.txt": "\n".join(lines).encode()})
        group = self.store.public(record)["groups"][0]
        self.assertEqual(group["ein_name_status"], "ok")
        request = {"group": group["id"], "version": 1}
        plan = self.store.plan(record, request)
        self.assertEqual(plan["folder"], export_day() + "01EXAMPLE COAST LLC")
        self.store.source(record["id"], record["documents"][0]).write_bytes(b"changed")
        with self.assertRaises(ApiError) as changed:
            self.store.export(record["id"], self.user, {**request, "confirmed": True, "revision": plan["revision"]})
        self.assertEqual(changed.exception.status, 409)
        self.assertFalse((self.store.root / "exports" / record["id"] / plan["folder"]).exists())

    def test_one_original_that_mentions_two_companies_is_held(self):
        joint = "\n".join(MIXED["Articles-of-organization.txt"] + MIXED["Second-articles.txt"]).encode()
        record = self.batch({"joint.txt": joint})
        item = self.store.public(record)["documents"][0]
        self.assertEqual(item["status"], "pending")
        self.assertEqual(item["reason"], "multiple_companies")
        self.assertIsNone(item["group"])

    def test_rescan_retains_original_version_and_checks_owner(self):
        record = self.mixed()
        self.cases.add_account("outsider", "synthetic-pass")
        outsider, _ = self.cases.login("outsider", "synthetic-pass")
        with self.assertRaises(ApiError) as denied:
            self.store.rescan(record["id"], outsider, "local")
        self.assertEqual(denied.exception.status, 404)
        with self.assertRaises(ApiError):
            self.store.rescan(record["id"], self.user, "approved")
        clone = self.store.rescan(record["id"], self.user, "local")
        self.store.worker.submit(lambda: None).result(timeout=15)
        rerun = self.store.read(clone["id"], self.user["id"])
        self.assertEqual(rerun["baseline"], record["id"])
        self.assertEqual(rerun["counts"], record["counts"])
        self.assertEqual(rerun["vision"]["external_calls"], 0)
        self.assertEqual(self.store.read(record["id"]), record)

    def test_directory_delivery_needs_write_receipt_and_rechecks_version(self):
        record = self.batch({f"2026110901Fixture/{path}": "\n".join(rows).encode()
                             for path, rows in MIXED.items()})
        batch_id = record["id"]
        group = next(key for key, value in record["groups"].items() if value["ready"])
        body = {"version": record["version"], "group": group}
        first = self.store.delivery.start(batch_id, self.user, body)
        self.assertEqual(first["folder"], export_day() + "01EXAMPLE COAST LLC")
        self.assertEqual(first["manifest"]["folder"], first["folder"])
        self.store.delivery.cancel(batch_id, self.user, {"token": first["token"]})
        self.assertFalse(self.store.read(batch_id)["exports"])
        second = self.store.delivery.start(batch_id, self.user, body)
        self.assertEqual(second["folder"], first["folder"])
        with self.assertRaises(ApiError):
            self.store.delivery.complete(batch_id, self.other, {"token": second["token"], "saved": True})
        one = second["manifest"]["documents"][0]
        self.assertTrue(self.store.delivery.file(batch_id, self.user, second["token"], one["id"]).is_file())
        self.assertFalse(self.store.read(batch_id)["exports"])
        save = {"token": second["token"], "saved": True}
        self.store.delivery.complete(batch_id, self.user, save)
        self.assertEqual(self.store.read(batch_id)["exports"][group]["receipt"]["folder"], second["folder"])
        self.store.delivery.complete(batch_id, self.user, save)
        with self.assertRaises(ApiError):
            self.store.delivery.start(batch_id, self.user, body)

    def test_export_sequence_advences_across_batches_within_day(self):
        # 当日序号跨批次全局递增：第一家公司完成导出占 01，当天新批次取 02。
        files = {f"2026110901Fixture/{path}": "\n".join(rows).encode() for path, rows in MIXED.items()}
        first = self.batch(files)
        group = next(key for key, value in first["groups"].items() if value["ready"])
        plan = self.store.plan(first, {"version": first["version"], "group": group})
        self.assertTrue(plan["folder"].startswith(export_day() + "01"))
        self.store.export(first["id"], self.user,
                          {"group": group, "version": first["version"],
                           "revision": plan["revision"], "confirmed": True})
        receipt = self.store.read(first["id"])["exports"][group]["receipt"]
        self.assertEqual(receipt["exported_on"], export_day())
        self.assertTrue(receipt["folder"].startswith(export_day() + "01"))
        second = self.batch(files)
        other = next(key for key, value in second["groups"].items() if value["ready"])
        plan2 = self.store.plan(second, {"version": second["version"], "group": other})
        self.assertTrue(plan2["folder"].startswith(export_day() + "02"))


ARTICLES = ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
            "ENTITY NAME: EXAMPLE COAST LLC", "ENTITY NUMBER: C1234567",
            "MEMBER NAME", "ALEX SAMPLE", "123 MAIN ST"]
EIN = ["INTERNAL REVENUE SERVICE", "EMPLOYER IDENTIFICATION NUMBER", "00-0000001",
       "EXAMPLE COAST LLC", "100 MAIN ST", "SPRINGFIELD CA 90001"]
NOTE = ["联系方式", "FirstName: Alex", "LastName: Sample", "SSN: 123-45-6789", "DOB: 01/02/1980",
        "Email: alex@example.com", "Phone: 5551234567"]
REPORT = ["TRANSUNION CREDIT REPORT", "ALEX SAMPLE", "SOCIAL SECURITY 123-45-6789",
          "DATE OF BIRTH 01/02/1980", "CREDIT ACCOUNT", "ACCOUNT HISTORY"]


class SortingAttributionTest(TestCase):
    setUp = MaterialSortingTest.setUp
    batch = MaterialSortingTest.batch

    def test_contact_note_and_credit_report_follow_unique_member_relation(self):
        record = self.batch({"articles.txt": "\n".join(ARTICLES).encode(),
                             "ein.txt": "\n".join(EIN).encode(),
                             "note.txt": "\n".join(NOTE).encode(),
                             "note2.txt": "\n".join(NOTE + ["Phone: 5559999999"]).encode(),
                             "report.txt": "\n".join(REPORT).encode()})
        items = {doc["path"]: doc for doc in self.store.public(record)["documents"]}
        group_id = next(iter(record["groups"]))
        self.assertEqual(items["note.txt"]["kind"], "contact_note")
        self.assertEqual(items["report.txt"]["kind"], "credit_report")
        for path in ("note.txt", "note2.txt", "report.txt"):
            self.assertEqual(items[path]["status"], "suggested")
            self.assertEqual(items[path]["group"], group_id)
            self.assertEqual(items[path]["association"]["basis"], "located_person_record_relationship")
        self.assertEqual(items["note.txt"]["person"]["value"], "Alex Sample")
        plan = self.store.plan(record, {"group": group_id, "version": 1})
        files = {item["file"] for item in plan["included"]}
        self.assertIn("EXAMPLE COAST LLC——联系方式.txt", files)
        self.assertIn("EXAMPLE COAST LLC——联系方式2.txt", files)
        self.assertIn("EXAMPLE COAST LLC——法人信誉报告.txt", files)

    def test_passport_uses_mrz_holder_and_reads_compact_dates(self):
        passport = ["UNITED STATES OF AMERICA", "PASSPORT",
                    "P<USASAMPLE<<ALEX<<<<<<<<<<<<<<<<<<<<<<<<<<<<<",
                    "DATE OF ISSUE 07JUL2018", "DATE OF EXPIRATION 06JUL2028"]
        record = self.batch({"articles.txt": "\n".join(ARTICLES).encode(),
                             "ein.txt": "\n".join(EIN).encode(),
                             "passport.txt": "\n".join(passport).encode()})
        item = {doc["path"]: doc for doc in self.store.public(record)["documents"]}["passport.txt"]
        self.assertEqual(item["kind"], "passport")
        self.assertEqual(item["fields"]["holder"]["value"], "ALEX SAMPLE")
        self.assertEqual(item["fields"]["issue"]["value"], "2018-07-07")
        self.assertEqual(item["fields"]["expiry"]["value"], "2028-07-06")
        self.assertEqual(item["association"]["basis"], "located_person_relationship")
        self.assertEqual(item["date_blocks"], [])
        group = item["group"]
        plan = self.store.plan(record, {"group": group, "version": 1})
        self.assertIn("EXAMPLE COAST LLC——法人护照.txt", {row["file"] for row in plan["included"]})

    def test_ein_address_block_joins_wrapped_company_name(self):
        ein = ["INTERNAL REVENUE SERVICE", "EMPLOYER IDENTIFICATION NUMBER", "00-0000002",
               "NORTH RIDGE", "PHARMACEUTICAL SERVICES LLC", "100 MAIN ST", "SPRINGFIELD CA 90001"]
        articles = ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                    "ENTITY NAME: NORTH RIDGE PHARMACEUTICAL SERVICES LLC", "ENTITY NUMBER: C7654321"]
        record = self.batch({"ein.txt": "\n".join(ein).encode(), "articles.txt": "\n".join(articles).encode()})
        group = self.store.public(record)["groups"][0]
        self.assertEqual(group["name"], "NORTH RIDGE PHARMACEUTICAL SERVICES LLC")
        self.assertEqual(group["ein_name"], "NORTH RIDGE PHARMACEUTICAL SERVICES LLC")
        self.assertEqual(group["ein_name_status"], "ok")
        self.assertTrue(group["ein_evidence"][0]["location"])
        plan = self.store.plan(record, {"group": group["id"], "version": 1})
        self.assertEqual(plan["folder"], export_day() + "01NORTH RIDGE PHARMACEUTICAL SERVICES LLC")
        self.assertIn("NORTH RIDGE PHARMACEUTICAL SERVICES LLC——公司章程.txt",
                      {row["file"] for row in plan["included"]})

    def test_existing_outer_directory_is_not_overwritten(self):
        record = self.batch({"articles.txt": "\n".join(ARTICLES).encode(), "ein.txt": "\n".join(EIN).encode()})
        group = self.store.public(record)["groups"][0]
        request = {"group": group["id"], "version": 1}
        plan = self.store.plan(record, request)
        target = self.store.root / "exports" / record["id"] / plan["folder"]
        target.mkdir(parents=True)
        (target / "keep.txt").write_text("existing", encoding="utf-8")
        with self.assertRaises(ApiError) as conflict:
            self.store.export(record["id"], self.user, {**request, "revision": plan["revision"], "confirmed": True})
        self.assertEqual(conflict.exception.status, 409)
        self.assertFalse(self.store.read(record["id"])["exports"])
        self.assertEqual((target / "keep.txt").read_text(encoding="utf-8"), "existing")

    def test_blocked_identity_is_attributed_but_not_exported(self):
        passport = ["UNITED STATES OF AMERICA", "PASSPORT",
                    "P<USASAMPLE<<ALEX<<<<<<<<<<<<<<<<<<<<<<<<<<<<<", "DATE OF ISSUE 07JUL2018"]
        record = self.batch({"articles.txt": "\n".join(ARTICLES).encode(),
                             "ein.txt": "\n".join(EIN).encode(),
                             "passport.txt": "\n".join(passport).encode()})
        item = {doc["path"]: doc for doc in self.store.public(record)["documents"]}["passport.txt"]
        self.assertEqual(item["status"], "suggested")
        self.assertTrue(item["date_blocks"])
        plan = self.store.plan(record, {"group": item["group"], "version": 1})
        self.assertTrue(any(row["id"] == item["id"] for row in plan["pending"]))
        self.assertNotIn("EXAMPLE COAST LLC——法人护照.txt", {row["file"] for row in plan["included"]})
