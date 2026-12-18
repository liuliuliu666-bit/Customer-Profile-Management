"""附件正文与标准文件名证据。正文优先，标准文件名只在没有更明确类别时兜底。"""
from collections import defaultdict
import re
from urllib.parse import unquote

from backend.app.services import demo, intake_rules as rules

ADDRESS_KINDS = {"search_capture", "property_info", "street_view", "address_check"}
STREET_TYPES = {
    "STREET": "ST", "AVENUE": "AVE", "BOULEVARD": "BLVD", "ROAD": "RD", "DRIVE": "DR",
    "COURT": "CT", "LANE": "LN", "PLACE": "PL", "WAY": "WAY", "CIRCLE": "CIR",
    "PARKWAY": "PKWY", "HIGHWAY": "HWY", "TERRACE": "TER", "TRAIL": "TRL",
}
STREET_TYPES |= {value: value for value in STREET_TYPES.values()}
DIRECTIONS = {"NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W"}
STREET = re.compile(r"\b(\d{1,6}[A-Z]?) +([A-Z0-9][A-Z0-9 .'\-]{0,65}?) +("
                    + "|".join(STREET_TYPES) + r")\b\.?(?: +(NW|NE|SW|SE|N|S|E|W)\b)?")
ZIP = re.compile(r"\b([A-Z]{2})[ ,]*(\d{5})(?:-\d{4})?\b")
PRINCIPAL = re.compile(r"\b(?:PRINCIPAL (?:OFFICE|ADDRESS)|(?:BUSINESS|PHYSICAL) ADDRESS)\b")
OTHER_SLOT = re.compile(r"^(?:INITIAL )?(?:MAILING|REGISTERED AGENT|AGENT|SERVICE OF PROCESS)\b")
LINKS = re.compile(r"\b(?:ZILLOW\.COM|REDFIN\.COM|REALTOR\.COM|HOMES\.COM)\b")
SSN = re.compile(r"\b(?:SOCIAL SECURITY(?: NUMBER)?|SSN)\b|社会保障号|社保号|(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
BACK = re.compile(
    r"\b(?:ENDORSEMENTS|RESTRICTIONS|ORGAN DONOR|AAMVA|CORRECTIVE LENSES|"
    r"DIRECTIVE TO PHYSICIAN|EMERGENCY CONTACT|ALLERGIC REACTION|MEDICAL INFORMATION)\b",
    re.I,
)
STREET_FILENAME = re.compile(
    r"(?:——|[-_ ])?(?:地址)?街景(?:截图)?\.[^.]+$|(?:——|[-_ ])?street[ _-]?view\.[^.]+$", re.I)
ADDRESS_CHECK_FILENAME = re.compile(
    r"(?:——|[-_ ])?(?:地址(?:核验|查验|查询|检查|查)|smarty|address[ _-]?check)(?:截图)?\.[^.]+$", re.I)
DUPLICATE_FILENAME = re.compile(
    r"(?:——|[-_ ])?(?:公司)?查重(?:截图)?\.[^.]+$|(?:——|[-_ ])?duplicate[ _-]?check\.[^.]+$", re.I)
PROPERTY_FILENAME = re.compile(
    r"(?:——|[-_ ])?(?:房产信息|房屋信息|property[ _-]?info)(?:截图)?\.[^.]+$", re.I)
REPORT_FILENAME = re.compile(
    r"——(?:法人)?信誉(?:报告)?\.[^.]+$|(?:——|[-_ ])?credit[ _-]?report\.[^.]+$", re.I)
REPORT_COLUMNS = re.compile(
    r"\b(?:CREDIT (?:SCORE|ACCOUNT|INQUIR|UTILIZATION)|ACCOUNT HISTORY|PUBLIC RECORD|"
    r"PAYMENT HISTORY|COLLECTION|MORTGAGE|STUDENT LOAN)\b", re.I)
DOCUMENT_TITLES = (
    ("residence_card", re.compile(
        r"\bUNITED\s+STATES\s+OF\s+AMERICA\b.*\bPERMANENT\s+RESIDENT\b", re.I | re.S)),
    ("meeting_minutes", re.compile(
        r"\b(?:INITIAL\s+)?(?:MINUTES|MEETING\s+OF\s+(?:THE\s+)?"
        r"(?:MEMBERS|SHAREHOLDERS|DIRECTORS)|WRITTEN\s+CONSENT|RESOLUTIONS?)\b", re.I)),
    ("stock_certificate", re.compile(
        r"\b(?:SHARE|STOCK)\s+CERTIFICATE\b|"
        r"\bINCORPORATED\s+UNDER\s+THE\s+LAWS\s+OF\s+THE\s+STATE\b.*"
        r"\b(?:SHARES|COMMON|PAR\s+VALUE)\b", re.I | re.S)),
    ("register_of_directors", re.compile(
        r"\bREGISTER\s+OF\s+(?:DIRECTORS?|MANAGERS?)\b", re.I)),
    ("register_of_shareholders", re.compile(
        r"\bREGISTER\s+OF\s+(?:SHAREHOLDERS?|MEMBERS?)\b|"
        r"\b(?:SHARES\s+(?:ACQUIRED|TRANSFERRED|HELD)|FULL\s+NAME)\b.*"
        r"\b(?:BALANCE|REMARKS)\b", re.I | re.S)),
    ("company_secretary_card", re.compile(
        r"\bCOMPANY\s+SECRETARY(?:\s+CARD)?\b|公司秘書卡|公司秘书卡", re.I)),
    ("certified_copy", re.compile(
        r"\bI\s+HEREBY\s+CERTIFY\s+THAT\s+THE\s+ANNEXED\s+COPY\b|"
        r"\bCERTIFIED\s+(?:TRUE\s+)?COPY\b", re.I)),
    ("certificate_of_incumbency", re.compile(r"\bCERTIFICATE\s+OF\s+INCUMBENCY\b", re.I)),
    ("power_of_attorney", re.compile(
        r"\b(?:POWER\s+OF\s+ATTORNEY|CBP\s+FORM\s+5291|CUSTOMS\s+POA)\b", re.I)),
    ("customs_bond_application", re.compile(
        r"\bCUSTOMS\s+BOND\s*[|]\s*CLIENT\s+APPLICATION\b|\bCLIENT\s+INTAKE\b", re.I)),
    ("annual_report", re.compile(r"\bANNUAL\s+REPORT\b", re.I)),
)
BYLAW_TITLE = re.compile(r"^(?:(?:AMENDED AND RESTATED|CORPORATE) )?BY[ -]?LAWS"
                         r"(?: (?:OF|FOR)\b.*)?[.:]?$")
FORMATION_TITLE = re.compile(r"^(?:ARTICLES OF (?:INCORPORATION|ORGANIZATION)|"
                             r"CERTIFICATE OF (?:FORMATION|INCORPORATION|ORGANIZATION))\b")
TAX_RETURN_TITLE = re.compile(r"^(?:U\.?S\.? )?(?:CORPORATION INCOME TAX RETURN|"
                              r"INCOME TAX RETURN FOR AN S CORPORATION|"
                              r"RETURN OF PARTNERSHIP INCOME|"
                              r"RETURN OF ORGANIZATION EXEMPT FROM INCOME TAX)\b")
TAX_RETURN_FIELDS = re.compile(r"\b(?:GROSS RECEIPTS|ORDINARY BUSINESS INCOME|TOTAL DEDUCTIONS)\b")
PURPOSE_RULES = (
    ("company_secretary_card", re.compile(r"公司秘[书書]卡|company\s+secretary(?:\s+card)?", re.I)),
    ("meeting_minutes", re.compile(
        r"会议记录|會議記錄|initial\s+minutes|meeting\s+of\s+(?:the\s+)?members", re.I)),
    ("stock_certificate", re.compile(r"股票证书|股票證書|stock\s+certificate", re.I)),
    ("register_of_directors", re.compile(r"董事登记册|董事登記冊|register\s+of\s+directors?", re.I)),
    ("register_of_shareholders", re.compile(
        r"成员登记册|成員登記冊|股东登记册|股東登記冊|register\s+of\s+"
        r"(?:shareholders?|members?)", re.I)),
    ("certified_copy", re.compile(
        r"核证副本|核證副本|certified\s+cop(?:y|ies)|stamped\s+file\s+copy", re.I)),
    ("certificate_of_incumbency", re.compile(r"在职证明|在職證明|certificate\s+of\s+incumbency", re.I)),
    ("power_of_attorney", re.compile(r"授权委托书|授權委託書|power\s+of\s+attorney", re.I)),
)


def structured_secretary_card(rows):
    """Recognize the fixed company-secretary card sequence without a filename."""
    first = [rules.body(row.text) for row in rows if row.page == 1 and rules.body(row.text)]
    if not 6 <= len(first) <= 12:
        return False
    company = first[0]
    if not re.search(r"\b(?:LLC|INC\.?|CORP(?:ORATION)?|LTD\.?)\b", company):
        return False
    joined = " ".join(first)
    registration = any(re.fullmatch(r"[A-Z0-9][A-Z0-9-]{6,17}", value) for value in first)
    ein = bool(re.search(r"(?<!\d)\d{2}-\d{7}(?!\d)|\bEIN\b", joined))
    dates = sum(bool(re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", value)) for value in first) >= 2
    state = any(value in rules.STATE_NAMES for value in first)
    address = any(re.search(r"\b\d+\b.*\b(?:ST|STREET|AVE|AVENUE|BLVD|RD|ROAD|SUITE|STE|APT)\b",
                              value) for value in first)
    return registration and ein and dates and state and address


def named_material(filename, pattern):
    return bool(pattern.search(filename or ""))


def obvious_non_address_evidence(rows):
    """标准附件名只在正文没有更明确的材料类别时生效。"""
    full = rules.body(" ".join(row.text for row in rows))
    if not full:
        return False
    if (rules.license_side(rows, "", evidence_only=True)[0]
            or re.search(rf"{demo.PASSPORT}|{rules.STATE_ID}|\bP\s*<\s*[A-Z]{{3}}", full, re.I)):
        return True
    titles = (demo.EIN, *(pattern for _, pattern in rules.REGISTRATION_TITLES))
    if any(re.search(pattern, full, re.I) for pattern in titles):
        return True
    # 房源链接也是街景截图的常见来源，由后面的房源/街景分支细分，不在此处否决标准街景名。
    return bool(re.search(r"\b(?:BUSINESS SEARCH|ENTITY SEARCH|NO MATCHING RESULTS|VALID ADDRESS|"
                          r"ANALYZED OUTPUT|BEDS?|BATHS?|SQ ?FT)\b", full, re.I))


def classify(rows, kind, filename=""):
    full = rules.body(" ".join(row.text for row in rows))
    if kind not in {"other", "identity_uncertain", "articles"}:
        return kind
    first_lines = [rules.body(row.text) for row in rows if row.page == 1 and row.text.strip()]
    first_page = " ".join(first_lines)
    # 普通条款会引用章程细则，税号通知也会列应报税表。以标题行和表内栏位判断。
    for line in first_lines[:18]:
        if FORMATION_TITLE.match(line):
            break
        if BYLAW_TITLE.fullmatch(line):
            return "bylaws"
        if re.fullmatch(r"(?:AMENDED AND RESTATED )?OPERATING AGREEMENT(?: OF .+)?", line):
            return "operating_agreement"
    if any(TAX_RETURN_TITLE.match(line) for line in first_lines[:18]) and TAX_RETURN_FIELDS.search(first_page):
        return "tax_return"
    for document_kind, pattern in DOCUMENT_TITLES:
        if pattern.search(first_page):
            return document_kind
    for document_kind, purpose in PURPOSE_RULES:
        if not purpose.search(filename or ""):
            continue
        if document_kind == "company_secretary_card" and re.search(
                r"\b(?:COMPANY|ADDRESS|REGISTRATION|EIN|DATE)\b|公司|地址|注册|成立|税号",
                first_page, re.I):
            return document_kind
        if document_kind == "meeting_minutes" and re.search(
                r"\b(?:MEETING|RESOLUTION|CONSENT|DIRECTOR|MEMBER|SHAREHOLDER|SHARES?)\b|"
                r"会议|決議|决议|董事|成员|成員|股东|股東|股份", first_page, re.I):
            return document_kind
        if document_kind == "stock_certificate" and re.search(
                r"\b(?:SHARES?|COMMON|PAR\s+VALUE|INCORPORATED\s+UNDER\s+THE\s+LAWS)\b|"
                r"股份|股票|股本|每股", first_page, re.I):
            return document_kind
        if document_kind in {"register_of_directors", "register_of_shareholders"} and re.search(
                r"\b(?:FULL\s+NAME|ADDRESS|SHARES?|BALANCE|REMARKS)\b|姓名|地址|股份|余额|備註|备注",
                first_page, re.I):
            return document_kind
        if document_kind in {"certified_copy", "certificate_of_incumbency", "power_of_attorney"}:
            return document_kind
    compact = re.sub(r"\s+", "", full)
    if structured_secretary_card(rows):
        return "company_secretary_card"
    if re.search(r"THEFIRSTMEETINGWASCALLEDTOORDER|FIRSTMEETINGOFTHEMEMBERS", compact, re.I):
        return "meeting_minutes"
    if re.search(r"FOUND\d+OFF[CF]?ERS|ADVANCEDOPTIONS|GETFRESH,?STANDARDIZED", compact, re.I):
        return "search_capture"
    if (re.search(r"INCORPORATEDUNDERTHELAWSOFTHESTATE", compact, re.I)
            and re.search(r"COMMON|SHARES?|PARVALUE|MEMBERSHIPINTERESTS", compact, re.I)):
        return "stock_certificate"
    if (re.search(r"FILEDWITHTHE[NJ][YE]?S?DEPARTMENTOFSTATE", compact, re.I)
            and re.search(r"FILINGNUMBER|DOSID", compact, re.I)):
        return "registration"
    if (re.search(r"FOLLOWINGARETHEARTICLESTHATCONSTITUTE", compact, re.I)
            and re.search(r"NAME:|REGISTEREDAGENT|REGISTEREDOFFICE", compact, re.I)):
        return "articles"
    if (re.search(r"RECEIPTINFORMATION|RECEIPT#", compact, re.I)
            and re.search(r"SECRETARYOFSTATE", compact, re.I)):
        return "registration"
    if re.search(r"CERTIFICATEOF(?:FACT)?(?:OF)?GOODSTANDING", compact, re.I):
        return "entity_status_certificate"
    if (re.search(r"INTERNALREVENUESERVICE|NOTICECP?575", compact, re.I)
            and not REPORT_COLUMNS.search(full)):
        return "ein_notice"
    if re.search(r"CUSTOMSBOND|CBPCUSTOMS", compact, re.I):
        return "customs_bond"
    if (re.search(r"ARTICLESOF(?:ORGANIZATION|INCORPORATION)|"
                  r"CERTIFICATEOF(?:FORMATION|INCORPORATION|ORGANIZATION)", compact, re.I)
            and not (named_material(filename, STREET_FILENAME)
                     or named_material(filename, REPORT_FILENAME))):
        return "articles"
    if ((re.search(r"BUSINESS\s*ENTITY\s*SEARCH|SEARCH\s+RESULTS|COMPANY\s+NUMBER", first_page, re.I)
         or named_material(filename, DUPLICATE_FILENAME)
         or re.search(r"businessentitysearch|查重", filename or "", re.I))
            and not LINKS.search(full)):
        return "search_capture"
    # 文件名含「驾照/证件」的背面图片会先被主分类器判成 identity_uncertain；
    # 附件分类对它同样按未分类正文检查背面标记，否则条码链路被跳过。
    if kind not in ("other", "identity_uncertain", "articles"):
        return kind
    # Keep role labels local to the titled form. Bond parties are not formation evidence.
    if (re.search(r"\bCUSTOMS AND BORDER PROTECTION\b", first_page)
            and re.search(r"\b(?:CUSTOMS BOND|CONTINUOUS BOND|CBP FORM\s*301)\b", first_page)
            and all(re.search(rf"\b{label}\b", first_page) for label in ("PRINCIPAL", "SURETY"))):
        return "customs_bond"
    if (re.search(r"\bOPENCORPORATES\b", first_page)
            and re.search(r"\b(?:COMPANIES|OFFICERS|SEARCH RESULTS)\b", first_page)
            and re.search(r"\b(?:JURISDICTION|COMPANY NUMBER|INCORPORATION DATE|OFFICER SEARCH|SEARCH RESULTS)\b",
                          first_page)):
        return "search_capture"
    if SSN.search(full) and not re.search(r"EMPLOYER IDENTIFICATION|INTERNAL REVENUE", full):
        return "ssn_record"
    if len(set(BACK.findall(full))) >= 2:
        return "license_back"
    explicit_other = obvious_non_address_evidence(rows)
    if (named_material(filename, REPORT_FILENAME) and not explicit_other
            and (not full or REPORT_COLUMNS.search(full))):
        return "credit_report"
    if (named_material(filename, STREET_FILENAME) and not explicit_other
            and not REPORT_COLUMNS.search(full)):
        return "street_view"
    if named_material(filename, ADDRESS_CHECK_FILENAME) and not explicit_other:
        return "address_check"
    if named_material(filename, PROPERTY_FILENAME) and not explicit_other:
        return "property_info"
    if (LINKS.search(full) or re.search(r"\b(?:ZILLOW|REDFIN|ZESTIMATE|COUNTY ASSESSOR|PARCEL NUMBER|PROPERTY RECORD)\b|房产估值|房产信息|房屋估值", full)
            or re.search(r"\b(?:BEDS?|BATHS?|SQ ?FT)\b.*\b(?:BEDS?|BATHS?|SQ ?FT)\b|[$][\d,.]+\s*(?:/|PER)\s*(?:SQ\.?\s*FT\.?|SF|MO|MONTH)\b", full)):
        return "property_info"
    # These attachments have their own titles. Do not send their addresses or
    # account details through formation-document field extraction.
    heading = rules.body(" ".join(row.text for row in rows if row.page == 1)[:1000])
    if re.search(r"\bOPERATING AGREEMENT\b", heading):
        return "operating_agreement"
    if (re.search(r"\bCERTIFICATE OF (?:GOOD STANDING|STATUS|EXISTENCE)\b", heading)
            and re.search(r"\b(?:SECRETARY OF STATE|DIVISION OF CORPORATIONS)\b", full)):
        return "entity_status_certificate"
    if (re.search(r"\b(?:BANK STATEMENT|CHECKING ACCOUNT STATEMENT)\b", heading)
            and re.search(r"\b(?:STATEMENT PERIOD|BEGINNING BALANCE|ENDING BALANCE)\b", full)):
        return "bank_statement"
    if (re.search(r"\b(?:BUSINESS SEARCH|ENTITY SEARCH|COMPANY NAME NUMBER|NO (?:MATCHING )?RESULTS|SEARCH RESULTS|SEARCH GOOGLE)\b|查重|查询结果", full)
            or ("SEARCH" in full and "COMPANY" in full and re.search(r"GOOGLE|MAP", full))):
        return "search_capture"
    # 地址核验截图：Smarty/USPS 返回「Valid address / Raw Output / Analyzed Output」等固定栏。
    if (re.search(r"\b(?:VALID ADDRESS|ANALYZED OUTPUT|RAW OUTPUT|USPS DATA)\b", full)
            or (re.search(r"\bSMARTY(?:STREETS)?\b", full)
                and re.search(r"\b(?:DELIVERY POINT|RDI|ADDRESS VALIDATION)\b", full))):
        return "address_check"
    if re.search(r"\b(?:STREET VIEW|GOOGLE MAPS|MAP DATA|IMAGERY|GOOGLE EARTH)\b", full):
        return "street_view"
    return kind


def sheet_image_kind(rows, fallback):
    """按截图正文复核表格列名；列名只作无法辨认时的回退。"""
    text = " ".join(rules.body(row.text) for row in rows)
    if re.search(r"FOUND\s*0\s+COMPANIES|NO\s+COMPANIES\s+FOUND|SEARCH\s+GOOGLE|"
                 r"ADVANCED\s+OPTIONS|INCLUDE\s+INACTIVE|BUSINESS\s+SEARCH|ENTITY\s+SEARCH", text, re.I):
        return "duplicate_check", "content_search_capture"
    if re.search(r"VALID\s+ADDRESS|ANALYZED\s+OUTPUT|RAW\s+OUTPUT|USPS\s+DATA|"
                 r"DELIVERY\s+POINT|\bRDI\b|SMARTY", text, re.I):
        return "smarty", "content_address_check"
    if re.search(r"STREET\s+VIEW|GOOGLE\s+MAPS|MAP\s+DATA|IMAGERY|GOOGLE\s+EARTH|PANORAMA", text, re.I):
        return "street_view", "content_street_view"
    return fallback, "column_fallback"


def sheet_kind_from_filename(filename):
    """从标准文件名推断公司地址表截图类型；无法确定时返回 None。

    仅供导入前预览和表格外独立截图建档使用，识别后仍由正文复核。
    """
    value = filename or ""
    if named_material(value, DUPLICATE_FILENAME):
        return "duplicate_check"
    if named_material(value, ADDRESS_CHECK_FILENAME):
        return "smarty"
    if named_material(value, STREET_FILENAME):
        return "street_view"
    return None


def address_text(text):
    """解开房产链接中的显式地址片段；普通 OCR 文字保持标点和原有词边界。"""
    value = unquote(text)
    if LINKS.search(value.upper()):
        value = value.replace("/", " ")
        value = re.sub(r"(?<=[A-Za-z0-9])-(?=[A-Za-z0-9])", " ", value)
    return rules.body(value)


def address_hits(rows):
    """给完整或部分街址返回证据。跨框邮编仅取同页同栏附近的行政区行。"""
    hits = {}
    for i, row in enumerate(rows):
        text = address_text(row.text)
        for match in STREET.finditer(text):
            house, base, suffix, direction = match.groups()
            tokens = base.replace(".", "").split()
            if not tokens:
                continue
            road = " ".join([*(DIRECTIONS.get(word, word) for word in tokens), STREET_TYPES[suffix],
                             *([direction] if direction else [])])
            tail = text[match.end():]
            mail = ZIP.search(tail)
            refs = [row]
            if not mail:
                for other in rows[i + 1:i + 4]:
                    if other.page != row.page or OTHER_SLOT.search(rules.body(other.text)):
                        break
                    if isinstance(row.location, (list, tuple)):
                        if (not isinstance(other.location, (list, tuple))
                                or not -.008 <= other.location[1] - row.location[3] <= .055
                                or abs(row.location[0] - other.location[0]) > .09):
                            continue
                    line = address_text(other.text)
                    if STREET.search(line):
                        break
                    if re.fullmatch(r"[A-Z][A-Z .'-]+,? +[A-Z]{2}[ ,]*\d{5}(?:-\d{4})?", line) and (mail := ZIP.search(line)):
                        refs.append(other)
                        break
            postal = mail[2] if mail and mail[1] in rules.STATES else None
            unit = re.match(r"^[ ,]*(?:(?:SUITE|STE|UNIT|APT)[ .]*|# *)([A-Z0-9-]+)\b", tail)
            hits.setdefault((house, road, postal, unit[1] if unit else None), refs)
    return hits


def verified_addresses(rows):
    """公司地址仅接受权威正文的主要办公地址槽位，排除代理、回邮与其他正文提及。"""
    values = {}
    for i, label in enumerate(rows):
        if not PRINCIPAL.search(rules.body(label.text)) or OTHER_SLOT.search(rules.body(label.text)):
            continue
        neighborhood = [label]
        for row in rows[i+1:i+6]:
            if row.page != label.page or OTHER_SLOT.search(rules.body(row.text)):
                break
            if isinstance(label.location, (list, tuple)) and isinstance(row.location, (list, tuple)):
                _, y, _, _ = label.location
                if not -.01 <= row.location[1] - y <= .075:
                    continue
            neighborhood.append(row)
        for address, refs in address_hits(neighborhood).items():
            if address[2]:
                values.setdefault(address, [label, *[ref for ref in refs if ref is not label]])
    return values


def address_matches(addresses, groups, sources):
    """完整且唯一的街址可关联。共享或部分证据返回候选，等待独立编号等依据。"""
    exact, partial, own = defaultdict(list), defaultdict(list), defaultdict(list)
    for address, own_rows in addresses.items():
        for group_id, records in sources.items():
            if not groups[group_id]["ready"]:
                continue
            for proof in records:
                if proof["kind"] == "ein_notice":
                    continue
                for key, refs in verified_addresses(proof["rows"]).items():
                    if address[:2] != key[:2] or (address[2] and address[2] != key[2]) or (
                            address[3] and key[3] and address[3] != key[3]):
                        continue
                    target = exact if address[2] else partial
                    target[group_id].append((proof["id"], refs))
                    own[group_id].extend(own_rows)
    return exact, partial, own


def person_record(rows):
    """SSN 正文只返回可定位姓名和出生日期。号码片段从不成为归属键。"""
    names, dates = {}, {}
    for row in rows:
        text = rules.body(row.text)
        value = re.fullmatch(r"(?:(?:FULL NAME|NAME|姓名)\s*[:：]?\s*)?([A-Z0-9][A-Z0-9'’\-]+(?: [A-Z0-9][A-Z0-9'’\-]+){1,4})", text)
        if value and not re.search(r"ADDRESS|DATE|SOCIAL SECURITY|REPORT|SSN|NUMBER|SEARCH", text):
            names[value[1]] = row
        result = re.fullmatch(r"(" + demo.DATE_TOKEN + ")", text) or re.match(
            r"(?:DOB|DATE OF BIRTH|出生日期)\s*[:：]?\s*(" + demo.DATE_TOKEN + ")", text)
        if result and (found := demo.normalize_date_field((result[1], [row]))):
            dates[found[0]] = row
    if len(rows) >= 3 and all(isinstance(row.location, int) for row in rows[:3]) and dates:
        first, last = (rules.body(row.text) for row in rows[:2])
        if re.fullmatch(r"[A-Z0-9][A-Z0-9' -]{1,45}", first) and re.fullmatch(r"[A-Z0-9][A-Z0-9'-]{1,25}", last):
            if any(row.location == rows[2].location for row in dates.values()):
                return first + " " + last, rows[:2], dates
    if len(names) == 1:
        name, name_row = next(iter(names.items()))
        return name, [name_row], dates
    return None
