# -*- coding: utf-8 -*-
"""诊断 1129护照31套.xlsx 的解析结果：真实数据行是什么样。"""
import sys
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATA = Path(r"D:\Documents\Trae-CN\temp_20261205_02\file-storage-system\.local\recognition\upload-batches\4c93541b89584390a9534b9ce2b59c6a\sheet\complete.data")

REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
DISPIMG = re.compile(r'DISPIMG\("([^"]+)"')
CELL_REF = re.compile(r"([A-Z]+)")


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def shared_strings(archive):
    try:
        root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    return ["".join(node.text or "" for node in item.iter() if local_name(node.tag) == "t")
            for item in root if local_name(item.tag) == "si"]


def first_sheet(archive):
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    sheets = [node for node in workbook.iter() if local_name(node.tag) == "sheet"]
    target = sheets[0].get(REL_NS + "id")
    rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = {node.get("Id"): node.get("Target") for node in rels}
    path = targets.get(target, "")
    path = path[1:] if path.startswith("/") else "xl/" + path
    return path


def cell_value(cell, shared):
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


with zipfile.ZipFile(DATA.open("rb")) as archive:
    shared = shared_strings(archive)
    sheet_path = first_sheet(archive)
    print("sheet:", sheet_path, "| sharedStrings:", len(shared))
    root = ET.fromstring(archive.read(sheet_path))
    count = 0
    for node in root.iter():
        if local_name(node.tag) != "row":
            continue
        count += 1
        if count > 8:
            break
        cells = {}
        for cell in node:
            if local_name(cell.tag) != "c":
                continue
            match = CELL_REF.match(cell.get("r", ""))
            if match:
                value = cell_value(cell, shared)
                if value.strip():
                    cells[match.group(1)] = value
        print(f"\n== 第 {count} 行，非空列：{sorted(cells.keys())}")
        for column in sorted(cells):
            value = cells[column]
            shown = value[:60].replace("\n", "\\n")
            disp = DISPIMG.search(value)
            tag = f" [DISPIMG {disp.group(1)}]" if disp else ""
            print(f"   {column}: {shown}{tag}")
