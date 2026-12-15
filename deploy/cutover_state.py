"""Capture a non-secret production cutover inventory from SQLite."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3


def canonical_hash(values):
    payload = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def grouped(db, sql):
    return {str(key): count for key, count in db.execute(sql)}


def snapshot(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination.unlink()
    with closing(sqlite3.connect(source, timeout=30)) as source_db:
        source_db.execute("PRAGMA query_only=ON")
        source_db.execute("PRAGMA temp_store=MEMORY")
        with closing(sqlite3.connect(destination)) as target_db:
            source_db.backup(target_db)
            target_db.execute("PRAGMA journal_mode=DELETE")


def capture(database):
    with closing(sqlite3.connect(database, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA temp_store=MEMORY")
        tables = {
            row["name"] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")
        }
        batch_columns = (
            {row["name"] for row in db.execute("PRAGMA table_info(address_evidence_batches)")}
            if "address_evidence_batches" in tables else set()
        )
        batch_scope = "b.scope" if "scope" in batch_columns else "NULL AS scope"
        batch_launch = "b.launch_group" if "launch_group" in batch_columns else "NULL AS launch_group"
        explicit_scope = "scope" if "scope" in batch_columns else "NULL AS scope"

        def count(table):
            return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] if table in tables else 0

        upload_statuses = grouped(
            db, "SELECT status,COUNT(*) FROM upload_files GROUP BY status"
        ) if "upload_files" in tables else {}
        upload_batches = [
            dict(row) for row in db.execute(
                """
                SELECT b.token,b.status,b.created_at,b.expires_at,
                       COUNT(f.token) AS files,
                       SUM(CASE WHEN f.status='pending' THEN 1 ELSE 0 END) AS pending,
                       SUM(CASE WHEN f.status='uploaded' THEN 1 ELSE 0 END) AS uploaded
                FROM upload_batches b
                LEFT JOIN upload_groups g ON g.batch_token=b.token
                LEFT JOIN upload_files f ON f.group_token=g.token
                GROUP BY b.token
                HAVING SUM(CASE WHEN f.status IN ('pending','uploaded') THEN 1 ELSE 0 END) > 0
                ORDER BY b.created_at
                """
            )
        ] if {"upload_batches", "upload_files"} <= tables else []
        for batch in upload_batches:
            batch["batch_fingerprint"] = sha256(
                str(batch.pop("token")).encode()).hexdigest()[:16]
        edits = [
            [row["case_no"], row["edits"] or "{}"]
            for row in db.execute("SELECT case_no,edits FROM cases ORDER BY case_no")
            if row["edits"] not in (None, "", "{}")
        ]
        document_identity = [
            [row["id"], row["case_no"], row["role"], row["digest"], row["size"]]
            for row in db.execute(
                "SELECT id,case_no,role,digest,size FROM documents ORDER BY id")
        ]
        evidence_identity = [
            [row["id"], row["case_no"], row["kind"], row["status"], row["document_id"],
             row["captured_at"], row["invalid"], row["superseded"], row["manual"]]
            for row in db.execute(
                "SELECT id,case_no,kind,status,document_id,captured_at,invalid,"
                "superseded,manual FROM address_evidence_versions ORDER BY id")
        ]
        active_items = [
            dict(row) for row in db.execute(
                """
                SELECT i.id,i.batch_id,i.case_no,i.status,i.attempts,i.reason,
                       i.completed_kinds_json,i.lease_owner,i.lease_until,i.started_at,
                       b.status AS batch_status,b.origin,
                       """ + batch_scope + "," + batch_launch + """
                FROM address_evidence_items i
                JOIN address_evidence_batches b ON b.id=i.batch_id
                WHERE i.status IN ('queued','running','needs_login','needs_network')
                ORDER BY i.id
                """
            )
        ]
        for item in active_items:
            item["lease_owner_present"] = bool(item.pop("lease_owner"))
        explicit = {
            "batch_213": dict(db.execute(
                "SELECT id,status,total,completed,succeeded,needs_review,failed,"
                "pause_reason,origin," + explicit_scope +
                " FROM address_evidence_batches WHERE id=213"
            ).fetchone() or {}),
            "item_1121": dict(db.execute(
                "SELECT id,batch_id,case_no,status,attempts,reason,lease_owner,"
                "lease_until,started_at FROM address_evidence_items WHERE id=1121"
            ).fetchone() or {}),
        }
        return {
            "schema_version": db.execute("PRAGMA user_version").fetchone()[0],
            "integrity": db.execute("PRAGMA integrity_check").fetchone()[0],
            "counts": {
                table: count(table)
                for table in (
                    "accounts", "cases", "documents", "jobs", "intake_entries",
                    "case_material_types", "upload_batches", "upload_files",
                    "address_evidence_batches", "address_evidence_items",
                    "address_evidence_versions", "address_evidence_challenges",
                    "audit_logs",
                )
            },
            "job_statuses": grouped(db, "SELECT status,COUNT(*) FROM jobs GROUP BY status"),
            "address_batch_statuses": grouped(
                db, "SELECT status,COUNT(*) FROM address_evidence_batches GROUP BY status"),
            "address_item_statuses": grouped(
                db, "SELECT status,COUNT(*) FROM address_evidence_items GROUP BY status"),
            "upload_statuses": upload_statuses,
            "unfinished_upload_batches": upload_batches,
            "explicit_tasks": explicit,
            "active_address_items": active_items,
            "fingerprints": {
                "manual_edits": {"count": len(edits), "sha256": canonical_hash(edits)},
                "documents": {"count": len(document_identity),
                              "sha256": canonical_hash(document_identity)},
                "evidence_versions": {"count": len(evidence_identity),
                                      "sha256": canonical_hash(evidence_identity)},
            },
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    source_root = Path(args.root).resolve()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    database = output / f"cases-{stamp}.sqlite3"
    snapshot(source_root / "cases.sqlite3", database)
    result = {
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_root": str(source_root),
        "snapshot_database": database.name,
        "snapshot_sha256": sha256(database.read_bytes()).hexdigest(),
        "inventory": capture(database),
    }
    manifest = output / f"cutover-state-{stamp}.json"
    manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    inventory = result["inventory"]
    print(json.dumps({
        "captured_at": result["captured_at"],
        "manifest": str(manifest),
        "snapshot_sha256": result["snapshot_sha256"],
        "schema_version": inventory["schema_version"],
        "integrity": inventory["integrity"],
        "counts": inventory["counts"],
        "job_statuses": inventory["job_statuses"],
        "address_batch_statuses": inventory["address_batch_statuses"],
        "address_item_statuses": inventory["address_item_statuses"],
        "upload_statuses": inventory["upload_statuses"],
        "unfinished_upload_batches": inventory["unfinished_upload_batches"],
        "explicit_tasks": inventory["explicit_tasks"],
        "active_address_items": len(inventory["active_address_items"]),
        "fingerprints": inventory["fingerprints"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
