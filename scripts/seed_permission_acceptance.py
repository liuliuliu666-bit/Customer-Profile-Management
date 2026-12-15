"""生成权限验收专用账号和档案，不触碰真实识别库。

入口：python scripts/seed_permission_acceptance.py --root .local/permission-acceptance
重复运行保持账号和档案幂等，密码仅用于本机合成验收。
"""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import secrets
import sys

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE))

from backend.app import accounts, audit
from backend.app.storage.local_case_store import Store, password_hash
from backend.app.storage.upload_batches import UploadBatchStore

PASSWORD = "12345678"
ACCOUNTS = (
    ("perm-boss", "验收老板", "superadmin", "active"),
    ("perm-boss-2", "验收老板乙", "superadmin", "active"),
    ("perm-admin", "验收管理员", "admin", "active"),
    ("perm-user-a", "验收用户甲", "user", "active"),
    ("perm-user-b", "验收用户乙", "user", "active"),
    ("perm-pending", "待审用户", "user", "pending"),
    ("perm-disabled", "禁用用户", "user", "disabled"),
)
CASES = (
    ("BOSS-A", "perm-boss", "BOSS ONLY COMPANY LLC"),
    ("ADMIN-A", "perm-admin", "ADMIN ONLY COMPANY LLC"),
    ("USER-A", "perm-user-a", "USER A COMPANY LLC"),
    ("USER-B", "perm-user-b", "USER B COMPANY LLC"),
    ("EVIDENCE-A", "perm-user-a", "EVIDENCE ACCEPTANCE LLC"),
    ("EVIDENCE-B", "perm-user-b", "EVIDENCE B ACCEPTANCE LLC"),
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(WORKSPACE / ".local" / "permission-acceptance"))
    args = parser.parse_args()
    root = Path(args.root)
    if not root.is_absolute():
        root = WORKSPACE / root
    if not root.resolve().is_relative_to((WORKSPACE / ".local").resolve()):
        raise SystemExit("验收数据必须位于 .local")
    store = Store(root)
    with store.db(write=True) as db:
        db.execute("""UPDATE address_evidence_items SET status='cancelled'
                      WHERE status IN ('queued','running')""")
        db.execute("""UPDATE address_evidence_batches SET status='cancelled'
                      WHERE status IN ('queued','running','paused','needs_login','needs_network')""")
    ids = {}
    for username, display_name, role, status in ACCOUNTS:
        with store.db() as db:
            row = db.execute("SELECT * FROM accounts WHERE username=?", (username,)).fetchone()
        if row:
            ids[username] = row["id"]
            salt = secrets.token_hex(16)
            with store.db(write=True) as db:
                db.execute("UPDATE accounts SET secret=? WHERE id=?",
                           (salt + ":" + password_hash(PASSWORD, salt), row["id"]))
            continue
        ids[username] = accounts.add_account(
            store, username, PASSWORD, role, display_name=display_name,
            status="active", approved_by=ids.get("perm-boss") if role != "superadmin" else None,
        )
        if status != "active":
            with store.db(write=True) as db:
                db.execute("UPDATE accounts SET status=?,approved_by=?,approved_at=NULL WHERE id=?",
                           (status, ids.get("perm-admin"), ids[username]))
    for number, username, company in CASES:
        with store.db(write=True) as db:
            db.execute("""INSERT OR IGNORE INTO cases(case_no,owner_id,case_type,note,created_at,result)
                          VALUES (?,?,'client','权限验收',?,?)""",
                       (number, ids[username], datetime.now(timezone.utc).isoformat(),
                        '{"fields":[{"key":"company.name","label":"公司名称","group":"company","value":"%s",'
                        '"required":false,"status":"extracted"}],"checks":[],"documents":{}}' % company))
            db.execute("UPDATE cases SET result=? WHERE case_no=?", (
                '{"fields":[{"key":"company.name","label":"公司名称","group":"company","value":"%s",'
                '"required":false,"status":"extracted"}],"checks":[],"documents":{}}' % company, number))
            existing = db.execute("SELECT id FROM documents WHERE case_no=?", (number,)).fetchone()
            if not existing:
                contents = f"{company}\nPERMISSION ACCEPTANCE\n".encode()
                digest = sha256(contents).hexdigest()
                filename = number.lower() + ".txt"
                path = store.originals / filename
                path.write_bytes(contents)
                db.execute("""INSERT INTO documents(case_no,filename,path,mime,size,role,digest)
                              VALUES (?,?,?,?,?,'primary',?)""",
                           (number, filename, filename, "text/plain", len(contents), digest))
            if number in ("EVIDENCE-A", "EVIDENCE-B", "BOSS-A"):
                address = {
                    "EVIDENCE-A": "600 WILSHIRE BLVD SUITE 100, LOS ANGELES, CA 90017",
                    "EVIDENCE-B": "275 BOERUM ST, BROOKLYN, NY 11206",
                    "BOSS-A": "16133 VENTURA BLVD SUITE 300, ENCINO, CA 91436",
                }[number]
                db.execute("UPDATE cases SET result=? WHERE case_no=?", (json.dumps({
                    "fields": [
                        {"key": "company.name", "label": "公司名称", "group": "company",
                         "value": company, "required": False, "status": "extracted"},
                        {"key": "company.principal_address", "label": "主要办公地址", "group": "company",
                         "value": address,
                         "required": False, "status": "extracted"},
                        {"key": "officer.name", "label": "法人", "group": "person",
                         "value": "AVERY ACCEPTANCE", "required": False, "status": "extracted"},
                    ], "checks": [], "documents": {},
                }, ensure_ascii=False), number))
    UploadBatchStore(store)
    with store.db(write=True) as db:
        for token, username in (("a" * 32, "perm-user-a"), ("b" * 32, "perm-user-b")):
            db.execute("""INSERT OR IGNORE INTO upload_batches
                (token,owner_id,case_type,note,status,created_at,expires_at)
                VALUES (?,?,'client','权限批次','uploading',?,9999999999)""",
                (token, ids[username], datetime.now(timezone.utc).timestamp()))
    with store.db(write=True) as db:
        audit.record(db, {"id": None, "username": "acceptance-seed"}, "account.seed",
                     resource="permission-acceptance", after={"accounts": len(ACCOUNTS), "cases": len(CASES)})
    print(f"已准备 {len(ACCOUNTS)} 个账号和 {len(CASES)} 个档案：{root}")
    print(f"统一密码：{PASSWORD}")


if __name__ == "__main__":
    main()
