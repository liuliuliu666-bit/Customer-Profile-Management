"""档案材料核对规则。识别仅保存可复查的关系结论，详情与列表根据现有类型即时汇总。"""
from difflib import SequenceMatcher
import re

from backend.app.services import case_core_fields, demo, intake_rules, sorting_attachments

REQUIRED = {"application_notice": "申请通知书", "ein_notice": "EIN", "ssn_record": "法人 SSN 材料",
            "person_photo": "法人照片"}
# 同一必交项可能由多种正文类型提供。申请通知书在跨州实档中常表现为州机关
# 出具的 registration/Certified Copy；articles 和 statement 不替代该必交项。
REQUIRED_EVIDENCE = {"application_notice": frozenset({"application_notice", "registration"})}
UNCERTAIN = {"other", "identity_uncertain", "image_unclassified", None}
# 当前护照只统计资料页。业务确认后可调整这项需求，不影响驾照必须配对的规则。
PASSPORT_DATA_PAGE_IS_COMPLETE = True
FILING_KINDS = ("articles", "registration", "statement")
# 高风险校验提醒进入自动归档复核；所有校验错误均直接阻断。
AUTO_REVIEW_CODES = {
    "ownership_review", "company_name_truncated", "ein_affiliation_review",
    "holder_review", "license_holder_review", "field_missing", "core_ownership_review",
    "core_low_confidence", "core_conflict", "core_multiple_candidates", "core_subject_mismatch",
    "agent_vision_suggested", "agent_validation_suggested",
}
NAME_FIXES = str.maketrans({"0": "O", "1": "I", "2": "Z", "3": "E", "4": "A",
                            "5": "S", "6": "G", "7": "T", "8": "B"})


def _auto_archive(missing, review, uncertain, validations):
    """汇总可自动归档状态；缺件或高风险校验阻断，材料/归属待核进入复核。"""
    errors = [item for item in validations or [] if item.get("status") == "error"]
    blocking = [item.get("code") for item in errors if item.get("code")]
    warnings = [item.get("code") for item in validations or []
                if item.get("status") == "warn" and item.get("code") in AUTO_REVIEW_CODES]
    if missing:
        return {"state": "blocked", "ready": False,
                "reasons": list(dict.fromkeys(
                    [f"缺 {item}" for item in missing] + [f"校验错误 {code}" for code in blocking]))}
    if blocking:
        return {"state": "blocked", "ready": False, "reasons": list(dict.fromkeys(blocking))}
    if review or uncertain or warnings:
        reasons = list(review) + list(warnings)
        if uncertain:
            reasons.append(f"{uncertain} 份材料类型待确认")
        return {"state": "review", "ready": False, "reasons": list(dict.fromkeys(reasons))}
    return {"state": "ready", "ready": True, "reasons": []}


def summarize(documents, active, address, validations=None):
    """汇总缺件、复核项和自动归档状态；validations 只用于识别错误和高风险提醒。"""
    if active:
        return {"state": "processing", "missing": [], "review": [], "unclassified": 0,
                "auto_archive": {"state": "processing", "ready": False, "reasons": []}}
    primary = [doc for doc in documents if doc["role"] == "primary"]
    kinds = {doc.get("doc_type") for doc in primary}
    missing = [label for kind, label in REQUIRED.items()
               if not kinds.intersection(REQUIRED_EVIDENCE.get(kind, (kind,)))]
    review = []
    # 人工改判为其他材料后不再沿用旧的疑似照片信号。
    if "person_photo" not in kinds and any(
            doc.get("portrait_review") and not doc.get("reviewed_type") for doc in primary):
        missing.remove(REQUIRED["person_photo"])
        review.append("法人照片待确认")
    passports = [doc for doc in primary if doc.get("doc_type") == "passport"]
    if not kinds.intersection({"license", "passport"}):
        if kinds.intersection({"license_back", "identity_uncertain"}):
            review.append("法人证件待确认")
        else:
            missing.append("法人证件")
    elif "license" in kinds:
        if "license_back" not in kinds:
            missing.append("驾照背面")
        elif not any(doc.get("license_pair") and doc.get("doc_type") == "license_back" for doc in primary):
            review.append("驾照背面待确认")
    elif passports and (not PASSPORT_DATA_PAGE_IS_COMPLETE or not any(
            doc.get("reviewed_type") or doc.get("passport_data_page") for doc in passports)):
        review.append("护照资料页待确认")
    for kind, label in (("ssn_record", "法人 SSN 材料"), ("person_photo", "法人照片")):
        if kind in kinds and not any(doc.get("doc_type") == kind and (
                doc.get("reviewed_type") or doc.get("person_link")) for doc in primary):
            review.append(label + "归属待确认")
    if address == "different" and "statement" not in kinds:
        missing.append("信息申报表")
    elif address != "same" and address != "different":
        review.append("地址待核")
    uncertain = sum(doc.get("doc_type") in UNCERTAIN for doc in primary)
    state = "review" if missing or review or uncertain else "complete"
    return {"state": state, "missing": missing, "review": review, "unclassified": uncertain,
            "auto_archive": _auto_archive(missing, review, uncertain, validations)}


def normalized(rows):
    return {key for key in sorting_attachments.address_hits(rows) if key[2]}


def _unique_address(items):
    """同一角色只接受唯一完整地址；多候选返回 None 让上层转复核。"""
    return next(iter(items)) if len(items) == 1 else None


def _document_addresses(rows, roles):
    grouped = {"principal_address": set(), "mailing_address": set()}
    for role, value, _ in case_core_fields.role_addresses(rows):
        if role in grouped:
            grouped[role].update(normalized([demo.Region(value, 1, 1)]))
    for role in roles:
        value = _unique_address(grouped[role])
        if value:
            return value
    return None


def compare_addresses(companies, rows_by_id, conflict):
    """比较 EIN 税号信与登记材料的主要办公地址，优先主地址并支持多登记材料。"""
    if conflict:
        return "review"
    tax, filings = set(), set()
    names = set()
    filing_routes = {"company_ca", "company_mo", "state_unsupported"}
    for doc, kind, fields, route in companies:
        if kind not in {"ein_notice", *FILING_KINDS} or not fields.get("company"):
            continue
        if kind == "ein_notice":
            if not fields.get("ein") or route.get("rule") != "federal_ein":
                continue
            names.add(intake_rules.comparable_name(fields["company"][0]))
            rows = rows_by_id[doc["id"]]
            value = _document_addresses(rows, ("principal_address", "mailing_address"))
            if not value:
                refs = fields["company"][1]
                last = refs[-1]
                neighborhood = []
                for source in rows:
                    if source.page != last.page:
                        continue
                    if isinstance(last.location, int) and isinstance(source.location, int):
                        if 0 < source.location - last.location <= 4:
                            neighborhood.append(source)
                    elif isinstance(last.location, tuple) and isinstance(source.location, tuple):
                        if last.location[3] - .004 <= source.location[1] <= last.location[3] + .09 and abs(
                                source.location[0] - last.location[0]) <= .045:
                            neighborhood.append(source)
                candidates = normalized(neighborhood)
                value = _unique_address(candidates)
            if value:
                tax.add(value)
        else:
            if route.get("rule") not in filing_routes and route.get("reason") != "state_unsupported":
                continue
            names.add(intake_rules.comparable_name(fields["company"][0]))
            value = _document_addresses(rows_by_id[doc["id"]], ("principal_address",))
            if value:
                filings.add(value)
    if len(names) != 1 or len(tax) != 1 or len(filings) != 1:
        return "review"
    tax_value, filing_value = next(iter(tax)), next(iter(filings))
    if tax_value == filing_value:
        return "same"
    if tax_value[:3] == filing_value[:3]:
        return "different" if tax_value[3] != filing_value[3] else "same"
    return "different"


def _person_tokens(value):
    """姓名比较容忍 OCR 数字/字母混淆，并保持姓名单词集合比较。"""
    tokens = []
    for token in re.findall(r"[A-Z0-9]+", intake_rules.body(value or "")):
        token = token.translate(NAME_FIXES)
        if token:
            tokens.append(token)
    return tuple(sorted(tokens))


def person_name_key(value):
    """返回 OCR 容错后的姓名词集合，供公司角色与人员材料共用。"""
    return _person_tokens(value)


def _similar_person_name(left, right):
    left_tokens, right_tokens = _person_tokens(left), _person_tokens(right)
    if not left_tokens or not right_tokens:
        return False, 0.0
    if left_tokens == right_tokens:
        return True, 1.0
    # 必须有共享姓名词（通常是姓），且只容忍少量 OCR 差异，不自动吞掉额外中间名。
    if min(len(left_tokens), len(right_tokens)) < 2 or not set(left_tokens).intersection(right_tokens):
        return False, 0.0
    left_text, right_text = "".join(left_tokens), "".join(right_tokens)
    ratio = SequenceMatcher(None, left_text, right_text).ratio()
    return ratio >= .90, ratio


def person_match_detail(rows, name, birth):
    """SSN 归属须姓名和出生日期同时成立；返回匹配依据供自动归档审计。"""
    record = sorting_attachments.person_record(rows)
    if not record:
        return {"matched": False, "reason": "ssn_person_record_missing", "confidence": 0.0}
    record_name, _, dates = record
    if not name or not birth:
        return {"matched": False, "reason": "identity_fields_missing", "confidence": 0.0}
    normalized_dates = {value for value in dates if value}
    if normalized_dates != {birth}:
        return {"matched": False, "reason": "dob_mismatch", "confidence": 0.0}
    matched, score = _similar_person_name(record_name, name)
    if not matched:
        return {"matched": False, "reason": "name_mismatch", "confidence": 0.0}
    exact = _person_tokens(record_name) == _person_tokens(name)
    return {"matched": True, "reason": "exact_person_match" if exact else "fuzzy_person_match",
            "confidence": .98 if exact else max(.86, round(score * .98, 2))}


def person_match(rows, name, birth):
    """SSN 归属须同时有持证人姓名和出生日期，号码片段不参与推断。"""
    return person_match_detail(rows, name, birth)["matched"]
