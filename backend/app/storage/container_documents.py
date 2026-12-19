"""Office/PDF 单文件容器标准化：提取内嵌附件与媒体，生成临时 ZIP。

入口为 ``normalize_document_container``。该层只做只读解析和临时文件展开，
不执行宏、脚本或外部命令；提取出的公司/材料路径交给 ``container_archive``
复用 ZIP 的路径校验、分组、预算、预览和确认入库逻辑。无法确定的成员保留
到排除项，不静默写入业务档案。
"""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
import io
import posixpath
import re
import zipfile

from defusedxml import ElementTree as ET

from backend.app.storage.local_case_store import MAX_FILES, upload_file_limit

OUTER_SUFFIXES = {".zip", ".xlsx", ".xlsm", ".docx", ".pdf"}
OOXML_SUFFIXES = {".xlsx", ".xlsm", ".docx"}
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MAX_NORMALIZED_FILES = 20_000
MAX_EMBED_READ = 256 * 1024**2
DISPIMG = re.compile(r'DISPIMG\("([^"]+)"', re.I)
CELL_REF = re.compile(r"([A-Z]+)([0-9]+)")
COMPANY_HINT = re.compile(
    r"\b(?:LLC|L\.?L\.?C\.?|INC\.?|CORP(?:ORATION)?\.?|LTD\.?|LIMITED|COMPANY|LLP|PLLC)\b|"
    r"有限责任公司|有限公司|公司",
    re.I,
)
HEADER_HINTS = (
    "公司", "company", "法人", "officer", "地址", "address", "电话", "邮箱", "ein", "ssn",
    "查重", "duplicate", "街景", "street", "驾照", "护照",
    "信誉", "信用", "房产", "房屋", "章程", "申请", "通知", "照片", "人像", "smarty",
    "usps", "dpv", "driver", "passport", "credit", "articles", "property", "rent",
)
HEADER_LABELS = {
    "公司", "公司名", "公司名称", "法人", "法人名", "姓名", "备注", "编号", "序号",
    "company", "companyname", "company name", "officer", "name", "note", "id",
}
GENERIC_STEM = re.compile(
    r"^(?:image|media|picture|photo|oleobject|object|item|file|embedded|附件|图片)[-_]?\d*$", re.I)
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class ContainerDocumentError(ValueError):
    """容器文档无法安全解析或没有可提取材料，消息可直接展示给操作人。"""


def local_name(tag):
    return str(tag).rsplit("}", 1)[-1]


def _safe_part(value, fallback="附件", limit=120):
    text = str(value or "").strip()
    text = re.sub(r"[\x00-\x1f\x7f]+", "", text)
    text = re.sub(r'[\\/:*?"<>|]+', "_", text)
    text = text.strip(" .")
    return text[:limit] or fallback


def _safe_filename(name, fallback, suffix):
    raw = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = PurePosixPath(raw).stem if raw else ""
    stem = _safe_part(stem, fallback, 180)
    return stem + suffix


def _group_from_outer(path):
    return _safe_part(Path(path).stem, "待确认公司", 100)


def _column_index(letters):
    value = 0
    for letter in letters.upper():
        value = value * 26 + ord(letter) - ord("A") + 1
    return value - 1


def _cell_reference(column, row):
    index = column + 1
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return f"{letters}{row}"


def detect_container_kind(path, outer_name=None):
    """按扩展名和魔法/包内标志判定外层容器；未知或损坏文件返回明确错误。"""
    path = Path(path)
    suffix = Path(outer_name or path).suffix.lower()
    if suffix not in OUTER_SUFFIXES:
        raise ContainerDocumentError("容器文件只支持 ZIP、XLSX/XLSM、DOCX 和 PDF")
    if suffix == ".zip":
        return "zip"
    if suffix == ".pdf":
        try:
            with path.open("rb") as source:
                head = source.read(1024)
        except OSError:
            raise ContainerDocumentError("容器上传文件不存在，请重新上传") from None
        if b"%PDF-" not in head:
            raise ContainerDocumentError("PDF 文件损坏或不是有效 PDF")
        return "pdf"
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if any(not info.is_dir() and info.flag_bits & 0x1 for info in infos):
                raise ContainerDocumentError("Office 文档已加密，请先解密后重新上传")
            members = {info.filename for info in infos if not info.is_dir()}
    except ContainerDocumentError:
        raise
    except (zipfile.BadZipFile, OSError):
        raise ContainerDocumentError("Office 文档损坏、已加密或不是有效的 OOXML 文件") from None
    if "[Content_Types].xml" not in members:
        raise ContainerDocumentError("Office 文档不是有效的 OOXML 文件")
    if suffix in (".xlsx", ".xlsm") and not any(name.startswith("xl/") for name in members):
        raise ContainerDocumentError("工作簿缺少 xl/ 内容，无法解析")
    if suffix == ".docx" and not any(name.startswith("word/") for name in members):
        raise ContainerDocumentError("Word 文档缺少 word/ 内容，无法解析")
    return "xlsx" if suffix in (".xlsx", ".xlsm") else "docx"


def _xml(archive, name):
    return ET.fromstring(archive.read(name))


def _resolve_target(source_part, target):
    target = str(target or "").split("#", 1)[0].replace("\\", "/")
    if not target:
        return ""
    if target.startswith("/"):
        resolved = target.lstrip("/")
    else:
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_part), target))
    if resolved.startswith("../") or resolved.startswith("/") or ".." in PurePosixPath(resolved).parts:
        return ""
    return resolved


def _relationships(archive, members, source_part):
    rel_name = posixpath.join(posixpath.dirname(source_part), "_rels", posixpath.basename(source_part) + ".rels")
    if rel_name not in members:
        return {}
    try:
        root = _xml(archive, rel_name)
    except Exception:
        return {}
    result = {}
    for node in root:
        if local_name(node.tag) != "Relationship":
            continue
        rel_id = node.get("Id")
        target = _resolve_target(source_part, node.get("Target"))
        if not rel_id or not target or target not in members or node.get("TargetMode") == "External":
            continue
        result[rel_id] = {"target": target, "type": node.get("Type") or ""}
    return result


class _NormalizedArchive:
    """临时标准化 ZIP；只写入已校验的提取成员，失败时删除半成品。"""

    def __init__(self, path, max_total, max_files=MAX_NORMALIZED_FILES):
        self.path = Path(path)
        self.part = self.path.with_suffix(".part")
        self.part.unlink(missing_ok=True)
        self.archive = zipfile.ZipFile(self.part, "w", zipfile.ZIP_DEFLATED, allowZip64=True)
        self.used = set()
        self.total = 0
        self.count = 0
        self.max_total = max_total
        self.max_files = max_files

    def add(self, parts, data):
        clean = [_safe_part(part, "附件", 160) for part in parts if str(part).strip()]
        clean = [part for part in clean if part not in (".", "..")]
        if not clean:
            return
        path = "/".join(clean)
        if self.count + 1 > self.max_files:
            raise ContainerDocumentError(f"容器内提取材料超过 {self.max_files:,} 份限制")
        if self.total + len(data) > self.max_total:
            raise ContainerDocumentError("容器内提取材料总大小超过解压预算")
        if path in self.used:
            parent = "/".join(clean[:-1]) or "附件"
            leaf = clean[-1]
            index = 2
            while True:
                candidate = f"{parent}-{index}/{leaf}"
                if candidate not in self.used:
                    path = candidate
                    break
                index += 1
        self.used.add(path)
        self.archive.writestr(path, data)
        self.total += len(data)
        self.count += 1

    def close(self):
        self.archive.close()
        self.part.replace(self.path)

    def abort(self):
        try:
            self.archive.close()
        except Exception:
            pass
        self.part.unlink(missing_ok=True)
        self.path.unlink(missing_ok=True)


def _shared_strings(archive, members):
    if "xl/sharedStrings.xml" not in members:
        return []
    try:
        root = _xml(archive, "xl/sharedStrings.xml")
    except Exception:
        return []
    return ["".join(node.text or "" for node in item.iter() if local_name(node.tag) == "t")
            for item in root if local_name(item.tag) == "si"]


def _workbook_sheets(archive, members):
    if "xl/workbook.xml" not in members:
        raise ContainerDocumentError("工作簿缺少 workbook.xml，无法解析")
    rels = _relationships(archive, members, "xl/workbook.xml")
    try:
        root = _xml(archive, "xl/workbook.xml")
    except Exception:
        raise ContainerDocumentError("工作簿结构损坏，无法解析") from None
    sheets = []
    for node in root.iter():
        if local_name(node.tag) != "sheet":
            continue
        rel_id = node.get(REL_NS + "id") or node.get(REL_NS + "embed")
        target = rels.get(rel_id, {}).get("target")
        if target and target.startswith("xl/"):
            sheets.append((node.get("name") or f"sheet{len(sheets) + 1}", target))
    if not sheets:
        raise ContainerDocumentError("工作簿中没有可读取的工作表")
    return sheets


def _parse_sheet_cells(archive, path, shared):
    try:
        root = _xml(archive, path)
    except Exception:
        return {}
    cells = {}
    for node in root.iter():
        if local_name(node.tag) != "c":
            continue
        match = CELL_REF.fullmatch(node.get("r") or "")
        if not match:
            continue
        column, row = _column_index(match.group(1)), int(match.group(2))
        kind = node.get("t")
        value, formula = "", ""
        for child in node:
            tag = local_name(child.tag)
            if tag == "f":
                formula = child.text or ""
            elif tag == "v":
                value = child.text or ""
            elif tag == "is":
                value = "".join(item.text or "" for item in child.iter() if local_name(item.tag) == "t")
        if kind == "s":
            try:
                value = shared[int(value)]
            except (ValueError, IndexError):
                value = ""
        cells[(row, column)] = {"text": value.strip(), "formula": formula.strip(), "type": kind}
    return cells


def _header_map(cells):
    rows = defaultdict(dict)
    for (row, column), item in cells.items():
        text = item.get("text") or item.get("formula") or ""
        if text:
            rows[row][column] = text
    for row in sorted(rows):
        hits = sum(1 for value in rows[row].values()
                   if any(hint in value.casefold() for hint in HEADER_HINTS))
        if hits >= 2:
            return row, rows[row]
    return None, {}


def _row_company(cells, row, header_row):
    if row == header_row:
        return ""
    for column in range(0, 6):
        value = (cells.get((row, column)) or {}).get("text", "").strip()
        if not value or value.casefold() in HEADER_LABELS:
            continue
        if COMPANY_HINT.search(value):
            return value
    value = (cells.get((row, 0)) or {}).get("text", "").strip()
    if value and value.casefold() not in HEADER_LABELS and not re.fullmatch(r"[\d\s./-]+", value):
        return value
    return ""


def _semantic_label(text):
    value = str(text or "").casefold()
    if re.search(r"查重|重名|duplicate", value):
        return "查重"
    if re.search(r"街景|street|google", value):
        return "街景"
    if re.search(r"地址(?:查验|核验|查询|检查|查)|smarty|usps|dpv|address", value):
        return "地址查验"
    if re.search(r"房产|房屋|property|租赁|rent", value):
        return "房产信息"
    if re.search(r"信誉|信用|credit", value):
        return "法人信誉报告"
    if re.search(r"驾照|driver", value):
        return "法人驾照"
    if re.search(r"护照|passport", value):
        return "法人护照"
    if re.search(r"照片|人像|photo|portrait", value):
        return "法人照"
    if re.search(r"ssn|社会安全", value):
        return "ssn"
    if re.search(r"ein|税号", value):
        return "ein"
    if re.search(r"章程|articles|bylaw", value):
        return "公司章程"
    if re.search(r"申请通知|application|notice", value):
        return "申请通知"
    return ""
def _cell_image_targets(archive, members):
    if "xl/cellimages.xml" not in members:
        return {}
    rels = _relationships(archive, members, "xl/cellimages.xml")
    try:
        root = _xml(archive, "xl/cellimages.xml")
    except Exception:
        return {}
    result = {}
    for image in root.iter():
        if local_name(image.tag) != "cellImage":
            continue
        name, embed = None, None
        for node in image.iter():
            tag = local_name(node.tag)
            if tag == "cNvPr" and (node.get("name") or "").startswith("ID_"):
                name = node.get("name")
            elif tag == "blip":
                embed = node.get(REL_NS + "embed")
        if name and embed in rels:
            result[name] = rels[embed]["target"]
    return result


def _anchor_position(element):
    from_el = next((node for node in element.iter() if local_name(node.tag) == "from"), None)
    if from_el is None:
        return None, None
    row = next((node for node in from_el.iter() if local_name(node.tag) == "row"), None)
    col = next((node for node in from_el.iter() if local_name(node.tag) == "col"), None)
    try:
        return int(row.text), int(col.text)
    except (AttributeError, TypeError, ValueError):
        return None, None


def _drawing_references(archive, members, sheet_name, sheet_path, sheet_rels, refs):
    for rel in sheet_rels.values():
        target = rel["target"]
        if not (rel["type"].lower().endswith("/drawing") or "/drawings/" in target.lower()):
            continue
        if target not in members:
            continue
        drawing_rels = _relationships(archive, members, target)
        try:
            root = _xml(archive, target)
        except Exception:
            continue
        for anchor in root.iter():
            if local_name(anchor.tag) not in ("twoCellAnchor", "oneCellAnchor", "absoluteAnchor"):
                continue
            row, col = _anchor_position(anchor)
            for blip in anchor.iter():
                if local_name(blip.tag) != "blip":
                    continue
                embed = blip.get(REL_NS + "embed")
                media = drawing_rels.get(embed, {}).get("target")
                if media:
                    refs[media].append({"sheet": sheet_name, "row": row + 1 if row is not None else None,
                                        "col": col, "kind": "drawing"})


def _ole_references(sheet_root, sheet_name, sheet_rels, refs):
    for node in sheet_root.iter():
        if local_name(node.tag) != "oleObject":
            continue
        rel_id = node.get(REL_NS + "id") or node.get(REL_NS + "embed")
        target = sheet_rels.get(rel_id, {}).get("target")
        if not target:
            continue
        row, col = _anchor_position(node)
        refs[target].append({"sheet": sheet_name, "row": row + 1 if row is not None else None,
                             "col": col, "kind": "ole"})


def _printable_text(data):
    if not data or len(data) > 256 * 1024:
        return False
    sample = data[:4096]
    printable = sum(byte in b"\t\r\n" or 32 <= byte < 127 for byte in sample)
    return printable / max(1, len(sample)) > 0.92 and b"\x00" not in sample


def _zip_office_suffix(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
    except (zipfile.BadZipFile, OSError):
        return ""
    if "[Content_Types].xml" not in names:
        return ".zip"
    if any(name.startswith("word/") for name in names):
        return ".docx"
    if any(name.startswith("xl/") for name in names):
        return ".xlsx"
    return ".zip"


def _trim_zip_payload(blob, start):
    candidate = blob[start:]
    suffix = _zip_office_suffix(candidate)
    if suffix:
        return candidate, suffix
    offset = blob.rfind(b"PK\x05\x06", start)
    while offset >= start:
        comment_length = int.from_bytes(blob[offset + 20:offset + 22], "little")
        end = offset + 22 + comment_length
        if end <= len(blob):
            trimmed = blob[start:end]
            suffix = _zip_office_suffix(trimmed)
            if suffix:
                return trimmed, suffix
        offset = blob.rfind(b"PK\x05\x06", start, offset)
    return None


def _locate_payload(blob):
    """从 OLE native/package 数据中按魔法和结尾标记切出完整内嵌文件。"""
    if not blob:
        return None
    if blob.startswith(b"RIFF") and blob[8:12] == b"WEBP":
        return blob, ".webp"
    for marker, suffix in ((b"%PDF-", ".pdf"), (b"\x89PNG\r\n\x1a\n", ".png"),
                           (b"\xff\xd8\xff", ".jpg"), (b"GIF87a", ".gif"),
                           (b"GIF89a", ".gif"), (b"II*\x00", ".tif"),
                           (b"MM\x00*", ".tif"), (b"PK\x03\x04", ".zip")):
        start = blob.find(marker)
        if start < 0:
            continue
        if suffix == ".pdf":
            end = blob.rfind(b"%%EOF")
            return (blob[start:end + 5] if end >= start else blob[start:]), ".pdf"
        if suffix == ".png":
            end = blob.find(b"IEND", start)
            return (blob[start:end + 8] if end >= start else blob[start:]), ".png"
        if suffix == ".jpg":
            end = blob.rfind(b"\xff\xd9")
            return (blob[start:end + 2] if end >= start else blob[start:]), ".jpg"
        if suffix == ".gif":
            end = blob.rfind(b"\x3b")
            return (blob[start:end + 1] if end >= start else blob[start:]), ".gif"
        if suffix in (".tif",):
            return blob[start:], suffix
        zipped = _trim_zip_payload(blob, start)
        if zipped:
            return zipped
    return None


def _filename_hint(raw, suffix, fallback, index):
    candidates = []
    for encoding in ("utf-16le", "utf-8", "latin1"):
        try:
            candidates.append(raw.decode(encoding, errors="ignore"))
        except Exception:
            continue
    pattern = re.compile(
        r"[A-Za-z0-9_\-\u4e00-\u9fff .()]{1,140}\.(?:pdf|png|jpe?g|gif|webp|bmp|tiff?|txt|docx?|xlsx?|rtf)",
        re.I,
    )
    for text in candidates:
        for match in pattern.finditer(text):
            found = match.group(0).strip()
            if PurePosixPath(found).suffix.lower() == suffix:
                return _safe_filename(found, f"embedded-{fallback}", suffix)
    chosen = PurePosixPath((fallback or "").replace("\\", "/")).name
    if chosen and PurePosixPath(chosen).suffix.lower() == suffix and not GENERIC_STEM.match(PurePosixPath(chosen).stem):
        return _safe_filename(chosen, f"embedded-{fallback}", suffix)
    return f"embedded-{index}{suffix}"


def _ole_streams(raw):
    try:
        import olefile
    except ImportError:
        return [], "", []
    try:
        with olefile.OleFileIO(io.BytesIO(raw)) as ole:
            streams = ["/".join(path) for path in ole.listdir(streams=True, storages=False)]
            payloads = []
            for path in streams:
                leaf = path.rsplit("/", 1)[-1].lower()
                if leaf in ("package", "contents") or "ole10native" in leaf:
                    try:
                        if ole.get_size(path) <= MAX_EMBED_READ:
                            payloads.append(ole.openstream(path).read())
                    except OSError:
                        continue
            direct = ""
            if any(path.rsplit("/", 1)[-1].lower() == "worddocument" for path in streams):
                direct = ".doc"
            elif any(path.rsplit("/", 1)[-1].lower() in ("workbook", "book") for path in streams):
                direct = ".xls"
            return payloads, direct, streams
    except Exception:
        return [], "", []


def _recover_embedded_payloads(raw, hint_name, allowed_extensions, index):
    hint_suffix = PurePosixPath((hint_name or "").replace("\\", "/")).suffix.lower()
    if raw.startswith(OLE_MAGIC):
        blobs, direct, _ = _ole_streams(raw)
        if direct and direct in allowed_extensions:
            return [(_safe_filename(hint_name, f"embedded-{index}", direct), raw, direct)]
        candidates = []
        for blob in [*blobs, raw]:
            found = _locate_payload(blob)
            if found:
                candidates.append(found)
        if not candidates:
            return []
    else:
        found = _locate_payload(raw)
        candidates = [found] if found else []
        if not candidates and hint_suffix in allowed_extensions and hint_suffix not in (".bin",):
            candidates = [(raw, hint_suffix)]
        elif (not candidates and _printable_text(raw) and ".txt" in allowed_extensions
              and hint_suffix == ".txt"):
            candidates = [(raw, ".txt")]
    results, seen = [], set()
    for payload, suffix in candidates:
        suffix = suffix.lower()
        if suffix not in allowed_extensions:
            continue
        digest = sha256(payload).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        filename = _filename_hint(raw, suffix, hint_name or f"embedded-{index}", index)
        results.append((filename, payload, suffix))
    return results


def _read_part_payloads(archive, info, allowed_extensions, index):
    suffix = PurePosixPath(info.filename).suffix.lower()
    if info.file_size > MAX_EMBED_READ:
        return [], "内嵌对象超过安全读取上限"
    raw = archive.read(info)
    if suffix in allowed_extensions and suffix not in (".bin", ".exe", ".msi", ".vbs", ".js"):
        return [(PurePosixPath(info.filename).name, raw, suffix)], ""
    recovered = _recover_embedded_payloads(raw, PurePosixPath(info.filename).name, allowed_extensions, index)
    if recovered:
        return recovered, ""
    return [], "内嵌对象格式无法安全提取" if suffix == ".bin" else "文件类型不支持"


def _write_payload(writer, allowed_extensions, excluded, source_path, parts, original_name,
                   payload, suffix, fallback_stem, semantic=""):
    if suffix not in allowed_extensions:
        excluded.append({"path": source_path, "reason": "文件类型不支持"})
        return False
    limit = upload_file_limit(suffix)
    if len(payload) > limit:
        excluded.append({"path": source_path, "reason": f"内嵌文件超过 {limit // 1024**2} MiB 上限"})
        return False
    if semantic:
        filename = f"{_safe_part(fallback_stem, '材料', 90)}——{semantic}{suffix}"
    else:
        stem = PurePosixPath(original_name).stem if original_name else ""
        if stem and not GENERIC_STEM.match(stem):
            filename = _safe_filename(original_name, "内嵌对象", suffix)
        else:
            filename = f"{_safe_part(fallback_stem, '材料', 90)}——内嵌{suffix}"
    writer.add([*parts, filename], payload)
    return True


def _extract_xlsx(outer_path, writer, allowed_extensions, warnings, excluded, outer_name=None):
    with zipfile.ZipFile(outer_path) as archive:
        infos = {info.filename: info for info in archive.infolist() if not info.is_dir()}
        members = set(infos)
        if any(info.flag_bits & 0x1 for info in infos.values()):
            raise ContainerDocumentError("工作簿已加密，请先解密后重新上传")
        if any("vbaproject" in name.casefold() or "/activex/" in name.casefold() for name in members):
            warnings.append("工作簿包含宏或 ActiveX 组件，已忽略且不会执行")
        shared = _shared_strings(archive, members)
        sheets = _workbook_sheets(archive, members)
        layouts = {}
        for sheet_name, sheet_path in sheets:
            cells = _parse_sheet_cells(archive, sheet_path, shared)
            header_row, header_map = _header_map(cells)
            layouts[sheet_name] = {"cells": cells, "header_row": header_row, "header_map": header_map,
                                   "path": sheet_path}
        refs = defaultdict(list)
        image_targets = _cell_image_targets(archive, members)
        for sheet_name, sheet_path in sheets:
            sheet_root = _xml(archive, sheet_path)
            sheet_rels = _relationships(archive, members, sheet_path)
            cells = layouts[sheet_name]["cells"]
            for (row, col), item in cells.items():
                combined = (item.get("formula") or "") + " " + (item.get("text") or "")
                for match in DISPIMG.finditer(combined):
                    target = image_targets.get(match.group(1))
                    if target:
                        refs[target].append({"sheet": sheet_name, "row": row, "col": col, "kind": "cell"})
            _drawing_references(archive, members, sheet_name, sheet_path, sheet_rels, refs)
            _ole_references(sheet_root, sheet_name, sheet_rels, refs)

        company_for_ref = {}
        companies = set()
        for target, members_refs in refs.items():
            for ref in members_refs:
                layout = layouts.get(ref["sheet"], {})
                company = _row_company(layout.get("cells", {}), ref["row"], layout.get("header_row"))
                company_for_ref[(target, ref["sheet"], ref["row"], ref["col"])] = company
                if company:
                    companies.add(company)
        default_group = next(iter(companies)) if len(companies) == 1 else _group_from_outer(outer_name or outer_path)
        if not default_group:
            default_group = "待确认公司"

        used_targets = set()
        counter = 0
        for target in sorted(refs):
            info = infos.get(target)
            if info is None:
                excluded.append({"path": target, "reason": "内嵌对象不存在"})
                continue
            used_targets.add(target)
            payloads, failure = _read_part_payloads(archive, info, allowed_extensions, counter + 1)
            if not payloads:
                excluded.append({"path": target, "reason": failure or "内嵌对象无法安全提取"})
                continue
            unique_refs = []
            seen_refs = set()
            for ref in refs[target]:
                key = (ref["sheet"], ref["row"], ref["col"])
                if key not in seen_refs:
                    seen_refs.add(key)
                    unique_refs.append(ref)
            for ref in unique_refs:
                layout = layouts.get(ref["sheet"], {})
                company = company_for_ref.get((target, ref["sheet"], ref["row"], ref["col"])) or default_group
                group = _safe_part(company, default_group, 100)
                header = layout.get("header_map", {}).get(ref["col"], "") if ref["col"] is not None else ""
                semantic = _semantic_label(header)
                source_parts = [group, f"xlsx-{_safe_part(ref['sheet'], 'sheet', 60)}"]
                if ref["row"] is not None and ref["col"] is not None:
                    source_parts.append(_cell_reference(ref["col"], ref["row"]))
                else:
                    source_parts.append("objects")
                for original_name, payload, suffix in payloads:
                    counter += 1
                    _write_payload(writer, allowed_extensions, excluded, target, source_parts,
                                   original_name, payload, suffix, group, semantic)

        for target, info in sorted(infos.items()):
            if target in used_targets:
                continue
            if not (target.startswith("xl/media/") or target.startswith("xl/embeddings/")):
                continue
            payloads, failure = _read_part_payloads(archive, info, allowed_extensions, counter + 1)
            if not payloads:
                excluded.append({"path": target, "reason": failure or "内嵌对象无法安全提取"})
                continue
            kind_segment = "xl-media" if "/media/" in target else "xl-embeddings"
            group = _safe_part(default_group, "待确认公司", 100)
            for original_name, payload, suffix in payloads:
                counter += 1
                _write_payload(writer, allowed_extensions, excluded, target, [group, kind_segment],
                               original_name, payload, suffix, group,
                               "图片" if kind_segment == "xl-media" else "内嵌")
def _extract_docx(outer_path, writer, allowed_extensions, warnings, excluded, outer_name=None):
    group = _group_from_outer(outer_name or outer_path)
    with zipfile.ZipFile(outer_path) as archive:
        infos = {info.filename: info for info in archive.infolist() if not info.is_dir()}
        if any(info.flag_bits & 0x1 for info in infos.values()):
            raise ContainerDocumentError("Word 文档已加密，请先解密后重新上传")
        if any("vbaproject" in name.casefold() or "/activex/" in name.casefold() for name in infos):
            warnings.append("Word 文档包含宏或 ActiveX 组件，已忽略且不会执行")
        counter = 0
        for target, info in sorted(infos.items()):
            if not (target.startswith("word/media/") or target.startswith("word/embeddings/")):
                continue
            payloads, failure = _read_part_payloads(archive, info, allowed_extensions, counter + 1)
            if not payloads:
                excluded.append({"path": target, "reason": failure or "内嵌对象无法安全提取"})
                continue
            is_media = target.startswith("word/media/")
            source = "word-media" if is_media else "word-embeddings"
            for original_name, payload, suffix in payloads:
                counter += 1
                semantic = f"图片{counter}" if is_media else ""
                _write_payload(writer, allowed_extensions, excluded, target, [group, source],
                               original_name, payload, suffix, group, semantic)


def _split_pdf_pages(document, writer, warnings, excluded, group, pdf_mode):
    import fitz
    page_count = int(document.page_count)
    if page_count < 1:
        raise ContainerDocumentError("PDF 没有可拆分页面")
    if page_count > MAX_FILES:
        raise ContainerDocumentError(f"PDF 共 {page_count} 页，超过每公司 {MAX_FILES} 份材料上限")
    start_count = writer.count
    limit = upload_file_limit(".pdf")
    for index in range(page_count):
        single = fitz.open()
        try:
            single.insert_pdf(document, from_page=index, to_page=index)
            payload = single.tobytes()
        except Exception:
            excluded.append({"path": f"pdf:page:{index + 1}", "reason": "PDF 页面拆分失败"})
            continue
        finally:
            single.close()
        if len(payload) > limit:
            excluded.append({"path": f"pdf:page:{index + 1}",
                             "reason": f"拆分页超过 {limit // 1024**2} MiB 上限"})
            continue
        writer.add([group, "pdf-pages", f"第{index + 1:03d}页.pdf"], payload)
    created = writer.count - start_count
    if created == 0:
        raise ContainerDocumentError("PDF 页面拆分后没有可导入材料")
    prefix = "PDF 未包含内嵌附件，" if pdf_mode == "auto" else ""
    warnings.append(prefix + f"已按页拆分为 {created} 份材料，请确认是否作为独立材料导入")


def _extract_pdf(outer_path, writer, allowed_extensions, warnings, excluded, outer_name=None, pdf_mode="auto"):
    try:
        import fitz
    except ImportError:
        raise ContainerDocumentError("PDF 容器解析组件不可用，请检查部署依赖") from None
    group = _group_from_outer(outer_name or outer_path)
    try:
        document = fitz.open(outer_path)
    except Exception:
        raise ContainerDocumentError("PDF 文件损坏或无法打开") from None
    with document:
        if document.needs_pass:
            raise ContainerDocumentError("PDF 已加密，请先解密后重新上传")
        try:
            names = list(document.embfile_names())
        except Exception:
            names = []
        if pdf_mode not in ("auto", "attachments", "pages"):
            raise ContainerDocumentError("PDF 处理方式无效")
        if pdf_mode == "pages" or (pdf_mode == "auto" and not names):
            _split_pdf_pages(document, writer, warnings, excluded, group, pdf_mode)
            return
        if not names:
            raise ContainerDocumentError("PDF 未包含内嵌附件；如需按页拆分，请选择“按页拆分”")
        start_count = writer.count
        for index, name in enumerate(names, 1):
            try:
                info = document.embfile_info(name)
                payload = document.embfile_get(name)
            except Exception:
                excluded.append({"path": f"pdf:{name}", "reason": "PDF 内嵌附件无法读取"})
                continue
            original = str(info.get("ufilename") or info.get("filename") or name)
            suffix = PurePosixPath(original.replace("\\", "/")).suffix.lower()
            if suffix in allowed_extensions and suffix != ".bin":
                recovered = [(PurePosixPath(original.replace("\\", "/")).name, payload, suffix)]
            else:
                recovered = _recover_embedded_payloads(payload, original, allowed_extensions, index)
            if not recovered:
                excluded.append({"path": f"pdf:{name}", "reason": "PDF 内嵌附件格式无法安全提取"})
                continue
            for original_name, data, actual_suffix in recovered:
                _write_payload(writer, allowed_extensions, excluded, f"pdf:{name}",
                               [group, "pdf-attachments"], original_name, data, actual_suffix, group, "")
        if writer.count == start_count:
            if pdf_mode == "auto" and document.page_count:
                _split_pdf_pages(document, writer, warnings, excluded, group, pdf_mode)
                return
            raise ContainerDocumentError("PDF 内嵌附件均不是可导入格式")


def normalize_document_container(outer_path, normalized_zip, *, allowed_extensions,
                                 max_total, max_files=MAX_NORMALIZED_FILES, outer_name=None, pdf_mode="auto"):
    """把 XLSX/XLSM、DOCX、PDF 容器的内嵌材料写成临时 ZIP。

    返回 ``{"kind", "warnings", "excluded", "extracted_files"}``；标准化 ZIP
    由 ``container_archive`` 继续执行统一的安全校验、公司分组和预算检查。
    """
    outer_path = Path(outer_path)
    allowed = {str(item).lower() for item in allowed_extensions}
    kind = detect_container_kind(outer_path, outer_name=outer_name)
    warnings, excluded = [], []
    writer = _NormalizedArchive(normalized_zip, max_total, max_files)
    try:
        if kind == "xlsx":
            _extract_xlsx(outer_path, writer, allowed, warnings, excluded, outer_name=outer_name)
        elif kind == "docx":
            _extract_docx(outer_path, writer, allowed, warnings, excluded, outer_name=outer_name)
        elif kind == "pdf":
            _extract_pdf(outer_path, writer, allowed, warnings, excluded, outer_name=outer_name, pdf_mode=pdf_mode)
        else:
            raise ContainerDocumentError("该文件不是 Office/PDF 容器")
        if writer.count == 0:
            raise ContainerDocumentError("未找到可提取的内嵌附件或图片")
    except Exception:
        writer.abort()
        raise
    writer.close()
    return {"kind": kind, "warnings": warnings, "excluded": excluded, "extracted_files": writer.count}
