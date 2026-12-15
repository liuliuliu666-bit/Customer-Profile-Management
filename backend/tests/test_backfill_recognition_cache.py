"""缓存回填脚本的分类恢复、人工值保留和幂等测试。"""
from pathlib import Path
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from backend.app.storage.local_case_store import Store
from backend.tests.tempdir import temporary_directory
from scripts import backfill_recognition_cache as task


class CacheBackfillTest(TestCase):
    def setUp(self):
        self.temporary = temporary_directory()
        self.addCleanup(self.temporary.cleanup)
        self.store = Store(Path(self.temporary.name))
        self.store.add_account("owner", "synthetic")
        user, _ = self.store.login("owner", "synthetic")
        result = self.store.store_upload(user, [
            ("random-a.txt", b"CALIFORNIA SECRETARY OF STATE\nAPPLICATION NOTICE\n"
                              b"ENTITY NAME: EXAMPLE HOLDINGS LLC\n"),
        ], kind="client")
        self.case_no = result["case"]["case_no"]
        self.doc_id = result["documents"][0]["id"]
        with self.store.db(write=True) as db:
            db.execute("UPDATE jobs SET status='succeeded' WHERE case_no=?", (self.case_no,))
            cached = {"rows": [
                ["CALIFORNIA SECRETARY OF STATE", 1, 1],
                ["APPLICATION NOTICE", 1, 2],
                ["ENTITY NAME: EXAMPLE HOLDINGS LLC", 1, 3],
            ], "pages": ["text"]}
            db.execute("UPDATE documents SET cached=? WHERE id=?",
                       (task.json.dumps(cached), self.doc_id))
            db.execute("UPDATE cases SET result=? WHERE case_no=?", (
                task.json.dumps({
                    "fields": [{"key": "company.name", "value": "", "sources": [
                        {"document_id": self.doc_id, "filename": "random-a.txt", "page": 1, "line": 3}
                    ]}],
                    "checks": [],
                    "documents": {str(self.doc_id): {"doc_type": "statement"}},
                }), self.case_no,
            ))
            db.execute("UPDATE cases SET edits=? WHERE case_no=?", (
                task.json.dumps({"company.name": "HUMAN HOLDINGS LLC"}), self.case_no,
            ))
            db.execute("INSERT INTO case_material_types(document_id,kind) VALUES (?,?)",
                       (self.doc_id, "application_notice"))

    def connect(self):
        conn = sqlite3.connect(self.store.root / "cases.sqlite3")
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        return conn

    def test_plan_previews_and_apply_preserves_manual_value(self):
        conn = self.connect()
        plans = task.plan_backfill(conn, self.store.originals, task.date(2026, 11, 28))
        plan = next(item for item in plans if item["case_no"] == self.case_no)
        self.assertEqual(plan["new"]["documents"][str(self.doc_id)]["doc_type"],
                         "application_notice")
        self.assertEqual(plan["new"]["documents"][str(self.doc_id)]["reviewed_type"],
                         "application_notice")
        self.assertEqual(task.apply_plans(conn, [plan]), 1)
        reopened = self.store.detail(self.case_no, self.store.login("owner", "synthetic")[0])
        name = next(field for field in reopened["fields"] if field["key"] == "company.name")
        self.assertEqual((name["value"], name["status"]), ("HUMAN HOLDINGS LLC", "verified"))
        again = task.plan_backfill(conn, self.store.originals, task.date(2026, 11, 28))
        self.assertEqual(task.apply_plans(conn, again), 0)


    FRONT = ["CALIFORNIA DRIVER LICENSE", "DL D1234567", "DOB 03/04/1988", "ISS 03/04/2023",
             "EXP 03/04/2027", "FN AVERY", "LN SAMPLE"]
    BACK = ["RESTRICTIONS: NONE", "ENDORSEMENTS: NONE"]
    TODAY = task.date(2026, 11, 30)

    def add_case(self, conn, case_no, entries):
        docs = {}
        for name, lines in entries:
            rows = [[line, 1, index] for index, line in enumerate(lines, 1)]
            cursor = conn.execute(
                """INSERT INTO documents(case_no,filename,path,mime,size,role,digest,cached)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (case_no, name, name, "text/plain", 1, "primary", name,
                 task.json.dumps({"rows": rows, "pages": ["text"]})),
            )
            docs[str(cursor.lastrowid)] = {"doc_type": "license_back", "license_pair": True,
                                          "classification_origin": "cache_backfill_v1"}
        conn.execute("INSERT INTO cases(case_no,result,edits) VALUES (?,?,?)",
                     (case_no, task.json.dumps({"documents": docs}), "{}"))
        return list(docs)

    def plan(self, conn, case_no):
        row = conn.execute("SELECT * FROM cases WHERE case_no=?", (case_no,)).fetchone()
        return task.build_plan(conn, self.store.originals, row, self.TODAY)

    def test_single_front_and_late_double_case_do_not_depend_on_unrelated_cases(self):
        conn = self.connect()
        self.add_case(conn, "SINGLE", [("negative-back.txt", self.FRONT)])
        single = self.plan(conn, "SINGLE")
        self.assertEqual(list(task.type_map(single["new"]).values()), ["license"])
        self.assertIn("驾照背面", single["new_materials"]["missing"])
        for index in range(56):
            self.add_case(conn, f"PAIR{index:02}", [("front.txt", self.FRONT), ("back.txt", self.BACK)])
        pair = self.plan(conn, "PAIR55")
        self.assertEqual(list(task.type_map(pair["new"]).values()), ["license", "license_back"])
        self.assertIn("驾照背面待确认", pair["new_materials"]["review"])
        self.add_case(conn, "EARLIER", [("front.txt", self.FRONT), ("back.txt", self.BACK)])
        self.assertEqual(self.plan(conn, "PAIR55")["new"], pair["new"])
        self.assertEqual(self.plan(conn, "SINGLE")["new"], single["new"])

    def test_single_back_and_insufficient_evidence(self):
        conn = self.connect()
        self.add_case(conn, "BACK", [("front.txt", self.BACK)])
        self.add_case(conn, "UNKNOWN", [("front.jpg", [])])
        for case, kind in [("BACK", "license_back"), ("UNKNOWN", "identity_uncertain")]:
            plan = self.plan(conn, case)
            self.assertEqual(list(task.type_map(plan["new"]).values()), [kind])
            self.assertIn("法人证件待确认", plan["new_materials"]["review"])
        conn.commit()
        plans = task.plan_backfill(conn, self.store.originals, self.TODAY)
        self.assertGreater(task.apply_plans(conn, plans), 0)
        self.assertEqual(task.apply_plans(conn, task.plan_backfill(conn, self.store.originals, self.TODAY)), 0)

    def test_two_distinct_fronts_are_not_combined(self):
        conn = self.connect()
        second = [line.replace("D1234567", "D7654321") for line in self.FRONT]
        self.add_case(conn, "FRONTS", [("a.txt", self.FRONT), ("b.txt", second)])
        plan = self.plan(conn, "FRONTS")
        self.assertEqual(list(task.type_map(plan["new"]).values()), ["license", "license"])
        self.assertIn("驾照背面", plan["new_materials"]["missing"])
        self.assertIn("identity_conflict", {check["code"] for check in plan["new"]["checks"]})
        number = next(field for field in plan["new"]["fields"] if field["key"] == "person.id_number")
        self.assertFalse(number["value"])
        self.assertEqual(len({src["document_id"] for src in number["sources"]}), 2)

    def test_barcode_match_and_conflict_drive_detail_and_locatable_fields(self):
        conn = self.connect()
        ids = self.add_case(conn, "PAIR", [("a.txt", self.FRONT), ("b.jpg", [])])

        def original_barcode(number):
            region = task.local_recognition.demo.Region("", 1, (.1, .2, .8, .4))
            return number, region, "CA", {"id_number": number, "state": "CA", "first": "AVERY",
                                          "last": "SAMPLE", "dob": "1988-03-04"}

        identity = task.local_recognition.sorting_identity
        for number in ("D1234567", "D9999999"):
            with patch.object(identity, "barcode_capability", return_value="available"), patch.object(
                    identity, "barcode", return_value=original_barcode(number)):
                plan = self.plan(conn, "PAIR")
            accepted = number == "D1234567"
            self.assertEqual(bool(plan["new"]["documents"][ids[-1]].get("license_pair")), accepted)
            self.assertEqual("驾照背面待确认" in plan["new_materials"]["review"], not accepted)
            field = next(f for f in plan["new"]["fields"] if f["key"] == "person.id_number")
            self.assertEqual(field["value"], number if accepted else "")
            self.assertTrue(any(src["document_id"] == int(ids[-1]) and src["bbox"] == (.1, .2, .8, .4)
                                for src in field["sources"]))

    def test_cached_aamva_pairs_prior_mislabeled_back_and_locates_number(self):
        conn = self.connect()
        back = ["DAQD1234567", "DCSSAMPLE", "DACAVERY", "DBB03041988", "DAJCA"]
        ids = self.add_case(conn, "AAMVA", [("a.txt", self.FRONT), ("b.txt", back)])
        plan = self.plan(conn, "AAMVA")
        self.assertTrue(plan["new"]["documents"][ids[-1]]["license_pair"])
        number = next(field for field in plan["new"]["fields"] if field["key"] == "person.id_number")
        self.assertEqual(number["value"], "D1234567")
        self.assertTrue(any(src["document_id"] == int(ids[-1]) and src["line"] == 1
                            for src in number["sources"]))

    def test_manual_side_is_used_for_pairing_and_stale_apply_is_rejected(self):
        conn = self.connect()
        _, doc_id = self.add_case(conn, "OVERRIDE", [("a.txt", self.FRONT), ("b.txt", self.BACK)])
        plan = self.plan(conn, "OVERRIDE")
        conn.execute("INSERT INTO case_material_types(document_id,kind) VALUES (?,?)",
                     (doc_id, "license"))
        conn.commit()
        with self.assertRaises(RuntimeError):
            task.apply_plans(conn, [plan])
        reviewed = self.plan(conn, "OVERRIDE")
        self.assertEqual(reviewed["new"]["documents"][doc_id]["doc_type"], "license")
        self.assertIn("驾照背面", reviewed["new_materials"]["missing"])

    def test_sourceless_old_id_type_keeps_document_history(self):
        conn = self.connect()
        ids = self.add_case(conn, "TYPE", [("back.txt", self.BACK)])
        result = task.load_json(conn.execute(
            "SELECT result FROM cases WHERE case_no='TYPE'"
        ).fetchone()[0], {})
        result["fields"] = [{"key": "officer.id_type", "value": "驾照", "status": "extracted",
                             "sources": []}]
        conn.execute("UPDATE cases SET result=? WHERE case_no='TYPE'", (task.json.dumps(result),))
        conn.commit()
        plan = self.plan(conn, "TYPE")
        field = next(item for item in plan["new"]["fields"] if item["key"] == "officer.id_type")
        self.assertFalse(field["value"])
        self.assertEqual(field["prior_evidence"][0]["sources"][0]["document_id"], int(ids[0]))
