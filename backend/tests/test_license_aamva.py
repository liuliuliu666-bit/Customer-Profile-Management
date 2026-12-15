"""州证件共性与旧候选回退的离线回归（合成、去标识夹具）。

夹具只保留本次失败批次的版式形状（粘连编码、拆行标题、CDL/ID、日期紧跟
标签、日期颠倒、栏号误读），字段值均为另造，不含真实证件信息。
"""
from datetime import date
from unittest import TestCase

from backend.app.services import demo, intake_rules
from backend.app.services.extractors import legacy_identity


def rows(lines):
    """给每行递增坐标；夹具不依赖真实图片只依赖可定位文本块。"""
    return [demo.Region(text, 1, (0.05, round(0.02 + index * 0.03, 3), 0.9, round(0.035 + index * 0.03, 3)))
            for index, text in enumerate(lines)]


AR_BACK = ["DRIVER'S LICENSE", "NOTFOR", "ARKANSAS", "FEDERALID", "9QLASS D", "48DLN998877665",
           "#O803/04/1977", "SAMPLEFIELD", "2MORGAN LEE", "900 FAIR OAK RD", "EXAMPLEVILLE,AR72501",
           "4AI5s", "40EXP", "01/02/2019", "03/04/2027"]
FL_BACK = ["Florida", "USA", "DRIVER LICENSE", "apLwW123-456-78-901-2", "9.CLASSE", "HARBOR",
           "QUINN", "2MORGAN LEE", "900 FAIR OAK RDAPT9", "SAMPLE BEACHFL329991-1234",
           "01/01/2018", "REV.", "03/04/1988#SEXF", "03/04202916HGT5-05", "01/02/2019"]
NY_BACK = ["NEWYORKSTATE", "USA", "NOTFOR", "FEDERAL", "PURPOSES", "DRIVERLICENSE",
           "D999888777", "Class", "HARBOR", "MORGANLEE", "1EXAMPLERD", "SAMPLE PARK.NY 11040",
           "SexFHeght5-02\"EyesHAZ", "DOB03/04/1988", "Expires03/04/2027", "Issued01/02/2019"]
CDL_BACK = ["Florida", "URA", "CDL", "PCLASA", "###M123-456-78-901-0", "QUINN", "MORGAN",
            "#900 NW 14TH ST", "SAMPLE CITY.FL33J11", "1#0#03/04/1977###EXM",
            "##XP03/04/2029##H#T5-06", "#08/10/2019"]
KS_BACK = ["KANSAS", "DRIVER'S", "USA", "KS", "LICENSE", "4d LIC.No.K01-02-0304", "4aIss01/02/2019",
           "3DOB", "03/04/1977", "4b EXP 03/04/2027", "HARBOR", "MORGANLEE", "900SWEXAMPLE",
           "8", "DR APT4", "SAMPLE,KS 66614-1868", "15SEX", "F"]
AZ_BACK = ["Ahizona", "DRIVER LICENSE", "USA", "9CLASSD", "4dDLN D01020304", "3DOB03/04/1977",
           "1HARBOR", "2MORGANLEE", "8900N9THAVE", "SAMPLE,AZ85037-3843",
           "4bEXP03/04/20624aISs03/04/2018", "15SEXM", "16HGT 6'-01", "18EYESBRO"]
SHAPES = [AR_BACK, FL_BACK, NY_BACK, CDL_BACK, KS_BACK, AZ_BACK]


def values(items, key):
    return [value for item_key, value, _ in items if item_key == key]


class StateIdShapesTest(TestCase):
    def test_all_six_shapes_classify_as_state_id(self):
        for index, lines in enumerate(SHAPES):
            kind, _, route, _ = intake_rules.classify(rows(lines), "证件正面.jpg")
            self.assertEqual(kind, "license", index)
            self.assertIn(route["reason"], ("aamva_layout", "layout_unknown", "state_missing"), index)

    def test_historical_front_with_detached_labels_uses_located_identity_fields(self):
        front = ["CALIFORNIA DRIVER LICENSE", "USA", "D1234567", "HARBOR", "MORGAN LEE",
                 "100 SAMPLE AVE", "SAMPLE CITY, CA 90000", "03/04/1988", "03/04/2023",
                 "03/04/2027", "DD"]
        kind, _, _, _ = intake_rules.classify(rows(front), "random.jpg", evidence_only=True)
        self.assertEqual(kind, "license")
        for sparse in (front[:4], front[2:], [*front, "ENDORSEMENTS"]):
            side, _, _ = intake_rules.license_side(rows(sparse), "random.jpg", evidence_only=True)
            self.assertIsNone(side)

    def test_all_six_shapes_give_located_core_candidates(self):
        for index, lines in enumerate(SHAPES):
            items = legacy_identity.candidates(rows(lines))
            for key in ("holder", "dob", "id_number", "issue", "expiry", "person_address"):
                self.assertTrue(values(items, key), f"shape {index} missing {key}")
            # 每条采纳候选必须带原件行，满足「无可定位证据不自动采纳」。
            self.assertTrue(all(refs for _, _, refs in items))

    def test_split_title_and_identity_card_are_state_id(self):
        split = ["TEXAS", "DRIVER'S", "LICENSE", "2A B", "1C"]
        card = ["OHIO", "IDENTIFICATION CARD", "2A B", "1C"]
        self.assertEqual(intake_rules.classify(rows(split), "x.jpg")[0], "license")
        self.assertEqual(intake_rules.classify(rows(card), "x.jpg")[0], "license")

    def test_date_roles_follow_codes_not_row_order(self):
        # 到期写在签发前，仍按 4B/4A 绑定。
        lines = ["ARKANSAS", "DRIVER LICENSE", "4bEXP03/04/2029", "4aISS01/02/2019",
                 "3DOB03/04/1977", "1HARBOR", "2MORGANLEE"]
        items = legacy_identity.candidates(rows(lines))
        self.assertEqual(values(items, "issue"), ["2019-01-02"])
        self.assertEqual(values(items, "expiry"), ["2029-03-04"])

    def test_label_misread_and_dob_digits(self):
        lines = ["ARKANSAS", "DRIVER LICENSE", "00B03/04/1977", "1HARBOR", "2MORGANLEE"]
        self.assertEqual(values(legacy_identity.candidates(rows(lines)), "dob"), ["1977-03-04"])

    def test_multiple_loose_dates_do_not_guess_when_ambiguous(self):
        # 多枚无编码日期时不许把同一日期同时当签发和到期。
        lines = ["FLORIDA", "CDL", "DRIVER LICENSE", "01/01/2019", "02/02/2020", "03/03/2021"]
        items = legacy_identity.candidates(rows(lines))
        issue, expiry = values(items, "issue"), values(items, "expiry")
        self.assertTrue(issue and expiry)
        self.assertNotEqual(issue, expiry)

    def test_reversed_expiry_year_is_repaired_only_inside_window(self):
        today = date(2026, 11, 28)
        self.assertEqual(legacy_identity.repair_year("2062-10-02", today, "expiry"), "2026-10-02")
        self.assertEqual(legacy_identity.repair_year("2062-10-02", date(2010, 1, 1), "expiry"), None)

    def test_no_evidence_returns_no_candidate(self):
        self.assertEqual(legacy_identity.candidates(rows(["SOMETHING ELSE", "NO FIELDS"])), [])


class SingleBackPipelineTest(TestCase):
    def _run(self, lines):
        from backend.app.services import local_recognition
        docs = [{"id": 1, "role": "primary", "filename": "证件背面.jpg", "path": "a.jpg"}]
        texts = {1: {"rows": [[row.text, row.page, row.location] for row in rows(lines)], "pages": ["image"]}}
        return local_recognition.extract_case(docs, texts, originals=None)

    def test_single_back_fills_core_with_bbox_sources(self):
        fields, checks, _ = self._run(AZ_BACK)
        fields = {field["key"]: field for field in fields}
        for key in ("officer.name", "officer.id_issue", "officer.id_expire", "person.dob",
                    "person.id_number", "person.address"):
            self.assertTrue(fields[key]["value"], key)
            self.assertTrue(fields[key]["sources"], key)
            self.assertIsNotNone(fields[key]["sources"][0]["bbox"], key)
        self.assertTrue(any(check["code"] == "identity_date_year_repaired" for check in checks))

    def test_back_without_readable_fields_still_returns_fields(self):
        fields, _, _ = self._run(["PHOTO", "NOTHING"])
        values = {field["key"]: field["value"] for field in fields}
        self.assertEqual(values["officer.name"], "")
