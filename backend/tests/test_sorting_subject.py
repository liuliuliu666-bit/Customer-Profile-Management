"""验证版式槽位、文档主体、相同编号附件与多人公司边界。"""
from datetime import date
from unittest import TestCase

from backend.app.services import demo, material_sorting, sorting_subject


def plain(doc_id, *lines):
    item = {"id": doc_id, "path": doc_id + ".txt", "sha256": doc_id}
    return {**item, **material_sorting.readings(item, {"rows": [(line, 1, n) for n, line in enumerate(lines, 1)]})}


class SortingSubjectTest(TestCase):
    def test_inline_and_cross_line_subject_ignore_recipients_and_references(self):
        ein = plain("D0001", "INTERNAL REVENUE SERVICE", "CP 575", "TAXPAYER NAME: EXAMPLE CEDAR LLC",
                    "Employer Identification Number", "99-0012345", "Registered Agent: OTHER SERVICE LLC",
                    "Attention: Recipient Company LLC", "Reference another company LLC and its prior 99-0012346")
        self.assertEqual(ein["fields"]["company"][0], "EXAMPLE CEDAR LLC")
        self.assertEqual(ein["fields"]["ein"][0], "99-0012345")
        self.assertEqual(len(ein["fields"]["ein"][1]), 2)
        self.assertEqual(ein["hard"], [])

    def test_separate_table_cells_retain_boxes(self):
        rows = [demo.Region("Entity Name", 1, (.10, .20, .22, .23)),
                demo.Region("Entity No.", 1, (.51, .20, .62, .23)),
                demo.Region("Registered Agent", 1, (.69, .20, .90, .23)),
                demo.Region("EXAMPLE CEDAR LLC", 1, (.10, .25, .36, .28)),
                demo.Region("B123456789", 1, (.51, .25, .64, .28)),
                demo.Region("OTHER SERVICE LLC", 1, (.69, .25, .92, .28))]
        fields, _, hard = sorting_subject.subject_values(rows, "registration")
        self.assertEqual(fields["company"], ("EXAMPLE CEDAR LLC", [rows[0], rows[3]]))
        self.assertEqual(fields["registration"], ("B123456789", [rows[1], rows[4]]))
        self.assertEqual(hard, [])

    def test_attach_by_scoped_number_or_person_not_by_name_only(self):
        filing = plain("D0001", "CALIFORNIA SECRETARY OF STATE", "ARTICLES OF ORGANIZATION",
                       "ENTITY NAME: EXAMPLE CEDAR LLC", "ENTITY NUMBER: B123456789", "ORGANIZER NAME: ALEX SAMPLE")
        other = plain("D0002", "NEVADA SECRETARY OF STATE", "CERTIFICATE OF REGISTRATION",
                      "ENTITY NAME: ALPINE EXAMPLE LLC", "ENTITY NO: B123456789", "MANAGER NAME: ALEX SAMPLE")
        related = plain("D0003", "ATTACHMENT", "STATE OF REGISTRATION: CA", "ENTITY NO: B123456789")
        same_name = plain("D0004", "ATTACHMENT", "ENTITY NAME: EXAMPLE CEDAR LLC")
        ambiguous = plain("D0005", "CALIFORNIA", "DRIVER LICENSE", "LAST NAME: SAMPLE", "FIRST NAME: ALEX",
                          "ISSUED: 01/02/2024", "EXP: 01/02/2030")
        incomplete = plain("D0006", "CALIFORNIA", "DRIVER LICENSE", "LAST NAME: SAMPLE", "FIRST NAME: ALEX", "EXP: 01/02/2030")
        explicit = plain("D0007", "CALIFORNIA", "DRIVER LICENSE", "LAST NAME: SAMPLE", "FIRST NAME: ALEX",
                         "ISSUED: 01/02/2024", "EXP: 01/02/2030", "STATE OF REGISTRATION: NV", "ENTITY NO: B123456789")
        unscoped = plain("D0008", "CALIFORNIA", "DRIVER LICENSE", "LAST NAME: SAMPLE", "FIRST NAME: ALEX",
                         "ISSUED: 01/02/2024", "EXP: 01/02/2030", "ENTITY NO: B123456789")
        groups = material_sorting.group_documents(
            [filing, other, related, same_name, ambiguous, incomplete, explicit, unscoped], date(2026, 11, 26))
        self.assertEqual(len(groups), 2)
        self.assertEqual(related["association"]["group"], filing["association"]["group"])
        self.assertNotEqual(other["association"]["group"], related["association"]["group"])
        self.assertNotIn("association", same_name)
        self.assertEqual(ambiguous["review_reason"], "person_multiple_companies")
        self.assertIn("issue_missing", incomplete["blocks"])
        self.assertEqual(explicit["association"]["group"], other["association"]["group"])
        self.assertEqual(explicit["association"]["references"][0]["document_id"], other["id"])
        self.assertNotIn("association", unscoped)

    def test_same_subject_with_two_numbers_is_not_guessed(self):
        filing = plain("D0001", "CALIFORNIA SECRETARY OF STATE", "STATEMENT OF INFORMATION",
                       "ENTITY NAME: EXAMPLE CEDAR LLC", "ENTITY NO: B123456789", "ENTITY NUMBER: B123456780")
        self.assertIn("multiple_registration", filing["hard"])
        self.assertEqual(material_sorting.group_documents([filing], date(2026, 11, 26)), {})
