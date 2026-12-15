"""只追加审计日志。

写接口在业务事务内调用本模块。日志保留账号、档案和资源的稳定编号，
前后值使用 JSON 快照，不保存 OCR 正文或密钥。
"""
import json
import time

from backend.app.permissions import audit_scope


def record(db, actor, action, *, target_id=None, case_no=None, resource="",
           before=None, after=None, ip="", outcome="success"):
    if actor is None:
        actor_id, actor_name = None, "system"
    elif isinstance(actor, dict):
        actor_id, actor_name = actor.get("id"), actor.get("username")
    else:
        actor_id, actor_name = actor["id"], actor["username"]
    actor_name = actor_name or "system"
    actor_id = actor_id or None
    db.execute(
        """INSERT INTO audit_logs(actor_id,actor_username,target_account_id,case_no,resource,
                                  action,before_json,after_json,outcome,created_at,ip)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (actor_id, actor_name, target_id, case_no, resource[:240], action,
         json.dumps(before, ensure_ascii=False, sort_keys=True) if before is not None else None,
         json.dumps(after, ensure_ascii=False, sort_keys=True) if after is not None else None,
         outcome, time.time(), (ip or "")[:96]),
    )


def public_log(row):
    def parsed(value):
        if not value:
            return None
        try:
            return json.loads(value)
        except ValueError:
            return value

    return {
        "id": row["id"],
        "actor_account_id": row["actor_id"],
        "actor": row["actor_username"],
        "target_account_id": row["target_account_id"],
        "target": row["target_username"],
        "case_no": row["case_no"],
        "resource": row["resource"],
        "action": row["action"],
        "before": parsed(row["before_json"]),
        "after": parsed(row["after_json"]),
        "outcome": row["outcome"],
        "created_at": row["created_at"],
        "ip": row["ip"],
    }


def list_logs(store, user, query):
    scope, params = audit_scope(user)
    clauses, values = ["1=1"], []
    if query.get("action"):
        clauses.append("l.action=?")
        values.append(query["action"][:80])
    if query.get("account"):
        clauses.append("(l.actor_username LIKE ? OR t.username LIKE ?)")
        like = f"%{query['account'][:80]}%"
        values.extend((like, like))
    if query.get("case_no"):
        clauses.append("l.case_no=?")
        values.append(query["case_no"][:40])
    try:
        limit = min(200, max(1, int(query.get("limit", 50))))
        offset = max(0, int(query.get("offset", 0)))
    except ValueError:
        from backend.app.storage.local_case_store import ApiError
        raise ApiError(400, "分页参数无效") from None
    with store.db() as db:
        rows = db.execute(
            f"""SELECT l.*,t.username AS target_username
                FROM audit_logs l
                LEFT JOIN accounts a ON a.id=l.actor_id
                LEFT JOIN accounts t ON t.id=l.target_account_id
                LEFT JOIN cases c ON c.case_no=l.case_no
                WHERE ({scope}) AND {' AND '.join(clauses)}
                ORDER BY l.created_at DESC,l.id DESC LIMIT ? OFFSET ?""",
            [*params, *values, limit, offset],
        ).fetchall()
        total = db.execute(
            f"""SELECT COUNT(*) FROM audit_logs l
                LEFT JOIN accounts a ON a.id=l.actor_id
                LEFT JOIN accounts t ON t.id=l.target_account_id
                LEFT JOIN cases c ON c.case_no=l.case_no
                WHERE ({scope}) AND {' AND '.join(clauses)}""",
            [*params, *values],
        ).fetchone()[0]
    return {"items": [public_log(row) for row in rows], "total": total, "limit": limit, "offset": offset}
