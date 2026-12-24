"""进度表导出：把已建档案按 11.24进度表 的布局生成为 xlsx。

列布局与业务方提供的 WPS 进度表（真实 .et）逐列一致：
日期 / 序号组成档案编号（2026112483 → 2026-11-24 + 83），
行顺序与业务导入顺序一致（建档时间先后，同批按编号升序），
材料列按「有 / 无 / 有问题」三态填写，业务手工列（信誉分、查档备注、
法人名下、客户需求等）系统无数据，一律留空。
公司名、法人识别失败时不留空：改为「⚠ + 问题」标注；
备注、邮箱、电话、地址等列保持留空（业务要求）。
「法人（原始表）」为系统附加列，紧跟「法人」列插入（其余列右移一列）：
地址表该行的法人名，识别列之外单列对照，不参与 ⚠ 标注。
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import date, datetime
from typing import Any

from backend.app.permissions import case_scope
from backend.app.services.demo import contains_passport_motto

CASE_NO_RE = re.compile(r"^(\d{8})(\d{2,4})$")

# 35 列表头：真实 .et 进度表 34 列在第 5 列后插入系统附加列「法人（原始表）」
# （存地址表该行的法人名），其后各列顺次右移一列（0 起计列号 +1）。
HEADERS: tuple[str, ...] = (
    "日期", "序号", "公司名", "备注", "法人", "法人（原始表）", "操作人", "账号", "密码", "地址", "邮箱", "电话",
    "密码（不给客户）", "域名（不给客户）", "网址（不给客户）", "状态", "证件类型和到期时间",
    "查档备注", "法人SSN", "信誉报告", "信誉分", "EIN", "公司章程", "法人驾照", "法人护照",
    "法人照片", "法人照片AI", "申请通知书", "地址查验smarty", "地址街景", "查重", "房产信息",
    "租赁协议", "法人名下", "客户需求",
)

# 列号 -> 材料类型（0 起计），对应「有 / 无 / 有问题」三态材料列。
# 自「法人（原始表）」插入（列 5）后，原 34 列布局中列号 ≥5 的列全部右移一列。
MATERIAL_COLUMNS: tuple[tuple[int, str], ...] = (
    (18, "ssn_record"),          # 法人SSN
    (19, "credit_report"),       # 信誉报告
    (21, "ein_notice"),          # EIN（20 信誉分为手工列）
    (22, "articles"),            # 公司章程
    (23, "license"),             # 法人驾照
    (24, "passport"),            # 法人护照
    (25, "person_photo"),        # 法人照片（26 法人照片AI 为手工列）
    (27, "application_notice"),  # 申请通知书
    (31, "property_info"),       # 房产信息（32 租赁协议系统暂无独立材料）
)

SHEET_IMAGE_COLUMNS: tuple[tuple[int, str], ...] = (
    (28, "smarty"),              # 地址查验smarty
    (29, "street_view"),         # 地址街景
    (30, "duplicate_check"),     # 查重
)

# 材料列判「有问题」的告警码：与具体材料相关时才影响该材料列。
# 告警消息里带文件名（「「xxx.png」未读出正文」），按文件名定位到材料；
# 证件日期类告警（document_issue/expiry 等）只影响驾照/护照列。
DOC_ISSUE_PREFIXES = ("file_", "document_", "image_decoder_unavailable")
REVIEW_MARKS = ("identity_conflict", "ownership_review", "license_back_conflict",
                "company_subject_conflict", "identity_date_implausible", "conflict")
# 证件类告警 -> 只影响这两列的材料 kind
ID_DOC_KINDS = ("license", "passport")

AUTO_STATUS = "证件过期"


def _column_letter(index: int) -> str:
    """0 -> A, 26 -> AA, 34 -> AI（进度表共 35 列，超出单字母范围）。"""
    letter = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letter = chr(ord("A") + remainder) + letter
    return letter


def _empty_cells() -> list[str]:
    return [""] * len(HEADERS)


def parse_case_no(case_no: str) -> tuple[date, int] | None:
    """2026112483 -> (2026-11-24, 83)；非日期前缀编号返回 None（不进导出）。"""
    match = CASE_NO_RE.match(case_no or "")
    if not match:
        return None
    day = datetime.strptime(match.group(1), "%Y%m%d").date()
    return day, int(match.group(2))


def _materials(case: dict[str, Any]) -> set[str]:
    kinds = set()
    for document in case.get("documents") or []:
        kind = str(document.get("doc_type") or document.get("kind") or "")
        if kind:
            kinds.add(kind)
    return kinds


def _sheet_image_kinds(case: dict[str, Any]) -> set[str]:
    kinds = set()
    for image in case.get("sheet_images") or []:
        kind = str(image.get("kind") or "")
        if kind:
            kinds.add(kind)
    return kinds


def _fields(case: dict[str, Any]) -> dict[str, str]:
    return {field["key"]: field.get("value") or "" for field in case.get("fields") or []}


FIELD_STATUS_LABELS = {
    "conflict": "证据冲突",
    "unextracted": "未识别",
    "unreadable": "未识别",
    "low_confidence": "置信度低",
    "ownership_review": "归属待核",
    "multiple_candidates": "多个候选",
    "truncated": "名称不完整",
}

# 硬拒绝原因 -> 业务可读文案；与识别服务 case_core_fields/local_recognition 的 hard 码一致。
HARD_REASON_LABELS = {
    "subject_mismatch": "与档案主体名称不符",
    "label_blur": "标签模糊",
    "value_conflict": "取值超出正常长度",
}


def _row_text(lines, page, bbox) -> str:
    """按 bbox 找候选值所在 OCR 行：sources 的 bbox 即精确单行，取重叠面积最大的一行。"""
    if not lines or not bbox or len(bbox) != 4:
        return ""
    x0, y0, x1, y1 = bbox
    best_text, best_area = "", 0.0
    for text, text_page, location in lines:
        if text_page != page or not isinstance(location, tuple) or len(location) != 4:
            continue
        rx0, ry0, rx1, ry1 = location
        overlap_x = min(x1, rx1) - max(x0, rx0)
        overlap_y = min(y1, ry1) - max(y0, ry0)
        if overlap_x <= 0 or overlap_y <= 0:
            continue
        area = overlap_x * overlap_y
        if area > best_area:
            best_area, best_text = area, text.strip()
    return best_text


def _source_texts(field: dict[str, Any], doc_names: dict[str, str],
                  doc_rows: dict[int, list]) -> list[tuple[str, str]]:
    """候选证据位置 -> (文件名+页码+读出文本, 候选值文本)；bbox 反查不到时只给文件名。

    同一文件只保留一条证据：优先取读出文本的非空项；有值文本时跳过
    标签行（如「Entity Name:」「Limited Liability Company Name」），
    避免同页标签与值各占一条。
    """
    found: list[tuple[str, str]] = []
    best: dict[str, tuple[str, str]] = {}
    order: list[str] = []
    for source in field.get("sources") or []:
        name = doc_names.get(str(source.get("document_id") or "")) or str(source.get("filename") or "")
        if not name:
            continue
        page = source.get("page") or 1
        lines = doc_rows.get(source.get("document_id")) or []
        text = _row_text(lines, page, source.get("bbox"))
        place = f"{name} 第{page}页"
        if place not in best:
            order.append(place)
        old = best.get(place, ("", ""))
        better = text and (not old[1] or _looks_like_value(text, old[1]))
        if better:
            best[place] = (place, text)
        elif place not in best:
            best[place] = (place, "")
    for place in order:
        found.append(best.get(place, (place, "")))
    return found[:4]


def _looks_like_value(new: str, old: str) -> bool:
    """挑更像候选值的文本：表单标签（含冒号/纯字段名）让位于值文本。"""
    label_hints = (":", "：", "name", "entity", "type", "date", "signature")
    new_label = new.lower().rstrip().endswith(tuple(label_hints)) or any(h in new.lower() for h in (":", "："))
    old_label = old.lower().rstrip().endswith(tuple(label_hints)) or any(h in old.lower() for h in (":", "："))
    if new_label and not old_label:
        return False
    if old_label and not new_label:
        return True
    return False


def _field_problems(case: dict[str, Any], doc_rows: dict[int, list] | None = None) -> dict[str, str]:
    """关键列识别失败时的具体原因：校验消息 + 字段原因 + 冲突候选原文。

    冲突字段逐份列出各原件读出的候选值（如「24162821.pdf 第1页读出『PARKERMERE LLC』」），
    未识别字段说明缺什么；手动修正（manual）后的字段视为已解决，不再标注。
    """
    doc_rows = doc_rows or {}
    validations = case.get("validations") or []
    fields = case.get("fields") or []
    doc_names = {str(d.get("id") or ""): str(d.get("filename") or "")
                 for d in case.get("documents") or []}
    problems: dict[str, str] = {}
    messages = {}
    for item in validations:
        field_key = str(item.get("field_key") or "")
        if field_key and item.get("status") == "fail":
            messages.setdefault(field_key, str(item.get("message") or ""))
    for field in fields:
        key = str(field.get("key") or "")
        status = str(field.get("status") or "")
        value = str(field.get("value") or "").strip()
        if status == "manual" or (value and status in ("extracted", "manual")):
            continue
        label = FIELD_STATUS_LABELS.get(status)
        reason = str(field.get("reason") or "")
        if not reason and not label:
            continue
        parts = []
        if status == "conflict":
            # 冲突：逐份列出每份原件读出的候选值（如「24162821.pdf 第1页读出『PARKERMERE LLC』」），
            # 多份文件值不同时用户可直接看出哪两份在打架。
            evidences = []
            for place, text in _source_texts(field, doc_names, doc_rows):
                evidences.append(f"{place}读出「{text}」" if text else place)
            summary = reason if reason != "候选硬失败" else ""
            lead = f"{label}：{summary}，" if label and summary else (f"{label}：" if label else "")
            if evidences:
                parts.append(lead + "各原件读出：" + "；".join(evidences))
            else:
                parts.append((lead or "冲突：") + (reason or messages.get(key) or "请对照原件复核"))
        else:
            message = messages.get(key) or reason
            if label and message:
                parts.append(f"{label}：{message}")
            elif label:
                parts.append(label)
            elif message:
                parts.append(message)
            sources = []
            for source in field.get("sources") or []:
                name = doc_names.get(str(source.get("document_id") or "")) or str(source.get("filename") or "")
                if name and name not in sources:
                    sources.append(name)
            if sources:
                parts.append("原件：" + "、".join(sources[:2]))
        if parts:
            problems[key] = "；".join(parts)
    return problems


def _doc_issues(case: dict[str, Any]) -> list[dict[str, str]]:
    """与具体材料相关的告警明细：code + 消息里的文件名（「「xxx.png」…」）。"""
    issues = []
    for item in case.get("validations") or []:
        code = str(item.get("code") or "")
        if not (code.startswith(DOC_ISSUE_PREFIXES) or any(mark in code for mark in REVIEW_MARKS)):
            continue
        message = str(item.get("message") or "")
        match = re.search(r"「(.+?)」", message)
        issues.append({"code": code, "filename": match.group(1) if match else ""})
    return issues


def _kind_issues(issues: list[dict[str, str]], kind: str,
                 doc_kinds: dict[str, str]) -> bool:
    """该材料 kind 是否被点名：按文件名反查 doc_type，证件日期告警只影响驾照/护照。"""
    for issue in issues:
        code = issue["code"]
        if code.startswith("document_") or code in ("issue_unreadable", "expiry_unreadable"):
            if kind in ID_DOC_KINDS:
                return True
            continue
        filename = issue.get("filename") or ""
        if filename and doc_kinds.get(filename) == kind:
            return True
        # 无文件名的档案级复核告警（如主体冲突）不点名具体材料，不影响材料列。
    return False


def _material_mark(kind: str, kinds: set[str], kind_issue: bool) -> str:
    if kind in kinds:
        return "有问题" if kind_issue else "有"
    return "无"


def _id_expiry_text(values: dict[str, str]) -> str:
    """「驾照/2026.4.21」同款格式：证件类型与到期日均取法人证件字段。"""
    id_type = (values.get("officer.id_type") or "").strip()
    expire = (values.get("officer.id_expire") or "").strip()
    if not expire:
        return id_type
    parts = str(expire).replace("-", ".").replace("/", ".").split(".")
    if len(parts) == 3:
        expire = f"{int(parts[0])}.{int(parts[1])}.{int(parts[2])}"
    elif len(parts) == 2:
        expire = f"{int(parts[0])}.{int(parts[1])}"
    return f"{id_type}/{expire}" if id_type else expire


def _expired(values: dict[str, str]) -> bool:
    expire = (values.get("officer.id_expire") or "").strip()
    if not expire:
        return False
    try:
        return datetime.strptime(expire[:10], "%Y-%m-%d").date() < date.today()
    except ValueError:
        return False


def _batch_note(note: str) -> str:
    """档案备注以批次备注开头（建档时用「；」拼接），取首个分节作批次号列。"""
    first = re.split(r"[；;]", note or "", maxsplit=1)[0].strip()
    if not first or first.startswith(("来源文件夹：", "资料问题：", "地址表告警：")):
        return ""
    return first


# 公司名/法人列（0 起计列号 -> 字段 key）：识别失败时列内写「⚠」，其余列留空。
KEY_FIELD_COLUMNS: tuple[tuple[int, str], ...] = (
    (2, "company.name"),                # 公司名
    (4, "officer.name"),                # 法人
)

FIELD_COLUMN_LABELS = {
    "company.name": "公司名",
    "officer.name": "法人",
}


def row_for_case(case: dict[str, Any], doc_rows: dict[int, list] | None = None) -> list[str]:
    """单档 -> 35 列行值；公司名/法人识别失败写「⚠ + 具体冲突细节」，其余留空。"""
    summary = case.get("case") or {}
    parsed = parse_case_no(str(summary.get("case_no") or case.get("case_no") or ""))
    cells = _empty_cells()
    if parsed:
        day, sequence = parsed
        cells[0] = day.isoformat()
        cells[1] = str(sequence)
    values = _fields(case)
    problems = _field_problems(case, doc_rows)
    cells[3] = _batch_note(str(summary.get("note") or ""))
    credit = str(summary.get("credit_score") or "").strip()
    cells[20] = credit
    # 地址表列随档导出：账号(7)=邮箱、密码(8)=州密码、地址(9)、邮箱(10)、电话(11)。
    cells[7] = str(summary.get("email") or "").strip()
    cells[8] = str(summary.get("state_password") or "").strip()
    cells[12] = str(summary.get("password") or "").strip()
    company_name = (str(summary.get("company_name") or "").strip()
                    or str(values.get("company.name") or "").strip())
    cells[2] = company_name or ("⚠ " + problems["company.name"] if problems.get("company.name") else "")
    officer_value = str(values.get("officer.name") or
                        " ".join(part for part in (values.get("person.last_name") or "",
                                                   values.get("person.first_name") or "") if part)).strip()
    # 历史 OCR 可能把护照格言当成姓。仅导出时走已有兜底，不回写档案或覆盖人工值。
    manual = any(field["key"] in {"officer.name", "person.first_name", "person.last_name"}
                 and field.get("status") == "manual" and field.get("value")
                 for field in case.get("fields") or [])
    if not manual and contains_passport_motto(officer_value):
        officer_value = ""
        problems["officer.name"] = "法人姓名含护照格言，请核对原件"
    if not officer_value:
        # 识别未出法人（未完成/未提取）时逐层兜底：建档时匹配命中的表行法人名，
        # 其次来源文件夹名（编号与文件夹按法人名对齐，同源可靠）。
        # 其余识别值保持原样供对照。
        officer_value = str(summary.get("sheet_officer") or "").strip()
    if not officer_value:
        folder = ""
        for part in str(summary.get("note") or "").split("；"):
            if part.startswith("来源文件夹："):
                folder = part[len("来源文件夹："):].lstrip("-–— ").strip()
        officer_value = folder
    cells[4] = officer_value or ("⚠ " + problems["officer.name"] if problems.get("officer.name") else "")
    # 「法人（原始表）」紧跟「法人」列：地址表匹配行的法人名留档，始终如实展示
    # （不与识别列混用，业务可两相对照）。
    cells[5] = str(summary.get("sheet_officer") or "").strip()
    cells[9] = (str(summary.get("address") or "").strip()
                or str(values.get("company.principal_address") or "").strip())
    cells[10] = (str(summary.get("email") or "").strip()
                 or str(values.get("contact.email") or "").strip())
    cells[11] = (str(summary.get("phone") or "").strip()
                 or str(values.get("contact.phone") or "").strip())
    cells[15] = AUTO_STATUS if _expired(values) else ""
    cells[16] = _id_expiry_text(values)
    kinds = _materials(case)
    doc_kinds = {str(d.get("filename") or ""): str(d.get("doc_type") or d.get("kind") or "")
                 for d in case.get("documents") or []}
    issues = _doc_issues(case)
    for index, kind in MATERIAL_COLUMNS:
        cells[index] = _material_mark(kind, kinds, _kind_issues(issues, kind, doc_kinds))
    image_kinds = _sheet_image_kinds(case)
    for index, kind in SHEET_IMAGE_COLUMNS:
        cells[index] = _material_mark(kind, image_kinds, _kind_issues(issues, kind, doc_kinds))
    return cells


def rows_for_cases(cases: list[dict[str, Any]], doc_rows: dict[int, list] | None = None) -> list[list[str]]:
    doc_rows = doc_rows or {}
    rows = [row_for_case(case, doc_rows) for case in cases]
    rows.sort(key=lambda cells: (cells[0], int(cells[1]) if cells[1].isdigit() else 0))
    return rows


def _minimal_xlsx(rows: list[list[str]]) -> bytes:
    """生成仅含 sheet1 的 xlsx：表头加粗行 + 数据行，无样式依赖。"""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{ns}" xmlns:r="{rel_ns}">'
        '<sheets><sheet name="进度表" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'
    )
    types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )

    def cell(reference: str, value: str, style: str | None = None) -> str:
        escaped = (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        s = f' s="{style}"' if style else ""
        return f'<c r="{reference}"{s} t="inlineStr"><is><t>{escaped}</t></is></c>'

    # 宽度按 1 起计列号：公司名(C)=34、法人(E)=24、法人（原始表）(F)=24、
    # 邮箱(J)=40、地址(K)=30、电话(L)=16、证件(P)=18、状态(Q)=20。
    widths = ((1, "10"), (2, "6"), (3, "34"), (4, "10"), (5, "24"), (6, "24"), (10, "40"),
              (11, "30"), (12, "16"), (16, "18"), (17, "20"))
    sheet_parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<worksheet xmlns="{ns}">',
        "<cols>",
        *(f'<col min="{number}" max="{number}" width="{width}" customWidth="1"/>'
          for number, width in widths),
        "</cols>",
        "<sheetData>",
    ]
    header_cells = "".join(
        cell(f"{_column_letter(index)}1", header, "1") for index, header in enumerate(HEADERS)
    )
    sheet_parts.append(f'<row r="1">{header_cells}</row>')
    # 表头加粗样式
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        "</styleSheet>"
    )
    for row_number, cells in enumerate(rows, start=2):
        row_cells = "".join(
            cell(f"{_column_letter(index)}{row_number}", value)
            for index, value in enumerate(cells) if value
        )
        sheet_parts.append(f'<row r="{row_number}">{row_cells}</row>')
    sheet_parts.append("</sheetData></worksheet>")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", types)
        archive.writestr("_rels/.rels", package_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", styles)
        archive.writestr("xl/worksheets/sheet1.xml", "".join(sheet_parts))
    return buffer.getvalue()


def build_progress_xlsx(cases: list[dict[str, Any]], doc_rows: dict[int, list] | None = None) -> bytes:
    """cases: list_cases 已按导入顺序的档案详情；doc_rows 供冲突字段反查候选原文。"""
    return _minimal_xlsx(rows_for_cases(cases, doc_rows))


def load_cases_for_range(
    store: Any,
    user: dict[str, Any],
    start: str,
    end: str,
    batch_ids: list[int | str] | None = None,
) -> tuple[list[dict[str, Any]], dict[int, list]]:
    """按可选日期区间和日期批次取账号范围内已建档案（含详情与 OCR 行）。

    返回 (details, doc_rows)：doc_rows 以 document_id 索引缓存行，
    供冲突字段 bbox 反查候选原文。仅匹配 8 位纯数字日期前缀的编号；
    K 开头的占位编号不参与。回收站档案已改挂 -z 归档号（仍以日期开头），
    必须排除，否则详情查询会对已删档案抛 404 导致整次导出失败。
    """
    scope, scope_params = case_scope(user, "c", "owner")
    clauses = ["length(c.case_no) >= 10",
               "c.case_no GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]*'",
               "c.deleted_at IS NULL"]
    params: list[Any] = []
    if start:
        clauses.append("substr(c.case_no, 1, 8) >= ?")
        params.append(start.replace("-", ""))
    if end:
        clauses.append("substr(c.case_no, 1, 8) <= ?")
        params.append(end.replace("-", ""))
    clauses.append(scope)
    params.extend(scope_params)
    if batch_ids:
        numbered = sorted({int(item) for item in batch_ids if item != "ungrouped"})
        filters = []
        if numbered:
            filters.append("c.batch_id IN (" + ",".join("?" * len(numbered)) + ")")
            params.extend(numbered)
        if "ungrouped" in batch_ids:
            filters.append("c.batch_id IS NULL")
        if filters:
            clauses.append("(" + " OR ".join(filters) + ")")
    where = "WHERE " + " AND ".join(clauses)
    with store.db() as db:
        # 排序与业务导入顺序一致：先按建档时间（created_at），同批再按编号升序。
        numbers = [row["case_no"] for row in db.execute(
            """SELECT c.case_no FROM cases c JOIN accounts owner ON owner.id=c.owner_id
               """ + where + " ORDER BY c.created_at ASC, c.case_no ASC",
            params).fetchall()]
    details, doc_rows = store.progress_sheet_docs(numbers, user)
    return details, doc_rows
