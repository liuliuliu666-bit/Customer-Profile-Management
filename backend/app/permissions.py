"""固定角色、权限键和资源归属 SQL。

权限在 API 入口校验，归属条件继续进入 SQL，避免只靠前端隐藏按钮或猜 URL。
角色层级固定为 user < admin < superadmin；单账号权限覆盖只改变权限键，
不改变角色层级。
"""

ROLE_LEVEL = {"user": 1, "admin": 2, "superadmin": 3}
ROLE_LABEL = {"user": "普通账号", "admin": "管理员", "superadmin": "超级管理员"}

PERMISSIONS = {
    "address.view": "查看地址档案与证据",
    "address.collect": "采集地址证据",
    "address.retry": "重试地址证据",
    "address.manual": "人工补图",
    "address.invalidate": "标记证据无效",
    "address.takeover": "接管地址站点",
    "address.review": "保存地址人工复核",
    "address.auto": "配置全局自动采集",
    "case.create": "创建档案和上传批次",
    "case.view_all": "跨普通账号查看档案",
    "case.edit": "编辑档案字段和材料类型",
    "case.package": "生成和下载材料包",
    "case.job": "重跑、重试和取消识别任务",
    "case.delete": "删除和恢复档案及子档案（回收站）",
    "config.smarty": "管理 Smarty 配置",
    "config.threshold": "调整识别和审核阈值",
    "user.manage": "审核和管理较低角色账号",
    "audit.view": "查看审计记录",
    "dashboard.view": "查看仪表盘",
}

PERMISSION_GROUP = {
    "address": ("address.view", "address.collect", "address.retry", "address.manual",
                "address.invalidate", "address.takeover", "address.review", "address.auto"),
    "case": ("case.create", "case.view_all", "case.edit", "case.package", "case.job", "case.delete"),
    "config": ("config.smarty", "config.threshold"),
    "account": ("user.manage", "audit.view"),
    "dashboard": ("dashboard.view",),
}

DEFAULT_PERMISSIONS = {
    "user": frozenset({
        "address.view", "address.collect", "address.retry", "address.manual",
        "address.invalidate", "address.takeover", "address.review",
        "case.create", "case.edit", "case.package", "case.job",
    }),
    "admin": frozenset({
        "address.view", "address.collect", "address.retry", "address.manual",
        "address.invalidate", "address.takeover", "address.review",
        "case.create", "case.view_all", "case.edit", "case.package", "case.job", "case.delete",
        "config.smarty", "config.threshold", "user.manage", "audit.view",
    }),
    "superadmin": frozenset(PERMISSIONS),
}


def known_permission(value):
    return isinstance(value, str) and value in PERMISSIONS


def effective_permissions(role, overrides=None):
    """默认矩阵叠加单账号覆盖；True 授权，False 撤销。"""
    values = set(DEFAULT_PERMISSIONS.get(role, ()))
    for key, granted in (overrides or {}).items():
        if key not in PERMISSIONS:
            continue
        if granted:
            values.add(key)
        else:
            values.discard(key)
    return tuple(sorted(values))


def has_permission(user, permission):
    if not user:
        return False
    role = user.get("role") if isinstance(user, dict) else user["role"]
    if role == "superadmin":
        return True
    return permission in (user.get("permissions", ()) if isinstance(user, dict) else ())


def require_permission(user, permission, detail="当前账号没有此操作权限"):
    if not has_permission(user, permission):
        from backend.app.storage.local_case_store import ApiError
        raise ApiError(403, detail)


def lower_role(role):
    return (ROLE_LEVEL.get(role, 0) or 0) - 1


def can_manage_role(actor, target_role):
    return ROLE_LEVEL.get(actor.get("role"), 0) > ROLE_LEVEL.get(target_role, 0)


def can_manage_account(actor, target_role, *, allow_same_super=False):
    """普通管理遵守严格层级；同级例外只开放给 superadmin 的非角色动作。"""
    if can_manage_role(actor, target_role):
        return True
    return allow_same_super and actor.get("role") == target_role == "superadmin"


def require_superadmin(user):
    if not user or user.get("role") != "superadmin":
        from backend.app.storage.local_case_store import ApiError
        raise ApiError(403, "仅超级管理员可访问")


def assignable_roles(actor_role):
    level = ROLE_LEVEL.get(actor_role, 0)
    return tuple(role for role, rank in ROLE_LEVEL.items() if rank < level)


def case_scope(user, case_alias="c", owner_alias="owner"):
    """返回可拼进 WHERE 的档案归属条件与参数。"""
    role = user.get("role")
    if role == "superadmin":
        return "1=1", []
    if role == "admin":
        return f"({case_alias}.owner_id=? OR {owner_alias}.role='user')", [user["id"]]
    return f"{case_alias}.owner_id=?", [user["id"]]


def batch_scope(user, owner_column, owner_alias="owner"):
    """按批次 owner_id 复用档案归属规则。"""
    role = user.get("role")
    if role == "superadmin":
        return "1=1", []
    if role == "admin":
        return (f"({owner_column}=? OR EXISTS (SELECT 1 FROM accounts {owner_alias} "
                f"WHERE {owner_alias}.id={owner_column} AND {owner_alias}.role='user'))"), [user["id"]]
    return f"{owner_column}=?", [user["id"]]


def account_scope(actor, account_alias="a"):
    """账号管理范围只列低于当前角色的账号。"""
    role = actor.get("role")
    if role == "superadmin":
        return "1=1", []
    if role == "admin":
        return f"{account_alias}.role='user'", []
    return "0=1", []


def audit_scope(user, actor_alias="l", target_alias="t", case_alias="c"):
    """审计按动作双方和档案所有者同时限制；超级管理员看全量。"""
    role = user.get("role")
    if role == "superadmin":
        return "1=1", []
    if role == "admin":
        return (f"(EXISTS (SELECT 1 FROM accounts lower_actor WHERE lower_actor.id={actor_alias}.actor_id "
                f"AND lower_actor.role='user') OR {actor_alias}.actor_id=? "
                f"OR EXISTS (SELECT 1 FROM accounts lower_target WHERE lower_target.id={target_alias}.id "
                f"AND lower_target.role='user') OR EXISTS (SELECT 1 FROM cases sc "
                f"JOIN accounts case_owner ON case_owner.id=sc.owner_id WHERE sc.case_no={case_alias}.case_no "
                f"AND case_owner.role='user'))"), [user["id"]]
    return (f"({actor_alias}.actor_id=? OR {target_alias}.id=? "
            f"OR EXISTS (SELECT 1 FROM cases sc WHERE sc.case_no={case_alias}.case_no AND sc.owner_id=?))",
            [user["id"], user["id"], user["id"]])
