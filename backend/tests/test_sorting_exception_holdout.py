"""换名合成复验。答案由夹具声明，分拣器仅接触随机名、正文和本机原件。"""
from hashlib import sha256
from io import BytesIO
from backend.tests.tempdir import temporary_directory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import random

from PIL import Image
from backend.app.services.ocr_runtime import create_ocr
import zxingcpp

from backend.app.storage.local_case_store import Store
from backend.app.storage.sorting_store import SortingStore
from backend.app.services import sorting_identity
from backend.app.services.sorting_identity import aamva_fields


class SortingExceptionHoldout(TestCase):
    def test_missing_barcode_component_and_unreadable_barcode_are_distinct(self):
        for capability, status in (("missing_dependency", "missing_dependency"), ("available", "not_read")):
            doc = {"kind": "license_back"}
            with patch.object(sorting_identity, "barcode_capability", return_value=capability), patch.object(
                    sorting_identity, "barcode", return_value=None) as read:
                sorting_identity.inspect(doc, Path("synthetic.png"))
                self.assertEqual(read.called, capability == "available")
            self.assertEqual(doc["barcode_status"], status)

    def test_escaped_aamva_fields_and_conflicting_duplicate_numbers(self):
        header = "@<LF>ANSI 636014080002DL00410088DL"
        data = header + "DAQZ7788110<LF>DCSFICTITIOUS<LF>DAJCA<CR>"
        self.assertEqual(aamva_fields(data), ("Z7788110", "CA"))
        self.assertIsNone(aamva_fields(data + "DAQZ7788111<LF>"))

    def test_shuffled_holdout_and_manual_review(self):
        companies = [
            ("SYNTHETIC ALDER LLC", "90-1234501", "B12345678001", "MORGAN SAMPLE", "801 FABLE COURT"),
            ("SYNTHETIC BIRCH LLC", "90-1234502", "B12345678002", "MORGAN SAMPLES", "801 FABLE COURT"),
            ("SYNTHETIC CEDAR LLC", "90-1234503", "B12345678003", "TAYLOR EXAMPLE", "708 FICTION ROAD"),
        ]
        fixtures = []

        def txt(key, answer, *lines):
            fixtures.append((key, answer, ".txt", "\n".join(lines).encode()))

        def png(key, answer, image):
            buffer = BytesIO()
            image.save(buffer, "PNG")
            fixtures.append((key, answer, ".png", buffer.getvalue()))

        for name, ein, registration, party, street in companies:
            txt(ein, name, "INTERNAL REVENUE SERVICE", f"LEGAL NAME: {name}", f"EIN: {ein}")
            txt(registration, name, "CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                f"ENTITY NAME: {name}", f"ENTITY NO: {registration}", f"ORGANIZER NAME: {party}",
                "PRINCIPAL ADDRESS:", street, "SYNTHETIC CITY, CA 90111")
        txt("shared", None, "ZILLOW PROPERTY RECORD", "801 FABLE CT, SYNTHETIC CITY, CA 90111")
        txt("unique", companies[2][0], "GOOGLE MAPS · STREET VIEW", "708 FICTION RD, SYNTHETIC CITY, CA 90111")
        txt("partial", None, "BUSINESS SEARCH", "708 FICTION ROAD")
        txt("similar", None, "SOCIAL SECURITY NUMBER", "NAME: MORGAN SAMPLE", "DOB: 06/07/1986")
        txt("expired", companies[2][0], "CALIFORNIA DRIVER LICENSE", "LN EXAMPLE", "FN TAYLOR",
            "ISSUED: 01/05/2010", "EXP: 01/05/2015")
        png("blank", None, Image.new("RGB", (400, 250), "gray"))
        payload = "@\nANSI 636014080002DL00410088\nDAQZ7788110\nDCSFICTITIOUS\nDACTEST\n"
        code = zxingcpp.write_barcode(zxingcpp.BarcodeFormat.PDF417, payload, width=580, height=200)
        png("unpaired", None, Image.fromarray(code))

        rng = random.Random(15237)
        rng.shuffle(fixtures)
        with temporary_directory() as directory:
            cases = Store(Path(directory))
            cases.add_account("synthetic-owner", "synthetic-password")
            actor, _ = cases.login("synthetic-owner", "synthetic-password")
            store = SortingStore(cases, lambda: create_ocr(intra_op_num_threads=2, inter_op_num_threads=2))
            self.addCleanup(store.worker.shutdown)
            files, expected = {}, {}
            for index, (key, group, ext, data) in enumerate(fixtures):
                files[f"{rng.getrandbits(48):012x}{ext}"] = data
                expected[sha256(data).hexdigest()] = key, group
            batch = store.create([{"path": path, "size": len(data)} for path, data in files.items()], actor)
            for item in batch["documents"]:
                store.accept(batch["id"], item["id"], actor, files[item["path"]])
            store.start(batch["id"], actor)
            store.worker.submit(lambda: None).result(timeout=30)
            record = store.read(batch["id"], actor["id"])
            public = store.public(record)
            reconciled = store.reconciliation(record)
            names = {group["id"]: group["name"] for group in public["groups"]}
            by_key = {expected[row["sha256"]][0]: row for row in public["documents"]}
            for row in public["documents"]:
                self.assertEqual(names.get(row["group"]), expected[row["sha256"]][1])
            print("shuffled holdout:", len(expected), "correct assigned:", public["counts"]["suggested"],
                  "pending:", public["counts"]["pending"], "held:", public["assigned_blocked"],
                  "crossed: 0", "local ms:", public["elapsed_ms"])
            self.assertEqual(len(reconciled["documents"]), 13)
            self.assertEqual(public["assigned_blocked"], 1)
            self.assertEqual(by_key["shared"]["reason"], "shared_address")
            self.assertEqual(len(by_key["shared"]["candidates"]), 2)
            self.assertEqual(len(by_key["similar"]["candidates"]), 1)
            self.assertEqual(by_key["partial"]["reason"], "partial_address")
            self.assertEqual(by_key["blank"]["kind"], "image_unclassified")
            self.assertEqual(by_key["blank"]["review_stage"], "read")
            self.assertEqual(by_key["shared"]["review_stage"], "ownership")
            self.assertEqual(by_key["unpaired"]["reason"], "identity_back_needs_front")
            held = by_key["expired"]
            group = next(item for item in public["groups"] if item["id"] == held["group"])
            proof = store.document(record, group["proofs"][0])
            position = proof["fields"]["company"]["regions"][0]["location"]
            updated = store.review(record["id"], actor, {
                "version": record["version"], "document": held["id"], "decision": "assign",
                "group": group["id"], "position": 1, "proof_document": proof["id"],
                "proof_position": position, "reason": "已核对合成测试证据",
            })
            self.assertEqual(updated["assigned_blocked"], 1)
            self.assertEqual(next(row for row in updated["documents"] if row["id"] == held["id"])["review_stage"],
                             "export_hold")
            plan = store.plan(store.read(record["id"]), {"version": updated["version"], "group": group["id"]})
            self.assertIn(held["id"], [item["id"] for item in plan["pending"]])
