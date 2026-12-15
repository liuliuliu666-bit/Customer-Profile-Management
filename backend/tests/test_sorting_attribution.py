"""人员资料与护照归属：只验证批次序列化里的归属、类型和日期完整性。"""
import json
import shutil
from backend.tests.tempdir import mkdtemp
from pathlib import Path
from unittest import TestCase

from backend.app.storage.local_case_store import Store
from backend.app.storage.sorting_store import SortingStore

ARTICLES = ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
            "ENTITY NAME: EXAMPLE COAST LLC", "ENTITY NUMBER: C1234567",
            "MEMBER NAME", "ALEX SAMPLE", "123 MAIN ST"]
EIN = ["INTERNAL REVENUE SERVICE", "EMPLOYER IDENTIFICATION NUMBER", "00-0000001",
       "EXAMPLE COAST LLC", "100 MAIN ST", "SPRINGFIELD CA 90001"]
NOTE = ["联系方式", "FirstName: Alex", "LastName: Sample", "SSN: 123-45-6789", "DOB: 01/02/1980",
        "Email: alex@example.com", "Phone: 5551234567"]
REPORT = ["TRANSUNION CREDIT REPORT", "ALEX SAMPLE", "SOCIAL SECURITY 123-45-6789",
          "DATE OF BIRTH 01/02/1980", "CREDIT ACCOUNT", "ACCOUNT HISTORY"]
PASSPORT = ["UNITED STATES OF AMERICA", "PASSPORT",
            "P<USASAMPLE<<ALEX<<<<<<<<<<<<<<<<<<<<<<<<<<<<<",
            "DATE OF ISSUE 07JUL2018", "DATE OF EXPIRATION 06JUL2028"]


class SortingAttributionTest(TestCase):
    def setUp(self):
        self.root = mkdtemp("sorting-people-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.cases = Store(self.root / "store")
        self.cases.add_account("owner", "synthetic-pass")
        self.user, _ = self.cases.login("owner", "synthetic-pass")
        self.store = SortingStore(self.cases, None)
        self.addCleanup(self.store.worker.shutdown, wait=False, cancel_futures=True)

    def batch(self, files):
        created = self.store.create([{"path": path, "size": len(contents)} for path, contents in files.items()],
                                    self.user)
        for doc in created["documents"]:
            self.store.accept(created["id"], doc["id"], self.user, files[doc["path"]])
        self.store.start(created["id"], self.user)
        self.store.worker.submit(lambda: None).result(timeout=60)
        return self.store.public(self.store.read(created["id"], self.user["id"]))

    def test_contact_note_and_credit_report_follow_unique_member_relation(self):
        record = self.batch({"articles.txt": "\n".join(ARTICLES).encode(), "ein.txt": "\n".join(EIN).encode(),
                             "note.txt": "\n".join(NOTE).encode(), "report.txt": "\n".join(REPORT).encode()})
        items = {doc["path"]: doc for doc in record["documents"]}
        group = record["groups"][0]["id"]
        self.assertEqual(items["note.txt"]["kind"], "contact_note")
        self.assertEqual(items["report.txt"]["kind"], "credit_report")
        for path in ("note.txt", "report.txt"):
            self.assertEqual(items[path]["status"], "suggested")
            self.assertEqual(items[path]["group"], group)
            self.assertEqual(items[path]["association"]["basis"], "located_person_record_relationship")
        self.assertEqual(items["note.txt"]["person"]["value"], "Alex Sample")
        self.assertEqual(items["note.txt"]["candidates"], [])

    def test_passport_reads_mrz_holder_and_compact_dates(self):
        record = self.batch({"articles.txt": "\n".join(ARTICLES).encode(), "ein.txt": "\n".join(EIN).encode(),
                             "passport.txt": "\n".join(PASSPORT).encode()})
        item = {doc["path"]: doc for doc in record["documents"]}["passport.txt"]
        self.assertEqual(item["kind"], "passport")
        self.assertEqual(item["fields"]["holder"]["value"], "ALEX SAMPLE")
        self.assertEqual(item["fields"]["issue"]["value"], "2018-07-07")
        self.assertEqual(item["fields"]["expiry"]["value"], "2028-07-06")
        self.assertEqual(item["association"]["basis"], "located_person_relationship")
        self.assertEqual(item["date_blocks"], [])

    def test_missing_expiry_stays_blocked_after_attribution(self):
        passport = PASSPORT[:4]
        record = self.batch({"articles.txt": "\n".join(ARTICLES).encode(), "ein.txt": "\n".join(EIN).encode(),
                             "passport.txt": "\n".join(passport).encode()})
        item = {doc["path"]: doc for doc in record["documents"]}["passport.txt"]
        self.assertEqual(item["status"], "suggested")
        self.assertTrue(any("expiry" in block for block in item["date_blocks"]))
