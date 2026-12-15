"""Smarty US Street API 客户端、严格判定与脱敏回执。

密钥只从进程环境读取。请求只含地址组件、auth 参数、match 和 candidates，
不发送档案、OCR、姓名或 EIN。transport 可注入，便于 mock 测试。
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from threading import Lock, Semaphore
import json
import os
import re
import shutil
import socket
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from backend.app.services import case_core_fields
from backend.app.services.extractors import _normalize

DEFAULT_ENDPOINT = "https://us-street.api.smarty.com/street-address"
VERSION = "street-address-mvp-1"
_GLOBAL_LOCK = Lock()
_GLOBAL_SEMAPHORE = None
_GLOBAL_SEMAPHORE_KEY = None
_GLOBAL_LAST = 0.0
RETRY_ATTEMPTS = 3
RETRY_BACKOFF_MAX = 5.0
ACCEPTED_PRECISION = {"ROOFTOP", "PARCEL", "PARCEL-CENTER", "ZIP9"}


@dataclass(frozen=True)
class SmartyConfig:
    endpoint: str
    auth_id: str
    auth_token: str
    timeout: float
    interval: float
    concurrency: int
    daily_budget: int = 200
    mock: bool = False

    @classmethod
    def from_env(cls, env=os.environ):
        endpoint = env.get("BOND_SMARTY_ENDPOINT", DEFAULT_ENDPOINT)
        url = urlsplit(endpoint)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.query or url.fragment):
            raise ValueError("invalid_smarty_endpoint")
        auth_id, token = env.get("SMARTY_AUTH_ID", "").strip(), env.get("SMARTY_AUTH_TOKEN", "").strip()
        if not auth_id or not token:
            return None
        try:
            timeout = float(env.get("BOND_SMARTY_TIMEOUT", "12"))
            interval = float(env.get("BOND_SMARTY_MIN_INTERVAL", "0.5"))
            concurrency = int(env.get("BOND_SMARTY_CONCURRENCY", "2"))
            daily_budget = int(env.get("BOND_SMARTY_DAILY_BUDGET", "200"))
        except ValueError:
            raise ValueError("invalid_smarty_config") from None
        if not (1 <= timeout <= 30 and 0 <= interval <= 10 and 1 <= concurrency <= 4
                and 1 <= daily_budget <= 1000):
            raise ValueError("invalid_smarty_config")
        return cls(endpoint, auth_id, token, timeout, interval, concurrency, daily_budget,
                   env.get("BOND_SMARTY_MODE") == "mock" or env.get("BOND_SMARTY_MOCK") == "1")


class ProviderClient:
    def __init__(self, config, transport=None):
        self.config, self.transport = config, transport or self._request
        global _GLOBAL_SEMAPHORE, _GLOBAL_SEMAPHORE_KEY
        with _GLOBAL_LOCK:
            if _GLOBAL_SEMAPHORE is None or _GLOBAL_SEMAPHORE_KEY != config.concurrency:
                _GLOBAL_SEMAPHORE = Semaphore(config.concurrency)
                _GLOBAL_SEMAPHORE_KEY = config.concurrency

    def _request(self, url, timeout):
        opener = build_opener(ProxyHandler({}))
        request = Request(url, headers={"Accept": "application/json", "User-Agent": "bond-intake/0.1"})
        try:
            with opener.open(request, timeout=timeout) as response:
                body = response.read(512 * 1024 + 1)
                return response.status, body
        except (URLError, OSError):
            if os.environ.get("BOND_SMARTY_CURL_FALLBACK", "1") == "0":
                raise
            return self._curl_request(url, timeout)

    @staticmethod
    def _curl_request(url, timeout):
        curl = os.environ.get("BOND_CURL_BIN", "").strip() or shutil.which("curl")
        if not curl:
            raise URLError("curl_unavailable")
        completed = subprocess.run(
            [curl, "--silent", "--show-error", "--location", "--max-time", str(max(1, int(timeout))),
             "--header", "Accept: application/json", "--write-out", "\n%{http_code}", url],
            capture_output=True, timeout=timeout + 2, check=False,
        )
        if completed.returncode:
            raise OSError(completed.stderr.decode("utf-8", errors="replace")[:300])
        body, _, status = completed.stdout.rpartition(b"\n")
        if not status.isdigit():
            raise OSError("curl_status_missing")
        return int(status), body[:512 * 1024 + 1]

    def __call__(self, address):
        global _GLOBAL_LAST
        with _GLOBAL_SEMAPHORE:
            with _GLOBAL_LOCK:
                wait = self.config.interval - (time.monotonic() - _GLOBAL_LAST)
                if wait > 0:
                    time.sleep(wait)
                _GLOBAL_LAST = time.monotonic()
            query = urlencode({
                **address, "auth-id": self.config.auth_id, "auth-token": self.config.auth_token,
                "candidates": "1", "match": "strict",
            })
            url = self.config.endpoint + "?" + query
            nap = (lambda _: None) if self.transport is not None else time.sleep
            last = None
            for attempt in range(RETRY_ATTEMPTS):
                try:
                    return self.transport(url, self.config.timeout)
                except HTTPError as error:
                    last = error
                    if error.code != 429 and not 500 <= error.code < 600:
                        raise
                    retry_after = error.headers.get("Retry-After") if error.headers else None
                    try:
                        delay = min(RETRY_BACKOFF_MAX, max(0.0, float(retry_after)))
                    except (TypeError, ValueError):
                        delay = min(RETRY_BACKOFF_MAX, 0.5 * (2 ** attempt))
                except (URLError, OSError, TimeoutError) as error:
                    last = error
                    delay = min(RETRY_BACKOFF_MAX, 0.5 * (2 ** attempt))
                if attempt + 1 < RETRY_ATTEMPTS:
                    nap(delay)
            raise last


def _http(config, address, transport):
    supplied = transport(config.endpoint + "?" + urlencode({
        **address, "auth-id": config.auth_id, "auth-token": config.auth_token,
        "candidates": "1", "match": "strict"}), config.timeout) if transport else None
    if supplied is not None and not isinstance(supplied, tuple):
        return supplied
    return ProviderClient(config, transport)(address)


def _result(status, reason, checks=(), *, http_status=None, candidate=None, elapsed=0):
    return {"status": status, "reason": reason, "checks": list(checks),
            "http_status": http_status, "candidate": candidate, "elapsed_ms": elapsed,
            "provider": "smarty", "version": VERSION, "mode": "mock" if candidate and candidate.get("_mock") else "api"}


def _mock_body(address):
    """仅在明确标注的验收模式模拟常见回执；预算、缓存和判定仍走真实代码。"""
    digit = int(re.search(r"\d+", address["street"]).group()[-1])
    analysis = {"dpv_match_code": "Y", "active": "Y", "dpv_vacant": "N",
                "dpv_footnotes": "A", "dpv_cmra": "N"}
    metadata = {"rdi": "Commercial", "record_type": "S", "precision": "ROOFTOP"}
    if digit == 2:
        metadata["rdi"] = "Residential"
    elif digit == 3:
        metadata["rdi"] = "Mixed"
    elif digit == 4:
        analysis["dpv_match_code"] = "N"
    elif digit == 5:
        metadata["rdi"] = ""
    elif digit == 6:
        analysis["dpv_cmra"] = "Y"
    elif digit == 7:
        metadata["record_type"] = "P"
    elif digit == 8:
        analysis["active"] = "N"
    elif digit == 9:
        analysis["dpv_vacant"] = "Y"
    candidate = {
        "_mock": True,
        "delivery_line_1": address["street"],
        "last_line": f"{address['city']}, {address['state']} {address['zipcode']}",
        "components": {"city_name": address["city"], "state_abbreviation": address["state"],
                       "zipcode": address["zipcode"]},
        "analysis": analysis, "metadata": metadata,
    }
    return [candidate]


def _component(value):
    return re.sub(r"\s+", " ", (value or "").strip())


def address_components(value):
    original = _component(value)
    parts = _normalize.address_parts(value)
    street = _component(parts["street"])
    secondary = re.search(r"\b(?:APT|STE|SUITE|UNIT|FL|FLOOR|RM|ROOM|#)\s*[\w-]+", original, re.I)
    if secondary and not re.search(r"\b(?:APT|STE|SUITE|UNIT|FL|FLOOR|RM|ROOM|#)\b", street, re.I):
        street = (street + " " + secondary.group(0)).strip()
    return {"street": street, "city": _component(parts["city"]),
            "state": _component(parts["state"]), "zipcode": _component(parts["zip"])[:5]}


def configured():
    try:
        return SmartyConfig.from_env() is not None
    except ValueError:
        return False


def complete(address):
    return all(address.get(key) for key in ("street", "city", "state", "zipcode")) and bool(
        re.match(r"^\d", address["street"]))


def decide(candidate, address):
    analysis = candidate.get("analysis") or {}
    metadata = candidate.get("metadata") or {}
    components = candidate.get("components") or {}
    dpv = str(analysis.get("dpv_match_code") or "").upper()
    rdi = str(metadata.get("rdi") or "").strip()
    city_ok = _component(components.get("city_name")).casefold() == address["city"].casefold()
    state_ok = str(components.get("state_abbreviation") or "").upper() == address["state"].upper()
    zip_ok = str(components.get("zipcode") or "")[:5] == address["zipcode"][:5]
    active = str(analysis.get("active") or "").upper()
    vacant = str(analysis.get("dpv_vacant") or "").upper()
    no_stat = str(analysis.get("dpv_no_stat") or "").upper()
    record_type = str(metadata.get("record_type") or "").upper()
    cmra = str(analysis.get("dpv_cmra") or analysis.get("cmra") or "").upper()
    footnotes = str(analysis.get("dpv_footnotes") or "").upper()
    precision = str(metadata.get("precision") or "").upper()
    full = bool(candidate.get("delivery_line_1") and candidate.get("last_line"))
    secondary_re = r"\b(APT|STE|SUITE|UNIT|FL|FLOOR|RM|ROOM|#)\b"
    secondary = bool(re.search(secondary_re, candidate.get("delivery_line_1") or "", re.I))
    input_secondary = bool(re.search(secondary_re, address.get("street") or "", re.I))
    checks = [
        {"key": "dpv", "label": "DPV", "value": dpv, "pass": dpv == "Y",
         "reason": "DPV=Y" if dpv == "Y" else {"S": "DPV=S 缺少/无效套间号",
         "D": "DPV=D 套间号无效", "N": "DPV=N 不可投递"}.get(dpv, "DPV 缺失")},
        {"key": "active", "label": "Active", "value": active, "pass": active == "Y",
         "reason": "Active=Y" if active == "Y" else "Active=N" if active == "N" else "Active 缺失"},
        {"key": "vacant", "label": "Vacant", "value": vacant, "pass": vacant == "N",
         "reason": "Vacant=Y 空置" if vacant == "Y" else "Vacant=N" if vacant == "N" else "Vacant 缺失"},
        {"key": "po_box", "label": "PO Box", "value": record_type, "pass": record_type != "P",
         "reason": "record_type=P，PO Box" if record_type == "P" else "非 PO Box"},
        {"key": "cmra", "label": "CMRA", "value": cmra, "pass": cmra != "Y",
         "reason": "CMRA=Y，虚拟/代办办公风险" if cmra == "Y" else "非 CMRA"},
        {"key": "footnotes", "label": "DPV Footnotes", "value": footnotes, "pass": "R7" not in footnotes,
         "reason": "含 R7 阻断脚注" if "R7" in footnotes else "无 R7"},
        {"key": "city_state_zip", "label": "城市州邮编", "value": zip_ok and city_ok and state_ok,
         "pass": city_ok and state_ok and zip_ok, "reason": "城市、州、ZIP 与输入一致"
         if city_ok and state_ok and zip_ok else "城市、州或 ZIP 不一致"},
        {"key": "standardized", "label": "USPS 标准化", "value": full, "pass": full,
         "reason": "返回完整标准地址" if full else "标准地址不完整"},
        {"key": "rdi", "label": "RDI", "value": rdi, "pass": bool(rdi),
         "reason": "RDI=" + rdi if rdi else "未返回 RDI"},
        {"key": "secondary", "label": "套间号", "value": secondary,
         "pass": secondary or (dpv == "Y" and not input_secondary),
         "reason": "含套间号" if secondary else "输入套间号未被标准地址保留" if input_secondary
         else "无套间号" if dpv == "Y" else "套间号缺失/无效"},
        {"key": "precision", "label": "坐标精度", "value": precision, "pass": precision in ACCEPTED_PRECISION,
         "reason": "精度足够" if precision in ACCEPTED_PRECISION else "精度不足或缺失"},
    ]
    hard_invalid = (dpv == "N" or active == "N" or vacant == "Y" or record_type == "P"
                    or "R7" in footnotes or not candidate or not (city_ok and state_ok and zip_ok))
    if hard_invalid:
        return _result("invalid", "地址不可投递或城市州邮编不一致", checks, candidate=candidate)
    if active != "Y" or not rdi or not full or dpv in {"", "S", "D"} or vacant == "Y" or cmra == "Y" \
            or precision not in ACCEPTED_PRECISION \
            or rdi.casefold() not in {"commercial", "residential", "mixed"}:
        return _result("review", "投递条件、RDI 或 USPS 标准化待复核", checks, candidate=candidate)
    if (dpv == "Y" and rdi.casefold() == "commercial" and full and city_ok and state_ok and zip_ok
            and (secondary or not input_secondary)):
        return _result("valid_commercial", "商业地址通过", checks, candidate=candidate)
    if (dpv == "Y" and all(check["pass"] for check in checks[:3])
            and (secondary or not input_secondary)):
        return _result("valid_noncommercial", "地址有效但 RDI 非商业", checks, candidate=candidate)
    return _result("review", "其他投递条件待复核", checks, candidate=candidate)


def check(address_value, *, config=None, transport=None):
    config = config or SmartyConfig.from_env()
    if config is None:
        return _result("not_configured", "未配置 SMARTY_AUTH_ID / SMARTY_AUTH_TOKEN")
    address = address_components(address_value)
    if not complete(address):
        return _result("review", "地址不完整，请先在字段证据中补全")
    started = time.perf_counter()
    try:
        if config.mock and transport is None:
            mock_transport = lambda *_: (200, json.dumps(_mock_body(address)).encode())
            status, body = ProviderClient(config, mock_transport)(address)
        else:
            status, body = ProviderClient(config, transport)(address)
    except HTTPError as error:
        mapping = {401: ("auth_failed", "认证失败，请检查 Auth ID / Token"),
                   403: ("auth_failed", "认证失败或订阅不可用"),
                   429: ("rate_limited", "调用频率超限，请稍后重试"),
                   402: ("quota", "Smarty 额度不足")}
        code, reason = mapping.get(error.code, ("http_error", f"Smarty HTTP {error.code}"))
        return _result(code, reason, http_status=error.code, elapsed=round((time.perf_counter() - started) * 1000))
    except (TimeoutError, socket.timeout, URLError, OSError):
        return _result("timeout", "Smarty 网络超时或不可达",
                       elapsed=round((time.perf_counter() - started) * 1000))
    if status in (401, 402, 403, 429):
        code, reason = {
            401: ("auth_failed", "认证失败，请检查 Auth ID / Token"),
            402: ("quota", "Smarty 额度不足"),
            403: ("auth_failed", "认证失败或订阅不可用"),
            429: ("rate_limited", "调用频率超限，请稍后重试"),
        }[status]
        return _result(code, reason, http_status=status, elapsed=round((time.perf_counter() - started) * 1000))
    if not 200 <= status < 300:
        return _result("http_error", f"Smarty HTTP {status}", http_status=status,
                       elapsed=round((time.perf_counter() - started) * 1000))
    try:
        payload = json.loads(body.decode("utf-8"))
        candidate = payload[0] if isinstance(payload, list) and payload else None
    except (ValueError, UnicodeDecodeError):
        return _result("invalid_json", "Smarty 返回非 JSON", http_status=status,
                       elapsed=round((time.perf_counter() - started) * 1000))
    if candidate is None:
        return _result("invalid", "Smarty 未找到候选地址", http_status=status,
                       elapsed=round((time.perf_counter() - started) * 1000))
    result = decide(candidate, address)
    result["http_status"] = status
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
    result["response_json"] = json.dumps(payload, ensure_ascii=False)
    return result


def redacted_receipt(result):
    candidate = result.get("candidate") or {}
    return {
        "status": result["status"], "checks": result["checks"],
        "delivery_line_1": candidate.get("delivery_line_1"),
        "last_line": candidate.get("last_line"), "dpv": (candidate.get("analysis") or {}).get("dpv_match_code"),
        "rdi": (candidate.get("metadata") or {}).get("rdi"),
        "http_status": result.get("http_status"), "provider": result.get("provider"), "version": result.get("version"),
        "mode": result.get("mode"),
    }
