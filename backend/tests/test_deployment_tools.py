"""Deployment migration, runtime guard and backup/restore regressions."""
from argparse import Namespace
from contextlib import redirect_stdout
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
import json
import os
import subprocess
import sys

from backend.app.api import local_case_api
from backend.app.storage.local_case_store import SCHEMA_VERSION, Store
from backend.app.workers import address_evidence_worker
from deploy import release_tools
from deploy import bond_health_alert
from deploy import cutover_state


class DeploymentBaselineTest(TestCase):
    def test_schema_version_is_stamped_and_reopen_is_idempotent(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = Store(root)
            with first.db() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                before = db.execute(
                    "SELECT COUNT(*) FROM address_evidence_settings").fetchone()[0]
            second = Store(root)
            with second.db() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM address_evidence_settings").fetchone()[0],
                    before,
                )

    def test_newer_database_schema_is_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            Store(root)
            with Store(root).db(write=True) as db:
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
            with self.assertRaisesRegex(RuntimeError, "newer than supported"):
                Store(root)

    def test_production_root_can_be_outside_workspace(self):
        with TemporaryDirectory() as directory:
            root = local_case_api.storage_root(Path(directory) / "data", False, True)
            self.assertTrue(root.is_dir())
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, ".local"):
                local_case_api.storage_root(Path(directory) / "data", False, False)

    def test_port_validation(self):
        self.assertEqual(local_case_api.port_number("8871"), 8871)
        for value in ("0", "65536", "abc"):
            with self.assertRaises(ValueError):
                local_case_api.port_number(value)

    def test_worker_requires_visible_runtime_and_chrome(self):
        with patch.object(address_evidence_worker.os, "name", "posix"):
            with patch.object(address_evidence_worker, "chrome_binary",
                              return_value="/usr/bin/google-chrome"):
                self.assertEqual(address_evidence_worker.visible_runtime_issues(
                    {"BOND_BROWSER_HEADLESS": "0", "DISPLAY": ":99"}), [])
                self.assertEqual(len(address_evidence_worker.visible_runtime_issues(
                    {"BOND_BROWSER_HEADLESS": "1"})), 2)
            with patch.object(address_evidence_worker, "chrome_binary",
                              side_effect=address_evidence_worker.BrowserUnavailable("missing")):
                self.assertIn("missing", " ".join(address_evidence_worker.visible_runtime_issues(
                    {"BOND_BROWSER_HEADLESS": "0", "DISPLAY": ":99"})))


class ReleaseBackupTest(TestCase):
    def make_data(self, root):
        store = Store(root)
        store.add_account("owner", "synthetic-pass")
        payload = b"synthetic original"
        relative = "aa/synthetic.txt"
        target = root / "originals" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        with store.db(write=True) as db:
            account_id = db.execute(
                "SELECT id FROM accounts WHERE username='owner'").fetchone()[0]
            db.execute(
                "INSERT INTO cases(case_no,owner_id,created_at,result,edits) "
                "VALUES ('SYNTH-DEPLOY',?,?,'{}','{\"company.state\":\"CA\"}')",
                (account_id, "2026-12-04T00:00:00+00:00"),
            )
            db.execute(
                "INSERT INTO documents(id,case_no,filename,path,mime,size,role,digest) "
                "VALUES (1,'SYNTH-DEPLOY','synthetic.txt',?,'text/plain',?,"
                "'primary',?)",
                (relative, len(payload), sha256(payload).hexdigest()),
            )
        config = root.parent / "secrets.env.example"
        config.write_text("TOKEN=redacted\n", encoding="utf-8")
        return config

    def test_backup_verify_and_restore_keep_database_and_originals_together(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "source"
            config = self.make_data(source)
            browser_temp = base / "browser-temp"
            browser_temp.mkdir()
            (browser_temp / "profile.lock").write_text("synthetic", encoding="utf-8")
            backup = base / "backup"
            with redirect_stdout(StringIO()):
                release_tools.backup_data(Namespace(
                    source_root=str(source),
                    destination=str(backup),
                    profile=None,
                    browser_temp=str(browser_temp),
                    challenges=None,
                    config=[str(config)],
                ))
            manifest = json.loads((backup / "backup-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["documents"]["verified"], 1)
            self.assertEqual(manifest["config_names"], ["secrets.env.example"])
            self.assertIn("browser-temp", manifest["copied_directories"])
            self.assertEqual(
                (backup / "browser-temp" / "profile.lock").read_text(encoding="utf-8"),
                "synthetic",
            )
            self.assertNotIn("TOKEN=redacted", json.dumps(manifest))
            with redirect_stdout(StringIO()):
                release_tools.verify_backup(Namespace(backup=str(backup)))
            restored = base / "restored"
            with redirect_stdout(StringIO()):
                release_tools.restore_data(Namespace(
                    backup=str(backup), destination=str(restored), replace=False))
            self.assertEqual(
                (restored / "originals" / "aa" / "synthetic.txt").read_bytes(),
                b"synthetic original",
            )
            with restored.joinpath("cases.sqlite3").open("rb") as stream:
                self.assertTrue(stream.read(16).startswith(b"SQLite format 3"))

    def test_verification_rejects_tampered_original(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "source"
            config = self.make_data(source)
            backup = base / "backup"
            with redirect_stdout(StringIO()):
                release_tools.backup_data(Namespace(
                    source_root=str(source),
                    destination=str(backup),
                    profile=None,
                    browser_temp=None,
                    challenges=None,
                    config=[str(config)],
                ))
            (backup / "originals" / "aa" / "synthetic.txt").write_bytes(b"changed")
            with redirect_stdout(StringIO()), self.assertRaises(SystemExit):
                release_tools.verify_backup(Namespace(backup=str(backup)))

    @skipUnless(os.name == "nt", "Windows robocopy fallback")
    def test_windows_copy_falls_back_to_robocopy_for_long_paths(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            destination = Path(directory) / "destination"
            source.mkdir()
            completed = Mock(returncode=1, stdout="", stderr="")
            with patch.object(release_tools.shutil, "copytree",
                              side_effect=OSError("path too long")):
                with patch.object(release_tools.os, "name", "nt"):
                    with patch.object(release_tools.subprocess, "run",
                                      return_value=completed) as run:
                        self.assertTrue(release_tools.copy_path(source, destination))
            self.assertEqual(run.call_args.args[0][0], "robocopy")

    def test_cutover_state_records_fingerprints_without_manual_values(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "data"
            self.make_data(root)
            inventory = cutover_state.capture(root / "cases.sqlite3")
            serialized = json.dumps(inventory, ensure_ascii=False)
            self.assertEqual(inventory["fingerprints"]["manual_edits"]["count"], 1)
            self.assertIn("manual_edits", inventory["fingerprints"])
            self.assertNotIn('"company.state"', serialized)
            self.assertNotIn('"CA"', serialized)


class ProductionAssetsTest(TestCase):
    def test_schema_version_is_read_from_the_archived_source_tree(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = root / "backend" / "app" / "storage" / "local_case_store.py"
            store.parent.mkdir(parents=True)
            store.write_text("SCHEMA_VERSION = 0\n", encoding="utf-8")
            self.assertEqual(release_tools.source_schema_version(root), 0)
            store.write_text("# schema version predates the explicit constant\n", encoding="utf-8")
            self.assertEqual(release_tools.source_schema_version(root), 0)

    def test_deployment_templates_are_path_and_mode_consistent(self):
        root = Path(__file__).resolve().parents[2]
        api_unit = (root / "deploy" / "bond-api.service").read_text(encoding="utf-8")
        worker_unit = (root / "deploy" / "bond-address-evidence-worker.service").read_text(encoding="utf-8")
        nginx = (root / "deploy" / "nginx-bond-tls.conf").read_text(encoding="utf-8")
        worker_env = (root / "deploy" / "address-evidence.env.example").read_text(encoding="utf-8")
        self.assertIn("WorkingDirectory=/srv/bond/current", api_unit)
        self.assertIn("--root /srv/bond-data", api_unit)
        self.assertIn("BOND_EVIDENCE_WORKER_MODE=subprocess", api_unit)
        self.assertIn("/usr/bin/xvfb-run", worker_unit)
        self.assertIn("BOND_BROWSER_HEADLESS=0", worker_env)
        self.assertIn("root /srv/bond/current/frontend/dist;", nginx)
        self.assertIn("proxy_pass http://127.0.0.1:8871;", nginx)
        self.assertNotIn("proxy_pass http://127.0.0.1:5183;", nginx)

    def test_noninteractive_superadmin_bootstrap_is_idempotent(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "data"
            password = Path(directory) / "initial-password"
            password.write_text("Bootstrap-pass-2026\n", encoding="utf-8")
            command = [
                sys.executable,
                "scripts/bootstrap_superadmin.py",
                "--root",
                str(root),
                "--username",
                "bootstrap-boss",
                "--password-file",
                str(password),
            ]
            env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
            first = subprocess.run(
                command, cwd=Path(__file__).resolve().parents[2], env=env,
                capture_output=True, text=True, encoding="utf-8", check=True)
            self.assertIn("created superadmin", first.stdout)
            self.assertNotIn("Bootstrap-pass-2026", first.stdout)
            password.unlink()
            second = subprocess.run(
                command[:-2], cwd=Path(__file__).resolve().parents[2], env=env,
                capture_output=True, text=True, encoding="utf-8", check=True)
            self.assertIn("already present", second.stdout)


class HealthAlertTest(TestCase):
    def test_health_contract_requires_all_probes_and_anonymous_401(self):
        state = {"healthy": True}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/api/address-evidence/health":
                    body = json.dumps({
                        "healthy": state["healthy"],
                        "status": "idle",
                        "browser_state": "idle",
                        "browser_version": "158.0.0.0",
                        "profile_probe": "writable",
                        "temp_probe": "writable",
                        "storage_ok": True,
                        "heartbeat_age_seconds": 2,
                    }).encode()
                    self.send_response(200)
                else:
                    body = b'{"detail":"login"}'
                    self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            healthy = bond_health_alert.evaluate(base, timeout=2)
            self.assertTrue(healthy["healthy"], healthy)
            state["healthy"] = False
            unhealthy = bond_health_alert.evaluate(base, timeout=2)
            self.assertFalse(unhealthy["healthy"])
            self.assertIn("healthy is not true", unhealthy["failures"])
        finally:
            server.shutdown()
            server.server_close()
