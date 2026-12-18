"""材料分拣先锚定有编号的公司，再关联每份正文证据。仅处理当前隔离批次。

归属与证件日期完整性分开记录：证件可凭持证人与公司成员证据建议归组，
但日期或版式异常仍保留在 blocks 中，导出计划不得纳入这些材料。
"""
from collections import defaultdict
import re

from backend.app.services import case_requirements, demo, intake_rules, local_recognition, sorting_attachments, sorting_subject

CORPORATE = intake_rules.CORPORATE
IDENTITY = intake_rules.IDENTITY
PERSON_DOCS = intake_rules.PERSON_DOCS
KEYS = ("ein", "registration")
FIRST = re.compile(r"\bFIRST\s*NAME\s*[:：]\s*([A-Za-z][A-Za-z'’\-]*)", re.I)
LAST = re.compile(r"\bLAST\s*NAME\s*[:：]\s*([A-Za-z][A-Za-z'’\-]*)", re.I)


def readings(document, raw):
    """复用材料类型和证件解析；企业主体使用更严格的版式槽位。"""
    rows = [demo.Region(local_recognition.rule_text(text), page, location if isinstance(location, int) else tuple(location))
            for text, page, location in raw["rows"]]
    kind, recognized, routing, subtype = intake_rules.classify(rows, document["path"].rsplit("/", 1)[-1])
    kind = sorting_attachments.classify(rows, kind, document["path"].rsplit("/", 1)[-1])
    if kind == "other" and not rows:
        kind = "image_unclassified" if document["path"].lower().endswith((".jpg", ".jpeg", ".png")) else kind
    fields = {key: value for key, value in recognized.items()
              if kind in IDENTITY or key in ("address", "jurisdiction")}
    subjects, parties, hard = sorting_subject.subject_values(rows, kind)
    if (subjects.get("jurisdiction") and fields.get("jurisdiction") and
            subjects["jurisdiction"][0] != fields["jurisdiction"][0] and kind not in IDENTITY):
        hard.append("state_conflict")
    if kind not in IDENTITY:
        fields.update(subjects)
    else:
        # 证件上的企业编号只在明确、有定位的标签中取值；不从持证人或文件名推公司。
        fields.update({key: subjects[key] for key in KEYS if key in subjects})
    return {"kind": kind, "fields": fields, "routing": routing, "subtype": subtype,
            "rows": rows, "parties": parties, "person_rows": sorting_subject.person_rows(rows),
            "hard": list(dict.fromkeys(hard)),
            "registration_state": subjects.get("jurisdiction", (None,))[0] if kind in IDENTITY else None}


def field(doc, key):
    return doc["fields"].get(key, ("",))[0]


def authority(doc):
    if doc["kind"] == "ein_notice" and doc["routing"]["rule"] == "federal_ein":
        return True
    return (doc["kind"] in CORPORATE - {"ein_notice"} and bool(field(doc, "jurisdiction")) and
            doc["routing"]["reason"] in ("filing_header", "state_unsupported"))


def identifiers(doc):
    """联邦税号全局唯一；州登记号必须保留签发州作用域。"""
    result = set()
    if ein := field(doc, "ein"):
        result.add(("ein", ein))
    registration = field(doc, "registration")
    # 驾照的签发州与公司登记州不是同一字段。
    state = doc.get("registration_state") if doc["kind"] in IDENTITY else field(doc, "jurisdiction")
    if registration and state in intake_rules.STATES:
        result.add(("registration", state, registration))
    return result


def identity_dates(doc, today):
    """证件日期完整性单独成列，与人员归属、版式校验分开记录。"""
    if doc["kind"] not in IDENTITY:
        return []
    issue, expiry = (field(doc, key) for key in ("issue", "expiry"))
    blocks = demo.date_blocks(doc["kind"], issue, expiry, today)
    if not issue and not demo.label_present(doc["rows"], "ISSUE"):
        blocks = ["issue_missing" if item == "issue_unreadable" else item for item in blocks]
    return blocks


def identity_blocks(doc, today):
    if doc["kind"] == "license_back":
        return ["identity_back_unpaired"]
    if doc["kind"] == "identity_uncertain":
        return ["identity_type_review"]
    if doc["kind"] not in IDENTITY:
        return []
    # 临期（6 个月内到期）只是提醒，不是错误：保留在 date_blocks 供列表展示，
    # 不再进入 blocks，避免「已归组但暂缓导出」拦截整批材料。
    blocks = [item for item in identity_dates(doc, today) if item != "expiry_soon"]
    if not field(doc, "holder"):
        blocks.append("holder_review")
    if doc["routing"]["rule"] == "manual":
        blocks.append("layout_unverified")
    return blocks


def contact_person(doc):
    """联系方式先按正文姓名字段取值；两个字段均有定位才算可核对。"""
    if doc["kind"] != "contact_note":
        return None
    first = next(((m.group(1), row) for row in doc["rows"] if (m := FIRST.search(row.text))), None)
    last = next(((m.group(1), row) for row in doc["rows"] if (m := LAST.search(row.text))), None)
    if not first or not last:
        return None
    return first[0] + " " + last[0], [first[1], last[1]]


def row_words(row):
    return set(re.findall(r"[A-Z0-9]+", intake_rules.body(row.text)))


def evidence_rows(doc_id, rows):
    return [{"document_id": doc_id, "page": row.page, "location": row.location} for row in rows]


def person_match(left, right):
    """护照机读区常带中间名，公司文件只写名和姓；词集合包含即可视为同一人。"""
    if left == right:
        return True
    if len(left) < 2 or len(right) < 2:
        return False
    small, big = (left, right) if len(left) <= len(right) else (right, left)
    return all(token in big for token in small)


def relations_for(key, people):
    found = {}
    for other, relations in people.items():
        if person_match(key, other):
            found.update(relations)
    return found


def group_documents(documents, today):
    """权威主体先形成编号锚点，附件其后才可关联。名称相同本身不是附件归属依据。"""
    by_name, by_identifier = defaultdict(list), defaultdict(set)
    by_id = {doc["id"]: doc for doc in documents}
    for doc in documents:
        for key in ("association", "review_reason", "candidates", "date_blocks", "observations"):
            doc.pop(key, None)
        doc["blocks"] = identity_blocks(doc, today)
        doc["date_blocks"] = identity_dates(doc, today)
        doc["person"] = contact_person(doc)
        name = field(doc, "company")
        if doc["hard"] or not authority(doc) or not name:
            continue
        qwen = set(doc.get("vision_fields", ()))
        if qwen and "company" in qwen and not any(key in doc["fields"] and key not in qwen for key in KEYS):
            continue  # 同一脱敏页的模型候选不能独立建立公司
        name_key = intake_rules.comparable_name(name)
        by_name[name_key].append(doc)
        for reference in identifiers(doc):
            by_identifier[reference].add(name_key)

    groups, anchors = {}, {}
    by_name_groups = {}
    for index, (name_key, sources) in enumerate(by_name.items(), 1):
        group_id = f"C{index:03}"
        refs = set().union(*(identifiers(doc) for doc in sources))
        ein = {ref[1] for ref in refs if ref[0] == "ein"}
        registrations = {ref[1:] for ref in refs if ref[0] == "registration"}
        states = {field(doc, "jurisdiction") for doc in sources if field(doc, "jurisdiction")}
        conflict = (len(ein) > 1 or len(registrations) > 1 or len(states) > 1 or
                    any(len(by_identifier[ref]) > 1 for ref in refs))
        strong = [doc for doc in sources if identifiers(doc)]
        basis = ("company_identifier_conflict" if conflict else "ein_and_filing" if ein and states
                 else "located_registration" if registrations else "located_ein" if ein else
                 "insufficient_company_evidence")
        primary = strong[0] if strong else sources[0]
        group = groups[group_id] = {
            "name": field(primary, "company"), "state": next(iter(states)) if len(states) == 1 else None,
            "basis": basis, "conflict": conflict, "ready": bool(strong) and not conflict, "documents": [],
            "candidates": [doc["id"] for doc in sources], "proofs": [doc["id"] for doc in sources],
            "anchors": [doc["id"] for doc in strong], "ein": sorted(ein),
            "registration": sorted(number for _, number in registrations),
        }
        by_name_groups[group_id] = sources
        if group["ready"]:
            anchors.update({reference: group_id for reference in refs})
            for source in sources:
                source["association"] = {"group": group_id, "basis": "authority_subject",
                                         "proofs": [source["id"]] if identifiers(source) else [primary["id"]]}
                group["documents"].append(source["id"])

    # 公司内的人员角色行作为持证人与人员资料的归属证据，按姓名词集合索引。
    people = defaultdict(dict)
    for group_id, sources in by_name_groups.items():
        if not groups[group_id]["ready"]:
            continue
        for doc in sources:
            for value, rows in [*doc.get("parties", []), *doc.get("person_rows", [])]:
                key = case_requirements.person_name_key(value)
                if len(key) >= 2:
                    people[key].setdefault(group_id, (doc["id"], rows))

    def candidate_list(choices, relations):
        return [{"group": group_id, "evidence": evidence_rows(relations[group_id][0], relations[group_id][1])}
                for group_id in choices]

    for doc in documents:
        if doc.get("association") or doc["hard"]:
            continue
        if doc["kind"] in ("license_back", "ssn_record"):
            continue  # 人员材料必须经过独立的正面、持证人与公司关系核对。
        refs = identifiers(doc)
        matches = {anchors[ref] for ref in refs if ref in anchors}
        if len(matches) > 1:
            doc["hard"].append("company_identifier_conflict")
            continue
        if len(matches) == 1:
            group_id = next(iter(matches))
            # 同一附件中的另一明确编号也必须相容，否则宁可留待确认。
            if any(ref not in anchors for ref in refs) or not compatible_name(doc, groups[group_id]):
                doc["hard"].append("company_identifier_conflict")
                continue
            if doc["kind"] not in IDENTITY:
                attach(doc, groups[group_id], group_id, "same_identifier", groups[group_id]["anchors"])
                continue
        if doc["kind"] in IDENTITY and (holder := field(doc, "holder")):
            if (refs or field(doc, "registration")) and not matches:
                doc["review_reason"] = "no_corroboration"
                continue
            key = case_requirements.person_name_key(holder)
            relations = relations_for(key, people)
            choices = set(relations) & matches if matches else set(relations)
            if len(choices) == 1:
                group_id = next(iter(choices))
                group = groups[group_id]
                if group["ready"]:
                    proof_id, regions = relations[group_id]
                    attach(doc, group, group_id, "located_person_relationship",
                           [proof_id, *group["anchors"][:1]])
                    doc["association"]["references"] = evidence_rows(proof_id, regions)
            elif len(choices) > 1:
                doc["review_reason"] = "person_multiple_companies"
                doc["candidates"] = candidate_list(sorted(choices), relations)
            else:
                doc["review_reason"] = "no_corroboration"
            continue
        if doc["kind"] in IDENTITY:
            doc["review_reason"] = "holder_review"
            continue
        if doc["kind"] in PERSON_DOCS:
            person = doc["person"] if doc["kind"] == "contact_note" else report_person(doc, documents)
            if not person:
                doc["review_reason"] = "no_corroboration"
                continue
            name, note_rows = person
            relations = relations_for(case_requirements.person_name_key(name), people)
            if len(relations) == 1:
                group_id = next(iter(relations))
                group = groups[group_id]
                if group["ready"]:
                    proof_id, rows = relations[group_id]
                    attach(doc, group, group_id, "located_person_record_relationship",
                           [proof_id, *(other["id"] for other in documents
                                        if other["kind"] == "contact_note" and other.get("person") and
                                        case_requirements.person_name_key(other["person"][0]) ==
                                        case_requirements.person_name_key(name))])
                    doc["association"]["references"] = evidence_rows(proof_id, rows) + evidence_rows(
                        doc["id"], note_rows)
            elif len(relations) > 1:
                doc["review_reason"] = "person_multiple_companies"
                doc["candidates"] = candidate_list(sorted(relations), relations)
            else:
                doc["review_reason"] = "no_corroboration"

    attach_exceptions(documents, groups, by_name_groups, people)
    for group_id, group in groups.items():
        ready = by_name_groups[group_id]
        named = {}
        for doc in ready:
            if doc["kind"] != "ein_notice" or not field(doc, "company"):
                continue
            named.setdefault(intake_rules.comparable_name(field(doc, "company")), (field(doc, "company"), doc))
        if not named:
            group.update(ein_name=None, ein_name_status="missing", ein_evidence=[])
        else:
            value, doc = next(iter(named.values()))
            group["ein_name"] = value
            group["ein_name_status"] = ("ok" if len(named) == 1 and
                                        intake_rules.comparable_name(value) == intake_rules.comparable_name(group["name"])
                                        else "conflict")
            group["ein_evidence"] = evidence_rows(doc["id"], doc["fields"]["company"][1])
    return groups


def attach_exceptions(documents, groups, sources, people):
    """只在关系证据唯一时关联；将候选位置和缺失证明留给人工。"""
    fronts = [doc for doc in documents if doc["kind"] == "license" and not doc["hard"]]
    for doc in documents:
        if doc.get("association") or doc["hard"]:
            continue
        if doc["kind"] in sorting_attachments.ADDRESS_KINDS:
            addresses = sorting_attachments.address_hits(doc["rows"])
            supplement = sorting_attachments.address_hits(doc.get("address_vision_rows", []))
            local_streets = {key[:2] for key in addresses}
            crop_streets = {key[:2] for key in supplement}
            crop_conflict = bool(local_streets and crop_streets - local_streets)
            # 模型只补读地址。公司锚点、完整性、冲突判定仍使用本地规则。
            for key, refs in supplement.items():
                addresses.setdefault(key, refs)
            exact, partial, own = sorting_attachments.address_matches(addresses, groups, sources)
            doc["observations"] = evidence_rows(doc["id"], dict.fromkeys(
                row for refs in addresses.values() for row in refs))
            doc["candidates"] = [{"group": key, "basis": "located_address" if key in exact else "partial_address",
                                  "evidence": evidence_rows(entries[0][0], entries[0][1]) +
                                              evidence_rows(doc["id"], own[key])}
                                 for key, entries in (partial | exact).items()]
            complete = {address[:3] for address in addresses if address[2]}
            if len(exact) == 1 and len(complete) == 1 and not crop_conflict and not (set(partial) - set(exact)):
                key, proofs = next(iter(exact.items()))
                attach(doc, groups[key], key, "located_address", [proofs[0][0]])
                if supplement:
                    doc["association"]["basis"] = "located_address_approved_crop"
                doc["association"]["references"] = doc["candidates"][0]["evidence"]
                continue
            doc["review_reason"] = ("address_crop_conflict" if crop_conflict else
                                    "shared_address" if len(exact | partial) > 1 else
                                    "multiple_complete_addresses" if len(complete) > 1 else
                                    "partial_address" if partial else
                                    "address_not_verified" if complete else "address_not_read")
        elif doc["kind"] == "license_back":
            number = doc.get("_id_number", (None,))[0]
            if number:
                doc["observations"] = evidence_rows(doc["id"], doc["_id_number"][1])
            doc["review_reason"] = ("identity_back_needs_front" if number else
                                    "identity_barcode_dependency" if doc.get("barcode_status") in
                                    ("missing_dependency", "unavailable") else "identity_back_no_number")
            matches = [front for front in fronts if number and front.get("_id_number", (None,))[0] == number
                       and (not doc.get("_issuer") or doc["_issuer"] == front["routing"].get("state"))]
            if len(matches) != 1:
                continue
            front = matches[0]
            doc["observations"] = evidence_rows(doc["id"], doc["_id_number"][1]) + evidence_rows(
                front["id"], front["_id_number"][1])
            relation = front.get("association")
            if not relation or relation["basis"] != "located_person_relationship":
                doc["review_reason"] = "identity_requires_link"
                continue
            key = relation["group"]
            doc["blocks"] = front["blocks"].copy()
            doc["date_blocks"] = front["date_blocks"].copy()
            attach(doc, groups[key], key, "linked_identity_back", [front["id"], *relation["proofs"]])
            doc["association"]["references"] = (
                evidence_rows(doc["id"], doc["_id_number"][1]) +
                evidence_rows(front["id"], front["_id_number"][1]) + relation.get("references", []))
        elif doc["kind"] == "ssn_record":
            doc["review_reason"] = "ssn_needs_person_proof"
            person = sorting_attachments.person_record(doc["rows"])
            if not person:
                continue
            name, labels, dates = person
            doc["observations"] = evidence_rows(doc["id"], [*labels, *dates.values()])
            name_key = case_requirements.person_name_key(name)
            relations = relations_for(name_key, people) if name_key else {}
            doc["candidates"] = [{"group": group, "basis": "person_name_only",
                                  "evidence": evidence_rows(proof[0], proof[1]) + evidence_rows(doc["id"], labels)}
                                 for group, proof in relations.items()]
            matches = [front for front in fronts
                       if case_requirements.person_match_detail(
                           doc["rows"], field(front, "holder"), front.get("_dob", (None,))[0])["matched"]]
            if len(matches) != 1 or len(relations) != 1:
                continue
            front = matches[0]
            link = front.get("association")
            if not link or link["basis"] != "located_person_relationship" or link["group"] not in relations:
                continue
            group = link["group"]
            attach(doc, groups[group], group, "located_ssn_identity_relationship", [front["id"], *link["proofs"]])
            doc["association"]["references"] = (evidence_rows(doc["id"], [*labels, *dates.values()]) +
                                                 evidence_rows(front["id"], front["_dob"][1]) +
                                                 link.get("references", []))
        elif doc["kind"] == "image_unclassified":
            doc["review_reason"] = "image_no_readable_address"


def report_person(doc, documents):
    """信用报告按同批联系方式中的完整姓名在正文中的命中确定持证人，不读取证件号值。"""
    hits = []
    for other in documents:
        if other["kind"] != "contact_note" or not other.get("person") or other is doc:
            continue
        name, note_rows = other["person"]
        key = sorting_subject.person_key(name)
        if len(key) < 2:
            continue
        for row in doc["rows"]:
            if set(key) <= row_words(row):
                hits.append((name, [row]))
                break
    distinct = {sorting_subject.person_key(name) for name, _ in hits}
    return hits[0] if len(distinct) == 1 else None


def compatible_name(doc, group):
    name = field(doc, "company")
    return not name or intake_rules.comparable_name(name) == intake_rules.comparable_name(group["name"])


def attach(doc, group, group_id, basis, proofs):
    doc["association"] = {"group": group_id, "basis": basis, "proofs": list(dict.fromkeys(proofs))}
    group["documents"].append(doc["id"])
