"""仪表盘查询。仅由 superadmin 权限入口调用。

实时块每次查询，趋势块按进程缓存一小时。缺失历史数据返回 0 或空数组，
不把空状态误报为异常。列表只给摘要，不做二级明细接口。
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
from shutil import disk_usage
from threading import Lock
import time

from backend.app.services import address_evidence

BEIJING = timezone(timedelta(hours=8))
_cache = {}
_cache_lock = Lock()


def _day(value):
    return datetime.fromtimestamp(value, timezone.utc).astimezone(BEIJING).strftime("%Y-%m-%d")


def _trend(store, now):
    key = str(store.root)
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] > now - 3600:
            return cached[1]
    start = now - 30 * 86400
    with store.db() as db:
        case_rows = db.execute("SELECT created_at FROM cases WHERE created_at IS NOT NULL").fetchall()
        address_rows = db.execute("""SELECT captured_at,status FROM address_evidence_versions
                                     WHERE captured_at>=?""", (start,)).fetchall()
        receipt_rows = db.execute("""SELECT checked_at,status FROM smarty_receipts
                                     WHERE checked_at>=?""", (start,)).fetchall()
    case_counts = Counter(_day(datetime.fromisoformat(row["created_at"]).timestamp())
                          for row in case_rows if row["created_at"])
    success = Counter(_day(row["captured_at"]) for row in address_rows
                      if row["status"] in ("succeeded", "needs_review"))
    failed = Counter(_day(row["captured_at"]) for row in address_rows
                     if row["status"] in ("failed", "needs_login", "needs_network"))
    commercial = Counter(_day(row["checked_at"]) for row in receipt_rows
                         if row["status"] == "valid_commercial")
    result = {"7": [], "30": []}
    today = datetime.now(BEIJING).date()
    for count, label in ((7, "7"), (30, "30")):
        for offset in range(count - 1, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            result[label].append({"day": day, "cases": case_counts[day],
                                  "address_success": success[day], "address_failed": failed[day],
                                  "commercial": commercial[day]})
    with _cache_lock:
        _cache[key] = (now, result)
    return result


def snapshot(store):
    now = time.time()
    local = datetime.now(BEIJING)
    start_today = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    start_text = datetime.fromtimestamp(start_today, timezone.utc).isoformat()
    with store.db() as db:
        cases = db.execute("""SELECT c.*,a.username AS owner_username,a.role AS owner_role
                              FROM cases c JOIN accounts a ON a.id=c.owner_id""").fetchall()
        account_rows = db.execute("SELECT role,status,locked_until FROM accounts").fetchall()
        failed_today = db.execute("""SELECT COUNT(*) FROM audit_logs
                                     WHERE action='auth.login.failure' AND created_at>=?""",
                                  (start_today,)).fetchone()[0]
        jobs = db.execute("SELECT * FROM jobs").fetchall()
        evidence_items = db.execute("SELECT * FROM address_evidence_items").fetchall()
        address = db.execute("""SELECT status,COUNT(*) AS count FROM address_evidence_versions
                                WHERE captured_at>=? GROUP BY status""", (start_today,)).fetchall()
        receipts = db.execute("""SELECT status,COUNT(*) AS count FROM smarty_receipts
                                 WHERE checked_at>=? GROUP BY status""", (start_today,)).fetchall()
        permission_changes = db.execute("""SELECT l.*,t.username AS target_username FROM audit_logs l
                                           LEFT JOIN accounts t ON t.id=l.target_account_id
                                           WHERE l.action IN
                                           ('account.role_change','account.permission_change')
                                           ORDER BY l.created_at DESC LIMIT 12""").fetchall()
        latest_challenge = db.execute("""SELECT case_no,kind,status,reason,url,captured_at,
                                                elapsed_ms FROM address_evidence_challenges
                                         ORDER BY captured_at DESC LIMIT 1""").fetchone()
        upload_counts = {row["case_no"]: row["count"] for row in db.execute(
            """SELECT case_no,COUNT(*) AS count FROM intake_entries
               WHERE case_no IN (SELECT case_no FROM cases WHERE created_at>=?)
               GROUP BY case_no""", (start_text,))}

    new_cases = sum(datetime.fromisoformat(row["created_at"]).timestamp() >= start_today
                    for row in cases if row["created_at"])
    uploaded_files = sum(upload_counts.values())
    recognized = sum((row["started"] or 0) >= start_today and row["status"] == "succeeded" for row in jobs)
    pending_review = 0
    field_values = field_total = pending_fields = subject_conflicts = package_exceptions = 0
    durations = []
    for row in cases:
        try:
            result = json.loads(row["result"] or "{}")
        except ValueError:
            result = {}
        checks = result.get("checks", [])
        statuses = {item.get("status") for item in checks}
        if "error" in statuses or "warn" in statuses:
            pending_review += 1
        codes = {item.get("code") for item in checks}
        subject_conflicts += int(bool(codes.intersection({
            "identity_conflict", "ownership_review", "conflict", "company_subject_conflict"})))
        fields = result.get("fields", [])
        field_total += len(fields)
        present = sum(bool(field.get("value")) for field in fields)
        field_values += present
        pending_fields += sum(field.get("status") in ("review", "conflict", "not_present") for field in fields)
        package_exceptions += sum(field.get("status") in ("missing", "excluded") for field in fields)
    for row in jobs:
        try:
            value = json.loads(row["timings"] or "{}").get("total_ms")
            if isinstance(value, (int, float)) and value >= 0:
                durations.append(value)
        except ValueError:
            pass

    address_counts = Counter({row["status"]: row["count"] for row in address})
    receipt_counts = Counter({row["status"]: row["count"] for row in receipts})
    worker = address_evidence.health(store)
    worker_status = worker["status"]
    queue_length = (sum(row["status"] == "queued" for row in jobs)
                    + sum(row["status"] == "queued" for row in evidence_items))

    ranking = defaultdict(lambda: {"accounts": 0, "processed": 0, "pending": 0})
    # 管理员排行按档案 owner 聚合；账号数由当前普通账号的 approved_by 关系给出。
    with store.db() as db:
        approved = db.execute("""SELECT approved_by,COUNT(*) AS count FROM accounts
                                 WHERE role='user' AND approved_by IS NOT NULL GROUP BY approved_by""").fetchall()
    approved_map = {row["approved_by"]: row["count"] for row in approved}
    for row in cases:
        if row["owner_role"] != "admin":
            continue
        entry = ranking[row["owner_username"]]
        entry["accounts"] = approved_map.get(row["owner_id"], 0)
        entry["processed"] += 1
        try:
            result = json.loads(row["result"] or "{}")
            if any(item.get("status") in ("warn", "error") for item in result.get("checks", [])):
                entry["pending"] += 1
        except ValueError:
            pass

    stuck = []
    for row in jobs:
        if row["status"] == "queued" and row["queued"] < now - 15 * 60:
            stuck.append({"kind": "识别", "case_no": row["case_no"], "status": "排队超时",
                          "since": row["queued"]})
        elif row["status"] == "running" and (row["started"] or 0) < now - 30 * 60:
            stuck.append({"kind": "识别", "case_no": row["case_no"], "status": "运行超时",
                          "since": row["started"]})
    for row in evidence_items:
        if row["status"] == "queued" and row["started_at"] and row["started_at"] < now - 30 * 60:
            stuck.append({"kind": "地址采集", "case_no": row["case_no"], "status": "任务卡住",
                          "since": row["started_at"]})

    try:
        free = disk_usage(store.root).free
    except OSError:
        free = 0
    challenge = None
    if latest_challenge:
        challenge = {key: latest_challenge[key] for key in
                     ("case_no", "kind", "status", "reason", "url", "captured_at", "elapsed_ms")}

    return {
        "generated_at": now,
        "today": {"new_cases": new_cases, "uploaded_files": uploaded_files,
                  "recognized": recognized, "pending_reviews": pending_review},
        "address": {
            "tasks": sum(address_counts.values()),
            "success": address_counts["succeeded"],
            "commercial": receipt_counts["valid_commercial"],
            "noncommercial": receipt_counts["valid_noncommercial"],
            "no_street": address_counts["failed"],
            "challenge": address_counts["needs_login"] + address_counts["needs_network"],
            "failed": address_counts["failed"],
        },
        "quality": {
            "field_coverage": round(field_values / field_total * 100, 1) if field_total else 0,
            "pending_fields": pending_fields,
            "subject_conflicts": subject_conflicts,
            "package_exceptions": package_exceptions,
            "avg_processing_ms": round(sum(durations) / len(durations)) if durations else 0,
        },
        "accounts": {
            "pending_review": sum(row["status"] == "pending" for row in account_rows),
            "active_admins": sum(row["role"] == "admin" and row["status"] == "active" for row in account_rows),
            "active_users": sum(row["role"] == "user" and row["status"] == "active" for row in account_rows),
            "failed_logins_today": failed_today,
            "locked": sum((row["locked_until"] or 0) > now for row in account_rows),
        },
        "worker": {
            "healthy": worker["healthy"],
            "queue_counts": worker["queue_counts"],
            "status": worker_status,
            "queue": queue_length,
            "last_challenge": challenge,
            "disk_free_bytes": free,
        },
        "trends": _trend(store, now),
        "admin_ranking": [{"admin": name, **values} for name, values in
                          sorted(ranking.items(), key=lambda item: (-item[1]["processed"], item[0]))[:10]],
        "stuck_tasks": sorted(stuck, key=lambda item: item["since"] or 0)[:12],
        "permission_changes": [{
            "id": row["id"], "action": row["action"], "actor": row["actor_username"],
            "target": row["target_username"], "created_at": row["created_at"],
        } for row in permission_changes],
    }
