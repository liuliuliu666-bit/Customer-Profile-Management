"""使用识别库缓存重新分类和恢复字段，不重新执行 OCR。

输入为本机隔离 cases.sqlite3 和原件目录。脚本默认只读 dry-run，--apply 时在
单个 BEGIN IMMEDIATE 事务里更新 result；cached 正文、人工 edits 和
case_material_types.reviewed_type 均不覆盖。重复运行按规范化结果比较，稳定跳过。
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.services import (
    case_requirements, local_recognition,
)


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


def type_map(result):
    return {int(doc_id): meta.get("doc_type")
            for doc_id, meta in (result.get("documents") or {}).items()}


def summarize_result(conn, case_no, documents, result_documents):
    rows = []
    for item in documents:
        meta = result_documents.get(item["id"], {})
        rows.append({
            **meta, "id": item["id"], "role": item["role"],
            "doc_type": item["reviewed_type"] or meta.get("doc_type"),
            "reviewed_type": item["reviewed_type"],
        })
    relations = {doc["address_relation"] for doc in rows
                 if doc.get("doc_type") in {"articles", "ein_notice"} and doc.get("address_relation")}
    primary = {doc.get("doc_type") for doc in rows if doc["role"] == "primary"}
    relation = next(iter(relations)) if len(relations) == 1 and {"articles", "ein_notice"} <= primary else "review"
    manual = conn.execute("SELECT manual_status FROM address_reviews WHERE case_no=?", (case_no,)).fetchone()
    if manual and manual[0]:
        relation = manual[0] if manual[0] in {"same", "different"} else "review"
    active = conn.execute(
        "SELECT 1 FROM jobs WHERE case_no=? AND status IN ('queued','running')", (case_no,)
    ).fetchone()
    return case_requirements.summarize(rows, bool(active), relation)


def blocked(field):
    return field.get("sources") and not field.get("value") and field.get("status") != "not_present"


def stats(plans):
    counts = Counter()
    transitions, prompts, field_reviews, affected, after_types = (Counter() for _ in range(5))
    for plan in plans:
        old_type, new_type = type_map(plan["old"]), type_map(plan["new"])
        for doc_id, current in new_type.items():
            previous = plan["manual_types"].get(doc_id) or old_type.get(doc_id)
            after_types[current or "unset"] += 1
            if previous != current:
                transitions[f"{previous or 'unset'} -> {current or 'unset'}"] += 1
        for category in ("missing", "review"):
            previous = set(plan["old_materials"][category])
            current = set(plan["new_materials"][category])
            prompts.update(f"{category} + {label}" for label in current - previous)
            prompts.update(f"{category} - {label}" for label in previous - current)
        old_fields = {field["key"]: field for field in plan["old"].get("fields", [])}
        changed_types = old_type != new_type
        for field in plan["new"].get("fields", []):
            key = field["key"]
            previous = old_fields.get(key, {})
            if blocked(previous):
                counts["prior_sourced_review"] += 1
                if field.get("value"):
                    counts["prior_review_recovered"] += 1
                    field_reviews[f"recovered | {key}"] += 1
                    if changed_types:
                        counts["prior_review_recovered_in_reclassified_cases"] += 1
                elif not blocked(field) and field.get("status") != "not_present":
                    counts["prior_review_lost_sources"] += 1
                    field_reviews[f"lost_sources | {key}"] += 1
            if blocked(field):
                counts["current_sourced_review"] += 1
                status = field.get("status") or "unset"
                field_reviews[f"{key} | {status}"] += 1
                affected[key] += 1
                if not blocked(previous):
                    counts["new_sourced_review"] += 1
            if changed_types and previous.get("value") and not field.get("value"):
                field_reviews[f"value_removed_in_reclassified_case | {key}"] += 1
        counts["changed_cases"] += plan["changed"]
        counts["scanned_cases"] += 1
        counts["manual_types_preserved"] += len(plan["manual_types"])
        counts["manual_fields_preserved"] += len(plan["manual_fields"])
        counts["manual_automatic_disagreements"] += len(plan["manual_conflicts"])
        counts["license_conflict_cases"] += any(check["code"] in {"license_back_conflict", "identity_conflict"}
                                               for check in plan["new"].get("checks", []))
    return {"totals": dict(counts), "types_after": dict(after_types),
            "type_transitions": dict(transitions), "prompt_changes": dict(prompts),
            "field_reviews": dict(field_reviews), "affected_cases_by_field": dict(affected)}


def keep_prior_identity_evidence(fields, old, document_ids):
    """保留撤回的历史来源供人工比较，历史候选不进入本轮评分。"""
    previous = {field["key"]: field for field in old.get("fields", [])}
    for field in fields:
        key = field["key"]
        if field.get("value") or not key.startswith(("person.", "officer.")):
            continue
        prior = previous.get(key, {})
        candidates = list(prior.get("prior_evidence", []))
        sources = prior.get("sources") or []
        if key == "officer.id_type" and prior.get("value") and not sources:
            # 旧证件类型只有类型值、没有行坐标；当前材料类型仍可提供文档级追溯。
            sources = [
                {"document_id": doc_id, "filename": "", "page": 1, "bbox": None, "line": None}
                for doc_id in document_ids
                if (old.get("documents") or {}).get(str(doc_id), {}).get("doc_type") in {
                    "license", "license_back", "passport",
                }
            ]
        if sources and (prior.get("value") or not field.get("sources")):
            candidates.append({"value": prior.get("value", ""), "sources": sources})
        unique = {}
        for candidate in candidates:
            refs = [ref for ref in candidate["sources"] if ref["document_id"] in document_ids]
            if refs:
                kept = {**candidate, "sources": refs}
                unique[json.dumps(kept, sort_keys=True)] = kept
        if unique:
            field["prior_evidence"] = list(unique.values())


def build_plan(conn, originals, row, today):
    """以单档缓存、历史类型和人工记录生成事务前可审计的候选结果。"""
    case_no = row["case_no"]
    old = load_json(row["result"], {})
    edits = load_json(row["edits"], {})
    documents = stored_docs(conn, case_no)
    current_docs = old.get("documents") or {}
    old_doc_types = type_map(old)
    materials = [{
        "id": item["id"], "filename": item["filename"], "path": item["path"],
        "mime": item["mime"] or "", "size": item["size"], "role": item["role"],
        "digest": item["digest"] or "", "reviewed_type": item["reviewed_type"],
        "historical_type": old_doc_types.get(item["id"]),
    } for item in documents]
    texts = {}
    for item in documents:
        rows = cached_rows(item)
        if rows:
            # 回填不替换图片解码和原 OCR 缓存。
            texts[item["id"]] = {"rows": rows, "pages": ["cached"]}
    fields, checks, document_results = local_recognition.extract_case(
        materials, texts, today, originals=originals, cache_backfill=True,
    )
    for item in documents:
        doc_id = item["id"]
        meta = dict(current_docs.get(str(doc_id), {}))
        for key in ("classification_origin", "license_pair", "person_link",
                    "passport_data_page", "address_relation", "other_subject"):
            meta.pop(key, None)
        extracted = document_results.get(doc_id, {})
        if not extracted.get("doc_type"):
            extracted = {key: value for key, value in extracted.items() if key not in {"engine", "page_count"}}
        meta.update(extracted)
        meta.pop("reviewed_type", None)
        if item["reviewed_type"]:
            meta["doc_type"] = item["reviewed_type"]
            meta["reviewed_type"] = item["reviewed_type"]
        document_results[doc_id] = meta
    manual_conflicts = [field["key"] for field in fields if field["key"] in edits
                        and field.get("value") and field["value"] != edits[field["key"]]]
    # 验证会原地叠加人工值。详情沿用同一逻辑再次校验，原始识别检查只存一份。
    local_recognition.validate_fields(fields, checks, edits)
    keep_prior_identity_evidence(fields, old, {doc["id"] for doc in documents})
    materials_summary = summarize_result(conn, case_no, documents, document_results)
    payload = {
        **old,
        "fields": fields,
        "checks": checks,
        "documents": {str(key): value for key, value in document_results.items()},
    }
    old_materials = summarize_result(
        conn, case_no, documents, {int(key): value for key, value in current_docs.items()},
    )
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    # 未开始识别的档案继续保持草稿；回填只处理有历史识别结果的档案。
    if not old:
        payload = old
        materials_summary = old_materials
    changed = bool(old) and serialized != json.dumps(old, ensure_ascii=False, sort_keys=True)
    return {
        "case_no": case_no, "document_ids": [item["id"] for item in documents],
        "old": old, "new": payload, "old_materials": old_materials,
        "new_materials": materials_summary, "changed": changed,
        "manual_fields": sorted(edits), "manual_conflicts": manual_conflicts if old else [],
        "manual_types": {doc["id"]: doc["reviewed_type"] for doc in documents if doc["reviewed_type"]},
        "previous_result": row["result"], "previous_edits": row["edits"],
        "input_digest": sha256(json.dumps(documents, sort_keys=True).encode()).digest(),
    }


def plan_backfill(conn, originals, today):
    plans = []
    for row in conn.execute("SELECT case_no,result,edits FROM cases ORDER BY case_no"):
        plan = build_plan(conn, originals, row, today)
        plans.append(plan)
    return plans


def apply_plans(conn, plans):
    changed = 0
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for plan in plans:
            if not plan["changed"]:
                continue
            case_no = plan["case_no"]
            row = conn.execute("SELECT result,edits FROM cases WHERE case_no=?", (case_no,)).fetchone()
            if row and load_json(row["result"], {}) == plan["new"] and row["edits"] == plan["previous_edits"]:
                continue
            fingerprint = sha256(json.dumps(stored_docs(conn, case_no), sort_keys=True).encode()).digest()
            active = conn.execute(
                "SELECT 1 FROM jobs WHERE case_no=? AND status IN ('queued','running')", (case_no,)
            ).fetchone()
            if (not row or row["result"] != plan["previous_result"] or row["edits"] != plan["previous_edits"]
                    or fingerprint != plan["input_digest"] or active):
                raise RuntimeError("Case inputs changed or recognition is active. Run a new preview when idle.")
            conn.execute("UPDATE cases SET result=? WHERE case_no=?",
                         (json.dumps(plan["new"], ensure_ascii=False), plan["case_no"]))
            changed += 1
    return changed


def public_report(plans):
    """只输出聚合计数、字段键和规则状态，供脱敏审计。"""
    return stats(plans)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--originals", required=True, type=Path)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    mode = "rw" if args.apply else "ro"
    conn = sqlite3.connect(args.db.resolve().as_uri() + f"?mode={mode}", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN")
    plans = plan_backfill(conn, args.originals, args.today)
    conn.rollback()
    report = public_report(plans)
    if args.apply:
        report["updated_cases"] = apply_plans(conn, plans)
    else:
        report["updated_cases"] = 0
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
