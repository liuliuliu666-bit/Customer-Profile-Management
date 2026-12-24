from datetime import date
from unittest import TestCase

from backend.app.services import subject_verification as subject


def company(status="Active"):
    return {"result_count": 1, "detail": {
        "legal_name": "SAMPLE LLC", "company_number": "123",
        "status_raw": status, "jurisdiction": "California",
    }}


def officer(name="AVERY SAMPLE", companies=None, rows=None, role="Director"):
    return {
        "person": {"name": name, "companies": companies if companies is not None else [{
            "company_name": "SAMPLE LLC", "company_number": "123", "role": role,
            "start_date": "", "end_date": "",
        }]},
        "officers": {"rows": rows if rows is not None else [{
            "name": name, "role": role, "start_date": "", "end_date": "",
        }]},
    }


class SubjectVerificationTest(TestCase):
    def decide(self, holder="AVERY SAMPLE", company_meta=None, officer_meta=None, **kwargs):
        return subject.decide(holder, company_meta or company(), officer_meta or officer(),
                              [1, 2], today=date(2026, 12, 2), **kwargs)

    def test_exact_normalized_name_and_active_company_pass(self):
        result = self.decide("avery,  sample", officer_meta=officer(name="AVERY SAMPLE"))
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["subject_consistent"])
        self.assertTrue(result["legal_representative"])

    def test_first_and_last_words_match_across_holder_detail_and_officers(self):
        result = self.decide("Ávery Ann Sample", officer_meta=officer(
            name="AVERY TAYLOR SAMPLE", rows=[{"name": "AVERY K. L SAMPLE", "role": "Director"}]))
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["rule_version"], "subject-verification-v4")
        self.assertTrue(subject.same_name("AVERY SAMPLE", "AVERY J SAMPLE"))
        for other in ("AVERY SAMPLES", "AVERY", "SAMPLE AVERY", "OTHER ANN SAMPLE"):
            self.assertFalse(subject.same_name("AVERY ANN SAMPLE", other))
        rows = [{"name": "AVERY M SAMPLE", "role": "Director"},
                {"name": "AVERY J SAMPLE", "role": "President"}]
        self.assertEqual(self.decide(officer_meta=officer(rows=rows))["status"], "needs_review")

    def test_mrz_compact_name_matches_split_public_name(self):
        result = self.decide("IMANITYEANA BRAY", officer_meta=officer(name="Imani TYEANA Bray"))
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["subject_consistent"])

    def test_company_statuses_map_to_review_block_or_active(self):
        self.assertEqual(self.decide(company_meta=company("Inactive"))["status"], "needs_review")
        dissolved = self.decide(company_meta=company("Dissolved"))
        self.assertEqual(dissolved["status"], "blocked")
        self.assertTrue(dissolved["dissolved"])
        self.assertEqual(self.decide(company_meta=company("Liquidated"))["status"], "blocked")
        for raw in ("Strike Off", "Struck Off"):
            result = self.decide(company_meta=company(raw))
            self.assertEqual(result["company_status"], "strike_off")
            self.assertEqual(result["status"], "blocked")
        self.assertEqual(self.decide(company_meta=company("Changed"))["status"], "needs_review")

    def test_missing_company_and_multiple_company_results_need_review(self):
        self.assertEqual(self.decide(company_meta={"result_count": 0})["status"], "needs_review")
        self.assertEqual(self.decide(company_meta={"result_count": 2})["status"], "needs_review")

    def test_missing_holder_detail_and_officers_role_fail_or_review(self):
        self.assertEqual(self.decide(holder="")["status"], "needs_review")
        self.assertEqual(self.decide(holder="", company_meta={"failure": "页面改版"})["status"], "needs_review")
        self.assertEqual(self.decide(officer_meta={**officer(), "failure": "详情缺失"})["status"], "failed")
        self.assertEqual(self.decide(holder="OTHER PERSON")["status"], "needs_review")
        self.assertEqual(self.decide(officer_meta=officer(rows=[]))["status"], "needs_review")
        self.assertEqual(self.decide(officer_meta=officer(role="Shareholder"))["status"], "needs_review")

    def test_multiple_company_duplicate_officer_ended_and_mismatch_review(self):
        many = [{"company_name": "A", "company_number": "123"}, {"company_name": "B"}]
        self.assertEqual(self.decide(officer_meta=officer(companies=many))["status"], "needs_review")
        duplicate = [{"name": "AVERY SAMPLE", "role": "Director"},
                     {"name": "AVERY SAMPLE", "role": "President"}]
        self.assertEqual(self.decide(officer_meta=officer(rows=duplicate))["status"], "needs_review")
        ended = [{"company_name": "SAMPLE LLC", "company_number": "123",
                  "role": "Director", "end_date": "01 Nov 2026"}]
        self.assertEqual(self.decide(officer_meta=officer(companies=ended))["status"], "needs_review")
        mismatch = [{"company_name": "OTHER LLC", "company_number": "999", "role": "Director"}]
        self.assertEqual(self.decide(officer_meta=officer(companies=mismatch))["status"], "needs_review")

    def test_responsible_roles_are_classified_and_state_bounded(self):
        expected = {
            "Director": "director", "Officer": "officer", "President": "president",
            "CEO": "ceo", "Managing Member": "managing_member", "Member": "member",
        }
        for role, role_class in expected.items():
            self.assertEqual(subject.classify_role(role), role_class)
            self.assertEqual(self.decide(officer_meta=officer(role=role))["status"], "passed")
        multi = self.decide(officer_meta=officer(role="Director, Member"))
        self.assertEqual(multi["status"], "passed")
        self.assertEqual(subject.classify_role("Director, Member"), "director")
        delaware = company()
        delaware["detail"]["jurisdiction"] = "Delaware (US)"
        result = self.decide(company_meta=delaware, officer_meta=officer(role="Member"))
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("（member）", result["reasons"][0])
        self.assertEqual(subject.classify_role("Managing Partner"), "managing_partner")
        self.assertEqual(subject.classify_role("General Counsel"), "unknown")

    def test_terminal_reason_and_person_mismatch_are_both_retained(self):
        result = self.decide(
            "OTHER PERSON",
            company_meta=company("Struck Off"),
            officer_meta=officer(name="AVERY SAMPLE"),
        )
        self.assertEqual(result["status"], "blocked")
        self.assertGreaterEqual(len(result["reasons"]), 2)
        self.assertIn("终止", result["reasons"][0])
        self.assertIn("姓名不一致", result["reasons"][1])
        self.assertEqual(result["role_policy_version"], 1)
        self.assertEqual(result["status_policy_version"], "status-policy-v1")

    def test_custom_policy_controls_role_review_and_inactive_action(self):
        policy = subject.role_policy.fallback_policy()
        policy.update(responsible_roles=["member"], review_roles=["director"], inactive_action="supplement")
        inactive = self.decide(company_meta=company("Inactive"), policy=policy)
        self.assertIn("需补件", inactive["reasons"][0])
        director = self.decide(officer_meta=officer(role="Director"), policy=policy)
        self.assertEqual(director["status"], "needs_review")
        self.assertIn("需人工判断", director["reasons"][0])
