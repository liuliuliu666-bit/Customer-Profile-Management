"""分拣浏览器导出。准备和校验原件，只有收到写入成功回执才更新批次。

外层目录为导出当天北京时间、两位当日序号（按当天已完成的导出数从 01 递增）
加 EIN 税号信上的完整公司法定名；本机写入与 ZIP 使用同一结构，附件都在公司目录根层。
"""
import json
from pathlib import PurePosixPath
from tempfile import TemporaryFile
import time
import uuid
from zipfile import ZIP_STORED, ZipFile

from backend.app.storage.local_case_store import ApiError, Store, iso_now


class SortingDelivery:
    def __init__(self, store):
        self.store = store
        self.tickets = {}

    def start(self, batch_id, user, body):
        with self.store.lock:
            now = time.monotonic()
            self.tickets = {key: value for key, value in self.tickets.items() if value["expiry"] > now}
            record = self.store.read(batch_id, user)
            group_id = body.get("group")
            # plan 负责校验版本、EIN 主体名称、日期阻塞和材料摘要。
            plan = self.store.plan(record, body, browser_delivery=True)
            group = record["groups"][group_id]
            token = uuid.uuid4().hex
            entries = []
            for item in plan["included"]:
                doc = self.store.document(record, item["id"])
                entries.append({**item, "kind": doc["kind"], "original_name": PurePosixPath(doc["path"]).name})
            manifest = {
                "folder": plan["folder"], "exported_on": plan["exported_on"],
                "company": plan["company"], "scope": "sorting_export",
                "ein_evidence": group.get("ein_evidence", []),
                "approval": {"version": plan["version"], "group": group_id, "basis": group["basis"],
                             "revision": plan["revision"], "by": user["username"], "at": iso_now()},
                "pending": self.store.manifest_disposition(plan["pending"]),
                "excluded": self.store.manifest_disposition(plan["excluded"]),
                "proofs": plan["proofs"], "documents": entries,
            }
            ticket = {"batch": batch_id, "owner": user["id"], "group": group_id,
                      "folder": plan["folder"], "manifest": manifest, "expiry": now + 1800}
            self.verify(record, ticket)
            self.tickets[token] = ticket
            return {key: ticket[key] for key in ("folder", "manifest")} | {"token": token}

    def checked(self, batch_id, user, token):
        record = self.store.read(batch_id, user)
        ticket = self.tickets.get(token) if isinstance(token, str) else None
        if not ticket or ticket["batch"] != batch_id or ticket["owner"] != user["id"] or ticket["expiry"] < time.monotonic():
            raise ApiError(404, "本次导出凭据已过期，请重新导出")
        self.store.check_version(record, ticket["manifest"]["approval"])
        return record, ticket

    def original(self, record, item):
        doc = self.store.document(record, item["id"])
        path = self.store.source(record["id"], doc)
        try:
            if not Store.matches_original(path, item["sha256"]):
                raise ValueError("source_changed")
            return path
        except (OSError, ValueError):
            raise ApiError(409, "有原件或支持证据已变化，请重新核对") from None

    def verify(self, record, ticket):
        manifest = ticket["manifest"]
        for document in manifest["documents"] + manifest["proofs"]:
            self.original(record, document)

    def file(self, batch_id, user, token, doc_id):
        record, ticket = self.checked(batch_id, user, token)
        item = next((item for item in ticket["manifest"]["documents"] if item["id"] == doc_id), None)
        if not item:
            raise ApiError(404, "文件不在本次导出清单内")
        return self.original(record, item)

    def zip(self, batch_id, user, token, handler):
        record, ticket = self.checked(batch_id, user, token)
        folder = ticket["folder"]
        self.verify(record, ticket)
        with TemporaryFile(dir=self.store.root) as payload:
            with ZipFile(payload, "w", compression=ZIP_STORED) as archive:
                for item in ticket["manifest"]["documents"]:
                    data = self.original(record, item).read_bytes()
                    from hashlib import sha256
                    if sha256(data).hexdigest() != item["sha256"]:
                        raise ApiError(409, "构建 ZIP 时原件已变化")
                    archive.writestr(f"{folder}/{item['file']}", data)
                archive.writestr(f"{folder}/manifest.json", json.dumps(ticket["manifest"], ensure_ascii=False, indent=2))
            handler.headers_for(200, "application/zip", payload.tell())
            payload.seek(0)
            from shutil import copyfileobj
            copyfileobj(payload, handler.wfile)

    def cancel(self, batch_id, user, body):
        token = body.get("token")
        with self.store.lock:
            ticket = self.tickets.get(token) if isinstance(token, str) else None
            if ticket and ticket["batch"] == batch_id and ticket["owner"] == user["id"]:
                self.tickets.pop(token)

    def complete(self, batch_id, user, body):
        token = body.get("token")
        if not isinstance(token, str) or body.get("saved") is not True:
            raise ApiError(400, "本机保存尚未完成")
        with self.store.lock:
            record = self.store.read(batch_id, user)
            if any(recorded.get("delivery_token") == token for recorded in record["exports"].values()):
                return self.store.public(record)
            record, ticket = self.checked(batch_id, user, token)
            self.verify(record, ticket)
            manifest = ticket["manifest"]
            record["exports"][ticket["group"]] = {
                "members": [item["id"] for item in manifest["documents"]], "manifest": manifest, "delivery_token": token,
                "receipt": {"folder": ticket["folder"], "path": ticket["folder"],
                            "count": len(manifest["documents"]), "exported_on": manifest["exported_on"],
                            "revision": manifest["approval"]["revision"]},
            }
            record["version"] += 1
            self.store.save(record)
            self.tickets.pop(token)
            return self.store.public(record)
