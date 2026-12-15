# -*- coding: utf-8 -*-
"""用真实上传的 1129 表格验证多工作表解析（只读，不写库）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.services import company_sheet

DATA = ROOT / ".local" / "recognition" / "upload-batches" / "4c93541b89584390a9534b9ce2b59c6a" / "sheet" / "complete.data"
rows = company_sheet.parse(DATA.read_bytes())
print(f"解析出 {len(rows)} 行")
for row in rows[:5]:
    print(f"  #{row.index + 1} {row.company} | 法人={row.officer} | 截图={list(row.images)} | 告警={row.warnings}")
if len(rows) == 31:
    print("PASS：31 家公司全部解析")
else:
    print(f"FAIL：预期 31 行，实际 {len(rows)}")
