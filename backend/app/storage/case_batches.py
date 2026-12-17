"""档案批次（大档案）的持久化与权限过滤。

批次是档案列表的一级业务分组，独立于上传任务记录：删除或过期上传任务不会
移除档案的批次归属。新档只能写入当前账号可见的批次；历史空批次档案保留为
未分组，列表和统计仍按既有账号、管理员和超级管理员范围过滤。
"""
from datetime import datetime, timedelta, timezone
import re

from backend.app.permissions import batch_scope, case_scope
from backend.app.storage.local_case_store import ApiError, iso_now


MAX_BATCH_NAME = 120
MAX_BATCH_NOTE = 500


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _auto_name(user_id, db):
    day = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    prefix = f"{day} 批次"
    count = db.execute("SELECT COUNT(*) FROM case_batches WHERE owner_id=? AND name LIKE ?",
                       (user_id, prefix + "%")).fetchone()[0]
    return f"{prefix} {count + 1:03d}"


def create(db, user, name="", note=""):
    """在当前事务创建批次并返回 id；空名称自动生成当日序号名称。"""
    owner_id = int(user["id"])
    clean_name = _text(name, MAX_BATCH_NAME) or _auto_name(owner_id, db)
    clean_note = _text(note, MAX_BATCH_NOTE)
    cursor = db.execute("""INSERT INTO case_batches(owner_id,name,note,created_at,created_by)
                           VALUES (?,?,?,?,?)""",
                        (owner_id, clean_name, clean_note, iso_now(), owner_id))
    return cursor.lastrowid


def require(db, user, batch_id):
    """返回账号范围内的批次；越权与不存在统一按不存在处理。"""
    try:
        batch_id = int(batch_id)
    except (TypeError, ValueError):
        raise ApiError(404, "批次档案不存在") from None
    scope, params = batch_scope(user, "b.owner_id", "owner")
    row = db.execute(f"""SELECT b.*,owner.username AS owner_username,
                                owner.display_name AS owner_display_name
                         FROM case_batches b JOIN accounts owner ON owner.id=b.owner_id
                         WHERE b.id=? AND ({scope})""", [batch_id, *params]).fetchone()
    if row is None:
        raise ApiError(404, "批次档案不存在")
    return row


def _case_stats(rows):
    result = {"total_cases": 0, "needs_review": 0, "recognized": 0, "draft": 0,
              "archived": 0, "issue_cases": 0, "last_updated": None}
    for case in rows:
        result["total_cases"] += 1
        status = case.get("status")
        result[status] = result.get(status, 0) + 1
        if case.get("error_count"):
            result["issue_cases"] += 1
        updated = case.get("updated_at")
        if updated and (result["last_updated"] is None or updated > result["last_updated"]):
            result["last_updated"] = updated
    return result


def _batch_day(created_at):
    """把 UTC 批次创建时间归入北京时间日期；异常旧值返回空字符串。"""
    try:
        value = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def _day_summary(items):
    days = {}
    for item in items:
        day = item["day"]
        if not day:
            continue
        target = days.setdefault(day, {
            "day": day, "batch_count": 0, "total_cases": 0, "needs_review": 0,
            "recognized": 0, "draft": 0, "archived": 0, "issue_cases": 0,
            "last_updated": None,
        })
        target["batch_count"] += 1
        for key in ("total_cases", "needs_review", "recognized", "draft", "archived", "issue_cases"):
            target[key] += item.get(key, 0)
        updated = item.get("last_updated")
        if updated and (target["last_updated"] is None or updated > target["last_updated"]):
            target["last_updated"] = updated
    return [days[key] for key in sorted(days, reverse=True)]


def list_for_user(store, user, day=""):
    """返回账号可见的日期大档案、批次子档案及未分组档案统计。

    日期按北京时间从批次创建时间派生；`day` 仅过滤子档案列表，日期汇总始终保留，
    便于前端在同一响应内展示日期入口和当天批次。
    """
    batch_scope_sql, batch_params = batch_scope(user, "b.owner_id", "owner")
    case_scope_sql, case_params = case_scope(user, "c", "owner")
    with store.db() as db:
        batches = db.execute(f"""SELECT b.*,owner.username AS owner_username,
                                       owner.display_name AS owner_display_name
                                FROM case_batches b JOIN accounts owner ON owner.id=b.owner_id
                                WHERE {batch_scope_sql}
                                ORDER BY b.created_at DESC,b.id DESC""", batch_params).fetchall()
        cases = db.execute(f"""SELECT c.*,owner.username,owner.display_name AS owner_display_name,
                                      cb.name AS batch_name
                               FROM cases c JOIN accounts owner ON owner.id=c.owner_id
                               LEFT JOIN case_batches cb ON cb.id=c.batch_id
                               WHERE {case_scope_sql} AND c.deleted_at IS NULL""", case_params).fetchall()
        visible_cases = [store.detail_from(db, row)["case"] for row in cases]
    grouped = {}
    ungrouped = []
    for case in visible_cases:
        batch_id = case.get("batch_id")
        if batch_id is None:
            ungrouped.append(case)
        else:
            grouped.setdefault(batch_id, []).append(case)
    items = []
    for batch in batches:
        item = {key: batch[key] for key in ("id", "name", "note", "created_at", "owner_username")}
        item["day"] = _batch_day(batch["created_at"])
        item.update(_case_stats(grouped.pop(batch["id"], [])))
        items.append(item)
    # 极端情况下批次行已丢失但 cases.batch_id 仍存在时，档案仍通过全部档案入口保留；
    # 不在这里伪造批次，避免把无法校验归属的数据混入可见汇总。
    days = _day_summary(items)
    clean_day = day.strip() if isinstance(day, str) else ""
    if clean_day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", clean_day):
        raise ApiError(400, "日期格式应为 YYYY-MM-DD")
    selected = [item for item in items if item["day"] == clean_day] if clean_day else items
    return {"items": selected, "days": days, "day": clean_day or None,
            "ungrouped": _case_stats(ungrouped)}


def get_for_user(store, user, batch_id):
    batch = None
    for item in list_for_user(store, user)["items"]:
        if item["id"] == int(batch_id):
            batch = item
            break
    if batch is None:
        raise ApiError(404, "批次档案不存在")
    return batch
