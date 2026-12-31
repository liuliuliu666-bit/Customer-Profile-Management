"""三站共用的本机 Chrome 会话。

Playwright 使用 async API，所有浏览器对象固定在同一个后台事件循环线程。
业务任务可以从不同 Worker 并发提交，领域页面由 asyncio 锁串行。可执行文件
优先使用本机 Chrome，用户数据目录固定在忽略提交的 ``.local/browser-profile``。
"""
from __future__ import annotations

from asyncio import Lock, new_event_loop, run_coroutine_threadsafe, set_event_loop, sleep
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, RLock, Thread
import os
import random
import re
import shutil
import tempfile
from urllib.parse import parse_qs, urlsplit
from urllib.request import getproxies

from backend.app.paths import WORKSPACE

DOMAINS = {
    "smarty": "https://www.smarty.com/products/single-address",
    "opencorporates": "https://opencorporates.com/",
    "google_maps": "https://www.google.com/maps",
}
STATES = {"running", "needs_login", "needs_network", "needs_review", "succeeded", "failed"}


class BrowserUnavailable(RuntimeError):
    """Playwright 或本机 Chrome 不可用。"""


class NeedsHuman(RuntimeError):
    """登录、验证码或限流需要人工处理。"""
    url = None
    screenshot = None
    features = None


class SiteBusy(NeedsHuman):
    """穿过采集器的通用异常处理，由任务层限次退避，无需人工接管。"""


class NeedsNetwork(RuntimeError):
    """Smarty 将服务器出口判定为高风险网络。"""
    url = None
    screenshot = None
    features = None


def chrome_binary():
    configured = os.environ.get("BOND_CHROME_BIN", "").strip()
    candidates = [
        configured,
        shutil.which("chrome") or "",
        shutil.which("google-chrome") or "",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
    ]
    found = next((item for item in candidates if item and Path(item).is_file()), "")
    if not found:
        raise BrowserUnavailable("找不到本机 Chrome，可用 BOND_CHROME_BIN 指定")
    return found


def profile_path(*, create=True):
    """Resolve the configured profile. Read-only session views can skip directory creation."""
    path = Path(os.environ.get("BOND_BROWSER_PROFILE", WORKSPACE / ".local" / "browser-profile"))
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def browser_temp_path():
    path = Path(os.environ.get("BOND_BROWSER_TEMP", WORKSPACE / ".local" / "browser-temp"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def proxy_server():
    configured = os.environ.get("BOND_BROWSER_PROXY", "").strip()
    if configured:
        return configured
    # Smarty 会拒绝系统 VPN 出口；三家站点当前均已验证可直连。需要代理时显式设置。
    if os.environ.get("BOND_BROWSER_USE_SYSTEM_PROXY") == "1":
        proxies = getproxies()
        return proxies.get("https") or proxies.get("http") or ""
    return ""


async def challenge_state(page):
    """根据 URL、标题与可见正文识别登录、验证码和限流。"""
    try:
        body = (await page.locator("body").inner_text(timeout=2000)).casefold()[:12000]
    except Exception:
        body = ""
    url = (page.url or "").casefold()
    try:
        title = (await page.title()).casefold()
    except Exception:
        title = ""
    if "smarty.com" in url and any(token in title + body for token in (
            "vpn", "virtual private network", "high-risk", "high risk",
            "blocked network", "proxy detected", "代理", "高风险")):
        return "needs_network", "服务器出口被判定为 VPN"
    if urlsplit(url).hostname in ("opencorporates.com", "www.opencorporates.com") and any(
            token in title + body for token in ("queue full", "website is under heavy load",
                                                "too many people are accessing this website")):
        return "site_busy", "OpenCorporates 站点繁忙，队列已满，请稍后重试"
    if urlsplit(url).hostname == "opencorporates.com" and "checking your browser" in title + body:
        return "needs_login", "站点正在检查浏览器，等待跳转后按页面提示验证"
    # 搜索结果页常驻的版权徽标不属于交互式验证码。保留其余挑战文案检测。
    if urlsplit(url).hostname == "opencorporates.com":
        body = re.sub(r"protected by\s+recaptcha\b", "", body)
    if any(token in url + title + body for token in (
            "captcha", "verify you are human", "are you a robot", "unusual traffic",
            "too many requests", "rate limit", "couldn't confirm your browser",
            "verify and continue", "访问过于频繁", "unauthorized", "access denied")):
        return "needs_login", "验证码或限流，请在登录窗口完成验证"
    if "opencorporates.com" in url and ("verify your browser" in title or "browser hasn't been verified" in body):
        return "needs_login", "OpenCorporates 正在等待浏览器验证"
    if any(token in url for token in ("/login", "/signin", "/session/new")) or any(
            token in body for token in ("sign in to continue", "log in to continue")):
        return "needs_login", "站点登录态失效，请在登录窗口登录"
    return "running", None


async def oc_result_ready(page, expected_url):
    """仅原站、原搜索类型、原查询词及明确的结果计数可自动结束等待。"""
    current, expected = urlsplit(page.url), urlsplit(expected_url or "")
    path = current.path.rstrip("/")
    query = parse_qs(expected.query).get("q")
    if (current.scheme != "https" or current.netloc != "opencorporates.com"
            or path not in ("/companies", "/officers") or path != expected.path.rstrip("/")
            or not query or parse_qs(current.query).get("q") != query):
        return False
    try:
        body = await page.locator("body").inner_text(timeout=1500)
    except Exception:
        return False
    noun = r"compan(?:y|ies)" if path == "/companies" else r"officers?"
    return page.url == current.geturl() and bool(re.search(
        rf"(?im)^\s*(?:found\s+)?(?:no|\d[\d,]*)\s+{noun}\b", body))


async def dismiss_consent(page):
    for label in ("Accept All", "Reject All", "Accept all", "Reject all", "同意", "接受", "全部接受", "全部拒绝"):
        try:
            locator = page.get_by_role("button", name=label, exact=False).first
            if await locator.is_visible(timeout=250):
                await locator.click(timeout=1200)
                await page.wait_for_timeout(250)
                return
        except Exception:
            continue


async def prepare_page(page):
    """等 DOM 稳定并关闭 Cookie 层，之后才判断挑战。"""
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=10000)
    except Exception:
        pass
    try:
        await page.wait_for_timeout(600)
    except Exception:
        pass
    await dismiss_consent(page)
    try:
        await page.wait_for_timeout(200)
    except Exception:
        pass


async def type_like_user(page, locator, value):
    """逐字符键入，触发依赖键盘事件的地址自动补全。"""
    await page.wait_for_timeout(random.randint(350, 850))
    await locator.click()
    await page.wait_for_timeout(random.randint(250, 650))
    await locator.fill("")
    for char in value:
        await page.keyboard.type(char, delay=random.randint(55, 135))
    await page.wait_for_timeout(random.randint(300, 900))


async def human_pause(page, minimum=None, maximum=None):
    """在站点之间加入有界随机停顿，降低固定节奏特征。"""
    low = float(os.environ.get("BOND_HUMAN_PAUSE_MIN", "1") if minimum is None else minimum)
    high = float(os.environ.get("BOND_HUMAN_PAUSE_MAX", "10") if maximum is None else maximum)
    low, high = max(0, min(low, high)), max(low, 0, high)
    await page.wait_for_timeout(round(random.uniform(low, high) * 1000))


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class BrowserSession:
    def __init__(self):
        self._loop = None
        self._thread = None
        self._ready = Event()
        self._start_error = None
        self._playwright = None
        self._browser = None
        self._context = None
        self._maps_context = None
        self._oc_context = None
        self._pages = {}
        self._domain_locks = {}
        self._launch = RLock()
        self.takeover = Event()
        self.manual_login = False
        self.challenge_target = None
        self.challenge_url = None
        self.view_command = None
        self.status = "running"
        self.reason = None
        self.updated_at = utc_now()
        self.last_domain = None
        self.headless = os.environ.get("BOND_BROWSER_HEADLESS", "1") != "0"

    def snapshot(self):
        return {"status": self.status, "reason": self.reason, "updated_at": self.updated_at,
                "profile": str(profile_path(create=False)),
                "chrome": chrome_binary() if self._context else None,
                "last_domain": self.last_domain}

    def _set(self, status, reason=None):
        if status not in STATES:
            raise ValueError("invalid_session_state")
        self.status, self.reason, self.updated_at = status, reason, utc_now()

    def _thread_main(self):
        temp = browser_temp_path()
        os.environ["TMP"] = os.environ["TEMP"] = str(temp)
        tempfile.tempdir = str(temp)
        self._loop = new_event_loop()
        set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._start())
        except Exception as error:
            self._start_error = error
        finally:
            self._ready.set()
        self._loop.run_forever()
        self._loop.run_until_complete(self._loop.shutdown_asyncgens())
        self._loop.close()

    async def _start(self):
        from playwright.async_api import async_playwright
        self._playwright = await async_playwright().start()
        await self._start_context()

    async def _start_context(self):
        args = ["--disable-dev-shm-usage", "--no-first-run", "--hide-scrollbars",
                "--ignore-certificate-errors"]
        port = os.environ.get("BOND_BROWSER_DEBUG_PORT", "").strip()
        if port:
            args.append("--remote-debugging-address=127.0.0.1")
            args.append("--remote-debugging-port=" + port)
        proxy = proxy_server()
        if proxy:
            args.append("--proxy-server=" + proxy)
        context = None
        if port:
            try:
                self._browser = await self._playwright.chromium.connect_over_cdp(
                    "http://127.0.0.1:" + port, timeout=5000)
                context = self._browser.contexts[0] if self._browser.contexts else None
            except Exception:
                self._browser = None
        if context is None:
            context = await self._playwright.chromium.launch_persistent_context(
                str(profile_path()), executable_path=chrome_binary(), headless=self.headless,
                viewport={"width": 1440, "height": 1000}, locale="en-US", args=args)
            self._browser = context.browser
        self._context = context
        context.on("close", lambda: self._context_closed(context))
        self._domain_locks = {domain: Lock() for domain in DOMAINS}
        self._set("running")

    def _context_closed(self, context):
        if self._context is context:
            self._maps_context = None
            self._context = None
            self._browser = None
            self._pages = {}
            if self.challenge_target:
                self.release_challenge()

    def run(self, coroutine, timeout=180):
        try:
            self.ensure_started()
        except Exception:
            coroutine.close()
            raise
        return run_coroutine_threadsafe(coroutine, self._loop).result(timeout)

    def ensure_started(self):
        started_here = False
        with self._launch:
            if self._context:
                return
            if not (self._thread and self._thread.is_alive()):
                try:
                    import playwright.async_api  # noqa: F401
                except ImportError:
                    raise BrowserUnavailable("Playwright Python 未安装") from None
                self._ready.clear()
                self._start_error = None
                self._thread = Thread(target=self._thread_main, daemon=True, name="browser-session")
                self._thread.start()
                started_here = True
        if not self._ready.wait(45):
            raise BrowserUnavailable("本机 Chrome 会话启动超时")
        if self._start_error:
            error, self._start_error = self._start_error, None
            detail = str(error).splitlines()[0][:240]
            raise BrowserUnavailable(
                f"本机 Chrome 会话启动失败：{type(error).__name__}: {detail}") from None
        if self._context is None and self._thread and self._thread.is_alive():
            try:
                run_coroutine_threadsafe(self._start_context(), self._loop).result(45)
            except Exception as error:
                raise BrowserUnavailable(f"浏览器窗口重开失败：{type(error).__name__}") from None
        if self._context is None:
            detail = "会话已启动但未取得浏览器上下文" if not started_here else "浏览器上下文缺失"
            raise BrowserUnavailable(detail)

    async def _new_page(self, domain):
        """街景使用隔离的代理上下文。隧道断开时不回退到直连或影响其他站点。"""
        token_file = os.environ.get("BOND_MAPS_TUNNEL_TOKEN_FILE", "").strip()
        if domain == "opencorporates" and token_file and os.environ.get("BOND_OC_GOOGLE_RESOURCES") == "1":
            # 主站直连，Google 验证资源由现有认证隧道转发。独立持久目录保留站点允许的会话。
            if self._oc_context is None:
                token = Path(token_file).read_text(encoding="ascii").strip()
                if len(token) < 32:
                    raise BrowserUnavailable("Google 验证资源隧道未配置")
                context = await self._playwright.chromium.launch_persistent_context(
                    str(profile_path() / "oc-verification"), executable_path=chrome_binary(),
                    headless=self.headless, viewport={"width": 1440, "height": 1000}, locale="en-US",
                    proxy={"server": "http://127.0.0.1:18973", "username": "maps", "password": token,
                           "bypass": "opencorporates.com,.opencorporates.com"},
                    args=["--disable-dev-shm-usage", "--no-first-run"])
                self._oc_context = context
                context.on("close", lambda: self._oc_closed(context))
            return await self._oc_context.new_page()
        if domain != "google_maps" or not token_file:
            return await self._context.new_page()
        if self._maps_context is None:
            token = Path(token_file).read_text(encoding='ascii').strip()
            if len(token) < 32:
                raise ValueError('invalid maps tunnel token')
            self._maps_context = await self._browser.new_context(
                proxy={"server": "http://127.0.0.1:18973", "username": "maps", "password": token},
                viewport={"width": 1440, "height": 1000}, locale="en-US")
        return await self._maps_context.new_page()

    @asynccontextmanager
    async def page(self, domain):
        if domain not in DOMAINS:
            raise ValueError("unknown_browser_domain")
        async with self._domain_locks[domain]:
            # 其他站点继续采集时，不覆盖人工验证的站点和提示。
            if not self.takeover.is_set() or self.manual_login:
                self.last_domain = domain
            page = self._pages.get(domain)
            if page is None or page.is_closed():
                page = await self._new_page(domain)
                self._pages[domain] = page
            if not self.takeover.is_set() or self.last_domain == domain:
                await page.bring_to_front()
                self._set("running")
            try:
                yield page
            finally:
                state, reason = await challenge_state(page)
                if state == "needs_login":
                    self.require_human(reason, page.url)
                elif state == "needs_network":
                    self.require_network(reason, page.url)
                elif state == "site_busy":
                    self._set("failed", reason)
                elif not self.takeover.is_set():
                    self._set("succeeded")

    async def _open_login(self, domain):
        await self._ensure_visible()
        async with self.page(domain) as page:
            await page.goto(DOMAINS[domain], wait_until="domcontentloaded", timeout=45000)
            await prepare_page(page)
            state, reason = await challenge_state(page)
            if state == "site_busy":
                self._set("failed", reason)
            elif state == "needs_login":
                self.require_human(reason)
            elif state == "needs_network":
                self.require_network(reason)
            else:
                self.takeover.clear()
                self._set("succeeded")
            return self.snapshot()

    def open_login(self, domain=None):
        self.manual_login = True
        domain = domain if domain in DOMAINS else self.last_domain if self.last_domain in DOMAINS else "opencorporates"
        try:
            return self.run(self._open_login(domain))
        finally:
            self.manual_login = self.takeover.is_set()

    async def _open_challenge(self, domain, url, target):
        await self._ensure_visible()
        async with self._domain_locks[domain]:
            page = self._pages.get(domain)
            if page is None or page.is_closed():
                page = await self._new_page(domain)
                self._pages[domain] = page
            self.view_command = None
            self.challenge_target = None
            if page.url != url or (domain == "opencorporates" and
                                   ("checking your browser" in (await page.title()).casefold()
                                    or (await challenge_state(page))[0] == "site_busy")):
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                except Exception as error:
                    # Playwright messages can include the company's full query; expose just the cause.
                    network = re.search(r"net::(ERR_[A-Z_]+)", str(error))
                    detail = network[1] if network else type(error).__name__
                    raise BrowserUnavailable(f"未能到达站点验证页（{detail}）。任务仍在等待验证，请重试。") from None
            await page.bring_to_front()
            self.challenge_target = (target, domain, page)
            self.last_domain = domain
            self.manual_login = False
            self.challenge_url = url
            state, reason = await challenge_state(page)
            if state == "site_busy":
                return {"status": "blocked", "reason": reason}
            if domain == "opencorporates" and state == "running" and await oc_result_ready(page, url):
                return {"status": "opened", "result_ready": True}
            self.require_human(reason or "验证窗口已打开，请检查站点后继续")
            message = "验证窗口已打开，请在采集电脑的 Chrome 检查站点。"
            return {"status": "opened", "reason": message + (reason or ""), "challenge_state": state}

    def open_challenge(self, domain, url, target):
        """Open the recorded HTTPS challenge on the matching station's browser tab."""
        site = urlsplit(DOMAINS[domain])
        target_url = urlsplit(url or "")
        if (target_url.scheme != "https" or target_url.netloc.lower() != site.netloc.lower()):
            raise BrowserUnavailable("缺少可安全打开的站点挑战地址")
        return self.run(self._open_challenge(domain, url, target), timeout=55)

    async def _verify_challenge(self, target):
        opened = getattr(self, "challenge_target", None)
        if not opened or opened[0] != target or opened[2].is_closed():
            return {"status": "blocked", "reason": "请先打开该档案的验证窗口"}
        _, domain, page = opened
        if (urlsplit(page.url).scheme != "https" or
                urlsplit(page.url).netloc.lower() != urlsplit(DOMAINS[domain]).netloc.lower()):
            return {"status": "blocked", "reason": "请在验证窗口完成登录并返回原站点"}
        state, reason = await challenge_state(page)
        if state != "running":
            await page.bring_to_front()
            return {"status": "blocked", "reason": reason or "站点仍在等待人工验证"}
        if domain == "opencorporates" and await oc_result_ready(page, self.challenge_url):
            # 仅下一次同一查询复用刚验证过的页面，其他档案仍需执行各自的搜索。
            page.bond_verified_search = page.url
            return {"status": "verified", "result_ready": True}
        return {"status": "verified"}

    def verify_challenge(self, target):
        return self.run(self._verify_challenge(target), timeout=12)

    def release_challenge(self):
        self.manual_login = False
        self.view_command = None
        self.challenge_url = None
        self.challenge_target = None
        self.takeover.clear()
        self._set("running")

    def resume(self):
        self.release_challenge()
        if not self.headless and self._context:
            try:
                self.run(self._ensure_headless())
            except Exception:
                pass
        self._set("running")
        return self.snapshot()

    async def _ensure_visible(self):
        if not self.headless and self._context:
            return
        self.headless = False
        await self._dispose_context()
        await self._start_context()

    async def _show_challenge(self, url):
        try:
            await self._ensure_visible()
            page = await self._new_page(self.last_domain)
            if url:
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception:
            pass

    async def _ensure_headless(self):
        if self.headless:
            return
        self.headless = True
        await self._dispose_context()
        await self._start_context()

    def _oc_closed(self, context):
        if self._oc_context is context:
            self._oc_context = None
            self._pages.pop("opencorporates", None)
            if self.challenge_target and self.challenge_target[1] == "opencorporates":
                self.release_challenge()

    async def _close_oc(self):
        if self._oc_context is not None:
            context = self._oc_context
            try:
                await context.close()
            finally:
                self._oc_closed(context)

    async def _dispose_context(self):
        await self._close_oc()
        self._maps_context = None
        context, browser = self._context, self._browser
        self._context, self._browser = None, None
        if context:
            try:
                await context.close()
            except Exception:
                pass
        if browser:
            try:
                await browser.close()
            except Exception:
                pass
        # Chrome 释放 profile 与调试端口有短暂延迟，立即启动会再次撞锁。
        await sleep(0.4)

    def require_human(self, reason, url=None):
        self.takeover.set()
        self._set("needs_login", reason)
        if self.headless and self._loop and self._loop.is_running():
            run_coroutine_threadsafe(self._show_challenge(url), self._loop)
        return self.snapshot()

    def require_network(self, reason, url=None):
        self.takeover.set()
        self._set("needs_network", reason)
        if self.headless and self._loop and self._loop.is_running():
            run_coroutine_threadsafe(self._show_challenge(url), self._loop)
        return self.snapshot()

    async def _close(self):
        try:
            await self._close_oc()
            if self._context:
                await self._context.close()
        finally:
            if self._browser:
                try:
                    await self._browser.close()
                except Exception:
                    pass
            if self._playwright:
                await self._playwright.stop()

    def close(self):
        loop = self._loop
        if loop and loop.is_running():
            try:
                run_coroutine_threadsafe(self._close(), loop).result(20)
            except Exception:
                pass
            loop.call_soon_threadsafe(loop.stop)
            if self._thread:
                self._thread.join(10)
        self._loop = self._thread = self._playwright = self._browser = self._context = None
        self._pages = {}
        self.challenge_target = None
        self.manual_login = False
        self.takeover.clear()


SESSION = BrowserSession()
