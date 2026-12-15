"""Smarty 地址核验后台队列；批量与单档共用 verify_external 和缓存。"""
from __future__ import annotations

from hashlib import sha256
from threading import Lock, Thread
from datetime import datetime, timezone
import json
import time

from backend.app.permissions import batch_scope
from backend.app.storage import address_reviews
from backend.app.storage.local_case_store import ApiError

MAX_CASES = 150
BATCH_BUDGET = 20
_LOCK = Lock()
_ACTIVE: set[tuple[int, int]] = set()


def _cases(store, user, case_nos):
    unique = list(dict.fromkeys(case_nos))
    if len(unique) > MAX_CASES:
        raise ApiError(422, "单批最多 150 档")
    with store.db() as db:
        allowed = []
        for number in unique:
            try:
                store.require_case(db, number, user)
            except ApiError:
                continue
            fields = store.detail_from(db, store.require_case(db, number, user))["fields"]
            values = {field["key"]: field.get("value") for field in fields}
            if values.get("company.principal_address") or values.get("company.mailing_address"):
                allowed.append((number, "company.principal_address"
                                if values.get("company.principal_address") else "company.mailing_address",
                                values.get("company.principal_address") or values.get("company.mailing_address")))
    return allowed


def preview(store, user, case_nos):
    cases = _cases(store, user, case_nos)
    cached = 0
    with store.db() as db:
        cfg, config_state = address_reviews._config_state(db)
        for _number, field, address in cases:
            if not cfg:
                continue
            info = address_reviews.smarty.address_components(address)
            cache_key = sha256(json.dumps([info, cfg.endpoint, address_reviews.smarty.VERSION, cfg.mock],
                                          sort_keys=True).encode()).hexdigest()
            receipt = db.execute("""SELECT 1 FROM smarty_receipts WHERE cache_key=? AND address_field=?
                                    AND rule_version=? AND status IN
                                    ('valid_commercial','valid_noncommercial','invalid','review') LIMIT 1""",
                                 (cache_key, field, address_reviews.smarty.VERSION)).fetchone()
            cached += bool(receipt)
        day = datetime.now(timezone.utc).date().isoformat()
        used = db.execute("SELECT calls FROM smarty_budget WHERE day=?", (day,)).fetchone()
    remaining = max(0, (cfg.daily_budget if cfg else 0) - (used["calls"] if used else 0))
    calls = min(max(0, len(cases) - cached), BATCH_BUDGET, remaining)
    return {"cases": len(cases), "cached": cached, "calls": calls, "remaining": remaining,
            "unsupported": len(case_nos) - len(cases), "configured": cfg is not None,
            "config_state": config_state}


def create(store, user, case_nos, *, confirmed=False):
    if not confirmed:
        raise ApiError(422, "请先确认核验范围和调用数")
    plan = preview(store, user, case_nos)
    if not plan["cases"]:
        raise ApiError(422, "没有可核验地址的档案")
    if not plan["configured"]:
        raise ApiError(422, "Smarty 尚未配置或配置无效")
    unique = list(dict.fromkeys(case_nos))
    marks = ",".join("?" for _ in unique)
    current = _cases(store, user, case_nos)
    if not current:
        raise ApiError(422, "没有可核验地址的档案")
    now = time.time()
    with store.db(write=True) as db:
        active = db.execute(f"""SELECT DISTINCT i.case_no FROM smarty_batch_items i
                                JOIN smarty_batches b ON b.id=i.batch_id
                                WHERE i.case_no IN ({marks})
                                AND b.status IN ('queued','running','paused')""", unique).fetchall()
        if active:
            raise ApiError(409, "部分档案已在核验批次中，请先完成原批次")
        cursor = db.execute("""INSERT INTO smarty_batches(owner_id,status,total,created_at,updated_at)
                               VALUES (?,'queued',?,?,?)""", (user["id"], len(current), now, now))
        batch_id = cursor.lastrowid
        for number, field, _ in current:
            db.execute("""INSERT INTO smarty_batch_items(batch_id,case_no,address_field,status,attempts)
                          VALUES (?,?,?,'queued',0)""", (batch_id, number, field))
    Thread(target=_run, args=(store, user, batch_id), daemon=True, name=f"smarty-batch-{batch_id}").start()
    return get(store, user, batch_id)


def _run(store, user, batch_id):
    key = (id(store), batch_id)
    with _LOCK:
        if key in _ACTIVE:
            return
        _ACTIVE.add(key)
    try:
        _run_loop(store, user, batch_id)
    finally:
        with _LOCK:
            _ACTIVE.discard(key)


def _run_loop(store, user, batch_id):
    with store.db(write=True) as db:
        row = db.execute("SELECT status FROM smarty_batches WHERE id=?", (batch_id,)).fetchone()
        if not row or row["status"] not in ("queued", "running"):
            return
        db.execute("UPDATE smarty_batches SET status='running',updated_at=? WHERE id=?", (time.time(), batch_id))
    while True:
        with store.db() as db:
            batch = db.execute("SELECT * FROM smarty_batches WHERE id=?", (batch_id,)).fetchone()
            item = db.execute("""SELECT * FROM smarty_batch_items WHERE batch_id=? AND status='queued'
                                 ORDER BY id LIMIT 1""", (batch_id,)).fetchone()
        if not batch or batch["status"] == "cancelled":
            return
        if batch["status"] == "paused":
            time.sleep(0.5)
            continue
        if not item:
            with store.db(write=True) as db:
                db.execute("""UPDATE smarty_batches SET status='succeeded',updated_at=?
                              WHERE id=? AND status='running'""", (time.time(), batch_id))
            return
        if batch["calls"] >= BATCH_BUDGET:
            with store.db(write=True) as db:
                db.execute("""UPDATE smarty_batches SET status='paused',pause_reason=?,updated_at=?
                              WHERE id=? AND status='running'""",
                           ("批次日调用预算已用尽", time.time(), batch_id))
            return
        with store.db(write=True) as db:
            db.execute("UPDATE smarty_batch_items SET status='running',attempts=attempts+1 WHERE id=?",
                       (item["id"],))
        with store.db() as db:
            budget_before = db.execute(
                "SELECT calls FROM smarty_budget WHERE day=?",
                (datetime.now(timezone.utc).date().isoformat(),)).fetchone()
        try:
            detail = address_reviews.verify_external(store, item["case_no"], user,
                                                     {"address_field": item["address_field"]})
            status = detail["external"]["status"] if detail.get("external") else "failed"
            with store.db() as db:
                budget_after = db.execute(
                    "SELECT calls FROM smarty_budget WHERE day=?",
                    (datetime.now(timezone.utc).date().isoformat(),)).fetchone()
                receipt = db.execute("SELECT MAX(id) FROM smarty_receipts WHERE case_no=?",
                                     (item["case_no"],)).fetchone()[0]
            called = bool((budget_after["calls"] if budget_after else 0)
                          > (budget_before["calls"] if budget_before else 0))
            result_status = "succeeded" if status in ("valid_commercial", "valid_noncommercial") else (
                "review" if status in ("review", "invalid") else "failed")
        except ApiError as error:
            result_status, status, called = "failed", error.detail, False
        except Exception:
            result_status, status, called = "failed", "技术失败", False
        # 单档外部调用上限也是 2，429 只重试一次，避免第三次请求被单档预算拦截。
        if status == "rate_limited" and item["attempts"] + 1 < 2:
            with store.db(write=True) as db:
                db.execute("UPDATE smarty_batch_items SET status='queued' WHERE id=?", (item["id"],))
                if called:
                    db.execute("UPDATE smarty_batches SET calls=calls+1 WHERE id=?", (batch_id,))
            time.sleep(2 ** item["attempts"])
            continue
        with store.db(write=True) as db:
            db.execute("UPDATE smarty_batch_items SET status=?,reason=?,receipt_id=? WHERE id=?",
                       (result_status, status, receipt, item["id"]))
            db.execute("""UPDATE smarty_batches SET completed=completed+1,calls=calls+?,
                          succeeded=succeeded+?,failed=failed+?,updated_at=? WHERE id=?""",
                       (int(called), int(result_status == "succeeded"),
                        int(result_status == "failed"), time.time(), batch_id))
            if status in ("auth_failed", "quota"):
                db.execute("""UPDATE smarty_batches SET status='paused',pause_reason=?,updated_at=?
                              WHERE id=? AND status='running'""",
                           ("认证失败" if status == "auth_failed" else "额度不足", time.time(), batch_id))


def get(store, user, batch_id):
    scope, params = batch_scope(user, "owner_id", "owner")
    with store.db() as db:
        row = db.execute(f"SELECT * FROM smarty_batches WHERE id=? AND ({scope})",
                         [batch_id, *params]).fetchone()
        if not row:
            raise ApiError(404, "批次不存在")
        items = [dict(item) for item in db.execute("SELECT * FROM smarty_batch_items WHERE batch_id=?", (batch_id,))]
    return {**dict(row), "items": items}


def command(store, user, batch_id, action):
    scope, params = batch_scope(user, "owner_id", "owner")
    with store.db(write=True) as db:
        row = db.execute(f"SELECT * FROM smarty_batches WHERE id=? AND ({scope})",
                         [batch_id, *params]).fetchone()
        if not row:
            raise ApiError(404, "批次不存在")
        if action == "preview":
            return get(store, user, batch_id)
        transitions = {
            "pause": ({"queued", "running"}, "paused", None),
            "resume": ({"paused"}, "running", None),
            "cancel": ({"queued", "running", "paused"}, "cancelled", "用户取消"),
        }
        if action not in transitions:
            raise ApiError(422, "未知操作")
        allowed, status, reason = transitions[action]
        if row["status"] not in allowed:
            raise ApiError(409, "当前批次状态不允许此操作")
        db.execute("UPDATE smarty_batches SET status=?,pause_reason=?,updated_at=? WHERE id=?",
                   (status, reason, time.time(), batch_id))
    if action == "resume":
        Thread(target=_run, args=(store, user, batch_id), daemon=True).start()
    return get(store, user, batch_id)


def resume_queued(store):
    with store.db() as db:
        rows = db.execute("SELECT * FROM smarty_batches WHERE status IN ('queued','running')").fetchall()
    for row in rows:
        with store.db() as db:
            user = db.execute("SELECT * FROM accounts WHERE id=?", (row["owner_id"],)).fetchone()
            db.execute("UPDATE smarty_batch_items SET status='queued' WHERE batch_id=? AND status='running'",
                       (row["id"],))
        if user:
            Thread(target=_run, args=(store, dict(user), row["id"]), daemon=True).start()
