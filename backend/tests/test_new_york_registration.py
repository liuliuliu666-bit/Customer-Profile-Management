"""New York Filing Receipt 主体、DOS ID、初始提交日期与孤证处理。"""
from unittest import TestCase

from backend.app.services import demo, intake_rules, local_recognition


def boxes(lines):
    return [[text, 1, (0.05, round(0.02 + index * 0.03, 3), 0.9, round(0.04 + index * 0.03, 3))]
            for index, text in enumerate(lines)]


def run(tax, filing, *extra):
    docs = [{"id": 1, "role": "primary", "filename": "ein.pdf", "path": "ein.pdf"},
            {"id": 2, "role": "primary", "filename": "ny.pdf", "path": "ny.pdf"}]
    texts = {1: {"rows": boxes(tax), "pages": ["pdf_text"]}, 2: {"rows": boxes(filing), "pages": ["pdf_text"]}}
    for index, lines in enumerate(extra, 3):
        docs.append({"id": index, "role": "primary", "filename": "packet.pdf", "path": "packet.pdf"})
        texts[index] = {"rows": boxes(lines), "pages": ["pdf_text"]}
    return local_recognition.extract_case(docs, texts, originals=None)


def receipt(name, dos="8056840", number="261027001178"):
    return ["NEW YORK STATE DEPARTMENT OF STATE", "FILING RECEIPT", "ENTITY NAME :", name,
            "DOS ID :", dos, "FILE DATE :", "10/27/2026", "FILE NUMBER :", number,
            "EXISTENCE DATE :", "11/09/2026"]


def address_tax(name, street, city):
    return ["IRS Notice CP575G", "INTERNAL REVENUE SERVICE", "EIN: 99-0001111", name,
            "AVERY SAMPLE SOLE MBR", "% AVERY SAMPLE SOLE MBR", street, city]


def address_receipt(name, street, city):
    return ["NEW YORK STATE DEPARTMENT OF STATE", "FILING RECEIPT", "ENTITY NAME :", name,
            "DOS ID :", "8056840", "FILE DATE :", "10/27/2026", "COUNTY :", "KINGS",
            "SERVICE OF PROCESS ADDRESS :", name, street, city,
            "EMAIL ADDRESS :", "N/A", "FILER :", "AVERY SAMPLE", street,
            city.replace("-1234", "")]


class NewYorkAliasesTest(TestCase):
    def test_legal_department_aliases_resolve_but_division_alone_does_not(self):
        aliases = ["NEW YORK STATE DEPARTMENT OF STATE", "NYS DEPARTMENT OF STATE", "State of New York",
                   "New York Secretary of State"]
        for text in aliases:
            rows = [demo.Region(text, 1, 1)]
            self.assertEqual(set(intake_rules.state_sources(rows, "articles")), {"NY"}, text)
        self.assertEqual(intake_rules.state_sources([demo.Region("DIVISION OF CORPORATIONS", 1, 1)], "articles"), {})

    def test_dos_id_wins_over_file_and_transaction_numbers(self):
        tax = ["INTERNAL REVENUE SERVICE", "EIN: 99-0001111", "FLATBUSH MAPLECREST CONSULTING LLC"]
        fields, _, _ = run(tax, receipt("FLATBUSH MAPLECREST CONSULTING LLC"))
        values = {field["key"]: field["value"] for field in fields}
        self.assertEqual(values["company.registration_no"], "8056840")
        self.assertEqual(values["company.filing_date"], "2026-10-27")
        self.assertNotIn(values["company.registration_no"], ("261027001178", "202610270000115-6535913"))


class NewYorkAddressBlocksTest(TestCase):
    def test_service_and_cp575_top_address_are_separate_from_filer(self):
        tax = address_tax("FLATBUSH MAPLECREST CONSULTING LLC",
                          "41 FLATBUSH AVE STE 2", "BROOKLYN, NY 11217")
        filing = address_receipt("FLATBUSH MAPLECREST CONSULTING LLC",
                                 "41 FLATBUSH AVE, STE 2", "BROOKLYN, NY, 11217-1145, USA")
        fields, checks, _ = run(tax, filing)
        found = {field["key"]: field for field in fields}
        self.assertEqual(found["company.registered_agent_address"]["value"],
                         "41 FLATBUSH AVE, STE 2, BROOKLYN, NY 11217-1145")
        self.assertEqual(found["company.mailing_address"]["value"],
                         "41 FLATBUSH AVE STE 2, BROOKLYN, NY 11217")
        self.assertEqual(found["company.address"]["value"], found["company.mailing_address"]["value"])
        self.assertEqual(found["company.principal_address"]["value"], "")
        self.assertEqual(found["company.principal_address"]["status"], "low_confidence")
        self.assertEqual(len(found["company.registered_agent_address"]["sources"]), 3)
        self.assertEqual(len(found["company.mailing_address"]["sources"]), 2)
        self.assertEqual(found["contact.email"]["status"], "not_present")
        self.assertEqual(len(found["contact.email"]["sources"]), 2)
        self.assertFalse(any(check["field_key"] == "contact.email" for check in checks))


class SubjectVoteTest(TestCase):
    def test_ein_and_main_receipt_defeat_isolated_packet(self):
        tax = ["INTERNAL REVENUE SERVICE", "EIN: 99-0002222", "MAIN AVENUE SAMPLE LLC"]
        main = receipt("MAIN AVENUE SAMPLE LLC", "8057831")
        packet = receipt("FIFTH AVENUE OTHER LLC", "8057833", "261028000090")
        fields, checks, documents = run(tax, main, packet)
        values = {field["key"]: field for field in fields}
        self.assertEqual(values["company.name"]["value"], "MAIN AVENUE SAMPLE LLC")
        self.assertEqual(values["company.ein"]["status"], "extracted")
        self.assertEqual({source["document_id"] for source in values["company.name"]["sources"]}, {1, 2})
        self.assertIn(3, {source["document_id"] for candidate in values["company.name"]["candidates"]
                          if candidate["rejected"] for source in candidate["sources"]})
        self.assertTrue(documents[3]["other_subject"])
        self.assertFalse(any(check["code"] == "evidence_conflict" for check in checks))

    def test_two_balanced_pairs_without_anchor_are_hard_conflict(self):
        docs = [
            {"id": 1, "role": "primary", "filename": "a-ein.pdf", "path": "a.pdf"},
            {"id": 2, "role": "primary", "filename": "a-ny.pdf", "path": "a.pdf"},
            {"id": 3, "role": "primary", "filename": "b-ein.pdf", "path": "b.pdf"},
            {"id": 4, "role": "primary", "filename": "b-ny.pdf", "path": "b.pdf"},
        ]
        texts = {
            1: {"rows": boxes(["INTERNAL REVENUE SERVICE", "EIN: 99-0003333", "ALPHA TERRACE LLC"]), "pages": ["pdf_text"]},
            2: {"rows": boxes(receipt("ALPHA TERRACE LLC", "8000001")), "pages": ["pdf_text"]},
            3: {"rows": boxes(["INTERNAL REVENUE SERVICE", "EIN: 99-0004444", "BETA TERRACE LLC"]), "pages": ["pdf_text"]},
            4: {"rows": boxes(receipt("BETA TERRACE LLC", "8000002")), "pages": ["pdf_text"]},
        }
        fields, checks, _ = local_recognition.extract_case(docs, texts, originals=None)
        company = next(field for field in fields if field["key"] == "company.name")
        self.assertEqual(company["status"], "conflict")
        self.assertTrue(any(check["code"] == "evidence_conflict" for check in checks))


class DateWarningTest(TestCase):
    def test_final_values_remove_unreadable_but_keep_expired_and_dedupe(self):
        fields = local_recognition.field_rows()
        for field in fields:
            if field["key"] == "officer.id_issue":
                field.update(value="2020-02-11", status="extracted")
            if field["key"] == "officer.id_expire":
                field.update(value="2025-07-24", status="extracted")
        initial = [
            {"code": "document_issue_unreadable", "message": "issue", "field_key": "officer.id_issue", "status": "error"},
            {"code": "document_issue_unreadable", "message": "issue", "field_key": "officer.id_issue", "status": "error"},
            {"code": "document_expiry_unreadable", "message": "expiry", "field_key": "officer.id_expire", "status": "error"},
            {"code": "document_expired", "message": "expired", "field_key": "officer.id_expire", "status": "error"},
            {"code": "document_expired", "message": "expired", "field_key": "officer.id_expire", "status": "error"},
        ]
        checks = local_recognition.validate_fields(fields, initial, {})
        codes = [check["code"] for check in checks]
        self.assertNotIn("document_issue_unreadable", codes)
        self.assertNotIn("document_expiry_unreadable", codes)
        self.assertEqual(codes.count("document_expired"), 1)
