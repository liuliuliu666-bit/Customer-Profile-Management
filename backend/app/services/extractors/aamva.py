"""AAMVA DL/ID card field codes.

Every US state follows the AAMVA card design standard, so the printed field
identifiers are the most portable thing on the card: ``1``/``2`` for names,
``4d`` for the licence number, ``3``/``4b``/``4a`` for the dates, ``8`` for the
address, ``15``-``19`` for the physical description, and the alphanumeric
``DCS``/``DAC``/``DBB``... elements printed by newer cards.

Parsing by code instead of by layout is what makes one extractor work across
states: the visual arrangement can be anything, the codes cannot.

Reference: AAMVA DL/ID Card Design Standard (2026 edition), Appendix data
element list (DCS, DAC, DAD, DAG/DAH/DAI/DAJ/DAK, DAQ, DBB, DBD, DBA, DBC,
DAU, DAW, DAY, DCF, DCG ...).
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from backend.app.services.extractors._base import Candidate, add
from backend.app.services.extractors._normalize import canonical_person_name, person_name_ok

# code -> (field key, value kind)
CODE_FIELDS: Dict[str, tuple] = {
    # ---- names ----
    "1": ("person.last_name", "name"),
    "DCS": ("person.last_name", "name"),
    "2": ("person.first_name", "name"),
    "DAC": ("person.first_name", "name"),
    "DCT": ("person.first_name", "name"),  # legacy combined given names
    "DAD": ("person.middle_name", "name"),
    # ---- dates ----
    "3": ("person.dob", "date"),
    "DBB": ("person.dob", "date"),
    "4A": ("person.id_issue_date", "date"),
    "DBD": ("person.id_issue_date", "date"),
    "4B": ("person.id_expiry_date", "date"),
    "DBA": ("person.id_expiry_date", "date"),
    # ---- document ----
    "4D": ("person.id_number", "id"),
    "DAQ": ("person.id_number", "id"),
    "5": ("person.document_discriminator", "dd"),
    "DCF": ("person.document_discriminator", "dd"),
    "9": ("person.id_class", "class"),
    "DAR": ("person.id_class", "class"),
    # ---- physical description ----
    "15": ("person.sex", "sex"),
    "4C": ("person.sex", "sex"),
    "DBC": ("person.sex", "sex"),
    "16": ("person.height", "height"),
    "DAU": ("person.height", "height"),
    "17": ("person.weight", "weight"),
    "DAW": ("person.weight", "weight"),
    "DAX": ("person.weight", "weight"),
    "18": ("person.eyes", "eyes"),
    "DAY": ("person.eyes", "eyes"),
    # ---- address parts (combined later) ----
    "8": ("person.address", "address"),
    "DAG": ("person.address", "address"),
}

STATE_CODE_FIELDS = {"DAJ": "state", "DAK": "zip", "DAI": "city", "DAH": "address2", "DCG": "country"}

CODE_ORDER = sorted(list(CODE_FIELDS) + list(STATE_CODE_FIELDS), key=len, reverse=True)
CODE_RE = re.compile(
    r"^\s*(" + "|".join(re.escape(c) for c in CODE_ORDER) + r")[ .:#()\-]*\s*(.*)$",
    re.I,
)
DATE_RE = re.compile(r"(?<!\d)(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})(?!\d)")
DATE_COMPACT_RE = re.compile(r"(?<!\d)(\d{2})(\d{2})(\d{4})(?!\d)")
MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


def _iso(value: str) -> str:
    v = (value or "").strip().upper()
    m = DATE_RE.search(v)
    if m:
        return f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.search(r"(\d{1,2})\s*([A-Z]{3})[A-Z]*\s*(\d{4})", v)
    if m and m.group(2) in MONTHS:
        return f"{int(m.group(3)):04d}-{MONTHS[m.group(2)]:02d}-{int(m.group(1)):02d}"
    # AAMVA prints dates as MMDDCCYY for US jurisdictions.
    m = DATE_COMPACT_RE.search(v)
    if m:
        return f"{int(m.group(3)):04d}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return ""


def _height(value: str) -> str:
    v = (value or "").strip().upper()
    m = re.search(r"(\d{3})\s*IN", v)          # AAMVA: inches, e.g. "073 in"
    if m:
        inches = int(m.group(1))
        return f"{inches // 12}'{inches % 12:02d}\""
    m = re.search(r"(\d{1,2})\s*(?:FT|'|-)\s*(\d{1,2})", v)
    if m:
        return f"{int(m.group(1))}'{int(m.group(2)):02d}\""
    return ""


def _weight(value: str) -> str:
    v = (value or "").strip().upper()
    m = re.search(r"(\d{2,3})\s*(?:LB|LBS)?", v)
    return f"{m.group(1)} LB" if m else ""


def _sex(value: str) -> str:
    v = (value or "").strip().upper()
    if v.startswith("1") or v == "M":
        return "M"
    if v.startswith("2") or v == "F":
        return "F"
    return ""


def _looks_like_value(kind: str, value: str) -> bool:
    v = (value or "").strip()
    if not v:
        return False
    if kind == "date":
        return bool(_iso(v))
    if kind == "height":
        return bool(_height(v))
    if kind == "weight":
        return bool(re.match(r"^\d{2,3}\b", v))
    if kind == "sex":
        return bool(re.fullmatch(r"[12MF]", v[:1].upper()))
    if kind == "eyes":
        return bool(re.fullmatch(r"[A-Z]{3}", v))
    if kind == "class":
        return bool(re.fullmatch(r"[A-Z]{1,2}", v))
    if kind == "id":
        compact = re.sub(r"\s+", "", v)
        return bool(re.fullmatch(r"[A-Z0-9][A-Z0-9*\-]{4,24}", compact))
    if kind == "dd":
        return bool(re.fullmatch(r"[A-Z0-9]{6,24}", v))
    if kind == "address":
        return bool(re.match(r"^\d", v)) or bool(re.search(r"[A-Z]{2}\s*\d{5}", v))
    return True


def _is_code_line(value: str) -> bool:
    return bool(CODE_RE.match(value or ""))


def scan_codes(rows: List[str]) -> Dict[str, str]:
    """Collect ``code``/``value`` pairs printed on the card.

    Only values printed on the code's own line are taken, plus the alphanumeric
    ``DCx`` elements whose value may sit on the next line.  Numeric codes
    (``1``, ``4d``, ``8``) are never matched to a later line: on a photographed
    card those lines are just as likely to be a hologram or another field, and the
    layout-aware extractor in ``identity.py`` already covers them.
    """
    found: Dict[str, str] = {}
    pending: List[str] = []
    for row in rows:
        m = CODE_RE.match(row)
        if m:
            code = m.group(1).upper()
            # A decoded barcode may also appear as a bare long line such as
            # ``25042Y17525950901``.  That starts with "2" but is not the AAMVA
            # printed field code 2 (given name); accepting it corrupts the name.
            if code.isdigit() and re.fullmatch(r"[A-Z0-9]{10,}", row.strip(), re.I):
                continue
            tail = re.sub(r"^(?:DLN|DL|D L|LIC|LICENSE|ID|NO|NUMBER)[ .:#]*", "",
                          m.group(2).strip(" .:()"), flags=re.I)
            field = CODE_FIELDS.get(code) or STATE_CODE_FIELDS.get(code)
            if code == "1":
                # Ohio prints a combined "1,2" label; OCR often yields
                # 1.2SANTELER, where the 2 is another field code, not surname.
                tail = re.sub(r"^2[ .:]*", "", tail)
            if tail.upper() in {
                "LAST NAME", "LAST NAM", "FIRST NAME", "GIVEN NAME", "MIDDLE NAME",
                "CARDHOLDER ADDRESS", "ADDRESS",
            }:
                tail = ""
            if not tail:
                if code.startswith("D"):
                    pending.append(code)
                    if len(pending) > 6:
                        pending.pop(0)
                continue
            kind = CODE_FIELDS[code][1] if code in CODE_FIELDS else ""
            if kind and not _looks_like_value(kind, tail):
                continue
            if kind == "id":
                tail = re.sub(r"\s+", "", tail).upper()
            found.setdefault(code, tail)
            continue
        for code in list(pending):
            kind = CODE_FIELDS[code][1] if code in CODE_FIELDS else ""
            if (kind and _looks_like_value(kind, row)) or code in STATE_CODE_FIELDS:
                found.setdefault(code, row.strip())
                pending.remove(code)
                break
    return found


def extract(text: str, base_confidence: float, side: str = "front") -> List[Candidate]:
    if side != "front":
        return []
    rows = [re.sub(r"\s+", " ", ln).strip() for ln in (text or "").splitlines() if ln.strip()]
    codes = scan_codes(rows)
    # Decoded PDF417 sometimes puts the first DAQ element inside one long ANSI
    # line instead of on its own row: ...IDDAQY1752595DCSRUSSELL...
    if "DAQ" not in codes and "ANSI" in (text or "").upper():
        compact = re.sub(r"\s+", "", (text or "").upper())
        m = re.search(
            r"(?:ID)?DAQ([A-Z0-9*\-]{5,24}?)(?=DCS|DDEN|DAC|DDFN|DAD|DDGN|DBD|DBB|DBA|DBC|DAU|DAY|DAG|$)",
            compact,
        )
        if m:
            codes["DAQ"] = m.group(1)
    if not codes:
        return []

    cands: List[Candidate] = []

    def put(key: str, value: str, penalty: float = 0.05) -> None:
        if value:
            add(cands, key, value, base_confidence - penalty)

    # ---- names ----
    last = re.sub(r"^(?:1|DCS)[ .:]*", "", codes.get("1") or codes.get("DCS") or "").strip()
    first = re.sub(
        r"^(?:2|DAC|DCT)[ .:]*", "",
        codes.get("2") or codes.get("DAC") or codes.get("DCT") or "",
    ).strip()
    middle = (codes.get("DAD") or "").strip()
    if "," in last:  # "SMITH, JOHN A" printed under one code
        head, _, tail = last.partition(",")
        last, first = head.strip(), (tail.strip() or first)
    if last or first:
        full = canonical_person_name(f"{first} {middle} {last}".strip())
        if full and last and first:
            put("person.full_name", full)
        if last:
            put("person.last_name", last.title())
        if first:
            put("person.first_name", first.title())
        if middle:
            put("person.middle_name", middle.title())

    # ---- dates / document / physical description ----
    put("person.dob", _iso(codes.get("3") or codes.get("DBB") or ""))
    put("person.id_issue_date", _iso(codes.get("4A") or codes.get("DBD") or ""))
    put("person.id_expiry_date", _iso(codes.get("4B") or codes.get("DBA") or ""))
    put("person.id_number", (codes.get("4D") or codes.get("DAQ") or "").strip(), 0.02)
    put("person.document_discriminator", (codes.get("5") or codes.get("DCF") or "").strip())
    put("person.id_class", (codes.get("9") or codes.get("DAR") or "").strip())
    put("person.sex", _sex(codes.get("15") or codes.get("4C") or codes.get("DBC") or ""))
    put("person.height", _height(codes.get("16") or codes.get("DAU") or ""))
    put("person.weight", _weight(codes.get("17") or codes.get("DAW") or codes.get("DAX") or ""))
    put("person.eyes", (codes.get("18") or codes.get("DAY") or "").strip())

    # ---- address ----
    street = (codes.get("8") or codes.get("DAG") or "").strip()
    street2 = (codes.get("DAH") or "").strip()
    city = (codes.get("DAI") or "").strip()
    state = (codes.get("DAJ") or "").strip()
    zip_code = (codes.get("DAK") or "").strip()
    if not city and not state:
        # "8 123 MAIN ST, SPRINGFIELD, IL 62704" — the whole address under code 8
        m = re.match(r"^(.*?),?\s*([A-Z][A-Z .'\-]{1,30}),\s*([A-Z]{2})\s*(\d{5}(?:-\d{4})?)$",
                     street, re.I)
        if m:
            street, city, state, zip_code = m.group(1), m.group(2), m.group(3), m.group(4)
    parts = [p for p in (street, street2, city) if p]
    tail = " ".join(x for x in (state, zip_code) if x)
    if tail:
        parts.append(tail)
    if len(parts) >= 2:
        put("person.address", ", ".join(parts), 0.06)
    name_keys = {"person.full_name", "person.first_name", "person.middle_name",
                 "person.last_name", "witness.full_name"}
    cands = [c for c in cands
             if c.field_key not in name_keys or person_name_ok(c.value)]
    return cands
