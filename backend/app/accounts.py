"""账号审核、邀请注册、角色与权限覆盖。

账号状态固定 pending/active/disabled。注册只能使用一次性邀请码并进入 pending；
所有管理动作只允许作用于严格低于当前角色层级的账号。写操作由 API 负责同源、
CSRF 和限速，本模块负责持久化、层级校验及审计。
"""
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import re
import secrets
import time

from backend.app import audit
from backend.app.permissions import (
    DEFAULT_PERMISSIONS, PERMISSIONS, PERMISSION_GROUP, ROLE_LABEL, ROLE_LEVEL, account_scope,
    assignable_roles, can_manage_account, effective_permissions, known_permission,
)
from backend.app.storage.local_case_store import ApiError, password_hash

USERNAME = re.compile(r"[a-zA-Z0-9_.-]{2,40}")
INVITE_TTL = 7 * 24 * 3600
LOCK_SECONDS = 15 * 60
MAX_FAILED_LOGINS = 5


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def validate_password(password):
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise ApiError(422, "密码需为 8–128 位")


def validate_username(username):
    if not isinstance(username, str) or not USERNAME.fullmatch(username):
        raise ApiError(422, "用户名需为 2–40 位字母、数字或 ._-")


def validate_display_name(value):
    value = str(value or "").strip()
    if not 1 <= len(value) <= 40:
        raise ApiError(422, "姓名需为 1–40 位")
    return value


def secret_hash(value):
    return sha256(value.encode()).hexdigest()


def public_account(row, overrides=None):
    permissions = effective_permissions(row["role"], overrides)
    return {
        "id": row["id"], "username": row["username"], "display_name": row["display_name"],
        "role": row["role"], "status": row["status"], "created_at": row["created_at"],
        "approved_by": row["approved_by"], "approved_at": row["approved_at"],
        "last_login_at": row["last_login_at"], "failed_logins": row["failed_logins"],
        "locked_until": row["locked_until"], "permissions": list(permissions),
    }


def effective_overrides(db, account_id):
    rows = db.execute("SELECT permission,granted FROM account_permissions WHERE account_id=?",
                      (account_id,)).fetchall()
    return {row["permission"]: bool(row["granted"]) for row in rows}


def add_account(store, username, password, role="user", *, display_name=None, status="active", approved_by=None):
    validate_username(username)
    validate_password(password)
    if role not in ROLE_LEVEL:
        raise ApiError(422, "角色无效")
    display_name = validate_display_name(display_name or username)
    salt = secrets.token_hex(16)
    created = now_iso()
    with store.db(write=True) as db:
        try:
            cursor = db.execute(
                """INSERT INTO accounts(username,secret,role,display_name,status,created_at,approved_by,approved_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (username, salt + ":" + password_hash(password, salt), role, display_name, status, created,
                 approved_by, created if status == "active" else None),
            )
        except Exception as error:
            if "UNIQUE" in str(error):
                raise ApiError(409, "用户名已存在") from None
            raise
        audit.record(db, {"id": approved_by, "username": "system"} if approved_by else None,
                     "account.create", target_id=cursor.lastrowid,
                     resource=f"account:{cursor.lastrowid}", after={"username": username, "role": role})
        return cursor.lastrowid


def create_invite(store, actor, role="user", ip=""):
    if role not in ("user", "admin"):
        raise ApiError(422, "邀请角色只能是普通账号或管理员")
    code = secrets.token_urlsafe(18)
    created = time.time()
    with store.db(write=True) as db:
        cursor = db.execute(
            """INSERT INTO invite_codes(code_hash,role,created_by,created_at,expires_at)
               VALUES (?,?,?,?,?)""",
            (secret_hash(code), role, actor["id"], created, created + INVITE_TTL),
        )
        audit.record(db, actor, "invite.create", target_id=None, resource=f"invite:{cursor.lastrowid}",
                     after={"role": role, "expires_at": created + INVITE_TTL}, ip=ip)
        invite_id = cursor.lastrowid
    return {"id": invite_id, "code": code, "creator": actor["username"], "role": role,
            "created_at": created, "expires_at": created + INVITE_TTL, "status": "active",
            "revokable": True}


def valid_invite(db, code):
    if not isinstance(code, str) or not 16 <= len(code) <= 128:
        raise ApiError(422, "邀请码无效")
    row = db.execute("SELECT * FROM invite_codes WHERE code_hash=?", (secret_hash(code),)).fetchone()
    now = time.time()
    if row is None or row["used_by"] is not None or row["revoked_at"] is not None or row["expires_at"] <= now:
        raise ApiError(422, "邀请码无效、已使用或已过期")
    return row


def register(store, body, ip=""):
    username = body.get("username")
    validate_username(username)
    validate_password(body.get("password"))
    display_name = validate_display_name(body.get("display_name"))
    salt = secrets.token_hex(16)
    with store.db(write=True) as db:
        invite = valid_invite(db, body.get("invite_code"))
        try:
            cursor = db.execute(
                """INSERT INTO accounts(username,secret,role,display_name,status,created_at)
                   VALUES (?,?,?,?,'pending',?)""",
                (username, salt + ":" + password_hash(body["password"], salt), invite["role"],
                 display_name, now_iso()),
            )
        except Exception as error:
            if "UNIQUE" in str(error):
                raise ApiError(409, "用户名已存在") from None
            raise
        account_id = cursor.lastrowid
        db.execute("UPDATE invite_codes SET used_by=?,used_at=? WHERE id=?",
                   (account_id, time.time(), invite["id"]))
        audit.record(db, {"id": account_id, "username": username}, "account.register",
                     target_id=account_id, resource=f"account:{account_id}",
                     after={"username": username, "role": invite["role"], "status": "pending"}, ip=ip)
    return {"id": account_id, "username": username, "display_name": display_name,
            "role": invite["role"], "status": "pending"}


def audit_login(store, username, success, ip="", *, target_id=None, reason=""):
    with store.db(write=True) as db:
        audit.record(db, {"id": target_id, "username": username or "anonymous"},
                     "auth.login.success" if success else "auth.login.failure",
                     target_id=target_id, resource="session", outcome="success" if success else "failure",
                     after={"reason": reason} if reason else None, ip=ip)


def login(store, username, password, ip=""):
    validate_login = isinstance(username, str) and isinstance(password, str) and len(password) <= 128
    row = None
    if validate_login:
        with store.db() as db:
            row = db.execute("SELECT * FROM accounts WHERE username=?", (username,)).fetchone()
    salt, check = row["secret"].split(":") if row else ("00" * 16, "0" * 64)
    valid = bool(validate_login and hmac.compare_digest(password_hash(password, salt), check) and row)
    now = time.time()

    if row and row["status"] != "active":
        reason = "账号待审核" if row["status"] == "pending" else "账号已禁用"
        audit_login(store, username, False, ip, target_id=row["id"], reason=reason)
        raise ApiError(403, reason)
    if row and row["locked_until"] and row["locked_until"] <= now:
        with store.db(write=True) as db:
            db.execute("UPDATE accounts SET failed_logins=0,locked_until=NULL WHERE id=?", (row["id"],))
        row = dict(row)
        row["failed_logins"], row["locked_until"] = 0, None
    if row and row["locked_until"] and row["locked_until"] > now:
        audit_login(store, username, False, ip, target_id=row["id"], reason="账号临时锁定")
        raise ApiError(423, f"登录失败次数过多，请在 {max(1, round((row['locked_until'] - now) / 60))} 分钟后重试")
    if not valid:
        target = row["id"] if row else None
        locked = None
        if row:
            with store.db(write=True) as db:
                current = db.execute("SELECT failed_logins,locked_until FROM accounts WHERE id=?", (row["id"],)).fetchone()
                failed = (current["failed_logins"] or 0) + 1
                locked = now + LOCK_SECONDS if failed >= MAX_FAILED_LOGINS else None
                db.execute("""UPDATE accounts SET failed_logins=?,locked_until=COALESCE(?,locked_until),
                              status=status WHERE id=?""", (0 if locked else failed, locked, row["id"]))
                audit.record(db, {"id": target, "username": username or "anonymous"}, "auth.login.failure",
                             target_id=target, resource="session", outcome="failure",
                             after={"failed_logins": 0 if locked else failed, "locked": bool(locked)}, ip=ip)
        else:
            audit_login(store, username, False, ip, reason="账号或密码错误")
        raise ApiError(401, "账号或密码错误")

    token = secrets.token_urlsafe(32)
    with store.db(write=True) as db:
        db.execute("DELETE FROM sessions WHERE expiry <= ?", (now,))
        db.execute("UPDATE accounts SET failed_logins=0,locked_until=NULL,last_login_at=? WHERE id=?",
                   (now_iso(), row["id"]))
        db.execute("INSERT INTO sessions VALUES (?,?,?)", (store.token_digest(token), row["id"], now + 8 * 3600))
        refreshed = db.execute("SELECT * FROM accounts WHERE id=?", (row["id"],)).fetchone()
        audit.record(db, refreshed, "auth.login.success", target_id=row["id"], resource="session", ip=ip)
        user = public_account(refreshed, effective_overrides(db, row["id"]))
    return user, token


def user(store, token):
    if not token:
        raise ApiError(401, "登录已失效，请重新登录")
    with store.db() as db:
        row = db.execute("""SELECT a.* FROM accounts a JOIN sessions s ON a.id=s.user_id
                            WHERE s.token=? AND s.expiry>?""", (store.token_digest(token), time.time())).fetchone()
        if row is None:
            raise ApiError(401, "登录已失效，请重新登录")
        if row["status"] != "active":
            with store.db(write=True) as write:
                write.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
            raise ApiError(401, "账号待审核或已禁用")
        return public_account(row, effective_overrides(db, row["id"]))


def list_accounts(store, actor, query):
    if actor["role"] not in ("admin", "superadmin"):
        raise ApiError(403, "当前账号不能管理账号")
    where, params = account_scope(actor)
    clauses, values = [where], list(params)
    if query.get("status") in ("pending", "active", "disabled"):
        clauses.append("a.status=?")
        values.append(query["status"])
    if query.get("role") in ("superadmin", "admin", "user"):
        clauses.append("a.role=?")
        values.append(query["role"])
    if query.get("q"):
        clauses.append("(a.username LIKE ? OR a.display_name LIKE ?)")
        like = f"%{query['q'][:80]}%"
        values.extend((like, like))
    with store.db() as db:
        rows = db.execute(f"""SELECT a.* FROM accounts a WHERE {' AND '.join(clauses)}
                              ORDER BY CASE a.status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 ELSE 2 END,
                              a.role,a.username""", values).fetchall()
        items = [public_account(row, effective_overrides(db, row["id"])) for row in rows]
    return {"items": items, "total": len(items)}


def target_account(db, actor, account_id, *, allow_same_super=False):
    row = db.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    if row is None or not can_manage_account(actor, row["role"], allow_same_super=allow_same_super):
        raise ApiError(404, "账号不存在或不可管理")
    return row


def account_detail(store, actor, account_id):
    with store.db() as db:
        row = target_account(db, actor, account_id, allow_same_super=True)
        return public_account(row, effective_overrides(db, row["id"]))


def update_status(store, actor, account_id, status, ip=""):
    if status not in ("active", "disabled"):
        raise ApiError(422, "账号状态无效")
    with store.db(write=True) as db:
        row = target_account(db, actor, account_id, allow_same_super=True)
        before = {"status": row["status"]}
        approved_by = row["approved_by"]
        approved_at = row["approved_at"]
        if status == "active" and row["status"] == "pending":
            approved_by, approved_at = actor["id"], now_iso()
        db.execute("""UPDATE accounts SET status=?,approved_by=?,approved_at=?,failed_logins=0,
                      locked_until=NULL WHERE id=?""", (status, approved_by, approved_at, account_id))
        action = "account.approve" if row["status"] == "pending" and status == "active" else (
            "account.enable" if status == "active" else "account.disable")
        audit.record(db, actor, action, target_id=account_id, resource=f"account:{account_id}",
                     before=before, after={"status": status}, ip=ip)
        if status == "disabled":
            db.execute("DELETE FROM sessions WHERE user_id=?", (account_id,))
    return account_detail(store, actor, account_id)


def reset_password(store, actor, account_id, password, ip=""):
    validate_password(password)
    salt = secrets.token_hex(16)
    with store.db(write=True) as db:
        target_account(db, actor, account_id, allow_same_super=True)
        db.execute("""UPDATE accounts SET secret=?,failed_logins=0,locked_until=NULL WHERE id=?""",
                   (salt + ":" + password_hash(password, salt), account_id))
        db.execute("DELETE FROM sessions WHERE user_id=?", (account_id,))
        audit.record(db, actor, "account.password_reset", target_id=account_id,
                     resource=f"account:{account_id}", ip=ip)


def unlock(store, actor, account_id, ip=""):
    with store.db(write=True) as db:
        row = target_account(db, actor, account_id, allow_same_super=True)
        db.execute("UPDATE accounts SET failed_logins=0,locked_until=NULL WHERE id=?", (account_id,))
        audit.record(db, actor, "account.unlock", target_id=account_id, resource=f"account:{account_id}",
                     before={"locked_until": row["locked_until"], "failed_logins": row["failed_logins"]},
                     after={"locked_until": None, "failed_logins": 0}, ip=ip)


def change_role(store, actor, account_id, role, ip=""):
    with store.db(write=True) as db:
        row = target_account(db, actor, account_id)
        if role not in ROLE_LEVEL or role not in assignable_roles(actor["role"]):
            raise ApiError(403, "角色高于当前账号")
        if row["role"] == role:
            return public_account(row, effective_overrides(db, row["id"]))
        db.execute("UPDATE accounts SET role=? WHERE id=?", (role, account_id))
        db.execute("DELETE FROM account_permissions WHERE account_id=?", (account_id,))
        audit.record(db, actor, "account.role_change", target_id=account_id, resource=f"account:{account_id}",
                     before={"role": row["role"], "label": ROLE_LABEL[row["role"]]},
                     after={"role": role, "label": ROLE_LABEL[role]}, ip=ip)
    return account_detail(store, actor, account_id)


def set_permissions(store, actor, account_id, overrides, ip=""):
    if not isinstance(overrides, dict):
        raise ApiError(422, "权限覆盖必须是对象")
    actor_set = set(actor.get("permissions", ()))
    with store.db(write=True) as db:
        row = target_account(db, actor, account_id)
        before = effective_overrides(db, account_id)
        cleaned = {}
        for key, granted in overrides.items():
            if not known_permission(key) or type(granted) is not bool:
                raise ApiError(422, f"权限项无效：{key}")
            if granted and key not in actor_set:
                raise ApiError(403, f"不能授予自身没有的权限：{key}")
            cleaned[key] = granted
        db.execute("DELETE FROM account_permissions WHERE account_id=?", (account_id,))
        for key, granted in cleaned.items():
            db.execute("INSERT INTO account_permissions(account_id,permission,granted) VALUES (?,?,?)",
                       (account_id, key, int(granted)))
        audit.record(db, actor, "account.permission_change", target_id=account_id,
                     resource=f"account:{account_id}", before=before, after=cleaned, ip=ip)
        refreshed = db.execute("SELECT * FROM accounts WHERE id=?", (row["id"],)).fetchone()
        return public_account(refreshed, cleaned)


def permission_matrix(actor):
    groups = []
    allowed = set(actor.get("permissions", ()))
    for group, keys in PERMISSION_GROUP.items():
        groups.append({"group": group, "items": [
            {"key": key, "label": PERMISSIONS[key], "default": {
                role: key in values for role, values in DEFAULT_PERMISSIONS.items()
            }, "assignable": key in allowed}
            for key in keys
        ]})
    return {"roles": [{"key": role, "label": ROLE_LABEL[role], "level": ROLE_LEVEL[role]}
                      for role in ("user", "admin", "superadmin")], "groups": groups}


def list_invites(store, actor):
    where, params = ("1=1", []) if actor["role"] == "superadmin" else ("i.created_by=?", [actor["id"]])
    with store.db() as db:
        rows = db.execute(f"""SELECT i.*,creator.username AS creator_username,
                                    used.username AS used_username
                             FROM invite_codes i
                             JOIN accounts creator ON creator.id=i.created_by
                             LEFT JOIN accounts used ON used.id=i.used_by
                             WHERE {where} ORDER BY i.id DESC LIMIT 200""", params).fetchall()
    now = time.time()
    return {"items": [{
        "id": row["id"], "creator": row["creator_username"], "role": row["role"],
        "created_at": row["created_at"], "expires_at": row["expires_at"],
        "used_by": row["used_username"], "used_at": row["used_at"],
        "status": "used" if row["used_by"] else "revoked" if row["revoked_at"]
        else "expired" if row["expires_at"] <= now else "active",
        "revokable": row["used_by"] is None and row["revoked_at"] is None and row["expires_at"] > now,
    } for row in rows]}


def revoke_invite(store, actor, invite_id, ip=""):
    with store.db(write=True) as db:
        row = db.execute("SELECT * FROM invite_codes WHERE id=?", (invite_id,)).fetchone()
        if row is None or (actor["role"] != "superadmin" and row["created_by"] != actor["id"]):
            raise ApiError(404, "邀请码不存在")
        if row["used_by"] is not None or row["revoked_at"] is not None or row["expires_at"] <= time.time():
            raise ApiError(409, "当前邀请码不可撤销")
        db.execute("UPDATE invite_codes SET revoked_at=? WHERE id=?", (time.time(), invite_id))
        audit.record(db, actor, "invite.revoke", resource=f"invite:{invite_id}",
                     before={"status": "active"}, after={"status": "revoked"}, ip=ip)
