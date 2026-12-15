
"""Bounded, local text extraction for uploaded Office documents.

Read only document and worksheet streams. Macros, embedded media, external
relationships and formulas are never executed. Labels identify original
paragraphs or worksheet rows for the case evidence viewer.
"""
from pathlib import PurePosixPath
from struct import unpack_from, error as StructError
from zipfile import ZipFile, BadZipFile

from defusedxml import ElementTree as xml
from defusedxml.common import DefusedXmlException
from xml.etree.ElementTree import ParseError
import olefile
from striprtf.striprtf import rtf_to_text
import xlrd

from backend.app.services.image_reading import ProcessingLimit, UnreadableOriginal

OFFICE_MIME = {
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".rtf": "application/rtf",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "": "application/octet-stream",
}
MAX_TEXT_BYTES = 16 * 1024**2
MAX_TEXT_CHARS = 1_000_000
MAX_ROWS = 20_000
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _bounded(size):
    if size > MAX_TEXT_BYTES:
        raise ProcessingLimit("office_text_limit")


def _text_lines(text, label):
    for index, line in enumerate(text.splitlines(), 1):
        yield f"{label} {index}", line


def _plain(path):
    _bounded(path.stat().st_size)
    raw = path.read_bytes()
    encodings = ("utf-16",) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030", "cp1252")
    for encoding in encodings:
        try:
            value = raw.decode(encoding)
        except UnicodeError:
            continue
        if any(not ch.isprintable() and ch not in "\r\n\t\f" for ch in value):
            raise UnreadableOriginal("binary_without_extension")
        return _text_lines(value, "原文行")
    raise UnreadableOriginal("invalid_text_encoding")


def _xml_parts(archive):
    remaining = MAX_TEXT_BYTES
    if len(archive.infolist()) > 5000:
        raise ProcessingLimit("office_part_limit")

    def read(name):
        nonlocal remaining
        info = archive.getinfo(name)
        remaining -= info.file_size
        if remaining < 0:
            raise ProcessingLimit("office_xml_limit")
        with archive.open(info) as data:
            return xml.parse(data).getroot()

    return read


def _word_xml(path):
    with ZipFile(path) as archive:
        root = _xml_parts(archive)("word/document.xml")
        for number, paragraph in enumerate(root.iter(WORD + "p"), 1):
            yield f"正文段落 {number}", "".join(node.text or "" for node in paragraph.iter(WORD + "t"))


def _xlsx(path):
    with ZipFile(path) as archive:
        read = _xml_parts(archive)
        workbook = read("xl/workbook.xml")
        relations = {node.get("Id"): node.get("Target") for node in read("xl/_rels/workbook.xml.rels")
                     if node.get("TargetMode") != "External"
                     and (node.get("Type") or "").endswith("/worksheet")}
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = ["".join(node.text or "" for node in item.iter(SHEET + "t"))
                       for item in read("xl/sharedStrings.xml").iter(SHEET + "si")]
        for sheet in workbook.iter(SHEET + "sheet"):
            target = relations.get(sheet.get(REL + "id"))
            if not target:
                continue
            local = PurePosixPath(target.lstrip("/") if target.startswith("/") else "xl/" + target)
            if ".." in local.parts or local.parts[:2] != ("xl", "worksheets"):
                raise UnreadableOriginal("invalid_worksheet_path")
            for row in read(local.as_posix()).iter(SHEET + "row"):
                cells = []
                for cell in row.iter(SHEET + "c"):
                    data = cell.findtext(SHEET + "v") or ""
                    kind = cell.get("t")
                    if kind == "s":
                        index = int(data)
                        if not 0 <= index < len(strings):
                            raise UnreadableOriginal("invalid_shared_string")
                        data = strings[index]
                    elif kind == "inlineStr":
                        data = "".join(node.text or "" for node in cell.iter(SHEET + "t"))
                    if data.strip():
                        cells.append(data)
                if cells:
                    yield f"{sheet.get('name', '')} · 第 {row.get('r', '?')} 行", "\t".join(cells)


def _xls(path):
    _bounded(path.stat().st_size)
    book = xlrd.open_workbook(str(path), on_demand=True, ragged_rows=True)
    try:
        for sheet in book.sheets():
            for index in range(sheet.nrows):
                cells = [str(cell.value) for cell in sheet.row(index)
                         if cell.ctype not in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR)]
                if cells:
                    yield f"{sheet.name} · 第 {index + 1} 行", "\t".join(cells)
    finally:
        book.release_resources()


def _legacy_word(path):
    _bounded(path.stat().st_size)
    with olefile.OleFileIO(str(path)) as container:
        with container.openstream("WordDocument") as file:
            main = file.read()
        if main[:2] != b"\xec\xa5":
            raise UnreadableOriginal("unsupported_word_binary")
        flags = unpack_from("<H", main, 10)[0]
        if flags & 0x8100:
            raise UnreadableOriginal("encrypted_word")
        offset = 34 + 2 * unpack_from("<H", main, 32)[0]
        words = unpack_from("<H", main, offset)[0]
        if words < 4:
            raise UnreadableOriginal("unsupported_word_binary")
        length = unpack_from("<I", main, offset + 14)[0]  # FibRgLw97.ccpText
        if length > MAX_TEXT_CHARS:
            raise ProcessingLimit("office_text_limit")
        fields = offset + 2 + words * 4
        if unpack_from("<H", main, fields)[0] <= 33:
            raise UnreadableOriginal("word_piece_table_missing")
        position, size = unpack_from("<II", main, fields + 2 + 33 * 8)  # FibRgFcLcb97.fcClx/lcbClx
        stream = "1Table" if flags & 0x0200 else "0Table"
        with container.openstream(stream) as file:
            file.seek(position)
            clx = file.read(size)
    cursor = 0
    while clx[cursor:cursor + 1] == b"\x01":
        cursor += 3 + unpack_from("<H", clx, cursor + 1)[0]
    if clx[cursor:cursor + 1] != b"\x02":
        raise UnreadableOriginal("word_piece_table_missing")
    size = unpack_from("<I", clx, cursor + 1)[0]
    pieces = clx[cursor + 5:cursor + 5 + size]
    if len(pieces) != size or size < 4 or (size - 4) % 12:
        raise UnreadableOriginal("word_piece_table_invalid")
    count = (size - 4) // 12
    points = unpack_from(f"<{count + 1}I", pieces)
    text = []
    for index, start in enumerate(points[:-1]):
        if start >= length:
            break
        end = min(points[index + 1], length)
        value = unpack_from("<I", pieces, (count + 1) * 4 + index * 8 + 2)[0]
        compressed = bool(value & 0x40000000)
        offset = (value & 0x3fffffff) // (2 if compressed else 1)
        span = (end - start) * (1 if compressed else 2)
        if span < 0 or offset + span > len(main):
            raise UnreadableOriginal("word_piece_table_invalid")
        text.append(main[offset:offset + span].decode("cp1252" if compressed else "utf-16-le", errors="replace"))
    return _text_lines("".join(text).replace("\x07", "\t").replace("\x0b", "\n"), "正文行")


def _rtf(path):
    _bounded(path.stat().st_size)
    raw = path.read_bytes()
    if not raw.lstrip().startswith(b"{\\rtf"):
        raise UnreadableOriginal("invalid_rtf")
    return _text_lines(rtf_to_text(raw.decode("latin-1"), errors="replace"), "正文行")


READERS = {"": _plain, ".doc": _legacy_word, ".docx": _word_xml, ".rtf": _rtf, ".xls": _xls, ".xlsx": _xlsx}


def read_office_lines(path):
    """Return stable source labels and text. Malformed inputs get per-file diagnostics."""
    lines, chars = [], 0
    try:
        for label, line in READERS[path.suffix.lower()](path):
            value = "".join(ch for ch in line.strip() if ch.isprintable() or ch == "\t")
            if not value:
                continue
            chars += len(value)
            if len(lines) >= MAX_ROWS or chars > MAX_TEXT_CHARS:
                raise ProcessingLimit("office_output_limit")
            lines.append((label, value))
    except (ProcessingLimit, UnreadableOriginal):
        raise
    except (ValueError, BadZipFile, KeyError, IndexError, OSError, UnicodeError, StructError,
            ParseError, DefusedXmlException, xlrd.XLRDError) as error:
        raise UnreadableOriginal("invalid_office_document") from error
    return lines
