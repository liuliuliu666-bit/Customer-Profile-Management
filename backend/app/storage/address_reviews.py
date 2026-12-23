"""地址核验 MVP：聚合同主体 EIN 与登记地址，保存人工结论和快照。"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os

from backend.app.permissions import case_scope, require_permission
from backend.app.storage.local_case_store import ApiError
from backend.app.services import case_core_fields, demo, smarty, sorting_attachments

MAX_PAGE_SIZE = 1000
STATES = {
    "same", "different", "review", "unprocessed", "pending", "unverified", "queued", "running",
    "valid_commercial", "valid_noncommercial", "invalid", "not_configured", "auth_failed",
    "rate_limited", "timeout", "invalid_json", "quota", "http_error",
}
DEFAULT_STATES = ("unverified", "review", "different", "invalid", "not_configured", "queued", "running")
SETTING_ENV = {
    "auth_id": "SMARTY_AUTH_ID", "auth_token": "SMARTY_AUTH_TOKEN",
    "endpoint": "BOND_SMARTY_ENDPOINT", "interval": "BOND_SMARTY_MIN_INTERVAL",
    "concurrency": "BOND_SMARTY_CONCURRENCY", "daily_budget": "BOND_SMARTY_DAILY_BUDGET",
    "timeout": "BOND_SMARTY_TIMEOUT", "mode": "BOND_SMARTY_MODE", "mock": "BOND_SMARTY_MOCK",
}


def _config(db):
    env = {name: os.environ[name] for name in SETTING_ENV.values() if name in os.environ}
    for key, name in SETTING_ENV.items():
        if name in env:
            continue
        row = db.execute("SELECT value FROM smarty_settings WHERE key=?", (key,)).fetchone()
        if row and row["value"]:
            env[name] = row["value"]
    return smarty.SmartyConfig.from_env(env)


FILING_KINDS = ("articles", "registration", "statement")


def _config_state(db):
    try:
        config = _config(db)
        return config, ("valid" if config else "not_configured")
    except ValueError:
        return None, "invalid_config"


def _auto(document_relations, active):
    if active:
        return "unprocessed", "识别中"
    types = {kind for kind, _ in document_relations}
    if "ein_notice" not in types or not types.intersection(FILING_KINDS):
        return "review", "缺少可比较的 EIN 地址或登记材料主要办公地址"
    relations = [value for _, value in document_relations if value]
    if not relations:
        return "review", "缺少可比较的 EIN 地址或登记材料主要办公地址"
    if len(set(relations)) > 1:
        return "review", "EIN 与登记材料地址关系不一致"
    value = relations[0]
    if value == "same":
        return "same", "EIN 与登记材料规范地址一致"
    if value == "different":
        return "different", "EIN 与登记材料规范地址明确不同"
    return "review", "地址缺侧、多候选或主体不稳"


def _receipt(row):
    if not row:
        return None
    try:
        keys = row.keys()
        if "delivery_line_1" in keys:
            response = {"delivery_line_1": row["delivery_line_1"], "last_line": row["last_line"],
                        "dpv": row["dpv"], "rdi": row["rdi"]}
        else:
            response = json.loads(row["response_json"] or "{}")
        checks = json.loads(row["check_json"] or "[]")
    except ValueError:
        response, checks = {}, []
    def value(name):
        return row[name] if name in row.keys() else response.get(name)
    return {"status": row["status"], "address_field": row["address_field"],
            "delivery_line_1": response.get("delivery_line_1"), "last_line": response.get("last_line"),
            "dpv": value("dpv"), "active": value("active"), "vacant": value("vacant"),
            "no_stat": value("no_stat"), "record_type": value("record_type"), "cmra": value("cmra"),
            "rdi": value("rdi"), "footnotes": value("footnotes"), "precision": value("precision"),
            "checks": checks,
            "http_status": row["http_status"], "provider": row["provider"],
            "mode": row["mode"] if "mode" in row.keys() else None,
            "cache_hit": bool(row["cache_hit"]) if "cache_hit" in row.keys() else False,
            "checked_at": datetime.fromtimestamp(row["checked_at"], timezone.utc).isoformat()
            if row["checked_at"] else None, "elapsed_ms": row["elapsed_ms"]}


def _item(store, db, row, config_state):
    detail = store.detail_from(db, row)
    documents = detail["documents"]
    active = detail["case"]["materials"]["state"] == "processing"
    relations = [(doc.get("doc_type"), doc.get("address_relation")) for doc in documents
                 if doc.get("doc_type") in ("ein_notice", *FILING_KINDS)]
    auto, reason = _auto(relations, active)
    saved = db.execute("SELECT * FROM address_reviews WHERE case_no=?", (row["case_no"],)).fetchone()
    external = db.execute("SELECT * FROM smarty_receipts WHERE case_no=? ORDER BY id DESC LIMIT 1",
                          (row["case_no"],)).fetchone()
    batch_item = db.execute("""SELECT i.status FROM smarty_batch_items i
                               JOIN smarty_batches b ON b.id=i.batch_id
                               WHERE i.case_no=? AND i.status IN ('queued','running')
                               AND b.status IN ('queued','running','paused')
                               ORDER BY i.id DESC LIMIT 1""", (row["case_no"],)).fetchone()
    manual = saved["manual_status"] if saved else None
    changed = bool(saved and saved["manual_status"] and saved["auto_snapshot"] != auto)
    relation = manual or auto
    if relation == "pending":
        relation = "review"
    effective = external["status"] if external else relation
    if batch_item:
        effective = batch_item["status"]
    elif not external:
        effective = config_state if config_state != "valid" else (
            "unprocessed" if active else "unverified")
    if external and external["rule_version"] != smarty.VERSION:
        effective = "review"
    conflict = bool(external and manual and (
        external["status"] == "valid_commercial" and manual == "different"
        or external["status"] == "invalid" and manual == "same"))
    return {
        "case_no": row["case_no"], "company_name": detail["case"].get("company_name"),
        "company_state": detail["case"].get("company_state"), "owner_username": row["username"],
        "auto_status": auto, "manual_status": manual, "file_relation": relation,
        "external_status": external["status"] if external else None, "status": effective,
        "reason": saved["reason"] if saved and saved["reason"] else reason,
        "auto_changed": changed, "updated_at": datetime.fromtimestamp(saved["updated_at"], timezone.utc).isoformat()
        if saved and saved["updated_at"] else None,
        "manual_external_receipt_id": saved["external_receipt_id"] if saved else None,
        "smarty_receipt_id": external["id"] if external else None,
        "smarty_checked_at": datetime.fromtimestamp(external["checked_at"], timezone.utc).isoformat()
        if external and external["checked_at"] else None, "conclusion_conflict": conflict,
        "smarty_checks": _receipt(external), "smarty_stale": bool(
            external and external["rule_version"] != smarty.VERSION),
    }


def list_reviews(store, user, query, *, all_results=False):
    """Apply the address page filters and ordering before paging or freezing a batch scope."""
    scope, params = case_scope(user, "c", "a")
    with store.db() as db:
        rows = db.execute(f"""SELECT c.*,a.username FROM cases c JOIN accounts a ON a.id=c.owner_id
                              WHERE ({scope}) AND c.deleted_at IS NULL
                              -- 日流水号兼容历史两位和第 1000 号，自定义编号仍按文本排序。
                              ORDER BY substr(c.case_no, 1, 8),
                                       CASE WHEN c.case_no NOT GLOB '*[^0-9]*' AND length(c.case_no) BETWEEN 10 AND 17
                                            THEN CAST(substr(c.case_no, 9) AS INTEGER) END,
                                       c.case_no""", params).fetchall()
        _, config_state = _config_state(db)
        items = [_item(store, db, row, config_state) for row in rows]
    statuses = set(query.get("status", "").split(",")) if query.get("status") else set(DEFAULT_STATES)
    if "all" in statuses:
        statuses = STATES
    filtered = []
    for item in items:
        if item["status"] not in statuses and item["file_relation"] not in statuses:
            continue
        if query.get("company") and query["company"].casefold() not in (item["company_name"] or "").casefold():
            continue
        if query.get("state") and query["state"].upper() != (item["company_state"] or "").upper():
            continue
        filtered.append(item)
    counts = {key: sum(item["status"] == key for item in items) for key in STATES}
    try:
        limit, offset = min(MAX_PAGE_SIZE, max(1, int(query.get("limit", 25)))), max(0, int(query.get("offset", 0)))
    except ValueError:
        raise ApiError(400, "分页参数无效") from None
    return {"items": filtered if all_results else filtered[offset:offset + limit], "total": len(filtered),
            "limit": limit, "offset": offset, "counts": counts}


def _address_source(fields, document_ids):
    for key in ("company.principal_address", "company.mailing_address", "company.address"):
        field = next((value for value in fields if value["key"] == key and value.get("value")), None)
        if not field:
            continue
        source = next((source for source in field.get("sources", [])
                       if source.get("document_id") in document_ids), None)
        if source:
            return {"value": field["value"], "field_key": key,
                    "confidence": source.get("confidence"), "page": source.get("page"),
                    "bbox": source.get("bbox"), "document_id": source["document_id"]}
    return None


def _address_box(refs):
    """只合并地址自身同页的行框，不把标签、其他页或文本行号作为图像坐标。"""
    page = refs[-1].page
    boxes = [ref.location for ref in refs if ref.page == page and isinstance(ref.location, tuple)
             and len(ref.location) == 4]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _align_address(db, evidence):
    """仅修正展示位置，命中同一原件内相同门牌、街道和邮编后才替换已有来源。"""
    if not evidence:
        return None
    row = db.execute("SELECT cached FROM documents WHERE id=?", (evidence["document_id"],)).fetchone()
    try:
        raw = json.loads(row["cached"]) if row and row["cached"] else {}
    except ValueError:
        return evidence
    rows = [demo.Region(text, page, tuple(loc) if isinstance(loc, list) else loc)
            for text, page, loc in raw.get("rows", []) if not evidence["page"] or page == evidence["page"]]
    target = sorting_attachments.address_hits([demo.Region(evidence["value"], 1, 1)])
    for key, refs in sorting_attachments.address_hits(rows).items():
        if key in target and key[2] and (box := _address_box(refs)):
            return {**evidence, "page": refs[0].page, "bbox": box}
    return evidence


def _fallback_address(db, document_ids):
    """旧档或字段未展示时，从已缓存行读取明确角色地址，仍保留行坐标。"""
    for document_id in document_ids:
        row = db.execute("SELECT cached FROM documents WHERE id=?", (document_id,)).fetchone()
        if not row or not row["cached"]:
            continue
        try:
            raw = json.loads(row["cached"])
        except ValueError:
            continue
        rows = [demo.Region(text, page, tuple(location) if isinstance(location, list) else location)
                for text, page, location in raw.get("rows", [])]
        for key, value, refs in case_core_fields.role_addresses(rows):
            ref = refs[-1]
            return {"value": value, "field_key": "company." + key, "confidence": 80,
                    "page": ref.page, "bbox": _address_box(refs),
                    "document_id": document_id}
        hits = sorting_attachments.address_hits(rows)
        for (house, road, postal, unit), refs in hits.items():
            if not postal:
                continue
            value = " ".join(item for item in (house, road, unit) if item)
            if len(refs) > 1:
                value += ", " + refs[-1].text
            ref = refs[0]
            return {"value": value, "field_key": "company.address", "confidence": 78,
                    "page": ref.page, "bbox": _address_box(refs),
                    "document_id": document_id}
    return None


def detail(store, number, user):
    with store.db() as db:
        row = store.require_case(db, number, user)
        result = store.detail_from(db, row)
    with store.db() as db:
        _, config_state = _config_state(db)
        summary = _item(store, db, row, config_state)
    by_kind = {kind: {doc["id"] for doc in result["documents"] if doc.get("doc_type") == kind}
               for kind in ("ein_notice", *FILING_KINDS)}
    fields = result["fields"]
    filing_ids = set().union(*(by_kind[kind] for kind in FILING_KINDS))
    ein = _address_source(fields, by_kind["ein_notice"])
    filing = _address_source(fields, filing_ids)
    with store.db() as db:
        ein = _align_address(db, ein) or _fallback_address(db, by_kind["ein_notice"])
        filing = _align_address(db, filing) or _fallback_address(db, sorted(filing_ids))
        external = db.execute("SELECT * FROM smarty_receipts WHERE case_no=? ORDER BY id DESC LIMIT 1",
                              (number,)).fetchone()
        config, config_state = _config_state(db)
    options = []
    for key in ("company.principal_address", "company.mailing_address"):
        field = next((item for item in fields if item["key"] == key and item.get("value")), None)
        if field:
            options.append({"field_key": key, "value": field["value"]})
            break
    missing = []
    if not by_kind["ein_notice"]:
        missing.append("缺少 EIN 税号信")
    elif not ein:
        missing.append("EIN 地址未定位")
    if not filing_ids:
        missing.append("缺少公司章程或登记材料")
    elif not filing:
        missing.append("登记材料主要办公地址未定位")
    return {"item": summary, "ein": ein, "filing": filing, "missing": missing,
            "address_options": options, "external": _receipt(external),
            "configured": config_state == "valid", "config_state": config_state,
            "mode": "mock" if config and config.mock else "api"}


def save(store, number, user, body):
    status = body.get("status")
    reason = str(body.get("reason") or "").strip()
    if status not in {"same", "different", "pending"}:
        raise ApiError(422, "请选择同址、不同址或待补")
    if len(reason) < 5 or len(reason) > 500:
        raise ApiError(422, "请填写 5–500 字中文原因")
    with store.db(write=True) as db:
        row = store.require_case(db, number, user)
        detail_data = store.detail_from(db, row)
        active = detail_data["case"]["materials"]["state"] == "processing"
        relations = [(doc.get("doc_type"), doc.get("address_relation")) for doc in detail_data["documents"]
                     if doc.get("doc_type") in ("ein_notice", *FILING_KINDS)]
        auto, _ = _auto(relations, active)
        latest = db.execute("SELECT id FROM smarty_receipts WHERE case_no=? ORDER BY id DESC LIMIT 1",
                            (number,)).fetchone()
        db.execute("""INSERT INTO address_reviews(case_no,auto_status,manual_status,reason,actor_id,auto_snapshot,
                      updated_at,external_receipt_id) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(case_no) DO UPDATE SET
                      auto_status=excluded.auto_status,manual_status=excluded.manual_status,reason=excluded.reason,
                      actor_id=excluded.actor_id,auto_snapshot=excluded.auto_snapshot,updated_at=excluded.updated_at,
                      external_receipt_id=excluded.external_receipt_id""",
                   (number, auto, status, reason, user["id"], auto, datetime.now(timezone.utc).timestamp(),
                    latest["id"] if latest else None))
    return detail(store, number, user)


def verify_external(store, number, user, body, *, transport=None, config=None):
    """用户主动外部核验；缓存成功回执，按单档和每日预算限制真实调用。"""
    force = bool(body.get("force"))
    requested = body.get("address_field") or ""
    cached_hit = False
    key = None
    with store.db(write=True) as db:
        row = store.require_case(db, number, user)
        result = store.detail_from(db, row)
        if result["case"]["materials"]["state"] == "processing":
            raise ApiError(409, "识别中，请稍后核验")
        fields = {field["key"]: field.get("value") for field in result["fields"]}
        if requested not in ("company.principal_address", "company.mailing_address"):
            requested = "company.principal_address" if fields.get("company.principal_address") else "company.mailing_address"
        address = fields.get(requested)
        address_info = smarty.address_components(address or "")
        if not smarty.complete(address_info):
            raise ApiError(422, "公司地址不完整，请先打开字段证据补全")
        try:
            cfg = config or _config(db)
        except ValueError:
            raise ApiError(422, "Smarty 配置无效，请管理员在设置中检查") from None
        if cfg is None:
            receipt = smarty.check(address, config=None)
            _save_check(db, number, requested, address_info, receipt)
            cached_hit = True
        else:
            key = sha256(json.dumps([address_info, cfg.endpoint, smarty.VERSION, cfg.mock],
                                    sort_keys=True).encode()).hexdigest()
            cached = db.execute("""SELECT * FROM smarty_receipts WHERE cache_key=? AND address_field=?
                                   AND rule_version=? AND status IN
                                   ('valid_commercial','valid_noncommercial','invalid','review')
                                   ORDER BY id DESC LIMIT 1""",
                                (key, requested, smarty.VERSION)).fetchone()
            if cached and not force:
                if cached["case_no"] != number:
                    db.execute("""INSERT INTO smarty_receipts(case_no,address_field,input_json,provider,
                                  provider_version,http_status,elapsed_ms,dpv,active,vacant,no_stat,record_type,cmra,
                                  rdi,footnotes,precision,delivery_line_1,last_line,check_json,status,cache_key,
                                  rule_version,checked_at,response_json,cache_hit,mode)
                                  SELECT ?,address_field,input_json,provider,provider_version,http_status,elapsed_ms,
                                  dpv,active,vacant,no_stat,record_type,cmra,rdi,footnotes,precision,delivery_line_1,
                                  last_line,check_json,status,cache_key,rule_version,checked_at,response_json,1,mode
                                  FROM smarty_receipts WHERE id=?""", (number, cached["id"]))
                else:
                    db.execute("UPDATE smarty_receipts SET cache_hit=1 WHERE id=?", (cached["id"],))
                cached_hit = True
            else:
                day = datetime.now(timezone.utc).date().isoformat()
                used = db.execute("SELECT calls FROM smarty_calls WHERE case_no=? AND day=?",
                                  (number, day)).fetchone()
                budget = db.execute("SELECT calls FROM smarty_budget WHERE day=?", (day,)).fetchone()
                if used and used["calls"] >= 2:
                    raise ApiError(429, "本档已达到 2 次外部核验上限，请使用缓存结果")
                if budget and budget["calls"] >= cfg.daily_budget:
                    raise ApiError(429, "已达到 Smarty 日调用预算，请明日或调整预算")
                db.execute("""INSERT INTO smarty_calls(case_no,day,calls) VALUES (?,?,1)
                              ON CONFLICT(case_no,day) DO UPDATE SET calls=calls+1""", (number, day))
                db.execute("""INSERT INTO smarty_budget(day,calls) VALUES (?,1)
                              ON CONFLICT(day) DO UPDATE SET calls=calls+1""", (day,))
    if cached_hit:
        return detail(store, number, user)
    assert key is not None
    receipt = smarty.check(address, config=cfg, transport=transport)
    with store.db(write=True) as db:
        _save_check(db, number, requested, {**address_info, "cache_key": key}, receipt)
    return detail(store, number, user)


def _save_check(db, number, field_key, address, receipt):
    public = smarty.redacted_receipt(receipt)
    candidate = receipt.get("candidate") or {}
    analysis = candidate.get("analysis") or {}
    metadata = candidate.get("metadata") or {}
    cache_key = address.get("cache_key") or sha256(json.dumps([
        {key: address.get(key) for key in ("street", "city", "state", "zipcode")}, field_key,
        receipt.get("version", smarty.VERSION)], sort_keys=True).encode()).hexdigest()
    db.execute("""INSERT INTO smarty_receipts(case_no,address_field,input_json,provider,provider_version,
                  http_status,elapsed_ms,dpv,active,vacant,no_stat,record_type,cmra,rdi,footnotes,precision,
                  delivery_line_1,last_line,check_json,status,cache_key,rule_version,checked_at,response_json,mode)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (number, field_key, json.dumps({key: address.get(key) for key in
                                               ("street", "city", "state", "zipcode", "cache_key")}),
                receipt.get("provider"), receipt.get("version"), receipt.get("http_status"), receipt.get("elapsed_ms"),
                analysis.get("dpv_match_code"), analysis.get("active"), analysis.get("dpv_vacant"),
                analysis.get("dpv_no_stat"), metadata.get("record_type"),
                analysis.get("dpv_cmra") or analysis.get("cmra"), metadata.get("rdi"),
                analysis.get("dpv_footnotes"), metadata.get("precision"),
                candidate.get("delivery_line_1"), candidate.get("last_line"), json.dumps(public["checks"]),
                receipt["status"], cache_key, receipt.get("version", smarty.VERSION),
                datetime.now(timezone.utc).timestamp(), receipt.get("response_json"), receipt.get("mode", "api")))


def settings(store, user):
    require_permission(user, "config.smarty")
    with store.db() as db:
        rows = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM smarty_settings")}
        cfg, config_state = _config_state(db)
    source = {key: "environment" if name in os.environ else "settings" if rows.get(key) else "default"
              for key, name in SETTING_ENV.items()}
    def row_number(name, fallback, convert):
        try:
            return convert(rows.get(name, fallback))
        except (TypeError, ValueError):
            return convert(fallback)
    return {
        "configured": cfg is not None, "config_state": config_state,
        "mode": "mock" if cfg and cfg.mock else "api",
        "auth_id": {"set": bool(cfg and cfg.auth_id), "masked": ("•" * max(0, len(cfg.auth_id) - 4) + cfg.auth_id[-4:])
                    if cfg and cfg.auth_id else "", "source": source["auth_id"]},
        "auth_token": {"set": bool(cfg and cfg.auth_token), "source": source["auth_token"]},
        "endpoint": cfg.endpoint if cfg else rows.get("endpoint", smarty.DEFAULT_ENDPOINT),
        "daily_budget": cfg.daily_budget if cfg else row_number("daily_budget", "200", int),
        "concurrency": cfg.concurrency if cfg else row_number("concurrency", "2", int),
        "interval": cfg.interval if cfg else row_number("interval", "0.5", float),
        "sources": source,
    }


def save_settings(store, user, body):
    require_permission(user, "config.smarty")
    allowed = {"auth_id", "auth_token", "endpoint", "daily_budget", "concurrency", "interval"}
    values = {key: str(body[key]).strip() for key in allowed if key in body}
    if not values:
        raise ApiError(422, "没有可保存的设置")
    with store.db(write=True) as db:
        for key, value in values.items():
            db.execute("""INSERT INTO smarty_settings(key,value) VALUES (?,?)
                          ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (key, value))
        try:
            _config(db)
        except ValueError as error:
            message = ("端点必须是 HTTPS" if str(error) == "invalid_smarty_endpoint"
                       else "Smarty 配置数值或密钥无效")
            raise ApiError(422, message) from None
    return settings(store, user)


def test_connection(store, user, *, transport=None):
    require_permission(user, "config.smarty")
    with store.db() as db:
        try:
            cfg = _config(db)
        except ValueError:
            return {"status": "invalid_config", "reason": "Smarty 配置无效"}
    if cfg is None:
        return {"status": "not_configured", "reason": "未配置 Auth ID / Token"}
    result = smarty.check("100 Market Street, San Francisco, CA 94105", config=cfg, transport=transport)
    return {**smarty.redacted_receipt(result), "reason": result.get("reason"), "elapsed_ms": result.get("elapsed_ms")}
