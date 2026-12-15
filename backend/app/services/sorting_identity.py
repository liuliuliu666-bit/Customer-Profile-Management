"""驾照正反面定位与配对。条码内容和证件号只在本批内存参与比较。"""
import re
import time
from functools import lru_cache

from backend.app.services import case_core_fields as core, demo, intake_rules as rules
from backend.app.services.sorting_subject import next_company_line, person_key

IMAGES = {".jpg", ".jpeg", ".jfif", ".jpe", ".png", ".webp", ".bmp", ".tif", ".tiff"}
LABELS = {
    "issue": r"DATE OF ISSUE|ISS(?:UE(?:D)?)?|4A",
    "expiry": r"DATE OF EXPIR(?:Y|ATION)|EXP(?:IRATION|IRES)?|4B",
    "dob": core.DOB,
    "id_number": core.DRIVER_NO,
    "first": r"FIRST NAME|FN|2",
    "last": r"LAST NAME|LN|1",
}
NUMBERED = {"issue": r"4\s*A\s*[:. ]*ISS(?:UE(?:D)?)?", "expiry": r"4\s*B\s*[:. ]*EXP[A-Z]{0,7}",
            "dob": r"3\s*[:. ]*DOB"}
NUMBER_FIELD = r"[A-Z]?\d{7,13}"
BARCODE_CODES = {"DAQ": "id_number", "DAJ": "state", "DCS": "last", "DAC": "first",
                 "DAD": "middle", "DBB": "dob", "DBA": "expiry", "DBD": "issue",
                 "DAG": "street", "DAH": "unit", "DAI": "city", "DAK": "zip",
                 "DBC": "sex", "DCA": "id_class", "DAU": "height", "DAY": "eyes"}
EYE_CODES = "BLK BLU BRO GRY GRN HAZ MAR PNK DIC".split()
FRONT_DETAILS = re.compile(r"(?<![A-Z])SEX\s*[:.]?\s*(?P<sex>[MFX])(?=\s|$)|"
                           r"(?<![A-Z])HGT\s*[:.]?\s*(?P<height>[3-8][\s'’-]*(?:0\d|1[01]))|"
                           r"(?<![A-Z])WGT\s*[:.]?\s*(?P<weight>\d{2,3})(?:\s*(?:LBS?|X))?|"
                           r"(?<![A-Z])EYES?\s*[:.]?\s*(?P<eyes>" + "|".join(EYE_CODES) + r")(?=\s|$)|"
                           r"(?<![A-Z])CLASS\s*[:.]?\s*(?P<id_class>[A-Z])(?=\s|$)")


@lru_cache(maxsize=1)
def barcode_capability():
    """检测同一进程能否载入 PDF417 解码扩展。"""
    try:
        import zxingcpp
        return "available" if callable(zxingcpp.read_barcodes) and zxingcpp.BarcodeFormat.PDF417 else "unavailable"
    except (ImportError, AttributeError, OSError, RuntimeError):
        return "missing_dependency"


def front_fields(rows):
    """同一栏位同行的独立日期框优先；相邻的出生日期和到期日不得互换。"""
    for key, value, refs in core.labeled(rows, LABELS):
        if key in ("issue", "expiry"):
            continue  # 普通字段解析器的日期键不同，签发与到期由已有解析和同行框处理。
        yield key, value, refs
    for label in rows:
        if isinstance(label.location, int):
            continue
        text = rules.body(label.text).strip(" .:")
        key = next((key for key, pat in LABELS.items() if re.fullmatch(
            pat + ("|" + NUMBERED[key] if key in NUMBERED else ""), text)), None)
        if not key:
            # 德州等版式：AAMVA 4D 号码栏单独成框（实测「4DDL」在左、8 位号码在右），
            # 栏位词本身即号码标签；只在右侧或正下方取号码，不猜无标签数字。
            if re.fullmatch(r"(?:4\s*D|DAQ)\s*(?:DLN?|LN?|N(?:O\.?|UMBER)?)?\s*[:.]?", text):
                key = "id_number"
            else:
                continue
        x1, y1, x2, y2 = label.location
        # 优先同行右列，其次标签正下方（垂直堆叠版式，实测阿肯色 4AISS/4BEXP
        # 与日期上下排列）；只接受可解析的值，右侧是其他标签行时自然跳过。
        candidates = []
        for row in rows:
            if row is label or row.page != label.page or isinstance(row.location, tuple) is False:
                continue
            left, top, _, bottom = row.location
            height = max(y2 - y1, .008)
            if not (left <= x1 or left < x2 - max(.012, (x2 - x1) * .2) or left - x2 > .13
                    or abs((top + bottom) - (y1 + y2)) / 2 > height * .65):
                candidates.append((left, top, row))
            elif abs(left - x1) <= .05 and y2 - .006 <= top <= y2 + .045:
                candidates.append((x2 + .14, top, row))
        for _, _, row in sorted(candidates, key=lambda item: (item[0], item[1])):
            if value := normalize(key, rules.body(row.text)):
                yield key, value, [label, row]
                break


def normalize(key, text):
    if key in ("first", "last"):
        return text if re.fullmatch(r"[A-Z][A-Z'’\-]*(?: [A-Z][A-Z'’\-]*){0,3}", text) else None
    if key == "id_number":
        return core.normal_value(key, text)
    date = demo.normalize_date_field((text, []))
    return date[0] if date else None


COLUMN2_NAME = re.compile(r"2(?P<sep>[ :]*)(?P<given>[A-Z][A-Z'\-]*(?: [A-Z][A-Z'\-]*){0,3})")


def column2_name(rows):
    """栏 2 与名同行时取姓名：允许 2 与名连写，姓氏是栏 2 正上方同列纯字母行。

    实测德州正面 OCR 把「2JORDANALEXIS」粘成一个词、姓氏行缺少栏号 1；
    只有姓名两行都能定位才返回，供持证人归属与姓/名/中间名使用。
    名区整词粘连（如 2JORDANALEXIS）时仍可确认持证人，但首名/中间名保持为空。
    """
    for row in rows:
        if not isinstance(row.location, tuple):
            continue
        match = COLUMN2_NAME.fullmatch(rules.body(row.text))
        if not match:
            continue
        words = match["given"].split()
        # 无分隔符时：多词行的首词至少 3 个字母；整词粘连需至少 6 个字母。
        # 借此排除「2ND FLOOR」这类普通行。
        if not match["sep"]:
            if len(words) == 1 and len(words[0]) < 6:
                continue
            if len(words[0]) < 3:
                continue
        if not all(normalize("first", word) for word in words):
            continue
        x1, _, _, y1 = row.location
        above = [other for other in rows if other is not row and other.page == row.page
                 and isinstance(other.location, tuple)
                 and abs(other.location[0] - x1) <= .06 and .005 <= y1 - other.location[1] <= .045
                 and re.fullmatch(r"[A-Z][A-Z'\-]{2,}", rules.body(other.text).strip(" .:"))]
        if not above:
            continue
        surname_row = min(above, key=lambda item: item.location[1])
        surname = rules.body(surname_row.text).strip(" .:")
        if surname != match["given"]:
            return match["given"], row, surname, surname_row
    return None


def driver_details(rows, original):
    """已识别的加州正面读取个人栏；地址须与持证人同列并止于出生日期栏。"""
    if original.get("jurisdiction"):
        yield "id_state", *original["jurisdiction"]
    given = {"first": {}, "last": {}}
    column2 = column2_name(rows)
    for row in rows:
        text = rules.body(row.text)
        for key, label in (("first", r"FN|FIRST NAME"), ("last", r"LN|LAST NAME")):
            if match := re.fullmatch(r"(?:" + label + r")[ :]+(.+)", text):
                if value := normalize(key, match[1]):
                    given[key][value] = [row]
        # 阿肯色等版式：栏号 1 与姓氏连写（实测 1NOONER）。仅接受纯字母尾段，
        # 门牌号和日期行不会误入。
        if match := re.fullmatch(r"1(?P<last>[A-Z][A-Z'\-]{2,})", text):
            if value := normalize("last", match["last"]):
                given["last"][value] = [row]
        # 北卡/德州等版式：栏号 2 与名字同行（实测 2 ERIC VERNON、2JORDANALEXIS），
        # 姓名行本身即证据；栏 2 行正上方同列的人名行是姓氏（实测 CAHOON、MORENO）。
        # 名/中间名按词拆分；姓氏与名字都带原件行证据。
        if column2 and row is column2[1]:
            given_text, given_row, surname, surname_row = column2
            words = given_text.split()
            if len(words) == 1:
                # 名区整词粘连时只能确认持证人；不猜首名/中间名，姓氏仍带原件行。
                yield "last", surname, [surname_row]
            else:
                yield "first", words[0], [given_row]
                yield "middle", " ".join(words[1:]), [given_row]
                yield "last", surname, [surname_row]
        for match in FRONT_DETAILS.finditer(text):
            key = match.lastgroup
            value = match[key]
            yield key, re.sub(r"\D", "", value) if key == "height" else value, [row]
        # 编号详情标签与值分框：右侧同排优先（实测德州 15SEX→F、18EYES→BRO 各占独立框），
        # 其次正下方同列（实测阿肯色 15SEX/16HGT/18EYES 标签行与值行上下排列）。
        # 值形态须通过各字段校验；不按顺序猜值。
        detail = re.fullmatch(r"(?:\d{1,2}\s*)?(SEX|HGT|WGT|EYES?|HAIR)", text)
        if detail and isinstance(row.location, tuple):
            x1, _, x2, y2 = row.location
            right = [other for other in rows if other is not row and other.page == row.page
                     and isinstance(other.location, tuple)
                     and x2 - .015 <= other.location[0] <= x2 + .12
                     and abs((other.location[1] + other.location[3]) - (row.location[1] + y2)) / 2 <= .012]
            below = [other for other in rows if other is not row and other.page == row.page
                     and isinstance(other.location, tuple)
                     and abs(other.location[0] - x1) <= .05 and y2 - .006 <= other.location[1] <= y2 + .03]
            for other in (sorted(right, key=lambda item: item.location[0]) +
                          sorted(below, key=lambda item: item.location[1])):
                value = rules.body(other.text).strip(" .:")
                if detail[1] == "SEX" and re.fullmatch(r"[MFX]", value):
                    yield "sex", value, [row, other]
                    break
                if detail[1] == "HGT" and re.fullmatch(r"[3-8][\s'’-]*(?:0\d|1[01])[\"”]?", value):
                    yield "height", re.sub(r"\D", "", value), [row, other]
                    break
                if detail[1] == "WGT" and re.fullmatch(r"\d{2,3}(?:\s*LBS?)?", value):
                    yield "weight", re.sub(r"\D", "", value), [row, other]
                    break
                if detail[1] in ("EYES", "EYE") and value in EYE_CODES:
                    yield "eyes", value, [row, other]
                    break
    for key, choices in given.items():
        if len(choices) == 1:
            value, refs = next(iter(choices.items()))
            yield key, value, refs
    # 栏 1 与姓连写、紧邻下一行是无栏号粘连名（实测 1STEWART / ERICAASHLEY）。
    for row in rows:
        if not isinstance(row.location, tuple):
            continue
        tag = re.fullmatch(r"1([A-Z][A-Z'\-]{2,})", rules.body(row.text))
        if not tag:
            continue
        below = [other for other in rows if other.page == row.page and isinstance(other.location, tuple)
                 and abs(other.location[0] - row.location[0]) <= .06
                 and -.005 < other.location[1] - row.location[3] <= .05
                 and re.fullmatch(r"[A-Z][A-Z'\-]{5,}", rules.body(other.text))]
        if below:
            given_row = min(below, key=lambda item: item.location[1])
            holder = rules.body(given_row.text) + " " + tag[1]
            yield "holder", holder, [row, given_row]
            break
    holder = original.get("holder")
    indexed = [(row, rules.body(row.text)) for row in rows]
    birth_rows = [row for key, _, refs in core.labeled(rows, {"dob": core.DOB}) for row in refs]
    for index, (row, text) in enumerate(indexed):
        labeled = re.match(r"^(?:RESIDENCE ADDRESS|ADDRESS|8)(?:\s*[:.]\s*|\s+)(?=\d)", text)
        # 栏号 8 与门牌连写（实测阿肯色 8454…）：无法区分是栏号+门牌还是整串门牌。
        # 作为标签式地址行处理，两种读法都产出候选，由冲突逻辑转人工对照原件。
        # 两种粘连形态：8+门牌+空格+街道（阿肯色 8454 TIMBER…）与 8+门牌+方向字母（北卡 8319EMAIN ST）。
        glued = None if labeled else (re.match(r"^8(?=\d{3,}\s+[A-Z])", text) or re.match(r"^8(?=\d{3,}[A-Z])", text))
        if not labeled and not glued:
            # 版式无地址标签时需要持证人栏上下文；标签式地址行不依赖持证人。
            if not holder or not isinstance(row.location, tuple) or not any(
                isinstance(ref.location, tuple) and ref.page == row.page and
                0 < row.location[1] - ref.location[1] <= .07 and abs(row.location[0] - ref.location[0]) <= .06
                for ref in holder[1]
            ) or not any(isinstance(ref.location, tuple) and ref.page == row.page and
                         0 < ref.location[1] - row.location[1] <= .1 and abs(row.location[0] - ref.location[0]) <= .06
                         for ref in birth_rows):
                continue
        if labeled or glued:
            streets = [text[1:]] if glued else [text[labeled.end():]]
            if glued:
                streets.append(text)  # 整串读法：门牌号本身以 8 开头。
        else:
            streets = [text]
        for street in streets:
            if full := core.FULL_ADDRESS.fullmatch(street):
                yield "person_address", address_value(*full.groups()), [row]
                continue
            if not (re.fullmatch(core.ADDRESS_STREET, street) and street[0].isdigit() and isinstance(row.location, tuple)):
                continue
            # 门牌行与城市行垂直堆叠（实测阿肯色紧贴零间距）：同列正下方最近行作为
            # 城市州邮编行；单元行并入街道后继续找城市。拆不开时保持待复核。
            x1, _, _, y2 = row.location
            below = [other for other in rows if other is not row and other.page == row.page
                     and isinstance(other.location, tuple)
                     and abs(other.location[0] - x1) <= .05 and y2 - .006 <= other.location[1] <= y2 + .04]
            unit_row = city_row = city = unit = None
            street_candidate = street
            for other in sorted(below, key=lambda item: item.location[1])[:2]:
                text_below = rules.body(other.text).strip()
                if unit_row is None and city_row is None and re.fullmatch(core.ADDRESS_UNIT, text_below):
                    unit_row = other
                    unit = text_below
                    street_candidate += ", " + text_below
                    continue
                city_row, city = other, text_below
                break
            if city_row is None:
                continue
            refs = [row] + ([unit_row] if unit_row else []) + [city_row]
            if not re.fullmatch(core.ADDRESS_CITY, city):
                # 城市州邮编被 OCR 连写且分隔符漂移（实测阿肯色 CITY/ST.ZIP-ZIP4）：
                # 把 / 、 . 归一为空格后按 城市名+两字州+5 位邮编 拆分，容忍邮编补四；
                # 拆不开时保持待复核。
                normalized = re.sub(r"[/.,]+", " ", city)
                if compact := re.fullmatch(r"([A-Z][A-Z .'-]{1,55}?)[,\s]*([A-Z]{2})\s*(\d{5})(?:[\s-]?\d{1,4})?", normalized):
                    city = f"{compact.group(1).strip()}, {compact.group(2)} {compact.group(3)}"
            if re.fullmatch(core.ADDRESS_CITY, city):
                yield "person_address", address_value(street_candidate, city), refs


def address_value(street, city):
    return street.rstrip(" ,") + ", " + re.sub(r",\s*", ", ", city)


def match_details(front, fields, record, *, strict_number=False):
    """用条码州和号码配对唯一正面；已知姓名、日期矛盾一律判冲突。"""
    primary = front.get("id_number", set())
    primary_keys = {value.lstrip("0") if value.isdigit() else value for value in primary}
    record_key = record["id_number"].lstrip("0") if record["id_number"].isdigit() else record["id_number"]
    if strict_number and primary and primary_keys != {record_key}:
        return "conflict"
    expected_state = (fields.get("id_state") or ("",))[0]
    if record.get("state") and expected_state and record["state"] != expected_state:
        return "conflict"
    name = " ".join(record.get(key, "") for key in ("first", "middle", "last"))
    holder = fields.get("holder", ("",))[0]
    have_names = holder and record.get("first") and record.get("last")
    name_matches = bool(have_names and person_key(name) == person_key(holder))
    comparisons = [(values, record.get(key)) for key in ("dob", "issue", "expiry")
                   if (values := ({fields[key][0]} if key in fields else front.get(key, set()))) and record.get(key)]
    if any(len(values) != 1 or value not in values for values, value in comparisons):
        return "conflict" if name_matches or record_key in primary_keys else "unmatched"
    if primary_keys == {record_key}:
        if have_names and not name_matches:
            # 姓名 OCR 跨行错位时，号码加出生日期及至少一项证件日期仍可确认同一件。
            strong_dates = (front.get("dob") == {record.get("dob")} and
                            any(record.get(key) == fields[key][0]
                                for key in ("issue", "expiry") if key in fields))
            return "matched" if strong_dates else "conflict"
        return "matched"
    corroborated = (name_matches and front.get("dob") == {record.get("dob")} and
                    any(record.get(key) == fields[key][0] for key in ("issue", "expiry") if key in fields))
    if corroborated:
        return "conflict" if primary else "matched"
    return "unmatched"


def barcode_details(record):
    """仅对已配对结果提供白名单字段；地址、牌照号码等均有条码区域证据。"""
    for key in ("first", "last", "middle"):
        if record.get(key) not in (None, "NONE", "N/A", "UNAVAIL") and (value := normalize("first", record[key])):
            yield key, value
    if (value := record.get("id_class", "")) and re.fullmatch(r"[A-Z]", value):
        yield "id_class", value
    if sex := {"1": "M", "2": "F", "3": "X"}.get(record.get("sex")):
        yield "sex", sex
    if re.fullmatch(r"\d{3} IN", record.get("height", "")):
        feet, inches = divmod(int(record["height"][:3]), 12)
        if 3 <= feet <= 8:
            yield "height", f"{feet}{inches:02}"
    if record.get("eyes") in EYE_CODES:
        yield "eyes", record["eyes"]
    street, city, zip_code = (record.get(key, "") for key in ("street", "city", "zip"))
    if (re.fullmatch(core.ADDRESS_STREET, street) and street[0].isdigit()
            and re.fullmatch(r"[A-Z][A-Z .'-]{1,55}", city)
            and (postal := re.fullmatch(r"(\d{5})(?:-?(\d{4}))?", zip_code))):
        unit = record.get("unit", "")
        if not unit or re.fullmatch(core.ADDRESS_UNIT, unit):
            street = ", ".join(part for part in (street, unit) if part)
            # 印刷地址可能只印前五位邮编，按共同精度比较。
            yield "person_address", address_value(street, f"{city}, {record['state']} {postal[1]}")


def aamva_fields(payload):
    """读取标准 DAQ 和可用的签发辖区。识别器可能以文字转义返回分隔符。"""
    record = aamva_record(payload)
    return (record["id_number"], record.get("state")) if record else None


def aamva_record(payload, *, require_header=True):
    """只解析标准元素，不保留条码原文。重复且不一致的值不参与归属。"""
    text = re.sub(r"<(?:LF|CR|RS)>", "\n", payload, flags=re.I)
    if len(text) > 4000 or (require_header and not re.search(r"\bANSI\s+\d{6}", text[:80])):
        return None
    # ANSI 子文件头末尾的 DL 或 ID 可能与第一个数据元素粘在同一行。
    text = re.sub(r"(?m)(\bANSI[^\r\n]*\d(?:DL|ID))(?=DAQ)", r"\1\n", text, count=1)
    elements = {}
    for line in re.split(r"[\r\n\x1e\x1d]+", text.upper()):
        if line[:3] in BARCODE_CODES and (value := line[3:].strip(" :.\t")):
            elements.setdefault(BARCODE_CODES[line[:3]], set()).add(value)
    if any(len(elements.get(key, ())) > 1 for key in ("id_number", "state", "last", "first", "dob", "issue", "expiry")):
        return None
    record = {key: next(iter(values)) for key, values in elements.items() if len(values) == 1}
    if not re.fullmatch(r"[A-Z0-9]{6,18}", record.get("id_number", "")):
        return None
    for key in ("dob", "issue", "expiry"):
        value = core.normal_value("dob", record.get(key, ""))
        if value:
            record[key] = value
        else:
            record.pop(key, None)
    return record


def barcode(path, retries=False, *, include_record=False):
    """从本机图片解码 PDF417 并定位。方向及低对比预处理坐标回映到原件。"""
    if path.suffix.lower() not in IMAGES:
        return None
    try:
        import numpy as np
        from PIL import Image, ImageOps
        import zxingcpp

        with Image.open(path) as src:
            if src.width * src.height > 16_000_000:
                return None
            image = np.asarray(ImageOps.exif_transpose(src).convert("RGB"))

        def variants(variant):
            yield variant
            gray = Image.fromarray(variant).convert("L")
            yield np.asarray(gray)
            if not retries:
                return
            contrast = ImageOps.autocontrast(gray)
            yield np.asarray(contrast)
            if variant.shape[0] * variant.shape[1] * 4 <= 16_000_000:
                enlarged = contrast.resize(
                    (gray.width * 2, gray.height * 2), Image.Resampling.LANCZOS)
                yield np.asarray(enlarged)
                yield np.asarray(enlarged.point(lambda value: 255 if value > 160 else 0))
                yield np.asarray(enlarged.point(lambda value: 255 if value < 160 else 0))

        for angle in range(4 if retries else 1):
            variant = np.ascontiguousarray(np.rot90(image, angle))
            candidates = {}
            for prepared in variants(variant):
                height, width = prepared.shape[:2]
                for result in zxingcpp.read_barcodes(
                        prepared, formats=zxingcpp.BarcodeFormat.PDF417):
                    if not (record := aamva_record(result.text)):
                        continue
                    pos = result.position
                    corners = (pos.top_left, pos.top_right, pos.bottom_left, pos.bottom_right)
                    points = [unrotate(p.x / width, p.y / height, angle) for p in corners]
                    xs, ys = zip(*points)
                    box = (max(0, min(xs)), max(0, min(ys)), min(1, max(xs)), min(1, max(ys)))
                    if box[0] < box[2] and box[1] < box[3]:
                        candidates[tuple(sorted(record.items()))] = demo.Region("", 1, box)
            if len(candidates) > 1:
                return None
            if candidates:
                values, region = next(iter(candidates.items()))
                record = dict(values)
                result = (record["id_number"], region, record.get("state"))
                return (*result, record) if include_record else result
    except (ImportError, OSError, ValueError, RuntimeError):
        pass
    return None


def unrotate(x, y, angle):
    return ((x, y), (1 - y, x), (1 - x, 1 - y), (y, 1 - x))[angle]


def inspect(doc, path):
    """只在明显证件背面或未分类图片尝试条码；正面沿用已识别版式和阻塞。"""
    if doc["kind"] == "license":
        candidates = {}
        for key, value, refs in front_fields(doc["rows"]):
            candidates.setdefault(key, {})[value] = refs
        for key, choices in candidates.items():
            if len(choices) != 1:
                continue
            value, refs = next(iter(choices.items()))
            if key in ("issue", "expiry"):
                doc["fields"].setdefault(key, (value, refs))
            elif key in ("id_number", "dob"):
                doc["_" + key] = (value, refs)
        last, first = candidates.get("last", {}), candidates.get("first", {})
        if not last and len(first) == 1:
            _, first_refs = next(iter(first.items()))
            last = surname_above(doc["rows"], first_refs)
        if "holder" not in doc["fields"] and len(last) == len(first) == 1:
            surname, last_refs = next(iter(last.items()))
            given, first_refs = next(iter(first.items()))
            if given != surname:
                doc["fields"]["holder"] = (given + " " + surname, first_refs + last_refs)
        if "holder" not in doc["fields"]:
            # 北卡/德州等版式：栏号 2 与名字同行，正上方同列人名行为姓氏
            # （实测 2 ERIC VERNON + CAHOON、2JORDANALEXIS + MORENO）。
            # 姓与名都位于可定位行，组成持证人供归属校验。
            found = column2_name(doc["rows"])
            if found:
                given_text, given_row, surname, surname_row = found
                doc["fields"]["holder"] = (given_text + " " + surname, [given_row, surname_row])
        if "_id_number" not in doc:
            # 仅接受完整 DL 号标签；不将无标签序号当证件号码。
            for row in doc["rows"]:
                value = re.fullmatch(r"(?:4\s*D\s*)?(?:DL(?:\s*NO\.?)?|LIC(?:ENSE)?\s*NO\.?)\s*[:#.]?\s*(" +
                                     NUMBER_FIELD + r")", rules.body(row.text))
                if value:
                    candidates.setdefault("front_id", {})[value[1]] = [row]
            if len(candidates.get("front_id", {})) == 1:
                doc["_id_number"] = next(iter(candidates["front_id"].items()))
    elif doc["kind"] in ("license_back", "other", "image_unclassified"):
        capability = barcode_capability()
        if capability != "available":
            if doc["kind"] == "license_back":
                doc["barcode_status"] = capability
            return
        decoded = barcode(path, retries=doc["kind"] == "license_back", include_record=True)
        if decoded:
            doc["kind"] = "license_back"
            doc["_id_number"] = (decoded[0], [decoded[1]])
            doc["_issuer"] = decoded[2]
            doc["_barcode_record"] = decoded[3]
            doc["barcode_status"] = "decoded"
        elif doc["kind"] == "license_back":
            doc["barcode_status"] = "not_read"


def inspect_cached_back(doc):
    """用背面本身可定位的 AAMVA 栏建立配对候选，歧义值留待人工。"""
    encoded = [(rules.body(row.text).strip(), row) for row in doc["rows"]]
    encoded = [(text, row) for text, row in encoded if text[:3] in BARCODE_CODES]
    record = aamva_record("\n".join(text for text, _ in encoded), require_header=False)
    if not record or not {"first", "last", "dob"} <= record.keys():
        return
    number = record["id_number"]
    refs = [row for text, row in encoded if text[:3] == "DAQ" and text[3:].strip(" :.") == number]
    doc["_id_number"] = (number, refs)
    doc["_barcode_record"] = record
    doc["barcode_status"] = "cached_text"


def reread_fused_name(doc, path, ocr):
    """名区被整页 OCR 粘连时的有界局部重读（实测阿肯色 ERYNNASHLEY 两词粘连）。

    仅当栏 1 姓行存在且紧下方名区行是无空格字母词（长度 >= 8）时触发；
    对姓名区域放大 3 倍重读，分出多词才组装持证人，证据行保留原图坐标，
    细分名/中间名仍不可靠拆分，保持待复核。返回局部重读耗时（毫秒），
    未触发或未分出多词返回 None。
    """
    if not path or path.suffix.lower() not in IMAGES or ocr is None:
        return None
    last_row = given_row = None
    for row in doc["rows"]:
        if isinstance(row.location, int):
            continue
        text = rules.body(row.text).strip(" .:")
        if re.fullmatch(r"1[A-Z][A-Z'\-]{2,}", text):
            last_row = row
        elif last_row is not None and given_row is None and row.page == last_row.page \
                and re.fullmatch(r"[A-Z][A-Z'\-]{7,}", text) \
                and abs(row.location[0] - last_row.location[0]) <= .06 \
                and 0 < row.location[1] - last_row.location[1] <= .05:
            given_row = row
    if given_row is None:
        # 德州正面栏 2 与粘连名连写（实测 2JORDANALEXIS），姓氏行可能没有栏号 1；
        # 只在栏 2 行正上方同列存在纯字母行时，才把该行当作姓氏行。
        for row in doc["rows"]:
            if isinstance(row.location, int):
                continue
            text = rules.body(row.text).strip(" .:")
            if not re.fullmatch(r"2[A-Z][A-Z'\-]{7,}", text) or not isinstance(row.location, tuple):
                continue
            above = [other for other in doc["rows"] if other is not row and other.page == row.page
                     and isinstance(other.location, tuple)
                     and abs(other.location[0] - row.location[0]) <= .06
                     and 0 < row.location[1] - other.location[1] <= .05
                     and re.fullmatch(r"[A-Z][A-Z'\-]{2,}", rules.body(other.text).strip(" .:"))]
            if above:
                given_row, last_row = row, min(above, key=lambda item: item.location[1])
            break
    if last_row is None or given_row is None:
        return None
    surname = rules.body(last_row.text).strip(" .:")
    surname = surname[1:] if surname.startswith("1") else surname
    started = time.perf_counter()
    try:
        import numpy as np
        from PIL import Image, ImageOps
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source)
        width, height = image.size
        # 横向加宽裁剪：过窄的裁剪会压扁字距导致重读仍连读（实测需名区外留白）。
        x1 = max(0, int((min(last_row.location[0], given_row.location[0]) - .03) * width))
        y1 = max(0, int((last_row.location[1] - .012) * height))
        x2 = min(width, int((max(last_row.location[2], given_row.location[2]) + .32) * width))
        y2 = min(height, int((given_row.location[3] + .012) * height))
        crop = image.crop((x1, y1, x2, y2)).resize(((x2 - x1) * 3, (y2 - y1) * 3), Image.LANCZOS)
        result, _ = ocr(crop)
    except (OSError, ValueError):
        return None
    elapsed = int((time.perf_counter() - started) * 1000)
    words = []
    gy1, gy2 = given_row.location[1], given_row.location[3]
    for item in result or []:
        box, text = (item[1], item[0]) if isinstance(item[0], str) else (item[0], item[1])
        try:
            top = (box[0][1] / 3 + y1) / height
            bottom = (box[2][1] / 3 + y1) / height
        except (TypeError, IndexError):
            continue
        if (top + bottom) / 2 < gy1 - .004 or (top + bottom) / 2 > gy2 + .004:
            continue
        for word in rules.body(text).split():
            if re.fullmatch(r"[A-Z][A-Z'\-]{1,20}", word):
                words.append(word)
    if len(words) < 2:
        return None
    given = " ".join(words)
    if given == surname:
        return None
    region = demo.Region("", 1, (x1 / width, y1 / height, x2 / width, y2 / height))
    doc["fields"]["holder"] = (given + " " + surname, [last_row, given_row, region])
    return elapsed


def surname_above(rows, given_refs):
    """印刷栏目 2 之上紧邻栏目中，窄的独立栏号框可定位姓氏槽位。"""
    if len(given_refs) != 2:
        return {}
    label, given = given_refs
    if isinstance(label.location, int) or not re.fullmatch(r"2[.: ]*", rules.body(label.text)):
        return {}
    lx, ly, _, _ = label.location
    gx, gy, _, _ = given.location
    same_page = [row for row in rows if row.page == label.page and not isinstance(row.location, int)]
    tags = [row for row in same_page if abs(row.location[0] - lx) <= .015 and
            .009 < ly - row.location[1] < .037 and row.location[2] - row.location[0] < .023 and len(row.text.strip()) <= 2]
    names = [row for row in same_page if abs(row.location[0] - gx) < .027 and
             .009 < gy - row.location[1] < .037 and normalize("last", rules.body(row.text))]
    if len(tags) == len(names) == 1 and abs(tags[0].location[1] - names[0].location[1]) < .010:
        return {rules.body(names[0].text): [tags[0], names[0]]}
    return {}
