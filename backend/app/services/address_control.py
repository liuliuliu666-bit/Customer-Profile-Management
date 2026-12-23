"""Freeze address-list scopes and atomically confirm them through the address API.

The initiating account owns both the preview and retry receipt. One write transaction
serializes task creation with all other queue writers.
"""
import json
import secrets
import sqlite3
import time

from backend.app import audit
from backend.app.services import address_evidence as evidence, address_scheduler
from backend.app.storage import address_reviews
from backend.app.storage.local_case_store import ApiError


def _check(store, user, number, *, db=None):
    try:
        return evidence.preflight(store, user, number, db=db)
    except ApiError as error:
        if error.status in (403, 404):
            return {"case_no": number, "eligible": False, "code": "permission_denied",
                    "message": "档案已不可访问", "valid_kinds": []}
        raise


def preview(store, user, body):
    scope = body.get("scope")
    filters = body.get("filters", {})
    selected = body.get("case_nos", [])
    if not isinstance(scope, str) or scope not in evidence.CONTROL_SCOPES:
        raise ApiError(422, "批次范围无效")
    if not isinstance(filters, dict) or not all(isinstance(value, str) for value in filters.values()):
        raise ApiError(422, "列表筛选条件无效")
    if not isinstance(selected, list) or not all(isinstance(value, str) for value in selected):
        raise ApiError(422, "选中档案无效")
    query = {key: filters[key] for key in ("company", "state", "status") if key in filters}
    # 旧客户端未传页大小时仍按原来的 20 条冻结采集范围。
    page_size = body.get("page_size", 20)
    if type(page_size) is not int or not 1 <= page_size <= address_reviews.MAX_PAGE_SIZE:
        raise ApiError(422, "每页档案数无效")
    if scope == "current_page":
        offset = body.get("offset", 0)
        if type(offset) is not int or offset < 0:
            raise ApiError(422, "列表页码无效")
        query.update(limit=page_size, offset=offset)
    listed = address_reviews.list_reviews(store, user, query,
                                          all_results=scope != "current_page")
    # 前五页共用一次过滤和排序，避免被单页上限截断。
    if scope == "first_five_pages":
        listed["items"] = listed["items"][:5 * page_size]
    selection = set(selected)
    entries = [_check(store, user, item["case_no"]) for item in listed["items"]
               if scope != "selected" or item["case_no"] in selection]
    cases = sum(entry["eligible"] for entry in entries)
    token = "control-" + secrets.token_hex(16)
    # Retain only the ordered scope and exclusions in the stored preview.
    frozen = [{key: item.get(key) for key in ("case_no", "eligible", "code", "message", "active_batch_id")}
              for item in entries]
    with store.db(write=True) as db:
        db.execute("DELETE FROM address_evidence_control_previews WHERE expires_at < ?", (time.time(),))
        db.execute("""INSERT INTO address_evidence_control_previews
                      (token,owner_id,scope,preview_json,expires_at) VALUES (?,?,?,?,?)""",
                   (token, user["id"], scope, json.dumps(frozen), time.time() + 1800))
    return {"token": token, "entries": entries, "total": len(entries), "cases": cases,
            "unsupported": len(entries) - cases, "artifacts": cases * len(evidence.KINDS),
            "concurrency": address_scheduler.settings(store)["max_workers"],
            "batch_sizes": [min(evidence.MAX_CASES, cases - offset)
                            for offset in range(0, cases, evidence.MAX_CASES)]}


def confirm(store, user, token):
    if not isinstance(token, str) or not token:
        raise ApiError(422, "请先预览采集范围")
    with store.db(write=True) as db:
        saved = db.execute("""SELECT * FROM address_evidence_control_previews
                              WHERE token=? AND owner_id=? AND expires_at>=?""",
                           (token, user["id"], time.time())).fetchone()
        if not saved:
            raise ApiError(404, "预览已过期或不可访问，请重新预览")
        if saved["result_json"]:
            return json.loads(saved["result_json"])
        results = []
        ready = []
        for item in json.loads(saved["preview_json"]):
            number = item["case_no"]
            checked = _check(store, user, number, db=db)
            if not item["eligible"] and checked["eligible"]:
                checked = item
            result = {"case_no": number, "status": "skipped", "code": checked["code"],
                      "reason": checked["message"], "batch_id": checked.get("active_batch_id")}
            if checked["eligible"]:
                ready.append(result)
            results.append(result)
        worker_limit = address_scheduler.settings_with_db(db)["max_workers"]
        batches = []
        for offset in range(0, len(ready), evidence.MAX_CASES):
            chunk = ready[offset:offset + evidence.MAX_CASES]
            db.execute("SAVEPOINT control_batch")
            try:
                batch_id = evidence.insert_batch(db, user, [item["case_no"] for item in chunk],
                                                 evidence.KINDS, "control", worker_limit, token, saved["scope"])
            except sqlite3.IntegrityError:
                db.execute("ROLLBACK TO control_batch")
                for item in chunk:
                    item.update(status="failed", code="queue_write_failed", reason="批次写入失败，请重新预览")
            else:
                batches.append(batch_id)
                for item in chunk:
                    item.update(status="started", code="queued", reason="已进入采集队列", batch_id=batch_id)
            finally:
                db.execute("RELEASE control_batch")
        receipt = {"launch_group": token, "batch_ids": batches, "results": results}
        db.execute("UPDATE address_evidence_control_previews SET result_json=? WHERE token=?",
                   (json.dumps(receipt), token))
        audit.record(db, user, "address.control_start", resource=f"address-control:{token}",
                     after={"batch_ids": batches, "cases": len(results)}, ip=user.get("ip", ""))
    for batch_id in batches:
        evidence._wake(store, user, batch_id)
    return receipt
