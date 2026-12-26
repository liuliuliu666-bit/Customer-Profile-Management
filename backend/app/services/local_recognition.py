"""单档本地识别和字段校验；供隔离 Worker 及后续材料分拣调用。

输入已授权原件和 OCR 行区域，输出字段值、来源、材料类型和复核项。
此层无账号、数据库或外部查询。图片区域使用归一化坐标，文本保留原文行号。
"""
from collections import defaultdict
from dataclasses import asdict
from datetime import date
from pathlib import Path
import re

from backend.app.agents import recognition as agent
from backend.app.services import case_core_fields, case_requirements, company_name, demo, field_confidence, field_evidence, intake_rules, sorting_attachments, sorting_identity, sorting_subject
from backend.app.services import legal_person_name
from backend.app.services.extractors import legacy_identity
from backend.app.services.image_reading import ProcessingLimit, UnreadableOriginal
from backend.app.services.office_reading import OFFICE_MIME, read_office_lines
from backend.app.services.sorting_photos import PORTRAIT_LABEL, portrait_material

MAX_PAGES = 20
MAX_PDF_PAGES = 50
MAX_PIXELS = 16_000_000
READ_ISSUES = {
    "processing_limit": ("file_processing_limit", "超出安全处理限制"),
    "unreadable": ("file_unreadable", "文件损坏、加密或无法安全解码"),
    "ocr_failed": ("file_ocr_failed", "本地 OCR 执行失败，可重试"),
    "original_changed": ("file_original_changed", "原件缺失或摘要已变化"),
}


class OCRFailure(RuntimeError):
    """图片已经解码，识别引擎在处理正文时失败。"""
MIME = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".jfif": "image/jpeg", ".jpe": "image/jpeg",
        ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
        ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff",
        ".txt": "text/plain", ".heic": "image/heic", ".heif": "image/heic", **OFFICE_MIME}
TYPES = {"ein_notice": "EIN 税号信", "articles": "公司章程", "statement": "信息声明",
         "registration": "公司登记", "license": "驾照",
         "passport": "护照", "license_back": "法人驾照反面", "identity_uncertain": "证件类型待确认",
         "contact_note": "联系方式",
         "other": "待分类"}
TYPES.update({kind: demo.material_type(kind) for kind in
              ("application_notice", "credit_report", "ssn_record", "person_photo",
               "search_capture", "property_info", "street_view", "address_check",
               "operating_agreement", "entity_status_certificate", "bank_statement", "customs_bond",
               "bylaws", "meeting_minutes", "stock_certificate", "register_of_directors",
               "register_of_shareholders", "company_secretary_card", "certified_copy",
               "certificate_of_incumbency", "power_of_attorney", "customs_bond_application",
               "annual_report", "tax_return", "residence_card", "identity_photo",
               "smarty_evidence", "opencorporates_company", "opencorporates_officer")})
FIELDS = {
    "company.name": ("company", "公司法定名称", "company", "text", True, False),
    "company.ein": ("ein", "联邦税号 EIN", "company", "ein", True, True),
    "company.address": ("address", "待核验公司地址", "company", "text", False, False),
    "officer.id_type": ("kind", "证件类型", "officer", "text", True, False),
    "officer.name": ("holder", "持证人姓名", "officer", "text", True, True),
    "officer.id_issue": ("issue", "签发日期", "officer", "date", True, True),
    "officer.id_expire": ("expiry", "到期日期", "officer", "date", True, True),
    **case_core_fields.FIELDS,
}
ROUTE_ISSUES = {
    "layout_unknown": "证件版式或签发方待人工核对",
    "state_conflict": "州别证据冲突",
    "state_missing": "缺少可定位的州别证据",
    "state_unsupported": "该州材料规则待人工核对",
    "passport_foreign": "非美国护照版式待人工核对",
    "unclassified": "正文无法确定材料类型",
}
FIXED_HEADERS = (
    "INTERNAL REVENUE SERVICE", "EMPLOYER IDENTIFICATION NUMBER", "CALIFORNIA SECRETARY OF STATE",
    "ARTICLES OF ORGANIZATION", "ARTICLES OF INCORPORATION", "STATEMENT OF INFORMATION",
    "CALIFORNIA DRIVER LICENSE", "UNITED STATES OF AMERICA",
)
FIXED_LABELS = ("LEGAL NAME", "ENTITY NAME", "BUSINESS ADDRESS", "DATE OF ISSUE", "DATE OF EXPIRY",
                "GIVEN NAMES", "FIRST NAME", "LAST NAME", "SURNAME")


def rule_text(text):
    """Restore separators in fixed templates only; values still come from OCR."""
    upper = text.upper()
    for header in FIXED_HEADERS:
        if upper == header.replace(" ", ""):
            return header
    for label in FIXED_LABELS:
        compact = label.replace(" ", "")
        if upper.startswith(compact + ":"):
            return label + text[len(compact):]
    for label in ("FN", "LN"):
        if re.fullmatch(label + r"[A-Z'’-]{2,30}", upper):
            return label + " " + text[2:]
    return text


def read_original(path, ocr, on_page, *, layout=False):
    """Read one original, retaining page geometry or a stable text source label."""
    if path.suffix.lower() in OFFICE_MIME:
        lines = read_office_lines(path)
        return {"rows": [[text, 1, index] for index, (_, text) in enumerate(lines, 1)],
                "locations": {index: label for index, (label, _) in enumerate(lines, 1)},
                "pages": ["text"], "split_cells": layout}
    pages = []

    def completed(page, engine):
        pages.append(engine)
        on_page(page, engine)

    def recognize(image):
        try:
            return ocr(image)
        except (ValueError, RuntimeError, OSError) as error:
            raise OCRFailure("ocr_engine_failed") from error

    try:
        max_pages = MAX_PDF_PAGES if path.suffix.lower() == ".pdf" else MAX_PAGES
        rows = demo.read_regions(path, recognize, on_page=completed, max_pages=max_pages,
                                 max_pixels=MAX_PIXELS, split_cells=layout)
    except (ProcessingLimit, UnreadableOriginal, OCRFailure):
        raise
    except (ValueError, RuntimeError, OSError, OverflowError):
        raise UnreadableOriginal("original_decode_failed") from None
    return {"rows": [[r.text, r.page, r.location] for r in rows],
            "pages": pages or ["text"], "split_cells": layout}


def issue(code, message, field=None, status="warn"):
    return {"code": code, "message": message, "field_key": field, "status": status}


def field_rows():
    return [{ "key": key, "label": name, "group": group, "kind": kind, "required": required,
              "sensitive": sensitive, "value": "", "sources": []}
            for key, (_, name, group, kind, required, sensitive) in FIELDS.items()]


def late_passport_front(rows, today):
    """Recover a title outside the short header window using same-page TD3 checks."""
    front = [row for row in rows if row.page == 1]
    if any(re.search(rf"{demo.DRIVER}|{intake_rules.STATE_ID}", intake_rules.body(row.text), re.I)
           for row in front):
        return None
    title = demo.literal(demo.PASSPORT, front)
    if not title:
        return None
    checks = {}
    # TD3 行一是签发国，行二是国籍。签发国不清楚时保留护照候选，路由交人工。
    issuers = {}
    for row in front:
        token = re.sub(r"\s+", "", intake_rules.body(row.text))
        if match := re.match(r"^P<([A-Z]{3})[A-Z<]+<<", token):
            issuers[match[1]] = row
    for key, _, (row,) in case_core_fields.passport_mrz(front, today):
        checks.setdefault(id(row), (row, set()))[1].add(key)
    for row, keys in checks.values():
        if len(keys) >= 2:
            fields = demo.identity_candidates("passport", title, front)
            if len(issuers) != 1:
                return fields, {"state": None, "rule": "manual", "reason": "passport_issuer_uncertain"}
            issuer, issuer_row = next(iter(issuers.items()))
            if issuer == "USA":
                fields["jurisdiction"] = ("US", [issuer_row])
                return fields, {"state": "US", "rule": "passport_us", "reason": "issuer_header"}
            fields["jurisdiction"] = (issuer, [issuer_row])
            return fields, {"state": issuer, "rule": "manual", "reason": "passport_foreign"}
    return None


def face_model_directory(originals):
    """定位仓库 .local/face-models；未部署时由 portrait_material 回退 Haar。"""
    if originals is None:
        return None
    base = Path(originals).resolve()
    for candidate in (base.parent.parent / "face-models", base.parent / "face-models"):
        if candidate.is_dir():
            return candidate
    return None


def _person_key(value):
    """保留原词序和单词不足的来源，后者不能作为首尾匹配的依据。"""
    return legal_person_name.words(value)


def _person_names_compatible(left, right):
    """公司名确认和同名档案检查共用法人姓名规则，不按无序子集放行。"""
    key = legal_person_name.first_last(left)
    return bool(key) and key == legal_person_name.first_last(right)


def _person_groups_agree(groups):
    """Return whether every available source has a compatible person key."""
    groups = [set(group) for group in groups if group]
    if len(groups) < 2:
        return True
    for candidate in groups[0]:
        if all(any(_person_names_compatible(candidate, other) for other in group)
               for group in groups[1:]):
            return True
    return False


def _person_source_values(core, blocked, key):
    return {
        _person_key(item[1])
        for item in (*core.get(key, ()), *blocked.get(key, ()))
        if item[1] and _person_key(item[1])
    }


def _person_sources_corroborate(hard_groups, support_groups):
    """Accept a majority identity only when two independent role fields support it."""
    if not support_groups:
        return False
    candidates = set().union(*hard_groups)
    # 同一首尾姓名的多种中间名写法只计一个获佐证的候选人。
    supported = {
        legal_person_name.first_last(candidate) for candidate in candidates
        if sum(any(_person_names_compatible(candidate, other) for other in group)
               for group in support_groups) >= 2
    }
    return len(supported) == 1


def _restore_holder_spacing(core, blocked, sheet_officer):
    """仅凭地址表完整拼写和独立税务责任人共同佐证，恢复证件名中的空格。

    返回修正后的姓名或空串。拒绝多候选、被拦截证据、缩写猜测和姓氏变化。
    """
    if any(blocked.get(key) or len(core.get(key, ())) != 1
           for key in ("holder", "responsible_party")):
        return ""
    parts = sheet_officer.split() if sheet_officer else []
    if len(parts) < 3 or not all(part.isascii() and part.isalpha() for part in parts):
        return ""
    given, *middle, surname = parts
    party = _person_key(core["responsible_party"][0][1])
    if party not in {(given.upper(), surname.upper()), tuple(part.upper() for part in parts)}:
        return ""
    holder = core["holder"][0][1].split()
    if len(holder) != 2 or holder[1].casefold() != surname.casefold():
        return ""
    if holder[0].casefold() != (given + "".join(middle)).casefold():
        return ""
    # 只插入空格，保留证件大小写和原始 OCR 引用。
    offset = 0
    restored = []
    for part in parts[:-1]:
        restored.append(holder[0][offset:offset + len(part)])
        offset += len(part)
    return " ".join([*restored, holder[1]])


def _company_identity_resolution(core, blocked, sheet_officer=""):
    """Resolve legal-person evidence without letting one noisy role field block all.

    Holder/responsible-party/sheet observations are the hard sources. Organizer
    and registered-agent fields may legitimately refer to another person, so
    they never create a conflict by themselves; they only corroborate a hard
    source when both role fields agree with it.
    """
    responsible = _person_source_values(core, blocked, "responsible_party")
    holder = _person_source_values(core, blocked, "holder")
    sheet = {_person_key(sheet_officer)} if sheet_officer and _person_key(sheet_officer) else set()
    hard = [value for value in (responsible, holder, sheet) if value]
    if len(hard) < 2:
        return {"conflict": False, "corroborated": False}
    if _person_groups_agree(hard):
        return {"conflict": False, "corroborated": False}
    support = []
    for key in ("organizer", "registered_agent_name"):
        value = _person_source_values(core, blocked, key)
        if value:
            support.append(value)
    if _person_sources_corroborate(hard, support):
        return {"conflict": False, "corroborated": True}
    return {"conflict": True, "corroborated": False}


def _company_identity_conflict(core, blocked, sheet_officer=""):
    """Return whether legal-person evidence has an unresolved hard conflict."""
    return _company_identity_resolution(core, blocked, sheet_officer)["conflict"]


def extract_case(materials, texts, today=None, *, read_errors=None, originals=None, ocr=None,
                 cache_backfill=False, sheet_officer=""):
    """仅使用可定位的正文聚合已支持字段。ocr 供名区粘连时的有界局部重读。

cache_backfill 仅用于离线历史重算：旧类型只提示核对范围，人工类型参与字段归属，
无佐证的同档证件不合并。

公司身份冲突时也留空公司地址，避免跨公司取值。见证人材料和多份主档证件
无法安全合并为一人时转人工。
    """
    today = today or date.today()
    checks, document_results, companies, identities = [], {}, [], []
    name_rereads = {}
    rows_by_id, classification, backs = {}, {}, []
    classification_evidence = {}
    face_models = face_model_directory(originals)
    subject_analyses = {}
    name_truncated = []
    for doc in materials:
        title = "「" + doc["filename"] + "」"
        raw = texts.get(doc["id"])
        if not raw and not cache_backfill:
            status = (read_errors or {}).get(doc["id"], "unreadable")
            empty_kind, empty_fields, empty_route, empty_subtype = intake_rules.classify([], doc["filename"])
            empty_kind = sorting_attachments.classify([], empty_kind, doc["filename"])
            if empty_kind in intake_rules.IDENTITY or empty_kind == "license_back":
                document_results[doc["id"]] = {
                    "doc_type": empty_kind, "ocr_status": status,
                    **({"passport_side": empty_route["side"]} if empty_subtype == "passport_back" else {}),
                }
                classification[doc["id"]] = (empty_kind, empty_fields, empty_route)
                if empty_kind == "license_back":
                    backs.append((doc, {"kind": "license_back", "barcode_status": status, "rows": []}))
                elif doc["role"] == "primary":
                    identities.append((doc, empty_kind, empty_fields, empty_route))
            code, explanation = READ_ISSUES[status]
            document_results.setdefault(
                doc["id"],
                {"ocr_status": status, **({"doc_type": empty_kind} if empty_kind != "other" else {})},
            )
            checks.append(issue(code, title + explanation, status="error"))
            continue
        had_cache = bool(raw)
        raw = raw or {"rows": [], "pages": []}
        rows = [demo.Region(rule_text(t), page, loc if isinstance(loc, int) else tuple(loc))
                for t, page, loc in raw["rows"]]
        kind, fields, routing, subtype = intake_rules.classify(
            rows, doc["filename"], evidence_only=cache_backfill)
        if kind in ("other", "identity_uncertain") and (front := late_passport_front(rows, today)):
            kind = "passport"
            fields, routing = front
        kind = sorting_attachments.classify(rows, kind, doc["filename"])
        if cache_backfill:
            if not had_cache and doc.get("historical_type") == "person_photo":
                kind = "person_photo"
            review = doc.get("reviewed_type")
            historical = doc.get("historical_type") in {"license", "license_back", "identity_uncertain"}
            if kind == "other" and historical:
                kind = "identity_uncertain"
            if review:
                if review != kind and review in {"license", "passport"}:
                    fields = demo.identity_candidates(review, ("", rows[:1]), rows)
                    if review == "license":
                        routing = {**routing, "rule": "manual", "reason": "aamva_layout"}
                kind = review
        elif doc.get("classified_type") in ("license", "license_back"):
            kind = doc["classified_type"]
            if kind == "license_back":
                routing = {**routing, "rule": "manual", "reason": "license_back"}
        # 州证件统一走旧候选回退：补齐标题缺失字段，候选取到原行坐标。
        if kind == "license":
            for key, value, refs in legacy_identity.candidates(rows):
                # 旧候选比标题阶段的宽松匹配更可靠：同名键覆盖，避免把 DOB 当到期日。
                if key in ("holder", "issue", "expiry"):
                    fields[key] = (value, refs)
                elif key == "kind" and key not in fields:
                    fields[key] = (value, refs)
        # Worker 已核对原件摘要。只在本机读取 PDF417，条码载荷和未匹配的号码不进入识别结果。
        if kind == "license" and (routing["rule"] == "driver_ca" or routing.get("reason") == "aamva_layout"):
            front = {"kind": kind, "fields": fields, "rows": rows}
            sorting_identity.inspect(front, None)
            if "holder" not in fields and ocr is not None and originals is not None:
                # 名区被整页 OCR 粘连时的有界局部重读：坐标映射回原图并记录额外耗时。
                elapsed = sorting_identity.reread_fused_name(front, originals / doc["path"], ocr)
                if elapsed is not None:
                    name_rereads[doc["id"]] = elapsed
                    checks.append(issue("name_area_reread", title + "名区局部重读拆出多词，已组持证人，细分名与中间名待复核"))
        elif doc["role"] == "primary" and kind in ("other", "identity_uncertain", "license_back"):
            back = {"kind": "license_back" if kind == "license_back" else "other", "rows": rows}
            path = originals / doc["path"] if originals is not None else None
            if path is not None and path.suffix.lower() in sorting_identity.IMAGES and not doc.get("reviewed_type"):
                back_kind = kind if cache_backfill else sorting_attachments.classify(
                    rows, kind, doc["filename"])
                back["kind"] = "license_back" if back_kind == "license_back" else "other"
                sorting_identity.inspect(back, path)
            if doc.get("reviewed_type") == "license_back" and path is not None and path.suffix.lower() in sorting_identity.IMAGES:
                sorting_identity.inspect(back, path)
            if cache_backfill and back["kind"] == "license_back" and not back.get("_barcode_record"):
                sorting_identity.inspect_cached_back(back)
            if back["kind"] == "license_back":
                kind = "license_back"
                backs.append((doc, back))
            elif (not cache_backfill and kind in ("other", "image_unclassified") and path is not None
                  and portrait_material(path, doc["filename"], rows, allow_unlabelled_text=True,
                                        model_dir=face_models)):
                kind = "person_photo"
                explicit = bool(PORTRAIT_LABEL.search(doc["filename"] or ""))
                basis = ["single_dominant_face", "no_identity_signals"]
                if explicit:
                    basis.insert(0, "explicit_filename")
                else:
                    basis.append("short_background_text" if rows else "no_text")
                classification_evidence[doc["id"]] = {
                    "classification_basis": basis,
                    "classification_confidence": .95 if explicit else .86 if rows else .90,
                }
        if kind in intake_rules.CORPORATE:
            analysis = sorting_subject.subject_analysis(rows, kind)
            subject_analyses[doc["id"]] = analysis
            subject, conflicts = analysis["fields"], analysis["hard"]
            legacy_name = fields.get("company")
            fields = {key: value for key, value in fields.items() if key not in {"company", "ein", "address"}}
            fields.update(subject)
            # 单文件已有多个公司名时，不拿旧版兜底值替它猜一个主体。
            if not fields.get("company") and legacy_name and "multiple_companies" not in conflicts:
                fields["company"] = legacy_name
            if doc["role"] == "primary":
                if conflicts:
                    checks.append(issue("company_subject_conflict", title + "主体栏名称、税号或登记标识存在文件内冲突",
                                        "company.name", "error"))
                elif kind == "ein_notice" and not subject.get("company") and legacy_name and \
                        sorting_subject.GENERIC_TAIL.fullmatch(intake_rules.body(legacy_name[0])):
                    name_truncated.append((doc, *legacy_name))
                    checks.append(issue("company_name_truncated", title + "税号信仅定位到名称尾段，请核对上方相邻行",
                                        "company.name"))
        if kind == "other" and (doc["filename"].lower().endswith(".txt") or Path(doc["filename"]).suffix.lower() in OFFICE_MIME) and any(case_core_fields.contacts(rows)):
            kind = "contact_note"
        rows_by_id[doc["id"]] = rows
        if routing.get("model_passport_probability") is not None:
            classification_evidence[doc["id"]] = {
                "classification_basis": ["passport_model"],
                "classification_confidence": round(float(routing["model_passport_probability"]), 2),
            }
        classification[doc["id"]] = (kind, fields, routing)
        document_results[doc["id"]] = {"doc_type": kind, "engine": " + ".join(dict.fromkeys(raw["pages"])),
                                       "page_count": len(raw["pages"]),
                                       "ocr_status": "no_fields" if rows else "no_text"}
        if doc["id"] in classification_evidence:
            document_results[doc["id"]].update(classification_evidence[doc["id"]])
        if kind == "passport":
            document_results[doc["id"]]["passport_side"] = routing.get("side") or (
                "back" if subtype == "passport_back" else "front")
            document_results[doc["id"]]["passport_data_page"] = bool(fields.get("holder") and (
                fields.get("issue") or fields.get("expiry")))
        if doc["id"] in name_rereads:
            document_results[doc["id"]]["name_reread_ms"] = name_rereads[doc["id"]]
            if fields.get("holder"):
                document_results[doc["id"]]["ocr_status"] = "fields_found"
        if not rows:
            if cache_backfill and not had_cache:
                document_results[doc["id"]]["ocr_status"] = "unreadable"
                if kind == "other":
                    document_results[doc["id"]].pop("doc_type", None)
            checks.append(issue("file_no_text", title + "未读出正文"))
        elif routing["rule"] == "manual" and routing.get("reason") != "aamva_layout" and kind not in ("contact_note", "license_back"):
            checks.append(issue(routing["reason"], title + ROUTE_ISSUES.get(routing["reason"], "州别或材料版式待核对")))
        if kind in intake_rules.CORPORATE and doc["role"] == "primary":
            companies.append((doc, kind, fields, routing))
        if kind in intake_rules.IDENTITY:
            if doc["role"] == "primary":
                identities.append((doc, kind, fields, routing))
            for block in demo.date_blocks(kind, fields.get("issue", ("",))[0],
                                          fields.get("expiry", ("",))[0], today):
                message = demo.BLOCKS[block]
                if block in ("issue_unreadable", "expiry_unreadable"):
                    # 细化笼统的「无法辨认」：值在但解析不了、有数字但栏位没配上、或根本没读到数字。
                    raw = fields.get(block[:block.index("_unreadable")], ("",))[0]
                    if raw:
                        message = "日期值已读到但格式无法解析"
                    elif any(re.search(demo.DATE_TOKEN, row.text) for row in rows):
                        message = "已读到日期数字，但未匹配到签发或到期栏位"
                    else:
                        message = "未读到可辨认的日期数字，建议核对原件清晰度"
                checks.append(issue("document_" + block, title + message,
                                    status="warn" if block == "expiry_soon" else "error"))
    image_docs = [doc for doc in materials if doc.get("mime", "").startswith("image/")]
    unreadable_images = [doc for doc in image_docs if (read_errors or {}).get(doc["id"]) == "unreadable"]
    if len(unreadable_images) >= 2 and len(unreadable_images) * 2 >= max(1, len(image_docs)):
        checks = [check for check in checks if not (
            check["code"] == "file_unreadable" and any("「" + doc["filename"] + "」" in check["message"]
                                                       for doc in unreadable_images))]
        checks.append(issue("image_decoder_unavailable",
                            f"{len(unreadable_images)} 份图片同时无法解码，图片解码组件可能不可用",
                            status="error"))
    licenses = [(doc, fields) for doc, (kind, fields, _) in classification.items() if kind == "license"]
    if licenses and not any(fields.get("holder") for _, fields in licenses):
        checks.append(issue("holder_review", "「" + materials[0]["filename"] + "」同类证件持证人姓名待核对"))
    candidates = defaultdict(list)
    missouri = any(route.get("rule") == "company_mo" for _, _, _, route in companies)

    def company_key(value):
        return sorting_subject.company_key(value, missouri=missouri)

    company_groups_by_doc = {}
    company_names = {}
    for doc, kind, fields, route in companies:
        analysis = subject_analyses.get(doc["id"], {})
        groups = analysis.get("groups", {}).get("company", [])
        company_groups_by_doc[doc["id"]] = groups
        if len(groups) == 1:
            company_names[doc["id"]] = groups[0]["key"]
        elif "company" in fields and "multiple_companies" not in analysis.get("hard", []):
            company_names[doc["id"]] = company_key(fields["company"][0])

    filing_votes = [company_names[doc["id"]] for doc, kind, _, _ in companies
                    if doc["id"] in company_names and kind in case_core_fields.REGISTRY]
    federal_votes = [company_names[doc["id"]] for doc, kind, _, _ in companies
                     if doc["id"] in company_names and kind == "ein_notice"]
    filing_names, federal_names = set(filing_votes), set(federal_votes)
    primary = sorting_subject.primary_subject(filing_votes, federal_votes)
    # 整档冲突只在跨文件名称互斥或登记锚点互斥时成立；单文件内部歧义
    # 由该文件候选承担，不再连坐其他文件的一致候选。
    cross_subject_conflict = primary is None and len(filing_names | federal_names) > 1
    registry_keys = {(route["state"], fields["registration"][0]) for doc, kind, fields, route in companies
                     if kind in case_core_fields.REGISTRY and company_names.get(doc["id"]) == primary
                     and "registration" in fields and route.get("state")
                     and (route["rule"] in ("company_ca", "company_mo") or route.get("reason") == "state_unsupported")}
    registry_states = {route["state"] for doc, kind, _, route in companies
                       if kind in case_core_fields.REGISTRY and company_names.get(doc["id"]) == primary
                       and route.get("state")}
    eins_by_primary = {fields["ein"][0] for doc, kind, fields, _ in companies
                       if kind == "ein_notice" and company_names.get(doc["id"]) == primary and "ein" in fields}
    archive_conflict_reasons = []
    if cross_subject_conflict:
        archive_conflict_reasons.append("cross_document_subject_conflict")
    if len(registry_keys) > 1 or len(registry_states) > 1:
        archive_conflict_reasons.append("registry_conflict")
    if len(eins_by_primary) > 1:
        archive_conflict_reasons.append("ein_conflict")
    conflict = bool(archive_conflict_reasons)

    for doc, kind, fields, routing in companies:
        if routing["rule"] == "manual" and routing.get("reason") not in ("state_unsupported", "filing_header"):
            continue
        doc_groups = company_groups_by_doc.get(doc["id"], [])
        if doc_groups:
            for group in doc_groups:
                for variant in group["variants"]:
                    candidates["company"].append((
                        doc, variant["value"], variant["sources"], routing["rule"],
                        {"group_key": group["key"], "normalized": variant["normalized"],
                         "document_subject_conflict": len(doc_groups) > 1,
                         "subject_block": bool(variant.get("subject_block"))},
                    ))
        elif "company" in fields:
            value, refs = fields["company"]
            candidates["company"].append((
                doc, value, refs, routing["rule"],
                {"group_key": company_name.key(value), "normalized": company_name.display(value),
                 "document_subject_conflict": False,
                 "subject_block": kind == "ein_notice"},
            ))
        if "ein" in fields:
            candidates["ein"].append((doc, *fields["ein"], routing["rule"]))
    if not any(kind in ("articles", "registration", "statement") and route.get("state")
               for _, kind, _, route in companies):
        checks.append(issue("company_registry_missing", "缺少带明确州名的公司登记材料"))
    if not any(kind == "ein_notice" for _, kind, _, _ in companies):
        checks.append(issue("ein_notice_missing", "缺少可识别的 EIN 税号信", "company.ein"))
    # 税号须跟随原件主体；同档存在登记材料时，还需与登记主体一致。
    if not conflict:
        state_filings = [fields for _, _, fields, route in companies
                         if route["rule"] in ("company_ca", "company_mo") or route.get("reason") == "state_unsupported"]
        federal_names = {doc["id"]: company_names[doc["id"]]
                         for doc, _, fields, route in companies
                         if route["rule"] == "federal_ein" and doc["id"] in company_names}
        filing_names = {company_names[doc["id"]] for doc, kind, _, _ in companies
                        if kind in case_core_fields.REGISTRY and doc["id"] in company_names}
        accepted_eins, held_eins = [], []
        for candidate in candidates["ein"]:
            doc, _, _, rule = candidate
            name = federal_names.get(doc["id"])
            if rule != "federal_ein" or (name and (not state_filings or name == primary or name in filing_names and primary is None)):
                accepted_eins.append(candidate)
            else:
                held_eins.append(candidate[:3])
        if held_eins:
            checks.append(issue("ein_affiliation_review", "税号信缺少可定位的完整主体或与登记材料缺少同名证据", "company.ein"))
        candidates["ein"] = accepted_eins
    else:
        held_eins = []
    originals_by_id = field_evidence.original_keys(materials, rows_by_id, classification)
    unique_identities = {}
    for entry in identities:
        unique_identities.setdefault(originals_by_id[entry[0]["id"]], entry)
    identities = list(unique_identities.values())
    # 只有用途未判明的无正文图片可以作为候选补页。保留已识别的人物照片。
    passport_docs = [entry for entry in identities if entry[1] == "passport"]
    no_text_images = [
        doc for doc in materials
        if doc["role"] == "primary"
        and document_results.get(doc["id"], {}).get("ocr_status") == "no_text"
        and classification.get(doc["id"], ("",))[0] in {
            "other", "identity_uncertain", "image_unclassified"}
        and not re.search(r"照片|人像|头像|photo|portrait", doc["filename"], re.I)
    ]
    if len(passport_docs) == 1 and len(no_text_images) == 1:
        doc = no_text_images[0]
        route = {
            "state": "US", "rule": "passport_us",
            "reason": "passport_back_review", "side": "back",
        }
        classification[doc["id"]] = ("passport", {}, route)
        document_results[doc["id"]].update(doc_type="passport", passport_side="back")
        identities.append((doc, "passport", {}, route))
        checks.append(issue(
            "passport_back_review",
            "护照同档的无正文图片已保留为补页，请确认是否为护照封底",
            "officer.id_number", "warn"))
    held_identity = {}
    licenses = [entry for entry in identities if entry[1] == "license"]
    passports = [entry for entry in identities if entry[1] == "passport"]
    logical = None
    owner_ids = None
    if not cache_backfill and identities and len(identities) == len(licenses) and len(licenses) > 1:
        # 正反面可能都被判成 license：按同一逻辑证件合并字段，避免误报身份证件冲突。
        # 取信号最全的一面为主（通常为背面），正面只补缺，避免噪声覆盖可用候选。
        signals = ("holder", "issue", "expiry", "dob", "id_number")
        def rank(entry):
            rows = rows_by_id.get(entry[0]["id"], [])
            texts = [intake_rules.body(row.text).strip() for row in rows]
            codes = sum(1 for text in texts if intake_rules._AAMVA_SIGNAL.match(text)
                        or re.search(r"DOB|XP|ISS|CLAS|\d{1,2}/\d{1,2}/\d{4}", text))
            header = 3 if any(re.search(r"DRIVER|LICENSE|CDL|IDENTIFICATION", text) for text in texts) else 0
            return (codes + header, sum(key in entry[2] for key in signals))
        holder_entry = max(identities, key=rank)
        merged = {key: value for key, value in holder_entry[2].items()}
        for _, _, fields, _ in identities:
            for key, value in fields.items():
                merged.setdefault(key, value)
        owner_ids = [holder_entry[0]["id"]]
        logical = (*holder_entry[:2], merged, holder_entry[3])
    if not cache_backfill and passports and len(passports) == len(identities) and len(passports) > 1:
        # 护照资料页和补页可由同一号码合并；空补页只允许补在一份资料页之后。
        def passport_mrz_values(entry, wanted):
            doc, _, fields, _ = entry
            values = {value for key, value, _ in case_core_fields.passport_mrz(rows_by_id[doc["id"]], today)
                      if key == wanted}
            if fields.get(wanted):
                values.add(fields[wanted][0])
            return values

        def passport_side(entry):
            return classification[entry[0]["id"]][2].get("side")

        def passport_holders(entry):
            doc, _, fields, _ = entry
            if holder := demo.mrz_holder(rows_by_id[doc["id"]]):
                return {holder[0].casefold()}
            values = set()
            if fields.get("holder"):
                values.add(fields["holder"][0].casefold())
            return values

        note = None
        if len(passports) == 2:
            first, second = passports
            first_numbers = passport_mrz_values(first, "id_number")
            second_numbers = passport_mrz_values(second, "id_number")
            numbers = first_numbers | second_numbers
            holders = passport_holders(first) | passport_holders(second)
            births = passport_mrz_values(first, "dob") | passport_mrz_values(second, "dob")
            sides = {passport_side(first), passport_side(second)}
            missing_number = bool(first_numbers) != bool(second_numbers)
            signals = ("holder", "issue", "expiry", "dob", "id_number")
            front = max(passports, key=lambda entry: (
                passport_side(entry) == "front",
                bool(entry[3].get("body_title")),
                sum(key in entry[2] for key in signals),
            ))
            if len(numbers) == 1 and len(holders) <= 1 and len(births) <= 1 and \
                    (not missing_number or "back" in sides):
                merged = {key: value for key, value in front[2].items()}
                for _, _, fields, _ in passports:
                    for key, value in fields.items():
                        merged.setdefault(key, value)
                owner_ids = [entry[0]["id"] for entry in passports]
                logical = (*front[:2], merged, front[3])
                note = "supplement" if missing_number else "matched"
            else:
                note = "conflict"
                if "back" in sides:
                    owner_ids = [front[0]["id"]]
                    logical = front
        else:
            note = "conflict"
        # 多份资料页之间的冲突由下方身份检查报告；只有确有补页候选时才提示正反配对。
        has_supplement = any(passport_side(entry) == "back" for entry in passports)
        if note != "conflict" or has_supplement:
            for entry in passports:
                document_results[entry[0]["id"]]["passport_pair"] = note
        if note == "conflict" and has_supplement:
            checks.append(issue(
                "passport_back_conflict",
                "护照资料页与补页的证件号码、持证人、出生日期或侧别不一致，请对照原件复核",
                "officer.id_number", "error"))
    if len(identities) == 1 or logical:
        doc, _, fields, route = logical or identities[0]
        for key in ("kind", "holder", "issue", "expiry"):
            if key in fields and (key == "kind" or route["rule"] != "manual" or route.get("reason") == "aamva_layout"):
                # 日期先做合理区间校验，明显偏离的年份只作证据等待人工核对。
                if key in ("issue", "expiry") and (value := fields[key][0]):
                    repaired = legacy_identity.repair_year(value, today, key)
                    if repaired is None:
                        held_identity[key] = (doc, *fields[key])
                        checks.append(issue("identity_date_implausible", "证件日期年份异常，请对照原件核对", "officer.id_" + key))
                        continue
                    if repaired != value:
                        fields[key] = (repaired, fields[key][1])
                        checks.append(issue("identity_date_year_repaired",
                                            "证件日期年份末两位疑似 OCR 颠倒，已纠正，请核对", "officer.id_" + key))
                if conflict and key != "kind":
                    held_identity[key] = (doc, *fields[key])
                else:
                    # 版式已确认的非加州驾照用独立说明，避免误标为加州或笼统的版式待核对。
                    basis = "aamva_layout" if route.get("reason") == "aamva_layout" else route["rule"]
                    candidates[key].append((doc, *fields[key], basis))
        if held_identity and conflict:
            checks.append(issue("identity_company_review", "公司主体存在冲突，证件字段等待确认人员与公司的关系"))

    elif len(identities) > 1 and not logical:
        checks.append(issue("identity_conflict", "主档有多份证件，需人工核对持证人归属", status="error"))

    # 单张背面没有可用正面时，允许用背面缓存文字补字段；文档类型仍是背面，
    # 日期告警仍只由正面/护照路径产生。条码配对存在时优先条码。
    core_classification = classification
    back_text_fallback = bool(backs and not identities and
                              (not cache_backfill or (len(backs) == 1 and not conflict
                               and not any(kind == "identity_uncertain" for kind, _, _ in classification.values()))))
    if back_text_fallback:
        core_classification = dict(classification)
        for back_doc, _ in backs:
            kind, fields, route = core_classification[back_doc["id"]]
            core_classification[back_doc["id"]] = (
                "license", fields, {**route, "rule": "manual", "reason": "aamva_layout"},
            )
        known_primary = [doc["id"] for doc, _ in backs]
    core, blocked, role_notes, absent = case_core_fields.extract(
        materials, rows_by_id, core_classification,
        [logical] if logical else identities if not conflict else [], today, owner_ids=owner_ids)
    if not conflict and (restored := _restore_holder_spacing(core, blocked, sheet_officer)):
        doc, _, *evidence = core["holder"][0]
        core["holder"][0] = (doc, restored, *evidence)
        candidates["holder"] = [
            (source, restored if source["id"] == doc["id"] else value, refs, rule)
            for source, value, refs, rule in candidates["holder"]
        ]
        checks.append(issue("holder_spacing_restored",
                            "证件名与中间名粘连，已按地址表和税务责任人核对并补空格", "officer.name"))
    identity_resolution = _company_identity_resolution(core, blocked, sheet_officer)
    identity_company_conflict = identity_resolution["conflict"]
    if identity_resolution["corroborated"]:
        checks.append(issue(
            "identity_source_outlier",
            "法人来源存在不一致项，但已有其他材料佐证，请核对税号信责任人栏",
            "company.responsible_party",
        ))
    if identity_company_conflict:
        checks.append(issue(
            "company_identity_conflict",
            "公司名候选来自章程/EIN等主体文件，但法人信息不一致，请先核对法人后再确认公司名",
            "company.name", "error"))
    core_keys = {key for key, values in core.items() if values}
    for doc, value, refs, *_ in core.get("holder", []):
        if core_keys == {"holder"} and back_text_fallback:
            continue
        if not any(field_confidence.equivalent("holder", item[1], value) for item in candidates["holder"]):
            candidates["holder"].append((doc, value, refs, "aamva_layout"))
    for doc, value, refs, *_ in core.get("issue", []):
        if not any(item[1] == value for item in candidates["issue"]):
            candidates["issue"].append((doc, value, refs, "aamva_layout"))
    # 护照机读区的到期日（校验位通过）作为到期日的交叉证据；与正文栏位值不同时按来源冲突转复核。
    expiry_evidence = [*core.get("expiry", []), *blocked.get("expiry", [])]
    for doc, value, refs, *_ in expiry_evidence:
        # 核心层 expiry 多为护照 MRZ；驾照同值去重，年份离谱的留在证据层。
        limit_ok = today.year - 20 <= int(value[:4]) <= today.year + 12
        if back_text_fallback and not limit_ok:
            repaired = legacy_identity.repair_year(value, today, "expiry")
            if repaired:
                checks.append(issue("identity_date_year_repaired",
                                    "证件日期年份末两位疑似 OCR 颠倒，已纠正，请核对",
                                    "officer.id_expire"))
                value = repaired
                limit_ok = True
        if (limit_ok or back_text_fallback) and not any(
                item[1] == value for item in candidates["expiry"]):
            candidates["expiry"].append((doc, value, refs, "passport_us"))
    front = {key: {item[1] for item in core[key]} for key in ("id_number", "dob")}
    decoded = [back for _, back in backs if back.get("_barcode_record")]
    back_matches = []
    number_conflicts = []
    identity_owner = None
    for doc, back in backs:
        status = back.get("barcode_status")
        match = "unmatched"
        if back.get("_barcode_record") and not conflict and len(identities) == 1 and identities[0][1] == "license":
            _, _, fields, routing = identities[0]
            if cache_backfill:
                fields = {**fields}
                for key in ("id_number", "dob"):
                    if not front[key]:
                        front[key].update(item[1] for item in blocked[key])
                if "jurisdiction" in fields:
                    fields["id_state"] = fields["jurisdiction"]
            match = sorting_identity.match_details(front, fields, back["_barcode_record"],
                                                   strict_number=cache_backfill)
        if match == "matched" and len({item["_id_number"][0] for item in decoded}) == 1:
            back_matches.append((doc, back))
            record = back["_barcode_record"]
            record_name = " ".join(record.get(key, "") for key in ("first", "middle", "last")).strip()
            holder = fields.get("holder", ("",))[0]
            if holder and record_name and sorting_identity.person_key(holder) != sorting_identity.person_key(record_name):
                checks.append(issue("license_holder_review",
                                    "驾照正面姓名与机读区不一致，已按证件号码和出生日期配对，请核对",
                                    "officer.name", "warn"))
            if record_name and record.get("dob"):
                identity_owner = (record_name, record["dob"], doc, back["_id_number"][1])
        elif match == "conflict":
            number_conflicts.append((doc, *back["_id_number"]))
            blocked["id_number"].append(number_conflicts[-1])
            checks.append(issue("license_back_conflict", "驾照正反面号码或持证人日期证据不一致",
                                "person.id_number", "error"))
        else:
            reasons = {"missing_dependency": "本机缺少 PDF417 解码依赖",
                       "not_read": "驾照背面未读到可用条码",
                       "decoded": ("主档没有唯一驾照正面" if len(identities) != 1
                                   else "多份背面存在不同号码，需人工配对" if len(decoded) > 1
                                   else "已读取条码，但缺少可唯一匹配主档驾照正面的身份佐证")}
            if (not back.get("_barcode_record") and not conflict and len(identities) == 1
                    and identities[0][1] == "license" and len(front["id_number"]) == 1):
                back["_pair_candidate"] = identities[0][0]["id"]
                checks.append(issue(
                    "license_back_review",
                    "背面号码不可读，已由唯一正面证件号码定位，待确认配对",
                    "person.id_number",
                ))
            else:
                checks.append(issue(
                    "license_back_review",
                    reasons.get("decoded" if status == "cached_text" else status, "驾照背面待核对"),
                    "person.id_number",
                ))
    paired = {}
    if back_matches and not blocked["id_number"]:
        for doc, back in back_matches:
            core["id_number"].append((doc, *back["_id_number"], 96, ["strong_source", "independent"]))
            paired[doc["id"]] = identities[0][0]["id"]
            details = sorting_identity.barcode_details(back["_barcode_record"]) if back.get("barcode_status") == "decoded" else ()
            for key, value in details:
                # 正面的名栏可能包含多个给定名。仅在正面无该字段时使用条码的分栏值。
                if key not in ("first", "last", "middle") or not core[key]:
                    if key == "person_address":
                        equivalent = next((item[1] for item in core[key]
                                           if field_confidence.equivalent(key, item[1], value)), None)
                        value = equivalent or value
                    core[key].append((doc, value, back["_id_number"][1], 94, ["strong_source", "independent"]))
    for doc, back in backs:
        if back.get("_pair_candidate") and doc["id"] not in paired:
            document_results.get(doc["id"], {})["license_pair_candidate"] = back["_pair_candidate"]
    if not conflict and primary:
        # 统一公司地址可由章程主要地址或 EIN 通讯地址提供。不同角色互为正印证，
        # 但两者真实不同时仍交给候选差值判断，不按来源先后静默选一条。
        address_group = [item for short in ("principal_address", "mailing_address")
                         for item in core[short]]
        candidates["address"] = [(*item, "company_ca") for item in address_group]
    candidate_fields = defaultdict(set)
    for source in (core, blocked):
        for short, items in source.items():
            for item in items:
                candidate_fields[item[0]["id"]].add(short)
    results = field_rows()
    for result in results:
        key = result["key"]
        short = FIELDS[key][0]
        if key in case_core_fields.FIELDS:
            selected, held = core[short], blocked[short]
            available = {item[1] for item in selected}
            top_value = selected[0][1] if selected else ""
            different = any(not field_confidence.equivalent(short, value, top_value) for value in available)
            decision_hard = role_notes.get(short) == field_confidence.REASONS["hard"]
            if different or (short == "id_number" and any(c["code"] == "license_back_conflict" for c in checks)):
                status = "conflict"
            elif selected:
                status = "extracted"
            elif absent[short]:
                status = "not_present"
            elif short == "company" and name_truncated:
                status = "truncated"
                role_notes[short] = "税号信仅定位到名称尾段，待核对相邻正文"
            elif held and (not available or {item[1] for item in held} - available):
                if decision_hard and short in ("company", "ein", "address"):
                    status = "conflict"
                elif len({item[1] for item in held}) > 1 and short in ("phone", "email"):
                    status = "multiple_candidates"
                elif decision_hard and short not in ("principal_address", "mailing_address",
                                                     "registered_agent_address"):
                    status = "ownership_review"
                elif short in ("principal_address", "mailing_address", "registered_agent_address"):
                    status = "low_confidence"
                elif short in role_notes:
                    status = "ownership_review"
                elif len({item[1] for item in held}) > 1:
                    status = "multiple_candidates"
                else:
                    status = "low_confidence"
            elif not any(rows_by_id.get(doc["id"]) for doc in materials if doc["role"] == "primary"):
                status = "unreadable"
            else:
                status = "unextracted"
            # 角色混淆等场景用具体原因替代通用文案，方便复核人员定位问题。
            reason = (role_notes.get(short) if status in ("ownership_review", "unextracted", "low_confidence",
                                                          "multiple_candidates", "subject_mismatch") else None) \
                or case_core_fields.REASONS[status]
            absent_sources = [(doc, "", refs, 88, ["strong_source", "same_slot"])
                              for doc, refs in absent[short]]
            result.update(status=status, reason=reason,
                          sources=source_rows(selected if status == "extracted"
                                              else absent_sources if status == "not_present"
                                              else selected + held))
            if (selected and held) or (cache_backfill and short == "id_number"
                    and (number_conflicts or status in {"conflict", "ownership_review"})):
                # 已排除的原件单列追溯，避免被当作采纳值的同值印证。
                result["candidates"] = [
                    {"value": item[1], "sources": source_rows([item]), "rejected": item in held}
                    for item in (*selected, *held)
                ]
            if status == "extracted":
                value = selected[0][1]
                if (short == "id_number" and value.isdigit() and not value.startswith("0")):
                    value = next((item[1] for item in selected
                                  if item[1].isdigit() and item[1].startswith("0")), value)
                result.update(value=value, method="local_ocr")
            continue
        matches = candidates[short]
        result["sources"] = source_rows(((doc, value, rows) for doc, value, rows, *_ in matches),
                                        merge_regions=short == "company")
        group = []
        company_by_doc = {doc["id"]: company_names[doc["id"]]
                          for doc, _, _, _ in companies if doc["id"] in company_names}
        for item in matches:
            doc, value, refs, rule = item[:4]
            meta = item[4] if len(item) > 4 and isinstance(item[4], dict) else {}
            if short == "company":
                hard = None
                if identity_company_conflict:
                    hard = "company_identity_conflict"
                elif archive_conflict_reasons:
                    hard = archive_conflict_reasons[0]
                elif meta.get("document_subject_conflict"):
                    hard = "document_subject_conflict"
                elif primary and company_key(value) != primary:
                    hard = "subject_mismatch"
                anchored = hard is None and company_key(value) == primary
            else:
                anchored = company_by_doc.get(doc["id"]) == primary or rule != "manual"
                hard = "cross_document_subject_conflict" if conflict and short in ("ein", "address") else None
            raw = field_confidence.candidate(
                doc, value, refs, source=80, same_slot=len(refs) >= 2,
                anchor=anchored, hard=hard,
                subject_block=bool(meta.get("subject_block")) and short == "company"
                               and company_name.has_legal_suffix(value)
                               and not sorting_subject.GENERIC_TAIL.fullmatch(value),
            )
            raw["key"] = short
            raw["rule"] = rule
            if short == "company":
                raw["normalized_value"] = meta.get("normalized") or company_name.display(value)
                raw["group_key"] = meta.get("group_key") or company_name.key(value)
            group.append(raw)
        field_confidence.add_independent_support(group)
        approved, held, decision_note = field_confidence.decide(group) if short != "kind" \
            else (group, [], None)
        company_flat, company_groups = _company_candidate_views(
            group, approved, held, decision_note) if short == "company" and group else ([], [])
        conflict_details = _company_conflict_details(
            materials, companies, subject_analyses, company_names, primary,
            archive_conflict_reasons, registry_keys, registry_states, eins_by_primary, group,
        ) if short == "company" else []
        if short == "company" and identity_company_conflict:
            conflict_details.append({
                "code": "company_identity_conflict",
                "scope": "archive",
                "message": "章程/EIN等主体文件与法人证件或地址表法人信息不一致，先核对法人后再确认公司名",
                "document_id": None,
            })
        if conflict_details:
            result["conflict_reasons"] = conflict_details
            result["conflict_scope"] = "archive" if any(
                detail["scope"] == "archive" for detail in conflict_details) else "document"
        if decision_note:
            result["status"] = "multiple_candidates" if decision_note == field_confidence.REASONS["margin"] else "low_confidence"
            result["reason"] = decision_note
            result["sources"] = source_rows([(m["doc"], m["value"], m["refs"], m["score"], m["reasons"])
                                             for m in (held or group)])
            if short == "company" and name_truncated:
                result["status"] = "truncated"
                result["reason"] = "税号信仅定位到名称尾段，待核对相邻正文"
            elif decision_note == field_confidence.REASONS["margin"] and short in ("issue", "expiry"):
                result["status"] = "conflict"
                checks.append(issue("evidence_conflict", "证件正文与机读区日期冲突，请对照原件复核", key, "error"))
            elif decision_note == field_confidence.REASONS["hard"]:
                result["status"] = "conflict"
                if short == "company":
                    result["reason"] = (
                        field_confidence.REASONS["company_identity_conflict"]
                        if identity_company_conflict else
                        field_confidence.REASONS.get(archive_conflict_reasons[0])
                        if archive_conflict_reasons else
                        field_confidence.REASONS["document_subject_conflict"]
                        if any(item.get("hard") == "document_subject_conflict" for item in group)
                        else decision_note
                    )
                checks.append(issue("evidence_conflict", result["reason"] + "，请对照原件复核", key, "error"))
            if short == "company":
                if company_flat:
                    result["candidates"] = company_flat
                if company_groups:
                    result["candidate_groups"] = company_groups
        elif approved:
            dates_conflict = short in ("issue", "expiry") and len(
                {item["value"] for item in approved + held}) > 1
            if dates_conflict:
                result["status"] = "conflict"
                result["reason"] = "证件正文与机读区日期冲突，请对照原件复核"
                result["sources"] = source_rows([
                    (m["doc"], m["value"], m["refs"], m["score"], m["reasons"]) for m in approved + held
                ])
                checks.append(issue("evidence_conflict", result["reason"], key, "error"))
                continue
            first = approved[0]
            if short == "company":
                top_score = max(item["score"] for item in approved)
                representative_pool = [item for item in approved if item["score"] >= top_score - 5]
                value = company_name.preferred([item["value"] for item in representative_pool])
                if missouri:
                    # Prefer the spaced name printed in a corroborating letter when the
                    # Missouri OCR slot joined the words of the exact same subject.
                    value = max((item["value"] for item in approved), key=lambda name: len(name.split()))
            else:
                value = first["value"]
            rule = next((item["rule"] for item in approved if item["value"] == value), first["rule"])
            reasons = {"company_ca": "加州登记正文与字段标签", "company_mo": "密苏里州登记正文与字段标签",
                       "federal_ein": "联邦税号信正文",
                       "driver_ca": "加州驾照标题与字段标签", "passport_us": "美国护照标题与字段标签",
                       "aamva_layout": "AAMVA 标准编号栏与字段标签", "manual": "证件标题已定位，版式待核对",
                       "state_unsupported": "州登记正文主体与字段标签"}
            result.update(value=TYPES.get(value, value) if short == "kind" else value,
                          method="local_ocr", status="extracted", reason=reasons.get(rule, "正文标签与字段标签"))
            result["sources"] = source_rows([(m["doc"], m["value"], m["refs"], m["score"], m["reasons"])
                                             for m in approved], merge_regions=short == "company")
            if short == "company":
                if company_flat and (held or len(company_groups) > 1
                                     or any(len(item["variants"]) > 1 for item in company_groups)):
                    result["candidates"] = company_flat
                if company_groups and (held or len(company_groups) > 1
                                       or any(len(item["variants"]) > 1 for item in company_groups)):
                    result["candidate_groups"] = company_groups
            elif held:
                result["candidates"] = [
                    {"value": m["value"], "rejected": m in held, "sources": source_rows([
                        (m["doc"], m["value"], m["refs"], m["score"], m["reasons"])])}
                    for m in approved + held
                ]
        elif short == "company":
            result.update(status="unextracted", reason="未找到可定位且完整的公司主体名称")
            checks.append(issue("company_name_missing", result["reason"], key))
        elif short == "ein" and held_eins:
            result.update(status="ownership_review", reason=case_core_fields.REASONS["ownership_review"],
                          sources=source_rows(held_eins))
        elif short in held_identity:
            result.update(status="ownership_review", reason=case_core_fields.REASONS["ownership_review"],
                          sources=source_rows([held_identity[short]]))
    # 只有归并后的值可以计分。互为正背面的卡片仍是一件原件。
    located = set()
    for field in results:
        if not field["value"]:
            continue
        rank = field_evidence.quality(field["key"], classification, paired)
        for ref in field["sources"]:
            doc_id = ref["document_id"]
            located.add(doc_id)
            ref.update(evidence_id=f"source-{originals_by_id[paired.get(doc_id, doc_id)]}", quality=rank(doc_id))
    for doc_id in located:
        document_results[doc_id]["ocr_status"] = "fields_found"
    for doc_id, fields in candidate_fields.items():
        meta = document_results.get(doc_id, {})
        if meta.get("ocr_status") == "no_fields":
            meta["ocr_status"] = "review_required"
            meta["field_candidates"] = sorted(fields)
    accepted = {field["key"]: field["value"] for field in results}
    relation = case_requirements.compare_addresses(companies, rows_by_id, conflict)
    for doc, kind, _, _ in companies:
        if kind in ("ein_notice", "articles", "registration", "statement"):
            document_results[doc["id"]]["address_relation"] = relation
    for doc_id, meta in document_results.items():
        kind, fields, _ = classification.get(doc_id, ("other", {}, {}))
        name = fields.get("company", ("",))[0] if fields.get("company") else ""
        if primary and kind in ("articles", "registration", "statement") \
                and name and company_key(name) != primary:
            meta["other_subject"] = True
        if doc_id in paired:
            meta["license_pair"] = True
        if meta.get("doc_type") == "ssn_record" and (identity_owner or len(identities) == 1):
            detail = case_requirements.person_match_detail(
                rows_by_id.get(doc_id, []),
                identity_owner[0] if identity_owner else accepted["officer.name"],
                identity_owner[1] if identity_owner else accepted["person.dob"])
            meta["person_link"] = detail["matched"]
            meta["person_link_basis"] = detail["reason"]
            meta["person_link_confidence"] = detail["confidence"]
            if identity_owner:
                meta["person_link_sources"] = source_rows([
                    (identity_owner[2], "", identity_owner[3])
                ])
        elif (meta.get("doc_type") == "person_photo" and len(identities) == 1 and
              (identity_owner or (accepted["officer.name"] and accepted["person.dob"]))):
            # 同一档案只有一份唯一正面且该证件已与完整机读姓名配对时，照片可沿证件归属。
            meta["person_link"] = True
            meta["person_link_basis"] = "unique_case_identity"
            meta["person_link_confidence"] = .92
            if identity_owner:
                meta["person_link_sources"] = source_rows([
                    (identity_owner[2], "", identity_owner[3])
                ])
            else:
                meta["person_link_sources"] = next(
                    field["sources"] for field in results if field["key"] == "officer.name"
                )
    return results, checks, document_results


def source_rows(matches, *, merge_regions=False):
    """将候选转成详情可打开的原件位置，同一证据只输出一次。

    ``merge_regions`` 用于公司名：同一文件同一页的多个标签/变体合并成一个
    覆盖区域，避免同一原件被重复计为多份来源。
    """
    unique, grouped, meta = {}, defaultdict(list), {}
    for item in matches:
        doc, _, rows = item[:3]
        if len(item) > 3 and isinstance(item[3], (int, float)):
            previous = meta.get(doc["id"])
            if previous is None or item[3] > previous[0]:
                meta[doc["id"]] = (item[3], item[4])
        if merge_regions:
            for row in rows:
                grouped[(doc["id"], row.page)].append((doc, row))
        else:
            unique.update({(doc["id"], row.page, row.location): doc["filename"] for row in rows})
    if merge_regions:
        for (doc_id, page), entries in grouped.items():
            rows = [entry[1] for entry in entries]
            filename = entries[0][0]["filename"]
            if len(rows) > 1 and all(isinstance(row.location, tuple) for row in rows):
                left, top, right, bottom = zip(*(row.location for row in rows))
                unique[(doc_id, page, (min(left), min(top), max(right), max(bottom)))] = filename
            else:
                for row in rows:
                    unique[(doc_id, page, row.location)] = filename
    return [{"filename": name, "document_id": doc, "page": page,
             "bbox": loc if isinstance(loc, tuple) else None,
             "line": loc if isinstance(loc, int) else None,
             **({"confidence": meta[doc][0], "confidence_reasons": meta[doc][1]} if doc in meta else {})}
            for (doc, page, loc), name in unique.items()]


def _candidate_source_rows(items, *, merge_regions=False):
    return source_rows([(item["doc"], item["value"], item["refs"], item["score"], item["reasons"])
                        for item in items], merge_regions=merge_regions)


def _company_candidate_views(group, approved, held, decision_note):
    """把公司名原始候选整理为可操作候选组，保留 OCR 变体和有效/拒绝来源。"""
    accepted = {id(item) for item in approved}
    buckets = []
    for item in group:
        bucket = next((rows for rows in buckets
                       if field_confidence.equivalent("company", item["value"], rows[0]["value"])), None)
        if bucket is None:
            buckets.append([item])
        else:
            bucket.append(item)
    flat, groups = [], []
    for bucket in buckets:
        viable = [item for item in bucket if not item.get("hard")]
        accepted_items = [item for item in bucket if id(item) in accepted]
        top_score = max(item["score"] for item in bucket)
        representative_pool = [item for item in bucket if item["score"] >= top_score - 5] or bucket
        representative_value = company_name.preferred([item["value"] for item in representative_pool])
        representative = next((item for item in bucket if item["value"] == representative_value), bucket[0])
        variants = []
        for value in dict.fromkeys(item["value"] for item in bucket):
            entries = [item for item in bucket if item["value"] == value]
            clean_entries = [item for item in entries if not item.get("hard")]
            rejected_entries = [item for item in entries if item.get("hard")]
            variants.append({
                "value": value,
                "normalized_value": company_name.display(value),
                "variant_kind": company_name.variant_kind(representative["value"], value) or "exact",
                "rejected": not any(id(item) in accepted for item in entries),
                "hard_reason": rejected_entries[0]["hard"] if rejected_entries and not clean_entries else None,
                "score": max(item["score"] for item in entries),
                "sources": _candidate_source_rows(clean_entries or entries, merge_regions=True),
                "rejected_sources": _candidate_source_rows(rejected_entries, merge_regions=True),
            })
        hard_reasons = list(dict.fromkeys(item["hard"] for item in bucket if item.get("hard")))
        clean_bucket = [item for item in bucket if not item.get("hard")]
        rejected_bucket = [item for item in bucket if item.get("hard")]
        if accepted_items:
            status = "suggested"
        elif viable:
            if decision_note == field_confidence.REASONS["low"]:
                status = "low_confidence"
            elif decision_note == field_confidence.REASONS["margin"]:
                status = "competing"
            else:
                status = "review"
        else:
            status = "conflict"
        groups.append({
            "value": representative["value"],
            "normalized_value": company_name.display(representative["value"]),
            "group_key": company_name.key(representative["value"]),
            "rejected": not bool(accepted_items),
            "status": status,
            "score": max(item["score"] for item in bucket),
            "reasons": list(dict.fromkeys(reason for item in bucket for reason in item["reasons"])),
            "hard_reason": hard_reasons[0] if hard_reasons and not accepted_items else None,
            "hard_reasons": hard_reasons,
            "sources": _candidate_source_rows(clean_bucket or bucket, merge_regions=True),
            "rejected_sources": _candidate_source_rows(rejected_bucket, merge_regions=True),
            "variants": variants,
        })
        for item in bucket:
            flat.append({
                "value": item["value"],
                "normalized_value": company_name.display(item["value"]),
                "group_key": company_name.key(item["value"]),
                "variant_kind": company_name.variant_kind(representative["value"], item["value"]) or "exact",
                "rejected": id(item) not in accepted,
                "hard_reason": item.get("hard"),
                "score": item["score"],
                "reasons": list(item["reasons"]),
                "sources": _candidate_source_rows([item]),
            })
    return flat, groups


def _company_conflict_details(materials, companies, subject_analyses, company_names, primary,
                              archive_conflict_reasons, registry_keys, registry_states, eins_by_primary,
                              group=None):
    """生成详情页可读的冲突原因，明确作用域是单文件还是整档。"""
    reasons, seen = [], set()

    def add(code, scope, message, document_id=None):
        marker = (code, document_id)
        if marker in seen:
            return
        seen.add(marker)
        reasons.append({"code": code, "scope": scope, "message": message, "document_id": document_id})

    for doc, _, _, _ in companies:
        analysis = subject_analyses.get(doc["id"], {})
        if "multiple_companies" in analysis.get("hard", []):
            add("document_subject_conflict", "document",
                f"「{doc['filename']}」内出现多个规范化公司名候选，仅该文件候选被拒绝", doc["id"])
        name = company_names.get(doc["id"])
        if primary and name and name != primary:
            add("subject_mismatch", "document",
                f"「{doc['filename']}」与已确定主主体不一致，仅保留为待核候选", doc["id"])
    for code in archive_conflict_reasons:
        if code == "cross_document_subject_conflict":
            names = sorted({company_name.display(item["value"]) for item in (group or ())})
            add(code, "archive", "不同文件给出的规范化公司名不一致：" + "、".join(names))
        elif code == "registry_conflict":
            anchors = sorted(f"{state or '未知州'}:{number}" for state, number in registry_keys)
            states = sorted(state for state in registry_states if state)
            detail = "、".join(anchors) if len(anchors) > 1 else "、".join(states)
            add(code, "archive", "登记号或登记州形成互斥锚点，不能自动确认主体" + (f"：{detail}" if detail else ""))
        elif code == "ein_conflict":
            add(code, "archive", "不同税号信形成互斥锚点：" + "、".join(sorted(eins_by_primary)))
    return reasons


def normalize_field(key, value):
    """Validate reviewed values before saving without re-running OCR."""
    if not isinstance(value, str) or len(value) > 300:
        raise ValueError("请输入 300 字以内的字段值")
    value = value.strip()
    if value and key == "company.ein":
        if not re.fullmatch(r"\d{2}-?\d{7}", value):
            raise ValueError("EIN 应为 9 位数字，格式为 XX-XXXXXXX")
        digits = value.replace("-", "")
        value = digits[:2] + "-" + digits[2:]
    if value and FIELDS[key][3] == "date":
        try:
            value = date.fromisoformat(value).isoformat()
        except ValueError:
            raise ValueError("日期格式应为 YYYY-MM-DD") from None
    if value and key == "officer.id_type" and value not in ("驾照", "护照"):
        raise ValueError("证件类型请选择驾照或护照")
    if value and key == "company.state":
        state = intake_rules.body(value)
        value = intake_rules.STATE_NAMES.get(state, state)
        if value not in intake_rules.STATES:
            raise ValueError("请输入有效的美国州简称或全名")
    if value and key in ("company.registration_no", "person.id_number", "contact.email", "contact.phone"):
        normalized = case_core_fields.normal_value(FIELDS[key][0], value)
        if normalized is None:
            raise ValueError("字段格式无效，请对照原件后重试")
        value = normalized
    return value


def _same_reviewed_value(key, left, right):
    if key == "company.name":
        return company_name.equivalent(left, right)
    if key in {"person.id_number", "officer.id_number", "company.ein"}:
        return "".join(ch for ch in str(left).upper() if ch.isalnum()) == "".join(
            ch for ch in str(right).upper() if ch.isalnum())
    return str(left).casefold() == str(right).casefold()


def _manual_candidate_sources(field, value):
    """人工采用候选时，把该候选组（含 OCR 变体）的依据位置一并保留。"""
    groups = field.get("candidate_groups") or []
    for group in groups:
        matches = _same_reviewed_value(field["key"], group.get("value", ""), value) or any(
            _same_reviewed_value(field["key"], variant.get("value", ""), value)
            for variant in group.get("variants") or []
        )
        if matches:
            supporting = [variant for variant in group.get("variants") or [] if not variant.get("rejected")]
            if supporting:
                merged, seen = [], set()
                for variant in supporting:
                    for source in variant.get("sources") or []:
                        marker = (source.get("document_id"), source.get("page"), source.get("line"), tuple(source.get("bbox") or ()))
                        if marker not in seen:
                            seen.add(marker)
                            merged.append(source)
                return merged, group
            return group.get("sources") or [], group
    for candidate in field.get("candidates") or []:
        if _same_reviewed_value(field["key"], candidate.get("value", ""), value):
            return candidate.get("sources") or [], None
    return None, None


def validate_fields(fields, initial, manual):
    """用独立持久化的人工值覆盖自动候选，再复校；保留原件证据问题。"""
    for field in fields:
        if field["key"] in manual:
            field.update(value=manual[field["key"]], method="manual", status="verified")
            chosen_sources, chosen_group = _manual_candidate_sources(field, field["value"])
            if chosen_group is not None:
                for group in field.get("candidate_groups") or []:
                    selected = group is chosen_group
                    group["rejected"] = not selected
                    group["status"] = "adopted" if selected else "rejected"
            # 人工值可与旧原文不同，保留候选或字段的跳转位置供复核；移除当前值评分标签。
            sources = chosen_sources if chosen_sources is not None else (field.get("sources") or [])
            if chosen_sources is not None:
                field["sources"] = sources
            field["sources"] = [{key: value for key, value in source.items() if key not in ("evidence_id", "quality")}
                                for source in (field.get("sources") or [])]
            field["reason"] = "人工采用候选" if chosen_group is not None else "人工确认"
    values = {field["key"]: field["value"] for field in fields}
    # 提取阶段可能记录过未匹配；最终值已采纳或人工确认后，不再保留同字段 unreadable。
    provided = {field["key"] for field in fields
                if field["value"] and field.get("status") in ("extracted", "verified")}
    checks = [item for item in initial if not (
        item["code"] in ("issue_unreadable", "document_issue_unreadable") and "officer.id_issue" in provided)
        and not (item["code"] in ("expiry_unreadable", "document_expiry_unreadable")
                 and "officer.id_expire" in provided)]
    checks += [
        issue("core_" + f["status"], f"{f['label']} · {f['reason']}", f["key"], "warn")
        if f["key"] in case_core_fields.FIELDS and f.get("status") in case_core_fields.REASONS
        else issue("field_missing", f"{f['label']}缺少可用值，待人工复核", f["key"], "warn")
        for f in fields if not f["value"] and f.get("status") != "not_present"
        and (f.get("required", False) or f.get("status") in ("conflict", "ownership_review"))
    ]
    # 正反面各报一次的同类日期告警合并；真正无效、超期、顺序问题仍保留。
    unique, seen = [], set()
    for item in checks:
        date_codes = {"issue_unreadable", "expiry_unreadable", "expired", "term_exceeded",
                      "issue_future", "date_order", "document_issue_unreadable",
                      "document_expiry_unreadable", "document_expired", "document_term_exceeded",
                      "document_issue_future", "document_date_order"}
        marker = (item["code"], item.get("field_key")) if item["code"] in date_codes else id(item)
        if marker in seen:
            continue
        seen.add(marker)
        unique.append(item)
    checks = unique
    if values.get("company.address"):
        checks.append(issue("address_pending", "公司地址待核验，本地识别没有发起外部查询", "company.address"))
    identity = {"护照": "passport", "驾照": "license"}.get(values.get("officer.id_type"))
    if identity:
        for block in demo.date_blocks(identity, values["officer.id_issue"], values["officer.id_expire"], date.today()):
            checks.append(issue(block, demo.BLOCKS[block], "officer.id_expire", "error"))
    return checks


def review_with_agents(agents, number, originals, docs, texts, fields):
    """将模型建议留在独立的复核记录中，字段归属和人工值仍由规则与存储决定。"""
    sources = tuple(agent.Document(doc["id"], originals / doc["path"], len(raw["pages"]),
                                   max((row[2] for row in raw["rows"] if isinstance(row[2], int)), default=0))
                    for doc in docs if (raw := texts.get(doc["id"])))
    rules = tuple(agent.Candidate(number, field["key"], field["value"], tuple(
        agent.Evidence(item["document_id"], item["page"], item["bbox"], item["line"])
        for item in field["sources"]
    )) for field in fields if field["value"] and field["sources"])
    review = agents.review(agent.VisionRequest(number, sources, tuple(FIELDS)), rules)
    checks = []
    for key, label, status in (("vision", "视觉候选", review.vision), ("validation", "候选校验", review.validation)):
        if status in ("timeout", "unavailable"):
            reason = "超时" if status == "timeout" else "暂不可用"
            checks.append(issue(f"agent_{key}_{status}", f"{label}{reason}，已保留本地 OCR 结果，请人工复核"))
    if review.visual_count:
        checks.append(issue("agent_vision_suggested", "视觉模型提供了候选，需对照原件人工复核"))
    for key in dict.fromkeys(item.field_key for item in review.findings):
        checks.append(issue("agent_validation_suggested", "候选校验有复核建议，请核对来源", key))
    return asdict(review), checks
