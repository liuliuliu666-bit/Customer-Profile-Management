"""独立地址证据 Worker。

API 进程只负责登录、档案和证据读取，本进程独占 Playwright、Chrome 与采集租约。
进程可由 NSSM 或 systemd 守护；异常退出后租约到期，下一进程跳过已完成证据继续。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait
from threading import Event, Lock, Thread
import argparse
import os
import re
import signal
import subprocess
import sys
from time import monotonic
import uuid
from pathlib import Path

from backend.app.paths import WORKSPACE
from backend.app.services import address_evidence, address_scheduler, verification_view
from backend.app.services.browser_session import (
    SESSION, BrowserUnavailable, chrome_binary,
)
from backend.app.storage.local_case_store import Store

HEARTBEAT_SECONDS = 5
POLL_SECONDS = 1
# 独立 Worker 代表受控采集队列读取已授权的批次，不隶属于某个登录账号。
BATCH_WORKER_USER = {"id": 0, "role": "superadmin"}


def maintenance_mode():
    """Keep Chrome and health probes up without claiming queued business work."""
    return os.environ.get("BOND_ADDRESS_WORKER_MAINTENANCE") == "1"


def visible_runtime_issues(environment=None):
    """Return startup blockers for the required visible Chrome runtime."""
    env = os.environ if environment is None else environment
    issues = []
    if env.get("BOND_BROWSER_HEADLESS", "1") != "0":
        issues.append("BOND_BROWSER_HEADLESS 必须显式设置为 0")
    if os.name != "nt" and not env.get("DISPLAY"):
        issues.append("Linux Worker 必须由 xvfb-run 提供 DISPLAY")
    try:
        chrome_binary()
    except BrowserUnavailable as error:
        issues.append(str(error))
    return issues


def _browser_version():
    try:
        binary = chrome_binary()
        if os.name == "nt":
            import winreg
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, r"Software\Google\Chrome\BLBeacon") as key:
                value = str(winreg.QueryValueEx(key, "version")[0]).strip()
                if value:
                    return value
        directory_version = Path(binary).parent.name
        if re.fullmatch(r"\d+(?:\.\d+){2,}", directory_version):
            return directory_version
        output = subprocess.check_output(
            [binary, "--version"], text=True, timeout=5,
            stderr=subprocess.STDOUT,
        )
        return (output or "").strip()[:200] or None
    except (BrowserUnavailable, OSError, UnicodeError, subprocess.SubprocessError):
        return None


class EvidenceWorker:
    def __init__(self, store: Store):
        self.store = store
        self.worker_id = uuid.uuid4().hex
        self.maintenance = maintenance_mode()
        self.stop = Event()
        self.lock = Lock()
        self.state = "idle"
        self.reason = None
        self.browser_available = False
        self.browser_version = _browser_version()
        self.profile_writable = None
        self.temp_writable = None
        self.heartbeat_thread = Thread(
            target=self._heartbeat_loop, daemon=True, name="address-evidence-heartbeat")
        self.driver = ThreadPoolExecutor(max_workers=8, thread_name_prefix="address-evidence-item")

    def _set(self, status, reason=None):
        with self.lock:
            self.state, self.reason = status, reason

    def _heartbeat_loop(self):
        while not self.stop.is_set():
            self.profile_writable, self.temp_writable = address_evidence.probe_browser_directories()
            if self.browser_available and SESSION._context is None:
                self.browser_available = False
            status, reason = self.state, self.reason
            if SESSION.takeover.is_set():
                status, reason = SESSION.status, SESSION.reason
            if self.maintenance:
                reason = "cutover maintenance; " + (reason or "queued work unchanged")
            try:
                address_evidence.heartbeat(
                    self.store, self.worker_id, status=status, reason=reason,
                    browser_available=self.browser_available,
                    browser_version=self.browser_version,
                    profile_writable=self.profile_writable,
                    temp_writable=self.temp_writable,
                )
            except Exception:
                pass
            self.stop.wait(HEARTBEAT_SECONDS)

    def start_browser(self):
        address_scheduler.reset_active(self.store)
        self.browser_version = _browser_version()
        try:
            SESSION.ensure_started()
            self.browser_available = True
            self._set("running")
        except (BrowserUnavailable, OSError) as error:
            self.browser_available = False
            self._set("failed", str(error))

    def start_maintenance_browser(self):
        self.browser_version = _browser_version()
        try:
            SESSION.ensure_started()
            self.browser_available = True
            self._set("idle")
        except (BrowserUnavailable, OSError) as error:
            self.browser_available = False
            self._set("failed", str(error))

    def maintain_browser(self):
        if SESSION._context is None:
            self.browser_available = False
        if not self.browser_available:
            self.start_maintenance_browser()

    def run_item(self, item_id, blocked_kinds=()):
        try:
            address_evidence._run_item(self.store, BATCH_WORKER_USER, item_id, blocked_kinds=blocked_kinds)
        except BrowserUnavailable as error:
            self.browser_available = False
            self._set("failed", str(error))
        finally:
            if SESSION._context is None:
                self.browser_available = False
            try:
                address_evidence.renew_leases(self.store, self.worker_id, [item_id])
            except Exception:
                pass

    def process_commands(self):
        with self.store.db() as db:
            pending = db.execute(
                "SELECT 1 FROM address_evidence_commands WHERE status IN ('queued','running') LIMIT 1"
            ).fetchone()
        if pending:
            address_evidence.execute_commands(
                self.store, self.worker_id, browser_available=self.browser_available,
                profile_writable=self.profile_writable, temp_writable=self.temp_writable)
            self._set("running")

    def has_work(self):
        if self.maintenance:
            return False
        with self.store.db() as db:
            if db.execute("""SELECT 1 FROM address_evidence_commands
                             WHERE status IN ('queued','running') LIMIT 1""").fetchone():
                return True
            origin = "manual" if address_scheduler.auto_pause_reason(self.store) else None
            suffix = "AND b.origin='manual'" if origin else ""
            return bool(db.execute(f"""SELECT 1 FROM address_evidence_items i
                                      JOIN address_evidence_batches b ON b.id=i.batch_id
                                      WHERE (i.status='queued' OR (i.status='running' AND i.lease_until<?))
                                      AND {address_evidence.CLAIMABLE_BATCH}
                                      {suffix} LIMIT 1""", (address_evidence._now(),)).fetchone())

    def run(self):
        self.heartbeat_thread.start()
        futures = {}
        idle_since = None
        try:
            while not self.stop.is_set():
                if self.maintenance:
                    self.maintain_browser()
                    self.stop.wait(POLL_SECONDS)
                    continue
                work = self.has_work() or bool(futures) or SESSION.challenge_target is not None
                if work:
                    idle_since = None
                elif idle_since is None:
                    idle_since = monotonic()
                if work and not self.browser_available and self.profile_writable and self.temp_writable:
                    self.start_browser()
                try:
                    self.process_commands()
                except Exception as error:
                    self._set("failed", f"命令处理失败：{type(error).__name__}: {error}")
                # 在途任务可能尚未持久化挑战，等其归还租约后再判断接管是否失效。
                if self.browser_available and (not futures or not SESSION.takeover.is_set()):
                    config = address_scheduler.settings(self.store)
                    slots = config["max_workers"] - len(futures)
                    if slots > 0:
                        try:
                            blocked = address_evidence.blocked_stations(self.store)
                            item_ids = address_evidence.claim_items(
                                self.store, self.worker_id, slots, blocked_kinds=blocked)
                        except Exception as error:
                            self._set("failed", f"队列认领失败：{type(error).__name__}: {error}")
                            item_ids = []
                        for item_id in item_ids:
                            futures[item_id] = self.driver.submit(self.run_item, item_id, blocked)
                if futures:
                    done, _ = wait(tuple(futures.values()), timeout=1)
                    address_evidence.renew_leases(self.store, self.worker_id, list(futures))
                    for future in done:
                        item_id = next(key for key, value in futures.items() if value is future)
                        futures.pop(item_id, None)
                        try:
                            future.result()
                        except Exception as error:
                            self._set("failed", f"采集任务异常：{type(error).__name__}: {error}")
                    address_evidence.finalize_completed_batches(self.store)
                elif not work:
                    if idle_since is not None and monotonic() - idle_since >= 5:
                        if self.browser_available:
                            SESSION.close()
                            self.browser_available = False
                        self._set("idle")
                    self.stop.wait(POLL_SECONDS)
                else:
                    self.stop.wait(POLL_SECONDS)
            if futures:
                wait(tuple(futures.values()), timeout=30)
        finally:
            self._set("stopping")
            self.driver.shutdown(wait=True, cancel_futures=False)
            SESSION.close()
            self.stop.set()
            self.heartbeat_thread.join(HEARTBEAT_SECONDS + 2)
            address_evidence.heartbeat(
                self.store, self.worker_id, status="stopped", reason="worker stopped",
                browser_available=False, browser_version=self.browser_version,
                profile_writable=self.profile_writable, temp_writable=self.temp_writable,
            )


def root_for(acceptance, configured=None):
    configured = configured or os.environ.get("BOND_LOCAL_ROOT")
    if configured:
        path = Path(configured)
        return (path if path.is_absolute() else WORKSPACE / path).resolve()
    return WORKSPACE / ".local" / ("recognition-acceptance" if acceptance else "recognition")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--acceptance", action="store_true")
    parser.add_argument("--root")
    args = parser.parse_args()
    os.environ["BOND_EVIDENCE_WORKER_MODE"] = "subprocess"
    issues = visible_runtime_issues()
    if issues:
        raise RuntimeError("；".join(issues))
    root = root_for(args.acceptance, args.root)
    root.mkdir(parents=True, exist_ok=True)
    store = Store(root)
    # 独立进程不共享 API 的模块变量，按同一开关加载。
    from backend.app.agents.qwen_sorting import Config
    try:
        address_evidence.configure_vision(Config.from_env())
    except ValueError:
        address_evidence.configure_vision(None)
    worker = EvidenceWorker(store)

    def stop(*_):
        worker.stop.set()

    signal.signal(signal.SIGTERM, stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, stop)
    try:
        with verification_view.worker_channel(root, SESSION):
            worker.run()
    except KeyboardInterrupt:
        worker.stop.set()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"地址证据 Worker 启动失败：{type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1) from None
