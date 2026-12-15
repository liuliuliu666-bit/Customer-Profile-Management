import base64
import json
from backend.tests.tempdir import temporary_directory
import threading
import unittest
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.app.workbench import EXAMPLE, Store, make_server


class Workbench(unittest.TestCase):
    def setUp(self):
        self.folder = temporary_directory()
        self.store = Store(Path(self.folder.name), today=lambda: date(2026, 11, 25))
        self.server = make_server(self.store, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.store.worker.shutdown()
        self.folder.cleanup()

    def request(self, path, body=None, expected=200, *, send_origin=True, method=None):
        request = Request(self.url + path, method=method)
        if body is not None:
            request.data = json.dumps(body).encode()
            request.add_header("Content-Type", "application/json")
            if send_origin:
                request.add_header("Origin", self.url)
        try:
            with urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, expected)
                return json.load(response) if response.headers.get_content_type() == "application/json" else response.read()
        except HTTPError as exc:
            with exc:
                self.assertEqual(exc.code, expected)
                return json.load(exc)

    def await_scan(self):
        self.store.worker.submit(lambda: None).result(timeout=35)

    def test_full_case_persists_and_blocks_abnormal_identity(self):
        self.assertIn(b'id="workspace"', self.request("/"))
        batch = self.request("/api/batches", {"mode": "example"}, 202)
        self.await_scan()
        route = "/api/batches/" + batch["id"]
        batch = self.request(route)
        self.assertEqual((batch["count"], batch["pending"], len(batch["groups"])), (4, 2, 1))
        self.assertNotIn("EXAMPLE COAST LLC", json.dumps(batch))
        license_doc = next(doc for doc in batch["documents"] if doc["kind"] == "license")
        passport_doc = next(doc for doc in batch["documents"] if doc["kind"] == "passport")
        self.assertIn("expired", passport_doc["blocks"])
        found = self.request(route + "/document?id=" + license_doc["id"])
        self.assertEqual(found["fields"]["holder"]["value"], "ALEX SAMPLE")
        detail = self.request(route + "/crop?id=" + license_doc["id"] + "&field=issue")
        self.assertEqual(detail["line"], 5)
        original = self.request(route + "/original?id=" + license_doc["id"])
        self.assertEqual(original["lines"][1], [2, "DRIVER LICENSE"])
        group = batch["groups"][0]["id"]
        archive = {"group": group, "case_type": "client", "confirmed": True}
        preview = self.request(route + "/plan?id=" + group + "&type=client")
        self.assertEqual(len(preview["included"]), 2)
        self.assertEqual(len(preview["excluded"]), 2)
        self.assertEqual(self.request(route + "/archive", archive, 400)["error"], "preview_required")
        review = {"document": passport_doc["id"], "decision": "assign", "group": group, "reason": "Synthetic verification"}
        self.assertEqual(self.request(route + "/review", review, 400)["error"], "assignment_blocked")
        self.request(route + "/review", {**review, "decision": "exclude"})
        self.assertEqual(self.request(route + "/review", {**review, "document": license_doc["id"]}, 400)["error"],
                         "proof_required")
        self.request(route + "/review", {**review, "document": license_doc["id"],
                                         "proof_document": batch["groups"][0]["documents"][0], "proof_location": 6})
        self.assertEqual(self.request(route + "/archive", {**archive, "revision": preview["revision"]}, 400)["error"],
                         "preview_required")
        revision = self.request(route + "/plan?id=" + group + "&type=client")["revision"]
        archive["revision"] = revision
        result = self.request(route + "/smarty", {"scenario": "mixed"})
        self.assertEqual(result["smarty"]["decision"], "fail")
        self.assertTrue(result["smarty"]["simulated"])
        self.assertEqual(self.request(route + "/archive", archive)["archived"], 1)
        self.assertEqual(self.request(route + "/archive", archive)["archived"], 1)
        result = self.request(route + "/group?id=" + group)
        archive_dir = Path(result["output_path"])
        self.assertEqual(archive_dir.name, "K910002")
        self.assertEqual(len(list((archive_dir / "documents").iterdir())), 3)
        manifest = json.loads((archive_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual({entry["id"] for entry in manifest["documents"]},
                         {license_doc["id"], *batch["groups"][0]["documents"]})
        self.assertEqual(self.request(route + "/review", {**review, "document": license_doc["id"],
                                                           "decision": "reset"}, 400)["error"], "review_locked")
        restarted = Store(Path(self.folder.name))
        try:
            self.assertEqual(restarted.get(batch["id"])["exports"][group]["case_no"], "K910002")
        finally:
            restarted.worker.shutdown()

    def test_import_validation_and_loopback_origin(self):
        self.assertEqual(self.request("/api/batches", None, 403, send_origin=False, method="POST")["error"],
                         "invalid_origin")
        files = [{"path": "../outside.txt", "data": "QQ=="}]
        self.assertEqual(self.request("/api/batches", {"mode": "folder", "name": "1Example", "files": files}, 400)["error"],
                         "invalid_upload")
        text = base64.b64encode(b"ARTICLES OF ORGANIZATION\nEntity Name: EXAMPLE LLC").decode()
        created = self.request("/api/batches", {"mode": "folder", "name": "1Example",
                                               "files": [{"path": "nested/example.txt", "data": text}]}, 202)
        self.await_scan()
        self.assertEqual(self.request("/api/batches/" + created["id"])["count"], 1)

    def test_mixed_batch_routes_by_body_and_holds_ein_conflict(self):
        created = self.request("/api/batches", {"mode": "mixed"}, 202)
        self.await_scan()
        route = "/api/batches/" + created["id"]
        batch = self.request(route)
        self.assertEqual(batch["count"], 13)
        ready = [item for item in batch["groups"] if item["ready"]]
        self.assertEqual(len(ready), 2)
        conflict = next(item for item in batch["groups"] if item["basis"] == "ein_conflict")
        self.assertFalse(conflict["ready"])
        self.assertEqual(self.request(route + "/plan?id=" + conflict["id"] + "&type=client", expected=400)["error"],
                         "ein_conflict")
        nv = next(doc for doc in batch["documents"] if doc["routing"]["state"] == "NV")
        self.assertEqual(nv["routing"]["rule"], "manual")
        # 非加州登记仍保留机关州别与正文主体；版式未验证只阻止自动归档。
        self.assertEqual(list(nv["fields"]), ["jurisdiction", "company"])
        self.assertEqual(sum("term_exceeded" in doc["blocks"] for doc in batch["documents"]), 2)
        self.assertTrue(any({"issue_unreadable", "expiry_unreadable"}.issubset(doc["blocks"]) for doc in batch["documents"]))
        first, second = ready
        plan = self.request(route + "/plan?id=" + first["id"] + "&type=client&sequence=920101")
        self.assertEqual(len(plan["included"]), 2)
        excluded = {item["id"]: item["reasons"] for item in plan["excluded"]}
        self.assertTrue(all("different_group" in excluded[item] for item in second["documents"]))
        self.assertTrue(all("ein_conflict" in excluded[item] for item in conflict["candidates"]))
        self.assertIn("state_unsupported", excluded[nv["id"]])
        self.assertEqual(self.request(route + "/archive", {"group": first["id"], "case_type": "client",
                         "sequence": "920101", "confirmed": True, "revision": plan["revision"]})["archived"], 1)
        self.assertEqual(self.request(route + "/plan?id=" + second["id"] + "&type=client&sequence=920101", expected=400)["error"],
                         "archive_conflict")
        other = self.request(route + "/plan?id=" + second["id"] + "&type=client&sequence=920102")
        self.assertEqual(self.request(route + "/archive", {"group": second["id"], "case_type": "client",
                         "sequence": "920102", "confirmed": True, "revision": other["revision"]})["archived"], 2)

    def test_smarty_persists_authorization_and_does_not_send_a_query(self):
        from datetime import datetime, timezone

        files = [{"path": path, "data": base64.b64encode("\n".join(lines).encode()).decode()}
                 for path, lines in EXAMPLE.items()]
        created = self.request("/api/batches", {"mode": "folder", "name": "1Example", "files": files}, 202)
        self.await_scan()
        route = "/api/batches/" + created["id"]
        group = self.request(route)["groups"][0]["id"]
        self.assertEqual(self.request(route + "/smartyopen", {"group": group, "approved": False}, 400)["error"],
                         "smarty_approval_required")
        self.assertEqual(self.request(route + "/smartyopen", {"group": group, "approved": True}, 400)["error"],
                         "smarty_approval_required")
        chosen = self.request(route + "/smartyaddress?id=" + group)
        link = self.request(route + "/smartyopen", {"group": group, "approved": True, "revision": chosen["revision"]})
        self.assertIn("https://www.smarty.com/products/single-address?", link["url"])
        self.assertIsNone(self.request(route)["smarty"])
        response = {"analysis": {"dpv_match_code": "Y"}, "metadata": {"rdi": "Commercial"},
                    "components": {"city_name": "EXAMPLE CITY", "state_abbreviation": "CA", "zipcode": "00000"},
                    "delivery_line_1": "100 EXAMPLE ST", "last_line": "EXAMPLE CITY CA 00000"}
        recorded = self.request(route + "/smartyresult", {"request": link["request"], "queried": True,
                                "query_time": datetime.now(timezone.utc).isoformat(), "response": response})
        self.assertEqual(recorded["smarty"]["decision"], "pass")
        self.assertNotIn("provider_evidence", recorded["smarty"])
        self.assertFalse(self.request(route + "/receipt")["simulated"])
