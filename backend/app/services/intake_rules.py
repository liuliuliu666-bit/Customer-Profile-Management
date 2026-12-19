"""按正文和证据识别材料类型、州别与公司归属，供独立受理和隔离 OCR 复用。"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

from backend.app.services import company_name, demo, document_type_model

STATES = dict(zip(
    ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE "
     "NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY").split(),
    ("Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|"
     "Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|"
     "Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|"
     "New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|"
     "Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|"
     "West Virginia|Wisconsin|Wyoming").split("|"),
))
STATE_NAMES = {name.upper(): code for code, name in STATES.items()}
STATE_PATTERN = "|".join(re.escape(name) for name in sorted(STATE_NAMES, key=len, reverse=True))
REGISTRATION_TITLES = (
    # 加州机关回执的说明区也会提到 Statement of Information，申请回执必须先匹配。
    ("application", r"INITIAL BUSINESS FILING APPROVED|APPLICATION (?:NOTICE|CONFIRMATION|SUMMARY)|"
                    r"NOTICE OF (?:APPLICATION|FILING)|APPLICATION FOR REGISTRATION"),
    ("formation", r"ARTICLES OF (?:ORGANIZATION|INCORPORATION)|CERTIFICATE OF (?:FORMATION|INCORPORATION|ORGANIZATION)"),
    ("registration", r"CERTIFICATE OF REGISTRATION|REGISTRATION OF A FOREIGN (?:CORPORATION|LIMITED LIABILITY COMPANY)|"
                     r"FILING (?:ACKNOWLEDG(?:E)?MENT|CONFIRMATION|RECEIPT)|BUSINESS ENTITY (?:FILING|REGISTRATION) (?:DETAILS|RECEIPT)"),
    ("statement", r"STATEMENT OF INFORMATION"),
)
CORPORATE = {"ein_notice", "articles", "statement", "registration", "application_notice"}
IDENTITY = {"license", "passport"}
# 州证件统一标题：驾照、商用驾照、身份证、非驾照身份证、被 OCR 拆行的标题。
STATE_ID = (r"\bCDL\b|COMMERCIAL\s+DRIVER(?:'S)?\s+LICEN[CS]E|NON-?DRIVER\s+IDENTIFICATION|"
            r"IDENTIFICATION\s+(?:CARD|LICEN[CS]E)|STATE\s+ID(?:ENTIFICATION)?(?:\s+CARD)?")
# AAMVA 编码版式信号：姓名 1/2、DOB 3、签发 4A、到期 4B、号码 4D、类别 9。
_AAMVA_SIGNAL = re.compile(r"^(?:[12](?=[A-Z])|3[ .:]?DOB|4[ .]?[Aab](?=[A-Z])|4[ .]?[Dd](?=[A-Z])|"
                           r"9[ .:]?(?:CLASS|QLASS)|\d{0,2}DLN|4[ .]?D\s*LIC|"
                           r"(?:CLAS?S|CUASS)\b)", re.I)
STATE_ID_HINT = re.compile(r"护照|驾照|驾驶证|证件|passport|driver.?licen|identification|cdl", re.I)
SIDE_BACK_HINT = re.compile(r"反面|背面|封底|(?:^|[\s_.-])back(?:[\s_.-]|$)", re.I)
SIDE_FRONT_HINT = re.compile(r"正面|(?:^|[\s_.-])(?:front|driver)(?:[\s_.-]|$)|_01(?:\D|$)", re.I)
PASSPORT_FILENAME = re.compile(r"护照|passport|passeport|pasaporte", re.I)
PASSPORT_MRZ = re.compile(r"P<[A-Z]{3}[A-Z<]{39}|[A-Z0-9<]{10}[A-Z]{3}\d{7}[MFX<]\d{7}[A-Z0-9<]{16}")
PASSPORT_SUPPORT = re.compile(
    r"SIGNATURE\s*OF\s*BEARER|UNITED\s*STATES\s*OF\s*A(?:M|W)ERICA|"
    r"\b(?:SURNAME|GIVEN\s*NAMES?|DATE\s*OF\s*(?:BIRTH|ISSUE|EXPIR(?:Y|ATION))|PASSPORT\s*NO)\b",
    re.I)
BACK_STRONG = re.compile(r"\b(?:RESTRICTIONS?|ENDORSEMENTS?|ORGAN DONOR|AAMVA|CORRECTIVE LENSES)\b", re.I)
BACK_WEAK = re.compile(r"\b(?:EMERGENCY CONTACT|MEDICAL INFORMATION|ROADSIDE ASSISTANCE|"
                       r"ALLERGIC REACTION|DIRECTIVE TO PHYSICIAN)\b", re.I)
# 人员资料：联系方式与信用报告先按正文判定类型，再找其与公司的明确人员关系。
PERSON_DOCS = {"contact_note", "credit_report"}
DEFAULT_ASSESSMENT = {"state": None, "rule": "manual", "reason": "state_missing"}


def body(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().upper()


def state_sources(rows, kind):
    evidence = defaultdict(list)
    top = [row for row in rows if row.page == 1][:30]
    if kind == "license":
        for row in top[:6]:
            name = body(row.text).strip(" .")
            if name in STATE_NAMES:
                evidence[STATE_NAMES[name]].append(row)
                continue
            # 州名与 STATE 粘连（实测 NEWYORKSTATE）：去符号后按 <州>STATE 比对。
            compact = re.sub(r"[^A-Z]", "", name)
            stuck = next((code for state, code in STATE_NAMES.items()
                          if compact.startswith(state.replace(" ", "") + "STATE")
                          or compact.endswith(state.replace(" ", "") + "STATE")), None)
            if stuck:
                evidence[stuck].append(row)
                continue
            # 单字州名 OCR 误读（实测 AHIZONA←ARIZONA）：仅单同名段做近似匹配。
            near = max(((code, SequenceMatcher(None, name, state).ratio()) for state, code in STATE_NAMES.items()
                        if " " not in state), key=lambda item: item[1], default=(None, 0))
            if near[1] >= 0.8:
                evidence[near[0]].append(row)
                continue
            match = re.search(r"^(" + STATE_PATTERN + r")\s+" + demo.DRIVER, name)
            if match:
                evidence[STATE_NAMES[match[1]]].append(row)
        return evidence

    # 合法州机关写法；Division of Corporations 本身不含州名，仍必须靠其它行。
    exact = re.compile(r"(?:\bSTATE OF (?!INCORPORATION|FORMATION)|"
                       r"\bSECRETARY OF STATE OF (?:THE STATE OF )?|\bDEPARTMENT OF STATE OF (?:THE STATE OF )?)("
                       + STATE_PATTERN + r")\b|\b(" + STATE_PATTERN + r")\s+SECRETARY OF STATE\b|"
                       r"\b(" + STATE_PATTERN + r")\s+STATE\s+DEPARTMENT OF STATE\b")
    for position, row in enumerate(top):
        text = body(row.text)
        for hit in exact.finditer(text):
            evidence[STATE_NAMES[hit[1] or hit[2] or hit[3]]].append(row)
        if re.search(r"\bNYS\s+DEPARTMENT OF STATE\b", text):
            evidence["NY"].append(row)
        if text in STATE_NAMES:
            nearby = top[max(0, position - 2):position + 3]
            title = next((other for other in nearby if "SECRETARY OF STATE" in body(other.text)), None)
            if title is not None:
                evidence[STATE_NAMES[text]].extend((row, title))
    return evidence


def contact_note_body(text):
    """联系方式笔记：姓名字段加至少两项个人资料，不从文件名推断。"""
    if not (re.search(r"\bFIRST\s*NAME\b", text) and re.search(r"\bLAST\s*NAME\b", text)):
        return False
    markers = (r"\bSSN\b", r"\bDOB\b", r"@", r"\b\d{10}\b", r"\b\d{5}(?:-\d{4})?\b")
    return sum(bool(re.search(pattern, text)) for pattern in markers) >= 2


def credit_report_body(text):
    """信用报告：社会保障号、出生日期与账户/征信栏目同时出现。"""
    if "SOCIAL SECURITY" not in text or "DATE OF BIRTH" not in text:
        return False
    if re.search(r"\bTRAN[S]?UNION\b|\bEXPERIAN\b|\bEQUIFAX\b", text):
        return True
    return len(re.findall(r"\bCREDIT\b", text)) >= 2 and len(re.findall(r"\bACCOUNT\b", text)) >= 2


def license_side(rows, filename, *, evidence_only=False):
    """按文件名提示和正文信号判断驾照正反面，返回 side、证据行和冲突标记。"""
    from backend.app.services.sorting_identity import front_fields

    top = [row for row in rows if row.page == 1][:30]
    hint = "back" if SIDE_BACK_HINT.search(filename or "") else \
        "front" if SIDE_FRONT_HINT.search(filename or "") else None
    strong_back = [row for row in top if BACK_STRONG.search(body(row.text))]
    weak_back = [row for row in top if BACK_WEAK.search(body(row.text))]
    back_refs = strong_back + [row for row in weak_back if row not in strong_back]
    front_refs = [row for row in top if _AAMVA_SIGNAL.match(body(row.text).strip()) or
                  re.search(r"\b(?:DL|LIC|DLN)\s*(?:NO|NUMBER)?\b|\bDOB\b|\bEXP\b|\bISS\b|"
                            r"\bHEIGHT\b|\bWEIGHT\b|\bEYES?\b|\bSEX\b", body(row.text))]
    joined = " ".join(body(row.text) for row in top)
    front_core = re.search(
        r"\b(?:DLN?|LIC(?:ENSE)?\s*NO|DOB|ISS|EXP|4\s*[ABD])\b", joined, re.I
    )
    if re.search(demo.PASSPORT, joined, re.I):
        return None, [], False
    front_keys = {key for key, _, _ in front_fields(rows)}
    if re.search(r"(?:\b3\s*DOB|\bDOB)\s*[:.]?\s*\d", joined, re.I):
        front_keys.add("dob")
    if re.search(r"\b4\s*A\s*ISS", joined, re.I):
        front_keys.add("issue")
    if re.search(r"\b4\s*B\s*EXP", joined, re.I):
        front_keys.add("expiry")
    if re.search(r"\bFN\s+[A-Z]", joined, re.I):
        front_keys.add("first")
    if re.search(r"\bLN\s+[A-Z]", joined, re.I):
        front_keys.add("last")
    if re.search(r"\b(?:ISSUED|4\s*A\s*ISS)\s*[:.]?\s*\d", joined, re.I):
        front_keys.add("issue")
    if re.search(r"\b(?:EXP|4\s*B\s*EXP)\s*[:.]?\s*\d", joined, re.I):
        front_keys.add("expiry")
    if re.search(r"DRIVER'?S?\s+LICEN[CS]E|IDENTIFICATION CARD", joined, re.I):
        front_keys.add("front_title")
    if re.search(r"\bDLN\s*[A-Z]?\d{6,}\b.{0,20}\d{1,2}[/-]\d{1,2}[/-]\d{2,4}", joined, re.I):
        front_keys.update(("dob", "id_number"))
    # 多数流水线文件名把正反面都标成 front。只有完整姓名、DOB+号码，
    # 或 front 提示加可定位 DOB 才判正面；零散 4A/4B/RESTRICTIONS 按背面。
    explicit_front = (
        {"first", "last"} <= front_keys
        or {"dob", "id_number"} <= front_keys
        or {"dob", "issue", "expiry"} <= front_keys
    )
    # 明确 back 提示优先；随机/正面提示再按可定位字段裁决。
    if evidence_only:
        back_markers = {match.group() for row in strong_back
                        for match in BACK_STRONG.finditer(body(row.text))}
        codes = {match.group() for row in top
                 if (match := re.match(r"^(?:DAQ|DCS|DAC|DBB|DBD|DBA|DAJ)(?=[A-Z0-9 :])",
                                       body(row.text).strip()))}
        encoded = len(codes) >= 3 and "DAQ" in codes
        front = explicit_front or ("front_title" in front_keys and bool(
            front_keys & {"dob", "id_number", "issue", "expiry"}))
        if not front and "front_title" in front_keys and not back_refs and not encoded:
            # 散开的姓名和日期栏可能没有完整标签。只有明确签发州、持证人、号码
            # 和两项可定位日期同时存在，才允许用旧版面解析器补足正面证据。
            from backend.app.services.extractors import legacy_identity

            if len(state_sources(top, "license")) == 1:
                legacy_refs = {key: refs for key, _, refs in legacy_identity.candidates(top)}
                dates = {"dob", "issue", "expiry"} & legacy_refs.keys()
                if {"holder", "id_number"} <= legacy_refs.keys() and len(dates) >= 2:
                    return "front", [*legacy_refs["holder"], *legacy_refs["id_number"]], False
        if encoded or (not front and (len(back_markers) >= 2 or (back_markers and weak_back))):
            return "back", back_refs or top, False
        if front:
            return "front", front_refs or top, False
        return None, [], False
    if hint == "back":
        return "back", back_refs or front_refs, False
    if explicit_front or "front_title" in front_keys:
        return "front", front_refs, bool(strong_back and not front_refs)
    if hint == "front":
        return "front", front_refs, bool(strong_back and not front_refs)
    if back_refs:
        return "back", back_refs, False
    # 随机改名材料没有正反面文件名。两个强背面标记必判背面；只有一个强标记时，
    # 若同时没有 DL/DOB/ISS/EXP 等正面核心栏，也按背面处理。正面常出现的
    # RESTRICTIONS 由文件名 front 或这些核心栏抵消，避免整批把正面误转背面。
    if len(strong_back) >= 2 or (strong_back and not front_core):
        return "back", back_refs, False
    # 证书正面必须能定位到两个独立正文字段；只有 CLASS/4A/4B 等零散标签
    # 的页面按背面保留。这样随机改名的成批材料不会整批落回正面。
    return "back", back_refs or front_refs[:2], False


def _model_passport_result(rows, top, filename, decision):
    """将本机护照模型的结论转换回现有 passport 字段与路由结构。"""
    marker = ("MODEL_PASSPORT", top[:1] or rows[:1])
    values = demo.identity_candidates("passport", marker, rows)
    route = dict(DEFAULT_ASSESSMENT)
    issuing = demo.literal(r"UNITED\s*STATES\s*OF\s*A(?:M|W)ERICA|\bP<USA[A-Z<]{5,}", top)
    if not issuing:
        for row in rows:
            compact = re.sub(r"\s+", "", body(row.text))
            if re.search(r"\bP<USA[A-Z<]{5,}", compact, re.I):
                issuing = ("P<USA", [row])
                break
    if issuing:
        values["jurisdiction"] = ("US", issuing[1])
        route = {"state": "US", "rule": "passport_us", "reason": "issuer_header"}
    else:
        route["reason"] = "layout_unknown"
    route["body_title"] = False
    route["side"] = "back" if SIDE_BACK_HINT.search(filename or "") else "front"
    route["model_passport_probability"] = round(float(decision["probability"]), 4)
    route["model_version"] = decision.get("model_version")
    return "passport", values, route, None


def classify(rows, filename, *, evidence_only=False):
    top = [row for row in rows if row.page == 1][:30]
    head = " ".join(body(row.text) for row in top[:8])

    def marker(pattern):
        """返回 (命中文本, 证据行)：标题可能跨行，先在拼接正文找，再回填行。"""
        if not re.search(pattern, head, re.I):
            return None
        for row in top:
            hit = re.search(pattern, body(row.text), re.I)
            if hit:
                return hit.group(0), [row]
        # 标题被拆在两行（实测 DRIVER'S / LICENSE）时证据取首个关键词行。
        word = re.search(pattern, head, re.I).group(0).split()[0]
        ref = next((row for row in top if word[:4].upper() in body(row.text)), top[0])
        return word, [ref]

    passport_title = marker(demo.PASSPORT)
    passport_mrz = None
    # 缺少标题时只采信首页 MRZ，避免把第二页的零散机读区片段拼成护照。
    for row in (item for item in rows if item.page == 1):
        token = re.sub(r"\s+", "", body(row.text))
        if len(token) == 43 and re.fullmatch(
                r"[A-Z0-9<]{10}[A-Z]{3}\d{7}[MFX<]\d{7}[A-Z0-9<]{15}", token):
            token += "<"
        if PASSPORT_MRZ.fullmatch(token):
            passport_mrz = row
            break
    passport_hint = bool(PASSPORT_FILENAME.search(filename or ""))
    page_text = " ".join(body(row.text) for row in top)
    if not passport_title and (
            (passport_hint and (found := demo.literal(demo.PASSPORT, top)))
            or (demo.literal(r"SIGNATURE\s+OF\s+BEARER", top)
                and (found := demo.literal(demo.PASSPORT, top)))):
        passport_title = found
    passport = passport_title or (
        passport_mrz and (passport_hint or PASSPORT_SUPPORT.search(page_text)) and ("MRZ", [passport_mrz])
    )
    driver = marker(demo.DRIVER) or marker(STATE_ID)
    side, side_refs, side_conflict = license_side(rows, filename, evidence_only=evidence_only)
    blank_passport_back = passport_hint and SIDE_BACK_HINT.search(filename or "") and not rows
    if blank_passport_back:
        passport = ("PASSPORT", [])
    # 正面常只有 CLASS 等版式信号、没有标题：文件名证件提示加版式信号也算州证件。
    front_signal = any(_AAMVA_SIGNAL.match(body(row.text).strip())
                       or re.search(r"\bDMV\.|\bDOC#|CLAS", body(row.text)) for row in top)
    if not driver and not passport and side and (evidence_only or (STATE_ID_HINT.search(filename or "")
                                                                     and not passport_hint)):
        ref = (side_refs or top or [None])[0]
        driver = (body(ref.text) if ref else "", [ref] if ref else [])
    if not evidence_only and not (passport or driver) and front_signal and STATE_ID_HINT.search(filename or ""):
        ref = next(row for row in top if _AAMVA_SIGNAL.match(body(row.text).strip())
                   or re.search(r"\bDMV\.|\bDOC#|CLAS", body(row.text)))
        driver = (body(ref.text), [ref])
    values = {}
    route = dict(DEFAULT_ASSESSMENT)
    subtype = None
    if blank_passport_back:
        return ("passport", values,
                {"state": "US", "rule": "passport_us", "reason": "passport_back_blank", "side": "back"},
                "passport_back")
    if passport and driver:
        return "identity_uncertain", values, {**route, "reason": "layout_unknown"}, subtype
    if passport or driver:
        if passport:
            kind = "passport"
        elif side == "back":
            kind = "license_back"
        elif side_conflict or (evidence_only and side != "front"):
            kind = "identity_uncertain"
        else:
            kind = "license"
        values = demo.identity_candidates(kind, passport or driver, rows)
        if kind == "passport":
            issuing = demo.literal(r"UNITED\s*STATES\s*OF\s*A(?:M|W)ERICA|\bP<USA[A-Z<]{5,}", top)
            if not issuing:
                # 机读区行带 OCR 空格且常在页面底部（前 30 行截断之外）：
                # 去空白后在整个首页范围内找机读区行首。
                for row in rows:
                    compact = re.sub(r"\s+", "", row.text)
                    if re.search(r"\bP<USA[A-Z<]{5,}", compact, re.I):
                        issuing = ("P<USA", [row])
                        break
            if issuing:
                values["jurisdiction"] = ("US", issuing[1])
                route = {"state": "US", "rule": "passport_us", "reason": "issuer_header"}
            else:
                route["reason"] = "layout_unknown"
        elif kind in ("license", "license_back"):
            evidence = state_sources(rows, kind)
            # OCR 常把编号栏读成连写或误认（3DOB、4bEXP、4aISS、9QLASS、2JESSICA）。
            # 版式信号在归一化正文上判定，编码本身即可作为跨州 AAMVA 证据。
            normalized_top = [demo.Region(body(row.text), row.page, row.location) for row in top]
            recognized_layout = any(_AAMVA_SIGNAL.match(row.text.strip())
                                    or re.search(r"DOB|XP|ISS|CLAS|\d{1,2}/\d{1,2}/\d{4}",
                                                 row.text.strip()) for row in normalized_top) or all(
                demo.literal(pattern, normalized_top) for pattern in (
                    r"(?<![A-Z0-9])(?:FN|FIRST NAME)(?![A-Z0-9])|^\s*2[ .:]+[A-Z]",
                    r"(?<![A-Z0-9])(?:EXP|EXPIRATION|4B)(?![A-Z0-9])|4\s*B\s*[:. ]*EXP",
                ))
            state = next(iter(evidence), None) if len(evidence) == 1 else None
            if state:
                values["jurisdiction"] = (state, evidence[state])
            # 加州以外的州：编码确认了标准 AAMVA 版式，字段可读（reason=aamva_layout），
            # 但 rule 保持 manual，分拣侧继续按「版式未验证」暂缓导出；入档链路按 reason 开放。
            if kind == "license_back":
                route = {"state": state, "rule": "manual", "reason": "license_back"}
            elif state == "CA" and recognized_layout:
                route = {"state": state, "rule": "driver_ca", "reason": "issuer_header"}
            elif recognized_layout:
                route = {"state": state, "rule": "manual", "reason": "aamva_layout"}
            elif len(evidence) > 1:
                route["reason"] = "state_conflict"
            elif state:
                route = {"state": state, "rule": "manual", "reason": "layout_unknown"}
            # 标题已识别为州证件但信号全缺（版式未命中）时保持 layout_unknown，
            # 仍返回 license，避免整张落成 identity_uncertain。
        else:
            route["reason"] = "side_conflict"
        if kind == "passport":
            route["body_title"] = bool(passport_title)
        route["side"] = "back" if SIDE_BACK_HINT.search(filename or "") else "front"
        return kind, values, route, subtype

    if demo.literal(r"INTERNAL REVENUE(?: SERVICE)?|EMPLOYER IDENTIFICATION NUMBER|CP\s*575|147C", top) and demo.literal(demo.EIN, top):
        return ("ein_notice", demo.company_candidates(rows),
                {"state": None, "rule": "federal_ein", "reason": "federal_scope"}, "ein_notice")

    # 各州 Filing Certification / Certified Copy 会展示正式 Name、登记标识和
    # 机关认证措辞，但没有统一的 Articles/Receipt 标题。按结构信号识别，
    # 并排除仅证明存续状态的 Good Standing/Status/Existence 证书。
    # 认证页与所附原始 formation certificate 常在相邻两页，只读前两页。
    filing_rows = [row for row in rows if row.page in (1, 2)][:90]
    filing_text = body(" ".join(row.text for row in filing_rows))
    state_authority = re.search(
        r"\bSTATE\s+OF\s+(?:" + STATE_PATTERN + r")\b|\bSECRETARY\s+OF\s+STATE\b|"
        r"\bDEPARTMENT\s+OF\s+(?:THE\s+)?TREASURY\b|"
        r"\bDIVISION\s+OF\s+(?:REVENUE|CORPORATIONS|BUSINESS)\b", filing_text)
    certification = re.search(
        r"\bFILING\s+CERTIFICATION\b|\bCERTIFIED\s+(?:TRUE\s+)?COP(?:Y|IES)\b", filing_text)
    named_entity = re.search(
        r"\bENTITY\s+NAME\b|(?:^|\s)(?:\d+[.)]\s*)?NAME\s*:|"
        r"\bCERTIFICATE\s+OF\s+(?:INC(?:ORPORATION)?|FORMATION|ORGANIZATION)\b", filing_text)
    filing_identifier = re.search(
        r"\bENTITY\s+(?:NO\.?|NUMBER)\b|\bASSIGNED\s+IDENTIFICATION(?:\s+NUMBER)?\b|"
        r"\bIDENTIFICATION\s+(?:NUMBER|NO\.?)\b|\bFILE\s+(?:NUMBER|NO\.?)\b", filing_text)
    status_only = re.search(
        r"\bCERTIFICATE\s+OF\s+(?:GOOD\s+STANDING|STATUS|EXISTENCE|FACT)\b", filing_text)
    certified_registration = bool(
        state_authority and certification and named_entity and filing_identifier and not status_only)
    matched = [(name, demo.literal(pattern, top)) for name, pattern in REGISTRATION_TITLES]
    subtype = "registration" if certified_registration else next((name for name, match in matched if match), None)
    if not subtype:
        full = body(" ".join(row.text for row in rows))
        if contact_note_body(full):
            return "contact_note", values, {**route, "reason": "unclassified"}, None
        if credit_report_body(full):
            return "credit_report", values, {**route, "reason": "unclassified"}, None
        if (re.search(r"\b(?:SOCIAL\s+SECURITY(?:\s+NUMBER)?|SSN)\b|"
                      r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)", full, re.I)
                or (Path(filename).suffix.lower() == ".txt" and re.fullmatch(r"\s*\d{9}\s*", full))):
            return "ssn_record", values, {**route, "reason": "ssn_record"}, None
        if (Path(filename).suffix.lower() == ".txt"
                and (re.search(r"电话|電話|phone|tel", filename or "", re.I)
                     or re.fullmatch(r"\s*\d{10}\s*", full))):
            return "contact_note", values, {**route, "reason": "contact_details"}, None
        hinted = re.search(r"护照|驾照|驾驶证|证件|passport|driver.?licen[cs]e", filename, re.I)
        if not evidence_only:
            decision = document_type_model.passport_decision(rows)
            if decision and decision["passport"]:
                return _model_passport_result(rows, top, filename, decision)
        return ("identity_uncertain" if hinted else "other"), values, {**route, "reason": "unclassified"}, None

    kind = {"statement": "statement", "formation": "articles", "registration": "registration",
            "application": "application_notice"}[subtype]
    evidence = state_sources(rows, kind)
    if len(evidence) != 1:
        route["reason"] = "state_conflict" if evidence else "state_missing"
        return kind, values, route, subtype
    state, refs = next(iter(evidence.items()))
    values["jurisdiction"] = (state, refs)
    rule = "company_ca" if state == "CA" else "manual"
    if state == "MO" and kind == "articles":
        from backend.app.services.sorting_subject import missouri_formation
        if missouri_formation(rows).get("registration"):
            rule = "company_mo"
    route = {"state": state, "rule": rule,
             "reason": "filing_header" if rule != "manual" else "state_unsupported"}
    # 州机关格式差异只影响加分与专用解析；主体、EIN 与基础地址仍统一提取。
    values.update(demo.company_candidates(rows))
    owner = demo.labeled(
        r"\b(?:ORGANIZER|MANAGER|MEMBER|DIRECTOR|OFFICER|RESPONSIBLE PARTY|APPLICANT) NAME\b",
        r"[A-Z][A-Z'’-]+(?: [A-Z][A-Z'’-]+){1,4}", rows, whole=True
    )
    if owner:
        values["party"] = owner
    return kind, values, route, subtype


def comparable_name(value):
    """兼容既有调用方，返回公司名称的精确规范化比较键。"""
    return company_name.canonical(value)


def groups_for(documents, today):
    by_name = defaultdict(list)
    by_ein = defaultdict(set)
    for doc in documents:
        fields = doc["fields"]
        kind = doc["kind"]
        blocks = []
        if kind in IDENTITY:
            blocks = demo.date_blocks(kind, fields.get("issue", ("",))[0], fields.get("expiry", ("",))[0], today)
            if "holder" not in fields:
                blocks.append("holder_review")
            if doc["routing"]["rule"] == "manual":
                blocks.append("layout_unverified")
        elif kind == "identity_uncertain":
            blocks = ["identity_type_review"]
        doc["blocks"] = blocks
        if kind not in CORPORATE or "company" not in fields:
            continue
        key = comparable_name(fields["company"][0])
        by_name[key].append(doc)
        if "ein" in fields:
            by_ein[fields["ein"][0]].add(key)

    groups = {}
    for index, (key, docs) in enumerate(by_name.items(), 1):
        eins = {doc["fields"]["ein"][0] for doc in docs if "ein" in doc["fields"]}
        state_docs = [doc for doc in docs if doc["routing"]["rule"] == "company_ca"]
        federal = [doc for doc in docs if doc["routing"]["rule"] == "federal_ein" and "ein" in doc["fields"]]
        independent = {(doc["subtype"], doc["sha256"]) for doc in state_docs}
        different_filings = len({item[0] for item in independent}) >= 2 and len({item[1] for item in independent}) >= 2
        ein_conflict = len(eins) > 1 or any(len(by_ein[ein]) > 1 for ein in eins)
        if ein_conflict:
            basis = "ein_conflict"
        elif state_docs and federal:
            basis = "ein_and_filing"
        elif different_filings:
            basis = "independent_filings"
        else:
            basis = "insufficient_company_evidence"
        ready = basis in {"ein_and_filing", "independent_filings"}
        verified = state_docs + federal if ready else []
        groups[f"C{index:03}"] = {
            "name": (state_docs or docs)[0]["fields"]["company"][0],
            "state": "CA" if state_docs else None, "basis": basis, "ready": ready,
            "documents": sorted(doc["id"] for doc in verified), "candidates": sorted(doc["id"] for doc in docs),
        }
    return groups
