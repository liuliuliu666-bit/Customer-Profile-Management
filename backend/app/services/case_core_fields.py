"""单档核心字段的本地候选与归属。输入已定位正文及已识别材料，输出字段和证据。

章程和登记回执按相同州机关及成立主体合并。见证人与未验证证件不写入主档。
联系方式限独立联系文本。归属不明或候选冲突保留证据供详情复核。
"""
from collections import defaultdict
from datetime import date, datetime
import re

from backend.app.services import company_name, demo, field_confidence as confidence, intake_rules as rules, sorting_subject as subject
from backend.app.services.extractors import legacy_identity

FIELDS = {
    "company.state": ("state", "注册州", "company", "text", True, False),
    "company.registration_no": ("registration_no", "州注册号", "company", "text", True, False),
    "company.filing_date": ("filing_date", "注册日期", "company", "date", True, False),
    "company.entity_type": ("entity_type", "公司类型", "company", "text", False, False),
    "company.ein_notice_date": ("ein_notice_date", "EIN 通知日期", "company", "date", False, False),
    "company.ein_name_control": ("ein_name_control", "EIN 名称控制码", "company", "text", False, False),
    "company.principal_address": ("principal_address", "主要办公地址", "company", "text", False, False),
    "company.mailing_address": ("mailing_address", "通讯地址", "company", "text", False, False),
    "company.registered_agent_name": ("registered_agent_name", "注册代理人", "company", "text", False, False),
    "company.registered_agent_address": ("registered_agent_address", "注册代理地址", "company", "text", False, False),
    "company.organizer": ("organizer", "组织人", "company", "text", False, False),
    "company.responsible_party": ("responsible_party", "税务责任人", "company", "text", False, False),
    "company.management": ("management", "管理方式", "company", "text", False, False),
    "company.management_structure": ("management_structure", "管理结构（注册文件）", "company", "text", False, False),
    "person.dob": ("dob", "出生日期", "person", "date", True, True),
    "person.id_number": ("id_number", "证件号码", "person", "text", True, True),
    "person.address": ("person_address", "个人住址", "person", "text", True, True),
    "person.id_state": ("id_state", "证件签发州", "person", "text", False, False),
    "person.id_class": ("id_class", "证件类别", "person", "text", False, False),
    "person.last_name": ("last", "姓", "person", "text", False, True),
    "person.first_name": ("first", "名", "person", "text", False, True),
    "person.middle_name": ("middle", "中间名", "person", "text", False, True),
    "person.sex": ("sex", "性别", "person", "text", False, True),
    "person.height": ("height", "身高", "person", "text", False, True),
    "person.weight": ("weight", "体重", "person", "text", False, True),
    "person.eyes": ("eyes", "眼睛颜色", "person", "text", False, True),
    "contact.email": ("email", "联系邮箱", "contact", "text", True, False),
    "contact.phone": ("phone", "联系电话", "contact", "text", True, False),
}
REGISTRY = {"articles", "registration", "statement", "application_notice"}
DATE = re.compile(r"(?:" + demo.DATE_TOKEN + r"|[A-Z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{8})", re.I)
FILING_DATE = (r"FILE DATE|DATE ?FILED|FILED DATE|DATE OF INITIAL FILING WITH DOS|"
               r"DATE OF (?:FORMATION|INCORPORATION|REGISTRATION)")
FILE_NO = r"FILE (?:NO\.?|NUMBER|#)"
DOB = r"DATE ?OF ?BIRTH|DOB|DBB|BIRTH DATE|出生日期"
DRIVER_NO = r"(?:DRIVER LICEN[CS]E|LICEN[CS]E|DL|LIC|ID)\s*(?:NO\.?|NUMBER|#)|DAQ|4D|DL"
PASSPORT_NO = (r"(?:P?AS{1,2}P[O0]RT|PASSEP[O0]RT|PASAP[O0]RTE) ?(?:NO\.?|NUMBER|#)|"
               r"DOCUMENT NUMBER")
EMAIL = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.I)
PHONE = re.compile(r"(?:\+?1[\s.\-]?)?(?:\(\d{3}\)|\d{3})[\s.\-]?\d{3}[\s.\-]?\d{4}")
ABSENT = re.compile(r"^(?:N\s*/?\s*A|NONE|无)[ .]?$", re.I)
CONTACT = {
    "email": r"(?:CONTACT )?(?:E-?MAIL(?: ADDRESS)?|邮箱账户|邮箱|电子邮件)",
    "phone": r"(?:CONTACT )?(?:PHONE(?: NUMBER)?|TEL(?:EPHONE)?|MOBILE(?: PHONE)?|CELL(?: PHONE)?|联系(?:电话|方式)|手机|电话)",
}
ADDRESS = {
    "principal_address": (r"PRINCIPAL (?:OFFICE|STREET|BUSINESS) ADDRESS|PRINCIPAL (?:ADDRESS|OFFICE)|"
                          r"INITIAL STREET ADDRESS(?: OF (?:THE )?(?:CORPORATION|LLC|PRINCIPAL OFFICE))?|BUSINESS ADDRESS"),
    "mailing_address": r"(?:INITIAL )?MAILING ADDRESS(?: OF (?:THE )?(?:CORPORATION|LLC))?",
    "registered_agent_address": (r"SERVICE OF PROCESS ADDRESS|(?:REGISTERED |STATUTORY )?AGENT ADDRESS|"
                                 r"REGISTERED OFFICE ADDRESS"),
}
ADDRESS_SLOT = re.compile(r"^(?:\d+[.)]\s*)?(?:" + "|".join(
    f"(?P<{key}>{label})" for key, label in ADDRESS.items()) + r")(?=\s|[.:]|$)", re.I)
ADDRESS_STREET = r"(?:\d{1,7}[A-Z]?\s+[A-Z0-9][A-Z0-9# .,'’\-]{2,75}|P\.?O\.?\s+BOX\s+\d{1,12})"
ADDRESS_CITY = r"[A-Z][A-Z .'-]{1,55}(?:,\s*|\s+)[A-Z]{2}\s+\d{5}(?:-\d{4})?"
ADDRESS_UNIT = r"(?:SUITE|STE|APT|UNIT|BLDG|FL|RM|#)[ .]*[A-Z0-9\-]{1,8}(?:\s*#\s*[A-Z0-9\-]{1,8})?"
FULL_ADDRESS = re.compile(rf"({ADDRESS_STREET}),?\s+({ADDRESS_CITY})")
CONTROL_SENTENCE = re.compile(r"^(?:[. ]*)?(?:THE |YOUR )?NAME CONTROL(?: CODE)?"
                              r"(?: ASSOCIATED WITH (?:THIS|YOUR) EIN)? IS\b\s*([A-Z0-9&-]{4})?\.?$")
# 公司角色栏（旧版 company.py / ein.py）：注册代理人与组织人取自章程或登记正文的角色栏，
# 税务责任人与管理方式取自税号信收件人栏。签名行本身不是值：组织人取签名线上方的打印名。
AGENT_LINE = re.compile(r"^(?:REGISTERED |STATUTORY )?AGENT (?:NAME|OF RECORD|FOR SERVICE OF PROCESS)"
                        r"\s*[:.]?\s*(.+)$", re.I)
AGENT_HEADING = re.compile(r"REGISTERED AGENT|STATUTORY AGENT|AGENT FOR SERVICE(?: OF PROCESS)?|"
                            r"AGENT OF RECORD|^AGENT NAME$", re.I)
ORGANIZER_LINE = re.compile(r"^ORGANIZERS? (?:NAME|NAMES)?\s*[:.]?\s*(.*)$", re.I)
ORGANIZER_SIGNATURE = re.compile(r"ORGANIZER(?:\s+S)?\s*SIGNATURE", re.I)
EACH_ORGANIZER = re.compile(r"EACH ORGANIZER", re.I)
SOLE_MEMBER = re.compile(r"\bSOLE\s+(?:MBR|MEMBER)\b", re.I)
MEMBER_TRAILER = re.compile(r"\s+(?:MBR|MEMBER)\s*$", re.I)
MANAGED_BY = re.compile(r"(?:MANAGED|GOVERNED)\s+BY\s+(?:ONE\s+MANAGER|ONE\s+MEMBER|"
                        r"MANAGER[- ]MANAGED|MEMBER[- ]MANAGED|MANAGERS?|MEMBERS?)\b[^\n]{0,40}", re.I)
NAME_COMMA = re.compile(r"[A-Z][A-Z.'’\-]+,\s*[A-Z][A-Z .'’\-]+")
REASONS = {
    "extracted": "以正文标签、可定位区域与材料归属为依据",
    "unreadable": "未读出可用于此字段的原件正文",
    "unextracted": "已读正文，未找到符合规则的可定位字段值",
    "ownership_review": "有候选证据，材料归属尚未通过，请对照原件",
    "conflict": "有多个不一致的候选值，请对照原件",
    "low_confidence": "候选分低于字段阈值，请打开原件复核",
    "multiple_candidates": "多个候选竞争且差距不足，请打开原件复核",
    "subject_mismatch": "候选与公司主体或人员归属不一致，请打开原件复核",
    "not_present": "材料明确声明没有该值",
}


def normal_value(key, raw):
    """只接受标签槽位中完整且合法的值；不猜测 OCR 字符。"""
    value = raw.strip(" :#;|")
    if key == "ein_name_control" and re.fullmatch(r"[A-Z0-9&-]{4}", value) and re.search(r"[A-Z]", value):
        return value
    if key == "ein_notice_date":
        for fmt in ("%B %d, %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                continue
    if key in ("filing_date", "ein_notice_date", "dob") and DATE.fullmatch(value):
        if len(value) == 8 and value.isdigit():
            value = f"{value[:2]}/{value[2:4]}/{value[4:]}"
        found = demo.normalize_date_field((value, []))
        return found[0] if found else None
    if key == "registration_no":
        return subject.clean_value("registration", rules.body(value))
    if key == "id_number":
        upper = value.upper()
        if re.fullmatch(r"[A-Z0-9][A-Z0-9\-]{5,17}", upper) and sum(c.isdigit() for c in upper) >= 5:
            return upper
    if key == "email" and EMAIL.fullmatch(value):
        return value.lower()
    if key == "phone" and PHONE.fullmatch(value):
        digits = re.sub(r"\D", "", value)[-10:]
        return digits if digits[0] not in "01" else None
    return None


def labeled(rows, labels):
    """抽取同行或紧邻的同页值。表格标签与值仍各自保存坐标。"""
    slots = re.compile(r"(?:" + "|".join(f"(?P<{key}>{label})" for key, label in labels.items()) + r")(?=[ :.#A-Z0-9]|$)", re.I)
    indexed = [(row, rules.body(row.text)) for row in rows]
    for index, (row, text) in enumerate(indexed):
        hit = slots.match(text)
        if not hit:
            continue
        key = hit.lastgroup
        tail = text[hit.end():].strip(" :#.|")
        value = normal_value(key, tail)
        if value:
            yield key, value, [row]
        elif not tail and (nearby := subject.adjacent_value(indexed, index, key, clean=normal_value, labels=slots)):
            yield key, nearby[0], [row, nearby[1]]


def role_name(value):
    """角色栏只收人名（含姓在前写法）或带法律后缀的机构名。

    地址行、标签行、其他角色词和标题栏一律不接受；介词开头的短语
    （如“OF PROCESS”）是标题残留而不是人名，同样拒绝。
    """
    text = re.sub(r"\s+", " ", value.strip(" :#.,|"))
    if not text or ADDRESS_SLOT.match(text) or subject.LABEL.search(text):
        return None
    if text.split()[0] in {"OF", "FOR", "THE", "TO", "IN", "AT", "AND", "ON", "BY"}:
        return None
    if re.search(subject.ROLE_WORD, text) or re.search(subject.LETTERHEAD, text):
        return None
    if re.fullmatch(NAME_COMMA, text):
        return text
    if subject.PERSON.fullmatch(text) and len(text) >= 4:
        return text
    if subject.CORPORATE_END.search(text) and len(text) >= 8:
        return text
    return None


def role_names_after(indexed, index, *, limit=8):
    """从角色标题行向后找第一个可用角色名；遇到新栏目或编号项即停。

    老版按 700 字符正文块扫描；行式改为同页向后有限行，避免把下一个
    栏目的人员行接错。地址行不匹配角色名但继续向后找，兼容先地址后名字的版式。
    """
    start_row = indexed[index][0]
    for offset in range(1, limit + 1):
        if index + offset >= len(indexed):
            return None
        row, text = indexed[index + offset]
        if row.page != start_row.page:
            return None
        if subject.LABEL.search(text) or re.match(r"^\d{1,2}[.)]\s", text):
            return None
        if value := role_name(text):
            return value, [start_row, row]
    return None


def agent_names(rows):
    """注册代理人：角色栏标题后的第一个机构名或人名。

    标题行自身可能带值（如 "REGISTERED AGENT: NORA BROOKS"），否则取后续行。
    代理人也可以是公司（如 XX REGISTERED AGENT INC.），法律后缀即证据。
    地址标签行（如 REGISTERED AGENT ADDRESS）不算标题，避免向后扫到无关人名。
    与旧版一致，每份文档只取第一个命中的角色名；跨文档不一致由状态汇总处理。
    """
    indexed = [(row, subject.layout_text(row.text)) for row in rows]
    for index, (row, text) in enumerate(indexed):
        if ADDRESS_SLOT.match(text):
            continue
        if match := AGENT_LINE.match(text):
            if value := role_name(match.group(1)):
                yield value, [row]
                return
            continue
        if AGENT_HEADING.search(text):
            # 标题行自身也可能带值（如 "REGISTERED AGENT: JOHN SMITH"）。
            tail = AGENT_HEADING.sub("", text).strip(" :#.")
            if tail and len(tail) >= 4 and (value := role_name(tail)):
                yield value, [row]
                return
            if found := role_names_after(indexed, index):
                yield found
                return


def signature_name(value):
    """签名线上方的打印名：至少两词的人名或姓在前写法。

    标签行带冒号或栏位词，单列“ORGANIZER”不是名字；而含角色词的姓氏
    （如 AVERY ORGANIZER）仍是合法打印名，故这里不套用角色词排除。
    """
    text = re.sub(r"\s+", " ", value.strip(" :#.,|"))
    if not text or ":" in text or subject.LABEL.search(text) or re.search(subject.LETTERHEAD, text):
        return None
    if (subject.PERSON.fullmatch(text) and len(text.split()) >= 2) or re.fullmatch(NAME_COMMA, text):
        return text
    return None


def organizers(rows):
    """组织人：取签名线上方的打印名、组织人栏值或 Each Organizer 块。

    旧版三种版式均保留：California LLC-1 的 Organizer Signature 上方打印名、
    每位组织人块的姓在前人名，以及带标签的组织人栏。
    """
    indexed = [(row, subject.layout_text(row.text)) for row in rows]
    for index, (row, text) in enumerate(indexed):
        if ORGANIZER_SIGNATURE.search(text):
            for back in range(index - 1, max(-1, index - 7), -1):
                if value := signature_name(indexed[back][1]):
                    yield value, [indexed[back][0]]
                    return
            continue
        if EACH_ORGANIZER.search(text):
            if found := role_names_after(indexed, index):
                yield found
                return
            continue
        if match := ORGANIZER_LINE.match(text):
            tail = match.group(1).strip()
            if value := role_name(tail):
                yield value, [row]
                return
            if not tail:
                offset = index + 1
                if offset < len(indexed) and (value := role_name(indexed[offset][1])):
                    yield value, [row, indexed[offset][0]]
                    return


def management_structures(rows):
    """管理结构：章程正文的 managed/governed by 语句，归并为旧版固定标签。"""
    for row in rows:
        if match := MANAGED_BY.search(subject.layout_text(row.text)):
            raw = re.sub(r"\s+", " ", match.group(0)).strip(" .")
            for phrase, label in (("ONE MANAGER", "One Manager"), ("ONE MEMBER", "One Member"),
                                   ("MANAGER-MANAGED", "Manager-managed"), ("MANAGER MANAGED", "Manager-managed"),
                                   ("MEMBER-MANAGED", "Member-managed"), ("MEMBER MANAGED", "Member-managed")):
                if phrase in raw:
                    yield label, [row]
                    return
            else:
                yield raw[:60], [row]
                return


def responsible_parties(rows):
    """税务责任人：税号信收件人栏的 SOLE MBR/MEMBER 行或百分比行。

    旧版 ein.py 规则：去掉角色后缀后必须仍是可定位的人名或机构名。
    收件人若直接是法定主体，由调用方按主体同名规则转人工复核。
    """
    for row in rows:
        text = subject.layout_text(row.text).strip()
        # IRS CP575 percentage lines often omit SOLE but retain the MBR/MEMBER
        # role marker (for example "% ANGELA MANKE MBR"). Remove the role
        # marker before treating the remaining text as a person name.
        if not (text.startswith("%") or SOLE_MEMBER.search(text)):
            continue
        text = text.lstrip("% ").strip()
        text = SOLE_MEMBER.sub("", text).strip()
        text = MEMBER_TRAILER.sub("", text).strip()
        if value := role_name(text):
            yield value, [row]
            return


def managements(rows):
    """管理方式：税号信出现唯一成员标记时沿用旧版 Single Member 标签。"""
    for row in rows:
        if SOLE_MEMBER.search(subject.layout_text(row.text)):
            yield "Single Member", [row]
            return


def registry_fields(rows, kind, filing):
    certified = subject.filing_certification(rows) if kind == "registration" else {}
    for field_key in ("registration", "filing_date"):
        if field_key in certified:
            yield ("registration_no" if field_key == "registration" else "filing_date"), *certified[field_key]
    slots = subject.find_slots(rows)
    for value, refs in slots["registration"]:
        yield "registration_no", value, refs
    missouri = subject.missouri_formation(rows) if kind == "articles" and filing.get("state") == "MO" else {}
    if "registration" in missouri:
        yield "registration_no", *missouri["registration"]
    # 部分州登记回执使用机关自己的编号/生效日期句式（Alaska 实测 Entity #、effective）。
    for row in rows:
        text = rules.body(row.text).strip()
        if match := re.fullmatch(r"ALASKA ENTITY\s*#?\s*([0-9]{5,})", text):
            yield "registration_no", match[1], [row]
        if match := re.search(r"(?:DATE FILED|FILED|EFFECTIVE)\s*:?\s*("
                              r"[A-Z]{3,9}\s+\d{1,2},?\s+\d{4}|" + demo.DATE_TOKEN + r")", text):
            if value := normal_value("filing_date", match[1]):
                yield "filing_date", value, [row]
    for value, refs in rules.state_sources(rows, kind).items():
        yield "state", value, refs
    for value, refs in slots["jurisdiction"]:
        yield "state", value, refs
    yield from role_addresses(rows)
    yield from (("registered_agent_address", value, refs) for value, refs in service_process_address(rows))
    yield from (("principal_address", value, refs, {"source": 72, "same_slot": True, "anchor": False})
                for value, refs in filer_address(rows))
    yield from (("email", "", refs, {"not_present": True}) for _, refs in explicit_absent(rows))
    # 角色栏仅限章程、登记回执和信息声明的正文；拆分申请通知没有角色栏。
    if kind in {"articles", "registration", "statement"}:
        if "registered_agent_name" in missouri:
            yield "registered_agent_name", *missouri["registered_agent_name"]
        else:
            yield from (("registered_agent_name", *item) for item in agent_names(rows))
        yield from (("organizer", *item) for item in organizers(rows))
        yield from (("management_structure", *item) for item in management_structures(rows))
    if kind not in {"articles", "registration"}:
        return
    # 加州章程的机关盖章栏可用 File No。申请号、信息声明的当次提交号和签字日期不等于注册号或注册日。
    stamp = filing.get("state") == "CA" and demo.literal(r"^-?\s*FILED\s*-?$", rows)
    first_page = [row for row in rows if row.page == 1]
    for key, value, refs in labeled(first_page, {"filing_date": FILING_DATE, "registration_no": FILE_NO}):
        if key == "filing_date" or (stamp and re.fullmatch(r"[A-Z]{1,3}\d{8,12}", value)):
            yield key, value, refs


def role_addresses(rows):
    """地址必须有明确的角色标签，且门牌及邮编在同一地址栏内。"""
    indexed = [(row, subject.layout_text(row.text)) for row in rows]
    for index, (label, text) in enumerate(indexed):
        slot = ADDRESS_SLOT.match(text)
        if not slot:
            continue
        key = slot.lastgroup
        address = text[slot.end():].strip(" :.")
        refs = [label]
        current = index
        if not address:
            nearby = subject.adjacent_value(
                indexed, index, key, labels=ADDRESS_SLOT,
                clean=lambda _, value: value if FULL_ADDRESS.fullmatch(value) or re.fullmatch(ADDRESS_STREET, value) else None,
            )
            if nearby:
                address, row = nearby
                current = rows.index(row)
                refs.append(row)
        if full := FULL_ADDRESS.fullmatch(address):
            street, city = full.groups()
        elif re.fullmatch(ADDRESS_STREET, address):
            street = address
            next_row = subject.next_company_line(indexed, current)
            if not next_row:
                continue
            current, row, city = next_row
            refs.append(row)
            if re.fullmatch(ADDRESS_UNIT, city):
                street += ", " + city
                next_row = subject.next_company_line(indexed, current)
                if not next_row:
                    continue
                _, row, city = next_row
                refs.append(row)
        else:
            continue
        if (re.fullmatch(ADDRESS_CITY, city) and not ADDRESS_SLOT.match(city) and not subject.LABEL.search(city)
                and (key == "mailing_address" or street[0].isdigit())):
            yield key, f"{street.rstrip(' ,')}, {city}", refs


def _normalized_address(street, city):
    street = street.strip(" ,")
    city = re.sub(r",?\s*USA\s*$", "", city.strip(), flags=re.I)
    city = re.sub(r"\b([A-Z]{2}),\s*(\d{5})", r"\1 \2", city)
    if re.fullmatch(ADDRESS_STREET, street) and re.fullmatch(ADDRESS_CITY, city):
        return f"{street}, {city}"
    return None


def _following_same_column(indexed, index, limit=6):
    """按原坐标向下取有限同列行；TXT 行号版式按紧邻行处理。"""
    anchor = indexed[index][0]
    if isinstance(anchor.location, int):
        for offset in range(1, limit + 1):
            if index + offset >= len(indexed):
                return
            row, text = indexed[index + offset]
            if row.page == anchor.page and isinstance(row.location, int):
                yield index + offset, row, text
        return
    options = []
    for candidate_index in range(index + 1, min(len(indexed), index + limit + 1)):
        row, text = indexed[candidate_index]
        if row.page != anchor.page or not isinstance(row.location, tuple):
            continue
        if (abs(row.location[0] - anchor.location[0]) > .025
                or row.location[1] < anchor.location[3] - .004):
            continue
        options.append((row.location[1], candidate_index, row, text))
    for _, candidate_index, row, text in sorted(options):
        yield candidate_index, row, text


def _following_value_rows(indexed, index, limit=6):
    """标签在左、值在右的表格栏位；以首个值行建立后续同列基准。"""
    label = indexed[index][0]
    if isinstance(label.location, int):
        yield from _following_same_column(indexed, index, limit)
        return
    value_left = None
    for candidate_index in range(index + 1, min(len(indexed), index + limit + 1)):
        row, text = indexed[candidate_index]
        if row.page != label.page or not isinstance(row.location, tuple):
            continue
        right_column = row.location[0] >= label.location[2] - .01
        below = row.location[1] >= label.location[3] - .004
        if not below and not right_column:
            continue
        if value_left is None:
            if not (right_column or below):
                continue
            value_left = row.location[0]
        elif abs(row.location[0] - value_left) > .025:
            continue
        yield candidate_index, row, text


def _address_after_label(rows, label, *, skip_subject=False, start_at=None):
    indexed = [(row, subject.layout_text(row.text)) for row in rows]
    for index, (label_row, text) in enumerate(indexed):
        if start_at is not None and label_row.location[1] < start_at:
            continue
        if not label.fullmatch(text):
            continue
        street = city = None
        refs = [label_row]
        for candidate_index, row, value in _following_value_rows(indexed, index):
            value = value.strip()
            if not value:
                continue
            full = FULL_ADDRESS.fullmatch(value)
            if full:
                normalized = _normalized_address(*full.groups())
                if normalized:
                    yield normalized, [*refs, row]
                break
            if street is None:
                if skip_subject and (subject.CORPORATE_END.search(value) or subject.LABEL.search(value)):
                    continue
                if re.fullmatch(ADDRESS_STREET, value.rstrip(" ,")):
                    street, street_row = value, row
                    refs.append(row)
                continue
            normalized = _normalized_address(street, value)
            if normalized:
                refs.append(row)
                yield normalized, refs
            break


def service_process_address(rows):
    """NY Filing Receipt 的送达地址栏；中间公司名跳过，只收同列街址和城市州邮编。"""
    yield from _address_after_label(rows, re.compile(r"SERVICE OF PROCESS ADDRESS\s*[:.]?\s*", re.I),
                                    skip_subject=True)


def cp575_mailing_address(rows):
    """CP575G 顶部纳税主体地址块；只认首版上半部且成对可定位的 street/city。"""
    top = [row for row in rows if row.page == 1 and
           (isinstance(row.location, int) or
            (row.location[0] <= .55 and .17 <= row.location[1] <= .32))]
    indexed = [(row, subject.layout_text(row.text)) for row in top]
    for index, (row, text) in enumerate(indexed):
        street = text.strip(" ,")
        if not re.fullmatch(ADDRESS_STREET, street):
            continue
        for _, city_row, city in _following_same_column(indexed, index, limit=3):
            if normalized := _normalized_address(street, city):
                yield normalized, [row, city_row]
            break


def filer_address(rows):
    """FILER 地址仅作 principal 的弱候选，不冒充主要办公地址。"""
    yield from _address_after_label(rows, re.compile(r"FILER\s*[:.]?\s*", re.I), skip_subject=True)


def property_phone(rows):
    """房产资料固定三行：姓名、北美电话、月租金额。"""
    for index in range(1, len(rows) - 1):
        first, phone, rent = rows[index - 1:index + 2]
        if first.page != phone.page or phone.page != rent.page:
            continue
        value = normal_value("phone", phone.text.strip())
        if not value or not re.search(r"\$\s*[\d,]+(?:\.\d{2})?\s*/?\s*MO", rent.text, re.I):
            continue
        yield "phone", value, [phone]


def explicit_absent(rows):
    """读取带明确字段标签的 N/A、NONE 或无，保留标签和声明行坐标。"""
    indexed = [(row, subject.layout_text(row.text)) for row in rows]
    for index, (label, text) in enumerate(indexed):
        key = "email" if re.match(r"(?:CONTACT )?EMAIL ADDRESS\s*[:.]?\s*$", text, re.I) else None
        if not key:
            continue
        tail = re.sub(r"^(?:CONTACT )?EMAIL ADDRESS\s*[:.]?", "", text, flags=re.I).strip()
        if ABSENT.fullmatch(tail):
            yield key, [label]
            continue
        for _, value_row, value in _following_value_rows(indexed, index, limit=2):
            if ABSENT.fullmatch(value.strip()):
                yield key, [label, value_row]
            break


def entity_type(name):
    """法律后缀本身是类型证据。未知后缀维持空值。"""
    for pattern, value in ((r"L\.?L\.?C", "LLC"), (r"L\.?L\.?P", "LLP"),
                           (r"INC(?:ORPORATED)?|CORP(?:ORATION)?", "Corporation")):
        if re.search(r"\b(?:" + pattern + r")\.?$", name, re.I):
            return value
    return None


def notice_fields(rows):
    # 税号信收件人栏：税务责任人与唯一成员标记。收件人若直接是法定主体，
    # 在 extract 中按主体同名规则转人工复核，不在此处判断。
    for party in responsible_parties(rows):
        yield "responsible_party", *party
    for value in managements(rows):
        yield "management", *value, {"source": 80, "same_slot": True}
    yield from (("mailing_address", value, refs) for value, refs in cp575_mailing_address(rows))
    yield from (("email", "", refs, {"not_present": True}) for _, refs in explicit_absent(rows))
    first_page = [row for row in rows if row.page == 1]
    labeled_values = list(labeled(first_page, {
        "ein_notice_date": r"(?:DATE OF (?:THIS|THE) NOTICE|NOTICE DATE)",
        "ein_name_control": r"(?:EIN )?NAME CONTROL(?: CODE)?",
    }))
    yield from labeled_values
    if not any(key == "ein_notice_date" for key, _, _ in labeled_values):
        # IRS 数字版通知的日期位于右上页眉列，和正文引用的日期分开。
        headers = [row for row in first_page if isinstance(row.location, tuple)
                   and row.location[0] >= .65 and row.location[1] <= .15
                   and re.fullmatch(r"IRS NOTICE [A-Z0-9 -]{3,20}", rules.body(row.text))]
        for header in headers:
            for row in first_page:
                if (isinstance(row.location, tuple) and abs(row.location[0] - header.location[0]) <= .06
                        and header.location[3] <= row.location[1] <= .32
                        and (value := normal_value("ein_notice_date", rules.body(row.text)))):
                    yield "ein_notice_date", value, [row]
    indexed = [(row, rules.body(row.text)) for row in rows]
    for i, (row, text) in enumerate(indexed):
        if control := CONTROL_SENTENCE.fullmatch(text):
            if control[1]:
                if value := normal_value("ein_name_control", control[1]):
                    yield "ein_name_control", value, [row]
            elif nearby := subject.adjacent_value(indexed, i, "ein_name_control", clean=normal_value):
                yield "ein_name_control", nearby[0], [row, nearby[1]]


def passport_mrz(rows, today):
    """沿用旧 TD3 位置和校验位；对常见 OCR 字符混淆做校验位保护的修复。"""
    digit_fix = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1",
                 "Z": "2", "S": "5", "B": "8", "G": "6", "T": "7"}
    letter_fix = {"0": "O", "1": "I", "2": "Z", "5": "S", "6": "G", "8": "B", "7": "T"}

    def checksum(value):
        total = sum((ord(c) - 55 if c.isalpha() else 0 if c == "<" else int(c)) * (7, 3, 1)[i % 3]
                    for i, c in enumerate(value))
        return str(total % 10)

    def normalize_line2(text):
        token = re.sub(r"\s+", "", rules.body(text)).upper()
        # 护照第二行末尾常为填充符；OCR 少读一个末尾 < 时只补齐固定尾位。
        if len(token) == 43:
            token += "<"
        if len(token) != 44:
            return None
        chars = list(token)
        for position in (9, *range(13, 20), *range(21, 28), 42, 43):
            chars[position] = digit_fix.get(chars[position], chars[position])
        for position in range(10, 13):
            chars[position] = letter_fix.get(chars[position], chars[position])
        token = "".join(chars)
        return token if re.fullmatch(
            r"[A-Z0-9<]{10}[A-Z]{3}\d{7}[MFX<0-9]\d{7}[A-Z0-9<]{16}", token) else None

    passports = set()
    normalized_rows = []
    for row in rows:
        token = re.sub(r"\s+", "", rules.body(row.text)).upper()
        # 行一被 OCR 截断时（实测 44 字符仅读到 32），行二完整且各项校验位自证
        # 也足以确认机读区；出生日期、到期日与号码各自独立校验。
        line2 = normalize_line2(row.text)
        if re.fullmatch(r"P<[A-Z]{3}[A-Z<]{39}", token) or line2:
            passports.add(row.page)
        if line2:
            normalized_rows.append((row, line2))
    str_fixes = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1",
                               "Z": "2", "S": "5", "B": "8", "G": "6", "T": "7"})
    for row, token in normalized_rows:
        if row.page not in passports:
            continue
        # 证件号中的字母与数字可能混淆；只接受校验位验证通过的修复候选。
        raw_number = token[:9]
        number = next((candidate for candidate in (raw_number, raw_number.translate(str_fixes))
                       if checksum(candidate) == token[9]), None)
        dob = token[13:19]
        if number and (value := normal_value("id_number", number.rstrip("<"))):
            yield "id_number", value, [row]
        if checksum(dob) == token[19]:
            year = today.year // 100 * 100 + int(dob[:2])
            if year > today.year:
                year -= 100
            try:
                parsed = date(year, int(dob[2:4]), int(dob[4:6]))
            except ValueError:
                pass
            else:
                yield "dob", parsed.isoformat(), [row]
        # 到期日同样有独立校验位：通过后作为到期日的机读区交叉证据。
        expiry = token[21:27]
        if checksum(expiry) == token[27]:
            year = today.year // 100 * 100 + int(expiry[:2])
            if year < today.year - 90:
                year += 100
            try:
                parsed = date(year, int(expiry[2:4]), int(expiry[4:6]))
            except ValueError:
                pass
            else:
                yield "expiry", parsed.isoformat(), [row]


def contacts(rows):
    # 旧版允许纯联系文本的无标签邮箱和北美电话。整行须为单一值，避免取传真、文件号或代理人的号码。
    explicit = list(labeled(rows, CONTACT))
    yield from explicit
    # 裸号码仅用于独立联系人记载。已标明角色时，以明确的本人或联系人标签为准。
    named = {key for key, _, _ in explicit}
    if any(re.match(r"^(?:FAX|COMPANY PHONE|AGENT PHONE|WITNESS PHONE|传真|公司电话|代理电话|见证人电话)\b",
                    rules.body(row.text)) for row in rows):
        named.add("phone")
    for row in rows:
        for key in CONTACT.keys() - named:
            if value := normal_value(key, row.text):
                yield key, value, [row]


def extract(materials, rows_by_id, classification, identities, today, *, owner_ids=None):
    """返回每个核心字段的已接受、待复核候选与角色复核原因，均含原件位置。"""
    filings, notices = {}, {}
    subjects = set()
    missouri = any(route.get("rule") == "company_mo" for _, _, route in classification.values())

    def company_key(value):
        return subject.company_key(value, missouri=missouri)

    # 角色混淆待复核：键为字段短名，值为展示给复核人员的具体原因。
    notes = {}
    for doc in materials:
        rows = rows_by_id.get(doc["id"], [])
        kind, original, route = classification.get(doc["id"], ("other", {}, {}))
        if doc["role"] != "primary" or kind not in REGISTRY | {"ein_notice"}:
            continue
        analysis = subject.subject_analysis(rows, kind)
        fields, hard = analysis["fields"], analysis["hard"]
        company_conflict = "multiple_companies" in hard
        # 单文件名称歧义只影响该文件；只有无名称冲突的文件才参与整档主主体投票。
        name = fields.get("company", ("",))[0]
        if not name and not company_conflict:
            name = original.get("company", ("",))[0]
        if name and not fields.get("company"):
            fields["company"] = (name, original["company"][1])
        if name:
            subjects.add(company_key(name))
        if kind in REGISTRY:
            items = list(registry_fields(rows, kind, route))
            if name and (value := entity_type(name)):
                items.append(("entity_type", value, fields["company"][1]))
            filings[doc["id"]] = (route, company_key(name), hard, items)
        elif kind == "ein_notice":
            items = list(notice_fields(rows))
            if name and (value := entity_type(name)):
                items.append(("entity_type", value, fields["company"][1],
                              {"subject_block": company_name.has_legal_suffix(name)}))
            notices[doc["id"]] = (company_key(name), hard, "ein" in fields, items)

    filing_votes = [name for _, name, hard, _ in filings.values()
                    if name and "multiple_companies" not in hard]
    ein_votes = [name for name, hard, has_ein, _ in notices.values()
                 if name and has_ein and "multiple_companies" not in hard]
    filing_names, ein_names = set(filing_votes), set(ein_votes)
    primary = subject.primary_subject(filing_votes, ein_votes)
    # 没有可裁决主锚点且不同文件确实给出不同名称时，才升级为整档冲突。
    # 某一份文件内部有两个名称不会再把其他一致文件的候选一起硬拒绝。
    ambiguous_subject = primary is None and len(filing_names | ein_names) > 1
    # 公司州别、编号、注册日来自同一登记主体。无关联联邦信不会替代州登记的主体证据。
    # 跨州统一主体锚点：同一文档唯一完整公司名 + 明确州 + 登记号或成立日期。
    anchors = {(name, route.get("state")) for route, name, hard, items in filings.values()
               if name == primary and route.get("state") and not hard
               and any(item[0] in {"registration_no", "filing_date"} for item in items)}
    # 同州同名也可能是两家。可定位登记号冲突时不自动写入这一组公司字段。
    numbers = {value for route, name, hard, items in filings.values()
               if not hard and (name, route.get("state")) in anchors
               for item in items if item[0] == "registration_no" for value in [item[1]]}
    # 只有同名同州的登记号互斥才构成主锚点冲突；异名原件的错误留在该原件。
    ambiguous_registry = len(numbers) > 1
    known_primary = owner_ids if owner_ids is not None else [doc["id"] for doc, _, _, _ in identities]
    generated = defaultdict(list)
    absent = defaultdict(list)
    for doc in materials:
        doc_id = doc["id"]
        if doc["role"] != "primary":
            continue
        rows = rows_by_id.get(doc_id, [])
        kind, original, route = classification.get(doc_id, ("other", {}, {}))
        if kind in rules.IDENTITY and owner_ids is not None and doc_id not in owner_ids:
            continue  # 正反面已锁定主面，另一面只作证据，不重复产出冲突值。
        if doc_id in filings:
            _, name, hard, items = filings[doc_id]
            owned = name == primary and len(anchors) == 1 and (name, route.get("state")) in anchors \
                and not hard and not ambiguous_registry
            items = [item for item in items if item[0] != "filing_date" or item[1] <= today.isoformat()]
            # 角色混淆：代理栏或组织人栏与公司主体同名时不采纳，留证据待复核。
            kept = []
            for item in items:
                field_key, value, refs = item[:3]
                if field_key in ("registered_agent_name", "organizer") and name and company_key(value) == name:
                    notes[field_key] = ("注册代理人栏与公司主体同名，请对照原件确认角色"
                                        if field_key == "registered_agent_name"
                                        else "组织人栏与公司主体同名，请对照原件确认角色")
                    kept.append((*item[:3], True))
                else:
                    kept.append(item)
            items = kept
        elif doc_id in notices:
            name, hard, has_ein, items = notices[doc_id]
            owned = bool(name and name == primary and has_ein and not (hard or ambiguous_subject or ambiguous_registry)
                         and (not filings or len(anchors) == 1 and any(anchor[0] == name for anchor in anchors)))
            items = [item for item in items if item[0] != "ein_notice_date" or item[1] <= today.isoformat()]
            # 税号信收件人若直接是法定主体，不是税务责任人，转人工复核。
            kept = []
            for item in items:
                field_key, value, refs = item[:3]
                if field_key == "responsible_party" and name and company_key(value) == name:
                    notes["responsible_party"] = "税号信收件人与公司主体同名，请对照原件确认税务责任人"
                    kept.append((*item[:3], True))
                else:
                    kept.append(item)
            items = kept
        elif kind in rules.IDENTITY:
            # aamva_layout：编号栏已确认标准版式（含非加州州）。分拣侧 rule 仍为 manual，
            # 但字段提取与归属和加州驾照同标准；仅加州号码格式过滤不适用于其他州。
            layout_verified = route["rule"] == "driver_ca" or route.get("reason") == "aamva_layout"
            legacy = legacy_identity.candidates(rows) if kind == "license" else []
            # 州证件允许正反面同为一张证件；标题缺失但有可定位持证人时仍视为本人材料。
            has_holder = "holder" in original or any(key == "holder" for key, _, _ in legacy)
            owned = doc_id in known_primary and has_holder \
                and (route["rule"] != "manual" or route.get("reason") in ("aamva_layout", "state_missing"))
            items = list(labeled(rows, {"dob": DOB, "id_number": PASSPORT_NO if kind == "passport" else DRIVER_NO}))
            # 无正面时湖面作为回退来源；原字段已有可定位行，仍交由同一阈值决策。
            items.extend((key, *original[key]) for key in ("holder", "issue", "expiry")
                         if key in original)
            if legacy:
                items.extend(legacy)
            if kind == "license" and layout_verified:
                from backend.app.services.sorting_identity import driver_details, front_fields
                items.extend((key, value, refs) for key, value, refs in front_fields(rows) if key in ("dob", "id_number"))
                items.extend(driver_details(rows, original))
                for key, value, refs in items:
                    if key == "holder" and "holder" not in original:
                        original["holder"] = (value, refs)
                owned |= has_holder or "holder" in original
                # DOB 标签被 OCR 误读成数字+B（实测阿肯色 DOB→00B 与日期粘连）：
                # 标签紧贴日期时按标签配对，不按日期出现顺序猜值。
                for row in rows:
                    if isinstance(row.location, int):
                        continue
                    match = re.search(r"[D0][O0]B\s*[:. ]*(\d{1,2}\s*/\s*\d{1,2}\s*/\s*\d{4})", rules.body(row.text))
                    if match and (value := normal_value("dob", match.group(1).replace(" ", ""))):
                        items.append(("dob", value, [row]))
                # 证件号兜底收紧：整页形似证件号的串只作复核线索，不自动填入。
                # 自动采纳须定位到号码栏——行内紧邻 DL 标签，或紧邻行就是 DL
                # 栏标签（实测北卡数字行与 4DDLN 标签行上下相邻）；并排除带
                # 文档识别码标签的行。
                if not any(key == "id_number" for key, _, _ in items):
                    for row in rows:
                        if isinstance(row.location, int):
                            continue
                        text = rules.body(row.text)
                        if re.search(r"(?<![A-Z])DD(?![A-Z])", text):
                            continue  # 文档识别码栏（含 5DD/18DD 栏号前缀），不作证件号。
                        tokens = re.findall(r"[A-Z]?\d{8,12}(?!\d)", text)
                        if len(tokens) != 1:
                            continue
                        # 同行 DL 标签：标签后紧跟号码（含栏号前缀，如 DLN+号码）。
                        same_line = re.search(r"DL\s*(?:N\s*)?(?:NO\.?|NUMBER|#)?\s*[:.]?\s*" + tokens[0], text)
                        # 相邻 DL 栏标签：号码行正上方或正下方同列是 DL 标签行。
                        adjacent = False
                        x1, y1, x2, y2 = row.location
                        for other in rows:
                            if other is row or other.page != row.page or not isinstance(other.location, tuple):
                                continue
                            ox1, oy1, _, oy2 = other.location
                            if abs(ox1 - x1) <= .06 and abs((oy1 + oy2) - (y1 + y2)) / 2 <= .03 \
                                    and re.fullmatch(r"(?:\d[A-Z]?\s*)?[:.]?\s*DL\s*(?:NO\.?|NUMBER|#)?\s*N?\s*[:.]?",
                                                     rules.body(other.text).strip(" .:")):
                                adjacent = True
                                break
                        if (same_line or adjacent) and (value := normal_value("id_number", tokens[0])):
                            items.append(("id_number", value, [row] + ([other] if adjacent else [])))
                        elif not same_line and not adjacent:
                            # 无法定位到号码栏：只作复核线索，不自动填入。
                            if (value := normal_value("id_number", tokens[0])):
                                items.append(("id_number", value, [row], False))
            if kind == "passport":
                # 正文到期日与机读区分别保留候选；同值合并，异值进入冲突。
                items.extend((key, *original[key]) for key in ("issue", "expiry") if key in original)
                items.extend(passport_mrz(rows, today))
            items = [item for item in items if item[0] != "dob" or
                     (date.fromisoformat(item[1]) < today and
                      ("issue" not in original or item[1] < original["issue"][0]))]
            if kind == "license" and route["rule"] == "driver_ca":
                items = [item for item in items if item[0] != "id_number" or
                         re.fullmatch(r"[A-Z]\d{7}|\d{8,9}", item[1])]
        elif kind == "contact_note":
            owned = len(subjects) <= 1 and not ambiguous_subject
            items = contacts(rows)
        elif kind == "property_info":
            owned = len(subjects) <= 1 and not ambiguous_subject
            items = [(*item, {"source": 80, "same_slot": True}) for item in property_phone(rows)]
        else:
            continue
        for item in items:
            key, value, refs = item[:3]
            meta = item[3] if len(item) > 3 and isinstance(item[3], dict) else {}
            if meta.get("not_present"):
                absent[key].append((doc, refs))
                continue
            role_hard = bool(item[3]) if len(item) > 3 and not isinstance(item[3], dict) else bool(meta.get("label_blur"))
            hard = None
            filing = filings.get(doc_id)
            notice = notices.get(doc_id)
            if role_hard:
                hard = "label_blur"
            if hard is None and filing and key != "state":
                filing_name, filing_hard = filing[1], filing[2]
                if "multiple_companies" in filing_hard:
                    hard = "document_subject_conflict"
                elif primary and filing_name != primary:
                    hard = "subject_mismatch"
                elif filing_hard:
                    hard = "subject_mismatch"
            if hard is None and notice:
                notice_name, notice_hard, _, _ = notice
                if "multiple_companies" in notice_hard:
                    hard = "document_subject_conflict"
                elif notice_hard or not notice_name or (primary and notice_name != primary):
                    hard = "subject_mismatch"
            # 注册州来自机关正文，即使公司名尚未裁决也可作为独立位置证据；
            # 登记号、日期和其他主体字段仍等待主体确认。只有真正的跨文件主体
            # 冲突或登记锚点互斥才让整档字段进入硬失败。
            if hard is None and ambiguous_subject and key not in {"company", "state"}:
                hard = "cross_document_subject_conflict"
            if hard is None and ambiguous_registry and key != "company":
                hard = "registry_conflict"
            if hard is None and kind in rules.IDENTITY and not owned:
                hard = "subject_mismatch"
            if hard is None and len(value) > 300:
                hard = "value_conflict"
            raw = confidence.candidate(
                doc, value, refs,
                source=meta.get("source", 78 if key in {
                    "height", "weight", "eyes", "id_class", "sex", "middle", "first", "last"} else 80),
                same_slot=bool(meta.get("same_slot")) or _same_slot(key, value, refs),
                anchor=bool(meta.get("anchor", True)) and owned, label_blur=bool(role_hard),
                subject_block=bool(meta.get("subject_block")),
                far=_far(refs), hard=hard,
            )
            raw["key"] = key
            generated[key].append(raw)
    accepted, blocked = defaultdict(list), defaultdict(list)
    for key, group in generated.items():
        confidence.add_independent_support(group)
        approved, held, note = confidence.decide(group)
        if note:
            notes.setdefault(key, note)
        for item in approved:
            accepted[key].append((item["doc"], item["value"], item["refs"], item["score"], item["reasons"]))
        for item in held:
            blocked[key].append((item["doc"], item["value"], item["refs"], item["score"], item["reasons"]))
    return accepted, blocked, notes, absent


def _far(refs):
    """坐标证据跨行过远时扣分；整数行距超过 3 行或纵向差超过 0.08。"""
    if len(refs) < 2:
        return False
    first, last = refs[0], refs[-1]
    if isinstance(first.location, int) and isinstance(last.location, int):
        return abs(last.location - first.location) > 3
    if isinstance(first.location, tuple) and isinstance(last.location, tuple):
        return abs(last.location[1] - first.location[1]) > .08
    return False


def _same_slot(key, value, refs):
    """值出现在首个标签行，或标签/值由两行近距离配对。"""
    if key == "state" and refs:
        return True
    if refs and value.upper() in rules.body(refs[0].text):
        return True
    if key in {"filing_date", "ein_notice_date", "dob", "issue", "expiry"} and refs:
        match = DATE.search(refs[0].text)
        found = demo.normalize_date_field((match[0], [])) if match else None
        if found and found[0] == value:
            return True
    return len(refs) >= 2 and not _far(refs)
