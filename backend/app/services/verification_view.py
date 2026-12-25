"""BOND 地址核验人工接管。API 通过私有 Unix 套接字与独立 Worker 通信。

只传递当前 OpenCorporates 验证页画面和操作人的输入，不暴露调试接口。
输入和页面不写文件、数据库或日志。Windows 本地采集仍直接使用 Chrome 窗口。
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
import json
import os
import socket
import socketserver
import threading
from urllib.parse import urlsplit

TTL = 600
SOCKET = ".oc-verification.sock"
KEYS = {"Enter", "Backspace", "Delete", "Tab", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Escape"}
CLOSED = "验证窗口已失效，请重新打开"


def valid_event(event):
    """限制为人工可用的页面操作，拒绝导航地址、脚本、组合快捷键等指令。"""
    if not isinstance(event, dict):
        return False
    kind = event.get("type")
    if kind == "frame":
        return len(event) == 1
    if kind == "click":
        return all(type(event.get(k)) in (float, int) and 0 <= event[k] < 1 for k in ("x", "y"))
    if kind == "scroll":
        return type(event.get("dy")) is int and 0 < abs(event["dy"]) <= 800
    if kind == "key":
        return isinstance(event.get("key"), str) and event["key"] in KEYS
    text = event.get("text")
    return kind == "text" and isinstance(text, str) and 1 <= len(text) <= 128 and text.isprintable()


def _allowed(session, command, target, page):
    site = urlsplit(page.url)
    # 站点的人工验证链接可能在同一页打开 Google challengepage，禁止扩展到通用 Google 页面。
    permitted = (site.netloc.lower() == "opencorporates.com" or
                 (site.netloc.lower() == "www.google.com" and site.path == "/recaptcha/challengepage"))
    return (session.view_command == command and not page.is_closed()
            and session.challenge_target == (target, "opencorporates", page)
            and site.scheme == "https" and permitted)


async def interact(session, command, target, event):
    """在 Chrome 所属事件循环串行执行，前后均校验站点，避免跨任务返回画面。"""
    async with session._domain_locks["opencorporates"]:
        opened = session.challenge_target
        if not opened or not valid_event(event) or not _allowed(session, command, target, opened[2]):
            return {"error": CLOSED}
        page = opened[2]
        kind = event["type"]
        if kind == "click":
            size = page.viewport_size
            await page.mouse.click(int(event["x"] * size["width"]), int(event["y"] * size["height"]))
        elif kind == "scroll":
            await page.mouse.wheel(0, event["dy"])
        elif kind == "key":
            await page.keyboard.press(event["key"])
        elif kind == "text":
            await page.keyboard.insert_text(event["text"])
        if kind != "frame":
            return {"ok": True}
        frame = await page.screenshot(type="jpeg", quality=78, timeout=4000)
        # 验证点击后同一页面也可能直接切到排队错误页。
        from .browser_session import challenge_state, oc_result_ready
        state, reason = await challenge_state(page)
        ready = state == "running" and await oc_result_ready(page, getattr(session, "challenge_url", None))
        if not _allowed(session, command, target, page):
            return {"error": CLOSED}
        if state == "site_busy":
            return {"error": reason + "。关闭窗口后可重新打开。"}
        return {"image": base64.b64encode(frame).decode("ascii"), "host": urlsplit(page.url).hostname,
                "result_ready": ready}


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(7)
        session = self.server.session
        try:
            data = json.loads(self.rfile.readline(4096))
            command = data["command"]
            if not session.challenge_target or session.view_command != command:
                result = {"error": CLOSED}
            else:
                future = asyncio.run_coroutine_threadsafe(
                    interact(session, command, data["target"], data["event"]), session._loop)
                try:
                    result = future.result(6)
                except TimeoutError:
                    future.cancel()
                    raise
        except Exception:
            result = {"error": "暂时无法操作验证页，请重新打开"}
        try:
            self.wfile.write(json.dumps(result).encode())
        except OSError:
            pass


@contextmanager
def worker_channel(root, session):
    """单 Worker 独占本项目套接字。只允许同一服务账号访问，不监听 TCP。"""
    if os.name != "posix":
        yield
        return
    path = root / SOCKET
    if path.is_socket():
        path.unlink()
    with socketserver.UnixStreamServer(str(path), _Handler) as server:
        path.chmod(0o600)
        server.session = session
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()
            path.unlink(missing_ok=True)


def exchange(root, command, target, event):
    """已授权请求的短连接，不重试点击和输入，避免页面状态变化后重复操作。"""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(8)
        client.connect(str(root / SOCKET))
        client.sendall(json.dumps(dict(command=command, target=target, event=event)).encode() + b"\n")
        with client.makefile("rb") as stream:
            return json.loads(stream.read(4 * 1024 * 1024))
