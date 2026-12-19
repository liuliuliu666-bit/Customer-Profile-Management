"""只读诊断历史失败档的公司候选与主体冲突，不写库、不重新 OCR。

使用方式：
  .venv\\Scripts\\python.exe scripts\\diagnose_company_candidates.py --case-no 20261212156
  .venv\\Scripts\\python.exe scripts\\diagnose_company_candidates.py --db <cases.sqlite3>

脚本只读取 cases.result、人工 edits 和 documents.cached 正文，用当前规则做内存
回放；默认只输出旧快照中公司名未自动采纳的档案。人工值仅在内存中模拟保留。
"""
from __future__ import annotations

import argparse
import copy
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.services import company_diagnostics, local_recognition


def load_json(text, default):
    try:
        return json.loads(text or "")
    except (TypeError, json.JSONDecodeError):
        return default


def stored_docs(conn, case_no):
    return [dict(row) for row in conn.execute(
        """SELECT d.id,d.filename,d.path,d.mime,d.size,d.role,d.digest,d.cached,
                  t.kind AS reviewed_type
           FROM documents d LEFT JOIN case_material_types t ON t.document_id=d.id
           WHERE d.case_no=? ORDER BY d.id""",
        (case_no,),
    )]


def cached_rows(document):
    payload = load_json(document["cached"], {})
    rows = payload.get("rows") or []
    return [[str(text), int(page), tuple(location) if isinstance(location, list) else location]
            for text, page, location in rows]


def replay_case(conn, row, today):
    case_no = row["case_no"]
    stored = load_json(row["result"], {})
    edits = load_json(row["edits"], {})
    documents = stored_docs(conn, case_no)
    materials = [{
        "id": item["id"], "filename": item["filename"], "path": item["path"],
        "mime": item["mime"] or "", "size": item["size"], "role": item["role"],
        "digest": item["digest"] or "", "reviewed_type": item["reviewed_type"],
    } for item in documents]
    texts = {}
    for item in documents:
        rows = cached_rows(item)
        if rows:
            texts[item["id"]] = {"rows": rows, "pages": ["cached"]}
    fields, checks, _ = local_recognition.extract_case(
        materials, texts, today, originals=None, cache_backfill=True,
    )
    auto_fields = copy.deepcopy(fields)
    # 人工值只在内存中复现，确保影子回放不会丢失已确认值。
    local_recognition.validate_fields(fields, checks, edits)
    return company_diagnostics.diagnose_case(
        case_no, stored, fields, edits,
        auto_field=company_diagnostics.company_field(auto_fields),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / ".local" / "recognition" / "cases.sqlite3")
    parser.add_argument("--case-no", action="append", default=[], help="只诊断指定档案，可重复传入")
    parser.add_argument("--all", action="store_true", help="包含旧快照中公司名已提取的档案")
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()

    db = args.db.resolve()
    if not db.is_file():
        raise SystemExit(f"数据库不存在：{db}")
    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if args.case_no:
            marks = ",".join("?" for _ in args.case_no)
            rows = list(conn.execute(
                f"SELECT case_no,result,edits FROM cases WHERE case_no IN ({marks}) ORDER BY case_no",
                tuple(args.case_no),
            ))
        else:
            rows = list(conn.execute("SELECT case_no,result,edits FROM cases ORDER BY case_no"))
        diagnoses = []
        for row in rows:
            stored = load_json(row["result"], {})
            stored_company = company_diagnostics.company_field(stored.get("fields"))
            if not args.case_no and not args.all and not company_diagnostics.is_candidate_failure(stored_company):
                continue
            try:
                diagnoses.append(replay_case(conn, row, args.today))
            except Exception as exc:  # 单档回放失败不阻断其他历史档案诊断
                diagnoses.append({"case_no": row["case_no"], "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    finally:
        conn.close()
    print(json.dumps({
        "mode": "read_only",
        "db": str(db),
        "summary": company_diagnostics.summarize(
            item for item in diagnoses if not item.get("error")),
        "errors": sum(bool(item.get("error")) for item in diagnoses),
        "cases": diagnoses,
    }, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
