"""公司候选归一化、主体冲突作用域、人工采用和模型复核的合成回归。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase

from backend.app.agents import field_review
from backend.app.agents.recognition import Candidate, Evidence
from backend.app.services import company_name, demo, field_confidence, intake_rules, local_recognition as recognition, sorting_subject


def boxes(lines):
    return [[text, 1, (.05, round(.02 + index * .04, 3), .9, round(.05 + index * .04, 3))]
            for index, text in enumerate(lines)]


def documents(*names):
    return [{"id": index, "filename": name, "role": "primary", "path": name}
            for index, name in enumerate(names, 1)]


def texts(*rows):
    return {index: {"rows": boxes(values), "pages": ["pdf_text"]}
            for index, values in enumerate(rows, 1)}


def company_field(fields):
    return next(field for field in fields if field["key"] == "company.name")


class CompanyCandidateReviewTest(TestCase):
    def test_three_files_merge_ocr_variants_and_keep_three_independent_sources(self):
        docs = documents("articles.pdf", "statement.pdf", "ein.pdf")
        case_texts = texts(
            ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
             "ENTITY NAME: FOURTH AVENUE HOLDINGS LLC", "ENTITY NAME: FOURTH AVENUE HOLDINGS L.L.C."],
            ["CALIFORNIA SECRETARY OF STATE", "STATEMENT OF INFORMATION",
             "LLC NAME: FOURTH-AVENUE HOLDINGS L L C", "ENTITY NO: B2026471323"],
            ["INTERNAL REVENUE SERVICE", "LEGAL NAME: F0URTH AVENUE HOLDINGS LLC", "EIN: 99-1234567"],
        )
        fields, _, _ = recognition.extract_case(docs, case_texts, originals=None)
        company = company_field(fields)
        self.assertEqual(company["status"], "extracted")
        self.assertEqual({source["document_id"] for source in company["sources"]}, {1, 2, 3})
        self.assertEqual(len(company["candidate_groups"]), 1)
        group = company["candidate_groups"][0]
        self.assertEqual(group["status"], "suggested")
        self.assertGreaterEqual(len(group["variants"]), 3)
        kinds = {variant["variant_kind"] for variant in group["variants"]}
        self.assertTrue({"format_variant", "ocr_variant"} & kinds)
        self.assertTrue(all(not source.get("rejected") for source in group["sources"]))
        self.assertTrue(all(source["page"] == 1 and source["bbox"] for source in company["sources"]))

    def test_ein_subject_block_confirms_name_and_entity_type_without_claiming_state(self):
        docs = documents("CP575.pdf")
        case_texts = texts(["IRS Notice CP575A", "Internal Revenue Service",
                            "EVERGROW COLLECTIONS INC", "EIN: 42-3646132"])
        fields, _, _ = recognition.extract_case(docs, case_texts, originals=None)
        by_key = {field["key"]: field for field in fields}
        self.assertEqual(by_key["company.name"]["value"], "EVERGROW COLLECTIONS INC")
        self.assertEqual(by_key["company.name"]["status"], "extracted")
        self.assertEqual(by_key["company.entity_type"]["value"], "Corporation")
        self.assertEqual(by_key["company.entity_type"]["status"], "extracted")
        self.assertIn("subject_block", by_key["company.name"]["sources"][0]["confidence_reasons"])
        self.assertEqual(by_key["company.state"]["value"], "")
        self.assertEqual(by_key["company.registration_no"]["value"], "")

    def test_single_low_candidate_view_uses_low_confidence_not_competing(self):
        raw = field_confidence.candidate(
            {"id": 7, "filename": "synthetic.pdf"}, "SOLO HOLDINGS INC", [demo.Region("SOLO HOLDINGS INC", 1, 1)], source=80, hard=None)
        raw["key"] = "company"
        _, groups = recognition._company_candidate_views(
            [raw], [], [raw], field_confidence.REASONS["low"])
        self.assertEqual(groups[0]["status"], "low_confidence")

    def test_new_jersey_filing_certification_is_cross_page_registration_anchor(self):
        def page_row(text, page, top):
            return [text, page, (.12, top, .78, round(top + .02, 3))]

        rows = [
            page_row("STATE OF NEW JERSEY", 1, .03),
            page_row("DEPARTMENT OF THE TREASURY", 1, .05),
            page_row("DIVISION OF REVENUE AND ENTERPRISE SERVICES", 1, .07),
            page_row("FILING CERTIFICATION (CERTIFIED COPY)", 1, .11),
            page_row("EVERGROW COLLECTIONS INC.", 1, .16),
            page_row("0451491317", 1, .18),
            page_row("NEW JERSEY DEPARTMENT OF THE TREASURY", 2, .19),
            page_row("CERTIFICATE OF INC, (PROFIT)", 2, .23),
            page_row("EVERGROW COLLECTIONS INC.", 2, .25),
            page_row("0451491317", 2, .27),
            page_row("The above-named DOMESTIC PROFIT CORPORATION was duly filed in accordance", 2, .30),
            page_row("with New Jersey State Law on 07/07/2026 and was assigned identification", 2, .32),
            page_row("number 0451491317. Following are the articles that constitute its", 2, .34),
            page_row("1. Name:", 2, .36),
            page_row("EVERGROW COLLECTIONS INC.", 2, .38),
            page_row("7. Effective Date of this filing is:", 2, .56),
            page_row("07/07/2026", 2, .58),
        ]
        regions = [demo.Region(text, page, location) for text, page, location in rows]
        kind, _, route, subtype = intake_rules.classify(regions, "CertifiedCertificate.pdf")
        self.assertEqual((kind, route["state"], route["rule"], subtype),
                         ("registration", "NJ", "manual", "registration"))
        parsed = sorting_subject.filing_certification(regions)
        self.assertEqual({key: value[0] for key, value in parsed.items()}, {
            "registration": "0451491317", "company": "EVERGROW COLLECTIONS INC.",
            "filing_date": "2026-07-07",
        })

        docs = documents("certified.pdf", "ein.pdf")
        case_texts = {
            1: {"rows": rows, "pages": ["pdf_text", "pdf_text"]},
            2: {"rows": boxes(["INTERNAL REVENUE SERVICE",
                               "LEGAL NAME: EVERGROW COLLECTIONS INC", "EIN: 42-3646132"]),
                "pages": ["pdf_text"]},
        }
        fields, _, _ = recognition.extract_case(docs, case_texts, originals=None)
        by_key = {field["key"]: field for field in fields}
        for key, value in (("company.name", "EVERGROW COLLECTIONS INC"), ("company.state", "NJ"),
                           ("company.registration_no", "0451491317"),
                           ("company.filing_date", "2026-07-07"), ("company.entity_type", "Corporation")):
            self.assertTrue(company_name.equivalent(by_key[key]["value"], value), (key, by_key[key]["value"]))
            self.assertEqual(by_key[key]["status"], "extracted", key)
        self.assertEqual({source["document_id"] for source in by_key["company.name"]["sources"]}, {1, 2})

    def test_good_standing_certified_copy_is_not_misclassified_as_formation_registration(self):
        rows = boxes(["STATE OF DELAWARE", "SECRETARY OF STATE", "CERTIFICATE OF GOOD STANDING",
                      "ENTITY NAME: SAMPLE HOLDINGS INC", "FILE NUMBER: 1234567",
                      "CERTIFIED TRUE COPY"])
        regions = [demo.Region(text, page, tuple(location)) for text, page, location in rows]
        kind, _, _, _ = intake_rules.classify(regions, "good-standing.pdf")
        self.assertNotEqual(kind, "registration")

    def test_california_certified_copies_supplies_registration_anchor(self):
        def located(text, left, top, right, bottom):
            return [text, 1, (left, top, right, bottom)]

        rows = [
            located("California Secretary of State", .2926, .0572, .7736, .0955),
            located("Business Programs Division", .118, .09, .40, .11),
            located("Certified Copies", .08, .12, .25, .14),
            located("Entity Name:", .1181, .2075, .2179, .2249),
            located("PAX TRANSIT TRADERS INC", .2272, .2075, .4493, .2248),
            located("Formed In:", .1181, .226, .20, .243),
            located("CALIFORNIA", .2272, .226, .33, .243),
            located("Entity No.:", .1181, .2436, .1997, .2610),
            located("B20260368783", .2100, .2435, .3208, .2609),
            located("Date Filed", .2875, .3485, .3655, .3659),
            located("08/12/2026", .2875, .3655, .3692, .3828),
            located("Stock Corporation - CA - General", .08, .42, .55, .44),
        ]
        regions = [demo.Region(text, page, location) for text, page, location in rows]
        kind, _, route, subtype = intake_rules.classify(regions, "synthetic.pdf")
        self.assertEqual((kind, route["state"], route["rule"], subtype),
                         ("registration", "CA", "company_ca", "registration"))

        docs = documents("certified-copies.pdf", "ein.pdf")
        case_texts = {
            1: {"rows": rows, "pages": ["pdf_text"]},
            2: {"rows": boxes(["INTERNAL REVENUE SERVICE", "LEGAL NAME: PAX TRANSIT TRADERS INC",
                               "EIN: 42-4439570"]), "pages": ["pdf_text"]},
        }
        fields, _, documents_meta = recognition.extract_case(docs, case_texts, originals=None)
        by_key = {field["key"]: field for field in fields}
        self.assertEqual(documents_meta[1]["doc_type"], "registration")
        for key, value in (("company.name", "PAX TRANSIT TRADERS INC"), ("company.state", "CA"),
                           ("company.registration_no", "B20260368783"),
                           ("company.filing_date", "2026-08-12"), ("company.entity_type", "Corporation")):
            self.assertEqual(by_key[key]["value"], value, key)
            self.assertEqual(by_key[key]["status"], "extracted", key)
        self.assertEqual({source["document_id"] for source in by_key["company.name"]["sources"]}, {1, 2})

    def test_two_files_with_different_companies_remain_archive_conflict(self):
        docs = documents("alpha.pdf", "beta.pdf")
        case_texts = texts(
            ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
             "ENTITY NAME: ALPHA HOLDINGS LLC", "ENTITY NO: B2026471323"],
            ["CALIFORNIA SECRETARY OF STATE", "STATEMENT OF INFORMATION",
             "LLC NAME: BETA HOLDINGS LLC", "ENTITY NO: B2026471999"],
        )
        fields, checks, _ = recognition.extract_case(docs, case_texts, originals=None)
        company = company_field(fields)
        self.assertEqual((company["value"], company["status"]), ("", "conflict"))
        self.assertEqual(company["conflict_scope"], "archive")
        self.assertEqual({group["hard_reason"] for group in company["candidate_groups"]},
                         {"cross_document_subject_conflict"})
        self.assertTrue(all(group["rejected"] for group in company["candidate_groups"]))
        self.assertIn("cross_document_subject_conflict",
                      {reason["code"] for reason in company["conflict_reasons"]})
        self.assertTrue(any(check["code"] == "evidence_conflict" for check in checks))

    def test_unique_registry_anchor_survives_ein_file_internal_company_conflict(self):
        docs = documents("articles.pdf", "ein.pdf")
        case_texts = texts(
            ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
             "ENTITY NAME: ALPHA HOLDINGS LLC", "ENTITY NO: B2026471323"],
            ["INTERNAL REVENUE SERVICE", "LEGAL NAME: ALPHA HOLDINGS LLC",
             "LEGAL NAME: BETA HOLDINGS LLC", "EIN: 99-1234567"],
        )
        fields, _, _ = recognition.extract_case(docs, case_texts, originals=None)
        company = company_field(fields)
        self.assertEqual(company["status"], "extracted")
        self.assertTrue(company_name.equivalent(company["value"], "ALPHA HOLDINGS LLC"))
        self.assertEqual({source["document_id"] for source in company["sources"]}, {1})
        groups = {group["value"]: group for group in company["candidate_groups"]}
        self.assertEqual(groups["ALPHA HOLDINGS LLC"]["status"], "suggested")
        self.assertEqual({source["document_id"] for source in groups["ALPHA HOLDINGS LLC"]["rejected_sources"]}, {2})
        self.assertEqual(groups["BETA HOLDINGS LLC"]["status"], "conflict")
        self.assertEqual(company["conflict_scope"], "document")

    def test_space_punctuation_suffix_and_confusable_variants_are_equivalent(self):
        self.assertTrue(company_name.equivalent("Fourth Avenue Holdings, L.L.C.",
                                                "FOURTH AVENUE HOLDINGS L L C"))
        self.assertTrue(company_name.equivalent("B0ND HOLDINGS LLC", "BOND HOLDINGS LLC"))
        self.assertTrue(company_name.equivalent("LEARN HOLDINGS LLC", "LEAM HOLDINGS LLC"))
        self.assertFalse(company_name.equivalent("ALPHA HOLDINGS LLC", "BETA HOLDINGS LLC"))

    def test_manual_adoption_keeps_selected_sources_and_survives_rerun(self):
        docs = documents("articles.pdf", "ein.pdf")
        case_texts = texts(
            ["CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
             "ENTITY NAME: ALPHA HOLDINGS LLC", "ENTITY NO: B2026471323"],
            ["INTERNAL REVENUE SERVICE", "LEGAL NAME: ALPHA HOLDINGS LLC",
             "LEGAL NAME: BETA HOLDINGS LLC", "EIN: 99-1234567"],
        )
        fields, checks, _ = recognition.extract_case(docs, case_texts, originals=None)
        suggested = next(group for group in company_field(fields)["candidate_groups"]
                         if group["status"] == "suggested")
        manual = {"company.name": suggested["value"]}
        recognition.validate_fields(fields, checks, manual)
        company = company_field(fields)
        self.assertEqual((company["value"], company["method"], company["status"]),
                         (suggested["value"], "manual", "verified"))
        self.assertEqual(company["reason"], "人工采用候选")
        self.assertEqual({source["document_id"] for source in company["sources"]}, {1})
        self.assertTrue(all(source["page"] == 1 and source["bbox"] for source in company["sources"]))
        self.assertEqual({group["status"] for group in company["candidate_groups"]}, {"adopted", "rejected"})

        rerun, rerun_checks, _ = recognition.extract_case(docs, case_texts, originals=None)
        recognition.validate_fields(rerun, rerun_checks, manual)
        persisted = company_field(rerun)
        self.assertEqual((persisted["value"], persisted["method"], persisted["status"]),
                         (suggested["value"], "manual", "verified"))
        self.assertEqual({source["document_id"] for source in persisted["sources"]}, {1})


class CompanyFieldReviewTest(TestCase):
    @staticmethod
    def field():
        source = {"document_id": 1, "page": 1, "bbox": (.1, .1, .6, .3)}
        return {
            "key": "company.name", "value": "", "status": "conflict",
            "sources": [source],
            "candidate_groups": [
                {"value": "ALPHA HOLDINGS LLC", "group_key": "ALPHAHOLDINGSLLC", "status": "conflict",
                 "rejected": True, "sources": [source],
                 "variants": [{"value": "ALPHA HOLDINGS LLC", "variant_kind": "exact", "sources": [source]}]},
                {"value": "BETA HOLDINGS LLC", "group_key": "BETAHOLDINGSLLC", "status": "conflict",
                 "rejected": True, "sources": [source],
                 "variants": [{"value": "BETA HOLDINGS LLC", "variant_kind": "exact", "sources": [source]}]},
            ],
        }

    class Provider:
        def __init__(self, value, sleep=0):
            self.value, self.sleep, self.seen = value, sleep, []

        def __call__(self, request):
            self.seen.append(request)
            if self.sleep:
                time.sleep(self.sleep)
            return (Candidate(request.case_no, "company.name", self.value,
                              (Evidence(1, 1, (.1, .1, .6, .3)),)),)

    def run_reviewer(self, provider, directory, timeout=.5):
        docs = [{"id": 1, "role": "primary", "filename": "articles.jpg", "path": "articles.jpg",
                 "digest": "9" * 64}]
        texts = {1: {"rows": [["ARTICLES OF ORGANIZATION", 1, (.1, .1, .9, .2)]],
                     "pages": ["rapidocr"]}}
        reviewer = field_review.FieldReviewer(provider, directory=directory, calls=2, timeout=timeout)
        return reviewer.run("C1", Path(directory), docs, texts, [self.field()], ocr_fields={1: "articles"})

    def test_model_must_choose_existing_candidate_and_cannot_write_conflict(self):
        old = field_review._crop
        field_review._crop = lambda *_: b"jpeg"
        try:
            with TemporaryDirectory() as directory:
                invented = self.Provider("INVENTED HOLDINGS LLC")
                result, _, _ = self.run_reviewer(invented, directory)
                context = " ".join(invented.seen[0].context)
                self.assertIn("ALPHA HOLDINGS LLC", context)
                self.assertIn("BETA HOLDINGS LLC", context)
                self.assertEqual(result[0]["value"], "")
                self.assertNotIn("agent_recommendation", result[0])

            with TemporaryDirectory() as directory:
                selected = self.Provider("alpha holdings, l.l.c.")
                result, stats, _ = self.run_reviewer(selected, directory)
                self.assertEqual(result[0]["value"], "")
                self.assertEqual(result[0]["status"], "conflict")
                self.assertEqual(result[0]["agent_recommendation"]["value"], "ALPHA HOLDINGS LLC")
                self.assertTrue(result[0]["candidate_groups"][0]["agent_recommended"])
                self.assertEqual(stats["conflicts"], 1)
        finally:
            field_review._crop = old

    def test_model_timeout_keeps_local_candidates_and_reasons(self):
        old = field_review._crop
        field_review._crop = lambda *_: b"jpeg"
        try:
            with TemporaryDirectory() as directory:
                result, stats, _ = self.run_reviewer(self.Provider("ALPHA HOLDINGS LLC", sleep=.2),
                                                     directory, timeout=.02)
                self.assertEqual(stats["timeout"], 1)
                self.assertEqual(result[0]["value"], "")
                self.assertEqual(len(result[0]["candidate_groups"]), 2)
                self.assertEqual({group["value"] for group in result[0]["candidate_groups"]},
                                 {"ALPHA HOLDINGS LLC", "BETA HOLDINGS LLC"})
        finally:
            field_review._crop = old
