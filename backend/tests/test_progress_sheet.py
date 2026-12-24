"""验证进度表导出：编号拆解、真实 .et 34 列映射、有/无/有问题三态、
关键列识别失败时写「⚠ + 具体原因」标注，以及日期区间过滤。"""
import io
import zipfile
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree

from backend.app.services import progress_sheet as sheet


def case_detail(number, *, company=None, id_type="", id_expire="", officer_name="",
                email="", phone="", address="", docs=(), images=(), validations=(),
                note="", credit_score="", account="", state_password="", sheet_email="",
                sheet_phone="", sheet_address="", sheet_password="", sheet_officer=""):
    fields = []
    if officer_name:
        fields.append({"key": "officer.name", "value": officer_name})
    if id_type:
        fields.append({"key": "officer.id_type", "value": id_type})
    if id_expire:
        fields.append({"key": "officer.id_expire", "value": id_expire})
    if email:
        fields.append({"key": "contact.email", "value": email})
    if phone:
        fields.append({"key": "contact.phone", "value": phone})
    if address:
        fields.append({"key": "company.principal_address", "value": address})
    return {
        "case": {"case_no": number, "company_name": company, "note": note,
                 "credit_score": credit_score, "email": sheet_email,
                 "phone": sheet_phone, "address": sheet_address,
                 "password": sheet_password, "state_password": state_password,
                 "sheet_officer": sheet_officer},
        "fields": fields,
        "documents": [{"doc_type": kind} for kind in docs],
        "sheet_images": [{"kind": kind} for kind in images],
        "validations": [{"code": code, "message": "x", "field_key": None, "status": "warn"}
                        for code in validations],
    }


def read_rows(xlsx: bytes) -> tuple[list[str], list[list[str]]]:
    with zipfile.ZipFile(io.BytesIO(xlsx)) as archive:
        root = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

    def read_row(row: ElementTree.Element) -> list[str]:
        cells = {}
        for cell in row.iter(ns + "c"):
            text = cell.find(ns + "is/" + ns + "t")
            cells[cell.attrib["r"]] = (text.text or "") if text is not None else ""
        number = row.attrib["r"]
        return [cells.get(f"{sheet._column_letter(c)}{number}", "") for c in range(35)]

    rows = [read_row(row) for row in root.iter(ns + "row")]
    return rows[0], rows[1:]


class ParseCaseNo(TestCase):
    def test_splits_date_and_sequence(self):
        self.assertEqual(sheet.parse_case_no("2026112483"), (date(2026, 11, 24), 83))
        self.assertEqual(sheet.parse_case_no("202612121001"), (date(2026, 12, 12), 1001))

    def test_rejects_non_date_prefix(self):
        self.assertIsNone(sheet.parse_case_no("K2026112800000001"))
        self.assertIsNone(sheet.parse_case_no(""))


class RowMapping(TestCase):
    def test_headers_match_real_et_layout(self):
        self.assertEqual(sheet.HEADERS[0], "日期")
        self.assertEqual(sheet.HEADERS[3], "备注")
        self.assertEqual(sheet.HEADERS[4], "法人")
        self.assertEqual(sheet.HEADERS[5], "法人（原始表）")
        self.assertEqual(sheet.HEADERS[6], "操作人")
        self.assertEqual(sheet.HEADERS[7], "账号")
        self.assertEqual(sheet.HEADERS[15], "状态")
        self.assertEqual(sheet.HEADERS[16], "证件类型和到期时间")
        self.assertEqual(sheet.HEADERS[20], "信誉分")
        self.assertEqual(sheet.HEADERS[26], "法人照片AI")
        self.assertEqual(sheet.HEADERS[33], "法人名下")
        self.assertEqual(len(sheet.HEADERS), 35)

    def test_full_row_maps_all_sources(self):
        case = case_detail("20261124083", company="ALDERHAVEN LLC", id_type="驾照",
                           id_expire="2026-04-21", officer_name="JASON RIVERA",
                           email="a@b.com", phone="123", address="1 Main St",
                           docs=("ssn_record", "credit_report", "ein_notice", "articles",
                                 "license", "passport", "person_photo", "application_notice",
                                 "property_info"),
                           images=("smarty", "street_view", "duplicate_check"),
                           note="15；来源文件夹：15-ALDERHAVEN",
                           sheet_officer="TABLE JASON")
        row = sheet.row_for_case(case)
        self.assertEqual(row[0], "2026-11-24")
        self.assertEqual(row[1], "83")
        self.assertEqual(row[2], "ALDERHAVEN LLC")
        self.assertEqual(row[3], "15")
        self.assertEqual(row[4], "JASON RIVERA")
        self.assertEqual(row[5], "TABLE JASON")
        self.assertEqual(row[9], "1 Main St")
        self.assertEqual(row[10], "a@b.com")
        self.assertEqual(row[11], "123")
        # 材料列全部「有」
        self.assertEqual([row[i] for i in (18, 19, 21, 22, 23, 24, 25, 27, 31)], ["有"] * 9)
        # 三张截图列
        self.assertEqual([row[i] for i in (28, 29, 30)], ["有"] * 3)
        self.assertEqual(row[16], "驾照/2026.4.21")
        # 业务手工列与系统无数据列留空（识别相关列 5 另测）
        for index in (6, 7, 8, 12, 13, 14, 17, 20, 26, 32, 33, 34):
            self.assertEqual(row[index], "")

    def test_sheet_officer_column_maps_source_name(self):
        """附加列「法人（原始表）」（列5）存表行法人名；未留档的旧档案留空。"""
        row = sheet.row_for_case(case_detail("20261124083", sheet_officer="JASON RIVERA"))
        self.assertEqual(row[5], "JASON RIVERA")
        row = sheet.row_for_case(case_detail("20261124084"))
        self.assertEqual(row[5], "")

    def test_missing_materials_marked_absent(self):
        """真实 .et 材料列「无」也明确填写：缺材料标「无」，不留空。"""
        row = sheet.row_for_case(case_detail("20261124001", docs=("ssn_record",)))
        self.assertEqual(row[18], "有")
        self.assertEqual(row[19], "无")
        self.assertEqual(row[21], "无")

    def test_historical_passport_motto_in_officer(self):
        case = case_detail("20261124005", officer_name="AVERY ROSE E PLURIBUS",
                           sheet_officer="AVERY ROSE SAMPLE")
        self.assertEqual(sheet.row_for_case(case)[4:6], ["AVERY ROSE SAMPLE"] * 2)
        case["case"]["sheet_officer"] = ""
        self.assertIn("核对原件", sheet.row_for_case(case)[4])
        next(f for f in case["fields"] if f["key"] == "officer.name")["status"] = "manual"
        self.assertEqual(sheet.row_for_case(case)[4], "AVERY ROSE E PLURIBUS")

    def test_officer_falls_back_to_sheet_name(self):
        """识别未出法人时法人列用表行法人名兜底，再退到来源文件夹名；
        识别有值时不被覆盖。"""
        row = sheet.row_for_case(case_detail("20261124005", sheet_officer="JASON RIVERA"))
        self.assertEqual(row[4], "JASON RIVERA")
        row = sheet.row_for_case(case_detail("20261124006", officer_name="OCR NAME",
                                             sheet_officer="JASON RIVERA"))
        self.assertEqual(row[4], "OCR NAME")
        row = sheet.row_for_case(case_detail(
            "20261124007", note="来源文件夹：----DIANA DAO VU"))
        self.assertEqual(row[4], "DIANA DAO VU")

    def test_document_issues_marked_problem(self):
        row = sheet.row_for_case(case_detail(
            "20261124002", docs=("license",), validations=("document_expired",)))
        self.assertEqual(row[23], "有问题")

    def test_technical_failure_marks_problem(self):
        """读取失败告警带文件名，只点名该文件对应的材料列。"""
        case = case_detail("20261124003")
        case["documents"] = [{"doc_type": "articles", "filename": "24162821.pdf"}]
        case["validations"] = [{"code": "file_unreadable", "field_key": None, "status": "error",
                                "message": "「24162821.pdf」文件损坏、加密或无法安全解码"}]
        row = sheet.row_for_case(case)
        self.assertEqual(row[22], "有问题")

    def test_clean_case_without_issues_marked_present(self):
        row = sheet.row_for_case(case_detail("20261124004", docs=("passport",), validations=()))
        self.assertEqual(row[24], "有")

    def test_document_alerts_only_flag_id_documents(self):
        """证件日期类告警只影响驾照/护照列，其余材料列仍按材料本身填写。"""
        case = case_detail("20261124011")
        case["documents"] = [{"doc_type": "ssn_record", "filename": "ssn.pdf"},
                             {"doc_type": "license", "filename": "IMG_0935.JPG"},
                             {"doc_type": "articles", "filename": "articles.pdf"}]
        case["validations"] = [{"code": "document_issue_unreadable", "field_key": None,
                                "status": "error",
                                "message": "「IMG_0935.JPG」已读到日期数字，但未匹配到签发或到期栏位"}]
        row = sheet.row_for_case(case)
        self.assertEqual(row[23], "有问题")
        self.assertEqual(row[18], "有")
        self.assertEqual(row[22], "有")

    def test_named_file_alert_flags_only_that_material(self):
        """带文件名的材料告警按文件名反查材料类型，只标对应列。"""
        case = case_detail("20261124012")
        case["documents"] = [{"doc_type": "ssn_record", "filename": "ssn.pdf"},
                             {"doc_type": "license", "filename": "IMG_0935.JPG"},
                             {"doc_type": "articles", "filename": "articles.pdf"}]
        case["validations"] = [
            {"code": "file_no_text", "field_key": None, "status": "warn",
             "message": "「IMG_0935.JPG」未读出正文"},
            {"code": "file_unreadable", "field_key": None, "status": "error",
             "message": "「ssn.pdf」文件损坏、加密或无法安全解码"},
        ]
        row = sheet.row_for_case(case)
        self.assertEqual(row[18], "有问题")
        self.assertEqual(row[23], "有问题")
        self.assertEqual(row[22], "有")

    def test_case_level_alerts_do_not_flag_materials(self):
        """无文件名的档案级告警（字段冲突、多份证件、解码组件故障）不污染材料列。"""
        row = sheet.row_for_case(case_detail(
            "20261124013", docs=("articles", "ein_notice"),
            validations=("company_subject_conflict", "identity_conflict",
                         "image_decoder_unavailable")))
        self.assertEqual([row[i] for i in (21, 22)], ["有", "有"])

    def test_credit_score_filled_from_summary(self):
        """信誉分列（20）随档案 summary 的 credit_score 填写，空则留空。"""
        case = case_detail("20261124005", credit_score="645")
        row = sheet.row_for_case(case)
        self.assertEqual(row[20], "645")
        row = sheet.row_for_case(case_detail("20261124006", credit_score=""))
        self.assertEqual(row[20], "")

    def test_account_password_from_sheet_columns(self):
        """账号(7)=表邮箱、密码(8)=表州密码、密码不给客户(12)=表密码；地址/邮箱/电话列同源。"""
        case = case_detail("20261124007",
                           sheet_email="operator@example.com",
                           state_password="state-pass-1",
                           sheet_password="portal-pass-1",
                           sheet_address="303 Sample St Springfield CA",
                           sheet_phone="(555) 010-1000",
                           email="fallback@example.com", phone="(000) 000-0000",
                           address="fallback address")
        row = sheet.row_for_case(case)
        self.assertEqual(row[7], "operator@example.com")
        self.assertEqual(row[8], "state-pass-1")
        self.assertEqual(row[12], "portal-pass-1")
        self.assertEqual(row[9], "303 Sample St Springfield CA")
        self.assertEqual(row[10], "operator@example.com")
        self.assertEqual(row[11], "(555) 010-1000")
        # 表格没填时回退识别值
        case = case_detail("20261124008", email="fallback@example.com",
                           phone="(555) 010-2030", address="Fallback St")
        row = sheet.row_for_case(case)
        self.assertEqual(row[10], "fallback@example.com")
        self.assertEqual(row[11], "(555) 010-2030")
        self.assertEqual(row[9], "Fallback St")
        self.assertEqual(row[7], "")
        self.assertEqual(row[8], "")

    def test_batch_note_skips_source_folder_sections(self):
        row = sheet.row_for_case(case_detail(
            "20261124005", note="来源文件夹：15-ABC；资料问题：x"))
        self.assertEqual(row[3], "")

    def test_minimal_row_only_numbers(self):
        row = sheet.row_for_case(case_detail("20261124001"))
        self.assertEqual(row[0], "2026-11-24")
        self.assertEqual(row[1], "1")
        self.assertEqual([row[i] for i in (18, 19, 21, 22, 23, 24, 25, 27, 31)],
                         ["无"] * 9)
        self.assertEqual([row[i] for i in (28, 29, 30)], ["无"] * 3)

    def test_expired_marked_and_future_not(self):
        past = sheet.row_for_case(case_detail("20261124001", id_expire="2026-01-01"))
        future = sheet.row_for_case(case_detail("20261124002", id_expire="2099-01-01"))
        self.assertEqual(past[15], "证件过期")
        self.assertEqual(future[15], "")

    def test_rows_sorted_by_import_order(self):
        rows = sheet.rows_for_cases([case_detail("20261124005"), case_detail("20261123002")])
        self.assertEqual([row[1] for row in rows], ["2", "5"])


class ProblemAnnotations(TestCase):
    """公司名/法人识别失败时写「⚠ + 具体原因」，备注/邮箱/电话/地址列一律留空。"""

    @staticmethod
    def conflict_case():
        """20261212156 真实场景：州章程与联邦信公司名不一致，OCR 误读致候选硬失败。"""
        case = case_detail("20261212156", docs=("ein_notice",))
        case["case"]["company_name"] = ""
        case["fields"].append({
            "key": "company.name", "value": "", "status": "conflict",
            "reason": "候选硬失败",
            "sources": [
                {"document_id": 7262, "filename": "24162821.pdf", "page": 1,
                 "bbox": [0.08, 0.22, 0.30, 0.23]},
                {"document_id": 7262, "filename": "24162821.pdf", "page": 1,
                 "bbox": [0.51, 0.22, 0.65, 0.23]},
                {"document_id": 7263, "filename": "Business Entity Filing Acknowledgment_B20260517092.pdf",
                 "page": 1, "bbox": [0.19, 0.34, 0.35, 0.36]},
                {"document_id": 7264, "filename": "CP_575_B.pdf", "page": 1,
                 "bbox": [0.14, 0.18, 0.27, 0.20]},
            ],
        })
        case["validations"].append({
            "code": "company_subject_conflict", "status": "fail",
            "field_key": "company.name", "message": "公司或字段主体证据冲突，请对照原件复核",
        })
        doc_rows = {
            7262: [("Limited Liability Company Name", 1, (0.08, 0.22, 0.30, 0.23)),
                   ("PARKERMERE LLC", 1, (0.51, 0.22, 0.65, 0.23))],
            7263: [("Entity Name:", 1, (0.07, 0.34, 0.18, 0.36)),
                   ("PARKERMERE LLC", 1, (0.19, 0.34, 0.35, 0.36))],
            7264: [("UMBERPARK LLC", 1, (0.14, 0.18, 0.27, 0.20))],
        }
        return case, doc_rows

    def test_conflict_company_name_marked(self):
        case, doc_rows = self.conflict_case()
        row = sheet.row_for_case(case, doc_rows)
        # 标注必须具体到冲突双方：哪份文件读出哪个公司名；同文件标签行让位值文本。
        self.assertIn("⚠", row[2])
        self.assertIn("24162821.pdf 第1页读出「PARKERMERE LLC」", row[2])
        self.assertIn("CP_575_B.pdf 第1页读出「UMBERPARK LLC」", row[2])
        self.assertNotIn("Limited Liability Company Name", row[2])
        self.assertNotIn("Entity Name:", row[2])
        self.assertIn("证据冲突", row[2])
        self.assertEqual(row[3], "")

    def test_conflict_without_cached_rows_falls_back_to_filenames(self):
        case, _ = self.conflict_case()
        row = sheet.row_for_case(case, {})
        self.assertIn("⚠", row[2])
        self.assertIn("24162821.pdf 第1页", row[2])
        self.assertIn("CP_575_B.pdf 第1页", row[2])

    def test_clean_fields_never_annotated(self):
        row = sheet.row_for_case(case_detail(
            "20261124006", company="A LLC", officer_name="BOB", email="a@b.com",
            phone="1", address="1 St", id_type="驾照", id_expire="2099-01-01"))
        self.assertEqual(row[2], "A LLC")
        self.assertEqual(row[4], "BOB")
        self.assertNotIn("⚠", "".join(row))

    def test_failed_officer_name_marked(self):
        case = case_detail("20261124007")
        case["fields"].append({
            "key": "officer.name", "value": "", "status": "unextracted",
            "reason": "缺少可读的持证人姓名行",
        })
        row = sheet.row_for_case(case)
        self.assertIn("⚠", row[4])
        self.assertIn("缺少可读的持证人姓名行", row[4])
        self.assertEqual(row[3], "")

    def test_failed_address_email_phone_stay_empty(self):
        case = case_detail("20261124008")
        for key, status in (("company.principal_address", "unextracted"),
                            ("contact.email", "unextracted"),
                            ("contact.phone", "low_confidence")):
            case["fields"].append({"key": key, "value": "", "status": status,
                                   "reason": "未找到对应文本"})
        row = sheet.row_for_case(case)
        self.assertEqual(row[9], "")
        self.assertEqual(row[10], "")
        self.assertEqual(row[11], "")
        self.assertEqual(row[3], "")

    def test_manual_override_not_annotated(self):
        case = case_detail("20261124009")
        case["fields"].append({
            "key": "company.name", "value": "MANUAL LLC", "status": "manual",
            "reason": "候选硬失败",
        })
        row = sheet.row_for_case(case)
        self.assertEqual(row[2], "MANUAL LLC")

    def test_batch_note_kept_in_note_column(self):
        row = sheet.row_for_case(case_detail("20261124010", note="15；来源文件夹：15-ABC", company=""))
        self.assertEqual(row[3], "15")


class XlsxOutput(TestCase):
    def test_headers_match_35_columns(self):
        header, rows = read_rows(sheet.build_progress_xlsx([case_detail("20261124001")]))
        self.assertEqual(header, list(sheet.HEADERS))
        self.assertEqual(len(header), 35)

    def test_data_rows_written(self):
        _, rows = read_rows(sheet.build_progress_xlsx(
            [case_detail("20261124001", company="A LLC"), case_detail("20261124002", company="B LLC")]))
        self.assertEqual([row[2] for row in rows], ["A LLC", "B LLC"])


class LoadCasesForRange(TestCase):
    def test_filters_by_date_prefix(self):
        from backend.app.storage import local_case_store as cases
        with TemporaryDirectory() as directory:
            store = cases.Store(Path(directory))
            store.add_account("sheet-test", "synth-local-sheet")
            user, _ = store.login("sheet-test", "synth-local-sheet")
            # 占位编号 K* 不应被导出；真档案按指定两天各建一档。
            for day in ("20261124", "20261201"):
                with store.db(write=True) as db:
                    store.create_number(db, f"K{day}00000001", "client", "", user["id"])
                with patch.object(cases, "beijing_day", return_value=day):
                    with store.db(write=True) as db:
                        store.create_number(db, "", "client", "", user["id"])
            selected_cases, doc_rows = sheet.load_cases_for_range(store, user, "2026-12-01", "")
            selected = [detail["case"]["case_no"] for detail in selected_cases]
            self.assertEqual(len(selected), 1)
            self.assertTrue(selected[0].startswith("20261201"))
            both, _ = sheet.load_cases_for_range(store, user, "", "")
            self.assertEqual(len(both), 2)

    def test_skips_recycle_bin_archived_cases(self):
        """回收站档案改挂 -z 归档号后仍以日期开头，不得进导出，更不能让整次导出 404。"""
        from backend.app.storage import local_case_store as cases
        with TemporaryDirectory() as directory:
            store = cases.Store(Path(directory))
            store.add_account("sheet-test", "synth-local-sheet")
            user, _ = store.login("sheet-test", "synth-local-sheet")
            with patch.object(cases, "beijing_day", return_value="20261124"):
                with store.db(write=True) as db:
                    keep = store.create_number(db, "", "client", "", user["id"])
                with store.db(write=True) as db:
                    gone = store.create_number(db, "", "client", "", user["id"])
            store.delete_batch(user, [gone])
            selected_cases, _ = sheet.load_cases_for_range(store, user, "", "")
            selected = [detail["case"]["case_no"] for detail in selected_cases]
            self.assertEqual(selected, [keep])

    def test_orders_by_created_at_then_number(self):
        """行顺序与导入顺序一致：建档时间先后，同批（created_at 相同）按编号升序。"""
        from backend.app.storage import local_case_store as cases
        with TemporaryDirectory() as directory:
            store = cases.Store(Path(directory))
            store.add_account("sheet-test", "synth-local-sheet")
            user, _ = store.login("sheet-test", "synth-local-sheet")
            with patch.object(cases, "beijing_day", return_value="20261124"):
                with store.db(write=True) as db:
                    first = store.create_number(db, "", "client", "", user["id"])
                with store.db(write=True) as db:
                    second = store.create_number(db, "", "client", "", user["id"])
                with store.db(write=True) as db:
                    third = store.create_number(db, "", "client", "", user["id"])
            # 直接改写 created_at 模拟导入顺序：second 最先导入、third 与 first 同时导入。
            with store.db(write=True) as db:
                db.execute("UPDATE cases SET created_at=? WHERE case_no=?",
                           ("2026-11-24T08:00:00+00:00", second))
                db.execute("UPDATE cases SET created_at=? WHERE case_no IN (?, ?)",
                           ("2026-11-24T09:00:00+00:00", third, first))
            selected_cases, _ = sheet.load_cases_for_range(store, user, "", "")
            selected = [detail["case"]["case_no"] for detail in selected_cases]
            # second（08:00）最先；third/first 同批（09:00）按编号升序。
            self.assertEqual(selected, [second, first, third])

    def test_filters_selected_child_batches_and_keeps_account_scope(self):
        from backend.app.storage import case_batches, local_case_store as cases
        with TemporaryDirectory() as directory:
            store = cases.Store(Path(directory))
            store.add_account("sheet-owner", "synth-local-sheet")
            store.add_account("sheet-other", "synth-local-sheet")
            owner, _ = store.login("sheet-owner", "synth-local-sheet")
            other, _ = store.login("sheet-other", "synth-local-sheet")
            with patch.object(cases, "beijing_day", return_value="20261217"):
                with store.db(write=True) as db:
                    first_batch = case_batches.create(db, owner, "17 日批次", day="2026-12-17")
                    second_batch = case_batches.create(db, owner, "18 日批次", day="2026-12-18")
                    first = store.create_number(db, "", "client", "", owner["id"], batch_id=first_batch)
                    second = store.create_number(db, "", "client", "", owner["id"], batch_id=second_batch)
                    ungrouped = store.create_number(db, "", "client", "", owner["id"])

            def numbers(batch_ids, user=owner):
                details, _ = sheet.load_cases_for_range(store, user, "", "", batch_ids=batch_ids)
                return [detail["case"]["case_no"] for detail in details]

            self.assertEqual(numbers([first_batch]), [first])
            self.assertEqual(set(numbers([first_batch, second_batch])), {first, second})
            self.assertEqual(numbers(["ungrouped"]), [ungrouped])
            self.assertEqual(set(numbers(None)), {first, second, ungrouped})
            self.assertEqual(numbers([first_batch], other), [])
