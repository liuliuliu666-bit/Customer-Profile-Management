"""公司主体只读诊断与缓存影子回放测试。"""
from pathlib import Path
from datetime import date
import json
import sqlite3
from unittest import TestCase

from backend.app.services import company_diagnostics
from backend.tests.tempdir import temporary_directory
import scripts.diagnose_company_candidates as replay


def boxes(lines):
    return [[text, 1, (.05, round(.02 + index * .04, 3), .9, round(.05 + index * .04, 3))]
            for index, text in enumerate(lines)]


class CompanyDiagnosticsTest(TestCase):
    def test_failure_detection_and_candidate_summary(self):
        failed = {"key": "company.name", "value": "", "status": "conflict",
                  "sources": [{"document_id": 1, "page": 1}]}
        self.assertTrue(company_diagnostics.is_candidate_failure(failed))
        self.assertFalse(company_diagnostics.is_candidate_failure(
            {"key": "company.name", "value": "ALPHA LLC", "status": "extracted"}))
        diagnosis = company_diagnostics.diagnose_case(
            "C1",
            {"fields": [failed]},
            [{
                "key": "company.name", "value": "ALPHA LLC", "status": "extracted",
                "conflict_scope": "document",
                "conflict_reasons": [{"code": "document_subject_conflict", "scope": "document",
                                      "message": "单文件歧义", "document_id": 2}],
                "candidate_groups": [{
                    "value": "ALPHA LLC", "normalized_value": "ALPHA LLC", "status": "suggested",
                    "rejected": False, "sources": [{"document_id": 1, "page": 1, "bbox": [.1, .2, .4, .3]}],
                    "variants": [{"value": "ALPHA L.L.C.", "normalized_value": "ALPHA LLC",
                                  "variant_kind": "format_variant", "sources": []}],
                }],
            }],
            {},
        )
        self.assertTrue(diagnosis["auto_recovered"])
        self.assertEqual(diagnosis["conflict_documents"], [2])
        self.assertIn("document_subject_conflict", diagnosis["causes"])
        self.assertIn("format_variant_merged", diagnosis["causes"])
        self.assertEqual(diagnosis["candidate_groups"][0]["variants"][0]["variant_kind"], "format_variant")
        summary = company_diagnostics.summarize([diagnosis])
        self.assertEqual((summary["stored_candidate_failures"], summary["auto_recovered_cases"]), (1, 1))

    def test_read_only_cached_replay_does_not_modify_database(self):
        with temporary_directory() as directory:
            db = Path(directory) / "cases.sqlite3"
            conn = sqlite3.connect(db)
            conn.executescript("""
                CREATE TABLE cases(case_no TEXT, result TEXT, edits TEXT);
                CREATE TABLE documents(id INTEGER, case_no TEXT, filename TEXT, path TEXT, mime TEXT,
                                       size INTEGER, role TEXT, digest TEXT, cached TEXT);
                CREATE TABLE case_material_types(document_id INTEGER, kind TEXT);
            """)
            stored = {"fields": [{
                "key": "company.name", "value": "", "status": "conflict", "reason": "候选硬失败",
                "sources": [{"document_id": 1, "page": 1}],
            }]}
            rows1 = boxes(["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                           "ENTITY NAME: ALPHA HOLDINGS LLC", "ENTITY NO: B2026471323"])
            rows2 = boxes(["INTERNAL REVENUE SERVICE", "LEGAL NAME: ALPHA HOLDINGS LLC",
                           "LEGAL NAME: BETA HOLDINGS LLC", "EIN: 99-1234567"])
            conn.execute("INSERT INTO cases VALUES (?,?,?)",
                         ("C1", json.dumps(stored), json.dumps({"company.name": "ALPHA HOLDINGS LLC"})))
            conn.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?)",
                         (1, "C1", "articles.pdf", "articles.pdf", "application/pdf", 100, "primary", "a",
                          json.dumps({"rows": rows1})))
            conn.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?)",
                         (2, "C1", "ein.pdf", "ein.pdf", "application/pdf", 100, "primary", "b",
                          json.dumps({"rows": rows2})))
            conn.commit()
            before = db.read_bytes()
            ro = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
            ro.row_factory = sqlite3.Row
            try:
                row = ro.execute("SELECT case_no,result,edits FROM cases WHERE case_no='C1'").fetchone()
                diagnosis = replay.replay_case(ro, row, date(2026, 12, 19))
            finally:
                ro.close()
                conn.close()
            self.assertEqual(db.read_bytes(), before)
            self.assertTrue(diagnosis["auto_recovered"])
            self.assertTrue(diagnosis["manual_preserved"])
            self.assertEqual(diagnosis["replayed"]["value"], "ALPHA HOLDINGS LLC")
            self.assertEqual(diagnosis["conflict_scope"], "document")
            self.assertGreaterEqual(len(diagnosis["candidate_groups"]), 2)
