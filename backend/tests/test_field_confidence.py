"""候选评分、阈值和独立印证边界。"""
from unittest import TestCase

from backend.app.services import field_confidence as fc


def doc(identity):
    return {"id": identity, "filename": str(identity) + ".txt", "role": "primary"}


def candidate(value, score_doc=1, source=80, same_slot=True, anchor=False, hard=None):
    item = fc.candidate(doc(score_doc), value, ["row"], source=source, same_slot=same_slot,
                        anchor=anchor, hard=hard)
    return item


class DecisionTest(TestCase):
    def decide(self, key, items):
        for item in items:
            item["key"] = key
        return fc.decide(items)

    def test_high_unique_candidate_is_accepted(self):
        accepted, blocked, note = self.decide("company", [candidate("A LLC", anchor=True)])
        self.assertTrue(accepted)
        self.assertFalse(blocked)
        self.assertIsNone(note)

    def test_company_threshold_blocks_85(self):
        _, blocked, note = self.decide("company", [candidate("A LLC")])
        self.assertEqual(note, fc.REASONS["low"])
        self.assertTrue(blocked)

    def test_auxiliary_threshold_accepts_85(self):
        accepted, _, note = self.decide("height", [candidate("5'06\"")])
        self.assertTrue(accepted)
        self.assertIsNone(note)

    def test_margin_below_eight_blocks_even_above_threshold(self):
        one, two = candidate("A LLC", 1, anchor=True), candidate("B LLC", 2, anchor=True)
        one["score"], two["score"] = 95, 90
        _, blocked, note = self.decide("company", [one, two])
        self.assertEqual(note, fc.REASONS["margin"])
        self.assertEqual(len(blocked), 2)

    def test_hard_failure_blocks(self):
        _, _, note = self.decide("company", [candidate("A LLC", hard="subject_mismatch")])
        self.assertEqual(note, fc.REASONS["hard"])

    def test_hard_number_with_leading_zero_does_not_hide_qualified_candidate(self):
        hard = candidate("012345678", source=100, hard="subject_mismatch")
        eligible = candidate("876543210", score_doc=2, source=90)
        approved, held, note = self.decide("id_number", [hard, eligible])
        self.assertEqual((approved, held, note), ([eligible], [hard], None))

    def test_hard_same_value_sources_never_add_support_or_join_accepted_evidence(self):
        hard = candidate("99-0012345", source=100, hard="subject_mismatch")
        eligible = candidate("99-0012345", score_doc=2, source=81)
        for item in (hard, eligible):
            item["key"] = "ein"
        fc.add_independent_support([hard, eligible])
        self.assertNotIn("independent", eligible["reasons"])
        self.assertEqual(fc.decide([hard, eligible]), ([], [hard, eligible], fc.REASONS["low"]))
        eligible["score"] = 93
        self.assertEqual(fc.decide([hard, eligible]), ([eligible], [hard], None))

    def test_second_independent_source_adds_five(self):
        one, two = candidate("A LLC"), candidate("A LLC", 2)
        group = [one, two]
        for item in group:
            item["key"] = "company"
        before = one["score"]
        fc.add_independent_support(group)
        self.assertEqual(one["score"], before + 5)

    def test_duplicate_rows_same_document_do_not_add(self):
        one, two = candidate("A LLC", 1), candidate("A LLC", 1)
        for item in (one, two):
            item["key"] = "company"
        before = one["score"]
        fc.add_independent_support([one, two])
        self.assertEqual(one["score"], before)

    def test_directory_only_cap_cannot_pass_company(self):
        item = candidate("A LLC", source=65, same_slot=False)
        _, _, note = self.decide("company", [item])
        self.assertEqual(note, fc.REASONS["low"])

    def test_equivalent_address_and_id_prefix_are_one_candidate(self):
        one = candidate("8454 TIMBER RIDGE CIR, SHER DAN, AR 72150")
        two = candidate("454 TIMBER RIDGE CIR, SHER DAN, AR 72150", 2)
        for item in (one, two):
            item["key"] = "person_address"
        accepted, _, note = self.decide("person_address", [one, two])
        self.assertIsNone(note)
        self.assertEqual(len(accepted), 2)
        self.assertTrue(fc.equivalent("id_number", "LN930864611", "930864611"))
        self.assertTrue(fc.equivalent("id_number", "011377125", "11377125"))
        self.assertFalse(fc.equivalent("id_number", "011377125", "011377126"))

    def test_company_address_punctuation_unit_and_zip4_are_equivalent(self):
        cases = (
            ("415 W MANCHESTER BLVD STE 203, INGLEWOOD, CA 90301",
             "415 W MANCHESTER BLVD, STE 203, INGLEWOOD, CA 90301"),
            ("415 W MANCHESTER BLVD SUITE 203, INGLEWOOD, CA 90301",
             "415 W MANCHESTER BLVD #203, INGLEWOOD, CA 90301"),
            ("415 W MANCHESTER BLVD UNIT 203, INGLEWOOD, California 90301-1234",
             "415 West Manchester Boulevard Unit 203, Inglewood, CA 90301"),
        )
        for left, right in cases:
            with self.subTest(left=left, right=right):
                for key in fc.COMPANY_ADDRESS_KEYS:
                    self.assertTrue(fc.equivalent(key, left, right))

    def test_company_address_different_components_remain_distinct(self):
        base = "415 W MANCHESTER BLVD STE 203, INGLEWOOD, CA 90301"
        different = (
            "416 W MANCHESTER BLVD STE 203, INGLEWOOD, CA 90301",
            "415 W MANCHESTER ST STE 203, INGLEWOOD, CA 90301",
            "415 W MANCHESTER BLVD STE 204, INGLEWOOD, CA 90301",
            "415 W MANCHESTER BLVD STE 203, LOS ANGELES, CA 90301",
            "415 W MANCHESTER BLVD STE 203, INGLEWOOD, NV 90301",
            "415 W MANCHESTER BLVD STE 203, INGLEWOOD, CA 90302",
        )
        for value in different:
            with self.subTest(value=value):
                self.assertFalse(fc.equivalent("principal_address", base, value))

    def test_company_address_same_independent_sources_are_accepted(self):
        one = candidate("415 W MANCHESTER BLVD STE 203, INGLEWOOD, CA 90301", 1, anchor=True)
        two = candidate("415 W MANCHESTER BLVD, SUITE 203, INGLEWOOD, CA 90301-1234", 2, anchor=True)
        accepted, blocked, note = self.decide("principal_address", [one, two])
        self.assertIsNone(note)
        self.assertEqual(len(accepted), 2)
        self.assertFalse(blocked)

    def test_company_address_different_sources_remain_multiple_candidates(self):
        one = candidate("415 W MANCHESTER BLVD STE 203, INGLEWOOD, CA 90301", 1, anchor=True)
        two = candidate("415 W MANCHESTER BLVD STE 204, INGLEWOOD, CA 90301", 2, anchor=True)
        accepted, blocked, note = self.decide("principal_address", [one, two])
        self.assertFalse(accepted)
        self.assertEqual(note, fc.REASONS["margin"])
        self.assertEqual(len(blocked), 2)

    def test_directory_only_address_at_threshold_keeps_weak_source_reason(self):
        item = candidate("415 W MANCHESTER BLVD STE 203, INGLEWOOD, CA 90301",
                         source=74, same_slot=True)
        accepted, _, note = self.decide("principal_address", [item])
        self.assertIsNone(note)
        self.assertEqual(len(accepted), 1)
        self.assertIn("directory_only", accepted[0]["reasons"])
