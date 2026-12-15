"""本地存储上限保护。

只限制数据目录总占用，不自动删除原件。达到上限时返回可读错误，上传分片和
证据写入都会先检查。生产环境没有显式配置时沿用磁盘容量，不会误卡服务器。
"""
from __future__ import annotations

from pathlib import Path
from threading import Lock, Thread
import os
import time

_cache = {}
_lock = Lock()
_refreshing = set()
_CACHE_SECONDS = 60


def format_bytes(value):
    if value >= 1024 ** 3:
        return f"{value / 1024 ** 3:.1f} GB"
    if value >= 1024 ** 2:
        return f"{value / 1024 ** 2:.1f} MB"
    if value >= 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value} B"


def limit_bytes():
    raw = os.environ.get("BOND_STORAGE_LIMIT_BYTES", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    gb = os.environ.get("BOND_STORAGE_LIMIT_GB", "").strip()
    if gb:
        try:
            return max(0, int(float(gb) * 1024 ** 3))
        except ValueError:
            pass
    return 0


def _walk_size(root: Path):
    total = 0
    stack = [str(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _store_usage(key: str, value: int):
    with _lock:
        _cache[key] = (time.monotonic(), value)
        _refreshing.discard(key)


def _refresh_usage(key: str, path: Path):
    try:
        value = _walk_size(path)
    except Exception:
        with _lock:
            _refreshing.discard(key)
        return
    _store_usage(key, value)


def usage_bytes(root: str | Path):
    """Return accurate usage, scanning at most once per cache window."""
    path = Path(root).resolve()
    key = str(path)
    now = time.monotonic()
    with _lock:
        cached = _cache.get(key)
        if cached and cached[0] > now - _CACHE_SECONDS:
            return cached[1]
    value = _walk_size(path)
    _store_usage(key, value)
    return value


def usage_bytes_stale(root: str | Path):
    """Return cached usage immediately and refresh a stale value in the background."""
    path = Path(root).resolve()
    key = str(path)
    now = time.monotonic()
    with _lock:
        cached = _cache.get(key)
        if cached and cached[0] > now - _CACHE_SECONDS:
            return cached[1]
        start = key not in _refreshing
        if start:
            _refreshing.add(key)
        value = cached[1] if cached else 0
    if start:
        Thread(target=_refresh_usage, args=(key, path), daemon=True).start()
    return value


def ensure_capacity(root: str | Path, incoming: int):
    from backend.app.storage.local_case_store import ApiError

    limit = limit_bytes()
    if limit <= 0:
        return
    used = usage_bytes(root)
    if used + max(0, incoming) > limit:
        raise ApiError(
            507,
            f"本地存储容量不足：当前已用 {format_bytes(used)}，上限 {format_bytes(limit)}；"
            "请清理旧档案或提高存储上限",
        )


def reserve(root: str | Path, incoming: int):
    """写入后推进缓存占用，避免并发分片重复透支。"""
    key = str(Path(root).resolve())
    with _lock:
        cached = _cache.get(key)
        if cached:
            _cache[key] = (cached[0], cached[1] + max(0, incoming))
