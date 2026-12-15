"""Build immutable BOND releases and snapshot or restore persistent data.

The tool never embeds environment-file values in manifests. Database snapshots
use SQLite's backup API, and copied originals are checked against document
digests stored in that snapshot before a backup is accepted.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile


BACKUP_FORMAT = 1
DATA_DIRECTORIES = (
    "originals",
    "upload-batches",
    "sorting",
    "address-evidence-challenges",
)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def hash_file(path):
    digest = sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def tree_digest(root, *, exclude=()):
    root = Path(root)
    excluded = {Path(item).as_posix() for item in exclude}
    digest = sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        relative = path.relative_to(root).as_posix()
        if relative in excluded:
            continue
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(hash_file(path).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def file_records(root):
    root = Path(root)
    records = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        records.append({
            "path": path.relative_to(root).as_posix(),
            "size": path.stat().st_size,
            "sha256": hash_file(path),
        })
    return records


def copy_path(source, destination):
    source = Path(source)
    destination = Path(destination)
    if not source.exists():
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        try:
            shutil.copytree(source, destination, symlinks=True, dirs_exist_ok=True)
        except (OSError, shutil.Error) as error:
            if os.name != "nt":
                raise
            # Chrome 缓存可超过 MAX_PATH；robocopy 支持长路径并保留目录时间。
            result = subprocess.run(
                [
                    "robocopy", str(source.resolve()), str(destination.resolve()),
                    "/E", "/COPY:DAT", "/DCOPY:DAT", "/R:1", "/W:1",
                    "/NFL", "/NDL", "/NJH", "/NJS", "/NP",
                ],
                text=True,
                capture_output=True,
                errors="replace",
            )
            if result.returncode >= 8:
                detail = (result.stdout or result.stderr or str(error)).strip()
                raise OSError(f"robocopy failed with exit {result.returncode}: {detail}")
    else:
        shutil.copy2(source, destination)
    return True


def executable_version(command):
    try:
        result = subprocess.run(
            command, text=True, capture_output=True, timeout=15, check=True)
        return result.stdout.strip() or result.stderr.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def package_version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def source_schema_version(root):
    path = Path(root) / "backend/app/storage/local_case_store.py"
    if not path.is_file():
        raise ValueError(f"SCHEMA_VERSION source is missing: {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("SCHEMA_VERSION = "):
            return int(line.split("=", 1)[1].strip())
    # 显式版本在 schema 1 前才引入；旧提交的 SQLite user_version 固定为 0。
    return 0


def git(*args, cwd=None):
    return subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=True
    ).stdout.strip()


def build_release(args):
    root = Path(args.root).resolve()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    status = git("status", "--porcelain", cwd=root)
    commit = git("rev-parse", f"{args.commit or 'HEAD'}^{{commit}}", cwd=root)
    head = git("rev-parse", "HEAD", cwd=root)
    if status and commit == head and not args.allow_dirty:
        raise ValueError("working tree must be clean before building a release")
    rollback = git(
        "rev-parse",
        f"{args.rollback_commit}^{{commit}}" if args.rollback_commit else f"{commit}^",
        cwd=root,
    )
    branch = git("branch", "--show-current", cwd=root) or "(detached)"
    dist = Path(args.frontend_dist).resolve() if args.frontend_dist else root / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        raise ValueError("frontend/dist/index.html is missing; run the production build first")

    with tempfile.TemporaryDirectory(prefix="bond-release-", dir=output) as temporary:
        stage = Path(temporary) / f"bond-{commit[:12]}"
        stage.mkdir()
        archive = Path(temporary) / "source.tar"
        subprocess.run(
            ["git", "archive", "--format=tar", f"--output={archive}", commit],
            cwd=root, check=True,
        )
        with tarfile.open(archive, "r:") as stream:
            for member in stream.getmembers():
                target = (stage / member.name).resolve()
                if not target.is_relative_to(stage.resolve()):
                    raise ValueError(f"unsafe archive member: {member.name}")
            stream.extractall(stage)
        shutil.copytree(dist, stage / "frontend" / "dist", dirs_exist_ok=True)

        index = (stage / "frontend" / "dist" / "index.html").read_text(encoding="utf-8")
        entry_assets = [
            token.split('src="', 1)[1].split('"', 1)[0]
            for token in index.splitlines() if "<script" in token and 'src="' in token
        ]
        requirements_path = stage / "deploy" / "system-dependencies.json"
        requirements_source = "release"
        if not requirements_path.is_file():
            # 早期 schema 0 提交尚未携带依赖清单，只对此类历史回滚包使用构建机清单。
            requirements_path = root / "deploy" / "system-dependencies.json"
            requirements_source = "builder"
        manifest = {
            "manifest_version": 1,
            "application": "BOND",
            "release": {
                "git_commit": commit,
                "branch": branch,
                "rollback_commit": rollback,
                "worktree_clean": not bool(status),
                "deployment_status": "not_deployed",
                "generated_at": utc_now(),
                "deployed_at": None,
            },
            "build": {
                "commands": [
                    "node frontend/node_modules/vite/bin/vite.js build --configLoader runner",
                    "python -B -m unittest discover -s backend/tests",
                    "node --experimental-strip-types --test frontend/tests/*.test.mjs",
                    "node frontend/node_modules/vue-tsc/bin/vue-tsc.js --noEmit",
                ],
                "python": sys.version,
                "node": executable_version(["node", "--version"]),
                "pnpm": executable_version(["pnpm.cmd", "--version"])
                        or executable_version(["pnpm", "--version"]),
                "platform": platform.platform(),
                "frontend_dist_source": "explicit" if args.frontend_dist else "working-tree",
                "packages": {
                    name: package_version(name)
                    for name in (
                        "PyMuPDF", "Pillow", "numpy", "rapidocr-onnxruntime",
                        "onnxruntime", "zxing-cpp", "opencv-python", "playwright",
                    )
                },
            },
            "artifacts": {
                "source_tree_sha256": tree_digest(stage),
                "frontend_tree_sha256": tree_digest(stage / "frontend" / "dist"),
                "entry_assets": entry_assets,
            },
            "database": {
                "schema_version": source_schema_version(stage),
                "migration_status": "not_run_on_deployment_target",
            },
            "server_requirements": {
                "system_dependencies": json.loads(
                    requirements_path.read_text(encoding="utf-8")
                ),
                "system_dependencies_source": requirements_source,
                "persistent_root": "/srv/bond-data",
                "api_bind": "127.0.0.1:8871",
                "worker_debug_bind": "127.0.0.1:9223",
            },
        }
        (stage / "release-manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        sums = [
            f"{record['sha256']}  {record['path']}"
            for record in file_records(stage)
            if record["path"] != "SHA256SUMS"
        ]
        (stage / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")
        artifact = output / f"bond-{commit[:12]}.tar.gz"
        with tarfile.open(artifact, "w:gz") as stream:
            stream.add(stage, arcname=stage.name)
        artifact.with_suffix(artifact.suffix + ".sha256").write_text(
            f"{hash_file(artifact)}  {artifact.name}\n", encoding="utf-8")
        print(json.dumps({
            "artifact": str(artifact),
            "sha256": hash_file(artifact),
            "manifest": manifest,
        }, ensure_ascii=False, indent=2))


def sqlite_snapshot(source, destination):
    source = Path(source)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source, timeout=30)) as source_db:
        source_db.execute("PRAGMA query_only=ON")
        source_db.execute("PRAGMA temp_store=MEMORY")
        with closing(sqlite3.connect(destination)) as target_db:
            source_db.backup(target_db)
            target_db.execute("PRAGMA journal_mode=DELETE")
            integrity = target_db.execute("PRAGMA integrity_check").fetchone()[0]
            schema_version = target_db.execute("PRAGMA user_version").fetchone()[0]
    if integrity != "ok":
        raise ValueError(f"SQLite backup integrity failed: {integrity}")
    return {"integrity": integrity, "schema_version": schema_version}


def database_summary(path):
    with closing(sqlite3.connect(Path(path), timeout=20)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA temp_store=MEMORY")
        tables = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")
        }

        def count(name):
            return db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] if name in tables else 0

        return {
            "tables": len(tables - {"sqlite_sequence"}),
            "accounts": count("accounts"),
            "cases": count("cases"),
            "documents": count("documents"),
            "jobs": count("jobs"),
            "address_evidence_versions": count("address_evidence_versions"),
            "upload_batches": count("upload_batches"),
        }


def verify_documents(database, data_root):
    with closing(sqlite3.connect(Path(database), timeout=20)) as db:
        db.row_factory = sqlite3.Row
        rows = list(db.execute("SELECT path,digest FROM documents"))
    missing, mismatched = [], []
    for row in rows:
        relative = row["path"]
        path = Path(data_root) / "originals" / relative
        if not path.is_file():
            missing.append(relative)
        elif row["digest"] and hash_file(path) != row["digest"]:
            mismatched.append(relative)
    return {
        "documents": len(rows),
        "verified": len(rows) - len(missing) - len(mismatched),
        "missing": missing,
        "mismatched": mismatched,
    }


def backup_data(args):
    source = Path(args.source_root).resolve()
    destination = Path(args.destination).resolve()
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("backup destination must be absent or empty")
    destination.mkdir(parents=True, exist_ok=True)
    snapshot = destination / "cases.sqlite3"
    sqlite_info = sqlite_snapshot(source / "cases.sqlite3", snapshot)
    copy_path(source / "originals", destination / "originals")
    for name in DATA_DIRECTORIES[1:]:
        copy_path(source / name, destination / name)

    linked = []
    if args.profile:
        copy_path(args.profile, destination / "browser-profile")
        linked.append("browser-profile")
    if args.browser_temp:
        copy_path(args.browser_temp, destination / "browser-temp")
        linked.append("browser-temp")
    if args.challenges:
        copy_path(args.challenges, destination / "challenges")
        linked.append("challenges")
    configs = []
    config_dir = destination / "config"
    for raw in args.config or []:
        path = Path(raw)
        copied = copy_path(path, config_dir / path.name)
        if copied:
            if os.name != "nt":
                (config_dir / path.name).chmod(0o600)
            configs.append(path.name)

    documents = verify_documents(snapshot, destination)
    if documents["missing"] or documents["mismatched"]:
        raise ValueError(
            f"original verification failed: missing={len(documents['missing'])}, "
            f"mismatched={len(documents['mismatched'])}")
    manifest = {
        "backup_format": BACKUP_FORMAT,
        "created_at": utc_now(),
        "source": {
            "database_sha256": hash_file(source / "cases.sqlite3"),
            "database_schema_version": sqlite_info["schema_version"],
        },
        "database": {
            "path": "cases.sqlite3",
            "sha256": hash_file(snapshot),
            "integrity": sqlite_info["integrity"],
            "summary": database_summary(snapshot),
        },
        "documents": documents,
        "copied_directories": list(DATA_DIRECTORIES) + linked,
        "config_names": configs,
        "files": file_records(destination),
    }
    manifest_path = destination / "backup-manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "backup": str(destination),
        "database": manifest["database"],
        "documents": {
            key: value for key, value in documents.items()
            if key not in ("missing", "mismatched")
        },
        "copied_directories": manifest["copied_directories"],
        "config_names": configs,
    }, ensure_ascii=False, indent=2))


def verify_backup(args):
    root = Path(args.backup).resolve()
    manifest = json.loads((root / "backup-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("backup_format") != BACKUP_FORMAT:
        raise ValueError("unsupported backup format")
    changed = []
    for record in manifest["files"]:
        path = root / record["path"]
        if (not path.is_file() or path.stat().st_size != record["size"]
                or hash_file(path) != record["sha256"]):
            changed.append(record["path"])
    with closing(sqlite3.connect(root / "cases.sqlite3", timeout=20)) as db:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        schema_version = db.execute("PRAGMA user_version").fetchone()[0]
    documents = verify_documents(root / "cases.sqlite3", root)
    ok = not changed and integrity == "ok" and not documents["missing"] and not documents["mismatched"]
    result = {
        "ok": ok,
        "changed_files": changed,
        "integrity": integrity,
        "schema_version": schema_version,
        "documents": {
            key: value for key, value in documents.items()
            if key not in ("missing", "mismatched")
        },
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not ok:
        raise SystemExit(1)


def restore_data(args):
    backup = Path(args.backup).resolve()
    target = Path(args.destination).resolve()
    manifest = json.loads((backup / "backup-manifest.json").read_text(encoding="utf-8"))
    for record in manifest["files"]:
        source = backup / record["path"]
        if not source.is_file() or hash_file(source) != record["sha256"]:
            raise ValueError(f"backup file failed verification: {record['path']}")
    if target.exists() and any(target.iterdir()) and not args.replace:
        raise ValueError("restore destination must be empty unless --replace is provided")
    target.mkdir(parents=True, exist_ok=True)
    for entry in backup.iterdir():
        if entry.name == "backup-manifest.json":
            continue
        copy_path(entry, target / entry.name)
    documents = verify_documents(target / "cases.sqlite3", target)
    if documents["missing"] or documents["mismatched"]:
        raise ValueError("restored originals failed verification")
    print(json.dumps({
        "restored": str(target),
        "documents": {
            key: value for key, value in documents.items()
            if key not in ("missing", "mismatched")
        },
    }, ensure_ascii=False, indent=2))


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="build an immutable source+build artifact")
    build.add_argument("--root", default=".")
    build.add_argument("--output", required=True)
    build.add_argument("--rollback-commit")
    build.add_argument("--commit")
    build.add_argument("--frontend-dist")
    build.add_argument("--allow-dirty", action="store_true")
    build.set_defaults(function=build_release)

    backup = commands.add_parser("backup", help="snapshot SQLite and persistent data")
    backup.add_argument("--source-root", required=True)
    backup.add_argument("--destination", required=True)
    backup.add_argument("--profile")
    backup.add_argument("--browser-temp")
    backup.add_argument("--challenges")
    backup.add_argument("--config", action="append")
    backup.set_defaults(function=backup_data)

    verify = commands.add_parser("verify", help="verify a backup manifest and all copies")
    verify.add_argument("--backup", required=True)
    verify.set_defaults(function=verify_backup)

    restore = commands.add_parser("restore", help="restore a verified backup")
    restore.add_argument("--backup", required=True)
    restore.add_argument("--destination", required=True)
    restore.add_argument("--replace", action="store_true")
    restore.set_defaults(function=restore_data)
    return root


def main():
    args = parser().parse_args()
    args.function(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
