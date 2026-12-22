"""日期批次的持久化与权限过滤。

同一账号每个北京时间日期按公司类型保留客户公司、自有公司两个日期批次，作为对应
日期大档案下互相隔离的子档案。日期大档案名称按日期保存，日期批次名称按归属账号和
公司类型隔离；同一日期、同一公司类型首次建档可同时写入两个自定义名称，之后由列表
显式重命名。批次独立于上传任务记录：删除或过期上传任务不会移除档案的批次归属。
新档只能写入当前账号可见且公司类型一致的日期批次；历史空批次档案保留为未分组。
"""
from datetime import datetime, timedelta, timezone
import re

from backend.app.permissions import batch_scope, case_scope
from backend.app.storage.local_case_store import ApiError, batch_day_value, iso_now


MAX_BATCH_NAME = 120
MAX_BATCH_NOTE = 500
MAX_ARCHIVE_NAME = 120


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


CASE_TYPE_LABELS = {"own": "自有公司", "client": "客户公司"}


def _clean_case_type(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ApiError(400, "公司类型应为自有公司(own)或客户公司(client)")
    clean = value.strip().lower()
    if clean and clean not in CASE_TYPE_LABELS:
        raise ApiError(400, "公司类型应为自有公司(own)或客户公司(client)")
    return clean


def _auto_name(day, case_type=""):
    label = CASE_TYPE_LABELS.get(case_type, "")
    return f"{day} {label}批次" if label else f"{day} 批次"


def _clean_day(value):
    clean = value.strip() if isinstance(value, str) else ""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", clean):
        raise ApiError(400, "日期格式应为 YYYY-MM-DD")
    try:
        datetime.strptime(clean, "%Y-%m-%d")
    except ValueError:
        raise ApiError(400, "日期无效") from None
    return clean


def _visible_day(db, user, day):
    scope, params = batch_scope(user, "b.owner_id", "owner")
    return db.execute(f"""SELECT 1 FROM case_batches b
                           WHERE b.batch_day=? AND b.deleted_at IS NULL AND ({scope}) LIMIT 1""",
                      [day, *params]).fetchone() is not None


def create(db, user, name="", note="", day=None, archive_name="", case_type=""):
    """取得或创建同一归属账号、日期和公司类型的批次，重复调用保留首次名称和 id。"""
    owner_id = int(user["id"])
    created = datetime.now(timezone(timedelta(hours=8)))
    raw_day = day.strip() if isinstance(day, str) else ""
    day = _clean_day(raw_day) if raw_day else created.strftime("%Y-%m-%d")
    clean_type = _clean_case_type(case_type)
    clean_name = _text(name, MAX_BATCH_NAME) or _auto_name(day, clean_type)
    clean_note = _text(note, MAX_BATCH_NOTE)
    clean_archive_name = _text(archive_name, MAX_ARCHIVE_NAME)
    db.execute("""INSERT OR IGNORE INTO case_batches(
                    owner_id,name,note,created_at,created_by,batch_day,case_type)
                  VALUES (?,?,?,?,?,?,?)""",
               (owner_id, clean_name, clean_note, iso_now(), owner_id, day, clean_type))
    # 大档案按日期聚合；同一天已有名称时，后建账号或后续上传不覆盖首次设置。
    if clean_archive_name and clean_archive_name != day:
        db.execute("""INSERT OR IGNORE INTO case_archive_days(archive_day,name,updated_at,updated_by)
                      VALUES (?,?,?,?)""",
                   (day, clean_archive_name, iso_now(), owner_id))
    row = db.execute(
        """SELECT id FROM case_batches
           WHERE owner_id=? AND batch_day=? AND case_type=? AND deleted_at IS NULL""",
        (owner_id, day, clean_type),
    ).fetchone()
    return row["id"]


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
                         WHERE b.id=? AND b.deleted_at IS NULL AND ({scope})""", [batch_id, *params]).fetchone()
    if row is None:
        raise ApiError(404, "批次档案不存在")
    return row


def rename(db, user, batch_id, name):
    """修改作用范围内日期批次名称；空白输入恢复按日期和公司类型生成的默认名称。"""
    row = require(db, user, batch_id)
    day = row["batch_day"] if "batch_day" in row.keys() and row["batch_day"] else _batch_day(row["created_at"])
    case_type = row["case_type"] if "case_type" in row.keys() else ""
    clean = _text(name, MAX_BATCH_NAME) or (_auto_name(day, case_type) if day else "档案批次")
    db.execute("UPDATE case_batches SET name=? WHERE id=?", (clean, row["id"]))
    return row["name"], clean


def rename_day(db, user, day, name):
    """修改日期大档案名称；无可见批次返回 404，空白或日期本身恢复默认。"""
    day = _clean_day(day)
    if not _visible_day(db, user, day):
        raise ApiError(404, "大档案不存在")
    previous = db.execute("SELECT name FROM case_archive_days WHERE archive_day=?", (day,)).fetchone()
    old_name = previous["name"] if previous else day
    clean = _text(name, MAX_ARCHIVE_NAME)
    if clean and clean != day:
        db.execute("""INSERT INTO case_archive_days(archive_day,name,updated_at,updated_by)
                      VALUES (?,?,?,?)
                      ON CONFLICT(archive_day) DO UPDATE SET
                        name=excluded.name,updated_at=excluded.updated_at,updated_by=excluded.updated_by""",
                   (day, clean, iso_now(), int(user["id"])))
    else:
        db.execute("DELETE FROM case_archive_days WHERE archive_day=?", (day,))
        clean = day
    return old_name, clean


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
    return batch_day_value(created_at)


def _day_summary(items, archive_names):
    days = {}
    for item in items:
        day = item["day"]
        if not day:
            continue
        custom_name = archive_names.get(day, "")
        target = days.setdefault(day, {
            "day": day, "name": custom_name or day, "custom_name": custom_name,
            "batch_count": 0, "total_cases": 0, "needs_review": 0,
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
    """返回账号可见的日期大档案、日期批次及未分组档案统计。

    日期按北京时间从批次创建时间派生并带自定义名称；`day` 仅过滤批次列表，
    日期汇总始终保留，便于前端在同一响应内展示日期入口和当天批次。
    """
    batch_scope_sql, batch_params = batch_scope(user, "b.owner_id", "owner")
    case_scope_sql, case_params = case_scope(user, "c", "owner")
    with store.db() as db:
        batches = db.execute(f"""SELECT b.*,owner.username AS owner_username,
                                       owner.display_name AS owner_display_name
                                FROM case_batches b JOIN accounts owner ON owner.id=b.owner_id
                                WHERE {batch_scope_sql} AND b.deleted_at IS NULL
                                ORDER BY b.created_at DESC,b.id DESC""", batch_params).fetchall()
        cases = db.execute(f"""SELECT c.*,owner.username,owner.display_name AS owner_display_name,
                                      cb.name AS batch_name
                               FROM cases c JOIN accounts owner ON owner.id=c.owner_id
                               LEFT JOIN case_batches cb ON cb.id=c.batch_id
                               WHERE {case_scope_sql} AND c.deleted_at IS NULL""", case_params).fetchall()
        visible_details = [store.detail_from(db, row) for row in cases]
        store._annotate_duplicate_company_identity(visible_details)
        visible_cases = [detail["case"] for detail in visible_details]
        archive_names = {row["archive_day"]: row["name"] for row in
                         db.execute("SELECT archive_day,name FROM case_archive_days").fetchall()}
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
        item = {key: batch[key] for key in
                ("id", "name", "note", "created_at", "owner_username", "case_type")}
        item["day"] = batch["batch_day"] if "batch_day" in batch.keys() and batch["batch_day"] else _batch_day(batch["created_at"])
        item.update(_case_stats(grouped.pop(batch["id"], [])))
        items.append(item)
    # 极端情况下批次行已丢失但 cases.batch_id 仍存在时，档案仍通过全部档案入口保留；
    # 不在这里伪造批次，避免把无法校验归属的数据混入可见汇总。
    clean_day = day.strip() if isinstance(day, str) else ""
    if clean_day:
        clean_day = _clean_day(clean_day)
    days = _day_summary(items, archive_names)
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


def get_day_for_user(store, user, day):
    """返回指定日期大档案汇总；当前范围看不到该日批次时统一按不存在处理。"""
    clean_day = _clean_day(day)
    for item in list_for_user(store, user, clean_day)["days"]:
        if item["day"] == clean_day:
            return item
    raise ApiError(404, "大档案不存在")
