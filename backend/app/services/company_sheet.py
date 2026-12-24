"""「99公司地址」表格解析：公司顺序与每行内嵌截图。

WPS 表格里图片以 =DISPIMG("ID_…") 公式内嵌在单元格，映射关系存在
xl/cellimages.xml（ID → rId → xl/media/imageN.png）。这里不引入第三方
依赖，直接按 OOXML/WPS 结构读取。行顺序就是档案编号的排序依据，
截图在导出材料包时随档导出。

不同批次的地址表列布局不固定（截图列会漂移），因此列含义按表头
关键词定位（HEADING_KEYWORDS），完全没有匹配时才回退到历史默认列位
M/N/O，并把判定来源与告警随行返回，供入档流程提示人工复核。
"""
from dataclasses import dataclass, field
from hashlib import sha256
import io
import re
import zipfile
import xml.etree.ElementTree as ET

SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PACKAGE_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
DISPIMG = re.compile(r'DISPIMG\("([^"]+)"')
CELL_REF = re.compile(r"([A-Z]+)")
MAX_ROWS = 2000

# 三类截图的业务含义与导出文件名（中文列名即业务名称）。
KIND_LABELS = {"smarty": "smarty截图", "street_view": "街景截图", "duplicate_check": "查重截图"}
LABELS = dict(KIND_LABELS)
# 历史默认列位：M→smarty、N→街景、O→查重。仅当表头定位不到时兜底。
DEFAULT_COLUMNS = {"smarty": "M", "street_view": "N", "duplicate_check": "O"}
# 表头关键词（归一后小写比较）；按 smarty→街景→查重 顺序裁决，避免
# 同义词交叉（如列头写「地址查验/Smarty」时两边都命中）。
HEADING_KEYWORDS = {
    "smarty": ("smarty", "地址查验", "地址核验", "usps", "dpv"),
    "street_view": ("街景", "房源照片", "street view", "streetview", "google"),
    "duplicate_check": ("查重", "重名", "duplicate", "sunbiz", "opencorporates"),
}
# 表格里与截图无关的列头词；「法人公司查重」是停用的文字列，防止
# 「查重」关键词误命中它。
# 表格里的信誉分列头关键词；列头定位不到时该列留空（部分批次表格没有此列）。
CREDIT_KEYWORDS = ("信誉分", "信用分", "credit")
# 联系信息列头关键词：地址/电话/邮箱/密码/州密码（进度表导出用）。
CONTACT_KEYWORDS = {
    "address": ("地址", "address"),
    "phone": ("电话", "phone"),
    "email": ("邮箱", "email", "邮件"),
    "password": ("密码",),
    "state_password": ("州密码",),
    "price": ("价格", "房租", "租金", "price", "rent"),
    "agent": ("中介", "agent", "经纪人"),
}
IGNORED_HEADINGS = ("法人公司查重", "法人", "公司名", "备注", "编号", "序号")
MAX_COLUMNS = 64


class SheetError(ValueError):
    """表格无法解析或缺少关键内容。"""


@dataclass
class SheetRow:
    index: int                 # 0 起的行序，即档案编号排序依据
    company: str
    officer: str
    images: dict               # 截图槽位（如 street_view_2） -> (filename, bytes)
    image_digests: dict        # 同一槽位 -> sha256
    credit_score: str = ""     # 信誉分列原值（空串表示表格里没填）
    address: str = ""          # 地址列（进度表「地址」列）
    phone: str = ""            # 电话列
    email: str = ""            # 邮箱列（进度表「账号」列）
    password: str = ""         # 密码列（进度表「密码（不给客户）」列）
    state_password: str = ""   # 州密码列（进度表「密码」列）
    price: str = ""            # 价格列（租房信息：如 $2,888/MO）
    agent: str = ""            # 中介姓名列（租房信息）
    warnings: list = field(default_factory=list)   # 解析告警（列漂移、缺图等）


def _norm(text):
    """表头归一：去空白与常见括号连字符后小写，供关键词匹配。"""
    return re.sub(r"[\s（）()【】\[\]_\-—/\\·.,，。:：]+", "", text or "").casefold()


def _column_letters(index):
    """0 起列号 → Excel 字母列名（0→A，25→Z，26→AA）。"""
    letters = ""
    while True:
        letters = chr(ord("A") + index % 26) + letters
        index = index // 26 - 1
        if index < 0:
            return letters


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def _shared_strings(archive):
    try:
        root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    return ["".join(node.text or "" for node in item.iter() if local_name(node.tag) == "t")
            for item in root if local_name(item.tag) == "si"]


def _sheet_paths(archive):
    """workbook.xml 里的全部工作表（按 workbook 顺序）→ xlsx 内部路径。"""
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    sheets = [node for node in workbook.iter() if local_name(node.tag) == "sheet"]
    if not sheets:
        raise SheetError("表格里没有工作表")
    rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = {node.get("Id"): node.get("Target") for node in rels}
    paths, members = [], set(archive.namelist())
    for sheet in sheets:
        path = targets.get(sheet.get(REL_NS + "id"), "")
        path = path[1:] if path.startswith("/") else "xl/" + path
        if path in members:
            paths.append(path)
    if not paths:
        raise SheetError("工作表文件缺失")
    return paths


def _cell_image_targets(archive, members):
    """DISPIMG ID → xl/media 成员路径。"""
    if "xl/cellimages.xml" not in members:
        return {}
    rels = {}
    if "xl/_rels/cellimages.xml.rels" in members:
        root = ET.fromstring(archive.read("xl/_rels/cellimages.xml.rels"))
        for node in root:
            if local_name(node.tag) == "Relationship":
                target = (node.get("Target") or "").lstrip("/")
                rels[node.get("Id")] = target if target.startswith("xl/") else "xl/" + target
    result = {}
    root = ET.fromstring(archive.read("xl/cellimages.xml"))
    for cell_image in root:
        if local_name(cell_image.tag) != "cellImage":
            continue
        name, embed = None, None
        for node in cell_image.iter():
            tag = local_name(node.tag)
            if tag == "cNvPr" and node.get("name", "").startswith("ID_"):
                name = node.get("name")
            elif tag == "blip":
                embed = node.get(REL_NS + "embed")
        if name and embed and embed in rels and rels[embed] in members:
            result[name] = rels[embed]
    return result


def _cell_value(cell, shared):
    kind = cell.get("t")
    text = None
    for node in cell:
        if local_name(node.tag) == "v":
            text = node.text
            break
    if kind == "s" and text is not None and text.lstrip("-").isdigit():
        index = int(text)
        return shared[index] if 0 <= index < len(shared) else ""
    return text or ""


def image_kind(slot):
    """批次清单用编号区分多张街景，入档和 OCR 仍使用标准类型。"""
    return "street_view" if re.fullmatch(r"street_view_[0-9]+", slot) else slot


def _heading_columns(header_cells):
    """按列独立定位。一旦识别到截图表头，禁止把其他列猜成缺失的类型。"""
    columns, matched = {}, {}
    for column, text in header_cells.items():
        normalized = _norm(text)
        if not normalized or any(bad in normalized for bad in IGNORED_HEADINGS):
            continue
        for kind, keywords in HEADING_KEYWORDS.items():
            if any(keyword in normalized for keyword in keywords):
                # 每列只归第一个命中的 kind（smarty→街景→查重），避免
                # 「地址查验(Smarty)」里的 street 误匹配 street view。
                matched.setdefault(kind, []).append(column)
                break
    for kind in HEADING_KEYWORDS:
        hits = sorted(matched.get(kind, []), key=lambda col: (len(col), col))
        for index, column in enumerate(hits if kind == "street_view" else hits[:1], 1):
            columns[kind if index == 1 else f"{kind}_{index}"] = column
    if columns:
        return columns, "header"
    return dict(DEFAULT_COLUMNS), "default"


def _credit_column(header_cells):
    """表头行里找信誉分列；找不到返回 None（该批次不填信誉分）。

    「法人公司查重」等列头也含「查重/信誉」近似字样，用 IGNORED_HEADINGS
    排除；命中多列时取最左列。
    """
    return _keyword_column(header_cells, CREDIT_KEYWORDS)


def _keyword_column(header_cells, keywords):
    """按关键词在表头行找列位；命中多列取最左列，找不到返回 None。"""
    hits = []
    for column, text in header_cells.items():
        normalized = _norm(text)
        if not normalized or any(bad in normalized for bad in IGNORED_HEADINGS):
            continue
        if any(keyword in normalized for keyword in keywords):
            hits.append(column)
    return min(hits) if hits else None


def _contact_columns(header_cells):
    """表头行里找地址/电话/邮箱/密码/州密码/价格/中介列；各自找不到时为 None。

    州密码须先于密码裁决：先按「州密码」锁定列，再从剩余列头里找「密码」。
    「州密码」列头找不到时，把「备注」列也作为州密码候选——部分批次
    （1129/1201 护照表）把州密码写在备注列里，而备注列平时被表头定位忽略。
    """
    found = {}
    used = set()
    for kind in ("state_password", "address", "phone", "email", "password", "price", "agent"):
        candidates = {c: t for c, t in header_cells.items() if c not in used}
        column = _keyword_column(candidates, CONTACT_KEYWORDS[kind])
        if column is None and kind == "state_password":
            column = _note_column(candidates)
        if column:
            found[kind] = column
            used.add(column)
    return found


def _note_column(header_cells):
    """表头行里找「备注」列位；找不到返回 None。"""
    for column, text in header_cells.items():
        if _norm(text) == "备注":
            return column
    return None


def _parse_sheet(root, images, media, shared):
    """解析单个工作表，返回 (rows, column_source)；没有数据行返回 None。

    「有数据行」的判定标准是至少一行既带 A 列公司名又带 DISPIMG 截图
    公式——费用确认单、银行信息这类杂表常被切行器拆出公司名碎片，纯
    文字行不算数，避免把杂表误当地址表选中。
    """
    rows = []
    data_rows = []
    header_cells, header_row_seen = {}, False
    columns, column_source = None, "default"
    credit_column = None
    contact_columns = {}
    for node in root.iter():
        if local_name(node.tag) != "row":
            continue
        row_cells = {}
        for cell in node:
            if local_name(cell.tag) != "c":
                continue
            match = CELL_REF.match(cell.get("r", ""))
            if not match:
                continue
            row_cells[match.group(1)] = _cell_value(cell, shared)
        company = (row_cells.get("A") or "").strip()
        if not header_row_seen and (not company or company == "公司名"):
            # 表头候选行：A 列为空，或 A 列就是「公司名」列头。先收集
            # 非空文字，等首个数据行出现时再统一定位列位。
            header_cells.update({c: v for c, v in row_cells.items() if v.strip()})
            continue
        if not columns:
            columns, column_source = _heading_columns(header_cells)
            credit_column = _credit_column(header_cells)
            contact_columns = _contact_columns(header_cells)
        header_row_seen = True
        if not company or company == "公司名":
            continue
        data_rows.append((row_cells, columns, column_source))
    if not any("DISPIMG" in (row_cells.get(col, "") or "")
               for row_cells, cols, _ in data_rows for col in (cols or {}).values()):
        # 全表没有任何截图公式：不是地址表（费用确认单/杂表），返回空让
        # parse 继续尝试后面的工作表。
        return None
    for row_cells, columns, column_source in data_rows:
        company = (row_cells.get("A") or "").strip()
        cells = {"company": company, "officer": (row_cells.get("C") or "").strip()}
        for kind, column in columns.items():
            value = row_cells.get(column, "")
            found = DISPIMG.search(value)
            if not found:
                continue
            cells[kind] = found.group(1)
        row = SheetRow(len(rows), cells["company"], cells["officer"], {}, {})
        if credit_column:
            row.credit_score = str(row_cells.get(credit_column, "") or "").strip()
        for kind, column in contact_columns.items():
            setattr(row, kind, str(row_cells.get(column, "") or "").strip())
        blobs = {}
        for kind, image_id in cells.items():
            if kind in ("company", "officer"):
                continue
            member = images.get(image_id)
            if member and image_kind(kind) in KIND_LABELS and member in media:
                blobs[kind] = (member.rsplit("/", 1)[-1], media[member])
        row.images = blobs
        if column_source == "default":
            # 无表头的旧版表格是常态，整批只提示一次（挂在首行），不算异常。
            if not rows:
                row.warnings.append("地址表未识别出截图列头，按历史默认列位 M/N/O 解析")
        present = {image_kind(slot) for slot in blobs}
        missing = [KIND_LABELS[k] for k in KIND_LABELS if k not in present]
        if missing and column_source == "header":
            row.warnings.append("缺少截图：" + "、".join(missing))
        rows.append(row)
        if len(rows) >= MAX_ROWS:
            break
    return (rows, column_source) if rows else None


def parse(data):
    """解析 xlsx 字节流，返回按行序排列的 SheetRow 列表。

    文件里可能有多个工作表（如「费用确认单」在前、真正的地址表在后的
    1129 表格）。逐表解析，取第一个真正解析出数据行的表。
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise SheetError("公司地址表不是有效的 xlsx/xlsm 文件") from None
    with archive:
        members = set(archive.namelist())
        shared = _shared_strings(archive)
        images = _cell_image_targets(archive, members)
        media = {path: archive.read(path) for path in set(images.values()) if path in members}
        fallback_error = None
        for sheet_path in _sheet_paths(archive):
            try:
                root = ET.fromstring(archive.read(sheet_path))
            except (KeyError, ET.ParseError) as error:
                fallback_error = error
                continue
            result = _parse_sheet(root, images, media, shared)
            if result is not None:
                rows, _ = result
                for row in rows:
                    row.image_digests = {kind: sha256(blob[1]).hexdigest()
                                         for kind, blob in row.images.items()}
                return rows
    if fallback_error is not None:
        raise SheetError("工作表内容无法读取") from None
    raise SheetError("表格里没有可识别的公司行（需要 A 列公司名）")


def normalize_name(value):
    """目录名与法人/公司名对齐：去破折号与空白、忽略大小写。"""
    return re.sub(r"[\s\W_]+", "", value, flags=re.UNICODE).casefold()
