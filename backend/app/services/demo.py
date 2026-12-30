"""独立受理 CLI 与本地 OCR 证据读取。输入本机原件，输出有页码、行号或区域的正文。"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

from backend.app.paths import WORKSPACE as ROOT
from backend.app.services import company_name

LOCAL = ROOT / ".local"
EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".jfif", ".jpe", ".png", ".gif",
              ".webp", ".bmp", ".tif", ".tiff", ".txt"}
DRIVER = r"DRIVER\s*(?:['’]?\s*S)?\s*LICEN[CS]E"
PASSPORT = (r"\b(?:P?AS{1,2}P[O0]RT|P?ASSEP[O0]RT|PASAP[O0]RTE)\b|"
            r"\bP<[A-Z]{3}[A-Z<]{5,}")
EIN = r"\b[0-9]{2}\s*[-‐–]\s*[0-9]{7}\b"
LEGAL_NAME = r"[A-Z][A-Z0-9 &.,'’-]{1,90}\b(?:L\.?L\.?C|INC(?:ORPORATED)?|CORP(?:ORATION)?|LTD|LLP)\.?"
COMPANY_LABEL = r"(?:LIMITED LIABILITY COMPANY NAME|NAME OF (?:THE )?(?:LIMITED LIABILITY COMPANY|CORPORATION|ENTITY)|ENTITY NAME|CORPORATION NAME|LEGAL (?:BUSINESS )?NAME)"
STREET = r"\d{1,7}\s+[A-Z0-9# .,'’-]{3,90}"
CITY = r"[A-Z][A-Z .'-]{1,55},?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?"
# 本机 OCR 常把“12 JUL 2019”读成“12JUL2019”或“09JUL.2029”，标签值仍需可核对。
DATE_TOKEN = (r"\b(?:\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{4}|\d{4}-\d{2}-\d{2}|"
              r"\d{1,2}\s*[A-Z]{3,9}\.?[ ]?\d{4})\b")
# 去掉词边界的日期词：栏号/标签与日期连写时，日期紧跟字母后无词边界。
DATE_TOKEN_CORE = (r"\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{4}|\d{4}-\d{2}-\d{2}"
                   r"|\d{1,2}\s*[A-Z]{3,9}\.?[ ]?\d{4}")
FIELDS = {
    "company": "公司法定名称", "ein": "EIN", "kind": "证件类型",
    "holder": "持证人姓名", "issue": "签发日期", "expiry": "到期日期",
    "address": "待核验公司地址",
}
BLOCKS = {
    "expired": "证件已过期", "term_exceeded": "证件有效期超过上限",
    "expiry_soon": "证件将在 6 个月内到期",
    "issue_unreadable": "签发日期缺失或无法辨认", "expiry_unreadable": "到期日期缺失或无法辨认",
    "date_order": "日期顺序异常", "issue_future": "签发日期晚于当前日期",
    "holder_review": "持证人姓名待核对", "identity_type_review": "证件类型待核对",
}


@dataclass(frozen=True)
class Region:
    text: str
    page: int
    location: tuple | int


def case_number(folder, case_type):
    prefix = {"own": "Z", "client": "K"}.get(case_type)
    match = re.match(r"^([0-9]{1,20})(?=[^0-9]|$)", folder.strip())
    return prefix + match[1] if prefix and match else None


def date_blocks(kind, issue, expiry, today):
    parsed, blockers = {}, []
    for key, value in (("issue", issue), ("expiry", expiry)):
        try:
            parsed[key] = date.fromisoformat(value)
        except ValueError:
            blockers.append(key + "_unreadable")
    if "expiry" in parsed and parsed["expiry"] < today:
        blockers.append("expired")
    elif "expiry" in parsed and (parsed["expiry"] - today).days <= 183:
        blockers.append("expiry_soon")
    if "issue" in parsed and parsed["issue"] > today:
        blockers.append("issue_future")
    if len(parsed) == 2:
        start, end = parsed["issue"], parsed["expiry"]
        if end <= start:
            blockers.append("date_order")
        years = 10 if kind == "passport" else 8
        limit_year = start.year + years
        if limit_year > date.max.year:
            limit = date.max
        else:
            try:
                limit = start.replace(year=limit_year)
            except ValueError:
                limit = start.replace(year=limit_year, day=28)
        if end > limit:
            blockers.append("term_exceeded")
    return blockers


def smarty_receipt(example):
    """Synthetic provider results, using the same checks for each scenario."""
    submitted = {"city": "EXAMPLE CITY", "state": "CA", "zipcode": "00000"}
    result = {
        "analysis": {"dpv_match_code": "N" if example == "dpv" else "Y"},
        "components": {**submitted, "zipcode": "00001" if example == "zip" else "00000"},
        "delivery_line_1": "" if example == "usps" else "100 EXAMPLE ST",
        "last_line": "EXAMPLE CITY CA 00000",
        "metadata": {"rdi": {"mixed": "Mixed", "residential": "Residential",
                            "missing": ""}.get(example, "Commercial")},
    }
    rdi = result["metadata"]["rdi"]
    checks = {
        "DPV": result["analysis"]["dpv_match_code"] == "Y",
        "ZIP／城市州": submitted == result["components"],
        "USPS 标准化": bool(result["delivery_line_1"] and result["last_line"]),
    }
    decision = "fail" if not all(checks.values()) or rdi in {"Mixed", "Residential"} else (
        "pass" if rdi == "Commercial" else "review"
    )
    return {"simulated": True, "query_time_utc": None,
            "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
            "checks": checks, "rdi": rdi, "decision": decision, "fixture": result}


def read_regions(path, ocr, *, on_page=None, max_pages=None, max_pixels=None, split_cells=False):
    """逐页优先读取 PDF 文本层，扫描再用本机 OCR；调用方可限页和接收进度。"""
    import fitz
    import numpy as np
    from backend.app.services import image_reading
    from backend.app.services.image_reading import ProcessingLimit, UnreadableOriginal, oriented_rgb

    def image_regions(array, number, width, height):
        processed = image_reading.prepare_ocr_image(array, max_pixels)
        processed_height, processed_width = processed.shape[:2]
        hits, _ = ocr(processed)
        hits = hits or []
        if processed is not array and not any(str(value).strip() for _, value, _ in hits):
            fallback, _ = ocr(array)
            if fallback:
                hits = fallback
                processed_width, processed_height = width, height
        for box, value, _ in hits:
            x, y = zip(*box)
            rect = tuple(max(0, min(1, val / scale)) for val, scale in
                         zip((min(x), min(y), max(x), max(y)),
                             (processed_width, processed_height, processed_width, processed_height)))
            yield Region(value.strip(), number, rect)

    if path.suffix.lower() == ".txt":
        raw = path.read_bytes()
        codecs = ("utf-16",) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else (
            "utf-8-sig", "gb18030", "cp1252"
        )
        for encoding in codecs:
            try:
                return [Region(line.strip(), 1, i) for i, line in
                        enumerate(raw.decode(encoding).splitlines(), 1) if line.strip()]
            except UnicodeError:
                continue
        return []
    if path.suffix.lower() == ".pdf":
        rows = []
        with fitz.open(path) as document:
            if document.needs_pass or not document.page_count:
                raise UnreadableOriginal("unreadable_pdf")
            if max_pages and document.page_count > max_pages:
                raise ProcessingLimit("page_limit")
            for i, page in enumerate(document, 1):
                lines = []
                for block in page.get_text("dict", sort=True, flags=fitz.TEXTFLAGS_TEXT)["blocks"]:
                    for line in block.get("lines", []):
                        cells = [line["spans"]]
                        if split_cells:
                            cells = []
                            for span in line["spans"]:
                                if (not cells or span["bbox"][0] - cells[-1][-1]["bbox"][2] >
                                        max(6, span["size"] * 1.4)):
                                    cells.append([])
                                cells[-1].append(span)
                        for cell in cells:
                            text = " ".join(span["text"] for span in cell).strip()
                            if not text:
                                continue
                            box = fitz.Rect(line["bbox"] if not split_cells else cell[0]["bbox"])
                            if split_cells:
                                for span in cell[1:]:
                                    box |= fitz.Rect(span["bbox"])
                            box *= page.rotation_matrix
                            rect = tuple(max(0, min(1, val / scale)) for val, scale in
                                         zip(box, (page.rect.width, page.rect.height) * 2))
                            lines.append(Region(text, i, rect))
                if sum(len(line.text) for line in lines) >= 25:
                    rows.extend(lines)
                    if on_page:
                        on_page(i, "pdf_text")
                    continue
                scale = min(2, (max_pixels / page.rect.get_area()) ** 0.5) if max_pixels else 2
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                array = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
                rows.extend(list(image_regions(array, i, pix.width, pix.height)) or lines)
                if on_page:
                    on_page(i, "rapidocr")
        return rows
    if path.suffix.lower() in image_reading.MULTI_PAGE_SUFFIXES:
        from PIL import Image
        with Image.open(path) as original:
            frames = original.n_frames
            if frames > (max_pages or 20) or (frames > 1 and original.width * original.height * frames > 64_000_000):
                raise ProcessingLimit("gif_frame_limit")
        rows = []
        for frame in range(frames):
            image = oriented_rgb(path, max_pixels, frame)
            rows.extend(image_regions(np.asarray(image), frame + 1, *image.size))
            if on_page:
                on_page(frame + 1, "rapidocr")
        return rows
    image = oriented_rgb(path, max_pixels)
    # 框按转正后整页归一化，缩放副本与原件预览共享相对坐标。
    rows = list(image_regions(np.asarray(image), 1, *image.size))
    if on_page:
        on_page(1, "rapidocr")
    return rows


def literal(pattern, rows):
    for row in rows:
        hit = re.search(pattern, row.text, re.I)
        if hit:
            return hit[0], [row]
    return None


def labeled(label, pattern, rows, *, whole=False):
    matches = []
    for idx, row in enumerate(rows):
        hit = re.search(label, row.text, re.I)
        if not hit:
            continue
        tail = row.text[hit.end():].strip(" :./-")
        follow = rows[idx + 1:idx + 2]
        candidates = [(tail, [row])] if tail else []
        candidates += [(next_row.text, [row, next_row]) for next_row in follow
                       if not tail and next_row.page == row.page]
        for value, evidence in candidates:
            match = (re.fullmatch if whole else re.search)(pattern, value, re.I)
            if match:
                matches.append((match[0], evidence))
    return matches[0] if len({value.casefold() for value, _ in matches}) == 1 else None


def normalize_date_field(item):
    if item:
        value, rows = item
        value = re.sub(r"\s*,\s*", " ", value)
        value = re.sub(r"\s*([/.-])\s*", r"\1", value)
        for fmt in ("%m/%d/%Y", "%Y/%m/%d", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
            try:
                return datetime.strptime(value.replace("-", "/").replace(".", "/"), fmt).date().isoformat(), rows
            except ValueError:
                continue
        # 去掉月份与年份之间的空格或 OCR 插入的点，如“09JUL.2029”“07 JUL2018”。
        match = re.fullmatch(r"(\d{1,2})[\s.]*([A-Za-z]{3,9})[\s.]*(\d{4})", value)
        if match:
            try:
                parsed = datetime.strptime(f"{match[1]} {match[2].title()} {match[3]}", "%d %b %Y")
                return parsed.date().isoformat(), rows
            except ValueError:
                return None
    return None


def company_candidates(rows):
    values = {}
    company = labeled(COMPANY_LABEL, LEGAL_NAME, rows, whole=True)
    if company:
        values["company"] = company
    else:
        hints = [(row.text, [row]) for row in rows if re.fullmatch(LEGAL_NAME, row.text, re.I)
                 and not re.match(r"^(LIMITED LIABILITY|DOMESTIC |FOREIGN |NAME OF )", row.text, re.I)]
        if len({company_key(value) for value, _ in hints}) == 1:
            values["company"] = hints[0]
    ein = labeled(r"EMPLOYER IDENTIFICATION NUMBER|\bEIN\b", EIN, rows)
    numbers = [(re.sub(r"\D", "", hit[0]), row) for row in rows
               for hit in re.finditer(EIN, row.text)]
    if len({value for value, _ in numbers}) == 1:
        number, row = numbers[0]
        values["ein"] = (number[:2] + "-" + number[2:], ein[1] if ein else [row])
    address_label = r"(?:PRINCIPAL (?:OFFICE|ADDRESS)|INITIAL STREET ADDRESS|STREET ADDRESS OF (?:THE )?(?:PRINCIPAL|CORPORATION)|BUSINESS ADDRESS)"
    address = labeled(address_label, STREET, rows)
    if address:
        street, evidence = address
        following = rows[rows.index(evidence[-1]) + 1:rows.index(evidence[-1]) + 3]
        locality = literal(CITY, [row for row in following if row.page == evidence[-1].page])
        if locality:
            values["address"] = (street.rstrip(" ,") + ", " + locality[0], evidence + locality[1])
    return values


def word_matches(text, keyword):
    """OCR 会把 ISSUE 读成 LESUE；词级相似度加两个字符的编辑距离容错。"""
    from difflib import SequenceMatcher

    def close(word):
        if SequenceMatcher(None, word, keyword).ratio() >= 0.75:
            return True
        if abs(len(word) - len(keyword)) > 2:
            return False
        previous = list(range(len(keyword) + 1))
        for i, left in enumerate(word, 1):
            current = [i]
            for j, right in enumerate(keyword, 1):
                current.append(min(previous[j] + 1, current[j - 1] + 1,
                                   previous[j - 1] + (left != right)))
            previous = current
        return previous[-1] <= 2

    return any(close(word) for word in re.findall(r"[A-Z]{4,}", text.upper()))


def date_below(rows, *keywords):
    """按版式取标签行正下方最近的日期值；标签行可能合并栏目或被 OCR 粘连。"""
    matches = []
    for row in rows:
        if isinstance(row.location, int) or re.search(DATE_TOKEN, row.text, re.I):
            continue
        if not any(word_matches(row.text, keyword) for keyword in keywords):
            continue
        x1, y1, x2, y2 = row.location
        band = [(candidate.location[1], candidate.text, candidate) for candidate in rows
                if not isinstance(candidate.location, int) and candidate.page == row.page and
                x1 - .05 <= candidate.location[0] <= x2 + .05 and
                -0.012 <= candidate.location[1] - y2 <= 0.06 and
                re.fullmatch(DATE_TOKEN, candidate.text.strip(), re.I)]
        if band:
            # 同一栏位下方可能排着下一项日期，只取最近的一行。
            _, text, candidate = min(band, key=lambda item: item[0])
            matches.append((text, [row, candidate]))
    distinct = {re.sub(r"\s+", "", text) for text, _ in matches}
    return matches[0] if len(distinct) == 1 else None


def label_present(rows, *keywords):
    """标签可能被 OCR 粘连或误读，按关键词判断栏位是否存在。"""
    return any(any(word_matches(row.text, keyword) for keyword in keywords) for row in rows)


_PASSPORT_NON_NAME_TOKENS = {
    "AMERICA", "AUTHORITY", "BIRTH", "CODE", "COUNTRY", "DATE", "DEPARTMENT",
    "EXPIRATION", "EXPIRY", "GIVEN", "ISSUE", "NAME", "NAMES", "NATIONALITY",
    "OF", "PAGE", "PASAPORTE", "PASSEPORT", "PASSPORT", "PLACE", "SEX",
    "STATE", "STATES", "SURNAME", "THE", "TYPE", "UNITED", "USA",
}


def contains_passport_motto(text):
    """识别美国护照格言及常见断行残片，供姓名提取与历史进度表共用。"""
    return bool(re.search(r"\b(?:E\s*PLURIBUS(?:\s*UNUM)?|PLURIBUS|UNUM)\b", text, re.I))


def _passport_name_tokens(text):
    """Return a clean printed-name line; labels and country lines are rejected."""
    value = re.sub(r"\s+", " ", str(text or "").strip().upper())
    if not value or len(value) > 45 or re.search(r"[^A-Z '\-]", value):
        return ()
    tokens = value.split()
    if not 1 <= len(tokens) <= 4:
        return ()
    if len(tokens) == 1 and tokens[0] in {"M", "F", "P"}:
        return ()
    if contains_passport_motto(value) or any(token in _PASSPORT_NON_NAME_TOKENS for token in tokens):
        return ()
    if any(not re.fullmatch(r"[A-Z][A-Z'\-]*", token) for token in tokens):
        return ()
    return tuple(tokens)


def _visible_passport_holder(rows, mrz_index, mrz_token):
    """Use the printed surname/given-name pair to recover OCR-damaged MRZ names."""
    mrz_letters = re.sub(r"[^A-Z]", "", str(mrz_token or "").upper())
    candidates = []
    for index in range(mrz_index):
        surname = _passport_name_tokens(getattr(rows[index], "text", ""))
        if not surname:
            continue
        for gap in (1, 2):
            value_index = index + gap
            if value_index >= mrz_index:
                continue
            given = _passport_name_tokens(getattr(rows[value_index], "text", ""))
            if not given:
                continue
            # 两个名都命中不能证明上一行是姓，姓与名须各自有机读区支持。
            if not all(any(word in mrz_letters for word in part) for part in (surname, given)):
                continue
            tokens = surname + given
            overlap = sum(1 for token in tokens if token in mrz_letters)
            candidates.append(((overlap, -gap, len(tokens)), " ".join(given + surname)))
    return max(candidates, default=(None, None))[1]


def mrz_holder(rows):
    """Prefer printed passport names and use MRZ as a bounded fallback."""
    fixes = str.maketrans({"0": "O", "1": "I", "2": "Z", "5": "S", "6": "G", "7": "T", "8": "B"})
    for index, row in enumerate(rows):
        # 机读区在拍摄件中可能被 OCR 拆出空格，先按固定字符集还原，再拆姓/名。
        token = re.sub(r"\s+", "", row.text.upper()).translate(fixes)
        match = re.search(r"P<[A-Z]{3}([A-Z<]{5,})", token)
        if not match:
            continue
        printed = _visible_passport_holder(rows, index, match[1][:39])
        if printed:
            return printed, [row]
        field = match[1][:39]
        separator = field.find("<<")
        if separator >= 0:
            surname = field[:separator].replace("<", " ").strip()
            rest = field[separator + 2:]
            given = rest.split("<<", 1)[0].replace("<", " ").strip()
        else:
            # Severe OCR damage: keep a bounded fallback for the MRZ row.
            first = field.find("<")
            if first < 1:
                continue
            surname = field[:first].replace("<", " ").strip()
            given = field[first + 1:].replace("<", " ").strip()
        if surname and given and not contains_passport_motto(given + " " + surname):
            return given + " " + surname, [row]
    return None


def identity_candidates(kind, marker, rows):
    values = {"kind": (kind, marker[1])}
    date_labels = {
        # ISS 常被 OCR 读成 LSS/1SS（I 与 L/1 混淆），实测样本标签误读直接容错。
        "issue": (r"(?<![A-Z])(?:DATE OF ISSUE|ISSUED|[IL1]SS|4A)(?![A-Z])", ("ISSUE",)),
        "expiry": (r"(?<![A-Z])(?:DATE OF EXPIR(?:Y|ATION)|EXPIRATION(?: DATE)?|EXP|4B)(?![A-Z])",
                   ("EXPIRATION", "EXPIRY")),
    }
    for key, (label, plain_labels) in date_labels.items():
        match = normalize_date_field(labeled(label, DATE_TOKEN, rows, whole=True))
        if not match:
            # 栏号+标签与日期同行连写（实测北卡 3DOB06/15/1985、4BEXP 01/31/2025、
            # 4AISS 06/15/2018）：去掉边界断言后按标签词直接同行配对，行本身即证据。
            # 栏号与其它字段字符由 search 从任意起点扫描自然跳过。
            fused_label = {
                "issue": r"DATE\s+OF\s+ISSUE|ISSUED|ISS|4\s*A",
                "expiry": r"DATE\s+OF\s+EXPIR(?:Y|ATION)|EXPIRATION(?:\s+DATE)?|EXP|4\s*B",
            }[key]
            fused = re.compile(r"(?:" + fused_label + r")\s*[:.]?\s*(" + DATE_TOKEN_CORE + r")", re.I)
            for row in rows:
                if isinstance(row.location, int):
                    continue
                if hit := fused.search(row.text):
                    if value := normalize_date_field((hit.group(1), [row])):
                        match = value
                        break
        if not match:
            matches = []
            for row in rows:
                if isinstance(row.location, int) or not re.fullmatch(label + r"[\s.:]*", row.text, re.I):
                    continue
                x1, y1, _, y2 = row.location
                for candidate in rows:
                    if isinstance(candidate.location, int) or candidate.page != row.page:
                        continue
                    x, y, _, _ = candidate.location
                    if abs(x - x1) <= 0.025 and y1 < y <= y2 + 0.025 and re.fullmatch(DATE_TOKEN, candidate.text, re.I):
                        matches.append((candidate.text, [row, candidate]))
            if len(matches) == 1:
                match = normalize_date_field(matches[0])
        if not match:
            match = normalize_date_field(date_below(rows, *plain_labels))
        if match:
            values[key] = match
    pattern = r"[A-Z][A-Z'’-]*(?: +[A-Z][A-Z'’-]*){0,4}"
    surname = labeled(r"\b(?:SURNAME|LAST NAME|LN)\b|^\s*1[ .]+", pattern, rows, whole=True)
    given = labeled(r"\b(?:GIVEN NAMES?|FIRST NAME|FN)\b|^\s*2[ .]+", pattern, rows, whole=True)
    if surname and given and not (kind == "passport" and contains_passport_motto(given[0] + " " + surname[0])):
        values["holder"] = (given[0] + " " + surname[0], given[1] + surname[1])
    elif holder := mrz_holder(rows):
        values["holder"] = holder
    return values


def company_key(value):
    return company_name.key(value)


def classify_and_extract(rows, name):
    def has(pattern):
        return literal(pattern, rows)

    passport = has(PASSPORT)
    license_marker = has(DRIVER)
    if passport and license_marker:
        return "identity_uncertain", {}
    if passport or license_marker:
        kind = "passport" if passport else "license"
        return kind, identity_candidates(kind, passport or license_marker, rows)
    if has(r"ARTICLES OF (?:ORGANIZATION|INCORPORATION)|CERTIFICATE OF (?:ORGANIZATION|FORMATION)|STATEMENT OF INFORMATION"):
        kind = "articles"
    elif has(r"INTERNAL REVENUE|EMPLOYER IDENTIFICATION NUMBER|CP\s*575|147C") and has(EIN):
        kind = "ein_notice"
    elif has(r"APPLICATION (?:NOTICE|CONFIRMATION|SUMMARY)|APPLICATION FOR EMPLOYER IDENTIFICATION"):
        kind = "application_notice"
    elif re.search(r"护照|驾照|驾驶证|证件|passport|driver.?licen[cs]e", name, re.I) or has(
        r"\b(?:IDENTIFICATION CARD|DATE OF BIRTH|DOB)\b"
    ):
        return "identity_uncertain", {}
    else:
        return "other", {}
    return kind, company_candidates(rows)


def scan(source, classifier=None):
    from backend.app.services.ocr_runtime import create_ocr

    ocr = create_ocr(intra_op_num_threads=2, inter_op_num_threads=2)
    documents = []
    paths = sorted(path for path in source.rglob("*") if path.is_file() and
                   not path.is_symlink() and path.resolve().is_relative_to(source) and
                   path.suffix.lower() in EXTENSIONS)
    for index, path in enumerate(paths, 1):
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            rows = read_regions(path, ocr)
            if classifier:
                kind, values, routing, subtype = classifier(rows, path.name)
            else:
                kind, values = classify_and_extract(rows, path.name)
                routing, subtype = {}, None
            error = "" if rows else "no_text"
        except Exception as exc:
            rows, kind, values, error = [], "other", {}, type(exc).__name__
            routing, subtype = {}, None
        if hashlib.sha256(path.read_bytes()).hexdigest() != before:
            rows, kind, values, error = [], "other", {}, "changed_during_scan"
            routing, subtype = {}, None
        documents.append({"id": f"D{index:03}", "path": path, "kind": kind,
                          "fields": values, "error": error, "sha256": before,
                          "routing": routing, "subtype": subtype,
                          "page_count": max((row.page for row in rows), default=0),
                          "last_line": max((row.location for row in rows if isinstance(row.location, int)), default=0)})
    return documents


def build_groups(documents, today):
    groups = {}
    for doc in documents:
        fields = doc["fields"]
        doc["blocks"] = []
        if doc["kind"] in {"passport", "license"}:
            doc["blocks"] = date_blocks(doc["kind"], fields.get("issue", ("",))[0],
                                        fields.get("expiry", ("",))[0], today)
            if "holder" not in fields:
                doc["blocks"].append("holder_review")
        elif doc["kind"] == "identity_uncertain":
            doc["blocks"] = ["identity_type_review"]
        if "company" in fields:
            groups.setdefault(company_key(fields["company"][0]), []).append(doc)
    ein_owners = {}
    for key, docs in groups.items():
        for doc in docs:
            if "ein" in doc["fields"]:
                ein_owners.setdefault(doc["fields"]["ein"][0], set()).add(key)
    proposals = {}
    for key, docs in groups.items():
        eins = {doc["fields"]["ein"][0] for doc in docs if "ein" in doc["fields"]}
        if len(eins) != 1 or any(len(ein_owners[number]) != 1 for number in eins):
            continue
        kinds = {doc["kind"] for doc in docs}
        if "ein_notice" not in kinds or not kinds.intersection({"articles", "application_notice"}):
            continue
        preferred = next((doc for doc in docs if doc["kind"] == "articles"), docs[0])
        proposals[key] = (preferred["fields"]["company"][0], docs)
    return proposals


def directory_name(number, company):
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", company).strip(" .")
    return f"{number} {cleaned}"


def local_directory(name):
    if LOCAL.resolve().parent != ROOT or LOCAL.is_symlink():
        raise ValueError("invalid_local_directory")
    path = LOCAL / name
    if path.is_symlink() or path.resolve().parent != LOCAL:
        raise ValueError("invalid_local_directory")
    path.mkdir(parents=True, exist_ok=True)
    return path


def stored_document_name(document):
    """Use the legacy documents directory's digest-based attachment names."""
    return document["sha256"][:16] + document["path"].suffix.lower()


# 标准交付文件名。页面显示名称可更口语化，两个映射不应互相复用。
MATERIAL_TYPES = {
    "customs_bond": "海关保证书",
    "customs_bond_application": "海关保证书申请",
    "residence_card": "永久居民卡",
    "identity_photo": "证件照片",
    "operating_agreement": "公司经营协议",
    "entity_status_certificate": "公司状态证明",
    "bank_statement": "银行对账单",
    "bylaws": "公司章程细则",
    "meeting_minutes": "会议记录",
    "stock_certificate": "股票证书",
    "register_of_directors": "董事登记册",
    "register_of_shareholders": "股东登记册",
    "company_secretary_card": "公司秘书卡",
    "certified_copy": "核证副本",
    "certificate_of_incumbency": "在职证明",
    "power_of_attorney": "授权委托书",
    "annual_report": "年度报告",
    "tax_return": "税务申报表",
    "ein_notice": "ein", "articles": "公司章程", "statement": "信息申报表",
    "registration": "公司登记", "application_notice": "申请通知书",
    "license": "法人驾照正面", "passport": "法人护照",
    "contact_note": "联系方式", "credit_report": "法人信誉报告",
    "person_photo": "法人照片", "other": "其他材料",
    "search_capture": "查重", "property_info": "房产信息", "street_view": "地址街景",
    "address_check": "地址查验",
    "smarty_evidence": "Smarty合并图", "opencorporates_company": "OpenCorporates公司",
    "opencorporates_officer": "OpenCorporates人员", "subject_verification": "主体核验",
    "license_back": "法人驾照反面", "ssn_record": "ssn", "image_unclassified": "待核图片",
    "rental_info": "租房信息",
}
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_component(value):
    """公司法定名用于目录和文件名时替换 Windows 保留字符并去掉首尾点空格。"""
    return INVALID_NAME.sub("_", value).strip(" .")


def material_type(kind):
    return MATERIAL_TYPES.get(kind, "其他材料")


def attachment_name(company, kind, suffix, index=1):
    """公司完整法定名——材料类型.小写扩展名；同类型不同内容从 2 开始加序号。"""
    order = "" if index <= 1 else str(index)
    return f"{safe_component(company)}——{material_type(kind)}{order}{suffix.lower()}"


def write_archive(destination, number, company, documents, *, reviewed_identity_ids=(), receipt=None):
    """校验旧工作台通过复核的材料，然后按既有目录布局发布。"""
    entries = []
    for doc in documents:
        corporate = doc["kind"] in {"articles", "statement", "registration", "ein_notice", "application_notice"}
        identity = doc["kind"] in {"license", "passport"} and doc["id"] in reviewed_identity_ids
        if doc["error"] or doc["blocks"] or not (corporate or identity):
            raise ValueError("document_requires_review")
        if corporate and company_key(doc["fields"].get("company", ("",))[0]) != company_key(company):
            raise ValueError("company_evidence_mismatch")
        name = stored_document_name(doc) if receipt is not None else doc["id"] + "-" + doc["path"].name
        entries.append((doc["path"], {"id": doc["id"], "kind": doc["kind"], "file": name,
                                     "original_name": doc["path"].name, "sha256": doc["sha256"]}))
    publish_archive(destination, number if receipt is not None else directory_name(number, company), entries, {
        "case_number": number,
        "scope": "technical_validation" if receipt and receipt.get("purpose") == "technical_validation" else
                 ("business_confirmed_case" if reviewed_identity_ids else "business_confirmed_company_documents"),
        **({"approval": receipt} if receipt is not None else {}),
    })


def publish_archive(destination, folder_name, entries, metadata, *, nested=True):
    """将调用方已核验的清单写入临时目录，复核原件及副本摘要后一次发布。

    nested=False 用于标准导出：业务附件直接放在公司目录根层。
    """
    target = destination / folder_name
    if target.exists():
        raise FileExistsError("archive_exists")
    case = Path(tempfile.mkdtemp(prefix=".stage-", dir=destination))
    try:
        attachments = case / "documents" if nested else case
        attachments.mkdir(parents=True, exist_ok=True)
        manifest = []
        for source, entry in entries:
            attached = attachments / entry["file"]
            if not attached.exists():
                shutil.copyfile(source, attached)
            if hashlib.sha256(source.read_bytes()).hexdigest() != entry["sha256"]:
                raise ValueError("source_changed")
            if hashlib.sha256(attached.read_bytes()).hexdigest() != entry["sha256"]:
                raise ValueError("source_changed")
            manifest.append(entry)
        (case / "manifest.json").write_text(json.dumps({**metadata, "documents": manifest},
                                                       ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(4):
            try:
                case.rename(target)
                break
            except PermissionError as exc:
                if target.exists() or getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 3:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if case.exists():
            shutil.rmtree(case)


def evidence_image(path, row):
    from PIL import Image, ImageOps

    if path.suffix.lower() == ".pdf":
        import fitz

        with fitz.open(path) as pdf:
            page = pdf[row.page - 1]
            pixels = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
            image = Image.frombytes("RGB", (pixels.width, pixels.height), pixels.samples)
    else:
        with Image.open(path) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
    width, height = image.size
    coords = [round(value * scale) for value, scale in zip(row.location, (width, height) * 2)]
    if coords[2] <= coords[0] or coords[3] <= coords[1]:
        raise ValueError("invalid_evidence_region")
    return image.crop(coords)


def evidence_html(folder, doc, key, rows):
    items = []
    for index, row in enumerate(dict.fromkeys(rows), 1):
        if isinstance(row.location, int):
            items.append(f"<li>文本第 {row.location} 行</li>")
            continue
        filename = f"{doc['id']}-{key}-{index}.png"
        evidence_image(doc["path"], row).save(folder / filename)
        box = ", ".join(f"{value:.1%}" for value in row.location)
        items.append(f'<li>第 {row.page} 页 · 区域 {box}<br><img loading="lazy" src="{filename}" alt="原文件证据区域"></li>')
    return "<ul>" + "".join(items) + "</ul>"


def report(documents, groups, number, as_of, elapsed, source_name):
    folder = Path(tempfile.mkdtemp(prefix="run-", dir=local_directory("reports")))
    parts = ["""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>加州档案演示</title><style>
body{margin:0;background:#f3f6f7;color:#18323a;font:16px/1.6 system-ui,sans-serif}
main{max-width:62rem;margin:auto;padding:2rem 1rem 4rem}
section,article{padding:1rem 1.4rem;background:white;border:1px solid #d2e0e2;border-radius:.65rem;margin:.85rem 0}
h1,h2,h3{line-height:1.25} summary{cursor:pointer;color:#15566a}
li{margin:.35rem 0} img{max-width:100%;border:1px solid #96aeb4}
.alert{color:#8b2720;background:#fff1ef;padding:.5rem .8rem;border-left:4px solid #b84940}
dt{font-weight:650} dd{margin:0 0 .65rem} pre{white-space:pre-wrap;overflow-wrap:anywhere}
</style><main><h1>加州档案演示</h1>""",
             f"<p>本机证据 · 核验日期 {as_of} · {len(documents)} 份材料 · 扫描 {elapsed:.2f} 秒</p>",
             "<section><h2>归属与目录预览</h2>"]
    if not groups:
        parts.append('<p class="alert">待人工复核：没有同时满足法定名称与 EIN 交叉证据的公司组。</p>')
    for company, docs in groups.values():
        ids = "、".join(doc["id"] for doc in docs)
        parts.append(f'<details><summary>公司材料 {ids} · 查看目录预览</summary>'
                     f'<p>{escape(directory_name(number or "待指定编号", company))}/documents/</p>'
                     '<p>归属依据为 EIN 通知与同名章程或申请通知。目录仅包含这些公司材料，需要业务确认。</p></details>')
    grouped_ids = {doc["id"] for _, docs in groups.values() for doc in docs}
    pending_companies = {}
    for doc in documents:
        candidate = doc["fields"].get("company")
        if candidate and doc["id"] not in grouped_ids:
            company = candidate[0]
            pending_companies.setdefault(company_key(company), (company, []))[1].append(doc["id"])
    for company, ids in pending_companies.values():
        options = [number] if number else [
            case_number(source_name, "own"), case_number(source_name, "client")
        ]
        previews = "".join(f"<li>{escape(directory_name(option or '待指定编号', company))}/documents/</li>"
                           for option in dict.fromkeys(options))
        parts.append(f'<details><summary>{"、".join(ids)} · 待核对的目录候选</summary>'
                     f'<ul>{previews}</ul><p>公司名称来自原文。归属待复核，已拦截输出。</p></details>')
    pending = [doc["id"] for doc in documents if doc["id"] not in grouped_ids]
    parts.append(f'<p>待人工确认归属：{"、".join(pending) or "无"}</p></section>')
    kinds = {"license": "驾照", "passport": "护照", "identity_uncertain": "疑似证件",
             "articles": "公司章程／登记材料", "ein_notice": "EIN 通知",
             "application_notice": "申请通知书", "other": "待分类材料"}
    parts.append("<h2>材料与证据</h2>")
    for doc in documents:
        label = kinds[doc["kind"]]
        parts.append(f"<article><h3>{doc['id']} · {label}</h3>")
        parts.append(f"<details><summary>查看本机文件名</summary>{escape(doc['path'].name)}</details>")
        for blocker in doc["blocks"]:
            parts.append(f'<p class="alert">{BLOCKS[blocker]} · 拦截并转人工</p>')
        if doc["error"]:
            parts.append('<p class="alert">未取得可用识别结果 · 转人工</p>')
        if doc["kind"] in {"license", "passport", "identity_uncertain"}:
            expected = ("kind", "holder", "issue", "expiry")
        elif doc["kind"] != "other":
            expected = ("company", "ein", "address")
        else:
            expected = ()
        parts.append("<dl>")
        for key in expected:
            parts.append(f"<dt>{FIELDS[key]}</dt>")
            if key not in doc["fields"]:
                parts.append("<dd>待核对</dd>")
                continue
            value, rows = doc["fields"][key]
            shown = kinds[value] if key == "kind" else value
            evidence = evidence_html(folder, doc, key, rows)
            parts.append(f'<dd><details><summary>定位证据并显示字段</summary>'
                         f'<strong>{escape(shown)}</strong>{evidence}</details></dd>')
        parts.append("</dl></article>")
    parts.append("<section><h2>合成证件异常演示</h2><ul>")
    samples = [
        ("已过期", "license", "2010-01-01", "2012-01-01"),
        ("护照超过 10 年", "passport", "2026-01-01", "2036-01-02"),
        ("驾照超过 8 年", "license", "2026-01-01", "2034-01-02"),
        ("缺失或无法辨认", "license", "", "2031-99-01"),
    ]
    for label, kind, start, end in samples:
        reasons = "、".join(BLOCKS[x] for x in date_blocks(kind, start, end, date(2026, 11, 25)))
        parts.append(f'<li class="alert">{label} · {reasons} · 拦截并转人工</li>')
    parts.append("</ul></section><section><h2>Smarty 合成测试结果</h2>"
                 "<p>当前使用合成凭证，本次没有外部查询。真实公司地址保留在本机供核对。</p>")
    outcomes = {"pass": "通过", "fail": "不通过", "review": "待复核"}
    receipts = {}
    labels = {"commercial": "商业", "mixed": "混合用途", "residential": "住宅",
              "missing": "缺少 RDI", "zip": "ZIP 不匹配", "dpv": "DPV 未通过",
              "usps": "缺少 USPS 标准化地址"}
    for key, label in labels.items():
        receipt = smarty_receipt(key)
        receipts[key] = receipt
        pretty = escape(json.dumps(receipt, ensure_ascii=False, indent=2))
        parts.append(f"<details><summary>{label} · {outcomes[receipt['decision']]}</summary>"
                     f"<pre>{pretty}</pre></details>")
    (folder / "smarty-simulated.json").write_text(
        json.dumps(receipts, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "index.html").write_text("".join(parts) + "</section></main></html>", encoding="utf-8")
    return folder.relative_to(ROOT) / "index.html"


def sample_source():
    # Resolve the Windows known folder, including redirected desktops.
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buffer):
        raise ValueError("desktop_resolution_failed")
    matches = [path for path in (Path(buffer.value) / "上传示例").glob("2026110901*") if path.is_dir()]
    if len(matches) != 1:
        raise ValueError("sample_selection_failed")
    return matches[0]


def main():
    parser = argparse.ArgumentParser(description="Local-only California intake demo")
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--sample", action="store_true")
    origin.add_argument("--source", type=Path)
    parser.add_argument("--case-type", choices=("own", "client"))
    parser.add_argument("--as-of", type=date.fromisoformat,
                        default=datetime.now(timezone(timedelta(hours=8))).date())
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--confirm-company-export", choices=("BUSINESS-APPROVED",))
    args = parser.parse_args()
    if args.confirm_company_export and (not args.case_type or not args.report):
        parser.error("confirmation requires --case-type and --report")
    try:
        source = (sample_source() if args.sample else args.source).resolve(strict=True)
        ignored_inputs = LOCAL / "inputs"
        if (not source.is_dir() or ROOT.is_relative_to(source)
                or (source.is_relative_to(ROOT) and not source.is_relative_to(ignored_inputs))):
            raise ValueError("invalid_source")
        start = time.monotonic()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            docs = scan(source)
        groups = build_groups(docs, args.as_of)
        elapsed = time.monotonic() - start
        number = case_number(source.name, args.case_type)
        coverage = Counter(key for doc in docs for key in doc["fields"])
        errors = Counter(doc["error"] for doc in docs if doc["error"])
        kinds = Counter(doc["kind"] for doc in docs)
        blocks = Counter(block for doc in docs for block in doc["blocks"])
        print(json.dumps({"documents": len(docs), "scan_seconds": round(elapsed, 2),
                          "located_fields": coverage, "document_types": kinds, "errors": errors,
                          "blockers": blocks, "eligible_groups": len(groups),
                          "ownership_review": len(docs) - sum(len(items) for _, items in groups.values())}))
        if args.report:
            for doc in docs:
                if hashlib.sha256(doc["path"].read_bytes()).hexdigest() != doc["sha256"]:
                    raise ValueError("source_changed")
            path = report(docs, groups, number, args.as_of, elapsed, source.name)
            print(f"local_report={path.as_posix()}")
        if args.confirm_company_export:
            if len(groups) != 1 or not number or not docs:
                print("archive_status=review_required")
                return 2
            company, items = next(iter(groups.values()))
            write_archive(local_directory("exports"), number, company, items)
            print(f"archive_status=published; company_documents={len(items)}")
        return 0 if docs else 2
    except Exception as exc:
        print(f"demo_error={type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
