"""隔离识别的 SQLite、原件和持久任务队列，由本地 API 调用。

档案、文档和任务均按会话归属查找。Worker 池在事务内原子认领任务，
每个并行 Worker 使用独立 OCR 实例；重试沿用档案与任务编号。OCR 缓存、
字段结果和人工复核分别保存，重启可恢复。
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import pbkdf2_hmac, sha256
from pathlib import Path, PurePosixPath
import hmac
import json
import re
import secrets
import sqlite3
from threading import Event, Thread, local
import time
import uuid

from backend.app import audit as audit_log, storage_guard
from backend.app.permissions import case_scope, effective_permissions, has_permission
from backend.app.services import (
    address_scheduler, case_requirements, demo, local_recognition as recognition, role_policy,
    sorting_attachments,
)

# Increment only when a schema change requires a migration checkpoint. Store startup
# applies every idempotent DDL migration before stamping this version.
SCHEMA_VERSION = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE, secret TEXT, role TEXT NOT NULL DEFAULT 'user',
  display_name TEXT, status TEXT NOT NULL DEFAULT 'active', created_at TEXT,
  approved_by INTEGER REFERENCES accounts, approved_at TEXT, last_login_at TEXT,
  failed_logins INTEGER NOT NULL DEFAULT 0, locked_until REAL);
CREATE TABLE IF NOT EXISTS invite_codes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, code_hash TEXT UNIQUE NOT NULL, role TEXT NOT NULL,
  created_by INTEGER NOT NULL REFERENCES accounts, created_at REAL NOT NULL,
  expires_at REAL NOT NULL, used_by INTEGER REFERENCES accounts, used_at REAL, revoked_at REAL);
CREATE TABLE IF NOT EXISTS account_permissions (
  account_id INTEGER NOT NULL REFERENCES accounts, permission TEXT NOT NULL,
  granted INTEGER NOT NULL, PRIMARY KEY(account_id,permission));
CREATE TABLE IF NOT EXISTS audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER REFERENCES accounts,
  actor_username TEXT NOT NULL, target_account_id INTEGER REFERENCES accounts,
  case_no TEXT, resource TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
  before_json TEXT, after_json TEXT, outcome TEXT NOT NULL DEFAULT 'success',
  created_at REAL NOT NULL, ip TEXT);
CREATE INDEX IF NOT EXISTS audit_logs_created ON audit_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS audit_logs_actor ON audit_logs(actor_id,created_at DESC);
CREATE INDEX IF NOT EXISTS audit_logs_target ON audit_logs(target_account_id,created_at DESC);
CREATE INDEX IF NOT EXISTS audit_logs_case ON audit_logs(case_no,created_at DESC);
CREATE TABLE IF NOT EXISTS role_policy_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, version INTEGER NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'published', effective_at TEXT NOT NULL,
  created_by INTEGER REFERENCES accounts, created_at TEXT NOT NULL,
  published_by INTEGER REFERENCES accounts, published_at TEXT);
CREATE TABLE IF NOT EXISTS role_policy_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT, version_id INTEGER NOT NULL REFERENCES role_policy_versions,
  state TEXT NOT NULL, company_type TEXT NOT NULL,
  responsible_roles_json TEXT NOT NULL, review_roles_json TEXT NOT NULL,
  ignored_roles_json TEXT NOT NULL, inactive_action TEXT NOT NULL,
  terminal_action TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  UNIQUE(version_id,state,company_type));
CREATE INDEX IF NOT EXISTS role_policy_entries_version
  ON role_policy_entries(version_id,active,state,company_type);
CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id INTEGER REFERENCES accounts, expiry REAL);
CREATE TABLE IF NOT EXISTS case_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL REFERENCES accounts,
    name TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    created_by INTEGER REFERENCES accounts, batch_day TEXT,
    case_type TEXT NOT NULL DEFAULT '', deleted_at REAL);
CREATE INDEX IF NOT EXISTS case_batches_owner_created ON case_batches(owner_id,created_at DESC);
CREATE TABLE IF NOT EXISTS case_archive_days (
    archive_day TEXT PRIMARY KEY, name TEXT NOT NULL, updated_at TEXT NOT NULL,
    updated_by INTEGER REFERENCES accounts);
CREATE TABLE IF NOT EXISTS cases (case_no TEXT PRIMARY KEY, owner_id INTEGER REFERENCES accounts,
    case_type TEXT, note TEXT, created_at TEXT, batch_id INTEGER REFERENCES case_batches,
    result TEXT DEFAULT '{}', edits TEXT DEFAULT '{}',
    credit_score TEXT DEFAULT '', address TEXT DEFAULT '', phone TEXT DEFAULT '',
    email TEXT DEFAULT '', password TEXT DEFAULT '', state_password TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS daily_case_counters (day TEXT PRIMARY KEY, last_sequence INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS documents (id INTEGER PRIMARY KEY, case_no TEXT REFERENCES cases,
    filename TEXT, path TEXT, mime TEXT, size INTEGER, role TEXT, digest TEXT, cached TEXT,
    UNIQUE(case_no, role, digest));
CREATE TABLE IF NOT EXISTS intake_entries (id INTEGER PRIMARY KEY, case_no TEXT NOT NULL REFERENCES cases,
    document_id INTEGER REFERENCES documents, original_name TEXT NOT NULL, relative_path TEXT NOT NULL,
    extension TEXT NOT NULL, digest TEXT, status TEXT NOT NULL, reason TEXT);
CREATE INDEX IF NOT EXISTS intake_entries_case ON intake_entries(case_no,id);
CREATE TABLE IF NOT EXISTS case_material_types (document_id INTEGER PRIMARY KEY REFERENCES documents, kind TEXT NOT NULL);
-- Display names are separate from intake names and physical filenames used by OCR.
CREATE TABLE IF NOT EXISTS case_file_names (case_no TEXT NOT NULL REFERENCES cases,
  source TEXT NOT NULL, position INTEGER NOT NULL, display_name TEXT NOT NULL,
  PRIMARY KEY(case_no, source, position));
CREATE TABLE IF NOT EXISTS case_sheet_images (case_no TEXT NOT NULL REFERENCES cases,
  position INTEGER NOT NULL, kind TEXT NOT NULL, filename TEXT NOT NULL, sha256 TEXT NOT NULL,
  PRIMARY KEY(case_no, position));
CREATE TABLE IF NOT EXISTS address_reviews (case_no TEXT PRIMARY KEY REFERENCES cases,
  auto_status TEXT NOT NULL, manual_status TEXT, reason TEXT, actor_id INTEGER REFERENCES accounts,
  auto_snapshot TEXT NOT NULL, updated_at REAL, external_receipt_id INTEGER REFERENCES smarty_receipts);
CREATE TABLE IF NOT EXISTS smarty_checks (case_no TEXT PRIMARY KEY REFERENCES cases,
  status TEXT NOT NULL, address_field TEXT NOT NULL, input_json TEXT NOT NULL, response_json TEXT,
  check_json TEXT, http_status INTEGER, provider TEXT, checked_at REAL, elapsed_ms INTEGER);
CREATE TABLE IF NOT EXISTS smarty_budget (day TEXT PRIMARY KEY, calls INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS smarty_calls (case_no TEXT, day TEXT, calls INTEGER NOT NULL, PRIMARY KEY(case_no, day));
CREATE TABLE IF NOT EXISTS smarty_receipts (id INTEGER PRIMARY KEY AUTOINCREMENT, case_no TEXT NOT NULL REFERENCES cases,
  address_field TEXT NOT NULL, input_json TEXT NOT NULL, provider TEXT, provider_version TEXT, http_status INTEGER,
  elapsed_ms INTEGER, dpv TEXT, active TEXT, vacant TEXT, no_stat TEXT, record_type TEXT, cmra TEXT, rdi TEXT,
  footnotes TEXT, precision TEXT, delivery_line_1 TEXT, last_line TEXT, check_json TEXT, status TEXT NOT NULL,
  cache_key TEXT NOT NULL, rule_version TEXT NOT NULL, checked_at REAL NOT NULL, response_json TEXT,
  cache_hit INTEGER NOT NULL DEFAULT 0, mode TEXT);
CREATE TABLE IF NOT EXISTS smarty_settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS smarty_batches (id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER REFERENCES accounts,
  status TEXT NOT NULL, total INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0, succeeded INTEGER NOT NULL DEFAULT 0,
  cached INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0, calls INTEGER NOT NULL DEFAULT 0,
  pause_reason TEXT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS smarty_batch_items (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER REFERENCES smarty_batches,
  case_no TEXT NOT NULL, address_field TEXT, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  reason TEXT, receipt_id INTEGER);
CREATE TABLE IF NOT EXISTS address_evidence_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_no TEXT NOT NULL REFERENCES cases, kind TEXT NOT NULL,
  status TEXT NOT NULL, url TEXT, query TEXT, metadata_json TEXT NOT NULL DEFAULT '{}',
  document_id INTEGER REFERENCES documents, captured_at REAL, captured_by TEXT, started_at REAL,
  finished_at REAL, attempts INTEGER NOT NULL DEFAULT 0, error TEXT, invalid INTEGER NOT NULL DEFAULT 0,
  note TEXT, superseded INTEGER NOT NULL DEFAULT 0, manual INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS address_evidence_case_kind
  ON address_evidence_versions(case_no,kind,id DESC);
CREATE TABLE IF NOT EXISTS address_evidence_batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER REFERENCES accounts, status TEXT NOT NULL,
  total INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0, succeeded INTEGER NOT NULL DEFAULT 0,
  needs_review INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
  pause_reason TEXT, created_at REAL, updated_at REAL, origin TEXT NOT NULL DEFAULT 'manual',
  cursor_item_id INTEGER, worker_limit INTEGER NOT NULL DEFAULT 1,
  estimated_remaining INTEGER NOT NULL DEFAULT 0, launch_group TEXT, scope TEXT);
CREATE TABLE IF NOT EXISTS address_evidence_control_previews (
  token TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES accounts,
  scope TEXT NOT NULL, preview_json TEXT NOT NULL, expires_at REAL NOT NULL,
  result_json TEXT);
CREATE TABLE IF NOT EXISTS address_evidence_settings (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_by INTEGER REFERENCES accounts, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS address_evidence_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER REFERENCES address_evidence_batches,
  case_no TEXT NOT NULL, kinds_json TEXT NOT NULL, status TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, reason TEXT, completed_kinds_json TEXT NOT NULL DEFAULT '[]',
  lease_owner TEXT, lease_until REAL, heartbeat_at REAL, started_at REAL);
CREATE TABLE IF NOT EXISTS address_evidence_worker_state (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1), status TEXT NOT NULL,
  reason TEXT, updated_at REAL NOT NULL, browser_available INTEGER NOT NULL DEFAULT 0,
  queue_backlog INTEGER NOT NULL DEFAULT 0, last_challenge_json TEXT,
  browser_version TEXT, network_mode TEXT, worker_id TEXT, started_at REAL,
  profile_writable INTEGER NOT NULL DEFAULT 0, temp_writable INTEGER NOT NULL DEFAULT 0,
  directories_probed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS address_evidence_commands (
  id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, domain TEXT,
  status TEXT NOT NULL DEFAULT 'queued', created_at REAL NOT NULL, finished_at REAL,
  result TEXT, token_hash TEXT, expires_at REAL, consumed_at REAL);
CREATE TABLE IF NOT EXISTS address_evidence_challenges (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_no TEXT NOT NULL, kind TEXT NOT NULL,
  status TEXT NOT NULL, reason TEXT NOT NULL, url TEXT, captured_at REAL NOT NULL,
  screenshot_path TEXT, features_json TEXT NOT NULL DEFAULT '{}', elapsed_ms INTEGER);
CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY, case_no TEXT REFERENCES cases, kind TEXT, force INTEGER,
    status TEXT, stage TEXT, progress INTEGER, message TEXT, error_message TEXT,
    queued REAL, started REAL, timings TEXT DEFAULT '{}');
CREATE UNIQUE INDEX IF NOT EXISTS one_active_job ON jobs(case_no) WHERE status IN ('queued', 'running');
"""
MAX_FILES = 200
MAX_FILE = 40 * 1024**2
MAX_TOTAL = 512 * 1024**2


def upload_file_limit(extension):
    """XLSX/XLSM can contain large media. Text extraction budgets are enforced independently."""
    return MAX_TOTAL if extension in (".xlsx", ".xlsm") else MAX_FILE
ACTIVE = ("queued", "running")
CASE_NO = r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}"


class ApiError(Exception):
    def __init__(self, status, detail):
        self.status, self.detail = status, detail


def iso_now():
    return datetime.now(timezone.utc).isoformat()


def beijing_day(now):
    """用和建档时间相同的时刻换算北京时间日期。"""
    return now.astimezone(timezone(timedelta(hours=8))).strftime("%Y%m%d")


def batch_day_value(created_at):
    """把批次 ISO 创建时间换算为北京时间日期；旧异常值返回空字符串。"""
    try:
        value = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def password_hash(password, salt):
    return pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 300_000).hex()


class Store:
    def __init__(self, root, ocr=None, *, ocr_factory=None, agents=None):
        self.root = root.resolve()
        self.originals = self.root / "originals"
        self.originals.mkdir(parents=True, exist_ok=True)
        self.sheet_images_root = self.root / "sheet-images"
        self.sheet_images_root.mkdir(parents=True, exist_ok=True)
        self.ocr = ocr
        # 并行 Worker 各自按需创建 OCR 实例；未提供工厂时所有 Worker 共用首实例。
        self.ocr_factory = ocr_factory
        self.agents = agents
        self.workers = 1
        self.local = local()
        self.wake = Event()
        self.stop = Event()
        with self.db() as db:
            current_version = db.execute("PRAGMA user_version").fetchone()[0]
            if current_version > SCHEMA_VERSION:
                raise RuntimeError(
                    f"database schema {current_version} is newer than supported {SCHEMA_VERSION}")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            case_columns = {row["name"] for row in db.execute("PRAGMA table_info(cases)")}
            if "deleted_at" not in case_columns:
                # 回收站式软删除：只标记时间，原件与识别结果全部保留。
                db.execute("ALTER TABLE cases ADD COLUMN deleted_at REAL")
            if "batch_id" not in case_columns:
                db.execute("ALTER TABLE cases ADD COLUMN batch_id INTEGER REFERENCES case_batches")
            db.execute("CREATE INDEX IF NOT EXISTS cases_batch ON cases(batch_id)")
            batch_columns = {row["name"] for row in db.execute("PRAGMA table_info(case_batches)")}
            if "batch_day" not in batch_columns:
                db.execute("ALTER TABLE case_batches ADD COLUMN batch_day TEXT")
            if "case_type" not in batch_columns:
                db.execute("ALTER TABLE case_batches ADD COLUMN case_type TEXT NOT NULL DEFAULT ''")
            if "deleted_at" not in batch_columns:
                db.execute("ALTER TABLE case_batches ADD COLUMN deleted_at REAL")
            # 旧库每天只有一个子档案；若关联档案的公司类型唯一，则回填类型。
            # 同时含客户公司和自有公司的历史批次保留空类型，避免迁移时错误归并。
            db.execute("""UPDATE case_batches
                          SET case_type=(
                            SELECT CASE WHEN COUNT(*)=COUNT(c.case_type)
                                             AND COUNT(DISTINCT c.case_type)=1
                                             AND MIN(c.case_type) IN ('own','client')
                                        THEN MIN(c.case_type) ELSE '' END
                            FROM cases c WHERE c.batch_id=case_batches.id)
                          WHERE COALESCE(case_type,'')=''
                            AND EXISTS (SELECT 1 FROM cases c WHERE c.batch_id=case_batches.id)""")
            rows = db.execute(
                "SELECT id,owner_id,created_at,batch_day,case_type,deleted_at "
                "FROM case_batches ORDER BY id"
            ).fetchall()
            by_key = {}
            for row in rows:
                day = (row["batch_day"] or "").strip() or batch_day_value(row["created_at"]) or ""
                kind = row["case_type"] if row["case_type"] in ("own", "client") else ""
                if day and not row["deleted_at"]:
                    by_key.setdefault((row["owner_id"], day, kind), []).append(row["id"])
            uploads_exist = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='upload_batches'").fetchone() is not None
            for (_, day, kind), ids in by_key.items():
                canonical, duplicates = ids[0], ids[1:]
                db.execute("UPDATE case_batches SET batch_day=?,case_type=? WHERE id=?",
                           (day, kind, canonical))
                for duplicate in duplicates:
                    db.execute("UPDATE cases SET batch_id=? WHERE batch_id=?", (canonical, duplicate))
                    if uploads_exist:
                        db.execute("UPDATE upload_batches SET archive_batch_id=? WHERE archive_batch_id=?",
                                   (canonical, duplicate))
                    db.execute("DELETE FROM case_batches WHERE id=?", (duplicate,))
            db.execute("DROP INDEX IF EXISTS case_batches_owner_day")
            if current_version < 6:
                db.execute("DROP INDEX IF EXISTS case_batches_owner_day_type")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS case_batches_owner_day_type
                          ON case_batches(owner_id,batch_day,case_type)
                          WHERE batch_day IS NOT NULL AND deleted_at IS NULL""")
            if "original_no" not in case_columns:
                # 删除时档案改挂 -z{id} 归档编号，释放原编号供新档递补。
                db.execute("ALTER TABLE cases ADD COLUMN original_no TEXT")
            if "credit_score" not in case_columns:
                # 信誉分来自公司地址表同名列，建档时随批次行写入。
                db.execute("ALTER TABLE cases ADD COLUMN credit_score TEXT DEFAULT ''")
            for name in ("address", "phone", "email", "password", "state_password"):
                # 地址表的地址/电话/邮箱/密码/州密码，同随批次行写入（进度表导出用）。
                if name not in case_columns:
                    db.execute(f"ALTER TABLE cases ADD COLUMN {name} TEXT DEFAULT ''")
            if "sheet_officer" not in case_columns:
                # 地址表该行的法人名：建档匹配用的名字留档，供进度表导出兜底
                # （护照识别未完成/未提取时法人列不为空）。
                db.execute("ALTER TABLE cases ADD COLUMN sheet_officer TEXT DEFAULT ''")
            for name in ("price", "agent"):
                # 地址表该行的价格/中介姓名：租房信息，随档导出成「租房信息」文件。
                if name not in case_columns:
                    db.execute(f"ALTER TABLE cases ADD COLUMN {name} TEXT DEFAULT ''")
            account_columns = {row["name"] for row in db.execute("PRAGMA table_info(accounts)")}
            for name, definition in (
                    ("display_name", "TEXT"), ("status", "TEXT NOT NULL DEFAULT 'active'"),
                    ("created_at", "TEXT"), ("approved_by", "INTEGER REFERENCES accounts"),
                    ("approved_at", "TEXT"), ("last_login_at", "TEXT"),
                    ("failed_logins", "INTEGER NOT NULL DEFAULT 0"), ("locked_until", "REAL")):
                if name not in account_columns:
                    db.execute(f"ALTER TABLE accounts ADD COLUMN {name} {definition}")
            db.execute("""UPDATE accounts SET display_name=username
                          WHERE display_name IS NULL OR display_name=''""")
            db.execute("UPDATE accounts SET created_at=? WHERE created_at IS NULL OR created_at=''", (iso_now(),))
            db.execute("UPDATE accounts SET status='active' WHERE status IS NULL OR status=''")
            address_columns = {row["name"] for row in db.execute("PRAGMA table_info(address_reviews)")}
            if "external_receipt_id" not in address_columns:
                db.execute("ALTER TABLE address_reviews ADD COLUMN external_receipt_id INTEGER")
            receipt_columns = {row["name"] for row in db.execute("PRAGMA table_info(smarty_receipts)")}
            if "response_json" not in receipt_columns:
                db.execute("ALTER TABLE smarty_receipts ADD COLUMN response_json TEXT")
            if "cache_hit" not in receipt_columns:
                db.execute("ALTER TABLE smarty_receipts ADD COLUMN cache_hit INTEGER NOT NULL DEFAULT 0")
            if "mode" not in receipt_columns:
                db.execute("ALTER TABLE smarty_receipts ADD COLUMN mode TEXT")
            item_columns = {row["name"] for row in db.execute("PRAGMA table_info(address_evidence_items)")}
            if "completed_kinds_json" not in item_columns:
                db.execute("ALTER TABLE address_evidence_items ADD COLUMN completed_kinds_json TEXT NOT NULL DEFAULT '[]'")
            if "lease_owner" not in item_columns:
                db.execute("ALTER TABLE address_evidence_items ADD COLUMN lease_owner TEXT")
            if "lease_until" not in item_columns:
                db.execute("ALTER TABLE address_evidence_items ADD COLUMN lease_until REAL")
            if "heartbeat_at" not in item_columns:
                db.execute("ALTER TABLE address_evidence_items ADD COLUMN heartbeat_at REAL")
            if "started_at" not in item_columns:
                db.execute("ALTER TABLE address_evidence_items ADD COLUMN started_at REAL")
            worker_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(address_evidence_worker_state)")}
            for name, definition in (
                    ("worker_id", "TEXT"), ("started_at", "REAL"),
                    ("profile_writable", "INTEGER NOT NULL DEFAULT 0"),
                    ("temp_writable", "INTEGER NOT NULL DEFAULT 0"),
                    ("directories_probed", "INTEGER NOT NULL DEFAULT 0")):
                if name not in worker_columns:
                    db.execute(f"ALTER TABLE address_evidence_worker_state ADD COLUMN {name} {definition}")
            command_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(address_evidence_commands)")}
            for name, definition in (
                    ("token_hash", "TEXT"), ("expires_at", "REAL"), ("consumed_at", "REAL")):
                if name not in command_columns:
                    db.execute(f"ALTER TABLE address_evidence_commands ADD COLUMN {name} {definition}")
            challenge_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(address_evidence_challenges)")}
            if "elapsed_ms" not in challenge_columns:
                db.execute("ALTER TABLE address_evidence_challenges ADD COLUMN elapsed_ms INTEGER")
            item_columns = {row["name"] for row in db.execute("PRAGMA table_info(address_evidence_items)")}
            if "running_kind" not in item_columns:
                db.execute("ALTER TABLE address_evidence_items ADD COLUMN running_kind TEXT")
            batch_columns = {row["name"] for row in db.execute("PRAGMA table_info(address_evidence_batches)")}
            if "origin" not in batch_columns:
                db.execute("ALTER TABLE address_evidence_batches ADD COLUMN origin TEXT NOT NULL DEFAULT 'manual'")
            for name, definition in (
                    ("cursor_item_id", "INTEGER"),
                    ("worker_limit", "INTEGER NOT NULL DEFAULT 1"),
                    ("estimated_remaining", "INTEGER NOT NULL DEFAULT 0"),
                    ("launch_group", "TEXT"),
                    ("scope", "TEXT")):
                if name not in batch_columns:
                    db.execute(f"ALTER TABLE address_evidence_batches ADD COLUMN {name} {definition}")
            role_policy.ensure_defaults(db)
            address_scheduler.ensure_defaults(db)
            if current_version < SCHEMA_VERSION:
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.root / "cases.sqlite3", timeout=20)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        # 列表查询带 ORDER BY 大字段（result/cached）时，Windows 临时目录不可用会让
        # SQLite 报「unable to open database file」。临时表放内存可稳定列出档案。
        db.execute("PRAGMA temp_store=MEMORY")
        # WAL 下用 NORMAL：事务仍原子且应用崩溃安全，仅断电可能丢失最后一次检查点；
        # 批量上传每份材料一次提交，FULL 会使上千次 fsync 成为建档瓶颈。
        db.execute("PRAGMA synchronous=NORMAL")
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def start_worker(self, workers=1):
        """启动指定数量的识别 Worker；进程中断遗留的 running 任务先回到队列。"""
        self.workers = max(1, int(workers))
        with self.db(write=True) as db:
            db.execute("""UPDATE jobs SET status='queued', stage='queued', progress=0, timings='{}',
                          message='服务恢复，任务重新排队', started=NULL, queued=? WHERE status='running'""", (time.time(),))
        self.threads = [Thread(target=self.run_worker, args=(index,), daemon=True,
                               name=f"local-recognition-{index}") for index in range(1, self.workers + 1)]
        # 兼容只等待首个 Worker 的既有测试与退出逻辑。
        self.thread = self.threads[0]
        for thread in self.threads:
            thread.start()

    def add_account(self, username, password, role="user"):
        from backend.app import accounts
        return accounts.add_account(self, username, password, role)

    def has_account(self):
        with self.db() as db:
            return db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone() is not None

    def login(self, username, password):
        from backend.app import accounts
        return accounts.login(self, username, password)

    @staticmethod
    def public_user(row):
        return {**{key: row[key] for key in
                   ("id", "username", "display_name", "role", "status", "last_login_at")},
                "permissions": list(effective_permissions(row["role"]))}

    @staticmethod
    def token_digest(token):
        return sha256(token.encode()).hexdigest()

    def user(self, token):
        from backend.app import accounts
        return accounts.user(self, token)

    def logout(self, token):
        with self.db(write=True) as db:
            db.execute("DELETE FROM sessions WHERE token=?", (self.token_digest(token),))

    @staticmethod
    def require_case(db, number, user, include_deleted=False):
        scope, params = case_scope(user, "c", "owner")
        row = db.execute(f"""SELECT c.*, owner.username, owner.display_name AS owner_display_name,
                                    owner.role AS owner_role, cb.name AS batch_name
                             FROM cases c JOIN accounts owner ON owner.id=c.owner_id
                             LEFT JOIN case_batches cb ON cb.id=c.batch_id
                             WHERE c.case_no=? AND ({scope})
                               AND (c.deleted_at IS NULL OR ?)""",
                         [number, *params, 1 if include_deleted else 0]).fetchone()
        if row is None:
            denied = db.execute("""SELECT c.owner_id FROM cases c WHERE c.case_no=?""", (number,)).fetchone()
            if denied and row is None:
                audit_log.record(db, user, "case.access_denied", target_id=denied["owner_id"],
                                 case_no=number, resource=f"case:{number}", outcome="failure",
                                 ip=user.get("ip", ""))
            raise ApiError(404, "档案不存在")
        if row["owner_id"] != user["id"]:
            audit_log.record(db, user, "case.access_cross", target_id=row["owner_id"],
                             case_no=number, resource=f"case:{number}", ip=user.get("ip", ""))
        return row

    def require_document(self, doc_id, user):
        with self.db() as db:
            doc = db.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
            if doc is None:
                raise ApiError(404, "文件不存在")
            self.require_case(db, doc["case_no"], user)
            result = dict(doc)
            name = db.execute("SELECT display_name FROM case_file_names WHERE case_no=? AND source='document' AND position=?",
                              (doc["case_no"], doc_id)).fetchone()
            result["display_name"] = name["display_name"] if name else None
            return result

    def create_number(self, db, number, kind, note, owner, sequence=0, batch_id=None):
        """在建档事务内分配档案编号，批量关联失败时一并回滚。

        sequence 是「公司地址表」给出的行序提示：该行公司优先占用当日对应
        序号。编号分配规则：当日序号在 001–1000 之间取用（3 位起顺延，
        1000 为 4 位），优先递补最小空位（被删除档案释放的编号会被新档
        复用，编号保持连续）；当日 1000 个用尽后自动顺延到下一天从 001
        重新开始。历史 2 位编号（01–99）仍视为对应序号 1–99 占位。
        """
        opened = datetime.now(timezone.utc)
        if number:
            if not re.fullmatch(CASE_NO, number):
                raise ApiError(400, "档案编号只能包含字母、数字、- 和 _，长度 1–40")
            row = db.execute("""INSERT OR IGNORE INTO cases(case_no,owner_id,case_type,note,created_at,batch_id)
                                VALUES (?,?,?,?,?,?)""", (number, owner, kind, note, opened.isoformat(), batch_id))
            daily = re.fullmatch(r"([0-9]{8})([0-9]{2,9})", number)
            if row.rowcount and daily:
                db.execute("""INSERT INTO daily_case_counters(day,last_sequence) VALUES (?,?)
                              ON CONFLICT(day) DO UPDATE SET last_sequence=max(last_sequence,excluded.last_sequence)""",
                           (daily[1], int(daily[2])))
            return number
        day = beijing_day(opened)
        for _ in range(366):
            # 已占用 = 当日序号（2–4 位后缀，含历史 01–99）的在库档案；被删档案已改挂归档号，不再占用。
            used = {int(row["case_no"][8:]) for row in db.execute(
                "SELECT case_no FROM cases WHERE case_no >= ? AND case_no < ?",
                (day + "00", day + ":")) if re.fullmatch(r"[0-9]{2,4}", row["case_no"][8:])}
            pick = sequence if 1 <= sequence <= 1000 and sequence not in used else 0
            if not pick:
                pick = next((value for value in range(1, 1001) if value not in used), 0)
            if pick:
                candidate = f"{day}{pick:03d}"
                db.execute("""INSERT INTO daily_case_counters(day,last_sequence) VALUES (?,?)
                              ON CONFLICT(day) DO UPDATE SET last_sequence=max(last_sequence,excluded.last_sequence)""",
                           (day, pick))
                db.execute("""INSERT INTO cases(case_no,owner_id,case_type,note,created_at,batch_id)
                              VALUES (?,?,?,?,?,?)""", (candidate, owner, kind, note, opened.isoformat(), batch_id))
                return candidate
            # 当日 1000 个编号用尽：顺延到下一个日历日重新从 001 开始。
            day = (datetime.strptime(day, "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")
            sequence = 0
        raise ApiError(409, "未能分配档案编号，请稍后重试")

    def store_upload(self, user, files, *, number="", kind=None, note="", role="primary",
                     batch_group=None, link_batch=None, rejected=(), source_paths=None, number_hint=0,
                     batch_id=None, batch_name="", archive_name=""):
        """单档写入。批传可在同一事务内登记档案、附件、识别任务和终结回执。"""
        if (batch_group is not None or link_batch is not None) and (
                not re.fullmatch(r"[a-f0-9]{32}", batch_group or "") or not callable(link_batch)):
            raise ValueError("invalid_batch_link")
        if kind is not None and kind not in ("own", "client"):
            raise ApiError(400, "请选择自有或客户公司")
        if kind is None and batch_id is not None:
            raise ApiError(400, "追加材料不能改变档案批次")
        if role not in ("primary", "witness") or len(note) > 3000:
            raise ApiError(400, "材料角色或备注不符合要求")
        if not 1 <= len(files) <= MAX_FILES:
            raise ApiError(400, f"请选择 1–{MAX_FILES} 份材料")
        if sum(len(contents) for _, contents in files) > MAX_TOTAL:
            raise ApiError(413, "本次材料总大小超过限制")
        pending, skipped, rejected_entries = [], [], list(rejected)
        for index, (name, contents) in enumerate(files):
            relative = (source_paths[index] if source_paths else name).replace("\\", "/")
            parts = PurePosixPath(name.replace("\\", "/"))
            suffix = parts.suffix.lower()
            name = parts.name
            if (suffix not in recognition.MIME or not contents or not name or len(name) > 240 or
                    any(ord(char) < 32 or ord(char) == 127 for char in name) or len(contents) > upload_file_limit(suffix)):
                skipped.append(name or "无效文件")
                reason = ("文件为空" if not contents else f"单份文件超过 {upload_file_limit(suffix) // 1024**2} MiB" if len(contents) > upload_file_limit(suffix) else
                          "格式不受支持（PDF、JPG、JFIF、PNG、GIF、WebP、BMP、TIFF、HEIC、TXT 及 Office 文档）" if suffix not in recognition.MIME else "文件名无效")
                rejected_entries.append((name or "无效文件", relative, reason))
                continue
            pending.append((name, relative, contents, parts.suffix, sha256(contents).hexdigest()))
        if not pending:
            raise ApiError(400, "没有可上传的文件。本地支持 PDF、JPG、JFIF、PNG、GIF、WebP、BMP、TIFF、HEIC、TXT 及 Office 文档，每份最多 40 MiB")
        storage_guard.ensure_capacity(self.root, sum(len(item[2]) for item in pending))
        written = []
        try:
            with self.db(write=True) as db:
                if kind is not None:
                    from backend.app.storage import case_batches
                    if batch_id is None:
                        batch_id = case_batches.create(
                            db, user, batch_name, archive_name=archive_name, case_type=kind)
                    else:
                        batch = case_batches.require(db, user, batch_id)
                        if batch["case_type"] and batch["case_type"] != kind:
                            raise ApiError(400, "公司类型与所选子档案不一致")
                        batch_id = batch["id"]
                    number = self.create_number(db, number.strip(), kind, note, user["id"],
                                                sequence=number_hint, batch_id=batch_id)
                self.require_case(db, number, user)
                self.ensure_idle(db, number)
                for name, relative, contents, extension, digest in pending:
                    suffix = extension.lower()
                    previous = db.execute("SELECT id FROM documents WHERE case_no=? AND role=? AND digest=?",
                                          (number, role, digest)).fetchone()
                    if previous:
                        skipped.append(name)
                        document_id, status = previous["id"], "deduped"
                    else:
                        stem = f"batch-{batch_group}-{digest}" if batch_group else uuid.uuid4().hex
                        path = self.originals / (stem + suffix)
                        written.append(path)
                        path.write_bytes(contents)
                        storage_guard.reserve(self.root, len(contents))
                        fresh = db.execute("""INSERT INTO documents(case_no,filename,path,mime,size,role,digest)
                                              VALUES (?,?,?,?,?,?,?)""",
                                           (number, name, path.name, recognition.MIME[suffix], len(contents), role, digest))
                        document_id, status = fresh.lastrowid, "accepted"
                    self.record_entry(db, number, document_id, name, relative, extension, digest, status)
                for name, relative, reason in rejected_entries:
                    self.record_entry(db, number, None, name, relative, PurePosixPath(name).suffix, None, "rejected", reason)
                job = self.enqueue(db, number, "recognize", False) if written else None
                if link_batch:
                    link_batch(db, number)
        except BaseException:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        self.wake.set()
        return {**self.detail(number, user), "upload": {"added": len(written), "skipped": skipped,
                "accepted": len(pending), "deduped": len(pending) - len(written), "rejected": len(rejected_entries)}, "job": job}

    @staticmethod
    def record_entry(db, number, doc, name, path, extension, digest, status, reason=None):
        db.execute("""INSERT INTO intake_entries(case_no,document_id,original_name,relative_path,extension,digest,status,reason)
                      VALUES (?,?,?,?,?,?,?,?)""", (number, doc, name, path, extension, digest, status, reason))

    def sheet_image_dir(self, number):
        return self.sheet_images_root / number

    def write_sheet_images(self, number, images):
        """把「公司地址表」该行截图落盘；images 为 (kind, filename, data) 列表。"""
        directory = self.sheet_image_dir(number)
        written = []
        try:
            for kind, filename, data in images:
                storage_guard.ensure_capacity(self.root, len(data))
                path = directory / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                storage_guard.reserve(self.root, len(data))
                written.append(path)
        except BaseException:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        return written

    def attach_company_sheet(self, db, number, images, credit_score="", contact=None):
        """在建档事务内登记表格截图与信誉分/联系信息；截图需已由 write_sheet_images 落盘。"""
        db.execute("DELETE FROM case_sheet_images WHERE case_no=?", (number,))
        db.executemany("""INSERT INTO case_sheet_images(case_no,position,kind,filename,sha256)
                          VALUES (?,?,?,?,?)""",
                       [(number, position, kind, filename, digest)
                        for position, (kind, filename, digest) in enumerate(images, 1)])
        updates = {"credit_score": str(credit_score or "").strip()}
        for name in ("address", "phone", "email", "password", "state_password", "price", "agent"):
            updates[name] = str((contact or {}).get(name) or "").strip()
        if (contact or {}).get("officer"):
            # 匹配命中的表行法人名一并留档：识别未出法人时进度表用它兜底。
            updates["sheet_officer"] = str(contact["officer"]).strip()
        assignments = ", ".join(f"{name}=?" for name in updates)
        db.execute(f"UPDATE cases SET {assignments} WHERE case_no=?",
                   (*updates.values(), number))

    def company_sheet_images(self, number):
        with self.db() as db:
            rows = db.execute("""SELECT position,kind,filename,sha256 FROM case_sheet_images
                                 WHERE case_no=? ORDER BY position""", (number,)).fetchall()
        return [dict(row) for row in rows]

    def sheet_image(self, number, user, position):
        """核查记录里展示的公司地址表截图：返回 (字节, content-type)。"""
        with self.db() as db:
            self.require_case(db, number, user)
            row = db.execute("""SELECT kind,filename FROM case_sheet_images
                                WHERE case_no=? AND position=?""", (number, position)).fetchone()
        if row is None:
            raise ApiError(404, "公司地址表截图不存在")
        path = self.sheet_image_dir(number) / row["filename"]
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise ApiError(404, "公司地址表截图文件缺失") from None
        suffix = path.suffix.lower()
        content_types = {".png": "image/png", ".webp": "image/webp", ".bmp": "image/bmp",
                         ".gif": "image/gif", ".tif": "image/tiff", ".tiff": "image/tiff"}
        content_type = content_types.get(suffix, "image/jpeg")
        return data, content_type

    @staticmethod
    def ensure_idle(db, number):
        if db.execute("SELECT 1 FROM jobs WHERE case_no=? AND status IN ('queued','running')", (number,)).fetchone():
            raise ApiError(409, "此档案已有待处理的识别任务")

    @staticmethod
    def public_job(row):
        job = dict(row)
        job["timings"] = json.loads(job["timings"])
        return job

    def enqueue(self, db, number, kind, force):
        cursor = db.execute("""INSERT INTO jobs(case_no,kind,force,status,stage,progress,message,queued)
                               VALUES (?,?,?,'queued','queued',0,'已提交本地识别队列',?)""",
                            (number, kind, bool(force), time.time()))
        return self.public_job(db.execute("SELECT * FROM jobs WHERE id=?", (cursor.lastrowid,)).fetchone())

    def reprocess(self, number, user, force):
        with self.db(write=True) as db:
            self.require_case(db, number, user)
            self.ensure_idle(db, number)
            job = self.enqueue(db, number, "reprocess", force)
        self.wake.set()
        return {**self.detail(number, user), "job": job}

    def jobs(self, number, user):
        with self.db() as db:
            self.require_case(db, number, user)
            rows = db.execute("SELECT * FROM jobs WHERE case_no=? ORDER BY queued DESC,id DESC LIMIT 20", (number,))
            items = [self.public_job(row) for row in rows]
        return {"items": items, "active": next((job for job in items if job["status"] in ACTIVE), None)}

    def change_job(self, job_id, user, action):
        with self.db(write=True) as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None:
                raise ApiError(404, "任务不存在")
            self.require_case(db, job["case_no"], user)
            if action == "retry":
                if job["status"] != "failed":
                    raise ApiError(409, "只有失败任务可以重试")
                self.ensure_idle(db, job["case_no"])
                db.execute("""UPDATE jobs SET status='queued',stage='queued',progress=0,message='任务已重新排队',
                              error_message=NULL,timings='{}',queued=?,started=NULL WHERE id=?""", (time.time(), job_id))
            else:
                if job["status"] != "queued":
                    raise ApiError(409, "只有排队任务可以取消")
                db.execute("UPDATE jobs SET status='cancelled',stage='done',message='排队任务已取消' WHERE id=?", (job_id,))
            result = self.public_job(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        self.wake.set()
        return {"job": result}

    def edit(self, number, key, value, user):
        with self.db(write=True) as db:
            row = self.require_case(db, number, user)
            if key not in recognition.FIELDS:
                raise ApiError(404, "字段不存在")
            try:
                value = recognition.normalize_field(key, value)
            except ValueError as exc:
                raise ApiError(422, str(exc)) from None
            edits = json.loads(row["edits"])
            edits[key] = value
            db.execute("UPDATE cases SET edits=? WHERE case_no=?", (json.dumps(edits), number))
        return self.detail(number, user)

    @staticmethod
    def reviewed_fields(case):
        result = json.loads(case["result"])
        saved_fields = {field["key"]: field for field in result.get("fields", [])}
        # 既有识别快照缺少后来加入的字段。仍允许人工填写，重跑后才补自动候选。
        fields = [saved_fields.pop(field["key"], field) for field in recognition.field_rows()]
        fields.extend(saved_fields.values())
        edits = json.loads(case["edits"])
        validations = recognition.validate_fields(fields, result.get("checks", []), edits) if result or edits else []
        return result, fields, validations

    @staticmethod
    def detail_from(db, case):
        result, fields, validations = Store.reviewed_fields(case)
        names = {(row["source"], row["position"]): row["display_name"] for row in db.execute(
            "SELECT source,position,display_name FROM case_file_names WHERE case_no=?", (case["case_no"],))}
        documents = []
        for doc in db.execute("""SELECT d.id,d.filename,d.mime,d.size,d.role,t.kind AS reviewed_type
                                 FROM documents d LEFT JOIN case_material_types t ON t.document_id=d.id
                                 WHERE d.case_no=? ORDER BY d.id""", (case["case_no"],)):
            item = {**dict(doc), **result.get("documents", {}).get(str(doc["id"]), {})}
            item["display_name"] = names.get(("document", doc["id"]))
            if doc["reviewed_type"]:
                item["doc_type"] = doc["reviewed_type"]
            documents.append(item)
        active = db.execute("SELECT 1 FROM jobs WHERE case_no=? AND status IN ('queued','running')",
                            (case["case_no"],)).fetchone()
        filing_kinds = {"articles", "registration", "statement"}
        relations = {doc.get("address_relation") for doc in documents
                     if doc.get("doc_type") in filing_kinds | {"ein_notice"} and doc.get("address_relation")}
        address = next(iter(relations)) if len(relations) == 1 else "review"
        primary_kinds = {doc.get("doc_type") for doc in documents if doc["role"] == "primary"}
        if "ein_notice" not in primary_kinds or not filing_kinds.intersection(primary_kinds):
            address = "review"
        manual_address = db.execute("SELECT manual_status FROM address_reviews WHERE case_no=?",
                                    (case["case_no"],)).fetchone()
        if manual_address and manual_address["manual_status"]:
            address = {"same": "same", "different": "different"}.get(
                manual_address["manual_status"], "review")
        counts = {"errors": sum(item["status"] == "error" for item in validations),
                  "warnings": sum(item["status"] == "warn" for item in validations),
                  "field_count": sum(bool(field["value"]) for field in fields),
                  "required_present": sum(field.get("required", False) and bool(field["value"]) for field in fields),
                  "required_not_present": sum(field.get("required", False) and field.get("status") == "not_present"
                                              for field in fields),
                  "required_total": sum(field.get("required", False) for field in fields)}
        values = {field["key"]: field["value"] for field in fields}
        status = "needs_review" if counts["errors"] or counts["warnings"] else "recognized" if result else "draft"
        # 技术失败、待复核、信息不完整、完整四态互斥；聚合与筛选共用 quality。
        # 无文字和页数限制先按材料职责判断，不能因为辅助图片就覆盖整档的核心结果。
        codes = {item.get("code") for item in validations}
        document_kinds = {(item.get("document_id"), item.get("doc_type")) for item in documents}
        typed = {kind for _, kind in document_kinds if kind}
        technical = any(code in ("file_unreadable", "file_original_changed", "file_ocr_failed") for code in codes)
        read_review = bool(codes.intersection({"file_no_text", "file_processing_limit"})) and bool(
            typed.intersection({"license", "license_back", "passport", "ein_notice", "articles",
                                "registration", "statement", "application_notice", "ssn_record"})
        )
        review_codes = ("identity_conflict", "ownership_review", "conflict", "identity_date_implausible",
                        "company_subject_conflict", "license_back_conflict")
        if technical:
            quality = "technical_failure"
        elif read_review or any(code and any(mark in code for mark in review_codes) for code in codes):
            quality = "review"
        elif counts["required_present"] + counts["required_not_present"] < counts["required_total"]:
            quality = "incomplete"
        else:
            quality = "complete"
        summary = {key: case[key] for key in ("case_no", "case_type", "note", "created_at")}
        summary["credit_score"] = case["credit_score"] or ""
        for name in ("address", "phone", "email", "password", "state_password"):
            summary[name] = case[name] or ""
        summary["sheet_officer"] = case["sheet_officer"] if "sheet_officer" in case.keys() else ""
        summary["price"] = case["price"] if "price" in case.keys() else ""
        summary["agent"] = case["agent"] if "agent" in case.keys() else ""
        summary["batch_id"] = case["batch_id"] if "batch_id" in case.keys() else None
        summary["batch_name"] = case["batch_name"] if "batch_name" in case.keys() else None
        if case["deleted_at"]:
            summary["deleted_at"] = case["deleted_at"]
        if case["original_no"]:
            # 回收站档案改挂了归档号：界面上仍显示原编号，恢复/定位用真实主键。
            summary["display_no"] = case["original_no"]
        summary.update(status=status, quality=quality, owner_username=case["username"], owner_name=case["username"],
                       company_name=values.get("company.name"), company_state=values.get("company.state"),
                       doc_count=len(documents), updated_at=case["created_at"],
                       required_present=counts["required_present"], required_total=counts["required_total"],
                       required_not_present=counts["required_not_present"],
                       error_count=counts["errors"], warn_count=counts["warnings"],
                       materials=case_requirements.summarize(documents, active, address, validations))
        detail = {"case": summary, "fields": fields, "documents": documents, "validations": validations,
                  "summary": counts, "meta": {"doc_types": recognition.TYPES},
                  "sheet_images": [{**dict(row), "display_name": names.get(("sheet", row["position"]))} for row in db.execute(
                      """SELECT position,kind,filename,sha256 FROM case_sheet_images
                         WHERE case_no=? ORDER BY position""", (case["case_no"],))]}
        if "agent_review" in result:
            detail["agent_review"] = result["agent_review"]
        return detail

    @staticmethod
    def _annotate_duplicate_company_identity(details):
        """Hold same-name archives when their independent legal-person evidence differs.

        Company names still come only from recognition results built from
        articles, registrations and EIN notices. This guard only affects the
        company-name field; it does not merge or rewrite other fields.
        """
        groups = {}
        for detail in details:
            company = next((field for field in detail.get("fields", [])
                            if field["key"] == "company.name"), None)
            if not company or not company.get("value") or company.get("status") == "verified":
                continue
            officer = next((field.get("value") for field in detail.get("fields", [])
                            if field["key"] == "officer.name" and field.get("value")), "")
            officer = officer or detail.get("case", {}).get("sheet_officer", "")
            person_key = recognition._person_key(officer)
            if person_key:
                company_key = recognition.company_name.key(company["value"])
                groups.setdefault(company_key, []).append((detail, person_key, officer))

        for entries in groups.values():
            person_keys = [person_key for _, person_key, _ in entries]
            if len(person_keys) <= 1 or all(
                    recognition._person_names_compatible(left, right)
                    for index, left in enumerate(person_keys)
                    for right in person_keys[index + 1:]):
                continue
            person_names = "、".join(sorted({name for _, _, name in entries}))
            for detail, _, _ in entries:
                company = next(field for field in detail["fields"] if field["key"] == "company.name")
                message = ("同名公司档案的法人信息不一致（" + person_names + "），"
                           "请先核对法人后再确认公司名")
                company.update(value="", status="conflict", reason=message,
                               conflict_scope="archive")
                company.setdefault("conflict_reasons", []).append({
                    "code": "duplicate_company_identity_conflict", "scope": "archive",
                    "message": message, "document_id": None,
                })
                detail.setdefault("validations", []).append({
                    "code": "duplicate_company_identity_conflict",
                    "message": message, "status": "error", "field_key": "company.name",
                })
                summary = detail.setdefault("summary", {})
                summary["errors"] = summary.get("errors", 0) + 1
                summary["field_count"] = max(0, summary.get("field_count", 0) - 1)
                if company.get("required"):
                    summary["required_present"] = max(0, summary.get("required_present", 0) - 1)
                detail["case"]["company_name"] = ""
                detail["case"]["status"] = "needs_review"
                detail["case"]["quality"] = "review"

    def detail(self, number, user):
        with self.db() as db:
            target = self.require_case(db, number, user)
            scope, params = case_scope(user, "c", "owner")
            rows = db.execute(f"""SELECT c.*,owner.username,owner.display_name AS owner_display_name,
                                         cb.name AS batch_name
                                  FROM cases c JOIN accounts owner ON owner.id=c.owner_id
                                  LEFT JOIN case_batches cb ON cb.id=c.batch_id
                                  WHERE {scope} AND c.deleted_at IS NULL
                                  ORDER BY c.case_no ASC""", params)
            details = [self.detail_from(db, row) for row in rows]
            if not any(detail["case"]["case_no"] == number for detail in details):
                details.append(self.detail_from(db, target))
        self._annotate_duplicate_company_identity(details)
        return next(detail for detail in details if detail["case"]["case_no"] == number)
    def progress_sheet_docs(self, numbers, user):
        """进度表导出专用：按编号批量取档案详情与各文档 OCR 行（bbox 反查用）。

        返回 (details, doc_rows)；doc_rows 形如 {document_id: [(text, page, (x0,y0,x1,y1)|line), ...]}。
        仅导出服务使用；每个编号仍走归属校验。
        """
        details, doc_rows = [], {}
        with self.db() as db:
            for number in numbers:
                case = self.require_case(db, number, user)
                details.append(self.detail_from(db, case))
            self._annotate_duplicate_company_identity(details)
            if not details:
                return details, doc_rows
            placeholders = ",".join("?" * len(numbers))
            query = f"""SELECT d.id, d.cached FROM documents d JOIN cases c ON c.case_no=d.case_no
                        WHERE c.case_no IN ({placeholders}) AND d.cached IS NOT NULL"""
            for row in db.execute(query, list(numbers)):
                cached = json.loads(row["cached"]) if row["cached"] else {}
                lines = []
                for text, page, location in cached.get("rows") or []:
                    if not isinstance(text, str) or not text.strip():
                        continue
                    if isinstance(location, list) and len(location) == 4:
                        lines.append((text, page, tuple(location)))
                    elif isinstance(location, int):
                        lines.append((text, page, location))
                if lines:
                    doc_rows[row["id"]] = lines
        return details, doc_rows

    def list_cases(self, user, query):
        with self.db() as db:
            scope, params = case_scope(user, "c", "owner")
            # 回收站视图仅对有删除权限的账号开放；其余入口永远看不到已删档案。
            trash = query.get("deleted") == "1" and has_permission(user, "case.delete")
            visibility = "c.deleted_at IS NOT NULL" if trash else "c.deleted_at IS NULL"
            rows = db.execute(f"""SELECT c.*,owner.username,owner.display_name AS owner_display_name,
                                         cb.name AS batch_name
                                  FROM cases c JOIN accounts owner ON owner.id=c.owner_id
                                  LEFT JOIN case_batches cb ON cb.id=c.batch_id
                                  WHERE {scope} AND {visibility} ORDER BY c.case_no ASC""", params)
            all_cases = [self.detail_from(db, row) for row in rows]
        self._annotate_duplicate_company_identity(all_cases)
        batch_filter = (query.get("batch_id") or "").strip()
        if batch_filter == "ungrouped":
            scoped_cases = [item for item in all_cases if item["case"]["batch_id"] is None]
        elif batch_filter:
            scoped_cases = [item for item in all_cases if str(item["case"]["batch_id"]) == batch_filter]
        else:
            scoped_cases = all_cases
        stats = {"total": len(scoped_cases), "archived": 0,
                 "review": sum(x["case"]["status"] == "needs_review" for x in scoped_cases),
                 "field_count": sum(x["summary"]["field_count"] for x in scoped_cases)}
        items = []
        for detail in scoped_cases:
            case = detail["case"]
            person = next(f["value"] for f in detail["fields"] if f["key"] == "officer.name")
            search = {"case_no": case["case_no"], "company": case["company_name"], "person": person,
                      "owner": case["owner_username"] if user["role"] in ("admin", "superadmin") else "",
                      "q": " ".join([case["case_no"], case["company_name"] or ""])}
            if any(query.get(key, "").casefold() not in (value or "").casefold() for key, value in search.items()):
                continue
            if query.get("case_type") and query["case_type"] != case["case_type"]:
                continue
            if query.get("has_errors") == "1" and not case["error_count"]:
                continue
            if query.get("company_state") and query["company_state"].upper() != (case["company_state"] or "").upper():
                continue
            if query.get("status") and query["status"] != case["status"]:
                continue
            if query.get("quality") and query["quality"] != case["quality"]:
                continue
            completeness = query.get("completeness")
            if completeness == "complete" and not (case["required_total"] and case["required_present"] == case["required_total"]):
                continue
            if completeness == "incomplete" and not case["required_present"] < case["required_total"]:
                continue
            if completeness == "missing_company" and case["company_name"]:
                continue
            items.append(case)
        try:
            limit, offset = min(1000, max(1, int(query.get("limit", 25)))), max(0, int(query.get("offset", 0)))
        except ValueError:
            raise ApiError(400, "分页参数无效") from None
        return {"items": items[offset:offset+limit], "limit": limit, "offset": offset, "total": len(items), "stats": stats}

    def _archive_case_numbers(self, db, user, numbers, now):
        """在当前写事务内把档案移入回收站，返回可审计的 deleted/skipped/denied。"""
        deleted, skipped, denied = [], [], []
        skip = {"cases", "audit_logs", "smarty_calls", "daily_case_counters", "sqlite_sequence"}
        linked = []
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            table = row[0]
            if table in skip or table.startswith("sqlite_"):
                continue
            if "case_no" in {column[1] for column in db.execute(f'PRAGMA table_info("{table}")')}:
                linked.append(table)
        for number in numbers:
            try:
                self.require_case(db, number, user)
                self.ensure_idle(db, number)
            except ApiError as error:
                if error.status == 404:
                    denied.append(number)
                else:
                    skipped.append({"case_no": number, "reason": error.detail})
                continue
            archived = f"{number}-z{int(now * 1000)}"
            if not re.fullmatch(CASE_NO, archived):
                raise ApiError(409, f"档案 {number} 编号过长，无法安全归档，请人工处理")
            with_case_no = db.execute(
                """UPDATE cases SET deleted_at=?, original_no=?, case_no=?
                   WHERE case_no=? AND deleted_at IS NULL""",
                (now, number, archived, number))
            if with_case_no.rowcount:
                for table in linked:
                    db.execute(f'UPDATE "{table}" SET case_no=? WHERE case_no=?', (archived, number))
                deleted.append(number)
        return deleted, skipped, denied

    def delete_batch(self, user, numbers):
        """回收站式批量删除：标记 deleted_at 并把档案改挂归档编号释放原编号。

        原编号立即供新档递补复用，回收站档案以 -z{id} 归档号保存，恢复时改回。
        无权限或已删除的档归入 denied；仍有识别任务运行中的档归入 skipped。
        整个批次记一条审计。
        """
        from backend.app.storage import case_packages  # 延迟导入：case_packages 反向依赖本模块的 ApiError。
        unique = list(dict.fromkeys(value.strip() for value in numbers
                                    if isinstance(value, str) and value.strip()))
        if not 1 <= len(unique) <= case_packages.BATCH_LIMIT:
            raise ApiError(422, f"请选择 1–{case_packages.BATCH_LIMIT} 个档案")
        with self.db(write=True) as db:
            now = time.time()
            # 改挂归档号会让父子表瞬时互相指不上：外键推迟到提交时统一校验。
            db.execute("PRAGMA defer_foreign_keys=ON")
            deleted, skipped, denied = self._archive_case_numbers(db, user, unique, now)
            audit_log.record(db, user, "case.delete_batch", resource=f"cases:{len(unique)}",
                             after={"deleted": deleted, "skipped": skipped, "denied": denied},
                             ip=user.get("ip", ""))
        return {"deleted": deleted, "skipped": skipped, "denied": denied}

    def delete_case_batch(self, user, batch_id):
        """软删除子档案及其有效公司档案；有进行中上传或忙碌任务时整批拒绝。"""
        from backend.app.storage import case_batches
        with self.db(write=True) as db:
            batch = case_batches.require(db, user, batch_id)
            uploads_exist = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='upload_batches'"
            ).fetchone() is not None
            if uploads_exist and db.execute(
                """SELECT 1 FROM upload_batches
                   WHERE archive_batch_id=? AND status IN ('uploading','failed') LIMIT 1""",
                (batch["id"],),
            ).fetchone():
                raise ApiError(409, "该子档案仍有进行中的上传任务，请先完成或删除上传任务")
            rows = db.execute(
                """SELECT case_no FROM cases
                   WHERE batch_id=? AND deleted_at IS NULL ORDER BY case_no""",
                (batch["id"],),
            ).fetchall()
            numbers = [row["case_no"] for row in rows]
            now = time.time()
            db.execute("PRAGMA defer_foreign_keys=ON")
            deleted, skipped, denied = (
                self._archive_case_numbers(db, user, numbers, now) if numbers else ([], [], [])
            )
            if skipped or denied:
                detail = skipped[0]["reason"] if skipped else "存在无权访问的档案"
                raise ApiError(409, f"无法删除子档案：{detail}")
            db.execute("UPDATE case_batches SET deleted_at=? WHERE id=?", (now, batch["id"]))
            audit_log.record(
                db, user, "case.batch_delete", resource=f"case-batch:{batch['id']}",
                before={"name": batch["name"], "day": batch["batch_day"],
                        "case_type": batch["case_type"], "case_count": len(numbers)},
                after={"deleted_cases": len(deleted)}, ip=user.get("ip", ""),
            )
        return {"deleted": True, "batch_id": batch["id"], "deleted_cases": deleted,
                "skipped": skipped, "denied": denied}

    def restore(self, user, number):
        with self.db(write=True) as db:
            self.require_case(db, number, user, include_deleted=True)
            if not db.execute("SELECT 1 FROM cases WHERE case_no=? AND deleted_at IS NOT NULL",
                              (number,)).fetchone():
                raise ApiError(409, "档案不在回收站中")
            original = db.execute("SELECT original_no FROM cases WHERE case_no=?", (number,)).fetchone()
            original = original["original_no"] if original else None
            if original:
                if db.execute("SELECT 1 FROM cases WHERE case_no=?", (original,)).fetchone():
                    raise ApiError(409, f"原编号 {original} 已被新档案使用，无法恢复；请先把档案改回其他编号")
            target = original or number
            # 若原子档案已被删除：优先归入同账号、同日期、同公司类型的当前活动子档案；
            # 没有活动子档案时恢复原子档案，避免恢复后的档案落成无归属数据。
            case_row = db.execute("SELECT batch_id FROM cases WHERE case_no=?", (number,)).fetchone()
            batch_id = case_row["batch_id"] if case_row else None
            if batch_id is not None:
                batch = db.execute(
                    """SELECT id,owner_id,batch_day,case_type,deleted_at
                       FROM case_batches WHERE id=?""", (batch_id,),
                ).fetchone()
                if batch and batch["deleted_at"] is not None:
                    active = db.execute(
                        """SELECT id FROM case_batches
                           WHERE owner_id=? AND batch_day=? AND case_type=?
                             AND deleted_at IS NULL LIMIT 1""",
                        (batch["owner_id"], batch["batch_day"], batch["case_type"]),
                    ).fetchone()
                    if active:
                        batch_id = active["id"]
                    else:
                        db.execute("UPDATE case_batches SET deleted_at=NULL WHERE id=?", (batch["id"],))
                        batch_id = batch["id"]
            # 改回原编号同样让父子表瞬时指不上：外键推迟到提交时统一校验。
            db.execute("PRAGMA defer_foreign_keys=ON")
            skip = {"cases", "audit_logs", "smarty_calls", "daily_case_counters", "sqlite_sequence"}
            linked = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                      if row[0] not in skip and not row[0].startswith("sqlite_")
                      and "case_no" in {column[1] for column in db.execute(f'PRAGMA table_info("{row[0]}")')}]
            db.execute(
                """UPDATE cases SET case_no=?, original_no=NULL, deleted_at=NULL, batch_id=?
                   WHERE case_no=?""", (target, batch_id, number),
            )
            if target != number:
                for table in linked:
                    db.execute(f'UPDATE "{table}" SET case_no=? WHERE case_no=?', (target, number))
            audit_log.record(db, user, "case.restore", case_no=target, resource=f"case:{target}",
                             ip=user.get("ip", ""))
        return self.detail(target, user)

    def claim(self):
        with self.db(write=True) as db:
            row = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY queued,id LIMIT 1").fetchone()
            if row is None:
                return None
            now = time.time()
            db.execute("""UPDATE jobs SET status='running',stage='read',progress=1,started=?,
                          message='正在读取本地原件' WHERE id=?""", (now, row["id"]))
            return {**dict(row), "started": now}

    def progress(self, job, stage, percent, message):
        with self.db(write=True) as db:
            db.execute("UPDATE jobs SET stage=?,progress=?,message=? WHERE id=?", (stage, percent, message, job["id"]))

    @staticmethod
    def matches_original(path, expected):
        """Cached OCR and page coordinates refer to the bytes initially uploaded."""
        digest = sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024**2):
                digest.update(chunk)
        return digest.hexdigest() == expected

    def recognize(self, job, ocr=None):
        number = job["case_no"]
        timing = {"queue_ms": round(max(0, job["started"] - job["queued"]) * 1000),
                  "ocr_ms": 0, "read_ms": 0, "extract_ms": 0}
        try:
            self.process(job, number, timing, ocr if ocr is not None else self.ocr)
        except Exception:
            # Persist a safe result. Exception text may contain names, paths or OCR snippets.
            self.finish_failed(job, timing, "识别或结果存储失败，可重试同一档案")

    def review_sheet_images(self, number, ocr):
        """按截图内容复核地址表截图类型，返回更新后的类型变更。"""
        if ocr is None:
            return {}
        with self.db() as db:
            images = [dict(row) for row in db.execute(
                """SELECT position,kind,filename FROM case_sheet_images
                   WHERE case_no=? AND kind IN ('smarty','street_view','duplicate_check')""", (number,))]
        changes = {}
        for image in images:
            path = self.sheet_image_dir(number) / image["filename"]
            try:
                raw = recognition.read_original(path, ocr, lambda *_: None)
            except Exception:
                continue
            rows = [demo.Region(text, page, loc if isinstance(loc, int) else tuple(loc))
                    for text, page, loc in raw["rows"]]
            kind, basis = sorting_attachments.sheet_image_kind(rows, image["kind"])
            if kind != image["kind"]:
                changes[image["position"]] = (image["kind"], kind, basis)
        if changes:
            with self.db(write=True) as db:
                for position, (_, kind, _) in changes.items():
                    db.execute("""UPDATE case_sheet_images SET kind=?
                                  WHERE case_no=? AND position=?""", (kind, number, position))
        return changes

    def process(self, job, number, timing, ocr=None):
        ocr = ocr if ocr is not None else self.ocr
        with self.db() as db:
            docs = [dict(row) for row in db.execute("SELECT * FROM documents WHERE case_no=? ORDER BY id", (number,))]
            case = db.execute("SELECT sheet_officer FROM cases WHERE case_no=?", (number,)).fetchone()
        texts, read_errors = {}, {}
        for index, doc in enumerate(docs, 1):
            percent = 2 + 75 * (index - 1) // max(1, len(docs))
            self.progress(job, "read", percent, f"正在读取第 {index}/{len(docs)} 份材料")

            def on_page(page, engine):
                label = "文本层直读" if engine == "pdf_text" else "RapidOCR"
                self.progress(job, "ocr" if engine == "rapidocr" else "read",
                              percent, f"第 {index}/{len(docs)} 份 · 第 {page} 页 · {label}")

            def measure_ocr(image):
                self.progress(job, "ocr", percent, f"第 {index}/{len(docs)} 份 · 正在运行本地 RapidOCR")
                started = time.perf_counter()
                try:
                    return ocr(image)
                finally:
                    timing["ocr_ms"] += (time.perf_counter() - started) * 1000

            started = time.perf_counter()
            try:
                path = self.originals / doc["path"]
                if not self.matches_original(path, doc["digest"]):
                    read_errors[doc["id"]] = "original_changed"
                    continue
                cached = json.loads(doc["cached"]) if doc["cached"] and not job["force"] else None
                # 旧 PDF 缓存的文本行可能合并了两个表格列。只为旧 PDF 升级证据布局，图片和 TXT 可直接复用。
                if cached and path.suffix.lower() == ".pdf" and not cached.get("split_cells"):
                    cached = None
                result = cached or recognition.read_original(path, measure_ocr, on_page, layout=True)
            except recognition.ProcessingLimit:
                read_errors[doc["id"]] = "processing_limit"
                continue
            except recognition.OCRFailure:
                read_errors[doc["id"]] = "ocr_failed"
                continue
            except FileNotFoundError:
                read_errors[doc["id"]] = "original_changed"
                continue
            except (ValueError, RuntimeError, OSError, OverflowError):
                read_errors[doc["id"]] = "unreadable"
                continue
            finally:
                timing["read_ms"] += (time.perf_counter() - started) * 1000
            texts[doc["id"]] = result
            if not cached:
                with self.db(write=True) as db:
                    db.execute("UPDATE documents SET cached=? WHERE id=?", (json.dumps(result), doc["id"]))
        if not texts:
            self.finish_failed(job, timing, "没有材料可以读取，请检查逐文件识别结果",
                               {doc_id: {"ocr_status": status} for doc_id, status in read_errors.items()})
            return
        self.progress(job, "extract", 85, "正在提取字段、定位原件并检查证据")
        started = time.perf_counter()
        fields, checks, documents = recognition.extract_case(
            docs, texts, read_errors=read_errors, originals=self.originals, ocr=ocr,
            sheet_officer=case["sheet_officer"] if case and "sheet_officer" in case.keys() else "",
        )
        sheet_changes = self.review_sheet_images(number, ocr)
        labels = {"smarty": "地址查验", "street_view": "地址街景", "duplicate_check": "查重"}
        for position, (before, after, _) in sorted(sheet_changes.items()):
            checks.append(recognition.issue(
                "sheet_image_content_reclassified",
                f"公司地址表截图第 {position} 张列名为{labels.get(before, before)}，"
                f"正文显示为{labels.get(after, after)}，已按内容归类"))
        timing["extract_ms"] = (time.perf_counter() - started) * 1000
        payload = {"fields": fields, "checks": checks, "documents": documents}
        if self.agents is not None:
            self.progress(job, "agent_review", 92, "正在收集可选模型的复核建议")
            started = time.perf_counter()
            if hasattr(self.agents, "run"):
                kinds = {int(key): value.get("doc_type") for key, value in documents.items()}
                fields, agent_stats, review = self.agents.run(
                    number, self.originals, docs, texts, fields,
                    force=bool(job["force"]), ocr_fields=kinds)
                review_checks = []
                if agent_stats["timeout"]:
                    review_checks.append(recognition.issue(
                        "agent_vision_timeout", "视觉候选超时，已保留本地 OCR 结果", status="warn"))
                if agent_stats["unavailable"]:
                    review_checks.append(recognition.issue(
                        "agent_vision_unavailable", "视觉候选暂不可用，已保留本地 OCR 结果", status="warn"))
                if agent_stats["improved"]:
                    review_checks.append(recognition.issue(
                        "agent_vision_improved", "视觉候选补充了低置信字段，已按阈值复核", status="warn"))
                if agent_stats.get("conflicts"):
                    review_checks.append(recognition.issue(
                        "agent_vision_conflict", "视觉核验与本地字段不一致，已保留本地值，请对照原件复核", status="warn"))
            else:
                review, review_checks = recognition.review_with_agents(
                    self.agents, number, self.originals, docs, texts, fields)
            timing["agent_ms"] = (time.perf_counter() - started) * 1000
            payload["agent_review"] = review
            checks.extend(review_checks)
        result = json.dumps(payload)
        with self.db(write=True) as db:
            db.execute("UPDATE cases SET result=? WHERE case_no=?", (result, number))
            db.execute("""UPDATE jobs SET status='succeeded',stage='done',progress=100,message='字段与校验已更新',
                          timings=? WHERE id=?""", (self.finish_timing(job, timing), job["id"]))
        try:
            from backend.app.services import address_evidence
            if getattr(self, "threads", None):
                address_evidence.auto_collect(self, number)
        except Exception:
            # 地址证据是后置流程，失败不能把已完成的识别任务改成失败。
            pass

    @staticmethod
    def finish_timing(job, timing):
        return json.dumps({**{key: round(value) for key, value in timing.items()},
                           "total_ms": round(max(0, time.time() - job["queued"]) * 1000)})

    def finish_failed(self, job, timing, message, documents=None):
        with self.db(write=True) as db:
            if documents is not None:
                row = db.execute("SELECT result FROM cases WHERE case_no=?", (job["case_no"],)).fetchone()
                result = json.loads(row["result"])
                result["documents"] = documents
                db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps(result), job["case_no"]))
            db.execute("""UPDATE jobs SET status='failed',stage='done',error_message=?,timings=? WHERE id=?""",
                       (message, self.finish_timing(job, timing), job["id"]))

    def lane_ocr(self, index):
        """每个 Worker 持有独立 OCR 实例；首个 Worker 复用启动时已预热的实例。"""
        class UnavailableOCR:
            def __call__(self, *args, **kwargs):
                raise RuntimeError("ocr_runtime_unavailable")

        if index == 1 and self.ocr is not None:
            return self.ocr
        if self.ocr_factory is None:
            return self.ocr
        if getattr(self.local, "ocr", None) is None:
            try:
                self.local.ocr = self.ocr_factory()
            except (ImportError, OSError):
                # 原生扩展故障时不让 Worker 线程退出，任务仍可留下可重试的失败结果。
                self.local.ocr = UnavailableOCR()
        return self.local.ocr

    def run_worker(self, index=1):
        while not self.stop.is_set():
            job = self.claim()
            if job:
                self.recognize(job, self.lane_ocr(index))
                continue
            # Worker 空闲时才清信号并等待；上传或重试会立即唤醒全部 Worker。
            self.wake.wait(1)
            self.wake.clear()
