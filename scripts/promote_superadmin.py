"""把指定现有账号一次性升级为 superadmin。

入口：python scripts/promote_superadmin.py --root .local/recognition --username local-admin
只改目标账号，不批量提升其他 admin。旧库首次运行时由 Store 完成幂等迁移。
"""
import argparse
from pathlib import Path
import sys

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE))

from backend.app import audit
from backend.app.storage.local_case_store import ApiError, Store


def main():
    parser = argparse.ArgumentParser(description="把现有 BOND 账号升级为超级管理员")
    parser.add_argument("--root", default=str(WORKSPACE / ".local" / "recognition"))
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    root = Path(args.root)
    if not root.is_absolute():
        root = WORKSPACE / root
    if not (root / "cases.sqlite3").is_file():
        raise SystemExit(f"账号库不存在：{root / 'cases.sqlite3'}")
    store = Store(root)
    with store.db(write=True) as db:
        row = db.execute("SELECT * FROM accounts WHERE username=?", (args.username,)).fetchone()
        if row is None:
            raise SystemExit(f"账号不存在：{args.username}")
        if row["role"] == "superadmin":
            print(f"{args.username} 已是 superadmin")
            return
        db.execute("UPDATE accounts SET role='superadmin',status='active',locked_until=NULL,failed_logins=0 WHERE id=?",
                   (row["id"],))
        audit.record(db, {"id": None, "username": "cli"}, "account.promote_superadmin",
                     target_id=row["id"], resource=f"account:{row['id']}",
                     before={"role": row["role"]}, after={"role": "superadmin"})
    print(f"已升级 {args.username} 为 superadmin")


if __name__ == "__main__":
    try:
        main()
    except ApiError as error:
        raise SystemExit(error.detail) from None
