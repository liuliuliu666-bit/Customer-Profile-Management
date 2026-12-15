"""房产资料电话、N/A 邮箱状态与 Kansas 旧 identity 地址映射。"""
from datetime import date
from unittest import TestCase

from backend.app.services import case_core_fields, demo, local_recognition


def rows_for(lines, *, page=1, left=.40, top=.40, step=.012):
    return [[text, page, (left, top + index * step, left + .25, top + index * step + .012)]
            for index, text in enumerate(lines)]


def extract_property(phone, *, name="AVERY SAMPLE", rent="$1,234 /MO"):
    docs = [{"id": 1, "role": "primary", "filename": "房产信息.txt", "path": "property.txt"}]
    texts = {1: {"rows": rows_for([name, phone, rent]), "pages": ["text"]}}
    return local_recognition.extract_case(docs, texts, today=date(2026, 11, 28))


class PropertyPhoneTest(TestCase):
    def test_second_line_only_is_accepted_as_contact_phone(self):
        fields, _, _ = extract_property("(202) 555-0147")
        found = {field["key"]: field for field in fields}
        self.assertEqual(found["contact.phone"]["value"], "2025550147")
        self.assertEqual(found["contact.phone"]["status"], "extracted")
        self.assertGreaterEqual(found["contact.phone"]["sources"][0]["confidence"], 88)
        self.assertEqual(found["contact.phone"]["sources"][0]["page"], 1)
        self.assertIsNotNone(found["contact.phone"]["sources"][0]["bbox"])
        self.assertEqual(found["officer.name"]["value"], "")

    def test_two_property_phones_conflict(self):
        docs = [{"id": 1, "role": "primary", "filename": "房产信息甲.txt", "path": "a.txt"},
                {"id": 2, "role": "primary", "filename": "房产信息乙.txt", "path": "b.txt"}]
        texts = {
            1: {"rows": rows_for(["AVERY ONE", "(202) 555-0147", "$100 /MO"]), "pages": ["text"]},
            2: {"rows": rows_for(["AVERY TWO", "(202) 555-0199", "$200 /MO"]), "pages": ["text"]},
        }
        fields, _, _ = local_recognition.extract_case(docs, texts, today=date(2026, 11, 28))
        phone = next(field for field in fields if field["key"] == "contact.phone")
        self.assertEqual(phone["value"], "")
        self.assertEqual(phone["status"], "multiple_candidates")


class MissingValueTest(TestCase):
    def test_explicit_email_absence_is_not_a_missing_warning(self):
        fields = local_recognition.field_rows()
        email = next(field for field in fields if field["key"] == "contact.email")
        email.update(status="not_present", reason=case_core_fields.REASONS["not_present"],
                     sources=[{"document_id": 1, "page": 1, "line": 2, "filename": "ny.pdf"}])
        checks = local_recognition.validate_fields(fields, [], {})
        self.assertFalse(any(check.get("field_key") == "contact.email" for check in checks))


class LegacyPersonAddressTest(TestCase):
    @staticmethod
    def extract(streets):
        docs, texts, identities = [], {}, []
        regions = {}
        for index, street in enumerate(streets, 1):
            lines = ["KANSAS", "DRIVER LICENSE", "3DOB01/24/1989",
                     "JORENZO JERRELL LEWIS", street, "KANSAS CITY.KS 66109-4562",
                     "4aISS04/07/2021", "4bEXP01/24/2027"]
            docs.append({"id": index, "role": "primary", "filename": f"ks-{index}.jpg", "path": f"{index}.jpg"})
            texts[index] = {"rows": rows_for(lines, left=.39, top=.37, step=.018), "pages": ["text"]}
            regions[index] = [demo.Region(text, page, tuple(location))
                              for text, page, location in texts[index]["rows"]]
            identities.append((docs[-1], "license", {"holder": ("JORENZO JERRELL LEWIS", [])},
                               {"state": "KS", "rule": "manual", "reason": "aamva_layout"}))
        classification = {index: ("license", {"holder": ("JORENZO JERRELL LEWIS", [])},
                                  {"state": "KS", "rule": "manual", "reason": "aamva_layout"})
                          for index in range(1, len(docs) + 1)}
        return case_core_fields.extract(docs, regions, classification, identities, date(2026, 11, 28),
                                        owner_ids=list(range(1, len(docs) + 1)))

    def test_legacy_kansas_address_maps_street_and_city_rows_only(self):
        accepted, _, _, _ = self.extract(["81607N 127TH ST"])
        item = accepted["person_address"][0]
        self.assertEqual(item[1], "81607 N 127TH ST, KANSAS CITY, KS 66109")
        self.assertEqual([row.text for row in item[2]], ["81607N 127TH ST", "KANSAS CITY.KS 66109-4562"])
        self.assertGreaterEqual(item[3], 88)

    def test_conflicting_identity_address_stays_below_threshold(self):
        accepted, blocked, _, _ = self.extract(["81607N 127TH ST", "1607 N ELM ST"])
        self.assertFalse(accepted["person_address"])
        self.assertGreaterEqual(len(blocked["person_address"]), 2)
        values = {item[1] for item in blocked["person_address"]}
        self.assertTrue(any(value.startswith("81607") for value in values))
        self.assertIn("1607 N ELM ST, KANSAS CITY, KS 66109", values)


class ContactHelperTest(TestCase):
    def test_ordinary_service_number_is_not_used_as_person_phone(self):
        rows = [demo.Region("Call us at 800-829-4933 if you need help", 1, 1)]
        self.assertEqual(list(case_core_fields.contacts(rows)), [])

    def test_ordinary_service_number_is_not_used_when_property_contractor_exists(self):
        rows = [demo.Region("(202) 555-0147", 1, 2)]
        self.assertEqual(list(case_core_fields.property_phone(rows)), [])
