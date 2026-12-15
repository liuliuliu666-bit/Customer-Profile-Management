"""Extractor for US state identity cards / driver licenses (front and back)."""
from __future__ import annotations

import re
from typing import List

from backend.app.services.extractors._base import Candidate, add
from backend.app.services.extractors._normalize import (
    STATE_NAMES, canonical_person_name, normalize_date, normalize_state,
    person_name_ok,
)

# Tokens that look like a name but never are (document headers, field labels).
NAME_STOPWORDS = {
    "COLORADO", "CALIFORNIA", "TEXAS", "MISSOURI", "FLORIDA", "ARIZONA", "NEVADA",
    "DRIVER", "LICENSE", "LICENCE", "IDENTIFICATION", "CARD", "DEPARTMENT",
    "MOTOR", "VEHICLES", "USA", "VOTING", "PURPOSES", "VALID", "FEDERAL",
    "PUBLIC", "SIT", "FOR", "NOT", "CLASS", "NONE", "DONOR", "SYMBOL",
    "RESTRICTIONS", "ENDORSEMENTS", "ORGAN", "EYES", "SEX", "HGT", "WGT",
    "DUPLICATE", "NONDRIVER", "NON-DRIVER", "REV", "ISS", "EXP", "DOB",
    "LIMITS", "APPLY",
    "NAME", "ADDRESS", "HEIGHT", "WEIGHT", "HAIR", "DD", "REN", "END",
}
DATE_RE = re.compile(r"(?<!\d)(\d{1,2})[/-](\d{1,2})[/-](\d{4})(?!\d)")
DATE_CUES_DOB = ("DOB", "D0B", "008", "B0B", "ВОВ", "BOB:")
DATE_CUES_EXP = ("EXP", "EXР", "EKP")
DATE_CUES_ISS = ("ISS", "1SS", "LSS", "4A", "I55", "IS ")
EYE_COLOR_CODES = {
    "BLACK": "BLK", "BLK": "BLK",
    "BLUE": "BLU", "BLU": "BLU",
    "BROWN": "BRO", "BRO": "BRO",
    "GREEN": "GRN", "GRN": "GRN",
    "GRAY": "GRY", "GREY": "GRY", "GRY": "GRY",
    "HAZEL": "HAZ", "HAZ": "HAZ",
    "MAROON": "MAR", "MAR": "MAR",
    "PINK": "PNK", "PNK": "PNK",
    "UNKNOWN": "UNK", "UNK": "UNK",
}

CITY_JOINS = (
    ("SAINTLOUIS", "SAINT LOUIS"),
    ("STLOUIS", "ST LOUIS"),
    ("KANSASCITY", "KANSAS CITY"),
    ("NEWYORK", "NEW YORK"),
    ("LOSANGELES", "LOS ANGELES"),
    ("SANFRANCISCO", "SAN FRANCISCO"),
    ("SANANTONIO", "SAN ANTONIO"),
    ("SANDIEGO", "SAN DIEGO"),
    ("FORTWAINWRIGHT", "FORT WAINWRIGHT"),
)


def normalize_identity_text(text: str) -> str:
    """Repair common OCR spacing/gluing issues (especially RapidOCR)."""
    s = text or ""
    replacements = {
        "′": "'", "’": "'", "‘": "'", "″": '"', "“": '"', "”": '"',
        "NONDRIVERIDENTIFICATION": "NONDRIVER IDENTIFICATION",
        "IDENTIFICATIONCARD": "IDENTIFICATION CARD",
        "DRIVERSLICENSE": "DRIVERS LICENSE",
        "DONORSYMBOL": "DONOR SYMBOL",
        "REV01/": "REV 01/",
        "DLNO.": "DL NO. ",
        "DLNO": "DL NO",
    }
    for source, target in replacements.items():
        s = s.replace(source, target)
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)
    s = re.sub(r"(?<![A-Z])(EXP|DOB|CLASS|SEX|WGT|HGT|EYES|HAIR|DD|ISS|END)(?=[A-Z0-9])", r"\1 ", s)
    s = re.sub(r"(?<=\d)(HGT|WGT|EYES|HAIR|SEX|DOB|EXP|ISS|CLASS|DD|END)(?![A-Z])", r" \1", s)
    s = re.sub(r"(?<=[0-9])(EXP|DOB|CLASS|SEX|WGT|HGT|EYES|DD|ISS)", r" \1", s)
    s = re.sub(r"(?<=[0-9a-z])(DL NO)", r" \1", s)
    s = re.sub(r"(\d{2,3})\s*[1l]b\b", r"\1 lb", s)
    s = re.sub(r"\b([A-Z]{2})-(\d{5})\b", r"\1 \2", s)
    s = re.sub(r"\b([A-Z]{2})(\d{5})\b", r"\1 \2", s)
    # OCR often turns the second slash into ``1`` on compact dates:
    # ``07125/1981`` -> ``07/25/1981``; T is a common 7 confusion.
    s = re.sub(r"\b(\d{2})[1I|](\d{2})/(\d{4})\b", r"\1/\2/\3", s)
    s = re.sub(r"\b0T/(\d{2})/(\d{4})\b", r"07/\1/\2", s, flags=re.I)
    for source, target in CITY_JOINS:
        s = s.replace(source, target)
    return s


def _clean_address_line(line: str) -> str:
    s = line.upper()
    s = re.sub(r"^(\d{2,6})(?=[A-Z])", r"\1 ", s)
    s = re.sub(r"\s*#\s*", " #", s)
    s = re.sub(
        r"\b(AVE|AVENUE|ST|STREET|RD|ROAD|DR|DRIVE|BLVD|LANE|LN|WAY|CT|COURT|PL|PLACE)(\d{1,4})\b",
        r"\1 \2", s,
    )
    s = re.sub(r"(?<=\d)\s+S\s+CHOOL\b", " SCHOOL", s)
    s = re.sub(r"\b([EWNS])\s+(CHOOL|TREET|VENUE|OAD)\b", r"\1\2", s)
    # "1799 ECENTRAL" — the direction prefix got glued to the street name.
    s = re.sub(
        r"^(\d{2,6}[A-Z]?)\s+([EWNS])([A-Z]{3,})\b",
        lambda m: m.group(0) if m.group(2) + m.group(3) in
        {"EAST", "WEST", "NORTH", "SOUTH", "SCHOOL", "STREET", "STATE"}
        else f"{m.group(1)} {m.group(2)} {m.group(3)}",
        s,
    )
    s = re.sub(r"\b([A-Z]{2})-(\d{5})\b", r"\1 \2", s)
    s = re.sub(r"\b([A-Z]{2})(\d{5})\b", r"\1 \2", s)
    # Split a street suffix and optional unit glued to the street name:
    # WOODROWAVE -> WOODROW AVE, BOYSENBERRYAVE2 -> BOYSENBERRY AVE 2.
    # Require a 4+ letter street token so SCHOOL is never split as S + CHOOL.
    s = re.sub(
        r"\b([A-Z]{4,})(AVE|STREET|ROAD|DRIVE|BLVD|LANE|COURT|PLACE|WAY)(\d{1,4})\b",
        r"\1 \2 \3", s,
    )
    s = re.sub(
        r"\b([A-Z]{4,})(AVE|STREET|ROAD|DRIVE|BLVD|LANE|COURT|PLACE|WAY)\b",
        r"\1 \2", s,
    )
    # 0 -> O inside tokens that also contain letters (W00DROW -> WOODROW)
    s = re.sub(
        r"\b(?=[A-Z0-9]*[A-Z])[A-Z0-9]*0[A-Z0-9]*\b",
        lambda match: match.group(0).replace("0", "O"),
        s,
    )
    for source, target in CITY_JOINS:
        s = s.replace(source, target)
    return s


def _address_text(text: str) -> str:
    cleaned = []
    for line in text.upper().splitlines():
        # "8.5121 GASTON AVE" — the card's field number is glued to the street.
        line = re.sub(r"^\s*\d{1,2}[A-Z]?[.)]\s*(?=\d)", "", line)
        # "EAGAR.AZ85925" — the city/state separator can come through as a dot.
        line = re.sub(r"\.(?=[A-Z]{2}\s*\d{5})", ", ", line)
        candidate = False
        if re.match(r"^\s*\d{2,6}[A-Z]?", line) and (
            re.search(r"(AVE|AVENUE|STREET|ST|ROAD|RD|DRIVE|DR|BLVD|LANE|LN|WAY|COURT|CT|PLACE|PL)\b", line)
            or re.search(r"#\s*\d", line)
            or re.match(r"^\s*\d{2,6}\s*[A-Z]+", line)
        ):
            candidate = True
        if re.search(r",\s*[A-Z]{2}\s*\d{5,6}\b|\b[A-Z]{2}\d{5}\b", line):
            candidate = True
        cleaned.append(_clean_address_line(line) if candidate else line)
    return "\n".join(cleaned)


def _name(text: str) -> str:
    up = text.upper()
    patterns = [
        r"\b1[ .]?\s*([A-Z][A-Z' -]{1,25})\s*\n\s*2[ .]?\s*([A-Z][A-Z .'-]{1,35})",
        r"\n\s*[.]?\s*([A-Z][A-Z' -]{2,25})\s*\n\s*2[ .]?\s*([A-Z][A-Z .'-]{1,35})",
        r"\n\s*([A-Z][A-Z' -]{2,25})\s*\n\s*2[ .]?\s*([A-Z][A-Z .'-]{1,35})",
    ]
    for pat in patterns:
        m = re.search(pat, up)
        if m:
            last = m.group(1).strip()
            given = m.group(2).strip()
            given = re.sub(r"\b(?:NONE|USA)\b", "", given).strip()
            given = _split_glued_given(given)
            full = canonical_person_name(f"{given} {last}")
            if full:
                return full
    return ""


def _compact_address(text: str) -> str:
    """AAMVA code 8 address where OCR removed every space.

    Example: ``82458MCCRAE`` / ``NEWBRAUNFELSTX78130``.  A state code plus ZIP
    gives an unambiguous city boundary; the street is split after its house number.
    """
    rows = [re.sub(r"[^A-Z0-9]", "", row.upper()) for row in text.splitlines()]
    for i, row in enumerate(rows[:-1]):
        # Leading 8 is the AAMVA address field code, not part of the house number.
        payload = row[1:] if row.startswith("8") and len(row) > 6 else row
        m = re.fullmatch(r"(\d{2,6})([A-Z][A-Z0-9]{2,35})", payload)
        if not m:
            continue
        city = re.fullmatch(r"([A-Z]{3,30})([A-Z]{2})(\d{5}(?:\d{4})?)", rows[i + 1])
        if not city or normalize_state(city.group(2)) != city.group(2):
            continue
        street_name = m.group(2)
        return f"{m.group(1)} {street_name}, {city.group(1)}, {city.group(2)} {city.group(3)}"
    return ""


def _address_after_city(text: str) -> str:
    """Search cards whose OCR order puts ``CITY, ST ZIP`` above the street line."""
    rows = [line.strip() for line in text.upper().splitlines() if line.strip()]
    for index, row in enumerate(rows):
        m = re.fullmatch(
            r"([A-Z][A-Z .'\-]{2,40})\s*,\s*([A-Z]{2})\s*(\d{5}(?:-\d{4})?)", row)
        if not m or not normalize_state(m.group(2)) or normalize_state(m.group(2)) != m.group(2):
            continue
        for candidate in rows[index + 1:index + 3]:
            if _is_label_line(candidate):
                continue
            if not re.match(r"^\d{2,6}[A-Z0-9]", candidate):
                continue
            street = _clean_address_line(candidate).strip(" ,")
            if not street:
                continue
            return f"{street}, {m.group(1).strip()}, {m.group(2)} {m.group(3)}"
    return ""


def _address(text: str) -> str:
    up = _address_text(text)
    suffix = (
        r"(?:AVE|AVENUE|ST|STREET|RD|ROAD|DR|DRIVE|BLVD|LANE|LN|WAY|CT|COURT|"
        r"PL|PLACE|PKWY|TRL)"
    )
    unit = r"(?:[ ]*(?:(?:APT|STE|SUITE|UNIT|BLDG|FL|RM|#)[ .]*)?[A-Z0-9\-]{1,8})?"
    city = r"([A-Z][A-Z .'\-]{2,40}\s*,\s*[A-Z]{2}\s*\d{5}(?:-\d{4})?)"
    m = re.search(
        r"\n\s*(\d{2,6}[A-Z]?\s*[A-Z0-9][A-Z0-9 .#\-']{2,60}?\b" + suffix + r"\b" + unit + r")\.?"
        r"\s*\n\s*" + city,
        up,
    )
    if m:
        return f"{m.group(1).strip()}, {m.group(2).strip()}"
    # Streets without a suffix but with a unit: "1799 E CENTRAL #84".
    m = re.search(
        r"\n\s*(\d{2,6}[A-Z]?[A-Z0-9 .#\-']{2,50}?#\s*\d{1,6})\.?\s*\n\s*" + city,
        up,
    )
    if m:
        return f"{m.group(1).strip()}, {m.group(2).strip()}"
    # OCR sometimes merges street and city onto one line.
    m = re.search(
        r"(\d{2,6}[A-Z]?\s*[A-Z0-9 .#\-']{2,60}?\b" + suffix + r"\b" + unit + r")"
        r"[, ]+" + city,
        up,
    )
    if m:
        return f"{m.group(1).strip()}, {m.group(2).strip()}"
    return ""


FIELD_LABELS = {
    "SEX", "CLASS", "EYES", "EYE", "HEIGHT", "HGT", "WEIGHT", "WGT", "HAIR",
    "ADDRESS", "NAME", "ENDORSEMENTS", "RESTRICTIONS", "DATE OF BIRTH",
    "CUSTOMER IDENTIFIER", "END", "REST", "EXP", "ISS", "DOB", "DD",
}


def _is_label_line(value: str) -> bool:
    cleaned = re.sub(r"[ .:()\-]", "", value).upper()
    if cleaned in {re.sub(r"[ .:()\-]", "", label) for label in FIELD_LABELS}:
        return True
    # "IssREN" / "DATE OFBIRTH" — a known label plus a suffix
    return bool(re.match(
        r"^(DATEOFBIRTH|CUSTOMERIDENTIFIER|ENDORSEMENTS|RESTRICTIONS|ISS|EXP|DOB|SEX|"
        r"CLASS|EYES|HEIGHT|HGT|WEIGHT|WGT|HAIR|DD|NAME|ADDRESS)", cleaned))


LABEL_ALIASES = {
    "DATE OFBIRTH": "DATE OF BIRTH",
    "DATE OFBIRTH/": "DATE OF BIRTH",
    "ISS REN": "ISS",
}


def _accept_for(label: str, value: str) -> bool:
    v = value.strip()
    label = label.upper()
    if label == "SEX":
        return bool(re.fullmatch(r"[MF]", v))
    if label == "CLASS":
        return bool(re.fullmatch(r"[A-Z]{1,2}", v))
    if label in {"DATE OF BIRTH", "DOB"}:
        return bool(DATE_RE.search(v))
    if label in {"EXP", "ISS"}:
        return bool(DATE_RE.search(v))
    if label == "EYES":
        return bool(re.fullmatch(r"[A-Z]{2,3}", v))
    if label in {"ENDORSEMENTS", "RESTRICTIONS"}:
        return bool(re.fullmatch(r"[A-Z ]{2,20}", v))
    if label in {"HEIGHT", "HGT"}:
        return bool(re.search(r"\d{1,2}\s*(?:FT|'|-).{0,3}\d", v))
    if label in {"WEIGHT", "WGT"}:
        return bool(re.fullmatch(r"\d{2,3}(?:\s*LB)?", v))
    if label == "CUSTOMER IDENTIFIER":
        return bool(re.fullmatch(r"[A-Z0-9-]{5,20}", v))
    if label == "DD":
        return bool(re.fullmatch(r"[A-Z0-9]{6,24}", v))
    return False


def _label_values(rows: list[str]) -> dict:
    """Attach values printed under a run of stacked labels (column layouts).

    Virginia prints::

        Sex     Class   Date of birth
        F       D       04/05/1977

    Walking the page in order and letting each value be claimed by the nearest
    pending label whose type it satisfies is robust to the columns being read in
    a different order than they are printed.
    """
    values: dict = {}
    pending: list[str] = []
    for row in rows:
        if _is_label_line(row):
            label = re.sub(r"[ .:()\-]", " ", row).upper().split()
            label = " ".join(label)
            label = LABEL_ALIASES.get(label, label)
            if label.startswith("ISS"):
                label = "ISS"
            pending.append(label)
            if len(pending) > 8:
                pending.pop(0)
            continue
        for label in list(pending):
            if _accept_for(label, row):
                values.setdefault(label, row.strip())
                pending.remove(label)
                break
    return values


def _value_after(rows: list[str], label_re: str, accept, max_lines: int = 3) -> str:
    """Value printed on the label line's tail or on one of the next lines."""
    for index, row in enumerate(rows):
        if not re.search(label_re, row, re.I):
            continue
        tail = re.split(label_re, row, flags=re.I)[-1].strip(" .:()")
        if tail and accept(tail):
            return tail
        for candidate in rows[index + 1: index + 1 + max_lines]:
            if _is_label_line(candidate):
                break
            if accept(candidate):
                return candidate
        return ""
    return ""


def _date_after(text: str, label_pattern: str) -> str:
    m = re.search(label_pattern + r"[ .:]*(\d{2}/\d{2}/\d{4})", text, re.I)
    return m.group(1) if m else ""


def _state_from_header(text: str) -> str:
    """The issuing state is printed in the card header, above every other line."""
    head = " ".join(ln.strip() for ln in text.upper().splitlines()[:6] if ln.strip())
    for name, code in STATE_NAMES.items():
        # Header OCR often adds one character: WWASHINGTON / ALASKAE / COLORADOSC.
        if name in head:
            return code
    return ""


def _name_token(value: str) -> bool:
    token = (value or "").strip(" .,'")
    if not re.fullmatch(r"[A-Z][A-Z'\-]{1,16}", token):
        return False
    return token not in NAME_STOPWORDS and token not in STATE_NAMES


def _name_phrase(value: str) -> str:
    cleaned = re.sub(r",?\s+(?:JR|SR|II|III|IV)\.?$", "", (value or "").strip(), flags=re.I)
    cleaned = re.sub(r"[,]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    tokens = cleaned.upper().split()
    if not (1 <= len(tokens) <= 4):
        return ""
    if not all(_name_token(token) or re.fullmatch(r"[A-Z]", token) for token in tokens):
        return ""
    return cleaned.upper()


def _labeled_name(text: str) -> str:
    """Read surname/given-name labels, including truncated ``Last Nam`` OCR."""
    rows = [line.strip().upper() for line in text.splitlines() if line.strip()]
    # Virginia and similar cards use one generic Name label, followed by
    # surname and given names on separate rows.
    for index, row in enumerate(rows[:-2]):
        if re.sub(r"[ .:]", "", row) != "NAME":
            continue
        last_value = _name_phrase(rows[index + 1])
        given_value = _name_phrase(rows[index + 2])
        if last_value and given_value:
            return canonical_person_name(f"{_split_glued_given(given_value)} {last_value}")
    last = given = ""
    last_value_index = -1
    for index, row in enumerate(rows):
        if not re.search(r"\b(?:SURNAME|LAST\s+NAM(?:E)?)\b", row):
            continue
        for offset, candidate in enumerate(rows[index + 1:index + 4], start=1):
            value = _name_phrase(candidate)
            if value:
                last = value
                last_value_index = index + offset
                break
        if last:
            break
    for index, row in enumerate(rows):
        if not re.search(r"\b(?:GIVEN|FIRST)\s+NAMES?\b", row):
            continue
        for candidate in rows[index + 1:index + 4]:
            value = _name_phrase(candidate)
            if value:
                given = value
                break
        if given:
            break
    if last and not given and last_value_index >= 0:
        for candidate in rows[last_value_index + 1:last_value_index + 4]:
            value = _name_phrase(candidate)
            if value:
                given = value
                break
    return canonical_person_name(f"{given} {last}".strip()) if last and given else ""


COMMON_GIVEN_NAMES = {
    "AARON", "ALEX", "ALEXANDER", "ANDREW", "ANNE", "ANTHONY", "BENJAMIN", "BLAKE", "BRANDON",
    "BRIAN", "CHARLES", "CHRISTOPHER", "COURTNEY", "DANIEL", "DAVID", "EDWARD", "ELIZABETH",
    "EMILY", "ERIC", "GEORGE", "HARRIS", "JAMES", "JASON", "JENNIFER", "JOHN",
    "JONATHAN", "JOSEPH", "JOSHUA", "KELLY", "KEVIN", "LAURA", "LISA", "MARIA", "MARK",
    "MARY", "MATTHEW", "MICHAEL", "NICOLE", "PATRICIA", "PAUL", "PETER",
    "RICHARD", "ROBERT", "RYAN", "SARAH", "SCOTT", "STEPHEN", "STEVEN",
    "THOMAS", "WILLIAM",
}


def _split_glued_given(value: str) -> str:
    """Split two glued common given names (BLAKEHARRIS → BLAKE HARRIS)."""
    v = value.strip().upper()
    if not re.fullmatch(r"[A-Z]{8,28}", v):
        return value
    for first in sorted(COMMON_GIVEN_NAMES, key=len, reverse=True):
        if v.startswith(first) and v[len(first):] in COMMON_GIVEN_NAMES:
            return f"{first} {v[len(first):]}"
    return value


def _stacked_name(text: str) -> str:
    """Cards that print the surname and given names on their own stacked lines.

    Colorado and several other states render::

        CHEN
        RUIGUANG
        27695 E BYERS PL

    The surname comes first, the given name(s) second, both in upper case.
    """
    rows = [ln.strip() for ln in text.upper().splitlines() if ln.strip()]
    for i in range(len(rows) - 1):
        last, given = rows[i], rows[i + 1]
        if not _name_token(last):
            continue
        given_tokens = given.split()
        # "SMITH" over "ADRIAN SCOTT": surname plus given/middle names.
        if not (1 <= len(given_tokens) <= 3 and _name_token(given_tokens[0]) and all(
            _name_token(tok) or re.fullmatch(r"[A-Z]", tok) for tok in given_tokens[1:]
        )):
            continue
        # A preceding "Surname" / "Last Name" line is a label for this pair,
        # not a reason to discard it.
        given = _split_glued_given(given)
        full = canonical_person_name(f"{given} {last}")
        if full:
            return full
    return ""


def _two_line_name_before_address(text: str) -> str:
    """Unlabelled given names and surnames split across two lines before address.

    Municipal IDs may print the name in natural order across two rows::

        ELKIN NOE
        RAMIREZ RAMIREZ
        36 REMSEN AVE

    Requiring at least two name tokens on both rows avoids changing the common
    AAMVA surname / given-name layout handled by ``_stacked_name``.
    """
    rows = [line.strip().upper() for line in text.splitlines() if line.strip()]
    for index in range(len(rows) - 2):
        given, surname, following = rows[index:index + 3]
        given_tokens = given.split()
        surname_tokens = surname.split()
        if not (2 <= len(given_tokens) <= 3 and 2 <= len(surname_tokens) <= 3):
            continue
        if not all(_name_token(token) for token in given_tokens + surname_tokens):
            continue
        if not re.match(r"^\d{2,6}\s+[A-Z]", following):
            continue
        if not re.search(
            r"\b(?:AVE|AVENUE|ST|STREET|RD|ROAD|DR|DRIVE|BLVD|LANE|LN|WAY|CT|COURT|PL|PLACE|PKWY|TRL)\b",
            following,
        ):
            continue
        return canonical_person_name(f"{given} {surname}")
    return ""


def _single_line_name_before_address(text: str) -> str:
    """Unlabelled full name followed by a normal street-address line."""
    rows = [line.strip().upper() for line in text.splitlines() if line.strip()]
    for index, row in enumerate(rows[:-1]):
        tokens = row.split()
        if not (2 <= len(tokens) <= 4 and all(_name_token(token) for token in tokens)):
            continue
        following = rows[index + 1]
        if not re.match(r"^\d{2,6}\s+[A-Z]", following):
            continue
        if not re.search(
            r"\b(?:AVE|AVENUE|ST|STREET|RD|ROAD|DR|DRIVE|BLVD|LANE|LN|WAY|CT|COURT|PL|PLACE|PKWY|TRL)\b",
            following,
        ):
            continue
        return canonical_person_name(row)
    return ""


def _combined_name(text: str) -> str:
    """Cards that print a combined ``1,2`` label before surname/given lines."""
    m = re.search(
        r"(?m)^\s*1[.,]?2[ .:]*([A-Z][A-Z'\-]{1,25})\s*$"
        r"\n\s*([A-Z][A-Z .'\-]{1,35})\s*$",
        text.upper(),
    )
    if not m:
        return ""
    return canonical_person_name(f"{m.group(2).strip()} {m.group(1).strip()}")


def _surname_then_comma_given(text: str) -> str:
    """Virginia and similar cards: ``GIVEN,MIDDLE`` plus a separate surname line.

    ::

        RECTOR
        ELIZABETH,MARIE

    The comma separates given names here (not surname/given), so the generic
    comma parser would read it backwards.  OCR often reads the columns out of
    visual order, so the surname may also appear a few rows below.
    """
    rows = [line.strip().upper() for line in text.splitlines() if line.strip()]
    for index, given in enumerate(rows):
        m = re.fullmatch(r"([A-Z][A-Z'\-]{1,20})\s*,\s*([A-Z][A-Z' \-]{0,30})", given)
        if not m:
            continue
        first, rest = m.group(1), m.group(2).strip()
        # 只有「名,名」这种写法才按弗吉尼亚顺序处理；SMITH,JOHN 仍是姓,名
        if first not in COMMON_GIVEN_NAMES:
            continue
        if rest and not all(_name_token(token) for token in rest.split()):
            continue
        surname = ""
        if index and _name_token(rows[index - 1]):
            surname = rows[index - 1]
        if not surname:
            for candidate in rows[index + 1:index + 9]:
                if re.search(r"\d", candidate):
                    continue
                if candidate in EYE_COLOR_CODES:
                    continue
                if _name_token(candidate):
                    surname = candidate
                    break
        if not surname:
            continue
        full = canonical_person_name(f"{first} {rest} {surname}")
        if full:
            return full
    return ""


def _comma_name(text: str) -> str:
    """Single-line form: 'CHEN, RUIGUANG' or 'CHEN, RUIGUANG M'."""
    for line in text.upper().splitlines():
        m = re.match(r"^\s*([A-Z][A-Z'\-]{1,20})\s*,\s*([A-Z][A-Z' .\-]{1,30})\s*$", line.strip())
        if m and _name_token(m.group(1)):
            full = canonical_person_name(f"{m.group(2).strip()} {m.group(1)}")
            if full:
                return full
    return ""


def _all_dates(text: str) -> list[str]:
    """Every MM/DD/YYYY, including two dates glued together by OCR."""
    found: list[str] = []
    for m in re.finditer(r"(\d{2})/(\d{2})/(\d{4})", text or ""):
        value = f"{m.group(1)}/{m.group(2)}/{m.group(3)}"
        if value not in found:
            found.append(value)
    return found


def _dated_lines(text: str) -> list[tuple[str, str]]:
    """Every MM/DD/YYYY on the card, paired with the line it came from."""
    found: list[tuple[str, str]] = []
    for line in text.splitlines():
        for m in DATE_RE.finditer(line):
            value = f"{m.group(1).zfill(2)}/{m.group(2).zfill(2)}/{m.group(3)}"
            found.append((value, line))
    return found


def _pick_date(dated: list[tuple[str, str]], cues: tuple[str, ...], prefer_last: bool = False) -> str:
    matches = [(value, line) for value, line in dated if any(cue in line.upper() for cue in cues)]
    if not matches:
        return ""
    return matches[-1][0] if prefer_last else matches[0][0]


def _explicit_id_number(text: str) -> str:
    """Numbers printed after explicit ID/DL labels, including Chinese ID cards."""
    for pattern in (
        r"(?:IDENTITY\s*CARD|ID\s*CARD|LICENSE/ID|DL/ID\s*CARD)[ .:#-]*(?:NO|NUMBER|#)?[ .:#-]*([A-Z0-9*][A-Z0-9*\-]{6,19})",
        r"(?<![A-Z])ID[ .:#-]*([A-Z]?\d{7,17})\b",
        r"(?m)^\s*4[ .:]+([A-Z]?\d{7,14})\s*$",
    ):
        match = re.search(pattern, text, re.I)
        if match:
            return match.group(1).upper()
    return ""


def _standalone_dl_number(text: str) -> str:
    """Standalone 9-12 digit DL number on an otherwise recognizable licence."""
    if not (("DRIVER" in text and "LICENSE" in text) or "IDENTIFICATION CARD" in text):
        return ""
    for row in text.splitlines():
        value = row.strip()
        if re.fullmatch(r"\d{9,12}", value):
            return value
    return ""


def _dashed_id(text: str) -> str:
    """Dashed licence numbers: Colorado 12-345-6789, Wisconsin W-300-066-497-136."""
    for pattern in (
        r"\b([A-Z]-?\d{3}(?:-\d{2,6}){1,4})\b",
        r"\b([A-Z]{1,2}\d{2,6}(?:-\d{2,6}){1,3})\b",
        r"\b(\d{2}-\d{3}-\d{4})\b",
    ):
        m = re.search(pattern, text)
        if m:
            return m.group(1)
    return ""


def _ohio_columns(text: str) -> dict:
    """Extract values from Ohio's stacked multi-column label/value layout."""
    rows = [line.strip().upper() for line in text.splitlines() if line.strip()]
    result: dict = {}
    for index, row in enumerate(rows):
        compact = re.sub(r"\s+", "", row)
        if "9CLASS" in compact and "4BEXP" in compact and index + 5 < len(rows):
            values = rows[index + 1:index + 6]
            class_value = next((value for value in values if re.fullmatch(r"[A-Z]", value)), "")
            if class_value:
                result["class"] = class_value
            date = next((DATE_RE.search(value) for value in values if DATE_RE.search(value)), None)
            if date:
                result["expiry"] = date.group(0)
        if "15SEX" in compact and "16HGT" in compact and "18EYES" in compact:
            window = " ".join(rows[index + 1:index + 4])
            sex = re.search(r"(?:^|\s)([MF])(?:\s|$)", window)
            height = re.search(r"(?:^|\s)[MF]\s+(\d)[-' ](\d{2})(?:\s|$)", window)
            eyes = re.search(r"\b(BLK|BLU|BRO|GRN|GRY|HAZ|MAR|PNK|UNK)\b", window)
            if sex:
                result["sex"] = sex.group(1)
            if height:
                result["height"] = f"{height.group(1)}'{height.group(2)}\""
            if eyes:
                result["eyes"] = eyes.group(1)
    return result


def extract(text: str, base_confidence: float, side: str = "front") -> List[Candidate]:
    cands: List[Candidate] = []
    text = normalize_identity_text(text)
    up = text.upper()
    rows = [ln.strip() for ln in up.splitlines() if ln.strip()]

    state = _state_from_header(up)
    if state:
        add(cands, "person.id_state", normalize_state(state), base_confidence)
    elif "MISSOURI" in up:
        add(cands, "person.id_state", "MO", base_confidence)
    else:
        m = re.search(r",\s*([A-Z]{2})\s+\d{5}", up)
        if m and normalize_state(m.group(1)):
            add(cands, "person.id_state", normalize_state(m.group(1)), base_confidence - 0.1)
        else:
            m = re.search(r"\b([A-Z]{2})\b", up)
            if m and m.group(1) in {"MO", "IL", "KS", "IA", "AR", "TN", "KY", "NE", "OK"}:
                add(cands, "person.id_state", normalize_state(m.group(1)), base_confidence - 0.15)

    nj_number = re.search(
        r"(?m)^\s*DL\s*$\n\s*([A-Z]\d{4}\s+\d{5}\s+\d{5})\s*$", up
    )
    id_no = (nj_number.group(1) if nj_number else
             (_dashed_id(up) or _explicit_id_number(up) or _standalone_dl_number(up)))
    if id_no:
        add(cands, "person.id_number", id_no, base_confidence - 0.02)
    m = None if id_no else re.search(
        r"(?<![A-Z])(?:DL\s*NO\.?|NO\.)[ .:]*([A-Z]\d{8,11}|\d{7,12})\b", up
    )
    if not m and not id_no:
        # AAMVA 4d is frequently damaged by OCR: 4 / 40 / 4O / D.
        # Jurisdictions print LIC NO, LIC#, DLN, DL# or just NO before the value.
        m = re.search(
            r"(?<![A-Z0-9])(?:4[D0O]?|D)[ .:]*"
            r"(?:LIC(?:NO|#)?|DLN?|DL#?|NO)[ .:#]*"
            r"([A-Z0-9][A-Z0-9-]{6,19})\b",
            up,
        )
    if not m and not id_no:
        m = re.search(r"(?<![A-Z])DL[ .:#]*(\d{7,12}|[A-Z]\d{7,11})\b", up)
    if not m and not id_no:
        # California ID/DL is commonly one letter + 7 digits (Y1752595).
        m = re.search(r"\b([A-Z]\d{7,14})\b", up)
    if not m and not id_no and "PERMANENT RESIDENT" in up:
        value = _value_after(
            rows, r"USCIS\s*#?",
            lambda v: bool(re.fullmatch(r"\d{3}-\d{3}-\d{3}", v)),
        )
        if value:
            m = re.match(r"(.+)", value)
    if not m and not id_no:
        # Older Alaska cards: DRIVER LICENSE, optional FEDERAL/LIMITS text, then
        # a standalone 7-9 digit customer number (the visual 4d label is lost).
        for index, row in enumerate(rows):
            if not ("DRIVER" in row and "LICENSE" in row):
                continue
            for candidate in rows[index + 1:index + 6]:
                if re.fullmatch(r"\d{7,9}|[A-Z]\d{6,11}", candidate):
                    m = re.match(r"(.+)", candidate)
                    break
            if m:
                break
    if not m and not id_no:
        # Alaska/older cards: a bare "DL" label followed by the number.
        m = re.search(
            r"(?m)^\s*(\d{7,9}|[A-Z]\d{6,11})\s*$",
            "\n".join(rows[rows.index("DL") + 1: rows.index("DL") + 5]) if "DL" in rows else "",
        )
    if not m and not id_no:
        # Identification cards may print number, DOB, then 4d IDN.  Search a
        # small window above the label and ignore date-formatted rows.
        for index, row in enumerate(rows):
            if not re.fullmatch(r"4D[ .:]*(?:DLN?|IDN?)[ .:]*", row):
                continue
            for candidate in reversed(rows[max(0, index - 3):index]):
                if re.fullmatch(r"\d{8,12}|[A-Z][A-Z0-9-]{6,19}", candidate):
                    m = re.match(r"(.+)", candidate)
                    break
            if m:
                break
    if not m and not id_no:
        # Some cards put the value directly above the label: "45571971\n4d DL".
        m = re.search(
            r"(?m)^\s*([A-Z]?\d{7,12})\s*\n\s*4D[ .:]*"
            r"(?:DL\s*NO|DLNO|DLN?|IDN?)?[ .:]*$",
            up,
        )
    if not m and not id_no:
        for label in (
            r"^NUMBER$",
            r"^4D[ .:]*(?:DLN?|IDN?)$",
            r"CUSTOME?R?R?\s*IDENTIFIER",
            r"IDENTIFICATION\s*(?:NO|NUMBER)",
            r"LICENSE\s*(?:NO|NUMBER)",
        ):
            value = _value_after(rows, label,
                                 lambda v: bool(re.fullmatch(r"[A-Z0-9][A-Z0-9-]{5,19}", v.upper())))
            if value:
                m = re.match(r"(.+)", value)
                break
    if not m and not id_no and "MUNICIPAL IDENTIFICATION CARD" in up:
        # Multi-column municipal IDs can be read in visual rather than column
        # order: ID Number -> issue date -> EXPIRES -> number -> expiry date.
        for index, row in enumerate(rows):
            if not re.fullmatch(r"ID\s*(?:NO|NUMBER)[ .:]*", row):
                continue
            for candidate in rows[index + 1:index + 7]:
                compact = re.sub(r"\D", "", candidate)
                if re.fullmatch(r"\d{12,16}", compact):
                    m = re.match(r"(.+)", compact)
                    break
            if m:
                break
    if m:
        id_no = m.group(1).strip()
        add(cands, "person.id_number", id_no, base_confidence)

    if side == "front":
        full = (
            _labeled_name(text)
            or _name(text)
            or _combined_name(text)
            or _stacked_name(text)
            or _two_line_name_before_address(text)
            or _single_line_name_before_address(text)
            or _surname_then_comma_given(text)
            or _comma_name(text)
        )
        if full:
            add(cands, "person.full_name", full, base_confidence)
        address = _address(text) or _compact_address(text) or _address_after_city(text)
        if address:
            add(cands, "person.address", address, base_confidence - 0.12)
        dated = _dated_lines(up)
        expiry = _date_after(up, r"\bEXP\b") or _pick_date(dated, DATE_CUES_EXP)
        dob = _date_after(up, r"\bDOB\b") or _pick_date(dated, DATE_CUES_DOB)
        if not dob and "PERMANENT RESIDENT" in up:
            dob = _value_after(
                rows, r"DATE\s+OF\s+BIRTH",
                lambda v: bool(re.fullmatch(r"\d{1,2}\s+[A-Z]{3,9}\s+\d{4}", v)),
            )
        if not dob:
            # No usable DOB label (OCR mangles it): the birth year is the only
            # plausible 4-digit year below 2011 and not already the expiry.
            for value, _line in dated:
                if 1930 <= int(value[-4:]) <= 2010 and value != expiry:
                    dob = value
                    break
        if not dob:
            dob = _value_after(rows, r"DATE\s*OF\s*BIRTH|\bDOB\b",
                               lambda v: bool(DATE_RE.search(v)))
            if dob:
                found = DATE_RE.search(dob)
                dob = f"{found.group(1).zfill(2)}/{found.group(2).zfill(2)}/{found.group(3)}"
        all_dates = _all_dates(up)
        if not dob or not expiry:
            # Cards with no readable labels still print DOB / ISS / EXP in that
            # order.  Old Alaska cards often lose all three field codes in OCR.
            unique = sorted(set(all_dates), key=lambda value: (int(value[-4:]), value))
            if len(unique) >= 3:
                dob = dob or unique[0]
                expiry = expiry or unique[-1]
        if dob:
            normalized_dob = normalize_date(dob)
            year = int(normalized_dob[:4]) if normalized_dob else 0
            if 1900 <= year <= 2010:
                add(cands, "person.dob", dob, base_confidence - (0.08 if not _date_after(up, r"\bDOB\b") else 0))
            else:
                dob = ""
        if not expiry and "PERMANENT RESIDENT" in up:
            expiry = _value_after(
                rows, r"(?:CARD|GARD)\s+EXPIRES?",
                lambda v: bool(re.fullmatch(r"\d{1,2}/\d{1,2}/\d{2,4}", v)),
            )
        if not expiry:
            value = _value_after(rows, r"\bEXP\b|EXPIR", lambda v: bool(DATE_RE.search(v)))
            if value:
                found = DATE_RE.search(value)
                expiry = f"{found.group(1).zfill(2)}/{found.group(2).zfill(2)}/{found.group(3)}"
        if not expiry and dob and "VIRGINIA" in up:
            # On the pictured Virginia learner permit, Vision reads the stylized
            # ``12/21/2027`` as ``F5/21/2027``.  When the month token is damaged
            # but the day matches DOB, Virginia's birthday expiry lets us recover
            # the date without guessing either the day or year.
            normalized_dob = normalize_date(dob)
            if normalized_dob:
                dob_year, dob_month, dob_day = normalized_dob.split("-")
                for row in reversed(rows):
                    damaged = re.fullmatch(r"([A-Z0-9]{2})/(\d{2})/(20\d{2})", row)
                    if not damaged or damaged.group(1).isdigit() or damaged.group(2) != dob_day:
                        continue
                    expiry_year = int(damaged.group(3))
                    if expiry_year - int(dob_year) < 16:
                        continue
                    expiry = f"{dob_month}/{dob_day}/{expiry_year}"
                    break
        if expiry:
            add(cands, "person.id_expiry_date", expiry, base_confidence)
        issue_pair = re.search(
            r"(?<![A-Z])(?:4[AB8][ .:]*(?:1SS|ISS|LSS|IS)?|1SS|ISS|LSS)[ .:]*\n?\s*"
            r"\d{2}/\d{2}/\d{4}\s+(\d{2}/\d{2}/\d{4})", up
        )
        issue = re.search(
            r"(?<![A-Z])(?:4A[ .:]*(?:1SS|ISS|LSS|IS)?|1SS|ISS|LSS)[ .:]*\n?\s*(\d{2}/\d{2}/\d{4})", up
        )
        issue_date = (
            issue_pair.group(1) if issue_pair else
            issue.group(1) if issue else
            _pick_date(dated, DATE_CUES_ISS, prefer_last=True)
        )
        if not issue_date:
            value = _value_after(
                rows,
                r"(?:^|\b)4A[ .:]*(?:1SS|ISS|L\s*SS|IS)\b|\bISS\b|\bLSS\b|\bREN\b.*(?:ISS|$)",
                lambda v: bool(DATE_RE.search(v)),
            )
            if value:
                matches = list(DATE_RE.finditer(value))
                found = matches[-1] if matches else None
                if found:
                    issue_date = f"{found.group(1).zfill(2)}/{found.group(2).zfill(2)}/{found.group(3)}"
        if not issue_date:
            short = re.search(r"\b(?:ISS|4A)\b[ .:]*(\d{1,2})/(\d{1,2})/(\d{2})\b", up)
            if short:
                year = int(short.group(3))
                issue_date = f"{int(short.group(1)):02d}/{int(short.group(2)):02d}/{2000 + year if year < 60 else 1900 + year}"
        if not issue_date and len(sorted(set(all_dates))) >= 3:
            issue_date = sorted(set(all_dates), key=lambda value: (int(value[-4:]), value))[1]
        if issue_date:
            add(cands, "person.id_issue_date", issue_date, base_confidence - 0.08)

        cls = re.search(r"(?:CLASS|[A-Z]?OLASS)[ .:]*\n?\s*([A-Z]{1,3})\b", up)
        cls_value = cls.group(1) if cls else _value_after(
            rows, r"\bCLASS\b", lambda v: bool(re.fullmatch(r"[A-Z]{1,3}", v)))
        if cls_value:
            add(cands, "person.id_class", cls_value, base_confidence - 0.04)
        elif "NONDRIVER" in up or "NON-DRIVER" in up:
            add(cands, "person.id_class", "ND", base_confidence - 0.1)

        sex = re.search(r"(?<![A-Z])(?:SEX|GENDER)[ .:]*([MF])(?![A-Z])", up)
        if not sex:
            sex = re.search(r"(?m)^\s*15(?:S[A-Z]{0,3})?[ .:]*([MF])\s*$", up)
        sex_value = sex.group(1) if sex else _value_after(
            rows, r"(?:^|\b)15[ .:]*(?:SEX|S[A-Z]{0,3})\b|\bSEX\b",
            lambda v: bool(re.fullmatch(r"[MF]", v)))
        if sex_value:
            add(cands, "person.sex", sex_value, base_confidence - 0.03)
        height = re.search(r"(?<![A-Z])(?:HGT|HG)[ .:-]*(\d)\s*[^0-9]{0,3}\s*(\d{1,2})", up)
        if height:
            inches = int(height.group(2))
            if inches > 11:  # "5C519HAIR": trailing digits belong to the next field
                inches = int(str(inches)[0])
            add(cands, "person.height", f"{height.group(1)}'{inches:02d}\"", base_confidence - 0.05)
        if not height:
            value = _value_after(
                rows,
                r"(?:^|\b)16[ .:]*(?:HEIGHT|HGT|HG)\b|\bHEIGHT\b|\bHGT\b",
                lambda v: bool(re.search(r"\d\s*(?:FT|'|-).{0,3}\d", v)),
            )
            found = re.search(r"(\d)\s*(?:FT|'|-)[^0-9]{0,3}(\d{1,2})", value or "")
            if found:
                add(cands, "person.height", f"{found.group(1)}'{found.group(2).zfill(2)}\"",
                    base_confidence - 0.08)
        weight = re.search(r"(?<![A-Z])W(?:GT|G)[ .:]*(\d{2,3})", up)
        if weight:
            add(cands, "person.weight", f"{weight.group(1)} lb", base_confidence - 0.05)
        eyes = re.search(r"(?<![A-Z])(?:EYES|EVES)[ .:]*([A-Z]{2,7})\b", up) or re.search(
            r"(?<![A-Z])EYE[ .:]*([A-Z]{2,7})\b", up
        )
        eyes_value = eyes.group(1) if eyes else _value_after(
            rows, r"\bEYES\b|\bEYE\b",
            lambda v: v.upper() in EYE_COLOR_CODES or bool(re.fullmatch(r"[A-Z]{2,3}", v.upper())))
        normalized_eyes = EYE_COLOR_CODES.get((eyes_value or "").upper())
        if not normalized_eyes and re.fullmatch(r"[A-Z]{2,3}", (eyes_value or "").upper()):
            normalized_eyes = eyes_value.upper()
        if normalized_eyes:
            add(cands, "person.eyes", normalized_eyes, base_confidence - 0.05)
        dd = re.search(r"(?<![A-Z])DD[ .:]*([A-Z0-9][A-Z0-9\-]{7,29})\b", up)
        dd_value = dd.group(1) if dd else _value_after(
            rows,
            r"(?:^|\b)5(?:DD|[0O]{2})-?REF\b|\bDD\b",
            lambda v: bool(re.fullmatch(r"[A-Z0-9][A-Z0-9\-]{5,29}", v)),
        )
        if dd_value:
            add(cands, "person.document_discriminator", dd_value, base_confidence - 0.05)

        # Ohio prints several labels in columns and their values in following rows.
        ohio = _ohio_columns(up)
        have = {c.field_key for c in cands}
        if "person.id_class" not in have and ohio.get("class"):
            add(cands, "person.id_class", ohio["class"], base_confidence - 0.08)
        if "person.id_expiry_date" not in have and ohio.get("expiry"):
            add(cands, "person.id_expiry_date", ohio["expiry"].replace("-", "/"), base_confidence - 0.1)
        if "person.sex" not in have and ohio.get("sex"):
            add(cands, "person.sex", ohio["sex"], base_confidence - 0.08)
        if ohio.get("height"):
            # The generic fallback can mistake a nearby date (10-26-1988) for
            # height.  Ohio's combined label row is more authoritative.
            cands[:] = [c for c in cands if c.field_key != "person.height"]
            add(cands, "person.height", ohio["height"], base_confidence - 0.1)
        if "person.eyes" not in have and ohio.get("eyes"):
            add(cands, "person.eyes", ohio["eyes"], base_confidence - 0.1)

        # Cards that print a block of labels above a block of values (Virginia):
        # fill whatever the inline patterns above could not read.
        have = {c.field_key for c in cands}
        lv = _label_values(rows)
        for key, label in (
            ("person.dob", "DATE OF BIRTH"),
            ("person.id_expiry_date", "EXP"),
            ("person.id_issue_date", "ISS"),
        ):
            if key in have or not lv.get(label):
                continue
            found = DATE_RE.search(lv[label])
            if found:
                value = f"{found.group(1)}/{found.group(2)}/{found.group(3)}"
                if key == "person.dob":
                    normalized = normalize_date(value)
                    year = int(normalized[:4]) if normalized else 0
                    if not 1900 <= year <= 2010:
                        continue
                add(cands, key, value, base_confidence - 0.1)
        if "person.sex" not in have and lv.get("SEX"):
            add(cands, "person.sex", lv["SEX"], base_confidence - 0.08)
        if "person.id_class" not in have and lv.get("CLASS"):
            add(cands, "person.id_class", lv["CLASS"], base_confidence - 0.08)
        if "person.eyes" not in have and lv.get("EYES"):
            add(cands, "person.eyes", lv["EYES"], base_confidence - 0.08)
        if "person.id_number" not in have and lv.get("CUSTOMER IDENTIFIER"):
            add(cands, "person.id_number", lv["CUSTOMER IDENTIFIER"], base_confidence - 0.08)
        if "person.height" not in have and lv.get("HEIGHT"):
            found = re.search(r"(\d{1,2})\s*(?:FT|'|-)\s*(\d{1,2})", lv["HEIGHT"])
            if found:
                add(cands, "person.height", f"{int(found.group(1))}'{int(found.group(2)):02d}\"",
                    base_confidence - 0.1)

    else:
        cls = re.search(r"CLASS[ .:]*\n?\s*([A-Z]{2})-?NONDRIVER", up)
        if cls:
            token = cls.group(1)
            if token in {"NO", "ND"}:
                token = "ND"
            add(cands, "person.id_class", token, base_confidence - 0.1)
        elif "NONDRIVER" in up or "NON-DRIVER" in up:
            add(cands, "person.id_class", "ND", base_confidence - 0.1)
        dob = ""
        for m in re.finditer(r"\b(\d{2}/\d{2}/\d{4})\b", up):
            if "REV" not in up[max(0, m.start() - 12): m.start()].upper():
                dob = m.group(1)
                break
        if dob:
            add(cands, "person.dob", dob, base_confidence - 0.12)

    barcode = ""
    dd_value = next((c.value for c in cands if c.field_key == "person.document_discriminator"), "")
    for m in re.finditer(r"\b[A-Z0-9]{15,24}\b", up):
        token = m.group(0)
        if token == dd_value or (dd_value and token in dd_value):
            continue
        if sum(ch.isdigit() for ch in token) >= 12 and re.search(r"S?\d{9}", token):
            barcode = token
            break
    if barcode:
        add(cands, "person.id_barcode", barcode, base_confidence - 0.15)

    name_keys = {"person.full_name", "person.first_name", "person.middle_name",
                 "person.last_name", "witness.full_name"}
    cands = [c for c in cands
             if c.field_key not in name_keys or person_name_ok(c.value)]
    return cands
