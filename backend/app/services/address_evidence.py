"""地址三站证据采集、版本历史和批次队列。

单案按 Smarty → OpenCorporates → Google 街景串行，批次最多并行两案。
每次都先落 running 版本，成功或待确认时保存证据文件；重试和历史版本只追加。
人工接管时队列暂停，已完成档案和版本不重建。
"""
from __future__ import annotations

import collections
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from threading import Lock
import json
import os
import secrets
import time
import traceback
import tempfile
import re

from backend.app import audit, storage_guard
from backend.app.services import (
    address_scheduler, browser_evidence, case_core_fields, demo, field_confidence, intake_rules, role_policy, smarty,
    sorting_attachments, sorting_subject, street_quality, subject_verification, verification_view,
)
from backend.app.services.browser_session import (
    NeedsHuman, NeedsNetwork, SiteBusy, SESSION, BrowserUnavailable, browser_temp_path, profile_path,
)
from backend.app.permissions import batch_scope
from backend.app.storage.local_case_store import ApiError

KINDS = ("smarty_evidence", "opencorporates_company", "street_view",
         "opencorporates_officer", "subject_verification")
KIND_LABELS = {
    "smarty_evidence": "Smarty 合并图",
    "opencorporates_company": "OpenCorporates 公司",
    "opencorporates_officer": "OpenCorporates 人员",
    "subject_verification": "主体核验",
    "street_view": "Google 街景",
}
MAX_CASES = 150
MAX_ATTEMPTS = 3
SAME_ADDRESS_REVIEW_THRESHOLD = 5
CONTROL_SCOPES = {"selected", "current_page", "first_five_pages", "all_filtered"}
KIND_DOMAINS = {
    "smarty_evidence": "smarty",
    "opencorporates_company": "opencorporates",
    "opencorporates_officer": "opencorporates",
    "street_view": "google_maps",
}
_ACTIVE: set[tuple[int, str]] = set()
_ACTIVE_LOCK = Lock()
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="address-evidence")
_DRIVERS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="address-evidence-driver")
_VISION = None
_TAKEOVER = None
LEASE_SECONDS = 90
WORKER_STALE_SECONDS = 20
NETWORK_RETRY_DELAY = float(os.environ.get("BOND_EVIDENCE_NETWORK_RETRY_DELAY", "5"))
STREET_VIEW_REVIEW_REASONS = {"该点无街景", "未能打开街景入口", "地点未命中或页面落到默认地图"}


def external_worker_mode():
    return os.environ.get("BOND_EVIDENCE_WORKER_MODE") == "subprocess"


def configure_vision(config):
    global _VISION
    _VISION = config


def _address_source(source):
    return {key: source.get(key) for key in (
        "document_id", "filename", "page", "line", "bbox", "confidence", "confidence_reasons") if source.get(key) is not None}


def _address_candidates(store, user, number, *, db=None):
    """Return complete and incomplete address candidates in deterministic precedence order."""
    if db is None:
        with store.db() as owned:
            return _address_candidates(store, user, number, db=owned)
    if db is not None:
        row = store.require_case(db, number, user)
        detail = store.detail_from(db, row)
        documents = [dict(item) for item in db.execute(
            "SELECT id,filename,cached FROM documents WHERE case_no=? AND role IN ('primary','witness') "
            "ORDER BY id", (number,))]
    field_map = {field["key"]: field for field in detail["fields"]}
    company = field_map.get("company.name", {})
    accepted_company = company.get("value") if company.get("status") in ("extracted", "verified") else ""
    candidates = []
    recognized = {str(item["id"]): item for item in detail.get("documents", [])}
    by_document = {}

    def add(field_key, value, score, kind, refs=None, reason=None):
        if not value:
            return
        components = smarty.address_components(value)
        candidates.append({
            "field": field_key, "value": value, "score": score, "source_kind": kind,
            "complete": smarty.complete(components), "components": components,
            "sources": [_address_source(source) for source in (refs or [])],
            "rejection_reason": reason,
        })

    for document in documents:
        cached = json.loads(document["cached"] or "{}")
        rows = [demo.Region(text, page, location if isinstance(location, int) else tuple(location))
                for text, page, location in cached.get("rows", [])]
        if not rows:
            continue
        kind = recognized.get(str(document["id"]), {}).get("doc_type")
        if kind not in {"ein_notice", "articles", "registration", "statement"}:
            classified, _, _, _ = intake_rules.classify(rows, document["filename"])
            kind = sorting_attachments.classify(rows, classified, document["filename"])
            if kind not in {"ein_notice", "articles", "registration", "statement"}:
                continue
        subject, _, conflicts = sorting_subject.subject_values(rows, kind)
        document_company = subject.get("company", ("",))[0]
        missouri = kind == "articles" and bool(sorting_subject.missouri_formation(rows).get("registration"))
        if conflicts:
            ownership = "材料主体字段冲突"
        elif not accepted_company:
            ownership = "档案公司名称未确认，无法核对地址归属"
        elif not document_company:
            ownership = "材料公司名称缺失，无法核对地址归属"
        elif sorting_subject.company_key(accepted_company, missouri=missouri) != sorting_subject.company_key(
                document_company, missouri=missouri):
            ownership = "地址材料属于另一家公司"
        else:
            ownership = None
        slots = list(case_core_fields.role_addresses(rows))
        if kind == "ein_notice":
            slots.extend(("mailing_address", value, refs)
                         for value, refs in case_core_fields.cp575_mailing_address(rows))
        by_document[document["id"]] = (ownership, slots)
        for role, value, refs in slots:
            reason = ("仅定位到注册代理地址，无法作为公司办公或通讯地址"
                      if role == "registered_agent_address" else ownership)
            add(f"source.{kind}.{role}", value, 80 if kind == "ein_notice" else 75,
                kind, [{"document_id": document["id"], "filename": document["filename"], "page": ref.page,
                        "line": ref.location if isinstance(ref.location, int) else None,
                        "bbox": ref.location if isinstance(ref.location, (list, tuple)) else None}
                       for ref in refs], reason)

    for role, score in (("principal_address", 100), ("mailing_address", 95), ("address", 85)):
        field_key = "company." + role
        field = field_map.get(field_key, {})
        value = field.get("value")
        if not value:
            continue
        refs = field.get("sources") or []
        reason = None
        if field.get("method") != "manual":
            if field.get("status") not in ("extracted", "verified"):
                reason = "公司地址字段尚未确认"
            else:
                matching = [(ownership, slot) for ref in refs
                            if ref.get("document_id") in by_document
                            for ownership, slots in [by_document[ref["document_id"]]]
                            for slot, found, _ in slots
                            if field_confidence.equivalent(role, found, value)]
                if not any(not ownership and slot != "registered_agent_address"
                           and (role == "address" or slot == role) for ownership, slot in matching):
                    reason = next((ownership for ownership, _ in matching if ownership),
                                  "公司地址缺少可核对的办公或通讯地址栏及主体来源")
        add(field_key, value, score, "structured_field", [
            {**ref, "filename": recognized.get(str(ref.get("document_id")), {}).get("filename")}
            for ref in refs], reason)

    # Keep every location. Equal values at the same precedence corroborate one another.
    return sorted(candidates, key=lambda item: (-item["score"], item["field"])), detail


def preflight(store, user, number, *, kinds=KINDS, ignore_active_item_id=None,
              allow_valid_evidence=False, db=None):
    """Check one case without creating a task; every rejection carries a stable code."""
    if db is None:
        with store.db() as owned:
            return preflight(
                store,
                user,
                number,
                kinds=kinds,
                ignore_active_item_id=ignore_active_item_id,
                allow_valid_evidence=allow_valid_evidence,
                db=owned,
            )
    if db is not None:
        store.require_case(db, number, user)
        latest_job = db.execute(
            "SELECT status FROM jobs WHERE case_no=? ORDER BY id DESC LIMIT 1", (number,)).fetchone()
        active = db.execute("""SELECT i.id,i.batch_id,i.status,b.status AS batch_status,b.pause_reason
                               FROM address_evidence_items i JOIN address_evidence_batches b ON b.id=i.batch_id
                               WHERE i.case_no=? AND i.status IN ('queued','running','needs_login','needs_network')
                               AND (? IS NULL OR i.id != ?)
                               AND b.status IN ('queued','running','paused','needs_login','needs_network')
                               ORDER BY i.id DESC LIMIT 1""",
                             (number, ignore_active_item_id, ignore_active_item_id)).fetchone()
        versions = [dict(item) for item in db.execute(
            "SELECT kind,status,invalid,superseded FROM address_evidence_versions "
            "WHERE case_no=? ORDER BY id DESC", (number,))]
    latest_versions = {}
    for version in versions:
        latest_versions.setdefault(version["kind"], version)
    valid_kinds = [kind for kind in kinds
                   if (version := latest_versions.get(kind))
                   and version["status"] in ("succeeded", "needs_review")
                   and not version["invalid"] and not version["superseded"]]
    if latest_job and latest_job["status"] != "succeeded":
        return {"case_no": number, "eligible": False, "code": "recognition_incomplete",
                "message": "识别未完成", "active_batch_id": None, "valid_kinds": valid_kinds}
    if active:
        status = active["batch_status"] if active["batch_status"] in (
            "needs_login", "needs_network") else active["status"]
        return {"case_no": number, "eligible": False, "code": "active_task",
                "message": "已有活动任务", "active_item_id": active["id"],
                "active_batch_id": active["batch_id"], "active_status": status,
                "reason": active["pause_reason"], "valid_kinds": valid_kinds}
    candidates, _detail = _address_candidates(store, user, number, db=db)
    if len(valid_kinds) == len(kinds) and not allow_valid_evidence:
        return {"case_no": number, "eligible": False, "code": "valid_evidence",
                "message": "已有有效证据", "active_batch_id": None,
                "valid_kinds": valid_kinds, "address_candidates": candidates}
    if not candidates:
        return {"case_no": number, "eligible": False, "code": "no_address",
                "message": "无主要办公地址、通讯地址或其他可恢复地址",
                "active_batch_id": None, "valid_kinds": valid_kinds, "address_candidates": []}
    usable = [item for item in candidates if item["complete"] and not item["rejection_reason"]]
    if not usable:
        rejection = list(dict.fromkeys(item["rejection_reason"] for item in candidates
                                       if item["complete"] and item["rejection_reason"]))
        return {"case_no": number, "eligible": False,
                "code": "address_unconfirmed" if rejection else "address_incomplete",
                "message": "；".join(rejection) if rejection else "地址不完整",
                "active_batch_id": None, "valid_kinds": valid_kinds, "address_candidates": candidates}
    selected = usable[0]
    peers = [item for item in usable if item["score"] == selected["score"] and
             item["field"].rsplit(".", 1)[-1] == selected["field"].rsplit(".", 1)[-1]]
    if any(not field_confidence.equivalent("address", item["value"], selected["value"])
           for item in peers):
        return {"case_no": number, "eligible": False, "code": "address_unconfirmed",
                "message": "同等优先级的公司地址冲突，请对照原件",
                "active_batch_id": None, "valid_kinds": valid_kinds, "address_candidates": candidates}
    return {"case_no": number, "eligible": True, "code": "ready", "message": "可以采集",
            "active_batch_id": None, "valid_kinds": valid_kinds,
            "selected_address": selected, "address_candidates": candidates}


def _now():
    return datetime.now(timezone.utc).timestamp()


def _holder_context(detail):
    """按档案别名和证件分栏选取姓名。进度表只用于检索，不能单独证明证件归属。"""
    fields = {field["key"]: field for field in detail["fields"]}

    def value(key):
        return (fields.get(key, {}).get("value") or "").strip()

    def confirmed(key):
        field = fields.get(key, {})
        return field.get("status") == "verified" or field.get("method") == "manual"

    names = [(confirmed(key), value(key)) for key in ("person.full_name", "officer.name")
             if value(key)]
    parts = ("person.first_name", "person.middle_name", "person.last_name")
    if value(parts[0]) and value(parts[-1]):
        names.append((all(confirmed(key) for key in parts if value(key)),
                      " ".join(value(key) for key in parts if value(key))))
    sheet = (detail["case"].get("sheet_officer") or "").strip()
    holder = max(names, key=lambda item: item[0])[1] if names else ""
    query = holder or sheet
    for other in [name for _, name in names] + [sheet]:
        if other and other.casefold() != query.casefold() and not subject_verification.same_name(query, other):
            return {"holder": "", "holder_issue": "法人姓名来源不一致，请核对档案、证件和进度表"}
    return {"holder": query, "sheet_only": bool(sheet and not holder)}


def _context(store, user, number, *, ignore_active_item_id=None, allow_valid_evidence=False):
    checked = preflight(store, user, number, ignore_active_item_id=ignore_active_item_id,
                        allow_valid_evidence=allow_valid_evidence)
    if not checked["eligible"]:
        raise ApiError(409 if checked["code"] == "recognition_incomplete" else 422,
                       checked["message"])
    selected = checked["selected_address"]
    with store.db() as db:
        row = store.require_case(db, number, user)
        detail = store.detail_from(db, row)
    fields = {field["key"]: field.get("value") for field in detail["fields"]}
    company = fields.get("company.name") or ""
    return {"case_no": number, "company": company, **_holder_context(detail),
            "address_field": selected["field"], "address_value": selected["value"],
            "address_components": {**selected["components"], "value": selected["value"]},
            "address_sources": selected["sources"]}


def _allowed_cases(store, user, case_nos, *, ignore_active_item_id=None,
                   allow_valid_evidence=False):
    unique = list(dict.fromkeys(case_nos))
    if len(unique) > MAX_CASES:
        raise ApiError(422, "单批最多 150 档")
    result = []
    for number in unique:
        try:
            context = _context(store, user, number, ignore_active_item_id=ignore_active_item_id,
                               allow_valid_evidence=allow_valid_evidence)
            result.append(context)
        except ApiError:
            continue
    return result


def preview(store, user, case_nos):
    allowed = _allowed_cases(store, user, case_nos)
    return {"cases": len(allowed), "unsupported": len(dict.fromkeys(case_nos)) - len(allowed),
            "artifacts": len(allowed) * len(KINDS),
            "concurrency": address_scheduler.settings(store)["max_workers"]}


def _has_active_item(db, case_nos):
    if not case_nos:
        return False
    marks = ",".join("?" for _ in case_nos)
    return db.execute(f"""SELECT 1 FROM address_evidence_items i
                         JOIN address_evidence_batches b ON b.id=i.batch_id
                         WHERE i.case_no IN ({marks})
                         AND i.status IN ('queued','running','needs_login','needs_network')
                         AND b.status IN ('queued','running','paused','needs_login','needs_network') LIMIT 1""",
                      case_nos).fetchone() is not None


def auto_enabled(store):
    return address_scheduler.settings(store)["auto_enabled"]


# 多档验证只放行该档的最新挑战。认领、重启恢复和队列统计必须共用相同条件。
CLAIMABLE_BATCH = """(b.status IN ('queued','running') OR (b.status='needs_login' AND
    (SELECT c.status FROM address_evidence_challenges c WHERE c.case_no=i.case_no
     AND c.captured_at>=i.started_at AND c.status IN ('verified','needs_login')
     ORDER BY c.id DESC LIMIT 1)='verified'))"""


def _queue_counts(db, auto_paused):
    """Classify queued cases by scheduler gates. Running cases stay in the in-flight count."""
    row = db.execute(f"""SELECT COUNT(*) AS backlog,
        COUNT(CASE WHEN {CLAIMABLE_BATCH}
              AND (b.origin='manual' OR NOT ?) THEN 1 END) AS executable,
        COUNT(CASE WHEN b.status='paused' OR ({CLAIMABLE_BATCH}
              AND b.origin!='manual' AND ?) THEN 1 END) AS paused,
        COUNT(CASE WHEN b.status IN ('needs_login','needs_network') AND NOT COALESCE({CLAIMABLE_BATCH},0)
              THEN 1 END) AS waiting_takeover
        FROM address_evidence_items i JOIN address_evidence_batches b ON b.id=i.batch_id
        WHERE i.status='queued' AND i.lease_until IS NULL""",
        (auto_paused, auto_paused)).fetchone()
    return row["backlog"], {key: row[key] for key in ("executable", "paused", "waiting_takeover")}


def settings(store):
    data = address_scheduler.settings(store)
    auto_pause_reason = address_scheduler.auto_pause_reason(store)
    with store.db() as db:
        active = db.execute("""SELECT COUNT(*) FROM address_evidence_items
                               WHERE status='running'""").fetchone()[0]
        auto_queued = db.execute("""SELECT COUNT(*) FROM address_evidence_items i
                                    JOIN address_evidence_batches b ON b.id=i.batch_id
                                    WHERE i.status='queued' AND b.origin IN ('auto','backfill')""").fetchone()[0]
        _, counts = _queue_counts(db, bool(auto_pause_reason))
    return {**data, "active_items": active, "auto_queued": auto_queued, "queue_counts": counts,
            "auto_pause_reason": auto_pause_reason,
            "runtime": address_scheduler.runtime_snapshot(store)}


def activity(store, user):
    """Return active batches through the same ownership scope as batch detail."""
    scope, params = batch_scope(user, "owner_id", "owner")
    active_states = ("queued", "running", "paused", "needs_login", "needs_network")
    sites = address_scheduler.settings(store)["sites"]
    marks = ",".join("?" for _ in active_states)
    with store.db() as db:
        rows = [dict(row) for row in db.execute(
            f"SELECT * FROM address_evidence_batches WHERE status IN ({marks}) AND ({scope}) "
            "ORDER BY updated_at DESC,id DESC", (*active_states, *params))]
        batches = []
        for row in rows:
            items = [dict(item) for item in db.execute(
                "SELECT id,case_no,status,reason,attempts,kinds_json,completed_kinds_json,"
                "started_at,heartbeat_at,running_kind "
                "FROM address_evidence_items WHERE batch_id=? ORDER BY id", (row["id"],))]
            counts = collections.Counter(item["status"] for item in items)
            waiting_login = counts["needs_login"] + (
                counts["queued"] if row["status"] == "needs_login" else 0)
            waiting_network = counts["needs_network"] + (
                counts["queued"] if row["status"] == "needs_network" else 0)
            current = next((item for item in items if item["status"] == "running"), None) or next(
                (item for item in items if item["status"] in ("needs_login", "needs_network")), None) or next(
                (item for item in items if item["status"] == "queued"), None)
            for item in items:
                item["kinds"] = json.loads(item.pop("kinds_json") or "[]")
                item["completed_kinds"] = json.loads(item.pop("completed_kinds_json") or "[]")
                item["stations"] = {}
                for kind in item["kinds"]:
                    version = db.execute(
                        """SELECT status,error,captured_at FROM address_evidence_versions
                           WHERE case_no=? AND kind=? AND captured_at>=?
                           ORDER BY id DESC LIMIT 1""",
                        (item["case_no"], kind, item["started_at"])).fetchone()
                    station = "queued"
                    detail = None
                    captured_at = None
                    if item["status"] == "running" and kind == item["running_kind"]:
                        station = "running"
                    elif version:
                        station = version["status"]
                        detail = version["error"]
                        captured_at = version["captured_at"]
                    elif kind in item["completed_kinds"]:
                        station = "succeeded"
                    challenge = None
                    # 恢复任务后旧挑战仍保留在历史里，不能再标成待接管。
                    if station == "needs_login" and row["status"] in ("running", "queued"):
                        station = "queued"
                        site = sites.get(address_scheduler.SITE_FOR_KIND.get(kind), {})
                        delay = site.get("cooldown_remaining", 0)
                        detail = f"站点冷却中，约 {int(delay)+1} 秒后重试" if delay else "等待重新采集"
                    if station == "queued" and item["status"] == "queued" and item["reason"] == "等待其他档案释放验证窗口":
                        detail = item["reason"]
                    if station == "needs_login" and row["status"] == "needs_login":
                        challenge = db.execute("""SELECT id,reason,status FROM address_evidence_challenges
                            WHERE case_no=? AND kind=? AND captured_at>=?
                            ORDER BY id DESC LIMIT 1""", (item["case_no"], kind, item["started_at"])).fetchone()
                        if challenge and challenge["status"] == "verified":
                            station, detail, challenge = "queued", "站点已验证，等待继续此档", None
                        elif item["status"] != "queued" or (challenge and challenge["status"] != "needs_login"):
                            challenge = None
                    item["stations"][kind] = {
                        "kind": kind, "site": KIND_DOMAINS.get(kind, kind),
                        "label": KIND_LABELS[kind], "status": station,
                        "reason": challenge["reason"] if challenge else detail, "captured_at": captured_at,
                        "challenge_id": challenge["id"] if challenge else None,
                    }
            if row["status"] == "needs_login" and any(item["started_at"] for item in items):
                waiting_login = sum(item["status"] == "queued" and any(
                    station["status"] == "needs_login" for station in item["stations"].values()
                ) for item in items)
            batches.append({
                **row,
                "current_case_no": current["case_no"] if current else None,
                "counts": {
                    "completed": row["completed"], "succeeded": row["succeeded"],
                    "needs_review": row["needs_review"], "failed": row["failed"],
                    "waiting_login": waiting_login,
                    "waiting_network": waiting_network,
                    "waiting_takeover": waiting_login + waiting_network,
                    "running": counts["running"], "queued": counts["queued"],
                },
                "remaining": counts["queued"] + counts["running"] + counts["needs_login"] + counts["needs_network"],
                "items": items,
            })
        pause_reason = address_scheduler.auto_pause_reason(store)
        _, queue_counts = _queue_counts(db, bool(pause_reason))
    runnable = sorted((batch for batch in batches if batch["status"] in ("queued", "running")
                       and (not pause_reason or batch["origin"] == "manual")),
                      key=lambda batch: (batch["origin"] != "manual", batch["id"]))
    next_case_no = next((item["case_no"] for batch in runnable for item in batch["items"]
                         if item["status"] == "queued"), None)
    health_data = health(store)
    worker = {
        **session_state(store),
        "healthy": health_data["healthy"],
        "maintenance": health_data["maintenance"],
        "browser_state": health_data["browser_state"],
        "heartbeat_age_seconds": health_data["heartbeat_age_seconds"],
    }
    return {
        "auto_enabled": auto_enabled(store),
        "worker": worker,
        "queue_counts": queue_counts,
        "batches": batches,
        "summary": {
            "active_batches": len(batches),
            "next_case_no": next_case_no,
            "waiting_network": sum(x["counts"]["waiting_network"] for x in batches),
            "current_case_no": next((item["current_case_no"] for item in batches if item["current_case_no"]), None),
            "completed": sum(x["completed"] for x in batches),
            "succeeded": sum(x["succeeded"] for x in batches),
            "needs_review": sum(x["needs_review"] for x in batches),
            "failed": sum(x["failed"] for x in batches),
            "waiting_login": sum(x["counts"]["waiting_login"] for x in batches),
            "waiting_takeover": sum(x["counts"]["waiting_takeover"] for x in batches),
            "remaining": sum(x["remaining"] for x in batches),
        },
    }


def stop_control_group(store, user, launch_group):
    """Cancel only batches created by one visible bulk-control invocation."""
    if not launch_group or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", launch_group):
        raise ApiError(422, "批次控制编号无效")
    scope, params = batch_scope(user, "owner_id", "owner")
    with store.db(write=True) as db:
        rows = [dict(row) for row in db.execute(
            """SELECT id,status FROM address_evidence_batches
               WHERE launch_group=? AND origin='control'
                 AND status IN ('queued','running','paused','needs_login','needs_network')
                 AND (""" + scope + ") ORDER BY id", (launch_group, *params))]
        ids = [row["id"] for row in rows]
        if not ids:
            return {"launch_group": launch_group, "stopped": True, "batch_ids": [], "status": "stopped"}
        marks = ",".join("?" for _ in ids)
        db.execute(f"""UPDATE address_evidence_batches
                       SET status='cancelled',pause_reason='控制栏已停止',updated_at=?
                       WHERE id IN ({marks})""", (_now(), *ids))
        db.execute(f"""UPDATE address_evidence_items
                       SET status='cancelled',lease_owner=NULL,lease_until=NULL
                       WHERE batch_id IN ({marks}) AND status IN
                       ('queued','running','needs_login','needs_network')""", (*ids,))
        audit.record(db, user, "address.control_stop", resource=f"address-control:{launch_group}",
                     after={"batch_ids": ids}, ip=user.get("ip", ""))
    return {"launch_group": launch_group, "stopped": True, "batch_ids": ids, "status": "stopped"}


def set_auto(store, user, enabled):
    address_scheduler.set_auto(store, user, enabled, user.get("ip", ""))
    return settings(store)


def update_settings(store, user, values):
    address_scheduler.save(store, user, values, user.get("ip", ""))
    return settings(store)


def create(store, user, case_nos, *, kinds=KINDS, confirmed=True, origin="manual",
           launch_group=None, scope=None, allow_valid_evidence=False):
    if not confirmed:
        raise ApiError(422, "请先确认采集范围")
    if not kinds or any(kind not in KINDS for kind in kinds):
        raise ApiError(422, "证据类型无效")
    unique = list(dict.fromkeys(case_nos))
    with store.db() as db:
        if _has_active_item(db, unique):
            raise ApiError(409, "部分档案正在采集，请等待原任务")
    allowed = _allowed_cases(store, user, case_nos,
                             allow_valid_evidence=allow_valid_evidence)
    if not allowed:
        raise ApiError(422, "没有可采集的完整公司地址")
    numbers = [item["case_no"] for item in allowed]
    if launch_group is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", launch_group):
        raise ApiError(422, "批次控制编号无效")
    if scope is not None and scope not in CONTROL_SCOPES:
        raise ApiError(422, "批次范围无效")
    if bool(launch_group) != bool(scope):
        raise ApiError(422, "批次范围和批次控制编号必须同时提供")
    if launch_group and origin == "manual":
        origin = "control"
    with store.db(write=True) as db:
        config = address_scheduler.settings_with_db(db)
        if origin == "auto":
            # Serialize the final automatic enqueue check with the settings write.
            if not config["auto_enabled"] or db.execute("""SELECT 1 FROM address_evidence_versions
                WHERE case_no=? AND status IN ('succeeded','needs_review') AND invalid=0
                LIMIT 1""", (numbers[0],)).fetchone():
                raise ApiError(409, "当前档案无需自动采集")
        if _has_active_item(db, numbers):
            raise ApiError(409, "部分档案正在采集，请等待原任务")
        batch_id = insert_batch(db, user, numbers, kinds, origin, config["max_workers"],
                                launch_group, scope)
    _wake(store, user, batch_id)
    return get_batch(store, user, batch_id)



def insert_batch(db, user, numbers, kinds, origin, worker_limit, launch_group, scope):
    """Insert a batch under the same write lock used to check active tasks."""
    now = _now()
    cursor = db.execute("""INSERT INTO address_evidence_batches
                           (owner_id,status,total,created_at,updated_at,origin,worker_limit,
                            estimated_remaining,launch_group,scope)
                           VALUES (?,'queued',?,?,?,?,?,?,?,?)""",
                        (user["id"], len(numbers), now, now, origin, worker_limit, len(numbers),
                         launch_group, scope))
    batch_id = cursor.lastrowid
    for number in numbers:
        db.execute("""INSERT INTO address_evidence_items(batch_id,case_no,kinds_json,status)
                      VALUES (?,?,?,'queued')""", (batch_id, number, json.dumps(kinds)))
    db.execute("UPDATE address_evidence_batches SET cursor_item_id=(SELECT MIN(id) FROM address_evidence_items WHERE batch_id=?) WHERE id=?",
               (batch_id, batch_id))
    return batch_id


def collect_one(store, user, number, *, force=False):
    with store.db() as db:
        active = _has_active_item(db, [number])
    if active and not force:
        raise ApiError(409, "本档正在采集")
    return create(store, user, [number])


def auto_collect(store, number):
    """识别终态或详情页请求时自动投递。条件不满足时跳过，详情入口先校验访问权限。"""
    if not auto_enabled(store):
        return None
    if address_scheduler.auto_pause_reason(store):
        return None
    with store.db() as db:
        owner = db.execute("SELECT owner_id FROM cases WHERE case_no=?", (number,)).fetchone()
    if not owner:
        return None
    try:
        return create(store, {"id": owner["owner_id"], "role": "user"}, [number], origin="auto")
    except ApiError as error:
        if error.status not in (404, 409, 422):
            raise
        return None


def backfill_preview(store):
    eligible = []
    reasons = {}
    admin = {"id": 0, "role": "superadmin"}
    with store.db() as db:
        rows = db.execute("SELECT case_no FROM cases ORDER BY created_at,case_no").fetchall()
    for row in rows:
        number = row["case_no"]
        with store.db() as db:
            running = db.execute("""SELECT 1 FROM address_evidence_items i
                                    JOIN address_evidence_batches b ON b.id=i.batch_id
                                    WHERE i.case_no=? AND i.status IN ('queued','running')
                                    AND b.status IN ('queued','running','needs_login','needs_network','paused')
                                    LIMIT 1""", (number,)).fetchone()
            active_job = db.execute("""SELECT 1 FROM jobs WHERE case_no=?
                                       AND status IN ('queued','running') LIMIT 1""", (number,)).fetchone()
            versions = db.execute("""SELECT kind,status,invalid,document_id
                                     FROM address_evidence_versions WHERE case_no=?""", (number,)).fetchall()
        if running:
            reasons["已在处理"] = reasons.get("已在处理", 0) + 1
            continue
        if active_job:
            reasons["识别未终态"] = reasons.get("识别未终态", 0) + 1
            continue
        try:
            context = _context(store, admin, number)
        except ApiError:
            reasons["地址不完整"] = reasons.get("地址不完整", 0) + 1
            continue
        valid = any(version["invalid"] == 0 and version["document_id"]
                    and version["status"] in ("succeeded", "needs_review")
                    and version["kind"] != "subject_verification" for version in versions)
        if valid:
            reasons["已有有效证据"] = reasons.get("已有有效证据", 0) + 1
            continue
        if any(version["invalid"] for version in versions):
            reasons["已人工标无效"] = reasons.get("已人工标无效", 0) + 1
            continue
        eligible.append({"case_no": number, "company": context["company"]})
        if len(eligible) >= 500:
            break
    return {"eligible": eligible, "total": len(eligible), "excluded": reasons,
            "truncated": len(eligible) >= 500,
            "artifacts": len(eligible) * len(KINDS),
            "concurrency": address_scheduler.settings(store)["max_workers"]}


def create_backfill(store, user, case_nos=None, confirmed=False):
    if not confirmed:
        raise ApiError(422, "请先确认全库补跑范围")
    if not auto_enabled(store):
        raise ApiError(409, "自动采集开启后才能创建全库补跑")
    pause_reason = address_scheduler.auto_pause_reason(store)
    if pause_reason:
        raise ApiError(409, pause_reason)
    preview_data = backfill_preview(store)
    eligible_order = [item["case_no"] for item in preview_data["eligible"]]
    allowed_numbers = set(eligible_order)
    numbers = [number for number in dict.fromkeys(case_nos or eligible_order)
               if number in allowed_numbers][:500]
    if not numbers:
        raise ApiError(422, "没有符合全库补跑条件的档案")
    with store.db(write=True) as db:
        numbers = [number for number in numbers if not _has_active_item(db, [number])]
        if not numbers:
            raise ApiError(409, "预览档案已有活动采集任务，请重新预览")
        config = address_scheduler.settings_with_db(db)
        if not config["auto_enabled"]:
            raise ApiError(409, "自动采集开启后才能创建全库补跑")
        limit = config["max_workers"]
        batch_id = insert_batch(db, user, numbers, KINDS, "backfill", limit, None, None)
        audit.record(db, user, "address.backfill_create", resource=f"batch:{batch_id}",
                     after={"total": len(numbers), "concurrency": limit}, ip=user.get("ip", ""))
    _wake(store, user, batch_id)
    return get_backfill(store, user, batch_id)


def get_backfill(store, user, batch_id):
    if user["role"] not in ("admin", "superadmin"):
        raise ApiError(403, "仅管理员可查看全库补跑")
    with store.db() as db:
        row = db.execute("SELECT * FROM address_evidence_batches WHERE id=? AND origin='backfill'",
                         (batch_id,)).fetchone()
        if not row:
            raise ApiError(404, "补跑批次不存在")
        items = [dict(item) for item in db.execute(
            "SELECT * FROM address_evidence_items WHERE batch_id=? ORDER BY id", (batch_id,))]
    remaining = sum(item["status"] in ("queued", "running") for item in items)
    return {**dict(row), "estimated_remaining": remaining, "items": items}


def backfill_command(store, user, batch_id, action, worker_limit=None):
    row = get_backfill(store, user, batch_id)
    if action == "pause" and row["status"] in ("queued", "running"):
        with store.db(write=True) as db:
            db.execute("""UPDATE address_evidence_batches SET status='paused',
                          pause_reason='人工暂停补跑',updated_at=? WHERE id=?""",
                       (_now(), batch_id))
    elif action == "resume" and row["status"] in ("paused", "cancelled", "needs_login", "needs_network"):
        if not auto_enabled(store):
            raise ApiError(409, "自动采集开启后才能继续补跑")
        reason = address_scheduler.auto_pause_reason(store)
        if reason:
            raise ApiError(409, reason)
        with store.db(write=True) as db:
            db.execute("""UPDATE address_evidence_batches SET status='running',pause_reason=NULL,
                          updated_at=? WHERE id=?""", (_now(), batch_id))
            db.execute("""UPDATE address_evidence_items SET status='queued',reason=NULL
                          WHERE batch_id=? AND status='cancelled'""", (batch_id,))
    elif action == "cancel" and row["status"] not in ("succeeded", "cancelled"):
        with store.db(write=True) as db:
            db.execute("UPDATE address_evidence_batches SET status='cancelled',updated_at=? WHERE id=?",
                       (_now(), batch_id))
            db.execute("""UPDATE address_evidence_items
                          SET status='cancelled',lease_owner=NULL,lease_until=NULL
                          WHERE batch_id=? AND status IN ('queued','running')""", (batch_id,))
    elif action == "concurrency":
        if not 1 <= int(worker_limit or 0) <= 8:
            raise ApiError(422, "补跑并发范围是 1-8")
        with store.db(write=True) as db:
            db.execute("UPDATE address_evidence_batches SET worker_limit=?,updated_at=? WHERE id=?",
                       (int(worker_limit), _now(), batch_id))
    else:
        raise ApiError(409, "当前补跑状态不允许此操作")
    with store.db(write=True) as db:
        audit.record(db, user, "address.backfill_" + action, resource=f"batch:{batch_id}",
                     after={"action": action, "worker_limit": worker_limit}, ip=user.get("ip", ""))
    return get_backfill(store, user, batch_id)


def _wake(store, user, batch_id, *, force=False):
    if external_worker_mode():
        return
    with _ACTIVE_LOCK:
        key = (str(store.root), batch_id)
        if key in _ACTIVE and not force:
            return
        _ACTIVE.add(key)
    _DRIVERS.submit(_drive_batch, store, user, batch_id)


def _require_batch(store, user, batch_id):
    scope, params = batch_scope(user, "owner_id", "owner")
    with store.db() as db:
        row = db.execute(f"SELECT * FROM address_evidence_batches WHERE id=? AND ({scope})",
                         [batch_id, *params]).fetchone()
    if not row:
        raise ApiError(404, "采集批次不存在")
    return dict(row)


def get_batch(store, user, batch_id):
    row = _require_batch(store, user, batch_id)
    with store.db() as db:
        items = [dict(item) for item in db.execute(
            "SELECT * FROM address_evidence_items WHERE batch_id=? ORDER BY id", (batch_id,))]
    for item in items:
        item["kinds"] = json.loads(item.pop("kinds_json"))
    return {**row, "items": items}


def _drive_batch(store, user, batch_id):
    key = (str(store.root), batch_id)
    try:
        _queue(store, user, batch_id)
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE.discard(key)


def _queue(store, user, batch_id):
    with store.db(write=True) as db:
        rows = db.execute("SELECT * FROM address_evidence_items WHERE batch_id=? AND status='queued' ORDER BY id",
                          (batch_id,)).fetchall()
        db.execute("""UPDATE address_evidence_batches SET status='running',pause_reason=NULL,updated_at=?
                      WHERE id=? AND status IN ('queued','running','paused','needs_login','needs_network')""",
                   (_now(), batch_id))
    futures = [_POOL.submit(_run_item, store, user, row["id"]) for row in rows[:2]]
    for future in futures:
        future.result()
    with store.db() as db:
        more = db.execute("SELECT 1 FROM address_evidence_items WHERE batch_id=? AND status='queued'",
                          (batch_id,)).fetchone()
        status = db.execute("SELECT status FROM address_evidence_batches WHERE id=?", (batch_id,)).fetchone()
    if more and status and status["status"] == "running":
        _queue(store, user, batch_id)
    elif status and status["status"] == "running":
        with store.db(write=True) as db:
            db.execute("UPDATE address_evidence_batches SET status='succeeded',updated_at=? WHERE id=? AND status='running'",
                       (_now(), batch_id))


def start_batch(store, user, batch_id, *, force=False):
    """启动服务时恢复排队批次；调用者可直接触发。"""
    _wake(store, user, batch_id, force=force)


def _save_document(store, number, kind, company, image):
    suffix, digest = ".png", sha256(image).hexdigest()
    storage_guard.ensure_capacity(store.root, len(image))
    role = "evidence:" + kind
    filename = demo.attachment_name(company, kind, suffix)
    path = store.originals / (secrets.token_hex(16) + suffix)
    path.write_bytes(image)
    storage_guard.reserve(store.root, len(image))
    with store.db(write=True) as db:
        row = store.require_case(db, number, {"id": 0, "role": "superadmin"})
        current = db.execute("""SELECT id FROM documents
                                WHERE case_no=? AND role=? AND digest=?""",
                             (number, role, digest)).fetchone()
        if current:
            return current["id"], filename
        cursor = db.execute("""INSERT INTO documents(case_no,filename,path,mime,size,role,digest)
                               VALUES (?,?,?,?,?,?,?)""",
                            (number, filename, path.name, "image/png", len(image), role, digest))
        document_id = cursor.lastrowid
        db.execute("INSERT INTO case_material_types(document_id,kind) VALUES (?,?)", (document_id, kind))
        db.execute("""INSERT INTO intake_entries(case_no,document_id,original_name,relative_path,extension,
                      digest,status) VALUES (?,?,?,?,?,?,'accepted')""",
                   (number, document_id, filename, filename, suffix, digest))
    return document_id, filename


def _version(store, number, kind, status, query, *, metadata=None, url="", document_id=None,
             error="", actor="automatic", manual=0, started=None, attempts=0, expected_version=None):
    now = _now()
    with store.db(write=True) as db:
        if kind == "street_view":
            latest = _latest_street(db, number)
            if expected_version is not None and (not latest or latest["id"] != expected_version or latest["invalid"]):
                raise ApiError(409, "街景已更新，请刷新后重新选择")
            # 人工选择可能发生在采集期间，必须在写锁内再检查。
            if not manual and latest and latest["manual"] and not latest["invalid"]:
                return latest["id"]
        db.execute("UPDATE address_evidence_versions SET superseded=1 WHERE case_no=? AND kind=? AND superseded=0",
                   (number, kind))
        cursor = db.execute("""INSERT INTO address_evidence_versions
            (case_no,kind,status,url,query,metadata_json,document_id,captured_at,captured_by,
             started_at,finished_at,attempts,error,manual)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (number, kind, status, url, query, json.dumps(metadata or {}, ensure_ascii=False), document_id,
             now, actor, started or now, now, attempts, error, manual))
    return cursor.lastrowid


async def _browser_capture(kind, context):
    if kind == "opencorporates_officer" and context.get("holder_issue"):
        return browser_evidence.Capture("needs_review", None, {"query": "", "zero_result": False},
                                        "", "", context["holder_issue"])
    # Optional API mode; the existing browser evidence path remains the default.
    if (kind == "smarty_evidence"
            and os.environ.get("BOND_SMARTY_EVIDENCE_MODE", "browser").lower() == "api"):
        return await browser_evidence.capture_smarty_api(context["address_components"])
    domain = "smarty" if kind == "smarty_evidence" else (
        "google_maps" if kind == "street_view" else "opencorporates")
    async with SESSION.page(domain) as page:
        try:
            if kind == "smarty_evidence":
                return await browser_evidence.capture_smarty(page, context["address_components"])
            if kind == "street_view":
                return await browser_evidence.capture_street_view(
                    page, context["address_components"], vision=_VISION)
            if kind == "opencorporates_company":
                return await browser_evidence.capture_opencorporates_company(
                    page, context["address_components"], context.get("company"))
            return await browser_evidence.capture_opencorporates_officer(
                page, context["holder"], context.get("company_metadata"))
        except SiteBusy:
            raise
        except (NeedsHuman, NeedsNetwork) as error:
            error.url = getattr(page, "url", None)
            try:
                error.screenshot = await page.screenshot(type="png", timeout=10000)
                error.features = {
                    "title": await page.title(),
                    "body": (await page.locator("body").inner_text(timeout=3000))[:3000],
                }
            except Exception:
                pass
            raise


def _apply_company_threshold(result):
    count = result.metadata.get("result_count")
    result.metadata["same_address_companies"] = count
    if isinstance(count, int) and count > SAME_ADDRESS_REVIEW_THRESHOLD \
            and result.status == "succeeded":
        result.status = "needs_review"
        result.reason = f"同址已注册 {count} 家公司，超过建议阈值 {SAME_ADDRESS_REVIEW_THRESHOLD}"


def _latest_metadata(store, number, kind):
    with store.db() as db:
        row = db.execute("""SELECT id,status,metadata_json,url FROM address_evidence_versions
                            WHERE case_no=? AND kind=? ORDER BY id DESC LIMIT 1""",
                         (number, kind)).fetchone()
    if not row:
        return None, {}, 0, ""
    try:
        metadata = json.loads(row["metadata_json"] or "{}")
    except ValueError:
        metadata = {}
    if row["status"] == "failed":
        metadata.setdefault("failure", "前序证据失败")
    return row["id"], metadata, row["id"], row["url"] or ""


def _subject_capture(store, number, context):
    company_id, company_meta, _, company_url = _latest_metadata(
        store, number, "opencorporates_company")
    officer_id, officer_meta, _, officer_url = _latest_metadata(
        store, number, "opencorporates_officer")
    company_detail = company_meta.get("detail") or {}
    policy = role_policy.resolve(
        store, company_detail.get("jurisdiction"), company_detail.get("company_type"))
    decision = subject_verification.decide(
        "" if context.get("sheet_only") else context["holder"], company_meta, officer_meta,
        [value for value in (company_id, officer_id) if value], policy=policy)
    status = {"passed": "succeeded", "blocked": "needs_review",
              "needs_review": "needs_review", "failed": "failed"}[decision["status"]]
    reason = "；".join(decision["reasons"])
    metadata = {
        **decision,
        "decision": decision["status"],
        "page_text": {
            "company": (company_meta.get("detail") or {}).get("page_text", ""),
            "person": (officer_meta.get("person") or {}).get("page_text", ""),
            "officers": (officer_meta.get("officers") or {}).get("page_text", ""),
        },
        "company_url": company_url,
        "officer_url": officer_url,
        "officers_url": officer_meta.get("officers_url", ""),
        "person_evidence_version": officer_id,
    }
    return browser_evidence.Capture(status, None, metadata, company_url, context["holder"], reason)


def _capture_stopped(store, context):
    """站点请求可能在停止后才返回。失去任务租约时不再重试或保存迟到的结果。"""
    if "capture_item_id" not in context:
        return False
    with store.db() as db:
        return not db.execute("""SELECT 1 FROM address_evidence_items
            WHERE id=? AND status='running' AND lease_owner IS ?""",
            (context["capture_item_id"], context["capture_owner"])).fetchone()


def _preserved_street_failure(store, number, metadata, reason):
    """在重采失败时保留上一张有效主图，同时把本次失败留给人工复核。

    外站的短暂限流、机位漂移或画布加载失败不应抹掉已经取得的证据。
    失败版本仍会成为最新版本，便于展示本次诊断，但沿用旧文档和 URL。
    """
    with store.db() as db:
        previous = db.execute(
            """SELECT id,document_id,url,metadata_json FROM address_evidence_versions
               WHERE case_no=? AND kind='street_view' AND status='succeeded'
                 AND invalid=0 AND document_id IS NOT NULL
               ORDER BY id DESC LIMIT 1""", (number,)).fetchone()
    if not previous:
        return None
    try:
        old_meta = json.loads(previous["metadata_json"] or "{}")
    except (TypeError, ValueError):
        old_meta = {}
    merged = {**old_meta, **(metadata or {}),
              "preserved_previous": True,
              "previous_version_id": previous["id"]}
    return {
        "status": "needs_review", "metadata": merged,
        "url": previous["url"] or "", "document_id": previous["document_id"],
        "error": reason or "本次重采失败，已保留上一张有效街景",
    }


def _capture_one(store, number, kind, context):
    if kind == "street_view":
        with store.db() as db:
            latest = _latest_street(db, number)
            if latest and latest["manual"] and not latest["invalid"]:
                return "succeeded", latest["id"]
    network_retried = False
    query = context.get("holder", "") if kind == "opencorporates_officer" else context["address_value"]
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if _capture_stopped(store, context):
            return "cancelled", None
        started = _now()
        try:
            result = _subject_capture(store, number, context) if kind == "subject_verification" \
                else SESSION.run(_browser_capture(kind, context))
        except SiteBusy as error:
            # 繁忙页没有可供接管的操作。保留当前站点配额，退避期间允许停止。
            if _capture_stopped(store, context):
                return "cancelled", None
            if attempt < MAX_ATTEMPTS:
                for _ in range(15 * attempt):
                    time.sleep(1)
                    if _capture_stopped(store, context):
                        return "cancelled", None
                continue
            version = _version(store, number, kind, "needs_review", query, error=str(error),
                               metadata={"site_busy": True}, started=started, attempts=attempt)
            return "needs_review", version
        except NeedsHuman as error:
            if _capture_stopped(store, context):
                return "cancelled", None
            _record_challenge_error(store, number, kind, "needs_login", error, started)
            SESSION.last_domain = {"smarty_evidence": "smarty", "street_view": "google_maps"}.get(
                kind, "opencorporates")
            SESSION.require_human("登录或验证码需要人工接管")
            version = _version(store, number, kind, "needs_login", query,
                               error="登录或验证码需要人工接管", started=started, attempts=attempt - 1)
            raise NeedsHuman(version)
        except NeedsNetwork as error:
            if _capture_stopped(store, context):
                return "cancelled", None
            _record_challenge_error(store, number, kind, "needs_network", error, started)
            if not network_retried:
                network_retried = True
                SESSION.resume()
                time.sleep(NETWORK_RETRY_DELAY)
                continue
            SESSION.last_domain = "smarty"
            SESSION.require_network("服务器出口被判定为 VPN")
            version = _version(store, number, kind, "needs_network", query,
                               error="服务器出口被判定为 VPN", started=started, attempts=attempt)
            raise NeedsNetwork(version)
        except Exception as error:
            if _capture_stopped(store, context):
                return "cancelled", None
            failure_meta = {"error_type": type(error).__name__}
            preserved = _preserved_street_failure(store, number, failure_meta, str(error)) \
                if kind == "street_view" else None
            version = _version(
                store, number, kind, preserved["status"] if preserved else "failed", query,
                metadata=preserved["metadata"] if preserved else failure_meta,
                url=preserved["url"] if preserved else "",
                document_id=preserved["document_id"] if preserved else None,
                error=preserved["error"] if preserved else str(error)[:1000],
                started=started, attempts=attempt)
            if kind == "subject_verification":
                break
            if attempt < MAX_ATTEMPTS:
                time.sleep(2 ** (attempt - 1))
                continue
            return "failed", version
        if _capture_stopped(store, context):
            return "cancelled", None
        document_id = filename = None
        if kind == "street_view" and result.street_images:
            selected = street_quality.default_index(result.metadata["candidates"])
            result.metadata["selected_index"] = selected
            for idx, raw in enumerate(result.street_images):
                candidate_id, name = _save_document(store, number, kind, context["company"], raw)
                candidate = result.metadata["candidates"][idx]
                candidate["document_id"] = candidate_id
                if idx == selected:
                    document_id, filename = candidate_id, name
                    result.metadata["heading"] = candidate["heading"]
                    result.url = candidate["url"]
        elif result.image:
            document_id, filename = _save_document(store, number, kind, context["company"], result.image)
        metadata = {**result.metadata, "document_filename": filename}
        if kind == "opencorporates_company":
            _apply_company_threshold(result)
            metadata.update(result.metadata)
        status = "needs_review" if (
            kind == "street_view" and result.status == "failed"
            and result.reason in STREET_VIEW_REVIEW_REASONS
        ) else result.status
        preserved = None
        if kind == "street_view" and status == "failed":
            preserved = _preserved_street_failure(store, number, metadata, result.reason)
            if preserved:
                status = preserved["status"]
                metadata = preserved["metadata"]
                result.url = preserved["url"]
                document_id = preserved["document_id"]
        version = _version(store, number, kind, status, result.query,
                           metadata=metadata, url=preserved["url"] if preserved else result.url,
                           document_id=document_id, error=preserved["error"] if preserved else result.reason,
                           started=started, attempts=attempt)
        if status != "failed":
            return status, version
        if kind == "subject_verification":
            break
        if attempt < MAX_ATTEMPTS:
            time.sleep(2 ** (attempt - 1))
    return "failed", version


def _record_challenge_error(store, number, kind, status, error, started):
    """把挑战现场留在本机，便于服务器端定位 Cookie、验证码或出口网络问题。"""
    screenshot_path = None
    image = getattr(error, "screenshot", None)
    if image:
        directory = store.root / "address-evidence-challenges"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{number}-{kind}-{int(_now() * 1000)}.png"
        path.write_bytes(image)
        screenshot_path = str(path)
    record_challenge(
        store, number, kind, status, str(error), getattr(error, "url", None),
        getattr(error, "features", {}) or {}, screenshot_path,
        int(max(0, _now() - started) * 1000),
    )


def _renew_item_lease(store, item_id, worker_id=None):
    now = _now()
    with store.db(write=True) as db:
        if worker_id:
            db.execute("""UPDATE address_evidence_items SET lease_until=?,heartbeat_at=?
                          WHERE id=? AND lease_owner=?""",
                       (now + LEASE_SECONDS, now, item_id, worker_id))
        else:
            db.execute("UPDATE address_evidence_items SET heartbeat_at=? WHERE id=?", (now, item_id))


def _run_item(store, user, item_id, *, blocked_kinds=()):
    with store.db(write=True) as db:
        item = db.execute("""SELECT i.*,b.origin,b.worker_limit,b.cursor_item_id
                             FROM address_evidence_items i JOIN address_evidence_batches b
                             ON b.id=i.batch_id WHERE i.id=?""", (item_id,)).fetchone()
        if not item or item["status"] not in ("queued", "running"):
            return
        started = item["started_at"] or _now()
        if item["status"] == "queued":
            db.execute("""UPDATE address_evidence_items
                          SET status='running',attempts=attempts+1,
                              started_at=COALESCE(started_at,?),heartbeat_at=?
                          WHERE id=?""", (started, started, item_id))
        batch_id = item["batch_id"]
        completed = set(json.loads(item["completed_kinds_json"] or "[]"))
    try:
        context = _context(
            store, user, item["case_no"], ignore_active_item_id=item_id,
            allow_valid_evidence=True)
        context.update(capture_item_id=item_id, capture_owner=item["lease_owner"])
        requested = json.loads(item["kinds_json"])
        waiting = {}
        deferred = False
        for kind in requested:
            if kind in completed:
                continue
            if kind in blocked_kinds:
                deferred = True
                continue
            with store.db() as db:
                current = db.execute("""SELECT i.status,b.status AS batch_status
                                        FROM address_evidence_items i
                                        JOIN address_evidence_batches b ON b.id=i.batch_id
                                        WHERE i.id=?""", (item_id,)).fetchone()
            if not current or current["status"] == "cancelled" or current["batch_status"] == "cancelled":
                return
            domain = KIND_DOMAINS.get(kind, kind)
            if domain in waiting:
                continue
            with store.db() as db:
                recent = db.execute("""SELECT 1 FROM address_evidence_versions
                                       WHERE case_no=? AND kind=? AND captured_at>=?
                                       AND status IN ('succeeded','needs_review') LIMIT 1""",
                                    (item["case_no"], kind, started)).fetchone()
            if recent:
                completed.add(kind)
                with store.db(write=True) as db:
                    db.execute("UPDATE address_evidence_items SET completed_kinds_json=?,heartbeat_at=? WHERE id=?",
                               (json.dumps(sorted(completed)), _now(), item_id))
                continue
            _renew_item_lease(store, item_id)
            current_context = context
            if kind == "opencorporates_officer":
                _, company_meta, _, _ = _latest_metadata(
                    store, item["case_no"], "opencorporates_company")
                current_context = {**context, "company_metadata": company_meta}
            try:
                with address_scheduler.site_permit(store, kind, defer_takeover=external_worker_mode() and not waiting):
                    with store.db(write=True) as db:
                        started_kind = db.execute("""UPDATE address_evidence_items SET running_kind=?
                            WHERE id=? AND status='running' AND lease_owner IS ?""",
                                                 (kind, item_id, item["lease_owner"])).rowcount
                    if not started_kind:
                        return
                    try:
                        status, _ = _capture_one(store, item["case_no"], kind, current_context)
                        if status == "cancelled":
                            return
                    finally:
                        with store.db(write=True) as db:
                            db.execute("""UPDATE address_evidence_items SET running_kind=NULL
                                WHERE id=? AND lease_owner IS ?""", (item_id, item["lease_owner"]))
            except address_scheduler.SiteOccupied:
                # 同一轮并发任务刚触发接管，归还租约，由下一轮按站点筛选。
                with store.db(write=True) as db:
                    db.execute("""UPDATE address_evidence_items SET status='queued',lease_owner=NULL,
                                  lease_until=NULL,reason='等待其他档案释放验证窗口'
                                  WHERE id=? AND status='running' AND lease_owner IS ?""",
                               (item_id, item["lease_owner"]))
                return
            except NeedsHuman:
                address_scheduler.failure(store, kind, "登录或验证码需要人工接管")
                waiting[domain] = "needs_login"
                SESSION.require_human("登录或验证码需要人工接管")
                continue
            except NeedsNetwork:
                address_scheduler.failure(store, kind, "服务器出口被判定为 VPN")
                waiting[domain] = "needs_network"
                SESSION.require_network("服务器出口被判定为 VPN")
                continue
            if status in ("succeeded", "needs_review"):
                address_scheduler.success(store, kind)
            elif kind != "subject_verification":
                address_scheduler.failure(store, kind, "采集失败")
            completed.add(kind)
            with store.db(write=True) as db:
                db.execute("UPDATE address_evidence_items SET completed_kinds_json=?,heartbeat_at=? WHERE id=?",
                           (json.dumps(sorted(completed)), _now(), item_id))
        with store.db() as db:
            current = db.execute("""SELECT i.status,b.status AS batch_status
                                    FROM address_evidence_items i
                                    JOIN address_evidence_batches b ON b.id=i.batch_id
                                    WHERE i.id=?""", (item_id,)).fetchone()
        if not current or current["status"] == "cancelled" or current["batch_status"] == "cancelled":
            return
        if waiting:
            status = "needs_login" if "needs_login" in waiting.values() else "needs_network"
            waiting_labels = []
            for domain, site_status in waiting.items():
                site = {"smarty": "Smarty", "opencorporates": "OpenCorporates",
                        "google_maps": "Google 街景"}.get(domain, domain)
                waiting_labels.append(f"{site}{'等待登录' if site_status == 'needs_login' else '出口待处理'}")
            reason = "；".join(waiting_labels) + "；其他已完成站点保留"
            with store.db(write=True) as db:
                changed = db.execute("""UPDATE address_evidence_items
                              SET status='queued',reason=?,lease_owner=NULL,lease_until=NULL
                              WHERE id=? AND status='running' AND lease_owner IS ?""",
                           (reason, item_id, item["lease_owner"]))
                if not changed.rowcount:
                    return
                db.execute("""UPDATE address_evidence_batches
                              SET status=?,pause_reason=?,updated_at=?
                              WHERE id=? AND status IN ('queued','running')""",
                           (status, reason, _now(), batch_id))
            return
        if deferred:
            # 只归还当前租约，保留已采集站点；依赖公司详情的主体核验随后执行。
            with store.db(write=True) as db:
                db.execute("""UPDATE address_evidence_items SET status='queued',lease_owner=NULL,
                              lease_until=NULL,reason='等待其他档案释放验证窗口'
                              WHERE id=? AND status='running' AND lease_owner IS ?""",
                           (item_id, item["lease_owner"]))
            return
        with store.db() as db:
            latest = {row["kind"]: row["status"] for row in db.execute(
                """SELECT kind,status FROM address_evidence_versions i
                   WHERE case_no=? AND id=(SELECT MAX(id) FROM address_evidence_versions
                   WHERE case_no=i.case_no AND kind=i.kind)""", (item["case_no"],))}
        statuses = [latest.get(kind, "failed") for kind in requested]
        final = "succeeded" if all(status == "succeeded" for status in statuses) else (
            "needs_review" if "needs_review" in statuses else "failed")
        reason = "；".join(f"{KIND_LABELS[kind]}待复核" for kind, status in
                           zip(json.loads(item["kinds_json"]), statuses) if status == "needs_review") or None
        with store.db(write=True) as db:
            changed = db.execute("""UPDATE address_evidence_items SET status=?,reason=?,lease_owner=NULL,lease_until=NULL
                          WHERE id=? AND status='running' AND lease_owner IS ?""",
                           (final, reason, item_id, item["lease_owner"]))
            if not changed.rowcount:
                return
            db.execute("""UPDATE address_evidence_batches SET
                completed=completed+1,succeeded=succeeded+?,needs_review=needs_review+?,failed=failed+?,
                estimated_remaining=MAX(0,estimated_remaining-1),updated_at=? WHERE id=?""",
                (int(final == "succeeded"), int(final == "needs_review"), int(final == "failed"),
                 _now(), batch_id))
            if item["origin"] in ("auto", "backfill"):
                # Later items can finish first. Keep the cursor at the earliest unfinished item.
                db.execute("""UPDATE address_evidence_batches SET cursor_item_id=COALESCE(
                    (SELECT MIN(id) FROM address_evidence_items
                     WHERE batch_id=? AND status IN ('queued','running')),
                    (SELECT MAX(id)+1 FROM address_evidence_items WHERE batch_id=?))
                    WHERE id=?""", (batch_id, batch_id, batch_id))
                address_scheduler.count_auto_db(db)
    except BrowserUnavailable as error:
        final, reason = "failed", str(error)
        with store.db(write=True) as db:
            changed = db.execute("""UPDATE address_evidence_items SET status='failed',reason=?,lease_owner=NULL,lease_until=NULL
                          WHERE id=? AND status='running' AND lease_owner IS ?""",
                           (reason, item_id, item["lease_owner"]))
            if not changed.rowcount:
                return
            db.execute("""UPDATE address_evidence_batches SET completed=completed+1,failed=failed+1,
                          updated_at=? WHERE id=?""", (_now(), batch_id))
    except Exception as error:
        frames = traceback.format_exc(limit=3).strip().splitlines()
        final, reason = "failed", " | ".join(frames[-3:]) or type(error).__name__
        with store.db(write=True) as db:
            changed = db.execute("""UPDATE address_evidence_items SET status='failed',reason=?,lease_owner=NULL,lease_until=NULL
                          WHERE id=? AND status='running' AND lease_owner IS ?""",
                           (reason, item_id, item["lease_owner"]))
            if not changed.rowcount:
                return
            db.execute("""UPDATE address_evidence_batches SET completed=completed+1,failed=failed+1,
                          updated_at=? WHERE id=?""", (_now(), batch_id))


def command(store, user, batch_id, action):
    row = _require_batch(store, user, batch_id)
    if action == "pause" and row["status"] in ("queued", "running"):
        with store.db(write=True) as db:
            db.execute("UPDATE address_evidence_batches SET status='paused',pause_reason=?,updated_at=? WHERE id=?",
                       ("人工暂停", _now(), batch_id))
    elif action == "resume" and row["status"] in (
            "queued", "running", "paused", "needs_login", "needs_network", "cancelled"):
        _require_command_worker(store)
        with store.db(write=True) as db:
            db.execute("UPDATE address_evidence_batches SET status='running',pause_reason=NULL,updated_at=? WHERE id=?",
                       (_now(), batch_id))
            db.execute("UPDATE address_evidence_items SET status='queued',reason=NULL WHERE batch_id=? AND status='cancelled'",
                       (batch_id,))
        if external_worker_mode():
            # 单档已释放接管，继续剩余队列只需调度，不能关闭已验证的浏览器上下文。
            if row["status"] != "paused":
                _command(store, batch_id, "resume")
        else:
            SESSION.resume()
            start_batch(store, user, batch_id, force=True)
    elif action == "cancel":
        # 与完成回写串行化。重复点击停止不会覆盖已完成状态，也不会复活等待登录的任务。
        with store.db(write=True) as db:
            db.execute("""UPDATE address_evidence_batches SET status='cancelled',pause_reason=NULL,updated_at=?
                          WHERE id=? AND status IN ('queued','running','paused','needs_login','needs_network')""",
                       (_now(), batch_id))
            db.execute("""UPDATE address_evidence_items SET status='cancelled',lease_owner=NULL,
                          lease_until=NULL,running_kind=NULL WHERE batch_id=?
                          AND status IN ('queued','running','needs_login','needs_network')
                          AND EXISTS (SELECT 1 FROM address_evidence_batches WHERE id=? AND status='cancelled')""",
                       (batch_id, batch_id))
    else:
        raise ApiError(409, "当前批次状态不允许此操作")
    return get_batch(store, user, batch_id)


def session_state(store=None):
    if external_worker_mode():
        return worker_state(store)
    state = SESSION.snapshot()
    if SESSION.takeover.is_set():
        state["status"] = SESSION.status if SESSION.status in ("needs_login", "needs_network") else "needs_login"
    return state


def _require_takeover_scope(store, user):
    """浏览器会话是全局的；活动项不能超出当前角色的档案可见范围。"""
    if user["role"] == "superadmin":
        return
    with store.db() as db:
        owners = [row["role"] for row in db.execute("""SELECT DISTINCT owner.role
            FROM address_evidence_batches b
            JOIN accounts owner ON owner.id=b.owner_id
            WHERE b.status IN ('queued','running','paused','needs_login','needs_network')""")]
        own = db.execute("""SELECT 1 FROM address_evidence_batches
                            WHERE owner_id=? AND status IN
                            ('queued','running','paused','needs_login','needs_network') LIMIT 1""",
                         (user["id"],)).fetchone()
    if not owners:
        return
    if user["role"] == "admin":
        allowed = all(role == "user" for role in owners)
    else:
        allowed = bool(own)
    if not allowed:
        raise ApiError(403, "当前没有属于可接管范围的地址批次")


def _require_command_worker(store, *, require_fresh=False):
    """Reject browser commands the current Worker cannot consume."""
    if not external_worker_mode():
        return
    with store.db() as db:
        state = db.execute("SELECT reason,updated_at FROM address_evidence_worker_state WHERE singleton=1").fetchone()
    if state and (state["reason"] or "").startswith("cutover maintenance;"):
        raise ApiError(409, "Worker 维护中，恢复后才能打开验证窗口或继续采集")
    if require_fresh and (not state or _now() - state["updated_at"] > WORKER_STALE_SECONDS):
        raise ApiError(503, "Worker 未连接，验证命令未提交")


def _challenge_scope(store, user, item_id):
    with store.db() as db:
        item = db.execute("SELECT case_no,batch_id FROM address_evidence_items WHERE id=?", (item_id,)).fetchone()
        if not item:
            raise ApiError(404, "采集任务不存在")
        store.require_case(db, item["case_no"], user)
    _require_batch(store, user, item["batch_id"])


def _pending_challenge(db, item_id, challenge_id):
    """Bind the current login challenge to an unfinished station of this task."""
    row = db.execute("""SELECT c.*,i.batch_id,i.kinds_json,i.completed_kinds_json FROM address_evidence_challenges c
        JOIN address_evidence_items i ON i.case_no=c.case_no
        JOIN address_evidence_batches b ON b.id=i.batch_id
        WHERE c.id=? AND i.id=? AND c.status='needs_login' AND c.captured_at>=i.started_at
          AND i.status='queued' AND b.status='needs_login'
          AND c.id=(SELECT MAX(other.id) FROM address_evidence_challenges other
                    WHERE other.case_no=c.case_no AND other.kind=c.kind)
          AND 'needs_login'=(SELECT v.status FROM address_evidence_versions v
                    WHERE v.case_no=c.case_no AND v.kind=c.kind AND v.captured_at>=i.started_at
                    ORDER BY v.id DESC LIMIT 1)""", (challenge_id, item_id)).fetchone()
    if (not row or row["kind"] not in json.loads(row["kinds_json"])
            or row["kind"] in json.loads(row["completed_kinds_json"])):
        raise ApiError(409, "该任务已不在此站点等待验证，请刷新")
    return row


def _viewer_hash(user, token):
    return sha256(f"oc-view:{user['id']}:{token}".encode()).hexdigest()


def challenge_view(store, user, item_id, challenge_id, body):
    """每帧重新校验档案、任务、接管人、短期令牌及最新打开命令，输入绝不进入队列表。"""
    _challenge_scope(store, user, item_id)
    _require_command_worker(store, require_fresh=True)
    target = f"{item_id}:{challenge_id}"
    token, event = body.get("token"), body.get("event")
    if not isinstance(token, str) or not token or not verification_view.valid_event(event):
        raise ApiError(422, "无效的验证操作")
    with store.db() as db:
        challenge = _pending_challenge(db, item_id, challenge_id)
        row = db.execute("""SELECT id,domain,token_hash,finished_at FROM address_evidence_commands
                            WHERE action='challenge_open' ORDER BY id DESC LIMIT 1""").fetchone()
    if (KIND_DOMAINS.get(challenge["kind"]) != "opencorporates" or not row or row["domain"] != target
            or not row["finished_at"] or _now() - row["finished_at"] >= verification_view.TTL
            or not secrets.compare_digest(row["token_hash"] or "", _viewer_hash(user, token))):
        raise ApiError(409, verification_view.CLOSED)
    try:
        result = verification_view.exchange(store.root, row["id"], target, event)
    except (OSError, ValueError):
        raise ApiError(503, "验证窗口连接中断，请重新打开") from None
    if result.get("error"):
        raise ApiError(409, result["error"])
    return result


def challenge_command(store, user, item_id, challenge_id, action, *, viewer=False):
    """Queue an authorized command for a specific task and challenge."""
    _challenge_scope(store, user, item_id)
    _require_command_worker(store, require_fresh=True)
    if not external_worker_mode():
        raise ApiError(409, "此入口需要独立地址 Worker")
    with store.db(write=True) as db:
        challenge = _pending_challenge(db, item_id, challenge_id)
        token = (secrets.token_urlsafe(32) if viewer and action == "open"
                 and KIND_DOMAINS.get(challenge["kind"]) == "opencorporates"
                 and (store.root / verification_view.SOCKET).is_socket() else None)
        target = f"{item_id}:{challenge_id}"
        action = f"challenge_{action}"
        pending = db.execute("""SELECT id FROM address_evidence_commands
            WHERE action=? AND domain=? AND status IN ('queued','running') ORDER BY id DESC LIMIT 1""",
            (action, target)).fetchone()
        if pending:
            if token:
                raise ApiError(409, "验证页正在打开，请稍后重试")
            return {"id": pending["id"]}
        cursor = db.execute("""INSERT INTO address_evidence_commands(action,domain,status,created_at,token_hash)
                              VALUES (?,?,'queued',?,?)""", (action, target, _now(),
                                                              _viewer_hash(user, token) if token else None))
        audit.record(db, user, "address." + action, resource=f"task:{item_id}",
                     after={"challenge_id": challenge_id}, ip=user.get("ip", ""))
        return {"id": cursor.lastrowid, **({"viewer": token} if token else {})}


def challenge_command_status(store, user, item_id, challenge_id, command_id):
    _challenge_scope(store, user, item_id)
    with store.db() as db:
        result = db.execute("""SELECT status,result FROM address_evidence_commands
            WHERE id=? AND domain=? AND action IN ('challenge_open','challenge_resume')""",
            (command_id, f"{item_id}:{challenge_id}")).fetchone()
    if not result:
        raise ApiError(404, "验证命令不存在")
    return {"status": result["status"], "result": json.loads(result["result"] or "null")}


def _execute_challenge(store, action, target):
    item_id, challenge_id = map(int, target.split(":"))
    with store.db() as db:
        challenge = _pending_challenge(db, item_id, challenge_id)
    domain = KIND_DOMAINS[challenge["kind"]]
    if action == "challenge_open":
        opened = SESSION.open_challenge(domain, challenge["url"], target)
        if not opened.get("result_ready"):
            return opened
    result = SESSION.verify_challenge(target)
    if result["status"] != "verified":
        return result
    with store.db(write=True) as db:
        current = _pending_challenge(db, item_id, challenge_id)
        others = db.execute("""SELECT 1 FROM address_evidence_items WHERE batch_id=? AND id!=?
            AND status IN ('queued','running','needs_login','needs_network') LIMIT 1""",
            (current["batch_id"], item_id)).fetchone()
        db.execute("UPDATE address_evidence_challenges SET status='verified' WHERE id=?", (challenge_id,))
        if domain == "opencorporates" and result.get("result_ready"):
            # 只清理此次登录挑战造成的等待。站点限流和其他站点的退避保持原状。
            db.execute("""UPDATE address_evidence_settings SET
                value=json_set(value,'$.opencorporates.cooldown_until',0,'$.opencorporates.failures',0,
                               '$.opencorporates.reason','')
                WHERE key='site_state' AND json_valid(value)
                AND json_extract(value,'$.opencorporates.reason')='登录或验证码需要人工接管'""")
        db.execute("""UPDATE address_evidence_batches SET status=?,pause_reason=?,updated_at=? WHERE id=?""",
                   ("needs_login" if others else "running", "已放行当前档案，其他档案保留进度" if others else None,
                    _now(), current["batch_id"]))
    if domain == "opencorporates" and result.get("result_ready"):
        browser_evidence.verified_oc_result()
    SESSION.release_challenge()
    return {"status": "resumed", "reason": "已通过站点检查，继续当前档案"}


def open_login(store, user, domain=None):
    global _TAKEOVER
    _require_takeover_scope(store, user)
    _require_command_worker(store)
    try:
        if external_worker_mode():
            token = secrets.token_urlsafe(24)
            _command(store, None, "open_login", domain,
                     token_hash=sha256(token.encode()).hexdigest(),
                     expires_at=time.time() + 1800)
            result = worker_state(store)
            result["takeover_url"] = "/api/address-evidence/takeover?token=" + token
            return result
        result = SESSION.open_login(domain)
        if result["status"] in ("needs_login", "needs_network"):
            token = secrets.token_urlsafe(24)
            _TAKEOVER = (token, time.monotonic() + 1800)
            result["takeover_url"] = "/api/address-evidence/takeover?token=" + token
        return result
    except BrowserUnavailable as error:
        raise ApiError(503, str(error)) from None
    except Exception as error:
        raise ApiError(502, f"登录窗口打开失败：{type(error).__name__}") from None


def resume_session(store, user=None):
    global _TAKEOVER
    if user is not None:
        _require_takeover_scope(store, user)
        _require_command_worker(store)
    _TAKEOVER = None
    if external_worker_mode():
        with store.db(write=True) as db:
            db.execute("""UPDATE address_evidence_commands SET consumed_at=?
                          WHERE action='open_login' AND consumed_at IS NULL""", (_now(),))
        _command(store, None, "resume")
        return worker_state(store)
    return SESSION.resume()


def takeover(store, token):
    if external_worker_mode():
        digest = sha256(token.encode()).hexdigest()
        with store.db(write=True) as db:
            row = db.execute("""SELECT * FROM address_evidence_commands
                                WHERE action='open_login' AND token_hash=? AND consumed_at IS NULL
                                ORDER BY id DESC LIMIT 1""", (digest,)).fetchone()
            if not row or (row["expires_at"] or 0) < time.time():
                raise ApiError(410, "接管入口已失效，请重新打开站点")
            db.execute("UPDATE address_evidence_commands SET consumed_at=? WHERE id=?",
                       (_now(), row["id"]))
        port = os.environ.get("BOND_BROWSER_DEBUG_PORT", "").strip()
        return {
            "mode": "server_loopback" if port else "server_desktop",
            "debug_url": "http://127.0.0.1:" + port + "/json/list" if port else None,
            "forward_port": int(port) if port.isdigit() else None,
            "instructions": "先通过 SSH 转发服务器回环端口，或在服务器桌面接管 Chrome。",
            "session": worker_state(store),
        }
    if not _TAKEOVER or _TAKEOVER[0] != token or _TAKEOVER[1] < time.monotonic():
        raise ApiError(410, "接管入口已失效，请重新打开站点")
    port = os.environ.get("BOND_BROWSER_DEBUG_PORT", "").strip()
    return {"mode": "local_loopback", "debug_url": "http://127.0.0.1:" + port if port else None,
            "session": SESSION.snapshot()}


def _command(store, batch_id, action, domain=None, *, token_hash=None, expires_at=None):
    del batch_id
    with store.db(write=True) as db:
        db.execute("""INSERT INTO address_evidence_commands
                      (action,domain,status,created_at,token_hash,expires_at)
                      VALUES (?,?,'queued',?,?,?)""",
                   (action, domain, _now(), token_hash, expires_at))


def worker_state(store=None):
    state = {"status": "unavailable", "reason": None, "updated_at": None,
             "profile": str(profile_path(create=False)), "chrome": None, "last_domain": None}
    if store is not None:
        with store.db() as db:
            row = db.execute("SELECT * FROM address_evidence_worker_state WHERE singleton=1").fetchone()
        if row:
            state.update(status=row["status"], reason=row["reason"],
                         updated_at=datetime.fromtimestamp(row["updated_at"], timezone.utc).isoformat(),
                         worker_id=row["worker_id"], browser_version=row["browser_version"],
                         chrome=row["browser_version"], network_mode=row["network_mode"])
    return state


def heartbeat(store, worker_id, *, status="running", reason=None, browser_available=False,
              browser_version=None, profile_writable=None, temp_writable=None):
    now = _now()
    with store.db(write=True) as db:
        db.execute("""INSERT INTO address_evidence_worker_state
          (singleton,status,reason,updated_at,browser_available,network_mode,browser_version,
           worker_id,started_at,profile_writable,temp_writable,directories_probed)
          VALUES (1,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(singleton) DO UPDATE SET
          status=excluded.status,reason=excluded.reason,updated_at=excluded.updated_at,
          browser_available=excluded.browser_available,network_mode=excluded.network_mode,
          browser_version=excluded.browser_version,worker_id=excluded.worker_id,
          started_at=excluded.started_at,profile_writable=excluded.profile_writable,
          temp_writable=excluded.temp_writable,directories_probed=excluded.directories_probed""",
          (status, reason, now, int(browser_available),
           "system_proxy" if os.environ.get("BOND_BROWSER_USE_SYSTEM_PROXY") == "1"
           else "configured_proxy" if os.environ.get("BOND_BROWSER_PROXY", "").strip()
           else "direct",
           browser_version, worker_id, now, int(bool(profile_writable)), int(bool(temp_writable)),
           int(profile_writable is not None and temp_writable is not None)))


def record_challenge(store, number, kind, status, reason, url, features,
                     screenshot_path=None, elapsed_ms=None):
    now = _now()
    with store.db(write=True) as db:
        db.execute("""INSERT INTO address_evidence_challenges
          (case_no,kind,status,reason,url,captured_at,screenshot_path,features_json,elapsed_ms)
          VALUES (?,?,?,?,?,?,?,?,?)""",
          (number, kind, status, reason, url, now, screenshot_path,
           json.dumps(features, ensure_ascii=False), elapsed_ms))
        db.execute("""UPDATE address_evidence_worker_state SET last_challenge_json=?,updated_at=?
                      WHERE singleton=1""",
                   (json.dumps({"case_no": number, "kind": kind, "status": status,
                                "reason": reason, "url": url, "captured_at": now,
                                "elapsed_ms": elapsed_ms}, ensure_ascii=False), now))


def recover_expired(store):
    with store.db(write=True) as db:
        db.execute("""UPDATE address_evidence_items SET status='cancelled',
                      lease_owner=NULL,lease_until=NULL
                      WHERE status='running' AND EXISTS (
                        SELECT 1 FROM address_evidence_batches b
                        WHERE b.id=address_evidence_items.batch_id AND b.status='cancelled')""")
        db.execute("""UPDATE address_evidence_items SET status='queued',lease_owner=NULL,lease_until=NULL
                      WHERE status='running' AND lease_until IS NOT NULL AND lease_until<?""", (_now(),))


def blocked_stations(store):
    """独立 Worker 无在途采集时核对接管归属。取消只撤销窗口，不标记验证通过。"""
    opened = SESSION.challenge_target
    if not opened and not SESSION.takeover.is_set():
        # 已验证的档案仍由 CLAIMABLE_BATCH 单独放行，不能被其他待验证档案阻塞。
        return set()
    with store.db() as db:
        if opened:
            item_id, challenge_id = map(int, opened[0].split(":"))
            try:
                _pending_challenge(db, item_id, challenge_id)
            except ApiError as error:
                if error.status != 409:
                    raise
                SESSION.release_challenge()
                return set()
        # 站点尚未打开验证窗口时，也要保留仍有排队任务的挑战。
        domains = {KIND_DOMAINS[r[0]] for r in db.execute("""
            SELECT DISTINCT c.kind FROM address_evidence_items i
            JOIN address_evidence_batches b ON b.id=i.batch_id
            JOIN address_evidence_challenges c ON c.case_no=i.case_no AND c.captured_at>=i.started_at
            WHERE b.status='needs_login' AND i.status='queued' AND c.status='needs_login'
              AND c.id=(SELECT MAX(x.id) FROM address_evidence_challenges x
                        WHERE x.case_no=c.case_no AND x.kind=c.kind)
              AND NOT EXISTS (SELECT 1 FROM json_each(i.completed_kinds_json) WHERE value=c.kind)
        """) if r[0] in KIND_DOMAINS}
    if SESSION.manual_login or SESSION.status == "needs_network":
        return set(KINDS)
    if not domains:
        SESSION.release_challenge()
    blocked = {kind for kind, domain in KIND_DOMAINS.items() if domain in domains}
    if "opencorporates" in domains:
        blocked.add("subject_verification")
    return blocked


def claim_items(store, worker_id, limit=2, *, blocked_kinds=()):
    recover_expired(store)
    now = _now()
    config = address_scheduler.settings(store)
    pause_reason = address_scheduler.auto_pause_reason(store)
    with store.db(write=True) as db:
        running = db.execute("SELECT COUNT(*) FROM address_evidence_items WHERE status='running'").fetchone()[0]
        available = max(0, config["max_workers"] - running)
        if not available:
            return []
        # Use item state for claims so previously persisted cursors cannot hide unfinished work.
        clauses = ["i.status='queued'", CLAIMABLE_BATCH,
                   """(SELECT COUNT(*) FROM address_evidence_items active
                       WHERE active.batch_id=b.id AND active.status='running') < b.worker_limit"""]
        params = []
        if blocked_kinds:
            # 在 LIMIT 前过滤，防止队首只剩等待站点的档案被反复认领。
            clauses.append("""EXISTS (SELECT 1 FROM json_each(i.kinds_json) k
                WHERE k.value NOT IN (SELECT value FROM json_each(?))
                AND k.value NOT IN (SELECT value FROM json_each(i.completed_kinds_json)))""")
            params.append(json.dumps(sorted(blocked_kinds)))
        if pause_reason:
            clauses.append("b.origin='manual'")
        rows = db.execute("""SELECT i.id FROM address_evidence_items i
          JOIN address_evidence_batches b ON b.id=i.batch_id
          WHERE """ + " AND ".join(clauses) + """
          ORDER BY CASE b.origin WHEN 'manual' THEN 0 ELSE 1 END,b.id,i.id LIMIT ?""",
          (*params, max(1, min(config["max_workers"], available, limit)))).fetchall()
        for row in rows:
            db.execute("""UPDATE address_evidence_items SET status='running',running_kind=NULL,lease_owner=?,
              lease_until=?,heartbeat_at=?,started_at=COALESCE(started_at,?),attempts=attempts+1
              WHERE id=? AND status='queued'""",
                       (worker_id, now + LEASE_SECONDS, now, now, row["id"]))
    return [row["id"] for row in rows]


def renew_leases(store, worker_id, item_ids):
    if not item_ids:
        return
    marks = ",".join("?" for _ in item_ids)
    now = _now()
    with store.db(write=True) as db:
        db.execute(f"""UPDATE address_evidence_items SET lease_until=?,heartbeat_at=?
                       WHERE lease_owner=? AND status='running' AND id IN ({marks})""",
                   (now + LEASE_SECONDS, now, worker_id, *item_ids))


def finalize_completed_batches(store):
    """外部 Worker 无活动项时收口批次；取消批次保留取消状态。"""
    now = _now()
    with store.db(write=True) as db:
        # 仅剩未触发验证的排队项时，显示单独的批次继续入口，不自动放行其他档案。
        db.execute("""UPDATE address_evidence_batches AS b SET status='paused',
            pause_reason='验证档案已处理，请确认是否继续剩余档案',updated_at=?
            WHERE b.status='needs_login' AND EXISTS (
                SELECT 1 FROM address_evidence_items i JOIN address_evidence_challenges c
                ON c.case_no=i.case_no AND c.captured_at>=i.started_at
                WHERE i.batch_id=b.id AND c.status='verified')
            AND EXISTS (SELECT 1 FROM address_evidence_items i WHERE i.batch_id=b.id AND i.status='queued')
            AND NOT EXISTS (SELECT 1 FROM address_evidence_items i WHERE i.batch_id=b.id AND
                (i.status='running' OR (i.status='queued' AND EXISTS (
                    SELECT 1 FROM address_evidence_challenges c WHERE c.case_no=i.case_no
                    AND c.captured_at>=i.started_at AND c.status IN ('needs_login','verified')))))""", (now,))
        db.execute("""UPDATE address_evidence_batches SET status='succeeded',updated_at=?
                      WHERE status IN ('queued','running','paused','needs_login','needs_network')
                      AND NOT EXISTS (SELECT 1 FROM address_evidence_items i
                                      WHERE i.batch_id=address_evidence_batches.id
                                      AND i.status IN ('queued','running'))""", (now,))


def execute_commands(store, worker_id=None, *, browser_available=False,
                     profile_writable=None, temp_writable=None):
    # 单 Worker 部署下，上次进程被结束留下的 running 命令由新进程重新执行。
    with store.db(write=True) as db:
        db.execute("UPDATE address_evidence_commands SET status='queued' WHERE status='running'")
    with store.db() as db:
        commands = [dict(row) for row in db.execute(
            "SELECT * FROM address_evidence_commands WHERE status='queued' ORDER BY id")]
    for command in commands:
        with store.db(write=True) as db:
            db.execute("UPDATE address_evidence_commands SET status='running' WHERE id=?", (command["id"],))
        try:
            if command["action"] == "open_login":
                result = SESSION.open_login(command["domain"])
            elif command["action"] in ("challenge_open", "challenge_resume"):
                result = _execute_challenge(store, command["action"], command["domain"])
                if result.get("status") == "opened" and command["token_hash"]:
                    SESSION.view_command = command["id"]
                    result["reason"] = "请在当前页面完成 OpenCorporates 验证，再继续此档。"
            else:
                result = SESSION.resume()
            status = SESSION.status if command["action"].startswith("challenge_") else result["status"]
        except (ApiError, BrowserUnavailable) as error:
            status, result = "failed", {"status": "failed", "reason": error.detail if isinstance(error, ApiError) else str(error)}
        except Exception as error:
            status, result = "failed", {"status": "failed", "reason": type(error).__name__}
        with store.db(write=True) as db:
            db.execute("""UPDATE address_evidence_commands SET status='done',finished_at=?,result=?
                          WHERE id=?""", (_now(), json.dumps(result, ensure_ascii=False), command["id"]))
        heartbeat(store, worker_id or "commands", status=status, reason=result.get("reason"),
                  browser_available=browser_available, profile_writable=profile_writable,
                  temp_writable=temp_writable)


def probe_browser_directories():
    """Probe using the Worker identity, including failures while creating either directory."""
    results = []
    for directory in (profile_path, browser_temp_path):
        try:
            with tempfile.NamedTemporaryFile(dir=directory(), delete=True):
                pass
            results.append(True)
        except OSError:
            results.append(False)
    return tuple(results)


def health(store):
    """Combines the last Worker probe and queue state without accessing browser directories."""
    now = _now()
    auto_pause_reason = address_scheduler.auto_pause_reason(store)
    with store.db() as db:
        state = db.execute("SELECT * FROM address_evidence_worker_state WHERE singleton=1").fetchone()
        backlog, counts = _queue_counts(db, bool(auto_pause_reason))
    age = max(0, now - state["updated_at"]) if state else None
    stale = age is None or age > WORKER_STALE_SECONDS
    status = "stale" if state and stale else state["status"] if state else "unavailable"
    profile_writable = bool(state and state["profile_writable"])
    temp_writable = bool(state and state["temp_writable"])
    probed = bool(state and state["directories_probed"])
    browser_available = bool(state and state["browser_available"])
    storage_limit = storage_guard.limit_bytes()
    storage_used = storage_guard.usage_bytes_stale(store.root)
    storage_ok = not storage_limit or storage_used < storage_limit
    healthy = bool(state and not stale and (browser_available or status == "idle")
                   and profile_writable and temp_writable
                   and storage_ok and status in ("running", "idle", "needs_login", "needs_network"))
    try:
        last_challenge = json.loads(state["last_challenge_json"] or "{}") if state else None
    except ValueError:
        last_challenge = None
    return {
        "healthy": healthy,
        # Older Workers also publish this marker in the heartbeat reason.
        "maintenance": bool(state and not stale and (state["reason"] or "").startswith(
            "cutover maintenance;")),
        "status": status,
        "browser_available": browser_available,
        "browser_state": "unavailable" if stale else (
            "running" if browser_available else "idle" if status == "idle" else "unavailable"),
        "queue_backlog": backlog,
        "queue_counts": counts,
        "last_challenge": last_challenge,
        "browser_version": state["browser_version"] if state else None,
        "network_mode": state["network_mode"] if state else None,
        "profile_writable": profile_writable,
        "temp_writable": temp_writable,
        "profile_probe": "writable" if profile_writable else "unwritable" if probed else "unprobed",
        "temp_probe": "writable" if temp_writable else "unwritable" if probed else "unprobed",
        "storage_ok": storage_ok,
        "storage_used_bytes": storage_used,
        "storage_limit_bytes": storage_limit,
        "heartbeat_age_seconds": round(age, 1) if age is not None else None,
        "auto_pause_reason": auto_pause_reason,
        "runtime": address_scheduler.runtime_snapshot(store),
    }


def _evidence_row(row):
    item = {key: row[key] for key in (
        "id", "kind", "status", "url", "query", "document_id", "captured_at", "captured_by",
        "started_at", "finished_at", "attempts", "error", "invalid", "note", "superseded", "manual")}
    try:
        item["metadata"] = json.loads(row["metadata_json"] or "{}")
    except ValueError:
        item["metadata"] = {}
    item["invalid"] = bool(item["invalid"])
    item["superseded"] = bool(item["superseded"])
    item["manual"] = bool(item["manual"])
    return item


def smarty_summary(store, user, number, version):
    """按档案和版本回读已授权的结构回执，不访问外站、不改写原图或历史判定。"""
    with store.db() as db:
        store.require_case(db, number, user)
        row = db.execute("""SELECT query,metadata_json FROM address_evidence_versions
            WHERE case_no=? AND id=? AND kind='smarty_evidence' AND manual=0 AND invalid=0
            AND document_id IS NOT NULL""", (number, version)).fetchone()
    rows = browser_evidence.smarty_summary_rows(json.loads(row["metadata_json"])) if row else []
    if not rows:
        raise ApiError(404, "该版本没有可展示的 Smarty 结构回执")
    return browser_evidence.compose_smarty_summary(row["query"], rows)


def detail(store, user, number):
    with store.db() as db:
        store.require_case(db, number, user)
        street_docs = {r["id"]: r["filename"] for r in db.execute(
            "SELECT id,filename FROM documents WHERE case_no=? AND role='evidence:street_view'", (number,))}
        rows = [dict(row) for row in db.execute(
            "SELECT * FROM address_evidence_versions WHERE case_no=? ORDER BY id DESC", (number,))]
        active = db.execute("""SELECT i.batch_id,i.status AS item_status,b.status AS batch_status,
                               b.pause_reason FROM address_evidence_items i
                               JOIN address_evidence_batches b ON b.id=i.batch_id
                               WHERE i.case_no=? AND i.status IN ('queued','running')
                               AND b.status IN ('queued','running','needs_login','needs_network','paused')
                               ORDER BY i.id DESC LIMIT 1""", (number,)).fetchone()
    latest = {}
    history = {}
    for row in rows:
        item = _evidence_row(row)
        history.setdefault(item["kind"], []).append(item)
        if item["kind"] not in latest:
            if item["kind"] == "street_view":
                meta = item["metadata"]
                index = street_quality.stored_default(item, meta, street_docs)
                if index is not None:
                    shot = meta["candidates"][index]
                    item = {**item, "document_id": shot["document_id"], "url": shot["url"],
                            "metadata": {**meta, "selected_index": index, "heading": shot["heading"],
                                         "document_filename": street_docs[shot["document_id"]]}}
            if (item["kind"] == "smarty_evidence" and not item["manual"] and not item["invalid"]
                    and item["document_id"] and browser_evidence.smarty_summary_rows(item["metadata"])):
                item["metadata"]["summary_available"] = True
            latest[item["kind"]] = item
    groups = []
    for kind in KINDS:
        groups.append({"kind": kind, "label": KIND_LABELS[kind], "latest": latest.get(kind),
                       "history": history.get(kind, [])})
    session = session_state(store)
    if all(group["latest"] and group["latest"]["status"] == "succeeded" and not group["latest"]["invalid"]
           for group in groups):
        status = "succeeded"
    elif any(group["latest"] and (group["latest"]["status"] == "needs_review" or group["latest"]["invalid"])
             for group in groups):
        status = "needs_review"
    elif any(group["latest"] and group["latest"]["status"] == "failed" for group in groups):
        status = "failed"
    else:
        status = "queued"
    try:
        _context(store, user, number)
        address_complete = True
    except ApiError:
        address_complete = False
    valid = any(not version["invalid"] and version["status"] in ("succeeded", "needs_review")
                for group in groups for version in group["history"])
    enabled = auto_enabled(store)
    active_status = None
    active_reason = None
    if active:
        active_status = active["batch_status"] if active["batch_status"] in (
            "needs_login", "needs_network") else active["item_status"]
        active_reason = active["pause_reason"] or (
            "等待人工登录后继续" if active_status == "needs_login"
            else "服务器出口被判定为 VPN" if active_status == "needs_network" else None)
    company_meta = (latest.get("opencorporates_company") or {}).get("metadata") or {}
    smarty_meta = (latest.get("smarty_evidence") or {}).get("metadata") or {}
    subject_meta = (latest.get("subject_verification") or {}).get("metadata") or {}
    linkage = {
        "same_address_companies": company_meta.get("result_count"),
        "company_status": subject_meta.get("company_status")
        or (company_meta.get("detail") or {}).get("status", "unknown"),
        "address_commercial": smarty_meta.get("decision", "unknown"),
        "address_rdi": smarty_meta.get("rdi"),
    }
    return {"case_no": number, "groups": groups, "active_status": active_status,
            "active_reason": active_reason, "active_batch_id": active["batch_id"] if active else None,
            "status": status, "session": session, "subject_linkage": linkage,
            "auto_enabled": enabled,
            "auto_start": enabled and address_complete and not active and not valid}


def _latest_street(db, number):
    return db.execute("""SELECT * FROM address_evidence_versions WHERE case_no=? AND kind='street_view'
                         ORDER BY id DESC LIMIT 1""", (number,)).fetchone()


def select_street(store, user, number, version, index):
    """只从当前版本同档候选中选择，保留原始评分和操作者，不接受客户端文件路径。"""
    with store.db() as db:
        store.require_case(db, number, user)
        row = _latest_street(db, number)
        if not row or row["id"] != version or row["invalid"]:
            raise ApiError(409, "街景已更新，请刷新后重新选择")
        meta = json.loads(row["metadata_json"])
        candidates = meta.get("candidates", [])
        if type(index) is not int or not 0 <= index < len(candidates):
            raise ApiError(422, "请选择有效候选图")
        item = candidates[index]
        doc = item.get("document_id")
        if not db.execute("SELECT 1 FROM documents WHERE id=? AND case_no=? AND role='evidence:street_view'",
                          (doc, number)).fetchone():
            raise ApiError(422, "候选图不可用")
        if item.get("number_check") == "conflict":
            raise ApiError(422, "门牌冲突，请核实后人工补图")
    meta.update(selected_index=index, heading=item["heading"], selected_from=version)
    _version(store, number, "street_view", "succeeded", row["query"], metadata=meta, url=item["url"],
             document_id=doc, actor=user["username"], manual=1, expected_version=version)
    return detail(store, user, number)


def refresh_streets(store, user, numbers):
    """重采勾选范围内缺失、旧版或不合格的街景，跳过人工主图和运行中的任务。"""
    from backend.app.services.street_quality import RULE
    if not isinstance(numbers, list) or not 1 <= len(numbers) <= MAX_CASES or not all(
            isinstance(n, str) for n in numbers):
        raise ApiError(422, "请勾选 1 至 150 份档案")
    pending = []
    with store.db() as db:
        for number in dict.fromkeys(numbers):
            store.require_case(db, number, user)
            row = _latest_street(db, number)
            if row and not row["invalid"] and (row["manual"] or (
                    row["status"] == "succeeded" and row["document_id"] and
                    json.loads(row["metadata_json"]).get("street_rule") == RULE)):
                continue
            if not _has_active_item(db, [number]):
                pending.append(number)
    if not pending:
        raise ApiError(422, "选中档案没有需要重采的街景")
    return create(store, user, pending, kinds=("street_view",), allow_valid_evidence=True)


def retry(store, user, number, kind):
    if kind not in KINDS:
        raise ApiError(404, "证据类型不存在")
    with store.db() as db:
        store.require_case(db, number, user)
        if kind == "street_view":
            latest = _latest_street(db, number)
            if latest and latest["manual"] and not latest["invalid"]:
                raise ApiError(409, "已保留人工主图，如需重采请先标无效")
    return create(store, user, [number], kinds=(kind,), confirmed=True,
                  allow_valid_evidence=True)


def invalidate(store, user, number, version_id, invalid=True):
    with store.db(write=True) as db:
        store.require_case(db, number, user)
        row = db.execute("SELECT * FROM address_evidence_versions WHERE id=? AND case_no=?",
                         (version_id, number)).fetchone()
        if not row:
            raise ApiError(404, "证据版本不存在")
        db.execute("UPDATE address_evidence_versions SET invalid=? WHERE id=?", (int(invalid), version_id))
    return detail(store, user, number)


def note(store, user, number, version_id, value):
    value = str(value or "").strip()
    if len(value) > 1000:
        raise ApiError(422, "备注最多 1000 字")
    with store.db(write=True) as db:
        store.require_case(db, number, user)
        if not db.execute("SELECT 1 FROM address_evidence_versions WHERE id=? AND case_no=?",
                          (version_id, number)).fetchone():
            raise ApiError(404, "证据版本不存在")
        db.execute("UPDATE address_evidence_versions SET note=? WHERE id=?", (value, version_id))
    return detail(store, user, number)


def upload_manual(store, user, number, kind, files):
    if kind not in KINDS:
        raise ApiError(404, "证据类型不存在")
    if len(files) != 1:
        raise ApiError(422, "人工补图只能选择一张")
    name, image = files[0]
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg") or not image or len(image) > 12 * 1024**2:
        raise ApiError(422, "人工补图仅支持 12 MiB 内 PNG/JPG")
    try:
        from PIL import Image
        with Image.open(BytesIO(image)) as decoded:
            decoded.verify()
    except (OSError, ValueError):
        raise ApiError(422, "人工补图不是可读取的图片") from None
    with store.db() as db:
        row = store.require_case(db, number, user)
        detail_data = store.detail_from(db, row)
    company = next((field["value"] for field in detail_data["fields"] if field["key"] == "company.name"), "")
    document_id, filename = _save_document(store, number, kind, company, image)
    version = _version(store, number, kind, "succeeded", "", document_id=document_id,
                       metadata={"manual_filename": filename}, actor=user["username"], manual=1)
    return detail(store, user, number)


def resume_queued(store):
    _supersede_duplicate_active_items(store)
    with store.db() as db:
        rows = db.execute("""SELECT b.*,a.username,a.role,a.id AS user_id FROM address_evidence_batches b
                             JOIN accounts a ON a.id=b.owner_id
                             WHERE b.status IN ('queued','running','needs_login','needs_network')
                                OR EXISTS (SELECT 1 FROM address_evidence_items i
                                           WHERE i.batch_id=b.id AND i.status IN ('queued','running'))""").fetchall()
        for row in rows:
            db.execute("""UPDATE address_evidence_items SET status='queued',lease_owner=NULL,lease_until=NULL
                          WHERE batch_id=? AND status='running'""", (row["id"],))
            db.execute("""UPDATE address_evidence_batches SET status='running',pause_reason=NULL,updated_at=?
                          WHERE id=?""", (_now(), row["id"]))
        for row in rows:
            user = {"id": row["user_id"], "username": row["username"], "role": row["role"]}
            start_batch(store, user, row["id"])


def _supersede_duplicate_active_items(store):
    """同一档有多条遗留活动项时，让新批次接续，旧项保留为已取消。"""
    with store.db(write=True) as db:
        rows = db.execute("""SELECT i.id,i.batch_id,i.case_no FROM address_evidence_items i
                             WHERE i.status IN ('queued','running')
                             ORDER BY i.case_no,i.id DESC""").fetchall()
        seen = set()
        for row in rows:
            if row["case_no"] not in seen:
                seen.add(row["case_no"])
                continue
            db.execute("""UPDATE address_evidence_items
                          SET status='cancelled',reason='由较新批次接续',lease_owner=NULL,lease_until=NULL
                          WHERE id=?""", (row["id"],))
            db.execute("""UPDATE address_evidence_batches SET completed=completed+1,updated_at=?
                          WHERE id=?""", (_now(), row["batch_id"]))
            remaining = db.execute("""SELECT 1 FROM address_evidence_items
                                      WHERE batch_id=? AND status IN ('queued','running') LIMIT 1""",
                                   (row["batch_id"],)).fetchone()
            if not remaining:
                db.execute("UPDATE address_evidence_batches SET status='cancelled',updated_at=? WHERE id=?",
                           (_now(), row["batch_id"]))
