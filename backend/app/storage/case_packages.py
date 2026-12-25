"""档案详情的标准材料包。所有材料一律随档导出，无法标准命名时按原文件名兜底。

目录名固定为「档案编号 + 公司完整法定名」，中间不加分隔符；旧编号前段兼容
仍沿用既有日期与流水号归一，待业务确认是否改为原编号原文。
法定名无法确认时目录只保留档案编号，仍可正常导出。类型或归属未确认的材料按
原文件名一并导出，并在例外清单提示复核。manifest.json 留在系统单独下载，
不计入成品。
"""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import shutil
from pathlib import PurePosixPath
from tempfile import TemporaryFile
from zipfile import ZipFile

from backend.app.services import demo, local_recognition, street_quality
from backend.app.storage.local_case_store import ApiError

UNKNOWN = {"other", "identity_uncertain", "image_unclassified"}
PERSON = {"license", "license_back", "passport", "ssn_record", "person_photo"}
READ_FAILURES = {
    "processing_limit": ("read_limit", "读件超出页数或像素上限，请人工确认材料类型"),
    "unreadable": ("unreadable", "原件无法读取（损坏或加密），请人工确认材料类型"),
    "ocr_failed": ("unreadable", "识别引擎读取失败，请人工确认材料类型"),
    "original_changed": ("original_changed", "原件与识别摘要不一致，请重新上传或核对"),
}
DAILY_NUMBER = re.compile(r"\d{8}\d{2,9}")
LEGACY_NUMBER = re.compile(r"[A-Za-z](\d{8})(\d{8})")
FILE_EVIDENCE_COPY = re.compile(
    r"——(?:法人信誉报告|地址街景|Smarty合并图|OpenCorporates公司|OpenCorporates人员|主体核验)\.[^.]+$", re.I)


def valid_day(value):
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError:
        return False
    return True


def folder_prefix(number, created_at):
    """目录名前段与取值来源：保留档案编号原文。

    新制编号是 YYYYMMDD+当日序号（2026112801）；旧制编号是类型字母+YYYYMMDD+
    8 位流水号（K2026112615097971）。历史编号只用于识别来源，不删除类型字母，
    确保目录何时生成都能反查到完整档案编号。
    """
    if DAILY_NUMBER.fullmatch(number) and valid_day(number[:8]):
        return number, "case_number"
    match = LEGACY_NUMBER.fullmatch(number)
    if match and valid_day(match[1]):
        return number, "legacy_number"
    return number, "case_number_fallback"


def set_type(store, number, document, kind, user):
    """人工类型与 OCR 快照独立，重跑后仍优先显示人工结果。"""
    if not isinstance(kind, str) or kind not in local_recognition.TYPES:
        raise ApiError(422, "请选择有效的材料类型")
    with store.db(write=True) as db:
        store.require_case(db, number, user)
        if not db.execute("SELECT 1 FROM documents WHERE case_no=? AND id=?", (number, document)).fetchone():
            raise ApiError(404, "材料不存在")
        db.execute("""INSERT INTO case_material_types(document_id,kind) VALUES (?,?)
                      ON CONFLICT(document_id) DO UPDATE SET kind=excluded.kind""", (document, kind))
    return store.detail(number, user)


def set_name(store, number, source, position, name, user):
    """Save an editable download label without changing original bytes, OCR inputs or intake history.

    The extension stays fixed so the displayed and downloaded file keeps its actual format.
    """
    if source not in ("document", "sheet") or not isinstance(name, str):
        raise ApiError(422, "请输入有效的文件名")
    name = name.strip()
    if (not name or len(name) > 255 or name in (".", "..") or
            any(ch in name for ch in '/\\:*?"<>|') or any(ord(ch) < 32 for ch in name)):
        raise ApiError(422, "文件名不能为空，且不能包含路径或特殊字符")
    with store.db(write=True) as db:
        store.require_case(db, number, user)
        if source == "document":
            row = db.execute("SELECT filename FROM documents WHERE case_no=? AND id=?", (number, position)).fetchone()
        else:
            row = db.execute("SELECT filename FROM case_sheet_images WHERE case_no=? AND position=?",
                             (number, position)).fetchone()
        if row is None:
            raise ApiError(404, "文件不存在")
        extension = PurePosixPath(row["filename"]).suffix
        if PurePosixPath(name).suffix.casefold() != extension.casefold():
            raise ApiError(422, "请保留原文件扩展名" + extension)
        db.execute("""INSERT INTO case_file_names(case_no,source,position,display_name) VALUES (?,?,?,?)
                      ON CONFLICT(case_no,source,position) DO UPDATE SET display_name=excluded.display_name""",
                   (number, source, position, name))
    return store.detail(number, user)


def block_reason(company, company_name, info, kind, holder_ready):
    """返回 (原因代码, 说明)；None 表示可按标准名导出。

    类型已识别的材料一律按标准名导出——归属未核对只登记待复核提示，
    不再改变导出文件名。只有类型本身无法确认（无规则、无正文、读件失败）
    或公司法定名缺失时才回退原名。人工确认过类型（reviewed_type）直接通过。
    """
    if not company_name:
        if company.get("status") == "conflict":
            return "company_conflict", "公司法定名存在冲突，需先确认主体后再导出"
        return "company_missing", "缺少可靠的公司法定名，需先补全主体后再导出"
    if info.get("reviewed_type"):
        return None
    status = info.get("ocr_status")
    # 标准信誉报告/街景和已关联照片即使无文字也可安全复制；原件摘要仍会逐项校验。
    recognized_by_name = bool(FILE_EVIDENCE_COPY.search(info.get("filename", "")))
    linked_person = bool(info.get("person_link"))
    if status in READ_FAILURES and not recognized_by_name and not linked_person:
        return READ_FAILURES[status]
    if kind in UNKNOWN or kind not in local_recognition.TYPES:
        if status == "no_fields":
            return "no_rule", "已有正文但缺分类规则，请人工确认材料类型"
        if status == "no_text":
            return "no_text", "OCR 没有可用正文，请人工确认材料类型"
        return "type_unknown", "材料类型无法确认，请人工确认"
    return None


def fallback_name(original_name, seen):
    """未确认材料按原名导出；与已用名重名时追加序号，避免相互覆盖。"""
    name = original_name
    duplicate = 1
    while name.casefold() in seen:
        duplicate += 1
        stem, dot, suffix = original_name.rpartition(".")
        name = f"{stem}（{duplicate}）{dot}{suffix}" if dot else f"{original_name}（{duplicate}）"
    seen.add(name.casefold())
    return name


def rental_info_text(row):
    """地址表该行的租房信息正文：电话/价格/中介姓名打包成一个文件随档导出。

    缺失的行跳过该项，不生成空文件；三项都有值时按标签逐行列出。
    """
    phone = str(row["phone"] or "").strip()
    price = str(row["price"] or "").strip()
    agent = str(row["agent"] or "").strip()
    if not (phone or price or agent):
        return ""
    lines = []
    if phone:
        lines.append("电话：" + phone)
    if price:
        lines.append("价格：" + price)
    if agent:
        lines.append("中介姓名：" + agent)
    return "\n".join(lines) + "\n"


def preview(store, number, user):
    """历史原件只回退到可查到的附件记录，无法恢复的上传映射明确标记。"""
    with store.db() as db:
        db.execute("BEGIN")
        row = store.require_case(db, number, user)
        detail = store.detail_from(db, row)
        docs = {doc["id"]: dict(doc) for doc in db.execute("SELECT * FROM documents WHERE case_no=?", (number,))}
        entries = [dict(entry) for entry in db.execute("SELECT * FROM intake_entries WHERE case_no=? ORDER BY id", (number,))]
        evidence = [dict(item) for item in db.execute(
            """SELECT * FROM address_evidence_versions WHERE case_no=? AND (document_id IS NOT NULL OR kind='street_view')
               ORDER BY id""", (number,))]
        sheet_images = [dict(item) for item in db.execute(
            "SELECT position,kind,filename,sha256 FROM case_sheet_images WHERE case_no=? ORDER BY position",
            (number,))]
    # 「法人公司查重」列已按业务要求停用：新档案不再入档，历史档案导出时跳过。
    sheet_images = [item for item in sheet_images if item["kind"] != "person_check"]
    current_evidence = {}
    street_docs = {key for key, doc in docs.items() if doc["role"] == "evidence:street_view"}
    for item in reversed(evidence):
        if item["kind"] == "street_view" and not item["invalid"]:
            if "street_view" in current_evidence:
                continue
            meta = json.loads(item["metadata_json"] or "{}")
            index = street_quality.stored_default(item, meta, street_docs)
            if index is not None:
                current_evidence["street_view"] = meta["candidates"][index]["document_id"]
            elif item["status"] == "succeeded" and (item["manual"] or meta.get("street_rule")):
                current_evidence["street_view"] = item["document_id"]
            else:
                current_evidence["street_view"] = None
            continue
        if item["document_id"] and not item["invalid"] and item["kind"] not in current_evidence:
            current_evidence[item["kind"]] = item["document_id"]
    current_evidence_ids = set(current_evidence.values())
    evidence_document_ids = {item["document_id"] for item in evidence}
    evidence_document_ids.update(street_docs)
    typed = {doc["id"]: doc for doc in detail["documents"]}
    fields = {field["key"]: field for field in detail["fields"]}
    company = fields.get("company.name", {})
    # 人工确认名为可信主名；自动名仍要求定位来源，人工值已跳过 OCR 阈值。
    trusted_name = company.get("status") == "verified" or company.get("method") == "manual"
    company_name = company.get("value") if company.get("value") and (
        trusted_name or company.get("status") == "extracted" and company.get("sources")) else ""
    holder = fields.get("officer.name", {})
    holder_ready = bool(holder.get("value")) and holder.get("status") in ("extracted", "verified")
    prefix, name_source = folder_prefix(number, row["created_at"])
    # 单档材料包按完整公司名生成目录，避免截断后与法定名不一致。
    component = demo.safe_component(company_name or "")
    # 公司法定名缺失或冲突时目录只保留档案编号，保证任何档案都能导出。
    folder = prefix + component
    missing_history = set(docs) - {entry["document_id"] for entry in entries if entry["status"] == "accepted"}
    # 没有接收记录的历史原件最多补一条可追溯副本，连同后续确知的去重条目分别导出。
    for key in sorted(missing_history):
        doc = docs[key]
        entries.append(dict(document_id=key, original_name=doc["filename"], relative_path=doc["filename"],
                            extension=PurePosixPath(doc["filename"]).suffix, digest=doc["digest"], status="historical", reason=None))
    planned, rejected, exceptions, seen, counter = [], [], [], set(), Counter()
    # 类型已识别但归属未核对的材料仍按标准名导出，同时在例外清单登记待复核。
    # 地址表截图按业务名随档导出：smarty→地址查验、street_view→地址街景、
    # duplicate_check→查重，与同名标准材料共用一套命名。
    sheet_kind_names = {"smarty": "地址查验", "street_view": "地址街景", "duplicate_check": "查重"}
    sheet_used = set()
    for position, entry in enumerate(entries, 1):
        data = {key: entry[key] for key in ("original_name", "relative_path", "extension", "status")}
        if entry["status"] == "rejected":
            rejected.append({**data, "reason": entry["reason"]})
            continue
        doc_id = entry["document_id"]
        if doc_id in evidence_document_ids and doc_id not in current_evidence_ids:
            continue
        info = typed[doc_id]
        kind = info.get("doc_type") or "other"
        suffix = entry["extension"].lower()
        if reason := block_reason(company, company_name, info, kind, holder_ready):
            # 类型本身无法确认：按原文件名一并导出，并登记待复核提示。
            code, message = reason
            exceptions.append({**data, "document_id": doc_id, "reason": code, "message": message})
            name = fallback_name(info.get("display_name") or entry["original_name"], seen)
            planned.append({**data, "document_id": doc_id, "export_name": name, "kind": kind,
                            "sha256": entry["digest"], "review": "pending"})
            continue
        while True:
            counter[kind] += 1
            name = demo.attachment_name(company_name, kind, suffix, counter[kind])
            if name.casefold() not in seen:
                break
        seen.add(name.casefold())
        review = "manual" if info.get("reviewed_type") else "automatic"
        if kind in PERSON and not info.get("person_link") and not info.get("reviewed_type"):
            exceptions.append({**data, "document_id": doc_id, "reason": "ownership_unknown",
                               "message": "材料类型已识别，持证人归属待复核"})
            review = "pending"
        planned.append({**data, "document_id": doc_id, "export_name": name, "kind": kind, "sha256": entry["digest"],
                        "review": review})
    sheet_images = sorted(sheet_images, key=lambda item: item["position"])
    sheet_named = []
    for item in sheet_images:
        label = sheet_kind_names.get(item["kind"])
        if not label:
            continue
        index = 1
        while True:
            name = demo.attachment_name(company_name, "other", PurePosixPath(item["filename"]).suffix, index)
            candidate = name.replace(demo.material_type("other"), label)
            if candidate.casefold() not in seen and candidate.casefold() not in sheet_used:
                break
            index += 1
        sheet_used.add(candidate.casefold())
        sheet_named.append({**item, "export_name": candidate})
    result = {"folder": folder, "ready": bool(planned),
              "items": planned, "exceptions": exceptions, "rejected": rejected,
              "historical": bool(missing_history), "manifest_count": 1,
              "case_no": number,
              "sheet_images": [{"position": item["position"], "kind": item["kind"],
                                "filename": item["filename"],
                                "export_name": item["export_name"],
                                "sha256": item["sha256"]} for item in sheet_named],
              "name_basis": "manual" if company_name and trusted_name else "company" if company_name
              else "case_number",
              "name_source": name_source}
    # 地址表该行的租房信息（电话/价格/中介姓名）：打包成一个文本随档导出，
    # 命名与其他材料一致（公司名——租房信息.txt）；该行三项全空时不生成。
    rental = rental_info_text(row)
    if rental and company_name:
        result["rental_info"] = {"export_name": demo.attachment_name(company_name, "rental_info", ".txt", 1),
                                 "content": rental}
    result["version"] = sha256(json.dumps(result, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return result, docs


def manifest(plan):
    """对账清单：记录原名、导出名、类型、核对状态、拒收原因与摘要。"""
    return {
        "folder": plan["folder"],
        "counts": {"originals": len(plan["items"]), "rejected": len(plan["rejected"]),
                   "exceptions": len(plan["exceptions"]), "manifest": plan["manifest_count"],
                   "sheet_images": len(plan.get("sheet_images", [])),
                   "rental_info": 1 if plan.get("rental_info") else 0},
        "entries": [{"original_name": item["original_name"], "export_name": item["export_name"],
                     "kind": item["kind"], "review": item["review"], "status": item.get("status", "exported"),
                     "sha256": item["sha256"]} for item in plan["items"]],
        "sheet_images": [{"export_name": item["export_name"], "kind": item["kind"],
                          "source": "公司地址表", "status": "exported",
                          "sha256": item["sha256"]} for item in plan.get("sheet_images", [])],
        "rental_info": ({"export_name": plan["rental_info"]["export_name"],
                         "source": "公司地址表", "status": "exported"}
                        if plan.get("rental_info") else None),
        "rejected": [{"original_name": item["original_name"], "reason": item["reason"],
                      "status": "rejected"} for item in plan["rejected"]],
        "exceptions": [{"original_name": item["original_name"], "reason_code": item["reason"],
                        "reason": item["message"], "status": "exported_pending_review"}
                       for item in plan["exceptions"]],
        "version": plan["version"],
    }


def copy_entry(archive, original, arcname):
    """把原件流式写入 ZIP 并返回 (摘要, 状态)；原件缺失时跳过并标记。"""
    digest = sha256()
    try:
        with original.open("rb") as reader:
            with archive.open(arcname, "w") as writer:
                while chunk := reader.read(256 * 1024):
                    digest.update(chunk)
                    writer.write(chunk)
    except FileNotFoundError:
        return "", "missing"
    return digest.hexdigest(), "exported"


def write_zip(output, store, plan, docs):
    """无论材料类型、归属或原件状态如何都尽力打出完整 ZIP。

    缺失的原件或截图跳过并标记 missing，不打断整包；写出的条目回填实际摘要，
    保证清单与导出副本一致。
    """
    with ZipFile(output, "w", allowZip64=True) as archive:
        for item in plan["items"]:
            original = store.originals / docs[item["document_id"]]["path"]
            digest, status = copy_entry(archive, original, plan["folder"] + "/" + item["export_name"])
            item["status"] = status
            if status == "exported":
                item["sha256"] = digest
        for item in plan.get("sheet_images", []):
            original = store.sheet_image_dir(plan["case_no"]) / item["filename"]
            digest, status = copy_entry(archive, original, plan["folder"] + "/" + item["export_name"])
            item["status"] = status
            if status == "exported":
                item["sha256"] = digest
        if plan.get("rental_info"):
            # 地址表该行的租房信息（电话/价格/中介姓名），与材料同一目录导出。
            archive.writestr(plan["folder"] + "/" + plan["rental_info"]["export_name"],
                             plan["rental_info"]["content"].encode("utf-8"))


BATCH_LIMIT = 1000


def batch_summary(report):
    """给响应头用的紧凑汇总；条目细节只留在 ZIP 内 manifest.json。"""
    return {"counts": report["counts"],
            "cases": [{key: case[key] for key in ("case_no", "status", "folder", "reason_code", "reason")}
                      for case in report["cases"]]}


def write_batch_zip(output, store, numbers, user):
    """批量导出：逐档预览与打包互相隔离，返回汇总 report。

    每档先按单档规则写入独立暂存 ZIP，全部校验通过后才复制进总包，
    保证失败档不会在总包里留下半截目录；未就绪、无权限档进入汇总
    报告而不阻塞其他档案。
    """
    unique = list(dict.fromkeys(value.strip() for value in numbers
                                if isinstance(value, str) and value.strip()))
    if not 1 <= len(unique) <= BATCH_LIMIT:
        raise ApiError(422, f"请选择 1–{BATCH_LIMIT} 个档案")
    # 档案编号顺序即地址表公司行序（行序决定编号），整包按编号升序排列。
    unique.sort()
    report = {"counts": {"total": len(unique), "exported": 0, "skipped": 0, "failed": 0},
              "cases": []}
    with ZipFile(output, "w", allowZip64=True) as archive:
        for number in unique:
            entry = {"case_no": number, "status": "skipped", "folder": "",
                     "reason_code": "preview_failed", "reason": "无法预览材料包", "version": "", "items": []}
            try:
                plan, docs = preview(store, number, user)
            except ApiError as error:
                entry["reason_code"] = "forbidden" if error.status == 404 else "preview_failed"
                entry["reason"] = error.detail
            except (OSError, ValueError):
                pass
            else:
                entry["version"] = plan["version"]
                if not plan["ready"]:
                    entry["reason_code"] = "not_ready"
                    entry["reason"] = "材料包没有可导出的材料"
                else:
                    with TemporaryFile() as staging:
                        try:
                            write_zip(staging, store, plan, docs)
                        except OSError as error:
                            entry["status"] = "failed"
                            entry["reason_code"] = "io_error"
                            entry["reason"] = str(error)
                        else:
                            staging.seek(0)
                            with ZipFile(staging) as staged:
                                for name in staged.namelist():
                                    with staged.open(name) as reader, archive.open(name, "w") as writer:
                                        shutil.copyfileobj(reader, writer, 256 * 1024)
                            entry.update(status="exported", folder=plan["folder"], reason_code="", reason="",
                                         items=[{"export_name": item["export_name"], "sha256": item["sha256"]}
                                                for item in plan["items"]])
            report["counts"][entry["status"]] += 1
            report["cases"].append(entry)
        manifest = {"generated_at": datetime.now(timezone.utc).isoformat(),
                    "counts": report["counts"], "cases": report["cases"]}
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return report
