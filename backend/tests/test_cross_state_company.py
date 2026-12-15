"""跨州公司主体回归：Alaska Certificate of Organization 与 EIN 同名锚点。"""
from unittest import TestCase

from backend.app.services import demo, local_recognition


def boxes(lines):
    return [[text, 1, (0.05, round(0.02 + index * 0.035, 3), 0.9, round(0.04 + index * 0.035, 3))]
            for index, text in enumerate(lines)]


def run(tax, filing):
    docs = [{"id": 1, "role": "primary", "filename": "ein.pdf", "path": "ein.pdf"},
            {"id": 2, "role": "primary", "filename": "alaska.pdf", "path": "alaska.pdf"}]
    texts = {1: {"rows": boxes(tax), "pages": ["pdf_text"]},
             2: {"rows": boxes(filing), "pages": ["pdf_text"]}}
    return local_recognition.extract_case(docs, texts, originals=None)


class AlaskaCompanyTest(TestCase):
    def test_certificate_subject_number_date_and_state_are_adopted(self):
        tax = ["INTERNAL REVENUE SERVICE", "Employer Identification Number", "EIN: 99-0012345",
               "EXAMPLE AURORA SERVICES LLC", "Your name control is EXAM."]
        filing = ["Alaska Entity #10384124", "State of Alaska", "Certificate of Organization",
                  "hereby issues this certificate to", "EXAMPLE AURORA SERVICES LLC",
                  "effective October 28, 2026 ."]
        fields, checks, _ = run(tax, filing)
        fields = {field["key"]: field for field in fields}
        for key in ("company.name", "company.ein", "company.state", "company.registration_no", "company.filing_date"):
            self.assertTrue(fields[key]["value"], key)
            self.assertEqual(fields[key]["status"], "extracted", key)
            self.assertTrue(fields[key]["sources"], key)
        self.assertEqual(fields["company.registration_no"]["value"], "10384124")
        self.assertEqual(fields["company.filing_date"]["value"], "2026-10-28")
        self.assertFalse(any(check["code"] == "company_ca_missing" for check in checks))

    def test_certificate_does_not_block_when_date_label_is_effective(self):
        tax = ["INTERNAL REVENUE SERVICE", "EIN: 99-0012345", "EXAMPLE AURORA SERVICES LLC"]
        filing = ["State of Alaska", "Certificate of Organization", "Alaska Entity #99999123",
                  "effective October 28, 2026", "EXAMPLE AURORA SERVICES LLC"]
        fields, _, _ = run(tax, filing)
        values = {field["key"]: field["value"] for field in fields}
        self.assertEqual(values["company.state"], "AK")
        self.assertEqual(values["company.registration_no"], "99999123")
