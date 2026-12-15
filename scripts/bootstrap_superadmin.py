"""Create or promote the initial production superadmin without interactive input.

The password is read from a protected file and is never printed. This command is
intended for empty-environment bootstrap; normal deployment uses the existing
idempotent promote script.
"""
import argparse
from pathlib import Path
import sys

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE))

from backend.app import audit
from backend.app.storage.local_case_store import Store


def main():
    parser = argparse.ArgumentParser(description="Create or promote BOND superadmin")
    parser.add_argument("--root", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--password-file")
    args = parser.parse_args()
    root = Path(args.root)
    if not root.is_absolute():
        raise SystemExit("--root must be absolute")
    store = Store(root)
    with store.db() as db:
        row = db.execute("SELECT * FROM accounts WHERE username=?", (args.username,)).fetchone()
    if row is None:
        if not args.password_file:
            raise SystemExit("--password-file is required when creating the account")
        path = Path(args.password_file)
        if not path.is_file():
            raise SystemExit("password file does not exist")
        password = path.read_text(encoding="utf-8").rstrip("\r\n")
        if not 8 <= len(password) <= 128:
            raise SystemExit("password length must be 8-128 characters")
        store.add_account(args.username, password, "superadmin")
        print(f"created superadmin: {args.username}")
        return
    with store.db(write=True) as db:
        if row["role"] == "superadmin" and row["status"] == "active":
            print(f"superadmin already present: {args.username}")
            return
        db.execute(
            "UPDATE accounts SET role='superadmin',status='active',"
            "locked_until=NULL,failed_logins=0 WHERE id=?",
            (row["id"],),
        )
        audit.record(
            db,
            {"id": None, "username": "cli"},
            "account.bootstrap_superadmin",
            target_id=row["id"],
            resource=f"account:{row['id']}",
            before={"role": row["role"], "status": row["status"]},
            after={"role": "superadmin", "status": "active"},
        )
    print(f"promoted superadmin: {args.username}")


if __name__ == "__main__":
    main()
