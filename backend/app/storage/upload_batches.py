"""真实批量入档的批次存储：目录分片、单文件容器预览与逐案终结。

批次、公司组和文件状态存单档 Store 同库的 SQLite 表，分片与合并文件落
在 Store 根目录的 upload-batches/ 下。ZIP/Office/PDF 容器先展开到隔离 staging，
用户确认后转换成同一套上传组/文件并在原有 finalize 中建档；不另建识别链路。
终结时把一家公司已合并的材料交给 Store.store_upload 建档并排队单档识别
（复用既有 Worker、字段提取和证据定位）。终结回执、档案和任务同事务提交，
提交后才清理临时数据。过期、取消和写入共用同一把锁，重启只清理已提交或
已作废的数据。
"""
from functools import wraps
from hashlib import sha256
from math import ceil
from pathlib import Path, PurePosixPath
from threading import RLock
import contextlib
import json
import os
import re
from collections import Counter
import shutil
import time
import uuid
from datetime import datetime, timezone

from backend.app import storage_guard
from backend.app.permissions import batch_scope
from backend.app.services import company_sheet, local_recognition as recognition
from backend.app.services import sheet_image_classifier, sorting_attachments
from backend.app.storage import case_batches, container_archive, local_case_store, mixed_import
from backend.app.storage.local_case_store import ApiError, MAX_FILES, MAX_TOTAL, iso_now, upload_file_limit

CHUNK_SIZE = 8 * 1024**2          # 分片大小由服务端定义，前端按回执自适应。
MAX_BATCH_CASES = 500             # 与 frontend/src/bond/batch-limits.json 一致。
MAX_BATCH_FILES = 20000
BATCH_TTL = 72 * 3600
CONTAINER_TTL = 72 * 3600
CONTAINER_ACTIVE = ("uploading", "uploaded", "parsed")
MIXED_TTL = 72 * 3600
MIXED_ACTIVE = ("uploading", "uploaded", "parsed")
ACTIVE_BATCH = ("uploading",)
READY = ("uploaded", "finalized", "problem", "skipped", "missing")
ISSUE = ("problem", "skipped", "missing")
MAX_SHEET_BYTES = 512 * 1024**2   # 「公司地址表」单文件上限。
SHEET_IMAGE_LABELS = company_sheet.LABELS


def token():
    return uuid.uuid4().hex


def chunk_count(size):
    return max(1, ceil(size / CHUNK_SIZE))


def serialized(method):
    """同一存储中的过期、取消与写入互斥；状态复核在同一把锁内。"""
    @wraps(method)
    def run(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return run


def atomic_bytes(path, data):
    staging = path.with_suffix(".part")
    staging.write_bytes(data)
    staging.replace(path)


def file_sha256(path):
    """流式计算大文件摘要，避免把外层 ZIP 整体读入内存。"""
    digest = sha256()
    with Path(path).open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


class UploadBatchStore:
    def __init__(self, store):
        self.cases = store
        self.root = store.root / "upload-batches"
        self.root.mkdir(exist_ok=True)
        if self.root.resolve().parent != store.root or self.root.is_symlink():
            raise ValueError("invalid_upload_directory")
        self.lock = RLock()
        with self.cases.db(write=True) as db:
            db.executescript("""CREATE TABLE IF NOT EXISTS upload_batches (
                token TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES accounts(id),
                case_type TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'folder', source_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, expires_at REAL NOT NULL,
                archive_batch_id INTEGER REFERENCES case_batches(id));
                CREATE TABLE IF NOT EXISTS upload_groups (
                token TEXT PRIMARY KEY,
                batch_token TEXT NOT NULL REFERENCES upload_batches(token) ON DELETE CASCADE,
                folder_key TEXT NOT NULL, folder_name TEXT NOT NULL,
                case_no TEXT, status TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS upload_files (
                token TEXT PRIMARY KEY,
                group_token TEXT NOT NULL REFERENCES upload_groups(token) ON DELETE CASCADE,
                original_name TEXT NOT NULL, relative_path TEXT NOT NULL,
                origin_path TEXT NOT NULL DEFAULT '',
                size INTEGER NOT NULL, status TEXT NOT NULL, error TEXT, sha256 TEXT,
                uploaded_bytes INTEGER NOT NULL DEFAULT 0, uploaded_chunks INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS upload_groups_batch ON upload_groups(batch_token);
                CREATE INDEX IF NOT EXISTS upload_files_group ON upload_files(group_token);
                CREATE TABLE IF NOT EXISTS upload_sheets (
                token TEXT PRIMARY KEY,
                batch_token TEXT NOT NULL REFERENCES upload_batches(token) ON DELETE CASCADE,
                original_name TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL,
                error TEXT, sha256 TEXT,
                uploaded_bytes INTEGER NOT NULL DEFAULT 0, uploaded_chunks INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS upload_containers (
                token TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES accounts(id),
                case_type TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                batch_name TEXT NOT NULL DEFAULT '', archive_name TEXT NOT NULL DEFAULT '',
                pdf_mode TEXT NOT NULL DEFAULT 'auto',
                original_name TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL,
                error TEXT, sha256 TEXT,
                uploaded_bytes INTEGER NOT NULL DEFAULT 0, uploaded_chunks INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, expires_at REAL NOT NULL,
                batch_token TEXT, preview_json TEXT, imported_at TEXT);
                CREATE INDEX IF NOT EXISTS upload_containers_owner
                ON upload_containers(owner_id, created_at);
                CREATE TABLE IF NOT EXISTS upload_mixed_sessions (
                token TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES accounts(id),
                case_type TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                batch_name TEXT NOT NULL DEFAULT '', archive_name TEXT NOT NULL DEFAULT '',
                root_name TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, error TEXT,
                preview_json TEXT NOT NULL DEFAULT '', batch_token TEXT,
                created_at TEXT NOT NULL, expires_at REAL NOT NULL, imported_at TEXT);
                CREATE INDEX IF NOT EXISTS upload_mixed_sessions_owner
                ON upload_mixed_sessions(owner_id, created_at);
                CREATE TABLE IF NOT EXISTS upload_mixed_entries (
                token TEXT PRIMARY KEY,
                session_token TEXT NOT NULL REFERENCES upload_mixed_sessions(token) ON DELETE CASCADE,
                relative_path TEXT NOT NULL, original_name TEXT NOT NULL, size INTEGER NOT NULL,
                status TEXT NOT NULL, error TEXT, sha256 TEXT,
                uploaded_bytes INTEGER NOT NULL DEFAULT 0, uploaded_chunks INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS upload_mixed_entries_session
                ON upload_mixed_entries(session_token);""")
        with self.cases.db(write=True) as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(upload_batches)")}
            if "number_base" not in columns:
                db.execute("ALTER TABLE upload_batches ADD COLUMN number_base INTEGER NOT NULL DEFAULT 0")
            if "archive_batch_id" not in columns:
                db.execute("ALTER TABLE upload_batches ADD COLUMN archive_batch_id INTEGER REFERENCES case_batches(id)")
            if "source" not in columns:
                db.execute("ALTER TABLE upload_batches ADD COLUMN source TEXT NOT NULL DEFAULT 'folder'")
            if "source_name" not in columns:
                db.execute("ALTER TABLE upload_batches ADD COLUMN source_name TEXT NOT NULL DEFAULT ''")
            container_columns = {row["name"] for row in db.execute("PRAGMA table_info(upload_containers)")}
            if "pdf_mode" not in container_columns:
                db.execute("ALTER TABLE upload_containers ADD COLUMN pdf_mode TEXT NOT NULL DEFAULT 'auto'")
            file_columns = {row["name"] for row in db.execute("PRAGMA table_info(upload_files)")}
            if "origin_path" not in file_columns:
                db.execute("ALTER TABLE upload_files ADD COLUMN origin_path TEXT NOT NULL DEFAULT ''")
        with self.cases.db() as db:
            closed = [row["token"] for row in db.execute(
                "SELECT token FROM upload_batches WHERE status IN ('completed','cancelled','expired')")]
            linked = db.execute("""SELECT g.batch_token, f.token FROM upload_files f
                                 JOIN upload_groups g ON g.token=f.group_token
                                 JOIN upload_batches b ON b.token=g.batch_token
                                 WHERE g.status='queued' AND b.status='uploading'""").fetchall()
        for batch in closed:
            with contextlib.suppress(OSError):
                self._discard(batch)
        for file in linked:
            self._clean_finalized(file["batch_token"], [file])

    # ---- 序列化 ---------------------------------------------------------------

    def public_file(self, row, detailed=False):
        file = {key: row[key] for key in ("token", "original_name", "relative_path", "size", "status",
                                          "error", "sha256", "uploaded_bytes", "uploaded_chunks")}
        file["origin_path"] = row["origin_path"] if "origin_path" in row.keys() else ""
        file.update(chunk_size=CHUNK_SIZE, chunk_count=chunk_count(row["size"]))
        if detailed:
            if row["status"] in ("uploaded", "finalized"):
                indexes = list(range(file["chunk_count"]))
            else:
                directory = self.root / row["batch"] / row["token"]
                indexes = sorted(int(path.name.split(".")[0]) for path in directory.glob("*.chunk"))
            file.update(completed_chunks=indexes,
                        missing_chunks=[index for index in range(file["chunk_count"]) if index not in indexes])
        return file

    def _groups(self, batch_token, include_files=True):
        with self.cases.db() as db:
            rows = db.execute("""SELECT g.*, c.result, c.edits, j.status AS job_status, j.id AS job_id, j.message,
                                        (SELECT COUNT(*) FROM documents d WHERE d.case_no=g.case_no) AS mounted_count
                                 FROM upload_groups g LEFT JOIN cases c ON c.case_no=g.case_no
                                 LEFT JOIN jobs j ON j.id=(SELECT MAX(id) FROM jobs WHERE case_no=g.case_no)
                                 WHERE g.batch_token=? ORDER BY g.rowid""", (batch_token,)).fetchall()
            files = {}
            for row in db.execute("""SELECT f.*, g.batch_token AS batch FROM upload_files f
                                     JOIN upload_groups g ON g.token=f.group_token WHERE g.batch_token=?""",
                                   (batch_token,)):
                files.setdefault(row["group_token"], []).append(row)
        groups = []
        for row in rows:
            members = files.get(row["token"], [])
            group = {key: row[key] for key in ("token", "folder_key", "folder_name", "case_no", "status")}
            received = sum(file["status"] in ("uploaded", "finalized") for file in members)
            finalized = sum(file["status"] == "finalized" for file in members)
            group.update(file_count=len(members), total_bytes=sum(file["size"] for file in members),
                         uploaded_bytes=sum(file["uploaded_bytes"] for file in members),
                         received_count=received,
                         mounted_count=row["mounted_count"] or 0,
                         dedupe_count=max(0, finalized - (row["mounted_count"] or 0)))
            if row["case_no"]:
                status = row["job_status"]
                result, fields, checks = self.cases.reviewed_fields(row)
                core = [field for field in fields if field["required"] and field["group"] != "contact"]
                group["core_present"] = sum(bool(field["value"]) for field in core)
                group["core_total"] = len(core)
                group["low_confidence"] = sum(field.get("status") in ("low_confidence", "multiple_candidates")
                                              for field in core)
                group["subject_conflict"] = sum(field.get("status") == "subject_mismatch" for field in core)
                group["value_conflict"] = sum(field.get("status") == "conflict" for field in core)
                agent = result.get("agent_review") or {}
                group["agent_calls"] = agent.get("calls", 0)
                group["agent_success"] = agent.get("success", 0)
                group["agent_timeout"] = agent.get("timeout", 0)
                group["agent_ms"] = agent.get("elapsed_ms", 0)
                reasons = {field["label"] + "未定位" for field in core if not field["value"]}
                reasons.update(item["message"] for item in checks if item["status"] in ("error", "warn"))
                group["quality_reasons"] = sorted(reasons)[:6]
                if status == "succeeded" and any(item["status"] in ("error", "warn") for item in checks):
                    status = "needs_review"
                group.update(recognition_status=status, recognition_job_id=row["job_id"], recognition_message=row["message"])
            if include_files:
                group["files"] = [self.public_file(file) for file in members]
            groups.append(group)
        return groups

    def public_sheet(self, row, detailed=False):
        sheet = {key: row[key] for key in ("token", "original_name", "size", "status",
                                           "error", "sha256", "uploaded_bytes", "uploaded_chunks")}
        sheet.update(chunk_size=CHUNK_SIZE, chunk_count=chunk_count(row["size"]))
        if detailed:
            # 与材料分片一致：已合并（uploaded/parsed/problem）视为全部分片完成，
            # 其余状态从磁盘读取实际接收的分片，供断点续传核对。
            if row["status"] in ("uploaded", "parsed", "problem"):
                indexes = list(range(sheet["chunk_count"]))
            else:
                directory = self.root / row["batch_token"] / "sheet"
                indexes = sorted(int(path.name.split(".")[0]) for path in directory.glob("*.chunk"))
            sheet.update(completed_chunks=indexes,
                         missing_chunks=[index for index in range(sheet["chunk_count"]) if index not in indexes])
        return sheet

    def _sheet_row(self, batch_token):
        with self.cases.db() as db:
            row = db.execute("SELECT * FROM upload_sheets WHERE batch_token=?", (batch_token,)).fetchone()
        return row

    def public_batch(self, batch, include_cases=True, include_files=True):
        with self.cases.db() as db:
            counts = db.execute("""SELECT (SELECT COUNT(*) FROM upload_groups WHERE batch_token=?) AS groups,
                                    COUNT(*) AS files, COALESCE(SUM(f.size), 0) AS total,
                                    COALESCE(SUM(f.uploaded_bytes), 0) AS uploaded
                                    FROM upload_files f JOIN upload_groups g ON g.token=f.group_token
                                    WHERE g.batch_token=?""", (batch["token"],batch["token"])).fetchone()
        detail = {key: batch[key] for key in (
            "token", "status", "case_type", "note", "source", "source_name",
            "created_at", "archive_batch_id")}
        detail["expires_at"] = _iso(batch["expires_at"])
        detail.update(total_cases=counts["groups"], total_files=counts["files"], total_bytes=counts["total"],
                      uploaded_bytes=counts["uploaded"])
        sheet = self._sheet_row(batch["token"])
        detail["sheet"] = self.public_sheet(sheet) if sheet else None
        if not include_cases:
            return detail
        groups = self._groups(batch["token"], include_files)
        detail["total_cases"] = len(groups)
        detail["cases"] = groups
        detail["accounting"] = self._accounting(groups)
        return detail

    @staticmethod
    def _accounting(groups):
        """批次对账：解释清单件数、实际接收、重复去重、实际挂载与建档识别进度。

        manifest_files 是清单声明件数；received_files 只统计真正接收完成的
        （uploaded + finalized），上传未完成或跳过/待补充件不会混入，避免误报。
        """
        def count(status):
            return sum(group.get("recognition_status") == status for group in groups)
        built = [group for group in groups if group["case_no"]]
        recognized = [group for group in built if group.get("recognition_status") in ("succeeded", "needs_review")]
        return {
            "manifest_files": sum(group["file_count"] for group in groups),
            "received_files": sum(group["received_count"] for group in groups),
            "deduped_files": sum(group["dedupe_count"] for group in groups),
            "mounted_files": sum(group["mounted_count"] for group in groups),
            "cases": len(groups),
            "built_cases": len(built),
            "recognized_cases": len(recognized),
            "recognized_clean": count("succeeded"),
            "needs_review": count("needs_review"),
            "recognition_failed": count("failed"),
            "recognition_pending": len(built) - len(recognized) - count("failed"),
            "core_present": sum(group.get("core_present", 0) for group in built),
            "core_total": sum(group.get("core_total", 0) for group in built),
            "incomplete_cases": sum(1 for group in built if group.get("core_present", 0) < group.get("core_total", 0)),
            "quality_reasons": dict(Counter(reason for group in built for reason in group.get("quality_reasons", []))),
            "source_insufficient_cases": sum(1 for group in built if group.get("core_present", 0) == 0),
            "low_confidence_fields": sum(group.get("low_confidence", 0) for group in built),
            "subject_conflicts": sum(group.get("subject_conflict", 0) for group in built),
            "value_conflicts": sum(group.get("value_conflict", 0) for group in built),
            "agent_calls": sum(group.get("agent_calls", 0) for group in built),
            "agent_success": sum(group.get("agent_success", 0) for group in built),
            "agent_timeout": sum(group.get("agent_timeout", 0) for group in built),
            "agent_ms": sum(group.get("agent_ms", 0) for group in built),
        }

    # ---- 读取与过期 -----------------------------------------------------------

    def _read(self, token, user):
        scope, params = batch_scope(user, "owner_id", "owner")
        with self.cases.db() as db:
            batch = db.execute(
                f"SELECT * FROM upload_batches WHERE token=? AND ({scope})",
                [token, *params],
            ).fetchone()
        if batch is None:
            raise ApiError(404, "批量上传任务不存在")
        batch = dict(batch)
        if batch["status"] == "uploading" and batch["expires_at"] < time.time():
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_batches SET status='expired' WHERE token=? AND status='uploading'", (token,))
            batch["status"] = "expired"
            with contextlib.suppress(OSError):
                self._discard(token)
        return batch

    @serialized
    def list(self, user, active_only=True, limit=20):
        scope, params = batch_scope(user, "b.owner_id", "owner")
        # 顺带作废全部过期批次并清理分片，无需独立定时器。
        with self.cases.db() as db:
            stale = [row["token"] for row in db.execute(
                "SELECT token FROM upload_batches WHERE status='uploading' AND expires_at < ?", (time.time(),))]
        for token in stale:
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_batches SET status='expired' WHERE token=? AND status='uploading'", (token,))
            with contextlib.suppress(OSError):
                self._discard(token)
        with self.cases.db() as db:
            rows = db.execute(f"""SELECT b.* FROM upload_batches b
                                  WHERE {scope} ORDER BY b.created_at DESC, b.token""", params).fetchall()
        items = []
        for row in rows:
            if active_only and row["status"] not in ACTIVE_BATCH:
                continue
            items.append(self.public_batch(dict(row), include_cases=False))
            if len(items) >= max(1, limit):
                break
        return {"items": items}

    @serialized
    def get(self, token, user, include_files=True):
        batch = self._read(token, user)
        return self.public_batch(batch, True, include_files)

    # ---- 创建 -----------------------------------------------------------------

    def create(self, user, body):
        case_type = body.get("case_type")
        if case_type not in ("own", "client"):
            raise ApiError(400, "请选择档案类型：自有公司(own) 或 客户公司(client)")
        groups = body.get("cases")
        note = body.get("note") or ""
        source = body.get("source") or "folder"
        source_name = body.get("source_name") or ""
        if source not in ("folder", "collection"):
            raise ApiError(400, "批量上传来源无效")
        if (not isinstance(source_name, str) or len(source_name) > 240
                or any(ord(char) < 32 or ord(char) == 127 for char in source_name)):
            raise ApiError(400, "文件夹合集名称需为 240 字以内")
        if not isinstance(note, str) or len(note) > 500:
            raise ApiError(400, "批次备注需为 500 字以内")
        batch_name = body.get("batch_name") or ""
        archive_name = body.get("archive_name") or ""
        if (not isinstance(batch_name, str) or len(batch_name) > 120
                or not isinstance(archive_name, str) or len(archive_name) > 120):
            raise ApiError(400, "大档案名称和日期批次名称需为 120 字以内")
        if not isinstance(groups, list) or not groups:
            raise ApiError(400, "至少选择 1 个公司目录")
        if len(groups) > MAX_BATCH_CASES:
            raise ApiError(400, f"每批最多 {MAX_BATCH_CASES} 个公司目录，请减少选择或拆成新批次。")
        keys, prepared = set(), []
        for group in groups:
            if (not isinstance(group, dict) or not isinstance(group.get("folder_key"), str)
                    or not isinstance(group.get("folder_name"), str)
                    or not group["folder_key"].strip() or not group["folder_name"].strip()
                    or group["folder_key"] in keys or not isinstance(group.get("files"), list) or not group["files"]):
                raise ApiError(400, "文件夹无效或重复")
            keys.add(group["folder_key"])
            paths, files = set(), []
            for file in group["files"]:
                if (not isinstance(file, dict) or not isinstance(file.get("name"), str)
                        or not isinstance(file.get("relative_path"), str) or type(file.get("size")) is not int):
                    raise ApiError(400, "文件路径、类型或大小无效")
                name, path, size = file["name"], file["relative_path"], file["size"]
                suffix = Path(name).suffix.lower()
                if (not path or path in paths or suffix not in recognition.MIME or size < 0 or
                        not name or len(name) > 240 or any(ord(char) < 32 or ord(char) == 127 for char in name)):
                    raise ApiError(400, "文件路径、类型或大小无效")
                paths.add(path)
                status, error = "pending", None
                if size == 0:
                    status, error = "problem", "空文件（0 字节），待补充资料"
                elif size > upload_file_limit(suffix):
                    cap = upload_file_limit(suffix) // 1024**2
                    status, error = "problem", f"文件超过 {cap} MiB 上限，待补充资料"
                files.append({"token": token(), "name": name, "path": path, "size": size,
                              "status": status, "error": error})
            if len(files) > MAX_FILES:
                raise ApiError(400, f"每个公司文件夹最多 {MAX_FILES} 份材料")
            if sum(file["size"] for file in files) > MAX_TOTAL:
                raise ApiError(400, f"单个公司文件夹总大小超过 {MAX_TOTAL // 1024**2} MiB 限制")
            prepared.append((group["folder_key"], group["folder_name"], files))
        if sum(len(files) for _, _, files in prepared) > MAX_BATCH_FILES:
            raise ApiError(400, f"每批最多 {MAX_BATCH_FILES:,} 份材料，请拆成新批次。")
        # 普通文件夹批次继续强制「公司地址表」；文件夹合集和单文件容器没有表单时
        # 按目录顺序排号，并把公司目录内标准命名的截图登记为档案截图回执。
        sheet_info = body.get("company_sheet")
        empty_sheet = sheet_info is None or (
            isinstance(sheet_info, dict) and not str(sheet_info.get("name") or "").strip()
            and sheet_info.get("size") == 0)
        has_sheet = not (source == "collection" and empty_sheet)
        if has_sheet and (not isinstance(sheet_info, dict) or not isinstance(sheet_info.get("name"), str)
                          or not sheet_info["name"].strip() or type(sheet_info.get("size")) is not int
                          or not 0 < sheet_info["size"] <= MAX_SHEET_BYTES):
            raise ApiError(400, "请上传「公司地址表」（xlsx 或 xlsm 任选其一）：材料目录与地址表都上传后才能进入分析")
        if source == "collection" and not source_name.strip():
            source_name = next((part for part in prepared[0][0].replace("\\", "/").split("/") if part), "")[:240]
        batch_token = token()
        with self.cases.db(write=True) as db:
            archive_batch_id = case_batches.create(
                db, user, batch_name, note, archive_name=archive_name, case_type=case_type)
            # 排号基准 = 当日已占用序号的最大值：同一天上传多张原始表时，
            # 每张表从上一张的末尾接着排（基准+行序），公司名顺序与档案编号
            # 一一对应，不受文件夹完成上传先后影响。
            day = local_case_store.beijing_day(datetime.now(timezone.utc))
            used = [int(row["case_no"][8:]) for row in db.execute(
                "SELECT case_no FROM cases WHERE case_no >= ? AND case_no < ?",
                (day + "00", day + ":")) if re.fullmatch(r"[0-9]{2,4}", row["case_no"][8:])]
            base = max(used, default=0)
            db.execute("""INSERT INTO upload_batches(token,owner_id,case_type,note,status,source,source_name,
                                                     created_at,expires_at,number_base,archive_batch_id)
                           VALUES (?,?,?,?, 'uploading', ?, ?, ?, ?, ?, ?)""",
                       (batch_token, user["id"], case_type, note, source, source_name.strip(),
                        iso_now(), time.time() + BATCH_TTL, base, archive_batch_id))
            if has_sheet:
                db.execute("""INSERT INTO upload_sheets(token,batch_token,original_name,size,status)
                               VALUES (?,?,?,?,'uploading')""",
                           (token(), batch_token, sheet_info["name"].strip(), sheet_info["size"]))
            for folder_key, folder_name, files in prepared:
                group_token = token()
                db.execute("""INSERT INTO upload_groups(token,batch_token,folder_key,folder_name,status)
                               VALUES (?,?,?,?, 'uploading')""", (group_token, batch_token, folder_key, folder_name))
                db.executemany("""INSERT INTO upload_files(token,group_token,original_name,relative_path,size,status,error)
                                  VALUES (?,?,?,?,?,?,?)""",
                               [(file["token"], group_token, file["name"], file["path"], file["size"],
                                 file["status"], file["error"]) for file in files])
        return self.get(batch_token, user)

    # ---- 单文件容器 ---------------------------------------------------------

    def _container_directory(self, container_token):
        return self.root / "containers" / container_token

    def _read_container(self, token_value, user):
        scope, params = batch_scope(user, "owner_id", "owner")
        with self.cases.db() as db:
            row = db.execute(
                f"SELECT * FROM upload_containers WHERE token=? AND ({scope})",
                [token_value, *params],
            ).fetchone()
        if row is None:
            raise ApiError(404, "容器上传任务不存在")
        container = dict(row)
        if container["status"] in CONTAINER_ACTIVE and container["expires_at"] < time.time():
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_containers SET status='expired' WHERE token=? AND status IN ('uploading','uploaded','parsed')",
                           (token_value,))
            container["status"] = "expired"
            with contextlib.suppress(OSError):
                self._discard_container(token_value)
        return container

    def public_container(self, row, detailed=False):
        container = {key: row[key] for key in (
            "token", "status", "case_type", "note", "batch_name", "archive_name", "pdf_mode",
            "original_name", "size", "error", "sha256", "uploaded_bytes", "uploaded_chunks",
            "created_at", "batch_token", "imported_at")}
        container["expires_at"] = _iso(row["expires_at"])
        container.update(chunk_size=CHUNK_SIZE, chunk_count=chunk_count(row["size"]))
        if detailed:
            directory = self._container_directory(row["token"])
            if (directory / "complete.zip").exists() or row["status"] in ("uploaded", "parsed", "imported"):
                indexes = list(range(container["chunk_count"]))
            else:
                chunks = directory / "chunks"
                indexes = sorted(int(path.name.split(".")[0]) for path in chunks.glob("*.chunk")) if chunks.exists() else []
            container.update(completed_chunks=indexes,
                             missing_chunks=[index for index in range(container["chunk_count"]) if index not in indexes])
        if row["preview_json"] and row["status"] in ("parsed", "imported"):
            with contextlib.suppress(ValueError, TypeError):
                container["preview"] = json.loads(row["preview_json"])
        return container

    def create_container(self, user, body):
        case_type = body.get("case_type")
        if case_type not in ("own", "client"):
            raise ApiError(400, "请选择档案类型：自有公司(own) 或 客户公司(client)")
        note = body.get("note") or ""
        batch_name = body.get("batch_name") or ""
        archive_name = body.get("archive_name") or ""
        pdf_mode = body.get("pdf_mode") or "auto"
        if pdf_mode not in ("auto", "attachments", "pages"):
            raise ApiError(400, "PDF 处理方式无效")
        if (not isinstance(note, str) or len(note) > 500
                or not isinstance(batch_name, str) or len(batch_name) > 120
                or not isinstance(archive_name, str) or len(archive_name) > 120):
            raise ApiError(400, "批次备注或名称超限")
        original_name = body.get("name", body.get("original_name"))
        size = body.get("size")
        clean_name = original_name.strip() if isinstance(original_name, str) else ""
        if (not clean_name or "/" in clean_name or "\\" in clean_name
                or len(clean_name) > 240
                or Path(clean_name).suffix.lower() not in container_archive.SUPPORTED_CONTAINER_SUFFIXES
                or any(ord(char) < 32 or ord(char) == 127 for char in clean_name)):
            raise ApiError(400, "请选择一个 ZIP、XLSX/XLSM、DOCX 或 PDF 容器文件")
        if type(size) is not int or not 0 < size <= container_archive.MAX_ARCHIVE_BYTES:
            raise ApiError(400, f"容器文件大小需在 1 B 至 {container_archive.MAX_ARCHIVE_BYTES // 1024**3} GiB 之间")
        container_token = token()
        with self.cases.db(write=True) as db:
            db.execute("""INSERT INTO upload_containers(token,owner_id,case_type,note,batch_name,archive_name,
                                                       pdf_mode,original_name,size,status,created_at,expires_at)
                          VALUES (?,?,?,?,?,?,?,?,?, 'uploading', ?, ?)""",
                       (container_token, user["id"], case_type, note, batch_name, archive_name, pdf_mode,
                        clean_name, size, iso_now(), time.time() + CONTAINER_TTL))
        return self.get_container(container_token, user)

    @serialized
    def get_container(self, container_token, user):
        return self.public_container(self._read_container(container_token, user), detailed=True)

    @serialized
    def list_containers(self, user, active_only=True, limit=20):
        scope, params = batch_scope(user, "owner_id", "owner")
        with self.cases.db() as db:
            rows = db.execute(f"SELECT * FROM upload_containers WHERE {scope} ORDER BY created_at DESC, token",
                              params).fetchall()
        items = []
        now = time.time()
        for row in rows:
            item = dict(row)
            if item["status"] in CONTAINER_ACTIVE and item["expires_at"] < now:
                with self.cases.db(write=True) as db:
                    db.execute("UPDATE upload_containers SET status='expired' WHERE token=? AND status IN ('uploading','uploaded','parsed')",
                               (item["token"],))
                with contextlib.suppress(OSError):
                    self._discard_container(item["token"])
                item["status"] = "expired"
            if active_only and item["status"] not in CONTAINER_ACTIVE:
                continue
            items.append(self.public_container(item, detailed=False))
            if len(items) >= max(1, limit):
                break
        return {"items": items}

    def _merge_container_chunks(self, directory, chunks, size, verified=None):
        """按块合并容器文件，避免把整包读入内存；返回整包 SHA-256。"""
        indexes = sorted(int(path.name.split(".")[0]) for path in chunks)
        target = directory / "complete.zip"
        if len(indexes) == 1 and verified:
            os.replace(directory / "chunks" / f"{indexes[0]:08d}.chunk", target)
            return verified
        digest = sha256()
        total = 0
        with target.open("wb") as output:
            for index in indexes:
                data = (directory / "chunks" / f"{index:08d}.chunk").read_bytes()
                total += len(data)
                if total > size:
                    target.unlink(missing_ok=True)
                    raise ApiError(409, "容器合并大小不一致，请重新上传")
                digest.update(data)
                output.write(data)
        if total != size:
            target.unlink(missing_ok=True)
            raise ApiError(409, "容器合并大小不一致，请重新上传")
        return digest.hexdigest()

    @serialized
    def put_container_chunk(self, container_token, index, data, checksum, user):
        container = self._read_container(container_token, user)
        if container["status"] in ("uploaded", "parsed", "imported"):
            if type(index) is not int or index < 0 or index >= chunk_count(container["size"]):
                raise ApiError(404, "分片序号无效")
            expected = min(CHUNK_SIZE, container["size"] - index * CHUNK_SIZE)
            if len(data) != expected:
                raise ApiError(400, "分片大小不正确")
            if sha256(data).hexdigest() != (checksum or "").lower():
                raise ApiError(400, "分片 SHA256 校验失败")
            complete = self._container_directory(container_token) / "complete.zip"
            if complete.exists():
                with complete.open("rb") as source:
                    source.seek(index * CHUNK_SIZE)
                    if source.read(len(data)) == data:
                        return {"container": self.public_container(self._read_container(container_token, user), detailed=True)}
            raise ApiError(409, "容器已接收分片与本次内容不符，请重新上传")
        if container["status"] != "uploading":
            raise ApiError(409, "容器当前状态不允许继续上传")
        if type(index) is not int or index < 0 or index >= chunk_count(container["size"]):
            raise ApiError(404, "分片序号无效")
        expected = min(CHUNK_SIZE, container["size"] - index * CHUNK_SIZE)
        if len(data) != expected:
            raise ApiError(400, "分片大小不正确")
        if sha256(data).hexdigest() != (checksum or "").lower():
            raise ApiError(400, "分片 SHA256 校验失败")
        directory = self._container_directory(container_token)
        chunk = directory / "chunks" / f"{index:08d}.chunk"
        if chunk.exists() and chunk.read_bytes() != data:
            raise ApiError(409, "已接收分片与本次内容不符，请重新上传")
        if not chunk.exists():
            storage_guard.ensure_capacity(self.cases.root, len(data))
            chunk.parent.mkdir(parents=True, exist_ok=True)
            atomic_bytes(chunk, data)
            storage_guard.reserve(self.cases.root, len(data))
        chunks = list(chunk.parent.glob("*.chunk"))
        digest = None
        if len(chunks) == chunk_count(container["size"]):
            digest = self._merge_container_chunks(directory, chunks, container["size"],
                                                   verified=(checksum or "").lower())
        with self.cases.db(write=True) as db:
            if digest:
                db.execute("""UPDATE upload_containers SET status='uploaded', sha256=?, uploaded_bytes=?,
                              uploaded_chunks=? WHERE token=?""",
                           (digest, container["size"], chunk_count(container["size"]), container_token))
            else:
                db.execute("UPDATE upload_containers SET uploaded_bytes=?, uploaded_chunks=? WHERE token=?",
                           (sum(path.stat().st_size for path in chunks), len(chunks), container_token))
        if digest:
            for path in chunks:
                with contextlib.suppress(OSError):
                    path.unlink()
        return {"container": self.public_container(self._read_container(container_token, user), detailed=True)}

    def _prepare_container_sheet(self, staging):
        """把已解析的地址表写成与现有批次一致的 rows.json + media 目录。"""
        sheet = staging / "sheet"
        source = sheet / "source.xlsx"
        data = source.read_bytes()
        try:
            rows = company_sheet.parse(data)
        except company_sheet.SheetError as error:
            raise container_archive.ContainerError("公司地址表解析失败：" + str(error)) from None
        cache_path = self.root / "sheet-classification.json"
        cache = {}
        if cache_path.exists():
            with contextlib.suppress(OSError, ValueError):
                cache = json.loads(cache_path.read_text(encoding="utf-8"))
        sheet_image_classifier.verify_rows(self.cases.ocr, rows, cache)
        with contextlib.suppress(OSError):
            atomic_bytes(cache_path, json.dumps(cache, ensure_ascii=False).encode("utf-8"))
        media = sheet / "media"
        media.mkdir(exist_ok=True)
        manifest = []
        for row in rows:
            images = {}
            for kind, (member, blob) in row.images.items():
                filename = f"row{row.index:03d}-{kind}{PurePosixPath(member).suffix.lower()}"
                storage_guard.ensure_capacity(self.cases.root, len(blob))
                atomic_bytes(media / filename, blob)
                storage_guard.reserve(self.cases.root, len(blob))
                images[kind] = {"file": filename, "sha256": row.image_digests[kind]}
            manifest.append({"index": row.index, "company": row.company,
                             "officer": row.officer, "images": images,
                             "credit_score": row.credit_score, "address": row.address,
                             "phone": row.phone, "email": row.email, "password": row.password,
                             "state_password": row.state_password,
                             "price": row.price, "agent": row.agent,
                             "warnings": row.warnings})
        atomic_bytes(sheet / "rows.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
        return manifest

    @serialized
    def complete_container(self, container_token, user):
        container = self._read_container(container_token, user)
        if container["status"] in ("parsed", "imported"):
            return {"container": self.public_container(container, detailed=True)}
        if container["status"] not in ("uploading", "uploaded", "problem"):
            raise ApiError(409, "容器当前状态不允许解析")
        directory = self._container_directory(container_token)
        complete = directory / "complete.zip"
        archive_digest = container.get("sha256")
        if complete.exists() and not archive_digest:
            archive_digest = file_sha256(complete)
        if not complete.exists():
            chunks = list((directory / "chunks").glob("*.chunk")) if (directory / "chunks").exists() else []
            if len(chunks) != chunk_count(container["size"]):
                raise ApiError(409, "容器分片尚未上传完整")
            archive_digest = self._merge_container_chunks(directory, chunks, container["size"])
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_containers SET status='uploaded', sha256=?, uploaded_bytes=?, uploaded_chunks=? WHERE token=?",
                           (archive_digest, container["size"], chunk_count(container["size"]), container_token))
            for path in chunks:
                with contextlib.suppress(OSError):
                    path.unlink()
        staging = directory / "staging"
        try:
            preview = container_archive.prepare_archive(
                complete, staging, allowed_extensions=set(recognition.MIME),
                ensure_capacity=lambda incoming: storage_guard.ensure_capacity(self.cases.root, incoming),
                reserve=lambda incoming: storage_guard.reserve(self.cases.root, incoming),
                outer_name=container["original_name"], pdf_mode=container.get("pdf_mode") or "auto")
            if preview.get("sheet"):
                sheet_manifest = self._prepare_container_sheet(staging)
                row_count = len(sheet_manifest)
                preview["sheet"]["rows"] = row_count
                preview["summary"]["sheet_rows"] = row_count
                unmatched = [case["folder_name"] for case in preview.get("cases", [])
                             if self._match_sheet_row(sheet_manifest, case["folder_name"]) is None]
                if unmatched:
                    raise container_archive.ContainerError(
                        "以下公司目录未匹配公司地址表：" + "、".join(unmatched[:5])
                        + (" 等" if len(unmatched) > 5 else "")
                        + "。请核对容器内目录名与地址表，或移除地址表后重试")
            atomic_bytes(staging / "manifest.json", json.dumps(preview, ensure_ascii=False).encode("utf-8"))
            with self.cases.db(write=True) as db:
                db.execute("""UPDATE upload_containers SET status='parsed', error=NULL, sha256=?,
                              uploaded_bytes=?, uploaded_chunks=?, preview_json=? WHERE token=?""",
                           (archive_digest, container["size"],
                            chunk_count(container["size"]), json.dumps(preview, ensure_ascii=False), container_token))
        except container_archive.ContainerError as error:
            with contextlib.suppress(OSError):
                shutil.rmtree(staging)
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_containers SET status='problem', error=? WHERE token=?", (str(error), container_token))
            raise ApiError(422, str(error)) from None
        except ApiError as error:
            with contextlib.suppress(OSError):
                shutil.rmtree(staging)
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_containers SET status='problem', error=? WHERE token=?", (error.detail, container_token))
            raise
        except Exception:
            with contextlib.suppress(OSError):
                shutil.rmtree(staging)
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_containers SET status='problem', error=? WHERE token=?", ("容器解析失败，请检查文件格式和内容后重试", container_token))
            raise ApiError(422, "容器解析失败，请检查文件格式和内容后重试") from None
        return {"container": self.get_container(container_token, user)}

    @serialized
    def update_container_preview(self, container_token, body, user):
        """在确认导入前调整容器分组：改名、移动文件或新增自定义公司组。

        只改 staging 清单和预览 JSON，不触碰业务库；确认时仍重新校验文件摘要、
        限额和地址表匹配，避免客户端分组调整绕过原有入档边界。
        """
        container = self._read_container(container_token, user)
        if container["status"] != "parsed":
            raise ApiError(409, "只有已解析的容器预览允许调整分组")
        staging = self._container_directory(container_token) / "staging"
        manifest_path = staging / "manifest.json"
        try:
            preview = json.loads(manifest_path.read_bytes())
        except (OSError, ValueError):
            raise ApiError(409, "容器解析预览已缺失，请重新上传容器") from None
        cases = body.get("cases") if isinstance(body, dict) else None
        if not isinstance(cases, list) or not cases or len(cases) > MAX_BATCH_CASES:
            raise ApiError(400, f"分组数量需在 1–{MAX_BATCH_CASES} 之间")
        original = {file["token"]: file for case in preview.get("cases", [])
                    for file in case.get("files", [])}
        seen, keys, normalized = set(), set(), []
        for case in cases:
            if not isinstance(case, dict):
                raise ApiError(400, "分组内容无效")
            folder_key = case.get("folder_key")
            folder_name = case.get("folder_name")
            tokens = case.get("file_tokens", case.get("files"))
            if (not isinstance(folder_key, str) or not folder_key.strip()
                    or len(folder_key) > 512 or any(ord(char) < 32 or ord(char) == 127 for char in folder_key)
                    or not isinstance(folder_name, str) or not folder_name.strip()
                    or len(folder_name) > 255 or any(ord(char) < 32 or ord(char) == 127 for char in folder_name)
                    or not isinstance(tokens, list) or not tokens):
                raise ApiError(400, "分组名称或文件列表无效")
            folder_key = folder_key.strip()
            folder_name = folder_name.strip()
            if folder_key in keys:
                raise ApiError(400, "分组标识重复")
            keys.add(folder_key)
            files = []
            for token_value in tokens:
                if not isinstance(token_value, str) or token_value in seen or token_value not in original:
                    raise ApiError(400, "分组只能移动当前预览中的文件且每份文件必须唯一")
                seen.add(token_value)
                files.append(dict(original[token_value]))
            if len(files) > MAX_FILES:
                raise ApiError(400, f"单个公司分组最多 {MAX_FILES} 份材料")
            total_bytes = sum(int(file.get("size") or 0) for file in files)
            if total_bytes > MAX_TOTAL:
                raise ApiError(400, f"单个公司分组总大小超过 {MAX_TOTAL // 1024**2} MiB 限制")
            normalized.append({"folder_key": folder_key, "folder_name": folder_name,
                               "file_count": len(files), "total_bytes": total_bytes, "files": files})
        if len(seen) != len(original):
            raise ApiError(400, "存在未归入任何公司分组的文件，请完成分组后再保存")
        preview["cases"] = normalized
        preview.setdefault("summary", {})
        preview["summary"]["companies"] = len(normalized)
        preview["summary"]["files"] = sum(case["file_count"] for case in normalized)
        preview["summary"]["total_bytes"] = sum(case["total_bytes"] for case in normalized)
        atomic_bytes(manifest_path, json.dumps(preview, ensure_ascii=False).encode("utf-8"))
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_containers SET preview_json=? WHERE token=?",
                       (json.dumps(preview, ensure_ascii=False), container_token))
        return self.get_container(container_token, user)

    def _create_container_batch(self, container, preview, batch_token):
        with self.cases.db() as db:
            existing = db.execute("SELECT token FROM upload_batches WHERE token=?", (batch_token,)).fetchone()
        if existing:
            return
        with self.cases.db(write=True) as db:
            archive_batch_id = case_batches.create(
                db, {"id": container["owner_id"]}, container["batch_name"], container["note"],
                archive_name=container["archive_name"], case_type=container["case_type"])
            day = local_case_store.beijing_day(datetime.now(timezone.utc))
            used = [int(row["case_no"][8:]) for row in db.execute(
                "SELECT case_no FROM cases WHERE case_no >= ? AND case_no < ?",
                (day + "00", day + ":")) if re.fullmatch(r"[0-9]{2,4}", row["case_no"][8:])]
            base = max(used, default=0)
            db.execute("""INSERT INTO upload_batches(token,owner_id,case_type,note,status,source,source_name,
                                                     created_at,expires_at,number_base,archive_batch_id)
                          VALUES (?,?,?,?, 'uploading', 'container', ?, ?, ?, ?, ?)""",
                       (batch_token, container["owner_id"], container["case_type"], container["note"],
                        container["original_name"], iso_now(), time.time() + BATCH_TTL, base, archive_batch_id))
            sheet = preview.get("sheet")
            if sheet:
                db.execute("""INSERT INTO upload_sheets(token,batch_token,original_name,size,status)
                              VALUES (?,?,?,?,'uploading')""",
                           (token(), batch_token, sheet["original_name"], sheet["size"]))
            for case in preview.get("cases", []):
                group_token = token()
                db.execute("""INSERT INTO upload_groups(token,batch_token,folder_key,folder_name,status)
                              VALUES (?,?,?,?, 'uploading')""",
                           (group_token, batch_token, case["folder_key"], case["folder_name"]))
                db.executemany("""INSERT INTO upload_files(token,group_token,original_name,relative_path,size,status,error,sha256)
                                  VALUES (?,?,?,?,?,?,?,?)""",
                               [(file["token"], group_token, file["original_name"], file["relative_path"],
                                 file["size"], "problem" if file["status"] == "problem" else "pending",
                                 file.get("error"), file.get("sha256")) for file in case["files"]])

    def _hydrate_container_batch(self, container_token, container, preview, batch_token):
        staging = self._container_directory(container_token) / "staging"
        with self.cases.db() as db:
            rows = db.execute("""SELECT f.token, f.status FROM upload_files f
                                 JOIN upload_groups g ON g.token=f.group_token
                                 WHERE g.batch_token=?""", (batch_token,)).fetchall()
        status_by_token = {row["token"]: row["status"] for row in rows}
        moved = []
        for case in preview.get("cases", []):
            for file in case["files"]:
                if file["status"] == "problem":
                    continue
                file_token = file["token"]
                if status_by_token.get(file_token) in ("uploaded", "finalized"):
                    continue
                source = staging / "members" / f"{file_token}.data"
                target = self.root / batch_token / file_token / "complete.data"
                if not target.exists():
                    if not source.exists():
                        raise ApiError(409, "容器成员解压缓存缺失，请重新解析容器")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(source, target)
                actual = file_sha256(target)
                if actual != file.get("sha256"):
                    raise ApiError(409, "容器成员摘要变化，请重新解析容器")
                moved.append((file_token, actual, file["size"]))
        if moved:
            with self.cases.db(write=True) as db:
                for file_token, digest, size in moved:
                    db.execute("""UPDATE upload_files SET status='uploaded', sha256=?, uploaded_bytes=?, uploaded_chunks=?
                                  WHERE token=? AND status='pending'""",
                               (digest, size, chunk_count(size), file_token))
        sheet = preview.get("sheet")
        if sheet:
            source_sheet = staging / "sheet"
            target_sheet = self._sheet_directory(batch_token)
            if not target_sheet.exists():
                if not source_sheet.exists():
                    raise ApiError(409, "容器内公司地址表解析结果缺失，请重新解析容器")
                source_sheet.replace(target_sheet)
            if not (target_sheet / "rows.json").exists():
                raise ApiError(409, "容器内公司地址表解析结果缺失，请重新解析容器")
            with self.cases.db(write=True) as db:
                db.execute("""UPDATE upload_sheets SET status='parsed', error=NULL, sha256=?, uploaded_bytes=?, uploaded_chunks=?
                              WHERE batch_token=?""",
                           (sheet["sha256"], sheet["size"], chunk_count(sheet["size"]), batch_token))

    @serialized
    def confirm_container(self, container_token, user):
        container = self._read_container(container_token, user)
        if container["status"] == "imported" and container["batch_token"]:
            return self.get(container["batch_token"], user)
        if container["status"] != "parsed":
            raise ApiError(409, "请先完成容器解析并确认预览")
        staging = self._container_directory(container_token) / "staging"
        manifest_path = staging / "manifest.json"
        try:
            preview = json.loads(manifest_path.read_bytes())
        except (OSError, ValueError):
            raise ApiError(409, "容器解析预览已缺失，请重新上传容器") from None
        batch_token = container["batch_token"]
        if not batch_token:
            batch_token = token()
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_containers SET batch_token=? WHERE token=?", (batch_token, container_token))
        self._create_container_batch(container, preview, batch_token)
        self._hydrate_container_batch(container_token, container, preview, batch_token)
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_containers SET status='imported', imported_at=? WHERE token=?",
                       (iso_now(), container_token))
        with contextlib.suppress(OSError):
            self._discard_container(container_token)
        return self.get(batch_token, user)

    @serialized
    def cancel_container(self, container_token, user):
        container = self._read_container(container_token, user)
        if container["status"] == "imported":
            raise ApiError(409, "已导入批次的容器不能取消")
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_containers SET status='cancelled' WHERE token=?", (container["token"],))
        with contextlib.suppress(OSError):
            self._discard_container(container["token"])
        return self.get_container(container["token"], user)

    @serialized
    def delete_container(self, container_token, user):
        container = self._read_container(container_token, user)
        with self.cases.db(write=True) as db:
            db.execute("DELETE FROM upload_containers WHERE token=?", (container["token"],))
        with contextlib.suppress(OSError):
            self._discard_container(container["token"])
        return {"deleted": True}

    def _discard_container(self, container_token):
        directory = self.root / "containers" / container_token
        if directory.exists():
            shutil.rmtree(directory)

    # ---- 本地混合合集 ---------------------------------------------------------

    def _mixed_directory(self, session_token):
        return self.root / "mixed" / session_token

    def _discard_mixed(self, session_token):
        directory = self._mixed_directory(session_token)
        if directory.exists():
            shutil.rmtree(directory)

    def _read_mixed(self, session_token, user):
        scope, params = batch_scope(user, "owner_id", "owner")
        with self.cases.db() as db:
            row = db.execute(
                f"SELECT * FROM upload_mixed_sessions WHERE token=? AND ({scope})",
                [session_token, *params]).fetchone()
        if row is None:
            raise ApiError(404, "混合合集任务不存在")
        session = dict(row)
        if session["status"] in MIXED_ACTIVE and session["expires_at"] < time.time():
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_mixed_sessions SET status='expired' WHERE token=? AND status IN ('uploading','uploaded','parsed')",
                           (session_token,))
            session["status"] = "expired"
            with contextlib.suppress(OSError):
                self._discard_mixed(session_token)
        return session

    def _mixed_entry_row(self, session_token, entry_token):
        with self.cases.db() as db:
            row = db.execute("SELECT * FROM upload_mixed_entries WHERE token=? AND session_token=?",
                             (entry_token, session_token)).fetchone()
        if row is None:
            raise ApiError(404, "混合合集文件不存在")
        return row

    def public_mixed_entry(self, row, detailed=False):
        entry = {key: row[key] for key in (
            "token", "relative_path", "original_name", "size", "status", "error",
            "sha256", "uploaded_bytes", "uploaded_chunks")}
        entry.update(chunk_size=CHUNK_SIZE, chunk_count=chunk_count(row["size"]))
        if detailed:
            directory = self._mixed_directory(row["session_token"]) / "entries" / row["token"]
            if (directory / "complete.data").exists() or row["status"] in ("uploaded", "problem"):
                indexes = list(range(entry["chunk_count"]))
            else:
                chunks = directory / "chunks"
                indexes = sorted(int(path.name.split(".")[0]) for path in chunks.glob("*.chunk")) if chunks.exists() else []
            entry.update(completed_chunks=indexes,
                         missing_chunks=[index for index in range(entry["chunk_count"]) if index not in indexes])
        return entry

    def public_mixed(self, row, detailed=False):
        with self.cases.db() as db:
            entry_rows = db.execute(
                "SELECT * FROM upload_mixed_entries WHERE session_token=? ORDER BY rowid", (row["token"],)).fetchall()
        entries = [self.public_mixed_entry(entry, detailed) for entry in entry_rows]
        total_bytes = sum(int(entry["size"] or 0) for entry in entries)
        uploaded_bytes = sum(int(entry["uploaded_bytes"] or 0) for entry in entries)
        mixed = {key: row[key] for key in (
            "token", "status", "case_type", "note", "batch_name", "archive_name", "root_name",
            "error", "created_at", "batch_token", "imported_at")}
        mixed["expires_at"] = _iso(row["expires_at"])
        mixed.update(total_files=len(entries), total_bytes=total_bytes, uploaded_bytes=uploaded_bytes,
                     uploaded_files=sum(entry["status"] in ("uploaded", "problem") for entry in entries))
        if detailed:
            mixed["entries"] = entries
        if row["preview_json"] and row["status"] in ("parsed", "imported"):
            with contextlib.suppress(ValueError, TypeError):
                mixed["preview"] = json.loads(row["preview_json"])
        return mixed

    def create_mixed(self, user, body):
        case_type = body.get("case_type")
        if case_type not in ("own", "client"):
            raise ApiError(400, "请选择档案类型：自有公司(own) 或 客户公司(client)")
        note = body.get("note") or ""
        batch_name = body.get("batch_name") or ""
        archive_name = body.get("archive_name") or ""
        root_name = body.get("root_name") or ""
        if (not isinstance(note, str) or len(note) > 500
                or not isinstance(batch_name, str) or len(batch_name) > 120
                or not isinstance(archive_name, str) or len(archive_name) > 120
                or not isinstance(root_name, str) or len(root_name) > 240
                or any(ord(char) < 32 or ord(char) == 127 for char in root_name)):
            raise ApiError(400, "批次备注、名称或合集根目录无效")
        raw_entries = body.get("entries")
        if not isinstance(raw_entries, list) or not raw_entries:
            raise ApiError(400, "请选择至少一个本地文件")
        if len(raw_entries) > MAX_BATCH_FILES:
            raise ApiError(400, f"单次混合导入最多 {MAX_BATCH_FILES:,} 个文件，请拆分后再上传")
        allowed = set(recognition.MIME) | {".xlsm"} | mixed_import.ARCHIVE_SUFFIXES
        prepared, paths, total_size = [], set(), 0
        for item in raw_entries:
            if not isinstance(item, dict):
                raise ApiError(400, "混合合集文件清单无效")
            raw_path = item.get("relative_path") or item.get("path") or item.get("name")
            path = str(raw_path or "").replace("\\", "/")
            if (not path or path.startswith("/") or re.match(r"^[A-Za-z]:", path)
                    or "\x00" in path or len(path) > 1024):
                raise ApiError(400, "文件相对路径无效")
            parts = [part for part in path.split("/") if part not in ("", ".")]
            if not parts or any(part == ".." for part in parts):
                raise ApiError(400, "文件相对路径无效")
            path = "/".join(parts)
            name = parts[-1]
            size = item.get("size")
            if (not name or len(name) > 240 or any(ord(char) < 32 or ord(char) == 127 for char in name)
                    or type(size) is not int or size < 0 or size > container_archive.MAX_ARCHIVE_BYTES):
                raise ApiError(400, "文件名或文件大小无效")
            suffix = PurePosixPath(name).suffix.lower()
            if path in paths:
                raise ApiError(400, "混合合集存在重复相对路径：" + path)
            if suffix not in allowed and not mixed_import.is_archive_name(name):
                raise ApiError(400, "文件类型不支持：" + name)
            paths.add(path)
            total_size += size
            prepared.append((path, name, size))
        if total_size > container_archive.MAX_ARCHIVE_BYTES:
            raise ApiError(400, f"混合合集总大小超过 {container_archive.MAX_ARCHIVE_BYTES // 1024**3} GiB 限制")
        mixed_token = token()
        with self.cases.db(write=True) as db:
            db.execute("""INSERT INTO upload_mixed_sessions(token,owner_id,case_type,note,batch_name,archive_name,
                                                               root_name,status,created_at,expires_at)
                          VALUES (?,?,?,?,?,?,?, 'uploading', ?, ?)""",
                       (mixed_token, user["id"], case_type, note, batch_name, archive_name,
                        (root_name.strip()[:240] or "混合合集"), iso_now(), time.time() + MIXED_TTL))
            for path, name, size in prepared:
                status, error = ("problem", "空文件（0 字节），待补充资料") if size == 0 else ("pending", None)
                db.execute("""INSERT INTO upload_mixed_entries(token,session_token,relative_path,original_name,
                                                                  size,status,error)
                              VALUES (?,?,?,?,?,?,?)""",
                           (token(), mixed_token, path, name, size, status, error))
        return self.get_mixed(mixed_token, user)

    @serialized
    def get_mixed(self, mixed_token, user):
        return self.public_mixed(self._read_mixed(mixed_token, user), detailed=True)

    @serialized
    def list_mixed(self, user, active_only=True, limit=20):
        scope, params = batch_scope(user, "owner_id", "owner")
        with self.cases.db() as db:
            rows = db.execute(f"SELECT * FROM upload_mixed_sessions WHERE {scope} ORDER BY created_at DESC, token",
                              params).fetchall()
        items = []
        for row in rows:
            if row["status"] in MIXED_ACTIVE and row["expires_at"] < time.time():
                with self.cases.db(write=True) as db:
                    db.execute("UPDATE upload_mixed_sessions SET status='expired' WHERE token=? AND status IN ('uploading','uploaded','parsed')",
                               (row["token"],))
                with contextlib.suppress(OSError):
                    self._discard_mixed(row["token"])
                continue
            if active_only and row["status"] not in MIXED_ACTIVE:
                continue
            items.append(self.public_mixed(dict(row), detailed=False))
            if len(items) >= max(1, limit):
                break
        return {"items": items}

    @serialized
    def get_mixed_entry(self, mixed_token, entry_token, user):
        self._read_mixed(mixed_token, user)
        return self.public_mixed_entry(self._mixed_entry_row(mixed_token, entry_token), detailed=True)

    def _merge_mixed_entry_chunks(self, entry_directory, size, verified=None):
        chunks = sorted((entry_directory / "chunks").glob("*.chunk"))
        target = entry_directory / "complete.data"
        if len(chunks) == 1 and verified:
            os.replace(entry_directory / "chunks" / "00000000.chunk", target)
            return verified
        digest = sha256()
        total = 0
        with target.open("wb") as output:
            for path in chunks:
                data = path.read_bytes()
                total += len(data)
                if total > size:
                    target.unlink(missing_ok=True)
                    raise ApiError(409, "混合合集文件分片大小不一致，请重新上传")
                digest.update(data)
                output.write(data)
        if total != size:
            target.unlink(missing_ok=True)
            raise ApiError(409, "混合合集文件分片大小不一致，请重新上传")
        return digest.hexdigest()

    @serialized
    def put_mixed_chunk(self, mixed_token, entry_token, index, data, checksum, user):
        session = self._read_mixed(mixed_token, user)
        entry = self._mixed_entry_row(mixed_token, entry_token)
        if entry["status"] == "uploaded":
            if type(index) is not int or index < 0 or index >= chunk_count(entry["size"]):
                raise ApiError(404, "分片序号无效")
            expected = min(CHUNK_SIZE, entry["size"] - index * CHUNK_SIZE)
            if len(data) != expected:
                raise ApiError(400, "分片大小不正确")
            if sha256(data).hexdigest() != (checksum or "").lower():
                raise ApiError(400, "分片 SHA256 校验失败")
            complete = self._mixed_directory(mixed_token) / "entries" / entry_token / "complete.data"
            if complete.exists():
                with complete.open("rb") as source:
                    source.seek(index * CHUNK_SIZE)
                    if source.read(len(data)) == data:
                        return {"entry": self.public_mixed_entry(self._mixed_entry_row(mixed_token, entry_token), detailed=True)}
            raise ApiError(409, "混合合集已接收分片与本次内容不符，请重新上传")
        if entry["status"] != "pending":
            raise ApiError(409, "混合合集文件当前状态不允许继续上传")
        if session["status"] != "uploading":
            raise ApiError(409, "混合合集当前状态不允许继续上传")
        if type(index) is not int or index < 0 or index >= chunk_count(entry["size"]):
            raise ApiError(404, "分片序号无效")
        expected = min(CHUNK_SIZE, entry["size"] - index * CHUNK_SIZE)
        if len(data) != expected:
            raise ApiError(400, "分片大小不正确")
        if sha256(data).hexdigest() != (checksum or "").lower():
            raise ApiError(400, "分片 SHA256 校验失败")
        directory = self._mixed_directory(mixed_token) / "entries" / entry_token
        chunk = directory / "chunks" / f"{index:08d}.chunk"
        if chunk.exists() and chunk.read_bytes() != data:
            raise ApiError(409, "已接收分片与本次内容不符，请重新上传")
        if not chunk.exists():
            storage_guard.ensure_capacity(self.cases.root, len(data))
            chunk.parent.mkdir(parents=True, exist_ok=True)
            atomic_bytes(chunk, data)
            storage_guard.reserve(self.cases.root, len(data))
        chunks = list(chunk.parent.glob("*.chunk"))
        digest = None
        if len(chunks) == chunk_count(entry["size"]):
            digest = self._merge_mixed_entry_chunks(directory, entry["size"], (checksum or "").lower())
        with self.cases.db(write=True) as db:
            if digest:
                db.execute("""UPDATE upload_mixed_entries SET status='uploaded', sha256=?, uploaded_bytes=?,
                              uploaded_chunks=? WHERE token=?""",
                           (digest, entry["size"], chunk_count(entry["size"]), entry_token))
                remaining = db.execute("""SELECT COUNT(*) FROM upload_mixed_entries
                                          WHERE session_token=? AND status='pending'""", (mixed_token,)).fetchone()[0]
                if remaining == 0:
                    db.execute("UPDATE upload_mixed_sessions SET status='uploaded' WHERE token=?", (mixed_token,))
            else:
                db.execute("""UPDATE upload_mixed_entries SET uploaded_bytes=?, uploaded_chunks=?
                              WHERE token=?""",
                           (sum(path.stat().st_size for path in chunks), len(chunks), entry_token))
        if digest:
            for path in chunks:
                with contextlib.suppress(OSError):
                    path.unlink()
        return {"entry": self.public_mixed_entry(self._mixed_entry_row(mixed_token, entry_token), detailed=True)}

    @serialized
    def complete_mixed(self, mixed_token, user):
        session = self._read_mixed(mixed_token, user)
        if session["status"] in ("parsed", "imported"):
            return {"mixed": self.get_mixed(mixed_token, user)}
        if session["status"] not in ("uploading", "uploaded", "problem"):
            raise ApiError(409, "混合合集当前状态不允许解析")
        with self.cases.db() as db:
            rows = db.execute("SELECT * FROM upload_mixed_entries WHERE session_token=? ORDER BY rowid",
                              (mixed_token,)).fetchall()
        if any(row["status"] in ("pending", "uploading") for row in rows):
            raise ApiError(409, "混合合集仍有文件未上传完成")
        directory = self._mixed_directory(mixed_token)
        entries = [{
            "token": row["token"], "relative_path": row["relative_path"], "original_name": row["original_name"],
            "size": row["size"], "status": row["status"], "error": row["error"],
            "path": directory / "entries" / row["token"] / "complete.data",
        } for row in rows]
        staging = directory / "staging"
        try:
            preview = mixed_import.prepare_mixed(
                entries, staging, allowed_extensions=set(recognition.MIME) | {".xlsm"},
                ensure_capacity=lambda incoming: storage_guard.ensure_capacity(self.cases.root, incoming),
                reserve=lambda incoming: storage_guard.reserve(self.cases.root, incoming))
            if preview.get("sheet"):
                sheet_manifest = self._prepare_container_sheet(staging)
                row_count = len(sheet_manifest)
                preview["sheet"]["rows"] = row_count
                preview["summary"]["sheet_rows"] = row_count
                indexed, unmatched = [], []
                for case_index, case in enumerate(preview.get("cases", [])):
                    hit = self._match_sheet_row(sheet_manifest, case["folder_name"])
                    if case["folder_name"] == mixed_import.PENDING_NAME:
                        rank = 10**8 + case_index
                    elif hit is None:
                        rank = 10**7 + case_index
                        unmatched.append(case["folder_name"])
                    else:
                        rank = hit["index"] * 1000 + case_index
                    indexed.append((rank, case))
                preview["cases"] = [case for _, case in sorted(indexed, key=lambda pair: pair[0])]
                if unmatched:
                    preview.setdefault("warnings", []).append(
                        "以下公司分组未匹配到公司地址表，将按目录顺序排号：" + "、".join(unmatched[:5])
                        + (" 等" if len(unmatched) > 5 else ""))
                    preview["summary"]["warnings"] = len(preview["warnings"])
            atomic_bytes(staging / "manifest.json", json.dumps(preview, ensure_ascii=False).encode("utf-8"))
            with self.cases.db(write=True) as db:
                db.execute("""UPDATE upload_mixed_sessions SET status='parsed', error=NULL, preview_json=?
                              WHERE token=?""", (json.dumps(preview, ensure_ascii=False), mixed_token))
        except container_archive.ContainerError as error:
            with contextlib.suppress(OSError):
                shutil.rmtree(staging)
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_mixed_sessions SET status='problem', error=? WHERE token=?",
                           (str(error), mixed_token))
            raise ApiError(422, str(error)) from None
        except ApiError as error:
            with contextlib.suppress(OSError):
                shutil.rmtree(staging)
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_mixed_sessions SET status='problem', error=? WHERE token=?",
                           (error.detail, mixed_token))
            raise
        except Exception:
            with contextlib.suppress(OSError):
                shutil.rmtree(staging)
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_mixed_sessions SET status='problem', error=? WHERE token=?",
                           ("混合合集解析失败，请检查文件格式和内容后重试", mixed_token))
            raise ApiError(422, "混合合集解析失败，请检查文件格式和内容后重试") from None
        return {"mixed": self.get_mixed(mixed_token, user)}

    @serialized
    def update_mixed_preview(self, mixed_token, body, user):
        """确认前调整混合公司分组；只改暂存清单，不触碰业务档案。"""
        session = self._read_mixed(mixed_token, user)
        if session["status"] != "parsed":
            raise ApiError(409, "只有已解析的混合合集预览允许调整分组")
        staging = self._mixed_directory(mixed_token) / "staging"
        manifest_path = staging / "manifest.json"
        try:
            preview = json.loads(manifest_path.read_bytes())
        except (OSError, ValueError):
            raise ApiError(409, "混合合集解析预览已缺失，请重新上传") from None
        cases = body.get("cases") if isinstance(body, dict) else None
        if not isinstance(cases, list) or not cases or len(cases) > MAX_BATCH_CASES:
            raise ApiError(400, f"分组数量需在 1–{MAX_BATCH_CASES} 之间")
        original = {file["token"]: file for case in preview.get("cases", []) for file in case.get("files", [])}
        seen, keys, normalized = set(), set(), []
        for case in cases:
            if not isinstance(case, dict):
                raise ApiError(400, "分组内容无效")
            folder_key, folder_name = case.get("folder_key"), case.get("folder_name")
            tokens = case.get("file_tokens", case.get("files"))
            if (not isinstance(folder_key, str) or not folder_key.strip()
                    or len(folder_key) > 512 or any(ord(char) < 32 or ord(char) == 127 for char in folder_key)
                    or not isinstance(folder_name, str) or not folder_name.strip()
                    or len(folder_name) > 255 or any(ord(char) < 32 or ord(char) == 127 for char in folder_name)
                    or not isinstance(tokens, list) or not tokens):
                raise ApiError(400, "分组名称或文件列表无效")
            folder_key, folder_name = folder_key.strip(), folder_name.strip()
            if folder_key in keys:
                raise ApiError(400, "分组标识重复")
            keys.add(folder_key)
            files = []
            for token_value in tokens:
                if not isinstance(token_value, str) or token_value in seen or token_value not in original:
                    raise ApiError(400, "分组只能移动当前预览中的文件且每份文件必须唯一")
                seen.add(token_value)
                files.append(dict(original[token_value]))
            if len(files) > MAX_FILES:
                raise ApiError(400, f"单个公司分组最多 {MAX_FILES} 份材料")
            total_bytes = sum(int(file.get("size") or 0) for file in files)
            if total_bytes > MAX_TOTAL:
                raise ApiError(400, f"单个公司分组总大小超过 {MAX_TOTAL // 1024**2} MiB 限制")
            normalized.append({"folder_key": folder_key, "folder_name": folder_name,
                               "file_count": len(files), "total_bytes": total_bytes, "files": files})
        if len(seen) != len(original):
            raise ApiError(400, "存在未归入任何公司分组的文件，请完成分组后再保存")
        preview["cases"] = normalized
        preview.setdefault("summary", {})
        preview["summary"]["companies"] = len(normalized)
        preview["summary"]["files"] = sum(case["file_count"] for case in normalized)
        preview["summary"]["total_bytes"] = sum(case["total_bytes"] for case in normalized)
        atomic_bytes(manifest_path, json.dumps(preview, ensure_ascii=False).encode("utf-8"))
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_mixed_sessions SET preview_json=? WHERE token=?",
                       (json.dumps(preview, ensure_ascii=False), mixed_token))
        return {"mixed": self.get_mixed(mixed_token, user)}

    def _create_mixed_batch(self, session, preview, batch_token):
        with self.cases.db() as db:
            existing = db.execute("SELECT token FROM upload_batches WHERE token=?", (batch_token,)).fetchone()
        if existing:
            return
        with self.cases.db(write=True) as db:
            archive_batch_id = case_batches.create(
                db, {"id": session["owner_id"]}, session["batch_name"], session["note"],
                archive_name=session["archive_name"], case_type=session["case_type"])
            day = local_case_store.beijing_day(datetime.now(timezone.utc))
            used = [int(row["case_no"][8:]) for row in db.execute(
                "SELECT case_no FROM cases WHERE case_no >= ? AND case_no < ?",
                (day + "00", day + ":")) if re.fullmatch(r"[0-9]{2,4}", row["case_no"][8:])]
            base = max(used, default=0)
            db.execute("""INSERT INTO upload_batches(token,owner_id,case_type,note,status,source,source_name,
                                                     created_at,expires_at,number_base,archive_batch_id)
                          VALUES (?,?,?,?, 'uploading', 'mixed', ?, ?, ?, ?, ?)""",
                       (batch_token, session["owner_id"], session["case_type"], session["note"],
                        session["root_name"], iso_now(), time.time() + BATCH_TTL, base, archive_batch_id))
            sheet = preview.get("sheet")
            if sheet:
                db.execute("""INSERT INTO upload_sheets(token,batch_token,original_name,size,status)
                              VALUES (?,?,?,?,'uploading')""",
                           (token(), batch_token, sheet["original_name"], sheet["size"]))
            for case in preview.get("cases", []):
                group_token = token()
                db.execute("""INSERT INTO upload_groups(token,batch_token,folder_key,folder_name,status)
                              VALUES (?,?,?,?, 'uploading')""",
                           (group_token, batch_token, case["folder_key"], case["folder_name"]))
                db.executemany("""INSERT INTO upload_files(token,group_token,original_name,relative_path,
                                                              origin_path,size,status,error,sha256)
                                  VALUES (?,?,?,?,?,?,?,?,?)""",
                               [(file["token"], group_token, file["original_name"], file["relative_path"],
                                 file.get("origin_path") or file["relative_path"], file["size"],
                                 "problem" if file["status"] == "problem" else "pending",
                                 file.get("error"), file.get("sha256")) for file in case["files"]])

    def _hydrate_mixed_batch(self, session_token, session, preview, batch_token):
        staging = self._mixed_directory(session_token) / "staging"
        with self.cases.db() as db:
            rows = db.execute("""SELECT f.token, f.status FROM upload_files f
                                 JOIN upload_groups g ON g.token=f.group_token
                                 WHERE g.batch_token=?""", (batch_token,)).fetchall()
        status_by_token = {row["token"]: row["status"] for row in rows}
        moved = []
        for case in preview.get("cases", []):
            for file in case.get("files", []):
                if file.get("status") == "problem":
                    continue
                file_token = file["token"]
                if status_by_token.get(file_token) in ("uploaded", "finalized"):
                    continue
                source = staging / "members" / f"{file_token}.data"
                target = self.root / batch_token / file_token / "complete.data"
                if not target.exists():
                    if not source.is_file():
                        raise ApiError(409, "混合合集暂存材料缺失，请重新解析")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(source, target)
                actual = file_sha256(target)
                if actual != file["sha256"]:
                    raise ApiError(409, "混合合集材料摘要变化，请重新解析")
                moved.append((file_token, actual, int(file["size"])))
        if moved:
            with self.cases.db(write=True) as db:
                for file_token, digest, size in moved:
                    db.execute("""UPDATE upload_files SET status='uploaded', sha256=?, uploaded_bytes=?, uploaded_chunks=?
                                  WHERE token=? AND status='pending'""",
                               (digest, size, chunk_count(size), file_token))
        sheet = preview.get("sheet")
        if sheet:
            source_sheet = staging / "sheet"
            target_sheet = self._sheet_directory(batch_token)
            if not target_sheet.exists():
                if not source_sheet.exists():
                    raise ApiError(409, "混合合集地址表暂存结果缺失，请重新解析")
                source_sheet.replace(target_sheet)
            if not (target_sheet / "rows.json").is_file():
                raise ApiError(409, "混合合集地址表解析结果缺失，请重新解析")
            with self.cases.db(write=True) as db:
                db.execute("""UPDATE upload_sheets SET status='parsed', error=NULL, sha256=?, uploaded_bytes=?, uploaded_chunks=?
                              WHERE batch_token=?""",
                           (sheet["sha256"], sheet["size"], chunk_count(sheet["size"]), batch_token))

    @serialized
    def confirm_mixed(self, mixed_token, user):
        session = self._read_mixed(mixed_token, user)
        if session["status"] == "imported" and session["batch_token"]:
            return self.get(session["batch_token"], user)
        if session["status"] != "parsed":
            raise ApiError(409, "请先完成混合合集解析并确认预览")
        staging = self._mixed_directory(mixed_token) / "staging"
        manifest_path = staging / "manifest.json"
        try:
            preview = json.loads(manifest_path.read_bytes())
        except (OSError, ValueError):
            raise ApiError(409, "混合合集解析预览已缺失，请重新上传") from None
        cases = preview.get("cases") or []
        if not cases or len(cases) > MAX_BATCH_CASES:
            raise ApiError(400, f"分组数量需在 1–{MAX_BATCH_CASES} 之间")
        names, keys, total_files = {}, set(), 0
        for case in cases:
            key = str(case.get("folder_key") or "").strip()
            name = str(case.get("folder_name") or "").strip()
            files = case.get("files") or []
            if (not key or key in keys or not name or len(name) > 255
                    or any(ord(char) < 32 or ord(char) == 127 for char in name) or not files):
                raise ApiError(400, "混合合集存在无效公司分组")
            keys.add(key)
            normalized_name = company_sheet.normalize_name(name)
            if normalized_name in names:
                raise ApiError(409, "存在同名公司分组，请先在预览中合并或改名：" + name)
            names[normalized_name] = name
            if len(files) > MAX_FILES:
                raise ApiError(400, f"公司分组「{name}」超过每公司 {MAX_FILES} 份材料")
            if sum(int(file.get("size") or 0) for file in files) > MAX_TOTAL:
                raise ApiError(400, f"公司分组「{name}」总大小超过 {MAX_TOTAL // 1024**2} MiB 限制")
            total_files += len(files)
        if total_files > MAX_BATCH_FILES:
            raise ApiError(400, f"每批最多 {MAX_BATCH_FILES:,} 份材料")
        batch_token = session["batch_token"] or token()
        if not session["batch_token"]:
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_mixed_sessions SET batch_token=? WHERE token=?", (batch_token, mixed_token))
        self._create_mixed_batch(session, preview, batch_token)
        self._hydrate_mixed_batch(mixed_token, session, preview, batch_token)
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_mixed_sessions SET status='imported', imported_at=? WHERE token=?",
                       (iso_now(), mixed_token))
        with contextlib.suppress(OSError):
            self._discard_mixed(mixed_token)
        return self.get(batch_token, user)

    @serialized
    def cancel_mixed(self, mixed_token, user):
        session = self._read_mixed(mixed_token, user)
        if session["status"] == "imported":
            raise ApiError(409, "已导入批次的混合合集不能取消")
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_mixed_sessions SET status='cancelled' WHERE token=?", (mixed_token,))
        with contextlib.suppress(OSError):
            self._discard_mixed(mixed_token)
        return {"mixed": self.get_mixed(mixed_token, user)}

    @serialized
    def delete_mixed(self, mixed_token, user):
        session = self._read_mixed(mixed_token, user)
        with self.cases.db(write=True) as db:
            db.execute("DELETE FROM upload_mixed_sessions WHERE token=?", (session["token"],))
        with contextlib.suppress(OSError):
            self._discard_mixed(session["token"])
        return {"deleted": True}

    # ---- 分片接收 -------------------------------------------------------------

    def _file(self, batch_token, file_token):
        with self.cases.db() as db:
            row = db.execute("""SELECT f.*, g.batch_token AS batch FROM upload_files f
                                JOIN upload_groups g ON g.token=f.group_token WHERE f.token=?""",
                             (file_token,)).fetchone()
        if row is None or row["batch"] != batch_token:
            raise ApiError(404, "上传文件不存在")
        return row

    @serialized
    def file_state(self, batch_token, file_token, user):
        self._read(batch_token, user)
        return {"file": self.public_file(self._file(batch_token, file_token), detailed=True)}

    @serialized
    def put_chunk(self, batch_token, file_token, index, data, checksum, user):
        # 统一走 _read：归属、权限与批次过期（含过期落盘与清理）只在一处判定。
        # 过期批次不再接收分片；有效批次的正常续传与幂等重试保持不变。
        batch = self._read(batch_token, user)
        if batch["status"] not in ACTIVE_BATCH:
            raise ApiError(409, "批次当前状态不允许继续上传")
        with self.cases.db() as db:
            file = db.execute("""SELECT f.*, g.batch_token AS batch FROM upload_files f
                                JOIN upload_groups g ON g.token=f.group_token
                                WHERE f.token=? AND g.batch_token=?""", (file_token, batch_token)).fetchone()
        if file is None:
            raise ApiError(404, "上传文件不存在")
        if file["status"] == "uploaded":
            # 分片齐全时就地合并后，同一分片的重复提交（网络重试）保持幂等；
            # 幂等返回同样先验证序号、完整长度与 SHA256，再比对已接收内容，
            # 非法请求不因文件已上传而绕过校验。已终结/跳过等其他终态不允许继续上传。
            if type(index) is not int or index < 0 or index >= chunk_count(file["size"]):
                raise ApiError(404, "分片序号无效")
            expected = min(CHUNK_SIZE, file["size"] - index * CHUNK_SIZE)
            if len(data) != expected:
                raise ApiError(400, "分片大小不正确")
            if sha256(data).hexdigest() != (checksum or "").lower():
                raise ApiError(400, "分片 SHA256 校验失败")
            received = (self.root / batch_token / file_token / "complete.data").read_bytes()
            start = index * CHUNK_SIZE
            if received[start:start + len(data)] == data:
                with self.cases.db() as db:
                    fresh = db.execute("""SELECT f.*, g.batch_token AS batch FROM upload_files f
                                          JOIN upload_groups g ON g.token=f.group_token WHERE f.token=?""",
                                        (file_token,)).fetchone()
                return {"file": self.public_file(fresh, detailed=True)}
            raise ApiError(409, "已接收分片与本次内容不符，请核对原目录")
        if file["status"] in READY:
            raise ApiError(409, "文件当前状态不允许继续上传")
        if type(index) is not int or index < 0 or index >= chunk_count(file["size"]):
            raise ApiError(404, "分片序号无效")
        expected = min(CHUNK_SIZE, file["size"] - index * CHUNK_SIZE)
        if len(data) != expected:
            raise ApiError(400, "分片大小不正确")
        if sha256(data).hexdigest() != (checksum or "").lower():
            raise ApiError(400, "分片 SHA256 校验失败")
        chunk = self.root / batch["token"] / file_token / f"{index:08d}.chunk"
        if chunk.exists() and chunk.read_bytes() != data:
            raise ApiError(409, "已接收分片与本次内容不符，请核对原目录")
        if not chunk.exists():
            storage_guard.ensure_capacity(self.cases.root, len(data))
            chunk.parent.mkdir(parents=True, exist_ok=True)
            atomic_bytes(chunk, data)
            storage_guard.reserve(self.cases.root, len(data))
        chunks = list(chunk.parent.glob("*.chunk"))
        # 分片已齐全时就地合并为 complete.data：省去独立 complete 往返与二次哈希，
        # 进度与状态在同一事务里提交。单分片直接改名并复用已验证哈希。
        digest = None
        if len(chunks) == chunk_count(file["size"]):
            digest = self._merge_chunks(self.root / batch["token"] / file_token, chunks,
                                         file["size"], verified=(checksum or "").lower())
        with self.cases.db(write=True) as db:
            if digest:
                db.execute("""UPDATE upload_files SET status='uploaded', sha256=?, uploaded_bytes=?,
                              uploaded_chunks=? WHERE token=?""",
                           (digest, file["size"], chunk_count(file["size"]), file_token))
            else:
                db.execute("UPDATE upload_files SET uploaded_bytes=?, uploaded_chunks=? WHERE token=?",
                           (sum(part.stat().st_size for part in chunks), len(chunks), file_token))
        if digest:
            for path in chunks:
                with contextlib.suppress(OSError):
                    path.unlink()
        with self.cases.db() as db:
            fresh = db.execute("""SELECT f.*, g.batch_token AS batch FROM upload_files f
                                  JOIN upload_groups g ON g.token=f.group_token WHERE f.token=?""", (file_token,)).fetchone()
        return {"file": self.public_file(fresh, detailed=True)}

    def _merge_chunks(self, directory, chunks, size, verified=None):
        """分片齐全后合并为 complete.data，返回整档哈希（单分片复用已验证哈希）。"""
        indexes = sorted(int(path.name.split(".")[0]) for path in chunks)
        target = directory / "complete.data"
        if len(indexes) == 1 and verified:
            os.replace(directory / f"{indexes[0]:08d}.chunk", target)
            return verified
        data = b"".join((directory / f"{index:08d}.chunk").read_bytes() for index in indexes)
        if len(data) != size:
            raise ApiError(409, "合并材料大小不一致，请重新核对原文件")
        atomic_bytes(target, data)
        return sha256(data).hexdigest()

    @serialized
    def complete(self, batch_token, file_token, user):
        # 所有返回路径（含已上传的快速返回）都先做统一的批次归属与权限校验。
        batch = self._read(batch_token, user)
        with self.cases.db() as db:
            file = db.execute("""SELECT f.*, g.batch_token AS batch FROM upload_files f
                                JOIN upload_groups g ON g.token=f.group_token
                                WHERE f.token=? AND g.batch_token=?""", (file_token, batch_token)).fetchone()
        if file is None:
            raise ApiError(404, "上传文件不存在")
        if file["status"] == "uploaded":
            return {"file": self.public_file(file, detailed=True)}
        if file["status"] in READY:
            return self.file_state(batch["token"], file_token, user)
        if batch["status"] not in ACTIVE_BATCH:
            raise ApiError(409, "批次当前状态不允许继续上传")
        directory = self.root / batch["token"] / file_token
        chunks = list(directory.glob("*.chunk"))
        if len(chunks) != chunk_count(file["size"]):
            raise ApiError(409, "文件分片尚未上传完整")
        digest = self._merge_chunks(directory, chunks, file["size"])
        with self.cases.db(write=True) as db:
            db.execute("""UPDATE upload_files SET status='uploaded', sha256=?, uploaded_bytes=?, uploaded_chunks=?
                          WHERE token=?""", (digest, file["size"], chunk_count(file["size"]), file_token))
        for path in chunks:
            with contextlib.suppress(OSError):
                path.unlink()
        with self.cases.db() as db:
            fresh = db.execute("""SELECT f.*, g.batch_token AS batch FROM upload_files f
                                  JOIN upload_groups g ON g.token=f.group_token WHERE f.token=?""", (file_token,)).fetchone()
        return {"file": self.public_file(fresh, detailed=True)}

    # ---- 公司地址表 -----------------------------------------------------------

    def _sheet_directory(self, batch_token):
        return self.root / batch_token / "sheet"

    @serialized
    def put_sheet_chunk(self, batch_token, index, data, checksum, user):
        batch = self._read(batch_token, user)
        if batch["status"] not in ACTIVE_BATCH:
            raise ApiError(409, "批次当前状态不允许继续上传")
        sheet = self._sheet_row(batch_token)
        if sheet is None:
            raise ApiError(404, "公司地址表不存在")
        directory = self._sheet_directory(batch_token)
        if sheet["status"] == "uploaded":
            # 与材料分片一致：重复提交先完整校验，再比对已接收内容保持幂等。
            if type(index) is not int or index < 0 or index >= chunk_count(sheet["size"]):
                raise ApiError(404, "分片序号无效")
            expected = min(CHUNK_SIZE, sheet["size"] - index * CHUNK_SIZE)
            if len(data) != expected:
                raise ApiError(400, "分片大小不正确")
            if sha256(data).hexdigest() != (checksum or "").lower():
                raise ApiError(400, "分片 SHA256 校验失败")
            received = (directory / "complete.data").read_bytes()
            start = index * CHUNK_SIZE
            if received[start:start + len(data)] == data:
                return {"sheet": self.public_sheet(sheet, detailed=True)}
            raise ApiError(409, "已接收分片与本次内容不符，请核对原文件")
        if sheet["status"] in ("parsed", "problem"):
            raise ApiError(409, "公司地址表已处理完成，不能再继续上传")
        if type(index) is not int or index < 0 or index >= chunk_count(sheet["size"]):
            raise ApiError(404, "分片序号无效")
        expected = min(CHUNK_SIZE, sheet["size"] - index * CHUNK_SIZE)
        if len(data) != expected:
            raise ApiError(400, "分片大小不正确")
        if sha256(data).hexdigest() != (checksum or "").lower():
            raise ApiError(400, "分片 SHA256 校验失败")
        chunk = directory / f"{index:08d}.chunk"
        if chunk.exists() and chunk.read_bytes() != data:
            raise ApiError(409, "已接收分片与本次内容不符，请核对原文件")
        if not chunk.exists():
            storage_guard.ensure_capacity(self.cases.root, len(data))
            directory.mkdir(parents=True, exist_ok=True)
            atomic_bytes(chunk, data)
            storage_guard.reserve(self.cases.root, len(data))
        chunks = list(directory.glob("*.chunk"))
        digest = None
        if len(chunks) == chunk_count(sheet["size"]):
            digest = self._merge_chunks(directory, chunks, sheet["size"], verified=(checksum or "").lower())
        with self.cases.db(write=True) as db:
            if digest:
                db.execute("""UPDATE upload_sheets SET status='uploaded', sha256=?, uploaded_bytes=?,
                              uploaded_chunks=? WHERE token=?""",
                           (digest, sheet["size"], chunk_count(sheet["size"]), sheet["token"]))
            else:
                db.execute("UPDATE upload_sheets SET uploaded_bytes=?, uploaded_chunks=? WHERE token=?",
                           (sum(part.stat().st_size for part in chunks), len(chunks), sheet["token"]))
        if digest:
            for path in chunks:
                with contextlib.suppress(OSError):
                    path.unlink()
        # 用最新状态返回详细分片回执：合并完成时前端按全部分片完成处理。
        return {"sheet": self.public_sheet(self._sheet_row(batch_token), detailed=True)}

    def sheet_state(self, batch_token, user):
        """断点续传查询：返回带 completed/missing_chunks 的地址表状态。"""
        self._read(batch_token, user)
        sheet = self._sheet_row(batch_token)
        if sheet is None:
            raise ApiError(404, "公司地址表不存在")
        return self.public_sheet(sheet, detailed=True)

    @serialized
    def complete_sheet(self, batch_token, user):
        """分片齐全后合并并解析地址表；解析在 complete 里完成，档案编号顺序依赖它。"""
        batch = self._read(batch_token, user)
        sheet = self._sheet_row(batch_token)
        if sheet is None:
            raise ApiError(404, "公司地址表不存在")
        directory = self._sheet_directory(batch_token)
        if sheet["status"] == "uploading":
            if batch["status"] not in ACTIVE_BATCH:
                raise ApiError(409, "批次当前状态不允许继续上传")
            chunks = list(directory.glob("*.chunk"))
            if len(chunks) != chunk_count(sheet["size"]):
                raise ApiError(409, "公司地址表分片尚未上传完整")
            digest = self._merge_chunks(directory, chunks, sheet["size"])
            with self.cases.db(write=True) as db:
                db.execute("""UPDATE upload_sheets SET status='uploaded', sha256=?, uploaded_bytes=?,
                              uploaded_chunks=? WHERE token=?""",
                           (digest, sheet["size"], chunk_count(sheet["size"]), sheet["token"]))
            for path in chunks:
                with contextlib.suppress(OSError):
                    path.unlink()
            sheet = self._sheet_row(batch_token)
        if sheet["status"] in ("parsed", "problem"):
            return {"sheet": self.public_sheet(sheet, detailed=True)}
        if sheet["status"] != "uploaded":
            raise ApiError(409, "公司地址表当前状态不允许解析")
        try:
            rows = company_sheet.parse((directory / "complete.data").read_bytes())
        except company_sheet.SheetError as error:
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_sheets SET status='problem', error=? WHERE token=?",
                           (str(error), sheet["token"]))
            raise ApiError(422, "公司地址表解析失败：" + str(error)) from None
        except OSError:
            with self.cases.db(write=True) as db:
                db.execute("UPDATE upload_sheets SET status='problem', error=? WHERE token=?",
                           ("已接收文件缺失，请重新上传", sheet["token"]))
            raise ApiError(409, "公司地址表已接收文件缺失，请重新上传") from None
        # 截图 OCR 交叉验证：与表头列位矛盾时在行告警里标注疑似错位。
        # OCR 不可用时验证静默跳过，不阻塞解析。
        cache_path = self.root / "sheet-classification.json"
        cache = {}
        if cache_path.exists():
            with contextlib.suppress(OSError, ValueError):
                cache = json.loads(cache_path.read_text(encoding="utf-8"))
        sheet_image_classifier.verify_rows(self.cases.ocr, rows, cache)
        with contextlib.suppress(OSError):
            atomic_bytes(cache_path, json.dumps(cache, ensure_ascii=False).encode("utf-8"))
        media = directory / "media"
        media.mkdir(exist_ok=True)
        manifest = []
        for row in rows:
            images = {}
            for kind, (member, blob) in row.images.items():
                filename = f"row{row.index:03d}-{kind}{PurePosixPath(member).suffix.lower()}"
                atomic_bytes(media / filename, blob)
                images[kind] = {"file": filename, "sha256": row.image_digests[kind]}
            manifest.append({"index": row.index, "company": row.company,
                             "officer": row.officer, "images": images,
                             "credit_score": row.credit_score,
                             "address": row.address, "phone": row.phone,
                             "email": row.email, "password": row.password,
                             "state_password": row.state_password,
                             "price": row.price, "agent": row.agent,
                             "warnings": row.warnings})
        atomic_bytes(directory / "rows.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_sheets SET status='parsed', error=NULL WHERE token=?", (sheet["token"],))
        return {"sheet": self.public_sheet(self._sheet_row(batch_token), detailed=True), "rows": len(manifest)}

    def _require_parsed_sheet(self, batch_token):
        sheet = self._sheet_row(batch_token)
        if sheet is None or sheet["status"] != "parsed":
            raise ApiError(409, "请先上传「公司地址表」并完成解析：材料目录与地址表都传齐才能建档分析")
        try:
            return json.loads((self._sheet_directory(batch_token) / "rows.json").read_bytes())
        except (OSError, ValueError):
            raise ApiError(409, "公司地址表解析结果缺失，请重新上传地址表") from None

    @staticmethod
    def _match_sheet_row(rows, folder_name):
        """目录名按法人名（其次公司名）对齐表格行；兼容日期序号前缀和破折号。"""
        keys = [company_sheet.normalize_name(folder_name or "")]
        stripped = re.sub(r"^\d{8,12}[\s._-]*", "", folder_name or "")
        if stripped and stripped != folder_name:
            keys.append(company_sheet.normalize_name(stripped))
        officers, companies = {}, {}
        for row in rows:
            if row.get("officer"):
                officers.setdefault(company_sheet.normalize_name(row["officer"]), row)
            if row.get("company"):
                companies.setdefault(company_sheet.normalize_name(row["company"]), row)
        for key in keys:
            hit = officers.get(key) or companies.get(key)
            if hit is not None:
                return hit
        return None

    def _materialize_sheet_images(self, batch_token, group_token, case_no):
        """把暂存的表格截图移交档案目录；终结回执丢失重试时也保持幂等。"""
        stage = self._sheet_directory(batch_token) / ("stage-" + group_token)
        if not stage.exists():
            return
        target = self.cases.sheet_image_dir(case_no)
        target.mkdir(parents=True, exist_ok=True)
        for path in stage.iterdir():
            os.replace(path, target / path.name)
        stage.rmdir()

    @serialized
    def skip(self, batch_token, file_token, reason, user):
        batch = self._read(batch_token, user)
        if batch["status"] not in ACTIVE_BATCH:
            raise ApiError(409, "批次当前状态不允许继续上传")
        file = self._file(batch["token"], file_token)
        if file["status"] in ("uploaded", "finalized"):
            raise ApiError(409, "已完成文件不能跳过")
        error = (reason if isinstance(reason, str) else "")[:200] or "上传失败，已跳过"
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_files SET status='skipped', error=? WHERE token=?", (error, file_token))
        with contextlib.suppress(OSError):
            self._discard_chunks(batch["token"], file_token)
        return self.file_state(batch["token"], file_token, user)

    def _discard_chunks(self, batch_token, file_token):
        directory = self.root / batch_token / file_token
        if directory.exists():
            for path in directory.iterdir():
                path.unlink()
            directory.rmdir()

    # ---- 终结与取消 -----------------------------------------------------------

    @serialized
    def finalize(self, batch_token, group_token, user):
        batch = self._read(batch_token, user)
        if batch["archive_batch_id"] is None:
            with self.cases.db(write=True) as db:
                archive_batch_id = case_batches.create(
                    db, {"id": batch["owner_id"]}, "", batch["note"],
                    case_type=batch["case_type"])
                db.execute("UPDATE upload_batches SET archive_batch_id=? WHERE token=?",
                           (archive_batch_id, batch_token))
            batch["archive_batch_id"] = archive_batch_id
        with self.cases.db() as db:
            group = db.execute("SELECT * FROM upload_groups WHERE token=? AND batch_token=?",
                               (group_token, batch["token"])).fetchone()
            files = db.execute("SELECT * FROM upload_files WHERE group_token=? ORDER BY rowid",
                               (group_token,)).fetchall()
        if group is None:
            raise ApiError(404, "批量上传文件夹不存在")
        issues = [{"name": file["original_name"], "reason": file["error"]} for file in files if file["status"] in ISSUE]
        if group["status"] == "queued":
            self._clean_finalized(batch_token, files)
            self._materialize_sheet_images(batch_token, group_token, group["case_no"])
            return self._receipt(group["case_no"], issues)
        if batch["status"] not in ACTIVE_BATCH:
            raise ApiError(409, "批次当前状态不允许创建档案")
        if not all(file["status"] in READY for file in files):
            raise ApiError(409, "文件夹内仍有文件未上传完成")
        good = [file for file in files if file["status"] == "uploaded"]
        if not good:
            raise ApiError(409, "该公司没有可入库的材料（全部为空或已跳过），请补充后重试")
        # 普通文件夹批次必须上传公司地址表；单文件容器和文件夹合集可没有地址表，
        # 此时按公司目录顺序排号，并把公司目录内标准命名的截图补作档案截图。
        source = batch.get("source") or "folder"
        is_container = source == "container"
        is_collection = source == "collection"
        is_mixed = source == "mixed"
        has_sheet = self._sheet_row(batch["token"]) is not None
        sheet_entry = None
        if has_sheet or not (is_container or is_collection or is_mixed):
            sheet_rows = self._require_parsed_sheet(batch["token"])
            sheet_entry = self._match_sheet_row(sheet_rows, group["folder_name"])
            if sheet_entry is None and not is_mixed:
                raise ApiError(409, "公司地址表中没有匹配「" + group["folder_name"] +
                               "」的行（按法人名或公司名对齐），请核对目录名与地址表后重试")
        sheet_images = []
        stage = self._sheet_directory(batch["token"]) / ("stage-" + group_token)
        stage.mkdir(parents=True, exist_ok=True)
        if sheet_entry is not None:
            for slot, image in sheet_entry["images"].items():
                kind = company_sheet.image_kind(slot)
                data = (self._sheet_directory(batch["token"]) / "media" / image["file"]).read_bytes()
                if sha256(data).hexdigest() != image["sha256"]:
                    raise ApiError(409, "公司地址表截图「" + image["file"] + "」摘要不一致，请重新上传地址表")
                ordinal = slot[len(kind):].lstrip("_")
                name = SHEET_IMAGE_LABELS[kind] + ordinal + PurePosixPath(image["file"]).suffix.lower()
                atomic_bytes(stage / name, data)
                sheet_images.append((kind, name, image["sha256"]))
        if is_container or is_collection or is_mixed:
            present_kinds = {kind for kind, _, _ in sheet_images}
            for file in good:
                suffix = PurePosixPath(file["original_name"]).suffix.lower()
                if suffix not in container_archive.IMAGE_SUFFIXES:
                    continue
                kind = sorting_attachments.sheet_kind_from_filename(file["original_name"])
                if not kind or kind in present_kinds:
                    continue
                data = (self.root / batch_token / file["token"] / "complete.data").read_bytes()
                if sha256(data).hexdigest() != file["sha256"]:
                    raise ApiError(409, "截图材料摘要变化，请重新核对该公司文件")
                name = SHEET_IMAGE_LABELS[kind] + suffix
                atomic_bytes(stage / name, data)
                sheet_images.append((kind, name, file["sha256"]))
                present_kinds.add(kind)
        # 列自适应解析的告警（列漂移回退、缺图等）写进档案备注，提醒人工核对截图。
        sheet_warnings = "；".join((sheet_entry or {}).get("warnings") or [])
        if is_container:
            source_note = "来源容器：" + batch.get("source_name", "") + "；" if batch.get("source_name") else ""
        elif is_collection:
            source_note = ("来源文件夹合集：" + batch.get("source_name", "") + "；"
                           if batch.get("source_name") else "来源文件夹合集；")
        elif is_mixed:
            source_note = ("来源混合合集：" + batch.get("source_name", "") + "；"
                           if batch.get("source_name") else "来源混合合集；")
        else:
            source_note = ""
        note = "；".join(filter(None, [
            batch["note"], source_note + "来源文件夹：" + group["folder_name"],
            issues and "资料问题：" + "、".join(f"{item['name']}（{item['reason']}）" for item in issues),
            sheet_warnings and "地址表告警：" + sheet_warnings]))[:3000]
        materials = []
        for file in good:
            path = self.root / batch_token / file["token"] / "complete.data"
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                raise ApiError(409, "已接收材料缺失，请重新核对该公司文件") from None
            if sha256(data).hexdigest() != file["sha256"]:
                raise ApiError(409, "已接收材料摘要变化，请重新核对该公司文件")
            materials.append((file["original_name"], data))
        if sheet_entry is not None and not is_mixed:
            number_hint = batch["number_base"] + sheet_entry["index"] + 1
        else:
            with self.cases.db() as db:
                ordinal = db.execute(
                    """SELECT COUNT(*) FROM upload_groups
                       WHERE batch_token=? AND rowid < (SELECT rowid FROM upload_groups WHERE token=?)""",
                    (batch_token, group_token)).fetchone()[0]
            number_hint = batch["number_base"] + ordinal + 1

        def link(db, number):
            self._link(db, batch_token, group_token, number)
            if sheet_entry is not None or sheet_images:
                self.cases.attach_company_sheet(db, number, sheet_images,
                                                str((sheet_entry or {}).get("credit_score") or ""),
                                                contact=sheet_entry)

        result = self.cases.store_upload(
            {**user, "id": batch["owner_id"]}, materials, kind=batch["case_type"], note=note,
            batch_group=group_token, link_batch=link,
            batch_id=batch["archive_batch_id"],
            number_hint=number_hint,
            source_paths=[file["relative_path"] for file in good],
            rejected=[(file["original_name"], file["relative_path"], file["error"]) for file in files if file["status"] in ISSUE])
        # 截图先暂存在批次目录，建档成功后移交档案目录；失败重试走 queued 分支补移交。
        self._materialize_sheet_images(batch_token, group_token, result["case"]["case_no"])
        # 已提交的关联就是终结回执。清理失败或响应中断可以安全重试。
        self._clean_finalized(batch_token, good)
        # 地址表告警（列漂移回退、截图疑似错位）单独回执，前端在该公司行里展示。
        sheet_alerts = [{"name": "地址表", "reason": warning}
                        for warning in (sheet_entry or {}).get("warnings") or []]
        return self._receipt(result["case"]["case_no"], issues + sheet_alerts, result["job"])

    @staticmethod
    def _link(db, batch_token, group_token, case_no):
        changed = db.execute("""UPDATE upload_groups SET case_no=?, status='queued' WHERE token=? AND batch_token=?
                             AND case_no IS NULL AND EXISTS (SELECT 1 FROM upload_batches
                             WHERE token=? AND status='uploading')""", (case_no, group_token, batch_token, batch_token))
        if not changed.rowcount:
            raise ApiError(409, "批次已取消或该公司已终结")
        db.execute("UPDATE upload_files SET status='finalized' WHERE group_token=? AND status='uploaded'", (group_token,))
        if db.execute("SELECT 1 FROM upload_groups WHERE batch_token=? AND status!='queued'", (batch_token,)).fetchone() is None:
            db.execute("UPDATE upload_batches SET status='completed' WHERE token=?", (batch_token,))

    @staticmethod
    def _receipt(case_no, issues, job=None):
        return {"status": "queued", "case_no": case_no, "job": job, "file_issues": issues,
                "skipped_files": [item["name"] for item in issues if item["name"] != "地址表"]}

    def _clean_finalized(self, batch_token, files):
        for file in files:
            with contextlib.suppress(OSError):
                self._discard_chunks(batch_token, file["token"])

    @serialized
    def cancel(self, batch_token, user):
        batch = self._read(batch_token, user)
        if batch["status"] == "completed":
            raise ApiError(409, "已完成批次不能取消")
        with self.cases.db(write=True) as db:
            db.execute("UPDATE upload_batches SET status='cancelled' WHERE token=?", (batch["token"],))
            db.execute("UPDATE upload_groups SET status='cancelled' WHERE batch_token=? AND status!='queued'",
                       (batch["token"],))
        with contextlib.suppress(OSError):
            self._discard(batch["token"])
        return self.get(batch["token"], user, include_files=False)

    @serialized
    def delete(self, batch_token, user):
        """删除批次记录与未完成分片（级联清空组/文件/地址表行）；已创建的档案不受影响。"""
        batch = self._read(batch_token, user)
        with self.cases.db(write=True) as db:
            db.execute("DELETE FROM upload_batches WHERE token=?", (batch["token"],))
        with contextlib.suppress(OSError):
            self._discard(batch["token"])
        return {"deleted": True}

    def delete_many(self, batch_tokens, user):
        """批量删除批次记录：逐条走单条删除校验，跳过不存在/无权的批次并逐条返回结果。"""
        tokens = list(dict.fromkeys(token for token in batch_tokens if isinstance(token, str)))
        if not tokens:
            raise ApiError(400, "请先选择要删除的批次")
        deleted, missing = [], []
        for token in tokens:
            try:
                self.delete(token, user)
            except ApiError as failure:
                missing.append({"token": token, "reason": failure.detail})
            else:
                deleted.append(token)
        return {"deleted": deleted, "missing": missing}

    def _discard(self, batch_token):
        directory = self.root / batch_token
        if not directory.exists():
            return
        # 公司地址表会带 media/ 嵌套目录，统一按任意深度递归清理。
        for file in directory.iterdir():
            if file.is_dir():
                shutil.rmtree(file)
            else:
                file.unlink()
        directory.rmdir()


def _iso(epoch):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()
