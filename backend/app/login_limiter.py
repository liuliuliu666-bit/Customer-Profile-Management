"""登录入口的 IP 与用户名双级固定窗口限速。

IP 默认 60 次/分钟，单用户名默认 10 次/分钟；成功和失败都消耗窗口。用户名键
与 IP 键独立，因此同一 NAT 下不同用户不会互相挤占。窗口只在进程内，重启后重新
开始；账号级连续失败与临时锁定仍持久化在账号表。
"""
from collections import defaultdict, deque
from threading import Lock
import time

WINDOW_SECONDS = 60
IP_LIMIT = 60
USER_LIMIT = 10
_attempts = defaultdict(deque)
_lock = Lock()


def _prune(values, now, window):
    while values and values[0] <= now - window:
        values.popleft()


def _retry_after(values, now, window):
    return max(1, round(window - (now - values[0]))) if values else 1


def allow(store_root, ip, username, *, now=None, window=WINDOW_SECONDS,
          ip_limit=IP_LIMIT, user_limit=USER_LIMIT):
    now = time.monotonic() if now is None else now
    root = str(store_root)
    ip_key = (root, "ip", ip or "")
    user_key = (root, "user", str(username or "").casefold())
    with _lock:
        ip_values, user_values = _attempts[ip_key], _attempts[user_key]
        _prune(ip_values, now, window)
        _prune(user_values, now, window)
        blocked = []
        if len(ip_values) >= ip_limit:
            blocked.append(_retry_after(ip_values, now, window))
        if len(user_values) >= user_limit:
            blocked.append(_retry_after(user_values, now, window))
        ip_values.append(now)
        user_values.append(now)
    return (False, max(blocked)) if blocked else (True, 0)


def reset(store_root=None):
    with _lock:
        if store_root is None:
            _attempts.clear()
        else:
            for key in list(_attempts):
                if key[0] == str(store_root):
                    _attempts.pop(key, None)
