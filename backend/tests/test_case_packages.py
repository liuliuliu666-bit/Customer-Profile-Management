"""按接收条目验证标准材料包：目录命名、例外清单、成品 ZIP 与清单分离。"""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from backend.app.services import demo
from backend.app.storage import case_packages
from backend.app.storage.local_case_store import ApiError, Store


class CasePackages(TestCase):
    def test_display_names_keep_originals_and_respect_scope(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.add_account("owner", "synthetic-owner")
            store.add_account("other", "synthetic-other")
            owner, _ = store.login("owner", "synthetic-owner")
            other, _ = store.login("other", "synthetic-other")
            created = store.store_upload(owner, [("original.txt", b"synthetic original")], kind="client")
            number = created["case"]["case_no"]
            doc_id = created["documents"][0]["id"]
            with store.db(write=True) as db:
                db.execute("INSERT INTO case_sheet_images(case_no,position,kind,filename,sha256) VALUES (?,?,?,?,?)",
                           (number, 1, "smarty", "internal.png", "0" * 64))
            renamed = case_packages.set_name(store, number, "document", doc_id, "可读文件.txt", owner)
            self.assertEqual(renamed["documents"][0]["display_name"], "可读文件.txt")
            self.assertEqual(renamed["documents"][0]["filename"], "original.txt")
            self.assertEqual(store.require_document(doc_id, owner)["display_name"], "可读文件.txt")
            plan, _ = case_packages.preview(store, number, owner)
            self.assertEqual(plan["items"][0]["original_name"], "original.txt")
            self.assertEqual(plan["items"][0]["export_name"], "可读文件.txt")
            renamed = case_packages.set_name(store, number, "sheet", 1, "人工截图.png", owner)
            self.assertEqual(renamed["sheet_images"][0]["display_name"], "人工截图.png")
            self.assertEqual(renamed["sheet_images"][0]["filename"], "internal.png")
            with store.db() as db:
                entry = db.execute("SELECT original_name FROM intake_entries WHERE document_id=?", (doc_id,)).fetchone()
                self.assertEqual(entry["original_name"], "original.txt")
            for bad in ("../bad.txt", "wrong.pdf", "", "a\\b.txt"):
                with self.assertRaises(ApiError) as invalid:
                    case_packages.set_name(store, number, "document", doc_id, bad, owner)
                self.assertEqual(invalid.exception.status, 422)
            with self.assertRaises(ApiError) as missing:
                case_packages.set_name(store, number, "sheet", 2, "missing.png", owner)
            self.assertEqual(missing.exception.status, 404)
            with self.assertRaises(ApiError) as forbidden:
                case_packages.set_name(store, number, "document", doc_id, "foreign.txt", other)
            self.assertEqual(forbidden.exception.status, 404)

    def test_named_copy_material_and_linked_photo_can_survive_read_limits(self):
        self.assertIsNone(case_packages.block_reason(
            {}, "SAMPLE LLC",
            {"filename": "SAMPLE LLC——法人信誉报告.pdf", "ocr_status": "processing_limit"},
            "credit_report", True,
        ))
        self.assertIsNone(case_packages.block_reason(
            {}, "SAMPLE LLC",
            {"filename": "SAMPLE LLC——地址街景.png", "ocr_status": "unreadable"},
            "street_view", True,
        ))
        self.assertIsNone(case_packages.block_reason(
            {}, "SAMPLE LLC",
            {"filename": "SAMPLE LLC——法人照片.jpg", "ocr_status": "unreadable", "person_link": True},
            "person_photo", True,
        ))

    def test_unpaired_license_back_still_exports(self):
        self.assertIsNone(case_packages.block_reason(
            {}, "SAMPLE LLC",
            {"filename": "SAMPLE LLC——法人驾照反面.jpg", "ocr_status": "no_fields"},
            "license_back", True,
        ))

    def test_verified_company_name_unblocks_conflict_and_manual_basis(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.add_account("owner", "synth-local-package")
            owner, _ = store.login("owner", "synth-local-package")
            tax = b"INTERNAL REVENUE SERVICE\nEIN: 99-0005678\nLEGAL NAME: MANUAL TERRACE LLC"
            created = store.store_upload(owner, [("tax.txt", tax)], kind="client")
            number = created["case"]["case_no"]
            store.recognize(store.claim())
            with store.db(write=True) as db:
                result = json.loads(db.execute("SELECT result FROM cases WHERE case_no=?", (number,)).fetchone()[0])
                company = next(field for field in result["fields"] if field["key"] == "company.name")
                company.update(status="conflict", sources=[], value="")
                db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), number))
            blocked, _ = case_packages.preview(store, number, owner)
            # 公司名冲突也能导出：目录退化为档案编号本身。
            self.assertEqual(blocked["folder"], number)
            self.assertEqual(blocked["name_basis"], "case_number")
            with store.db(write=True) as db:
                result = json.loads(db.execute("SELECT result FROM cases WHERE case_no=?", (number,)).fetchone()[0])
                company = next(field for field in result["fields"] if field["key"] == "company.name")
                edits = json.loads(db.execute("SELECT edits FROM cases WHERE case_no=?", (number,)).fetchone()[0] or "{}")
                edits["company.name"] = "MANUAL TERRACE LLC"
                db.execute("UPDATE cases SET result=?,edits=? WHERE case_no=?",
                           (json.dumps(result), json.dumps(edits), number))
            plan, originals = case_packages.preview(store, number, owner)
            self.assertTrue(plan["folder"].endswith("MANUAL TERRACE LLC"))
            self.assertEqual(plan["name_basis"], "manual")
            self.assertTrue(plan["ready"])
            # 摘要变化不再阻塞导出：按当前原件内容打包。
            path = store.originals / originals[next(iter(originals))]["path"]
            original_bytes = path.read_bytes()
            path.write_bytes(original_bytes + b"changed")
            payload = BytesIO()
            case_packages.write_zip(payload, store, plan, originals)
            self.assertIn(plan["folder"] + "/" + plan["items"][0]["export_name"], ZipFile(payload).namelist())

    def test_company_sheet_images_export_with_package(self):
        """「公司地址表」截图随档导出；历史遗留的「法人公司查重」不再导出。"""
        with TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.add_account("owner", "synth-local-package")
            owner, _ = store.login("owner", "synth-local-package")
            articles = b"CALIFORNIA SECRETARY OF STATE\nARTICLES OF ORGANIZATION\nENTITY NAME: SYNTHETIC SHEET LLC"
            created = store.store_upload(owner, [("sub/random.TXT", articles)], kind="client")
            number = created["case"]["case_no"]
            store.recognize(store.claim())
            images = []
            for kind, label in (("person_check", "法人公司查重"), ("smarty", "smarty截图"),
                                ("street_view", "街景截图"), ("duplicate_check", "查重截图")):
                data = label.encode("utf-8") + b" image"
                store.write_sheet_images(number, [(kind, label + ".png", data)])
                images.append((kind, label + ".png", sha256(data).hexdigest()))
            with store.db(write=True) as db:
                store.attach_company_sheet(db, number, images)
            plan, originals = case_packages.preview(store, number, owner)
            # person_check 列已停用：数据库里留有记录也不进导出包。
            # 截图按业务名随档导出（不带档案编号前缀）：smarty→地址查验、street_view→地址街景。
            self.assertEqual([item["export_name"] for item in plan["sheet_images"]],
                             ["SYNTHETIC SHEET LLC——地址查验.png",
                              "SYNTHETIC SHEET LLC——地址街景.png",
                              "SYNTHETIC SHEET LLC——查重.png"])
            manifest = case_packages.manifest(plan)
            self.assertEqual(manifest["counts"]["sheet_images"], 3)
            self.assertEqual([item["export_name"] for item in manifest["sheet_images"]],
                             ["SYNTHETIC SHEET LLC——地址查验.png",
                              "SYNTHETIC SHEET LLC——地址街景.png",
                              "SYNTHETIC SHEET LLC——查重.png"])
            package = BytesIO()
            case_packages.write_zip(package, store, plan, originals)
            names = ZipFile(package).namelist()
            for item in plan["sheet_images"]:
                self.assertIn(plan["folder"] + "/" + item["export_name"], names)

    def test_rental_info_exports_with_package_and_matches_sheet_row(self):
        """地址表行的电话/价格/中介姓名打包成「公司名——租房信息.txt」随档导出。"""
        with TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.add_account("owner", "synth-local-package")
            owner, _ = store.login("owner", "synth-local-package")
            articles = b"CALIFORNIA SECRETARY OF STATE\nARTICLES OF ORGANIZATION\nENTITY NAME: SYNTHETIC SHEET LLC"
            created = store.store_upload(owner, [("tax.txt", articles)], kind="client")
            number = created["case"]["case_no"]
            with store.db(write=True) as db:
                store.attach_company_sheet(db, number, [],
                                           contact={"phone": "(908) 465-8080", "price": "$2,888 /MO",
                                                    "agent": "Josh O'Toole"})
                # 公司法定名走人工确认路径（与业务员在界面上改名一致）。
                edits = json.loads(db.execute("SELECT edits FROM cases WHERE case_no=?", (number,)).fetchone()[0] or "{}")
                edits["company.name"] = "SYNTHETIC SHEET LLC"
                db.execute("UPDATE cases SET edits=? WHERE case_no=?", (json.dumps(edits), number))
            plan, originals = case_packages.preview(store, number, owner)
            # 命名与其他材料一致：公司名——租房信息.txt。
            self.assertEqual(plan["rental_info"]["export_name"],
                             "SYNTHETIC SHEET LLC——租房信息.txt")
            self.assertIn("电话：(908) 465-8080", plan["rental_info"]["content"])
            self.assertIn("价格：$2,888 /MO", plan["rental_info"]["content"])
            self.assertIn("中介姓名：Josh O'Toole", plan["rental_info"]["content"])
            package = BytesIO()
            case_packages.write_zip(package, store, plan, originals)
            names = ZipFile(package).namelist()
            entry = plan["folder"] + "/" + plan["rental_info"]["export_name"]
            self.assertIn(entry, names)
            content = ZipFile(package).read(entry).decode("utf-8")
            self.assertEqual(content, plan["rental_info"]["content"])
            manifest = case_packages.manifest(plan)
            self.assertEqual(manifest["counts"]["rental_info"], 1)
            self.assertEqual(manifest["rental_info"]["export_name"],
                             "SYNTHETIC SHEET LLC——租房信息.txt")
    def test_rental_info_skipped_when_sheet_row_has_no_rental_fields(self):
        """地址表行三项全空（或老档案无此数据）时不生成空的租房信息文件。"""
        with TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.add_account("owner", "synth-local-package")
            owner, _ = store.login("owner", "synth-local-package")
            created = store.store_upload(owner, [("tax.txt", ARTICLES)], kind="client")
            number = created["case"]["case_no"]
            with store.db(write=True) as db:
                store.attach_company_sheet(db, number, [], contact={"phone": "(908) 465-8080"})
            plan, _ = case_packages.preview(store, number, owner)
            self.assertNotIn("rental_info", plan)
            payload = BytesIO()
            case_packages.write_zip(payload, store, plan, case_packages.preview(store, number, owner)[1])
            self.assertFalse(any("租房信息" in name for name in ZipFile(payload).namelist()))
    def test_unconfirmed_type_exports_by_original_name_and_can_be_reviewed(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.add_account("owner", "synth-local-package")
            store.add_account("other", "synth-local-package")
            owner, _ = store.login("owner", "synth-local-package")
            other, _ = store.login("other", "synth-local-package")
            articles = b"CALIFORNIA SECRETARY OF STATE\nARTICLES OF ORGANIZATION\nENTITY NAME: SYNTHETIC TERRACE LLC"
            tax = b"INTERNAL REVENUE SERVICE\nEIN: 99-0001234\nLEGAL NAME: SYNTHETIC TERRACE LLC"
            created = store.store_upload(owner, [("sub/random.TXT", articles), ("alias.txt", articles),
                ("sub2/random.TXT", tax), ("untitled.txt", b"unidentified appendix"), ("tool.exe", b"abc")], kind="client")
            number = created["case"]["case_no"]
            self.assertEqual((created["upload"]["accepted"], created["upload"]["deduped"], created["upload"]["rejected"]), (4, 1, 1))
            store.recognize(store.claim())
            plan, originals = case_packages.preview(store, number, owner)
            # 目录名：YYYYMMDD + 当日序号 + 公司完整法定名，中间无分隔符。
            self.assertEqual(plan["folder"], number + "SYNTHETIC TERRACE LLC")
            self.assertEqual((plan["name_basis"], plan["name_source"]), ("company", "case_number"))
            # 有正文但缺分类规则的材料不再阻塞整包：按原名兜底导出，同时登记待复核提示。
            self.assertTrue(plan["ready"])
            self.assertEqual([item["reason"] for item in plan["exceptions"]], ["no_rule"])
            self.assertEqual(len(plan["items"]), 4)
            standard = [item for item in plan["items"] if item["review"] != "pending"]
            self.assertEqual(len(standard), 3)
            self.assertTrue(all("——" in item["export_name"] and "/" not in item["export_name"]
                                for item in standard))
            pending = next(item for item in plan["items"] if item["review"] == "pending")
            self.assertEqual(pending["export_name"], "untitled.txt")
            # 例外材料已一并导出：清单登记为「已导出待复核」。
            payload = BytesIO()
            case_packages.write_zip(payload, store, plan, originals)
            self.assertEqual(len(ZipFile(payload).namelist()), 4)
            manifest = case_packages.manifest(plan)
            # 清单分开计数，并保留原名、导出名、类型、状态与摘要。
            self.assertEqual(manifest["counts"], {"originals": 4, "rejected": 1, "exceptions": 1,
                                                  "manifest": 1, "sheet_images": 0, "rental_info": 0})
            self.assertEqual(len(manifest["entries"]), 4)
            self.assertEqual(manifest["entries"][0]["status"], "exported")
            self.assertEqual(manifest["rejected"][0]["status"], "rejected")
            self.assertEqual(manifest["exceptions"][0]["status"], "exported_pending_review")

            document = plan["exceptions"][0]["document_id"]
            with self.assertRaises(ApiError) as forbidden:
                case_packages.set_type(store, number, document, "contact_note", other)
            self.assertEqual(forbidden.exception.status, 404)
            case_packages.set_type(store, number, document, "contact_note", owner)
            fresh, originals = case_packages.preview(store, number, owner)
            self.assertTrue(fresh["ready"])
            self.assertEqual(fresh["exceptions"], [])
            self.assertEqual(fresh["folder"], plan["folder"])
            self.assertNotEqual(plan["version"], fresh["version"])
            manual = next(item for item in fresh["items"] if item["document_id"] == document)
            self.assertEqual(manual["review"], "manual")

            payload = BytesIO()
            case_packages.write_zip(payload, store, fresh, originals)
            with ZipFile(payload) as copied:
                names = copied.namelist()
                # 成品 ZIP 只有改好名的原件副本，不夹带清单或原始文件名。
                self.assertEqual(len(names), 4)
                self.assertNotIn(fresh["folder"] + "/manifest.json", names)
                for item in fresh["items"]:
                    self.assertTrue(item["export_name"].endswith(".txt"))
                    self.assertEqual(sha256(copied.read(fresh["folder"] + "/" + item["export_name"])).hexdigest(), item["sha256"])
                self.assertEqual(len({name.lower() for name in names}), 4)

            with store.db(write=True) as db:
                db.execute("DELETE FROM intake_entries")
            legacy, _ = case_packages.preview(store, number, owner)
            self.assertTrue(legacy["historical"])
            self.assertEqual(len(legacy["items"]), 3)

    def test_all_confirmed_file_names_use_lowercase_extensions(self):
        expected = {
            "search_capture": "查重.png",
            "address_check": "地址查验.png",
            "street_view": "地址街景.png",
            "license_back": "法人驾照反面.jpg",
            "license": "法人驾照正面.jpg",
            "credit_report": "法人信誉报告.pdf",
            "person_photo": "法人照片.jpg",
            "property_info": "房产信息.txt",
            "articles": "公司章程.pdf",
            "application_notice": "申请通知书.pdf",
            "statement": "信息申报表.pdf",
            "ein_notice": "ein.pdf",
            "ssn_record": "ssn.txt",
        }
        for kind, tail in expected.items():
            suffix = Path(tail).suffix
            with self.subTest(kind=kind):
                self.assertEqual(
                    demo.attachment_name("Ninth Street Alder Business Group LLC", kind, suffix.upper()),
                    "Ninth Street Alder Business Group LLC——" + tail,
                )
        self.assertEqual(
            demo.attachment_name("SAMPLE LLC", "articles", ".PDF", 2),
            "SAMPLE LLC——公司章程2.pdf",
        )

        self.assertEqual(demo.attachment_name("SAMPLE LLC", "statement", ".PDF", 2),
                         "SAMPLE LLC——信息申报表2.pdf")

    def test_full_company_name_is_not_silently_truncated(self):
        name = "A" * 140 + " LLC"
        with TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.add_account("owner", "synth-local-package")
            owner, _ = store.login("owner", "synth-local-package")
            created = store.store_upload(owner, [(
                "tax.txt",
                f"INTERNAL REVENUE SERVICE\nEIN: 99-0005678\nLEGAL NAME: {name}".encode(),
            )], kind="client")
            number = created["case"]["case_no"]
            store.recognize(store.claim())
            with store.db(write=True) as db:
                result = json.loads(db.execute("SELECT result FROM cases WHERE case_no=?", (number,)).fetchone()[0])
                company = next(field for field in result["fields"] if field["key"] == "company.name")
                company.update(value=name, status="extracted", sources=[{"document_id": created["documents"][0]["id"]}])
                db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), number))
            plan, _ = case_packages.preview(store, number, owner)
            self.assertEqual(plan["folder"], number + name)

    def test_folder_prefix_keeps_existing_date_and_sequence(self):
        self.assertEqual(case_packages.folder_prefix("2026112801", ""), ("2026112801", "case_number"))
        # 旧编号完整保留类型字母，目录可直接反查档案编号。
        self.assertEqual(case_packages.folder_prefix("K2026112615097971", ""), ("K2026112615097971", "legacy_number"))
        self.assertEqual(case_packages.folder_prefix("Z2026112863014232", ""), ("Z2026112863014232", "legacy_number"))
        # 无法解析日期与序号时回退档案编号本身，并标明来源。
        self.assertEqual(case_packages.folder_prefix("CUSTOM-01", ""), ("CUSTOM-01", "case_number_fallback"))
        self.assertEqual(case_packages.folder_prefix("K2026130112345678", ""), ("K2026130112345678", "case_number_fallback"))

    def test_all_238_detected_legacy_shapes_keep_full_prefix(self):
        for index in range(238):
            day = 1 + index % 28
            number = f"{'KZ'[index % 2]}202611{day:02d}{index + 1:08d}"
            with self.subTest(number=number):
                self.assertEqual(case_packages.folder_prefix(number, ""), (number, "legacy_number"))


ARTICLES = b"CALIFORNIA SECRETARY OF STATE\nARTICLES OF ORGANIZATION\nENTITY NAME: SYNTHETIC TERRACE LLC"
TAX = b"INTERNAL REVENUE SERVICE\nEIN: 99-0001234\nLEGAL NAME: SYNTHETIC TERRACE LLC"


class BatchPackages(TestCase):
    """批量导出：所有已接收档进总包，无权限/缺失档逐档隔离进汇总报告。"""

    @staticmethod
    def make_case(store, owner_user, extra=b""):
        files = [("articles.txt", ARTICLES), ("tax.txt", TAX)]
        if extra:
            files.append(("untitled.txt", extra))
        created = store.store_upload(owner_user, files, kind="client")
        store.recognize(store.claim())
        return created["case"]["case_no"]

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name))
        self.store.add_account("owner", "synth-local-package")
        self.store.add_account("other", "synth-local-package")
        self.owner, _ = self.store.login("owner", "synth-local-package")
        self.other, _ = self.store.login("other", "synth-local-package")

    def test_batch_limits_reject_empty_and_oversized_requests(self):
        with self.assertRaises(ApiError) as empty:
            case_packages.write_batch_zip(BytesIO(), self.store, [], self.owner)
        self.assertEqual(empty.exception.status, 422)
        with self.assertRaises(ApiError) as over:
            case_packages.write_batch_zip(BytesIO(), self.store,
                                          [f"CASE-{index:03d}" for index in range(case_packages.BATCH_LIMIT + 1)],
                                          self.owner)
        self.assertEqual(over.exception.status, 422)

    def test_cases_with_pending_materials_still_export_while_forbidden_and_missing_are_skipped(self):
        ready_one = self.make_case(self.store, self.owner)
        ready_two = self.make_case(self.store, self.owner)
        pending = self.make_case(self.store, self.owner, b"unidentified appendix")
        foreign = self.make_case(self.store, self.other)

        payload = BytesIO()
        report = case_packages.write_batch_zip(
            payload, self.store, [ready_one, ready_two, pending, foreign, "MISSING-01"], self.owner)
        self.assertEqual(report["counts"], {"total": 5, "exported": 3, "skipped": 2, "failed": 0})
        status = {item["case_no"]: item for item in report["cases"]}
        self.assertEqual(status[ready_one]["status"], "exported")
        self.assertTrue(status[ready_one]["items"])
        # 待复核材料一并导出，不再中断该档。
        self.assertEqual(status[pending]["status"], "exported")
        self.assertEqual((status[foreign]["reason_code"], status["MISSING-01"]["reason_code"]),
                         ("forbidden", "forbidden"))
        payload.seek(0)
        with ZipFile(payload) as archive:
            names = archive.namelist()
            self.assertIn("manifest.json", names)
            exported = [name for name in names if name != "manifest.json"]
            self.assertTrue(all(name.startswith(ready_one) or name.startswith(ready_two) or name.startswith(pending)
                                for name in exported))
            self.assertFalse(any(name.startswith(foreign) for name in exported))
            folder = status[ready_one]["folder"]
            for item in status[ready_one]["items"]:
                self.assertEqual(sha256(archive.read(f"{folder}/{item['export_name']}")).hexdigest(),
                                 item["sha256"])
            summary = json.loads(archive.read("manifest.json"))
        self.assertEqual(summary["counts"], report["counts"])
        self.assertEqual(summary["counts"]["exported"], 3)
        self.assertEqual(summary["cases"][0]["case_no"], ready_one)
        # 汇总头只带状态字段，不带条目明细。
        self.assertFalse(any("items" in case for case in case_packages.batch_summary(report)["cases"]))

    def test_single_case_changed_original_still_exports_without_breaking_the_batch(self):
        broken = self.make_case(self.store, self.owner)
        healthy = self.make_case(self.store, self.owner)
        plan, docs = case_packages.preview(self.store, broken, self.owner)
        path = self.store.originals / docs[plan["items"][0]["document_id"]]["path"]
        path.write_bytes(path.read_bytes() + b"changed")

        payload = BytesIO()
        report = case_packages.write_batch_zip(payload, self.store, [broken, healthy], self.owner)
        # 原件变化不再算失败：两档都按当前内容导出。
        self.assertEqual((report["counts"]["exported"], report["counts"]["failed"]), (2, 0))
        payload.seek(0)
        with ZipFile(payload) as archive:
            exported = [name for name in archive.namelist() if name != "manifest.json"]
            self.assertTrue(any(name.startswith(broken) for name in exported))
            self.assertTrue(any(name.startswith(healthy) for name in exported))


class CaseSoftDelete(TestCase):
    """回收站式软删除：默认全链路隐藏，回收站仅删除权限可见，可恢复。"""

    def test_soft_delete_hides_from_flows_and_restore_recovers(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.add_account("owner", "synth-local-package")
            store.add_account("root", "synth-local-root", "superadmin")
            owner, _ = store.login("owner", "synth-local-package")
            root, _ = store.login("root", "synth-local-root")
            tax = b"INTERNAL REVENUE SERVICE\nEIN: 99-0005678\nLEGAL NAME: DELETE TARGET LLC"
            number = store.store_upload(owner, [("tax.txt", tax)], kind="client")["case"]["case_no"]
            store.recognize(store.claim())
            busy = store.store_upload(owner, [("tax2.txt", tax)], kind="client")["case"]["case_no"]

            # busy 档仍有排队任务，跳过；其余就绪档删除，缺失档归入 denied。
            result = store.delete_batch(root, [number, busy, "MISSING-01"])
            self.assertEqual(result["deleted"], [number])
            self.assertEqual([item["case_no"] for item in result["skipped"]], [busy])
            self.assertEqual(result["denied"], ["MISSING-01"])

            self.assertEqual(store.list_cases(owner, {})["total"], 1)
            with self.assertRaises(ApiError) as hidden:
                store.detail(number, owner)
            self.assertEqual(hidden.exception.status, 404)
            with self.assertRaises(ApiError) as preview_hidden:
                case_packages.preview(store, number, owner)
            self.assertEqual(preview_hidden.exception.status, 404)

            # 回收站只对有 case.delete 权限的账号开放；档案改挂归档号并保留原编号展示。
            trashed = store.list_cases(root, {"deleted": "1"})["items"]
            self.assertEqual([item["display_no"] for item in trashed], [number])
            self.assertEqual(store.list_cases(owner, {"deleted": "1"})["total"], 1)

            # 已删除的档不可再次删除：归入 denied 而不是报错中断。
            twice = store.delete_batch(root, [number])
            self.assertEqual((twice["deleted"], twice["denied"]), ([], [number]))

            archived = trashed[0]["case_no"]
            self.assertNotEqual(archived, number)
            store.restore(root, archived)
            self.assertEqual(store.detail(number, owner)["case"]["case_no"], number)
            self.assertEqual(store.list_cases(owner, {})["total"], 2)
            with self.assertRaises(ApiError) as not_deleted:
                store.restore(root, number)
            self.assertEqual(not_deleted.exception.status, 409)

            with store.db() as db:
                actions = [row["action"] for row in db.execute(
                    "SELECT action FROM audit_logs WHERE action IN ('case.delete_batch','case.restore')")]
            self.assertEqual(actions, ["case.delete_batch", "case.delete_batch", "case.restore"])
