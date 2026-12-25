"""地址采集设置、站点许可和自适应冷却。

数据库保存安全配置；进程内只保存活动许可。自动暂停由调用方决定，手动任务始终
可领取。站点降到 1 路后仍保留最小执行能力，连续成功后逐级恢复。
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from threading import Condition
import json
import time

from backend.app import audit, storage_guard

DEFAULTS = {
    "auto_enabled": "0",
    "max_workers": "4",
    "smarty_limit": "2",
    "opencorporates_limit": "1",
    "maps_limit": "2",
    "auto_daily_limit": "0",
    "pause_on_storage": "1",
    "site_state": "{}",
    "auto_day": "",
    "auto_day_count": "0",
}
RANGES = {
    "max_workers": (1, 8),
    "smarty_limit": (1, 4),
    "opencorporates_limit": (1, 4),
    "maps_limit": (1, 4),
    "auto_daily_limit": (0, 10000),
}
SITE_FOR_KIND = {
    "smarty_evidence": "smarty",
    "opencorporates_company": "opencorporates",
    "opencorporates_officer": "opencorporates",
    "street_view": "maps",
}
SITE_LIMIT_KEY = {
    "smarty": "smarty_limit",
    "opencorporates": "opencorporates_limit",
    "maps": "maps_limit",
}
BASE_INTERVAL = {"smarty": 0.2, "opencorporates": 1.5, "maps": 1.0}
MAX_INTERVAL = {"smarty": 5.0, "opencorporates": 20.0, "maps": 10.0}
_CONDITION = Condition()
_ACTIVE = {"smarty": 0, "opencorporates": 0, "maps": 0}


def ensure_defaults(db):
    for key, value in DEFAULTS.items():
        db.execute("""INSERT OR IGNORE INTO address_evidence_settings(key,value,updated_at)
                      VALUES (?,?,?)""", (key, value, time.time()))


def _rows(store):
    with store.db() as db:
        return {row["key"]: row["value"] for row in db.execute(
            "SELECT key,value FROM address_evidence_settings")}


def _integer(raw, default, bounds):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    return max(bounds[0], min(bounds[1], value))


def settings(store):
    values = _rows(store)
    data = {
        "auto_enabled": values.get("auto_enabled", "0") == "1",
        "max_workers": _integer(values.get("max_workers"), 4, RANGES["max_workers"]),
        "smarty_limit": _integer(values.get("smarty_limit"), 2, RANGES["smarty_limit"]),
        "opencorporates_limit": _integer(
            values.get("opencorporates_limit"), 1, RANGES["opencorporates_limit"]),
        "maps_limit": _integer(values.get("maps_limit"), 2, RANGES["maps_limit"]),
        "auto_daily_limit": _integer(
            values.get("auto_daily_limit"), 0, RANGES["auto_daily_limit"]),
        "pause_on_storage": values.get("pause_on_storage", "1") == "1",
    }
    try:
        state = json.loads(values.get("site_state") or "{}")
    except ValueError:
        state = {}
    data["sites"] = site_snapshot(data, state)
    data["auto_day"] = values.get("auto_day", "")
    data["auto_day_count"] = _integer(values.get("auto_day_count"), 0, (0, 1000000))
    return data


def validate(values):
    result = {}
    for key, bounds in RANGES.items():
        if key not in values:
            continue
        try:
            number = int(values[key])
        except (TypeError, ValueError):
            raise _error(422, f"{key} 必须是整数") from None
        if not bounds[0] <= number <= bounds[1]:
            raise _error(422, f"{key} 范围是 {bounds[0]}-{bounds[1]}")
        result[key] = str(number)
    for key in ("auto_enabled", "pause_on_storage"):
        if key in values:
            result[key] = "1" if bool(values[key]) else "0"
    if "max_workers" in result:
        total = int(result["max_workers"])
        for limit in ("smarty_limit", "opencorporates_limit", "maps_limit"):
            if limit in result and int(result[limit]) > total:
                raise _error(422, f"{limit} 不能超过总并发")
    return result


def save(store, actor, values, ip=""):
    updates = validate(values)
    if not updates:
        raise _error(422, "没有可保存的设置")
    before = settings(store)
    merged = {**before, **{key: int(value) for key, value in updates.items()
                            if key in RANGES}}
    for limit in ("smarty_limit", "opencorporates_limit", "maps_limit"):
        if merged[limit] > merged["max_workers"]:
            raise _error(422, f"{limit} 不能超过总并发")
    with store.db(write=True) as db:
        for key, value in updates.items():
            db.execute("""INSERT INTO address_evidence_settings(key,value,updated_by,updated_at)
                          VALUES (?,?,?,?) ON CONFLICT(key) DO UPDATE SET
                          value=excluded.value,updated_by=excluded.updated_by,updated_at=excluded.updated_at""",
                       (key, value, actor["id"], time.time()))
        after = settings_with_db(db)
        audit.record(db, actor, "address.auto_settings", resource="address_evidence_settings",
                     before=before, after=after, ip=ip)
    with _CONDITION:
        _CONDITION.notify_all()
    return settings(store)


def settings_with_db(db):
    values = {row["key"]: row["value"] for row in db.execute(
        "SELECT key,value FROM address_evidence_settings")}
    return {
        "auto_enabled": values.get("auto_enabled", "0") == "1",
        "max_workers": _integer(values.get("max_workers"), 4, RANGES["max_workers"]),
        "smarty_limit": _integer(values.get("smarty_limit"), 2, RANGES["smarty_limit"]),
        "opencorporates_limit": _integer(
            values.get("opencorporates_limit"), 1, RANGES["opencorporates_limit"]),
        "maps_limit": _integer(values.get("maps_limit"), 2, RANGES["maps_limit"]),
        "auto_daily_limit": _integer(
            values.get("auto_daily_limit"), 0, RANGES["auto_daily_limit"]),
        "pause_on_storage": values.get("pause_on_storage", "1") == "1",
    }


def set_auto(store, actor, enabled, ip=""):
    before = settings(store)
    with store.db(write=True) as db:
        db.execute("""INSERT INTO address_evidence_settings(key,value,updated_by,updated_at)
                      VALUES ('auto_enabled',?,?,?) ON CONFLICT(key) DO UPDATE SET
                      value=excluded.value,updated_by=excluded.updated_by,updated_at=excluded.updated_at""",
                   ("1" if enabled else "0", actor["id"], time.time()))
        after = settings_with_db(db)
        audit.record(db, actor, "address.auto", resource="address_evidence_settings",
                     before={"auto_enabled": before["auto_enabled"]},
                     after={"auto_enabled": after["auto_enabled"]}, ip=ip)
    with _CONDITION:
        _CONDITION.notify_all()
    return settings(store)


def _error(status, detail):
    from backend.app.storage.local_case_store import ApiError
    return ApiError(status, detail)


def _load_state(store):
    raw = _rows(store).get("site_state") or "{}"
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def _persist_state(store, state):
    with store.db(write=True) as db:
        db.execute("""INSERT INTO address_evidence_settings(key,value,updated_at)
                      VALUES ('site_state',?,?) ON CONFLICT(key) DO UPDATE SET
                      value=excluded.value,updated_at=excluded.updated_at""",
                   (json.dumps(state, ensure_ascii=False), time.time()))


def _site_defaults(settings_data, site):
    return {
        "configured_limit": settings_data[SITE_LIMIT_KEY[site]],
        "current_limit": settings_data[SITE_LIMIT_KEY[site]],
        "interval": BASE_INTERVAL[site],
        "success_streak": 0,
        "failures": 0,
        "cooldown_until": 0,
        "reason": "",
    }


def site_snapshot(settings_data, state):
    now = time.time()
    result = {}
    for site in _ACTIVE:
        item = {**_site_defaults(settings_data, site), **state.get(site, {})}
        configured = settings_data[SITE_LIMIT_KEY[site]]
        item["configured_limit"] = configured
        item["current_limit"] = max(1, min(configured, int(item.get("current_limit", configured))))
        item["active"] = int(item.get("active", _ACTIVE[site]))
        item["cooldown_remaining"] = max(0, round(float(item.get("cooldown_until", 0)) - now, 1))
        result[site] = item
    return result


def runtime_snapshot(store):
    data = settings(store)
    with store.db() as db:
        active_workers = db.execute(
            "SELECT COUNT(*) FROM address_evidence_items WHERE status='running'").fetchone()[0]
    return {"sites": data["sites"], "active_workers": active_workers,
            "max_workers": data["max_workers"]}


def reset_active(store):
    state = _load_state(store)
    for site in _ACTIVE:
        state.setdefault(site, {})["active"] = 0
    _persist_state(store, state)


def takeover_domain():
    from backend.app.services.browser_session import SESSION
    return SESSION.last_domain if SESSION.takeover.is_set() else None


class SiteOccupied(RuntimeError):
    """同站点正在由另一任务接管，独立 Worker 应归还未开始的任务。"""


@contextmanager
def site_permit(store, kind, *, defer_takeover=False):
    site = SITE_FOR_KIND.get(kind)
    if not site:
        yield
        return
    while True:
        data = settings(store)
        state = _load_state(store)
        item = {**_site_defaults(data, site), **state.get(site, {})}
        domain = takeover_domain()
        mapped_domain = "google_maps" if site == "maps" else site
        if defer_takeover and domain == mapped_domain:
            raise SiteOccupied
        with _CONDITION:
            now = time.time()
            cooldown = float(item.get("cooldown_until", 0))
            limit = max(1, min(data[SITE_LIMIT_KEY[site]], int(item.get(
                "current_limit", data[SITE_LIMIT_KEY[site]]))))
            if domain != mapped_domain and cooldown <= now and _ACTIVE[site] < limit:
                _ACTIVE[site] += 1
                item["active"] = _ACTIVE[site]
                state[site] = item
                break
            timeout = 0.5 if domain == mapped_domain else max(0.05, min(1, cooldown - now or 0.2))
            _CONDITION.wait(timeout)
    try:
        _persist_state(store, state)
        yield
    finally:
        with _CONDITION:
            _ACTIVE[site] -= 1
            _CONDITION.notify_all()
        released = _load_state(store)
        released_item = released.get(site, item)
        released_item["active"] = max(0, int(released_item.get("active", 1)) - 1)
        released[site] = released_item
        _persist_state(store, released)


def success(store, kind):
    site = SITE_FOR_KIND.get(kind)
    if not site:
        return
    data = settings(store)
    state = _load_state(store)
    item = {**_site_defaults(data, site), **state.get(site, {})}
    item["success_streak"] = int(item.get("success_streak", 0)) + 1
    if item["success_streak"] >= 5:
        item["success_streak"] = 0
        item["current_limit"] = min(data[SITE_LIMIT_KEY[site]], int(item["current_limit"]) + 1)
        item["interval"] = max(BASE_INTERVAL[site], float(item["interval"]) / 2)
    state[site] = item
    _persist_state(store, state)


def failure(store, kind, reason):
    site = SITE_FOR_KIND.get(kind)
    if not site:
        return
    data = settings(store)
    state = _load_state(store)
    item = {**_site_defaults(data, site), **state.get(site, {})}
    item["success_streak"] = 0
    item["failures"] = int(item.get("failures", 0)) + 1
    item["current_limit"] = max(1, int(item["current_limit"]) // 2)
    item["interval"] = min(MAX_INTERVAL[site], max(BASE_INTERVAL[site], float(item["interval"]) * 2))
    cooldown = min(300, 15 * 2 ** max(0, int(item["failures"]) - 1))
    item["cooldown_until"] = time.time() + cooldown
    item["reason"] = str(reason or "站点挑战")[:200]
    state[site] = item
    _persist_state(store, state)
    with _CONDITION:
        _CONDITION.notify_all()


def auto_pause_reason(store):
    data = settings(store)
    if data["pause_on_storage"]:
        limit = storage_guard.limit_bytes()
        if limit and storage_guard.usage_bytes_stale(store.root) >= limit:
            return "存储空间不足"
    if data["auto_daily_limit"]:
        today = datetime.now().astimezone().date().isoformat()
        values = _rows(store)
        if values.get("auto_day") == today and int(values.get("auto_day_count", "0")) >= data["auto_daily_limit"]:
            return "自动采集已达每日预算"
    return None


def count_auto(store):
    with store.db(write=True) as db:
        count_auto_db(db)


def count_auto_db(db):
    today = datetime.now().astimezone().date().isoformat()
    row = db.execute("SELECT value FROM address_evidence_settings WHERE key='auto_day'").fetchone()
    value = 0 if not row or row["value"] != today else int(
        db.execute("SELECT value FROM address_evidence_settings WHERE key='auto_day_count'").fetchone()["value"])
    db.execute("""INSERT INTO address_evidence_settings(key,value,updated_at) VALUES ('auto_day',?,?)
                  ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
               (today, time.time()))
    db.execute("""INSERT INTO address_evidence_settings(key,value,updated_at) VALUES ('auto_day_count',?,?)
                  ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
               (str(value + 1), time.time()))
