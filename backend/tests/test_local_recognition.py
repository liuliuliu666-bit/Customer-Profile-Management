"""Synthetic regression for the real OCR engine, persisted queue and ownership."""
from datetime import date
from pathlib import Path
from backend.tests.tempdir import temporary_directory
from unittest import TestCase
from unittest.mock import patch

from backend.app.services.ocr_runtime import create_ocr

from backend.app.agents.recognition import Candidate, Evidence, Finding, ReviewAgents
from backend.app.storage import local_case_store as cases
from backend.app.services import local_recognition as recognition
from backend.app.services import sorting_attachments, sorting_identity
from backend.tests.generate_recognition_fixtures import create_fixtures


class CompanySubjectTest(TestCase):
    def test_document_with_blocked_candidates_is_not_reported_as_no_fields(self):
        docs = [
            {"id": 1, "role": "primary", "filename": "alpha.pdf"},
            {"id": 2, "role": "primary", "filename": "beta.pdf"},
        ]
        texts = {
            1: {
                "rows": [
                    ["INTERNAL REVENUE SERVICE", 1, 1],
                    ["EIN: 12-3456789", 1, 2],
                    ["ALPHA LLC", 1, 3],
                ],
                "pages": ["text"],
            },
            2: {
                "rows": [
                    ["INTERNAL REVENUE SERVICE", 1, 1],
                    ["EIN: 98-7654321", 1, 2],
                    ["BETA LLC", 1, 3],
                ],
                "pages": ["text"],
            },
        }
        _, _, documents = recognition.extract_case(docs, texts, today=date(2026, 12, 3))

        self.assertEqual(documents[1]["ocr_status"], "review_required")
        self.assertEqual(documents[2]["ocr_status"], "review_required")
        self.assertTrue(documents[1]["field_candidates"])

    def test_missouri_formation_uses_stamp_and_registered_agent_column(self):
        filing = [
            ("LC123456789", [.71, .035, .88, .05]),
            ("State of Missouri", [.17, .053, .35, .07]),
            ("DateFiled: 1/20/2024", [.66, .054, .93, .069]),
            ("Articles of Organization", [.37, .14, .63, .16]),
            ("1.The name of limitedliability company is", [.05, .18, .49, .20]),
            ("NORTHSTARTRADINGLLC", [.06, .205, .31, .22]),
            ("3. The name and address of the limited liability company's registered agent in Missouri is:",
             [.06, .315, .66, .332]),
            ("RIVER SAMPLE", [.06, .333, .18, .347]),
            ("100 AGENT STREET", [.23, .333, .37, .347]),
            ("Name", [.07, .350, .11, .365]),
        ]
        letters = [
            ("INTERNAL REVENUE SERVICE", "TAXPAYER NAME: NORTHSTAR TRADING LLC", "EIN: 99-0012345"),
            ("邮箱账户 officer@example.test", "联系电话 2025550100"),
        ]
        docs = [{"id": 1, "role": "primary", "filename": "formation.pdf"},
                {"id": 2, "role": "primary", "filename": "ein.txt"},
                {"id": 3, "role": "primary", "filename": "电话.txt"}]
        texts = {1: {"rows": [[text, 1, box] for text, box in filing], "pages": ["pdf_text"]},
                 **{index: {"rows": [[text, 1, line] for line, text in enumerate(rows, 1)], "pages": ["text"]}
                    for index, rows in enumerate(letters, 2)}}
        fields, _, _ = recognition.extract_case(docs, texts, today=date(2026, 12, 4))
        found = {field["key"]: field for field in fields}
        for key, value, source_id in (
                ("company.name", "NORTHSTAR TRADING LLC", 1),
                ("company.registration_no", "LC123456789", 1),
                ("company.registered_agent_name", "RIVER SAMPLE", 1),
                ("company.ein", "99-0012345", 2),
                ("contact.email", "officer@example.test", 3)):
            with self.subTest(key=key):
                self.assertEqual(found[key]["value"], value)
                self.assertTrue(any(source["document_id"] == source_id and source["page"] == 1
                                    for source in found[key]["sources"]))

    def test_cache_classification_overrides_front_like_sparse_text(self):
        rows = ["NEVADA", "DRIVER LICENSE", "FN SAMPLE", "LN PERSON",
                "DLN12345678", "DOB 01/02/1980", "ISSUED: 01/01/2020", "EXP: 01/01/2028"]
        docs = [{"id": 1, "role": "primary", "filename": "random.txt",
                 "classified_type": "license_back"}]
        texts = {1: {"rows": [[text, 1, line] for line, text in enumerate(rows, 1)],
                     "pages": ["cached"]}}
        fields, _, documents = recognition.extract_case(docs, texts, today=date(2026, 11, 28))
        self.assertEqual(documents[1]["doc_type"], "license_back")
        self.assertEqual(next(field for field in fields if field["key"] == "officer.id_type")["value"], "")

    @staticmethod
    def address_documents(unit):
        tax = ["INTERNAL REVENUE SERVICE", "Date of this notice: October 17, 2023", "EIN: 99-0012345",
               "EXAMPLE TERRACE", "SERVICES LLC", "AVERY SAMPLE MEMBER", "100 SAMPLE AVENUE, STE 203",
               "SAMPLE CITY, CA 90000", "Your name control is EXAM."]
        registry = ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                    "ENTITY NAME: EXAMPLE TERRACE SERVICES LLC",
                    f"Principal Address: 100 SAMPLE AVENUE, {unit}", "SAMPLE CITY, CA 90000"]
        docs = [{"id": 1, "role": "primary", "filename": "tax.pdf"},
                {"id": 2, "role": "primary", "filename": "registry.txt"}]
        boxes = [[.06, .03 + .038 * i, .48, .055 + .038 * i] for i in range(len(tax))]
        texts = {1: {"rows": [[text, 1, box] for text, box in zip(tax, boxes)], "pages": ["pdf_text"]},
                 2: {"rows": [[text, 1, line] for line, text in enumerate(registry, 1)], "pages": ["text"]}}
        return docs, texts

    def test_ein_and_registry_equivalent_addresses_cross_support(self):
        docs, texts = self.address_documents("SUITE 203")
        fields, checks, _ = recognition.extract_case(docs, texts)
        fields = {field["key"]: field for field in fields}
        self.assertEqual(fields["company.address"]["status"], "extracted")
        self.assertEqual(len({source["document_id"] for source in fields["company.address"]["sources"]}), 2)
        self.assertFalse(any(check["code"] == "evidence_conflict" for check in checks))

    def test_ein_and_registry_different_addresses_remain_candidates(self):
        docs, texts = self.address_documents("SUITE 204")
        fields, checks, _ = recognition.extract_case(docs, texts)
        address = next(field for field in fields if field["key"] == "company.address")
        self.assertEqual(address["status"], "multiple_candidates")
        self.assertEqual({source["document_id"] for source in address["sources"]}, {1, 2})
        self.assertFalse(any(check["code"] == "evidence_conflict" for check in checks))

    def test_manual_company_address_overrides_automatic_candidates(self):
        fields = recognition.field_rows()
        address = next(field for field in fields if field["key"] == "company.address")
        address.update(status="conflict", value="", sources=[
            {"document_id": 1, "filename": "tax.pdf", "page": 1, "bbox": (.1, .2, .4, .25), "line": None}
        ])
        validated = recognition.validate_fields(fields, [], {
            "company.address": "100 SAMPLE AVENUE, SUITE 203, SAMPLE CITY, CA 90000"
        })
        self.assertEqual((address["value"], address["method"], address["status"]),
                         ("100 SAMPLE AVENUE, SUITE 203, SAMPLE CITY, CA 90000", "manual", "verified"))
        self.assertEqual(address["sources"][0]["document_id"], 1)
        self.assertFalse(any(check["code"] == "core_conflict" for check in validated))

    def test_tax_name_continuation_and_role_addresses_are_located(self):
        tax = ["INTERNAL REVENUE SERVICE", "Date of this notice: October 17, 2023", "EIN: 99-0012345",
               "EXAMPLE TERRACE", "SERVICES LLC", "AVERY SAMPLE MEMBER", "100 SAMPLE AVENUE",
               "Your name control is EXAM."]
        registry = ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                    "ENTITY NAME: EXAMPLE TERRACE SERVICES LLC",
                    "Principal Address: 100 SAMPLE AVENUE", "SAMPLE CITY, CA 90000",
                    "Mailing Address: PO BOX 17", "SAMPLE CITY, CA 90001",
                    "Agent Address: 300 SAMPLE AVENUE", "SAMPLE CITY, CA 90002"]
        docs = [{"id": 1, "role": "primary", "filename": "tax.pdf"},
                {"id": 2, "role": "primary", "filename": "registry.txt"}]
        boxes = [[.06, .03 + .038 * i, .48, .055 + .038 * i] for i in range(len(tax))]
        texts = {1: {"rows": [[t, 1, box] for t, box in zip(tax, boxes)], "pages": ["pdf_text"]},
                 2: {"rows": [[t, 1, i] for i, t in enumerate(registry, 1)], "pages": ["text"]}}
        fields, checks, _ = recognition.extract_case(docs, texts)
        fields = {field["key"]: field for field in fields}
        self.assertEqual(fields["company.name"]["value"], "EXAMPLE TERRACE SERVICES LLC")
        self.assertEqual(fields["company.name"]["sources"][0]["bbox"], (.06, boxes[3][1], .48, boxes[4][3]))
        self.assertEqual(fields["company.ein"]["value"], "99-0012345")
        self.assertEqual(fields["company.ein_notice_date"]["value"], "2023-10-17")
        self.assertEqual(fields["company.ein_name_control"]["value"], "EXAM")
        self.assertEqual(fields["company.mailing_address"]["value"], "PO BOX 17, SAMPLE CITY, CA 90001")
        self.assertEqual(fields["company.registered_agent_address"]["value"], "300 SAMPLE AVENUE, SAMPLE CITY, CA 90002")
        self.assertFalse(any(check["code"] == "evidence_conflict" for check in checks))

        texts[1]["rows"].pop(3)  # Remove the first line of the tax subject.
        fields, checks, _ = recognition.extract_case(docs[:1], texts)
        name = next(field for field in fields if field["key"] == "company.name")
        self.assertEqual((name["value"], name["status"]), ("", "truncated"))
        self.assertTrue(any(check["code"] == "company_name_truncated" for check in checks))

    def test_company_role_fields_are_located_with_review_reasons(self):
        """旧版公司角色字段的行式恢复：代理人、组织人、管理结构、税务责任人与管理方式。"""
        tax = ["INTERNAL REVENUE SERVICE", "Date of this notice: October 17, 2023", "EIN: 99-0012345",
               "EXAMPLE TERRACE", "SERVICES LLC", "AVERY SAMPLE SOLE MBR", "100 SAMPLE AVENUE",
               "Your name control is EXAM."]
        registry = ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                    "ENTITY NAME: EXAMPLE TERRACE SERVICES LLC",
                    "The limited liability company will be managed by one member.",
                    "Agent Name", "NORA BROOKS",
                    "Agent Address: 300 SAMPLE AVENUE", "SAMPLE CITY, CA 90002",
                    "AVERY ORGANIZER", "Organizer Signature"]
        docs = [{"id": 1, "role": "primary", "filename": "tax.pdf"},
                {"id": 2, "role": "primary", "filename": "registry.txt"}]
        boxes = [[.06, .03 + .038 * i, .48, .055 + .038 * i] for i in range(len(tax))]
        texts = {1: {"rows": [[t, 1, box] for t, box in zip(tax, boxes)], "pages": ["pdf_text"]},
                 2: {"rows": [[t, 1, i] for i, t in enumerate(registry, 1)], "pages": ["text"]}}
        fields, _, _ = recognition.extract_case(docs, texts)
        fields = {field["key"]: field for field in fields}
        self.assertEqual(fields["company.registered_agent_name"]["value"], "NORA BROOKS")
        self.assertEqual(fields["company.registered_agent_name"]["status"], "extracted")
        self.assertEqual(fields["company.organizer"]["value"], "AVERY ORGANIZER")
        self.assertEqual(fields["company.management_structure"]["value"], "One Member")
        self.assertEqual(fields["company.responsible_party"]["value"], "AVERY SAMPLE")
        self.assertEqual(fields["company.management"]["value"], "Single Member")
        # 每个角色字段都能定位到原件行。代理人取标题行加人名行，组织人取签名线上方打印名。
        self.assertEqual([source["line"] for source in fields["company.registered_agent_name"]["sources"]], [5, 6])
        self.assertEqual(fields["company.organizer"]["sources"][0]["line"], 9)
        self.assertEqual(fields["company.responsible_party"]["sources"][0]["page"], 1)

    def test_percentage_responsible_party_strips_member_suffix(self):
        rows = [recognition.demo.Region("% AVERY MANKE MBR", 1, 1)]
        self.assertEqual(list(recognition.case_core_fields.responsible_parties(rows))[0][0],
                         "AVERY MANKE")

    def test_company_identity_allows_middle_name_omission(self):
        core = {
            "responsible_party": [("tax", "ANGELA MANKE MBR")],
            "holder": [("license", "ANGELA MARIE MANKE")],
        }
        self.assertFalse(recognition._company_identity_conflict(
            core, {}, "ANGELA MARIE MANKE"))
        compound = {
            "responsible_party": [("tax", "JAHKORI DOPWELL HALL MBR")],
            "holder": [("passport", "JAHKORI KENRICK DOPWELL HALL")],
        }
        self.assertFalse(recognition._company_identity_conflict(
            compound, {}, "JAHKORI KENRICK DOPWELL HALL"))

        different = {
            "responsible_party": [("tax", "ANGELA MANKE MBR")],
            "holder": [("license", "BLAKE DIFFERENT")],
        }
        self.assertTrue(recognition._company_identity_conflict(
            different, {}, "BLAKE DIFFERENT"))

    def test_company_identity_uses_first_and_last_words_in_source_order(self):
        core = {"responsible_party": [("tax", "AVERY ZED SAMPLE SOLE MBR")],
                "holder": [("license", "Avery B. Lee Sample")]}
        self.assertFalse(recognition._company_identity_conflict(core, {}, "AVERY Q SAMPLE"))
        for other in ("BLAKE SAMPLE", "AVERY STONE", "AVERY ZED", "ZED SAMPLE",
                      "SAMPLE AVERY", "SAMPLE", "X AVERY ZED SAMPLE", "AVERY ZED SAMPLE X"):
            with self.subTest(other=other):
                self.assertTrue(recognition._company_identity_conflict(core, {}, other))

    def test_middle_variants_count_as_one_corroborated_person(self):
        core = {"responsible_party": [("tax", "OTHER NAME")],
                "holder": [("id", "AVERY ANNE SAMPLE")],
                "organizer": [("filing", "AVERY M SAMPLE")],
                "registered_agent_name": [("filing", "AVERY SAMPLE")]}
        self.assertEqual(recognition._company_identity_resolution(core, {}, "AVERY B SAMPLE"),
                         {"conflict": False, "corroborated": True})

    def test_company_identity_accepts_corroborated_outlier(self):
        core = {
            "responsible_party": [("tax", "WILLIAMS WILLIAMS MBR")],
            "holder": [("passport", "BETH ANN WILLIAMS")],
            "organizer": [("registry", "BETH ANN WILLIAMS")],
            "registered_agent_name": [("registry", "BETH WILLIAMS")],
        }
        resolution = recognition._company_identity_resolution(core, {}, "")
        self.assertFalse(resolution["conflict"])
        self.assertTrue(resolution["corroborated"])

    def test_passport_given_names_alone_cannot_confirm_surname(self):
        for noise in ("E PLURIBUS", "UNUM", "RANDOM TEXT"):
            with self.subTest(noise=noise):
                rows = [recognition.demo.Region(text, 1, i) for i, text in enumerate(
                    [noise, "AVERY ROSE", "P<USASAMPLE<<AVERY<ROSE<<<<"])]
                self.assertEqual(recognition.demo.mrz_holder(rows)[0], "AVERY ROSE SAMPLE")

    def test_passport_mrz_recovers_damaged_name_separator(self):
        cases = [
            ("BURKE", "LAWRENCE REED",
             "P<USABURKE<CLAWRENCE<REED<<CC<<<<<<<<R<A<<<<", "LAWRENCE REED BURKE"),
            ("WILSON JR", "BENJAMIN",
             "P<USAWILSON<JR<<BENJAMIN<<<<<<<<<<<<<<<<<<<<", "BENJAMIN WILSON JR"),
            ("TOTTERER", "ISABEAU NICOLE",
             "P<USATOTTERER<<ISABEAUCNTCOLE<SS<<SSSSSS<SSS", "ISABEAU NICOLE TOTTERER"),
        ]
        for surname, given, mrz, expected in cases:
            with self.subTest(expected=expected):
                rows = [
                    recognition.demo.Region("PASSPORT", 1, 1),
                    recognition.demo.Region(surname, 1, 2),
                    recognition.demo.Region(given, 1, 3),
                    recognition.demo.Region(mrz, 1, 4),
                ]
                self.assertEqual(recognition.demo.mrz_holder(rows)[0], expected)

    def test_duplicate_company_name_requires_same_archive_legal_person(self):
        """同名档案只有在法人信息一致时才保留自动确认的公司名。"""
        details = [
            {"case": {"case_no": "20261222001", "sheet_officer": "SARAH MICHELLE RIVERA"},
             "fields": [{"key": "company.name", "value": "AMAMELO LLC", "status": "extracted"},
                        {"key": "officer.name", "value": "SARAH MICHELLE RIVERA"}],
             "validations": [], "summary": {"errors": 0}},
            {"case": {"case_no": "20261222002", "sheet_officer": "SHAUNTAVIA DILLARD"},
             "fields": [{"key": "company.name", "value": "AMAMELO LLC", "status": "extracted"},
                        {"key": "officer.name", "value": "SHAUNTAVIA DILLARD"}],
             "validations": [], "summary": {"errors": 0}},
        ]
        cases.Store._annotate_duplicate_company_identity(details)
        for detail in details:
            with self.subTest(case_no=detail["case"]["case_no"]):
                company = detail["fields"][0]
                self.assertEqual((company["value"], company["status"], company["conflict_scope"]),
                                 ("", "conflict", "archive"))
                self.assertTrue(any(item["code"] == "duplicate_company_identity_conflict"
                                    for item in detail["validations"]))

    def test_duplicate_company_name_accepts_omitted_middle_name(self):
        details = [
            {"case": {"case_no": "20261222001", "sheet_officer": "SARAH RIVERA"},
             "fields": [{"key": "company.name", "value": "AMAMELO LLC", "status": "extracted"},
                        {"key": "officer.name", "value": "SARAH RIVERA"}],
             "validations": [], "summary": {"errors": 0}},
            {"case": {"case_no": "20261222002", "sheet_officer": "SARAH MICHELLE RIVERA"},
             "fields": [{"key": "company.name", "value": "AMAMELO LLC", "status": "extracted"},
                        {"key": "officer.name", "value": "SARAH MICHELLE RIVERA"}],
             "validations": [], "summary": {"errors": 0}},
        ]
        cases.Store._annotate_duplicate_company_identity(details)
        for detail in details:
            self.assertEqual(detail["fields"][0]["value"], "AMAMELO LLC")
            self.assertEqual(detail["fields"][0]["status"], "extracted")

    def test_duplicate_company_keeps_different_middle_names_and_original_values(self):
        names = ["AVERY K SAMPLE", "AVERY LEE MORGAN SAMPLE", "AVERY SAMPLE"]
        details = [{"case": {"case_no": str(index)}, "fields": [
            {"key": "company.name", "value": "SAMPLE LLC", "status": "extracted"},
            {"key": "officer.name", "value": name}]} for index, name in enumerate(names)]
        cases.Store._annotate_duplicate_company_identity(details)
        self.assertEqual([item["fields"][1]["value"] for item in details], names)
        self.assertTrue(all(item["fields"][0]["value"] == "SAMPLE LLC" for item in details))

    def test_joined_given_names_require_exact_independent_support(self):
        core = {"holder": [("id", "AveryLee SAMPLE")],
                "responsible_party": [("tax", "AVERY Sample MBR")]}
        restore = recognition._restore_holder_spacing
        self.assertEqual(restore(core, {}, "avery LEE sample"), "Avery Lee SAMPLE")
        for sheet in ("", "Avery L Sample", "Avery Lea Sample", "Avery Lee Stone", "Lee Avery Sample"):
            self.assertFalse(restore(core, {}, sheet))
        self.assertFalse(restore(core, core, "Avery Lee Sample"))
        for parties in ([], [("tax", "Blake Sample")], core["responsible_party"] * 2):
            self.assertFalse(restore(dict(core, responsible_party=parties), {}, "Avery Lee Sample"))

    def test_company_name_waits_for_legal_person_consistency(self):
        """章程/EIN给出的公司名不能越过法人证件与税务责任人的冲突。"""
        tax = ["INTERNAL REVENUE SERVICE", "EIN: 99-0012345", "EXAMPLE TERRACE SERVICES LLC",
               "AVERY SAMPLE SOLE MBR", "100 SAMPLE AVENUE"]
        registry = ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                    "ENTITY NAME: EXAMPLE TERRACE SERVICES LLC"]
        license_rows = ["CALIFORNIA DRIVER LICENSE", "FN BLAKE", "LN DIFFERENT",
                        "DL NO: T8765432", "DOB: 03/14/1989", "ISSUED: 01/04/2024", "EXP: 01/04/2030"]
        docs = [{"id": 1, "role": "primary", "filename": "tax.pdf"},
                {"id": 2, "role": "primary", "filename": "registry.txt"},
                {"id": 3, "role": "primary", "filename": "license.txt"}]
        texts = {
            1: {"rows": [[value, 1, index] for index, value in enumerate(tax, 1)], "pages": ["text"]},
            2: {"rows": [[value, 1, index] for index, value in enumerate(registry, 1)], "pages": ["text"]},
            3: {"rows": [[value, 1, index] for index, value in enumerate(license_rows, 1)], "pages": ["text"]},
        }
        fields, checks, _ = recognition.extract_case(docs, texts, today=date(2026, 12, 4))
        found = {field["key"]: field for field in fields}
        self.assertEqual(found["company.name"]["value"], "")
        self.assertEqual(found["company.name"]["status"], "conflict")
        self.assertTrue(any(item["code"] == "company_identity_conflict" for item in checks))
        self.assertEqual(found["company.name"]["conflict_scope"], "archive")

        # 同一份材料改为首尾相同、中间词各异，核对实际公司名字段解除冲突。
        texts[1]["rows"][3][0] = "AVERY ANN SAMPLE SOLE MBR"
        texts[3]["rows"][1][0] = "FN AVERY MARIE"
        texts[3]["rows"][2][0] = "LN SAMPLE"
        fields, checks, _ = recognition.extract_case(
            docs, texts, today=date(2026, 12, 4), sheet_officer="AVERY J SAMPLE")
        found = {field["key"]: field for field in fields}
        self.assertFalse(any(item["code"] == "company_identity_conflict" for item in checks))
        self.assertEqual(found["company.name"]["value"], "EXAMPLE TERRACE SERVICES LLC")
        self.assertEqual(found["officer.name"]["value"], "AVERY MARIE SAMPLE")

        texts[1]["rows"][3][0] = "AVERY SAMPLE SOLE MBR"
        texts[3]["rows"][1][0] = "FN AVERYMARIE"
        texts[2]["rows"][2][0] = "ENTITY NAME: Example Terrace Services LLC"
        fields, checks, _ = recognition.extract_case(
            docs, texts, today=date(2026, 12, 4), sheet_officer="Avery Marie Sample")
        found = {field["key"]: field for field in fields}
        self.assertEqual(found["company.name"]["value"].upper(), "EXAMPLE TERRACE SERVICES LLC")
        self.assertEqual(found["officer.name"]["value"], "AVERY MARIE SAMPLE")
        self.assertIn("holder_spacing_restored", [item["code"] for item in checks])

    def test_role_confusion_with_subject_name_waits_for_review(self):
        """收件人或代理栏与公司主体同名时转人工复核，并给出具体原因。"""
        tax = ["INTERNAL REVENUE SERVICE", "Date of this notice: October 17, 2023", "EIN: 99-0012345",
               "EXAMPLE TERRACE", "SERVICES LLC", "EXAMPLE TERRACE SERVICES LLC SOLE MBR",
               "100 SAMPLE AVENUE", "Your name control is EXAM."]
        registry = ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                    "ENTITY NAME: EXAMPLE TERRACE SERVICES LLC",
                    "REGISTERED AGENT: EXAMPLE TERRACE SERVICES LLC",
                    "Agent Address: 300 SAMPLE AVENUE", "SAMPLE CITY, CA 90002"]
        docs = [{"id": 1, "role": "primary", "filename": "tax.pdf"},
                {"id": 2, "role": "primary", "filename": "registry.txt"}]
        boxes = [[.06, .03 + .038 * i, .48, .055 + .038 * i] for i in range(len(tax))]
        texts = {1: {"rows": [[t, 1, box] for t, box in zip(tax, boxes)], "pages": ["pdf_text"]},
                 2: {"rows": [[t, 1, i] for i, t in enumerate(registry, 1)], "pages": ["text"]}}
        fields, _, _ = recognition.extract_case(docs, texts)
        fields = {field["key"]: field for field in fields}
        party = fields["company.responsible_party"]
        self.assertEqual((party["value"], party["status"]), ("", "ownership_review"))
        self.assertIn("收件人与公司主体同名", party["reason"])
        agent = fields["company.registered_agent_name"]
        self.assertEqual((agent["value"], agent["status"]), ("", "ownership_review"))
        self.assertIn("注册代理人栏与公司主体同名", agent["reason"])

    def test_missing_front_number_requires_name_dob_and_separate_matching_document_date(self):
        payload = "ANSI 636014080102DLDAQX1234567\nDAJCA\nDCSCOAST\nDACAVERY\nDBB01041980\nDBA01042030\n"
        record = sorting_identity.aamva_record(payload)
        fields = {"holder": ("AVERY COAST", []), "expiry": ("2030-01-04", [])}
        self.assertEqual(sorting_identity.match_details({}, fields, record), "unmatched")
        self.assertEqual(sorting_identity.match_details({"dob": {"1980-01-04"}}, fields, record), "matched")
        self.assertEqual(sorting_identity.match_details(
            {"dob": {"1980-01-04"}, "id_number": {"X7654321"}}, fields, record), "conflict")
        self.assertEqual(sorting_identity.match_details({"dob": {"1980-01-05"}}, fields, record), "conflict")

    def test_contact_label_prioritizes_the_contact_over_a_fax_or_unlabeled_number(self):
        regions = [recognition.demo.Region(text, 1, line) for line, text in enumerate(
            ("FAX: 202-555-0111", "202-555-0122", "Contact Phone: 202-555-0133"), 1)]
        self.assertEqual([(key, value, refs[0].location) for key, value, refs in recognition.case_core_fields.contacts(regions)],
                         [("phone", "2025550133", 3)])

    def test_evidence_collapses_same_bytes_or_same_full_scan_text(self):
        docs = [{"id": i, "digest": digest} for i, digest in enumerate(("a", "a", "b", "c"), 1)]
        body = "EXAMPLE COAST LLC CERTIFIED DOCUMENT ISSUED BY SYNTHETIC REGISTRY FOR TEST PURPOSES ONLY"
        rows = {i: [recognition.demo.Region(body if i < 4 else body + " SECOND FILING", 1, i)] for i in range(1, 5)}
        classification = {i: ("registration", {}, {}) for i in range(1, 5)}
        self.assertEqual(recognition.field_evidence.original_keys(docs, rows, classification),
                         {1: 1, 2: 1, 3: 1, 4: 4})

    def test_residence_requires_the_holder_column_and_two_located_lines(self):
        rows = [recognition.demo.Region(text, 1, (.38, top, .62, top + .02))
                for top, text in ((.47, "FN AVERY"), (.495, "200 SAMPLE STREET"),
                                  (.52, "SAMPLE CITY,CA 90001"), (.545, "DOB:03/14/1989"))]
        fields = {"holder": ("AVERY SAMPLE", [rows[0]])}
        addresses = [(value, refs) for key, value, refs in sorting_identity.driver_details(rows, fields)
                     if key == "person_address"]
        self.assertEqual(addresses, [("200 SAMPLE STREET, SAMPLE CITY, CA 90001", rows[1:3])])
        self.assertFalse(any(key == "person_address" for key, _, _ in sorting_identity.driver_details(rows, {})))


class LicenseDateLayoutTest(TestCase):
    """驾照日期清晰可读但标签被 OCR 读成连写、混合大小写或误读的回归。

    对应真实样本：佐治亚新版（编号栏 3DOB/4aISS/4bEXP/单独的 2）与老版
    （DLNO 带号码同行、EXP 与日期连写、ISS 读成 LSS）。修复后两条路径都
    应提取签发与到期日，且不再产生「无法辨认」告警。
    """

    @staticmethod
    def georgia_numbered_front():
        # 标签在左列，值在右列同一水平带；连写且混大小写与真实样本一致。
        plan = [
            ("USA", .24, .34), ("GEORGIA", .19, .375), ("DRIVER LICENSE", .44, .383),
            ("3DOB", .36, .50), ("04/22/1974", .60, .50),
            ("4aISS", .36, .53), ("08/23/2020", .60, .53),
            ("4bEXP", .36, .56), ("08/23/2027", .60, .56),
            ("2", .36, .44), ("NORA BROOKS", .60, .44),
        ]
        return [recognition.demo.Region(text, 1, (x, y, x + .25, y + .02)) for text, x, y in plan]

    @staticmethod
    def georgia_plain_front():
        plan = [
            ("USA", .24, .34), ("GEORGIA", .19, .375), ("DRIVER LICENSE", .44, .383),
            ("DLNO.058769490", .36, .42),
            ("DOB05/05/1985", .58, .424),
            ("EXP05/05/2026", .58, .438),
            ("LSS 08/31/2018", .36, .548),
        ]
        return [recognition.demo.Region(text, 1, (x, y, x + .25, y + .02)) for text, x, y in plan]

    def classified(self, rows, filename):
        return recognition.intake_rules.classify(rows, filename)[:3]

    def test_numbered_compact_labels_extracts_issue_and_expiry(self):
        rows = self.georgia_numbered_front()
        kind, fields, route = self.classified(rows, "front.jpg")
        self.assertEqual((kind, route["rule"], route["reason"]), ("license", "manual", "aamva_layout"))
        # 编号版式的日期由 inspect 的几何配对填充（标签列与值列同行带）。
        # 持证人姓名在真实样本上由同名几何规则定位，另由真实样本复演覆盖。
        front = {"kind": kind, "fields": fields, "rows": rows}
        recognition.sorting_identity.inspect(front, None)
        self.assertEqual(front["fields"]["issue"][0], "2020-08-23")
        self.assertEqual(front["fields"]["expiry"][0], "2027-08-23")

    def test_plain_front_compact_date_and_ocr_label_misread(self):
        rows = self.georgia_plain_front()
        kind, fields, route = self.classified(rows, "front.jpg")
        self.assertEqual(route.get("reason"), "aamva_layout")
        # ISS 被 OCR 读成 LSS 时仍应拿到签发日；EXP 与日期连写应拿到到期日。
        self.assertEqual(fields["issue"][0], "2018-08-31")
        self.assertEqual(fields["expiry"][0], "2026-05-05")

    def test_dates_recovered_removes_unreadable_warnings(self):
        rows = self.georgia_plain_front()
        docs = [{"id": 1, "role": "primary", "filename": "license.jpg"}]
        texts = {1: {"rows": [[r.text, 1, list(r.location)] for r in rows], "pages": ["rapidocr"]}}
        fields, checks, _ = recognition.extract_case(docs, texts)
        found = {field["key"]: field for field in fields}
        self.assertEqual(found["officer.id_issue"]["value"], "2018-08-31")
        self.assertEqual(found["officer.id_expire"]["value"], "2026-05-05")
        codes = [check["code"] for check in checks]
        self.assertNotIn("document_issue_unreadable", codes)
        self.assertNotIn("document_expiry_unreadable", codes)
        self.assertNotIn("layout_unknown", codes)
        # 真实过期仍应拦截：2018-05 签发、2026-05 到期已过期。
        self.assertIn("document_expired", codes)

    def test_sorted_fields_keep_reason_for_non_california(self):
        # 分拣侧行为不变：非加州驾照仍按「版式未验证」暂缓，不因字段可读而放开导出。
        from backend.app.services import material_sorting
        blocks = material_sorting.identity_blocks(
            {"kind": "license", "routing": {"rule": "manual", "reason": "aamva_layout"},
             "fields": {"holder": ("NORA BROOKS", []), "issue": ("2020-08-23", []),
                        "expiry": ("2027-08-23", [])}}, date(2026, 11, 27))
        self.assertIn("layout_unverified", blocks)
        self.assertNotIn("holder_review", blocks)

    def test_expiry_soon_warns_but_no_longer_blocks_export(self):
        # 临期（6 个月内到期）只是提醒：留在 date_blocks 展示，不再进入 blocks 拦截导出。
        from backend.app.services import material_sorting
        document = {"kind": "license", "routing": {"rule": "filing_header"},
                    "fields": {"holder": ("NORA BROOKS", []), "issue": ("2024-01-01", []),
                               "expiry": ("2027-05-20", [])}}
        today = date(2026, 12, 5)
        self.assertEqual(material_sorting.identity_dates(document, today), ["expiry_soon"])
        self.assertEqual(material_sorting.identity_blocks(document, today), [])


class PassportMrzLayoutTest(TestCase):
    """护照机读区被部分截断或带空格时的日期与号码回归。

    对应真实样本：美国护照照片机读区行一被 OCR 只读出 32/44 字符，
    行二完整且各项校验位通过；签发国标记在页面底部超出前 30 行截断。
    """

    @staticmethod
    def checksum(value):
        return str(sum((ord(c) - 55 if c.isalpha() else 0 if c == "<" else int(c)) * (7, 3, 1)[i % 3]
                       for i, c in enumerate(value)) % 10)

    def passport_rows(self, line1=None, line2=None):
        number = "N1234567<"
        dob, expiry = "850104", "280504"
        line1 = line1 or ("P<USA" + "ZHENG<<HEYING" + "<" * (39 - len("ZHENG<<HEYING")))
        line2 = line2 or (number + self.checksum(number) + "USA" + dob + self.checksum(dob)
                           + "F" + expiry + self.checksum(expiry) + "<" * 16)
        plan = ["SYNTHETIC OCR FIXTURE", "UNITED STATES OF AMERICA", "PASSPORT",
                "SURNAME", "GIVEN NAMES",
                "DATE OF ISSUE", "04 JAN 2024",
                "DATE OF EXPIRY", "04 MAY 2028"] + [""] * 22 + [line1, "", line2]
        return [recognition.demo.Region(text, 1, i) for i, text in enumerate(plan, 1)]

    def test_passport_title_after_header_window_requires_valid_same_page_mrz(self):
        rows = self.passport_rows()
        source = [["Security background", 1, i] for i in range(1, 10)]
        source.extend([[row.text, 1, i] for i, row in enumerate(rows[2:], 10)])
        docs = [{"id": 1, "role": "primary", "filename": "scan.jpg"}]

        def result(raw):
            return recognition.extract_case(
                docs, {1: {"rows": raw, "pages": ["text"]}}, today=date(2026, 11, 27))

        _, _, documents = result(source)
        self.assertEqual(documents[1]["doc_type"], "passport")
        for isolated in (source[:-3], source[:-3] + [[source[-1][0], 2, 1]]):
            _, _, documents = result(isolated)
            self.assertNotEqual(documents[1]["doc_type"], "passport")

    def test_ocr_truncated_and_multilingual_passport_titles_classify_without_mrz(self):
        for title in ("ASSPORT", "ASSEPORT", "PASAPORTE"):
            with self.subTest(title=title):
                rows = [
                    recognition.demo.Region(title, 1, 1),
                    recognition.demo.Region("SURNAME", 1, 2),
                    recognition.demo.Region("GIVEN NAMES", 1, 3),
                    recognition.demo.Region("DATE OF ISSUE", 1, 4),
                    recognition.demo.Region("04 JAN 2024", 1, 5),
                    recognition.demo.Region("DATE OF EXPIRY", 1, 6),
                    recognition.demo.Region("04 MAY 2028", 1, 7),
                ]
                kind, _, route = recognition.intake_rules.classify(rows, "random-image.png")[:3]
                self.assertEqual(kind, "passport")
                self.assertEqual(route.get("side"), "front")

    def test_mrz_line_two_with_passport_support_classifies_without_title(self):
        number, dob, expiry = "N1234567<", "850104", "280504"
        line2 = (number + self.checksum(number) + "USA" + dob + self.checksum(dob)
                 + "F" + expiry + self.checksum(expiry) + "<" * 16)
        rows = [
            recognition.demo.Region("UNITED STATES OF AMERICA", 1, 1),
            recognition.demo.Region("SIGNATURE OF BEARER / SIGNATURE DU TITULAIRE", 1, 2),
            recognition.demo.Region(line2, 1, 3),
        ]
        kind, _, route = recognition.intake_rules.classify(rows, "random-image.png")[:3]
        self.assertEqual(kind, "passport")
        self.assertEqual(route["rule"], "passport_us")

    def test_non_us_td3_mrz_extracts_number_and_dates(self):
        number = "T12345678"
        dob, expiry = "900214", "350722"
        line1 = ("P<GBR" + "SAMPLE<<TESTER").ljust(44, "<")
        line2 = (number + self.checksum(number) + "CAN" + dob + self.checksum(dob)
                 + "M" + expiry + self.checksum(expiry) + "<" * 16)
        rows = [
            recognition.demo.Region("PASSPORT", 1, 1),
            recognition.demo.Region("Name", 1, 2),
            recognition.demo.Region("TESTER SAMPLE", 1, 3),
            recognition.demo.Region(line1, 1, 4),
            recognition.demo.Region(line2, 1, 5),
        ]
        fields = {
            key: value
            for key, value, _ in recognition.case_core_fields.passport_mrz(
                rows, date(2026, 12, 3))
        }
        self.assertEqual(fields["id_number"], number)
        self.assertEqual(fields["dob"], "1990-02-14")
        self.assertEqual(fields["expiry"], "2035-07-22")
        candidates, routing = recognition.late_passport_front(rows, date(2026, 12, 3))
        self.assertEqual(routing["state"], "GBR")
        self.assertEqual(candidates["jurisdiction"], ("GBR", [rows[3]]))
        candidates, routing = recognition.late_passport_front(
            rows[:3] + rows[4:], date(2026, 12, 3))
        self.assertIsNone(routing["state"])
        self.assertNotIn("jurisdiction", candidates)

    def test_mrz_ocr_confusions_are_repaired_only_with_valid_checksums(self):
        number, dob, expiry = "N1234567<", "850104", "280504"
        line2 = number + self.checksum(number) + "USA" + dob + self.checksum(dob) \
            + "F" + expiry + self.checksum(expiry) + "<" * 16
        corrupted = line2.replace("N1234567<", "N123456T<").replace("850104", "85O104").replace("280504", "28O5O4")
        fields = {key: value for key, value, _ in recognition.case_core_fields.passport_mrz(
            [recognition.demo.Region(corrupted, 1, 1)], date(2026, 11, 27))}
        self.assertEqual(fields["id_number"], "N1234567")
        self.assertEqual(fields["dob"], "1985-01-04")
        self.assertEqual(fields["expiry"], "2028-05-04")
        broken = corrupted[:9] + "0" + corrupted[10:]
        self.assertNotIn("id_number", {key for key, _, _ in recognition.case_core_fields.passport_mrz(
            [recognition.demo.Region(broken, 1, 1)], date(2026, 11, 27))})

    def test_truncated_first_line_still_reads_dates_and_number(self):
        rows = self.passport_rows()
        kind, fields, route = recognition.intake_rules.classify(rows, "passport.jpg")[:3]
        self.assertEqual((kind, route["rule"]), ("passport", "passport_us"))
        # 行一截断（34 字符）不影响：正文栏位给出签发与到期日，机读区交叉核对到期日。
        self.assertEqual(fields["issue"][0], "2024-01-04")
        self.assertEqual(fields["expiry"][0], "2028-05-04")
        mrz = list(recognition.case_core_fields.passport_mrz(rows, date(2026, 11, 27)))
        keys = {key for key, _, _ in mrz}
        self.assertTrue({"dob", "expiry", "id_number"} <= keys)
        values = {key: value for key, value, _ in mrz}
        self.assertEqual((values["dob"], values["expiry"]), ("1985-01-04", "2028-05-04"))

    def test_spaced_mrz_first_line_below_header_cut_still_detects_issuer(self):
        # 机读区行一带 OCR 空格且位于前 30 行之外：去空白后全页搜索仍应识别为美国护照。
        spaced = "P < U S A Z H E N G << H E Y I N G <<" + "<" * 22
        rows = self.passport_rows(line1=spaced)
        kind, fields, route = recognition.intake_rules.classify(rows, "passport.jpg")[:3]
        self.assertEqual((kind, route["rule"], route["reason"]),
                         ("passport", "passport_us", "issuer_header"))

    def test_mrz_expiry_conflict_with_printed_date_is_flagged(self):
        # 机读区到期日与正文栏位不一致时按来源冲突转复核，不得自动取其一。
        number, dob, expiry = "N1234567<", "850104", "290101"
        line2 = number + self.checksum(number) + "USA" + dob + self.checksum(dob) \
            + "F" + expiry + self.checksum(expiry) + "<" * 16
        rows = self.passport_rows(line2=line2)
        docs = [{"id": 1, "role": "primary", "filename": "passport.jpg"}]
        texts = {1: {"rows": [[r.text, 1, i] for i, r in enumerate(rows, 1)], "pages": ["text"]}}
        fields, checks, _ = recognition.extract_case(docs, texts, today=date(2026, 11, 27))
        found = {field["key"]: field for field in fields}
        self.assertEqual(found["officer.id_expire"]["status"], "conflict")
        self.assertTrue(any(check["code"] == "evidence_conflict" for check in checks))

    def extract_pair(self, back_rows, *, back_name="passport_back.jpg", holder="ZHENG<<HEYING"):
        front_rows = self.passport_rows()
        docs = [
            {"id": 1, "role": "primary", "filename": "passport_front.jpg"},
            {"id": 2, "role": "primary", "filename": back_name},
        ]
        texts = {
            1: {"rows": [[row.text, 1, i] for i, row in enumerate(front_rows, 1)], "pages": ["text"]},
            2: {"rows": [[row.text, 1, i] for i, row in enumerate(back_rows, 1)], "pages": ["text"]},
        }
        return recognition.extract_case(docs, texts, today=date(2026, 11, 27))

    def mrz_only_rows(self, line1=None, line2=None):
        rows = self.passport_rows(line1=line1, line2=line2)
        return rows[-3:]

    def test_same_passport_number_pairs_front_and_back(self):
        back = self.mrz_only_rows()
        fields, checks, documents = self.extract_pair(back)
        found = {field["key"]: field for field in fields}
        self.assertEqual(found["person.id_number"]["value"], "N1234567")
        self.assertEqual(documents[1]["passport_pair"], "matched")
        self.assertEqual(documents[2]["passport_pair"], "matched")
        self.assertFalse(any(check["code"] == "identity_conflict" for check in checks))

    def test_passport_pair_ignores_holder_case(self):
        original = recognition.demo.mrz_holder

        def mixed_case(rows):
            result = original(rows)
            if result and len(rows) <= 3:
                return result[0].title(), result[1]
            return result

        with patch.object(recognition.demo, "mrz_holder", mixed_case):
            _, _, documents = self.extract_pair(self.mrz_only_rows())
        self.assertEqual(documents[2]["passport_pair"], "matched")

    def test_blank_passport_back_is_preserved_as_supplement(self):
        fields, checks, documents = self.extract_pair([], back_name="护照_02_封底.jpg")
        found = {field["key"]: field for field in fields}
        self.assertEqual(found["person.id_number"]["value"], "N1234567")
        self.assertEqual(documents[2]["passport_side"], "back")
        self.assertEqual(documents[2]["passport_pair"], "supplement")
        self.assertFalse(any(check["code"] == "identity_conflict" for check in checks))

    def test_generic_no_text_image_next_to_passport_is_supplement_review(self):
        _, checks, documents = self.extract_pair([], back_name="a1b2c3.png")
        self.assertEqual(documents[2]["doc_type"], "passport")
        self.assertEqual(documents[2]["passport_side"], "back")
        self.assertTrue(any(check["code"] == "passport_back_review" for check in checks))

    def test_detected_portrait_stays_photo_beside_passport(self):
        docs = [
            {"id": 1, "role": "primary", "filename": "front.jpg", "path": "front.jpg"},
            {"id": 2, "role": "primary", "filename": "image.jpg", "path": "image.jpg"},
        ]
        texts = {
            1: {"rows": [[row.text, row.page, row.location] for row in self.passport_rows()], "pages": ["text"]},
            2: {"rows": [], "pages": ["image"]},
        }
        with patch.object(recognition.sorting_identity, "inspect"), patch("backend.app.services.sorting_photos._face_signal", return_value="strong"):
            _, checks, documents = recognition.extract_case(docs, texts, originals=Path("."))

        self.assertEqual(documents[2]["doc_type"], "person_photo")
        self.assertFalse(any(check["code"] == "passport_back_review" for check in checks))

        with patch.object(recognition.sorting_identity, "inspect"), \
                patch("backend.app.services.sorting_photos._face_signal", return_value="review"):
            _, checks, documents = recognition.extract_case(docs, texts, originals=Path("."))
        self.assertTrue(documents[2]["portrait_review"])
        self.assertNotIn("person_link", documents[2])
        self.assertFalse(any(check["code"] == "passport_back_review" for check in checks))
        primary = [dict(item, role="primary") for item in documents.values()]
        summary = recognition.case_requirements.summarize(primary, False, "same")
        self.assertNotIn("法人照片", summary["missing"])
        self.assertIn("法人照片待确认", summary["review"])
        self.assertFalse(summary["auto_archive"]["ready"])
        primary[1].update(reviewed_type="other", doc_type="other")
        summary = recognition.case_requirements.summarize(primary, False, "same")
        self.assertIn("法人照片", summary["missing"])
        self.assertNotIn("法人照片待确认", summary["review"])

    def test_different_passport_number_enters_review(self):
        number, dob, expiry = "N7654321<", "850104", "280504"
        line2 = number + self.checksum(number) + "USA" + dob + self.checksum(dob) \
            + "F" + expiry + self.checksum(expiry) + "<" * 16
        _, checks, documents = self.extract_pair(self.mrz_only_rows(line2=line2))
        self.assertEqual(documents[2]["passport_pair"], "conflict")
        self.assertTrue(any(check["code"] == "passport_back_conflict" for check in checks))

    def test_distinct_passport_fronts_do_not_report_back_conflict(self):
        number, dob, expiry = "M2468135<", "900101", "350101"
        line2 = (number + self.checksum(number) + "USA" + dob + self.checksum(dob)
                 + "F" + expiry + self.checksum(expiry) + "<" * 16)
        _, checks, documents = self.extract_pair(
            self.passport_rows(line2=line2), back_name="second_passport_front.jpg")
        self.assertTrue(any(check["code"] == "identity_conflict" for check in checks))
        self.assertFalse(any(check["code"] == "passport_back_conflict" for check in checks))
        self.assertTrue(all(doc["passport_side"] == "front" for doc in documents.values()))
        self.assertTrue(all("passport_pair" not in doc for doc in documents.values()))

    def test_different_passport_holder_enters_review(self):
        back = self.mrz_only_rows(
            line1="P<USATAYLOR<<MORGAN" + "<" * (39 - len("TAYLOR<<MORGAN")))
        _, checks, documents = self.extract_pair(back)
        self.assertEqual(documents[2]["passport_pair"], "conflict")
        self.assertTrue(any(check["code"] == "passport_back_conflict" for check in checks))

    def test_body_title_wins_over_passport_filename_hint(self):
        rows = self.passport_rows()
        self.assertEqual(recognition.intake_rules.classify(rows, "普通材料.txt")[0], "passport")
        driver = [recognition.demo.Region("DRIVER LICENSE", 1, 1), rows[1], *rows[3:9]]
        self.assertEqual(recognition.intake_rules.classify(driver, "护照.jpg")[0], "license")
        other = [recognition.demo.Region("SYNTHETIC OTHER", 1, 1)]
        self.assertEqual(recognition.intake_rules.classify(other, "护照.jpg")[0], "identity_uncertain")

    def test_body_without_mrz_still_classifies_passport(self):
        rows = self.passport_rows()[:-3]
        kind, fields, route = recognition.intake_rules.classify(rows, "passport.jpg")[:3]
        self.assertEqual(kind, "passport")
        self.assertTrue(route["body_title"])
        self.assertIn("holder", fields)
        self.assertIn("expiry", fields)

    def test_valid_mrz_on_wrong_back_keeps_front_body_and_holder(self):
        number, dob, expiry = "N7654321<", "850104", "280504"
        line2 = number + self.checksum(number) + "USA" + dob + self.checksum(dob) \
            + "F" + expiry + self.checksum(expiry) + "<" * 16
        line1 = "P<USATAYLOR<<MORGAN" + "<" * (39 - len("TAYLOR<<MORGAN"))
        fields, checks, documents = self.extract_pair(self.mrz_only_rows(line1=line1, line2=line2))
        found = {field["key"]: field for field in fields}
        self.assertEqual(found["person.id_number"]["value"], "N1234567")
        self.assertEqual({source["filename"] for source in found["officer.name"]["sources"]},
                         {"passport_front.jpg"})
        self.assertEqual(documents[1]["passport_pair"], "conflict")
        self.assertEqual(documents[2]["passport_pair"], "conflict")
        self.assertTrue(any(check["code"] == "passport_back_conflict" for check in checks))


class LocalRecognitionTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ocr = create_ocr(intra_op_num_threads=2, inter_op_num_threads=2)

    def setUp(self):
        directory = self.enter_temp_directory()
        self.paths = create_fixtures(directory / "fixtures")
        self.store = cases.Store(directory / "store", self.ocr)
        for username, role in (("owner", "user"), ("other", "user"), ("admin", "admin")):
            self.store.add_account(username, "synthetic-pass", role)
        self.owner, self.token = self.store.login("owner", "synthetic-pass")
        self.other, _ = self.store.login("other", "synthetic-pass")
        self.admin, _ = self.store.login("admin", "synthetic-pass")

    def enter_temp_directory(self):
        temporary = temporary_directory()
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

    def upload(self, paths):
        return self.store.store_upload(self.owner, [(path.name, path.read_bytes()) for path in paths], kind="client")

    def test_archive_filters_run_before_pagination_and_preserve_ownership(self):
        matched = self.store.store_upload(self.owner, [("ca.txt", b"SYNTHETIC CA")], kind="client")["case"]["case_no"]
        self.store.edit(matched, "company.state", "CA", self.owner)
        self.store.edit(matched, "company.name", "Example Coast LLC", self.owner)
        self.store.store_upload(self.owner, [("draft.txt", b"SYNTHETIC DRAFT")], kind="client")
        query = {"company_state": "ca", "status": "needs_review", "completeness": "incomplete", "limit": "1"}
        result = self.store.list_cases(self.owner, query)
        self.assertEqual(result["total"], 1)
        self.assertEqual([(row["case_no"], row["company_state"]) for row in result["items"]], [(matched, "CA")])
        self.assertEqual(self.store.list_cases(self.other, query)["total"], 0)
        self.assertEqual(self.store.list_cases(self.owner, {"status": "draft", "completeness": "missing_company"})["total"], 1)

    def run_next(self):
        job = self.store.claim()
        self.assertIsNotNone(job)
        self.store.recognize(job)
        return self.store.jobs(job["case_no"], self.owner)["items"][0]

    def test_actual_text_pdf_scan_image_and_human_edit(self):
        response = self.upload(self.paths[:4])
        number = response["case"]["case_no"]
        self.assertEqual(response["job"]["status"], "queued")
        job = self.run_next()
        self.assertEqual(job["status"], "succeeded")
        self.assertGreater(job["timings"]["ocr_ms"], 0)
        self.assertGreaterEqual(job["timings"]["total_ms"], job["timings"]["ocr_ms"])
        detail = self.store.detail(number, self.owner)
        self.assertEqual([doc["engine"] for doc in detail["documents"]], ["pdf_text", "rapidocr", "rapidocr", "text"])
        expected = {"company.name": "EXAMPLE CEDAR LLC", "company.ein": "99-0012345",
                    "company.address": "100 SAMPLE AVENUE, SAMPLE CITY, CA 90000",
                    "officer.id_type": "驾照", "officer.name": "AVERY SAMPLE",
                    "officer.id_issue": "2024-01-04", "officer.id_expire": "2030-01-04",
                    "company.state": "CA", "company.registration_no": "B12345678901", "company.filing_date": "2024-01-17",
                    "company.entity_type": "LLC", "company.ein_notice_date": "", "company.ein_name_control": "",
                    "company.principal_address": "100 SAMPLE AVENUE, SAMPLE CITY, CA 90000",
                    "company.mailing_address": "", "company.registered_agent_address": "",
                    "person.id_number": "T8765432", "person.dob": "1989-03-14",
                    "person.address": "", "person.id_state": "CA",
                    "person.first_name": "AVERY", "person.last_name": "SAMPLE",
                    "contact.email": "synthetic-contact@example.invalid", "contact.phone": "2025550102"}
        self.assertEqual({f["key"]: f["value"] for f in detail["fields"] if f["value"] or f["key"] in expected}, expected)
        company = next(f for f in detail["fields"] if f["key"] == "company.name")
        self.assertEqual(len({s["evidence_id"] for s in company["sources"] if s["quality"] == "strong"}), 2)
        for field in detail["fields"]:
            if not field["value"]:
                continue
            proof = field["sources"][0]
            self.assertEqual(proof["page"], 1)
            if field["group"] == "contact":
                self.assertIn(proof["line"], (1, 2))
            else:
                self.assertEqual(len(proof["bbox"]), 4)
        self.assertTrue(next(f for f in detail["fields"] if f["key"] == "person.id_number")["sensitive"])
        self.assertEqual([x["code"] for x in detail["validations"]], ["core_unextracted", "address_pending"])
        with self.assertRaises(cases.ApiError) as invalid:
            self.store.edit(number, "company.ein", "synthetic-invalid", self.owner)
        self.assertEqual(invalid.exception.status, 422)
        self.store.edit(number, "company.ein", "990012346", self.owner)
        self.store.edit(number, "company.registration_no", "B12345678902", self.owner)
        self.store.reprocess(number, self.owner, False)
        self.assertEqual(self.run_next()["timings"]["ocr_ms"], 0)
        self.store.reprocess(number, self.owner, True)
        self.assertGreater(self.run_next()["timings"]["ocr_ms"], 0)
        reopened = cases.Store(self.store.root).detail(number, self.owner)
        tax = next(f for f in reopened["fields"] if f["key"] == "company.ein")
        self.assertEqual((tax["value"], tax["status"]), ("99-0012346", "verified"))
        self.assertTrue(tax["sources"])
        self.assertTrue(all("evidence_id" not in source for source in tax["sources"]))
        registration = next(f for f in reopened["fields"] if f["key"] == "company.registration_no")
        self.assertEqual((registration["value"], registration["status"]), ("B12345678902", "verified"))

    def test_core_fields_keep_ambiguous_candidates_and_old_snapshots_editable(self):
        response = self.upload(self.paths[:1])
        number = response["case"]["case_no"]
        self.run_next()
        with self.store.db(write=True) as db:
            db.execute("UPDATE cases SET result = ? WHERE case_no = ?", ('{"fields":[]}', number))
        detail = self.store.edit(number, "company.state", "California", self.owner)
        state = next(f for f in detail["fields"] if f["key"] == "company.state")
        self.assertEqual((state["value"], state["status"]), ("CA", "verified"))

        documents = [{"id": i, "filename": f"synthetic-{i}.txt", "role": "primary"} for i in (1, 2, 3, 4)]
        texts = {i: {"rows": [[text, 1, line] for line, text in enumerate(values, 1)], "pages": ["text"]}
                 for i, values in {
                     1: ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                         "ENTITY NAME: FIRST EXAMPLE LLC", "ENTITY NO: B12345678901"],
                     2: ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                         "ENTITY NAME: FIRST EXAMPLE LLC", "ENTITY NO: B12345678902"],
                     3: ["INTERNAL REVENUE SERVICE", "LEGAL NAME: SECOND EXAMPLE LLC", "EIN: 99-0012345"],
                     4: ["Phone: 202-555-0102"]
                 }.items()}
        fields, checks, _ = recognition.extract_case(documents, texts)
        by_key = {field["key"]: field for field in fields}
        for key in ("contact.phone", "company.registration_no", "company.state"):
            field = by_key[key]
            self.assertEqual((field["value"], field["status"]), ("", "ownership_review"))
            self.assertTrue(field["sources"])
        self.assertEqual(by_key["contact.email"]["status"], "unextracted")
        self.assertIn("core_ownership_review", {item["code"] for item in recognition.validate_fields(fields, checks, {})})
        empty, *_ = recognition.extract_case(documents, {})
        self.assertEqual(next(field for field in empty if field["key"] == "contact.email")["status"], "unreadable")

    def test_scope_failed_retry_and_cancellation(self):
        response = self.upload(self.paths[-1:])
        number, job_id = response["case"]["case_no"], response["job"]["id"]
        doc = response["documents"][0]["id"]
        for operation in (lambda: self.store.detail(number, self.other),
                          lambda: self.store.require_document(doc, self.other),
                          lambda: self.store.jobs(number, self.other),
                          lambda: self.store.change_job(job_id, self.other, "cancel"),
                          lambda: self.store.edit(number, "company.name", "OTHER", self.other)):
            with self.assertRaises(cases.ApiError) as blocked:
                operation()
            self.assertEqual(blocked.exception.status, 404)
        self.assertEqual(self.store.list_cases(self.other, {})["total"], 0)
        self.assertEqual(self.store.detail(number, self.admin)["case"]["case_no"], number)
        self.assertEqual(self.run_next()["status"], "failed")
        self.assertEqual(self.store.change_job(job_id, self.owner, "retry")["job"]["id"], job_id)
        self.assertEqual(self.run_next()["status"], "failed")
        self.assertEqual(len(self.store.jobs(number, self.owner)["items"]), 1)
        self.assertEqual(self.store.list_cases(self.owner, {})["total"], 1)
        next_job = self.store.reprocess(number, self.owner, False)["job"]["id"]
        self.assertEqual(self.store.change_job(next_job, self.owner, "cancel")["job"]["status"], "cancelled")
        self.assertIsNone(self.store.claim())
        self.store.logout(self.token)
        with self.assertRaises(cases.ApiError) as expired:
            self.store.user(self.token)
        self.assertEqual(expired.exception.status, 401)

    def test_partial_results_keep_issue_for_unreadable_file(self):
        response = self.upload([self.paths[0], self.paths[-1]])
        self.assertEqual(self.run_next()["status"], "succeeded")
        detail = self.store.detail(response["case"]["case_no"], self.owner)
        self.assertTrue(any(x["code"] == "file_unreadable" for x in detail["validations"]))
        self.assertEqual(detail["case"]["status"], "needs_review")

    def test_optional_suggestions_never_overwrite_manual_or_rule_values(self):
        response = self.upload(self.paths[:1])
        number = response["case"]["case_no"]
        document = response["documents"][0]["id"]
        self.store.edit(number, "company.name", "HUMAN APPROVED LLC", self.owner)
        self.store.agents = ReviewAgents(
            lambda request: (Candidate(request.case_no, "company.name", "MODEL PROPOSAL LLC", (Evidence(document, 1),)),),
            lambda request: (Finding("company.name", (0, len(request.candidates) - 1), "候选不同", "核对公司登记"),),
        )
        self.assertEqual(self.run_next()["status"], "succeeded")
        detail = self.store.detail(number, self.owner)
        self.assertEqual(detail["case"]["company_name"], "HUMAN APPROVED LLC")
        self.assertEqual(detail["agent_review"]["candidates"][0]["value"], "EXAMPLE CEDAR LLC")
        self.assertEqual(detail["agent_review"]["visual_count"], 1)
        self.assertTrue(any(item["code"] == "agent_validation_suggested" for item in detail["validations"]))

        def unavailable(_):
            raise OSError("synthetic provider details")

        self.store.agents = ReviewAgents(validator=unavailable)
        self.store.reprocess(number, self.owner, False)
        self.assertEqual(self.run_next()["status"], "succeeded")
        detail = self.store.detail(number, self.owner)
        self.assertEqual(detail["case"]["company_name"], "HUMAN APPROVED LLC")
        self.assertTrue(any(item["code"] == "agent_validation_unavailable" for item in detail["validations"]))

    def test_role_field_manual_value_survives_rerun_and_forced_ocr(self):
        response = self.upload(self.paths[:1])
        number = response["case"]["case_no"]
        self.assertEqual(self.run_next()["status"], "succeeded")  # 先完成上传时的识别任务。
        self.store.edit(number, "company.registered_agent_name", "HUMAN CONFIRMED AGENT", self.owner)
        self.store.reprocess(number, self.owner, False)
        self.assertEqual(self.run_next()["status"], "succeeded")
        field = {item["key"]: item for item in self.store.detail(number, self.owner)["fields"]}["company.registered_agent_name"]
        self.assertEqual((field["value"], field["method"], field["status"]),
                         ("HUMAN CONFIRMED AGENT", "manual", "verified"))
        self.store.reprocess(number, self.owner, True)  # 强制重新 OCR 不得覆盖人工确认值。
        self.assertEqual(self.run_next()["status"], "succeeded")
        field = {item["key"]: item for item in self.store.detail(number, self.owner)["fields"]}["company.registered_agent_name"]
        self.assertEqual((field["value"], field["method"], field["status"]),
                         ("HUMAN CONFIRMED AGENT", "manual", "verified"))

    def test_interrupted_worker_restores_job_and_checks_original_hash(self):
        response = self.upload(self.paths[:1])
        number = response["case"]["case_no"]
        job = self.store.claim()
        self.assertEqual(self.store.jobs(number, self.owner)["items"][0]["status"], "running")
        self.store = cases.Store(self.store.root, self.ocr)
        self.store.stop.set()
        self.store.start_worker()
        self.store.thread.join(timeout=2)
        restored = self.store.jobs(number, self.owner)["items"][0]
        self.assertEqual((restored["id"], restored["status"]), (job["id"], "queued"))
        self.assertEqual(self.run_next()["status"], "succeeded")
        doc = self.store.require_document(response["documents"][0]["id"], self.owner)
        (self.store.originals / doc["path"]).write_bytes(self.paths[1].read_bytes())
        self.store.reprocess(number, self.owner, False)
        self.assertEqual(self.run_next()["status"], "failed")
        self.assertTrue(self.store.detail(number, self.owner)["summary"]["field_count"] > 0)
        self.store.stop.set()
        self.store.wake.set()
        for thread in self.store.threads:
            thread.join(timeout=2)

    def test_company_conflict_and_unsupported_license_route(self):
        docs = [{"id": i, "filename": f"sample-{i}.txt", "role": "primary"} for i in (1, 2, 3)]
        texts = {i: {"rows": [[text, 1, line] for line, text in enumerate(values, 1)], "pages": ["text"]}
                 for i, values in {1: ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                                       "ENTITY NAME: EXAMPLE CEDAR LLC"],
                                   2: ["INTERNAL REVENUE SERVICE", "LEGAL NAME: SAMPLE BIRCH LLC", "EIN: 99-0012345"],
                                   3: ["NEVADA", "DRIVER LICENSE", "FN SAMPLE", "LN PERSON",
                                       "ISSUED: 01/01/2020", "EXP: 01/01/2030"]}.items()}
        fields, checks, _ = recognition.extract_case(docs, texts, date(2026, 11, 26))
        result = {field["key"]: field["value"] for field in fields}
        self.assertTrue(all(not result[key] for key in ("company.name", "company.ein", "company.address")))
        self.assertEqual(result["company.state"], "CA")  # the filing authority has independent subject evidence
        # 公司主体冲突时身份字段等待确认；FN/LN+EXP 标签已确认 AAMVA 版式，
        # 不再产生 layout_unknown，但真实的期限超限（10 年 > 8 年）仍拦截。
        identity = {field["key"]: field for field in fields}
        self.assertEqual(identity["officer.name"]["status"], "ownership_review")
        self.assertEqual(identity["officer.id_issue"]["status"], "ownership_review")
        codes = {item["code"] for item in checks}
        self.assertIn("document_term_exceeded", codes)
        self.assertIn("identity_company_review", codes)
        self.assertNotIn("layout_unknown", codes)
        self.assertTrue({"evidence_conflict"}.issubset(codes))


class ArkansasLayoutTest(TestCase):
    """阿肯色编号栏版式的回归（对应真实任务 238：栏号当标签、标签与值垂直堆叠）。

    栏号 1+姓氏连写、4AISS/4BEXP 与日期上下排列、DOB 被误读为 00B 与日期粘连、
    DLN 与证件号连写、15SEX/16HGT/18EYES 与值分行、栏号 8 与门牌粘连（双读法冲突）、
    城市州邮编被读成 CITY/ST.ZIP-ZIP4。
    """

    @staticmethod
    def arkansas_front():
        # 布局与真实样本一致：标签列 x≈0.39/0.54/0.61，值在标签正下方同列。
        plan = [
            ("ARKANSAS", .16, .365), ("DRIVER LICENSE", .44, .362),
            ("NOT FOR", .73, .361), ("FEDERAL ID", .69, .373),
            ("9CLASS D", .61, .393),
            ("DLN123456789 00B01/14/1997", .39, .408),
            ("1NOONER", .39, .436), ("ERYNNASHLEY", .39, .453),
            ("8454 TIMBERRIDGECIR", .39, .485), ("SHERDANAR72150-1234", .40, .498),
            ("4AISS", .39, .518), ("06/12/2020", .41, .531),
            ("4BEXP", .54, .516), ("01/14/2027", .56, .529),
            ("15SEX", .39, .550), ("16HGT", .47, .551), ("18EYES", .56, .550),
            ("F", .41, .565), ("5'-05\"", .49, .563), ("BLU", .58, .562),
        ]
        return [recognition.demo.Region(text, 1, (x, y, x + .20, y + .014)) for text, x, y in plan]

    def classified(self, rows):
        return recognition.intake_rules.classify(rows, "front.jpg")[:3]

    def test_numbered_layout_routes_as_aamva_with_vertical_date_pairing(self):
        rows = self.arkansas_front()
        kind, fields, route = self.classified(rows)
        self.assertEqual((kind, route["rule"], route.get("reason")), ("license", "manual", "aamva_layout"))
        front = {"kind": kind, "fields": fields, "rows": rows}
        recognition.sorting_identity.inspect(front, None)
        # 签发与到期按 4AISS/4BEXP 标签的正下方日期行配对（不按出现顺序猜）。
        self.assertEqual(front["fields"]["issue"][0], "2020-06-12")
        self.assertEqual(front["fields"]["expiry"][0], "2027-01-14")

    def test_dob_misread_label_and_id_number_pair_with_located_rows(self):
        rows = self.arkansas_front()
        kind, original, route = self.classified(rows)
        docs = [{"id": 1, "role": "primary", "filename": "front.jpg"}]
        texts = {1: {"rows": [[r.text, 1, list(r.location)] for r in rows], "pages": ["text"]}}
        fields, _, _ = recognition.extract_case(docs, texts, today=date(2026, 11, 28))
        found = {field["key"]: field for field in fields}
        # DOB 被读成 00B 与日期粘连：按标签配对；DLN 行产出唯一证件号词。
        # 名与中间名虽连写，但姓、名和 DOB/号码均有可定位来源，可直接填入。
        dob = found["person.dob"]
        self.assertEqual((dob["value"], dob["status"]), ("1997-01-14", "extracted"))
        self.assertEqual(len(dob["sources"]), 1)
        number = found["person.id_number"]
        self.assertEqual((number["value"], number["status"]), ("N123456789", "extracted"))
        self.assertEqual(len(number["sources"]), 1)
        last = found["person.last_name"]
        self.assertEqual((last["value"], last["status"]), ("NOONER", "extracted"))
        self.assertEqual(len(last["sources"]), 1)

    def test_detail_labels_below_values_and_glued_street_yield_candidates(self):
        rows = self.arkansas_front()
        from backend.app.services.sorting_identity import driver_details
        original = {"jurisdiction": ("AR", [rows[0]])}
        details = {key: value for key, value, refs in driver_details(rows, original)}
        # 编号详情标签与值分行：标签行+值行配对。
        self.assertEqual(details.get("sex"), "F")
        self.assertEqual(details.get("height"), "505")
        self.assertEqual(details.get("eyes"), "BLU")
        # 栏号 8 与门牌粘连无法区分：剥离读法与整串读法都产出候选（冲突转人工）。
        addresses = [value for key, value, refs in driver_details(rows, original) if key == "person_address"]
        self.assertEqual(len(addresses), 2)
        self.assertNotEqual(addresses[0], addresses[1])

    def test_independent_arkansas_sample_applies_same_rules(self):
        # 独立证件样本：不同城市与常规城市行形态；栏号 8 粘连与双读法冲突同样适用。
        plan = [
            ("ARKANSAS", .16, .365), ("DRIVER LICENSE", .44, .362),
            ("9CLASS C", .61, .393),
            ("DLN999888777 00B05/22/1990", .39, .408),
            ("1LAKEWOOD", .39, .436), ("JORDANALEX", .39, .453),
            ("83722 PINEBLUFFCIR", .39, .485), ("ELDORADO AR 71730", .40, .498),
            ("4AISS", .39, .518), ("02/15/2018", .41, .531),
            ("4BEXP", .54, .516), ("02/15/2026", .56, .529),
        ]
        rows = [recognition.demo.Region(text, 1, (x, y, x + .20, y + .014)) for text, x, y in plan]
        kind, fields, route = self.classified(rows)
        self.assertEqual((kind, route.get("reason")), ("license", "aamva_layout"))
        front = {"kind": kind, "fields": fields, "rows": rows}
        recognition.sorting_identity.inspect(front, None)
        self.assertEqual(front["fields"]["issue"][0], "2018-02-15")
        self.assertEqual(front["fields"]["expiry"][0], "2026-02-15")
        from backend.app.services.sorting_identity import driver_details
        addresses = [value for key, value, refs in driver_details(rows, {"jurisdiction": ("AR", [rows[0]])})
                     if key == "person_address"]
        # 城市行常规形态直接解析；栏号 8 粘连保持双读法（冲突转人工对照原件）。
        self.assertEqual(len(addresses), 2)
        self.assertTrue(all(value.endswith("ELDORADO AR 71730") for value in addresses))


class NorthCarolinaLayoutTest(TestCase):
    """北卡编号栏与日期同行连写的回归（对应真实任务 241，档案 Z2026112863014232）。

    实测样本：栏号+标签+日期被 OCR 整体连读（4AISS 06/15/2018、4BEXP 01/31/2025、
    3DOB06/15/1985），4DDLN 与号码行上下相邻，栏号 2 与名字同行（2 ERIC VERNON）、
    上方同列行为姓氏（CAHOON）。
    """

    @staticmethod
    def carolina_front():
        plan = [
            ("NORTH CAROLINA", .19, .385), ("DRIVER LICENSE", .52, .385),
            ("NOT FOR FEDERAL IDENTIFICATION", .44, .409),
            ("000038132226", .42, .436), ("3DOB06/15/1985", .615, .432),
            ("4DDLN", .37, .440), ("4BEXP 01/31/2025", .615, .448),
            ("CAHOON", .385, .467), ("2 ERIC VERNON", .37, .481),
            ("8319EMAIN ST", .37, .497), ("WASHINGTON,NC27889-5036", .385, .508),
            ("9CLASS C", .371, .546), ("15SEXM", .374, .570), ("18EYESBLU", .47, .569),
            ("16HGT5'-10", .372, .580), ("4AISS 06/15/2018", .37, .599),
        ]
        return [recognition.demo.Region(text, 1, (x, y, x + .22, y + .014)) for text, x, y in plan]

    def test_fused_label_and_date_on_same_row_fills_both_dates(self):
        # 脱敏复现：修复前两行连写导致签发/到期双双落空；修复后分别填入并可定位。
        rows = self.carolina_front()
        kind, fields, route = recognition.intake_rules.classify(rows, "front.jpg")[:3]
        self.assertEqual((kind, route.get("reason")), ("license", "aamva_layout"))
        self.assertEqual(fields["issue"][0], "2018-06-15")
        self.assertEqual(fields["expiry"][0], "2025-01-31")
        # 各自的日期行即证据行。
        issue_row = next(r for r in rows if "4AISS" in r.text)
        expiry_row = next(r for r in rows if "4BEXP" in r.text)
        self.assertIn(issue_row, fields["issue"][1])
        self.assertIn(expiry_row, fields["expiry"][1])

    def test_holder_from_field_two_row_and_surname_above(self):
        rows = self.carolina_front()
        docs = [{"id": 1, "role": "primary", "filename": "front.jpg"}]
        texts = {1: {"rows": [[r.text, 1, list(r.location)] for r in rows], "pages": ["text"]}}
        fields, checks, _ = recognition.extract_case(docs, texts, today=date(2026, 11, 28))
        found = {field["key"]: field for field in fields}
        # 栏 2 行拆名/中间名，上方同列行是姓氏；归属确认后全部 person 字段带源填入。
        self.assertEqual(found["person.first_name"]["value"], "ERIC")
        self.assertEqual(found["person.middle_name"]["value"], "VERNON")
        self.assertEqual(found["person.last_name"]["value"], "CAHOON")
        self.assertEqual(found["officer.name"]["status"], "extracted")
        # 证件号：数字行与 4DDLN 标签行相邻（号码栏定位）；文档识别码行不误入。
        self.assertEqual(found["person.id_number"]["value"], "000038132226")
        self.assertEqual(found["person.id_number"]["status"], "extracted")

    def test_dd_row_and_unlabeled_number_stay_review_only(self):
        # 反例：文档识别码行（5DD 前缀）与无标签号码行不自动填入，只留复核线索。
        plan = [("NORTH CAROLINA", .19, .385), ("DRIVER LICENSE", .52, .385),
                ("9CLASS C", .37, .55), ("5DD 0023035551", .37, .60),
                ("7701198844", .60, .60)]
        rows = [recognition.demo.Region(text, 1, (x, y, x + .22, y + .014)) for text, x, y in plan]
        docs = [{"id": 1, "role": "primary", "filename": "front.jpg"}]
        texts = {1: {"rows": [[r.text, 1, list(r.location)] for r in rows], "pages": ["text"]}}
        fields, checks, _ = recognition.extract_case(docs, texts, today=date(2026, 11, 28))
        found = {field["key"]: field for field in fields}
        self.assertFalse(found["person.id_number"]["value"])
        self.assertIn(found["person.id_number"]["status"], ("ownership_review", "unextracted"))


class TexasLayoutTest(TestCase):
    """德州编号栏版式的回归（对应截图档案：栏 2 与名连写、标签与值分框）。

    合成样本沿用真实版式结构：4DDL 号码标签在左、号码在右；3DOB/15SEX/18EYES
    标签与值各占独立框；栏 2 名区整词粘连、姓氏行无栏号 1；9CLASS 只读到标签。
    值均为合成，不含真实证件信息。
    """

    @staticmethod
    def texas_front():
        plan = [
            ("TEXAS", .215, .354, .070), ("DRIVER LICENSE", .514, .407, .180),
            ("4DDL", .379, .442, .058), ("D12345678", .451, .437, .112),
            ("4AISS", .381, .463, .075), ("01/02/2024", .438, .459, .108),
            ("4BEXP", .629, .463, .075), ("01/02/2030", .694, .460, .115),
            ("3DOB", .381, .482, .075), ("01/02/1990", .449, .478, .120),
            ("MORENO", .379, .499, .060), ("2JORDANALEXIS", .381, .515, .162),
            ("16HGT 5'-09\"", .417, .601, .144),
            ("15SEX", .568, .605, .052), ("F", .635, .606, .018),
            ("18EYES", .661, .604, .079), ("BRO", .730, .602, .072),
            ("9CLASS", .661, .444, .065),
        ]
        return [recognition.demo.Region(text, 1, (x, y, x + w, y + .016))
                for text, x, y, w in plan]

    def test_glued_second_column_and_split_value_boxes_fill_person_fields(self):
        rows = self.texas_front()
        kind, fields, route = recognition.intake_rules.classify(rows, "front.jpg")[:3]
        self.assertEqual((kind, route.get("reason")), ("license", "aamva_layout"))
        docs = [{"id": 1, "role": "primary", "filename": "front.jpg"}]
        texts = {1: {"rows": [[r.text, 1, list(r.location)] for r in rows], "pages": ["text"]}}
        result, checks, documents = recognition.extract_case(docs, texts, today=date(2026, 11, 28))
        found = {field["key"]: field for field in result}
        # 栏 2 名区整词粘连仍可确认持证人（姓在正上方同列），细分名/中间名不猜。
        self.assertEqual(found["officer.name"]["value"], "JORDANALEXIS MORENO")
        self.assertEqual(found["person.last_name"]["value"], "MORENO")
        self.assertEqual(found["person.first_name"]["value"], "")
        self.assertEqual(found["person.middle_name"]["value"], "")
        # 标签与值分框：号码/出生日期/性别/身高/瞳色都能按栏位定位后自动填入。
        self.assertEqual(found["person.id_number"]["value"], "D12345678")
        self.assertEqual(found["person.id_number"]["status"], "extracted")
        self.assertGreaterEqual(len(found["person.id_number"]["sources"]), 2)
        self.assertEqual(found["person.dob"]["value"], "1990-01-02")
        self.assertEqual(found["person.id_state"]["value"], "TX")
        self.assertEqual(found["person.sex"]["value"], "F")
        self.assertEqual(found["person.height"]["value"], "509")
        self.assertEqual(found["person.eyes"]["value"], "BRO")
        self.assertFalse(any(field["status"] == "ownership_review"
                             for field in result if field["key"].startswith("person.")))
        # 只读到标签、没有值的栏位保持空值，转待复核，不按位置猜值。
        self.assertEqual(found["person.id_class"]["value"], "")
        self.assertEqual(found["person.id_class"]["status"], "unextracted")



class ArkansasNameRereadTest(TestCase):
    """阿肯色名区粘连局部重读的回归（对应任务 238：ERYNNASHLEY 两词粘连）。

    整页 OCR 把名与中间名读成无空格单词；持证人缺失导致归属无法确认。
    修复后对姓名区域放大局部重读，分出多词即组装持证人（细分名/中间名仍待复核），
    坐标映射回原图，额外耗时记录在文档结果。
    """

    @staticmethod
    def front_with_fused_name(tmp):
        from PIL import Image
        plan = [
            ("ARKANSAS", .16, .365), ("DRIVER LICENSE", .44, .362),
            ("9CLASS D", .61, .393), ("DLN123456789 00B01/14/1997", .39, .408),
            ("1NOONER", .39, .436), ("ERYNNASHLEY", .39, .453),
            ("4AISS", .39, .518), ("06/12/2020", .41, .531),
            ("4BEXP", .54, .516), ("01/14/2027", .56, .529),
        ]
        rows = [recognition.demo.Region(text, 1, (x, y, x + .20, y + .014)) for text, x, y in plan]
        # 生成与行布局一致的合成原图：姓名区书写为两个词。
        image = Image.new("RGB", (1000, 1400), "white")
        from PIL import ImageDraw
        draw = ImageDraw.Draw(image)
        for text, x, y in plan:
            draw.text((x * 1000, y * 1400 - 24), text.replace("ERYNNASHLEY", "ERYN NASHLEY"), fill="black")
        path = tmp / "front.jpg"
        image.save(path)
        return rows, path

    def test_reread_splits_fused_name_and_composes_holder(self):
        from backend.tests.tempdir import temporary_directory
        temporary = temporary_directory()
        self.addCleanup(temporary.cleanup)
        rows, path = self.front_with_fused_name(Path(temporary.name))
        kind, fields, route = recognition.intake_rules.classify(rows, "front.jpg")[:3]
        front = {"kind": kind, "fields": fields, "rows": rows}
        recognition.sorting_identity.inspect(front, None)
        self.assertNotIn("holder", front["fields"])

        class Engine:
            def __call__(self, image):
                # 模拟局部重读结果：名区一框两词（框坐标为裁剪 3 倍空间，映射回原图后落在名行带内）。
                return [[[[50.0, 147.0], [400.0, 147.0], [400.0, 160.0], [50.0, 160.0]], "ERYN NASHLEY", 0.9]], None

        elapsed = recognition.sorting_identity.reread_fused_name(front, path, Engine())
        self.assertIsNotNone(elapsed)
        holder = front["fields"].get("holder")
        self.assertTrue(holder and len(holder[0].split()) >= 2)
        self.assertIn("NOONER", holder[0])
        self.assertTrue(all(isinstance(r, recognition.demo.Region) for r in holder[1]))


class AttachmentTypeRulesTest(TestCase):
    """未分类材料的正文规则：地址核验截图与旋转驾照背面可确认类型。"""

    @staticmethod
    def rows(lines):
        return [recognition.demo.Region(text, 1, i) for i, text in enumerate(lines, 1)]

    def test_address_verification_capture_gets_its_own_type(self):
        from backend.app.services import sorting_attachments
        rows = self.rows(["Results:", "Analysis:", "Address is present in USPS data",
                          "Found 1 valid address", "Valid address:", "Raw Output", "Analyzed Output"])
        self.assertEqual(sorting_attachments.classify(rows, "other"), "address_check")

    def test_rotated_license_back_is_detected_by_two_back_markers(self):
        from backend.app.services import sorting_attachments
        rows = self.rows(["Allergic reaction", "RESTRICTIONS · A-With corrective lenses; B-LOFS 21 or over",
                          "EV.10/10/2916", "NON"])
        self.assertEqual(sorting_attachments.classify(rows, "identity_uncertain"), "license_back")

    def test_california_approval_notice_beats_incidental_statement_heading(self):
        rows = self.rows([
            "California Secretary of State",
            "Business Programs Division",
            "Example Company LLC",
            "Initial Business Filing Approved",
            "October 29, 2026",
            "Limited Liability Company - CA",
            "Corporations and limited liability companies must file a Statement of Information within 90 days.",
        ])
        kind, _, route, _ = recognition.intake_rules.classify(rows, "Example Company LLC——申请通知书.pdf")
        self.assertEqual(kind, "application_notice")
        self.assertEqual(route["reason"], "filing_header")

    def test_real_statement_heading_still_means_statement(self):
        rows = self.rows(["STATE OF CALIFORNIA", "STATEMENT OF INFORMATION", "Example Company LLC"])
        kind, _, _, _ = recognition.intake_rules.classify(rows, "information-statement.pdf")
        self.assertEqual(kind, "statement")

    def test_back_filename_wins_over_aamva_front_route(self):
        rows = self.rows([
            "GEORGIA", "DRIVER'S LICENSE", "10001467104",
            "RESTRICTIONS: B-Corrective lenses required", "ENDORSEMENTS: NONE",
        ])
        kind, _, route, _ = recognition.intake_rules.classify(rows, "法人驾照反面.jpg")
        self.assertEqual(kind, "license_back")
        self.assertEqual(route["reason"], "license_back")

    def test_sparse_back_keeps_back_type_instead_of_becoming_license(self):
        rows = self.rows(["0060101283369224", "D Operator DL", "Class:", "Restrictions:", "DRIVER'S LICENSE"])
        kind, _, route, _ = recognition.intake_rules.classify(rows, "法人驾照反面.jpg")
        self.assertEqual(kind, "license_back")
        self.assertEqual(route["reason"], "license_back")

    def test_front_filename_wins_when_front_also_mentions_restrictions(self):
        rows = self.rows(["VIRGINIA", "DRIVER'S LICENSE", "FN NORA", "LN BROOKS",
                          "DLN123456789", "DOB 01/02/1980", "RESTRICTIONS: corrective lenses"])
        kind, _, _, _ = recognition.intake_rules.classify(rows, "法人驾照正面.jpg")
        self.assertEqual(kind, "license")

    def test_single_word_image_stays_unclassified(self):
        from backend.app.services import sorting_attachments
        self.assertEqual(sorting_attachments.classify(self.rows(["PLACEHOLDER"]), "other"), "other")

    def test_standard_attachment_names_need_content_guards(self):
        from backend.app.services import sorting_attachments

        street = "SAMPLE LLC——地址街景.png"
        report = "SAMPLE LLC——法人信誉报告.pdf"
        self.assertEqual(sorting_attachments.classify(self.rows(["金"]), "other", street), "street_view")
        self.assertEqual(sorting_attachments.classify([], "other", report), "credit_report")
        self.assertEqual(
            sorting_attachments.classify(
                self.rows(["TRANSUNION CREDIT REPORT", "CREDIT SCORE", "ACCOUNT HISTORY", "SAMPLE LLC"]),
                "other", report),
            "credit_report",
        )
        # 明确的其他材料正文优先于通用附件名。
        self.assertEqual(
            sorting_attachments.classify(
                self.rows(["INTERNAL REVENUE SERVICE", "EIN: 12-3456789", "CREDIT ACCOUNT", "SAMPLE LLC"]),
                "other", report),
            "other",
        )
        self.assertEqual(
            sorting_attachments.classify(
                self.rows(["CALIFORNIA DRIVER LICENSE", "DL D1234567", "DOB 03/04/1988"]),
                "other", street),
            "other",
        )
        self.assertEqual(
            sorting_attachments.classify(
                self.rows(["ARTICLES OF ORGANIZATION", "ENTITY NAME: SAMPLE LLC"]), "other", street),
            "other",
        )
        self.assertEqual(
            sorting_attachments.classify(
                self.rows(["CREDIT SCORE", "ACCOUNT HISTORY", "SAMPLE LLC"]), "other", street),
            "other",
        )
        # 房源链接是街景截图的常见来源，不能把标准街景名抢成房产信息。
        self.assertEqual(
            sorting_attachments.classify(
                self.rows(["ZILLOW.COM", "123 MAIN ST", "SAMPLE LLC"]), "other", street),
            "street_view",
        )
        # 非街景名下依然按链接证据归房产信息。
        self.assertEqual(
            sorting_attachments.classify(
                self.rows(["ZILLOW.COM", "SAMPLE LLC"]), "other", "SAMPLE LLC——查重.png"),
            "property_info",
        )

    def test_standalone_address_screenshot_filenames_without_ocr(self):
        from backend.app.services import sorting_attachments

        self.assertEqual(sorting_attachments.classify([], "other", "样例 LLC——查重.png"), "search_capture")
        self.assertEqual(sorting_attachments.classify([], "other", "样例 LLC——地址查验.png"), "address_check")
        self.assertEqual(sorting_attachments.classify([], "other", "样例 LLC——街景.png"), "street_view")
        self.assertEqual(sorting_attachments.classify([], "other", "样例 LLC——房产信息.png"), "property_info")
        self.assertEqual(sorting_attachments.sheet_kind_from_filename("样例 LLC——查重.png"), "duplicate_check")
        self.assertEqual(sorting_attachments.sheet_kind_from_filename("样例 LLC——地址查验.png"), "smarty")
        self.assertEqual(sorting_attachments.sheet_kind_from_filename("样例 LLC——街景.png"), "street_view")
        self.assertIsNone(sorting_attachments.sheet_kind_from_filename("样例 LLC——公司章程.pdf"))

    def test_nameless_credit_report_is_retained_when_ocr_has_no_rows(self):
        doc = {"id": 1, "role": "primary", "filename": "SAMPLE LLC——法人信誉报告.pdf",
               "path": "report.pdf", "mime": "application/pdf"}
        _, _, documents = recognition.extract_case([doc], {}, originals=None)
        self.assertEqual(documents[1]["doc_type"], "credit_report")

    def test_sorting_uses_street_filename_before_empty_image_fallback(self):
        from backend.app.services import material_sorting

        doc = {"id": 1, "filename": "SAMPLE LLC——地址街景.png", "path": "SAMPLE LLC——地址街景.png"}
        readings = material_sorting.readings(doc, {"rows": [], "pages": []})
        self.assertEqual(readings["kind"], "street_view")


class SheetImageContentTest(TestCase):
    def test_search_result_screenshot_overrides_misleading_street_column(self):
        rows = [recognition.demo.Region("Found 0 companies", 1, 1),
                recognition.demo.Region("Advanced Options", 1, 2),
                recognition.demo.Region("Search Google for 75545 Highway 111", 1, 3)]
        self.assertEqual(sorting_attachments.sheet_image_kind(rows, "street_view"),
                         ("duplicate_check", "content_search_capture"))

    def test_real_street_view_text_keeps_street_view(self):
        rows = [recognition.demo.Region("Google Maps", 1, 1),
                recognition.demo.Region("Street View", 1, 2)]
        self.assertEqual(sorting_attachments.sheet_image_kind(rows, "street_view")[0], "street_view")
        self.assertEqual(sorting_attachments.sheet_image_kind(rows, "duplicate_check")[0], "street_view")


class LabelledPortraitTest(TestCase):
    def test_real_portrait_evidence_can_override_text_without_overriding_identity(self):
        from backend.app.services import sorting_photos

        fixtures = [
            ("法人照片.jpg", [], "person_photo"),
            ("法人照片.jpg", ["SAMPLE WATERMARK"], "person_photo"),
            ("unmarked.jpg", ["SAMPLE WATERMARK"], "person_photo"),
            ("unmarked.jpg", ["SAMPLE WATERMARK", "LINE 2", "LINE 3", "LINE 4", "LINE 5", "LINE 6"], "person_photo"),
            ("unmarked.jpg", [f"LINE {index}" for index in range(1, 14)], "person_photo"),
            ("法人照片.jpg", ["CALIFORNIA DRIVER LICENSE", "DL D1234567", "DOB 03/04/1988"], "license"),
            ("法人照片.jpg", ["4dDLN D1234567"], "other"),
            ("法人照片.jpg", ["RESTRICTIONS: NONE", "ENDORSEMENTS: NONE"], "license_back"),
        ]
        for name, lines, expected in fixtures:
            with (self.subTest(lines=lines),
                  patch.object(sorting_photos, "_face_signal", return_value="strong"),
                  patch.object(sorting_identity, "barcode", return_value=None)):
                doc = {"id": 1, "role": "primary", "filename": name, "path": "image.jpg"}
                raw = {"rows": [[text, 1, index] for index, text in enumerate(lines, 1)], "pages": ["image"]}
                _, _, output = recognition.extract_case([doc], {1: raw}, originals=Path("."))
                self.assertEqual(output[1]["doc_type"], expected)

    def test_names_match_detail_and_standard_export(self):
        labels = {
            "search_capture": "查重", "address_check": "地址查验", "street_view": "地址街景",
            "license_back": "法人驾照反面", "credit_report": "法人信誉报告", "person_photo": "法人照片",
            "property_info": "房产信息", "articles": "公司章程", "application_notice": "申请通知书",
            "statement": "信息申报表", "ssn_record": "ssn",
        }
        for kind, label in labels.items():
            self.assertEqual(recognition.TYPES[kind], label)
            self.assertEqual(recognition.demo.attachment_name("SAMPLE LLC", kind, ".pdf"),
                             f"SAMPLE LLC——{label}.pdf")
        self.assertEqual(recognition.TYPES["license"], "驾照")
        self.assertEqual(recognition.demo.attachment_name("SAMPLE LLC", "license", ".JPG"),
                         "SAMPLE LLC——法人驾照正面.jpg")
        self.assertEqual(recognition.demo.attachment_name("SAMPLE LLC", "ein_notice", ".PDF"),
                         "SAMPLE LLC——ein.pdf")


class LicenseBackPairingTest(TestCase):
    FRONT = ["CALIFORNIA DRIVER LICENSE", "DL D1234567", "DOB 03/04/1988", "ISS 03/04/2023",
             "EXP 03/04/2027", "FN AVERY", "LN SAMPLE"]

    def run_case(self, *, status="decoded", back_id="D1234567", front_count=1, back_rows=None,
                 front_lines=None, extras=(), portrait=False):
        docs = [{"id": index, "role": "primary", "filename": f"驾照正面{index}.jpg",
                 "path": f"front-{index}.jpg"} for index in range(1, front_count + 1)]
        docs.append({"id": 9, "role": "primary", "filename": "驾照反面.jpg", "path": "back.jpg"})
        texts = {}
        for doc in docs[:-1]:
            given = "AVERY" if doc["id"] == 1 else "BERRY"
            lines = list(front_lines) if front_lines else [text.replace("AVERY", given) for text in self.FRONT]
            texts[doc["id"]] = {"rows": [[text, 1, (0.1, 0.1 + i * 0.04, 0.8, 0.14 + i * 0.04)]
                                         for i, text in enumerate(lines)], "pages": ["image"]}
        rows = ["RESTRICTIONS: NONE", "ENDORSEMENTS: NONE"] if back_rows is None else back_rows
        texts[9] = {"rows": [[text, 1, (0.1, 0.1 + i * 0.04, 0.8, 0.14 + i * 0.04)]
                             for i, text in enumerate(rows)], "pages": ["image"]}
        for extra in extras:
            doc = {"id": extra["id"], "role": "primary", "filename": extra["filename"],
                   "path": extra["path"]}
            docs.append(doc)
            texts[doc["id"]] = {"rows": [
                [text, 1, (0.1, 0.1 + i * 0.04, 0.8, 0.14 + i * 0.04)]
                for i, text in enumerate(extra.get("lines", []))
            ], "pages": ["image"]}

        def inspect(back, path):
            if path is None:
                return
            back["barcode_status"] = status
            if status == "decoded":
                back["_id_number"] = (back_id, [recognition.demo.Region("", 1, (.1, .1, .5, .2))])
                back["_barcode_record"] = {
                    "state": "CA", "id_number": back_id, "first": "AVERY", "last": "SAMPLE",
                    "dob": "1988-03-04", "issue": "2023-03-04", "expiry": "2027-03-04",
                }
        with patch.object(sorting_identity, "inspect", side_effect=inspect), \
                patch("backend.app.services.sorting_photos._face_signal", return_value="strong" if portrait else "none"):
            return recognition.extract_case(docs, texts, today=date(2026, 11, 28),
                                            originals=Path("."))

    def test_successful_back_barcode_pairs_the_unique_front(self):
        fields, checks, documents = self.run_case()
        values = {field["key"]: field for field in fields}
        self.assertTrue(documents[9]["license_pair"])
        self.assertEqual(values["person.id_number"]["value"], "D1234567")
        self.assertFalse(any(check["code"] == "license_back_review" for check in checks))

    def test_two_fronts_make_back_pairing_non_unique(self):
        _, checks, documents = self.run_case(front_count=2)
        self.assertFalse(documents[9].get("license_pair"))
        self.assertTrue(any("没有唯一驾照正面" in check["message"] for check in checks
                            if check["code"] == "license_back_review"))

    def test_conflicting_back_number_is_flagged(self):
        fields, checks, documents = self.run_case(back_id="D9999999")
        number = next(field for field in fields if field["key"] == "person.id_number")
        self.assertFalse(documents[9].get("license_pair"))
        self.assertTrue(any(check["code"] == "license_back_conflict" for check in checks))
        self.assertEqual(number["status"], "conflict")

    def test_matching_number_and_dates_pair_despite_front_name_ocr_shift(self):
        mismatch = [line.replace("AVERY", "SHIFTED") for line in self.FRONT]
        _, checks, documents = self.run_case(front_lines=mismatch)
        self.assertTrue(documents[9]["license_pair"])
        self.assertTrue(any(check["code"] == "license_holder_review" for check in checks))

    def test_number_leading_zero_difference_is_the_same_id(self):
        front = [line.replace("D1234567", "011377125") for line in self.FRONT]
        fields, checks, documents = self.run_case(front_lines=front, back_id="11377125")
        self.assertTrue(documents[9]["license_pair"])
        self.assertFalse(any(check["code"] == "license_back_conflict" for check in checks))
        number = next(field for field in fields if field["key"] == "person.id_number")
        self.assertEqual(number["value"], "011377125")

    def test_unique_paired_identity_links_ssn_photo_but_not_multiple_fronts(self):
        extras = [
            {"id": 10, "filename": "SAMPLE LLC——ssn.txt", "path": "ssn.txt",
             "lines": ["FULL NAME: AVERY SAMPLE", "DOB 03/04/1988", "SSN 123-45-6789"]},
            {"id": 11, "filename": "SAMPLE LLC——法人照片.jpg", "path": "photo.jpg"},
        ]
        _, _, documents = self.run_case(extras=extras, portrait=True)
        self.assertTrue(documents[10]["person_link"])
        self.assertTrue(documents[11]["person_link"])
        self.assertTrue(documents[10]["person_link_sources"])

        _, _, multiple = self.run_case(front_count=2, extras=extras, portrait=True)
        self.assertNotIn("person_link", multiple[10])
        self.assertNotIn("person_link", multiple[11])

    def test_unique_complete_front_links_person_materials_without_barcode(self):
        extras = [
            {"id": 10, "filename": "SAMPLE LLC——ssn.txt", "path": "ssn.txt",
             "lines": ["FULL NAME: AVERY SAMPLE", "DOB 03/04/1988", "SSN 123-45-6789"]},
            {"id": 11, "filename": "SAMPLE LLC——法人照片.jpg", "path": "photo.jpg"},
        ]
        _, _, documents = self.run_case(status="not_read", extras=extras, portrait=True)
        self.assertTrue(documents[10]["person_link"])
        self.assertTrue(documents[11]["person_link"])
        self.assertNotIn("license_pair", documents[9])

    def test_ssn_fuzzy_name_match_records_basis_without_widening_date_match(self):
        extras = [
            {"id": 10, "filename": "SAMPLE LLC——ssn.txt", "path": "ssn.txt",
             "lines": ["FULL NAME: AVERY SAMQLE", "DOB 03/04/1988", "SSN 123-45-6789"]},
        ]
        _, _, documents = self.run_case(status="not_read", extras=extras)
        self.assertTrue(documents[10]["person_link"])
        self.assertEqual(documents[10]["person_link_basis"], "fuzzy_person_match")
        self.assertGreater(documents[10]["person_link_confidence"], .85)
        bad_dob = [
            {"id": 10, "filename": "SAMPLE LLC——ssn.txt", "path": "ssn.txt",
             "lines": ["FULL NAME: AVERY SAMPLE", "DOB 03/05/1988", "SSN 123-45-6789"]},
        ]
        _, _, documents = self.run_case(status="not_read", extras=bad_dob)
        self.assertFalse(documents[10]["person_link"])
        self.assertEqual(documents[10]["person_link_basis"], "dob_mismatch")

    def test_sparse_empty_back_does_not_create_front_date_errors(self):
        _, checks, documents = self.run_case(status="not_read", back_rows=[])
        codes = [check["code"] for check in checks]
        issue_codes = [code for code in codes if "issue_unreadable" in code]
        expiry_codes = [code for code in codes if "expiry_unreadable" in code]
        self.assertEqual(issue_codes, [])
        self.assertEqual(expiry_codes, [])
        self.assertTrue(any(check["code"] == "license_back_review" for check in checks))
        self.assertEqual(documents[9]["license_pair_candidate"], 1)
        self.assertNotIn("license_pair", documents[9])
        self.assertEqual(documents[9]["doc_type"], "license_back")

    def test_unreadable_back_only_uses_unique_front_with_located_number(self):
        _, checks, documents = self.run_case(status="not_read", front_count=2)
        self.assertNotIn("license_pair_candidate", documents[9])
        missing_number = [line for line in self.FRONT if not line.startswith("DL ")]
        _, _, documents = self.run_case(status="not_read", front_lines=missing_number)
        self.assertNotIn("license_pair_candidate", documents[9])
        self.assertTrue(any(check["code"] == "license_back_review" for check in checks))


class BarcodePreprocessingTest(TestCase):
    def test_rotated_low_contrast_pdf417_is_recovered(self):
        from PIL import Image
        import zxingcpp

        payload = ("ANSI 636014080002DL00410088\nDAQD1234567\nDCSAMPLE\nDACAVERY\n"
                   "DBB03041988\nDBD03042023\nDBA03042027\nDAJCA\n")
        code = zxingcpp.write_barcode(
            zxingcpp.BarcodeFormat.PDF417, payload, width=580, height=200)
        with temporary_directory() as directory:
            path = Path(directory) / "back.png"
            image = Image.fromarray(code).convert("L").resize((232, 80))
            image.point(lambda value: 205 + int(value * .19)).rotate(90, expand=True).save(path)
            result = sorting_identity.barcode(path, retries=True, include_record=True)
        self.assertEqual(result[0], "D1234567")
        self.assertEqual(result[2], "CA")
