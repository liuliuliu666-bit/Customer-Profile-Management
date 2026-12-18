"""材料分拣的批次、原件和导出。仅隔离识别 API 调用，所有读写限定当前批次所有者。

文件分份接收，扫描结果以版本保存。复核与导出共用锁，防止迟到的确认覆盖
新清单；输出只写独立目录，不在档案库建档。
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import RLock
import time
import uuid
from zoneinfo import ZoneInfo

from backend.app.services import (demo, intake_rules, local_recognition, material_sorting, sorting_attachments,
                                  sorting_identity, sorting_photos)
from backend.app.permissions import batch_scope
from backend.app.storage.local_case_store import ApiError, MAX_FILE, Store, iso_now
from backend.app.storage.sorting_delivery import SortingDelivery
from backend.app.workbench import serialize_doc

MAX_ITEMS = 400
MAX_BYTES = 2 * 1024**3
TEXT_LIMIT = 512 * 1024
CHINA_TIME = ZoneInfo("Asia/Shanghai")


def export_day():
    """导出目录外层日期固定取导出当天的北京时间。"""
    return datetime.now(CHINA_TIME).strftime("%Y%m%d")


def person_of(doc):
    person = doc.get("person")
    if not person:
        return None
    return {"value": person[0], "regions": [{"page": row.page, "location": row.location} for row in person[1]]}


class SortingStore:
    @staticmethod
    def capabilities():
        return {"barcode": sorting_identity.barcode_capability(), "portrait": sorting_photos.portrait_capability()}

    def __init__(self, case_store, ocr_factory, helper=None):
        self.cases = case_store
        self.root = case_store.root / "sorting"
        self.root.mkdir(exist_ok=True)
        if self.root.resolve().parent != case_store.root or self.root.is_symlink():
            raise ValueError("invalid_sorting_directory")
        self.ocr_factory = ocr_factory
        self.ocr = None
        self.helper = helper
        self.delivery = SortingDelivery(self)
        self.lock = RLock()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sorting")
        with self.cases.db(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sorting_batches (
                id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES accounts(id),
                created TEXT NOT NULL, record TEXT NOT NULL)""")
            interrupted = db.execute("SELECT id, record FROM sorting_batches").fetchall()
        for item in interrupted:
            if json.loads(item["record"])["status"] == "scanning":
                self.worker.submit(self.scan, item["id"])

    def read(self, batch_id, user=None):
        if isinstance(user, int):
            scope, params = "owner_id=?", [user]
        else:
            scope, params = batch_scope(user, "owner_id", "owner") if user else ("1=1", [])
        with self.cases.db() as db:
            row = db.execute(
                f"""SELECT owner_id,record FROM sorting_batches
                    WHERE id=? AND ({scope})""", [batch_id, *params]).fetchone()
        if row is None:
            raise ApiError(404, "分拣批次不存在")
        return json.loads(row["record"])

    def save(self, record):
        with self.cases.db(write=True) as db:
            db.execute("UPDATE sorting_batches SET record=? WHERE id=?", (json.dumps(record), record["id"]))

    def list(self, user):
        scope, params = batch_scope(user, "b.owner_id", "owner")
        with self.cases.db() as db:
            rows = db.execute(f"""SELECT record FROM sorting_batches b
                                  WHERE {scope} ORDER BY created DESC LIMIT 50""", params).fetchall()
            return [self.summary(json.loads(row["record"])) for row in rows]

    @staticmethod
    def summary(record):
        return {key: record.get(key) for key in
                ("id", "status", "version", "created", "elapsed_ms", "scanned", "counts", "error", "baseline", "mode", "vision")}

    def daily_export_count(self, day):
        """统计全部批次在指定导出日已完成的导出数，供外层目录当日序号取号。

        只数已落回执的导出：预览或选目录失败重试不占号，同组重试保持同号；
        序号跨批次全局递增，次日自然从 01 重新起号。
        """
        with self.cases.db() as db:
            rows = db.execute("SELECT record FROM sorting_batches").fetchall()
        total = 0
        for row in rows:
            for entry in json.loads(row["record"])["exports"].values():
                exported_on = entry.get("receipt", {}).get("exported_on") or entry.get("manifest", {}).get("exported_on")
                if exported_on == day:
                    total += 1
        return total

    def source(self, batch_id, doc):
        suffix = PurePosixPath(doc["path"]).suffix.lower()
        path = self.root / "batches" / batch_id / (doc["id"] + suffix)
        if not path.resolve().is_relative_to(self.root) or path.is_symlink():
            raise ApiError(409, "本机原件位置已变化")
        return path

    def create(self, files, user):
        if not isinstance(files, list) or not 1 <= len(files) <= MAX_ITEMS:
            raise ApiError(400, f"请选择 1–{MAX_ITEMS} 份材料")
        items, paths = [], set()
        for index, item in enumerate(files, 1):
            if not isinstance(item, dict) or not isinstance(item.get("path"), str) or type(item.get("size")) is not int:
                raise ApiError(400, "材料清单格式不正确")
            path, size = item["path"].replace("\\", "/"), item["size"]
            if size < 0 or len(path) > 4096 or "\0" in path:
                raise ApiError(400, "材料路径或大小无效")
            if path.casefold() in paths:
                raise ApiError(400, "材料清单含重复相对路径")
            paths.add(path.casefold())
            suffix = PurePosixPath(path).suffix.lower()
            reason = None
            if any(part in ("", ".", "..") or ":" in part for part in path.split("/")):
                reason = "invalid_path"
            elif any(part.startswith(".") or part == "__MACOSX" for part in path.split("/")):
                reason = "hidden_file"
            elif suffix not in local_recognition.MIME:
                reason = "unsupported_format"
            elif size > (TEXT_LIMIT if suffix == ".txt" else MAX_FILE):
                reason = "file_too_large"
            elif not size:
                reason = "empty_file"
            items.append({"id": f"D{index:04}", "path": path, "size": size,
                          "state": "excluded" if reason else "waiting", "reason": reason})
        if sum(doc["size"] for doc in items if doc["state"] == "waiting") > MAX_BYTES:
            raise ApiError(413, "待上传材料超过 2 GiB，请拆分后再导入")
        record = {"id": uuid.uuid4().hex, "created": iso_now(), "version": 0, "status": "uploading", "scanned": 0,
                  "documents": items, "groups": {}, "reviews": {}, "review_history": [], "exports": {}, "elapsed_ms": None}
        record["counts"] = self.counts(record)
        with self.cases.db(write=True) as db:
            db.execute("INSERT INTO sorting_batches VALUES (?,?,?,?)",
                       (record["id"], user["id"], record["created"], json.dumps(record)))
        return self.public(record)

    @staticmethod
    def document(record, doc_id):
        doc = next((item for item in record["documents"] if item["id"] == doc_id), None)
        if doc is None:
            raise ApiError(404, "材料不存在")
        return doc

    def accept(self, batch_id, doc_id, user, contents):
        """只接收清单内的文件，重传相同内容可重复确认。"""
        with self.lock:
            record = self.read(batch_id, user)
            doc = self.document(record, doc_id)
            if record["status"] != "uploading" or doc["state"] not in ("stored", "waiting"):
                raise ApiError(409, "当前材料不能上传")
            if len(contents) != doc["size"]:
                raise ApiError(400, "文件大小与导入清单不一致")
            digest = sha256(contents).hexdigest()
            if doc["state"] == "stored" and doc["sha256"] != digest:
                raise ApiError(409, "该材料已接收另一版本，请重新创建批次")
            path = self.source(batch_id, doc)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".part")
            if temporary.is_symlink():
                raise ApiError(409, "本机临时文件位置已变化")
            temporary.write_bytes(contents)
            temporary.replace(path)
            doc.update(state="stored", sha256=digest)
            record["counts"] = self.counts(record)
            self.save(record)

    def start(self, batch_id, user):
        with self.lock:
            record = self.read(batch_id, user)
            if record["status"] == "uploading":
                if any(doc["state"] == "waiting" for doc in record["documents"]):
                    raise ApiError(409, "还有材料未接收，不能开始分拣")
                record.update(status="scanning", started=time.time())
                self.save(record)
                self.worker.submit(self.scan, batch_id)
            return self.public(record)

    def rescan(self, batch_id, user, mode):
        """复制原件形成比较批次，保留基线的人工决定、版本和已导出目录。"""
        if mode not in ("local", "approved"):
            raise ApiError(400, "请选择纯本地或获准补读")
        with self.lock:
            baseline = self.read(batch_id, user)
            if mode == "approved" and (not self.helper or not self.helper.available(batch_id)):
                raise ApiError(409, "本批尚无服务端登记的获准脱敏页")
            if baseline["status"] not in ("ready", "failed"):
                raise ApiError(409, "请等待当前批次完成")
            identity = uuid.uuid4().hex
            files = []
            original_directory = self.root / "batches"
            original_directory.mkdir(exist_ok=True)
            if not original_directory.resolve().is_relative_to(self.root):
                raise ApiError(409, "本机原件位置已变化")
            with TemporaryDirectory(dir=original_directory, prefix=".rescan-") as stage:
                stage_path = Path(stage)
                originals = stage_path / "originals"
                originals.mkdir()
                for item in baseline["documents"]:
                    doc = {key: item[key] for key in ("id", "path", "size")}
                    if "sha256" in item:
                        source = self.source(batch_id, item)
                        copied = originals / source.name
                        try:
                            copyfile(source, copied)
                            if not Store.matches_original(copied, item["sha256"]):
                                raise ValueError("source_changed")
                        except (OSError, ValueError):
                            raise ApiError(409, "有原件缺失或摘要变化，无法重跑") from None
                        doc.update(state="stored", sha256=item["sha256"], reason=None)
                    else:
                        doc.update(state="excluded", reason=item["reason"])
                    files.append(doc)
                originals.rename(original_directory / identity)
            record = {"id": identity, "created": iso_now(), "version": 0, "status": "scanning", "scanned": 0,
                      "baseline": batch_id, "mode": mode, "started": time.time(), "documents": files, "groups": {},
                      "reviews": {}, "review_history": [], "exports": {}, "elapsed_ms": None}
            record["counts"] = self.counts(record)
            with self.cases.db(write=True) as db:
                db.execute("INSERT INTO sorting_batches VALUES (?,?,?,?)",
                           (identity, user["id"], record["created"], json.dumps(record)))
            self.worker.submit(self.scan, identity)
            return self.public(record)

    def run_ocr(self, image):
        if self.ocr is None:
            self.ocr = self.ocr_factory()
        return self.ocr(image)

    def scan(self, batch_id):
        record = self.read(batch_id)
        started = time.perf_counter()
        seen, recognized, address_inputs = {}, [], {}
        aid = self.helper.session(record["baseline"], record["id"]) if self.helper and record.get("mode") == "approved" else None
        try:
            for item in record["documents"]:
                if "sha256" not in item:
                    continue  # 清单中的排除项没有写入原件
                repeated = seen.get(item["sha256"])
                if repeated:
                    item.update(state="excluded", reason="duplicate_material", duplicate_of=repeated)
                    continue
                seen[item["sha256"]] = item["id"]
                record["scanned"] += 1
                try:
                    path = self.source(batch_id, item)
                    if path.is_symlink() or not Store.matches_original(path, item["sha256"]):
                        raise ValueError("source_changed")
                    raw = local_recognition.read_original(path, self.run_ocr, lambda *_: None, layout=True)
                    document = {**item, **material_sorting.readings(item, raw)}
                    document["pages"] = len(raw["pages"])
                    sorting_identity.inspect(document, path)
                    if document["kind"] in ("other", "image_unclassified"):
                        portrait = sorting_photos.portrait_assessment(
                            path, item["path"].rsplit("/", 1)[-1], document["rows"],
                            allow_unlabelled_text=True,
                            model_dir=self.cases.root.parent / "face-models",
                        )
                        if portrait["is_portrait"]:
                            document["kind"] = "person_photo"
                            document["classification_confidence"] = portrait["confidence"]
                            document["classification_basis"] = portrait["basis"]
                        elif document["kind"] == "other" and path.suffix in sorting_identity.IMAGES and len(raw["rows"]) <= 3:
                            document["kind"] = "image_unclassified"
                            document["classification_basis"] = ["no_visual_match", "short_or_empty_text"]
                    if aid and document["kind"] in sorting_attachments.ADDRESS_KINDS:
                        address_inputs[document["id"]] = (raw, path)
                    elif aid and document["kind"] in intake_rules.CORPORATE:
                        try:
                            document = aid.enrich(document, raw, path)
                        except Exception:
                            aid.states["unavailable"] += 1  # 辅助异常不得丢弃本机结果
                    if not raw["rows"] and not document.get("fields") and document["kind"] not in (
                            "person_photo", "image_unclassified", "license_back"):
                        item.update(state="failed", reason="no_text", pages=len(raw["pages"]))
                        continue
                    recognized.append(document)
                    item.update(state="pending", pages=len(raw["pages"]),
                                last_line=max((r[2] for r in raw["rows"] if type(r[2]) is int), default=0),
                                engine=" + ".join(dict.fromkeys(raw["pages"])))
                except Exception:
                    item.update(state="failed", reason="unreadable")
            record["groups"] = material_sorting.group_documents(recognized, date.today())
            # 本地可归属的地址和有明确冲突的材料都不消耗云配额。
            supplemented = False
            for doc in recognized:
                if doc["id"] not in address_inputs or doc.get("association") or doc.get("review_reason") not in (
                        "address_not_read", "partial_address", "address_not_verified"):
                    continue
                raw, path = address_inputs[doc["id"]]
                try:
                    aid.enrich(doc, raw, path, unmatched_address=doc["review_reason"] == "address_not_verified")
                    supplemented |= bool(doc.get("address_vision_rows"))
                except Exception:
                    aid.states["unavailable"] += 1
            if supplemented:
                record["groups"] = material_sorting.group_documents(recognized, date.today())
            sorting_photos.associate_photos(recognized, record["groups"], lambda doc: self.source(batch_id, doc),
                                           self.root, record.get("baseline") or batch_id)
            attached = {doc_id: group_id for group_id, group in record["groups"].items()
                        for doc_id in group["documents"]}
            recognized_by_id = {doc["id"]: doc for doc in recognized}
            for item in record["documents"]:
                doc = recognized_by_id.get(item["id"])
                if doc is None:
                    continue
                fields = serialize_doc({**doc, "path": Path(doc["path"])}, Path("."))["fields"]
                group = attached.get(item["id"])
                item.update(kind=doc["kind"], subtype=doc["subtype"], fields=fields, routing=doc["routing"],
                            blocks=doc.get("blocks", []), date_blocks=doc.get("date_blocks", []),
                            hard=doc["hard"], suggestion=group, association=doc.get("association"),
                            vision_fields=doc.get("vision_fields", []), candidates=doc.get("candidates", []),
                            observations=doc.get("observations", []),
                            address_vision_evidence=material_sorting.evidence_rows(
                                doc["id"], doc.get("address_vision_rows", [])),
                            barcode_status=doc.get("barcode_status"),
                            person=person_of(doc),
                            reason=("suggested" if group else self.pending_reason(doc, record["groups"])))
            record.update(status="ready", version=1)
        except Exception:
            record.update(status="failed", error="分拣未完成，已保留接收清单，请重新导入")
            record["groups"] = {}
            for doc in record["documents"]:
                if doc["state"] in ("stored", "pending"):
                    doc.update(state="failed", reason="unreadable", suggestion=None)
        record["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        record["vision"] = aid.summary() if aid else {"external_calls": 0, "mode": "local"}
        record["capabilities"] = self.capabilities()
        record["counts"] = self.counts(record)
        self.save(record)

    @staticmethod
    def pending_reason(doc, groups):
        if doc["hard"]:
            return doc["hard"][0]
        if doc.get("review_reason"):
            return doc.get("review_reason")
        if doc.get("blocks"):
            return doc["blocks"][0]
        if doc["kind"] in intake_rules.IDENTITY:
            return "identity_requires_link"
        for group in groups.values():
            if doc["id"] in group["candidates"]:
                return group["basis"] if not group["ready"] else "no_corroboration"
        return "unclassified" if doc["kind"] == "other" else "no_corroboration"

    @staticmethod
    def status(record, doc):
        review = record["reviews"].get(doc["id"], {})
        if review.get("decision") == "exclude":
            return "excluded", None
        if doc["state"] != "pending":
            return doc["state"], None
        if review.get("decision") == "assign":
            return "confirmed", review["group"]
        if doc.get("suggestion"):
            return "suggested", doc["suggestion"]
        return "pending", None

    @classmethod
    def counts(cls, record):
        counts = dict.fromkeys(("waiting", "stored", "suggested", "confirmed", "pending", "excluded", "failed"), 0)
        for doc in record["documents"]:
            status, _ = cls.status(record, doc)
            counts[status] += 1
        return {"total": len(record["documents"]), **counts}

    @staticmethod
    def review_stage(doc, status, group):
        """说明复核卡点。材料已归属时另外显示导出拦截。"""
        if group and (doc.get("blocks") or doc.get("hard")):
            return "export_hold"
        if status == "failed" or (status == "pending" and doc.get("reason") in (
                "image_no_readable_address", "identity_back_no_number", "identity_barcode_dependency")):
            return "read"
        if status == "pending" and doc.get("kind") in ("other", "identity_uncertain"):
            return "type"
        if status == "pending":
            return "ownership"
        return None

    def public(self, record):
        groups = [{"id": group_id, **group, "export": record["exports"].get(group_id, {}).get("receipt")}
                  for group_id, group in record["groups"].items()]
        names = {group["id"]: group["name"] for group in groups}
        docs = []
        for doc in record["documents"]:
            status, group = self.status(record, doc)
            review = record["reviews"].get(doc["id"])
            fields = {key: {"value": value["value"], "regions": [
                {"page": region["page"], "location": region["location"]} for region in value["regions"]]}
                for key, value in doc.get("fields", {}).items()}
            candidates = [{"group": item["group"], "name": names.get(item["group"]), "basis": item.get("basis"),
                           "evidence": item.get("evidence", [])} for item in doc.get("candidates", [])]
            docs.append({**{key: value for key, value in doc.items() if key not in ("fields", "state")},
                         "candidates": candidates, "status": status, "group": group, "review": review,
                         "review_stage": self.review_stage(doc, status, group),
                         "fields": fields})
        return {**self.summary(record), "documents": docs, "groups": groups, "mock": False,
                "capabilities": record.get("capabilities"),
                "assigned_blocked": sum(bool(doc["group"] and (doc.get("blocks") or doc.get("hard"))) for doc in docs),
                "vision_available": bool(self.helper and self.helper.available(record["id"]))}

    def reconciliation(self, record):
        """给批次所有者逐份对照业务归属，仅列证据位置，不附 OCR 正文。"""
        public = self.public(record)
        names = {group["id"]: group["name"] for group in public["groups"]}
        return {**self.summary(record), "assigned_blocked": public["assigned_blocked"],
                "capabilities": public["capabilities"], "documents": [{
            "id": doc["id"], "path": doc["path"], "sha256": doc.get("sha256"), "status": doc["status"],
            "reason": doc["reason"], "company": names.get(doc["group"]),
            "kind": doc.get("kind"), "export_blocks": doc.get("hard", []) + doc.get("blocks", []),
            "review_stage": doc["review_stage"],
            "date_blocks": doc.get("date_blocks", []), "barcode_status": doc.get("barcode_status"),
            "candidates": doc["candidates"], "references": (doc.get("association") or {}).get("references", []),
            "observations": doc.get("observations", []),
            "address_vision_evidence": doc.get("address_vision_evidence", []),
            "evidence": {key: field["regions"] for key, field in doc["fields"].items()},
            "review": doc["review"],
        } for doc in public["documents"]]}

    @staticmethod
    def check_version(record, body):
        if record["status"] != "ready" or type(body.get("version")) is not int or body["version"] != record["version"]:
            raise ApiError(409, "分拣清单已变化，请刷新后重新核对")

    @staticmethod
    def check_position(doc, position):
        if type(position) is not int or not 1 <= position <= (doc.get("last_line") or doc.get("pages", 0)):
            raise ApiError(400, "请填写有效的原件页码或 TXT 行号")

    def review(self, batch_id, user, body):
        with self.lock:
            record = self.read(batch_id, user)
            self.check_version(record, body)
            doc = self.document(record, body.get("document"))
            if doc["state"] == "excluded" or any(doc["id"] in item["members"] for item in record["exports"].values()):
                raise ApiError(409, "已导出或系统排除的材料无法修改")
            decision, reason = body.get("decision"), body.get("reason")
            if decision == "reset":
                record["reviews"].pop(doc["id"], None)
                review = {"decision": "reset", "by": user["username"], "at": iso_now()}
            else:
                if decision not in ("assign", "exclude") or not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 400:
                    raise ApiError(400, "请输入 3–400 字的复核理由")
                review = {"decision": decision, "reason": reason.strip(), "by": user["username"], "at": iso_now()}
                if decision == "assign":
                    self.confirm_assignment(record, doc, body, review)
                record["reviews"][doc["id"]] = review
            record.setdefault("review_history", []).append({"document": doc["id"], **review})
            record["version"] += 1
            record["counts"] = self.counts(record)
            self.save(record)
            return self.public(record)

    def confirm_assignment(self, record, doc, body, review):
        group_id = body.get("group")
        group = record["groups"].get(group_id) if isinstance(group_id, str) else None
        if (doc["state"] != "pending" or doc.get("hard") or not group or
                group["conflict"] or group_id in record["exports"]):
            raise ApiError(409, "材料受异常规则限制，或目标公司有冲突、已导出")
        if body.get("proof_document") not in group["proofs"]:
            raise ApiError(400, "请选择目标公司的可定位登记或税号证明")
        proof = self.document(record, body["proof_document"])
        if self.status(record, proof)[0] == "excluded":
            raise ApiError(409, "目标公司的证明已被排除")
        self.check_position(doc, body.get("position"))
        self.check_position(proof, body.get("proof_position"))
        if doc.get("last_line") and not any(row.location == body["position"]
                                             for row in demo.read_regions(self.source(record["id"], doc), None)):
            raise ApiError(400, "材料所选行没有可复核的正文")
        if not any(self.region_position(proof, region) == body["proof_position"]
                   for key in ("company", "ein", "registration", "party")
                   for region in proof["fields"].get(key, {}).get("regions", [])):
            raise ApiError(400, "请选择公司证明中已定位的名称、编号或人员证据")
        for key in ("ein", "registration"):
            value = doc["fields"].get(key, {}).get("value")
            if value and group[key] and value not in group[key]:
                raise ApiError(409, "材料编号与目标公司证据冲突")
        company = doc["fields"].get("company", {}).get("value")
        if company and intake_rules.comparable_name(company) != intake_rules.comparable_name(group["name"]):
            raise ApiError(409, "材料正文公司名与目标公司冲突")
        review.update(group=group_id, position=body["position"],
                      proof_document=proof["id"], proof_position=body["proof_position"])

    @staticmethod
    def region_position(doc, region):
        return region["location"] if doc.get("last_line") else region["page"]

    def current_proofs(self, record, group):
        """仅用当前仍保留的正文证据复核原本自动建议的依据。"""
        proofs = [self.document(record, key) for key in group["proofs"]]
        proofs = [doc for doc in proofs if self.status(record, doc)[0] != "excluded"]
        if "anchors" in group:
            return proofs
        state = [doc for doc in proofs if doc["routing"]["rule"] == "company_ca"]
        if group["basis"] == "ein_and_filing" and (not state or not any(
                doc["routing"]["rule"] == "federal_ein" and "ein" in doc["fields"] for doc in proofs)):
            return []
        if group["basis"] == "independent_filings" and (len({doc["subtype"] for doc in state}) < 2 or
                                                         len({doc["sha256"] for doc in state}) < 2):
            return []
        if group["basis"] == "located_registration" and not any("registration" in doc["fields"] for doc in state):
            return []
        return proofs

    def plan(self, record, body, *, browser_delivery=False):
        self.check_version(record, body)
        key = body.get("group")
        group = record["groups"].get(key) if isinstance(key, str) else None
        if not group or group["conflict"] or key in record["exports"]:
            raise ApiError(409, "目标公司有冲突、已导出或不存在")
        name = group.get("ein_name")
        if not name or group.get("ein_name_status") != "ok":
            raise ApiError(409, "EIN 税号信未读出完整公司法定名，请先核对主体证据再按标准名称导出")
        company = demo.safe_component(name)
        if not company:
            raise ApiError(409, "EIN 主体名称不含可用的文件名字符，请核对税号信正文")
        day = export_day()
        # 外层目录为「日期 + 当日序号 + 公司法定名」：序号两位、从 01 起，按当天已完成的
        # 全局导出数递增（见 daily_export_count），公司名以字母开头故序号不会与日期粘连。
        sequence = self.daily_export_count(day) + 1
        directory = day + f"{sequence:02d}" + company
        if len(directory) > 120:
            raise ApiError(409, "公司法定名过长，无法生成标准导出目录")
        proofs = self.current_proofs(record, group)
        plan = {"version": record["version"], "group": key, "company": name,
                "folder": directory, "directory": directory, "exported_on": day,
                "included": [], "excluded": [], "pending": [],
                "proofs": [{"id": doc["id"], "sha256": doc["sha256"]} for doc in proofs]}
        used_names, counts = set(), defaultdict(int)
        for doc in record["documents"]:
            status, destination = self.status(record, doc)
            entry = {"id": doc["id"], "path": doc["path"], "reason": doc["reason"],
                     "status": status, "group": destination}
            if destination == key and status in ("suggested", "confirmed"):
                review = record["reviews"].get(doc["id"])
                if doc.get("hard"):
                    plan["pending"].append({**entry, "reason": doc["hard"][0]})
                    continue
                # 证件日期、版式等异常保留阻塞，自动建议归组不等于可正式入档。
                if doc.get("blocks"):
                    plan["pending"].append({**entry, "reason": doc["blocks"][0]})
                    continue
                if status == "suggested" and not proofs:
                    raise ApiError(409, "自动归属的交叉证据已排除，请重新复核对应材料")
                association = doc.get("association")
                if status == "suggested" and association and not all(
                        self.status(record, self.document(record, key))[0] != "excluded"
                        for key in association["proofs"]):
                    raise ApiError(409, "纳入材料依赖的主体或人员证明已排除，请重新复核")
                if (status == "suggested" and association and association["basis"] in
                        ("located_photo_relationship", "linked_identity_back", "located_ssn_identity_relationship")
                        and self.status(record, self.document(record, association["proofs"][0]))[1] != key):
                    raise ApiError(409, "关联的证件归属已变化，请重新复核")
                if review and self.status(record, self.document(record, review["proof_document"]))[0] == "excluded":
                    raise ApiError(409, "纳入材料的复核证明已排除，请重新确认")
                counts[doc["kind"]] += 1
                file = demo.attachment_name(name, doc["kind"], Path(doc["path"]).suffix, counts[doc["kind"]])
                if len(file) > 160:
                    raise ApiError(409, "材料标准命名过长，请先核对公司法定名与材料类型")
                if file.casefold() in used_names:
                    raise ApiError(409, "附件标准命名冲突，请排除重复材料")
                used_names.add(file.casefold())
                plan["included"].append({**entry, "file": file, "sha256": doc["sha256"], "review": review,
                                         "association": association})
            elif status in ("pending", "failed"):
                plan["pending"].append(entry)
            else:
                plan["excluded"].append({**entry, "reason": "different_group" if destination else
                                         "manual_exclusion" if record["reviews"].get(doc["id"]) else doc["reason"]})
        if not plan["included"]:
            raise ApiError(409, "本公司还没有可导出的材料，请先核对归属")
        if not any(doc["id"] in group["proofs"] for doc in plan["included"]):
            raise ApiError(409, "本组至少需要一份可定位的公司登记或税号证明")
        plan["revision"] = sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
        return plan

    def export(self, batch_id, user, body):
        with self.lock:
            record = self.read(batch_id, user)
            key = body.get("group")
            if body.get("confirmed") is not True:
                raise ApiError(400, "请先确认当前预览的纳入、排除及待确认材料")
            previous = record["exports"].get(key) if isinstance(key, str) else None
            if previous and previous["receipt"]["revision"] == body.get("revision"):
                return self.public(record)
            plan = self.plan(record, body)
            if plan["revision"] != body.get("revision"):
                raise ApiError(409, "预览内容已变化，请重新预览")
            destination = self.root / "exports" / batch_id
            if not destination.resolve().is_relative_to(self.root):
                raise ApiError(409, "本机导出路径已变化")
            destination.mkdir(parents=True, exist_ok=True)
            target = destination / plan["directory"]
            manifest = {"folder": plan["folder"], "exported_on": plan["exported_on"],
                        "scope": "sorting_export", "company": plan["company"],
                        "ein_evidence": record["groups"][key].get("ein_evidence", []),
                        "approval": {"revision": plan["revision"], "version": plan["version"], "group": key,
                                     "basis": record["groups"][key]["basis"], "by": user["username"], "at": iso_now()},
                        # 单家公司目录不携带其他公司或待确认文件的路径；完整清单另从批次下载。
                        "pending": self.manifest_disposition(plan["pending"]),
                        "excluded": self.manifest_disposition(plan["excluded"]), "proofs": plan["proofs"]}
            entries = []
            try:
                supporting = {item["id"] for item in plan["proofs"]}
                for item in plan["included"]:
                    doc = self.document(record, item["id"])
                    supporting.add(doc["id"])
                    if item["review"]:
                        supporting.add(item["review"]["proof_document"])
                    entries.append((self.source(batch_id, doc), {
                        **item, "kind": doc["kind"], "original_name": PurePosixPath(doc["path"]).name}))
                for doc_id in supporting:
                    doc = self.document(record, doc_id)
                    if not Store.matches_original(self.source(batch_id, doc), doc["sha256"]):
                        raise ValueError("source_changed")
                # 同一版本已写盘但数据库回执未保存，重试时核对全部文件后补记回执。
                if target.is_symlink():
                    raise ValueError("archive_conflict")
                if target.exists():
                    previous_manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
                    if (previous_manifest.get("approval", {}).get("revision") != plan["revision"] or
                            previous_manifest.get("documents") != [item for _, item in entries] or
                            any(not Store.matches_original(target / item["file"], item["sha256"])
                                for _, item in entries)):
                        raise ValueError("archive_conflict")
                else:
                    demo.publish_archive(destination, plan["directory"], entries, manifest, nested=False)
            except (ValueError, OSError):
                raise ApiError(409, "导出目录冲突，或原件内容已变化，请重新核对") from None
            record["exports"][key] = {"members": [item["id"] for item in plan["included"]],
                                      "receipt": {"folder": plan["folder"], "revision": plan["revision"],
                                                  "exported_on": plan["exported_on"],
                                                  "path": target.relative_to(self.root.parent.parent.parent).as_posix(),
                                                  "count": len(entries)}}
            record["version"] += 1
            self.save(record)
            return self.public(record)

    @staticmethod
    def manifest_disposition(entries):
        return [{key: item[key] for key in ("id", "status", "reason")} for item in entries]
