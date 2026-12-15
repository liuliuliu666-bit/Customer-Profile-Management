"""旧版身份抽取器的候选回退与坐标映射。

新版本地解析（front_fields / driver_details）读不出时，对同一套已定位 OCR
行调用迁入的旧 ``identity`` 抽取器，再把每条候选按值 token 映回原始行，供
新版格式、归属与公司主体校验。输入/输出都是已定位证据单元，本模块不读图片。

旧抽取器按文本工作、不持坐标，所以这里承担「值 -> 原始行」的映射。映射找不
到证据行的候选一律丢弃，满足「无可定位证据不自动采纳」。同一原件的行可重复，
调用方去重。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date

from backend.app.services.extractors import identity

# 旧字段键 -> 新短键。
KEY_MAP = {
    "person.full_name": "holder",
    "person.last_name": "last",
    "person.first_name": "first",
    "person.middle_name": "middle",
    "person.dob": "dob",
    "person.id_issue_date": "issue",
    "person.id_expiry_date": "expiry",
    "person.id_number": "id_number",
    "person.id_state": "id_state",
    "person.id_class": "id_class",
    "person.sex": "sex",
    "person.height": "height",
    "person.weight": "weight",
    "person.eyes": "eyes",
    "person.address": "person_address",
}
_DATE_KEYS = {"dob", "issue", "expiry"}
_STREET_SUFFIX = re.compile(r"(?:ST|STREET|AVE|AVENUE|RD|ROAD|DR|DRIVE|LN|LANE|CT|COURT|TRL|TRAIL|"
                            r"BLVD|WAY|PKWY|HWY)\b|(?:ST|AVE|RD|DR|LN|CT|TRL|BLVD)(?=[A-Z0-9])", re.I)
_CITY_ZIP = re.compile(r"^(?P<city>[A-Z][A-Z0-9]{1,40}?)(?P<state>[A-Z]{2})(?P<zip>\d{5,9}(?:-\d{4})?)$")
_STREET_SPLIT = re.compile(r"(?<=[A-Z])(?=APT|STE|UNIT|FL|RM|#|SW|NW|NE|SE|ST|AVE|RD|DR|LN|CT|TRL|BLVD|WAY|\d{1,2}$)")
_STOP = {"DRIVER", "LICENSE", "FLORIDA", "USA", "CDL", "CLASS", "END", "REST", "NONE", "NOT", "FEDERAL",
         "PURPOSES", "DOB", "EXP", "ISS", "SEX", "HGT", "WGT", "EYES", "DONOR", "DUPLICATE"}


def _body(row):
    return re.sub(r"\s*([/.-])\s*", r"\1", unicodedata.normalize("NFKC", row.text).upper())


def _dates(text):
    """修复五位数日期中的插入位（05122/2029 → 05/22/2029）。"""
    return re.sub(r"(?<!\d)(\d{2})\d(\d{2})/(\d{4})(?!\d)", r"\1/\2/\3", text)


def _digits(value):
    return re.sub(r"\D", "", value or "")


def _date_refs(value, rows):
    """日期值按归一后的 MM/DD/YYYY 或数字串回到原始行。"""
    if not value:
        return []
    numbers = _digits(value)
    refs = []
    for row in rows:
        text = _dates(_body(row))
        for match in re.finditer(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", text):
            if f"{int(match.group(3)):04d}{int(match.group(1)):02d}{int(match.group(2)):02d}" == numbers:
                refs.append(row)
                break
    return refs


def _id_refs(value, rows):
    compact = re.sub(r"[^A-Z0-9]", "", value.upper())
    digits = _digits(value)
    refs = []
    for row in rows:
        text = re.sub(r"[^A-Z0-9]", "", _body(row))
        if compact and compact in text:
            refs.append(row)
        elif len(digits) >= 7 and digits in re.sub(r"\D", "", text):
            refs.append(row)
    return refs


def _name_refs(value, rows):
    tokens = [token for token in re.findall(r"[A-Z][A-Z'\-]{1,}", value.upper())]
    refs = []
    for row in rows:
        text = _body(row)
        if any(token in text for token in tokens):
            refs.append(row)
    return refs


def _address_refs(value, rows):
    """街址取门牌行，城市州取对应行；两者都要命中，避免地址错配。"""
    street_part = value.upper().split(",", 1)[0]
    numbers = re.findall(r"(?<![A-Z0-9])(\d{3,7})\s*(?=[A-Z])", street_part)
    street_no = numbers[-1] if numbers else ""
    city = value.split(",")[1].strip().split()[0] if "," in value else ""
    refs, has_city = [], False
    for row in rows:
        text = _body(row)
        if street_no and street_no in text:
            refs.append(row)
        elif city and re.search(r"\b" + re.escape(city) + r"\b", text) and \
                re.search(r"\b[A-Z]{2}\s*\d{5}(?:-\d{4})?\b", text):
            refs.append(row)
            has_city = True
    return refs if refs and (has_city or not city) else []


def _plain_refs(value, rows):
    token = value.upper().strip()
    return [row for row in rows if token and token in _body(row)]


def repair_year(value, today, kind):
    """年份末两位疑似颠倒时纠正（2062←2026）；不可纠正返回 None。

    只用于放行到风险区间内的日期，调用方仍需留下复核标记。
    """
    if not value or len(value) < 4:
        return None
    year = int(value[:4])
    low = today.year - 20 if kind == "expiry" else 1900
    high = today.year + 12 if kind == "expiry" else today.year + 1
    if low <= year <= high:
        return value
    swapped = int(str(year)[:2] + str(year)[2:][::-1])
    return f"{swapped}{value[4:]}" if low <= swapped <= high else None


def _street(row):
    text = _body(row).strip()
    if _city_zip(row):
        return False
    return bool(re.search(r"\d", text)) and (text.startswith("#") or re.search(r"\d{2,}", text)
                                              or _STREET_SUFFIX.search(text)) \
        and len(re.findall(r"[A-Z]", text)) >= 2 and len(text) >= 6


def _city_zip(row):
    text = re.sub(r"[ .,']", "", _body(row)).replace("J", "3")
    return _CITY_ZIP.search(text)


def _layout_address(rows):
    """街址行紧邻城市州邮编行的堆叠版式；只接受两行都成立的一对。"""
    for index in range(len(rows) - 1):
        if not _street(rows[index]):
            continue
        street_rows = [rows[index]]
        cursor = index + 1
        noise = 0
        for below in rows[cursor:cursor + 5]:
            match = _city_zip(below)
            if match:
                street = _STREET_SPLIT.sub(" ", " ".join(_body(row) for row in street_rows).strip())
                city = match["city"].title()
                value = f"{street.title()}, {city} {match['state']} {match['zip'][:5]}"
                return value, [*street_rows, below]
            text = _body(below).strip()
            if re.fullmatch(r"\d{1,2}", text):
                continue
            if _street(below) and len(street_rows) < 3:
                street_rows.append(below)
                continue
            noise += 1
            if noise > 2:
                break
    return None


def _stacked_name(rows):
    """两行单词姓名（如 MARC / JETHRO）紧邻住址上方时拼成持证人。"""
    address = next((row for row in rows if _street(row)), None)
    if address is None:
        return None
    index = rows.index(address)
    words = []
    for row in reversed(rows[max(0, index - 3):index]):
        text = _body(row).strip(" .")
        if re.fullmatch(r"[A-Z][A-Z'\-]{1,20}", text) and text not in _STOP:
            words.append((text, row))
        elif words:
            break
    if len(words) < 2:
        return None
    words.reverse()
    return " ".join(word for word, _ in words), [row for _, row in words]


def _loose_dates(rows, dob):
    """无 4A/4B 编码时，取去掉出生日、修订日后的两枚日期，早的作签发、晚的作到期。"""
    rev_rows = {index for index, row in enumerate(rows) if "REV" in _body(row)}
    seen = {}
    for index, row in enumerate(rows):
        if any(abs(index - near) <= 2 for near in rev_rows):
            continue
        text = _body(row)
        match = re.search(r"(?<!\d)(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4,6})", text)
        if not match:
            # 单斜杠连写日期：``10/192029`` = 10/19/2029。
            match = re.search(r"(?<!\d)(\d{1,2})[/.\-](\d{2})(\d{4})", text)
        if not match:
            continue
        month, day, year = match.groups()
        month = "10" if month == "0" else month.zfill(2)
        year = year[:4]
        value = f"{year}-{month}-{day.zfill(2)}"
        try:
            date.fromisoformat(value)
        except ValueError:
            continue
        if value == dob or value in seen:
            continue
        seen[value] = [row]
    if len(seen) != 2:
        return None
    ordered = sorted(seen.items())
    (start, start_rows), (end, end_rows) = ordered
    if end[:4] == start[:4] or int(end[:4]) - int(start[:4]) > 12:
        return None
    return [(start, start_rows), (end, end_rows)]


def _role_dates(rows):
    """标签与日期横向相邻（标签略低于日期）时按角色绑定，阻止 DOB 冒充到期日。"""
    labels = {
        "issue": re.compile(r"(?:4\s*A.*ISS|DATE OF ISSUE)", re.I),
        "expiry": re.compile(r"(?:4\s*B.*EXP|DATE OF EXPIR)", re.I),
        "dob": re.compile(r"(?:3[ .:]?DOB|DATE OF BIRTH|DOB)", re.I),
    }
    def own_date(label, key):
        matches = list(re.finditer(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)", _dates(_body(label))))
        if not matches:
            return None
        match = matches[-1] if key == "issue" and labels["issue"].search(label.text) and labels["expiry"].search(label.text) else matches[0]
        return f"{match[3]}-{match[1].zfill(2)}-{match[2].zfill(2)}"

    found, dob_rows = {}, set()
    # 先锁定 DOB，避免到期标签把 DOB 值当成到期日。
    for label in rows:
        if not isinstance(label.location, tuple) or not labels["dob"].search(label.text):
            continue
        if value := own_date(label, "dob"):
            found["dob"] = value, [label]
            dob_rows.add(id(label))
            continue
        lx, ly, _, _ = label.location
        boundary = lx + .45
        right_labels = [row.location[0] for row in rows if row is not label and row.page == label.page
                        and isinstance(row.location, tuple) and row.location[0] > lx
                        and abs(row.location[1] - ly) <= .008
                        and any(pattern.search(row.text) for pattern in labels.values())]
        if right_labels:
            boundary = min(right_labels) - .02
        options = []
        for row in rows:
            if row is label or row.page != label.page or not isinstance(row.location, tuple):
                continue
            match = re.search(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)", _dates(_body(row)))
            if match and lx - .01 <= row.location[0] <= boundary and abs(row.location[1] - ly) <= .022:
                options.append((abs(row.location[1] - ly), row, f"{match[3]}-{match[1].zfill(2)}-{match[2].zfill(2)}"))
        if options:
            _, row, value = min(options, key=lambda item: item[0])
            found["dob"] = value, [label, row]
            dob_rows.add(id(row))
    for label in rows:
        if not isinstance(label.location, tuple):
            continue
        key = next((name for name, pattern in labels.items() if pattern.search(label.text)), None)
        if not key or key == "dob":
            continue
        if value := own_date(label, key):
            found[key] = value, [label]
            continue
        lx, ly, _, _ = label.location
        boundary = lx + .45
        right_labels = [row.location[0] for row in rows if row is not label and row.page == label.page
                        and isinstance(row.location, tuple) and row.location[0] > lx
                        and abs(row.location[1] - ly) <= .008
                        and any(pattern.search(row.text) for pattern in labels.values())]
        if right_labels:
            boundary = min(right_labels) - .02
        options = []
        for row in rows:
            if row is label or row.page != label.page or not isinstance(row.location, tuple):
                continue
            text = _dates(_body(row))
            match = re.search(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)", text)
            if not match or not (lx - .01 <= row.location[0] <= boundary):
                continue
            vertical = abs(row.location[1] - ly)
            if vertical <= .022 and not (key in ("issue", "expiry") and id(row) in dob_rows):
                options.append((vertical, row, f"{match[3]}-{match[1].zfill(2)}-{match[2].zfill(2)}"))
        if options:
            _, row, value = min(options, key=lambda item: item[0])
            found[key] = value, [label, row]
    return found


def _locate(key, value, rows):
    if key in _DATE_KEYS:
        return _date_refs(value, rows)
    if key == "id_number":
        return _id_refs(value, rows)
    if key in ("holder", "last", "first", "middle"):
        return _name_refs(value, rows)
    if key == "person_address":
        return _address_refs(value, rows)
    return _plain_refs(value, rows)


def candidates(rows):
    """返回 ``(新短键, 值, 证据行)``；仅保留能定回原行的候选。"""
    if not rows:
        return []
    text = "\n".join(_dates(row.text) for row in rows)
    found = []
    try:
        parsed = identity.extract(text, 0.86, side="front")
    except (ValueError, TypeError):
        return []
    seen = set()
    for candidate in parsed:
        key = KEY_MAP.get(candidate.field_key)
        if not key or not candidate.value:
            continue
        refs = _locate(key, candidate.value, rows)
        if not refs or (key, candidate.value) in seen:
            continue
        seen.add((key, candidate.value))
        found.append((key, candidate.value, refs))
    keys = {key for key, _, _ in found}
    values = {key: value for key, value, _ in found}
    roles = _role_dates(rows)
    for key, value in roles.items():
        # 角色标签的近距离配对优先于普通顺序回退。
        found = [(k, v, refs) for k, v, refs in found if k != key]
        found.append((key, *value))
    if "dob" in roles:
        dob = roles["dob"][0]
        found = [(k, v, refs) for k, v, refs in found
                 if not (k == "expiry" and v == dob and "expiry" not in roles)]
    keys = {key for key, _, _ in found}
    values = {key: value for key, value, _ in found}
    # 头部把 "CDL"/州名混进姓名时，用住址正上方的两行单词姓名替换。
    head = values.get("holder", "").split()
    if head and head[0] in {"CDL", "URA", "CLASS"}:
        stacked = _stacked_name(rows)
        if stacked:
            found = [(key, value, refs) for key, value, refs in found if key not in ("holder", "first", "last")]
            found.append(("holder", stacked[0], stacked[1]))
    # 无签发/到期编码且能稳定配出两枚日期时补角色，避免整组日期丢失。
    if "issue" not in keys or "expiry" not in keys:
        loose = _loose_dates(rows, values.get("dob", ""))
        if loose:
            for key, (value, refs) in zip(("issue", "expiry"), loose):
                if key not in keys:
                    found.append((key, value, refs))
    if "person_address" not in keys:
        layout = _layout_address(rows)
        if layout:
            found.append(("person_address", layout[0], layout[1]))
    return found
