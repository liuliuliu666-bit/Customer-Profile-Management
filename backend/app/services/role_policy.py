"""主体核验的州/公司类型角色策略版本。

发布动作新增不可变版本；主体决策只读取最新已发布版本并保存命中的策略快照。
页面和 API 的读写权限由调用方校验，本模块负责规范化、回退和审计快照。
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import unicodedata

from backend.app import audit

STATUS_POLICY_VERSION = "status-policy-v1"
POLICY_SCHEMA_VERSION = "role-policy-v1"
ROLE_CLASSES = (
    "director", "officer", "president", "ceo", "managing_member", "manager",
    "member", "partner", "managing_partner", "legal_representative",
    "authorized_person", "shareholder", "unknown",
)
COMPANY_TYPES = ("*", "LLC", "Corporation", "LLP", "Other")
INACTIVE_ACTIONS = ("review", "supplement")
TERMINAL_ACTIONS = ("block",)
COMMON_RESPONSIBLE = {
    "director", "officer", "president", "ceo", "managing_member", "manager",
    "legal_representative", "authorized_person",
}
ROLE_ALIASES = (
    (re.compile(r"\bmanaging partner\b", re.I), "managing_partner"),
    (re.compile(r"\bmanaging member\b", re.I), "managing_member"),
    (re.compile(r"\bchief executive(?: officer)?\b", re.I), "ceo"),
    (re.compile(r"\blegal representative\b", re.I), "legal_representative"),
    (re.compile(r"\bauthorized person\b", re.I), "authorized_person"),
    (re.compile(r"\bdirector\b", re.I), "director"),
    (re.compile(r"\bofficer\b", re.I), "officer"),
    (re.compile(r"\bpresident\b", re.I), "president"),
    (re.compile(r"\bceo\b", re.I), "ceo"),
    (re.compile(r"\bmanager\b", re.I), "manager"),
    (re.compile(r"\bmember\b", re.I), "member"),
    (re.compile(r"\bpartner\b", re.I), "partner"),
    (re.compile(r"\bshareholder\b", re.I), "shareholder"),
)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def error(status, detail):
    from backend.app.storage.local_case_store import ApiError
    return ApiError(status, detail)


def normalize_state(value):
    text = unicodedata.normalize("NFKD", str(value or "")).casefold()
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    if text in ("", "*", "all", "unknown"):
        return "*"
    aliases = {
        "ca": "California", "calif": "California", "california": "California",
        "de": "Delaware", "del": "Delaware", "delaware": "Delaware",
        "ny": "New York", "new york": "New York",
        "tx": "Texas", "texas": "Texas", "fl": "Florida", "florida": "Florida",
        "wa": "Washington", "washington": "Washington",
    }
    return aliases.get(text, " ".join(part.capitalize() for part in text.split()))


def normalize_company_type(value):
    text = str(value or "").casefold()
    if not text or text in ("*", "unknown"):
        return "*"
    if "limited liability partnership" in text or re.search(r"\bllp\b", text):
        return "LLP"
    if "limited liability company" in text or re.search(r"\bllc\b", text):
        return "LLC"
    if "corporation" in text or re.search(r"\b(?:corp|inc|incorporated)\b", text):
        return "Corporation"
    return "Other"


def classify_role(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    for pattern, role_class in ROLE_ALIASES:
        if pattern.search(text):
            return role_class
    return "unknown"


def _role_list(values):
    result = []
    for value in values or ():
        role = str(value or "").strip().casefold()
        if role not in ROLE_CLASSES:
            raise error(422, f"未知角色分类：{role}")
        if role != "unknown" and role not in result:
            result.append(role)
    return result


def ensure_defaults(db):
    if db.execute("SELECT 1 FROM role_policy_versions LIMIT 1").fetchone():
        return
    effective = now_iso()
    cursor = db.execute(
        """INSERT INTO role_policy_versions(version,status,effective_at,created_by,created_at,
                                            published_by,published_at)
           VALUES (1,'published',?,NULL,?,NULL,?)""",
        (effective, effective, effective),
    )
    version_id = cursor.lastrowid
    entries = (
        ("*", "*", sorted(COMMON_RESPONSIBLE), ["member", "shareholder"], []),
        ("*", "LLC", sorted(COMMON_RESPONSIBLE), ["member", "shareholder"], []),
        ("*", "Corporation", sorted(COMMON_RESPONSIBLE - {"manager"}),
         ["manager", "member", "shareholder"], []),
        ("*", "LLP", sorted(COMMON_RESPONSIBLE | {"partner", "managing_partner"}),
         ["member", "shareholder"], []),
        ("California", "LLC", sorted(COMMON_RESPONSIBLE | {"member"}), ["shareholder"], []),
        ("California", "*", ["member"], [], []),
        ("Delaware", "*", [], ["member"], []),
        ("New York", "*", [], ["member"], []),
    )
    for state, company_type, responsible, review, ignored in entries:
        db.execute(
            """INSERT INTO role_policy_entries(version_id,state,company_type,responsible_roles_json,
                                                review_roles_json,ignored_roles_json,inactive_action,
                                                terminal_action,active)
               VALUES (?,?,?,?,?,?,?,?,1)""",
            (version_id, state, company_type, json.dumps(responsible), json.dumps(review),
             json.dumps(ignored), "review", "block"),
        )


def _decode(row):
    return {
        "id": row["id"], "state": row["state"], "company_type": row["company_type"],
        "responsible_roles": json.loads(row["responsible_roles_json"] or "[]"),
        "review_roles": json.loads(row["review_roles_json"] or "[]"),
        "ignored_roles": json.loads(row["ignored_roles_json"] or "[]"),
        "inactive_action": row["inactive_action"], "terminal_action": row["terminal_action"],
        "active": bool(row["active"]),
    }


def _snapshot(db, version):
    rows = db.execute(
        "SELECT * FROM role_policy_entries WHERE version_id=? ORDER BY state,company_type,id",
        (version["id"],),
    ).fetchall()
    return {
        "id": version["id"], "version": version["version"], "status": version["status"],
        "effective_at": version["effective_at"], "published_at": version["published_at"],
        "entries": [_decode(row) for row in rows],
    }


def current(store):
    with store.db() as db:
        version = db.execute(
            "SELECT * FROM role_policy_versions WHERE status='published' ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if not version:
            raise error(503, "主体角色策略尚未初始化")
        current_snapshot = _snapshot(db, version)
        versions = [{
            "id": row["id"], "version": row["version"], "effective_at": row["effective_at"],
            "published_at": row["published_at"], "entry_count": row["entry_count"],
        } for row in db.execute(
            """SELECT v.*,COUNT(e.id) entry_count FROM role_policy_versions v
               LEFT JOIN role_policy_entries e ON e.version_id=v.id
               WHERE v.status='published' GROUP BY v.id ORDER BY v.version DESC LIMIT 30"""
        )]
    return {**current_snapshot, "versions": versions,
            "role_classes": list(ROLE_CLASSES), "company_types": list(COMPANY_TYPES)}


def version(store, version_id):
    with store.db() as db:
        row = db.execute("SELECT * FROM role_policy_versions WHERE id=?", (version_id,)).fetchone()
        if not row:
            raise error(404, "策略版本不存在")
        return _snapshot(db, row)


def resolve(store, state, company_type):
    state_key, type_key = normalize_state(state), normalize_company_type(company_type)
    with store.db() as db:
        row = db.execute(
            "SELECT * FROM role_policy_versions WHERE status='published' ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if not row:
            raise error(503, "主体角色策略尚未初始化")
        keys = (
            (state_key, type_key),
            ("*", type_key),
            (state_key, "*"),
            ("*", "*"),
        )
        entry = None
        for candidate in keys:
            entry = db.execute(
                """SELECT * FROM role_policy_entries WHERE version_id=? AND state=? AND company_type=?
                   AND active=1""",
                (row["id"], *candidate),
            ).fetchone()
            if entry:
                break
        if not entry:
            raise error(503, "没有可回退的主体角色策略")
    return {
        **_decode(entry), "version": row["version"], "version_id": row["id"],
        "effective_at": row["effective_at"], "state_key": state_key,
        "company_type_key": type_key, "policy_schema_version": POLICY_SCHEMA_VERSION,
    }


def fallback_policy(state="*", company_type="*"):
    """纯规则测试和无 Store 调用使用与默认版本 1 相同的通用策略。"""
    state_key, type_key = normalize_state(state), normalize_company_type(company_type)
    responsible = sorted(COMMON_RESPONSIBLE | ({"partner", "managing_partner"} if type_key == "LLP" else set()))
    review = ["member", "shareholder"] + (["manager"] if type_key == "Corporation" else [])
    if type_key == "Corporation":
        responsible = [role for role in responsible if role != "manager"]
    if type_key in ("*", "LLC", "Other") and state_key == "California":
        responsible.append("member")
        review.remove("member")
    return {
        "id": 0, "state": state_key, "company_type": type_key,
        "responsible_roles": responsible, "review_roles": review, "ignored_roles": [],
        "inactive_action": "review", "terminal_action": "block",
        "version": 1, "version_id": 1, "effective_at": "default",
        "state_key": state_key, "company_type_key": type_key,
        "policy_schema_version": POLICY_SCHEMA_VERSION,
    }


def publish(store, actor, entries, ip=""):
    if not isinstance(entries, list) or not entries:
        raise error(422, "策略条目不能为空")
    normalized, seen = [], set()
    for item in entries:
        state = normalize_state(item.get("state"))
        company_type = normalize_company_type(item.get("company_type"))
        key = (state, company_type)
        if key in seen:
            raise error(422, f"策略条目重复：{state}/{company_type}")
        seen.add(key)
        responsible = _role_list(item.get("responsible_roles"))
        review = _role_list(item.get("review_roles"))
        ignored = _role_list(item.get("ignored_roles"))
        if set(responsible) & set(review) or set(responsible) & set(ignored) or set(review) & set(ignored):
            raise error(422, f"角色分类重叠：{state}/{company_type}")
        inactive = str(item.get("inactive_action") or "review")
        terminal = str(item.get("terminal_action") or "block")
        if inactive not in INACTIVE_ACTIONS:
            raise error(422, "Inactive 动作只能是 review 或 supplement")
        if terminal not in TERMINAL_ACTIONS:
            raise error(422, "终态动作只能是 block")
        normalized.append({
            "state": state, "company_type": company_type,
            "responsible_roles": responsible, "review_roles": review,
            "ignored_roles": ignored, "inactive_action": inactive,
            "terminal_action": terminal, "active": bool(item.get("active", True)),
        })
    if not any(row["state"] == "*" and row["company_type"] == "*" and row["active"]
               for row in normalized):
        raise error(422, "必须保留启用的全州/未知公司类型通用条目")
    effective = now_iso()
    with store.db(write=True) as db:
        previous_version = db.execute(
            "SELECT * FROM role_policy_versions ORDER BY version DESC LIMIT 1").fetchone()
        before = _snapshot(db, previous_version) if previous_version else None
        number = (previous_version["version"] if previous_version else 0) + 1
        cursor = db.execute(
            """INSERT INTO role_policy_versions(version,status,effective_at,created_by,created_at,
                                                published_by,published_at)
               VALUES (?,'published',?,?,?,?,?)""",
            (number, effective, actor["id"], effective, actor["id"], effective),
        )
        version_id = cursor.lastrowid
        for item in normalized:
            db.execute(
                """INSERT INTO role_policy_entries(version_id,state,company_type,responsible_roles_json,
                                                    review_roles_json,ignored_roles_json,inactive_action,
                                                    terminal_action,active)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (version_id, item["state"], item["company_type"],
                 json.dumps(item["responsible_roles"]), json.dumps(item["review_roles"]),
                 json.dumps(item["ignored_roles"]), item["inactive_action"],
                 item["terminal_action"], int(item["active"])),
            )
        version_row = db.execute("SELECT * FROM role_policy_versions WHERE id=?", (version_id,)).fetchone()
        after = _snapshot(db, version_row)
        audit.record(db, actor, "role_policy.publish", resource=f"role_policy:{version_id}",
                     before=before, after=after, ip=ip)
    return {**after, "role_classes": list(ROLE_CLASSES), "company_types": list(COMPANY_TYPES)}
