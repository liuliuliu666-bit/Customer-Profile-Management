"""历史公司主体失败档的只读诊断与回放摘要。

本模块不连接数据库、不执行 OCR、不写回档案；调用方负责只读打开本地快照，
再传入当前规则重放结果。输出只保留候选值、来源位置、冲突作用域和硬失败原因，
供离线评估恢复率与误合并风险。
"""
from __future__ import annotations

from collections import Counter

FAILURE_STATUSES = {
    "conflict", "ownership_review", "low_confidence", "multiple_candidates", "subject_mismatch",
}


def company_field(fields):
    return next((field for field in fields or () if field.get("key") == "company.name"), {})


def is_candidate_failure(field):
    """判断公司名字段是否属于“已读到候选但未自动采纳”的失败档。"""
    if not field or field.get("status") == "not_present":
        return False
    return field.get("status") in FAILURE_STATUSES or (
        not field.get("value") and bool(field.get("sources") or field.get("candidates")
                                         or field.get("candidate_groups"))
    )


def _source_view(sources):
    return [{
        "document_id": source.get("document_id"),
        "filename": source.get("filename"),
        "page": source.get("page"),
        "bbox": source.get("bbox"),
        "line": source.get("line"),
    } for source in sources or ()]


def _group_view(group):
    return {
        "value": group.get("value", ""),
        "normalized_value": group.get("normalized_value", group.get("value", "")),
        "status": group.get("status"),
        "rejected": bool(group.get("rejected")),
        "hard_reason": group.get("hard_reason"),
        "sources": _source_view(group.get("sources")),
        "rejected_sources": _source_view(group.get("rejected_sources")),
        "variants": [{
            "value": variant.get("value", ""),
            "normalized_value": variant.get("normalized_value", variant.get("value", "")),
            "variant_kind": variant.get("variant_kind"),
            "rejected": bool(variant.get("rejected")),
            "hard_reason": variant.get("hard_reason"),
            "sources": _source_view(variant.get("sources")),
            "rejected_sources": _source_view(variant.get("rejected_sources")),
        } for variant in group.get("variants") or ()],
    }


def _candidate_groups(field):
    groups = field.get("candidate_groups") or []
    if groups:
        return [_group_view(group) for group in groups]
    # 旧快照没有 candidate_groups；保留已有扁平候选，便于确认历史现场。
    legacy = []
    for candidate in field.get("candidates") or []:
        legacy.append({
            "value": candidate.get("value", ""), "normalized_value": candidate.get("normalized_value", ""),
            "status": "rejected" if candidate.get("rejected") else "suggested",
            "rejected": bool(candidate.get("rejected")),
            "hard_reason": candidate.get("hard_reason"), "sources": _source_view(candidate.get("sources")),
            "rejected_sources": [], "variants": [],
        })
    if not legacy and field.get("sources"):
        legacy.append({
            "value": field.get("value", ""), "normalized_value": "",
            "status": "unknown", "rejected": not bool(field.get("value")),
            "hard_reason": None, "sources": _source_view(field.get("sources")),
            "rejected_sources": [], "variants": [],
        })
    return legacy


def _causes(field, groups, conflict_reasons):
    causes = []
    for reason in conflict_reasons:
        code = reason.get("code")
        if code and code not in causes:
            causes.append(code)
    for group in groups:
        hard = group.get("hard_reason")
        if hard and hard not in causes:
            causes.append(hard)
        kinds = {variant.get("variant_kind") for variant in group.get("variants") or ()}
        if "ocr_variant" in kinds and "ocr_variant_merged" not in causes:
            causes.append("ocr_variant_merged")
        elif "format_variant" in kinds and "format_variant_merged" not in causes:
            causes.append("format_variant_merged")
    if not causes and field.get("status"):
        causes.append(field["status"])
    return causes


def diagnose_case(case_no, stored_result, replayed_fields, edits=None, *, auto_field=None):
    """对比旧快照与当前规则重放结果；不修改任一输入。"""
    edits = edits or {}
    stored = company_field(stored_result.get("fields"))
    replayed = company_field(replayed_fields)
    auto = auto_field or replayed
    groups = _candidate_groups(auto)
    conflict_reasons = list(auto.get("conflict_reasons") or ())
    manual = edits.get("company.name")
    return {
        "case_no": case_no,
        "stored_failure": is_candidate_failure(stored),
        "stored": {
            "value": stored.get("value", ""), "status": stored.get("status"),
            "reason": stored.get("reason"),
        },
        "replayed": {
            "value": replayed.get("value", ""), "status": replayed.get("status"),
            "method": replayed.get("method"), "reason": replayed.get("reason"),
        },
        "manual_value": manual,
        "manual_preserved": bool(manual is not None and replayed.get("method") == "manual"
                                 and replayed.get("value") == manual),
        "auto_recovered": bool(auto.get("value")) and not bool(stored.get("value")),
        "conflict_scope": auto.get("conflict_scope"),
        "conflict_reasons": conflict_reasons,
        "conflict_documents": sorted({
            reason.get("document_id") for reason in conflict_reasons
            if reason.get("scope") == "document" and reason.get("document_id") is not None
        }),
        "causes": _causes(auto, groups, conflict_reasons),
        "candidate_groups": groups,
    }


def summarize(diagnoses):
    cases = list(diagnoses)
    causes = Counter()
    scope = Counter()
    for item in cases:
        causes.update(item.get("causes") or ())
        if item.get("conflict_scope"):
            scope[item["conflict_scope"]] += 1
    return {
        "scanned_cases": len(cases),
        "stored_candidate_failures": sum(bool(item.get("stored_failure")) for item in cases),
        "auto_recovered_cases": sum(bool(item.get("auto_recovered")) for item in cases),
        "still_without_value": sum(not bool(item.get("replayed", {}).get("value")) for item in cases),
        "manual_preserved": sum(bool(item.get("manual_preserved")) for item in cases),
        "conflict_scopes": dict(scope),
        "causes": dict(causes),
    }
