"""本地/生产写请求的 Origin 白名单。

本地服务只额外接受当前端口下的 127.0.0.1 与 localhost；生产只能使用显式
BOND_FRONTEND_ORIGIN/BOND_FRONTEND_ORIGINS。这里只处理来源，不替代 CSRF。
"""
from __future__ import annotations

from urllib.parse import urlsplit


def normalize_origin(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return ""
    if (parsed.scheme not in ("http", "https") or not host
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/")):
        return ""
    host = host.casefold()
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    return f"{parsed.scheme.casefold()}://{authority}"


def configured_origins(port: int, production: bool, *values: str) -> frozenset[str]:
    explicit = {
        normalized
        for value in values
        for item in (value or "").split(",")
        if (normalized := normalize_origin(item))
    }
    if production:
        return frozenset(explicit)
    explicit.update({f"http://127.0.0.1:{port}", f"http://localhost:{port}"})
    return frozenset(explicit)


def origin_allowed(actual: str, allowed: frozenset[str] | set[str]) -> bool:
    return bool(actual) and normalize_origin(actual) in allowed
