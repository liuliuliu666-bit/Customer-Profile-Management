"""Pure Admin 分拣接口。复用隔离服务的 Cookie、同源写入校验和批次归属。"""
from base64 import b64encode
from pathlib import Path
import re

from backend.app.permissions import require_permission
from backend.app.storage.local_case_store import ApiError, MAX_FILE, Store
from backend.app.workbench import original

PATH = re.compile(r"/api/sorting/([a-f0-9]{32})(?:/(start|rescan|review|preview|export|reconciliation|files/D[0-9]{4}|"
                  r"evidence/D[0-9]{4}|manifests/C[0-9]+|delivery(?:/(?:complete|cancel|zip|D[0-9]{4}))?))?")


def dispatch(handler, store, path, query, user, preview_page):
    method = handler.command
    if path == "/api/sorting":
        if method == "GET":
            return handler.json({"items": store.list(user)})
        if method == "POST":
            require_permission(user, "case.create")
            body = handler.read_json(2 * 1024**2)
            return handler.json({"batch": store.create(body.get("files"), user)}, 201)
    match = PATH.fullmatch(path)
    if not match:
        raise ApiError(404, "分拣入口不存在")
    batch_id, action = match.groups()
    record = store.read(batch_id, user)
    if method == "GET":
        if not action:
            return handler.json({"batch": store.public(record)})
        if action == "reconciliation":
            return handler.json(store.reconciliation(record))
        if action.startswith("evidence/"):
            return handler.json(evidence(store, record, action.split("/")[1], query, preview_page))
        if action.startswith("manifests/"):
            exported = record["exports"].get(action.split("/")[1], {})
            if exported.get("manifest"):
                return handler.json(exported["manifest"])
            receipt = exported.get("receipt")
            if receipt:
                folder = receipt.get("folder") or receipt.get("number")
                manifest = store.root / "exports" / batch_id / folder / "manifest.json"
                if manifest.is_file() and manifest.resolve().is_relative_to(store.root):
                    return handler.bytes(manifest.read_bytes(), "application/json; charset=utf-8")
        if action == "delivery/zip":
            return store.delivery.zip(batch_id, user, query.get("token"), handler)
        if action.startswith("delivery/D"):
            from shutil import copyfileobj
            path = store.delivery.file(batch_id, user, query.get("token"), action.split("/")[1])
            with path.open("rb") as source:
                handler.headers_for(200, "application/octet-stream", path.stat().st_size)
                return copyfileobj(source, handler.wfile)
    elif method == "PUT" and action and action.startswith("files/"):
        require_permission(user, "case.create")
        doc = store.document(record, action.split("/")[1])
        if doc["state"] not in ("waiting", "stored") or record["status"] != "uploading":
            raise ApiError(409, "当前材料不能上传")
        store.accept(batch_id, doc["id"], user, handler.body(min(doc["size"], MAX_FILE)))
        return handler.json({"ok": True})
    elif method == "POST":
        if action == "start":
            require_permission(user, "address.review")
            return handler.json({"batch": store.start(batch_id, user)}, 202)
        if action == "rescan":
            require_permission(user, "address.review")
            return handler.json({"batch": store.rescan(batch_id, user, handler.read_json().get("mode"))}, 202)
        if action == "review":
            require_permission(user, "address.review")
            return handler.json({"batch": store.review(batch_id, user, handler.read_json())})
        if action == "preview":
            require_permission(user, "case.package")
            return handler.json({"plan": store.plan(record, handler.read_json())})
        if action == "export":
            require_permission(user, "case.package")
            return handler.json({"batch": store.export(batch_id, user, handler.read_json())})
        if action == "delivery":
            require_permission(user, "case.package")
            return handler.json(store.delivery.start(batch_id, user, handler.read_json()))
        if action == "delivery/cancel":
            require_permission(user, "case.package")
            store.delivery.cancel(batch_id, user, handler.read_json())
            return handler.json({"ok": True})
        if action == "delivery/complete":
            require_permission(user, "case.package")
            return handler.json({"batch": store.delivery.complete(batch_id, user, handler.read_json())})
    raise ApiError(404, "分拣操作不存在")


def evidence(store, record, doc_id, query, preview_page):
    doc = store.document(record, doc_id)
    if doc.get("pages") is None:
        raise ApiError(404, "该材料没有可预览的识别页")
    try:
        page = int(query.get("page", "1"))
        path = store.source(record["id"], doc)
        if not 1 <= page <= doc["pages"] or not Store.matches_original(path, doc["sha256"]):
            raise ValueError("invalid_evidence")
        if path.suffix == ".txt":
            result = original(path, page)
            line = int(query.get("line", "1"))
            result["lines"] = [row for row in result["lines"] if abs(row[0] - line) <= 25]
            # 目标证据可能超过旧独立工作台默认的首 1000 行。
            if not result["lines"] and doc["last_line"] >= line:
                from backend.app.services import demo
                result["lines"] = [[row.location, row.text] for row in demo.read_regions(path, None)
                                   if abs(row.location - line) <= 25]
            return result
        return {"page": page, "pages": doc["pages"], "image": b64encode(preview_page(path, page)).decode("ascii")}
    except (ValueError, RuntimeError, OSError):
        raise ApiError(404, "无法读取当前证据页，或原件内容已变化") from None
