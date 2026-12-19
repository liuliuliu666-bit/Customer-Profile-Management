"""按税号信、章程、登记与附件的结构提取正文角色和字段证据。

只读取标签槽位及可定位值。地址、代理人、提交人和正文提及不参与主体冲突。
对跨行与表格分别使用行序或归一化坐标，避免把相邻列的值接到另一个标签。
"""
from collections import defaultdict
import re

from backend.app.services import company_name, demo, intake_rules

SUBJECT = (r"TAXPAYER(?:'S)? (?:LEGAL )?NAME|(?:LEGAL |REGISTERED )?ENTITY NAME|"
           r"BUSINESS ENTITY NAME|LIMITED LIABILITY COMPANY NAME|LLC NAME|CORPORATION NAME|"
           r"LEGAL (?:BUSINESS )?NAME|NAME OF (?:THE )?(?:TAXPAYER|BUSINESS|LIMITED LIABILITY COMPANY|CORPORATION|ENTITY)")
EIN_LABEL = r"(?:YOUR )?EMPLOYER IDENTIFICATION NUMBER(?:\s*\(EIN\))?|(?:FEDERAL )?EIN"
REGISTRATION = (r"(?:ENTITY|BUSINESS ENTITY) (?:FILE )?(?:NUMBER|NO\.?|ID)|"
                r"STATE (?:ENTITY )?REGISTRATION (?:NUMBER|NO\.?|ID)|SECRETARY OF STATE ENTITY (?:NUMBER|NO\.?|ID)|"
                r"(?:NY\s+)?DOS\s+ID(?:\s+NUMBER)?")
JURISDICTION = r"(?:JURISDICTION|STATE OF (?:FORMATION|REGISTRATION|INCORPORATION))"
PARTY = r"(?:ORGANIZER|INCORPORATOR|MANAGER|MEMBER|DIRECTOR|OFFICER|RESPONSIBLE PARTY)(?:'S)? NAME"
NON_SUBJECT = (r"REGISTERED (?:AGENT|OFFICE)|AGENT FOR SERVICE(?: OF PROCESS)?|STATUTORY AGENT|"
               r"SUBMITTER|MAILING ADDRESS|RETURN TO|RECIPIENT|ATTENTION|ATTN|C\s*/\s*O|"
               r"PREPARED BY|CONTACT(?: NAME)?|REPRESENTATIVE|PRINCIPAL (?:ADDRESS|OFFICE)|"
               r"FILING (?:NUMBER|NO\.?|ID)|TRANSACTION (?:NUMBER|NO\.?|ID)")
SLOTS = {"company": SUBJECT, "ein": EIN_LABEL, "registration": REGISTRATION, "jurisdiction": JURISDICTION,
         "party": PARTY, "other_role": NON_SUBJECT}
LABEL = re.compile(r"(?<![A-Z0-9])(?:" + "|".join(f"(?P<{key}>{value})" for key, value in SLOTS.items()) +
                   r")(?![A-Z0-9])", re.I)
PERSON = re.compile(r"[A-Z][A-Z.'’\-]*(?:[ ]+[A-Z][A-Z.'’\-]*){1,5}")
EIN = re.compile(r"[0-9]{2}\s*[-‐–]?\s*[0-9]{7}")
ENTITY_NO = re.compile(r"[A-Z0-9][A-Z0-9 -]{4,24}")
CORPORATE_END = re.compile(r"\b(?:L\.?L\.?C|INC(?:ORPORATED)?|CORP(?:ORATION)?|LTD|L\.?L\.?P)\b", re.I)
GENERIC_TAIL = re.compile(r"(?:SERVICES?|SOLUTIONS?|HOLDINGS?|GROUP|CONSULTING|TRADING|ENTERPRISES?|MANAGEMENT)\s+" +
                          CORPORATE_END.pattern + r"\.?")
ROLE_WORD = (r"\b(?:MEMBER|MANAGER|OFFICER|ORGANIZER|INCORPORATOR|DIRECTOR|SECRETARY|PRESIDENT|"
             r"RESPONSIBLE PARTY|AGENT|OWNER|APPLICANT)\b")
LETTERHEAD = (r"INTERNAL REVENUE|DEPARTMENT OF THE TREASURY|CINCINNATI|CP\s*575|147C|"
              r"IMPORTANT INFORMATION|PLEASE READ|KEEP THIS LETTER|FOR YOUR RECORDS|"
              r"^IRS\b|^DATE\b|^FORM\b|^PAGE\b")
STREET_START = re.compile(r"^[0-9]", re.I)
COMPACT_PREFIXES = {
    "ENTITYNAME": "ENTITY NAME", "ENTITYNUMBER": "ENTITY NUMBER", "ENTITYNO": "ENTITY NO",
    "EMPLOYERIDENTIFICATIONNUMBER": "EMPLOYER IDENTIFICATION NUMBER",
    "REGISTEREDAGENT": "REGISTERED AGENT", "LIMITEDLIABILITYCOMPANYNAME": "LIMITED LIABILITY COMPANY NAME",
}


def layout_text(value):
    text = intake_rules.body(value)
    for compact, label in COMPACT_PREFIXES.items():
        text = re.sub(r"(?<![A-Z0-9])" + compact + r"(?=\b|[.:#0-9])", label, text)
    return text


def clean_value(key, value):
    value = re.sub(r"^(?:IS\b|ARE\b)", "", value).strip(" :#–—\t|")
    if key == "company":
        # 保留原件原样，但接受 L L C 等 OCR 拆写后缀；规范化只在比较层发生。
        return value if re.fullmatch(demo.LEGAL_NAME, value, re.I) or company_name.has_legal_suffix(value) else None
    if key == "ein" and EIN.fullmatch(value.rstrip(".")):
        digits = re.sub(r"\D", "", value)
        return digits[:2] + "-" + digits[2:]
    if key == "registration" and ENTITY_NO.fullmatch(value.rstrip(".")):
        value = re.sub(r"[^A-Z0-9]", "", value)
        return value if sum(c.isdigit() for c in value) >= 5 and len(value) <= 20 else None
    if key == "party":
        return value if PERSON.fullmatch(value) and not CORPORATE_END.search(value) else None
    if key == "jurisdiction":
        return intake_rules.STATE_NAMES.get(value) or (value if value in intake_rules.STATES else None)
    return None


def missouri_formation(rows):
    """Read the Missouri Articles form using the stamp and bounded field locations.

    The form can lose spaces in OCR. The stamp must be on the first page alongside
    the filed date, and the agent must be over the Name column of its own section.
    """
    top = [(row, layout_text(row.text)) for row in rows if row.page == 1]
    if not any(text == "STATE OF MISSOURI" for _, text in top[:8]) or not any(
            text == "ARTICLES OF ORGANIZATION" for _, text in top[:16]):
        return {}
    found = {}
    filed = next((row for row, text in top[:8] if re.match(r"^(?:DATE\s*FILED|FILED(?:\s*DATE)?)\s*:", text)), None)
    stamps = [(text, row) for row, text in top[:8] if re.fullmatch(r"LC\d{9}", text)]
    if filed and len(stamps) == 1:
        value, stamp = stamps[0]
        found["registration"] = (value, [stamp, filed])
    for index, (label, text) in enumerate(top):
        compact = re.sub(r"[^A-Z]", "", text)
        following = top[index + 1:index + 7]
        if re.fullmatch(r"THENAMEOF(?:THE)?LIMITEDLIABILITYCOMPANYIS", compact) and following:
            row, value = following[0]
            if normalized := clean_value("company", value):
                found["company"] = (normalized, [label, row])
            elif re.fullmatch(r"[A-Z0-9]{4,70}LLC", value):
                found["company"] = (value[:-3] + " LLC", [label, row])
        if compact == "THENAMEANDADDRESSOFTHELIMITEDLIABILITYCOMPANYSREGISTEREDAGENTINMISSOURIIS":
            for column, column_text in following:
                if column_text != "NAME" or isinstance(column.location, int):
                    continue
                left, bottom = column.location[:2]
                names = [(row, value) for row, value in following
                         if not isinstance(row.location, int)
                         and abs(row.location[0] - left) <= .04
                         and 0 < bottom - row.location[1] <= .04
                         and re.fullmatch(r"[A-Z][A-Z .’'&-]{3,79}", value)]
                if len(names) == 1:
                    row, value = names[0]
                    found["registered_agent_name"] = (value, [label, row, column])
    return found


def company_key(value, *, missouri=False):
    """返回跨文件主体比较键；``missouri`` 仅为兼容既有调用保留。"""
    return company_name.key(value)


def filing_certification(rows):
    """Parse state filing certifications with explicit Name/identifier/date fields.

    Supports Secretary of State/Treasury certified copies whose layout differs
    from Articles or Filing Receipts; only trusts pages carrying both a state
    authority and certification wording. All returned evidence keeps row coords.
    """
    # 认证封面与其后附的原始证书共同构成同一份 filing proof。
    top = [row for row in rows if row.page in (1, 2)][:90]
    if not top:
        return {}
    layouts = [layout_text(row.text).strip() for row in top]
    full = intake_rules.body(" ".join(layouts))
    authority = re.search(
        r"\bSTATE\s+OF\s+(?:" + intake_rules.STATE_PATTERN + r")\b|"
        r"\bSECRETARY\s+OF\s+STATE\b|\bDEPARTMENT\s+OF\s+(?:THE\s+)?TREASURY\b|"
        r"\bDIVISION\s+OF\s+(?:REVENUE|CORPORATIONS|BUSINESS)\b", full)
    certified = re.search(r"\bFILING\s+CERTIFICATION\b|\bCERTIFIED\s+(?:TRUE\s+)?COP(?:Y|IES)\b", full)
    if not (authority and certified):
        return {}
    indexed = list(zip(top, layouts))
    result = {}

    def registration_value(raw):
        return clean_value("registration", raw.strip(" .:;"))

    # Entity/registration number may sit to the right of its label, or be
    # introduced by narrative wording such as “assigned identification number”.
    for index, (row, text) in enumerate(indexed):
        if re.search(r"\b(?:ENTITY|FILE|REGISTRATION)\s+(?:NUMBER|NO\.?)(?![A-Z0-9])", text):
            nearby = adjacent_value(indexed, index, "registration",
                                    clean=lambda _, value: registration_value(value))
            if nearby:
                result["registration"] = (nearby[0], [row, nearby[1]])
                break
        candidates_text = [(text, [row])]
        if index + 1 < len(top):
            candidates_text.append((intake_rules.body(row.text + " " + top[index + 1].text),
                                    [row, top[index + 1]]))
        for value_text, refs in candidates_text:
            match = re.search(
                r"\b(?:ASSIGNED\s+)?(?:IDENTIFICATION\s+(?:NUMBER|NO\.?)|"
                r"(?:ENTITY|FILE|REGISTRATION)\s+(?:NUMBER|NO\.?))\s*[:#]?\s*"
                r"([A-Z0-9][A-Z0-9-]{4,19})\b", value_text, re.I)
            if match and (value := registration_value(match[1])):
                result["registration"] = (value, refs)
                break
        if "registration" in result:
            break

    # Filing proof pages usually repeat the entity name in a numbered Name
    # column and at the letterhead. Prefer the explicit numbered field.
    for index, (row, text) in enumerate(indexed):
        match = re.match(r"^(?:\d+[.)]\s*)?(?:ENTITY\s+)?NAME\s*:?\s*(.*)$", text, re.I)
        if not match:
            continue
        tail = match.group(1).strip()
        if value := clean_value("company", tail):
            result["company"] = (value, [row])
            break
        nearby = adjacent_value(indexed, index, "company",
                                clean=lambda _, value: clean_value("company", value))
        if nearby:
            result["company"] = (nearby[0], [row, nearby[1]])
            break
        if index + 1 < len(top):
            following = top[index + 1]
            if following.page == row.page and (value := clean_value("company", layouts[index + 1])):
                result["company"] = (value, [row, following])
                break

    date_token = re.compile(r"\b(?:" + demo.DATE_TOKEN + r")\b", re.I)

    def parse_date(value_text, refs):
        match = date_token.search(value_text)
        parsed = demo.normalize_date_field((match[0], [])) if match else None
        return (parsed[0], refs) if parsed else None

    for index, (row, _) in enumerate(indexed):
        window = intake_rules.body(" ".join(top[pos].text for pos in range(index, min(index + 2, len(top)))))
        refs = top[index:min(index + 2, len(top))]
        if re.search(r"\b(?:DATE\s+FILED|DULY\s+FILED|FILED\s+(?:IN\s+ACCORDANCE|WITH))\b", window):
            if found := parse_date(window, refs):
                result["filing_date"] = found
                break
    if "filing_date" not in result:
        for index, (row, _) in enumerate(indexed):
            window = intake_rules.body(" ".join(top[pos].text for pos in range(index, min(index + 2, len(top)))))
            refs = top[index:min(index + 2, len(top))]
            if re.search(r"\bEFFECTIVE\s+DATE\b", window):
                if found := parse_date(window, refs):
                    result["filing_date"] = found
                    break
    if result.get("company") or result.get("registration") or result.get("filing_date"):
        return result
    return {}


def find_slots(rows):
    """读取明确标签。共享页的扫描框和 PDF 文本框优先按空间匹配。"""
    results = defaultdict(list)
    indexed = [(row, layout_text(row.text)) for row in rows]
    for i, (label_row, text) in enumerate(indexed):
        hits = list(LABEL.finditer(text))
        if not hits:
            continue
        previous_role = next((hit.lastgroup for hit in hits if hit.lastgroup == "other_role"), None)
        for j, match in enumerate(hits):
            key = match.lastgroup
            # 同一片段中的代理人姓名、收件方编号等不能冒充主体字段。
            if key == "other_role" or (previous_role and hits[0].lastgroup == "other_role"):
                continue
            prefix = text[:match.start()].strip()
            if j == 0 and prefix and not re.fullmatch(r"(?:[0-9.()]+[ .)]*|(?:THE|YOUR))", prefix):
                continue
            stop = hits[j + 1].start() if j + 1 < len(hits) else len(text)
            tail = text[match.end():stop].strip(" .:#–—\t|")
            sources = [label_row]
            value = clean_value(key, tail) if tail else None
            if key == "company" and not value and re.search(r";|\s/\s", tail):
                for part in re.split(r";|\s/\s", tail):
                    if candidate := clean_value(key, part):
                        results[key].append((candidate, sources))
            if key == "company" and not value and len(hits) == 1:
                # 同行的名称首段也可能继续到下一行；不能把后缀行单独当作主体。
                if tail:
                    if continuation := complete_company_name(indexed, i, [tail], sources):
                        value, sources = continuation
                elif found := adjacent_value(indexed, i, key):
                    value, row = found
                    sources = [label_row, row]
                elif next_value := next_company_line(indexed, i):
                    next_index, row, part = next_value
                    if continuation := complete_company_name(indexed, next_index, [part], [label_row, row]):
                        value, sources = continuation
            elif not tail and len(hits) == 1:
                found = adjacent_value(indexed, i, key)
                if found:
                    value, row = found
                    sources.append(row)
            if value:
                results[key].append((value, sources))
    return results


def adjacent_value(indexed, index, key, *, clean=clean_value, labels=LABEL):
    """按同页行序或最近的表格槽位取值；调用方提供字段格式和标签边界。"""
    label = indexed[index][0]
    if isinstance(label.location, int):
        if index + 1 < len(indexed):
            row, value_text = indexed[index + 1]
            result = clean(key, value_text) if row.page == label.page and not labels.search(value_text) else None
            if result:
                return result, row
        return None
    x1, y1, x2, y2 = label.location
    options = []
    for i, (row, text) in enumerate(indexed):
        if i == index or row.page != label.page or isinstance(row.location, int):
            continue
        x, y, _, bottom = row.location
        right = x >= x2 - .007 and x - x2 < .40 and abs((y + bottom) / 2 - (y1 + y2) / 2) <= .014
        below = 0 <= y - y1 <= .077 and y > y2 - .006 and abs(x - x1) <= .065
        if not (right or below):
            continue
        distance = x - x2 if right else y - y1 + abs(x - x1)
        options.append((0 if right else 1, distance, row, text))
    for direction in (0, 1):
        band = [option for option in options if option[0] == direction]
        if not band:
            continue
        _, _, row, text = min(band, key=lambda option: option[1])
        value = clean(key, text) if not labels.search(text) else None
        if value:
            return value, row
    return None


def next_company_line(indexed, index):
    """只找同页、同左边界的相邻行；税号栏和上下无关正文不参与拼接。"""
    anchor = indexed[index][0]
    if isinstance(anchor.location, int):
        if index + 1 < len(indexed):
            row, text = indexed[index + 1]
            if row.page == anchor.page and isinstance(row.location, int) and row.location == anchor.location + 1:
                return index + 1, row, text
        return None
    left, top, _, bottom = anchor.location
    nearby = [(i, row, text) for i, (row, text) in enumerate(indexed)
              if row.page == anchor.page and isinstance(row.location, tuple)
              and abs(row.location[0] - left) <= .045
              and top < row.location[1] <= bottom + max(.013, 1.4 * (bottom - top))
              and row.location[1] >= bottom - .004]
    return min(nearby, key=lambda item: item[1].location[1], default=None)


def complete_company_name(indexed, index, parts, evidence):
    """保留每行原始证据。遇地址、人员角色或新的标签即停止。"""
    while len(parts) <= 4:
        if value := clean_value("company", " ".join(parts)):
            return value, evidence
        if (len(parts) == 4 or not re.fullmatch(r"[A-Z][A-Z0-9 &.,'’\-]{1,90}", parts[-1])
                or LABEL.search(parts[-1]) or re.search(ROLE_WORD, parts[-1]) or re.search(LETTERHEAD, parts[-1])):
            return None
        follow = next_company_line(indexed, index)
        if not follow:
            return None
        index, row, part = follow
        if LABEL.search(part) or re.search(ROLE_WORD, part) or re.search(LETTERHEAD, part) or STREET_START.match(part):
            return None
        parts = [*parts, part]
        evidence = [*evidence, row]
    return None


def ein_block_name(rows):
    """CP575 左上地址块开头的纳税主体；支持公司名跨行，遇成员、代理人或地址即停止。"""
    block = [row for row in rows if row.page == 1 and
             (isinstance(row.location, int) or (row.location[0] < .52 and row.location[1] <= .50))]
    parts, evidence = [], []
    for row in block:
        text = layout_text(row.text).strip()
        if not text:
            continue
        if re.search(LETTERHEAD, text) or re.fullmatch(r"[0-9][0-9 \-–—]*", text) or \
                re.search(r"\b\d{5}(?:-\d{4})?\b", text) or STREET_START.match(text):
            if parts:
                break
            continue
        if re.match(r"(?:" + NON_SUBJECT + r")\b", text + " "):
            # 收件方、代理和地址说明先于公司名出现时，地址块不再提供主体名称。
            return None
        if re.search(r"\b(?:" + ROLE_WORD + r")\b", text) and not CORPORATE_END.search(text):
            if parts:
                break
            return None
        if LABEL.search(text) and not CORPORATE_END.search(text):
            # 税号、登记号等标签行不属于公司名，遇到时结束已收集片段。
            if parts:
                break
            continue
        parts.append(text)
        evidence.append(row)
        if clean_value("company", text) or CORPORATE_END.fullmatch(text.rstrip(".")):
            if len(evidence) > 1:
                indexed = [(item, layout_text(item.text)) for item in block]
                if any((following := next_company_line(indexed, block.index(previous))) is None or following[1] != current
                       for previous, current in zip(evidence, evidence[1:])):
                    return None
            return clean_value("company", " ".join(parts)), evidence
        if len(parts) >= 4:
            return None
    return None


def person_rows(rows):
    """定位带角色标签的人员姓名行，作为证件持证人与附件归属的公司内证据。"""
    found = []
    for index, row in enumerate(rows):
        text = layout_text(row.text)
        if not PERSON.fullmatch(text) or CORPORATE_END.search(text):
            continue
        nearby = rows[max(0, index - 2):index]
        tagged = any(re.search(ROLE_WORD, item.text, re.I) and item.page == row.page for item in nearby)
        if not tagged and not isinstance(row.location, int):
            tagged = any(re.search(ROLE_WORD, item.text, re.I) and item.page == row.page and
                         not isinstance(item.location, int) and
                         0 <= row.location[1] - item.location[1] <= .045 for item in rows if item is not row)
        if tagged:
            found.append((text, [row]))
    return found


def person_key(value):
    """人员姓名按词集合比较，抵消“先名后姓”“先姓后名”的排版差异。"""
    return tuple(sorted(re.findall(r"[A-Z0-9]+", intake_rules.body(value))))


def _append_sources(target, sources):
    for row in sources:
        if row not in target:
            target.append(row)


def _subject_candidates(rows, kind):
    """收集主体、税号、登记标识和人员角色原始候选，不做跨文件裁决。"""
    candidates = find_slots(rows)
    if kind == "registration":
        form = filing_certification(rows)
        for key in ("company", "registration"):
            if key in form and not candidates[key]:
                candidates[key].append(form[key])
    if kind == "articles":
        form = missouri_formation(rows)
        for key in ("company", "registration"):
            if key in form and not candidates[key]:
                candidates[key].append(form[key])
    if kind == "ein_notice" and not candidates["company"]:
        # 联邦信左上纳税主体地址块。附函、C/O、Attn、代理机构和末尾正文均不参与。
        if block := ein_block_name(rows):
            value, sources = block
            if value and (len(sources) > 1 or not GENERIC_TAIL.fullmatch(value)):
                candidates["company"].append(block)
        if not candidates["ein"]:
            refs = [(match[0], [row]) for row in rows[:22] if row.page == 1
                    for match in [re.fullmatch(demo.EIN, layout_text(row.text))] if match]
            candidates["ein"].extend((clean_value("ein", value), evidence) for value, evidence in refs)
    return candidates


def subject_analysis(rows, kind):
    """返回单文件主体分组与内部歧义，不把单文件问题升级为整档冲突。

    ``fields`` 只包含规范化后唯一的字段；``groups`` 保留同一字段的全部规范化
    候选组及原始变体来源，供候选级裁决和详情页展示。公司名在组内先统一全半角、
    空白、标点和法定后缀，并合并保守的 OCR 混淆变体；真正不同的名称仍分成多组
    并标记 ``document_subject_conflict``。
    """
    candidates = _subject_candidates(rows, kind)
    fields, hard, conflicts = {}, [], []
    groups = {}
    definitions = (
        ("company", "multiple_companies", "公司名称"),
        ("ein", "multiple_ein", "税号"),
        ("registration", "multiple_registration", "州登记号"),
        ("jurisdiction", "state_conflict", "登记州"),
    )
    for key, conflict_code, label in definitions:
        grouped = []
        index = {}
        for value, sources in candidates[key]:
            if not value:
                continue
            group_key = company_name.key(value) if key == "company" else value.casefold()
            if group_key not in index:
                index[group_key] = len(grouped)
                grouped.append({"key": group_key, "variants": [], "sources": []})
            group = grouped[index[group_key]]
            _append_sources(group["sources"], sources)
            variant = next((item for item in group["variants"] if item["value"] == value), None)
            if variant is None:
                variant = {
                    "value": value,
                    "normalized": company_name.display(value) if key == "company" else value,
                    "key": company_name.canonical(value) if key == "company" else group_key,
                    "subject_block": key == "company" and kind == "ein_notice",
                    "sources": [],
                }
                group["variants"].append(variant)
            _append_sources(variant["sources"], sources)
        for group in grouped:
            values = [item["value"] for item in group["variants"]]
            group["value"] = company_name.preferred(values) if key == "company" else values[0]
            group["normalized"] = company_name.display(group["value"]) if key == "company" else group["value"]
            group["subject_block"] = any(item.get("subject_block") for item in group["variants"])
        groups[key] = grouped
        if len(grouped) == 1:
            fields[key] = (grouped[0]["value"], grouped[0]["sources"])
        elif len(grouped) > 1:
            hard.append(conflict_code)
            conflicts.append({
                "code": "document_subject_conflict",
                "field": key,
                "scope": "document",
                "subject_conflict": conflict_code,
                "message": f"同一文件出现 {len(grouped)} 个规范化{label}候选，仅拒绝该文件的可疑候选",
                "groups": [
                    {"key": group["key"], "value": group["value"], "normalized": group["normalized"],
                     "variants": [item["value"] for item in group["variants"]]}
                    for group in grouped
                ],
            })

    party_map = {}
    for value, sources in candidates["party"]:
        if not value:
            continue
        normalized = "".join(re.findall(r"[A-Z0-9]+", value.upper()))
        if not normalized:
            continue
        if normalized not in party_map:
            party_map[normalized] = (value, [])
        _append_sources(party_map[normalized][1], sources)
    if len(party_map) == 1:
        fields["party"] = next(iter(party_map.values()))
    return {"fields": fields, "parties": list(party_map.values()), "hard": hard,
            "conflicts": conflicts, "groups": groups}


def subject_values(rows, kind):
    """兼容既有调用方，返回唯一字段值、人员证据和单文件冲突代码。"""
    analysis = subject_analysis(rows, kind)
    return analysis["fields"], analysis["parties"], analysis["hard"]


def primary_subject(filing_names, ein_names):
    """按主体票数选主锚点；EIN 与登记正文同名时优先，孤立异名文件不全局冲突。"""
    filings = [name for name in filing_names if name]
    eins = {name for name in ein_names if name}
    counts = defaultdict(int)
    for name in filings:
        counts[name] += 1
    common = set(counts) & eins
    if len(eins) == 1 and common:
        return next(iter(common))
    if len(common) == 1:
        return next(iter(common))
    ranked = sorted(counts.items(), key=lambda item: item[1], reverse=True)
    if ranked and (len(ranked) == 1 or ranked[0][1] > ranked[1][1]):
        # 一份章程对一份异名 EIN 仍算等强，交给整档主体冲突；同名票数
        # 必须高于异名税号，或根本没有税号时才允许登记主体单独裁决。
        if not eins or ranked[0][1] > len(eins):
            return ranked[0][0]
    unique_filings = set(filings)
    if len(unique_filings) == 1 and (not eins or next(iter(unique_filings)) in eins):
        return next(iter(unique_filings))
    return None
