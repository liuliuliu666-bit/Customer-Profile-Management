"""Value normalization and fuzzy comparison.

OCR output is noisy (e.g. `86414 WOODROW AVE`, `MO 631212`).  Every extractor
emits normalized values through this module, and the merge step uses the
equivalence helpers to reconcile the same field coming from several documents.
"""
from __future__ import annotations

import difflib
import re
from datetime import date
from typing import Tuple

MONTHS = {
    "JANUARY": 1, "FEBRUARY": 2, "MARCH": 3, "APRIL": 4, "MAY": 5, "JUNE": 6,
    "JULY": 7, "AUGUST": 8, "SEPTEMBER": 9, "OCTOBER": 10, "NOVEMBER": 11,
    "DECEMBER": 12, "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "SEPT": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}

STATE_NAMES = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR",
    "CALIFORNIA": "CA", "COLORADO": "CO", "CONNECTICUT": "CT", "DELAWARE": "DE",
    "FLORIDA": "FL", "GEORGIA": "GA", "HAWAII": "HI", "IDAHO": "ID",
    "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS",
    "KENTUCKY": "KY", "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD",
    "MASSACHUSETTS": "MA", "MICHIGAN": "MI", "MINNESOTA": "MN",
    "MISSISSIPPI": "MS", "MISSOURI": "MO", "MONTANA": "MT", "NEBRASKA": "NE",
    "NEVADA": "NV", "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ",
    "NEW MEXICO": "NM", "NEW YORK": "NY", "NORTH CAROLINA": "NC",
    "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK", "OREGON": "OR",
    "PENNSYLVANIA": "PA", "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC",
    "SOUTH DAKOTA": "SD", "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT",
    "VERMONT": "VT", "VIRGINIA": "VA", "WASHINGTON": "WA",
    "WEST VIRGINIA": "WV", "WISCONSIN": "WI", "WYOMING": "WY",
    "DISTRICT OF COLUMBIA": "DC", "PUERTO RICO": "PR",
}
STATE_CODES = set(STATE_NAMES.values())

STREET_ABBR = {
    "STREET": "ST", "AVENUE": "AVE", "ROAD": "RD", "DRIVE": "DR",
    "BOULEVARD": "BLVD", "LANE": "LN", "COURT": "CT", "PLACE": "PL",
    "CIRCLE": "CIR", "TERRACE": "TER", "PARKWAY": "PKWY", "HIGHWAY": "HWY",
    "TRAIL": "TRL", "SQUARE": "SQ", "ALLEY": "ALY", "WAY": "WAY",
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
    "NORTHEAST": "NE", "NORTHWEST": "NW", "SOUTHEAST": "SE", "SOUTHWEST": "SW",
}

UNIT_ABBR = {
    "#": "UNIT", "STE": "UNIT", "SUITE": "UNIT", "UNIT": "UNIT",
    "APT": "UNIT", "APARTMENT": "UNIT", "RM": "ROOM", "ROOM": "ROOM",
}

LABEL_NOISE = re.compile(
    r"\b(street address|city|state|zip|may not use|po box|address|name)\b", re.I
)
PERSON_SUFFIXES = re.compile(
    r"\b(SOLE MBR|SOLE MEMBER|SOLE PROPRIETOR|MEMBER|MANAGER|ORGANIZER|OWNER|"
    r"DIRECTOR|OFFICER|PRESIDENT|SECRETARY|TREASURER|JR|SR|II|III|IV)\b\.?",
    re.I,
)


def clean_text(value: str) -> str:
    value = (value or "").replace(" ", " ").replace("’", "'")
    return re.sub(r"[ \t]+", " ", value).strip()


def upper_clean(value: str) -> str:
    return re.sub(r"\s+", " ", clean_text(value)).upper().strip(" ,:;.")


def normalize_company_name(value: str) -> str:
    s = upper_clean(value)
    s = re.sub(r"^\s*(?:\d+[.)]?\s*)", "", s)
    s = re.sub(r"[^A-Z0-9&.,' -]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .,-")
    return s


def strip_person_noise(value: str) -> str:
    s = upper_clean(value)
    s = re.sub(r"^%\s*", "", s)
    s = PERSON_SUFFIXES.sub(" ", s)
    s = re.sub(r"[^A-Z .,'\-一-鿿]", " ", s)
    return re.sub(r"\s+", " ", s).strip(" .,-")


def parse_person_name(value: str) -> Tuple[str, str, str]:
    """Return (first, middle, last) from a wide range of name layouts."""
    s = strip_person_noise(value)
    if not s:
        return "", "", ""
    if "," in s:
        last, rest = s.split(",", 1)
        last = last.strip()
        tokens = [t for t in re.split(r"\s+", rest.strip()) if t]
    else:
        tokens = [t for t in re.split(r"\s+", s) if t]
        last = tokens.pop() if tokens else ""
    tokens = [t for t in tokens if t not in {"JR", "SR", "II", "III", "IV"}]
    first = tokens[0] if tokens else ""
    middle = " ".join(tokens[1:]) if len(tokens) > 1 else ""
    return first, middle, last


#: 文件正文里的结构性词汇，绝不是人名的一部分（章程/董事名册常被误读）。
PERSON_NAME_STOPWORDS = {
    "MEETING", "MEETINGS", "PLACE", "SHAREHOLDERS", "SHAREHOLDER", "REGISTERED",
    "OFFICE", "AGENT", "THE", "ALL", "SHALL", "BE", "HELD", "CUSTODIAN",
    "BONDED", "MERCHANDISE", "CARRIERS", "FREIGHT", "FORWARDERS", "PART",
    "CFR", "INCLUDES", "DIRECTORS", "DIRECTOR", "CORPORATION", "COMPANY",
    "BYLAWS", "ARTICLE", "SECTION", "STOCK", "SHARES", "ADDRESS", "PHONE",
    "EMAIL", "NOTICE", "STATE", "COUNTY", "CITY", "STREET", "AVENUE",
}


def person_name_ok(value: str) -> bool:
    """Reject prose/IDs misread as a person name (digits, long words, prose words)."""
    text = (value or "").strip()
    if not text or len(text) > 60:
        return False
    tokens = text.split()
    if not 1 <= len(tokens) <= 4:
        return False
    for index, token in enumerate(tokens):
        clean = token.strip(".,")
        if len(clean) == 1:
            # 允许中间名首字母（JANE Q DOE）和中文单字姓（王），
            # 但 "N" / "I" 这种整名人名一定是 MRZ 误读。
            middle = 0 < index < len(tokens) - 1
            if not (middle or re.fullmatch(r"[\u4e00-\u9fff]", clean)):
                return False
        if not re.fullmatch(r"[A-Za-z\u4e00-\u9fff][A-Za-z\u4e00-\u9fff'\-]{0,19}", clean):
            return False
        if clean.upper() in PERSON_NAME_STOPWORDS:
            return False
    return True


def canonical_person_name(value: str) -> str:
    first, middle, last = parse_person_name(value)
    return " ".join(p for p in (first, middle, last) if p).strip()


def name_signature(value: str) -> Tuple[str, str, str]:
    return parse_person_name(value)


def names_equivalent(a: str, b: str) -> bool:
    # A filing often keeps only part of the name ("INDIA SATARA" vs
    # "INDIA SATARA LACY"); a full token subset is the same person.
    ta = set(re.findall(r"[A-Z]+", (a or "").upper()))
    tb = set(re.findall(r"[A-Z]+", (b or "").upper()))
    if ta and tb and (ta <= tb or tb <= ta):
        return True

    af, am, al = name_signature(a)
    bf, bm, bl = name_signature(b)
    if not al or not bl:
        return normalize_company_name(a) == normalize_company_name(b)
    if al != bl or af != bf:
        return False
    if not am or not bm:
        return True
    if am == bm:
        return True
    # allow initial vs full middle name
    return bool(am and bm and am[0] == bm[0])


def normalize_email(value: str) -> str:
    s = clean_text(value).lower().strip(" .,;:<>()[]\"'")
    m = re.search(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", s)
    return m.group(0) if m else ""


def normalize_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    return digits


def normalize_ein(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 9:
        return f"{digits[:2]}-{digits[2:]}"
    return re.sub(r"\s+", "", clean_text(value))


def normalize_zip(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    return digits[:5] if len(digits) >= 5 else digits


def normalize_state(value: str) -> str:
    s = upper_clean(value)
    if s in STATE_NAMES:
        return STATE_NAMES[s]
    if s in STATE_CODES:
        return s
    m = re.search(r"\b([A-Z]{2})\b", s)
    return m.group(1) if m and m.group(1) in STATE_CODES else s


def normalize_date(value: str) -> str:
    s = upper_clean(value)
    if not s:
        return ""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return _iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    # 02/10/1991, 02-10-1991, 02/10/91
    m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b", s)
    if m:
        month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if year < 100:
            year += 2000 if year < 50 else 1900
        return _iso(year, month, day)
    # September 22, 2026
    m = re.search(r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2})(?:ST|ND|RD|TH)?,?\s+(\d{4})\b", s)
    if m:
        return _iso(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))
    # 22nd day of September, 2026
    m = re.search(
        r"\b(\d{1,2})(?:ST|ND|RD|TH)?\s+DAY\s+OF\s+(" + "|".join(MONTHS) + r"),?\s+(\d{4})",
        s,
    )
    if m:
        return _iso(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)))
    # 22 September 2026
    m = re.search(r"\b(\d{1,2})\s+(" + "|".join(MONTHS) + r"),?\s+(\d{4})\b", s)
    if m:
        return _iso(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)))
    return ""


def _iso(year: int, month: int, day: int) -> str:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def _street_abbr(token: str) -> str:
    return STREET_ABBR.get(token, token)


def normalize_address(value: str) -> str:
    if not value:
        return ""
    s = clean_text(value)
    s = re.sub(r"\s*\n\s*", ", ", s)
    s = re.sub(r"\s+", " ", s).upper()
    s = re.sub(r"\s*,\s*", ", ", s)
    s = re.sub(r"\.(?=\s|,|$)", "", s)

    state, zip5 = "", ""
    sm = re.search(r"\b([A-Z]{2})\s+(\d{5})(?:-\d{4})?", s)
    if sm and sm.group(1) in STATE_CODES:
        state, zip5 = sm.group(1), sm.group(2)
    else:
        full = re.search(
            r"\b(" + "|".join(STATE_NAMES) + r")\s+(\d{5})(?:-\d{4})?", s
        )
        if full:
            state, zip5, sm = STATE_NAMES[full.group(1)], full.group(2), full
        else:
            zm = re.search(r"\b(\d{5})(?:-\d{4})?\b", s)
            if zm:
                zip5 = zm.group(1)
            nm = re.search(r"\b(" + "|".join(STATE_NAMES) + r")\b", s)
            if nm:
                state = STATE_NAMES[nm.group(1)]

    prefix = s
    if sm:
        prefix = s[: sm.start()].strip(" ,")
    elif zm:
        prefix = s[: zm.start()].strip(" ,")
    prefix = re.sub(r",\s*$", "", prefix)
    parts = [p.strip() for p in prefix.split(",") if p.strip()]
    units: list[str] = []
    if len(parts) > 1:
        street, city = parts[0], parts[-1]
        # "835 FIFTH AVE, SUITE 315, SAN DIEGO" — keep the unit, it matters on forms.
        units = parts[1:-1]
    elif parts:
        # OCR often drops the comma between street and city:
        # "6414 WOODROW AVE SAINT LOUIS" -> street + city
        split = re.match(
            r"^(.*?\b(?:AVE|AVENUE|ST|STREET|RD|ROAD|DR|DRIVE|BLVD|LANE|LN|WAY|"
            r"CT|COURT|PL|PLACE|PKWY|TRL|HWY)\b)\s+(.+)$",
            parts[0],
        )
        if split and re.search(r"\d", split.group(1)):
            street, city = split.group(1), split.group(2)
        else:
            street, city = parts[0], ""
    else:
        street, city = prefix, ""
    if city.upper() == state:
        city = ""
    street = " ".join(_street_abbr(t) for t in street.split())

    bits = [street]
    bits.extend(u for u in units if u)
    if city:
        bits.append(city)
    tail = " ".join(x for x in (state, zip5) if x)
    if tail:
        bits.append(tail)
    return ", ".join(b for b in bits if b)


def address_parts(value: str) -> dict:
    addr = normalize_address(value)
    parts = {"street": "", "units": [], "city": "", "state": "", "zip": ""}
    m = re.search(r"\b([A-Z]{2})\s+(\d{5})$", addr)
    if m:
        parts["state"], parts["zip"] = m.group(1), m.group(2)
        head = addr[: m.start()].strip(" ,")
    else:
        zm = re.search(r"(\d{5})$", addr)
        if zm:
            parts["zip"] = zm.group(1)
            head = addr[: zm.start()].strip(" ,")
        else:
            head = addr
    chunks = [c.strip() for c in head.split(",") if c.strip()]
    if chunks:
        street = chunks[0]
        # 标签与单元号常被 OCR 写在同一街道行；先拆出后，才能和“街道, STE 203”合并。
        inline_unit = re.search(
            r"\s+(#\s*\d+[A-Z]?|(?:STE|SUITE|UNIT|APT|APARTMENT|RM|ROOM)\s*[-:#]?\s*[A-Z0-9-]+)\s*$",
            street,
            re.I,
        )
        inline_value = normalize_unit(inline_unit.group(1)) if inline_unit else ""
        if inline_unit:
            street = street[:inline_unit.start()].rstrip()
        parts["street"] = street
        parts["units"] = [inline_value] if inline_value else []
        parts["units"].extend(normalize_unit(unit) for unit in chunks[1:-1])
    if len(chunks) > 1:
        parts["city"] = chunks[-1]
    return parts


def normalize_unit(value: str) -> str:
    """把常见单元标识统一为 UNIT/ROOM；只用于比较，不改变展示值。"""
    text = re.sub(r"[.,]", " ", upper_clean(value))
    match = re.match(r"^([#A-Z]+)\s*[-:]?\s*(.*)$", text)
    if not match:
        return re.sub(r"\s+", " ", text)
    label, number = UNIT_ABBR.get(match.group(1), match.group(1)), match.group(2)
    return " ".join(item for item in (label, re.sub(r"\s+", " ", number).strip()) if item)


def _street_number(value: str) -> str:
    m = re.match(r"\s*(\d+[A-Z]?)\b", value or "")
    return m.group(1) if m else ""


def _street_name(value: str) -> str:
    return re.sub(r"^\s*\d+[A-Z]?\s+", "", value or "").strip()


def _digits_repairable(a: str, b: str) -> bool:
    if not a or not b:
        return True
    if a == b:
        return True
    if a.endswith(b) or b.endswith(a):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.75


def _fuzzy(a: str, b: str, threshold: float = 0.88) -> bool:
    if a == b:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= threshold


def addresses_equivalent(a: str, b: str) -> bool:
    pa, pb = address_parts(a), address_parts(b)
    if pa["zip"] and pb["zip"] and pa["zip"] != pb["zip"]:
        return False
    if pa["state"] and pb["state"] and pa["state"] != pb["state"]:
        return False
    if pa["city"] and pb["city"] and not _fuzzy(pa["city"], pb["city"]):
        return False
    if not _fuzzy(_street_name(pa["street"]), _street_name(pb["street"]), 0.86):
        return False
    return _digits_repairable(_street_number(pa["street"]), _street_number(pb["street"]))


def normalize_value(kind: str, value: str) -> str:
    if value is None:
        return ""
    dispatch = {
        "company_name": normalize_company_name,
        "person_name": canonical_person_name,
        "email": normalize_email,
        "phone": normalize_phone,
        "ein": normalize_ein,
        "date": normalize_date,
        "address": normalize_address,
        "state": normalize_state,
        "zip": normalize_zip,
        "id_number": lambda v: re.sub(r"\s+", "", upper_clean(v)),
    }
    fn = dispatch.get(kind, upper_clean)
    return fn(value)


def values_equivalent(kind: str, a: str, b: str) -> bool:
    if not a or not b:
        return False
    if kind == "person_name":
        return names_equivalent(a, b)
    if kind == "address":
        return addresses_equivalent(a, b)
    if kind == "phone":
        return re.sub(r"\D", "", a) == re.sub(r"\D", "", b)
    if kind == "email":
        return a.lower() == b.lower()
    if kind in {"company_name", "text"}:
        return normalize_company_name(a) == normalize_company_name(b)
    return upper_clean(a) == upper_clean(b)


def format_phone(value: str) -> str:
    return normalize_phone(value)


def format_address(value: str) -> str:
    return normalize_address(value)


def pretty_value(kind: str, value: str) -> str:
    if not value:
        return ""
    if kind == "date":
        return value
    if kind == "phone":
        return normalize_phone(value)
    return value
