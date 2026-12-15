"""档案材料核对规则。识别仅保存可复查的关系结论，详情与列表根据现有类型即时汇总。"""
from backend.app.services import case_core_fields, demo, intake_rules, sorting_attachments, sorting_subject

REQUIRED = {"application_notice": "申请通知书", "ein_notice": "EIN", "ssn_record": "法人 SSN 材料",
            "person_photo": "法人照片"}
UNCERTAIN = {"other", "identity_uncertain", "image_unclassified", None}
# 当前护照只统计资料页。业务确认后可调整这项需求，不影响驾照必须配对的规则。
PASSPORT_DATA_PAGE_IS_COMPLETE = True


def summarize(documents, active, address):
    if active:
        return {"state": "processing", "missing": [], "review": [], "unclassified": 0}
    primary = [doc for doc in documents if doc["role"] == "primary"]
    kinds = {doc.get("doc_type") for doc in primary}
    missing = [label for kind, label in REQUIRED.items() if kind not in kinds]
    review = []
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
    return {"state": "review" if missing or review or uncertain else "complete", "missing": missing,
            "review": review, "unclassified": uncertain}


def normalized(rows):
    return {key for key in sorting_attachments.address_hits(rows) if key[2]}


def compare_addresses(companies, rows_by_id, conflict):
    """只比较同一公司税号信的地址栏和章程的主要办公地址，两侧须各有唯一完整值。"""
    if conflict:
        return "review"
    values = {"ein_notice": set(), "articles": set()}
    names = set()
    for doc, kind, fields, route in companies:
        if kind not in values or not fields.get("company") or route["rule"] not in ("company_ca", "federal_ein"):
            continue
        if kind == "ein_notice" and not fields.get("ein"):
            continue
        names.add(intake_rules.comparable_name(fields["company"][0]))
        addresses = [(key, value) for key, value, _ in case_core_fields.role_addresses(rows_by_id[doc["id"]])]
        relevant = {"principal_address", "mailing_address"} if kind == "ein_notice" else {"principal_address"}
        for role, value in addresses:
            if role in relevant:
                values[kind].update(normalized([demo.Region(value, 1, 1)]))
        if kind == "ein_notice" and not addresses:
            refs = fields["company"][1]
            last = refs[-1]
            neighborhood = []
            for source in rows_by_id[doc["id"]]:
                if source.page != last.page:
                    continue
                if isinstance(last.location, int) and isinstance(source.location, int):
                    if 0 < source.location - last.location <= 4:
                        neighborhood.append(source)
                elif isinstance(last.location, tuple) and isinstance(source.location, tuple):
                    if last.location[3] - .004 <= source.location[1] <= last.location[3] + .09 and abs(
                            source.location[0] - last.location[0]) <= .045:
                        neighborhood.append(source)
            values[kind].update(normalized(neighborhood))
    if len(names) != 1 or any(len(items) != 1 for items in values.values()):
        return "review"
    tax, filing = (next(iter(values[kind])) for kind in ("ein_notice", "articles"))
    if tax == filing:
        return "same"
    if tax[:3] == filing[:3]:
        return "different" if tax[3] != filing[3] else "same"
    return "different"


def person_match(rows, name, birth):
    """SSN 归属须同时有持证人姓名和出生日期，号码片段不参与推断。"""
    record = sorting_attachments.person_record(rows)
    return bool(record and name and birth and set(record[2]) == {birth} and
                sorting_subject.person_key(record[0]) == sorting_subject.person_key(name))
