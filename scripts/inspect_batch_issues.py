# -*- coding: utf-8 -*-
"""列出今天所有批次的状态：组、文件接收情况、地址表状态（只读）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import sqlite3

DB = ROOT / ".local" / "recognition" / "cases.sqlite3"
conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
conn.row_factory = sqlite3.Row

print("---- 今天的批次 ----")
tokens = [row["token"] for row in conn.execute(
    "SELECT token FROM upload_batches WHERE created_at LIKE '2026-12-11%' ORDER BY rowid")]
for token in tokens:
    batch = conn.execute("SELECT * FROM upload_batches WHERE token=?", (token,)).fetchone()
    total = conn.execute("SELECT COUNT(*) FROM upload_files").fetchone()[0]
    groups = conn.execute(
        "SELECT COUNT(*) FROM upload_groups WHERE batch_token=?", (token,)).fetchone()[0]
    files = conn.execute("""
        SELECT COUNT(*) AS n, SUM(CASE WHEN f.status='received' THEN 1 ELSE 0 END) AS received
        FROM upload_files f JOIN upload_groups g ON g.token=f.group_token
        WHERE g.batch_token=?
    """, (token,)).fetchone()
    sheet = conn.execute("SELECT status FROM upload_sheets WHERE batch_token=?", (token,)).fetchone()
    print(f"批次 {token}")
    print(f"  创建于 {batch['created_at']} | 备注 {batch['note']!r} | 状态 {batch['status']}")
    print(f"  组 {groups} | 文件 {files['n']} | 已接收 {files['received'] or 0}")
    if sheet:
        print(f"  地址表状态 {sheet['status']}")
    else:
        print("  地址表记录缺失！")
    print()

print("---- 表结构参考 ----")
for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'upload%'"):
    print(row["name"])
conn.close()
